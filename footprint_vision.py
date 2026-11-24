"""Deterministic geometry extraction for KiCad footprint dimension drawings.

The AI is good at reading printed dimension labels, but it is *not* deterministic:
the same image can produce different pad counts and pitches on every call.
This module derives the geometry (pad count, arrangement, pitch, body outline)
from the image pixels themselves.  The AI is only used afterwards to calibrate
millimetre scale from a handful of scalar labels.

Only the Python standard library is required.  Pillow is used when available;
otherwise wxPython (already a plugin dependency) decodes the PNG.
"""

import base64
import io
import statistics

__all__ = ["VisionResult", "PadRect", "analyze_pixels"]


class PadRect:
    """A pad rectangle in image pixels."""

    __slots__ = ("x1", "y1", "x2", "y2", "side")

    def __init__(self, x1, y1, x2, y2, side=""):
        self.x1, self.y1, self.x2, self.y2 = x1, y1, x2, y2
        self.side = side

    @property
    def cx(self):
        return (self.x1 + self.x2) / 2.0

    @property
    def cy(self):
        return (self.y1 + self.y2) / 2.0

    @property
    def w(self):
        # Edge-to-edge distance: outlines are inclusive of both pixel ends,
        # so subtracting one avoids inflating the mm scale by ~2.5%.
        return self.x2 - self.x1

    @property
    def h(self):
        return self.y2 - self.y1

    def as_dict(self):
        return {
            "x1": self.x1, "y1": self.y1, "x2": self.x2, "y2": self.y2,
            "cx": self.cx, "cy": self.cy, "w": self.w, "h": self.h,
            "side": self.side,
        }


class VisionResult:
    """Pixel-space geometry produced by :func:`analyze_pixels`."""

    def __init__(self, pads, groups, pitch_px, body_px, confidence, warnings):
        self.pads = pads                  # list[PadRect]
        self.groups = groups              # {side: [PadRect]}
        self.pitch_px = pitch_px          # median pad centre pitch, pixels
        self.body_px = body_px            # (left, top, right, bottom)
        self.confidence = confidence      # 0..1
        self.warnings = warnings          # list[str]

    def ok(self):
        return bool(self.pads) and self.pitch_px > 0 and self.confidence >= 0.3


# ---------------------------------------------------------------------------
# Image decoding / thresholding (pure Python, no numpy requirement)
# ---------------------------------------------------------------------------

def _decode_gray(image_b64):
    """Return (width, height, flat list of 0..255 grey values)."""
    raw = base64.b64decode(image_b64)
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw)).convert("L")
        w, h = im.size
        return w, h, list(im.getdata())
    except Exception:
        pass

    import wx
    img = wx.Image(io.BytesIO(raw)).ConvertToGreyscale()
    w, h = img.GetWidth(), img.GetHeight()
    data = img.GetData()
    # wx ImageData is RGB bytes; every channel is identical after greyscale.
    return w, h, [data[i * 3] for i in range(w * h)]


def _threshold(pixels):
    """Otsu threshold, clamped to a range sensible for line drawings."""
    hist = [0] * 256
    for v in pixels:
        hist[v] += 1
    total = len(pixels)
    if not total:
        return 170
    sum_all = sum(i * n for i, n in enumerate(hist))
    wb = sb = 0
    best_t, best_v = 170, -1
    for t in range(256):
        wb += hist[t]
        sb += t * hist[t]
        if wb == 0:
            continue
        wf = total - wb
        if wf == 0:
            break
        mb = sb / wb
        mf = (sum_all - sb) / wf
        var = wb * wf * (mb - mf) ** 2
        if var > best_v:
            best_v, best_t = var, t
    return max(100, min(220, best_t))


def _dark_mask(w, h, pixels, threshold):
    return bytearray(1 if v < threshold else 0 for v in pixels)


# ---------------------------------------------------------------------------
# Rectangle detection
# ---------------------------------------------------------------------------

