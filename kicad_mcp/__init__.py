"""KiCad MCP server: draw schematics via the official KiCad IPC API.

KiCad 11 (including the 10.99 preview) exposes a schematic-editor IPC API
(PlaceSymbolFromLibrary, CreateItems, GetSchematicNetlist, ...) and a headless
``kicad-cli api-server`` mode.  This package drives that API through a vendored
copy of ``kicad-python`` (kipy) so any MCP-capable agent can create and edit
KiCad schematics -- no S-expression file generation is involved.

KiCad 10 has neither the schematic RPCs nor ``api-server``; on such a machine
the compatibility layer (:mod:`kicad_mcp.compat`) disables all drawing tools
with a clear explanation.

Modules:
    compat  -- version detection / MCP enable gate
    bridge  -- headless IPC server lifecycle + schematic operations
    server  -- FastMCP tool definitions (stdio / streamable-http)
"""

__version__ = "0.2.0"
