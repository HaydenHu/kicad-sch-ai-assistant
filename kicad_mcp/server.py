"""KiCad Schematic MCP server (stdio / streamable-http).

Exposes KiCad 11 / 10.99's official schematic IPC API as MCP tools so that any
MCP-capable agent (WorkBuddy, Claude Desktop, DSh, etc.) can draw schematics in
KiCad. All operations go through the IPC API -- no S-expression file generation.

KiCad 10 has no schematic IPC API; on a machine where only KiCad 10 is present
the server still starts but every schematic tool returns a clear "disabled"
error (see :mod:`compat`).

Run:
    python -m kicad_mcp.server                 # stdio (default)
    python -m kicad_mcp.server --transport streamable-http --port 8000
"""

from __future__ import annotations

import argparse
import json
import os
import traceback
from typing import Any, Dict, Optional

from mcp.server.fastmcp import FastMCP

from . import compat
from .bridge import IpcUnavailable, SchematicBridge

mcp = FastMCP("kicad-schematic")

# One active bridge per server process. MCP clients call tools sequentially.
_bridge: Optional[SchematicBridge] = None
_env: Optional[compat.KiCadEnv] = None
# "gui" (default): draw live in the eeschema window the user has open.
# "headless": private kicad-cli api-server, no visible window.
_mode = "gui"


def _env_check() -> Dict[str, Any]:
    global _env
    if _env is None:
        _env = compat.detect()
    return _env.summary()


def _get_bridge() -> SchematicBridge:
    global _bridge
    if _bridge is None:
        env = _env_check()
        if not env["mcp_enabled"]:
            raise RuntimeError(
                "KiCad schematic MCP is DISABLED: " + env["disabled_reason"]
            )
        _bridge = SchematicBridge(mode=_mode)
    return _bridge


