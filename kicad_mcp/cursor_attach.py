"""Hand cursor control back to the KiCad editor on Windows.

KiCad 11.0.0-rc1's IPC server has no handler for ``RunAction``, so the
schematic editor cannot be put into interactive-move mode purely via IPC.
After an item is placed and selected through IPC, we activate the KiCad
editor window and press its standard ``M`` (Move) hotkey; the item then
follows the mouse pointer until the user clicks to drop it (or presses Esc).

Same interaction pattern as the installed LCSC / EasyEDA search plugin.
"""

from __future__ import annotations

import platform
import time

CTX_SCHEMATIC = "schematic"
CTX_PCB = "pcb"

# Window-title keywords for the KiCad 11 editors (zh + en).
_KEYWORDS = {
    CTX_SCHEMATIC: ("原理图编辑器", "schematic editor", ".kicad_sch"),
    CTX_PCB: ("pcb 编辑器", "pcb editor", ".kicad_pcb"),
}
_EXCLUDE = ("ai pin assistant", "sch ai", "立创", "lcsc")


def _find_editor_window(context: str) -> int:
    if platform.system() != "Windows":
        return 0
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    keywords = _KEYWORDS.get(context, _KEYWORDS[CTX_SCHEMATIC])
    found = []

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        low = title.lower()
        if any(x in low for x in _EXCLUDE):
            return True
        if any(k in low for k in keywords):
            found.append(hwnd)
        return True

    user32.EnumWindows(enum_proc(_cb), 0)
    return found[-1] if found else 0


def _focus_window(hwnd: int) -> bool:
    if not hwnd:
        return False
    import ctypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    SW_RESTORE = 9
    user32.ShowWindow(hwnd, SW_RESTORE)
    # Allow SetForegroundWindow even when called from a background process.
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    cur_tid = kernel32.GetCurrentThreadId()
    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
    time.sleep(0.08)
    return user32.GetForegroundWindow() == hwnd


def _send_key(vk: int, scan: int, key_up: bool = False) -> bool:
    """Send one hardware-scancode key event via Win32 SendInput (64-bit safe)."""
    import ctypes
    from ctypes import wintypes

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG), ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", INPUT_UNION)]

    user32 = ctypes.windll.user32
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    flags = 0x0008 | (0x0002 if key_up else 0)  # KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP
    inp = INPUT(1, INPUT_UNION(ki=KEYBDINPUT(vk, scan, flags, 0, None)))
    return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) == 1


def attach_to_cursor(context: str) -> bool:
    """Activate the KiCad editor and press its Move (M) hotkey for the selection."""
    if platform.system() != "Windows":
        return False
    hwnd = _find_editor_window(context)
    if not _focus_window(hwnd):
        return False
    VK_M, SCAN_M = 0x4D, 0x32
    ok1 = _send_key(VK_M, SCAN_M, False)
    time.sleep(0.03)
    ok2 = _send_key(VK_M, SCAN_M, True)
    # A tiny relative mouse nudge makes KiCad render the attached item at once.
    import ctypes

    user32 = ctypes.windll.user32
    user32.mouse_event(0x0001, 1, 0, 0, 0)
    time.sleep(0.05)
    return ok1 and ok2
