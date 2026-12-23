"""
KiCad Sch AI Pin Assistant - Core Logic

AI-powered analysis of chip datasheet pin diagrams and generation
of KiCad schematic symbols (.kicad_sym format).

Author: HaydenHu
License: GPL-3.0
Version: 1.0.0
"""

import hashlib
import json
import os
import re
import statistics
import sys
import textwrap
import uuid
from datetime import datetime

# Ensure plugin directory is on sys.path for imports
_plugin_dir = os.path.dirname(os.path.abspath(__file__))
if _plugin_dir not in sys.path:
    sys.path.insert(0, _plugin_dir)


def _log_api(msg):
    try:
        log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debug.log")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%H:%M:%S')}] [API] {msg}\n")
    except Exception:
        pass


# Footprint recognition is deterministic: pixel geometry decides pad count/pitch,
# the AI only reads a few scalar labels, and results are cached by image hash.
FP_CACHE_FILE = os.path.join(_plugin_dir, ".footprint_cache.json")
FP_CACHE_VERSION = 9   # v9: retain corner pads of dense rows (aspect limit 4.5), symmetry intact
FP_AI_SAMPLES = 3          # independent scalar readings, combined by median
FP_SNAP_MM = 0.05          # snap all derived dimensions to this grid


class PinData:
    """Represents a single pin extracted from AI analysis."""

    def __init__(
        self,
        number: str = "",
        name: str = "",
        etype: str = "passive",
        shape: str = "line",
        side: str = "left",
        index: int = 0,
    ):
        self.number = number
        self.name = name
        self.etype = etype
        self.shape = shape
        self.side = side
        self.index = index

    def __repr__(self):
        return f"PinData({self.number}: {self.name} [{self.etype}] @{self.side})"


def analyze_pin_diagram(
    api_key: str,
    model: str,
    endpoint: str,
    image_base64: str,
) -> list:
    """
    Send a pin diagram screenshot to the AI and extract structured pin data.

    Args:
        api_key: Agnes AI API key
        model: Model name (e.g. agnes-2.0-flash)
        endpoint: API endpoint URL
        image_base64: Base64-encoded PNG image data

    Returns:
        List of PinData objects extracted from the AI response
    """
    prompt = textwrap.dedent("""\
        Analyze this chip pinout/datasheet diagram image and extract all pin information.

        Return ONLY a valid JSON array of pin objects. Each pin object must have these fields:
        - "number": pin number as a string (e.g. "1", "A1", "VCC")
        - "name": pin name/function as a string (e.g. "VCC", "GND", "TX", "RESET")
        - "type": one of: "input", "output", "bidirectional", "tri_state", "passive", "power_in", "power_out", "open_collector", "open_emitter", "no_connect", "unspecified"
        - "side": which side of the chip the pin is on: "left", "right", "top", or "bottom"

        Guidelines:
        - Use "passive" for generic/unclear pins
        - Use "power_in" for all power pins: VCC, VDD, VIN, AVCC, GND, VSS, VEE etc.
        - Use "power_out" only for pins that explicitly output power (e.g. voltage regulator output)
        - Pins on the left side of the diagram map to "left"
        - Pins on the right side of the diagram map to "right"
        - Pins on top map to "top", bottom map to "bottom"
        - If the diagram shows a top-down pin view with pins arranged in a rectangle, determine sides accordingly
        - If pins are shown in a single column, default to "left"

        DO NOT include any markdown fences or explanatory text. Output ONLY the JSON array.
        Example output: [{"number":"1","name":"VCC","type":"power_in","side":"left"},{"number":"2","name":"GND","type":"power_in","side":"left"}]
    """)

    try:
        import requests
    except ImportError:
        raise ImportError(
            "The 'requests' package is required for AI analysis.\n"
            "Install it with: pip install requests"
        )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": prompt,
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_base64}"
                        },
                    },
                ],
            }
        ],
    }

    _log_api("Sending POST to " + endpoint)
    _log_api("Model: " + model)
    _log_api("Image base64 length: " + str(len(image_base64)))
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=120)
    _log_api("Response status: " + str(resp.status_code))
    resp.raise_for_status()

    result = resp.json()
    content = result["choices"][0]["message"]["content"]
    _log_api("AI response: " + content[:200])

    # Try to extract JSON from the response (in case AI wraps it in markdown)
    json_match = re.search(r"\[[\s\S]*\]", content.strip())
    if not json_match:
        raise ValueError(f"AI response does not contain a JSON array:\n{content[:500]}")

    pins_data = json.loads(json_match.group(0))

    pins = []
    for i, p in enumerate(pins_data):
        pins.append(PinData(
            number=str(p.get("number", "")),
            name=str(p.get("name", "")),
            etype=str(p.get("type", "passive")),
            shape="line",
            side=str(p.get("side", "left")),
            index=i,
        ))

    return pins


# === AI Footprint Dimension Analysis ===

class PadData:
    """Represents a single pad extracted from a dimension drawing."""

    def __init__(
        self,
        number: str = "",
        ptype: str = "smd",
        shape: str = "roundrect",
        x: float = 0.0,
        y: float = 0.0,
        width: float = 1.0,
        height: float = 1.0,
        drill: float = 0.0,
        ratio: float = 0.25,
    ):
        self.number = number
        self.ptype = ptype
        self.shape = shape
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.drill = drill
        self.ratio = ratio

    def __repr__(self):
        return f"PadData({self.number}: {self.ptype} {self.shape} @({self.x},{self.y}))"


class FootprintData:
    """Geometry extracted from a footprint dimension drawing."""

    def __init__(
        self,
        name: str = "NEW_FOOTPRINT",
        body_w: float = 2.0,
        body_h: float = 1.0,
        pads: list | None = None,
        courtyard: float = 0.25,
        silk_width: float = 0.12,
        counts: dict | None = None,
        warnings: list | None = None,
        source: str = "ai",
        pitch: float = 0.0,
        cache_hit: bool = False,
    ):
        self.name = name
        self.body_w = body_w
        self.body_h = body_h
        self.pads = pads if pads is not None else []
        self.courtyard = courtyard
        self.silk_width = silk_width
        self.counts = counts if counts is not None else {}
        self.warnings = list(warnings) if warnings else []
        self.source = source
        self.pitch = pitch
        self.cache_hit = cache_hit


def _fp_float(value, default: float = 0.0) -> float:
    """Safely convert an AI-provided number to float."""
    try:
        v = float(value)
        if v != v or v in (float("inf"), float("-inf")):
            return default
        return v
    except (TypeError, ValueError):
        return default


