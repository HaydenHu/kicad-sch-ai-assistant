"""Place AI-generated symbols/footprints into a running KiCad 11 editor.

Follows the same workflow as the installed LCSC / EasyEDA search plugin:
  1. Write the generated symbol / footprint into a local KiCad 11 library
     (``AI_KICAD.kicad_sym`` / ``AI_KICAD.pretty`` under the plugin's KiCad
     settings directory).
  2. Register the library in the global ``sym-lib-table`` / ``fp-lib-table``
     and reload it in the running KiCad instance.
  3. Place with ``place_symbol_from_library`` / ``place_footprint_from_library``
     and attach the new item to the mouse cursor for click-to-drop.

Only KiCad 11 (schematic IPC) is supported; callers must gate on that.
"""
from __future__ import annotations

import math
import os
import platform
import re
import sys
import time
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# Always use the vendored kipy: the separately installed `kicad-python`
# package may be an older release whose protos lack the KiCad 11 schematic
# symbol types used below.  bridge.py does the same for the MCP server.
_VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_vendor")
if os.path.isdir(_VENDOR) and _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

from kipy.proto.common.types import base_types_pb2 as base
from kipy.proto.common.types import library_types_pb2 as libtypes
from kipy.proto.schematic import schematic_types_pb2 as st
from kipy.proto.board import board_types_pb2 as bt
from kipy.util.proto import pack_any

try:  # KiCad 11 only — newer API uses DocumentType from common.types
    from kipy.proto.common.types import DocumentType
except Exception:  # pragma: no cover - very old kipy fallback
    DocumentType = None

MM = 1_000_000  # nanometres per mm


def _nm(mm: float) -> int:
    return int(round(float(mm) * MM))


def _vec(x_mm: float, y_mm: float, y_down: bool = False) -> base.Vector2:
    v = base.Vector2()
    v.x_nm = _nm(x_mm)
    v.y_nm = _nm(y_mm if y_down else -y_mm)  # symbol geometry is Y-up
    return v


def _dist(mm: float) -> base.Distance:
    d = base.Distance()
    d.value_nm = _nm(mm)
    return d


def _kiid() -> str:
    return str(uuid.uuid4())


def _id(value: Optional[str] = None) -> base.KIID:
    k = base.KIID()
    k.value = value or _kiid()
    return k


# Electrical pin type enum: kiapi.common.types.ElectricalPinType.  Grab it
# from the SchematicPin field descriptor so we never depend on the module that
# happens to re-export it.
_ET = st.SchematicPin.DESCRIPTOR.fields_by_name["electrical_type"].enum_type
ETYPE_MAP = {
    "input": _ET.values_by_name["EPT_INPUT"].number,
    "output": _ET.values_by_name["EPT_OUTPUT"].number,
    "bidirectional": _ET.values_by_name["EPT_BIDIRECTIONAL"].number,
    "tri_state": _ET.values_by_name["EPT_TRISTATE"].number,
    "passive": _ET.values_by_name["EPT_PASSIVE"].number,
    "free": _ET.values_by_name["EPT_FREE"].number,
    "unspecified": _ET.values_by_name["EPT_UNSPECIFIED"].number,
    "power_in": _ET.values_by_name["EPT_POWER_INPUT"].number,
    "power_out": _ET.values_by_name["EPT_POWER_OUTPUT"].number,
    "open_collector": _ET.values_by_name["EPT_OPEN_COLLECTOR"].number,
    "open_emitter": _ET.values_by_name["EPT_OPEN_EMITTER"].number,
    "no_connect": _ET.values_by_name["EPT_NO_CONNECT"].number,
}
SHAPE_MAP = {
    "line": st.SPS_LINE,
    "inverted": st.SPS_INVERTED,
    "clock": st.SPS_CLOCK,
    "inverted_clock": st.SPS_INVERTED_CLOCK,
    "input_low": st.SPS_INPUT_LOW,
    "clock_low": st.SPS_CLOCK_LOW,
    "output_low": st.SPS_OUTPUT_LOW,
    "edge_clock_high": st.SPS_FALLING_EDGE_CLOCK,
    "non_logic": st.SPS_NONLOGIC,
}
# side -> (orientation, sign for coordinate)
# Geometry uses Y-up; proto uses Y-down (see _vec).
SIDE_ORIENT = {
    "left": st.SPO_RIGHT,
    "right": st.SPO_LEFT,
    "top": st.SPO_DOWN,
    "bottom": st.SPO_UP,
}


def _round_grid(mm: float, grid: float = 1.27) -> float:
    if grid <= 0:
        return mm
    return round(mm / grid) * grid


