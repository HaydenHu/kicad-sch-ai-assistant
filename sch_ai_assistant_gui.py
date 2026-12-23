"""
KiCad Sch AI Pin Assistant - GUI
Layout: top bar | split left(chat+input+thumb) / right(pin table)
"""

import base64, hashlib, io, json, os, shutil, socket, subprocess, sys, threading, time
from datetime import datetime

import wx
import wx.grid as gridlib
from i18n import T

DBG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debug.log")

def _log(msg):
    try:
        with open(DBG, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n")
    except Exception:
        pass

class PinData:
    def __init__(self, number="", name="", etype="passive", shape="line", side="left", index=0):
        self.number = number; self.name = name; self.etype = etype
        self.shape = shape; self.side = side; self.index = index

class PadData:
    def __init__(self, number="", ptype="smd", shape="roundrect", x=0.0, y=0.0,
                 width=1.0, height=1.0, drill=0.0, ratio=0.25):
        self.number = number; self.ptype = ptype; self.shape = shape
        self.x = x; self.y = y; self.width = width; self.height = height
        self.drill = drill; self.ratio = ratio

class FootprintData:
    def __init__(self, name="NEW_FOOTPRINT", body_w=2.0, body_h=1.0, pads=None,
                 courtyard=0.25, silk_width=0.12, counts=None, warnings=None,
                 source="ai", pitch=0.0, cache_hit=False):
        self.name = name; self.body_w = body_w; self.body_h = body_h
        self.pads = pads if pads is not None else []
        self.courtyard = courtyard; self.silk_width = silk_width
        self.counts = counts if counts is not None else {}
        self.warnings = list(warnings) if warnings else []
        self.source = source; self.pitch = pitch; self.cache_hit = cache_hit

ETYPE_CHOICES = ["passive","input","output","bidirectional","tri_state",
    "power_in","power_out","open_collector","open_emitter","no_connect","unspecified"]
SHAPE_CHOICES = ["line","inverted","clock","inverted_clock",
    "input_low","clock_low","output_low","non_logic"]
SIDE_CHOICES = ["left","right","top","bottom"]
PAD_TYPE_CHOICES = ["smd","th"]
PAD_SHAPE_CHOICES = ["roundrect","rect","circle","oval"]

MODEL_PRESETS = {
    "agnes-2.5-flash": {
        "endpoint": "https://api.agnes-ai.cn/v1/chat/completions",
        "api_key": "sk-H6dvNuYBnFoRapkiRjvX06xvewuIjqXV3rlaxUTfZIsjNHty"
    },
    "agnes-3.0-flash": {
        "endpoint": "https://api.agnes-ai.cn/v1/chat/completions",
        "api_key": ""
    },
    "agnes-2.5-pro": {
        "endpoint": "https://api.agnes-ai.cn/v1/chat/completions",
        "api_key": ""
    },
    "minimax-m3": {
        "endpoint": "https://api.minimax.chat/v1",
        "api_key": ""
    },
    "kimi-k2.5": {
        "endpoint": "https://api.moonshot.cn/v1",
        "api_key": ""
    },
    "deepseek-v4-flash-vision-exp": {
        "endpoint": "https://api.deepseek.com/chat/completions",
        "api_key": ""
    },
}

class ThumbnailButton(wx.Panel):
    def __init__(self, parent, size=(100,80)):
        super().__init__(parent, size=size)
        self._png = b""
        self._sb = wx.StaticBitmap(self, bitmap=wx.Bitmap(size[0], size[1]))
        self._sb.Bind(wx.EVT_LEFT_DOWN, self._on_click)
        self.SetMinSize(size)
        self.SetToolTip("Click to enlarge")

    def set_image(self, png_bytes):
        self._png = png_bytes
        parent = self.GetTopLevelParent()
        preview_dlg = getattr(parent, '_preview_dlg', None)
        preview_sb = getattr(parent, '_preview_sb', None)

        if png_bytes and len(png_bytes) > 10:
            try:
                img = wx.Image(io.BytesIO(png_bytes))
                if img.IsOk():
                    # Thumbnail: fit to widget size
                    w, h = max(self.GetSize()[0], 100), max(self.GetSize()[1], 80)
                    iw, ih = img.GetWidth(), img.GetHeight()
                    sc = min(w/iw, h/ih, 1.0)
                    thumb_bmp = wx.Bitmap(img.Scale(int(iw*sc), int(ih*sc)))
                    self._sb.SetBitmap(thumb_bmp)
                    self.SetToolTip("Click to enlarge")
                    self.Layout()

                    # Update open preview dialog if it exists
                    if preview_dlg and (not hasattr(preview_dlg, 'IsDestroyed') or not preview_dlg.IsDestroyed()):
                        if preview_sb and (not hasattr(preview_sb, 'IsDestroyed') or not preview_sb.IsDestroyed()):
                            pw, ph = 600, 450
                            pw2, ph2 = img.GetWidth(), img.GetHeight()
                            psc = min(pw/pw2, ph/ph2, 1.0)
                            pnbmp = wx.Bitmap(img.Scale(int(pw2*psc), int(ph2*psc), wx.IMAGE_QUALITY_HIGH))
                            preview_sb.SetBitmap(pnbmp)
                            preview_dlg.Raise()
                            preview_dlg.Fit()
                            preview_dlg.Layout()
                    return
            except Exception:
                pass

        empty = wx.Bitmap(max(self.GetSize()[0], 100), max(self.GetSize()[1], 80))
        self._sb.SetBitmap(empty)
        self.SetToolTip("No image")
        self.Layout()

    def get_png(self): return self._png

    def clear(self):
        self._png = b""
        parent = self.GetTopLevelParent()
        preview_dlg = getattr(parent, '_preview_dlg', None)
        preview_sb = getattr(parent, '_preview_sb', None)
        empty = wx.Bitmap(max(self.GetSize()[0], 100), max(self.GetSize()[1], 80))
        self._sb.SetBitmap(empty)
        self.SetToolTip("")
        self.Layout()
        dlg_ok = preview_dlg is not None and (not hasattr(preview_dlg, 'IsDestroyed') or not preview_dlg.IsDestroyed())
        if dlg_ok and preview_sb:
            preview_sb.SetBitmap(empty)
            preview_dlg.Raise()
            preview_dlg.Fit()
            preview_dlg.Layout()

    def _on_click(self, event):
        if not self._png or len(self._png) < 10: return
        try:
            img = wx.Image(io.BytesIO(self._png))
            if not img.IsOk(): return
            iw, ih = img.GetWidth(), img.GetHeight()
            max_w, max_h = 600, 450
            sc = min(max_w/iw, max_h/ih, 1.0)
            nw, nh = int(iw*sc), int(ih*sc)
            bmp = wx.Bitmap(img.Scale(nw, nh, wx.IMAGE_QUALITY_HIGH))
        except Exception:
            return
        # Reuse existing preview dialog if still open
        parent = self.GetTopLevelParent()
        old_dlg = getattr(parent, '_preview_dlg', None)
        if old_dlg and (not hasattr(old_dlg, 'IsDestroyed') or not old_dlg.IsDestroyed()):
            old_dlg = parent._preview_dlg
            old_sb = getattr(parent, '_preview_sb', None)
            if old_sb and old_sb.IsOk() and old_sb.IsAlive():
                new_bmp = wx.Bitmap(img.Scale(nw, nh, wx.IMAGE_QUALITY_HIGH))
                old_sb.SetBitmap(new_bmp)
                old_dlg.Raise()
                old_dlg.Fit()
                old_dlg.Layout()
                return
        # Create new preview dialog
        self._new_preview(parent, nw, nh, bmp)

    def _new_preview(self, parent, nw, nh, bmp):
        dlg = wx.Dialog(parent, title=T("preview_title"),
                        style=wx.DEFAULT_DIALOG_STYLE|wx.RESIZE_BORDER)
        mp = wx.Panel(dlg)
        s = wx.BoxSizer(wx.VERTICAL)
        sb = wx.StaticBitmap(mp, bitmap=bmp)
        s.Add(sb, 1, wx.EXPAND|wx.ALL, 10)
        mp.SetSizer(s)
        dlg.SetClientSize((nw+20, nh+70))
        dlg.CentreOnParent()
        parent._preview_dlg = dlg
        parent._preview_sb = sb
        dlg.Show()
        dlg.Bind(wx.EVT_CLOSE, lambda e: (
            parent.__setattr__('_preview_dlg', None),
            parent.__setattr__('_preview_sb', None),
            dlg.Destroy()))

class ChatMessagePanel(wx.Panel):
    def __init__(self, parent, role, text, image_bytes=None):
        super().__init__(parent)
        colours = {"user": wx.Colour(227,242,253), "ai": wx.Colour(243,255,243), "system": wx.Colour(255,248,225)}
        self.SetBackgroundColour(colours.get(role, wx.WHITE))
        main = wx.BoxSizer(wx.HORIZONTAL)
        av = {"user":"[You]", "ai":"[AI]", "system":"[*]"}
        avatar = wx.StaticText(self, label=av.get(role,"[ ]"))
        main.Add(avatar, 0, wx.ALIGN_TOP|wx.ALL, 4)
        content = wx.BoxSizer(wx.VERTICAL)
        tl = wx.StaticText(self, label=datetime.now().strftime("%H:%M"))
        tl.SetForegroundColour(wx.Colour(150,150,150))
        content.Add(tl, 0, wx.BOTTOM, 2)
        txt = wx.StaticText(self, label=text)
        txt.Wrap(380); content.Add(txt, 0, wx.EXPAND)
        if image_bytes and len(image_bytes) > 10:
            try:
                img = wx.Image(io.BytesIO(image_bytes))
                if img.IsOk():
                    thumb = wx.Bitmap(img.Scale(80,60))
                    sb = wx.StaticBitmap(self, bitmap=thumb)
                    sb.SetToolTip("Click to enlarge")
                    sb.Bind(wx.EVT_LEFT_DOWN, lambda e: self._preview(image_bytes))
                    content.Add(sb, 0, wx.TOP|wx.LEFT, 4)
            except Exception: pass
        main.Add(content, 1, wx.EXPAND|wx.ALL, 4)
        self.SetSizer(main); self.SetMinSize((350,-1))

    def _preview(self, png_bytes):
        dlg = wx.Dialog(self, title=T("preview_title"), style=wx.DEFAULT_DIALOG_STYLE|wx.RESIZE_BORDER)
        dlg.SetSize((600,480)); p = wx.Panel(dlg); s = wx.BoxSizer(wx.VERTICAL)
        img = wx.Image(io.BytesIO(png_bytes))
        sc = min(580/img.GetWidth(), 440/img.GetHeight(), 1.0)
        bmp = wx.Bitmap(img.Scale(int(img.GetWidth()*sc), int(img.GetHeight()*sc)))
        sb = wx.StaticBitmap(p, bitmap=bmp)
        s.Add(sb, 1, wx.EXPAND|wx.ALL|wx.ALIGN_CENTER, 10)
        sb.Bind(wx.EVT_LEFT_DOWN, lambda e: dlg.EndModal(0))
        dlg.Bind(wx.EVT_KEY_DOWN, lambda e: dlg.EndModal(0) if e.GetKeyCode()==wx.WXK_ESCAPE else e.Skip())
        p.SetSizer(s); dlg.ShowModal(); dlg.Destroy()

class PinTableGrid(gridlib.Grid):
    COLS = ["#", "Pin Name", "Pin Number", "Type", "Shape", "Side"]
    def __init__(self, parent):
        super().__init__(parent, style=wx.WANTS_CHARS)
        self.CreateGrid(0, len(self.COLS))
        for i, l in enumerate(self.COLS): self.SetColLabelValue(i, l)
        self.SetColSize(0,30); self.SetColSize(1,140); self.SetColSize(2,90)
        self.SetColSize(3,110); self.SetColSize(4,110); self.SetColSize(5,55)
        self.SetRowLabelSize(30)
        self.SetColAttr(3, self._attr(gridlib.GridCellChoiceEditor(ETYPE_CHOICES)))
        self.SetColAttr(4, self._attr(gridlib.GridCellChoiceEditor(SHAPE_CHOICES)))
        self.SetColAttr(5, self._attr(gridlib.GridCellChoiceEditor(SIDE_CHOICES)))
    def _attr(self, e): a = gridlib.GridCellAttr(); a.SetEditor(e); return a
    def get_pins(self):
        pins = []
        for r in range(self.GetNumberRows()):
            nm = self.GetCellValue(r,1).strip(); nb = self.GetCellValue(r,2).strip()
            if not nm and not nb: continue
            pins.append(PinData(number=nb, name=nm,
                etype=self.GetCellValue(r,3).strip() or "passive",
                shape=self.GetCellValue(r,4).strip() or "line",
                side=self.GetCellValue(r,5).strip() or "left"))
        return pins
    def set_pins(self, plist):
        if self.GetNumberRows()>0: self.DeleteRows(0, self.GetNumberRows())
        if not plist: return
        self.AppendRows(len(plist))
        for i, p in enumerate(plist):
            self.SetCellValue(i,0,str(i+1)); self.SetCellValue(i,1,p.name)
            self.SetCellValue(i,2,p.number)
            self.SetCellValue(i,3,p.etype if p.etype in ETYPE_CHOICES else "passive")
            self.SetCellValue(i,4,p.shape if p.shape in SHAPE_CHOICES else "line")
            self.SetCellValue(i,5,p.side if p.side in SIDE_CHOICES else "left")
            self.SetReadOnly(i,0,True)
        self.AutoSize()

class PadTableGrid(gridlib.Grid):
    COLS = ["#","Pad No.","Type","Shape","X","Y","W","H","Drill","Ratio"]
    def __init__(self, parent):
        super().__init__(parent, style=wx.WANTS_CHARS)
        self.CreateGrid(0, len(self.COLS))
        for i, l in enumerate(self.COLS): self.SetColLabelValue(i, l)
        widths = [30, 70, 65, 85, 60, 60, 60, 60, 60, 60]
        for i, w in enumerate(widths): self.SetColSize(i, w)
        self.SetRowLabelSize(30)
        self.SetColAttr(2, self._attr(gridlib.GridCellChoiceEditor(PAD_TYPE_CHOICES)))
        self.SetColAttr(3, self._attr(gridlib.GridCellChoiceEditor(PAD_SHAPE_CHOICES)))
        for c in range(4, 9):
            self.SetColAttr(c, self._attr(gridlib.GridCellFloatEditor(3, 6)))
    def _attr(self, e): a = gridlib.GridCellAttr(); a.SetEditor(e); return a
    def _f(self, row, col, default=0.0):
        try: return float(self.GetCellValue(row, col))
        except ValueError: return default
    def get_pads(self):
        pads = []
        for r in range(self.GetNumberRows()):
            num = self.GetCellValue(r,1).strip()
            if not num: continue
            pads.append(PadData(
                number=num,
                ptype=self.GetCellValue(r,2).strip() or "smd",
                shape=self.GetCellValue(r,3).strip() or "roundrect",
                x=self._f(r,4), y=self._f(r,5),
                width=self._f(r,6,1.0), height=self._f(r,7,1.0),
                drill=self._f(r,8), ratio=self._f(r,9,0.25)))
        return pads
    def set_pads(self, plist):
        if self.GetNumberRows()>0: self.DeleteRows(0, self.GetNumberRows())
        if not plist: return
        self.AppendRows(len(plist))
        for i, p in enumerate(plist):
            self.SetCellValue(i,0,str(i+1)); self.SetCellValue(i,1,p.number)
            self.SetCellValue(i,2,p.ptype if p.ptype in PAD_TYPE_CHOICES else "smd")
            self.SetCellValue(i,3,p.shape if p.shape in PAD_SHAPE_CHOICES else "roundrect")
            self.SetCellValue(i,4,f"{p.x:.3f}"); self.SetCellValue(i,5,f"{p.y:.3f}")
            self.SetCellValue(i,6,f"{p.width:.3f}"); self.SetCellValue(i,7,f"{p.height:.3f}")
            self.SetCellValue(i,8,f"{p.drill:.3f}"); self.SetCellValue(i,9,f"{p.ratio:.2f}")
            self.SetReadOnly(i,0,True)
        self.AutoSize()

def _base64_encode(key):
    """Simple obfuscation for API key storage."""
    if not key:
        return ""
    return base64.b64encode(key.encode()).decode()

def _base64_decode(encoded):
    """Decode obfuscated API key."""
    if not encoded:
        return ""
    try:
        return base64.b64decode(encoded.encode()).decode()
    except Exception:
        return ""

class SchAiAssistantDialog(wx.Dialog):
    def __init__(self, parent, plugin_dir):
        super().__init__(parent, title=T("title"), size=(1100,750),
                         style=wx.DEFAULT_DIALOG_STYLE|wx.RESIZE_BORDER|wx.MAXIMIZE_BOX|wx.MINIMIZE_BOX)
        self.plugin_dir = plugin_dir
        # Load plugin icon
        _icon_path = os.path.join(self.plugin_dir, "icon.png")
        if os.path.exists(_icon_path):
            self.SetIcon(wx.Icon(_icon_path, wx.BITMAP_TYPE_PNG))
        self._syncing_key_display = False  # guard against programmatic SetValue re-entry
        self._last_model = self._get_default_model()
        self.api_key = self._load_api_key()
        self._last_image_bytes = None
        self._image_seq = 0  # increments whenever a new image is loaded
        # MCP server subprocess management
        self._mcp_proc = None
        self._mcp_url = ""
        self._mcp_detecting = False
        self._mcp_running = False          # explicit state, independent of proc.poll()
        self._mcp_gauge_timer = None
        self._mcp_spin = 0
        self._mcp_gen = 0                  # request generation, guards stale workers
        self._load_default_model()
        # Initialize current API key early
        default_model = self._get_default_model()
        self._current_api_key = self._load_model_api_key(default_model)
        # Chat log uses wx.TextCtrl for native scrolling
        self._init_ui()
        # Create settings dialog early to properly initialize it
        self._create_settings_dlg()
        # Initialize settings dialog with correct model and key
        if hasattr(self, 'settings_dlg') and hasattr(self, 'model_choice') and hasattr(self, 'api_key_ctrl'):
            self.model_choice.SetValue(self._get_default_model())
            stored_key = self._load_model_api_key(self._get_default_model())
            self._current_api_key = stored_key
            # Sync the key actually used by API requests with the current model
            self.api_key = stored_key
            self._set_key_display(stored_key)
        self.CentreOnParent()
        _log("Dialog initialized")

    def _init_ui(self):
        panel = wx.Panel(self)
        main_sizer = wx.BoxSizer(wx.VERTICAL)
        # Top bar — WrapSizer instead of a single BoxSizer row. The 9 controls
        # need ~950px on one line; in KiCad's narrower side panel they used to
        # be squashed and overlap. Wrapping onto extra rows keeps every button
        # fully visible at any width.
        top_bar = wx.WrapSizer(wx.HORIZONTAL, wx.WRAPSIZER_DEFAULT_FLAGS)
        self.settings_toggle = wx.Button(panel, label=T("settings_btn"), size=(70,28))
        self.settings_toggle.Bind(wx.EVT_BUTTON, self._on_settings)
        top_bar.Add(self.settings_toggle, 0, wx.RIGHT|wx.BOTTOM, 6)
        self.copy_btn = wx.Button(panel, label=T("copy_editor"), size=(150,28))
        self.copy_btn.SetBackgroundColour(wx.Colour(39, 174, 96))  # green
        self.copy_btn.Bind(wx.EVT_BUTTON, self._on_copy_editor)
        top_bar.Add(self.copy_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        self.fp_copy_btn = wx.Button(panel, label=T("copy_fp_editor"), size=(160,28))
        self.fp_copy_btn.SetBackgroundColour(wx.Colour(39, 174, 96))  # green
        self.fp_copy_btn.Bind(wx.EVT_BUTTON, self._on_copy_fp_editor)
        top_bar.Add(self.fp_copy_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        # KiCad 11+: place the generated symbol / footprint straight into the
        # open schematic / PCB editor over the IPC API (no clipboard / paste).
        self.place_sch_btn = wx.Button(panel, label=T("place_sch"), size=(150,28))
        self.place_sch_btn.SetBackgroundColour(wx.Colour(230, 126, 34))  # orange
        self.place_sch_btn.SetForegroundColour(wx.Colour(255, 255, 255))
        self.place_sch_btn.Bind(wx.EVT_BUTTON, self._on_place_sch)
        top_bar.Add(self.place_sch_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        self.place_pcb_btn = wx.Button(panel, label=T("place_pcb"), size=(130,28))
        self.place_pcb_btn.SetBackgroundColour(wx.Colour(230, 126, 34))  # orange
        self.place_pcb_btn.SetForegroundColour(wx.Colour(255, 255, 255))
        self.place_pcb_btn.Bind(wx.EVT_BUTTON, self._on_place_pcb)
        top_bar.Add(self.place_pcb_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        self.save_btn = wx.Button(panel, label=T("save_sym"), size=(120,28))
        self.save_btn.Bind(wx.EVT_BUTTON, self._on_save_sym)
        top_bar.Add(self.save_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        self.fp_save_btn = wx.Button(panel, label=T("save_fp"), size=(130,28))
        self.fp_save_btn.Bind(wx.EVT_BUTTON, self._on_save_fp)
        top_bar.Add(self.fp_save_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        self.export_btn = wx.Button(panel, label=T("export_json"), size=(100,28))
        self.export_btn.Bind(wx.EVT_BUTTON, self._on_export_json)
        top_bar.Add(self.export_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        # MCP server control
        self.mcp_btn = wx.Button(panel, label=T("mcp_start"), size=(120,28))
        self.mcp_btn.SetBackgroundColour(wx.Colour(52, 120, 246))  # blue
        self.mcp_btn.SetForegroundColour(wx.Colour(255, 255, 255))
        self.mcp_btn.Bind(wx.EVT_BUTTON, self._on_mcp_toggle)
        top_bar.Add(self.mcp_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        self.mcp_status = wx.StaticText(panel, label=T("mcp_stopped"))
        top_bar.Add(self.mcp_status, 0, wx.RIGHT|wx.BOTTOM|wx.ALIGN_CENTER_VERTICAL, 6)
        # Progress feedback is a spinning animation on the button label itself
        # (see _mcp_gauge_*), so no extra gauge control is needed.
        self.mcp_copy_btn = wx.Button(panel, label=T("mcp_copy_cfg"), size=(110,28))
        self.mcp_copy_btn.Bind(wx.EVT_BUTTON, self._on_mcp_copy_cfg)
        self.mcp_copy_btn.Hide()
        top_bar.Add(self.mcp_copy_btn, 0, wx.RIGHT|wx.BOTTOM, 6)
        main_sizer.Add(top_bar, 0, wx.EXPAND|wx.ALL, 4)

        # Splitter
        self.splitter = wx.SplitterWindow(panel, style=wx.SP_3D)
        self.splitter.SetMinimumPaneSize(150)

        # Left: Chat
        self.chat_panel = wx.Panel(self.splitter)
        chat_sizer = wx.BoxSizer(wx.VERTICAL)
        # Chat log (text-based, colored, scrolling works natively)
        self.msg_window = wx.TextCtrl(self.chat_panel, style=wx.TE_MULTILINE|wx.TE_READONLY|wx.TE_RICH|wx.HSCROLL)
        self.msg_window.SetMinSize((300,100))
        self.msg_window.SetBackgroundColour(wx.Colour(250,250,250))
        self._msg_ranges = []  # list of (start, end, role) for recoloring
        start = self.msg_window.GetLastPosition()
        self.msg_window.AppendText("*** Welcome! Paste a datasheet pin diagram, then click Send. ***\n")
        self._msg_ranges.append((start, self.msg_window.GetLastPosition(), "system"))
        chat_sizer.Add(self.msg_window, 1, wx.EXPAND|wx.ALL, 4)

        # Input bar
        input_row = wx.BoxSizer(wx.HORIZONTAL)
        self.thumb = ThumbnailButton(self.chat_panel, (140,90))
        self.thumb.SetMinSize((140,90)); self.thumb.Hide()
        input_row.Add(self.thumb, 0, wx.RIGHT, 8)
        input_inner = wx.BoxSizer(wx.VERTICAL)
        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        p_btn = wx.Button(self.chat_panel, label=T("paste"), size=(70,24))
        p_btn.Bind(wx.EVT_BUTTON, self._on_paste)
        btn_row.Add(p_btn, 0, wx.RIGHT, 4)
        f_btn = wx.Button(self.chat_panel, label=T("file"), size=(60,24))
        f_btn.Bind(wx.EVT_BUTTON, self._on_load_file)
        btn_row.Add(f_btn, 0, wx.RIGHT, 4)
        r_btn = wx.Button(self.chat_panel, label=T("symbol_recog"), size=(80,24))
        r_btn.SetToolTip("Analyze image and extract pins to table")
        r_btn.SetBackgroundColour(wx.Colour(255, 215, 0))  # gold
        r_btn.Bind(wx.EVT_BUTTON, self._on_analyze)
        btn_row.Add(r_btn, 0, wx.RIGHT, 4)
        fp_btn = wx.Button(self.chat_panel, label=T("fp_recog"), size=(90,24))
        fp_btn.SetToolTip("Analyze dimension drawing and extract pads to table")
        fp_btn.SetBackgroundColour(wx.Colour(255, 165, 0))  # orange
        fp_btn.Bind(wx.EVT_BUTTON, self._on_analyze_fp)
        btn_row.Add(fp_btn, 0, wx.RIGHT, 4)
        fp_force_btn = wx.Button(self.chat_panel, label=T("fp_force_recog"), size=(100,24))
        fp_force_btn.SetToolTip(T("fp_force_hint"))
        fp_force_btn.Bind(wx.EVT_BUTTON, lambda e: self._on_analyze_fp(e, force=True))
        btn_row.Add(fp_force_btn, 0)
        input_inner.Add(btn_row, 0, wx.BOTTOM, 2)
        prompt_row = wx.BoxSizer(wx.HORIZONTAL)
        self.prompt_text = wx.TextCtrl(self.chat_panel, value="", style=wx.TE_MULTILINE|wx.TE_PROCESS_ENTER, size=(-1, 60))
        self.prompt_text.Bind(wx.EVT_TEXT_ENTER, self._on_chat)
        prompt_row.Add(self.prompt_text, 1, wx.EXPAND)
        self.send_btn = wx.Button(self.chat_panel, label=T("send"), size=(60,60))
        self.send_btn.Bind(wx.EVT_BUTTON, self._on_chat)
        prompt_row.Add(self.send_btn, 0, wx.EXPAND|wx.LEFT, 4)
        input_inner.Add(prompt_row, 1, wx.EXPAND)
        input_row.Add(input_inner, 1, wx.EXPAND)
        chat_sizer.Add(input_row, 0, wx.EXPAND|wx.ALL, 4)
        self.chat_panel.SetSizer(chat_sizer)

        # Right: tabbed tables (symbol pins / footprint pads)
        right_panel = wx.Panel(self.splitter)
        right_panel.SetMinSize(wx.Size(300,0))
        rs = wx.BoxSizer(wx.VERTICAL)
        self.table_nb = wx.Notebook(right_panel)

        pin_page = wx.Panel(self.table_nb)
        ps = wx.BoxSizer(wx.VERTICAL)
        ps.Add(wx.StaticText(pin_page, label=T("extracted_pins") + ":"), 0, wx.BOTTOM, 4)
        self.pin_grid = PinTableGrid(pin_page)
        ps.Add(self.pin_grid, 1, wx.EXPAND)
        pin_page.SetSizer(ps)

        pad_page = wx.Panel(self.table_nb)
        gs = wx.BoxSizer(wx.VERTICAL)
        gs.Add(wx.StaticText(pad_page, label=T("extracted_pads") + ":"), 0, wx.BOTTOM, 4)
        self.pad_grid = PadTableGrid(pad_page)
        gs.Add(self.pad_grid, 1, wx.EXPAND)
        pad_page.SetSizer(gs)

        self.table_nb.AddPage(pin_page, T("tab_sym"))
        self.table_nb.AddPage(pad_page, T("tab_fp"))
        rs.Add(self.table_nb, 1, wx.EXPAND)
        right_panel.SetSizer(rs)

        self.splitter.SplitVertically(self.chat_panel, right_panel, -420)
        main_sizer.Add(self.splitter, 1, wx.EXPAND|wx.ALL, 4)
        panel.SetSizer(main_sizer)

        accel = wx.AcceleratorTable([(wx.ACCEL_CTRL, ord("V"), wx.ID_PASTE)])
        self.SetAcceleratorTable(accel)
        self.Bind(wx.EVT_MENU, lambda e: self._on_paste(None), id=wx.ID_PASTE)
        self.Bind(wx.EVT_CLOSE, self._on_close)

        # Drag-and-drop support
        class DropTarget(wx.FileDropTarget):
            def __init__(self, cb):
                super().__init__(); self.cb = cb
            def OnDropFiles(self, x, y, files):
                if files: self.cb(files[0]); return True
        panel.SetDropTarget(DropTarget(self._load_file))

    def _create_settings_dlg(self):
        """Create the settings dialog with a category nav and one page at a time."""
        self.settings_dlg = wx.Dialog(self, title=T("settings_title"),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        # Small dialog: left category navigation, right single settings page.
        self.settings_dlg.SetSize((760, 520))
        self.settings_dlg.SetMinSize((660, 460))

        root = wx.BoxSizer(wx.HORIZONTAL)
        categories = [
            T("api_settings"),
            T("mcp_settings"),
            T("symbol_settings"),
            T("footprint_settings"),
        ]
        nav = wx.ListBox(self.settings_dlg, choices=categories, style=wx.LB_SINGLE)
        nav.SetMinSize((150, -1))
        nav.SetSelection(0)
        nav.Bind(wx.EVT_LISTBOX, self._on_settings_nav)
        self._settings_nav = nav
        root.Add(nav, 0, wx.EXPAND | wx.ALL, 8)

        content = wx.Panel(self.settings_dlg)
        content_sz = wx.BoxSizer(wx.VERTICAL)
        content.SetSizer(content_sz)
        self._settings_content = content
        root.Add(content, 1, wx.EXPAND | wx.ALL, 8)
        pages = []

        # ── Page 1: API Settings ──
        api_page = wx.Panel(content)
        pages.append(api_page)
        ab = wx.StaticBox(api_page, label=T("api_settings"))
        a_sz = wx.StaticBoxSizer(ab, wx.VERTICAL)

        # Model: editable dropdown with presets (select a preset or type a custom name)
        a_sz.Add(wx.StaticText(ab, label=T("model")+":"), 0, wx.TOP|wx.LEFT, 6)
        self.model_choice = wx.ComboBox(ab, value=self._get_default_model(),
                                        choices=list(MODEL_PRESETS.keys()))
        self.model_choice.SetToolTip(T("model_hint"))
        self.model_choice.Bind(wx.EVT_COMBOBOX, self._on_model_change)
        a_sz.Add(self.model_choice, 0, wx.EXPAND|wx.ALL, 6)

        a_sz.Add(wx.StaticText(ab, label=T("endpoint")+":"), 0, wx.TOP|wx.LEFT, 6)
        endpoint_choices = list(dict.fromkeys([p["endpoint"] for p in MODEL_PRESETS.values()]))
        self.endpoint_ctrl = wx.ComboBox(ab, value=MODEL_PRESETS["agnes-2.5-flash"]["endpoint"],
                                         choices=endpoint_choices)
        self.endpoint_ctrl.SetToolTip(T("endpoint_hint"))
        a_sz.Add(self.endpoint_ctrl, 0, wx.EXPAND|wx.ALL, 6)

        # API Key (editable dropdown with presets, masked display)
        a_sz.Add(wx.StaticText(ab, label=T("api_key")+":"), 0, wx.TOP|wx.LEFT, 6)
        # Create masked presets for display
        api_key_presets_raw = [MODEL_PRESETS[m]["api_key"] for m in MODEL_PRESETS if MODEL_PRESETS[m]["api_key"]]
        def _mask_key(k):
            return k[:6] + "•" * (len(k) - 10) + k[-4:] if len(k) > 10 else "•" * len(k)
        api_key_presets = [_mask_key(k) for k in api_key_presets_raw]
        self.api_key_ctrl = wx.ComboBox(ab, value=self.api_key if self.api_key else (api_key_presets[0] if api_key_presets else ""),
                                        choices=api_key_presets if api_key_presets else ["(输入自定义 API Key)"])
        self.api_key_ctrl.SetToolTip(T("api_key_hint"))
        self._mask_api_key()  # Mask the display
        self.api_key_ctrl.Bind(wx.EVT_TEXT, self._on_api_key_change)
        a_sz.Add(self.api_key_ctrl, 0, wx.EXPAND|wx.ALL, 6)
        # Free key and Save button on same row
        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        free_btn = wx.Button(ab, label=T("free_key"), size=(100, -1))
        free_btn.Bind(wx.EVT_BUTTON, lambda e: __import__('webbrowser').open("https://agnes-ai.cn/settings/apiKeys"))
        btn_row.Add(free_btn, 0, wx.RIGHT, 6)
        save_api_btn = wx.Button(ab, label=T("save_key"))
        save_api_btn.Bind(wx.EVT_BUTTON, self._on_save_api)
        btn_row.AddStretchSpacer(1)
        btn_row.Add(save_api_btn, 0)
        a_sz.Add(btn_row, 0, wx.EXPAND|wx.RIGHT|wx.LEFT, 6)


        api_sz = wx.BoxSizer(wx.VERTICAL)
        api_sz.Add(a_sz, 0, wx.EXPAND | wx.ALL, 6)
        api_page.SetSizer(api_sz)

        # ── Page 2: Symbol Settings ──
        sym_page = wx.Panel(content)
        pages.append(sym_page)
        sb = wx.StaticBox(sym_page, label=T("symbol_settings"))
        s_sz = wx.StaticBoxSizer(sb, wx.VERTICAL)

        s_sz.Add(wx.StaticText(sb, label=T("symbol_name")+":"), 0, wx.TOP|wx.LEFT, 6)
        self.sym_name_ctrl = wx.TextCtrl(sb, value="NEW_CHIP")
        s_sz.Add(self.sym_name_ctrl, 0, wx.EXPAND|wx.ALL, 4)

        s_sz.Add(wx.StaticText(sb, label=T("ref_prefix")+":"), 0, wx.TOP|wx.LEFT, 6)
        self.ref_prefix_ctrl = wx.TextCtrl(sb, value="U")
        s_sz.Add(self.ref_prefix_ctrl, 0, wx.EXPAND|wx.ALL, 4)

        s_sz.Add(wx.StaticText(sb, label=T("pin_length")), 0, wx.TOP|wx.LEFT, 6)
        self.pin_len_ctrl = wx.SpinCtrlDouble(sb, value="2.54", min=1.0, max=20.0, inc=0.5)
        self.pin_len_ctrl.SetDigits(2)
        s_sz.Add(self.pin_len_ctrl, 0, wx.EXPAND|wx.ALL, 4)

        s_sz.Add(wx.StaticText(sb, label=T("pin_spacing")), 0, wx.TOP|wx.LEFT, 6)
        self.pin_spacing_ctrl = wx.SpinCtrlDouble(sb, value="2.54", min=1.0, max=20.0, inc=0.5)
        self.pin_spacing_ctrl.SetDigits(2)
        s_sz.Add(self.pin_spacing_ctrl, 0, wx.EXPAND|wx.ALL, 4)

        self.show_numbers_cb = wx.CheckBox(sb, label=T("show_numbers"))
        self.show_numbers_cb.SetValue(True)
        s_sz.Add(self.show_numbers_cb, 0, wx.LEFT|wx.BOTTOM, 8)

        self.show_names_cb = wx.CheckBox(sb, label=T("show_names"))
        self.show_names_cb.SetValue(True)
        s_sz.Add(self.show_names_cb, 0, wx.LEFT|wx.BOTTOM, 8)
        sym_sz = wx.BoxSizer(wx.VERTICAL)
        sym_sz.Add(s_sz, 0, wx.EXPAND | wx.ALL, 6)
        sym_page.SetSizer(sym_sz)

        # ── Page 3: Footprint Settings ──
        fp_page = wx.Panel(content)
        pages.append(fp_page)
        fb = wx.StaticBox(fp_page, label=T("footprint_settings"))
        f_sz = wx.StaticBoxSizer(fb, wx.VERTICAL)

        f_sz.Add(wx.StaticText(fb, label=T("fp_name")+":"), 0, wx.TOP|wx.LEFT, 6)
        self.fp_name_ctrl = wx.TextCtrl(fb, value="NEW_FOOTPRINT")
        f_sz.Add(self.fp_name_ctrl, 0, wx.EXPAND|wx.ALL, 4)

        def _fp_spin(label_key, attr, value, lo, hi, inc, digits=3):
            f_sz.Add(wx.StaticText(fb, label=T(label_key)), 0, wx.TOP|wx.LEFT, 6)
            ctl = wx.SpinCtrlDouble(fb, value=str(value), min=lo, max=hi, inc=inc)
            ctl.SetDigits(digits)
            f_sz.Add(ctl, 0, wx.EXPAND|wx.ALL, 4)
            setattr(self, attr, ctl)

        _fp_spin("body_width", "fp_body_w_ctrl", 2.0, 0.1, 200.0, 0.1)
        _fp_spin("body_height", "fp_body_h_ctrl", 1.0, 0.1, 200.0, 0.1)
        _fp_spin("courtyard_margin", "fp_cy_ctrl", 0.25, 0.0, 5.0, 0.05, 2)
        _fp_spin("silk_width", "fp_silk_ctrl", 0.12, 0.01, 1.0, 0.01, 2)
        fp_sz = wx.BoxSizer(wx.VERTICAL)
        fp_sz.Add(f_sz, 0, wx.EXPAND | wx.ALL, 6)
        fp_page.SetSizer(fp_sz)

        # ── Page 4: MCP Settings ──
        mcp_page = wx.Panel(content)
        pages.append(mcp_page)
        mb = wx.StaticBox(mcp_page, label=T("mcp_settings"))
        m_sz = wx.StaticBoxSizer(mb, wx.VERTICAL)
        mcfg = self._mcp_settings()
        m_sz.Add(wx.StaticText(mb, label=T("mcp_python_label")+":"), 0, wx.TOP|wx.LEFT, 6)
        self.mcp_python_ctrl = wx.TextCtrl(mb, value=mcfg.get("mcp_python", ""))
        self.mcp_python_ctrl.SetToolTip(T("mcp_python_hint"))
        m_sz.Add(self.mcp_python_ctrl, 0, wx.EXPAND|wx.ALL, 4)
        mrow = wx.BoxSizer(wx.HORIZONTAL)
        mrow.Add(wx.StaticText(mb, label=T("mcp_port_label")+":"), 0, wx.ALIGN_CENTER_VERTICAL|wx.RIGHT, 6)
        self.mcp_port_ctrl = wx.SpinCtrl(mb, value=str(mcfg.get("mcp_port", 18765)), min=1024, max=65535)
        mrow.Add(self.mcp_port_ctrl, 1, wx.EXPAND)
        m_sz.Add(mrow, 0, wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM, 4)
        m_sz.Add(wx.StaticText(mb, label=T("mcp_mode_label")+":"), 0, wx.TOP|wx.LEFT, 6)
        self.mcp_mode_choice = wx.Choice(mb, choices=[T("mcp_mode_gui"), T("mcp_mode_headless")])
        self.mcp_mode_choice.SetSelection(0 if mcfg.get("mcp_mode", "gui") == "gui" else 1)
        m_sz.Add(self.mcp_mode_choice, 0, wx.EXPAND|wx.ALL, 4)
        mcp_sz = wx.BoxSizer(wx.VERTICAL)
        mcp_sz.Add(m_sz, 0, wx.EXPAND | wx.ALL, 6)
        mcp_page.SetSizer(mcp_sz)

        # ListBox order is API / MCP / Symbol / Footprint, but pages were
        # appended in build order API / Symbol / Footprint / MCP. Map them
        # explicitly so each nav item shows its own settings.
        pages_by_category = [pages[0], pages[3], pages[1], pages[2]]
        for i, page in enumerate(pages_by_category):
            content_sz.Add(page, 1, wx.EXPAND)
            page.Show(i == 0)
        self._settings_pages = pages_by_category

        # ── Dialog Buttons ──
        dlg_sz = wx.BoxSizer(wx.VERTICAL)
        dlg_sz.Add(root, 1, wx.EXPAND)
        bb = wx.StdDialogButtonSizer()
        ok_btn = wx.Button(self.settings_dlg, wx.ID_OK, T("ok"))
        cancel_btn = wx.Button(self.settings_dlg, wx.ID_CANCEL, T("cancel"))
        bb.AddButton(ok_btn)
        bb.AddButton(cancel_btn)
        bb.Realize()
        ok_btn.Bind(wx.EVT_BUTTON, lambda e: (self._save_mcp_settings(), self.settings_dlg.EndModal(0)))
        cancel_btn.Bind(wx.EVT_BUTTON, lambda e: self.settings_dlg.EndModal(0))
        dlg_sz.Add(bb, 0, wx.EXPAND | wx.ALL, 8)

        self.settings_dlg.SetSizer(dlg_sz)
        self.settings_dlg.Layout()

    def _on_settings_nav(self, event):
        """Show only the settings page selected in the left navigation."""
        sel = event.GetSelection()
        for i, page in enumerate(getattr(self, "_settings_pages", [])):
            page.Show(i == sel)
        content = getattr(self, "_settings_content", None)
        if content is not None:
            content.Layout()
        self.settings_dlg.Layout()
        event.Skip()

    def _on_model_change(self, event):
        """Auto-update endpoint and api_key when a preset is selected."""
        name = self.model_choice.GetValue().strip()
        _log(f"[MODEL_CHANGE] Switching to model: {name}")
        _log(f"[MODEL_CHANGE] Current _current_api_key: {getattr(self, '_current_api_key', 'NOT_SET')}")
        if name in MODEL_PRESETS:
            # Auto-save the PREVIOUS model's key before switching
            old_model = getattr(self, '_last_model', None)
            if old_model and old_model != name and getattr(self, '_current_api_key', ''):
                self._save_model_key(old_model, self._current_api_key)
                _log(f"[MODEL_CHANGE] Saved previous model's key ({old_model})")

            preset = MODEL_PRESETS[name]
            self.endpoint_ctrl.SetValue(preset["endpoint"])
            # Load key for this model from stored settings
            stored_key = self._load_model_api_key(name)
            # If no stored key exists for this model, use empty string
            if not stored_key:
                stored_key = ""
                _log(f"[MODEL_CHANGE] No stored key for {name}, using empty")
            else:
                _log(f"[MODEL_CHANGE] Loaded stored key for {name}: {stored_key[:10]}...")

            # Sync both the key used by API requests and the current model's key
            self._current_api_key = stored_key
            self.api_key = stored_key
            self._last_model = name
            self._set_key_display(stored_key)
            _log(f"[MODEL_CHANGE] Updated api_key_ctrl display")
            # Mark as not user-entered since we just loaded it
            self._user_entered_key = False
            # Save this model as default for next time
            self._save_default_model()
            _log(f"[MODEL_CHANGE] Saved default model")

    def _save_model_key(self, model_name, key):
        """Save the given API key for a specific model to settings."""
        try:
            settings_path = os.path.join(self.plugin_dir, "settings.json")
            settings = {}
            if os.path.exists(settings_path):
                with open(settings_path, "r", encoding="utf-8") as f:
                    settings = json.load(f)

            # Save this model's key
            settings[model_name] = {
                "api_key": _base64_encode(key)
            }

            # Preserve preset keys for other models (only if not already stored)
            for preset_model, preset in MODEL_PRESETS.items():
                if preset_model != model_name and preset.get("api_key") and preset_model not in settings:
                    settings[preset_model] = {
                        "api_key": _base64_encode(preset["api_key"])
                    }

            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def _on_api_key_change(self, event):
        """Handle API key input: mask as user types and mark as user-entered."""
        if getattr(self, '_syncing_key_display', False):
            return
        key = self.api_key_ctrl.GetValue()
        # If the user picked a preset mask from the dropdown, restore the real preset key
        real_key = None
        for p in MODEL_PRESETS.values():
            if p["api_key"] and self._mask_key_display(p["api_key"]) == key:
                real_key = p["api_key"]
                break
        if real_key is not None:
            self._current_api_key = real_key
            self.api_key = real_key
            self._user_entered_key = False
        else:
            # Check if this is different from all preset masks (meaning user typed something new)
            is_custom = not any(
                self._mask_key_display(p["api_key"]) == key
                for p in MODEL_PRESETS.values()
            )
            if is_custom:
                self._user_entered_key = True
            self._current_api_key = key  # Store raw key
            self.api_key = key
        # Refresh masked display (guarded so this doesn't re-enter)
        self._set_key_display(self._current_api_key)

    def _load_model_api_key(self, model_name):
        """Load stored API key for a specific model."""
        try:
            settings_path = os.path.join(self.plugin_dir, "settings.json")
            if os.path.exists(settings_path):
                with open(settings_path, "r", encoding="utf-8") as f:
                    settings = json.load(f)
                encoded = settings.get(model_name, {}).get("api_key", "")
                return _base64_decode(encoded)
        except Exception:
            pass
        # Return preset key if no stored key
        return MODEL_PRESETS.get(model_name, {}).get("api_key", "")

    def _mask_key_display(self, key):
        """Return masked version of API key for display."""
        if len(key) > 10:
            return key[:6] + "•" * (len(key) - 10) + key[-4:]
        return "•" * len(key)

    def _set_key_display(self, key):
        """Set the masked API key display without triggering change handlers."""
        self._syncing_key_display = True
        try:
            self.api_key_ctrl.SetValue(self._mask_key_display(key))
        finally:
            self._syncing_key_display = False

    def _mask_api_key(self):
        """Mask API key display: show first 6 and last 4 chars."""
        if hasattr(self, '_current_api_key'):
            self._set_key_display(self._current_api_key)
        else:
            key = self.api_key_ctrl.GetValue()
            self._set_key_display(key)

    def _on_save_api(self, event):
        """Save API settings to settings.json (per-model with base64 encoding)."""
        # Get the raw (unmasked) API key
        self.api_key = getattr(self, '_current_api_key', '').strip()
        # Reset user-entered flag after save
        if hasattr(self, '_user_entered_key'):
            delattr(self, '_user_entered_key')
        try:
            settings_path = os.path.join(self.plugin_dir, "settings.json")
            settings = {}
            if os.path.exists(settings_path):
                with open(settings_path, "r", encoding="utf-8") as f:
                    settings = json.load(f)
            # Get current model name
            current_model = self.model_choice.GetValue().strip()
            # Save current model's key with base64 encoding
            settings[current_model] = {
                "api_key": _base64_encode(self.api_key)
            }
            # Preserve preset keys for other models that have defaults
            for model_name, preset in MODEL_PRESETS.items():
                if model_name != current_model and preset.get("api_key"):
                    if model_name not in settings:
                        settings[model_name] = {}
                    settings[model_name]["api_key"] = _base64_encode(preset["api_key"])
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
            wx.MessageBox(T("api_saved"), "Settings", wx.ICON_INFORMATION)
        except Exception as e:
            wx.MessageBox(str(e), "Error", wx.ICON_ERROR)

    def _on_settings(self, event):
        """Open settings dialog."""
        self.settings_dlg.ShowModal()

    def _mark_image_loaded(self, png_bytes):
        """Track the currently displayed image so stale analyses are ignored."""
        self._image_seq += 1
        fp_hash = hashlib.sha256(png_bytes).hexdigest()[:12]
        _log(f"[IMAGE] seq={self._image_seq} sha256={fp_hash} bytes={len(png_bytes)}")
        if self._image_seq > 1:
            self._add_msg("system", T("image_updated", h=fp_hash))

    def _on_paste(self, event):
        _log("[PASTE] start")
        success = False
        if wx.TheClipboard.Open():
            bmp_obj = wx.BitmapDataObject()
            if wx.TheClipboard.GetData(bmp_obj):
                bmp = bmp_obj.GetBitmap()
                if bmp.IsOk():
                    img = bmp.ConvertToImage()
                    stream = io.BytesIO()
                    if img.SaveFile(stream, wx.BITMAP_TYPE_PNG):
                        self._last_image_bytes = stream.getvalue(); success = True
                        _log(f"[PASTE] BitmapDataObject OK, {len(self._last_image_bytes)} bytes")
            if not success:
                try:
                    img_obj = wx.ImageDataObject()
                    if wx.TheClipboard.GetData(img_obj):
                        img = img_obj.GetImage()
                        if img.IsOk():
                            stream = io.BytesIO()
                            if img.SaveFile(stream, wx.BITMAP_TYPE_PNG):
                                self._last_image_bytes = stream.getvalue(); success = True
                                _log(f"[PASTE] ImageDataObject OK, {len(self._last_image_bytes)} bytes")
                except Exception as ex:
                    _log(f"[PASTE] ImageDataObject failed: {ex}")
            wx.TheClipboard.Close()
        if success:
            self.thumb.set_image(self._last_image_bytes)
            self.thumb.Show(); self.chat_panel.Layout()
            self._add_msg("system", T("image_pasted"))
            self._mark_image_loaded(self._last_image_bytes)
            _log("[PASTE] success, thumbnail shown")
        else:
            _log("[PASTE] failed - no image on clipboard")
            wx.MessageBox(T("no_clipboard"), "Paste", wx.ICON_INFORMATION)

    def _load_file(self, path):
        """Load image from path into thumbnail (used by File button and drag-drop)."""
        _log(f"[FILE] loading: {path}")
        try:
            img = wx.Image(path)
            if img.IsOk():
                stream = io.BytesIO()
                img.SaveFile(stream, wx.BITMAP_TYPE_PNG)
                png_bytes = stream.getvalue()
                _log(f"[FILE] {len(png_bytes)} bytes PNG")
                self._last_image_bytes = png_bytes
                self.thumb.set_image(png_bytes)
                self.thumb.Show(); self.chat_panel.Layout()
                self._add_msg("system", T("image_loaded", name=os.path.basename(path)))
                self._mark_image_loaded(png_bytes)
                _log("[FILE] success")
            else:
                wx.MessageBox(T("unsupported_format"), "Error", wx.ICON_ERROR)
        except Exception as e:
            _log(f"[FILE] exception: {e}")
            wx.MessageBox(str(e), "Error", wx.ICON_ERROR)

    def _on_load_file(self, event):
        _log("[FILE] open dialog")
        with wx.FileDialog(self, "Select Image",
                           wildcard="Images (*.png;*.jpg;*.jpeg;*.bmp)|*.png;*.jpg;*.jpeg;*.bmp",
                           style=wx.FD_OPEN|wx.FD_FILE_MUST_EXIST) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self._load_file(dlg.GetPath())

    def _on_chat(self, event):
        """Send text-only message to AI chat (runs API in background thread)."""
        prompt = self.prompt_text.GetValue().strip()
        self.prompt_text.Clear()
        if not prompt:
            return
        _log(f"[CHAT] prompt='{prompt[:30]}'")
        self._add_msg("user", prompt)
        self._add_msg("system", "Thinking...")
        import threading
        threading.Thread(target=self._do_chat, args=(prompt,), daemon=True).start()

    def _on_analyze(self, event):
        """Analyze loaded image and extract pins to table (runs API in background thread)."""
        image_bytes = None
        thumb_png = self.thumb.get_png()
        if thumb_png and len(thumb_png) > 10:
            image_bytes = thumb_png
        elif self._last_image_bytes and len(self._last_image_bytes) > 10:
            image_bytes = self._last_image_bytes
        self._last_image_bytes = None
        if not image_bytes:
            wx.MessageBox(T("no_image"), "No Image", wx.ICON_WARNING)
            return
        _log(f"[ANALYZE] image_bytes={len(image_bytes)}")
        self._add_msg("system", T("analyzing"))
        import threading
        threading.Thread(target=self._do_analysis, args=(image_bytes,), daemon=True).start()

    def _do_analysis(self, image_bytes):
        """Background thread: API call, GUI updates via wx.CallAfter."""
        _log(f"[ANALYZE] image_bytes={len(image_bytes)}, api_key={'SET' if self.api_key else 'EMPTY'}")
        if not self.api_key:
            wx.CallAfter(lambda: wx.MessageBox("API key not set.", "No API Key", wx.ICON_WARNING))
            wx.CallAfter(self._remove_last_msg); return
        try:
            from sch_ai_assistant import analyze_pin_diagram
            endpoint = self.endpoint_ctrl.GetValue().strip() or "https://api.agnes-ai.cn/v1/chat/completions"
            model = self.model_choice.GetValue().strip() or "agnes-2.5-flash"
            b64 = base64.b64encode(image_bytes).decode("utf-8")
            pins = analyze_pin_diagram(self.api_key, model, endpoint, b64)
            _log(f"[ANALYZE] got {len(pins) if pins else 0} pins")
            if pins and len(pins) > 0:
                sides = {}; si = ""
                for p in pins: sides[p.side] = sides.get(p.side, 0) + 1
                si = ", ".join(f"{v} {k}" for k, v in sorted(sides.items()))
                wx.CallAfter(lambda: self._on_analysis_result(pins, si))
            else:
                wx.CallAfter(lambda: wx.MessageBox(T("no_pins"), "No Pins", wx.ICON_WARNING))
        except Exception as e:
            import traceback
            _log(f"[ANALYZE] EXCEPTION: {e}\n{traceback.format_exc()}")
            def show_err(): self._remove_last_msg(); wx.MessageBox(f"Analysis failed:\n{e}", "Error", wx.ICON_ERROR)
            wx.CallAfter(show_err)

    def _on_analysis_result(self, pins, si):
        """Called on main thread after successful pin extraction."""
        try: self._remove_last_msg()
        except Exception: pass
        self.pin_grid.set_pins(pins)
        self._add_msg("ai", f"Found {len(pins)} pins: {si}")
        wx.MessageBox(T("success_pins", n=len(pins), s=si), "Done", wx.ICON_INFORMATION)

    # ── Footprint (dimension drawing) workflow ──

    def _on_analyze_fp(self, event, force=False):
        """Analyze the currently displayed drawing and extract pads."""
        # Always use the thumbnail as the source of truth: it is updated by
        # Paste / File / drag-drop. Do not consume-and-clear the fallback
        # buffer here, otherwise a subsequent recognition can run on stale
        # image data after the thumbnail changes.
        image_bytes = self.thumb.get_png()
        if not image_bytes or len(image_bytes) <= 10:
            image_bytes = self._last_image_bytes
        if not image_bytes or len(image_bytes) <= 10:
            wx.MessageBox(T("no_image_fp"), "No Image", wx.ICON_WARNING)
            return
        seq = self._image_seq
        fp_hash = hashlib.sha256(image_bytes).hexdigest()[:12]
        _log(f"[FP_ANALYZE] start seq={seq} sha256={fp_hash} force={force}")
        self._add_msg("system", T("analyzing_fp"))
        import threading
        threading.Thread(target=self._do_fp_analysis,
                         args=(image_bytes, force, seq), daemon=True).start()

    def _do_fp_analysis(self, image_bytes, force, seq):
        """Background thread: analyze dimension drawing."""
        if not self.api_key:
            wx.CallAfter(lambda: (self._remove_last_msg(), self._add_msg("ai", T("no_api_key"))))
            return
        try:
            from sch_ai_assistant import analyze_dimension_diagram
            endpoint = self.endpoint_ctrl.GetValue().strip() or "https://api.agnes-ai.cn/v1/chat/completions"
            model = self.model_choice.GetValue().strip() or "agnes-2.5-flash"
            b64 = base64.b64encode(image_bytes).decode("utf-8")
            fp = analyze_dimension_diagram(self.api_key, model, endpoint, b64, force=force)
            wx.CallAfter(lambda: self._on_fp_analysis_result(fp, seq))
        except Exception as e:
            import traceback
            _log(f"[FP_ANALYZE] EXCEPTION: {e}\n{traceback.format_exc()}")
            def show_err(): self._remove_last_msg(); wx.MessageBox(f"Analysis failed:\n{e}", "Error", wx.ICON_ERROR)
            wx.CallAfter(show_err)

    def _on_fp_analysis_result(self, fp, seq):
        """Called on main thread after footprint geometry is extracted."""
        if seq != self._image_seq:
            _log(f"[FP_ANALYZE] ignore stale result seq={seq}, current={self._image_seq}")
            return
        try: self._remove_last_msg()
        except Exception: pass
        self.pad_grid.set_pads(fp.pads)
        # Push AI-derived geometry into settings so the user can fine-tune it
        self.fp_name_ctrl.SetValue(str(fp.name or "NEW_FOOTPRINT"))
        self.fp_body_w_ctrl.SetValue(min(max(round(float(fp.body_w), 3), 0.1), 200.0))
        self.fp_body_h_ctrl.SetValue(min(max(round(float(fp.body_h), 3), 0.1), 200.0))
        self.table_nb.SetSelection(1)
        n = len(fp.pads)
        counts = getattr(fp, "counts", {}) or {}
        src = T("fp_src_vision") if getattr(fp, "source", "ai") == "vision" else T("fp_src_ai")
        cached = T("fp_cached") if getattr(fp, "cache_hit", False) else ""
        if counts and any(counts.values()):
            cinfo = ", ".join(f"{k}={v}" for k, v in counts.items() if v)
            summary = T("fp_summary", n=n, w=fp.body_w, h=fp.body_h, s=cinfo,
                        src=src, p=getattr(fp, "pitch", 0) or 0, cache=cached)
        else:
            summary = T("success_pads", n=n, w=fp.body_w, h=fp.body_h) + cached
        self._add_msg("ai", summary)
        warnings = list(getattr(fp, "warnings", []) or [])
        if warnings:
            warn_text = "\n".join(warnings)
            self._add_msg("system", T("fp_warn", s=warn_text))
            wx.MessageBox(T("fp_warn", s=warn_text), T("fp_warn_title"), wx.ICON_WARNING)
        elif n:
            wx.MessageBox(summary, "Done", wx.ICON_INFORMATION)
        else:
            wx.MessageBox(T("no_pads"), "No Pads", wx.ICON_WARNING)

    def _get_fp_data(self):
        """Build FootprintData from the current table + settings."""
        name = self.fp_name_ctrl.GetValue().strip() or "NEW_FOOTPRINT"
        name = "".join(c if (c.isalnum() or c in "_-.") else "_" for c in name)
        return FootprintData(
            name=name,
            body_w=self.fp_body_w_ctrl.GetValue(),
            body_h=self.fp_body_h_ctrl.GetValue(),
            pads=self.pad_grid.get_pads(),
            courtyard=self.fp_cy_ctrl.GetValue(),
            silk_width=self.fp_silk_ctrl.GetValue(),
        )

    def _on_copy_fp_editor(self, event):
        fp = self._get_fp_data()
        if not fp.pads:
            wx.MessageBox(T("no_pads_grid"), "Error", wx.ICON_ERROR); return
        try:
            from sch_ai_assistant import generate_footprint_items
            txt = generate_footprint_items(fp)
            if wx.TheClipboard.Open():
                wx.TheClipboard.SetData(wx.TextDataObject(txt)); wx.TheClipboard.Close()
            self._add_msg("system", T("copied_fp", n=len(fp.pads)))
        except Exception as e:
            wx.MessageBox(str(e), "Error", wx.ICON_ERROR)

    def _set_place_enabled(self, enabled):
        for name in ("place_sch_btn", "place_pcb_btn"):
            btn = getattr(self, name, None)
            if btn is not None:
                try:
                    if enabled:
                        btn.Enable()
                    else:
                        btn.Disable()
                    btn.Refresh()
                except Exception:
                    pass

    def _run_place_async(self, work, kind):
        """Run an IPC placement on a worker thread and report on the UI thread."""
        # Lower the dialog so the KiCad editor is in front when the placed
        # item is attached to the mouse cursor (same as the LCSC plugin).
        try:
            self.Lower()
        except Exception:
            pass
        def runner():
            try:
                res = work()
            except Exception as e:
                _log(f"[PLACE] {kind} failed: {e}")
                wx.CallAfter(self._place_done, kind, None, str(e))
                return
            wx.CallAfter(self._place_done, kind, res, None)
        threading.Thread(target=runner, daemon=True).start()

    def _place_done(self, kind, res, error):
        self._set_place_enabled(True)
        if error is not None:
            self._add_msg("system", T("place_failed", e=error))
            wx.MessageBox(T("place_failed", e=error), T("place_failed_title"),
                          wx.ICON_ERROR | wx.OK)
            return
        if kind == "symbol":
            msg = T("placed_sym", ref=res.get("reference", ""), x=res.get("x_mm"),
                    y=res.get("y_mm"), n=res.get("pins"),
                    lib_id=res.get("lib_id", ""))
        else:
            msg = T("placed_fp", name=res.get("name", ""), x=res.get("x_mm"),
                    y=res.get("y_mm"), n=res.get("pads"),
                    lib_id=res.get("lib_id", ""))
        self._add_msg("system", msg)
        if res.get("attached"):
            self._add_msg("system", T("interactive_hint"))

    def _on_place_sch(self, event):
        """KiCad 11+: create the generated symbol directly in the open schematic."""
        pins = self.pin_grid.get_pins()
        if not pins:
            wx.MessageBox(T("no_pins_grid"), "Error", wx.ICON_ERROR); return
        sn = self.sym_name_ctrl.GetValue().strip() or "NEW_CHIP"
        sn = "".join(c if (c.isalnum() or c in "_-.") else "_" for c in sn)
        ref = self.ref_prefix_ctrl.GetValue().strip() or "U"
        try:
            pin_len = float(self.pin_len_ctrl.GetValue())
            spacing = float(self.pin_spacing_ctrl.GetValue())
        except (TypeError, ValueError):
            pin_len, spacing = 2.54, 2.54
        self._set_place_enabled(False)
        self._add_msg("system", T("placing_sym"))

        def work():
            from kicad_mcp import place_custom
            return place_custom.place_symbol_in_current_schematic(
                pins, sn, ref, pin_len, spacing)

        self._run_place_async(work, "symbol")

    def _on_place_pcb(self, event):
        """KiCad 11+: create the generated footprint directly in the open PCB."""
        fp = self._get_fp_data()
        if not fp.pads:
            wx.MessageBox(T("no_pads_grid"), "Error", wx.ICON_ERROR); return
        try:
            bw = float(fp.body_w)
        except (TypeError, ValueError):
            bw = 3.0
        try:
            bh = float(fp.body_h)
        except (TypeError, ValueError):
            bh = 3.0
        try:
            cy = float(fp.courtyard)
        except (TypeError, ValueError):
            cy = 0.25
        pads = list(fp.pads)
        name = fp.name
        self._set_place_enabled(False)
        self._add_msg("system", T("placing_fp"))

        def work():
            from kicad_mcp import place_custom
            return place_custom.place_footprint_in_current_board(
                pads, name, bw, bh, cy, fp_data=fp)

        self._run_place_async(work, "footprint")

    def _on_save_fp(self, event):
        fp = self._get_fp_data()
        if not fp.pads:
            wx.MessageBox(T("no_pads_grid"), "Error", wx.ICON_ERROR); return
        try:
            from sch_ai_assistant import generate_kicad_footprint
            txt = generate_kicad_footprint(fp, name=fp.name)
            with wx.FileDialog(self, "Save", defaultFile=f"{fp.name}.kicad_mod",
                               wildcard="KiCad Footprint (*.kicad_mod)|*.kicad_mod",
                               style=wx.FD_SAVE|wx.FD_OVERWRITE_PROMPT) as dlg:
                if dlg.ShowModal() == wx.ID_OK:
                    with open(dlg.GetPath(), "w", encoding="utf-8") as f: f.write(txt)
                    self._add_msg("system", T("saved", path=dlg.GetPath()))
        except Exception as e:
            wx.MessageBox(str(e), "Error", wx.ICON_ERROR)

    def _do_chat(self, prompt):
        """Background thread: API call, GUI updates via wx.CallAfter."""
        _log(f"[CHAT] prompt='{prompt[:30]}'")
        if not self.api_key:
            wx.CallAfter(lambda: (self._remove_last_msg(), self._add_msg("ai", T("no_api_key"))))
            return
        try:
            import requests
            endpoint = self.endpoint_ctrl.GetValue().strip() or "https://api.agnes-ai.cn/v1/chat/completions"
            model = self.model_choice.GetValue().strip() or "agnes-2.5-flash"
            headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
            payload = {"model": model, "messages": [{"role": "user", "content": prompt}]}
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=60)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            _log(f"[CHAT] reply len={len(content)}")
            wx.CallAfter(self._remove_last_msg)
            wx.CallAfter(lambda: self._add_msg("ai", content))
        except Exception as e:
            import traceback
            _log(f"[CHAT] EXCEPTION: {e}\n{traceback.format_exc()}")
            wx.CallAfter(lambda: (self._remove_last_msg(), self._add_msg("ai", f"Error: {e}")))

    def _add_msg(self, role, text, image_bytes=None):
        """Append text and re-color ALL messages."""
        marker = {"user": ">>", "ai": "<<", "system": "--"}.get(role, "--")
        now = datetime.now().strftime("%H:%M")
        line = f"\n{now} {marker} {text}"
        if image_bytes and len(image_bytes) > 10:
            line += f"\n[image, {len(image_bytes)} bytes]"
        line += "\n"
        start = self.msg_window.GetLastPosition()
        self.msg_window.AppendText(line)
        end = self.msg_window.GetLastPosition()
        self._msg_ranges.append((start, end, role))
        # Re-color ALL messages
        self._recolor_all()
        self.msg_window.ShowPosition(end)

    def _recolor_all(self):
        """Apply colors to all stored message ranges."""
        colours = {"user": wx.Colour(0, 80, 180),
                   "ai": wx.Colour(0, 130, 0),
                   "system": wx.Colour(180, 130, 0)}
        try:
            for s, e, role in self._msg_ranges:
                attr = wx.TextAttr(colours.get(role, wx.BLACK))
                self.msg_window.SetStyle(s, e, attr)
        except Exception:
            pass  # plain text is fine

    def _remove_last_msg(self):
        """Remove last message from chat log and ranges."""
        if self._msg_ranges:
            self._msg_ranges.pop()
            text = self.msg_window.GetValue()
            idx = text.rstrip().rstrip('\n').rfind('\n')
            if idx >= 0:
                self.msg_window.SetValue(text[:idx+1])
            else:
                self.msg_window.SetValue("")
            self._recolor_all()
            self.msg_window.ShowPosition(self.msg_window.GetLastPosition())

    def _on_copy_editor(self, event):
        pins = self.pin_grid.get_pins()
        if not pins: wx.MessageBox(T("no_pins_grid"), "Error", wx.ICON_ERROR); return
        try:
            from sch_ai_assistant import generate_symbol_items
            sn = self.sym_name_ctrl.GetValue().strip() or "NEW_CHIP"
            ref = self.ref_prefix_ctrl.GetValue().strip() or "U"
            txt = generate_symbol_items(sn, ref, pins, self.pin_len_ctrl.GetValue(), self.pin_spacing_ctrl.GetValue())
            if wx.TheClipboard.Open():
                wx.TheClipboard.SetData(wx.TextDataObject(txt)); wx.TheClipboard.Close()
            self._add_msg("system", T("copied", n=len(pins)))
        except Exception as e: wx.MessageBox(str(e), "Error", wx.ICON_ERROR)

    def _on_save_sym(self, event):
        pins = self.pin_grid.get_pins()
        if not pins: wx.MessageBox(T("no_pins_grid"), "Error", wx.ICON_ERROR); return
        try:
            from sch_ai_assistant import generate_kicad_symbol
            sn = self.sym_name_ctrl.GetValue().strip() or "NEW_CHIP"
            ref = self.ref_prefix_ctrl.GetValue().strip() or "U"
            txt = generate_kicad_symbol(sn, ref, pins, self.pin_len_ctrl.GetValue(), self.pin_spacing_ctrl.GetValue(), self.show_numbers_cb.GetValue(), self.show_names_cb.GetValue())
            with wx.FileDialog(self, "Save", defaultFile=f"{sn}.kicad_sym",
                               wildcard="KiCad Symbol (*.kicad_sym)|*.kicad_sym",
                               style=wx.FD_SAVE|wx.FD_OVERWRITE_PROMPT) as dlg:
                if dlg.ShowModal() == wx.ID_OK:
                    with open(dlg.GetPath(), "w", encoding="utf-8") as f: f.write(txt)
                    self._add_msg("system", T("saved", path=dlg.GetPath()))
        except Exception as e: wx.MessageBox(str(e), "Error", wx.ICON_ERROR)

    def _on_export_json(self, event):
        pins = self.pin_grid.get_pins()
        if not pins: wx.MessageBox(T("no_pins_grid"), "Error", wx.ICON_ERROR); return
        data = [{"number":p.number,"name":p.name,"type":p.etype,"shape":p.shape,"side":p.side} for p in pins]
        with wx.FileDialog(self, "Export", defaultFile="pins.json",
                           wildcard="JSON (*.json)|*.json",
                           style=wx.FD_SAVE|wx.FD_OVERWRITE_PROMPT) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                with open(dlg.GetPath(), "w", encoding="utf-8") as f: json.dump(data, f, indent=2)
                self._add_msg("system", T("exported", path=dlg.GetPath()))

    def _save_mcp_settings(self):
        """Persist MCP settings from the settings dialog."""
        try:
            path = os.path.join(self.plugin_dir, "settings.json")
            settings = {}
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    settings = json.load(f)
            settings["mcp_python"] = self.mcp_python_ctrl.GetValue().strip()
            settings["mcp_port"] = self.mcp_port_ctrl.GetValue()
            settings["mcp_mode"] = "gui" if self.mcp_mode_choice.GetSelection() == 0 else "headless"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
        except Exception as e:
            _log(f"mcp settings save failed: {e}")

    def _on_close(self, event):
        try:
            self._mcp_stop()
        except Exception:
            pass
        event.Skip()

    # ------------------------------------------------------------------ MCP server
    def _mcp_settings(self):
        """Read MCP settings (python path, port, mode) from settings.json."""
        out = {"mcp_python": "", "mcp_port": 18765, "mcp_mode": "gui"}
        try:
            path = os.path.join(self.plugin_dir, "settings.json")
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for k in out:
                    if k in data:
                        out[k] = data[k]
        except Exception as e:
            _log(f"mcp settings read failed: {e}")
        return out

    def _mcp_find_python(self):
        """Find a python.exe that can import mcp (GUI runs in KiCad's embedded Python)."""
        cfg = self._mcp_settings().get("mcp_python", "").strip()
        candidates = [cfg] if cfg else []
        here = os.path.dirname(os.path.abspath(sys.executable))
        candidates += [
            sys.executable,
            shutil.which("python") or "",
            shutil.which("python3") or "",
        ]
        # WorkBuddy managed python (where mcp is installed on this machine).
        user_dir = os.path.expanduser("~")
        base = os.path.join(user_dir, ".workbuddy", "binaries", "python", "versions")
        if os.path.isdir(base):
            for ver in sorted(os.listdir(base), reverse=True):
                candidates.append(os.path.join(base, ver, "python.exe"))
        # Python from PATH via py launcher is unreliable; skip it.
        seen = set()
        for cand in candidates:
            if not cand or cand in seen or not os.path.isfile(cand):
                continue
            seen.add(cand)
            try:
                r = subprocess.run(
                    [cand, "-c", "import mcp"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=8,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if r.returncode == 0:
                    _log(f"mcp python found: {cand}")
                    return cand
            except Exception:
                continue
        return ""

    @staticmethod
    def _mcp_as_pythonw(py):
        """Prefer pythonw.exe next to python.exe: no console window at all."""
        if not py:
            return py
        base, name = os.path.split(py)
        if name.lower() in ("python.exe", "python3.exe"):
            candidate = os.path.join(base, "pythonw.exe")
            if os.path.isfile(candidate):
                return candidate
        return py

    @staticmethod
    def _mcp_no_window_flags():
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return flags

    def _mcp_gauge_start(self):
        """Spin the button label (⠋⠙⠹…) so progress needs no extra layout space."""
        if self._mcp_gauge_timer is not None:
            return
        self._mcp_spin = 0
        self._mcp_gauge_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_mcp_gauge_tick, self._mcp_gauge_timer)
        self._mcp_gauge_timer.Start(120)

    def _mcp_gauge_stop(self):
        if self._mcp_gauge_timer is not None:
            self._mcp_gauge_timer.Stop()
            self._mcp_gauge_timer = None

    def _on_mcp_gauge_tick(self, event):
        try:
            frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
            self._mcp_spin = (self._mcp_spin + 1) % len(frames)
            self.mcp_btn.SetLabel(frames[self._mcp_spin] + " " + T("mcp_starting"))
        except Exception:
            pass

    def _on_mcp_toggle(self, event):
        # Use the explicit running flag, NOT proc.poll(): a dead child with a
        # stale "stop" label used to fall through to start again (port conflict).
        if self._mcp_running or (self._mcp_proc is not None and self._mcp_proc.poll() is None):
            self._mcp_stop()
        else:
            self._mcp_start()

    def _mcp_start(self):
        self._mcp_running = True
        self._mcp_gen += 1
        gen = self._mcp_gen
        self.mcp_btn.SetLabel(T("mcp_starting"))
        self.mcp_btn.Disable()
        self.mcp_status.SetLabel(T("mcp_starting"))
        self._mcp_gauge_start()
        threading.Thread(target=self._mcp_start_worker, args=(gen,), daemon=True).start()

    def _mcp_stage(self, text):
        """Update status label from worker thread."""
        wx.CallAfter(self.mcp_status.SetLabel, text)

    def _mcp_start_worker(self, gen):
        """Runs off the GUI thread: version detect -> find python -> launch server."""
        def stale():
            return gen != self._mcp_gen or not self._mcp_running
        try:
            # 1. KiCad version gate (takes ~3.5 s, keep off GUI thread).
            self._mcp_stage(T("mcp_stage_detect"))
            sys.path.insert(0, self.plugin_dir)
            from kicad_mcp import compat
            env = compat.detect()
            info = env.summary()
            if not info.get("mcp_enabled"):
                wx.CallAfter(self._mcp_fail, T("mcp_disabled", reason=info.get("disabled_reason", "")))
                return

            # 2. Python interpreter with mcp installed.
            self._mcp_stage(T("mcp_stage_python"))
            py = self._mcp_find_python()
            if stale():
                return
            if not py:
                wx.CallAfter(self._mcp_fail, T("mcp_no_python"))
                return

            cfg = self._mcp_settings()
            port = int(cfg.get("mcp_port", 18765))
            mode = cfg.get("mcp_mode", "gui")
            if mode not in ("gui", "headless"):
                mode = "gui"

            # 3. Launch streamable-http server as a windowless detached process.
            self._mcp_stage(T("mcp_stage_launch"))
            launcher = self._mcp_as_pythonw(py)
            cmd = [launcher, "-m", "kicad_mcp.server", "--transport",
                   "streamable-http", "--port", str(port), "--mode", mode]
            _log("mcp launch: " + " ".join(cmd))
            proc = subprocess.Popen(
                cmd, cwd=self.plugin_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=self._mcp_no_window_flags(),
            )
            self._mcp_proc = proc   # assign immediately so Stop can kill even before ready
            if stale():
                # Stop was pressed during launch: kill the just-spawned process.
                try:
                    proc.terminate()
                except Exception:
                    pass
                return

            # 4. Wait for the HTTP endpoint to accept connections.
            self._mcp_stage(T("mcp_stage_wait"))
            url = f"http://127.0.0.1:{port}/mcp"
            ready = False
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if stale():
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    return
                if proc.poll() is not None:
                    break
                try:
                    s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
                    s.close()
                    ready = True
                    break
                except OSError:
                    time.sleep(0.3)
            if stale():
                try:
                    proc.terminate()
                except Exception:
                    pass
                return
            if not ready:
                if proc.poll() is None:
                    proc.terminate()
                wx.CallAfter(self._mcp_fail, T("mcp_start_fail", error=f"port {port} not responding"))
                return

            self._mcp_proc = proc
            self._mcp_url = url
            wx.CallAfter(self._mcp_ready, url, gen)
        except Exception as e:
            _log(f"mcp start error: {e}")
            wx.CallAfter(self._mcp_fail, T("mcp_start_fail", error=str(e)))

    def _mcp_ready(self, url, gen=None):
        if gen is not None and gen != self._mcp_gen:
            return
        self._mcp_running = True
        self._mcp_gauge_stop()
        self.mcp_btn.SetLabel(T("mcp_stop"))
        self.mcp_btn.SetBackgroundColour(wx.Colour(200, 60, 60))
        self.mcp_btn.Enable()
        self.mcp_status.SetLabel(T("mcp_running", url=url))
        self.mcp_copy_btn.Show()
        self.Layout()
        self._add_msg("system", T("mcp_hint") + "\n" + self._mcp_config_text())

    def _mcp_fail(self, message):
        self._mcp_running = False
        self._mcp_gauge_stop()
        # Clean up a possibly half-started process so Stop stays reliable.
        proc = self._mcp_proc
        self._mcp_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        self.mcp_btn.SetLabel(T("mcp_start"))
        self.mcp_btn.SetBackgroundColour(wx.Colour(52, 120, 246))
        self.mcp_btn.Enable()
        self.mcp_status.SetLabel(T("mcp_stopped"))
        wx.MessageBox(message, "MCP", wx.OK | wx.ICON_WARNING)

    def _mcp_stop(self):
        self._mcp_running = False
        self._mcp_gen += 1          # invalidate any in-flight start worker
        self._mcp_gauge_stop()
        proc = self._mcp_proc
        self._mcp_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception as e:
                _log(f"mcp stop error: {e}")
        self._mcp_url = ""
        self.mcp_btn.SetLabel(T("mcp_start"))
        self.mcp_btn.SetBackgroundColour(wx.Colour(52, 120, 246))
        self.mcp_btn.Enable()
        self.mcp_status.SetLabel(T("mcp_stopped"))
        self.mcp_copy_btn.Hide()
        self.Layout()

    def _mcp_config_text(self):
        if not self._mcp_url:
            return ""
        cfg = {"mcpServers": {"kicad": {"url": self._mcp_url}}}
        return json.dumps(cfg, indent=2, ensure_ascii=False)

    def _on_mcp_copy_cfg(self, event):
        text = self._mcp_config_text()
        if not text:
            return
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
                wx.TheClipboard.Flush()
                self._add_msg("system", T("mcp_copied_cfg"))
            finally:
                wx.TheClipboard.Close()

    def _get_default_model(self):
        """Get the default model from settings."""
        try:
            settings_path = os.path.join(self.plugin_dir, "settings.json")
            if os.path.exists(settings_path):
                with open(settings_path, "r", encoding="utf-8") as f:
                    settings = json.load(f)
                return settings.get("default_model", "agnes-2.5-flash")
        except Exception:
            pass
        return "agnes-2.5-flash"
    
    def _load_default_model(self):
        """Load the default model setting."""
        pass  # Model is loaded in _init_ui
    
    def _save_default_model(self):
        """Save the current model as default."""
        try:
            settings_path = os.path.join(self.plugin_dir, "settings.json")
            settings = {}
            if os.path.exists(settings_path):
                with open(settings_path, "r", encoding="utf-8") as f:
                    settings = json.load(f)
            current_model = self.model_choice.GetValue().strip() if hasattr(self, 'model_choice') else "agnes-2.5-flash"
            settings["default_model"] = current_model
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def _load_api_key(self):
        """Load the default model's API key from settings."""
        try:
            settings_path = os.path.join(self.plugin_dir, "settings.json")
            if os.path.exists(settings_path):
                with open(settings_path, "r", encoding="utf-8") as f:
                    settings = json.load(f)
                # Get default model name
                default_model = settings.get("default_model", "agnes-2.5-flash")
                encoded = settings.get(default_model, {}).get("api_key", "")
                return _base64_decode(encoded)
        except Exception:
            pass
        # Return empty string - no hardcoded keys
        return ""