def _analyze_dimension_diagram_ai(
    api_key: str,
    model: str,
    endpoint: str,
    image_base64: str,
) -> FootprintData:
    """
    Send a component dimension drawing to the AI and extract footprint geometry.

    Returns a FootprintData with body outline and pad positions/sizes in mm,
    all coordinates relative to the geometric center of the component.
    """
    prompt = textwrap.dedent("""\
        Analyze this electronic component PCB FOOTPRINT DIMENSION drawing and extract
        the land pattern GEOMETRICALLY. Do NOT recognize or guess a standard package.

        CRITICAL ANTI-HALLUCINATION RULES:
        1. If the package name is NOT printed in the image, set "name" to "GENERIC_MODULE".
           NEVER guess names such as LQFP, QFP, SOT, BGA, QFN, SOIC from appearance.
        2. Count the pads ACTUALLY drawn in the image. Never invent pads to reach a
           round number (e.g. 32). Fill "counts" with the count on each side.
        3. Body outline: in many drawings a thin rectangle passes through the CENTERS
           of the outer pad rows (edge/castellated pads). That rectangle IS the body.
           A smaller rectangle inside the pad array that has its own width/height
           labels is an INTERNAL FEATURE, not the body.
        4. Coordinates MUST be pad centers measured from the TOP-LEFT CORNER of the
           body outline, in mm (x right, y down). Set "origin": "top_left".
           Compute them CUMULATIVELY from the dimension lines. Example: if the first
           pad center is 7.90 mm from the top edge and the pitch is 2.00 mm, the
           centers are 7.90, 9.90, 11.90, ... - do NOT report 2.00 repeatedly.
        5. Pad width/height: read the dimension perpendicular to the pad row.
           A pad drawn vertically is narrow in x and tall in y; vice versa for
           horizontal pads.

        Return ONLY a valid JSON object with exactly this structure:
        {
          "name": "GENERIC_MODULE",
          "body_w_mm": 12.0,
          "body_h_mm": 18.0,
          "origin": "top_left",
          "counts": {"left": 5, "right": 5, "bottom": 4, "top": 0},
          "pad_size": {"side_w": 2.0, "side_h": 1.0, "bottom_w": 1.0, "bottom_h": 2.0},
          "pads": [
            {"number":"1","side":"left","x":0,"y":3.0,"width":2.0,"height":1.0,
             "type":"smd","shape":"rect","drill":0,"roundrect_rratio":0},
            {"number":"6","side":"bottom","x":1.0,"y":18.0,"width":1.0,"height":2.0,
             "type":"smd","shape":"rect","drill":0,"roundrect_rratio":0},
            {"number":"10","side":"right","x":12.0,"y":15.0,"width":2.0,"height":1.0,
             "type":"smd","shape":"rect","drill":0,"roundrect_rratio":0}
          ]
        }

        Field rules:
        - "side" must be one of "left", "right", "top", "bottom".
        - "type": "smd" or "th" (through-hole); "drill" only for "th".
        - "shape": "rect", "roundrect", "circle" or "oval".
        - "roundrect_rratio": 0.0-0.5.
        - Number the pads sequentially around the outline unless numbers are printed.
        - Include EVERY pad shown; if unsure, include fewer rather than inventing.

        DO NOT include markdown fences or explanatory text. Output ONLY the JSON object.
    """)

    try:
        import requests
    except ImportError:
        raise ImportError(
            "The 'requests' package is required for AI analysis.\n"
            "Install it with: pip install requests"
        )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": prompt,
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_base64}"
                        },
                    },
                ],
            }
        ],
    }

    _log_api("Sending POST to " + endpoint + " (footprint analysis)")
    _log_api("Model: " + model)
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=120)
    _log_api("Response status: " + str(resp.status_code))
    resp.raise_for_status()

    content = resp.json()["choices"][0]["message"]["content"]
    _log_api("AI footprint response: " + content[:200])

    # Strip markdown fences if the model wrapped the JSON
    content = re.sub(r"^\s*```(?:json)?\s*", "", content.strip())
    content = re.sub(r"\s*```\s*$", "", content.strip())
    json_match = re.search(r"\{[\s\S]*\}", content)
    if not json_match:
        raise ValueError(f"AI response does not contain a JSON object:\n{content[:500]}")

    data = json.loads(json_match.group(0))

    # Some models return a bare array of pads instead of an object
    if isinstance(data, list):
        data = {"pads": data}

    name = str(data.get("name", "") or "NEW_FOOTPRINT").strip().replace(" ", "_")
    if not name:
        name = "NEW_FOOTPRINT"
    body_w = max(_fp_float(data.get("body_w_mm", data.get("body_width_mm", data.get("body_width"))), 2.0), 0.1)
    body_h = max(_fp_float(data.get("body_h_mm", data.get("body_height_mm", data.get("body_height"))), 1.0), 0.1)

    # The new prompt asks for coordinates from the body's top-left corner.
    # Legacy responses were relative to the body center.
    origin = str(data.get("origin", "center")).strip().lower().replace("_", "").replace("-", "")
    from_top_left = origin in ("topleft", "topleftcorner", "corner", "左上")

    counts = {}
    counts_raw = data.get("counts", {})
    if isinstance(counts_raw, dict):
        for side in ("left", "right", "top", "bottom"):
            try:
                counts[side] = max(int(counts_raw.get(side, 0)), 0)
            except (TypeError, ValueError):
                counts[side] = 0

    pad_size = data.get("pad_size", {}) if isinstance(data.get("pad_size"), dict) else {}
    size_defaults = {
        "left": (_fp_float(pad_size.get("side_w"), 2.0), _fp_float(pad_size.get("side_h"), 1.0)),
        "right": (_fp_float(pad_size.get("side_w"), 2.0), _fp_float(pad_size.get("side_h"), 1.0)),
        "top": (_fp_float(pad_size.get("top_w"), 1.0), _fp_float(pad_size.get("top_h"), 2.0)),
        "bottom": (_fp_float(pad_size.get("bottom_w"), 1.0), _fp_float(pad_size.get("bottom_h"), 2.0)),
    }

    raw_pads = data.get("pads", [])
    if not isinstance(raw_pads, list):
        # Accept pads grouped by side as well
        grouped = raw_pads if isinstance(raw_pads, dict) else {}
        raw_pads = []
        for side, group in grouped.items():
            if isinstance(group, list):
                for p in group:
                    if isinstance(p, dict):
                        q = dict(p)
                        q.setdefault("side", side)
                        raw_pads.append(q)

    pads = []
    for i, p in enumerate(raw_pads):
        if not isinstance(p, dict):
            continue
        side = str(p.get("side", "")).strip().lower()
        if side not in size_defaults:
            side = ""
        number = str(p.get("number", p.get("pad", i + 1))).strip()
        if not number:
            number = str(i + 1)
        ptype = str(p.get("type", "smd")).strip().lower()
        if ptype not in ("smd", "th"):
            ptype = "smd"
        shape = str(p.get("shape", "rect")).strip().lower()
        if shape not in ("rect", "roundrect", "circle", "oval"):
            shape = "rect"
        ratio = _fp_float(p.get("roundrect_rratio", p.get("ratio", 0)), 0)
        ratio = min(max(ratio, 0.0), 0.5)
        def_w, def_h = size_defaults.get(side, (1.0, 1.0))
        x = _fp_float(p.get("x"), 0.0)
        y = _fp_float(p.get("y"), 0.0)
        if from_top_left:
            x -= body_w / 2.0
            y -= body_h / 2.0
        pads.append(PadData(
            number=number,
            ptype=ptype,
            shape=shape,
            x=x,
            y=y,
            width=max(_fp_float(p.get("width", p.get("w")), def_w), 0.05),
            height=max(_fp_float(p.get("height", p.get("h")), def_h), 0.05),
            drill=max(_fp_float(p.get("drill"), 0.0), 0.0),
            ratio=ratio,
        ))

    warnings = []
    reported = sum(counts.values())
    if reported and reported != len(pads):
        warnings.append(f"AI 报告 {reported} 个焊盘，实际解析到 {len(pads)} 个，请核对表格")
    # Common hallucination signature: a standard package name guessed from appearance
    # without the per-side pad statistics the new prompt requires.
    if re.search(r"(LQFP|QFP|QFN|BGA|SOT|SOIC|TSSOP|DIP)", name, re.I) and not reported:
        warnings.append(f"AI 给出标准封装名 {name} 但未提供逐边焊盘统计，可能凭外观臆测，请重点核对")
    name_count = re.match(r"(\d+)[-_]", name)
    if name_count and int(name_count.group(1)) != len(pads):
        warnings.append(f"封装名 {name} 标注 {name_count.group(1)} 脚，但只解析到 {len(pads)} 个焊盘")

    # Sanity check: a tiny body with pads spread far apart is a hallucination signature.
    if len(pads) > 1:
        xs = [p.x for p in pads]
        ys = [p.y for p in pads]
        span_x, span_y = max(xs) - min(xs), max(ys) - min(ys)
        corrected = False
        if span_x > 0 and body_w < span_x * 0.6:
            warnings.append(f"本体宽 {body_w:.2f} mm 小于焊盘中心跨度 {span_x:.2f} mm，已按跨度修正")
            body_w = span_x
            corrected = True
        if span_y > 0 and body_h < span_y * 0.6:
            warnings.append(f"本体高 {body_h:.2f} mm 小于焊盘中心跨度 {span_y:.2f} mm，已按跨度修正")
            body_h = span_y
            corrected = True
        if corrected:
            # Only recenter when the body was actually replaced by the pad span.
            dx = -(min(xs) + max(xs)) / 2.0
            dy = -(min(ys) + max(ys)) / 2.0
            for p in pads:
                p.x += dx
                p.y += dy

    _log_api(f"Footprint analysis: body={body_w}x{body_h}, pads={len(pads)}, warnings={warnings}")
    return FootprintData(
        name=name, body_w=body_w, body_h=body_h, pads=pads,
        counts=counts, warnings=warnings,
    )