def _field(name: str, value: str, x_mm: float, y_mm: float,
           angle_deg: float = 0, visible: bool = True,
           halign: int = 2, valign: int = 2) -> st.SchematicField:
    """Field for a symbol *definition*: (x_mm, y_mm) are Y-up relative to origin."""
    f = st.SchematicField()
    f.name = name
    f.text.text = value
    f.text.position.CopyFrom(_vec(x_mm, y_mm))  # Y-up -> proto
    a = f.text.attributes
    a.horizontal_alignment = halign  # 2 = HA_CENTER
    a.vertical_alignment = valign    # 2 = VA_CENTER
    a.angle.value_degrees = angle_deg
    a.line_spacing = 1
    a.visible = visible
    a.multiline = True
    a.size.x_nm = _nm(1.27)
    a.size.y_nm = _nm(1.27)
    f.visible = visible
    f.allow_auto_place = True
    return f


def _field_doc(name: str, value: str, x_mm: float, y_mm: float,
               angle_deg: float = 0, visible: bool = True,
               halign: int = 2, valign: int = 2) -> st.SchematicField:
    """Field for a placed *instance*: absolute page coords (Y-down storage)."""
    f = st.SchematicField()
    f.name = name
    f.text.text = value
    f.text.position.CopyFrom(_vec(x_mm, y_mm, y_down=True))
    a = f.text.attributes
    a.horizontal_alignment = halign
    a.vertical_alignment = valign
    a.angle.value_degrees = angle_deg
    a.line_spacing = 1
    a.visible = visible
    a.multiline = True
    a.size.x_nm = _nm(1.27)
    a.size.y_nm = _nm(1.27)
    f.visible = visible
    f.allow_auto_place = True
    return f


