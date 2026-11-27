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


def component_body_box(reference: str, lib_id: str,
                       corners: List[Tuple[float, float]]) -> Optional[SymbolBox]:
    """Build a SymbolBox for ANY placed component from its graphic corners.

    ``corners`` are the symbol definition's graphic-shape bounding-box
    corners, already rotated/mirrored/translated into absolute schematic mm
    by the caller.  Unlike ``power_symbol_box`` (fixed glyph sizes), this
    covers ordinary parts — resistors, capacitors, diodes, connectors —
    whose bodies labels/fields were previously free to overlap undetected.
    """
    if not corners:
        return None
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    cx = (min(xs) + max(xs)) / 2.0
    cy = (min(ys) + max(ys)) / 2.0
    return SymbolBox(label=reference, lib_id=lib_id,
                     x=cx, y=cy, w=max(xs) - min(xs), h=max(ys) - min(ys))


def text_on_components(components: List[SymbolBox],
                       text_boxes: List[TextBox],
                       min_area: float = 0.05,
                       margin: float = 0.15) -> List[dict]:
    """Detect visible text/labels sitting on an ORDINARY component body.

    A field belonging to the component itself (``owner == reference``) is
    excluded: KiCad places ref/value next to the part by design.  Every other
    text item — a net label, a power symbol's value, or another part's field
    — overlapping the body is a real defect (e.g. MCU_HOLD across R5, a
    PWR_FLAG's value across a capacitor).  ``margin`` shrinks the body so
    text merely touching the outline is not flagged.
    """
    out: List[dict] = []
    for comp in components:
        cl, ct, cr, cb = comp.aabb()
        cl += margin; cr -= margin; ct += margin; cb -= margin
        if cl >= cr or ct >= cb:
            continue
        for tb in text_boxes:
            if tb.owner and tb.owner == comp.label:
                continue  # the part's own ref/value/footprint
            tl, tt, tr, tb_ = tb.aabb()
            ow = min(cr, tr) - max(cl, tl)
            oh = min(cb, tb_) - max(ct, tt)
            if ow > 0 and oh > 0 and ow * oh > min_area:
                out.append({
                    "type": "text_on_component",
                    "a": _box_aabb_dict("a", tb),
                    "b": _box_aabb_dict("b", comp),
                    "area_mm2": round(ow * oh, 3),
                    "hint": (f"{tb.label!r} sits on component {comp.label} body; "
                             "move the text/label or flip its direction"),
                })
    return out


def diagonal_wires(
    wires: List[Tuple[float, float, float, float]],
    tol: float = 0.01,
) -> List[dict]:
    """Flag non-orthogonal (diagonal) wire segments.

    KiCad schematics use only horizontal/vertical wires; diagonals look
    sloppy and are hard to route around symbols.  A wire is diagonal when
    both its x and y extents exceed ``tol``.
    """
    out: List[dict] = []
    for (x1, y1, x2, y2) in wires:
        if abs(x2 - x1) > tol and abs(y2 - y1) > tol:
            out.append({
                "type": "diagonal_wire",
                "a": {"kind": "wire", "label":
                      f"({x1:.2f},{y1:.2f})-({x2:.2f},{y2:.2f})"},
                "b": {"kind": "wire", "label": ""},
                "area_mm2": 0.0,
                "hint": ("Wire is diagonal; split into horizontal + vertical "
                         "segments (L-shape) routed around component bodies"),
            })
    return out


def orthogonal_waypoints(
    x1: float, y1: float, x2: float, y2: float,
    components: List[SymbolBox],
) -> List[Tuple[float, float]]:
    """Return waypoints for an orthogonal (Manhattan) route between two points.

    Tries: direct L (2 candidates), then a 3-segment dogleg offset outward.
    Each candidate is scored by how many component bodies any segment crosses
    or has a vertex inside; the cleanest route wins.  The first and last
    waypoint are always the exact endpoints.
    """
    ends = [(x1, y1), (x2, y2)]

    def seg_hits_body(ax, ay, bx, by, comp):
        cl, ct, cr, cb = comp.aabb()
        cl += 0.1; cr -= 0.1; ct += 0.1; cb -= 0.1
        if cl >= cr or ct >= cb:
            return False
        if segment_intersects_box(ax, ay, bx, by, comp, margin=0.2):
            return True
        for px, py in ((ax, ay), (bx, by)):
            if cl < px < cr and ct < py < cb:
                return True
        return False

    def score(pts):
        s = 0
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            for comp in components:
                if seg_hits_body(ax, ay, bx, by, comp):
                    s += 1
        return s

    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    candidates = [
        [ends[0], (x2, y1), ends[1]],            # H then V
        [ends[0], (x1, y2), ends[1]],            # V then H
        [ends[0], (mx, y1), (mx, y2), ends[1]],  # mid-H, mid-V
        [ends[0], (x1, my), (x2, my), ends[1]],  # mid-V, mid-H
    ]
    best = min(candidates, key=score)
    # collapse consecutive duplicate points
    cleaned = [best[0]]
    for p in best[1:]:
        if abs(p[0] - cleaned[-1][0]) > 1e-6 or abs(p[1] - cleaned[-1][1]) > 1e-6:
            cleaned.append(p)
    return cleaned