# === Deterministic footprint recognition (pixels + scalar AI calibration) ===

_SCALAR_PROMPT = textwrap.dedent("""\
    Read the printed dimension labels of this PCB FOOTPRINT drawing.
    Return ONLY a JSON object with the numeric values printed in the image.
    Do NOT count pads, do NOT guess a package name, do NOT compute coordinates.

    {
      "pitch_mm": 2.00,
      "side_pad_w_mm": 2.20,
      "side_pad_h_mm": 0.90,
      "bottom_pad_w_mm": 0.90,
      "bottom_pad_h_mm": 2.20,
      "body_w_mm": 16.00,
      "body_h_mm": 24.00,
      "center_pad_w_mm": 4.62,
      "center_pad_h_mm": 3.19,
      "pad_type": "smd",
      "pad_shape": "rect"
    }

    Rules:
    - Values are in millimetres, taken from the drawing labels only.
    - "pitch_mm" is the centre-to-centre spacing between neighbouring pads.
    - "center_pad_w_mm"/"center_pad_h_mm" are the dimensions of a large pad
      inside the body (thermal pad), if one is drawn. Use null if none.
    - Side pads: width is measured along the pad row, height across it.
      Bottom/top pads: width is measured across the pad row, height along it.
    - Use null for any value that is not clearly printed. Never invent values.
    - "pad_type" is "smd" or "th"; "pad_shape" is "rect", "roundrect" or "circle".
""")


def _read_dimension_scalars(api_key, model, endpoint, image_base64):
    """Ask AI only for printed numbers; repeat and combine with a median."""
    try:
        import requests
    except ImportError:
        raise ImportError("The 'requests' package is required for AI analysis.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": _SCALAR_PROMPT},
                {"type": "image_url",
                 "image_url": {"url": f"data:image/png;base64,{image_base64}"}},
            ],
        }],
    }

    samples = []
    for attempt in range(FP_AI_SAMPLES):
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=120)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            content = re.sub(r"^\s*```(?:json)?\s*", "", content.strip())
            content = re.sub(r"\s*```\s*$", "", content.strip())
            match = re.search(r"\{[\s\S]*\}", content)
            if not match:
                raise ValueError("no JSON object in response")
            obj = json.loads(match.group(0))
            if isinstance(obj, dict):
                samples.append(obj)
            _log_api(f"Scalar sample {attempt + 1}/{FP_AI_SAMPLES}: {content[:160]}")
        except Exception as exc:
            _log_api(f"Scalar sample {attempt + 1} failed: {exc}")
    return samples


def _fp_snap(value):
    return round(float(value) / FP_SNAP_MM) * FP_SNAP_MM


def _fp_to_dict(fp):
    return {
        "name": fp.name,
        "body_w": fp.body_w,
        "body_h": fp.body_h,
        "pads": [p.__dict__.copy() for p in fp.pads],
        "counts": dict(fp.counts),
        "warnings": list(fp.warnings),
        "source": fp.source,
        "pitch": fp.pitch,
    }


def _fp_from_dict(data):
    pads = [PadData(**p) for p in data.get("pads", [])]
    return FootprintData(
        name=data.get("name", "NEW_FOOTPRINT"),
        body_w=data.get("body_w", 2.0),
        body_h=data.get("body_h", 1.0),
        pads=pads,
        counts=data.get("counts", {}),
        warnings=data.get("warnings", []),
        source=data.get("source", "vision"),
        pitch=data.get("pitch", 0.0),
    )