def build_symbol_instance(
    pins: Iterable[Any],
    sym_name: str,
    ref_prefix: str,
    x_mm: float,
    y_mm: float,
    pin_length_mm: float = 2.54,
    pin_spacing_mm: float = 2.54,
    rotation: int = 0,
) -> Tuple[Any, Dict[str, Any]]:
    """Build a SchematicSymbolInstance with an embedded library definition.

    Returns (SchematicSymbolInstance wrapper, info dict).
    """
    pins = list(pins)
    left = [p for p in pins if getattr(p, "side", "left") == "left"]
    right = [p for p in pins if getattr(p, "side", "left") == "right"]
    top = [p for p in pins if getattr(p, "side", "left") == "top"]
    bottom = [p for p in pins if getattr(p, "side", "left") == "bottom"]

    nl, nr, nt, nb = len(left), len(right), len(top), len(bottom)
    FONT_W = 1.1
    maxw = lambda lst: max((len(getattr(p, "name", "") or "") * FONT_W for p in lst), default=0.0)
    body_span_y = max(nl, nr) * pin_spacing_mm
    body_span_x = max(nt, nb) * pin_spacing_mm
    total_w = max(body_span_x, 5.08) + maxw(left) + maxw(right) + 5.08
    total_h = max(body_span_y, 5.08) + maxw(top) + maxw(bottom) + 5.08
    half_w = _round_grid(total_w / 2.0)
    half_h = _round_grid(total_h / 2.0)
    pin_len = _round_grid(pin_length_mm)
    spacing = pin_spacing_mm

    inst = st.SchematicSymbolInstance()
    inst.id.CopyFrom(_id())
    d = inst.definition

    d.id.library_nickname = "AI_Generated"
    d.id.entry_name = sym_name
    d.type = 1  # normal symbol
    d.unit_count = 1
    bs = d.body_style.add()
    bs.name = "?"

    # ---- reference / value fields (definition: Y-up offsets) ----
    # Place reference above the body (clearing top pins if any) and value
    # below it; both centered on the symbol body.
    top_off = half_h + (pin_len if nt else 0.0) + 2.54
    bot_off = half_h + (pin_len if nb else 0.0) + 2.54
    d.reference_field.CopyFrom(
        _field("Reference", ref_prefix, 0, top_off, 0, True)
    )
    d.value_field.CopyFrom(
        _field("Value", sym_name, 0, -bot_off, 0, True)
    )
    d.footprint_field.CopyFrom(_field("Footprint", "", 0, 0, 0, False))
    d.datasheet_field.CopyFrom(_field("Datasheet", "", 0, 0, 0, False))
    d.description_field.CopyFrom(_field("Description", "", 0, 0, 0, False))
    d.show_pin_names = True
    d.show_pin_numbers = True

    # ---- body rectangle (Y-up geometry, _vec converts) ----
    gshape = st.SchematicGraphicShape()
    gshape.id.CopyFrom(_id())
    gshape.shape.attributes.stroke.width.CopyFrom(_dist(0.254))
    gshape.shape.attributes.stroke.style = 0  # SLS_DEFAULT
    gshape.shape.attributes.fill.fill_type = 1  # GFT_UNFILLED
    gshape.shape.rectangle.top_left.CopyFrom(_vec(-half_w, half_h))
    gshape.shape.rectangle.bottom_right.CopyFrom(_vec(half_w, -half_h))
    child = d.items.add()
    child.item.CopyFrom(pack_any(gshape))

    # ---- pins ----
    def add_pin(pin, px_mm, py_mm, orient):
        sp = st.SchematicPin()
        sp.id.CopyFrom(_id())
        sp.number = str(getattr(pin, "number", "") or "")
        sp.name = str(getattr(pin, "name", "") or "")
        sp.position.CopyFrom(_vec(px_mm, py_mm))
        sp.length.CopyFrom(_dist(pin_len))
        sp.orientation = orient
        et = str(getattr(pin, "etype", "passive") or "passive").lower()
        sp.electrical_type = ETYPE_MAP.get(et, ETYPE_MAP["passive"])
        sh = str(getattr(pin, "shape", "line") or "line").lower()
        sp.shape = SHAPE_MAP.get(sh, st.SPS_LINE)
        sp.visible = True
        sp.name_text_size.CopyFrom(_dist(1.27))
        sp.number_text_size.CopyFrom(_dist(1.27))
        ch = d.items.add()
        ch.item.CopyFrom(pack_any(sp))

    for i, p in enumerate(left):
        cy = ((nl - 1) / 2.0) * spacing
        add_pin(p, -(half_w + pin_len), cy - spacing * i, SIDE_ORIENT["left"])
    for i, p in enumerate(right):
        cy = ((nr - 1) / 2.0) * spacing
        add_pin(p, half_w + pin_len, cy - spacing * i, SIDE_ORIENT["right"])
    for i, p in enumerate(top):
        cx = ((nt - 1) / 2.0) * spacing
        add_pin(p, cx - spacing * i, half_h + pin_len, SIDE_ORIENT["top"])
    for i, p in enumerate(bottom):
        cx = ((nb - 1) / 2.0) * spacing
        add_pin(p, cx - spacing * i, -(half_h + pin_len), SIDE_ORIENT["bottom"])

    # ---- instance fields (absolute page coords, Y-down) ----
    inst.lib_id.library_nickname = "AI_Generated"
    inst.lib_id.entry_name = sym_name
    inst.position.CopyFrom(_vec(x_mm, y_mm, y_down=True))  # document coords are Y-down
    inst.reference_field.CopyFrom(
        _field_doc("Reference", ref_prefix, x_mm, y_mm - top_off, 0, True)
    )
    inst.value_field.CopyFrom(
        _field_doc("Value", sym_name, x_mm, y_mm + bot_off, 0, True)
    )
    u = inst.unit
    u.unit = 1
    orient_map = {0: 0, 90: 90, 180: 180, 270: 270}
    inst.transform.orientation = getattr(st, "SSO_%d" % orient_map.get(rotation, 0))

    info = {
        "sym_name": sym_name,
        "ref_prefix": ref_prefix,
        "half_w_mm": half_w,
        "half_h_mm": half_h,
        "pins": len(pins),
    }
    return inst, info


# ---------------------------------------------------------------------------
# Footprint (PCB) construction — KiCad 11 PadStack model
# ---------------------------------------------------------------------------
_FP_SHAPE = {
    "rect": 2,        # PSS_RECTANGLE
    "roundrect": 5,   # PSS_ROUNDRECT
    "circle": 1,      # PSS_CIRCLE
    "oval": 3,        # PSS_OVAL
}


def _bvec(x_mm: float, y_mm: float) -> base.Vector2:
    """Board coords are Y-down absolute; caller passes final absolute mm."""
    v = base.Vector2()
    v.x_nm = _nm(x_mm)
    v.y_nm = _nm(y_mm)
    return v


def _angle(deg: float) -> base.Angle:
    a = base.Angle()
    a.value_degrees = float(deg)
    return a


def _bfield(name: str, value: str, x_mm: float, y_mm: float,
            layer: int = 40) -> bt.Field:
    """Build a board footprint Field whose text is a BoardText."""
    f = bt.Field()
    f.name = name
    f.visible = True
    bt_obj = f.text
    bt_obj.id.CopyFrom(_id())
    bt_obj.layer = layer  # 40 = BL_F_SilkS
    bt_obj.locked = 0
    inner = bt_obj.text
    inner.text = value
    inner.position.CopyFrom(_bvec(x_mm, y_mm))
    a = inner.attributes
    a.horizontal_alignment = 2  # HA_CENTER
    a.vertical_alignment = 2    # VA_CENTER
    a.angle.CopyFrom(_angle(0))
    a.line_spacing = 1
    a.visible = True
    a.multiline = True
    a.size.x_nm = _nm(0.8)
    a.size.y_nm = _nm(0.8)
    return f


