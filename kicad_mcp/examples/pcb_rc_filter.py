"""Example: tiny RC filter PCB drawn entirely through the KiCad PCB IPC API.

Run:
    python -m kicad_mcp.examples.pcb_rc_filter [output.kicad_pcb] [--headless]

GUI mode (default) attaches to a running pcbnew window with the target board
open and draws every item live.  Use --headless to create a new board file
first, then open it in pcbnew for live edits.
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from kicad_mcp.pcb_bridge import BoardBridge  # noqa: E402


def build(output_path: str, mode: str = "headless") -> dict:
    b = BoardBridge(mode=mode)
    b.open(output_path, create=(mode != "gui"))
    b.clear_board()

    # Closed rectangular board outline: 40 x 20 mm.
    corners = [(100.0, 90.0), (140.0, 90.0), (140.0, 110.0), (100.0, 110.0)]
    for p, q in zip(corners, corners[1:] + corners[:1]):
        b.add_board_shape("segment", [p, q], layer="Edge.Cuts", width=0.1)

    # Two 0603 parts.  R1 pad1 = x-0.825, pad2 = x+0.825; same for C1.
    b.place_footprint("Resistor_SMD:R_0603_1608Metric", 115.0, 100.0,
                      ref="R1", value="1k")
    b.place_footprint("Capacitor_SMD:C_0603_1608Metric", 125.0, 100.0,
                      ref="C1", value="100n")

    # Two nets, one track each; keep away from the opposite pads.
    b.assign_pad_net("R1", "1", "VCC")
    b.assign_pad_net("C1", "1", "VCC")
    b.assign_pad_net("R1", "2", "OUT")
    b.assign_pad_net("C1", "2", "OUT")
    # VCC runs above both parts, OUT runs below -- no crossing, no pad shorts.
    b.add_track(114.175, 100.0, 114.175, 96.0, net="VCC", width=0.25)
    b.add_track(114.175, 96.0, 124.175, 96.0, net="VCC", width=0.25)
    b.add_track(124.175, 96.0, 124.175, 100.0, net="VCC", width=0.25)
    b.add_track(115.825, 100.0, 115.825, 104.0, net="OUT", width=0.25)
    b.add_track(115.825, 104.0, 125.825, 104.0, net="OUT", width=0.25)
    b.add_track(125.825, 104.0, 125.825, 100.0, net="OUT", width=0.25)

    # Silkscreen label, clear of pads and tracks.
    b.add_board_text("RC FILTER", 120.0, 95.0, layer="F.SilkS", size=1.2)

    result = {"path": b.save(), "info": b.board_info(),
              "footprints": b.get_footprints()}
    b.close()
    return result


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mode = "headless" if "--headless" in sys.argv else "gui"
    out = args[0] if args else os.path.join(tempfile.gettempdir(), "pcb_rc_filter.kicad_pcb")
    r = build(out, mode=mode)
    print("Saved:", r["path"])
    print("Footprints:", len(r["footprints"]))
    print("Nets:", r["info"]["nets"])


if __name__ == "__main__":
    main()