def _load_fp_cache():
    try:
        with open(FP_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_fp_cache(cache):
    try:
        tmp = FP_CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
        os.replace(tmp, FP_CACHE_FILE)
    except Exception as exc:
        _log_api(f"Footprint cache write failed: {exc}")


def _symmetrize_pad_rows(entries, pitch_mm, body_w, body_h, warnings):
    """Force opposing pad rows to be evenly spaced and mirror-symmetric.

    The pixel detector gives every pad centre an independent 1-2 px jitter,
    which turns into 0.05-0.15 mm offsets between the left/right columns and a
    shifted centre for the top/bottom rows.  For a symmetric package each pair
    of opposing rows must share one set of coordinates centred on the body, so
    rebuild both rows from their averaged positions and a single snapped
    pitch.  ``entries`` is a list of dicts with keys side/x/y/w/h; coordinates
    are updated in place.  A row pair with unequal pad counts is left alone.
    """
    def _snap(v):
        return round(float(v) / FP_SNAP_MM) * FP_SNAP_MM

    for sides, axis, half in (
        (("left", "right"), "y", body_h / 2.0),
        (("top", "bottom"), "x", body_w / 2.0),
    ):
        ga = [e for e in entries if e["side"] == sides[0]]
        gb = [e for e in entries if e["side"] == sides[1]]
        if len(ga) < 2 or len(ga) != len(gb):
            if ga or gb:
                warnings.append(
                    f"{'+'.join(sides)}两侧焊盘数量不同（{len(ga)}/{len(gb)}），未强制镜像对称"
                )
            continue
        ga.sort(key=lambda e: e[axis])
        gb.sort(key=lambda e: e[axis])
        n = len(ga)
        merged = [(ga[i][axis] + gb[i][axis]) / 2.0 for i in range(n)]

        # Keep the measured centre. Corner pads are usually inset from the
        # body edge (e.g. pad 1 at x=-10 and pad 88 at x=-8.1 are 1.9 mm
        # apart), so forcing a row centre to zero destroys that real geometry.
        # "Symmetric" here means both opposing rows share one coordinate set
        # with even spacing -- NOT that each row is centred on the body.
        centre = (merged[0] + merged[-1]) / 2.0

        diffs = [b - a for a, b in zip(merged, merged[1:]) if b - a > 0]
        local = statistics.median(diffs) if diffs else 0.0
        pitch = pitch_mm
        if not (pitch > 0 and (not local or abs(local - pitch) <= pitch * 0.12)):
            pitch = local
        pitch = max(FP_SNAP_MM, _snap(pitch))
        coords = [_snap(centre + (i - (n - 1) / 2.0) * pitch) for i in range(n)]
        for i in range(n):
            ga[i][axis] = coords[i]
            gb[i][axis] = coords[i]
        warnings.append(
            f"{'+'.join(sides)} 已按镜像对称重排：{n} 个焊盘，"
            f"节距 {pitch:.2f} mm，中心 {centre:+.2f} mm"
        )


def _build_fp_from_vision(vision, samples, warnings):
    """Combine pixel geometry with AI-read scalar labels into millimetre data."""
    sides = vision.groups
    side_pads = sides.get("left", []) + sides.get("right", [])
    horiz_pads = sides.get("top", []) + sides.get("bottom", [])
    if not side_pads:
        side_pads = vision.pads
    if not horiz_pads:
        horiz_pads = vision.pads

    px_values = {
        "pitch_mm": vision.pitch_px,
        "side_pad_w_mm": statistics.median(p.w for p in side_pads),
        "side_pad_h_mm": statistics.median(p.h for p in side_pads),
        "bottom_pad_w_mm": statistics.median(p.w for p in horiz_pads),
        "bottom_pad_h_mm": statistics.median(p.h for p in horiz_pads),
    }

    def _ai_label(key):
        vals = []
        for sample in samples:
            try:
                v = float(sample.get(key))
            except (TypeError, ValueError):
                continue
            if v > 0:
                vals.append(v)
        return statistics.median(vals) if vals else None

    left, top, right, bottom = vision.body_px
    body_px_w, body_px_h = right - left, bottom - top
    ai_w, ai_h = _ai_label("body_w_mm"), _ai_label("body_h_mm")
    ai_pitch = _ai_label("pitch_mm")

    # Overall body dimensions are the least ambiguous labels on a footprint
    # drawing. Prefer them when both agree; fall back to pad pitch, then to a
    # robust median of every label. Pad width/height labels are often swapped
    # by vision models and must not be allowed to skew the scale.
    body_scales = []
    if ai_w and 1 <= ai_w <= 300 and body_px_w > 0:
        body_scales.append(body_px_w / ai_w)
    if ai_h and 1 <= ai_h <= 300 and body_px_h > 0:
        body_scales.append(body_px_h / ai_h)
    pitch_scale = None
    if ai_pitch and 0.2 <= ai_pitch <= 50 and vision.pitch_px > 0:
        pitch_scale = vision.pitch_px / ai_pitch

    scale = None
    source = ""
    if len(body_scales) == 2 and max(body_scales) / min(body_scales) <= 1.1:
        scale = statistics.median(body_scales)
        source = "本体标注"
        if pitch_scale and abs(pitch_scale - scale) > scale * 0.08:
            warnings.append(
                f"节距标注与本体尺寸不一致，已按本体尺寸标定比例（节距按像素几何计算为 "
                f"{_fp_snap(vision.pitch_px / scale):.2f} mm）"
            )
    elif pitch_scale:
        scale = pitch_scale
        source = "焊盘节距"
    elif body_scales:
        scale = statistics.median(body_scales)
        source = "本体标注"
    else:
        all_scales = []
        for sample in samples:
            for key, px in px_values.items():
                try:
                    mm = float(sample.get(key))
                except (TypeError, ValueError):
                    continue
                if mm > 0 and px > 0:
                    all_scales.append(px / mm)
        if not all_scales:
            raise ValueError("AI 未给出任何可用的尺寸标注，无法标定毫米比例")
        base = statistics.median(all_scales)
        all_scales = [c for c in all_scales if 0.55 * base <= c <= 1.8 * base]
        scale = statistics.median(all_scales)
        source = "标注中位数"
        if max(all_scales) - min(all_scales) > scale * 0.15:
            warnings.append("AI 读取的尺寸标注不一致，已按中位数标定比例，请核对本体尺寸")

    body_w = max(_fp_snap(body_px_w / scale), 0.05)
    body_h = max(_fp_snap(body_px_h / scale), 0.05)
    if ai_w and abs(body_w - ai_w) <= 0.4:
        body_w = ai_w
    if ai_h and abs(body_h - ai_h) <= 0.4:
        body_h = ai_h
    _log_api(f"Scale anchored by {source}: {scale:.3f} px/mm")
    cx_px, cy_px = (left + right) / 2.0, (top + bottom) / 2.0

    # The pixel detector only recognises outlined rectangular SMD/castellated
    # pads, so do not let an AI label silently turn them into drilled pads.
    ptype, shape = "smd", "rect"

    # Deterministic numbering: left top->bottom, bottom left->right,
    # right bottom->top, top right->left.
    center_pads = sides.get("center", [])
    ordered = (
        sorted(sides.get("left", []), key=lambda r: r.cy)
        + sorted(sides.get("bottom", []), key=lambda r: r.cx)
        + sorted(sides.get("right", []), key=lambda r: -r.cy)
        + sorted(sides.get("top", []), key=lambda r: -r.cx)
        + sorted(center_pads, key=lambda r: (r.cy, r.cx))
    )

    side_v = [p for p in side_pads if p.side in ("left", "right")]
    side_h = [p for p in horiz_pads if p.side in ("top", "bottom")]
    side_v_w = statistics.median(p.w for p in side_v) if side_v else 0
    side_v_h = statistics.median(p.h for p in side_v) if side_v else 0
    side_h_w = statistics.median(p.w for p in side_h) if side_h else 0
    side_h_h = statistics.median(p.h for p in side_h) if side_h else 0
    center_w = statistics.median(p.w for p in center_pads) if center_pads else 0
    center_h = statistics.median(p.h for p in center_pads) if center_pads else 0
    center_shift_px = (0.0, 0.0)
    if center_pads:
        ai_cw, ai_ch = _ai_label("center_pad_w_mm"), _ai_label("center_pad_h_mm")
        # A dimension drawing often draws thin witness lines from the pad edge
        # to its label. The pixel detector measures the whole span including
        # those lines, so the printed label is authoritative for the center
        # pad. Anchor at the detected left/top edge when correcting it.
        ref = sorted(center_pads, key=lambda r: (r.cy, r.cx))[0]
        ox, oy = ref.cx - ref.w / 2.0, ref.cy - ref.h / 2.0
        if ai_cw and 0.2 <= ai_cw <= 100:
            measured = center_w / scale if center_w else 0
            if measured and abs(measured - ai_cw) > 0.4:
                warnings.append(
                    f"中央焊盘像素跨度 {measured:.2f} mm 含尺寸界线，已采用标注宽度 {ai_cw:.2f} mm"
                )
            center_w = ai_cw * scale
        if ai_ch and 0.2 <= ai_ch <= 100:
            measured = center_h / scale if center_h else 0
            if measured and abs(measured - ai_ch) > 0.4:
                warnings.append(
                    f"中央焊盘像素跨度 {measured:.2f} mm 含尺寸界线，已采用标注高度 {ai_ch:.2f} mm"
                )
            center_h = ai_ch * scale
        center_shift_px = (
            (ox + center_w / 2.0) - ref.cx,
            (oy + center_h / 2.0) - ref.cy,
        )

    # Collect raw millimetre geometry first, enforce symmetry across opposing
    # rows, then assign deterministic numbers. Without this step a 1-2 px
    # detection jitter makes the left/right columns visibly misaligned.
    entries = []
    for r in ordered:
        if r.side in ("left", "right"):
            w_px, h_px = side_v_w or r.w, side_v_h or r.h
        elif r.side in ("top", "bottom"):
            w_px, h_px = side_h_w or r.w, side_h_h or r.h
        else:
            # Central thermal pads keep their own measured dimensions.
            w_px, h_px = center_w or r.w, center_h or r.h
        off_x, off_y = center_shift_px if r.side == "center" else (0.0, 0.0)
        entries.append({
            "side": r.side,
            "x": _fp_snap((r.cx + off_x - cx_px) / scale),
            "y": _fp_snap((r.cy + off_y - cy_px) / scale),
            "w_px": w_px,
            "h_px": h_px,
        })

    pitch_mm = _fp_snap(vision.pitch_px / scale)
    _symmetrize_pad_rows(entries, pitch_mm, body_w, body_h, warnings)

    pads = []
    for i, e in enumerate(entries, 1):
        is_center = e["side"] == "center"
        pads.append(PadData(
            number=str(i),
            ptype=ptype,
            shape=shape,
            x=e["x"],
            y=e["y"],
            # Central pad dimensions come straight from printed labels; keep
            # 0.01 mm precision instead of the 0.05 mm perimeter grid.
            width=max(round(e["w_px"] / scale, 2) if is_center
                      else _fp_snap(e["w_px"] / scale), 0.05),
            height=max(round(e["h_px"] / scale, 2) if is_center
                       else _fp_snap(e["h_px"] / scale), 0.05),
            drill=0.0,
            ratio=0.0,
        ))

    counts = {side: len(members) for side, members in sides.items() if members}
    _log_api(f"Vision geometry: body={body_w}x{body_h}, pads={len(pads)}, "
             f"pitch={_fp_snap(vision.pitch_px / scale)}, scale={scale:.3f}px/mm")
    return FootprintData(
        name="GENERIC_MODULE", body_w=body_w, body_h=body_h, pads=pads,
        counts=counts, warnings=warnings, source="vision",
        pitch=pitch_mm,
    )


def analyze_dimension_diagram(
    api_key: str,
    model: str,
    endpoint: str,
    image_base64: str,
    force: bool = False,
) -> FootprintData:
    """Return identical footprint geometry for an identical image.

    Geometry (pad count, arrangement, pitch, body outline) is measured from
    pixels. AI is used only to read printed scalar labels, sampled several
    times and combined with a median. The final result is cached by image
    hash, so repeated recognition cannot drift.
    """
    key = hashlib.sha256(image_base64.encode("utf-8")).hexdigest()[:32]
    cache = _load_fp_cache()
    entry = cache.get(key)
    if not force and entry and entry.get("version") == FP_CACHE_VERSION:
        _log_api("Footprint cache hit: " + key)
        fp = _fp_from_dict(entry["result"])
        fp.cache_hit = True
        return fp

    warnings = []
    vision = None
    try:
        from footprint_vision import analyze_pixels
        vision = analyze_pixels(image_base64)
        _log_api(f"Vision result: pads={len(vision.pads)}, ok={vision.ok()}, "
                 f"confidence={vision.confidence:.2f}")
    except Exception as exc:
        warnings.append(f"像素几何分析不可用：{exc}")

    if vision and vision.ok():
        try:
            samples = _read_dimension_scalars(api_key, model, endpoint, image_base64)
            fp = _build_fp_from_vision(vision, samples, warnings + list(vision.warnings))
        except Exception as exc:
            _log_api(f"Vision path failed, falling back to AI geometry: {exc}")
            fp = _analyze_dimension_diagram_ai(api_key, model, endpoint, image_base64)
            fp.source = "ai"
            fp.warnings = warnings + [f"图像几何已识别但尺寸标定失败（{exc}），已退回 AI 结果"] + fp.warnings
    else:
        fp = _analyze_dimension_diagram_ai(api_key, model, endpoint, image_base64)
        fp.source = "ai"
        fp.warnings = warnings + (list(vision.warnings) if vision else []) + fp.warnings

    cache[key] = {"version": FP_CACHE_VERSION, "result": _fp_to_dict(fp)}
    _save_fp_cache(cache)
    return fp


# === KiCad Symbol S-Expression Generator ===

# KiCad Symbol Editor default grid: 50 mil = 1.27 mm
GRID_MM = 1.27


def _round_grid(value_mm: float) -> float:
    """Round a value to the nearest grid unit (1.27mm)."""
    return round(value_mm / GRID_MM) * GRID_MM


def _mm_to_kicad(mm: float) -> str:
    """Convert mm to KiCad internal units string, rounded to grid."""
    g = _round_grid(mm)
    # Strip trailing zeros but keep at least one decimal
    s = f"{g:.4f}".rstrip("0")
    if s.endswith("."):
        s += "0"
    return s


def _escape_sym_text(text: str) -> str:
    """Escape special characters in KiCad S-expression text."""
    text = str(text if text is not None else "")
    # Escape backslash, quotes, and braces
    text = text.replace("\\", "\\\\")
    text = text.replace('"', '\\"')
    return text


def generate_kicad_symbol(
    sym_name: str,
    ref_prefix: str,
    pins: list,
    pin_length_mm: float = 2.54,
    pin_spacing_mm: float = 2.54,
    show_pin_numbers: bool = True,
    show_pin_names: bool = True,
) -> str:
    """
    Generate a KiCad .kicad_sym file content from pin data.

    The generated symbol follows KiCad 10.x format with a single unit (0)
    and a single body style (1).

    Args:
        sym_name: Symbol name (e.g. "STM32F103C8T6")
        ref_prefix: Reference designator prefix (e.g. "U", "IC")
        pins: List of PinData objects
        pin_length_mm: Pin length in mm
        pin_spacing_mm: Vertical spacing between pins in mm
        show_pin_numbers: Whether to show pin numbers
        show_pin_names: Whether to show pin names

    Returns:
        Complete .kicad_sym file content as a string
    """
    # Separate pins by side
    left_pins = [p for p in pins if p.side == "left"]
    right_pins = [p for p in pins if p.side == "right"]
    top_pins = [p for p in pins if p.side == "top"]
    bottom_pins = [p for p in pins if p.side == "bottom"]

    # Estimate text width: KiCad font ~1.1mm per character at 1.27 size
    FONT_CHAR_WIDTH = 1.1

    def _max_text_width(pin_list):
        return max((len(str(p.name or "")) * FONT_CHAR_WIDTH for p in pin_list), default=0.0)

    # Body sizing must leave room for pin names on every side (same layout as
    # generate_symbol_items), otherwise names collide with pin numbers.
    left_n = len(left_pins)
    right_n = len(right_pins)
    top_n = len(top_pins)
    bottom_n = len(bottom_pins)

    body_span_y = max(left_n, right_n) * pin_spacing_mm
    body_span_x = max(top_n, bottom_n) * pin_spacing_mm

    max_left_name_w = _max_text_width(left_pins)
    max_right_name_w = _max_text_width(right_pins)
    max_top_name_h = _max_text_width(top_pins)
    max_bottom_name_h = _max_text_width(bottom_pins)

    total_width = max(body_span_x, 5.08) + max_left_name_w + max_right_name_w + 5.08
    total_height = max(body_span_y, 5.08) + max_top_name_h + max_bottom_name_h + 5.08

    half_w = _round_grid(total_width / 2.0)
    half_h = _round_grid(total_height / 2.0)
    pin_len = _round_grid(pin_length_mm)
    pin_spacing = _round_grid(pin_spacing_mm)

    lines = []
    _I = lambda n, s: (" " * n) + s

    # === Library header ===
    lines.append("(kicad_symbol_lib")
    lines.append(_I(4, "(version 20251024)"))
    lines.append(_I(4, '(generator "kicad_symbol_editor")'))
    lines.append(_I(4, '(generator_version "11.0")'))

    # === Main symbol entry ===
    lines.append(_I(4, f'(symbol "{_escape_sym_text(sym_name)}"'))

    # Pin settings
    lines.append(_I(8, "(pin_names"))
    lines.append(_I(12, "(offset 1.016)"))
    if not show_pin_names:
        lines.append(_I(12, "(hide yes)"))
    lines.append(_I(8, ")"))
    lines.append(_I(8, "(pin_numbers"))
    if not show_pin_numbers:
        lines.append(_I(12, "(hide yes)"))
    lines.append(_I(8, ")"))

    lines.append(_I(8, "(exclude_from_sim no)"))
    lines.append(_I(8, "(in_bom yes)"))
    lines.append(_I(8, "(on_board yes)"))
    lines.append(_I(8, "(in_pos_files yes)"))
    lines.append(_I(8, "(duplicate_pin_numbers_are_jumpers no)"))

    # Properties
    ref_y = half_h + 2.54
    val_y = -(half_h + 2.54)

    lines.append(_I(8, f'(property "Reference" "{_escape_sym_text(ref_prefix)}"'))
    lines.append(_I(12, f"(at 0 {_mm_to_kicad(ref_y)} 0)"))
    lines.append(_I(12, "(show_name no)"))
    lines.append(_I(12, "(do_not_autoplace no)"))
    lines.append(_I(12, "(effects (font (size 1.27 1.27)))"))
    lines.append(_I(8, ")"))

    lines.append(_I(8, f'(property "Value" "{_escape_sym_text(sym_name)}"'))
    lines.append(_I(12, f"(at 0 {_mm_to_kicad(val_y)} 0)"))
    lines.append(_I(12, "(show_name no)"))
    lines.append(_I(12, "(do_not_autoplace no)"))
    lines.append(_I(12, "(effects (font (size 1.27 1.27)))"))
    lines.append(_I(8, ")"))

    lines.append(_I(8, '(property "Footprint" ""'))
    lines.append(_I(12, "(at 0 0 0)"))
    lines.append(_I(12, "(show_name no)"))
    lines.append(_I(12, "(do_not_autoplace no)"))
    lines.append(_I(12, "(hide yes)"))
    lines.append(_I(12, "(effects (font (size 1.27 1.27)))"))
    lines.append(_I(8, ")"))

    lines.append(_I(8, '(property "Datasheet" ""'))
    lines.append(_I(12, "(at 0 0 0)"))
    lines.append(_I(12, "(show_name no)"))
    lines.append(_I(12, "(do_not_autoplace no)"))
    lines.append(_I(12, "(hide yes)"))
    lines.append(_I(12, "(effects (font (size 1.27 1.27)))"))
    lines.append(_I(8, ")"))

    desc = f"AI-generated symbol for {sym_name}"
    lines.append(_I(8, f'(property "Description" "{_escape_sym_text(desc)}"'))
    lines.append(_I(12, "(at 0 0 0)"))
    lines.append(_I(12, "(show_name no)"))
    lines.append(_I(12, "(do_not_autoplace no)"))
    lines.append(_I(12, "(hide yes)"))
    lines.append(_I(12, "(effects (font (size 1.27 1.27)))"))
    lines.append(_I(8, ")"))

    # === Unit sub-symbol (body + pins) ===
    sub_name = f"{sym_name}_0_1"
    lines.append(_I(8, f'(symbol "{_escape_sym_text(sub_name)}"'))

    # Rectangle body
    lines.append(_I(12, "(rectangle"))
    lines.append(_I(16, f"(start {_mm_to_kicad(-half_w)} {_mm_to_kicad(half_h)})"))
    lines.append(_I(16, f"(end {_mm_to_kicad(half_w)} {_mm_to_kicad(-half_h)})"))
    lines.append(_I(16, "(stroke (width 0.254) (type default))"))
    lines.append(_I(16, "(fill (type background))"))
    lines.append(_I(12, ")"))

    # Helper: generate a pin
    VALID_ETYPES = {
        "input", "output", "bidirectional", "tri_state", "passive",
        "free", "unspecified", "power_in", "power_out",
        "open_collector", "open_emitter", "no_connect",
    }
    VALID_SHAPES = {
        "line", "inverted", "clock", "inverted_clock",
        "input_low", "clock_low", "output_low",
        "edge_clock_high", "non_logic",
    }

    def _pin(pin, pos_x_mm, pos_y_mm, rotation):
        etype = pin.etype if pin.etype in VALID_ETYPES else "passive"
        shape = pin.shape if pin.shape in VALID_SHAPES else "line"
        pl = []
        pl.append(_I(12, f"(pin {etype} {shape}"))
        pl.append(_I(16, f"(at {_mm_to_kicad(pos_x_mm)} {_mm_to_kicad(pos_y_mm)} {rotation})"))
        pl.append(_I(16, f"(length {_mm_to_kicad(pin_len)})"))
        pl.append(_I(16, f'(name "{_escape_sym_text(pin.name)}"'))
        pl.append(_I(20, "(effects (font (size 1.27 1.27)))"))
        pl.append(_I(16, ")"))
        pl.append(_I(16, f'(number "{_escape_sym_text(pin.number)}"'))
        pl.append(_I(20, "(effects (font (size 1.27 1.27)))"))
        pl.append(_I(16, ")"))
        pl.append(_I(12, ")"))
        return "\n".join(pl)

    # Left side pins (rotation 0 = pointing right from left edge), centered
    left_center_y = ((left_n - 1) / 2.0) * pin_spacing
    for i, pin in enumerate(left_pins):
        y = left_center_y - pin_spacing * i
        x = -(half_w + pin_len)
        lines.append(_pin(pin, x, y, 0))

    # Right side pins (rotation 180 = pointing left from right edge), centered
    right_center_y = ((right_n - 1) / 2.0) * pin_spacing
    for i, pin in enumerate(right_pins):
        y = right_center_y - pin_spacing * i
        x = half_w + pin_len
        lines.append(_pin(pin, x, y, 180))

    # Top side pins (rotation 270 = pointing down from top edge), centered
    top_center_x = ((top_n - 1) / 2.0) * pin_spacing
    for i, pin in enumerate(top_pins):
        x = top_center_x - pin_spacing * i
        y = half_h + pin_len
        lines.append(_pin(pin, x, y, 270))

    # Bottom side pins (rotation 90 = pointing up from bottom edge), centered
    bottom_center_x = ((bottom_n - 1) / 2.0) * pin_spacing
    for i, pin in enumerate(bottom_pins):
        x = bottom_center_x - pin_spacing * i
        y = -(half_h + pin_len)
        lines.append(_pin(pin, x, y, 90))

    # Close sub-symbol
    lines.append(_I(8, ")"))

    # Close main symbol
    lines.append(_I(4, ")"))

    # Close library
    lines.append(")")

    return "\n".join(lines) + "\n"


def generate_symbol_items(
    sym_name: str = "CHIP",
    ref_prefix: str = "U",
    pins: list | None = None,
    pin_length_mm: float = 2.54,
    pin_spacing_mm: float = 2.54,
) -> str:
    """
    Generate a complete symbol S-expression block that can be pasted
    directly into KiCad's Symbol Editor (Edit -> Paste) or via Ctrl+V.

    The output is a full symbol definition with two sub-symbols:
    - _0_1 : empty body rectangle (for single-unit symbols)
    - _1_1 : pin layout on all four sides

    Args:
        sym_name: Symbol name
        ref_prefix: Reference prefix (e.g. "U", "IC")
        pins: List of PinData objects
        pin_length_mm: Pin length in mm
        pin_spacing_mm: Vertical pin spacing in mm

    Returns:
        S-expression symbol block ready for clipboard paste
    """
    if pins is None:
        pins = []

    left_pins = [p for p in pins if p.side == "left"]
    right_pins = [p for p in pins if p.side == "right"]
    top_pins = [p for p in pins if p.side == "top"]
    bottom_pins = [p for p in pins if p.side == "bottom"]

    # Estimate text width: KiCad font ~1.1mm per character at 1.27 size
    FONT_CHAR_WIDTH = 1.1

    def _max_text_width(pin_list):
        return max((len(p.name) * FONT_CHAR_WIDTH for p in pin_list), default=0)

    # Body sizing based on pin count, all rounded to grid
    left_n = len(left_pins); right_n = len(right_pins)
    top_n = len(top_pins); bottom_n = len(bottom_pins)

    # Vertical extent from left/right pins (spaced by GRID_MM)
    body_span_y = max(left_n, right_n) * pin_spacing_mm
    # Horizontal extent from top/bottom pins
    body_span_x = max(top_n, bottom_n) * pin_spacing_mm

    # Add room for pin names + margins, all grid-rounded
    max_left_name_w = _max_text_width(left_pins)
    max_right_name_w = _max_text_width(right_pins)
    max_top_name_h = _max_text_width(top_pins)
    max_bottom_name_h = _max_text_width(bottom_pins)

    total_width = max(body_span_x, 5.08) + max_left_name_w + max_right_name_w + 5.08
    total_height = max(body_span_y, 5.08) + max_top_name_h + max_bottom_name_h + 5.08

    # Round everything to grid
    half_w = _round_grid(total_width / 2.0)
    half_h = _round_grid(total_height / 2.0)
    pin_len = _round_grid(pin_length_mm)
    pin_spacing = _round_grid(pin_spacing_mm)

    VALID_ETYPES = {
        "input", "output", "bidirectional", "tri_state", "passive",
        "free", "unspecified", "power_in", "power_out",
        "open_collector", "open_emitter", "no_connect",
    }
    VALID_SHAPES = {
        "line", "inverted", "clock", "inverted_clock",
        "input_low", "clock_low", "output_low",
        "edge_clock_high", "non_logic",
    }

    L = lambda n, t: (" " * (4 * n)) + t

    lines = []

    # ── Outer symbol wrapper ──
    escaped_name = _escape_sym_text(sym_name)
    lines.append('(symbol "{}"'.format(escaped_name))
    lines.append(L(1, "(exclude_from_sim no)"))
    lines.append(L(1, "(in_bom yes)"))
    lines.append(L(1, "(on_board yes)"))
    lines.append(L(1, "(in_pos_files yes)"))
    lines.append(L(1, "(duplicate_pin_numbers_are_jumpers no)"))

    # ── Properties ──
    ref_x = -half_w - pin_len - 2.54
    ref_y = half_h + 2.54
    _add_property(lines, L, ref_x, ref_y, 0, "Reference", ref_prefix, True, "left")

    val_x = half_w + pin_len + 2.54
    val_y = -(half_h + 2.54)
    _add_property(lines, L, val_x, val_y, 0, "Value", escaped_name, False, "right")

    _add_hidden_property(lines, L, 0, 0, "Footprint", "")
    _add_hidden_property(lines, L, 0, 0, "Datasheet", "")
    _add_hidden_property(lines, L, 0, 0, "Description", "")

    # ── Sub-symbol 1: empty rectangle (unit 0, style 1) ──
    sub1_name = "{}_0_1".format(escaped_name)
    lines.append(L(1, '(symbol "{}"'.format(sub1_name)))
    lines.append(L(2, "(rectangle"))
    lines.append(L(3, "(start {} {})".format(_mm_to_kicad(-half_w), _mm_to_kicad(half_h))))
    lines.append(L(3, "(end {} {})".format(_mm_to_kicad(half_w), _mm_to_kicad(-half_h))))
    lines.append(L(3, "(stroke (width 0) (type default))"))
    lines.append(L(3, "(fill (type background))"))
    lines.append(L(2, ")"))
    lines.append(L(1, ")"))

    # ── Sub-symbol 2: body + pins (unit 1, style 1) ──
    sub2_name = "{}_1_1".format(escaped_name)
    lines.append(L(1, '(symbol "{}"'.format(sub2_name)))

    lines.append(L(2, "(rectangle"))
    lines.append(L(3, "(start {} {})".format(_mm_to_kicad(-half_w), _mm_to_kicad(half_h))))
    lines.append(L(3, "(end {} {})".format(_mm_to_kicad(half_w), _mm_to_kicad(-half_h))))
    lines.append(L(3, "(stroke (width 0) (type default))"))
    lines.append(L(3, "(fill (type background))"))
    lines.append(L(2, ")"))

    # Helper to add a pin
    def _add_pin_lines(name_str, number_str, at_x, at_y, rot, etype, shape):
        lines.append(L(2, "(pin {} {}".format(etype, shape)))
        lines.append(L(3, "(at {} {} {})".format(_mm_to_kicad(at_x), _mm_to_kicad(at_y), rot)))
        lines.append(L(3, "(length {})".format(_mm_to_kicad(pin_len))))
        ename = _escape_sym_text(name_str)
        lines.append(L(3, '(name "{}"'.format(ename)))
        lines.append(L(4, "(effects"))
        lines.append(L(5, "(font (size 1.27 1.27))"))
        lines.append(L(4, ")"))
        lines.append(L(3, ")"))
        enumber = _escape_sym_text(number_str)
        lines.append(L(3, '(number "{}"'.format(enumber)))
        lines.append(L(4, "(effects"))
        lines.append(L(5, "(font (size 1.27 1.27))"))
        lines.append(L(4, ")"))
        lines.append(L(3, ")"))
        lines.append(L(2, ")"))

    # Pin placement positions (all grid-rounded via math above)
    left_n = len(left_pins); right_n = len(right_pins)
    top_n = len(top_pins); bottom_n = len(bottom_pins)

    # Left side pins (rotation 0 = points right) — centered vertically
    for i, pin in enumerate(left_pins):
        center_y = ((left_n - 1) / 2.0) * pin_spacing
        y = center_y - pin_spacing * i
        x = -(half_w + pin_len)
        etype = pin.etype if pin.etype in VALID_ETYPES else "passive"
        shape = pin.shape if pin.shape in VALID_SHAPES else "line"
        _add_pin_lines(pin.name, pin.number, x, y, 0, etype, shape)

    # Right side pins (rotation 180 = points left) — centered vertically
    for i, pin in enumerate(right_pins):
        center_y = ((right_n - 1) / 2.0) * pin_spacing
        y = center_y - pin_spacing * i
        x = half_w + pin_len
        etype = pin.etype if pin.etype in VALID_ETYPES else "passive"
        shape = pin.shape if pin.shape in VALID_SHAPES else "line"
        _add_pin_lines(pin.name, pin.number, x, y, 180, etype, shape)

    # Top side pins (rotation 270 = points down) — centered horizontally
    for i, pin in enumerate(top_pins):
        center_x = ((top_n - 1) / 2.0) * pin_spacing
        x = center_x - pin_spacing * i
        y = half_h + pin_len
        etype = pin.etype if pin.etype in VALID_ETYPES else "passive"
        shape = pin.shape if pin.shape in VALID_SHAPES else "line"
        _add_pin_lines(pin.name, pin.number, x, y, 270, etype, shape)

    # Bottom side pins (rotation 90 = points up) — centered horizontally
    for i, pin in enumerate(bottom_pins):
        center_x = ((bottom_n - 1) / 2.0) * pin_spacing
        x = center_x - pin_spacing * i
        y = -(half_h + pin_len)
        etype = pin.etype if pin.etype in VALID_ETYPES else "passive"
        shape = pin.shape if pin.shape in VALID_SHAPES else "line"
        _add_pin_lines(pin.name, pin.number, x, y, 90, etype, shape)

    lines.append(L(1, ")"))

    # ── Footer ──
    lines.append(L(1, "(embedded_fonts no)"))
    lines.append(")")

    return "\n".join(lines) + "\n"


def _add_property(lines, L, x_mm, y_mm, rot, prop_name, value, show_name, justify):
    """Helper to add a visible property."""
    JUSTIFY_MAP = {"left": "left", "right": "right", "center": "center"}
    js = JUSTIFY_MAP.get(justify, "")
    escaped_val = _escape_sym_text(value)
    lines.append(L(1, '(property "{}" "{}"'.format(prop_name, escaped_val)))
    lines.append(L(2, "(at {} {} {})".format(_mm_to_kicad(x_mm), _mm_to_kicad(y_mm), rot)))
    lines.append(L(2, "(show_name {})".format("yes" if show_name else "no")))
    lines.append(L(2, "(do_not_autoplace no)"))
    lines.append(L(2, "(effects"))
    lines.append(L(3, "(font (size 1.27 1.27))"))
    if js:
        lines.append(L(3, "(justify {})".format(js)))
    lines.append(L(2, ")"))
    lines.append(L(1, ")"))


def _add_hidden_property(lines, L, x_mm, y_mm, prop_name, value):
    """Helper to add a hidden property."""
    escaped_val = _escape_sym_text(value)
    lines.append(L(1, '(property "{}" "{}"'.format(prop_name, escaped_val)))
    lines.append(L(2, "(at {} {} 0)".format(_mm_to_kicad(x_mm), _mm_to_kicad(y_mm))))
    lines.append(L(2, "(show_name no)"))
    lines.append(L(2, "(do_not_autoplace no)"))
    lines.append(L(2, "(hide yes)"))
    lines.append(L(2, "(effects"))
    lines.append(L(3, "(font (size 1.27 1.27))"))
    lines.append(L(2, ")"))
    lines.append(L(1, ")"))


# === KiCad Footprint S-Expression Generator ===

def _fp_uuid() -> str:
    """Generate a fresh UUID for KiCad objects."""
    return str(uuid.uuid4())


def _fp_num(value: float) -> str:
    """Format a millimetre value the way KiCad writes it (no trailing zeros)."""
    v = 0.0 if abs(value) < 1e-9 else float(value)
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s if s else "0"


def _fp_escape(text: str) -> str:
    """Escape text for a KiCad S-expression."""
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def generate_footprint_items(
    fp: FootprintData | None = None,
    name: str = "",
    body_w: float | None = None,
    body_h: float | None = None,
    pads: list | None = None,
    courtyard: float | None = None,
    silk_width: float | None = None,
    for_clipboard: bool = True,
) -> str:
    """
    Generate a KiCad 10 footprint S-expression block.

    By default the top-level name is "clipboard:<uuid>", which is exactly the
    format KiCad's Footprint Editor places on the clipboard when copying a
    footprint. The result can therefore be pasted directly with Ctrl+V into
    the Footprint Editor.

    Set for_clipboard=False to produce a standalone .kicad_mod footprint;
    in that case pass the real footprint name via `name`.
    """
    if fp is None:
        fp = FootprintData()
    fp_name = (name or fp.name or "NEW_FOOTPRINT").strip().replace(" ", "_")
    bw = max(float(body_w if body_w is not None else fp.body_w), 0.1)
    bh = max(float(body_h if body_h is not None else fp.body_h), 0.1)
    pad_list = pads if pads is not None else fp.pads
    margin = max(float(courtyard if courtyard is not None else fp.courtyard), 0.01)
    silk = max(float(silk_width if silk_width is not None else fp.silk_width), 0.01)

    half_w, half_h = bw / 2.0, bh / 2.0
    L = lambda n, t: (" " * (2 * n)) + t
    lines = []

    # ── Footprint header ──
    top_name = "clipboard:" + _fp_uuid() if for_clipboard else _fp_escape(fp_name)
    lines.append(f'(footprint "{top_name}"')
    lines.append(L(1, "(version 20260206)"))
    lines.append(L(1, '(generator "pcbnew")'))
    lines.append(L(1, '(generator_version "10.0")'))
    lines.append(L(1, '(layer "F.Cu")'))
    lines.append(L(1, f'(uuid "{_fp_uuid()}")'))
    lines.append(L(1, "(at 0 0)"))

    # ── Mandatory properties ──
    def _property(prop_name, value, layer, x, y, hidden=False, size=1.27):
        lines.append(L(1, f'(property "{prop_name}" "{_fp_escape(value)}"'))
        lines.append(L(2, f"(at {_fp_num(x)} {_fp_num(y)} 0)"))
        lines.append(L(2, f'(layer "{layer}")'))
        if hidden:
            lines.append(L(2, "(hide yes)"))
        lines.append(L(2, f'(uuid "{_fp_uuid()}")'))
        lines.append(L(2, "(effects"))
        lines.append(L(3, f"(font (size {_fp_num(size)} {_fp_num(size)}))"))
        lines.append(L(2, ")"))
        lines.append(L(1, ")"))

    _property("Reference", "REF**", "F.SilkS", 0, -half_h - 1.0)
    _property("Value", fp_name, "F.Fab", 0, half_h + 1.0)
    _property("Datasheet", "", "F.Fab", 0, 0, hidden=True)
    _property("Description", "", "F.Fab", 0, 0, hidden=True)

    lines.append(L(1, "(duplicate_pad_numbers_are_jumpers no)"))

    # ── Courtyard rectangle (F.CrtYd) ──
    cx, cy = half_w + margin, half_h + margin
    corners = [(-cx, -cy), (cx, -cy), (cx, cy), (-cx, cy)]
    for i in range(4):
        x1, y1 = corners[i]
        x2, y2 = corners[(i + 1) % 4]
        lines.append(L(1, "(fp_line"))
        lines.append(L(2, f"(start {_fp_num(x1)} {_fp_num(y1)})"))
        lines.append(L(2, f"(end {_fp_num(x2)} {_fp_num(y2)})"))
        lines.append(L(2, "(stroke (width 0.05) (type solid))"))
        lines.append(L(2, '(layer "F.CrtYd")'))
        lines.append(L(2, f'(uuid "{_fp_uuid()}")'))
        lines.append(L(1, ")"))

    # ── Body outline (F.Fab) ──
    corners = [(-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h)]
    for i in range(4):
        x1, y1 = corners[i]
        x2, y2 = corners[(i + 1) % 4]
        lines.append(L(1, "(fp_line"))
        lines.append(L(2, f"(start {_fp_num(x1)} {_fp_num(y1)})"))
        lines.append(L(2, f"(end {_fp_num(x2)} {_fp_num(y2)})"))
        lines.append(L(2, "(stroke (width 0.1) (type solid))"))
        lines.append(L(2, '(layer "F.Fab")'))
        lines.append(L(2, f'(uuid "{_fp_uuid()}")'))
        lines.append(L(1, ")"))

    # ── Silkscreen body outline (inset so it clears edge pads) ──
    def _edge_pad_size(side):
        vals = []
        for p in pad_list:
            x, y = float(getattr(p, "x", 0.0)), float(getattr(p, "y", 0.0))
            if side == "left" and abs(x + half_w) < 0.35:
                vals.append(float(getattr(p, "width", 1.0)))
            elif side == "right" and abs(x - half_w) < 0.35:
                vals.append(float(getattr(p, "width", 1.0)))
            elif side == "top" and abs(y + half_h) < 0.35:
                vals.append(float(getattr(p, "height", 1.0)))
            elif side == "bottom" and abs(y - half_h) < 0.35:
                vals.append(float(getattr(p, "height", 1.0)))
        return max(vals) if vals else 0.0

    def _inset(size, half):
        v = 0.4 if size <= 0 else size / 2.0 + 0.25
        return min(max(v, 0.3), max(half - 0.4, 0.3))

    sl = _inset(_edge_pad_size("left"), half_w)
    sr = _inset(_edge_pad_size("right"), half_w)
    st = _inset(_edge_pad_size("top"), half_h)
    sb = _inset(_edge_pad_size("bottom"), half_h)
    sx1, sx2 = -half_w + sl, half_w - sr
    sy1, sy2 = -half_h + st, half_h - sb
    if sx2 > sx1 and sy2 > sy1:
        scorners = [(sx1, sy1), (sx2, sy1), (sx2, sy2), (sx1, sy2)]
        for i in range(4):
            x1, y1 = scorners[i]
            x2, y2 = scorners[(i + 1) % 4]
            lines.append(L(1, "(fp_line"))
            lines.append(L(2, f"(start {_fp_num(x1)} {_fp_num(y1)})"))
            lines.append(L(2, f"(end {_fp_num(x2)} {_fp_num(y2)})"))
            lines.append(L(2, f"(stroke (width {_fp_num(silk)}) (type solid))"))
            lines.append(L(2, '(layer "F.SilkS")'))
            lines.append(L(2, f'(uuid "{_fp_uuid()}")'))
            lines.append(L(1, ")"))

    # No detached Pin-1 ticks: the earlier implementation drew two short
    # segments at the body edges (top-left and bottom-left) that did not
    # touch the silkscreen frame and only produced stray marks. Pin 1 can be
    # identified from the pad table / Reference text instead.

    # ── Reference placeholder on F.Fab (KiCad default) ──
    lines.append(L(1, '(fp_text user "${REFERENCE}"'))
    lines.append(L(2, "(at 0 0 0)"))
    lines.append(L(2, '(layer "F.Fab")'))
    lines.append(L(2, f'(uuid "{_fp_uuid()}")'))
    lines.append(L(2, "(effects"))
    lines.append(L(3, "(font (size 0.4 0.4) (thickness 0.06))"))
    lines.append(L(2, ")"))
    lines.append(L(1, ")"))

    # ── Pads ──
    for pad in pad_list:
        ptype = getattr(pad, "ptype", "smd")
        if ptype not in ("smd", "th", "thru_hole"):
            ptype = "smd"
        if ptype == "smd":
            ptype = "smd"
            shape = getattr(pad, "shape", "roundrect")
            if shape not in ("rect", "roundrect", "circle", "oval"):
                shape = "roundrect"
            layers = '"F.Cu" "F.Mask" "F.Paste"'
        else:
            ptype = "thru_hole"
            shape = getattr(pad, "shape", "circle")
            if shape not in ("rect", "roundrect", "circle", "oval"):
                shape = "circle"
            layers = '"*.Cu" "*.Mask"'
        lines.append(L(1, f'(pad "{_fp_escape(getattr(pad, "number", ""))}" {ptype} {shape}'))
        lines.append(L(2, f"(at {_fp_num(getattr(pad, 'x', 0.0))} {_fp_num(getattr(pad, 'y', 0.0))})"))
        lines.append(L(2, f"(size {_fp_num(getattr(pad, 'width', 1.0))} {_fp_num(getattr(pad, 'height', 1.0))})"))
        if ptype == "thru_hole":
            drill = max(float(getattr(pad, "drill", 0.8) or 0.8), 0.1)
            lines.append(L(2, f"(drill {_fp_num(drill)})"))
        lines.append(L(2, f"(layers {layers})"))
        if shape == "roundrect":
            ratio = min(max(float(getattr(pad, "ratio", 0.25)), 0.0), 0.5)
            lines.append(L(2, f"(roundrect_rratio {_fp_num(ratio)})"))
        lines.append(L(2, f'(uuid "{_fp_uuid()}")'))
        lines.append(L(1, ")"))

    lines.append(L(1, "(embedded_fonts no)"))
    lines.append(")")
    return "\n".join(lines) + "\n"


def generate_kicad_footprint(
    fp: FootprintData | None = None,
    name: str = "NEW_FOOTPRINT",
    **kwargs,
) -> str:
    """Generate a standalone .kicad_mod file content from footprint data."""
    return generate_footprint_items(fp, name=name, for_clipboard=False, **kwargs)


# === Plugin entry point ===

def main():
    """
    Plugin entry point called by KiCad IPC API.

    Launches the AI Pin Assistant GUI dialog.
    """
    import os
    import sys
    import traceback

    try:
        _main()
    except Exception:
        msg = f"AI Pin Assistant Error:\n\n{traceback.format_exc()}"
        print(msg, file=sys.stderr)
        try:
            import wx
            if not wx.GetApp():
                _ = wx.App()
            wx.MessageBox(msg, "AI Pin Assistant Error", wx.OK | wx.ICON_ERROR)
        except Exception:
            pass
        sys.exit(1)


def _main():
    """Internal main: set up wx App and show the dialog."""
    import os
    import wx

    # Ensure wx App exists (KiCad provides one, but plugin may run standalone)
    if not wx.GetApp():
        _ = wx.App()

    from sch_ai_assistant_gui import SchAiAssistantDialog

    plugin_dir = os.path.dirname(os.path.abspath(__file__))

    dialog = SchAiAssistantDialog(None, plugin_dir)
    dialog.ShowModal()
    dialog.Destroy()


if __name__ == "__main__":
    main()