def connector_detour_waypoints(
    pin: Tuple[float, float],
    far: Tuple[float, float],
    body: SymbolBox,
    components: List[SymbolBox],
    grid: float = 1.27,
) -> List[Tuple[float, float]]:
    """Route a connector pin wire AROUND the connector body.

    ``orthogonal_waypoints`` cannot fix the classic "J2 backwards" case: the
    pin and the far end are on the same horizontal line, so every L candidate
    degenerates back into the straight line that pierces the symbol.  Here we
    force a 3-segment detour over or under (left/right for vertical wires) the
    offending body, then choose the candidate that crosses the fewest other
    bodies and is shortest.  Endpoints are unchanged, so connectivity is kept.
    """
    px, py = pin
    fx, fy = far
    cl, ct, cr, cb = body.aabb()

    def collapse(pts):
        out = [pts[0]]
        for p in pts[1:]:
            if abs(p[0] - out[-1][0]) > 1e-6 or abs(p[1] - out[-1][1]) > 1e-6:
                out.append(p)
        return out

    def hits(pts):
        n = 0
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            for comp in components:
                if segment_intersects_box(ax, ay, bx, by, comp, margin=0.2):
                    n += 1
                l, t, r, b = comp.aabb()
                l += 0.15; r -= 0.15; t += 0.15; b -= 0.15
                if l < r and t < b and l < ax < r and t < ay < b:
                    n += 1
        return n

    def length(pts):
        return sum(math.hypot(bx - ax, by - ay)
                   for (ax, ay), (bx, by) in zip(pts, pts[1:]))

    candidates = []
    if abs(py - fy) <= 0.6:
        # Two grid steps clear the connector's reference field, which is
        # usually drawn immediately above the body (one step is not enough).
        y_above = math.floor((ct - 2 * grid) / grid) * grid
        y_below = math.ceil((cb + 2 * grid) / grid) * grid
        for yd in (y_above, y_below):
            candidates.append(collapse([(px, py), (px, yd), (fx, yd), (fx, fy)]))
    elif abs(px - fx) <= 0.6:
        x_left = math.floor((cl - 2 * grid) / grid) * grid
        x_right = math.ceil((cr + 2 * grid) / grid) * grid
        for xd in (x_left, x_right):
            candidates.append(collapse([(px, py), (xd, py), (xd, fy), (fx, fy)]))
    else:
        candidates.append(orthogonal_waypoints(px, py, fx, fy, components))

    if not candidates:
        return [(px, py), (fx, fy)]
    return min(candidates, key=lambda pts: (hits(pts), round(length(pts), 3)))


def wire_endpoints_in_body(
    components: List[SymbolBox],
    pins_by_ref: dict,
    wires: List[Tuple[float, float, float, float]],
    tol_pin: float = 0.6,
    margin: float = 0.15,
) -> List[dict]:
    """Detect wire endpoints that terminate INSIDE a component body but are
    NOT on any of that component's pins — the "wire jammed into the symbol"
    defect (e.g. D5: a vertical wire from VOUT ends at the LED triangle's
    centre, x between A and K, on neither pin).

    A wire endpoint exactly on a real pin is fine (that is how wires attach).
    An endpoint inside the body outline but away from every pin is a wiring
    mistake: it looks like the wire pierces the glyph and may be dangling.

    ``pins_by_ref`` maps reference -> list of ``{'number','name','x_mm','y_mm'}``
    absolute pin coords (from ``get_pin_positions``).
    """
    out: List[dict] = []
    for (x1, y1, x2, y2) in wires:
        endpoints = ((x1, y1), (x2, y2))
        for ex, ey in endpoints:
            for comp in components:
                cl, ct, cr, cb = comp.aabb()
                cl += margin; cr -= margin; ct += margin; cb -= margin
                if not (cl < ex < cr and ct < ey < cb):
                    continue
                # is this endpoint on ANY pin of this component?
                pins = pins_by_ref.get(comp.label, [])
                nearest = None
                best = float("inf")
                for p in pins:
                    d = ((p["x_mm"] - ex) ** 2 + (p["y_mm"] - ey) ** 2) ** 0.5
                    if d < best:
                        best = d
                        nearest = p
                if best <= tol_pin:
                    continue  # endpoint is a legit pin connection
                out.append({
                    "type": "wire_endpoint_in_body",
                    "reference": comp.label,
                    "a": {"kind": "wire", "label":
                          f"({x1:.2f},{y1:.2f})-({x2:.2f},{y2:.2f})"},
                    "b": _box_aabb_dict("b", comp),
                    "endpoint": [round(ex, 2), round(ey, 2)],
                    "nearest_pin": (None if nearest is None else
                                    {"number": nearest["number"],
                                     "x_mm": nearest["x_mm"],
                                     "y_mm": nearest["y_mm"]}),
                    "distance_mm": round(best, 2),
                    "area_mm2": 0.0,
                    "hint": (f"Wire endpoint ({ex:.2f},{ey:.2f}) is inside "
                             f"{comp.label} body but on no pin; snap it to a "
                             "real pin or reroute the wire around the symbol"),
                })
    return out