def build_footprint_instance(
    pads: Iterable[Any],
    fp_name: str,
    x_mm: float,
    y_mm: float,
    body_w: float = 3.0,
    body_h: float = 3.0,
    pad_to_die: float = 0.25,
    rotation: float = 0.0,
    ref: str = "REF**",
) -> Tuple[Any, Dict[str, Any]]:
    """Build a FootprintInstance with an embedded footprint definition.

    ``pads`` items expose number/ptype/shape/x/y/width/height/drill/ratio.
    Returns (FootprintInstance wrapper, info dict).
    """
    pads = list(pads)
    inst = bt.FootprintInstance()
    inst.id.CopyFrom(_id())
    inst.position.CopyFrom(_bvec(x_mm, y_mm))
    inst.orientation.CopyFrom(_angle(rotation))
    inst.layer = 3  # BL_F_Cu

    fp = inst.definition
    fp.id.library_nickname = "AI_Generated"
    fp.id.entry_name = fp_name
    fp.anchor.CopyFrom(_bvec(0, 0))

    cx, cy = x_mm, y_mm
    half_w, half_h = body_w / 2.0, body_h / 2.0

    # reference / value fields
    inst.reference_field.CopyFrom(_bfield("Reference", ref, cx, cy - half_h - 1.0))
    inst.value_field.CopyFrom(_bfield("Value", fp_name, cx, cy + half_h + 1.0))
    fp.reference_field.CopyFrom(_bfield("Reference", ref, cx, cy - half_h - 1.0))
    fp.value_field.CopyFrom(_bfield("Value", fp_name, cx, cy + half_h + 1.0))

    # ---- pads ----
    for p in pads:
        pad = bt.Pad()
        pad.id.CopyFrom(_id())
        pad.number = str(getattr(p, "number", "") or "")
        ptype = str(getattr(p, "ptype", "smd") or "smd").lower()
        pad.type = 1 if ptype in ("th", "thru_hole") else 2  # PT_PTH / PT_SMD
        ps = pad.pad_stack
        ps.type = 1  # PST_NORMAL
        ps.layers.append(3)   # BL_F_Cu
        ps.layers.append(42)  # BL_F_Mask
        ps.layers.append(38)  # BL_F_Paste
        if pad.type == 1:  # thru hole layers
            for lay in (34, 41, 37):  # B_Cu, B_Mask, B_Paste
                ps.layers.append(lay)
        shp = str(getattr(p, "shape", "roundrect") or "roundrect").lower()
        copper = ps.copper_layers.add()
        copper.layer = 3  # BL_F_Cu
        copper.shape = _FP_SHAPE.get(shp, 5)
        copper.size.CopyFrom(_bvec(0, 0))
        copper.size.x_nm = _nm(getattr(p, "width", 1.0) or 1.0)
        copper.size.y_nm = _nm(getattr(p, "height", 1.0) or 1.0)
        copper.corner_rounding_ratio = float(getattr(p, "ratio", 0.25) or 0.25)
        if pad.type == 1:
            drill = max(float(getattr(p, "drill", 0.8) or 0.8), 0.1)
            ps.drill.diameter.CopyFrom(_dist(drill))
            # back copper layer too
            bcu = ps.copper_layers.add()
            bcu.layer = 34
            bcu.shape = copper.shape
            bcu.size.x_nm = copper.size.x_nm
            bcu.size.y_nm = copper.size.y_nm
        # pad absolute position (relative x/y are Y-up -> subtract)
        px = cx + float(getattr(p, "x", 0.0) or 0.0)
        py = cy - float(getattr(p, "y", 0.0) or 0.0)
        pad.position.CopyFrom(_bvec(px, py))
        sp = pad.symbol_pin
        sp.type = 5  # EPT_PASSIVE
        fp.items.append(pack_any(pad))

    # ---- courtyard rectangle (4 segments, F.CrtYd) ----
    margin = pad_to_die
    l, r = cx - half_w - margin, cx + half_w + margin
    t, b = cy - half_h - margin, cy + half_h + margin
    corners = [(l, t), (r, t), (r, b), (l, b)]
    for i in range(4):
        gs = bt.BoardGraphicShape()
        gs.id.CopyFrom(_id())
        gs.layer = 50  # BL_F_CrtYd
        gs.shape.attributes.stroke.width.CopyFrom(_dist(0.05))
        seg = gs.shape.segment
        seg.start.CopyFrom(_bvec(*corners[i]))
        seg.end.CopyFrom(_bvec(*corners[(i + 1) % 4]))
        fp.items.append(pack_any(gs))

    info = {
        "fp_name": fp_name,
        "pads": len(pads),
        "body_w_mm": body_w,
        "body_h_mm": body_h,
        "position": (x_mm, y_mm),
    }
    return inst, info