def _horizontal_runs(mask, w, h, min_len=8, max_len=200):
    """Rows containing short dark runs: {y: [(x1, x2), ...]}."""
    rows = {}
    for y in range(h):
        base = y * w
        runs = []
        start = None
        for x in range(w + 1):
            dark = x < w and mask[base + x]
            if dark and start is None:
                start = x
            elif not dark and start is not None:
                length = x - start
                if min_len <= length <= max_len:
                    runs.append([start, x - 1])
                start = None
        # A dimension line/arrow crossing a pad can split one edge into two
        # short runs. Bridge gaps of a few pixels before matching edges.
        merged = []
        for run in runs:
            if merged and run[0] - merged[-1][1] <= 5:
                merged[-1][1] = run[1]
            else:
                merged.append(run)
        merged = [tuple(r) for r in merged if r[1] - r[0] + 1 >= min_len]
        if merged:
            rows[y] = merged
    return rows


def _column_dark_fraction(mask, w, x, y1, y2, radius=1):
    """Strongest dark-column fraction around x (anti-aliasing shifts edges)."""
    best = 0.0
    for xx in range(max(0, x - radius), min(w, x + radius + 1)):
        dark = sum(mask[yy * w + xx] for yy in range(y1, y2 + 1))
        best = max(best, dark / (y2 - y1 + 1))
    return best


def _detect_rectangles_vertical(mask, w, h, min_len=6, max_len=120):
    """Detect rectangles via their vertical edges.

    Some datasheet drawings render the horizontal edges of a pad row as one
    continuous grey line (anti-aliasing bridges the gaps), which defeats the
    horizontal-run matcher. Vertical edges stay separate, so pair those.
    """
    cols = {}
    for x in range(w):
        runs = []
        start = None
        for y in range(h + 1):
            dark = y < h and mask[y * w + x]
            if dark and start is None:
                start = y
            elif not dark and start is not None:
                if min_len <= y - start <= max_len:
                    runs.append((start, y - 1))
                start = None
        if runs:
            cols[x] = runs

    edges = []
    for x in sorted(cols):
        for y1, y2 in cols[x]:
            target = None
            for e in edges:
                if abs(e[0] - y1) <= 3 and abs(e[1] - y2) <= 3 and 0 <= x - e[3] <= 3:
                    target = e
                    break
            if target is None:
                edges.append([y1, y2, x, x])
            else:
                target[3] = x
    # [y1, y2, x1, x2] -> keep span and centre x
    edges = [(e[0], e[1], (e[2] + e[3]) / 2.0) for e in edges]

    # Group edges by vertical span, then pair only *adjacent* edges. Pairing
    # arbitrary edges in a row would create huge false rectangles spanning
    # several pads (their horizontal borders form one continuous line).
    spans = []
    for y1, y2, xc in edges:
        target = None
        for s in spans:
            if abs(s[0] - y1) <= 3 and abs(s[1] - y2) <= 3:
                target = s
                break
        if target is None:
            spans.append([y1, y2, [(xc, y1, y2)]])
        else:
            target[2].append((xc, y1, y2))

    rects = []
    for y1, y2, items in spans:
        items.sort()
        # A dimension witness line can run through the middle of a pad and
        # split its vertical-edge group into three. Prefer the outer pair
        # (the real pad edges) over the two half-width pairs.
        pairs = []
        i = 0
        while i < len(items) - 1:
            if i < len(items) - 2:
                a, mid, b = items[i], items[i + 1], items[i + 2]
                if abs(mid[0] - (a[0] + b[0]) / 2.0) <= 3:
                    pairs.append((a, b))
                    i += 3
                    continue
            pairs.append((items[i], items[i + 1]))
            i += 1
        for (xa, y1a, y2a), (xb, y1b, y2b) in pairs:
            gap = xb - xa
            if not (8 <= gap <= 200):
                continue
            xl, xr = xa, xb
            top, bot = min(y1a, y1b), max(y2a, y2b)
            def _border_fraction(y):
                best = 0.0
                for yy in (y - 1, y, y + 1):
                    if 0 <= yy < h:
                        base = yy * w
                        cells = int(xr) - int(xl) + 1
                        dark = sum(mask[base + x] for x in range(int(xl), int(xr) + 1))
                        best = max(best, dark / cells if cells else 0.0)
                return best
            if _border_fraction(top) < 0.35 or _border_fraction(bot) < 0.35:
                continue
            inner_dark = 0
            inner_cells = 0
            for yy in range(top + 2, max(top + 2, bot - 1)):
                base = yy * w
                for xx in range(int(xl) + 2, max(int(xl) + 2, int(xr) - 1)):
                    inner_cells += 1
                    inner_dark += mask[base + xx]
            if inner_cells and inner_dark / inner_cells > 0.2:
                continue
            rects.append(PadRect(int(round(xl)), top, int(round(xr)), bot))
    return rects