def _ok(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def _err(exc: BaseException) -> str:
    return _ok({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


# ------------------------------------------------------------------- diagnostics
@mcp.tool()
def kicad_status() -> str:
    """Check whether the KiCad schematic MCP is enabled and which KiCad is used.

    Call this first. On KiCad 10 (no schematic IPC API) mcp_enabled is false and
    all drawing tools are disabled with an explanation.
    """
    try:
        s = _env_check()
        s["ok"] = True
        s["draw_mode"] = _mode
        return _ok(s)
    except Exception as e:
        return _err(e)


@mcp.tool()
def list_symbol_libraries(nickname: str = "", limit: int = 40) -> str:
    """List symbol lib_ids available in KiCad, optionally filtered by library nickname.

    Args:
        nickname: Library nickname filter, e.g. "Device" or "Transistor_BJT".
        limit: Maximum number of ids to return.
    """
    try:
        ids = _get_bridge().list_symbols(nickname, limit=limit)
        return _ok({"ok": True, "count": len(ids), "symbols": ids})
    except Exception as e:
        return _err(e)


@mcp.tool()
def search_symbols(query: str, limit: int = 30) -> str:
    """Search KiCad symbol libraries by substring, e.g. 'NPN', 'BC547', 'R'.

    Args:
        query: Substring or 'nickname:substring' such as 'Transistor_BJT:BC'.
        limit: Maximum results.
    """
    try:
        ids = _get_bridge().search_symbols(query, limit=limit)
        return _ok({"ok": True, "count": len(ids), "symbols": ids})
    except Exception as e:
        return _err(e)


@mcp.tool()
def list_footprint_libraries(nickname: str = "", limit: int = 40) -> str:
    """List available footprint lib_ids, optionally filtered by library nickname.

    Args:
        nickname: e.g. 'Resistor_SMD', 'Capacitor_SMD', 'Package_SO'.
        limit: Maximum results.
    """
    try:
        ids = _get_bridge().list_footprints(nickname, limit=limit)
        return _ok({"ok": True, "count": len(ids), "footprints": ids})
    except Exception as e:
        return _err(e)


@mcp.tool()
def search_footprints(query: str, limit: int = 30) -> str:
    """Search footprint libraries by substring, e.g. '0603', 'SOT-23', 'Resistor_SMD:R_'.

    Args:
        query: Substring or 'nickname:substring'.
        limit: Maximum results.
    """
    try:
        ids = _get_bridge().search_footprints(query, limit=limit)
        return _ok({"ok": True, "count": len(ids), "footprints": ids})
    except Exception as e:
        return _err(e)


# ------------------------------------------------------------------- document
@mcp.tool()
def create_schematic(path: str) -> str:
    """Create a new empty schematic at path and make it the active document.

    Args:
        path: Absolute .kicad_sch path (e.g. 'C:/projects/blink/blink.kicad_sch').
    """
    try:
        r = _get_bridge().open(path, create=True)
        r["ok"] = True
        return _ok(r)
    except Exception as e:
        return _err(e)


@mcp.tool()
def open_schematic(path: str) -> str:
    """Open an existing schematic and make it the active document."""
    try:
        r = _get_bridge().open(path, create=False)
        r["ok"] = True
        return _ok(r)
    except Exception as e:
        return _err(e)


@mcp.tool()
def save_schematic(path: str = "") -> str:
    """Save the active schematic. Optionally save as a different path."""
    try:
        saved = _get_bridge().save(path or None)
        return _ok({"ok": True, "path": saved})
    except Exception as e:
        return _err(e)


@mcp.tool()
def close_schematic() -> str:
    """Close the active schematic and stop its headless IPC server."""
    try:
        global _bridge
        if _bridge is not None:
            _bridge.close()
            _bridge = None
        return _ok({"ok": True})
    except Exception as e:
        return _err(e)


# ------------------------------------------------------------------- placement
@mcp.tool()
def place_symbol(
    lib_id: str,
    x: float,
    y: float,
    reference: str = "",
    value: str = "",
    rotation: int = 0,
    footprint: str = "",
) -> str:
    """Place a symbol from a library at (x, y) millimetres.

    Args:
        lib_id: Library id like 'Device:R' or 'Transistor_BJT:BC547'.
        x, y: Position in mm on the 1.27 mm grid.
        reference: Optional reference designator, e.g. 'R1', 'Q1'.
        value: Optional value, e.g. '10k', 'BC547'.
        rotation: 0/90/180/270 degrees.
        footprint: Optional footprint lib_id, e.g. 'Resistor_SMD:R_0603_1608Metric'.
    Returns: placed symbol info including pin numbers/names and their absolute
    positions (when available), useful for planning wires.
    """
    try:
        r = _get_bridge().place_symbol(
            lib_id, x, y, reference or None, value or None, rotation,
            footprint or None,
        )
        r["ok"] = True
        return _ok(r)
    except Exception as e:
        return _err(e)


@mcp.tool()
def get_symbol_pins(lib_id: str) -> str:
    """Get a library symbol's pin numbers/names and relative positions (mm, Y-up).

    Use this to plan exact wire endpoints before placing a symbol.
    Args:
        lib_id: e.g. 'Device:R', 'Transistor_BJT:BC547'.
    """
    try:
        pins = _get_bridge().get_symbol_pins(lib_id)
        return _ok({"ok": True, "lib_id": lib_id, "pins": pins})
    except Exception as e:
        return _err(e)


@mcp.tool()
def set_symbol_value(reference: str, value: str) -> str:
    """Change a placed symbol's value field by its reference designator."""
    try:
        changed = _get_bridge().set_value(reference, value)
        return _ok({"ok": changed, "reference": reference, "value": value})
    except Exception as e:
        return _err(e)


@mcp.tool()
def set_symbol_footprint(reference: str, footprint: str) -> str:
    """Assign a footprint lib_id to a placed symbol by reference designator.

    Args:
        reference: e.g. 'R1'.
        footprint: e.g. 'Resistor_SMD:R_0603_1608Metric'. Empty string clears it.
    """
    try:
        changed = _get_bridge().set_footprint(reference, footprint)
        return _ok({"ok": changed, "reference": reference, "footprint": footprint})
    except Exception as e:
        return _err(e)


@mcp.tool()
def assign_symbol_footprints(assignments: Dict[str, str]) -> str:
    """Assign footprints to many symbols in one call, keyed by reference.

    Example: {"R1": "Resistor_SMD:R_0603_1608Metric",
              "C1": "Capacitor_SMD:C_0603_1608Metric",
              "U1": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"}
    """
    try:
        results = _get_bridge().assign_footprints(assignments)
        return _ok({"ok": True, "assigned": results})
    except Exception as e:
        return _err(e)


@mcp.tool()
def get_symbol_footprints() -> str:
    """Return the Footprint field of every symbol on the current schematic."""
    try:
        fps = _get_bridge().get_footprints()
        return _ok({"ok": True, "count": len(fps), "footprints": fps})
    except Exception as e:
        return _err(e)


@mcp.tool()
def get_symbols() -> str:
    """List all placed symbols with reference, value, position and pins."""
    try:
        syms = _get_bridge().get_symbols()
        return _ok({"ok": True, "count": len(syms), "symbols": syms})
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_wire(x1: float, y1: float, x2: float, y2: float, bus: bool = False) -> str:
    """Add a wire (or bus) segment between two points in mm.

    Endpoints must exactly coincide with pin endpoints / other wires to
    establish connectivity. Use the 1.27 mm grid.
    """
    try:
        wid = _get_bridge().add_wire(x1, y1, x2, y2, bus)
        return _ok({"ok": True, "id": wid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_junction(x: float, y: float) -> str:
    """Add a junction dot at (x, y) mm where wires join."""
    try:
        jid = _get_bridge().add_junction(x, y)
        return _ok({"ok": True, "id": jid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_label(text: str, x: float, y: float, rotation: int = 0) -> str:
    """Add a local net label (e.g. 'VCC', 'GND', 'BASE1') at (x, y) mm."""
    try:
        lid = _get_bridge().add_label(text, x, y, rotation)
        return _ok({"ok": True, "id": lid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_text(text: str, x: float, y: float, size: float = 1.27) -> str:
    """Add free graphic text (a note/title) at (x, y) mm."""
    try:
        tid = _get_bridge().add_text(text, x, y, size)
        return _ok({"ok": True, "id": tid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_no_connect(x: float, y: float) -> str:
    """Add a no-connect (X) marker at (x, y) mm."""
    try:
        nid = _get_bridge().add_no_connect(x, y)
        return _ok({"ok": True, "id": nid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def get_netlist() -> str:
    """Get the connectivity netlist of the active schematic (net names)."""
    try:
        return _ok({"ok": True, **_get_bridge().netlist()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def get_schematic_sexp() -> str:
    """Get the active schematic as KiCad S-expression text (for inspection)."""
    try:
        return _get_bridge().get_schematic_text()
    except Exception as e:
        return _err(e)


def main():
    parser = argparse.ArgumentParser(description="KiCad Schematic MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport (default: stdio)",
    )
    parser.add_argument("--port", type=int, default=8000, help="HTTP port")
    parser.add_argument(
        "--mode",
        choices=["gui", "headless"],
        default="gui",
        help="gui: draw live in the open eeschema window (default); headless: no window",
    )
    args = parser.parse_args()

    global _mode
    _mode = args.mode

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