# ---------------------------------------------------------------------------
# High-level placement into the running KiCad 11 editors
# ---------------------------------------------------------------------------
GRID_MM = 1.27  # 50 mil schematic / PCB placement grid


class PlacementError(RuntimeError):
    """Raised with a user-readable reason when placement cannot proceed."""


def _num(mm: float) -> float:
    return float(mm)


def _ceil_grid(mm: float, grid: float = GRID_MM) -> float:
    return round(math.ceil(round(mm / grid, 6)) * grid, 4)


def _connect_running(timeout_ms: int = 12000):
    """Attach to the running KiCad GUI.

    When KiCad launched the plugin as an API action it exports
    ``KICAD_API_SOCKET``; otherwise kipy falls back to the platform default
    socket of the GUI's API server.
    """
    try:
        from kipy import KiCad
    except Exception as exc:  # pragma: no cover - import failure
        raise PlacementError(
            "无法加载 KiCad IPC 客户端（kipy）。请确认插件依赖已正确安装。\n" + str(exc)
        )
    try:
        k = KiCad(timeout_ms=timeout_ms)
        k.ping()
    except Exception as exc:
        raise PlacementError(
            "无法连接到正在运行的 KiCad。请确认 KiCad 11 已打开，"
            "且 首选项 → API 服务器 已启用。\n" + str(exc)
        )
    return k


def _require_kicad11(k) -> None:
    try:
        v = k.get_version()
        major = int(getattr(v, "major", 0))
        minor = int(getattr(v, "minor", 0))
    except Exception:
        return  # cannot determine -> let the following IPC call report
    if major < 11 and not (major == 10 and minor >= 99):
        raise PlacementError(
            f"放置功能需要 KiCad 11（当前 {major}.{minor}）。\n"
            "KiCad 10 的原理图接口不支持直接放置，请使用「复制到编辑器」后 Ctrl+V。"
        )


def _next_reference(existing: Iterable[str], prefix: str) -> str:
    """Pick the next free reference like U12 for prefix 'U'.

    If the user already supplied digits (U1) or a '?' (U?), keep it as-is.
    """
    prefix = (prefix or "U").strip() or "U"
    if prefix.endswith("?") or re.search(r"\d$", prefix):
        return prefix
    pat = re.compile(r"^" + re.escape(prefix) + r"(\d+)[A-Z]?$")
    max_n = 0
    for ref in existing:
        m = pat.match((ref or "").strip())
        if m:
            try:
                max_n = max(max_n, int(m.group(1)))
            except ValueError:
                pass
    return f"{prefix}{max_n + 1}"


# ---------------------------------------------------------------------------
# Local KiCad libraries (same layout as the installed LCSC / EasyEDA plugin)
# ---------------------------------------------------------------------------
PLUGIN_ID = "com.github.haydenhu.sch-ai-assistant"
LIB_NICKNAME = "AI_KICAD"
SYM_LIB_DESCR = "AI Pin Assistant 生成符号库"
FP_LIB_DESCR = "AI Pin Assistant 生成封装库"
SYM_LIB_HEADER = (
    "(kicad_symbol_lib\n"
    "\t(version 20251024)\n"
    '\t(generator "kicad_symbol_editor")\n'
    '\t(generator_version "11.0")\n'
    ")\n"
)


def _global_config_dir() -> str:
    env = os.environ.get("KICAD_CONFIG_HOME")
    if env:
        return env
    home = os.path.expanduser("~")
    if platform.system() == "Windows":
        return os.path.join(os.environ.get("APPDATA") or home, "kicad", "11.0")
    if platform.system() == "Darwin":
        return os.path.join(home, "Library", "Application Support", "kicad", "11.0")
    return os.path.join(home, ".config", "kicad", "11.0")


def _plugin_lib_root(k=None) -> str:
    base = ""
    if k is not None:
        try:
            base = k.get_plugin_settings_path(PLUGIN_ID) or ""
        except Exception:
            pass
    if not base:
        base = os.path.join(_global_config_dir(), "plugins", PLUGIN_ID)
    return os.path.join(base, "ai_kicad")


