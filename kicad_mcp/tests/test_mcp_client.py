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
    print("MCP CLIENT TEST PASSED")


if __name__ == "__main__":
    asyncio.run(main())
