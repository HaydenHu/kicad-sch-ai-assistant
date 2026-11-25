"""Core bridge to the KiCad 11/10.99 schematic IPC API.

All schematic operations go through the official KiCad IPC API (via the
vendored ``kipy``).  There is deliberately **no** file-parsing / S-expression
writing path: schematics are created and edited by a running KiCad instance,
then saved through ``Schematic.save``.

Two connection modes are supported:

``mode="gui"`` (default)
    Connect to the graphical eeschema window via KiCad's own IPC socket.
    Every placed symbol, wire and junction is drawn live on screen, so the
    user can watch the whole construction.  Requires eeschema to be running
    with the target schematic open (``api.enable_server`` must be true, the
    KiCad 10.99/11 default).

``mode="headless"``
    Start a private ``kicad-cli api-server`` subprocess.  Useful for unattended
    runs (e.g. MCP over stdio) but no window is shown.

KiCad 10 has no ``api-server`` subcommand and no schematic RPCs, so
:class:`SchematicBridge` refuses to start there (see :mod:`compat`).
"""

from __future__ import annotations

import os
import sys
import time
from typing import Any, Dict, List, Optional

# Make the vendored kipy importable regardless of how this package is loaded.
_HERE = os.path.dirname(os.path.abspath(__file__))
_VENDOR = os.path.join(_HERE, "_vendor")
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

import threading  # noqa: E402

from kipy import KiCad  # noqa: E402
from kipy.client import KiCadClient  # noqa: E402
from kipy.server import KiCadServer  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.proto.common.types import DocumentType  # noqa: E402
from kipy.proto.schematic.schematic_types_pb2 import (  # noqa: E402
    SchematicLineType,
    SchematicSymbolOrientation,
)
from kipy.schematic_types import (  # noqa: E402
    Junction,
    LocalLabel,
    SchematicLine,
    SchematicSymbolInstance,
    SchematicText,
)

from . import compat  # noqa: E402


def _mm(value: float) -> int:
    """Convert millimetres to nanometres (KiCad internal units)."""
    return int(round(float(value) * 1_000_000))


def _vec(x_mm: float, y_mm: float) -> Vector2:
    return Vector2.from_xy(_mm(x_mm), _mm(y_mm))


class IpcUnavailable(RuntimeError):
    """Raised when no schematic-capable KiCad is installed."""