def _safe_lib_name(name: str) -> str:
    name = (name or "").strip().replace(" ", "_")
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
    return name or "AI_PART"


def _matching_paren(text: str, start: int) -> int:
    """Return the index of the ')' matching the '(' at *start* (S-expr aware)."""
    depth = 0
    in_str = False
    i = start
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1


def _upsert_symbol_in_lib(lib_path: str, sym_name: str, lib_content: str) -> str:
    """Write `sym_name` into `lib_path`, replacing an existing entry of the same name."""
    os.makedirs(os.path.dirname(lib_path), exist_ok=True)
    text = (open(lib_path, encoding="utf-8").read()
            if os.path.isfile(lib_path) else SYM_LIB_HEADER)
    m = re.search(r'\(symbol\s+"' + re.escape(sym_name) + r'"', lib_content)
    if not m:
        raise PlacementError(f'生成的符号定义缺少 (symbol "{sym_name}")')
    entry = lib_content[m.start():_matching_paren(lib_content, m.start()) + 1]

    pat = re.compile(r'(?m)^(\s*)\(symbol\s+"' + re.escape(sym_name) + r'"')
    for hit in pat.finditer(text):
        start = hit.start(1)
        open_paren = hit.start(1) + len(hit.group(1))
        end = _matching_paren(text, open_paren)
        if end < 0:
            continue
        text = text[:start] + "  " + entry + text[end + 1:]
        break
    else:
        idx = text.rfind(")")
        if idx < 0:
            text = SYM_LIB_HEADER
            idx = text.rfind(")")
        text = text[:idx] + "  " + entry + "\n" + text[idx:]

    tmp = lib_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, lib_path)
    return lib_path


def _write_lib_table_entry(table_path: str, nickname: str, uri: str,
                           root_tag: str, description: str) -> bool:
    """Add or update one row in sym-lib-table / fp-lib-table (atomic replace)."""
    content = (open(table_path, encoding="utf-8").read()
               if os.path.isfile(table_path) else f"({root_tag}\n)\n")
    entry = (
        f'  (lib (name "{nickname}")(type "KiCad")(uri "{uri}")'
        f'(options "")(descr "{description}"))\n'
    )
    row_re = re.compile(
        r'(?m)^\s*\(lib\s+\(name\s+"' + re.escape(nickname) + r'"\)[^\n]*\n?'
    )
    if row_re.search(content):
        content = row_re.sub(entry, content, count=1)
    else:
        idx = content.rfind(")")
        content = (content[:idx] + entry + content[idx:]
                   if idx >= 0 else f"({root_tag}\n{entry})\n")
    os.makedirs(os.path.dirname(table_path), exist_ok=True)
    tmp = table_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.replace(tmp, table_path)
    return True


def _ensure_library(k, nickname: str, uri: str, is_symbol: bool,
                    description: str = "AI Pin Assistant") -> None:
    """Register the library globally and reload it in the running KiCad."""
    cfg = _global_config_dir()
    table = os.path.join(cfg, "sym-lib-table" if is_symbol else "fp-lib-table")
    _write_lib_table_entry(
        table, nickname, uri.replace("\\", "/"),
        "sym_lib_table" if is_symbol else "fp_lib_table", description,
    )
    try:
        from kipy.proto.common.types import library_types_pb2 as _lt
        lt = _lt.LibraryType.LT_SYMBOL if is_symbol else _lt.LibraryType.LT_FOOTPRINT
        k.reload_library(lt, _lt.LibraryTableScope.LTS_GLOBAL, [nickname])
    except Exception:
        pass


def _library_ready(k, nickname: str, name: str, is_symbol: bool) -> bool:
    try:
        items = (k.get_library_symbols([nickname]) if is_symbol
                 else k.get_library_footprints([nickname]))
        target = f"{nickname}:{name}"
        return any(str(i) == target or getattr(i, "entry_name", "") == name
                   for i in items)
    except Exception:
        return False


def _generator_module():
    try:
        import sch_ai_assistant
    except ImportError:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        import sch_ai_assistant
    return sch_ai_assistant


def _attach_to_cursor(k, editor, item, context: str, interactive: bool = True,
                      item_id: Any = None) -> bool:
    """Select the placed item and enter KiCad's interactive Move mode."""
    if not interactive:
        return False
    try:
        editor.clear_selection()
        editor.add_to_selection(item)
    except Exception:
        pass
    attached = False
    action = ("eeschema.InteractiveMove.move" if context == "schematic"
              else "pcbnew.InteractiveMove.move")
    try:
        resp = k.run_action(action)
        attached = getattr(resp, "status", 0) == 1
    except Exception:
        attached = False
    if not attached and context == "pcb" and item_id is not None:
        try:
            editor.interactive_move(item_id)
            attached = True
        except Exception:
            pass
    if not attached:
        try:
            from kicad_mcp import cursor_attach
        except ImportError:
            import cursor_attach
        try:
            attached = bool(cursor_attach.attach_to_cursor(context))
        except Exception:
            attached = False
    return attached


