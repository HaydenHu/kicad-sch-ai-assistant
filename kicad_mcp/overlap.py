"""Schematic text-overlap detection helpers (pure geometry, no IPC).

Used by ``SchematicBridge.check_overlaps`` and by the ``sch_check_overlaps`` /
``sch_auto_fix_overlaps`` MCP tools.  The goal: catch overlapping labels/fields
*at draw time* so a schematic is clean on the first pass instead of needing
manual cleanup afterwards.

Only *text* items are considered: free text, local/global labels, and symbol
reference/value/footprint fields.  Symbol bodies are intentionally excluded —
they are connected by wires and legitimately sit close to each other; the
real, recurring problem is text-on-text and text-on-symbol-annotation overlap.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from typing import List, Optional, Tuple


MM = 1_000_000.0  # KiCad nanometres per mm


def _nm_to_mm(value) -> float:
    return value / MM


@dataclass
class SymbolBox:
    """Approximate body box of a small power/flag symbol (mm).

    Power symbols (PWR_FLAG, +5V, GND, ...) are small fixed-shape glyphs drawn
    above/below their connection point.  A recurring layout defect is placing
    a PWR_FLAG right on top of a supply symbol (same x, stacked vertically),
    which makes the wire collide with the glyph.  These boxes let the checker
    catch that at draw time.
    """

    label: str
    lib_id: str
    x: float
    y: float
    w: float
    h: float
    origin_x: float = 0.0   # connection-point position (before glyph offset)
    origin_y: float = 0.0

    def aabb(self) -> Tuple[float, float, float, float]:
        return (self.x - self.w / 2, self.y - self.h / 2,
                self.x + self.w / 2, self.y + self.h / 2)


# Body extents (mm) for common power symbols, relative to their origin.
# Power glyphs are drawn ABOVE their pin (origin at bottom) except GND which
# is drawn BELOW; we use a symmetric box centred slightly towards the glyph.
_POWER_BODY = {
    "pwr_flag": (2.54, 4.5, -2.0),   # (w, h, y-offset of box centre from origin)
    "+5v": (2.54, 4.5, -2.0),
    "+3v3": (2.54, 4.5, -2.0),
    "vcc": (2.54, 4.5, -2.0),
    "gnd": (5.08, 2.5, 1.2),
    "vss": (5.08, 2.5, 1.2),
}


def power_symbol_box(lib_id: str, x_mm: float, y_mm: float,
                     label: str = "") -> Optional[SymbolBox]:
    """Return a SymbolBox for a known power symbol, else None."""
    key = lib_id.split(":")[-1].strip().lower()
    # KiCad embeds some library symbols with a numeric suffix, e.g. the
    # PWR_FLAG instance reports definition.id == ":PWR_FLAG_1".
    while key and key[-1].isdigit():
        key = key[:-1].rstrip("_")
    if key not in _POWER_BODY:
        return None
    w, h, dy = _POWER_BODY[key]
    return SymbolBox(label=label or key, lib_id=lib_id,
                     x=x_mm, y=y_mm + dy, w=w, h=h,
                     origin_x=x_mm, origin_y=y_mm)


def segment_intersects_box(x1: float, y1: float, x2: float, y2: float,
                           box: SymbolBox, margin: float = 0.0) -> bool:
    """True if segment (x1,y1)-(x2,y2) crosses the box interior.

    Endpoints that merely touch the box at the symbol's own pin are ignored:
    we shrink the box by ``margin`` inward and use Liang-Barsky clipping, so a
    wire leaving the connection point does not count as crossing the glyph.
    """
    left, top, right, bottom = box.aabb()
    left += margin; right -= margin
    top += margin; bottom -= margin
    if left >= right or top >= bottom:
        return False
    dx, dy = x2 - x1, y2 - y1
    p = (-dx, dx, -dy, dy)
    q = (x1 - left, right - x1, y1 - top, bottom - y1)
    t0, t1 = 0.0, 1.0
    for pi, qi in zip(p, q):
        if abs(pi) < 1e-12:
            if qi < 0:
                return False
            continue
        r = qi / pi
        if pi < 0:
            t0 = max(t0, r)
        else:
            t1 = min(t1, r)
        if t0 > t1:
            return False
    return t0 < t1


@dataclass
class TextBox:
    """An axis-aligned bounding box for one visible text item."""

    kind: str          # "text" | "label" | "global_label" | "field"
    label: str         # human-readable identity (text content or "R1.value")
    x: float           # centre x, mm
    y: float           # centre y, mm
    w: float           # width, mm
    h: float           # height, mm
    angle: float = 0.0
    owner: str = ""    # for fields: the symbol reference

    def aabb(self) -> Tuple[float, float, float, float]:
        """Return (left, top, right, bottom) in mm."""
        return (self.x - self.w / 2, self.y - self.h / 2,
                self.x + self.w / 2, self.y + self.h / 2)


def _char_width(ch: str, size: float) -> float:
    """Approximate KiCad stroke-font advance for one character (mm)."""
    if ord(ch) < 128:
        # KiCad stroke font: digits/uppercase ~0.7em, lowercase ~0.6em,
        # spaces ~0.35em, punctuation ~0.4em.
        if ch == " ":
            return 0.35 * size
        if ch.isdigit() or ch.isupper():
            return 0.72 * size
        if ch.islower():
            return 0.62 * size
        return 0.45 * size
    # CJK / full-width glyphs are ~1 em.
    if unicodedata.east_asian_width(ch) in ("F", "W"):
        return 1.0 * size
    return 0.8 * size


def text_width(text: str, size: float) -> float:
    """Estimate rendered width of a single-line string in mm."""
    if not text:
        return 0.0
    return sum(_char_width(ch, size) for ch in text)


def make_textbox(
    text: str,
    x_mm: float,
    y_mm: float,
    size_mm: float,
    h_align: int = 2,   # 1=left, 2=center, 3=right
    v_align: int = 2,   # 1=top, 2=center, 3=bottom
    angle: float = 0.0,
    kind: str = "text",
    label: str = "",
    owner: str = "",
) -> TextBox:
    """Build a TextBox from text + position + alignment + font size.

    ``(x_mm, y_mm)`` is the anchor position reported by IPC.  KiCad fields are
    center-anchored (HA_CENTER/VA_CENTER), free text is usually left-anchored.
    """
    text = text or ""
    if "\n" in text:
        lines = text.splitlines()
        w = max(text_width(line, size_mm) for line in lines)
        h = size_mm * len(lines) * 1.25
    else:
        w = text_width(text, size_mm)
        h = size_mm * 1.2

    # Swap width/height for vertical text (angle 90/270).
    a = angle % 180
    if 45 <= a <= 135:
        w, h = h, w

    # Convert anchor to centre.
    cx, cy = x_mm, y_mm
    if h_align == 1:       # HA_LEFT
        cx = x_mm + w / 2
    elif h_align == 3:     # HA_RIGHT
        cx = x_mm - w / 2
    # h_align == 2 (center) keeps cx = x_mm
    if v_align == 1:       # VA_TOP
        cy = y_mm + h / 2
    elif v_align == 3:     # VA_BOTTOM
        cy = y_mm - h / 2

    return TextBox(kind=kind, label=label or text, x=cx, y=cy, w=w, h=h,
                   angle=angle, owner=owner)


def wire_through_component(
    wires: List[Tuple[float, float, float, float]],
    components: List[dict],
    margin: float = 0.35,
) -> List[dict]:
    """Detect wires that pass through a component body (short-circuit risk).

    ``components`` is a list of ``{reference, lib_id, x, y, w, h}`` dicts.
    A wire entering a symbol body and continuing out can bridge two pins
    (e.g. a diode's K and A), silently shorting the part.  Endpoint touches
    at the body edge are ignored via ``margin``.  Unlike ``symbol_overlaps``
    this covers ALL components, not just power symbols.
    """
    out: List[dict] = []
    for comp in components:
        box = SymbolBox(label=comp["reference"], lib_id=comp.get("lib_id", ""),
                        x=comp["x"], y=comp["y"], w=comp["w"], h=comp["h"])
        for (x1, y1, x2, y2) in wires:
            if segment_intersects_box(x1, y1, x2, y2, box, margin=margin):
                out.append({
                    "reference": comp["reference"],
                    "lib_id": comp.get("lib_id", ""),
                    "wire": [round(x1, 2), round(y1, 2), round(x2, 2), round(y2, 2)],
                    "hint": "Wire crosses component body; reroute around the symbol or split at its pins to avoid shorting two pins",
                })
    return out


def overlap_area(a: TextBox, b: TextBox) -> float:
    """AABB overlap area in mm^2 (0 when not overlapping)."""
    al, at, ar, ab = a.aabb()
    bl, bt, br, bb = b.aabb()
    ow = min(ar, br) - max(al, bl)
    oh = min(ab, bb) - max(at, bt)
    if ow <= 0 or oh <= 0:
        return 0.0
    return ow * oh


def _box_aabb_dict(tag: str, b) -> dict:
    """Serialise a TextBox or SymbolBox into the common report shape."""
    owner = getattr(b, "owner", "")
    d = {"kind": getattr(b, "kind", "symbol"), "label": b.label,
         "owner": owner, "x": round(b.x, 2), "y": round(b.y, 2),
         "w": round(b.w, 2), "h": round(b.h, 2)}
    return d


def overlap_pairs(boxes: List[TextBox], min_area: float = 0.05) -> List[dict]:
    """Return list of overlapping pairs, sorted by overlap area (descending).

    ``min_area`` filters out tiny grazes (< 0.05 mm^2 by default) that are
    visually irrelevant.  Pairs from the same symbol owner (e.g. reference vs
    value of one part) are still reported — those overlap is a real defect.
    """
    out = []
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            area = overlap_area(a, b)
            if area > min_area:
                out.append({
                    "a": _box_aabb_dict("a", a),
                    "b": _box_aabb_dict("b", b),
                    "area_mm2": round(area, 3),
                })
    out.sort(key=lambda d: d["area_mm2"], reverse=True)
    return out


def crowding_pairs(boxes: List[TextBox],
                   gap_x: float = 2.0,
                   gap_y: float = 2.0) -> List[dict]:
    """Find text items that sit too close ("visually jammed") but do not
    strictly overlap — the case plain AABB intersection misses.

    A pair is crowded when the horizontal gap AND the vertical gap between
    their boxes are both below ``gap_x``/``gap_y``.  A negative gap means the
    boxes overlap on that axis (included on purpose: the D3/FLG10 and
    R5/MCU_HOLD defects had one axis overlapping by ~0.25 mm while the other
    axis was still ~2 mm apart, so pure area-intersection reported nothing).

    Normal same-symbol reference/value pairs are excluded: KiCad deliberately
    stacks them 2.54 mm apart (≈1.02 mm box gap), which is not a defect.  Any
    two boxes sharing a non-empty ``owner`` are skipped for the same reason.

    Returns pairs sorted by how tight they are (smallest combined gap first),
    each with an ``axis_hint`` suggesting which way to separate them.
    """
    out: List[dict] = []
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            # Same-symbol fields (ref/value/footprint) are intentionally close.
            if a.owner and a.owner == b.owner:
                continue
            al, at, ar, ab = a.aabb()
            bl, bt, br, bb = b.aabb()
            gx = max(bl - ar, al - br)   # negative => x overlap
            gy = max(bt - ab, at - bb)   # negative => y overlap
            # Negative gap (one axis overlapping) is included on purpose:
            # the real D3/FLG10 and R5/MCU_HOLD defects overlapped ~0.25 mm
            # on one axis while staying ~2 mm apart on the other, so a pure
            # area-based test saw no intersection and reported clean.
            if gx < gap_x and gy < gap_y:
                # Hint: separate along whichever axis is tighter.
                axis = "y" if gy <= gx else "x"
                out.append({
                    "a": _box_aabb_dict("a", a),
                    "b": _box_aabb_dict("b", b),
                    "gap_x_mm": round(gx, 3),
                    "gap_y_mm": round(gy, 3),
                    "separate_axis": axis,
                })
    out.sort(key=lambda d: d["gap_x_mm"] + d["gap_y_mm"])
    return out


def symbol_overlaps(symbols: List[SymbolBox],
                    text_boxes: List[TextBox],
                    wires: List[Tuple[float, float, float, float]],
                    min_area: float = 0.05) -> List[dict]:
    """Detect power-symbol collisions that text-only checks miss.

    Reports:
      - ``symbol_vs_symbol``: two power/flag symbols whose bodies overlap
        (the exact PWR_FLAG-on-+5V defect).
      - ``wire_through_symbol``: a wire crossing a power symbol's body
        (the "line overlaps symbol" symptom the user sees).
      - ``text_vs_symbol``: visible text sitting on a power symbol body.
    """
    out: List[dict] = []

    # symbol vs symbol — two flavours:
    #  (a) bodies geometrically intersect
    #  (b) stacked on the same x within a short distance.  Even if the strict
    #      body boxes don't touch, power glyphs + their value labels (~3mm
    #      above the pin) visually collide when stacked; this is the exact
    #      "PWR_FLAG placed right above +5V on one wire" defect.
    for i in range(len(symbols)):
        for j in range(i + 1, len(symbols)):
            a, b = symbols[i], symbols[j]
            al, at, ar, ab = a.aabb(); bl, bt, br, bb = b.aabb()
            ow = min(ar, br) - max(al, bl)
            oh = min(ab, bb) - max(at, bt)
            if ow > 0 and oh > 0 and ow * oh > min_area:
                out.append({
                    "type": "symbol_vs_symbol",
                    "a": _box_aabb_dict("a", a),
                    "b": _box_aabb_dict("b", b),
                    "area_mm2": round(ow * oh, 3),
                })
            elif (abs(a.origin_x - b.origin_x) <= 3.0
                  and abs(a.origin_y - b.origin_y) <= 12.0):
                out.append({
                    "type": "stacked_power_symbols",
                    "a": _box_aabb_dict("a", a),
                    "b": _box_aabb_dict("b", b),
                    "area_mm2": 0.0,
                    "hint": "Power symbols stacked on the same x; offset one horizontally (>=3mm) so the wire doesn't cross the glyph",
                })

    # wire through symbol body (shrink box so the pin endpoint is excluded)
    for box in symbols:
        for (x1, y1, x2, y2) in wires:
            if segment_intersects_box(x1, y1, x2, y2, box, margin=0.4):
                out.append({
                    "type": "wire_through_symbol",
                    "a": _box_aabb_dict("a", box),
                    "b": {"kind": "wire", "label": f"({x1:.2f},{y1:.2f})-({x2:.2f},{y2:.2f})"},
                    "area_mm2": 0.0,
                })

    # visible text on a symbol body
    for box in symbols:
        for tb in text_boxes:
            # reuse overlap_area by treating both as generic boxes
            al, at, ar, ab = box.aabb(); bl, bt, br, bb = tb.aabb()
            ow = min(ar, br) - max(al, bl)
            oh = min(ab, bb) - max(at, bt)
            if ow > 0 and oh > 0 and ow * oh > min_area:
                out.append({
                    "type": "text_vs_symbol",
                    "a": _box_aabb_dict("a", tb),
                    "b": _box_aabb_dict("b", box),
                    "area_mm2": round(ow * oh, 3),
                })
    return out