def connector_orientation_issues(
    components: List[SymbolBox],
    pins_by_ref: dict,
    wires: List[Tuple[float, float, float, float]],
    min_cross_mm: float = 1.0,
) -> List[dict]:
    """Detect connectors whose pins face INTO the wire, so the wire crosses
    the symbol body — the "connector drawn backwards" defect (e.g. J2: pins
    on the left, but the cable wire runs right through the body to the right).

    ``components`` are ordinary component bodies; ``pins_by_ref`` maps
    ``reference -> [{'number','x_mm','y_mm'}, ...]`` (absolute coords, from
    ``get_pin_positions``); ``wires`` are ``(x1,y1,x2,y2)`` in mm.

    For each connector (reference starting with J/P, or ``Connector_*`` lib),
    a wire that starts AT a pin and then continues THROUGH the body to exit
    the opposite side is a orientation error: the symbol should be rotated
    180 deg so the pins face the incoming wire.  We report the wire, the pin
    it attaches to, the body, and a suggested rotation.
    """
    out: List[dict] = []
    for comp in components:
        ref = comp.label
        lib = (comp.lib_id or "").lower()
        if not (ref.startswith(("J", "P")) or "connector" in lib):
            continue
        pins = pins_by_ref.get(ref, [])
        if not pins:
            continue
        cl, ct, cr, cb = comp.aabb()
        for (x1, y1, x2, y2) in wires:
            for pin in pins:
                px, py = pin["x_mm"], pin["y_mm"]
                # wire endpoint must be at this pin
                d1 = ((x1 - px) ** 2 + (y1 - py) ** 2) ** 0.5
                d2 = ((x2 - px) ** 2 + (y2 - py) ** 2) ** 0.5
                if min(d1, d2) > 0.6:
                    continue
                # other end of the wire
                ox, oy = (x2, y2) if d1 <= d2 else (x1, y1)
                # does the wire travel from the pin INTO/across the body?
                # pin should be on/near a body edge; if the far end is deep
                # inside or beyond the opposite edge, it is crossing.
                inside = (min(cl, cr) + min_cross_mm <= ox <= max(cl, cr) - min_cross_mm
                          and min(ct, cb) + min_cross_mm <= oy <= max(ct, cb) - min_cross_mm)
                # also detect the wire passing fully THROUGH: pin on one side,
                # far end outside the opposite side
                pin_left = px < (cl + cr) / 2
                far_right = ox > (cl + cr) / 2
                through = pin_left and far_right and abs(oy - py) < 1.0
                if inside or through:
                    out.append({
                        "type": "connector_backwards",
                        "reference": ref,
                        "lib_id": comp.lib_id,
                        "pin": pin["number"],
                        "a": _box_aabb_dict("a", comp),
                        "b": {"kind": "wire", "label":
                              f"({x1:.2f},{y1:.2f})-({x2:.2f},{y2:.2f})"},
                        "area_mm2": 0.0,
                        "hint": (f"{ref} pins face into the wire; the wire crosses "
                                 "the symbol body. This is a VISUAL-only warning "
                                 "when the pins are already connected (check "
                                 "sch_get_netlist first). Preferred fix: "
                                 "sch_fix_connector_backwards reroutes the wire "
                                 "around the body with both endpoints unchanged. "
                                 "Re-orienting an already-wired connector is risky: "
                                 "rotation moves pins, and MIRRORING breaks "
                                 "KiCad's pin->wire mapping."),
                        "suggested_rotation": 180,
                    })
                    break  # one report per connector is enough
    return out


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