def _library_restart_hint(kind: str, uri: str) -> PlacementError:
    return PlacementError(
        f"已生成并注册 {kind}库（{uri}），但当前 KiCad 进程尚未加载该库。\n"
        "请完全退出并重新启动 KiCad 11，打开对应的编辑器后再次点击放置按钮（只需一次）。"
    )


def _schematic_place_pos(sch, half_w: float, pin_len: float) -> Tuple[float, float]:
    """Find a free spot: right of every existing symbol, top-aligned on grid."""
    xs: List[float] = []
    ys: List[float] = []
    try:
        for s in sch.get_symbols():
            try:
                p = s.position
                xs.append(p.x / MM)
                ys.append(p.y / MM)
            except Exception:
                continue
    except Exception:
        pass
    if xs:
        x = _ceil_grid(max(xs) + 12.7 + half_w + pin_len)
        y = _round_grid(min(ys))
    else:
        x, y = 50.8, 50.8
    return x, y


def place_symbol_in_current_schematic(
    pins: Iterable[Any],
    sym_name: str,
    ref_prefix: str,
    pin_length_mm: float = 2.54,
    pin_spacing_mm: float = 2.54,
    rotation: int = 0,
    interactive: bool = True,
) -> Dict[str, Any]:
    """Write the symbol to the local AI_KICAD library and place it from library.

    Uses ``place_symbol_from_library`` and then attaches the new symbol to the
    mouse cursor (same interactive workflow as the LCSC / EasyEDA plugin).
    """
    pins = list(pins)
    if not pins:
        raise PlacementError("没有引脚数据")
    k = _connect_running()
    _require_kicad11(k)
    try:
        from kipy.proto.common.types import DocumentType
    except Exception as exc:  # pragma: no cover
        raise PlacementError("当前环境不支持 KiCad 11 原理图接口。\n" + str(exc))
    docs = list(k.get_open_documents(DocumentType.DOCTYPE_SCHEMATIC))
    if not docs:
        raise PlacementError("KiCad 当前没有打开原理图。请先打开原理图编辑器。")
    try:
        sch = k.get_schematic()
    except Exception as exc:
        raise PlacementError("无法访问当前原理图。\n" + str(exc))

    refs: List[str] = []
    try:
        for s in sch.get_symbols():
            try:
                refs.append(s.reference)
            except Exception:
                pass
    except Exception:
        pass
    ref = _next_reference(refs, ref_prefix)

    pin_len = _round_grid(float(pin_length_mm or 2.54))
    spacing = float(pin_spacing_mm or 2.54)
    safe = _safe_lib_name(sym_name)

    # 1) Write the KiCad 11 native symbol library file & register it.
    gen = _generator_module()
    lib_content = gen.generate_kicad_symbol(
        safe, ref_prefix, pins, pin_len, spacing
    )
    root = _plugin_lib_root(k)
    lib_path = os.path.join(root, f"{LIB_NICKNAME}.kicad_sym")
    _upsert_symbol_in_lib(lib_path, safe, lib_content)
    uri = lib_path.replace("\\", "/")
    _ensure_library(k, LIB_NICKNAME, uri, True, SYM_LIB_DESCR)
    if not _library_ready(k, LIB_NICKNAME, safe, True):
        raise _library_restart_hint("符号", uri)

    # 2) Pick a free spot and place from the library.
    _, info = build_symbol_instance(
        pins, safe, ref, 0.0, 0.0, pin_len, spacing, rotation
    )
    x, y = _schematic_place_pos(sch, info["half_w_mm"], pin_len)
    from kipy.geometry import Vector2
    lib_id = f"{LIB_NICKNAME}:{safe}"
    pos = Vector2.from_xy_mm(x, y)
    try:
        item = sch.place_symbol_from_library(lib_id, pos, reference=ref)
    except Exception as exc:
        # Library table may still be loading asynchronously: reload and retry once.
        try:
            _ensure_library(k, LIB_NICKNAME, uri, True, SYM_LIB_DESCR)
            time.sleep(0.25)
            item = sch.place_symbol_from_library(lib_id, pos, reference=ref)
        except Exception as exc2:
            raise PlacementError("从库放置符号到原理图失败。\n" + str(exc2))
    attached = _attach_to_cursor(k, sch, item, "schematic", interactive)
    return {
        "ok": True,
        "kind": "symbol",
        "name": safe,
        "lib_id": lib_id,
        "attached": attached,
        "reference": item.reference,
        "x_mm": round(x, 3),
        "y_mm": round(y, 3),
        "pins": len(pins),
        "half_w_mm": info["half_w_mm"],
        "half_h_mm": info["half_h_mm"],
    }