class SchematicBridge:
    """Stateful bridge holding one headless KiCad IPC session and one schematic.

    Typical use::

        b = SchematicBridge()
        b.open("/path/to/demo.kicad_sch")     # creates if missing
        b.place_symbol("Device:R", 50, 50, ref="R1", value="10k")
        b.add_wire(50, 48, 50, 40)
        b.save()
        b.close()
    """

    def __init__(self, cli_path: Optional[str] = None, mode: str = "gui"):
        env = compat.detect()
        if not env.mcp_enabled or env.selected is None:
            raise IpcUnavailable(env.disabled_reason or "Schematic IPC unavailable")

        if mode not in ("gui", "headless"):
            raise ValueError("mode must be 'gui' or 'headless'")
        self.mode = mode
        self.env = env
        self.selected = env.selected
        self._cli = cli_path or self.selected.cli
        self._kicad: Optional[KiCad] = None
        self._server: Optional[KiCadServer] = None
        self._schematic = None
        self._doc = None
        self._path: Optional[str] = None
        self._loaded_libs = False
        self._loaded_fp_libs = False
        self._owns_doc = False

    # ------------------------------------------------------------------ lifecycle
    def _start_server(self, file_path: Optional[str] = None):
        """Start a headless ``kicad-cli api-server`` and connect once it is ready.

        kipy's stock ``KiCad(headless=True)`` polls with Ping every 200 ms from
        the moment the process starts.  The 10.99 preview's server is
        event-driven and single-threaded; an early probe arrives while it is
        still loading libraries and the connection gets stuck, so every later
        probe times out.  We avoid that by waiting a fixed warm-up period and
        only then making a single connection.
        """
        # KiCad 10.99's bundled sym-lib-table references ${KICAD10_SYMBOL_DIR}.
        # In headless mode KiCad does not resolve env vars from its settings, so
        # we define it here; the child process inherits os.environ.
        sym_dir = os.path.join(
            os.path.dirname(os.path.dirname(self._cli)), "share", "kicad", "symbols"
        )
        for var in ("KICAD10_SYMBOL_DIR", "KICAD11_SYMBOL_DIR"):
            os.environ.setdefault(var, sym_dir)

        server = KiCadServer(self._cli, file_path=file_path)
        server.start()
        self._server = server
        # Warm-up: let the server create the pipe and finish library/project init.
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if server._process is not None and server._process.poll() is not None:
                break
            # Peek at stdout for a ready line; update socket if present.
            while True:
                try:
                    line = server._stdout_lines.get_nowait()
                except Exception:
                    break
                if line.startswith("IPC SERVER READY"):
                    server._ready_line = line
                    sock = line.split("READY", 1)[1].strip().removeprefix("ipc://")
                    server._socket_path = sock
            if server._ready_line:
                break
            time.sleep(0.1)
        # Extra settle time even if a ready line was seen, to avoid the
        # early-probe problem on the 11.0 preview server.
        time.sleep(2.0)
        client = KiCadClient(server.socket_url, "kicad-mcp", "", 15000)
        self._kicad = KiCad.from_client(client)
        return self._kicad

    def _connect_gui(self):
        """Connect to the running eeschema window's own IPC server (no subprocess).

        The GUI starts its API server from ``api.enable_server`` in
        ``kicad_common.json`` and listens on the platform-default socket
        (``ipc://<temp>/kicad/api.sock`` on Windows).  We only attach as a
        client; KiCad stays visible and redraws every API change live.
        """
        k = KiCad(timeout_ms=15000)
        # Ping here so connection errors surface immediately, not on first edit.
        k.ping()
        self._kicad = k
        return k

    def _ensure_kicad(self):
        if self._kicad is None:
            if self.mode == "gui":
                self._connect_gui()
            else:
                self._start_server()
        return self._kicad

    def version(self) -> Dict[str, Any]:
        k = self._ensure_kicad()
        v = k.get_version()
        return {
            "version": getattr(v, "full_version", str(v)),
            "api_version": str(k.get_api_version()),
            "cli": self._cli,
        }

    def open(self, path: str, create: bool = True) -> Dict[str, Any]:
        """Open (or create) a schematic document.

        GUI mode
            Attach to the already-open eeschema window.  KiCad's GUI cannot
            create/open documents over IPC, so ``path`` must name the
            schematic that is currently open in eeschema.  We verify that by
            comparing the project/name; a clear error is raised otherwise.

        Headless mode
            The server holds one document per process.  New files use
            ``CreateDocument``; existing ones are pre-loaded at startup.
        """
        path = os.path.abspath(path)
        self.close()  # stop any previous server + connection

        if self.mode == "gui":
            k = self._connect_gui()
            docs = list(k.get_open_documents(DocumentType.DOCTYPE_SCHEMATIC))
            if not docs:
                raise RuntimeError(
                    "No schematic is open in the eeschema GUI. Open "
                    f"{path} in eeschema first, then run this tool again."
                )
            # GUI document specifiers carry project name/path but no file path.
            # Check that the open project points at the requested directory and
            # the sheet name matches the requested file stem.
            target = os.path.splitext(os.path.basename(path))[0]
            matches = []
            for d in docs:
                try:
                    proj = d.project
                    proj_dir = proj.path
                    proj_name = proj.name
                except Exception:
                    proj_dir, proj_name = "", ""
                if os.path.normcase(os.path.abspath(proj_dir)) == os.path.normcase(
                    os.path.abspath(os.path.dirname(path))
                ) and proj_name == target:
                    matches.append(d)
            if not matches:
                open_info = [
                    f"{getattr(d.project, 'name', '?')} @ {getattr(d.project, 'path', '?')}"
                    for d in docs
                ]
                raise RuntimeError(
                    f"The eeschema GUI has a different schematic open "
                    f"({'; '.join(open_info)}). Open {path} there first."
                )
            self._doc = matches[0]
            self._schematic = k.get_schematic()
            self._path = path
            self._owns_doc = False
            return {"path": path, "created": False, "mode": "gui"}

        is_new = create and not os.path.exists(path)
        k = self._start_server(file_path=None if is_new else path)
        if is_new:
            self._doc = k.create_document(path, DocumentType.DOCTYPE_SCHEMATIC)
        else:
            docs = k.get_open_documents(DocumentType.DOCTYPE_SCHEMATIC)
            if not docs:
                raise RuntimeError(f"No schematic loaded from {path}")
            self._doc = docs[0]

        self._schematic = k.get_schematic()
        self._path = path
        self._owns_doc = is_new
        return {"path": path, "created": is_new, "mode": "headless"}

    def close_document(self):
        # Only headless-created documents may be closed from the API. GUI
        # documents belong to the user's eeschema window and must stay open.
        if self._owns_doc and self._doc is not None and self._kicad is not None:
            try:
                self._kicad.close_document(self._doc)
            except Exception:
                pass
        self._doc = None
        self._schematic = None
        self._path = None
        self._owns_doc = False

    def close(self):
        self.close_document()
        if self._kicad is not None:
            try:
                self._kicad.close()
            except Exception:
                pass
            self._kicad = None
        if self._server is not None:
            try:
                self._server.stop()
            except Exception:
                pass
            self._server = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ libraries
    def _ensure_libs(self, library_type: str = "symbol"):
        """Load symbol or footprint libraries (headless only; GUI loads itself)."""
        from kipy.proto.common.types.library_types_pb2 import LibraryType

        ltype = LibraryType.LT_FOOTPRINT if library_type == "footprint" else LibraryType.LT_SYMBOL
        loaded_attr = "_loaded_fp_libs" if library_type == "footprint" else "_loaded_libs"
        if not getattr(self, loaded_attr, False):
            # The GUI loads libraries itself; LoadAllLibraries/WaitForLibraries
            # are headless-only RPCs and return an error in GUI mode.
            if self.mode == "headless":
                k = self._ensure_kicad()
                try:
                    k.load_all_libraries(ltype)
                except Exception:
                    pass  # already loading / loaded by this server
                try:
                    k.wait_for_libraries(ltype, timeout_s=60.0)
                except Exception:
                    # The status RPC occasionally times out on 10.99 even
                    # though libraries are loaded. Probe once; if identifiers
                    # come back, the timeout is harmless.
                    probe = k.get_library_items(ltype, ())
                    if not probe:
                        raise
            setattr(self, loaded_attr, True)

    def search_symbols(self, query: str, limit: int = 30) -> List[str]:
        """Search all symbol libraries by substring (case-insensitive).

        kipy does not wrap SearchLibraries directly, so we enumerate library
        symbols once (libraries are loaded) and filter locally. For a targeted
        search pass ``query='nickname:'`` to list a single library.
        """
        query_l = query.lower()
        if ":" in query and query.split(":", 1)[0]:
            nick, _, rest = query.partition(":")
            ids = self.list_symbols(nick, limit=100000)
            pool = [s for s in ids if rest.lower() in s.lower()]
        else:
            pool = self.list_symbols("", limit=100000)
            pool = [s for s in pool if query_l in s.lower()]
        return pool[:limit]

    def list_symbols(self, nickname: str = "", limit: int = 50) -> List[str]:
        k = self._ensure_kicad()
        self._ensure_libs()
        ids = k.get_library_symbols([nickname] if nickname else ())
        out = []
        for lib_id in ids:
            s = str(lib_id)
            if s and s not in out:
                out.append(s)
            if len(out) >= limit:
                break
        return out

    def list_footprints(self, nickname: str = "", limit: int = 50) -> List[str]:
        """List footprint lib_ids available in KiCad, optionally by nickname."""
        k = self._ensure_kicad()
        self._ensure_libs("footprint")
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
        """Search footprint libraries by substring or 'nickname:substring'."""
        query_l = query.lower()
        if ":" in query and query.split(":", 1)[0]:
            nick, _, rest = query.partition(":")
            pool = [f for f in self.list_footprints(nick, limit=100000)
                    if rest.lower() in f.lower()]
        else:
            pool = [f for f in self.list_footprints("", limit=100000)
                    if query_l in f.lower()]
        return pool[:limit]

    # ------------------------------------------------------------------ placement
    def _sch(self):
        if self._schematic is None:
            raise RuntimeError("No schematic open; call open() first")
        return self._schematic

    def place_symbol(
        self,
        lib_id: str,
        x_mm: float,
        y_mm: float,
        ref: Optional[str] = None,
        value: Optional[str] = None,
        rotation: int = 0,
        footprint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Place a symbol from a library. rotation in {0,90,180,270}.

        ``footprint`` is an optional full lib_id such as
        ``Resistor_SMD:R_0603_1608Metric`` and is written into the symbol's
        Footprint field in the same IPC update.
        """
        self._ensure_libs()
        sch = self._sch()
        orient = {
            0: SchematicSymbolOrientation.SSO_0,
            90: SchematicSymbolOrientation.SSO_90,
            180: SchematicSymbolOrientation.SSO_180,
            270: SchematicSymbolOrientation.SSO_270,
        }.get(int(rotation), SchematicSymbolOrientation.SSO_0)
        sym = sch.place_symbol_from_library(
            lib_id, _vec(x_mm, y_mm), orientation=orient, reference=ref
        )
        # KiCad 10.99's API drops the library nickname on every symbol after
        # the first of a given library (lib_id becomes ":R_2" etc.). Restore
        # the full lib_id so ERC/lib lookups keep working.
        dirty = False
        try:
            nick, _, name = lib_id.partition(":")
            if nick and name:
                defn = sym.definition
                cur = str(defn.id)
                # 10.99 replaces the full LIB_ID with the instance's short
                # name (e.g. ":R_2" or "R_2"). Always restore both fields from
                # the requested lib_id, don't trust the returned name.
                if cur != f"{nick}:{name}":
                    defn.id.library = nick
                    defn.id.name = name
                    sym.definition = defn
                    dirty = True
        except Exception:
            pass
        if value is not None:
            sym.value_field.text.value = value
            dirty = True
        if footprint is not None:
            sym.footprint_field.text.value = footprint
            dirty = True
        if dirty:
            try:
                sch.update_items(sym)
            except (AttributeError, ValueError, NotImplementedError):
                # KiCad 10.99's UpdateItemsResponse sometimes returns an empty
                # item that kipy cannot unpack; the update itself still applies.
                pass
        info = self._sym_info(sym)
        info["lib_id"] = lib_id
        return info

    def _sym_info(self, sym: SchematicSymbolInstance) -> Dict[str, Any]:
        try:
            lib_id = str(sym.definition.id)
        except Exception:
            lib_id = ""
        result: Dict[str, Any] = {
            "id": str(sym.id),
            "reference": sym.reference_field.text.value,
            "value": sym.value_field.text.value,
            "footprint": sym.footprint_field.text.value,
            "lib_id": lib_id,
            "x_mm": round(sym.position.x / 1_000_000, 3),
            "y_mm": round(sym.position.y / 1_000_000, 3),
        }
        try:
            result["pins"] = [
                {
                    "number": p.number,
                    "name": p.name,
                    "x_mm": round(p.position.x / 1_000_000, 3),
                    "y_mm": round(p.position.y / 1_000_000, 3),
                }
                for p in sym.pins
            ]
        except Exception:
            result["pins"] = []
        return result

    def clear_schematic(self) -> int:
        """Remove every existing item from the open sheet (idempotent redraws).

        Needed because the GUI API cannot create/open a document: re-running an
        example against an already-open sheet would otherwise append a second
        copy of every symbol and wire.
        """
        sch = self._sch()
        items = list(sch.get_items())
        if items:
            sch.remove_items(items)
        return len(items)

    def get_symbols(self) -> List[Dict[str, Any]]:
        return [self._sym_info(s) for s in self._sch().get_symbols()]

    def get_symbol_pins(self, lib_id: str) -> List[Dict[str, Any]]:
        """Return the library symbol's pin layout (relative coords, mm).

        Useful for planning wire endpoints before placing a symbol, since the
        placed instance returned by the 10.99 API does not include pin items.
        Coordinates are relative to the symbol origin; KiCad symbols use Y-up,
        so a pin at library y=+3.81 appears 3.81 mm *above* the placement point.
        """
        k = self._ensure_kicad()
        self._ensure_libs()
        sym = k.get_library_symbol(lib_id)
        pins = []
        for p in sym.pins:
            try:
                pins.append({
                    "number": p.number,
                    "name": p.name,
                    "x_mm": round(p.position.x / 1_000_000, 3),
                    "y_mm": round(p.position.y / 1_000_000, 3),
                })
            except Exception:
                continue
        return pins

    def set_value(self, reference: str, value: str) -> bool:
        for sym in self._sch().get_symbols():
            if sym.reference_field.text.value == reference:
                sym.value_field.text.value = value
                try:
                    self._sch().update_items(sym)
                except (AttributeError, ValueError, NotImplementedError):
                    pass
                return True
        return False

    def set_symbol_field(
        self,
        reference: str,
        field: str,
        x: Optional[float] = None,
        y: Optional[float] = None,
        angle: Optional[float] = None,
        auto_place: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Adjust a placed symbol's text field position / angle / auto-place.

        Args:
            reference: symbol reference designator, e.g. 'R1'.
            field: which field to change — 'reference'/'ref', 'value'/'val',
                   or 'footprint'/'fp' (case-insensitive).
            x, y: new field position in mm. Either may be omitted to keep the
                  current coordinate.
            angle: text angle in degrees. KiCad stores a field angle relative
                   to its symbol: for a symbol rotated 90 deg, set angle=90 to
                   make the field read horizontally. Omit to leave unchanged.
            auto_place: False pins the field so KiCad stops auto-repositioning
                        it; True re-enables auto-placement. None leaves it as is.

        Returns a dict describing what changed. Only the symbol/field text
        metadata is touched — electrical connectivity is never modified.
        """
        key = (field or "").strip().lower()
        alias = {
            "ref": "reference", "reference": "reference",
            "val": "value", "value": "value",
            "fp": "footprint", "footprint": "footprint",
        }
        if key not in alias:
            raise ValueError(
                f"Unknown field '{field}'. Use reference/ref, value/val or footprint/fp."
            )
        which = alias[key]
        for sym in self._sch().get_symbols():
            if sym.reference_field.text.value != reference:
                continue
            f = {
                "reference": sym.reference_field,
                "value": sym.value_field,
                "footprint": sym.footprint_field,
            }[which]
            if x is not None or y is not None:
                cur = f.text.position
                nx = float(x) if x is not None else cur.x / 1_000_000
                ny = float(y) if y is not None else cur.y / 1_000_000
                f.text.position = _vec(nx, ny)
            if angle is not None:
                f.text.attributes.angle = float(angle)
            if auto_place is not None:
                f.allow_auto_place = bool(auto_place)
            try:
                self._sch().update_items(sym)
            except (AttributeError, ValueError, NotImplementedError):
                # 10.99 UpdateItemsResponse may not unpack; the update still applies.
                pass
            return {
                "ok": True,
                "reference": reference,
                "field": which,
                "x_mm": round(f.text.position.x / 1_000_000, 3),
                "y_mm": round(f.text.position.y / 1_000_000, 3),
                "angle": getattr(f.text.attributes, "angle", None),
                "auto_place": getattr(f, "allow_auto_place", None),
            }
        return {"ok": False, "reference": reference, "error": "symbol not found"}

    def set_footprint(self, reference: str, footprint: str) -> bool:
        """Assign a footprint lib_id to an already-placed symbol by reference.

        Pass an empty string to clear the field.  Returns False if the
        reference does not exist on the current sheet.
        """
        for sym in self._sch().get_symbols():
            if sym.reference_field.text.value == reference:
                sym.footprint_field.text.value = footprint
                try:
                    self._sch().update_items(sym)
                except (AttributeError, ValueError, NotImplementedError):
                    # 10.99 UpdateItemsResponse may not unpack; update still applies.
                    pass
                return True
        return False

    def assign_footprints(self, assignments: Dict[str, str]) -> Dict[str, bool]:
        """Assign several footprints at once, keyed by reference designator."""
        return {ref: self.set_footprint(ref, fp) for ref, fp in assignments.items()}

    def get_footprints(self) -> Dict[str, str]:
        """Return {reference: footprint lib_id} for all symbols with an assignment."""
        out: Dict[str, str] = {}
        for sym in self._sch().get_symbols():
            fp = sym.footprint_field.text.value
            if fp:
                out[sym.reference_field.text.value] = fp
        return out

    def add_wire(self, x1: float, y1: float, x2: float, y2: float, bus: bool = False) -> str:
        line = SchematicLine()
        line.start = _vec(x1, y1)
        line.end = _vec(x2, y2)
        line.type = SchematicLineType.SLT_BUS if bus else SchematicLineType.SLT_WIRE
        created = self._sch().create_items(line)[0]
        return str(created.id)

    def add_junction(self, x: float, y: float) -> str:
        """Add a junction at (x, y) mm.

        KiCad only persists a junction when at least three wire endpoints are
        already present at that coordinate.  Create ALL wires first, then add
        junctions as a final pass; adding a junction before the last wire that
        meets there will silently drop it on save.  Split through-wires at the
        tap point so the junction sits on shared wire endpoints.
        """
        j = Junction()
        j.position = _vec(x, y)
        return str(self._sch().create_items(j)[0].id)

    def add_label(self, text: str, x: float, y: float, rotation: int = 0) -> str:
        lbl = LocalLabel()
        lbl.text.value = text
        lbl.position = _vec(x, y)
        created = self._sch().create_items(lbl)[0]
        return str(created.id)

    def add_text(self, text: str, x: float, y: float, size_mm: float = 1.27) -> str:
        t = SchematicText()
        t.value = text
        t.position = _vec(x, y)
        created = self._sch().create_items(t)[0]
        return str(created.id)

    def add_no_connect(self, x: float, y: float) -> str:
        from kipy.schematic_types import NoConnectMarker

        nc = NoConnectMarker()
        nc.position = _vec(x, y)
        return str(self._sch().create_items(nc)[0].id)

    # ------------------------------------------------------------------ output
    def netlist(self) -> Dict[str, Any]:
        nets = self._sch().get_netlist()
        return {
            "count": len(nets),
            "nets": [{"name": n.name, "sheets": len(n.sheets)} for n in nets],
        }

    def save(self, path: Optional[str] = None) -> str:
        sch = self._sch()
        if path is None:
            sch.save()
            return self._path or ""
        sch.save_as(path)
        self._path = path
        return path

    def get_schematic_text(self) -> str:
        return self._sch().get_as_string()