def _detect_rectangles(mask, w, h):
    """Detect axis-aligned outlined rectangles (pads) in the drawing."""
    rows = _horizontal_runs(mask, w, h)
    groups = {}
    for y, runs in rows.items():
        for x1, x2 in runs:
            # 6-pixel quantisation tolerates dimension lines that extend one
            # edge of a pad beyond the other (common in datasheet drawings).
            key = (x1 // 6, x2 // 6)
            groups.setdefault(key, []).append((y, x1, x2))

    rects = []
    for items in groups.values():
        items.sort()
        for i in range(len(items) - 1):
            y1, xa, xb = items[i]
            y2, xa2, xb2 = items[i + 1]
            gap = y2 - y1
            if not (6 <= gap <= 120):
                continue
            if abs(xa - xa2) > 8 or abs(xb - xb2) > 6:
                continue
            # Dimension lines often extend one horizontal edge far beyond the
            # pad. Find the real vertical edges from the dark columns inside
            # the overlap instead of trusting the run endpoints.
            lo, hi = max(xa, xa2), min(xb, xb2)
            if hi - lo < 10:
                continue
            strong = [x for x in range(max(0, lo - 2), min(w, hi + 3))
                      if _column_dark_fraction(mask, w, x, y1, y2) >= 0.7]
            best = None
            for li, xl in enumerate(strong):
                for xr in strong[li + 1:]:
                    if xr - xl < 10:
                        continue
                    inner_dark = 0
                    inner_cells = 0
                    for yy in range(y1 + 2, max(y1 + 2, y2 - 1)):
                        base = yy * w
                        for xx in range(xl + 2, max(xl + 2, xr - 1)):
                            inner_cells += 1
                            inner_dark += mask[base + xx]
                    if inner_cells and inner_dark / inner_cells > 0.2:
                        continue
                    if best is None or (xr - xl) > (best[1] - best[0]):
                        best = (xl, xr)
            if best is None:
                continue
            x1, x2 = best
            rects.append(PadRect(x1, y1, x2, y2))

    # Some drawings merge horizontal pad edges into one long line; recover
    # those pads by pairing vertical edges as well.
    rects += _detect_rectangles_vertical(mask, w, h)

    # Filter implausible shapes *before* deduplication: one long false
    # rectangle spanning a whole pad row would otherwise suppress all of the
    # real small pads underneath it.
    # A corner pad whose edge is crossed by a dimension witness line can be
    # measured much narrower than its neighbours (e.g. 12 px wide vs 14 px),
    # pushing its aspect past the usual 3.7 limit. Allow up to 4.5 so the
    # first/last pad of a dense row is not silently dropped (e.g. the 19-pad
    # top/bottom rows of the 20x27.5 package); the dedup and row-clustering
    # steps still reject stray dimension fragments.
    max_aspect = 4.5
    candidates = []
    for r in rects:
        aspect = r.w / r.h
        if not (1.35 <= aspect <= max_aspect
                or 1 / max_aspect <= aspect <= 1 / 1.35):
            continue
        if r.w * r.h < 150:
            continue
        candidates.append(r)

    # Dedupe overlapping detections, keeping the largest (full pad) in each
    # cluster; dimension lines can create narrow fragments of the same pad.
    unique = []
    for r in sorted(candidates, key=lambda p: -(p.w * p.h)):
        duplicate = False
        for u in unique:
            ix = max(0, min(r.x2, u.x2) - max(r.x1, u.x1) + 1)
            iy = max(0, min(r.y2, u.y2) - max(r.y1, u.y1) + 1)
            inter = ix * iy
            smaller = min(r.w * r.h, u.w * u.h)
            if smaller and inter / smaller > 0.6:
                duplicate = True
                break
        if not duplicate:
            unique.append(r)
    return unique


# ---------------------------------------------------------------------------
# Grouping / geometry
# ---------------------------------------------------------------------------

def _cluster_pads(pads, axis, tol=6.0):
    """Group pads whose centre coordinate on *axis* is nearly identical."""
    groups = []
    for r in sorted(pads, key=lambda p: (p.cx if axis == "x" else p.cy)):
        v = r.cx if axis == "x" else r.cy
        target = None
        for group in groups:
            if abs(v - group[0]) <= tol:
                target = group
                break
        if target is None:
            groups.append([v, [r]])
        else:
            target[1].append(r)
            target[0] = sum(p.cx if axis == "x" else p.cy for p in target[1]) / len(target[1])
    return groups


def _median_pitch(members, axis):
    coords = sorted(p.cx if axis == "x" else p.cy for p in members)
    diffs = [b - a for a, b in zip(coords, coords[1:]) if b - a >= 3]
    if not diffs:
        return 0.0
    med = statistics.median(diffs)
    good = [d for d in diffs if abs(d - med) <= med * 0.2]
    return statistics.median(good) if good else med


def _find_top_reference(mask, w, h, left_x, right_x, max_y):
    """Find a long horizontal line spanning the pad columns (body top edge)."""
    min_len = max(40, int((right_x - left_x) * 0.75))
    for y in range(0, max(1, int(max_y))):
        base = y * w
        start = None
        best = (0, 0, 0)
        for x in range(w + 1):
            dark = x < w and mask[base + x]
            if dark and start is None:
                start = x
            elif not dark and start is not None:
                if x - start > best[0]:
                    best = (x - start, start, x - 1)
                start = None
        length, x1, x2 = best
        if length >= min_len and x1 <= left_x + 8 and x2 >= right_x - 8:
            return float(y)
    return None


def analyze_pixels(image_b64):
    """Extract deterministic pad geometry from a base64-encoded drawing."""
    warnings = []
    w, h, pixels = _decode_gray(image_b64)
    if w < 100 or h < 100:
        return VisionResult([], {}, 0.0, (0, 0, 0, 0), 0.0, ["图片太小，无法进行像素几何分析"])

    threshold = _threshold(pixels)
    mask = _dark_mask(w, h, pixels, threshold)
    pads = _detect_rectangles(mask, w, h)
    if len(pads) < 3:
        return VisionResult([], {}, 0.0, (0, 0, 0, 0), 0.0,
                            ["像素分析未找到足够的焊盘矩形，已退回 AI 结果"])

    # Edge columns are detected first. Remaining pads are then grouped into
    # edge rows; anything left over is a central (thermal) pad. Doing it in
    # this order prevents a central pad at the same height as a side pad from
    # being mistaken for a top/bottom pad.
    col_groups = [(c, m) for c, m in _cluster_pads(pads, "x") if len(m) >= 3]
    for r in pads:
        if any(abs(r.cx - c) <= 6 for c, _ in col_groups):
            r.side = "left" if r.cx < w / 2.0 else "right"
        else:
            r.side = ""

    remaining = [r for r in pads if not r.side]
    row_groups = [(c, m) for c, m in _cluster_pads(remaining, "y") if len(m) >= 3]
    for r in remaining:
        if any(abs(r.cy - c) <= 6 for c, _ in row_groups):
            r.side = "top" if r.cy < h / 2.0 else "bottom"
        else:
            r.side = "center"

    groups = {}
    for side in ("left", "right", "top", "bottom", "center"):
        members = [r for r in pads if r.side == side]
        if members:
            groups[side] = members

    # A central thermal pad is markedly larger than perimeter pads. Small
    # leftover rectangles are dimension text digits, not pads.
    edge_areas = [r.w * r.h for side in ("left", "right", "top", "bottom")
                  for r in groups.get(side, [])]
    if edge_areas and groups.get("center"):
        min_area = statistics.median(edge_areas) * 1.5
        groups["center"] = [r for r in groups["center"] if r.w * r.h >= min_area]
        if not groups["center"]:
            del groups["center"]
        for r in pads:
            if r.side == "center" and r not in groups.get("center", []):
                r.side = ""

    pitches = []
    for side, members in groups.items():
        if side == "center" or len(members) < 2:
            continue
        axis = "y" if side in ("left", "right") else "x"
        p = _median_pitch(members, axis)
        if p > 0:
            pitches.append(p)
    if not pitches:
        return VisionResult([], {}, 0.0, (0, 0, 0, 0), 0.0,
                            ["无法确定焊盘节距，已退回 AI 结果"])
    pitch_px = statistics.median(pitches)
    spread = max(pitches) - min(pitches)
    if spread > pitch_px * 0.2:
        warnings.append(f"各边节距在图像中不一致（{spread:.1f}px），已取中位数")

    # Body outline: left/right pad centre columns and the top reference line.
    col_centres = sorted(c for c, _ in col_groups)
    if len(col_centres) >= 2:
        left_x, right_x = col_centres[0], col_centres[-1]
    else:
        xs = [r.cx for r in pads]
        left_x, right_x = min(xs), max(xs)
        warnings.append("未检出两侧焊盘列，本体宽度按焊盘中心跨度估算")

    bottom_rows = sorted(c for c, m in row_groups if m[0].side == "bottom")
    top_rows = sorted(c for c, m in row_groups if m[0].side == "top")
    top_ref = _find_top_reference(mask, w, h, left_x, right_x, min(r.cy for r in pads) - 10)
    if top_rows:
        top_y = top_rows[-1]
    elif top_ref is not None:
        top_y = top_ref
    else:
        top_y = min(r.cy for r in pads) - pitch_px
        warnings.append("未检出本体上边参考线，本体高度按节距估算")
    bottom_y = bottom_rows[-1] if bottom_rows else max(r.cy for r in pads) + pitch_px
    body_px = (float(left_x), float(top_y), float(right_x), float(bottom_y))
    if groups.get("center"):
        bl, bt, br, bb = body_px
        kept = [r for r in groups["center"]
                if bl - 3 <= r.cx <= br + 3 and bt - 3 <= r.cy <= bb + 3]
        dropped = [r for r in groups["center"] if r not in kept]
        groups["center"] = kept
        if not kept:
            del groups["center"]
        for r in dropped:
            r.side = ""

    if body_px[3] <= body_px[1] or body_px[2] <= body_px[0]:
        return VisionResult([], {}, 0.0, body_px, 0.0, ["图像几何不合理，已退回 AI 结果"])

    confidence = 1.0
    if not col_groups or not row_groups:
        confidence = 0.6
    if spread > pitch_px * 0.1:
        confidence -= 0.2
    if top_ref is None and not top_rows:
        confidence -= 0.2
    if len(pads) < 8:
        confidence -= 0.2

    return VisionResult(pads, groups, pitch_px, body_px,
                        max(0.0, min(1.0, confidence)), warnings)