def _board_place_pos(board, body_w: float) -> Tuple[float, float]:
    """Find a free spot: right of every existing footprint, top-aligned."""
    xs: List[float] = []
    ys: List[float] = []
    try:
        for fp in board.get_footprints():
            try:
                p = fp.position
                xs.append(p.x / MM)
                ys.append(p.y / MM)
            except Exception:
                continue
    except Exception:
        pass
    if xs:
        x = _ceil_grid(max(xs) + 10.0 + body_w / 2.0)
        y = _round_grid(min(ys))
    else:
        x, y = 50.8, 50.8
    return x, y


def place_footprint_in_current_board(
    pads: Iterable[Any],
    fp_name: str,
    body_w: float = 3.0,
    body_h: float = 3.0,
    pad_to_die: float = 0.25,
    rotation: float = 0.0,
    interactive: bool = True,
    fp_data: Any = None,
) -> Dict[str, Any]:
    """Write the footprint to the local AI_KICAD.pretty library and place it.

    Uses ``place_footprint_from_library`` and attaches the new footprint to the
    mouse cursor (same interactive workflow as the LCSC / EasyEDA plugin).
    """
    pads = list(pads)
    if not pads:
        raise PlacementError("没有焊盘数据")
    k = _connect_running()
    _require_kicad11(k)
    try:
        from kipy.proto.common.types import DocumentType
    except Exception as exc:  # pragma: no cover
        raise PlacementError("当前环境不支持 KiCad 11 PCB 接口。\n" + str(exc))
    docs = list(k.get_open_documents(DocumentType.DOCTYPE_PCB))
    if not docs:
        raise PlacementError("KiCad 当前没有打开 PCB。请先打开 PCB 编辑器。")
    try:
        board = k.get_board()
    except Exception as exc:
        raise PlacementError("无法访问当前 PCB。\n" + str(exc))

    bw = float(body_w or 3.0)
    bh = float(body_h or 3.0)
    safe = _safe_lib_name(fp_name)

    # 1) Write the standalone .kicad_mod into the AI_KICAD.pretty library.
    gen = _generator_module()
    if fp_data is None:
        fp_data = gen.FootprintData(
            name=safe, body_w=bw, body_h=bh, pads=pads,
            courtyard=float(pad_to_die or 0.25),
        )
    mod_content = gen.generate_kicad_footprint(fp_data, name=safe)
    root = _plugin_lib_root(k)
    fp_dir = os.path.join(root, f"{LIB_NICKNAME}.pretty")
    os.makedirs(fp_dir, exist_ok=True)
    mod_path = os.path.join(fp_dir, f"{safe}.kicad_mod")
    tmp = mod_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(mod_content)
    os.replace(tmp, mod_path)
    uri = fp_dir.replace("\\", "/")
    _ensure_library(k, LIB_NICKNAME, uri, False, FP_LIB_DESCR)
    if not _library_ready(k, LIB_NICKNAME, safe, False):
        raise _library_restart_hint("封装", uri)

    # 2) Pick a free spot and place from the library.
    x, y = _board_place_pos(board, bw)
    from kipy.geometry import Angle, Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer
    lib_id = f"{LIB_NICKNAME}:{safe}"
    pos = Vector2.from_xy_mm(x, y)
    ori = Angle.from_degrees(float(rotation or 0.0))
    try:
        item = board.place_footprint_from_library(
            lib_id, pos, orientation=ori, layer=BoardLayer.BL_F_Cu
        )
    except Exception as exc:
        try:
            _ensure_library(k, LIB_NICKNAME, uri, False, FP_LIB_DESCR)
            time.sleep(0.25)
            item = board.place_footprint_from_library(
                lib_id, pos, orientation=ori, layer=BoardLayer.BL_F_Cu
            )
        except Exception as exc2:
            raise PlacementError("从库放置封装到 PCB 失败。\n" + str(exc2))
    attached = _attach_to_cursor(k, board, item, "pcb", interactive,
                                 item_id=getattr(item, "id", None))
    return {
        "ok": True,
        "kind": "footprint",
        "name": safe,
        "lib_id": lib_id,
        "attached": attached,
        "x_mm": round(x, 3),
        "y_mm": round(y, 3),
        "pads": len(pads),
        "body_w_mm": bw,
        "body_h_mm": bh,
    }
