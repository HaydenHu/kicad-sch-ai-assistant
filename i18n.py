"""
Multi-language support. Auto-detects system language, falls back to English.
"""

import locale
import os


def _detect_lang():
    """Detect UI language: zh for Chinese, en for others."""
    # 1. Check environment
    for env in ["LANG", "LC_ALL", "LANGUAGE", "KICAD_LANG"]:
        v = os.environ.get(env, "")
        if v and "zh" in v.lower():
            return "zh"
    # 2. Windows: try GetUserDefaultUILanguage
    try:
        import ctypes
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        # Primary language ID: 0x04 = Chinese
        if (lang_id & 0xFF) == 0x04:
            return "zh"
    except Exception:
        pass
    # 3. locale fallback
    try:
        lc = locale.getdefaultlocale()
        if lc and lc[0] and "zh" in lc[0].lower():
            return "zh"
    except Exception:
        pass
    # 4. Check for common Chinese code pages
    try:
        import ctypes
        acp = ctypes.windll.kernel32.GetACP()
        if acp in (936, 54936, 950):  # GBK, GB18030, Big5
            return "zh"
    except Exception:
        pass
    return "en"


LANG = _detect_lang()

STRINGS = {
    "zh": {
        "title": "AI 引脚助手",

        "paste": "粘贴",
        "file": "文件",
        "symbol_recog": "识别符号",
        "fp_recog": "识别封装",
        "fp_force_recog": "重新识别",
        "fp_force_hint": "忽略缓存，对当前图片重新识别（会重新调用 API）",
        "image_updated": "已更新图片（指纹 {h}），可继续识别。",
        "send": "发送",

        "copy_editor": "复制到符号编辑器",
        "copy_fp_editor": "复制到封装编辑器",
        "place_sch": "放置到原理图",
        "place_pcb": "放置到 PCB",
        "placing_sym": "正在放置符号到当前原理图…",
        "placing_fp": "正在放置封装到当前 PCB…",
        "placed_sym": "已放置符号 {ref}（{n} 个引脚，库 {lib_id}）到原理图 ({x}, {y}) mm。",
        "placed_fp": "已放置封装 {name}（{n} 个焊盘，库 {lib_id}）到 PCB ({x}, {y}) mm。",
        "interactive_hint": "已吸附到鼠标指针：在 KiCad 中移动并单击放下（R 旋转，Esc 取消）",
        "place_failed": "放置失败：\n{e}",
        "place_failed_title": "放置失败",
        "save_sym": "保存 .kicad_sym",
        "save_fp": "保存 .kicad_mod",
        "export_json": "导出 JSON",
        "settings_btn": "设置",

        "settings_title": "设置",
        "api_key": "API Key",
        "model": "模型",
         "endpoint": "接入点",
        "save_key": "保存 Key",
        "free_key": "免费获取",
        "symbol_name": "符号名称",
        "ref_prefix": "参考前缀",
        "pin_length": "引脚长度 (mm)",
        "pin_spacing": "引脚间距 (mm)",
        "show_numbers": "显示引脚编号",
        "show_names": "显示引脚名称",

        "footprint_settings": "封装设置",
        "fp_name": "封装名称",
        "body_width": "本体宽度 (mm)",
        "body_height": "本体高度 (mm)",
        "courtyard_margin": "Courtyard 边距 (mm)",
        "silk_width": "丝印线宽 (mm)",

        "welcome": "欢迎！粘贴引脚图点击「识别符号」，或粘贴尺寸图点击「识别封装」。",
        "thinking": "思考中...",
        "analyzing": "正在分析图片...",
        "analyzing_fp": "正在分析尺寸图，提取封装几何...",

        "image_pasted": "已粘贴图片，点击「识别符号」或「识别封装」开始分析。",
        "image_loaded": "已加载图片: {name}，点击「识别符号」或「识别封装」。",

        "no_image": "未加载图片。请先粘贴或打开一张引脚图/尺寸图。",
        "no_image_fp": "未加载图片。请先粘贴或打开一张尺寸图。",
        "no_api_key": "API Key 未设置。请打开设置输入密钥。",
        "no_pins": "未检测到引脚。尝试更清晰的图片或检查 API Key。",
        "analysis_failed": "分析失败:\n{error}",
        "success_pins": "成功提取 {n} 个引脚。\n{s}",
        "success_pads": "成功提取 {n} 个焊盘，本体 {w} × {h} mm。",
        "fp_summary": "{src}：本体 {w} × {h} mm，{n} 个焊盘（各边 {s}），节距 {p} mm。{cache}请核对表格与设置。",
        "fp_src_vision": "像素几何识别（稳定）",
        "fp_src_ai": "AI 识别",
        "fp_cached": "使用已缓存结果；",
        "fp_warn": "识别结果存疑，已做自动修正：\n{s}\n请对照尺寸图人工核对后再复制。",
        "fp_warn_title": "识别结果存疑",
        "no_pads": "未检测到焊盘。请尝试更清晰的尺寸图。",

        "no_pins_grid": "没有引脚数据。请先识别一张引脚图。",
        "no_pads_grid": "没有焊盘数据。请先识别一张尺寸图。",
        "copied": "已复制 {n} 个引脚。切换到 KiCad 符号编辑器按 Ctrl+V 粘贴。",
        "copied_fp": "已复制封装（{n} 个焊盘）。切换到 KiCad 封装编辑器按 Ctrl+V 粘贴。",
        "saved": "已保存: {path}",
        "exported": "已导出: {path}",
        "api_saved": "API Key 已保存。",

        "unsupported_format": "不支持的图片格式。",
        "no_clipboard": "剪贴板中没有图片。",

        "preview_title": "图片预览",
        "click_close": "点击图片或按 Esc 关闭",

        "chat_sidebar": "",
        "chat_send": "",
        "extracted_pins": "已提取引脚",
        "extracted_pads": "已提取焊盘",
        "tab_sym": "符号引脚",
        "tab_fp": "封装焊盘",
        "api_settings": "API 设置",
        "symbol_settings": "符号设置",
        "ok": "确定",
        "cancel": "取消",
        "model_hint": "选择预设或输入自定义模型名",
        "api_key_hint": "选择预设或输入自定义 API Key",
        "endpoint_hint": "选择预设或输入自定义接入点",

        "mcp_start": "启动 MCP 服务",
        "mcp_stop": "停止 MCP 服务",
        "mcp_starting": "正在启动 MCP…",
        "mcp_stage_detect": "正在启动 MCP · 检测 KiCad 版本…",
        "mcp_stage_python": "正在启动 MCP · 查找 Python…",
        "mcp_stage_launch": "正在启动 MCP · 启动服务进程…",
        "mcp_stage_wait": "正在启动 MCP · 等待服务就绪…",
        "mcp_running": "MCP 运行中: {url}",
        "mcp_stopped": "MCP 已停止",
        "mcp_disabled": "当前 KiCad 版本不支持 MCP（需要 10.99/11）。\n{reason}",
        "mcp_no_python": "找不到带 mcp 依赖的 Python 解释器。\n请在设置里填写 Python 路径。",
        "mcp_start_fail": "MCP 服务启动失败:\n{error}",
        "mcp_hint": "MCP 服务已启动。把下面的配置加入 WorkBuddy / DSh / Claude Desktop 的 mcp.json：",
        "mcp_copy_cfg": "复制 MCP 配置",
        "mcp_copied_cfg": "MCP 配置已复制到剪贴板。",
        "mcp_python_label": "MCP Python 路径",
        "mcp_python_hint": "带 mcp 依赖的 python.exe；留空则自动探测",
        "mcp_port_label": "MCP 端口",
        "mcp_mode_label": "绘制模式",
        "mcp_mode_gui": "GUI 实时（默认）",
        "mcp_mode_headless": "无头（无窗口）",
        "mcp_settings": "MCP 设置",
    },
    "en": {
        "title": "AI Pin Assistant",

        "paste": "Paste",
        "file": "File",
        "symbol_recog": "Recognize",
        "fp_recog": "Recognize FP",
        "fp_force_recog": "Re-recognize",
        "fp_force_hint": "Ignore cache and re-analyze the current image (calls the API again)",
        "image_updated": "Image updated (fingerprint {h}). Ready to recognize.",
        "send": "Send",

        "copy_editor": "Copy to Editor",
        "copy_fp_editor": "Copy FP to Editor",
        "place_sch": "Place in Schematic",
        "place_pcb": "Place in PCB",
        "placing_sym": "Placing symbol into the open schematic…",
        "placing_fp": "Placing footprint into the open PCB…",
        "placed_sym": "Placed symbol {ref} ({n} pins, library {lib_id}) into the schematic at ({x}, {y}) mm.",
        "placed_fp": "Placed footprint {name} ({n} pads, library {lib_id}) into the PCB at ({x}, {y}) mm.",
        "interactive_hint": "Attached to cursor: move in KiCad and click to drop (R rotate, Esc cancel)",
        "place_failed": "Placement failed:\n{e}",
        "place_failed_title": "Placement Failed",
        "save_sym": "Save .kicad_sym",
        "save_fp": "Save .kicad_mod",
        "export_json": "Export JSON",
        "settings_btn": "Settings",

        "settings_title": "Settings",
        "api_key": "API Key",
        "model": "Model",
        "endpoint": "Endpoint",
        "save_key": "Save Key",
        "free_key": "Get Free Key",
        "symbol_name": "Symbol Name",
        "ref_prefix": "Ref Prefix",
        "pin_length": "Pin Length (mm)",
        "pin_spacing": "Pin Spacing (mm)",
        "show_numbers": "Show Pin Numbers",
        "show_names": "Show Pin Names",

        "footprint_settings": "Footprint Settings",
        "fp_name": "Footprint Name",
        "body_width": "Body Width (mm)",
        "body_height": "Body Height (mm)",
        "courtyard_margin": "Courtyard Margin (mm)",
        "silk_width": "Silkscreen Line Width (mm)",

        "welcome": "Welcome! Paste a pinout and click Recognize, or paste a dimension drawing and click Recognize FP.",
        "thinking": "Thinking...",
        "analyzing": "Analyzing image...",
        "analyzing_fp": "Analyzing dimension drawing...",

        "image_pasted": "Image pasted. Click Recognize or Recognize FP.",
        "image_loaded": "Image loaded: {name}. Click Recognize or Recognize FP.",

        "no_image": "No image loaded. Paste or open a pin diagram / dimension drawing first.",
        "no_image_fp": "No image loaded. Paste or open a dimension drawing first.",
        "no_api_key": "API key not set. Open Settings and enter your API key.",
        "no_pins": "No pins detected. Try a clearer image or check your API key.",
        "analysis_failed": "Analysis failed:\n{error}",
        "success_pins": "Success: {n} pins extracted.\n{s}",
        "success_pads": "Success: {n} pads extracted, body {w} x {h} mm.",
        "fp_summary": "{src}: body {w} x {h} mm, {n} pads (per side {s}), pitch {p} mm. {cache}Please verify the table and settings.",
        "fp_src_vision": "Pixel geometry (deterministic)",
        "fp_src_ai": "AI recognition",
        "fp_cached": "Cached result; ",
        "fp_warn": "Suspicious recognition result, auto-corrected:\n{s}\nCheck against the drawing before copying.",
        "fp_warn_title": "Suspicious recognition",
        "no_pads": "No pads detected. Try a clearer dimension drawing.",

        "no_pins_grid": "No pin data. Analyze an image first.",
        "no_pads_grid": "No pad data. Analyze a dimension drawing first.",
        "copied": "Copied {n} pins. Switch to KiCad Symbol Editor and press Ctrl+V.",
        "copied_fp": "Copied footprint ({n} pads). Switch to KiCad Footprint Editor and press Ctrl+V.",
        "saved": "Saved: {path}",
        "exported": "Exported: {path}",
        "api_saved": "API key saved.",

        "unsupported_format": "Unsupported image format.",
        "no_clipboard": "No image found on clipboard.",

        "preview_title": "Image Preview",
        "click_close": "Click image or press Escape to close",

        "extracted_pins": "Extracted Pins",
        "extracted_pads": "Extracted Pads",
        "tab_sym": "Symbol Pins",
        "tab_fp": "Footprint Pads",
        "api_settings": "API Settings",
        "symbol_settings": "Symbol Settings",
        "ok": "OK",
        "cancel": "Cancel",
        "model_hint": "Select a preset or type a custom model name",
        "api_key_hint": "Select a preset or type a custom API Key",
        "endpoint_hint": "Select a preset or type a custom endpoint",

        "mcp_start": "Start MCP Server",
        "mcp_stop": "Stop MCP Server",
        "mcp_starting": "Starting MCP…",
        "mcp_stage_detect": "Starting MCP · Detecting KiCad version…",
        "mcp_stage_python": "Starting MCP · Locating Python…",
        "mcp_stage_launch": "Starting MCP · Launching server…",
        "mcp_stage_wait": "Starting MCP · Waiting for server…",
        "mcp_running": "MCP running: {url}",
        "mcp_stopped": "MCP stopped",
        "mcp_disabled": "This KiCad version has no MCP support (needs 10.99/11).\n{reason}",
        "mcp_no_python": "No Python with the mcp package found.\nSet the Python path in Settings.",
        "mcp_start_fail": "Failed to start MCP server:\n{error}",
        "mcp_hint": "MCP server is running. Add this to your WorkBuddy / DSh / Claude Desktop mcp.json:",
        "mcp_copy_cfg": "Copy MCP Config",
        "mcp_copied_cfg": "MCP config copied to clipboard.",
        "mcp_python_label": "MCP Python path",
        "mcp_python_hint": "python.exe with mcp installed; leave empty to auto-detect",
        "mcp_port_label": "MCP port",
        "mcp_mode_label": "Draw mode",
        "mcp_mode_gui": "GUI live (default)",
        "mcp_mode_headless": "Headless (no window)",
        "mcp_settings": "MCP Settings",
    },
}


def T(key: str, **kwargs) -> str:
    """Translate a key. Falls back to English if key not found in current language."""
    text = STRINGS.get(LANG, STRINGS["en"]).get(key)
    if text is None:
        text = STRINGS["en"].get(key, key)
    if kwargs:
        try:
            text = text.format(**kwargs)
        except Exception:
            pass
    return text
