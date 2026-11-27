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
from .pcb_bridge import BoardBridge

mcp = FastMCP("kicad-schematic")

# One active bridge per server process. MCP clients call tools sequentially.
_bridge: Optional[SchematicBridge] = None
_pcb_bridge: Optional[BoardBridge] = None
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


def _get_pcb_bridge() -> BoardBridge:
    global _pcb_bridge
    if _pcb_bridge is None:
        env = _env_check()
        if not env["mcp_enabled"]:
            raise RuntimeError(
                "KiCad PCB MCP is DISABLED: " + env["disabled_reason"]
            )
        _pcb_bridge = BoardBridge(mode=_mode)
    return _pcb_bridge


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
def sch_list_symbol_libraries(nickname: str = "", limit: int = 40) -> str:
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
def sch_search_symbols(query: str, limit: int = 30) -> str:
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
def pcb_list_footprint_libraries(nickname: str = "", limit: int = 40) -> str:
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
def pcb_search_footprints(query: str, limit: int = 30) -> str:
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
def sch_create(path: str) -> str:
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
def sch_open(path: str) -> str:
    """Open an existing schematic and make it the active document."""
    try:
        r = _get_bridge().open(path, create=False)
        r["ok"] = True
        return _ok(r)
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_save(path: str = "") -> str:
    """Save the active schematic. Optionally save as a different path."""
    try:
        saved = _get_bridge().save(path or None)
        return _ok({"ok": True, "path": saved})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_close() -> str:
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
def sch_place_symbol(
    lib_id: str,
    x: float,
    y: float,
    reference: str = "",
    value: str = "",
    rotation: int = 0,
    footprint: str = "",
    avoid_overlap: bool = False,
) -> str:
    """Place a symbol from a library at (x, y) millimetres.

    Args:
        lib_id: Library id like 'Device:R' or 'Transistor_BJT:BC547'.
        x, y: Position in mm on the 1.27 mm grid.
        reference: Optional reference designator, e.g. 'R1', 'Q1'.
        value: Optional value, e.g. '10k', 'BC547'.
        rotation: 0/90/180/270 degrees.
        footprint: Optional footprint lib_id, e.g. 'Resistor_SMD:R_0603_1608Metric'.
        avoid_overlap: Auto-shift power symbols sideways if they would stack on
            another power symbol (prevents PWR_FLAG-on-supply overlap).
    Returns: placed symbol info including pin numbers/names and their absolute
    positions (when available), useful for planning wires.
    """
    try:
        r = _get_bridge().place_symbol(
            lib_id, x, y, reference or None, value or None, rotation,
            footprint or None, avoid_overlap,
        )
        r["ok"] = True
        return _ok(r)
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_get_symbol_pins(lib_id: str) -> str:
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
def sch_set_symbol_value(reference: str, value: str) -> str:
    """Change a placed symbol's value field by its reference designator."""
    try:
        changed = _get_bridge().set_value(reference, value)
        return _ok({"ok": changed, "reference": reference, "value": value})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_set_symbol_field(
    reference: str,
    field: str,
    x: float = None,
    y: float = None,
    angle: float = None,
    auto_place: bool = None,
) -> str:
    """Adjust a placed symbol's text field position, angle and/or auto-place.

    Only the field's text metadata changes — electrical connections are untouched.
    Changes appear live in the GUI. Call sch_save() afterwards to persist.

    Args:
        reference: symbol designator, e.g. 'R1'.
        field: 'reference'/'ref', 'value'/'val', or 'footprint'/'fp'.
        x, y: new field position in mm (omit either to keep its current value).
        angle: field text angle in degrees. KiCad stores it relative to the
               symbol, so a symbol rotated 90 deg needs angle=90 for the text
               to read horizontally. Omit to leave unchanged.
        auto_place: False pins the field so KiCad stops auto-moving it;
                    True re-enables auto-placement. Omit to leave unchanged.
    """
    try:
        result = _get_bridge().set_symbol_field(
            reference, field, x=x, y=y, angle=angle, auto_place=auto_place
        )
        return _ok(result)
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_fix_symbol_lib_ids() -> str:
    """Repair cached symbol library ids that lost their nickname (e.g. ``:R_2``).

    Fixes the ERC "symbol library '' not found" warning caused by early
    placement paths, mapping names such as R_2 / PWR_FLAG_1 back to Device:R /
    power:PWR_FLAG.  Pins and wires are never modified.
    """
    try:
        return _ok(_get_bridge().fix_symbol_lib_ids())
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_set_symbol_footprint(reference: str, footprint: str) -> str:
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
def sch_assign_symbol_footprints(assignments: Dict[str, str]) -> str:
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
def sch_get_symbol_footprints() -> str:
    """Return the Footprint field of every symbol on the current schematic."""
    try:
        fps = _get_bridge().get_footprints()
        return _ok({"ok": True, "count": len(fps), "footprints": fps})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_get_symbols() -> str:
    """List all placed symbols with reference, value, position and pins."""
    try:
        syms = _get_bridge().get_symbols()
        return _ok({"ok": True, "count": len(syms), "symbols": syms})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_add_wire(x1: float, y1: float, x2: float, y2: float,
                 bus: bool = False, snap_to_pins: bool = True,
                 orthogonal: bool = True) -> str:
    """Add a wire (or bus) segment between two points in mm.

    Endpoints must exactly coincide with pin endpoints / other wires to
    establish connectivity. Use the 1.27 mm grid.

    ``snap_to_pins`` (default True) auto-snaps an endpoint that would land
    inside a symbol body (but on no pin) to the nearest real pin — prevents
    the "wire drawn into the component glyph" defect (e.g. a wire ending at
    an LED triangle centre instead of its A/K pin).

    ``orthogonal`` (default True) splits a diagonal wire into horizontal /
    vertical segments routed around component bodies — prevents slanted wires.
    The response includes ``waypoints``, ``was_diagonal`` and ``snapped``.
    """
    try:
        result = _get_bridge().add_wire(x1, y1, x2, y2, bus,
                                        snap_to_pins, orthogonal)
        return _ok(result)
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_check_wiring() -> str:
    """Detect wiring defects overlap checks miss, BEFORE they happen again:
      - a wire endpoint ending inside a component body but on no pin
        (e.g. a wire drawn into an LED triangle instead of its A/K pin);
      - a connector whose pins face into the wire so the wire crosses its body.
    Returns ``count``/``clean`` plus each issue's nearest pin and a fix hint.
    """
    try:
        return _ok(_get_bridge().check_wiring())
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_fix_wire_endpoints() -> str:
    """Snap all wire endpoints that sit inside a component body (on no pin)
    onto the nearest real pin.  Legitimate pin connections are never touched.
    """
    try:
        return _ok(_get_bridge().fix_wire_endpoints())
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_move_symbol(reference: str, x: float = None, y: float = None,
                    degrees: int = None, mirror_x: bool = None,
                    mirror_y: bool = None, attach_wires: bool = False) -> str:
    """Move/rotate/mirror a placed symbol; omit any argument to keep it.

    ``degrees`` snaps to 0/90/180/270.  ``mirror_x``/``mirror_y`` flip the
    symbol.  With ``attach_wires=True``, wires on the symbol's old pin
    positions follow the pins to their new positions (matched by pin number),
    so a rotated connector stays connected.  Use this instead of a bare
    rotation when fixing a backwards connector.
    """
    try:
        return _ok(_get_bridge().move_symbol(
            reference, x, y, degrees, mirror_x, mirror_y, attach_wires))
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_fix_diagonal_wires() -> str:
    """Replace all diagonal (slanted) wires with orthogonal L/dogleg routes.

    Endpoints stay put so connectivity is preserved; waypoints are chosen to
    avoid crossing component bodies.  Run this after any freehand wiring.
    """
    try:
        return _ok(_get_bridge().fix_diagonal_wires())
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_fix_connector_backwards() -> str:
    """Reroute wires crossing a connector body WITHOUT rotating the symbol.

    Safe fix for a "backwards" connector that is already wired: both endpoints
    stay on their pins, the piercing straight segment is replaced by an
    orthogonal detour around the connector body.  Prefer this over rotation
    when the netlist already shows the connector pins connected.
    """
    try:
        return _ok(_get_bridge().fix_connector_backwards())
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_move_wire_endpoint(old_x: float, old_y: float,
                           new_x: float, new_y: float,
                           tol: float = 0.1) -> str:
    """Move wire endpoints at (old_x,old_y) to (new_x,new_y), mm.

    Reroute a wire that landed inside a symbol body onto a real pin, e.g.
    move a wire's end from an LED triangle centre to its A pin.  All wire
    endpoints at the old spot move together, so junctions stay connected.
    """
    try:
        return _ok(_get_bridge().move_wire_endpoint(old_x, old_y,
                                                    new_x, new_y, tol))
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_rotate_symbol(reference: str, degrees: int = 180,
                      attach_wires: bool = True) -> str:
    """Rotate a placed symbol by degrees (snapped to 0/90/180/270).

    Fixes a "connector drawn backwards": pins face into the wire and the wire
    crosses the symbol body.  With ``attach_wires`` (default) any wires on the
    old pin positions follow the pins to their rotated positions, so
    connectivity is preserved.
    """
    try:
        return _ok(_get_bridge().rotate_symbol(reference, degrees, attach_wires))
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_add_junction(x: float, y: float) -> str:
    """Add a junction dot at (x, y) mm where wires join."""
    try:
        jid = _get_bridge().add_junction(x, y)
        return _ok({"ok": True, "id": jid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_add_label(text: str, x: float, y: float, rotation: int = 0,
              snap: bool = True) -> str:
    """Add a local net label (e.g. 'VCC', 'GND', 'BASE1') at (x, y) mm.

    snap=True (default): auto-snap the label onto the nearest wire endpoint
    within 3mm, then mirrored via spin_style (NOT the mirrored flag, which
    flips glyphs into "TUOV") so the glyphs extend back OVER the wire with a
    wire beneath them — no dangling stub, no text hanging off the unconnected
    end.  Use sch_fix_label() to repair labels drawn before this fix.
    """
    try:
        lid = _get_bridge().add_label(text, x, y, rotation, snap)
        return _ok({"ok": True, "id": lid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_fix_label(text: str, snap: bool = True) -> str:
    """Repair an existing local label so its anchor is connected and mirrored.

    Snaps the label named ``text`` onto the nearest wire endpoint and mirrors
    the glyphs to the side the wire runs on, so the text sits ABOVE the wire
    with a wire beneath it (no dangling stub).  Use this to fix labels drawn
    before the mirror fix, e.g. a 'VOUT' floating off the wire's right end.
    """
    try:
        return _ok({"ok": True, **_get_bridge().fix_label(text, snap)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_move_label(text: str, x: float = None, y: float = None,
                   spin: int = None) -> str:
    """Move an existing local/global label and/or change its orientation.

    x/y are absolute schematic mm (omit an axis to leave it unchanged).
    spin: 1=LEFT (horizontal, text left of anchor), 2=UP (vertical, text
    extends up), 3=RIGHT (horizontal, right of anchor), 4=BOTTOM (vertical,
    text extends down).  Use spin=4 to lift a vertical label off a symbol it
    is sitting on (text runs downward away from the part).
    """
    try:
        return _ok({"ok": True, **_get_bridge().move_label(text, x, y, spin)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_add_text(text: str, x: float, y: float, size: float = 1.27,
             avoid_overlap: bool = False) -> str:
    """Add free graphic text (a note/title) at (x, y) mm.

    Set avoid_overlap=True to auto-shift downward to a clear spot, so the
    first draw has no text overlap (no manual cleanup needed).
    """
    try:
        tid = _get_bridge().add_text(text, x, y, size, avoid_overlap)
        return _ok({"ok": True, "id": tid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_check_overlaps(min_area: float = 0.05) -> str:
    """Detect overlapping text/labels/symbol-fields on the current schematic.

    Call this right after drawing: count==0 / clean==true means the sheet has
    no text overlaps.  Returns every overlapping pair with positions and area.
    """
    try:
        return _ok({"ok": True, **_get_bridge().check_overlaps(min_area)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_check_junctions(tol_mm: float = 0.02) -> str:
    """Detect T-connections that are missing a junction dot (no net split).

    Call this right after drawing ALL wires: clean==true / missing_count==0
    means every wire join has its dot and nothing is electrically floating.
    """
    try:
        return _ok({"ok": True, **_get_bridge().check_junctions(tol_mm)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_run_erc(save_first: bool = True) -> str:
    """Run KiCad Electrical Rules Check on the current schematic (read-only).

    Saves first, then runs kicad-cli sch erc on the saved file.  count==0 /
    clean==true means the sheet passes ERC.  Use as the FINAL gate after drawing.
    """
    try:
        return _ok({"ok": True, **_get_bridge().run_erc(save_first)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_auto_fix_junctions(tol_mm: float = 0.02) -> str:
    """Add all missing T-junction dots in one pass (split through-wires first).

    Use as the final step after all wires are drawn; re-checks afterwards.
    """
    try:
        return _ok({"ok": True, **_get_bridge().auto_fix_junctions(tol_mm)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_auto_fix_overlaps(step_mm: float = 2.54, max_iter: int = 12) -> str:
    """Auto-resolve text overlaps by nudging overlapping notes/labels down.

    Only free text and net labels are moved (symbol fields are left alone).
    Prefer drawing with correct positions; use this as a final safety net.
    """
    try:
        return _ok({"ok": True,
                    **_get_bridge().auto_fix_overlaps(step_mm, max_iter)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_auto_layout_fields(
    gap_x: float = 2.0,
    gap_y: float = 2.0,
    step_mm: float = 2.54,
    max_iter: int = 20,
) -> str:
    """Separate field/label text that is visually crowded but not overlapping.

    Catches the case ``sch_check_overlaps`` used to miss: a value field sitting
    ~2 mm from a neighbouring label or field (e.g. D3/FLG10, R5/MCU_HOLD).
    Moves VALUE fields (not references, not wire-snapped labels) in grid steps
    along the tighter axis and re-checks each time.  Returns moves + clean.
    """
    try:
        return _ok({"ok": True, **_get_bridge().auto_layout_crowded_fields(
            gap_x, gap_y, step_mm, max_iter)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_add_no_connect(x: float, y: float) -> str:
    """Add a no-connect (X) marker at (x, y) mm."""
    try:
        nid = _get_bridge().add_no_connect(x, y)
        return _ok({"ok": True, "id": nid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_get_netlist() -> str:
    """Get the connectivity netlist of the active schematic.

    Saves first (so freshly-drawn wires are reflected) and returns each net's
    member nodes as ``ref-pin`` (e.g. ``U2-1``), sourced from KiCad's own
    kicad-cli netlist export.  Use this to verify a connection actually exists
    instead of guessing from coordinates.
    """
    try:
        return _ok({"ok": True, **_get_bridge().netlist()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_get_pin_positions(reference: str) -> str:
    """Get the ABSOLUTE schematic coordinates of every pin on a placed symbol.

    Returns ``x_mm``/``y_mm`` for each pin with rotation and mirror already
    applied -- pass them straight into ``sch_add_wire``.  This avoids the
    coordinate-transform mistakes (Y direction, rotated diode K/A side) that
    otherwise silently mis-wire a circuit.  Example: ``reference='U2'``.
    """
    try:
        return _ok({"ok": True, **_get_bridge().get_pin_positions(reference)})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_check_shortcuts() -> str:
    """Detect wires that cross a component body (potential pin short-circuit).

    A wire routed through a symbol can bridge two of its pins (e.g. short a
    diode's K and A) without any ERC error.  Returns each offending wire and
    component reference; ``clean=true`` means no such crossing was found.

    This is an ADVISORY check: wires that legitimately pass through a symbol
    to reach a pin via a second segment (a routing elbow) may be flagged.
    Confirm each hit visually -- but do not ignore hits where a wire enters
    one pin and exits another of the same part (a real short).  Run after
    drawing, before ``sch_run_erc``.
    """
    try:
        return _ok({"ok": True, **_get_bridge().check_shortcuts()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_get_sexp() -> str:
    """Get the active schematic as KiCad S-expression text (for inspection)."""
    try:
        return _get_bridge().get_schematic_text()
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_undo() -> str:
    """Undo the last mutating schematic operation.

    Every draw/edit tool (place_symbol, add_wire, add_label, set_field,
    auto_fix_*, clear, ...) is one undo step. Uses KiCad's create/delete IPC,
    so it works in both GUI and headless mode. Call repeatedly to step back.
    """
    try:
        return _ok({"ok": True, **_get_bridge().undo()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_redo() -> str:
    """Redo the last undone schematic operation (inverse of sch_undo)."""
    try:
        return _ok({"ok": True, **_get_bridge().redo()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def sch_undo_status() -> str:
    """Report how many undo/redo steps are available."""
    try:
        return _ok(_get_bridge().undo_status())
    except Exception as e:
        return _err(e)


# ------------------------------------------------------------------------ PCB
@mcp.tool()
def pcb_create(path: str) -> str:
    """Create a new empty .kicad_pcb and make it the active board.

    GUI mode needs pcbnew open with the target board, so use --mode headless
    for creating new boards, then open the result in pcbnew to watch edits.
    """
    try:
        r = _get_pcb_bridge().open(path, create=True)
        return _ok({"ok": True, **r})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_open(path: str) -> str:
    """Attach to an existing PCB (headless) or verify it is open in pcbnew (GUI)."""
    try:
        r = _get_pcb_bridge().open(path, create=False)
        return _ok({"ok": True, **r})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_save(path: str = "") -> str:
    """Save the active board, optionally to a new path."""
    try:
        saved = _get_pcb_bridge().save(path or None)
        return _ok({"ok": True, "path": saved})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_get_info() -> str:
    """Return board summary: layer count, footprints, tracks, vias, nets, mode."""
    try:
        return _ok({"ok": True, **_get_pcb_bridge().board_info()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_clear() -> str:
    """Remove every item from the active board (use before a fresh layout)."""
    try:
        n = _get_pcb_bridge().clear_board()
        return _ok({"ok": True, "removed": n})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_place_footprint(
    lib_id: str,
    x: float,
    y: float,
    reference: str = "",
    value: str = "",
    rotation: float = 0,
    layer: str = "F.Cu",
) -> str:
    """Place a footprint from KiCad's footprint library at (x, y) millimetres.

    Args:
        lib_id: e.g. 'Resistor_SMD:R_0603_1608Metric'.
        reference/value: optional reference designator and value.
        rotation: degrees.
        layer: 'F.Cu' (default) or 'B.Cu'.
    """
    try:
        r = _get_pcb_bridge().place_footprint(
            lib_id, x, y, reference or None, value or None, rotation, layer
        )
        return _ok({"ok": True, **r})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_get_footprints() -> str:
    """List all footprints on the active board with position, pads and nets."""
    try:
        fps = _get_pcb_bridge().get_footprints()
        return _ok({"ok": True, "count": len(fps), "footprints": fps})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_set_footprint_position(reference: str, x: float, y: float) -> str:
    """Move a footprint by reference designator to (x, y) mm."""
    try:
        moved = _get_pcb_bridge().set_footprint_position(reference, x, y)
        return _ok({"ok": moved, "reference": reference, "x": x, "y": y})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_set_footprint_rotation(reference: str, rotation: float) -> str:
    """Rotate a footprint by reference designator (degrees)."""
    try:
        changed = _get_pcb_bridge().set_footprint_rotation(reference, rotation)
        return _ok({"ok": changed, "reference": reference, "rotation": rotation})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_set_footprint_value(reference: str, value: str) -> str:
    """Change a footprint's value field by reference designator."""
    try:
        changed = _get_pcb_bridge().set_footprint_value(reference, value)
        return _ok({"ok": changed, "reference": reference, "value": value})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_assign_pad_net(reference: str, pad: str, net: str) -> str:
    """Assign a net name to one pad of a placed footprint.

    Use this after importing a schematic netlist, or to build simple boards
    directly via IPC.  Net names are created on first use by KiCad.
    """
    try:
        changed = _get_pcb_bridge().assign_pad_net(reference, pad, net)
        return _ok({"ok": changed, "reference": reference, "pad": pad, "net": net})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_add_track(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    layer: str = "F.Cu",
    width: float = 0.25,
    net: str = "",
) -> str:
    """Draw a straight copper track segment between two points (mm).

    Args:
        layer: 'F.Cu' or 'B.Cu' (or another copper layer name).
        width: track width in mm.
        net: optional net name; leave empty for an unconnected track.
    """
    try:
        tid = _get_pcb_bridge().add_track(x1, y1, x2, y2, layer, width, net)
        return _ok({"ok": True, "id": tid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_add_route(
    points: list,
    layer: str = "F.Cu",
    width: float = 0.25,
    net: str = "",
    chamfer: float = 0.5,
) -> str:
    """Draw a connected route with 45° corners instead of sharp 90° turns.

    Args:
        points: ordered [[x, y], ...] waypoints in mm. Every orthogonal corner
            is automatically chamfered into a 45° turn.
        layer: copper layer, default 'F.Cu'.
        width: track width in mm.
        net: optional net name.
        chamfer: corner cutback in mm (default 0.5, capped at half the shorter
            adjacent segment).

    Prefer this over chaining pcb_add_track calls, which leave 90° corners.
    Returns the number and IDs of the created segments.
    """
    try:
        ids = _get_pcb_bridge().add_route(points, layer, width, net, chamfer)
        return _ok({"ok": True, "count": len(ids), "ids": ids})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_add_via(
    x: float,
    y: float,
    net: str = "",
    diameter: float = 0.6,
    drill: float = 0.3,
) -> str:
    """Place a through via at (x, y) mm with optional net, diameter and drill."""
    try:
        vid = _get_pcb_bridge().add_via(x, y, net, diameter, drill)
        return _ok({"ok": True, "id": vid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_add_shape(
    kind: str,
    points: list,
    layer: str = "F.SilkS",
    width: float = 0.12,
    filled: bool = False,
) -> str:
    """Draw a board graphic: 'segment', 'rect' or 'circle'.

    Args:
        kind: shape type.
        points: [[x1,y1],[x2,y2]] in mm (centre + edge for circle).
        layer: 'Edge.Cuts' for board outline, 'F.SilkS' etc.
        width: line width in mm; filled applies to rect/circle.
    """
    try:
        sid = _get_pcb_bridge().add_board_shape(kind, points, layer, width, filled)
        return _ok({"ok": True, "id": sid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_add_text(
    text: str,
    x: float,
    y: float,
    layer: str = "F.SilkS",
    size: float = 1.0,
) -> str:
    """Place free text on a board layer (e.g. silkscreen) at (x, y) mm."""
    try:
        tid = _get_pcb_bridge().add_board_text(text, x, y, layer, size)
        return _ok({"ok": True, "id": tid})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_get_items() -> str:
    """List tracks, vias and text on the active board."""
    try:
        return _ok({"ok": True, **_get_pcb_bridge().get_board_items()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def pcb_get_netlist() -> str:
    """Return net names currently present on the active board."""
    try:
        nets = [n.name for n in _get_pcb_bridge()._brd().get_nets()]
        return _ok({"ok": True, "count": len(nets), "nets": nets})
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
