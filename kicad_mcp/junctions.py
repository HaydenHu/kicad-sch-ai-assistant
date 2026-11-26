"""Schematic junction (T-connection) detection helpers (pure geometry, no IPC).

A recurring defect: wires are drawn so that they MEET (three wire ends at one
point, or a wire tapping the middle of another) but the junction dot is
forgotten.  KiCad then renders the wires as electrically disconnected.  The
dot cannot be added reliably while wires are still being drawn (KiCad drops a
junction whose support is incomplete on save), so it must be added as a
final pass once ALL wires exist.

This module finds every such site from wire geometry alone, so the caller can
check and fix it on the first drawing pass instead of spotting it by eye later.

Used by ``SchematicBridge.check_junctions`` / ``auto_fix_junctions`` and by the
``sch_check_junctions`` / ``sch_auto_fix_junctions`` MCP tools.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence, Tuple


# Coordinates in KiCad are on a 1.27 mm grid; this only absorbs float noise.
TOL_MM = 0.02

Wire = Tuple[float, float, float, float]  # (x1, y1, x2, y2) in mm


@dataclass
class MissingJunction:
    """One wire junction point that needs a dot but does not have one."""

    x: float
    y: float
    endpoint_count: int      # wire ends at this point (pin count is separate)
    through_count: int       # wires passing THROUGH this point (need splitting)
    degree: int              # endpoints + pins + 2 * through_count
    split_wires: List[int]   # indices into the wires list of the through wires
    pin_count: int = 0

    def as_dict(self) -> dict:
        return {
            "x": round(self.x, 3),
            "y": round(self.y, 3),
            "endpoints": self.endpoint_count,
            "pins": self.pin_count,
            "through": self.through_count,
            "degree": self.degree,
            "split_wires": list(self.split_wires),
            "hint": (
                "T-connection has no junction dot; add junction after all "
                "wires exist (split through wires at the tap point first)"
            ),
        }


def _close(a: float, b: float, tol: float = TOL_MM) -> bool:
    return abs(a - b) <= tol


def _point_on_segment(px: float, py: float, w: Wire,
                      tol: float = TOL_MM) -> bool:
    """True when (px,py) lies strictly INSIDE segment w (not on its ends)."""
    x1, y1, x2, y2 = w
    dx, dy = x2 - x1, y2 - y1
    length2 = dx * dx + dy * dy
    if length2 < 1e-12:
        return False
    # perpendicular distance to the infinite line
    cross = abs((px - x1) * dy - (py - y1) * dx)
    if cross > tol * (length2 ** 0.5):
        return False
    # strictly between the endpoints: t in (0,1)
    t = ((px - x1) * dx + (py - y1) * dy) / length2
    return tol < t < 1.0 - tol


def _endpoint_at(px: float, py: float, w: Wire,
                 tol: float = TOL_MM) -> bool:
    x1, y1, x2, y2 = w
    return ((_close(px, x1, tol) and _close(py, y1, tol)) or
            (_close(px, x2, tol) and _close(py, y2, tol)))


def _cluster_endpoints(wires: Sequence[Wire], tol: float = TOL_MM):
    """Group coincident wire endpoints; yield (x, y, multiplicity)."""
    clusters: List[List[float]] = []
    for x1, y1, x2, y2 in wires:
        for pt in ((x1, y1), (x2, y2)):
            for c in clusters:
                if _close(c[0], pt[0], tol) and _close(c[1], pt[1], tol):
                    c.append(pt[0]); c.append(pt[1])
                    break
            else:
                clusters.append([pt[0], pt[1]])
    return [(c[0], c[1], len(c) // 2) for c in clusters]


def find_missing_junctions(
    wires: Sequence[Wire],
    existing: Sequence[Tuple[float, float]],
    tol: float = TOL_MM,
    pin_positions: Sequence[Tuple[float, float]] = (),
) -> List[MissingJunction]:
    """Find every point where wires join without a junction dot.

    A junction is required when TWO OR MORE WIRE ENDS meet at a point (either
    coincident ends, or an end landing on the middle of another wire).  That is
    the exact defect the user sees: e.g. a horizontal wire end + a vertical
    wire end + a +5V pin at (76.2, 63.5) — two ends, no dot -> floating T.

    Component pins are deliberately NOT counted toward the threshold.  KiCad
    auto-connects a pin that overlaps a wire, and does NOT draw a dot for a pin
    tapping a continuous wire (verified: ERC clean with such geometry). Counting
    pins produced false positives on symbol pins sitting mid-wire.

    Likewise a pure crossing (two wires passing through, no end) is NOT
    reported — KiCad's default "crossing without connection" is legitimate.

    ``split_wires`` lists the indices of pass-through wires that must be cut
    at the point before the junction is added, otherwise KiCad will not see
    shared endpoints and the dot will be dropped on save.
    """
    out: List[MissingJunction] = []
    seen: List[Tuple[float, float]] = []

    # Candidate sites = wire endpoint clusters AND pin positions (a pin can
    # sit where wires merely pass through, still forming a T).
    candidates = [(px, py) for px, py, _ in _cluster_endpoints(wires, tol)]
    for px, py in pin_positions:
        if not any(_close(px, cx, tol) and _close(py, cy, tol)
                   for cx, cy in candidates):
            candidates.append((px, py))

    for px, py in candidates:
        if any(_close(px, ex, tol) and _close(py, ey, tol)
               for ex, ey in existing):
            continue

        ends = 0
        through: List[int] = []
        for i, w in enumerate(wires):
            if _endpoint_at(px, py, w, tol):
                ends += 1
            elif _point_on_segment(px, py, w, tol):
                through.append(i)
        pins = sum(1 for ax, ay in pin_positions
                   if _close(px, ax, tol) and _close(py, ay, tol))

        # A junction is needed only when 3+ connection items meet: wire ends
        # plus component pins.  Two wire ends joined in a line need NO dot
        # (KiCad connects them); a pin mid-wire connects automatically.
        # A through wire contributes 2 branches only when other items also sit
        # on it, i.e. total >= 3.
        degree = ends + pins + 2 * len(through)
        if (ends + pins) >= 3:
            if any(_close(px, sx, tol) and _close(py, sy, tol)
                   for sx, sy in seen):
                continue
            seen.append((px, py))
            out.append(MissingJunction(
                x=px, y=py, endpoint_count=ends, pin_count=pins,
                through_count=len(through), degree=degree,
                split_wires=through,
            ))

    out.sort(key=lambda m: (m.y, m.x))
    return out


def dangling_wire_ends(
    wires: Sequence[Wire],
    junctions: Sequence[Tuple[float, float]],
    pin_positions: Sequence[Tuple[float, float]],
    label_positions: Sequence[Tuple[float, float]],
    tol: float = TOL_MM,
) -> List[Tuple[float, float]]:
    """Wire ends that touch nothing else (another end, a junction/pin/label).

    Reported separately from missing junctions: a lone wire end is rendered by
    KiCad as the small empty square the user sees as "unconnected stub".
    """
    anchors = list(junctions) + list(pin_positions) + list(label_positions)
    ends: List[Tuple[float, float]] = []
    for w in wires:
        for pt in ((w[0], w[1]), (w[2], w[3])):
            px, py = pt
            # another wire end at the same point?
            touches = sum(1 for w2 in wires if _endpoint_at(px, py, w2, tol))
            if touches >= 2:
                continue
            if any(_close(px, ax, tol) and _close(py, ay, tol)
                   for ax, ay in anchors):
                continue
            ends.append((round(px, 3), round(py, 3)))
    # de-duplicate
    unique: List[Tuple[float, float]] = []
    for pt in ends:
        if pt not in unique:
            unique.append(pt)
    return unique
