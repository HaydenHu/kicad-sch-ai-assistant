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

import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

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
    SchematicLabelSpinStyle,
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


def _nm_to_mm(value) -> float:
    """Convert KiCad nanometres to millimetres."""
    return value / 1_000_000.0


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
        # Undo/redo: each entry is a full-sheet snapshot (list of packed item
        # protos as bytes). KiCad's 10.99 IPC has no native Undo command, but it
        # can delete and re-create every item, so a snapshot stack gives us
        # reliable undo/redo for every mutating tool (including auto-fix).
        self._undo_stack: List[List[bytes]] = []
        self._redo_stack: List[List[bytes]] = []
        self._undo_depth = 60
        self._undo_enabled = True

    # ---------------------------------------------------------------- undo/redo
    def _snapshot(self) -> List[bytes]:
        """Serialize every item on the active sheet into packed proto bytes."""
        from kipy.util.proto import pack_any
        result: List[bytes] = []
        for it in self._sch().get_items():
            try:
                result.append(pack_any(it.proto).SerializeToString())
            except Exception:
                continue
        return result

    def _restore(self, snapshot: List[bytes]) -> int:
        """Replace the active sheet's contents with a saved snapshot."""
        from google.protobuf.any_pb2 import Any as AnyMsg
        from kipy.util.proto import unpack_any
        from kipy.schematic_types import unwrap
        sch = self._sch()
        current = list(sch.get_items())
        if current:
            sch.remove_items(current)
        if not snapshot:
            return len(current)
        wrappers = []
        for raw in snapshot:
            try:
                any_msg = AnyMsg()
                any_msg.ParseFromString(raw)
                wrappers.append(unwrap(unpack_any(any_msg)))
            except Exception:
                continue
        if wrappers:
            sch.create_items(wrappers)
        return len(wrappers)

    def _push_undo(self) -> None:
        """Call at the start of every mutating operation."""
        if not self._undo_enabled or self._schematic is None:
            return
        try:
            self._undo_stack.append(self._snapshot())
            if len(self._undo_stack) > self._undo_depth:
                self._undo_stack.pop(0)
            self._redo_stack.clear()
        except Exception:
            pass

    def undo(self) -> Dict[str, Any]:
        """Undo the last mutating operation."""
        if not self._undo_stack:
            return {"ok": False, "error": "Nothing to undo", "undo_depth": 0}
        snap = self._undo_stack.pop()
        current = self._snapshot()
        self._redo_stack.append(current)
        count = self._restore(snap)
        return {"ok": True, "action": "undo", "items_restored": count,
                "undo_depth": len(self._undo_stack), "redo_depth": len(self._redo_stack)}

    def redo(self) -> Dict[str, Any]:
        """Redo the last undone operation."""
        if not self._redo_stack:
            return {"ok": False, "error": "Nothing to redo", "redo_depth": 0}
        snap = self._redo_stack.pop()
        current = self._snapshot()
        self._undo_stack.append(current)
        count = self._restore(snap)
        return {"ok": True, "action": "redo", "items_restored": count,
                "undo_depth": len(self._undo_stack), "redo_depth": len(self._redo_stack)}

    def undo_status(self) -> Dict[str, Any]:
        return {"ok": True, "undo_depth": len(self._undo_stack),
                "redo_depth": len(self._redo_stack)}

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
        self._undo_stack.clear()
        self._redo_stack.clear()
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
        avoid_overlap: bool = False,
    ) -> Dict[str, Any]:
        """Place a symbol from a library. rotation in {0,90,180,270}.

        ``footprint`` is an optional full lib_id such as
        ``Resistor_SMD:R_0603_1608Metric`` and is written into the symbol's
        Footprint field in the same IPC update.

        ``avoid_overlap=True`` auto-shifts a power symbol sideways if it would
        be stacked on another power symbol at the same x (the PWR_FLAG-on-supply
        defect), so the first draw is already overlap-free.
        """
        self._push_undo()
        self._ensure_libs()
        sch = self._sch()
        if avoid_overlap:
            from . import overlap as ov
            probe = ov.power_symbol_box(lib_id, x_mm, y_mm, label="probe")
            if probe is not None:
                # Collect existing power symbol origins to avoid stacking on.
                existing = []
                for ex in sch.get_symbols():
                    try:
                        elib = str(ex.definition.id)
                    except Exception:
                        continue
                    eb = ov.power_symbol_box(elib, _nm_to_mm(ex.position.x),
                                             _nm_to_mm(ex.position.y))
                    if eb is not None:
                        existing.append(eb)
                # Shift right in grid steps until the new power symbol is no
                # longer stacked on the same x as an existing one.  This is
                # the exact PWR_FLAG-on-+5V defect; other overlaps are caught
                # by check_overlaps() after drawing.
                for _ in range(20):
                    clash = any(
                        abs(x_mm - e.origin_x) <= 3.0
                        and abs(y_mm - e.origin_y) <= 12.0
                        for e in existing
                    )
                    if not clash:
                        break
                    x_mm += 2.54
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
        # the first of a given library (lib_id becomes ":R_2" / "R_2" / "").
        # ERC then reports "当前配置不包含符号库 ''" (lib_symbol_issues).
        #
        # ROOT CAUSE: the on-disk lib_id is ``sym.proto.lib_id`` and the
        # definition cache is ``defn.proto.id``.  Writing only the ``defn.id``
        # wrapper (old code) does NOT reach either — it silently no-ops, so
        # bare names got saved and ERC failed.  Write the proto fields directly.
        dirty = False
        try:
            nick, _, name = lib_id.partition(":")
            if nick and name:
                p = sym.proto
                if (p.lib_id.library_nickname != nick
                        or p.lib_id.entry_name != name):
                    p.lib_id.library_nickname = nick
                    p.lib_id.entry_name = name
                    dirty = True
                dp = sym.definition.proto.id
                if dp.library_nickname != nick or dp.entry_name != name:
                    dp.library_nickname = nick
                    dp.entry_name = name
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
        self._push_undo()
        sch = self._sch()
        items = list(sch.get_items())
        if items:
            sch.remove_items(items)
        return len(items)

    def get_symbols(self) -> List[Dict[str, Any]]:
        return [self._sym_info(s) for s in self._sch().get_symbols()]

    # KiCad's SchematicSymbolOrientation enum values -> rotation degrees.
    _SSO_DEG = {0: 0, 1: 0, 2: 90, 3: 180, 4: 270}

    def get_symbol_pins(self, lib_id: str) -> List[Dict[str, Any]]:
        """Return the library symbol's pin layout (relative coords, mm).

        For a symbol placed with rotation 0 and no mirror, the absolute
        position of a pin is ``symbol position + pin offset`` (component-wise,
        Y included).  For placed symbols with rotation/mirror, prefer
        :meth:`get_pin_positions` which does the transform for you.

        .. important::  Despite KiCad's internal Y-up convention, the pin
           coordinates returned here are already in schematic orientation:
           add them directly to the symbol's ``(x_mm, y_mm)``.  Do NOT flip
           the sign of y (an earlier version of this docstring said to, which
           caused repeated mis-wiring; verified against the real netlist).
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

    def check_shortcuts(self) -> Dict[str, Any]:
        """Detect wires that cross a component body (potential pin short).

        A wire drawn *through* a symbol (rather than ending at its pins) can
        bridge two pins -- e.g. crossing a diode shorts K to A.  Such a short
        is invisible in ERC (it just merges two nets) and hard to spot by eye.
        This check uses each placed symbol's pin bounding box, shrunk so a
        wire legitimately terminating at a pin does not trigger it.
        """
        from . import overlap as ov

        wires: List[Tuple[float, float, float, float]] = []
        for it in self._sch().get_items():
            if getattr(it, "type", None) == SchematicLineType.SLT_WIRE:
                try:
                    wires.append((_nm_to_mm(it.start.x), _nm_to_mm(it.start.y),
                                  _nm_to_mm(it.end.x), _nm_to_mm(it.end.y)))
                except Exception:
                    continue

        comps: List[dict] = []
        for sym in self._sch().get_symbols():
            ref = sym.reference_field.text.value
            pos = self.get_pin_positions(ref)
            if not pos.get("ok") or not pos.get("pins"):
                continue
            pins = pos["pins"]
            xs = [p["x_mm"] for p in pins]
            ys = [p["y_mm"] for p in pins]
            # Core box = pin-endpoint bounding box.  We deliberately do NOT
            # pad it: a wire legitimately ends at a pin (box corner/edge), so
            # padding would flag every ordinary connection.  A short is only
            # suspected when a wire crosses the box while neither of its
            # endpoints is a pin of this component.
            comps.append({"reference": ref, "lib_id": pos.get("lib_id", ""),
                          "x": (min(xs) + max(xs)) / 2,
                          "y": (min(ys) + max(ys)) / 2,
                          "w": max(max(xs) - min(xs), 2.0),
                          "h": max(max(ys) - min(ys), 2.0),
                          "pins": [(p["x_mm"], p["y_mm"]) for p in pins]})

        def is_pin_endpoint(wire, pins):
            for (px, py) in (wire[:2], wire[2:]):
                for (ax, ay) in pins:
                    if abs(px - ax) <= 0.3 and abs(py - ay) <= 0.3:
                        return True
            return False

        hits: List[dict] = []
        for comp in comps:
            pins = comp.pop("pins")
            for w in wires:
                if is_pin_endpoint(w, pins):
                    continue  # wire terminates at one of this part's pins
                if ov.segment_intersects_box(*w,
                                             ov.SymbolBox(comp["reference"],
                                                          comp["lib_id"],
                                                          comp["x"], comp["y"],
                                                          comp["w"], comp["h"]),
                                             margin=0.3):
                    hits.append({
                        "reference": comp["reference"],
                        "lib_id": comp["lib_id"],
                        "wire": [round(v, 2) for v in w],
                        "hint": "Wire crosses component body without ending at a pin; may short two pins",
                    })
        return {"ok": True, "wires": len(wires), "components": len(comps),
                "count": len(hits), "clean": len(hits) == 0, "hits": hits}

    def get_pin_positions(self, reference: str) -> Dict[str, Any]:
        """Return the ABSOLUTE schematic coordinates of every pin on a placed
        symbol, accounting for its rotation and mirror flags.

        This is the reliable way to plan wire endpoints: the returned
        ``x_mm``/``y_mm`` are ready to pass straight into ``add_wire``.  No
        manual coordinate math (and no guesswork about a rotated diode's
        K/A side) is needed.

        Verified against the real netlist: the transform is
        ``abs = symbol.position + rotate(pin_offset, orientation)`` with the
        library offsets used as-is (Y is NOT negated).
        """
        k = self._ensure_kicad()
        self._ensure_libs()
        target = None
        for s in self._sch().get_symbols():
            if s.reference_field.text.value == reference:
                target = s
                break
        if target is None:
            return {"ok": False, "error": f"Symbol {reference!r} not found",
                    "reference": reference, "pins": []}

        proto = target.proto
        # Placed symbols cached from a library often have an EMPTY proto
        # lib_id (the resolved definition.id is authoritative).  Building
        # ":" from the empty proto made every pin lookup fail, which in turn
        # produced false "wire endpoint in body" warnings and broke
        # add_wire/move_symbol pin snapping.
        lib_id = str(target.definition.id)
        if ":" not in lib_id:
            lib_id = f"{proto.lib_id.library_nickname}:{proto.lib_id.entry_name}"
        sx = target.position.x / 1_000_000
        sy = target.position.y / 1_000_000
        deg = self._SSO_DEG.get(int(proto.transform.orientation), 0)
        mirror_x = bool(proto.transform.mirror_x)
        mirror_y = bool(proto.transform.mirror_y)

        pins_out: List[Dict[str, Any]] = []
        try:
            lib_sym = k.get_library_symbol(lib_id)
        except Exception as exc:
            return {"ok": False, "error": f"Cannot load library symbol {lib_id}: {exc}",
                    "reference": reference, "lib_id": lib_id, "pins": []}
        rad = math.radians(deg)
        cos_a, sin_a = math.cos(rad), math.sin(rad)
        for p in lib_sym.pins:
            px = p.position.x / 1_000_000
            py = p.position.y / 1_000_000
            if mirror_x:
                px = -px
            if mirror_y:
                py = -py
            rx = px * cos_a - py * sin_a
            ry = px * sin_a + py * cos_a
            pins_out.append({
                "number": p.number,
                "name": p.name,
                "x_mm": round(sx + rx, 3),
                "y_mm": round(sy + ry, 3),
            })
        return {"ok": True, "reference": reference, "lib_id": lib_id,
                "x_mm": round(sx, 3), "y_mm": round(sy, 3),
                "rotation": deg, "mirror_x": mirror_x, "mirror_y": mirror_y,
                "pins": pins_out}

    def move_wire_endpoint(self, old_x: float, old_y: float,
                           new_x: float, new_y: float,
                           tol: float = 0.1) -> Dict[str, Any]:
        """Move any wire endpoint from (old_x,old_y) to (new_x,new_y) mm.

        Use this to reroute a wire that terminates at a symbol body instead
        of a pin — e.g. move a vertical wire's top end from an LED triangle's
        centre to its A pin.  ``tol`` is the match radius.  All wire endpoints
        matching the old position are moved (wires meeting there stay joined).
        """
        self._push_undo()
        sch = self._sch()
        moved = []
        touched = []
        for it in sch.get_items():
            if (type(it).__name__ != "SchematicLine"
                    or int(getattr(it, "type", 0)) != int(SchematicLineType.SLT_WIRE)):
                continue
            sx, sy = it.start.x / 1_000_000, it.start.y / 1_000_000
            tx, ty = it.end.x / 1_000_000, it.end.y / 1_000_000
            hit = False
            if abs(sx - old_x) <= tol and abs(sy - old_y) <= tol:
                it.start = _vec(new_x, new_y)
                hit = True
            if abs(tx - old_x) <= tol and abs(ty - old_y) <= tol:
                it.end = _vec(new_x, new_y)
                hit = True
            if hit:
                touched.append(it)
                moved.append({"id": str(it.id),
                              "from": [round(sx, 2), round(sy, 2),
                                       round(tx, 2), round(ty, 2)]})
        if touched:
            try:
                sch.update_items(touched)
            except (AttributeError, ValueError, NotImplementedError):
                pass
        return {"ok": True, "moved": len(moved), "details": moved,
                "new": [round(new_x, 3), round(new_y, 3)]}

    def _wiring_context(self):
        """Return (components, pins_by_ref, wires) for wiring diagnostics."""
        sch = self._sch()
        comps = self._collect_component_boxes()
        pins_by_ref = {}
        for c in comps:
            r = self.get_pin_positions(c.label)
            if r.get("ok"):
                pins_by_ref[c.label] = r["pins"]
        wires = [(it.start.x / 1_000_000, it.start.y / 1_000_000,
                  it.end.x / 1_000_000, it.end.y / 1_000_000)
                 for it in sch.get_items()
                 if type(it).__name__ == "SchematicLine"
                 and int(getattr(it, "type", 0)) == int(SchematicLineType.SLT_WIRE)]
        return comps, pins_by_ref, wires

    def fix_diagonal_wires(self) -> Dict[str, Any]:
        """Replace every diagonal wire with an orthogonal (Manhattan) route.

        Each diagonal segment is removed and rebuilt as horizontal/vertical
        segments routed around component bodies (via
        ``overlap.orthogonal_waypoints``).  Endpoints stay exactly where they
        were, so connectivity is preserved.
        """
        from . import overlap as ov
        self._push_undo()
        sch = self._sch()
        diag_items = []
        for it in sch.get_items():
            if (type(it).__name__ != "SchematicLine"
                    or int(getattr(it, "type", 0)) != int(SchematicLineType.SLT_WIRE)):
                continue
            x1, y1, x2, y2 = (it.start.x / 1_000_000, it.start.y / 1_000_000,
                              it.end.x / 1_000_000, it.end.y / 1_000_000)
            if abs(x2 - x1) > 1e-3 and abs(y2 - y1) > 1e-3:
                diag_items.append((it, x1, y1, x2, y2))
        if not diag_items:
            return {"ok": True, "fixed": 0, "remaining": 0, "clean": True}

        comps = self._collect_component_boxes()
        # Build all replacement wires first, then remove the diagonals.
        new_lines = []
        for it, x1, y1, x2, y2 in diag_items:
            pts = ov.orthogonal_waypoints(x1, y1, x2, y2, comps)
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                ln = SchematicLine()
                ln.start = _vec(ax, ay)
                ln.end = _vec(bx, by)
                ln.type = SchematicLineType.SLT_WIRE
                new_lines.append(ln)
        if diag_items:
            sch.remove_items([d[0] for d in diag_items])
        if new_lines:
            sch.create_items(new_lines)
        remaining = self.check_wiring()["diagonal_wires"]
        return {"ok": True, "fixed": len(diag_items),
                "segments_added": len(new_lines),
                "remaining": remaining, "clean": remaining == 0}

    def check_wiring(self) -> Dict[str, Any]:
        """Detect wiring defects that pure overlap checks miss:
          - ``endpoints_in_body``: a wire ends inside a component body but on
            no pin (the "wire jammed into the glyph" defect).
          - ``connector_backwards``: a connector's pins face into the wire so
            it crosses the body (the "connector drawn backwards" defect).
          - ``diagonal_wires``: non-orthogonal wire segments (sloppy diagonals).
        """
        from . import overlap as ov
        comps, pins, wires = self._wiring_context()
        in_body = ov.wire_endpoints_in_body(comps, pins, wires)
        backwards = ov.connector_orientation_issues(comps, pins, wires)
        diagonals = ov.diagonal_wires(wires)
        return {
            "wires": len(wires),
            "components": len(comps),
            "endpoints_in_body": len(in_body),
            "connector_backwards": len(backwards),
            "diagonal_wires": len(diagonals),
            "count": len(in_body) + len(backwards) + len(diagonals),
            "issues": in_body + backwards + diagonals,
            "clean": not in_body and not backwards and not diagonals,
        }

    def fix_connector_backwards(self) -> Dict[str, Any]:
        """Reroute wires that cross a connector body without touching pins.

        Rotating a connector that is already wired is risky (pin coordinates
        move; mirroring breaks KiCad's pin->wire mapping).  This tool keeps the
        symbol and BOTH wire endpoints exactly where they are and replaces the
        straight piercing segment with a 3-segment orthogonal detour around
        the body.  It is the safe fix for the recurring "J2 backwards" warning.
        """
        import re
        from . import overlap as ov

        self._push_undo()
        sch = self._sch()
        comps, pins, wires = self._wiring_context()
        issues = ov.connector_orientation_issues(comps, pins, wires)
        if not issues:
            return {"ok": True, "fixed": 0, "remaining": 0, "clean": True}

        pat = re.compile(r"\(([-\d.]+),([-\d.]+)\)-\(([-\d.]+),([-\d.]+)\)")
        wire_items = []
        for it in sch.get_items():
            if (type(it).__name__ == "SchematicLine"
                    and int(getattr(it, "type", 0)) == int(SchematicLineType.SLT_WIRE)):
                wire_items.append(it)

        remove: List[Any] = []
        create: List[Any] = []
        changes: List[Dict[str, Any]] = []
        for iss in issues:
            ref = iss["reference"]
            comp = next((c for c in comps if c.label == ref), None)
            if comp is None or ref not in pins:
                continue
            m = pat.search(iss.get("b", {}).get("label", ""))
            if not m:
                continue
            wx1, wy1, wx2, wy2 = map(float, m.groups())
            wire = next((w for w in wire_items
                         if w not in remove
                         and abs(w.start.x / 1e6 - wx1) < 1e-4
                         and abs(w.start.y / 1e6 - wy1) < 1e-4
                         and abs(w.end.x / 1e6 - wx2) < 1e-4
                         and abs(w.end.y / 1e6 - wy2) < 1e-4), None)
            if wire is None:
                continue
            pin = next((p for p in pins[ref] if p["number"] == iss.get("pin")), None)
            if pin is None:
                continue
            pin_pt = (pin["x_mm"], pin["y_mm"])
            d1 = math.hypot(wx1 - pin_pt[0], wy1 - pin_pt[1])
            d2 = math.hypot(wx2 - pin_pt[0], wy2 - pin_pt[1])
            far = (wx2, wy2) if d1 <= d2 else (wx1, wy1)
            pts = ov.connector_detour_waypoints(pin_pt, far, comp, comps)
            remove.append(wire)
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                ln = SchematicLine()
                ln.start = _vec(ax, ay)
                ln.end = _vec(bx, by)
                ln.type = SchematicLineType.SLT_WIRE
                create.append(ln)
            changes.append({"reference": ref, "pin": pin["number"],
                            "before": [round(wx1, 3), round(wy1, 3),
                                       round(wx2, 3), round(wy2, 3)],
                            "waypoints": [[round(x, 3), round(y, 3)] for x, y in pts]})

        if create:
            sch.create_items(create)
        if remove:
            sch.remove_items(remove)
        remaining = self.check_wiring()
        return {"ok": True, "fixed": len(changes), "details": changes,
                "remaining_backwards": remaining["connector_backwards"],
                "clean": remaining["connector_backwards"] == 0}

    def fix_wire_endpoints(self, auto: bool = True) -> Dict[str, Any]:
        """Snap wire endpoints that sit inside a component body onto the
        nearest real pin.  Only endpoints clearly inside a body and farther
        than 0.6mm from every pin are touched (safe: legitimate pin hooks are
        left alone).  Returns how many endpoints were moved.
        """
        from . import overlap as ov
        self._push_undo()
        sch = self._sch()
        comps, pins, wires_items = [], [], []
        comps = self._collect_component_boxes()
        for c in comps:
            r = self.get_pin_positions(c.label)
            if r.get("ok"):
                pins[c.label] = r["pins"]
        for it in sch.get_items():
            if (type(it).__name__ == "SchematicLine"
                    and int(getattr(it, "type", 0)) == int(SchematicLineType.SLT_WIRE)):
                wires_items.append(it)
        wires = [(it.start.x / 1_000_000, it.start.y / 1_000_000,
                  it.end.x / 1_000_000, it.end.y / 1_000_000)
                 for it in wires_items]
        issues = ov.wire_endpoints_in_body(comps, pins, wires)
        moved = []
        touched = []
        for iss in issues:
            ex, ey = iss["endpoint"]
            np = iss.get("nearest_pin")
            if not np:
                continue
            for it in wires_items:
                sx, sy = it.start.x / 1_000_000, it.start.y / 1_000_000
                tx, ty = it.end.x / 1_000_000, it.end.y / 1_000_000
                if abs(sx - ex) <= 1e-4 and abs(sy - ey) <= 1e-4:
                    it.start = _vec(np["x_mm"], np["y_mm"])
                    touched.append(it)
                    moved.append({"wire": [sx, sy, tx, ty], "endpoint": "start",
                                  "ref": iss["reference"], "to": [np["x_mm"], np["y_mm"]]})
                    break
                if abs(tx - ex) <= 1e-4 and abs(ty - ey) <= 1e-4:
                    it.end = _vec(np["x_mm"], np["y_mm"])
                    touched.append(it)
                    moved.append({"wire": [sx, sy, tx, ty], "endpoint": "end",
                                  "ref": iss["reference"], "to": [np["x_mm"], np["y_mm"]]})
                    break
        if touched:
            try:
                sch.update_items(touched)
            except (AttributeError, ValueError, NotImplementedError):
                pass
        remaining = self.check_wiring()["count"]
        return {"ok": True, "moved": len(moved), "details": moved,
                "remaining": remaining, "clean": remaining == 0}

    def rotate_symbol(self, reference: str, degrees: int = 180,
                      attach_wires: bool = True) -> Dict[str, Any]:
        """Rotate a placed symbol and re-attach any wires on its pins.

        This fixes the "connector drawn backwards" defect: a connector whose
        pins face into the wire (wire crosses the body).  Rotating 180 deg
        flips the pins to the wire side.  Because a symbol rotation moves the
        pins but NOT the wires, we detect wire endpoints sitting on the old
        pin positions and snap them onto the matching (by pin number) new pin
        positions, preserving connectivity.

        ``degrees`` is snapped to the nearest of 0/90/180/270.  ``_SSO_DEG``
        maps KiCad's orientation enum -> degrees; we invert it here.
        """
        self._push_undo()
        # nearest allowed angle
        allowed = (0, 90, 180, 270)
        deg = min(allowed, key=lambda d: abs((d - degrees) % 360))
        # enum -> deg is not 1:1 (0 and 1 both mean 0 deg); pick the enum
        # that maps to our target degree.
        deg_enum = next((k for k, v in self._SSO_DEG.items() if v == deg), 0)

        sch = self._sch()
        target = None
        for s in sch.get_symbols():
            if s.reference_field.text.value == reference:
                target = s
                break
        if target is None:
            raise ValueError(f"Symbol {reference!r} not found")

        before = {p["number"]: (p["x_mm"], p["y_mm"])
                  for p in self.get_pin_positions(reference)["pins"]}
        old_enum = int(target.proto.transform.orientation)
        target.proto.transform.orientation = deg_enum
        try:
            sch.update_items(target)
        except (AttributeError, ValueError, NotImplementedError):
            pass
        after = {p["number"]: (p["x_mm"], p["y_mm"])
                 for p in self.get_pin_positions(reference)["pins"]}

        moved_wires = 0
        if attach_wires:
            tol = 0.6  # mm
            for it in sch.get_items():
                if type(it).__name__ != "SchematicLine":
                    continue
                sx, sy = it.start.x / 1_000_000, it.start.y / 1_000_000
                ex, ey = it.end.x / 1_000_000, it.end.y / 1_000_000
                for num, (ox, oy) in before.items():
                    nx, ny = after.get(num, (ox, oy))
                    if (nx, ny) == (ox, oy):
                        continue
                    # snap whichever endpoint is on the old pin position
                    if abs(sx - ox) <= tol and abs(sy - oy) <= tol:
                        it.start = _vec(nx, ny)
                        moved_wires += 1
                    if abs(ex - ox) <= tol and abs(ey - oy) <= tol:
                        it.end = _vec(nx, ny)
                        moved_wires += 1
            try:
                sch.update_items(target)
            except (AttributeError, ValueError, NotImplementedError):
                pass
        return {"ok": True, "reference": reference,
                "degrees": deg, "old_enum": old_enum, "new_enum": deg_enum,
                "pins_before": before, "pins_after": after,
                "wires_reattached": moved_wires}

    def set_value(self, reference: str, value: str) -> bool:
        self._push_undo()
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
        self._push_undo()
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
        self._push_undo()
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

    def fix_symbol_lib_ids(self) -> Dict[str, Any]:
        """Repair symbols whose cached library id lost its nickname (``:R_2``).

        Some early placement paths left the instance's ``proto.lib_id`` empty
        and the cached definition named ``R_2`` / ``PWR_FLAG_1``.  KiCad still
        draws them, but ERC reports "symbol library '' not found".  This tool
        maps those names back to the standard library entry (Device:R,
        power:PWR_FLAG, ...) and writes both the instance id and the cached
        definition id through IPC.  No pins or wires are touched.
        """
        import re
        self._push_undo()
        sch = self._sch()
        known = {
            "R": "Device", "C": "Device", "L": "Device", "LED": "Device",
            "D": "Device", "D_Schottky": "Device", "D_Zener": "Device",
            "PWR_FLAG": "power", "+5V": "power", "+3V3": "power",
            "GND": "power", "VCC": "power",
        }
        all_ids = None
        changes = []
        for sym in sch.get_symbols():
            ref = sym.reference_field.text.value
            try:
                lib_id = str(sym.definition.id)
            except Exception:
                continue
            nick, _, name = lib_id.partition(":")
            if nick:
                continue
            base = re.sub(r"_\d+$", "", name)
            library = known.get(base)
            if not library:
                if all_ids is None:
                    try:
                        all_ids = self.list_symbols("", limit=100000)
                    except Exception:
                        all_ids = []
                exact = [i for i in all_ids if i.endswith(":" + base)]
                if len(exact) == 1:
                    library, base = exact[0].split(":", 1)
            if not library:
                continue
            sym.proto.lib_id.library_nickname = library
            sym.proto.lib_id.entry_name = base
            sym.definition.id.library = library
            sym.definition.id.name = base
            try:
                sch.update_items(sym)
            except (AttributeError, ValueError, NotImplementedError):
                pass
            changes.append({"reference": ref, "from": lib_id,
                            "to": f"{library}:{base}"})
        return {"ok": True, "fixed": len(changes), "details": changes}

    def get_footprints(self) -> Dict[str, str]:
        """Return {reference: footprint lib_id} for all symbols with an assignment."""
        out: Dict[str, str] = {}
        for sym in self._sch().get_symbols():
            fp = sym.footprint_field.text.value
            if fp:
                out[sym.reference_field.text.value] = fp
        return out

    def add_wire(self, x1: float, y1: float, x2: float, y2: float,
                 bus: bool = False, snap_to_pins: bool = True,
                 orthogonal: bool = True) -> Dict[str, Any]:
        """Draw a wire between two points (mm).

        ``snap_to_pins`` (default True) prevents the "wire jammed into symbol
        body" defect: if an endpoint lands inside a component body but not on
        any real pin, it is snapped to the nearest pin (within 4mm).

        ``orthogonal`` (default True) prevents DIAGONAL wires: if the two
        endpoints differ in both x and y, the wire is split into horizontal /
        vertical segments via ``overlap.orthogonal_waypoints`` (which routes
        around component bodies).  Set False to draw a raw straight segment.
        """
        from . import overlap as ov
        self._push_undo()
        snapped = []
        comps = self._collect_component_boxes() if (snap_to_pins or orthogonal) else []
        if snap_to_pins:
            pins_by_ref = {}
            for c in comps:
                r = self.get_pin_positions(c.label)
                if r.get("ok"):
                    pins_by_ref[c.label] = r["pins"]
            adj = []
            for label, (px, py) in (("start", (x1, y1)), ("end", (x2, y2))):
                hit = None
                for comp in comps:
                    cl, ct, cr, cb = comp.aabb()
                    cl += 0.15; cr -= 0.15; ct += 0.15; cb -= 0.15
                    if not (cl < px < cr and ct < py < cb):
                        continue
                    best, bp = float("inf"), None
                    for p in pins_by_ref.get(comp.label, []):
                        d = ((p["x_mm"] - px) ** 2 + (p["y_mm"] - py) ** 2) ** 0.5
                        if d < best:
                            best, bp = d, p
                    if bp is not None and best <= 4.0:
                        hit = (bp["x_mm"], bp["y_mm"], comp.label,
                               bp["number"], round(best, 2))
                    break
                if hit:
                    snapped.append({"endpoint": label, "from": [px, py],
                                    "to": [hit[0], hit[1]], "ref": hit[2],
                                    "pin": hit[3], "dist_mm": hit[4]})
                    adj.append((hit[0], hit[1]))
                else:
                    adj.append((px, py))
            x1, y1 = adj[0]
            x2, y2 = adj[1]

        # Build the list of orthogonal segments.
        is_diag = abs(x2 - x1) > 1e-6 and abs(y2 - y1) > 1e-6
        if orthogonal and is_diag:
            pts = ov.orthogonal_waypoints(x1, y1, x2, y2, comps)
        else:
            pts = [(x1, y1), (x2, y2)]

        ids = []
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            line = SchematicLine()
            line.start = _vec(ax, ay)
            line.end = _vec(bx, by)
            line.type = SchematicLineType.SLT_BUS if bus else SchematicLineType.SLT_WIRE
            created = self._sch().create_items(line)[0]
            ids.append(str(created.id))
        return {"ok": True, "ids": ids, "id": ids[0] if ids else None,
                "segments": len(ids), "waypoints": [[round(a, 3), round(b, 3)] for a, b in pts],
                "was_diagonal": is_diag, "snapped": snapped}

    def add_junction(self, x: float, y: float) -> str:
        """Add a junction at (x, y) mm.

        KiCad only persists a junction when at least three wire endpoints are
        already present at that coordinate.  Create ALL wires first, then add
        junctions as a final pass; adding a junction before the last wire that
        meets there will silently drop it on save.  Split through-wires at the
        tap point so the junction sits on shared wire endpoints.
        """
        self._push_undo()
        j = Junction()
        j.position = _vec(x, y)
        return str(self._sch().create_items(j)[0].id)

    def _nearest_wire_endpoint(self, x_mm: float, y_mm: float,
                               tol_mm: float = 3.0):
        """Find the nearest electrical wire endpoint and its inward direction.

        Labels must sit exactly ON a wire endpoint to connect; otherwise KiCad
        shows a dangling end square (the exact VOUT defect).  Returns
        ``(x, y, dir_x, dir_y)`` where ``(dir_x, dir_y)`` is a unit vector
        pointing from the endpoint *along* the wire (towards its other end).
        The direction lets :meth:`add_label` mirror the text so it lies over
        the wire instead of hanging off the disconnected end.  Returns None
        when no wire endpoint is within tol_mm.
        """
        sch = self._sch()
        best, best_d, best_dir = None, tol_mm, (0.0, 0.0)
        for it in sch.get_items():
            if type(it).__name__ != "SchematicLine":
                continue
            if int(it.type) != int(SchematicLineType.SLT_WIRE):
                continue  # graphic lines carry no net
            for pt, other in ((it.start, it.end), (it.end, it.start)):
                px, py = _nm_to_mm(pt.x), _nm_to_mm(pt.y)
                d = ((px - x_mm) ** 2 + (py - y_mm) ** 2) ** 0.5
                if d < best_d:
                    best_d = d
                    best = (px, py)
                    vx = _nm_to_mm(other.x) - px
                    vy = _nm_to_mm(other.y) - py
                    length = (vx * vx + vy * vy) ** 0.5
                    best_dir = (vx / length, vy / length) if length else (0.0, 0.0)
        if best is None:
            return None
        return (best[0], best[1], best_dir[0], best_dir[1])

    def add_label(self, text: str, x: float, y: float, rotation: int = 0,
                  snap: bool = True) -> str:
        """Add a local net label at (x, y) mm — connected on the first try.

        With ``snap=True`` (default), the label is moved to the nearest wire
        endpoint within 3 mm, so it attaches to the wire instead of leaving
        a dangling-end square.  The label is then *mirrored* (via ``spin_style``,
        NOT the ``mirrored`` flag — that flips the glyphs into "TUOV") so its
        connection anchor sits on the side where the wire actually runs:

          * wire comes from the LEFT  -> ``SLSS_LEFT`` (anchor at text's RIGHT
            edge): "VOUT" renders ABOVE the wire, text extending left;
          * wire comes from the RIGHT -> ``SLSS_RIGHT`` (anchor at text's LEFT).

        KiCad derives a label's angle/justification from ``spin_style``; setting
        ``text.attributes.angle`` / ``horizontal_alignment`` is ignored for
        labels.  ``SLSS_LEFT`` is the "left-right mirror" fix that guarantees a
        wire beneath the glyphs and no dangling stub.
        """
        self._push_undo()
        dir_x = 0.0
        dir_y = 0.0
        if snap:
            ep = self._nearest_wire_endpoint(x, y)
            if ep is not None:
                x, y, dir_x, dir_y = ep
        lbl = LocalLabel()
        lbl.text.value = text
        lbl.position = _vec(x, y)
        # A label's orientation comes from spin_style; KiCad overwrites any
        # angle/horizontal_alignment set on the text attributes.  Choose the
        # style so the text extends BACK over the wire (anchor on wire side).
        from kipy.proto.schematic.schematic_types_pb2 import SchematicLabelSpinStyle as Spin
        if abs(dir_x) >= abs(dir_y):
            # Horizontal wire: mirror so text sits above it.
            lbl.spin_style = Spin.SLSS_LEFT if dir_x < 0 else Spin.SLSS_RIGHT
        else:
            # Vertical wire: text runs up/down the wire direction.
            lbl.spin_style = Spin.SLSS_UP if dir_y < 0 else Spin.SLSS_BOTTOM
        created = self._sch().create_items(lbl)[0]
        return str(created.id)

    def fix_label(self, text: str, snap: bool = True) -> Dict[str, Any]:
        """Repair an existing local label: connect + mirror it correctly.

        Finds the first ``LocalLabel`` whose text equals ``text``, moves its
        anchor onto the nearest wire endpoint and mirrors the glyphs to the
        side the wire actually runs on (same rule as :meth:`add_label`).

        This repairs labels placed before the mirror fix — e.g. a "VOUT" whose
        anchor is at a wire's left-to-right end but whose text was rendered
        to the RIGHT of that end, leaving no wire beneath it.  Uses
        ``spin_style`` (the only label orientation KiCad actually honours).
        """
        from kipy.proto.schematic.schematic_types_pb2 import SchematicLabelSpinStyle as Spin
        self._push_undo()

        sch = self._sch()
        target = None
        for it in sch.get_items():
            if type(it).__name__ != "LocalLabel":
                continue
            try:
                if it.text.value == text:
                    target = it
                    break
            except Exception:
                pass
        if target is None:
            raise ValueError(f"No local label named {text!r} found on the sheet")

        x = _nm_to_mm(target.position.x)
        y = _nm_to_mm(target.position.y)
        snapped = False
        dir_x = dir_y = 0.0
        if snap:
            ep = self._nearest_wire_endpoint(x, y)
            if ep is not None:
                nx, ny, dir_x, dir_y = ep
                snapped = abs(nx - x) > 1e-6 or abs(ny - y) > 1e-6
                x, y = nx, ny
        # Mirror so the text extends back over the wire, anchor on wire side.
        if abs(dir_x) >= abs(dir_y):
            spin = Spin.SLSS_LEFT if dir_x < 0 else Spin.SLSS_RIGHT
            anchor_side = "right" if dir_x < 0 else "left"
        else:
            spin = Spin.SLSS_UP if dir_y < 0 else Spin.SLSS_BOTTOM
            anchor_side = "bottom" if dir_y < 0 else "top"
        target.position = _vec(x, y)
        target.spin_style = spin
        try:
            sch.update_items(target)
        except (AttributeError, ValueError, NotImplementedError):
            # 10.99 UpdateItemsResponse may not unpack; the update still applies.
            pass
        return {
            "text": text,
            "x": round(x, 3),
            "y": round(y, 3),
            "snapped": snapped,
            "anchor": anchor_side,
            "spin_style": int(spin),
        }

    def move_label(self, text: str, x: float = None, y: float = None,
                   spin: int = None) -> Dict[str, Any]:
        """Move an existing local/global label and/or change its orientation.

        ``x``/``y`` are absolute schematic mm; omitted axes stay unchanged.
        ``spin`` is a ``SchematicLabelSpinStyle`` int: 1=LEFT (at 180, text
        extends left), 2=UP (at 90, vertical text extends up), 3=RIGHT
        (at 0, extends right), 4=BOTTOM (at 270, vertical extends down).
        This is the way to un-jam a vertical label sitting on a symbol: flip
        it from UP to BOTTOM so the glyphs run away from the body.
        """
        self._push_undo()
        sch = self._sch()
        target = None
        for it in sch.get_items():
            if type(it).__name__ not in ("LocalLabel", "GlobalLabel"):
                continue
            try:
                if it.text.value == text:
                    target = it
                    break
            except Exception:
                pass
        if target is None:
            raise ValueError(f"No label named {text!r} found on the sheet")
        ox = _nm_to_mm(target.position.x)
        oy = _nm_to_mm(target.position.y)
        nx = ox if x is None else float(x)
        ny = oy if y is None else float(y)
        target.position = _vec(nx, ny)
        old_spin = None
        try:
            old_spin = int(target.spin_style)
        except Exception:
            pass
        if spin is not None:
            # Protobuf enum field accepts a plain int value directly.
            target.spin_style = int(spin)
        try:
            sch.update_items(target)
        except (AttributeError, ValueError, NotImplementedError):
            pass
        return {"ok": True, "text": text,
                "x": round(nx, 3), "y": round(ny, 3),
                "spin_style": int(target.spin_style),
                "previous": {"x": round(ox, 3), "y": round(oy, 3),
                             "spin_style": old_spin}}

    def move_symbol(self, reference: str, x: float = None, y: float = None,
                    degrees: int = None, mirror_x: bool = None,
                    mirror_y: bool = None,
                    attach_wires: bool = False) -> Dict[str, Any]:
        """Move/rotate/mirror a placed symbol, optionally re-attaching wires.

        Any axis/transform left as None is unchanged.  When ``attach_wires``
        is True, wire endpoints sitting on the symbol's OLD pin positions are
        snapped to the corresponding NEW pin positions (matched by pin
        number), preserving connectivity through a move/rotation.

        This fixes the connector case where the symbol was rotated but the
        wires stayed at the old pin coordinates (leaving pins unconnected).
        """
        self._push_undo()
        sch = self._sch()
        target = None
        for s in sch.get_symbols():
            if s.reference_field.text.value == reference:
                target = s
                break
        if target is None:
            raise ValueError(f"Symbol {reference!r} not found")

        before = {p["number"]: (p["x_mm"], p["y_mm"])
                  for p in self.get_pin_positions(reference)["pins"]}
        old = {"x": round(target.position.x / 1_000_000, 3),
               "y": round(target.position.y / 1_000_000, 3),
               "orientation": int(target.proto.transform.orientation),
               "mirror_x": bool(target.proto.transform.mirror_x),
               "mirror_y": bool(target.proto.transform.mirror_y)}

        nx = target.position.x / 1_000_000 if x is None else float(x)
        ny = target.position.y / 1_000_000 if y is None else float(y)
        target.position = _vec(nx, ny)
        if degrees is not None:
            deg = min((0, 90, 180, 270),
                      key=lambda d: abs((d - int(degrees)) % 360))
            target.proto.transform.orientation = next(
                (k for k, v in self._SSO_DEG.items() if v == deg), 0)
        if mirror_x is not None:
            target.proto.transform.mirror_x = bool(mirror_x)
        if mirror_y is not None:
            target.proto.transform.mirror_y = bool(mirror_y)
        try:
            sch.update_items(target)
        except (AttributeError, ValueError, NotImplementedError):
            pass

        after = {p["number"]: (p["x_mm"], p["y_mm"])
                 for p in self.get_pin_positions(reference)["pins"]}
        moved_wires = 0
        # NOTE: get_pin_positions is reliable for rotation but NOT for
        # mirrored symbols (KiCad's mirror changes the electrical anchor in a
        # way the library-offset transform does not model).  Auto-reattaching
        # wires on a mirror would place them at WRONG coordinates and silently
        # disconnect the part.  Refuse and warn instead.
        mirrored = bool(target.proto.transform.mirror_x or
                        target.proto.transform.mirror_y)
        if attach_wires and mirrored:
            try:
                sch.update_items(target)
            except Exception:
                pass
            return {"ok": False,
                    "error": ("attach_wires is unsafe with mirrored symbols: "
                              "pin->wire coordinate mapping is unreliable. "
                              "Move the wires manually with "
                              "sch_move_wire_endpoint, or rotate instead of "
                              "mirror."),
                    "pins_after": after, "wires_reattached": 0}
        if attach_wires:
            tol = 0.6
            wires_to_update = []
            for it in sch.get_items():
                if (type(it).__name__ != "SchematicLine"
                        or int(getattr(it, "type", 0)) != int(SchematicLineType.SLT_WIRE)):
                    continue
                sx, sy = it.start.x / 1_000_000, it.start.y / 1_000_000
                ex, ey = it.end.x / 1_000_000, it.end.y / 1_000_000
                changed = False
                for num, (ox, oy) in before.items():
                    npt = after.get(num)
                    if not npt or npt == (ox, oy):
                        continue
                    if abs(sx - ox) <= tol and abs(sy - oy) <= tol:
                        it.start = _vec(npt[0], npt[1]); changed = True
                    if abs(ex - ox) <= tol and abs(ey - oy) <= tol:
                        it.end = _vec(npt[0], npt[1]); changed = True
                if changed:
                    wires_to_update.append(it)
                    moved_wires += 1
            if wires_to_update:
                try:
                    sch.update_items(wires_to_update)
                except (AttributeError, ValueError, NotImplementedError):
                    pass
        return {"ok": True, "reference": reference,
                "x": round(nx, 3), "y": round(ny, 3),
                "orientation": int(target.proto.transform.orientation),
                "mirror_x": bool(target.proto.transform.mirror_x),
                "mirror_y": bool(target.proto.transform.mirror_y),
                "pins_before": before, "pins_after": after,
                "wires_reattached": moved_wires, "previous": old}

    def _find_clear_position(self, box, step_mm: float = 2.54,
                             max_try: int = 40) -> Tuple[float, float]:
        """Nudge a text box downward until it no longer overlaps existing text.

        Keeps the requested x; only y changes, stepping down one grid at a
        time.  Returns the adjusted centre (x, y) in mm.
        """
        from . import overlap as ov

        existing = self._collect_textboxes()
        cx, cy = box.x, box.y
        for _ in range(max_try):
            cand = ov.TextBox(kind=box.kind, label=box.label, x=cx, y=cy,
                              w=box.w, h=box.h, angle=box.angle, owner=box.owner)
            hit = any(ov.overlap_area(cand, e) > 0.05 for e in existing)
            if not hit:
                break
            cy += step_mm
        return cx, cy

    def add_text(self, text: str, x: float, y: float, size_mm: float = 1.27,
                 avoid_overlap: bool = False) -> str:
        """Add free graphic text at (x, y) mm.

        With ``avoid_overlap=True``, automatically shift the text downward to
        the nearest clear grid position so the first draw is already clean.
        """
        self._push_undo()
        if avoid_overlap:
            from . import overlap as ov
            box = ov.make_textbox(text, x, y, size_mm,
                                  h_align=1, v_align=2, kind="text", label=text)
            nx, ny = self._find_clear_position(box)
            x, y = nx, ny
        t = SchematicText()
        t.value = text
        t.position = _vec(x, y)
        created = self._sch().create_items(t)[0]
        return str(created.id)

    def add_no_connect(self, x: float, y: float) -> str:
        from kipy.schematic_types import NoConnectMarker
        self._push_undo()

        nc = NoConnectMarker()
        nc.position = _vec(x, y)
        return str(self._sch().create_items(nc)[0].id)

    # ------------------------------------------------------------------ overlap
    def _collect_textboxes(self) -> List[Any]:
        """Collect every visible text item on the sheet as overlap.TextBox."""
        from . import overlap as ov

        boxes: List[Any] = []
        sch = self._sch()

        def add(tx, x, y, kind, label, owner="", proto_visible=None,
                angle_override=None, h_align_override=None,
                v_align_override=None):
            if tx is None:
                return
            try:
                value = tx.value
            except Exception:
                return
            if not value:
                return
            at = tx.attributes
            # Field text.attributes.visible is deprecated (always True in
            # KiCad 10.99); the field's own proto.visible is the real flag.
            if proto_visible is False:
                return
            if proto_visible is None and not getattr(at, "visible", True):
                return
            angle = (angle_override if angle_override is not None else
                     float(getattr(getattr(at, "angle", None), "value", 0) or 0))
            h_align = (h_align_override if h_align_override is not None else
                       int(getattr(at, "horizontal_alignment", 2)))
            v_align = (v_align_override if v_align_override is not None else
                       int(getattr(at, "vertical_alignment", 2)))
            boxes.append(ov.make_textbox(
                text=value,
                x_mm=_nm_to_mm(x), y_mm=_nm_to_mm(y),
                size_mm=_nm_to_mm(getattr(at.size, "x", _mm(1.27))),
                h_align=h_align, v_align=v_align, angle=angle,
                kind=kind, label=label, owner=owner,
            ))

        # Labels: KiCad derives the ROTATION from spin_style; the
        # text.attributes.angle is NOT authoritative for labels (it is even
        # read-only).  Justification, however, IS trustworthy on the label's
        # own text.attributes (e.g. a `justify left bottom` label really has
        # h_align=1, v_align=3).  Using center/center for vertical labels was
        # a bug: a `(at x y 90) + justify left bottom` label extends UPWARD
        # from its anchor ~7mm, but we measured it straddling the anchor, so
        # a label sitting on top of a resistor looked clear and was missed.
        # => only override the ANGLE; keep h_align/v_align from attributes.
        _label_spin_angle = {
            SchematicLabelSpinStyle.SLSS_LEFT:   0.0,   # at 180 (AABB same as 0)
            SchematicLabelSpinStyle.SLSS_RIGHT:  0.0,   # at 0
            SchematicLabelSpinStyle.SLSS_UP:     90.0,  # at 90: vertical, extends up
            SchematicLabelSpinStyle.SLSS_BOTTOM: 90.0,  # at 270: vertical, extends down
        }

        # Free text + labels
        for it in sch.get_items():
            t = type(it).__name__
            if t in ("SchematicText", "LocalLabel", "GlobalLabel"):
                kw = {}
                if t in ("LocalLabel", "GlobalLabel"):
                    try:
                        spin = int(it.spin_style)
                    except Exception:
                        spin = 0
                    if spin in _label_spin_angle:
                        # Only the angle is spin-derived; keep the real
                        # justify from text.attributes so vertical labels
                        # extending up/down from their anchor are measured
                        # on the correct side (see bug note above).
                        kw["angle_override"] = _label_spin_angle[spin]
                add(getattr(it, "text", None), it.position.x, it.position.y,
                    {"SchematicText": "text", "LocalLabel": "label",
                     "GlobalLabel": "global_label"}[t],
                    getattr(it.text, "value", "") if hasattr(it, "text") else "",
                    **kw)

        # Symbol fields (reference / value / footprint)
        for sym in sch.get_symbols():
            try:
                ref = sym.reference_field.text.value
            except Exception:
                ref = "?"
            for fname in ("reference_field", "value_field", "footprint_field"):
                fld = getattr(sym, fname, None)
                if fld is None:
                    continue
                # Real visibility flag lives on the field proto.
                try:
                    vis = bool(fld.proto.visible)
                except Exception:
                    vis = None
                add(getattr(fld, "text", None),
                    fld.text.position.x, fld.text.position.y,
                    "field", f"{ref}.{fname.split('_')[0]}", owner=ref,
                    proto_visible=vis)
        return boxes

    def _collect_component_boxes(self) -> List[Any]:
        """Body AABBs of every ORDINARY component (resistors, caps, diodes,
        connectors, ICs...), from the symbol definition's graphic shapes.

        Each shape exposes ``.bounding_box()`` (library-local Box2).  We take
        its 4 corners, apply the same mirror+rotate+translate transform as
        ``get_pin_positions``, and feed all corners to
        ``overlap.component_body_box``.  Power symbols (``#`` references) are
        skipped: those use the fixed ``power_symbol_box`` glyph boxes.
        """
        from . import overlap as ov
        out: List[Any] = []
        for sym in self._sch().get_symbols():
            ref = sym.reference_field.text.value
            if not ref or ref.startswith("#"):
                continue
            proto = sym.proto
            try:
                lib = str(sym.definition.id)
                if ":" not in lib:
                    lib = f"{proto.lib_id.library_nickname}:{proto.lib_id.entry_name}"
            except Exception:
                lib = ""
            deg = self._SSO_DEG.get(int(proto.transform.orientation), 0)
            mx = bool(proto.transform.mirror_x)
            my = bool(proto.transform.mirror_y)
            sx, sy = sym.position.x / 1_000_000, sym.position.y / 1_000_000
            rad = math.radians(deg)
            ca, sa = math.cos(rad), math.sin(rad)
            corners: List[Tuple[float, float]] = []
            for ch in sym.definition.items:
                item = getattr(ch, "item", None)
                if type(item).__name__ != "SchematicGraphicShape":
                    continue
                try:
                    bb = item.shape.bounding_box()
                except Exception:
                    continue
                x, y = bb.pos.x / 1_000_000, bb.pos.y / 1_000_000
                w, h = bb.size.x / 1_000_000, bb.size.y / 1_000_000
                for cx, cy in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
                    if mx:
                        cx = -cx
                    if my:
                        cy = -cy
                    corners.append((sx + cx * ca - cy * sa,
                                    sy + cx * sa + cy * ca))
            box = ov.component_body_box(ref, lib, corners)
            if box is not None:
                out.append(box)
        return out

    def check_overlaps(self, min_area: float = 0.05) -> Dict[str, Any]:
        """Detect ALL overlaps on the current schematic in one pass:
          - text vs text (labels, notes, symbol fields)
          - power symbol vs power symbol (e.g. PWR_FLAG on top of +5V)
          - wire crossing a power symbol body (line-over-glyph)
          - visible text on a power symbol body
          - visible text/label on an ORDINARY component body (R/C/D/J/U...)

        ``count == 0`` / ``clean == true`` means the sheet has no overlap —
        draw once, verify once, no manual cleanup needed.
        """
        from . import overlap as ov

        sch = self._sch()
        boxes = self._collect_textboxes()
        pairs = ov.overlap_pairs(boxes, min_area=min_area)

        # Collect power-symbol bodies and wire segments.
        symbols: List[Any] = []
        for sym in sch.get_symbols():
            try:
                lib = str(sym.definition.id)
            except Exception:
                continue
            ref = sym.reference_field.text.value
            box = ov.power_symbol_box(lib, _nm_to_mm(sym.position.x),
                                      _nm_to_mm(sym.position.y),
                                      label=f"{ref}({lib})")
            if box is not None:
                symbols.append(box)
        wires: List[Tuple[float, float, float, float]] = []
        for it in sch.get_items():
            if type(it).__name__ == "SchematicLine":
                wires.append((_nm_to_mm(it.start.x), _nm_to_mm(it.start.y),
                              _nm_to_mm(it.end.x), _nm_to_mm(it.end.y)))
        symbol_pairs = ov.symbol_overlaps(symbols, boxes, wires, min_area=min_area)

        # Ordinary component bodies (R/C/D/J/U...) — labels and foreign
        # fields sitting on them were invisible to every check above.
        components = self._collect_component_boxes()
        comp_pairs = ov.text_on_components(components, boxes,
                                           min_area=min_area)

        # "Crowding" = text that is visually jammed but whose AABBs do not
        # strictly intersect (e.g. one axis overlaps by ~0.2 mm while the
        # other is still ~2 mm apart).  Pure overlap_pairs() misses these;
        # this is the D3/FLG10, R5/MCU_HOLD, D6/MCU_KEY class of defect.
        crowd = ov.crowding_pairs(boxes)

        all_overlaps = list(pairs) + list(symbol_pairs) + list(comp_pairs)
        return {
            "text_items": len(boxes),
            "power_symbols": len(symbols),
            "components": len(components),
            "wires": len(wires),
            "text_overlaps": len(pairs),
            "symbol_overlaps": len(symbol_pairs),
            "component_overlaps": len(comp_pairs),
            "count": len(all_overlaps),
            "overlaps": all_overlaps,
            "crowding_count": len(crowd),
            "crowding": crowd,
            "clean": len(all_overlaps) == 0 and len(crowd) == 0,
        }

    def _collect_wires(self):
        """Return all electrical wire items (mm endpoints) + their IPC items."""
        wires, items = [], []
        for it in self._sch().get_items():
            if type(it).__name__ != "SchematicLine":
                continue
            if int(it.type) != int(SchematicLineType.SLT_WIRE):
                continue  # graphic lines carry no net
            wires.append((_nm_to_mm(it.start.x), _nm_to_mm(it.start.y),
                          _nm_to_mm(it.end.x), _nm_to_mm(it.end.y)))
            items.append(it)
        return wires, items

    def _collect_pin_positions(self) -> List[Tuple[float, float]]:
        """Absolute positions (mm) of every placed symbol pin.

        The 10.99 API does not expose pins on a placed instance, so we combine
        the library definition's pin offsets with the instance transform.
        KiCad symbol coordinates are Y-up, so a library pin at y=+3.81 renders
        3.81 mm *above* the origin (screen y-3.81).
        """
        points: List[Tuple[float, float]] = []
        for sym in self._sch().get_symbols():
            try:
                ox, oy = _nm_to_mm(sym.position.x), _nm_to_mm(sym.position.y)
                tf = sym.transform
                orient = int(tf.orientation)
                mx, my = bool(tf.mirror_x), bool(tf.mirror_y)
                pins = list(sym.definition.pins)
            except Exception:
                continue
            for p in pins:
                try:
                    lx, ly = _nm_to_mm(p.position.x), _nm_to_mm(p.position.y)
                except Exception:
                    continue
                # KiCad library Y is up; schematic Y is down.
                dx, dy = lx, -ly
                if orient == 3:      # SSO_180
                    dx, dy = -dx, -dy
                elif orient == 2:    # SSO_90
                    dx, dy = -dy, dx
                elif orient == 4:    # SSO_270
                    dx, dy = dy, -dx
                if mx:
                    dx = -dx
                if my:
                    dy = -dy
                points.append((ox + dx, oy + dy))
        return points

    def check_junctions(self, tol_mm: float = 0.02) -> Dict[str, Any]:
        """Find every wire T-connection that is missing a junction dot.

        Pins are counted as branches, so a T of two wire ends + a supply pin
        is detected.  ``missing_count == 0`` / ``clean == true`` means all
        joins have dots.  Call after drawing ALL wires (a junction added before
        its last supporting wire is dropped on save).
        """
        from . import junctions as jn
        wires, _ = self._collect_wires()
        existing = [(_nm_to_mm(it.position.x), _nm_to_mm(it.position.y))
                    for it in self._sch().get_items()
                    if type(it).__name__ == "Junction"]
        pins = self._collect_pin_positions()
        missing = jn.find_missing_junctions(wires, existing, tol_mm, pins)
        return {
            "wires": len(wires),
            "junctions": len(existing),
            "pins": len(pins),
            "missing_count": len(missing),
            "missing": [m.as_dict() for m in missing],
            "clean": len(missing) == 0,
        }

    def auto_fix_junctions(self, tol_mm: float = 0.02) -> Dict[str, Any]:
        """Split through-wires at T-taps and add every missing junction.

        Safety: each coordinate is repaired AT MOST once (tracked in ``done``)
        and there is a hard iteration cap, so a tap whose junction KiCad refuses
        to persist can never spin forever duplicating wires.  Geometry is
        re-read each pass because splitting changes wire indices.
        """
        self._push_undo()
        prev = self._undo_enabled
        self._undo_enabled = False  # inner add_wire/add_junction must not re-push
        try:
            return self._auto_fix_junctions_impl(tol_mm)
        finally:
            self._undo_enabled = prev

    def _auto_fix_junctions_impl(self, tol_mm: float) -> Dict[str, Any]:
        from . import junctions as jn
        sch = self._sch()
        added: List[dict] = []
        done: List[Tuple[float, float]] = []  # coords already repaired
        split = 0
        skipped: List[dict] = []

        def seen(x, y):
            return any(abs(x - px) < tol_mm and abs(y - py) < tol_mm
                       for px, py in done)

        for _ in range(64):
            rep = self.check_junctions(tol_mm)
            if rep["clean"]:
                break
            # Pick the first missing site we have NOT already attempted.
            site = next((s for s in rep["missing"]
                         if not seen(s["x"], s["y"])), None)
            if site is None:
                # Every reported site was already repaired -> KiCad is not
                # persisting a dot there. Stop instead of looping forever.
                skipped = rep["missing"]
                break
            x, y = site["x"], site["y"]
            done.append((x, y))  # mark BEFORE mutating, so no repeat

            wires, items = self._collect_wires()
            pins = self._collect_pin_positions()
            # Fresh detection (no junctions) to get accurate split indices.
            fresh = jn.find_missing_junctions(wires, [], tol_mm, pins)
            target = next((m for m in fresh
                           if abs(m.x - x) < tol_mm and abs(m.y - y) < tol_mm),
                          None)
            if target is None:
                continue
            for wi in target.split_wires:
                if wi >= len(items):
                    continue
                w = wires[wi]
                sch.remove_items([items[wi]])
                self.add_wire(w[0], w[1], x, y)
                self.add_wire(x, y, w[2], w[3])
                split += 1
            self.add_junction(x, y)
            added.append({"x": x, "y": y, "split": len(target.split_wires)})
            time.sleep(0.1)

        remaining = self.check_junctions(tol_mm)
        return {
            "junctions_added": len(added),
            "wires_split": split,
            "details": added,
            "remaining_missing": remaining["missing_count"],
            "unfixable": skipped,
            "clean": remaining["clean"],
        }

    def auto_fix_overlaps(self, step_mm: float = 2.54, max_iter: int = 12) -> Dict[str, Any]:
        """Auto-resolve text overlaps by nudging the lower item downward.

        Only *free text* (SchematicText) and labels are moved — symbol fields
        are left alone because moving them can break part identification.  For
        fields, use ``set_symbol_field`` explicitly.  Returns the number of
        moves and the remaining overlap count.
        """
        self._push_undo()
        from . import overlap as ov

        sch = self._sch()
        movable = {}  # id(box-target) -> (item, kind)
        for it in sch.get_items():
            if type(it).__name__ in ("SchematicText", "LocalLabel", "GlobalLabel"):
                movable[id(it)] = it

        moved = 0
        for _ in range(max_iter):
            boxes = self._collect_textboxes()
            pairs = ov.overlap_pairs(boxes, min_area=0.05)
            if not pairs:
                break
            # Try to move the lower-priority of the pair (free text > label).
            progress = False
            for p in pairs:
                a_lbl, b_lbl = p["a"]["label"], p["b"]["label"]
                target = None
                for it in movable.values():
                    val = getattr(getattr(it, "text", None), "value", "")
                    if val == b_lbl or val == a_lbl:
                        target = it
                        break
                if target is None:
                    continue
                # Nudge downward by one grid step.
                pos = target.position
                target.position = _vec(_nm_to_mm(pos.x), _nm_to_mm(pos.y) + step_mm)
                try:
                    sch.update_items(target)
                except Exception:
                    continue
                moved += 1
                progress = True
                break
            if not progress:
                break
            time.sleep(0.15)  # let GUI repaint so the user sees the fix

        remaining = self.check_overlaps()["count"]
        return {"moves": moved, "remaining_overlaps": remaining,
                "clean": remaining == 0}

    def auto_layout_crowded_fields(
        self,
        gap_x: float = 2.0,
        gap_y: float = 2.0,
        step_mm: float = 2.54,
        max_iter: int = 20,
    ) -> Dict[str, Any]:
        """Separate text items that are visually crowded but not overlapping.

        Unlike ``auto_fix_overlaps`` (which only nudges free text/labels), this
        routine also moves *symbol fields* — the D3/FLG10, R5/MCU_HOLD,
        D6/MCU_KEY class of defect where a field value sits ~2 mm from a
        neighbouring label/field.  Fields are pinned (``allow_auto_place=False``)
        so KiCad does not snap them back.

        Movement policy:
          - Only move a field (net labels must stay snapped to wire endpoints).
          - If both items are fields, move the VALUE field (reference numbers
            are the primary identifier and kept stable).
          - Move along the tighter axis, away from the other box, in grid
            steps, re-checking after each move so we never overshoot into a
            new collision.
        """
        self._push_undo()
        from . import overlap as ov

        sch = self._sch()
        # Map (label, owner) -> the field text object + its symbol, so we can
        # move it precisely via set_symbol_field.
        field_map: Dict[Tuple[str, str], Tuple[Any, Any]] = {}
        for sym in sch.get_symbols():
            try:
                ref = sym.reference_field.text.value
            except Exception:
                continue
            for fname in ("reference_field", "value_field"):
                fld = getattr(sym, fname, None)
                if fld is None:
                    continue
                # Key must match _collect_textboxes()'s field label format:
                # f"{ref}.{fname.split('_')[0]}" (e.g. "R5.value").
                label = f"{ref}.{fname.split('_')[0]}"
                field_map[(label, ref)] = (fld, sym)

        def field_of(d):
            if d.get("kind") != "field" or not d.get("owner"):
                return None
            entry = field_map.get((d["label"], d["owner"]))
            return entry if entry else None  # (fld, sym)

        def crowd_score(crowd):
            """Lower is better: count + tightness of remaining crowding."""
            return len(crowd) + sum(
                max(0.0, c["gap_x_mm"] + 0.5) + max(0.0, c["gap_y_mm"] + 0.5)
                for c in crowd
            )

        moves: List[dict] = []
        for _ in range(max_iter):
            boxes = self._collect_textboxes()
            crowd = ov.crowding_pairs(boxes, gap_x, gap_y)
            if not crowd:
                break
            base_score = crowd_score(crowd)
            c = crowd[0]
            a, b = c["a"], c["b"]

            fa = field_of(a)
            fb = field_of(b)
            if fa is None and fb is None:
                # No movable field (e.g. label vs label) — can't fix safely.
                break
            if fa is not None and fb is not None:
                # Both fields: prefer moving the VALUE of the non-power one;
                # keep reference identifiers stable.
                if a["label"].lower().endswith(".value"):
                    mentry, other, mlabel = fa, b, a["label"]
                else:
                    mentry, other, mlabel = fb, a, b["label"]
            elif fa is not None:
                mentry, other, mlabel = fa, b, a["label"]
            else:
                mentry, other, mlabel = fb, a, b["label"]

            fld, _sym = mentry
            which = "value" if mlabel.lower().endswith(".value") else "reference"
            mowner = mlabel.split(".")[0]
            cur_x = fld.text.position.x / 1_000_000
            cur_y = fld.text.position.y / 1_000_000

            # Greedy: try 4 directions, accept the one that lowers the global
            # crowding score the most.  Only accept strict improvements, so
            # we can never oscillate back and forth between two positions.
            best = None
            for dx, dy in ((0, -step_mm), (0, step_mm),
                           (-step_mm, 0), (step_mm, 0)):
                nx, ny = cur_x + dx, cur_y + dy
                try:
                    self.set_symbol_field(mowner, which, nx, ny, auto_place=False)
                    trial = self._collect_textboxes()
                    tscore = crowd_score(ov.crowding_pairs(trial, gap_x, gap_y))
                    tov = self.check_overlaps()["count"]
                except Exception:
                    tscore, tov = base_score, 99
                # Reject moves that create a genuine overlap.
                score = tscore + (100 if tov > 0 else 0)
                if best is None or score < best[0]:
                    best = (score, nx, ny, tov)
                # Restore before trying next direction.
                try:
                    self.set_symbol_field(mowner, which, cur_x, cur_y,
                                          auto_place=False)
                except Exception:
                    pass
            if best is None or best[0] >= base_score:
                # No direction improves the situation — stop (avoid churn).
                break
            _, nx, ny, _ = best
            try:
                self.set_symbol_field(mowner, which, nx, ny, auto_place=False)
            except Exception:
                break
            moves.append({"reference": mowner, "field": which,
                          "x": round(nx, 2), "y": round(ny, 2),
                          "from": mlabel})
            time.sleep(0.12)

        rep = self.check_overlaps()
        return {
            "moves": len(moves),
            "details": moves,
            "remaining_crowding": rep["crowding_count"],
            "remaining_overlaps": rep["count"],
            "clean": rep["clean"],
        }

    # ------------------------------------------------------------------ ERC
    def run_erc(self, save_first: bool = True) -> Dict[str, Any]:
        """Run KiCad's Electrical Rules Check on the current schematic.

        ERC is a READ-ONLY check: we save the GUI document first (so the check
        sees the latest edits), then shell out to ``kicad-cli sch erc`` on the
        saved file.  No headless re-draw is involved — the GUI stays untouched.

        Returns every violation with type/severity/description/position, plus
        ``count`` and ``clean``.  Use it as the final gate after drawing.
        """
        import json as _json
        import os as _os
        import subprocess as _sp
        import tempfile
        from . import compat

        if save_first:
            try:
                self.save()
            except Exception:
                pass
        path = getattr(self, "_path", "")
        if not path or not _os.path.isfile(path):
            return {"ok": False, "error": f"Schematic file not found: {path}",
                    "count": -1, "clean": False}
        cli = None
        for cand in compat._candidate_cli_paths():
            if _os.path.isfile(cand):
                cli = cand
                break
        if not cli:
            return {"ok": False, "error": "kicad-cli not found",
                    "count": -1, "clean": False}
        out = _os.path.join(tempfile.gettempdir(), "kicad_mcp_erc.json")
        try:
            if _os.path.exists(out):
                _os.remove(out)
        except Exception:
            pass
        cmd = [cli, "sch", "erc", "--severity-all", "--format", "json",
               "-o", out, path]
        try:
            _sp.run(cmd, timeout=60, check=False, **compat._no_window_kwargs())
        except Exception as e:
            return {"ok": False, "error": str(e), "count": -1, "clean": False}
        violations: List[dict] = []
        try:
            data = _json.load(open(out, encoding="utf-8"))
            for sheet in data.get("sheets", []):
                for v in sheet.get("violations", []):
                    items = []
                    for it in v.get("items", []):
                        pos = it.get("pos", {})
                        items.append({
                            "description": it.get("description", ""),
                            "x": pos.get("x"), "y": pos.get("y"),
                        })
                    violations.append({
                        "type": v.get("type", ""),
                        "severity": v.get("severity", ""),
                        "description": v.get("description", ""),
                        "items": items,
                    })
        except Exception as e:
            return {"ok": False, "error": f"parse ERC report: {e}",
                    "count": -1, "clean": False}
        return {"ok": True, "count": len(violations),
                "clean": len(violations) == 0, "violations": violations}

    # ------------------------------------------------------------------ output
    def netlist(self, refresh: bool = True) -> Dict[str, Any]:
        """Return the connectivity netlist with each net's member ``ref-pin``
        nodes (e.g. ``U2-1``).

        Two pitfalls this addresses (both hit during real GUI drawing):

        * The 10.99 IPC connectivity cache is stale until the document is
          saved, so a net queried right after drawing looks unconnected.
          ``refresh`` (default True) saves first.
        * ``sch.get_netlist()`` only exposes net names + item KIIDs (wires and
          junctions), NOT which component pins belong to a net.  To give
          useful members we export KiCad's own XML netlist via kicad-cli (the
          same read-only approach as ``run_erc``) and parse ``<net>/<node>``.

        Falls back to IPC net names only if the CLI export fails.
        """
        import os as _os
        import subprocess as _sp
        import tempfile
        import xml.etree.ElementTree as _ET
        from . import compat

        if refresh:
            try:
                self.save()
            except Exception:
                pass
        path = getattr(self, "_path", "")
        cli = None
        for cand in compat._candidate_cli_paths():
            if _os.path.isfile(cand):
                cli = cand
                break

        if cli and path and _os.path.isfile(path):
            out = _os.path.join(tempfile.gettempdir(), "kicad_mcp_netlist.xml")
            cmd = [cli, "sch", "export", "netlist", "--format", "kicadxml",
                   "-o", out, path]
            try:
                _sp.run(cmd, timeout=60, check=False, **compat._no_window_kwargs())
                tree = _ET.parse(out)
                nets = []
                for net in tree.findall(".//net"):
                    nodes = [f"{n.get('ref')}-{n.get('pin')}"
                             for n in net.findall("node")]
                    nets.append({"name": net.get("name"), "sheets": 1,
                                 "nodes": sorted(nodes), "node_count": len(nodes)})
                if nets:
                    return {"count": len(nets), "nets": nets, "source": "cli"}
            except Exception:
                pass

        # Fallback: IPC net names only (no pin members available).
        nets = self._sch().get_netlist()
        return {"count": len(nets),
                "nets": [{"name": n.name, "sheets": len(n.sheets),
                          "nodes": [], "node_count": 0} for n in nets],
                "source": "ipc"}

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
