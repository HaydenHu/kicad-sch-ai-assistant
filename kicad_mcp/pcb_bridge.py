"""Bridge to the KiCad 11/10.99 PCB (pcbnew) IPC API.

Mirrors :class:`kicad_mcp.bridge.SchematicBridge` but for ``.kicad_pcb``
documents.  Every operation goes through KiCad's official IPC API via the
vendored ``kipy`` -- no S-expression file generation or parsing.

Two modes, identical semantics to the schematic bridge:

``mode="gui"``
    Attach to the running pcbnew window's own IPC server.  Every footprint,
    track, via and graphic is drawn live on screen.  Requires pcbnew to be
    open with the target board.

``mode="headless"``
    Start a private ``kicad-cli api-server`` subprocess (no window).

KiCad 10 has no PCB IPC API, so this bridge refuses to start there.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_VENDOR = os.path.join(_HERE, "_vendor")
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

from kipy.geometry import Angle, Vector2  # noqa: E402
from kipy.board_types import (  # noqa: E402
    BoardSegment,
    BoardText,
    FootprintInstance,
    Net,
    Track,
    Via,
)
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402
from kipy.proto.common.types import DocumentType  # noqa: E402
from kipy.proto.common.types import library_types_pb2 as LibraryType  # noqa: E402

from .bridge import IpcUnavailable, SchematicBridge  # noqa: E402


def _mm(value: float) -> int:
    return int(round(float(value) * 1_000_000))


def _vec(x: float, y: float) -> Vector2:
    return Vector2.from_xy(_mm(x), _mm(y))


def _id(item) -> str:
    """Return a clean KIID string (kipy's KIID.__str__ prints the whole proto)."""
    try:
        return str(item.id.value)
    except Exception:
        return str(item.id)


_LAYER_ALIASES = {
    "f.cu": BoardLayer.BL_F_Cu,
    "b.cu": BoardLayer.BL_B_Cu,
    "f.silkscreen": BoardLayer.BL_F_SilkS,
    "f.silks": BoardLayer.BL_F_SilkS,
    "b.silkscreen": BoardLayer.BL_B_SilkS,
    "b.silks": BoardLayer.BL_B_SilkS,
    "f.courtyard": BoardLayer.BL_F_CrtYd,
    "b.courtyard": BoardLayer.BL_B_CrtYd,
    "f.mask": BoardLayer.BL_F_Mask,
    "b.mask": BoardLayer.BL_B_Mask,
    "edge.cuts": BoardLayer.BL_Edge_Cuts,
    "f.adhesive": BoardLayer.BL_F_Adhes,
    "b.adhesive": BoardLayer.BL_B_Adhes,
    "cmts.user": BoardLayer.BL_Cmts_User,
    "dwgs.user": BoardLayer.BL_Dwgs_User,
}


def _layer(value: Any) -> int:
    """Resolve a layer name ('F.Cu', 'Edge.Cuts') or numeric enum value."""
    if isinstance(value, int):
        return value
    key = str(value).strip().lower()
    if key in _LAYER_ALIASES:
        return _LAYER_ALIASES[key]
    enum_name = "BL_" + key.replace(".", "_").replace("-", "_")
    if hasattr(BoardLayer, enum_name):
        return getattr(BoardLayer, enum_name)
    try:
        return BoardLayer.Value(enum_name)
    except ValueError as exc:
        raise ValueError(f"Unknown PCB layer {value!r}") from exc


class BoardBridge(SchematicBridge):
    """Stateful bridge for PCB documents (subclasses the connection manager)."""

    def open(self, path: str, create: bool = True) -> Dict[str, Any]:
        path = os.path.abspath(path)
        self.close()

        if self.mode == "gui":
            k = self._connect_gui()
            try:
                docs = list(k.get_open_documents(DocumentType.DOCTYPE_PCB))
            except Exception as exc:
                raise RuntimeError(
                    "pcbnew IPC has no document handler. Open the board in the "
                    "pcbnew GUI first (eeschema alone cannot serve PCB edits), "
                    f"then retry. Original error: {exc}"
                ) from exc
            if not docs:
                raise RuntimeError(
                    "No board is open in the pcbnew GUI. Open " + path + " in pcbnew first."
                )
            target = os.path.splitext(os.path.basename(path))[0]
            matches = []
            for d in docs:
                try:
                    proj_dir, proj_name = d.project.path, d.project.name
                except Exception:
                    proj_dir, proj_name = "", ""
                if (os.path.normcase(os.path.abspath(proj_dir))
                        == os.path.normcase(os.path.abspath(os.path.dirname(path)))
                        and proj_name == target):
                    matches.append(d)
            if not matches:
                raise RuntimeError(
                    f"The pcbnew GUI has a different board open. Open {path} there first."
                )
            self._doc = matches[0]
            self._board = k.get_board()
            self._path = path
            self._owns_doc = False
            return {"path": path, "created": False, "mode": "gui"}

        is_new = create and not os.path.exists(path)
        k = self._start_server(file_path=None if is_new else path)
        if is_new:
            self._doc = k.create_document(path, DocumentType.DOCTYPE_PCB)
        else:
            # A freshly started api-server sometimes reports "no handler for
            # GetOpenDocuments" before its document handler is ready.  The
            # server is single-document, so get_board() is sufficient here.
            self._doc = None
            try:
                docs = list(k.get_open_documents(DocumentType.DOCTYPE_PCB))
                if docs:
                    self._doc = docs[0]
            except Exception:
                pass
            if self._doc is None:
                try:
                    self._board = k.get_board()
                    self._doc = self._board.document
                except Exception as exc:
                    raise RuntimeError(f"No board loaded from {path}") from exc
        if getattr(self, "_board", None) is None:
            self._board = k.get_board()
        self._path = path
        self._owns_doc = is_new
        return {"path": path, "created": is_new, "mode": "headless"}

    def _brd(self):
        board = getattr(self, "_board", None)
        if board is None:
            raise RuntimeError("No PCB open; call open() first")
        return board

    # ---------------------------------------------------------------- libraries
    def _ensure_fp_libs(self):
        if getattr(self, "_loaded_fp_libs", False):
            return
        if self.mode == "headless":
            k = self._ensure_kicad()
            try:
                k.load_all_libraries(LibraryType.LT_FOOTPRINT)
            except Exception:
                pass
            ready = False
            try:
                k.wait_for_libraries(LibraryType.LT_FOOTPRINT, timeout_s=60.0)
                ready = True
            except Exception:
                pass
            if not ready:
                # A busy IPC server can drop the connection mid-handshake; do
                # not turn a transient probing failure into a hard error.  The
                # placement RPC will report a missing library clearly if the
                # libraries really are unavailable.
                try:
                    ready = bool(k.get_library_items(LibraryType.LT_FOOTPRINT, ()))
                except Exception:
                    ready = False
        self._loaded_fp_libs = True

    def list_footprints(self, nickname: str = "", limit: int = 50) -> List[str]:
        k = self._ensure_kicad()
        self._ensure_fp_libs()
        ids = k.get_library_footprints([nickname] if nickname else ())
        out: List[str] = []
        for lib_id in ids:
            s = str(lib_id)
            if s and s not in out:
                out.append(s)
            if len(out) >= limit:
                break
        return out

    def search_footprints(self, query: str, limit: int = 30) -> List[str]:
        query_l = query.lower()
        if ":" in query and query.split(":", 1)[0]:
            nick, _, rest = query.partition(":")
            pool = [f for f in self.list_footprints(nick, limit=100000)
                    if rest.lower() in f.lower()]
        else:
            pool = [f for f in self.list_footprints("", limit=100000)
                    if query_l in f.lower()]
        return pool[:limit]

    # -------------------------------------------------------------- board info
    def board_info(self) -> Dict[str, Any]:
        brd = self._brd()
        return {
            "path": self._path,
            "mode": self.mode,
            "layers": [str(x) for x in brd.get_enabled_layers()],
            "copper_layers": brd.get_copper_layer_count(),
            "footprints": len(brd.get_footprints()),
            "tracks": len(brd.get_tracks()),
            "vias": len(brd.get_vias()),
            "zones": len(brd.get_zones()),
            "nets": [n.name for n in brd.get_nets()],
        }

    def clear_board(self) -> int:
        brd = self._brd()
        items = list(brd.get_items())
        if items:
            brd.remove_items(items)
        return len(items)

    # ---------------------------------------------------------------- footprints
    def place_footprint(
        self,
        lib_id: str,
        x: float,
        y: float,
        ref: Optional[str] = None,
        value: Optional[str] = None,
        rotation: float = 0.0,
        layer: Any = "F.Cu",
    ) -> Dict[str, Any]:
        brd = self._brd()
        self._ensure_fp_libs()
        fp = brd.place_footprint_from_library(
            lib_id, _vec(x, y), Angle.from_degrees(float(rotation)), _layer(layer)
        )
        dirty = False
        if ref is not None:
            fp.reference_field.text.value = ref
            dirty = True
        if value is not None:
            fp.value_field.text.value = value
            dirty = True
        if dirty:
            self._update(fp)
        return self._fp_info(fp, lib_id)

    def _update(self, item):
        try:
            return self._brd().update_items(item)
        except Exception:
            # KiCad 10.99 may return an empty response that kipy cannot unpack;
            # the IPC update itself still applies.
            return []

    def _fp_info(self, fp: FootprintInstance, lib_id: str = "") -> Dict[str, Any]:
        try:
            definition_id = str(fp.definition.id.value)
        except Exception:
            definition_id = ""
        return {
            "id": _id(fp),
            "lib_id": lib_id or definition_id,
            "reference": fp.reference_field.text.value,
            "value": fp.value_field.text.value,
            "x_mm": round(fp.position.x / 1_000_000, 3),
            "y_mm": round(fp.position.y / 1_000_000, 3),
            "rotation": round(fp.orientation.degrees, 3),
            "layer": str(fp.layer),
            "pads": [
                {"number": p.number, "net": p.net.name}
                for p in fp.definition.pads
            ],
        }

    def get_footprints(self) -> List[Dict[str, Any]]:
        return [self._fp_info(fp) for fp in self._brd().get_footprints()]

    def set_footprint_position(self, reference: str, x: float, y: float) -> bool:
        for fp in self._brd().get_footprints():
            if fp.reference_field.text.value == reference:
                fp.position = _vec(x, y)
                self._update(fp)
                return True
        return False

    def set_footprint_rotation(self, reference: str, rotation: float) -> bool:
        for fp in self._brd().get_footprints():
            if fp.reference_field.text.value == reference:
                fp.orientation = Angle.from_degrees(float(rotation))
                self._update(fp)
                return True
        return False

    def set_footprint_value(self, reference: str, value: str) -> bool:
        for fp in self._brd().get_footprints():
            if fp.reference_field.text.value == reference:
                fp.value_field.text.value = value
                self._update(fp)
                return True
        return False

    def assign_pad_net(self, reference: str, pad_number: str, net: str) -> bool:
        """Assign a net name to one pad of a placed footprint."""
        for fp in self._brd().get_footprints():
            if fp.reference_field.text.value != reference:
                continue
            for pad in fp.definition.pads:
                if pad.number == str(pad_number):
                    pad.net = Net(name=net)
                    self._update(fp)
                    return True
            return False
        return False

    # ------------------------------------------------------------------ routing
    def add_track(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        layer: Any = "F.Cu",
        width: float = 0.25,
        net: str = "",
    ) -> str:
        t = Track()
        t.start, t.end = _vec(x1, y1), _vec(x2, y2)
        t.layer = _layer(layer)
        t.width = _mm(width)
        if net:
            t.net = Net(name=net)
        return _id(self._brd().create_items(t)[0])

    def add_route(
        self,
        points: Sequence[Sequence[float]],
        layer: Any = "F.Cu",
        width: float = 0.25,
        net: str = "",
        chamfer: Optional[float] = None,
    ) -> List[str]:
        """Draw a connected polyline, replacing every orthogonal 90° turn with 45°.

        Args:
            points: ordered (x, y) waypoints in mm.  Consecutive orthogonal
                segments form a corner; sharp vertices are chamfered.
            layer: copper layer, default 'F.Cu'.
            width: track width in mm.
            net: optional net name.
            chamfer: cutback length in mm at each corner (default 0.5, capped
                at half of each adjacent segment so short stubs stay valid).

        Returns the KIIDs of all created straight/45° track segments.  Prefer
        this over chaining ``add_track`` calls, which leave 90° corners.
        """
        pts = [(float(p[0]), float(p[1])) for p in points]
        if len(pts) < 2:
            raise ValueError("add_route needs at least two points")
        clean = [pts[0]]
        for p in pts[1:]:
            if p != clean[-1]:
                clean.append(p)
        pts = clean
        if len(pts) < 2:
            raise ValueError("add_route needs at least two distinct points")

        n = len(pts)
        desired = 0.5 if chamfer is None else max(0.0, float(chamfer))
        seg_len = [
            ((pts[i + 1][0] - pts[i][0]) ** 2 + (pts[i + 1][1] - pts[i][1]) ** 2) ** 0.5
            for i in range(n - 1)
        ]

        # How much each orthogonal corner consumes from its two adjacent segments.
        cuts = [0.0] * n
        for i in range(1, n - 1):
            a, p, b = pts[i - 1], pts[i], pts[i + 1]
            l1, l2 = seg_len[i - 1], seg_len[i]
            if l1 < 1e-9 or l2 < 1e-9:
                continue
            u1 = ((p[0] - a[0]) / l1, (p[1] - a[1]) / l1)
            u2 = ((b[0] - p[0]) / l2, (b[1] - p[1]) / l2)
            axis1 = abs(u1[0]) < 1e-9 or abs(u1[1]) < 1e-9
            axis2 = abs(u2[0]) < 1e-9 or abs(u2[1]) < 1e-9
            perpendicular = abs(u1[0] * u2[0] + u1[1] * u2[1]) < 1e-9
            if axis1 and axis2 and perpendicular:
                cuts[i] = min(desired, l1 / 2.0, l2 / 2.0)

        # A segment between two corners must not be consumed twice.
        for i in range(1, n - 2):
            if cuts[i] and cuts[i + 1] and cuts[i] + cuts[i + 1] > seg_len[i]:
                allowed = max(0.0, seg_len[i] - cuts[i + 1])
                cuts[i] = min(cuts[i], allowed)

        out = [pts[0]]
        for i in range(1, n - 1):
            if cuts[i]:
                a, p, b = pts[i - 1], pts[i], pts[i + 1]
                l1, l2 = seg_len[i - 1], seg_len[i]
                u1 = ((p[0] - a[0]) / l1, (p[1] - a[1]) / l1)
                u2 = ((b[0] - p[0]) / l2, (b[1] - p[1]) / l2)
                c = cuts[i]
                out.append((p[0] - u1[0] * c, p[1] - u1[1] * c))
                out.append((p[0] + u2[0] * c, p[1] + u2[1] * c))
            else:
                out.append(pts[i])
        out.append(pts[-1])

        ids: List[str] = []
        for s, e in zip(out, out[1:]):
            if s == e:
                continue
            ids.append(self.add_track(s[0], s[1], e[0], e[1], layer, width, net))
        return ids

    def add_via(
        self,
        x: float,
        y: float,
        net: str = "",
        diameter: float = 0.6,
        drill: float = 0.3,
    ) -> str:
        v = Via()
        v.position = _vec(x, y)
        v.net = Net(name=net)
        v.diameter = _mm(diameter)
        v.drill_diameter = _mm(drill)
        return _id(self._brd().create_items(v)[0])

    def add_board_shape(
        self,
        kind: str,
        points: Sequence[Tuple[float, float]],
        layer: Any = "F.SilkS",
        width: float = 0.12,
        filled: bool = False,
    ) -> str:
        brd = self._brd()
        kind_l = kind.lower()
        if kind_l == "segment":
            if len(points) < 2:
                raise ValueError("segment needs two points")
            s = BoardSegment()
            s.start, s.end = _vec(*points[0]), _vec(*points[1])
            s.layer, s.width = _layer(layer), _mm(width)
            item = s
        elif kind_l in ("rect", "rectangle"):
            from kipy.board_types import BoardRectangle

            if len(points) < 2:
                raise ValueError("rectangle needs two corner points")
            r = BoardRectangle()
            r.start, r.end = _vec(*points[0]), _vec(*points[1])
            r.layer, r.width = _layer(layer), _mm(width)
            r.filled = bool(filled)
            item = r
        elif kind_l == "circle":
            from kipy.board_types import BoardCircle

            if len(points) < 2:
                raise ValueError("circle needs centre and edge points")
            c = BoardCircle()
            c.center, c.end = _vec(*points[0]), _vec(*points[1])
            c.layer, c.width = _layer(layer), _mm(width)
            c.filled = bool(filled)
            item = c
        else:
            raise ValueError(f"Unsupported board shape {kind!r}; use segment/rect/circle")
        return _id(brd.create_items(item)[0])

    def add_board_text(
        self,
        text: str,
        x: float,
        y: float,
        layer: Any = "F.SilkS",
        size: float = 1.0,
    ) -> str:
        t = BoardText()
        t.value = text
        t.position = _vec(x, y)
        t.layer = _layer(layer)
        t.attributes.size = Vector2.from_xy(_mm(size), _mm(size))
        return _id(self._brd().create_items(t)[0])

    def get_board_items(self) -> Dict[str, Any]:
        brd = self._brd()
        return {
            "tracks": [
                {
                    "start": [round(t.start.x / 1e6, 3), round(t.start.y / 1e6, 3)],
                    "end": [round(t.end.x / 1e6, 3), round(t.end.y / 1e6, 3)],
                    "layer": str(t.layer), "net": t.net.name,
                }
                for t in brd.get_tracks()
            ],
            "vias": [
                {
                    "position": [round(v.position.x / 1e6, 3), round(v.position.y / 1e6, 3)],
                    "net": v.net.name,
                }
                for v in brd.get_vias()
            ],
            "text": [
                {"value": t.value, "layer": str(t.layer)} for t in brd.get_text()
            ],
        }

    # ------------------------------------------------------------------- output
    def save(self, path: Optional[str] = None) -> str:
        brd = self._brd()
        if path is None:
            brd.save()
            return self._path or ""
        brd.save_as(path)
        self._path = path
        return path

    def close(self):
        self._board = None
        super().close()
