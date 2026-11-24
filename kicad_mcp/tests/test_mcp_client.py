"""End-to-end MCP protocol test: launch server over stdio and call tools.

Simulates how WorkBuddy / DSh / Claude Desktop would use the server.
Run:
    python -m kicad_mcp.tests.test_mcp_client
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "kicad_mcp.server", "--transport", "stdio", "--mode", "headless"],
        cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print("TOOLS:", len(names))
            assert "kicad_status" in names and "place_symbol" in names
            for fp_tool in ("set_symbol_footprint", "assign_symbol_footprints",
                            "get_symbol_footprints", "search_footprints"):
                assert fp_tool in names, fp_tool
            assert "add_route" in names, "add_route missing"

            def parse(result):
                text = result.content[0].text
                try:
                    return json.loads(text)
                except Exception:
                    return {"raw": text}

            status = parse(await session.call_tool("kicad_status", {}))
            print("STATUS: mcp_enabled =", status.get("mcp_enabled"))
            assert status.get("mcp_enabled") is True, status

            path = os.path.join(os.environ.get("TEMP", "/tmp"), "mcp_client_test.kicad_sch")
            r = parse(await session.call_tool("create_schematic", {"path": path}))
            print("CREATE:", r.get("ok"), r.get("path"))
            assert r.get("ok")

            r = parse(await session.call_tool("place_symbol", {
                "lib_id": "Device:R", "x": 100, "y": 100,
                "reference": "R7", "value": "4k7",
            }))
            print("PLACE:", r.get("reference"), r.get("value"), r.get("lib_id"))
            assert r.get("reference") == "R7"

            r = parse(await session.call_tool("set_symbol_footprint", {
                "reference": "R7", "footprint": "Resistor_SMD:R_0603_1608Metric",
            }))
            print("FOOTPRINT:", r.get("ok"), r.get("footprint"))
            assert r.get("ok")

            r = parse(await session.call_tool("get_symbol_footprints", {}))
            print("FOOTPRINTS:", r.get("footprints"))
            assert r["footprints"].get("R7") == "Resistor_SMD:R_0603_1608Metric"

            r = parse(await session.call_tool("add_wire", {
                "x1": 100, "y1": 96.19, "x2": 100, "y2": 88.9,
            }))
            print("WIRE:", r.get("ok"))
            assert r.get("ok")

            r = parse(await session.call_tool("add_label", {
                "text": "SIG", "x": 100, "y": 88.9,
            }))
            print("LABEL:", r.get("ok"))
            assert r.get("ok")

            r = parse(await session.call_tool("save_schematic", {}))
            print("SAVE:", r.get("ok"), os.path.getsize(path) if os.path.exists(path) else 0)

            r = parse(await session.call_tool("get_netlist", {}))
            print("NETLIST:", r.get("count"), [n["name"] for n in r.get("nets", [])])

            await session.call_tool("close_schematic", {})

            # ---- PCB toolchain over the same MCP session ----
            pcb_path = os.path.join(os.environ.get("TEMP", "/tmp"), "mcp_pcb_test.kicad_pcb")
            if os.path.exists(pcb_path):
                os.remove(pcb_path)
            r = parse(await session.call_tool("create_pcb", {"path": pcb_path}))
            print("CREATE PCB:", r.get("ok"))
            assert r.get("ok")

            r = parse(await session.call_tool("place_footprint", {
                "lib_id": "Resistor_SMD:R_0603_1608Metric", "x": 100, "y": 100,
                "reference": "R1", "value": "1k",
            }))
            print("PLACE FP:", r.get("reference"), r.get("value"))
            assert r.get("reference") == "R1"

            r = parse(await session.call_tool("assign_pad_net", {
                "reference": "R1", "pad": "1", "net": "VCC",
            }))
            assert r.get("ok")
            r = parse(await session.call_tool("add_track", {
                "x1": 100, "y1": 100, "x2": 110, "y2": 100, "net": "VCC",
            }))
            assert r.get("ok")
            # Orthogonal polyline -> two 45° chamfered corners -> 5 segments.
            r = parse(await session.call_tool("add_route", {
                "points": [[100, 96], [100, 90], [110, 90], [110, 96]],
                "net": "OUT", "chamfer": 0.5,
            }))
            print("ROUTE 45:", r.get("count"), "segments")
            assert r.get("ok") and r.get("count") == 5, r
            r = parse(await session.call_tool("add_via", {
                "x": 110, "y": 100, "net": "VCC",
            }))
            assert r.get("ok")
            r = parse(await session.call_tool("add_board_shape", {
                "kind": "segment", "points": [[90, 90], [120, 90]], "layer": "Edge.Cuts",
            }))
            assert r.get("ok")
            r = parse(await session.call_tool("add_board_text", {
                "text": "TEST", "x": 105, "y": 92,
            }))
            assert r.get("ok")

            r = parse(await session.call_tool("save_pcb", {}))
            print("SAVE PCB:", r.get("ok"), os.path.getsize(pcb_path) if os.path.exists(pcb_path) else 0)
            assert r.get("ok")

            r = parse(await session.call_tool("get_pcb_info", {}))
            print("PCB INFO:", r.get("footprints"), "fps /", r.get("nets"), "nets")
            assert r.get("footprints") == 1 and "VCC" in r.get("nets", [])

            r = parse(await session.call_tool("get_board_items", {}))
            assert len(r.get("tracks", [])) == 6 and len(r.get("vias", [])) == 1, r
            print("PCB TRACKS:", len(r.get("tracks", [])), "(1 straight + 5 from add_route)")
    print("MCP CLIENT TEST PASSED")


if __name__ == "__main__":
    asyncio.run(main())
