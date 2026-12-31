"""Clam Macro - input helper for Roblox combat games (Windows only).

Settings : Auto-run      one W press -> quick double-tap of W, keeps running while held
           Auto-clicker  hold M1 to keep attacking; a single click fires a short burst
           Hold Q        presses Q repeatedly at the same speed while Q is held (no burst)
Keybinds : click a slot (1-0), then press any key or mouse side button for it.
Hotkeys  : F5 shows the menu (or hides it if it has focus), F6 turns the auto features on/off (keybinds stay on).
           Both can be changed in the More tab.
Tray     : closing the window keeps it running in the tray; right-click the icon to quit.
           Launching it again (e.g. from Windows search) opens the running copy.

Only acts while the Roblox window is focused, and pauses while you type in chat
('/' opens it; Enter, Esc or a click closes it). Settings save to %APPDATA%\\ClamMacro.
Stdlib only: tkinter + ctypes.   Self-test: python clam_macro.py --selftest
"""
import ctypes
import ctypes.wintypes as w
import difflib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---- Win32 -----------------------------------------------------------------
ULONG_PTR, LRESULT = w.WPARAM, ctypes.c_ssize_t
WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x200, 0x201, 0x202
WM_XBUTTONDOWN, WM_XBUTTONUP, WM_TIMER = 0x20B, 0x20C, 0x113
KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x2, 0x8
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x2, 0x4
VK_W, VK_ESCAPE, VK_RETURN, VK_BACK, VK_DELETE, VK_SLASH = 0x57, 0x1B, 0x0D, 0x08, 0x2E, 0xBF
VK_Q = 0x51  # hold Q = auto-click
VK_AFK = 0xDD  # "]": default anti-AFK tap, unbound in most games
AFK_SECS, AFK_QUIET = 14 * 60, 3.0  # Roblox kicks after 20 min idle; wait for 3 s of no input to flick
VK_F5, VK_F6 = 0x74, 0x75  # default hotkeys: show/hide menu, auto features on/off
MANUAL_TAP = 0.4  # a W press this soon after a quick tap is your own double-tap: auto-run stays out
TAG = 0xC1A4  # dwExtraInfo on everything we inject, so our hooks skip their own events
DIGITS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", w.DWORD), ("scanCode", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", w.POINT), ("mouseData", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD),
                ("dwFlags", w.DWORD), ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _U)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HICON)]


HOOKPROC = ctypes.CFUNCTYPE(LRESULT, ctypes.c_int, w.WPARAM, w.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                ("lpszClassName", w.LPCWSTR)]
for fn, res, args in [
    ("SetWindowsHookExW", w.HHOOK, [ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD]),
    ("UnhookWindowsHookEx", w.BOOL, [w.HHOOK]),
    ("CallNextHookEx", LRESULT, [w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM]),
    ("SendInput", w.UINT, [w.UINT, ctypes.c_void_p, ctypes.c_int]),
    ("GetMessageW", w.BOOL, [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT]),
    ("SetTimer", ULONG_PTR, [w.HWND, ULONG_PTR, w.UINT, ctypes.c_void_p]),
    ("MapVirtualKeyW", w.UINT, [w.UINT, w.UINT]),
    ("GetKeyNameTextW", ctypes.c_int, [w.LONG, w.LPWSTR, ctypes.c_int]),
    ("GetForegroundWindow", w.HWND, []),
    ("GetWindowTextW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
    ("GetWindowThreadProcessId", w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
    ("GetLastInputInfo", w.BOOL, [ctypes.POINTER(LASTINPUTINFO)]),
    ("GetParent", w.HWND, [w.HWND]),
    ("AttachThreadInput", w.BOOL, [w.DWORD, w.DWORD, w.BOOL]),
    ("ShowWindow", w.BOOL, [w.HWND, ctypes.c_int]),
    ("SetForegroundWindow", w.BOOL, [w.HWND]),
    ("BringWindowToTop", w.BOOL, [w.HWND]),
    ("IsWindow", w.BOOL, [w.HWND]),
    ("IsIconic", w.BOOL, [w.HWND]),
    ("GetClientRect", w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
    ("ClientToScreen", w.BOOL, [w.HWND, ctypes.POINTER(w.POINT)]),
    ("GetWindowLongW", w.LONG, [w.HWND, ctypes.c_int]),
    ("SetWindowLongW", w.LONG, [w.HWND, ctypes.c_int, w.LONG]),
    ("FindWindowW", w.HWND, [w.LPCWSTR, w.LPCWSTR]),
    ("RegisterClassW", w.ATOM, [ctypes.POINTER(WNDCLASSW)]),
    ("CreateWindowExW", w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]),
    ("DefWindowProcW", LRESULT, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
    ("RegisterWindowMessageW", w.UINT, [w.LPCWSTR]),
    ("LoadImageW", w.HANDLE, [w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT]),
    ("GetSystemMetrics", ctypes.c_int, [ctypes.c_int]),
    ("CreatePopupMenu", w.HMENU, []),
    ("AppendMenuW", w.BOOL, [w.HMENU, w.UINT, ULONG_PTR, w.LPCWSTR]),
    ("TrackPopupMenu", ctypes.c_int, [w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      w.HWND, ctypes.c_void_p]),
    ("DestroyMenu", w.BOOL, [w.HMENU]),
    ("GetCursorPos", w.BOOL, [ctypes.POINTER(w.POINT)]),
    ("WindowFromPoint", w.HWND, [w.POINT]),
    ("PostMessageW", w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
    ("TranslateMessage", w.BOOL, [ctypes.POINTER(w.MSG)]),
    ("DispatchMessageW", LRESULT, [ctypes.POINTER(w.MSG)]),
    ("AllowSetForegroundWindow", w.BOOL, [w.DWORD]),
    ("MessageBoxW", ctypes.c_int, [w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT]),
]:
    getattr(user32, fn).restype, getattr(user32, fn).argtypes = res, args
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
shell32.Shell_NotifyIconW.restype = w.BOOL
shell32.Shell_NotifyIconW.argtypes = [w.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
kernel32.GetModuleHandleW.restype, kernel32.GetModuleHandleW.argtypes = w.HMODULE, [w.LPCWSTR]
kernel32.GetTickCount.restype = w.DWORD
kernel32.GetCurrentThreadId.restype = w.DWORD
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.CreateMutexW.restype, kernel32.CreateMutexW.argtypes = w.HANDLE, [w.LPVOID, w.BOOL, w.LPCWSTR]
kernel32.CloseHandle.argtypes = [w.HANDLE]

APP_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "ClamMacro")
CFG_PATH = os.path.join(APP_DIR, "settings.json")
STATS_PATH = os.path.join(APP_DIR, "stats.png")  # the latest stat check; each new one replaces it
STATS_JSON = os.path.join(APP_DIR, "stats.json")  # numbers read off it, and the gains since the one before
GANK_PATH = os.path.join(APP_DIR, "gank.png")    # the latest gank screenshot; each new one replaces it
GANK_COOLDOWN = 60  # s between gank alerts, so combat flickering on and off can't spam Discord


def log(msg):
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(os.path.join(APP_DIR, "log.txt"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


# ---- input injection -------------------------------------------------------
def send_key(vk, up=False):
    # Scan-code input looks like a real keyboard; many games (Roblox included) ignore vk-only input.
    i = INPUT(type=1)
    i.u.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0),
                        KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0), 0, TAG)
    user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))


def send_mouse(down):
    i = INPUT(type=0)
    i.u.mi = MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP, 0, TAG)
    user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))


def key_name(vk, scan, ext):
    buf = ctypes.create_unicode_buffer(32)
    if scan and user32.GetKeyNameTextW((scan << 16) | (ext << 24), buf, 32):
        return buf.value
    return f"Key {vk}"


def roblox_focused():
    buf = ctypes.create_unicode_buffer(16)
    user32.GetWindowTextW(user32.GetForegroundWindow(), buf, 16)
    return buf.value == "Roblox"


def own_window_focused():
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    return pid.value == os.getpid()


def own_window_at(pt):
    """True if the window under this screen point is ours (the menu or an on-screen overlay)."""
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(user32.WindowFromPoint(pt), ctypes.byref(pid))
    return pid.value == os.getpid()


def bring_to_front(hwnd):
    # Windows refuses SetForegroundWindow from a background app; sharing the foreground
    # thread's input state for a moment is the standard way through.
    fg_tid = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    me = kernel32.GetCurrentThreadId()
    attached = fg_tid != me and user32.AttachThreadInput(me, fg_tid, True)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE; never on a maximized window, which it would shrink
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    if attached:
        user32.AttachThreadInput(me, fg_tid, False)


def find_roblox():
    return user32.FindWindowW(None, "Roblox")


def client_rect(hwnd):
    """(left, top, width, height) of a window's inside on screen, or None if it's minimized."""
    if not hwnd or user32.IsIconic(hwnd):
        return None
    r, p = w.RECT(), w.POINT(0, 0)
    user32.GetClientRect(hwnd, ctypes.byref(r))
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y, r.right, r.bottom


def dot_pos(rect, x_pct, y_pct, size):
    """Top-left of the status dot: 0 % puts it flush left/top, 100 % flush right/bottom."""
    left, top, width, height = rect
    return left + round((width - size) * x_pct / 100), top + round((height - size) * y_pct / 100)


# ---- stat check: spot the in-game stats panel and save a picture of it ----------
STAT_FILL, STAT_EDGE = 184, 100  # the panel's flat grey inside and its darker grey border


def _grey(p, v, tol=6):
    return abs(p[0] - v) <= tol and abs(p[1] - v) <= tol and abs(p[2] - v) <= tol


def _blobs(mask, sw, sh):
    """Connected patches of 255 in a mask (bytes, one per pixel): [(count, x0, y0, x1, y1)], biggest first."""
    mask, out = bytearray(mask), []
    for start in range(sw * sh):
        if mask[start] != 255:
            continue
        mask[start], stack, n = 1, [start], 0
        x0, y0, x1, y1 = sw, sh, 0, 0
        while stack:
            i = stack.pop()
            n += 1
            x, y = i % sw, i // sw
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
            for j in ((i - 1) if x else -1, (i + 1) if x < sw - 1 else -1, i - sw, i + sw):
                if 0 <= j < sw * sh and mask[j] == 255:
                    mask[j] = 1
                    stack.append(j)
        out.append((n, x0, y0, x1, y1))
    return sorted(out, reverse=True)


def _grey_mask(small, v, tol=6):
    from PIL import ImageChops
    near = [ch.point(lambda c: 255 if abs(c - v) <= tol else 0) for ch in small.split()]
    return ImageChops.multiply(ImageChops.multiply(near[0], near[1]), near[2]).tobytes()


def find_stats_panel(img, f=4):
    """Crop box (left, top, right, bottom) of the stats panel in a Roblox screenshot, or None."""
    from PIL import Image
    img = img.convert("RGB")
    W_, H_ = img.size
    small = img.resize((W_ // f, H_ // f), Image.NEAREST)  # nearest keeps the flat colours exact
    sw, sh = small.size
    blobs = _blobs(_grey_mask(small, STAT_FILL), sw, sh)  # biggest patch of panel grey
    if not blobs:
        return None
    n, x0, y0, x1, y1 = blobs[0]
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    if bw * f < W_ * 0.08 or not 1.0 <= bh / bw <= 1.5 or n < bw * bh * 0.6:
        return None
    sp = small.load()  # the patch must be framed by the darker border on all four sides
    ring = [(x0 - 2, y) for y in range(y0, y1, 3)] + [(x1 + 2, y) for y in range(y0, y1, 3)] + \
           [(x, y0 - 2) for x in range(x0, x1, 3)] + [(x, y1 + 2) for x in range(x0, x1, 3)]
    ring = [q for q in ring if 0 <= q[0] < sw and 0 <= q[1] < sh]
    if len(ring) < 8 or sum(_grey(sp[q], STAT_EDGE) for q in ring) < len(ring) * 0.7:
        return None
    full = img.load()

    def walk(x, y, dx, dy):  # from just inside the panel, out across the border (and the top tab)
        while 0 <= x + dx < W_ and 0 <= y + dy < H_ and (
                _grey(full[x + dx, y + dy], STAT_FILL) or _grey(full[x + dx, y + dy], STAT_EDGE)):
            x, y = x + dx, y + dy
        return x, y
    cx, cy = (x0 + x1) // 2 * f, (y0 + y1) // 2 * f
    left = walk(x0 * f + f, cy, -1, 0)[0]
    right = walk(x1 * f, cy, 1, 0)[0]
    top = walk(cx, y0 * f + f, 0, -1)[1]
    bottom = walk(cx, y1 * f, 0, 1)[1]
    m = 2  # keep the thin outline
    return max(0, left - m), max(0, top - m), min(W_, right + 1 + m), min(H_, bottom + 1 + m)


# ---- stat gains: read the numbers off the panel ----------------------------------
# The game's font is tiny and outlined, so Windows OCR misreads it. Each number is matched instead
# against digit shapes cut from two real panels (assets/stat_font*.png), each number scaled to DIGIT_H tall.
STAT_REF_W, DIGIT_H, STAT_MAX_COST = 459, 14, 0.27
STAT_MIN_MARGIN = 0.15  # a digit must beat its closest lookalike by this much, or the stat is skipped
STAT_ROWS = [("Durability", "StrikingPower"), ("UpperBodyMuscle", "StrikingSpeed"),
             ("LowerBodyMuscle", "Stamina"), ("RunningSpeed", "BoneCondition"), ("Fat", None)]
# numbers in two real panels at different sizes: (top, bottom, left, right), text, cut between each character
_FONT_SRC = {"stat_font.png": [((86, 104, 136, 196), "2850.19", [137, 147, 156, 166, 177, 180, 185, 196]),
             ((110, 128, 358, 410), "486.12", [360, 370, 380, 390, 393, 399, 410]),
             ((133, 149, 329, 392), "3022.36", [330, 339, 350, 360, 369, 372, 381, 392]),
             ((156, 174, 173, 204), "974", [174, 183, 193, 203]),
             ((86, 104, 352, 410), "1059.38", [352, 358, 369, 378, 387, 390, 399, 410]),
             ((110, 128, 168, 213), "120.80", [168, 174, 182, 191, 194, 202, 213]),
             ((133, 149, 169, 209), "120.01", [169, 175, 183, 192, 194, 203, 209])],
             "stat_font2.png": [((67, 83, 103, 154), "2850.19", [103, 112, 121, 128, 137, 139, 145, 154]),
             ((88, 104, 290, 334), "486.12", [290, 301, 309, 317, 320, 325, 334]),
             ((107, 122, 266, 319), "3023.73", [266, 274, 284, 291, 299, 301, 311, 319]),
             ((127, 143, 126, 167), "977.21", [126, 135, 143, 152, 154, 161, 167]),
             ((424, 443, 155, 210), "278.24", [155, 166, 174, 185, 188, 199, 210]),
             ((264, 280, 130, 160), "0.77", [130, 140, 143, 150, 160]),
             ((405, 422, 107, 135), "1.69", [107, 113, 116, 125, 135])],
             # two of the owner's own panels at the usual in-game size, so most digits there match exactly
             "stat_font3.png": [((85, 103, 345, 404), "1466.47", [345, 351, 362, 372, 381, 384, 393, 404]),
             ((109, 127, 162, 204), "155.45", [162, 168, 176, 184, 186, 195, 204]),
             ((132, 148, 161, 205), "149.78", [161, 167, 177, 184, 186, 195, 205]),
             ((132, 148, 323, 383), "3034.41", [323, 333, 344, 353, 365, 369, 378, 383]),
             ((155, 173, 151, 204), "999.09", [151, 161, 171, 181, 183, 194, 204]),
             ((507, 528, 191, 254), "297.42", [191, 203, 214, 226, 230, 243, 254])],
             "stat_font4.png": [((85, 103, 358, 395), "1230", [358, 366, 375, 384, 395]),
             ((109, 127, 163, 204), "121.48", [163, 169, 177, 182, 185, 195, 204]),
             ((132, 148, 323, 384), "3025.14", [323, 333, 344, 353, 363, 366, 371, 384]),
             ((155, 173, 151, 205), "980.06", [151, 161, 171, 182, 184, 195, 205]),
             ((507, 528, 191, 257), "280.42", [191, 203, 214, 227, 232, 246, 257])]}
_digits = []


def _ink(g):  # outline or fill: anything well away from the panel grey
    return g.point(lambda v: 255 if abs(v - STAT_FILL) > 30 else 0)


def _text_rows(g):
    """(top, bottom) of each line of text, skipping the panel's border and top tab."""
    W_, H_ = g.size
    m = _ink(g).crop((int(W_ * .07), 0, int(W_ * .93), H_))
    d, w = m.tobytes(), m.width
    rows, y = [], int(H_ * .07)
    while y < int(H_ * .95):
        if any(d[y * w:(y + 1) * w]):
            y0 = y
            while y < H_ and any(d[y * w:(y + 1) * w]):
                y += 1
            if y - y0 >= max(5, H_ // 70):  # not the thin underline below a title
                rows.append((y0, y))
        y += 1
    return rows


def _word_runs(g, y0, y1, x0, x1):
    """(left, right) of each word in a line; 2+ empty columns split words (digits touch each other)."""
    m = _ink(g).crop((x0, y0, x1, y1))
    w, h, d = m.width, m.height, m.tobytes()
    cols = [any(d[y * w + x] for y in range(h)) for x in range(w)]
    out, x = [], 0
    while x < w:
        if cols[x]:
            a = x
            while x < w and cols[x]:
                x += 1
            if out and a - out[-1][1] < 2:
                out[-1][1] = x
            else:
                out.append([a, x])
        else:
            x += 1
    return [(x0 + a, x0 + b) for a, b in out]


def _number_img(g, x0, x1, y0, y1):
    """The number cropped to its ink rows and scaled to DIGIT_H tall; and that scale."""
    from PIL import Image
    m = _ink(g).crop((x0, y0, x1, y1))
    w, d = m.width, m.tobytes()
    rows = [y for y in range(m.height) if any(d[y * w:(y + 1) * w])]
    c = g.crop((x0, y0 + rows[0], x1, y0 + rows[-1] + 1))
    k = DIGIT_H / c.height
    dot = _find_dot(c)
    return c.resize((max(1, round(c.width * k)), DIGIT_H), Image.LANCZOS), k, \
        dot and (round(dot[0] * k), max(round(dot[0] * k) + 1, round(dot[1] * k)))


def _digit_shapes():
    if not _digits:
        from PIL import Image
        for name, nums in _FONT_SRC.items():
            g = Image.open(resource("assets/" + name)).convert("L")
            for (y0, y1, x0, x1), text, cuts in nums:
                img, k, _ = _number_img(g, x0, x1, y0, y1)
                for ch, a, b in zip(text, cuts, cuts[1:]):
                    _digits.append((ch, img.crop((round((a - x0) * k), 0, round((b - x0) * k), DIGIT_H))))
    return _digits


def _read_digits(img, n=None):
    """Best split of an image into digit shapes (exactly n of them if given): (text, total mismatch)."""
    from PIL import Image
    W_, inf, k = img.width, float("inf"), (n or 0) + 1
    best = [[(inf, "")] * (W_ + 1) for _ in range(k)]  # [digits so far, capped when n is None][columns]
    best[0][0] = (0.0, "")
    for b in range(1, W_ + 1):
        for st in range(k):
            for src in ((st - 1,) if n else (0,)):
                if src < 0:
                    continue
                for ch, t in _digit_shapes():
                    if ch == ".":
                        continue
                    wt = t.width
                    for ws in range(max(1, round(wt * .8)), round(wt * 1.25) + 1):
                        a = b - ws
                        if a < 0 or best[src][a][0] == inf:
                            continue
                        seg = img.crop((a, 0, b, DIGIT_H)).resize((wt, DIGIT_H), Image.BILINEAR).tobytes()
                        diff = sum(abs(p - q) for p, q in zip(seg, t.tobytes())) / 255 / DIGIT_H * ws / wt
                        cost = best[src][a][0] + diff + 0.6  # a little per digit, so digits aren't split
                        if cost < best[st][b][0]:
                            best[st][b] = (cost, best[src][a][1] + ch)
    return best[k - 1][W_][1], best[k - 1][W_][0]


def _find_dot(img):
    """(left, right) columns of the decimal dot in a number's unscaled crop, or None. The dot is the only mark
    that sits low with nothing above it, and the panel always shows exactly 2 decimals after it."""
    d, w, h = _ink(img).tobytes(), img.width, img.height
    low = [any(d[y * w + x] for y in range(h)) and not any(d[y * w + x] for y in range(h * 11 // 20))
           for x in range(w)]
    runs, x = [], 0
    while x < w:
        if low[x]:
            a = x
            while x < w and low[x]:
                x += 1
            runs.append((a, x))
        else:
            x += 1
    ok = [r for r in runs if r[0] > h * .3 and r[1] - r[0] <= h * .3 and h * .75 <= w - r[1] <= h * 1.75]
    return ok[-1] if ok else None


def _read_number(img, dot=None):
    """The number in a DIGIT_H-tall image, its dot at these columns if any: (text, mismatch per column)."""
    if not dot:
        text, cost = _read_digits(img)
        return text, cost / max(1, img.width)
    whole, c1 = _read_digits(img.crop((0, 0, dot[0], DIGIT_H)))
    frac, c2 = _read_digits(img.crop((dot[1], 0, img.width, DIGIT_H)), 2)
    return whole + "." + frac, (c1 + c2) / max(1, img.width - (dot[1] - dot[0]))


def _read_dotted(img):
    """Like _read_number but finds the dot by matching it too, for when it touches a digit: (text, cost)."""
    from PIL import Image
    W_, inf = img.width, float("inf")
    # states: 0 nothing, 1 whole digits, 2 dot, 3 one decimal, 4 two decimals
    nxt = {"d": {0: 1, 1: 1, 2: 3, 3: 4}, ".": {1: 2}}
    best = [[(inf, "")] * (W_ + 1) for _ in range(5)]
    best[0][0] = (0.0, "")
    for b in range(1, W_ + 1):
        for ch, t in _digit_shapes():
            wt, tb, moves = t.width, t.tobytes(), nxt["." if ch == "." else "d"]
            for ws in range(max(1, round(wt * .8)), round(wt * 1.25) + 1):
                a, diff = b - ws, None
                for src, dst in (moves.items() if a >= 0 else ()):
                    if best[src][a][0] == inf:
                        continue
                    if diff is None:
                        seg = img.crop((a, 0, b, DIGIT_H)).resize((wt, DIGIT_H), Image.BILINEAR).tobytes()
                        diff = sum(abs(p - q) for p, q in zip(seg, tb)) / 255 / DIGIT_H * ws / wt
                    cost = best[src][a][0] + diff + 0.6
                    if cost < best[dst][b][0]:
                        best[dst][b] = (cost, best[src][a][1] + ch)
    end = min(best[1][W_], best[4][W_])
    return end[1], end[0] / max(1, W_)


def _seg_diff(img, a, b, t):
    from PIL import Image
    seg = img.crop((a, 0, b, DIGIT_H)).resize((t.width, DIGIT_H), Image.BILINEAR).tobytes()
    return sum(abs(p - q) for p, q in zip(seg, t.tobytes())) / 255 / DIGIT_H * (b - a) / t.width


def _digit_margin(img, text):
    """How clearly the digits of this reading beat their closest lookalikes: the smallest lead of any digit."""
    shapes = {}
    for ch, t in _digit_shapes():
        shapes.setdefault(ch, []).append(t)
    W_, inf = img.width, float("inf")
    best = [[(inf, None)] * (W_ + 1) for _ in range(len(text) + 1)]  # cut the image into exactly these chars
    best[0][0] = (0.0, (0,))
    for i, ch in enumerate(text):
        for a in range(W_):
            if best[i][a][0] == inf:
                continue
            for t in shapes.get(ch, ()):
                for ws in range(max(1, round(t.width * .8)), round(t.width * 1.25) + 1):
                    b = a + ws
                    if b <= W_:
                        v = best[i][a][0] + _seg_diff(img, a, b, t) + 0.6
                        if v < best[i + 1][b][0]:
                            best[i + 1][b] = (v, best[i][a][1] + (b,))
    cuts = best[len(text)][W_][1]
    if not cuts:
        return 0.0
    lead = inf
    for ch, a, b in zip(text, cuts, cuts[1:]):
        if ch != ".":
            cost = {k: min(_seg_diff(img, a, b, t) for t in ts) for k, ts in shapes.items() if k != "."}
            lead = min(lead, min(v for k, v in cost.items() if k != ch) - cost[ch])
    return lead


def read_stats(panel):
    """{stat: value} for the stats it can read with confidence off a cropped stats panel."""
    from PIL import Image
    g = panel.convert("L")
    if g.width > STAT_REF_W:  # shrinking a big panel to the samples' size is safe; enlarging blurs the digits
        g = g.resize((STAT_REF_W, round(g.height * STAT_REF_W / g.width)), Image.LANCZOS)
    W_, H_ = g.size
    rows = _text_rows(g)
    if len(rows) < 6:
        return {}
    lines = []  # (names, row, halves): My stats rows run until the big gap before Clan proficiencies
    for i, (prev, cur) in enumerate(zip(rows, rows[1:6])):
        if cur[0] - prev[1] > 3 * (cur[1] - cur[0]):
            break
        lines.append((STAT_ROWS[i], cur, ((int(W_ * .05), W_ // 2), (W_ // 2, int(W_ * .95)))))
    if rows[-1][0] > H_ * .8:  # the last line is "My Total Power" (it crosses the middle)
        lines.append((("Total Power",), rows[-1], ((int(W_ * .05), int(W_ * .95)),)))
    out = {}
    for names, (y0, y1), halves in lines:
        for name, (x0, x1) in zip(names, halves):
            words = [r for r in _word_runs(g, y0, y1, x0, x1) if r[1] - r[0] >= 2] if name else []
            # need a name, then a number no wider than 9 digits (wider means the name ran into it)
            if len(words) < 2 or words[-1][1] - words[-1][0] > (y1 - y0) * 6:
                continue
            img, _, dot = _number_img(g, words[-1][0], words[-1][1], y0, y1)
            # two readers: one finds the dot by shape, one by matching; a reading with a dot wins, then the closer
            text, cost = min(_read_number(img, dot), _read_dotted(img), key=lambda r: ("." not in r[0], r[1]))
            if cost <= STAT_MAX_COST and re.fullmatch(r"\d+(\.\d+)?", text) \
                    and _digit_margin(img, text) >= STAT_MIN_MARGIN:  # a near-tie (5/6/8): skip, don't guess
                out[name] = float(text)
    return out


def stat_gains(prev, vals):
    """What changed since the last check, rounded to the panel's 2 decimals; unchanged stats left out."""
    # a stat more than halving or growing by half in one go is a misread (of this check or the last): no gain
    return {k: round(v - prev[k], 2) for k, v in vals.items()
            if k in prev and round(v - prev[k], 2) and not (prev[k] > 10 and abs(v - prev[k]) > prev[k] * .5)}


def record_stats(panel):
    """Read a new stat check, work out the gains since the last good read, and save both."""
    try:
        with open(STATS_JSON, encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    vals, base = read_stats(panel), old.get("values", {})
    new = {"time": time.time(), "values": {**base, **vals}, "read": bool(vals),
           "gains": stat_gains(base, vals) if base and vals else None,
           "since": old.get("time") if base and vals else None}
    os.makedirs(APP_DIR, exist_ok=True)
    with open(STATS_JSON + ".tmp", "w", encoding="utf-8") as f:
        json.dump(new, f)
    os.replace(STATS_JSON + ".tmp", STATS_JSON)


def _rgb_mask(img, lo, hi):
    """L image: 255 where every channel of an RGB image is within its (lo, hi) range."""
    from PIL import ImageChops
    ch = [c.point(lambda v, a=a, b=b: 255 if a <= v <= b else 0) for c, a, b in zip(img.split(), lo, hi)]
    return ImageChops.multiply(ImageChops.multiply(ch[0], ch[1]), ch[2])


def in_combat(img, full=None):
    """True if the HUD shows the combat marker: a wide band of muted red right above the black health bar.
    img is the whole Roblox window, or just its top-left (combat_box) with full = the window's size."""
    from PIL import Image
    W_, H_ = full or img.size
    hud = img.convert("RGB").crop((0, 0, int(W_ * 0.7), int(H_ * 0.45))).reduce(2)
    mask = lambda lo, hi: _rgb_mask(hud, lo, hi)  # noqa: E731

    def rows(m):  # fraction of each row that is set
        return [v / 255 for v in m.resize((1, hud.height), Image.BOX).tobytes()]
    rm = mask((112, 38, 38), (178, 82, 82))  # the stroke's darker brush texture goes down to ~120,48,48
    red, dark, rd, w = rows(rm), rows(mask((0, 0, 0), (30, 30, 30))), rm.tobytes(), hud.width

    def solid(y):  # longest stretch of red on row y, small breaks (name letters) allowed
        best, start, last = 0, None, None
        for x in range(w):
            if rd[y * w + x]:
                if last is None or x - last > max(2, w // 80):
                    start = x
                best, last = max(best, x - start + 1), x
        return best
    h, band, gap = hud.height, max(2, round(H_ * 0.006)), max(3, round(H_ * 0.02))
    y = 0
    while y < h:
        if red[y] < 0.15:
            y += 1
            continue
        top = y
        while y < h and red[y] >= 0.15:
            y += 1
        # the tag is one solid brush stroke; striped red scenery (awnings) only has short pieces
        if y - top >= band and any(d >= 0.25 for d in dark[y:y + gap]) and \
                not any(d >= 0.25 for d in dark[max(0, top - gap):top]) and \
                max(solid(r) for r in range(top, y)) >= w * 0.15:
            return True
    return False


# ---- hotbar: where the slots are, what's on them, which are on cooldown ---------
SLOT_FILLS = {"ready": (36, 36, 36), "equipped": (71, 55, 23), "cooldown": (108, 45, 45)}
HOTBAR_TOP = 0.75  # the hotbar sits in the bottom quarter of the game


def _fill_masks(img):
    return {k: _rgb_mask(img, tuple(v - 5 for v in c), tuple(v + 5 for v in c)) for k, c in SLOT_FILLS.items()}


def find_hotbar(img):
    """[(x0, y0, x1, y1)] of the hotbar slots in img coords, left to right; [] if there isn't one."""
    from PIL import Image, ImageChops
    W_, H_ = img.size
    top = int(H_ * HOTBAR_TOP)
    m = None
    for mm in _fill_masks(img.convert("RGB").crop((0, top, W_, H_))).values():
        m = mm if m is None else ImageChops.lighter(m, mm)
    w_, h_ = m.size
    rowf = [v / 255 for v in m.resize((1, h_), Image.BOX).tobytes()]
    rows = [y for y in range(h_) if rowf[y] > 0.08]
    if not rows:
        return []
    runs, a, prev = [], rows[0], rows[0]
    for y in rows[1:]:  # the slot band; small breaks are the slot text
        if y - prev > max(3, H_ // 180):
            runs.append((a, prev))
            a = y
        prev = y
    runs.append((a, prev))
    y0, y1 = max(runs, key=lambda r: r[1] - r[0])
    bh = y1 - y0 + 1
    if bh < H_ * 0.025:
        return []
    colf = [v / 255 for v in m.crop((0, y0, w_, y1 + 1)).resize((w_, 1), Image.BOX).tobytes()]
    slots, x = [], 0
    while x < w_:
        if colf[x] > 0.35:
            a = x
            while x < w_ and colf[x] > 0.15:  # text dips a column's share, but not this far
                x += 1
            if 0.7 * bh <= x - a <= 1.4 * bh:  # slots are square
                slots.append((a, top + y0, x, top + y1 + 1))
        x += 1
    return slots if len(slots) >= 2 else []


def slot_states(img, boxes):
    """(state, red) for each slot box: state 'ready', 'equipped' or 'cooldown' by its fill colour; red is
    how much of the slot the red cooldown fill still covers (0-1). It drains from the bottom up."""
    from PIL import Image
    out = []
    for b in boxes:
        masks = _fill_masks(img.convert("RGB").crop(b))
        red = masks["cooldown"]
        rows = [v / 255 for v in red.resize((1, red.height), Image.BOX).tobytes()]
        # the bottom edge of the red; our timer's text over it can thin rows but never adds red
        low = max((y for y, v in enumerate(rows) if v > 0.15), default=-1)
        frac = (low + 1) / max(1, red.height)
        if frac >= 0.04:
            out.append(("cooldown", round(frac, 3)))
        else:
            out.append(("equipped" if masks["equipped"].histogram()[255] > masks["ready"].histogram()[255]
                        else "ready", 0.0))
    return out


SLOT_DIGIT_W = [4, 8, 6, 9, 8, 8, 8, 8, 8, 8]  # widths of 1..9, 0 in assets/slot_digits.png (10 px tall)
_slot_digits = {}


def _slot_glyph(img, box):
    """The slot number printed in a slot's top-left corner, cut to its ink and scaled to 10 px tall."""
    from PIL import Image
    x0, y0, x1, y1 = box
    g = img.convert("L").crop((x0 + 1, y0 + 1, x0 + round((x1 - x0) * .24), y0 + round((y1 - y0) * .23)))
    bb = g.point(lambda v: 255 if v > 150 else 0).getbbox()
    if not bb:
        return None
    g = g.crop(bb)
    return g.resize((max(1, round(g.width * 10 / g.height)), 10), Image.LANCZOS)


def slot_digit_costs(img, box):
    """{digit: mismatch} of a slot's number against each of 1-0 (lower is closer)."""
    from PIL import Image
    if not _slot_digits:
        strip, x = Image.open(resource("assets/slot_digits.png")).convert("L"), 0
        for d, w_ in zip(DIGITS, SLOT_DIGIT_W):
            _slot_digits[d] = strip.crop((x, 0, x + w_, 10))
            x += w_
    g = _slot_glyph(img, box)
    if g is None:
        return {d: 1.0 for d in DIGITS}
    out = {}
    for d, t in _slot_digits.items():
        a = g.resize(t.size, Image.BILINEAR).tobytes()
        out[d] = sum(abs(p - q) for p, q in zip(a, t.tobytes())) / (255 * t.width * 10) \
            + 0.15 * abs(g.width - t.width) / t.width
    return out


def _ocr_lines(img):
    """Lines of text Windows' built-in text reader sees in an RGB image."""
    import asyncio
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter
    wr = DataWriter()
    wr.write_bytes(img.convert("RGBA").tobytes())
    bmp = SoftwareBitmap.create_copy_from_buffer(wr.detach_buffer(), BitmapPixelFormat.RGBA8,
                                                 img.width, img.height, BitmapAlphaMode.STRAIGHT)

    async def run():
        return await OcrEngine.try_create_from_user_profile_languages().recognize_async(bmp)
    return [ln.text for ln in asyncio.run(run()).lines]


def parse_slot(lines):
    """(digit or None, skill name) from the text read off a slot."""
    words = " ".join(lines).split()
    digit = words.pop(0) if words and len(words[0]) == 1 and words[0].isdigit() else None
    name = re.sub(r"[^A-Za-z0-9' ]", "", " ".join(words))
    return digit, re.sub(r"\s+x\d+$", "", re.sub(r"\s+", " ", name)).strip()  # drop item counts ("x8")


def read_slot(img, box):
    """(digit or None, name) printed on a slot; (None, '') if Windows can't read it."""
    from PIL import Image, ImageOps
    from collections import Counter
    x0, y0, x1, y1 = box
    c = img.crop((x0 - 3, y0, x1 + 3, y1)).convert("L")  # names run to the slot's edges
    reads = []
    for h in (170, 200, 240):  # the small font reads a little differently at each size: take a vote
        k = max(1, round(h / c.height))  # the reader wants big letters: dark on light
        big = ImageOps.expand(ImageOps.invert(c.resize((c.width * k, c.height * k), Image.LANCZOS)), 30, 219)
        try:
            reads.append(parse_slot(_ocr_lines(big.convert("RGB"))))
        except Exception:  # no text reader on this PC (or no OCR language installed)
            return None, ""
    names = Counter(known_name(n) for _, n in reads if n)
    best = max(names, key=lambda n: (names[n], len(n))) if names else ""
    return next((d for d, _ in reads if d), None), best


_known = []


def known_name(name):
    """The closest move in assets/skills.json (the Mighty Omega Trello list), or the name as read."""
    if not _known:
        try:
            with open(resource("assets/skills.json"), encoding="utf-8") as f:
                _known.extend(json.load(f)["skills"])
        except (OSError, ValueError, KeyError):
            _known.append("")
    m = difflib.get_close_matches(name, _known, n=1, cutoff=0.72)
    return m[0] if m else name


def number_slots(costs):
    """The digit of each slot, left to right, from each slot's {digit: mismatch}. Empty slots are hidden
    in the game, so numbers can skip, but they always go up: pick the rising run that matches best."""
    n = len(costs)
    if not n or n > 10:
        return [None] * n
    inf = float("inf")
    best = [[inf] * 10 for _ in range(n)]
    back = [[0] * 10 for _ in range(n)]
    for v in range(10):
        best[0][v] = costs[0][DIGITS[v]]
    for i in range(1, n):
        for v in range(i, 10):
            u = min(range(v), key=lambda u: best[i - 1][u])
            best[i][v], back[i][v] = best[i - 1][u] + costs[i][DIGITS[v]], u
    v = min(range(10), key=lambda v: best[n - 1][v])
    out = [v]
    for i in range(n - 1, 0, -1):
        v = back[i][v]
        out.append(v)
    return [DIGITS[v] for v in reversed(out)]


def combat_box(W_, H_):
    return 0, 0, int(W_ * 0.7), int(H_ * 0.45)


def cursor_locked(rect):
    """True if the mouse is held in the middle of the Roblox window: shift lock (or first person)."""
    p = w.POINT()
    if not (rect and user32.GetCursorPos(ctypes.byref(p))):
        return False
    L, T, W_, H_ = rect
    return abs(p.x - (L + W_ / 2)) <= 4 and abs(p.y - (T + H_ / 2)) <= 4


def hud_box(W_, H_):
    return 0, 0, int(W_ * 0.45), int(H_ * 0.35)


_stam_row = [None]  # the bar's row (fraction of the HUD crop's height) from the last good read


def _bar_split(px_row):
    """Along one row of the bar: (fill, empty) lengths. Starts at the fill's blue left end, runs over any
    colour (blue fading to pink/red), then over the grey empty part, and stops at the black edge."""
    n = len(px_row)
    x = next((i for i, (r, g, b) in enumerate(px_row) if b > 200 and r < 120 and 70 < g < 215), None)
    if x is None:
        return 0, 0
    fill = empty = 0
    while x < n:
        r, g, b = px_row[x]
        if max(r, g, b) - min(r, g, b) <= 14 and 50 <= r <= 105:
            empty += 1
        elif max(r, g, b) > 110 and not empty:  # any colour before the grey starts is fill
            fill += 1
        elif max(r, g, b) < 45:  # the black edge
            break
        elif fill + empty > 6 and x + 1 < n and max(px_row[x + 1]) < 45:
            break
        x += 1
    return fill, empty


def read_stamina(hud):
    """Stamina % from the stamina bar in a crop of the top-left HUD (see hud_box); None if no bar.
    The fill starts blue at the left and can fade through pink to red; the empty part is grey.
    Very low stamina flashes the whole bar red: that reads as 0."""
    from PIL import Image
    hud = hud.convert("RGB")
    w_, h_ = hud.size
    rows = lambda m: [v * w_ / 255 for v in m.resize((1, h_), Image.BOX).tobytes()]  # noqa: E731
    blue = rows(_rgb_mask(hud, (20, 80, 225), (110, 210, 255)))  # the fill's left end
    grey = rows(_rgb_mask(hud, (55, 55, 55), (100, 100, 100)))  # the empty part (seen at 66 and at 89)
    if _stam_row[0] is not None:  # the whole bar flashing red where it was last seen: next to nothing left
        y0 = round(_stam_row[0] * h_)
        red = rows(_rgb_mask(hud, (140, 40, 40), (255, 120, 120)))  # bright or mid-fade flash
        near_ = range(max(0, y0 - 2), min(h_, y0 + 3))
        # flash = red right across, with none of the blue start or the grey empty part showing
        if any(red[y] > w_ * .3 and blue[y] < 1 and grey[y] < w_ * .05 for y in near_):
            return 0
    best = max(range(h_), key=lambda y: blue[y] + grey[y] if blue[y] >= 1 or grey[y] > w_ * .3 else 0)
    if blue[best] < 1:
        if grey[best] <= w_ * .2:
            return None
        _stam_row[0] = best / h_
        return 0  # all grey: empty
    W = hud.width
    data = hud.load()
    fracs = []
    for y in range(max(0, best - 3), min(h_, best + 4)):
        f, e = _bar_split([data[x, y] for x in range(W)])
        if f + e > w_ * .2:
            fracs.append(f / (f + e))
    if not fracs:
        return None
    fracs.sort()
    _stam_row[0] = best / h_
    return round(100 * fracs[len(fracs) // 2])


def slot_sig(img, box):
    """A slot's name as a tiny picture: its white text cut to its own outline (so the slot box shifting a
    pixel doesn't matter) and shrunk to 16x8. Another skill put there gives a different picture."""
    from PIL import Image
    x0, y0, x1, y1 = box
    white = img.crop((x0 - 3, y0 + (y1 - y0) // 4, x1 + 3, y1)).convert("L").point(
        lambda v: 255 if v > 200 else 0)  # below the slot number; names run to the slot's edges
    bb = white.getbbox()
    return white.crop(bb).resize((16, 8), Image.BOX).tobytes() if bb else bytes(128)


def sig_same(a, b):
    # measured: the same skill differs by under 1%, a different one by 9% or more
    return a is not None and sum(abs(x - y) for x, y in zip(a, b)) <= 255 * len(a) * 0.04


def hotbar_loop(engine):
    """While Roblox is in front: one screenshot per round, shared by the hotbar, stamina and combat checks
    (and by screen_loop through engine.frame)."""
    from PIL import ImageGrab
    boxes, sigs, find_at, stam_at, fight_at, stam_seen = [], {}, 0.0, 0.0, 0.0, 0.0
    while True:
        c = engine.cfg
        time.sleep(0.2 if (c["skip_cd"] or c["stamina_bar"]) and not c["light_mode"] else 1)
        if c["light_mode"]:  # no screenshots at all
            engine.stamina, engine.fighting, engine.frame, boxes = None, False, None, []
            continue
        try:
            rect = client_rect(find_roblox()) if engine.focused() else None
            if not rect:
                continue
            L, T, Wc, Hc = rect
            now = time.monotonic()
            find = not boxes or now - find_at > 2
            stam = c["stamina_bar"] and now - stam_at >= 0.2
            fight = c["stamina_bar"] and c["stam_combat"] and now - fight_at >= 0.5
            if not (find or stam or fight or (c["skip_cd"] and boxes)):
                continue
            img = ImageGrab.grab((L, T, L + Wc, T + Hc))
            engine.frame = (now, rect, img)
            if find:  # where the slots are, their numbers, and names of slots whose text changed
                find_at = now
                found = find_hotbar(img)
                boxes = found or []
                if found:
                    states = slot_states(img, found)
                    digits = number_slots([slot_digit_costs(img, b) for b in found])
                    names = []
                    for b, (st, _), d in zip(found, states, digits):
                        sig, old = slot_sig(img, b), sigs.get(d)
                        known = (engine.slots.get(d) or {}).get("name")
                        if old and sig_same(old[0], sig) and (known or old[1] == st):
                            names.append(None)  # same skill as before: keep its name
                        elif st == "cooldown" and known:
                            names.append(None)  # red changes the look: wait until it's ready
                        else:
                            n = read_slot(img, b)[1]
                            if st == "cooldown":  # red text reads worse: only trust a known move's name
                                n = n if n and n in _known else None
                            sigs[d] = (sig, st)
                            names.append(n)
                    engine.update_slots(found, states, digits, names, now)
            elif c["skip_cd"] and boxes:
                engine.update_states(slot_states(img, boxes), now)
            if stam:
                stam_at = now
                st_ = read_stamina(img.crop(hud_box(Wc, Hc)))
                if st_ is not None:
                    engine.stamina, stam_seen = st_, now
                elif now - stam_seen > 2:  # a frame it couldn't read: keep the last value briefly
                    engine.stamina = None
            if fight:
                fight_at = now
                engine.fighting = in_combat(img.crop(combat_box(Wc, Hc)), (Wc, Hc))
        except Exception:
            log(traceback.format_exc())
            time.sleep(1)


def send_discord(url, user_id, png=None, text=None):
    """Post to a Discord webhook: a ping for user_id, and the screenshot if given."""
    import re
    import uuid
    if not re.fullmatch(r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+", url):
        raise ValueError("that isn't a Discord webhook link")
    if user_id and not re.fullmatch(r"\d{17,20}", user_id):
        raise ValueError("your Discord ID should be 17-20 digits")
    ping = f"<@{user_id}> " if user_id else ""
    payload = {"username": "Clam Macro", "content": ping + (text or "got ganked!"),
               "allowed_mentions": {"users": [user_id] if user_id else []}}  # pings only that person
    b = uuid.uuid4().hex
    parts = [f'--{b}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
             f'Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n'.encode()]
    if png:
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="files[0]"; filename="gank.png"\r\n'
                     'Content-Type: image/png\r\n\r\n'.encode() + png + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    with https_get(url, 20, data=b"".join(parts), **{"Content-Type": f"multipart/form-data; boundary={b}"}):
        pass


def screen_loop(engine, tray=None):
    """Once a second while Roblox is in front: save the stats panel when it opens, and catch ganks."""
    from PIL import ImageGrab
    stats_open = fighting = was_afk = False
    last_gank = -GANK_COOLDOWN
    while True:
        time.sleep(1)
        try:
            c = engine.cfg
            want = (c["stat_check"] or c["gank_alert"]) and not c["light_mode"]
            rect = client_rect(find_roblox()) if want and engine.focused() else None
            if not rect:
                stats_open = fighting = was_afk = False
                continue
            bbox = (rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3])
            f = engine.frame
            img = f[2] if f and f[1] == rect and time.monotonic() - f[0] < 0.5 else ImageGrab.grab(bbox)
            box = find_stats_panel(img) if c["stat_check"] else None
            if box and not stats_open:
                time.sleep(0.4)  # let it finish opening
                img = ImageGrab.grab(bbox)
                box = find_stats_panel(img)
                if box:
                    save_png(img.crop(box), STATS_PATH)
                    try:
                        record_stats(img.crop(box))
                    except Exception:
                        log(traceback.format_exc())
                    engine.ui_events.put(("stats", None))
            stats_open = bool(box)
            now_fighting = c["gank_alert"] and in_combat(img)
            afk = time.monotonic() - engine.last_real >= c["gank_afk"]
            # was_afk: idle a second ago counts too, in case you already reacted to the hit
            if now_fighting and not fighting and (afk or was_afk) \
                    and time.monotonic() - last_gank >= GANK_COOLDOWN:
                last_gank = time.monotonic()
                save_png(img, GANK_PATH)
                engine.ui_events.put(("gank", None))
                if tray:
                    tray.balloon("You're in combat! Screenshot saved in Clam Macro.")
                if c["gank_discord"] and c["webhook_url"]:
                    with open(GANK_PATH, "rb") as f:
                        png = f.read()
                    threading.Thread(target=webhook_job, args=(engine, c["webhook_url"], c["discord_id"], png),
                                     daemon=True).start()
            fighting, was_afk = now_fighting, afk
        except Exception:
            log(traceback.format_exc())


def save_png(img, path):
    os.makedirs(APP_DIR, exist_ok=True)
    img.save(path + ".tmp", "PNG")
    os.replace(path + ".tmp", path)  # the old one is gone


def webhook_job(engine, url, user_id, png=None, text=None):
    try:
        send_discord(url, user_id, png, text)
        result = "Sent to Discord " + time.strftime("%#I:%M %p")
    except Exception as ex:
        log(traceback.format_exc())
        result = f"Discord send failed ({why_failed(ex)})"
    engine.ui_events.put(("webhook", result))


def flick(hwnd, tap):
    """Bring Roblox up for ~0.1 s, tap, and put the user's window back. False if focus was refused."""
    fg, was_min = user32.GetForegroundWindow(), user32.IsIconic(hwnd)
    bring_to_front(hwnd)
    time.sleep(0.04)
    ok = user32.GetForegroundWindow() == hwnd
    if ok:
        tap()
    time.sleep(0.02)
    if was_min:
        user32.ShowWindow(hwnd, 7)  # SW_SHOWMINNOACTIVE
    if fg and fg != hwnd and user32.IsWindow(fg):
        bring_to_front(fg)
    return ok


_chimes = {}


def chime(on):
    """A soft two-note bell as WAV bytes: rising for on, falling for off; sine tones, gentle fade, quiet."""
    import io
    import math
    import struct
    import wave
    rate, notes = 22050, ((659.3, 987.8) if on else (987.8, 659.3))  # E5 and B5
    frames = bytearray()
    for i, f in enumerate(notes):
        n = int(rate * (0.11 if i == 0 else 0.26))
        for t in range(n):
            env = min(1.0, t / (rate * 0.006)) * math.exp(-t / (rate * (0.05 if i == 0 else 0.09)))
            v = (math.sin(2 * math.pi * f * t / rate) + 0.25 * math.sin(4 * math.pi * f * t / rate)) * env
            frames += struct.pack("<h", int(v * 5200))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wv:
        wv.setnchannels(1)
        wv.setsampwidth(2)
        wv.setframerate(rate)
        wv.writeframes(bytes(frames))
    return buf.getvalue()


def beep(on):
    import winsound
    if on not in _chimes:
        _chimes[on] = chime(on)
    # SND_MEMORY can't be async, so play it on its own thread
    threading.Thread(target=winsound.PlaySound, args=(_chimes[on], winsound.SND_MEMORY), daemon=True).start()


# ---- settings --------------------------------------------------------------
DEFAULTS = {"light_mode": False, "autorun": False, "autoclick": False, "q_click": False, "only_roblox": True,
            "run_hold": 150, "tap_gap": 40, "cps": 15, "burst": 3, "binds": {},
            "anti_afk": False, "afk_vk": VK_AFK, "afk_name": "]",
            "dot": True, "dot_x": 50, "dot_y": 2, "stat_check": True,
            "menu_vk": VK_F5, "menu_name": "F5", "toggle_vk": VK_F6, "toggle_name": "F6",
            "gank_alert": False, "gank_afk": 30, "gank_discord": False, "webhook_url": "", "discord_id": "", "unlocked": False,
            "style_return": False, "auto_use": False, "skip_cd": False, "style_slot": "1",
            "use_delay": 40, "return_delay": 90, "slots_off": [], "theme": "Clam", "ui_bg": False, "stam_bg": False,
            "stamina_bar": False, "stam_num": True, "stam_lock": False, "stam_combat": False, "stam_shiftlock": False, "stam_x": 58, "stam_y": 38,
            "stam_w": 14, "stam_h": 150}
LIMITS = {"gank_afk": (10, 300), "use_delay": (0, 300), "return_delay": (20, 600), "stam_x": (0, 100), "stam_y": (0, 100),
          "stam_w": (6, 60), "stam_h": (60, 400), "afk_vk": (1, 254), "menu_vk": (1, 254), "toggle_vk": (1, 254), "dot_x": (0, 100), "dot_y": (0, 100), "run_hold": (70, 300), "tap_gap": (10, 200), "cps": (1, 30), "burst": (1, 6)}


def load_cfg(path=None):
    cfg = dict(DEFAULTS, binds={})
    try:
        with open(path or CFG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for k, default in DEFAULTS.items():
        if type(data.get(k)) is type(default):
            cfg[k] = data[k]
    for k, (lo, hi) in LIMITS.items():
        cfg[k] = min(hi, max(lo, cfg[k]))
    cfg["binds"] = {d: {"src": b["src"], "name": b["name"]} for d, b in cfg["binds"].items()
                    if d in DIGITS and isinstance(b, dict)
                    and isinstance(b.get("src"), str) and isinstance(b.get("name"), str)}
    if cfg["style_slot"] not in DIGITS:
        cfg["style_slot"] = "1"
    if cfg["theme"] not in THEMES:
        cfg["theme"] = "Clam"
    cfg["slots_off"] = [d for d in DIGITS if d in cfg["slots_off"]]
    return cfg


def save_cfg(cfg, path=None):
    path = path or CFG_PATH
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
        os.replace(path + ".tmp", path)  # atomic: a crash never leaves half a file
    except OSError as e:
        log(f"save failed: {e}")


# ---- engine: all input logic, testable without hooks -----------------------
class Engine:
    def __init__(self, cfg=None, send_key=send_key, send_mouse=send_mouse,
                 focused=roblox_focused, own=own_window_focused, cfg_path=None, beep=beep,
                 find_roblox=find_roblox, flick=flick):
        self.cfg = cfg if cfg is not None else load_cfg(cfg_path)
        self.cfg_path = cfg_path
        self.send_key, self.send_mouse, self.focused, self.own = send_key, send_mouse, focused, own
        self.beep, self.find_roblox, self.flick = beep, find_roblox, flick
        self.last_real = self.last_game = time.monotonic()  # any real input / real input in Roblox
        self.on_toggle = lambda: None    # set by the tray to refresh its tooltip
        self.lock = threading.Lock()
        self.enabled = True              # F6 master switch; starts on every launch
        self.hot_held = set()            # F5/F6 currently down, so auto-repeat can't re-fire
        self.ui_events = queue.Queue()   # ("f5", focused hwnd) | ("show", None) | ("quit", None)
        self.chat = False
        self.capture = None              # slot digit waiting for a key, set by the UI
        self.captured = queue.Queue()    # (digit, bind | None=clear | False=cancel) for the UI
        self.held = {}                   # source -> digit vk we are holding down for it
        self.w_phys = False              # W physically down
        self.w_press = 0                 # counts W presses, so an old timer can't act on a new press
        self.w_down_at = self.w_last_tap = 0.0
        self.m1 = self.m1_blocked = False
        self.q_held = False              # Q held down for the hold-Q clicker
        self.pending = 0
        self.slots = {}                  # digit -> {"box", "state", "name"}, from hotbar_loop
        self.slot_digits = []            # digit of each slot box, left to right (None = unknown)
        self.stamina = None              # % read off the HUD, None = no bar seen
        self.frame = None                # (time, client rect, screenshot): hotbar_loop's latest, shared
        self.hook_tid = 0                # the hook thread, for turning the mouse hook on and off
        self.fighting = False            # the HUD's combat tag is up (read only for "stamina bar in combat")
        self.slot_press = 0              # counts slot presses, so an old timer can't act on a new one
        self.await_use = None            # slot_press waiting for your click (auto use off)
        self.slot_keys = set()           # sources of slot keys down now (auto-repeat) ...
        self.blocked_keys = set()        # ... and those we swallowed, so their release goes too
        self.wake = threading.Event()
        self.last_cb = kernel32.GetTickCount()
        self.hook_error = None
        self.rebuild()

    # -- settings
    def rebuild(self):
        self._src = {b["src"]: ord(d) for d, b in self.cfg["binds"].items()}  # '0'-'9' vk == ascii

    def save(self):
        save_cfg(self.cfg, self.cfg_path)
        self.refresh_mouse()

    def wants_mouse(self):
        """Only these need clicks or side buttons; without them the mouse hook stays off (no input lag)."""
        c = self.cfg
        return bool(c["autoclick"] or (c["style_return"] and not c["auto_use"]) or self.chat
                    or self.capture is not None or any(src.startswith("m") for src in self._src))

    def refresh_mouse(self):
        if self.hook_tid:
            user32.PostThreadMessageW(self.hook_tid, WM_MOUSE_REFRESH, 0, 0)

    def set_bind(self, digit, bind):
        binds = {d: b for d, b in self.cfg["binds"].items()
                 if d != digit and not (bind and b["src"] == bind["src"])}  # one key, one slot
        if bind:
            binds[digit] = bind
        self.cfg["binds"] = binds
        self.rebuild()
        self.save()

    # -- gating
    def in_game(self):  # F6 (self.enabled) only gates the auto features, never keybinds
        return self.focused() if self.cfg["only_roblox"] else not self.own()

    def toggle_enabled(self):
        self.enabled = not self.enabled
        if not self.enabled:
            self.release_all()
        self.beep(self.enabled)  # you can't see the menu from inside the game
        self.on_toggle()

    def ready(self):  # the clicker may run
        return self.enabled and not self.chat and self.in_game()

    # -- hotbar (fed by hotbar_loop)
    def update_slots(self, boxes, states, digits, names, now):
        """A fresh look at the hotbar: slot boxes, their (state, red), digits and names (None = keep)."""
        old, new = self.slots, {}
        for d, b, st, name in zip(digits, boxes, states, names):
            if d is None:
                continue
            o = old.get(d)
            if o and (name is None or not name or difflib.SequenceMatcher(None, name, o["name"]).ratio() > 0.6):
                name = o["name"]  # unread, or the same skill read slightly differently: keep the first read
            new[d] = {"box": b, "state": st[0], "name": name or ""}
        self.slots, self.slot_digits = new, digits
        self.ui_events.put(("slots", None))

    def update_states(self, states, now):
        """New (state, red) of the slot boxes, left to right."""
        for d, (st, _) in zip(self.slot_digits, states):
            if d in self.slots:
                self.slots[d]["state"] = st

    # -- skills: disabled slots, skip on cooldown, back to your style
    def slot_blocked(self, d):
        c = self.cfg
        if d in c["slots_off"]:
            return True
        s = self.slots.get(d)
        return c["skip_cd"] and not c["light_mode"] and d != c["style_slot"] and bool(s) and s["state"] == "cooldown"

    def after_slot(self, d):
        """A slot key just went to the game: plan the click and the trip back to your style."""
        c = self.cfg
        self.slot_press += 1
        self.await_use = None
        if d == c["style_slot"]:
            return
        if c["auto_use"]:  # click for you (then back to the style, if that's on)
            threading.Thread(target=self._auto_use, args=(self.slot_press,), daemon=True).start()
        elif c["style_return"]:
            self.await_use = self.slot_press

    def _auto_use(self, press):
        time.sleep(self.cfg["use_delay"] / 1000)
        if press != self.slot_press:
            return
        self.send_mouse(True)
        time.sleep(0.02)
        self.send_mouse(False)
        if self.cfg["style_return"]:
            self._back_to_style(press)

    def _back_to_style(self, press):
        time.sleep(self.cfg["return_delay"] / 1000)
        if press == self.slot_press and self.enabled:
            vk = ord(self.cfg["style_slot"])
            self.send_key(vk)
            time.sleep(0.03)
            self.send_key(vk, True)

    # -- capture (click a slot, press a key)
    def _capture_done(self, result):
        digit, self.capture = self.capture, None
        self.captured.put((digit, result))

    # -- keyboard
    def on_key(self, vk, scan, ext, down):
        """Return True to block the physical key."""
        if vk in (self.cfg["menu_vk"], self.cfg["toggle_vk"]):  # global hotkeys: work anywhere
            if not down:
                self.hot_held.discard(vk)
            elif vk not in self.hot_held:
                self.hot_held.add(vk)
                if vk == self.cfg["toggle_vk"]:
                    self.toggle_enabled()
                else:
                    self.ui_events.put(("f5", user32.GetForegroundWindow()))
            return True
        if self.capture is not None and down:  # releases still pass, or a key could stick
            if vk == VK_ESCAPE:
                self._capture_done(False)
            elif vk in (VK_BACK, VK_DELETE):
                self._capture_done(None)
            else:
                self._capture_done({"src": f"k{vk}", "name": key_name(vk, scan, ext)})
            return True
        src = f"k{vk}"
        if not down:  # releases are handled even if Roblox lost focus, so nothing sticks
            self.slot_keys.discard(src)
            if src in self.blocked_keys:
                self.blocked_keys.discard(src)
                self.held.pop(src, None)
                return True
            tgt = self.held.pop(src, None)
            if tgt:
                self.send_key(tgt, True)
                return True
            if vk == VK_Q and self.q_held:
                self.q_held = False
                return True
            if vk == VK_W:
                self._w_up()
            return False
        if not self.in_game():
            return False
        if self.chat:
            if vk in (VK_RETURN, VK_ESCAPE):
                self.chat = False
            return False
        tgt = self._src.get(src)
        d = chr(tgt) if tgt else (chr(vk) if 0x30 <= vk <= 0x39 else None)
        fresh = d and self.enabled and src not in self.slot_keys
        if fresh:
            self.slot_keys.add(src)
            if self.slot_blocked(d):  # disabled, or on cooldown: you stay on what you have
                self.blocked_keys.add(src)
                return True
        if tgt and src not in self.held:  # (else auto-repeat: swallowed)
            self.held[src] = tgt
            self.send_key(tgt)
        if fresh:
            self.after_slot(d)  # after the slot key, so an auto-use click can't beat it
        if tgt:
            return True
        if vk == VK_SLASH:
            self.chat = True
            self.refresh_mouse()  # a click closes chat, so watch for it
            return False
        if not self.enabled:
            return False
        if vk == VK_W and self.cfg["autorun"]:
            self._w_down()
            return False  # the real W always reaches the game
        if vk == VK_Q and self.cfg["q_click"]:  # the real Q is held back; the clicker sends Q taps
            if not self.q_held:
                self.q_held = True
                self.wake.set()
            return True
        return False

    # -- auto-run: the real W always goes through. Still held after a normal tap's length? Then we
    #    add the release and second press, so a hold becomes a double-tap. A press right after a
    #    quick tap is your own double-tap, and we add nothing.
    def _w_down(self):
        now = time.monotonic()
        with self.lock:
            if self.w_phys:  # auto-repeat
                return
            self.w_phys, self.w_down_at = True, now
            self.w_press += 1
            press = self.w_press
            manual = now - self.w_last_tap < MANUAL_TAP
        if not manual:
            threading.Thread(target=self._w_sequence, args=(press,), daemon=True).start()

    def _w_sequence(self, press):
        time.sleep(self.cfg["run_hold"] / 1000)
        with self.lock:
            if not (self.w_phys and self.w_press == press):  # it was just a tap
                return
            self.send_key(VK_W, True)
        time.sleep(self.cfg["tap_gap"] / 1000)  # must span a game frame or the game sees one press
        with self.lock:
            if self.w_phys and self.w_press == press:  # let go in the gap: don't press it again
                self.send_key(VK_W)

    def _w_up(self):
        now = time.monotonic()
        with self.lock:
            if self.w_phys and now - self.w_down_at < self.cfg["run_hold"] / 1000:
                self.w_last_tap = now
            self.w_phys = False

    # -- mouse
    def on_mouse(self, msg, xbtn):
        """Return True to block the physical mouse event."""
        if self.capture is not None and msg == WM_XBUTTONDOWN:
            self._capture_done({"src": f"m{xbtn}", "name": f"Mouse {xbtn + 3}"})
            return True
        if msg == WM_LBUTTONUP:
            self.m1 = False
            blocked, self.m1_blocked = self.m1_blocked, False
            return blocked
        if msg == WM_XBUTTONUP:
            tgt = self.held.pop(f"m{xbtn}", None)
            if tgt:
                self.send_key(tgt, True)
            return bool(tgt)
        if msg not in (WM_LBUTTONDOWN, WM_XBUTTONDOWN) or not self.in_game():
            return False
        if msg == WM_LBUTTONDOWN:
            self.chat = False  # clicking back into the game closes Roblox chat
            if self.await_use is not None and self.await_use == self.slot_press:  # you used the skill
                self.await_use = None
                threading.Thread(target=self._back_to_style, args=(self.slot_press,), daemon=True).start()
            if not (self.cfg["autoclick"] and self.enabled):
                return False
            self.m1 = self.m1_blocked = True
            self.pending = max(self.pending, self.cfg["burst"])
            self.wake.set()
            return True
        src = f"m{xbtn}"
        tgt = None if self.chat else self._src.get(src)
        if tgt and src not in self.held:
            if self.enabled and self.slot_blocked(chr(tgt)):
                return True  # its release finds nothing held, and is swallowed too
            self.held[src] = tgt
            self.send_key(tgt)
            if self.enabled:
                self.after_slot(chr(tgt))
        return bool(tgt)

    def clicker_loop(self):
        while True:
            c = self.cfg
            # M1 clicker (burst + hold) clicks the mouse; hold-Q spams Q taps (hold only). Same speed.
            m1 = c["autoclick"] and (self.pending > 0 or self.m1)
            q = c["q_click"] and self.q_held
            if m1 or q:
                if not self.ready():  # left Roblox: stop; a held Q resumes on its next auto-repeat
                    self.pending, self.m1, self.q_held = 0, False, False
                    continue
                if m1:
                    self.send_mouse(True)
                if q:
                    self.send_key(VK_Q)
                time.sleep(0.01)  # a down and up in the same frame can be missed
                if m1:
                    self.send_mouse(False)
                if q:
                    self.send_key(VK_Q, True)  # always paired with the down: Q never sticks
                if m1 and self.pending > 0:
                    self.pending -= 1
                time.sleep(max(0.0, 1 / c["cps"] - 0.01))
            else:
                if not c["autoclick"]:
                    self.pending, self.m1 = 0, False
                if not c["q_click"]:
                    self.q_held = False
                self.wake.wait(0.1)
                self.wake.clear()

    # -- anti-AFK
    def tap_afk(self):
        self.send_key(self.cfg["afk_vk"])
        time.sleep(0.05)  # long enough for the game to see it
        self.send_key(self.cfg["afk_vk"], True)

    def afk_step(self, now):
        """One anti-AFK check. Returns "tap", "flick", "refused" or None (for the self-test)."""
        focused = self.focused()
        if focused and now - self.last_real < 1.5:
            self.last_game = now  # you're playing
        if not (self.cfg["anti_afk"] and self.enabled) or not self.find_roblox():
            self.last_game = now
            return None
        if now - self.last_game < AFK_SECS:
            return None
        if focused:
            self.tap_afk()
            result = "tap"
        elif now - self.last_real < AFK_QUIET or self.capture is not None:
            return None  # you're using the PC: wait for a pause
        elif self.flick(self.find_roblox(), self.tap_afk):
            result = "flick"
        else:
            self.last_game = now - AFK_SECS + 30  # Windows refused focus: retry in 30 s
            return "refused"
        self.last_game = now
        return result

    def afk_loop(self):
        lii = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        while True:
            time.sleep(1)
            try:
                if user32.GetLastInputInfo(ctypes.byref(lii)):  # mouse too, even with the mouse hook off
                    idle = ((kernel32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF) / 1000
                    if idle < 60:
                        self.last_real = max(self.last_real, time.monotonic() - idle)
                self.afk_step(time.monotonic())
            except Exception:
                log(traceback.format_exc())

    def release_all(self):
        for tgt in list(self.held.values()):
            self.send_key(tgt, True)
        self.held.clear()
        with self.lock:
            self.w_press += 1  # cancel a pending auto-run double-tap
        self.pending, self.m1, self.q_held = 0, False, False

    # -- raw hook callbacks
    def _kb_cb(self, n, wp, lp):
        self.last_cb = kernel32.GetTickCount()
        if n == 0:
            k = KBDLLHOOKSTRUCT.from_address(lp)
            if k.dwExtraInfo != TAG:
                self.last_real = time.monotonic()
                try:
                    if self.on_key(k.vkCode, k.scanCode, k.flags & 1, wp in (WM_KEYDOWN, WM_SYSKEYDOWN)):
                        return 1
                except Exception:
                    log(traceback.format_exc())
        return user32.CallNextHookEx(None, n, wp, lp)

    def _ms_cb(self, n, wp, lp):
        self.last_cb = kernel32.GetTickCount()
        if n == 0:
            m = MSLLHOOKSTRUCT.from_address(lp)
            if m.dwExtraInfo != TAG:
                self.last_real = time.monotonic()
            if wp != WM_MOUSEMOVE and m.dwExtraInfo != TAG and not (
                    wp in (WM_LBUTTONDOWN, WM_LBUTTONUP) and own_window_at(m.pt)):
                try:
                    if self.on_mouse(wp, (m.mouseData >> 16) & 0xFFFF):
                        return 1
                except Exception:
                    log(traceback.format_exc())
        return user32.CallNextHookEx(None, n, wp, lp)

    def hook_loop(self, ready_evt=None, tray=None):
        procs = (HOOKPROC(self._kb_cb), HOOKPROC(self._ms_cb))  # keep refs alive
        hmod = kernel32.GetModuleHandleW(None)
        kb, ms = [None], [None]
        self.hook_tid = kernel32.GetCurrentThreadId()

        def set_mouse(on):
            if on and not ms[0]:
                ms[0] = user32.SetWindowsHookExW(WH_MOUSE_LL, procs[1], hmod, 0)
                if not ms[0]:
                    self.hook_error = f"mouse hook install failed (error {ctypes.get_last_error()})"
                    log(self.hook_error)
            elif not on and ms[0]:
                user32.UnhookWindowsHookEx(ms[0])
                ms[0] = None
                self.m1 = self.m1_blocked = False  # its release would never arrive now
                for src in [x for x in self.held if x.startswith("m")]:
                    self.send_key(self.held.pop(src), True)

        def install():
            for h in (kb[0], ms[0]):
                if h:
                    user32.UnhookWindowsHookEx(h)
            ms[0] = None
            kb[0] = user32.SetWindowsHookExW(WH_KEYBOARD_LL, procs[0], hmod, 0)
            if not kb[0]:
                self.hook_error = f"hook install failed (error {ctypes.get_last_error()})"
                log(self.hook_error)
            set_mouse(self.wants_mouse())
            self.last_cb = kernel32.GetTickCount()

        install()
        if tray:
            tray.create()  # same thread: its window needs this message loop
        if ready_evt:
            ready_evt.set()
        user32.SetTimer(None, 0, 2000, None)
        lii = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        msg = w.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_MOUSE_REFRESH and not msg.hWnd:
                set_mouse(self.wants_mouse())
                continue
            # Windows silently drops a low-level hook that ever times out; reinstall if input
            # kept arriving but our callbacks stopped.
            if msg.message == WM_TIMER and not msg.hWnd and user32.GetLastInputInfo(ctypes.byref(lii)):
                set_mouse(self.wants_mouse())
                if ms[0]:
                    gap = (lii.dwTime - self.last_cb) & 0xFFFFFFFF
                    dead = 1500 < gap < 0x80000000  # also fires harmlessly while an admin window has focus
                else:  # mouse moves don't reach us now: only a key held down without our hook hearing it
                    dead = ((kernel32.GetTickCount() - self.last_cb) & 0xFFFFFFFF) > 1500 and \
                        any(user32.GetAsyncKeyState(v) & 0x8000 for v in range(8, 255))
                if dead:
                    install()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


# ---- system tray -------------------------------------------------------------
TRAY_CLASS = "ClamMacroTray"
WM_TRAY, WM_SHOW_EXISTING = 0x8001, 0x8002  # WM_APP + n
WM_MOUSE_REFRESH = 0x8010  # thread message: turn the mouse hook on or off to match the settings
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
WM_LBUTTONDBLCLK, WM_RBUTTONUP = 0x203, 0x205


class Tray:
    """Tray icon so the app keeps running (and keybinds keep working) with the window closed.
    Lives on the hook thread, which already runs a message loop."""

    def __init__(self, engine, icon_path):
        self.engine, self.icon_path, self.hwnd, self.ok = engine, icon_path, None, False

    def create(self):
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")  # before the window exists
        hmod = kernel32.GetModuleHandleW(None)
        self._proc = WNDPROC(self._wndproc)  # keep a ref, or ctypes frees it and Windows crashes
        user32.RegisterClassW(ctypes.byref(WNDCLASSW(lpfnWndProc=self._proc, hInstance=hmod,
                                                     lpszClassName=TRAY_CLASS)))
        self.hwnd = user32.CreateWindowExW(0, TRAY_CLASS, "Clam Macro", 0, 0, 0, 0, 0,
                                           None, None, hmod, None)
        n = user32.GetSystemMetrics(49)  # SM_CXSMICON: the tray size at this DPI
        self.hicon = user32.LoadImageW(None, self.icon_path, 1, n, n, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        self.ok = bool(self._notify(NIM_ADD))
        if not self.ok:
            log("tray icon failed")

    def _notify(self, msg, info=""):
        d = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1,
                            uFlags=NIF_MESSAGE | NIF_ICON | NIF_TIP | (NIF_INFO if info else 0),
                            uCallbackMessage=WM_TRAY, hIcon=self.hicon)
        d.szTip = "Clam Macro" + ("" if self.engine.enabled else " (off)")
        if info:
            d.szInfo, d.szInfoTitle = info, "Clam Macro"
        return shell32.Shell_NotifyIconW(msg, ctypes.byref(d))

    def update(self):
        return self.hwnd and self._notify(NIM_MODIFY)

    def balloon(self, text):
        return self.hwnd and self._notify(NIM_MODIFY, text)

    def remove(self):
        if self.hwnd:
            d = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1)
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(d))

    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TRAY:
                ev = lp & 0xFFFF
                if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.engine.ui_events.put(("show", None))
                elif ev == WM_RBUTTONUP:
                    self._menu()
                return 0
            if msg == WM_SHOW_EXISTING:  # sent by a second launch (e.g. from Windows search)
                self.engine.ui_events.put(("show", None))
                return 0
            if msg == self.taskbar_created:  # Explorer restarted: put the icon back
                self._notify(NIM_ADD)
                return 0
        except Exception:
            log(traceback.format_exc())
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def _menu(self):
        m = user32.CreatePopupMenu()
        c = self.engine.cfg
        user32.AppendMenuW(m, 0, 1, "Open Clam Macro\t" + c["menu_name"])
        user32.AppendMenuW(m, 0x8 if self.engine.enabled else 0, 2, "Auto features on\t" + c["toggle_name"])
        user32.AppendMenuW(m, 0x800, 0, None)  # MF_SEPARATOR
        user32.AppendMenuW(m, 0, 3, "Quit")
        pt = w.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)  # else the menu won't close on an outside click
        cmd = user32.TrackPopupMenu(m, 0x100 | 0x2, pt.x, pt.y, 0, self.hwnd, None)  # RETURNCMD|RIGHTBUTTON
        user32.PostMessageW(self.hwnd, 0, 0, 0)
        user32.DestroyMenu(m)
        if cmd == 1:
            self.engine.ui_events.put(("show", None))
        elif cmd == 2:
            self.engine.toggle_enabled()
        elif cmd == 3:
            self.engine.ui_events.put(("quit", None))


# ---- updates (GitHub Releases) ---------------------------------------------
VERSION = "2.7.0"          # bump for every release; the tag is "v" + VERSION
REPO = "meraki0x/clam-macro"  # "owner/name" of the public GitHub repo
ASSET = "ClamMacro.exe"    # the release file the updater downloads
FROZEN = getattr(sys, "frozen", False)  # only the built .exe can update itself


def version_tuple(v):
    try:
        return tuple(int(x) for x in v.strip().lstrip("vV").split("."))
    except ValueError:
        return ()


def https_get(url, timeout, data=None, **headers):
    import ssl
    import urllib.request
    ctx = ssl.create_default_context()  # Windows store: keeps antivirus / company roots working
    try:
        import certifi  # Windows only fetches missing roots (GitHub's Let's Encrypt one) for its own apps
        ctx.load_verify_locations(certifi.where())
    except ImportError:
        pass
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "ClamMacro", **headers})
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def why_failed(ex):
    s = str(ex)
    if "CERTIFICATE" in s:
        return "security certificate"
    if "timed out" in s or isinstance(ex, TimeoutError):
        return "timed out"
    if "404" in s:
        return "link not found"
    if "403" in s or "429" in s:
        return "too many requests, try later"
    if isinstance(ex, ValueError):
        return str(ex)
    return "no connection"


def latest_release(timeout=20):  # the first TLS handshake can take ~8 s on some networks
    """(version, download url) of the newest GitHub release, or None if it has no exe."""
    with https_get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout,
                   Accept="application/vnd.github+json") as r:
        data = json.load(r)
    url = next((a["browser_download_url"] for a in data.get("assets", []) if a.get("name") == ASSET), None)
    return (data.get("tag_name", "").lstrip("vV"), url) if url else None


def install_update(url, exe=None):
    """Download the new exe beside the running one and swap them; the caller then restarts."""
    exe = exe or sys.executable
    new, old = exe + ".new", exe + ".old"
    with https_get(url, 120) as r, open(new, "wb") as f:
        shutil.copyfileobj(r, f)
    with open(new, "rb") as f:
        ok = f.read(2) == b"MZ" and os.path.getsize(new) > 1_000_000
    if not ok:
        os.remove(new)
        raise ValueError("the download isn't a valid program")
    try:
        os.remove(old)  # left over from the previous update
    except OSError:
        pass
    os.replace(exe, old)  # Windows lets a running exe be renamed, not overwritten
    try:
        os.replace(new, exe)
    except OSError:
        os.replace(old, exe)  # put the working copy back
        raise


def restart_updated():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_MEI", "_PYI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # new copy unpacks itself, not reuse ours
    subprocess.Popen([sys.executable] + ([] if FROZEN else [os.path.abspath(__file__)]) + ["--updated"],
                     env=env, close_fds=True)


# ---- UI --------------------------------------------------------------------
_T = ("BG", "PANEL", "HOVER", "BORDER", "TRACK", "TEXT", "MUTED", "ACCENT", "GLOW", "FAINT", "NAVHL", "BUBBLE",
      "SIDE_TOP", "SIDE_BOT", "GRAD_A", "GRAD_B")
THEMES = {name: dict(zip(_T, cols)) for name, cols in {
    "Clam": ("#06111f", "#0b1b31", "#11284a", "#173252", "#183352", "#e9f5ff", "#7f9bb8", "#38c8ff",
             "#1d4f7c", "#3a5675", "#0f3a63", "#5fd4ff", "#0b3155", "#040b16", "#48e2ff", "#2454e6"),
    "Dark": ("#0c0c0e", "#17171a", "#222226", "#2a2a2f", "#2e2e34", "#f2f2f3", "#8c8c95", "#d4d4d8",
             "#3a3a40", "#4a4a52", "#26262b", "#9a9aa3", "#1d1d21", "#070708", "#a1a1aa", "#4b4b53"),
    "Ice": ("#0a1320", "#122030", "#1a2d43", "#233850", "#27405a", "#f0fbff", "#9db7c9", "#a8ecff",
            "#2e5a78", "#4b6880", "#1d3a52", "#dff7ff", "#2a5372", "#09111b", "#e6fbff", "#5cb8f5"),
    "Fire": ("#140806", "#22100b", "#331810", "#3d1d13", "#4a2216", "#fff2ea", "#c09484", "#ff7a2f",
             "#6b2a12", "#6e4235", "#4a1c0d", "#ffb36b", "#5a1a08", "#0d0403", "#ffd23f", "#ff3d1f"),
    "Sakura": ("#140b12", "#22131e", "#301b2b", "#3a2234", "#46293f", "#fff0f7", "#c49ab3", "#ff8fc7",
               "#6a2f55", "#6c4660", "#45203a", "#ffc4e1", "#4d1f3d", "#0c060a", "#ffc1e3", "#e0569f"),
}.items()}
GREEN, AMBER, RED = "#3ddc97", "#ffc861", "#ff5f6d"
TOGGLE_LAST = 8  # toggle animation frames 0 (off) .. 8 (on), drawn by theme_images()


def apply_theme(name):
    """Make the theme's colours the module's BG, PANEL, ... that the UI is built from."""
    globals().update(THEMES.get(name, THEMES["Clam"]))


apply_theme("Clam")


def _rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def theme_images(k):
    """Switch frames, switch knob and card corners in the current theme's colours, at k x size."""
    from PIL import Image, ImageDraw
    ss = 4  # supersampled, then shrunk: smooth edges

    def toggle_frame(w_, h_, t):
        W, H = w_ * ss, h_ * ss
        grad = Image.linear_gradient("L").rotate(90).resize((W, H))
        on = Image.composite(Image.new("RGBA", (W, H), _rgb(GRAD_B) + (255,)),
                             Image.new("RGBA", (W, H), _rgb(GRAD_A) + (255,)), grad)
        track = Image.blend(Image.new("RGBA", (W, H), _rgb(TRACK) + (255,)), on, t)
        shape = Image.new("L", (W, H), 0)
        ImageDraw.Draw(shape).rounded_rectangle((0, 0, W - 1, H - 1), radius=H // 2, fill=255)
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        im.paste(track, mask=shape)
        pad, x = int(H * 0.16), int(t * (W - H))
        knob_c = tuple(round(a + (b - a) * t) for a, b in zip(_rgb(MUTED), (255, 255, 255)))
        ImageDraw.Draw(im).ellipse((x + pad, pad, x + H - pad, H - pad), fill=knob_c, outline=(0, 0, 0, 60))
        return im.resize((w_, h_), Image.LANCZOS)

    def corner(r, color, pos):
        R = r * ss
        im = Image.new("RGBA", (R, R), BG)
        cx, cy = (R if "l" in pos else 0), (R if "t" in pos else 0)
        ImageDraw.Draw(im).ellipse((cx - R, cy - R, cx + R, cy + R), fill=color)
        return im.resize((r, r), Image.LANCZOS)

    def knob(s_):
        S_ = s_ * ss
        im = Image.new("RGBA", (S_, S_), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.ellipse((0, 0, S_ - 1, S_ - 1), fill=ACCENT)
        r = int(S_ * 0.2)
        d.ellipse((r, r, S_ - 1 - r, S_ - 1 - r), fill="#ffffff")
        return im.resize((s_, s_), Image.LANCZOS)

    out = {f"toggle_{i}": toggle_frame(44 * k, 24 * k, i / TOGGLE_LAST) for i in range(TOGGLE_LAST + 1)}
    out["knob"] = knob(18 * k)
    for name, color in (("panel", PANEL), ("hover", HOVER)):
        for pos in ("tl", "tr", "bl", "br"):
            out[f"corner_{name}_{pos}"] = corner(12 * k, color, pos)
    return out


def stamina_image(bw, bh, pct, pic=None):
    """The on-screen stamina bar in the game's style (slanted frame with dark edges, slanted dividers every
    quarter) in blue: dark track, blue fill rising from the bottom (red under 20%), and a light divider at
    75% where sweating starts. pic: the user's picture for the track. RGBA, bw x bh."""
    from PIL import Image, ImageDraw
    ss = 3  # drawn big, then shrunk: smooth slants
    W, H = bw * ss, bh * ss
    sl = W * 0.45  # how far the right side sits lower than the left

    def quad(x0, y0, x1, y1):  # a slanted box: left edge x0, right edge x1, top y0, bottom y1 (on the left)
        k = (x1 - x0) / W
        return [(x0, y0), (x1, y0 + sl * k), (x1, y1 + sl * k), (x0, y1)]
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    o, b = ss, max(2 * ss, round(W * 0.2))  # outline, frame thickness
    top, bot = 0, H - sl - 1
    d.polygon(quad(0, top, W - 1, bot), fill=(23, 29, 34, 255))
    d.polygon(quad(o, top + o, W - 1 - o, bot - o), fill=(58, 96, 150, 255))
    ix0, ix1, it, ib = b, W - 1 - b, top + b, bot - b  # the channel inside the frame
    k0 = ix0 / W
    d.polygon(quad(ix0 - o, it - o + sl * k0, ix1 + o, ib + o + sl * k0), fill=(23, 29, 34, 255))
    chan = quad(ix0, it + sl * k0, ix1, ib + sl * k0)
    d.polygon(chan, fill=(20, 37, 59, 255))
    if pic is not None:
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).polygon(chan, fill=255)
        im.paste(pic.convert("RGB").resize((W, H)), (0, 0), mask)
    span = ib - it
    lvl = ib - span * max(0.0, min(100.0, pct or 0)) / 100  # top of the fill, on the left edge
    low = bool(pct) and pct < 20
    if pct:
        d.polygon(quad(ix0, lvl + sl * k0, ix1, ib + sl * k0), fill=(217, 83, 79, 255) if low else (60, 140, 215, 255))
        hx = ix0 + (ix1 - ix0) * 0.35  # lighter strip down the left of the fill
        d.polygon(quad(ix0, lvl + sl * k0, hx, ib + sl * k0), fill=(232, 138, 135, 255) if low else (111, 179, 230, 255))
    for q in (0.0, 0.25, 0.5, 0.75, 1.0):  # dividers, darker than what they cross; 75 % = the sweat line
        y = ib - span * q
        y = min(ib - b * 0.4, max(it + b * 0.4, y))
        if q == 0.75:
            col = (223, 243, 255, 255)
        elif pct and y >= lvl:
            col = (140, 50, 48, 255) if low else (30, 84, 140, 255)
        else:
            col = (10, 20, 34, 255)
        th = max(ss, round(span * 0.018))
        d.polygon(quad(ix0, y - th + sl * k0, ix1, y + th + sl * k0), fill=col)
    return im.resize((bw, bh), Image.LANCZOS)


UI_BG = os.path.join(APP_DIR, "ui_bg.png")      # the user's own pictures, copied here
STAM_BG = os.path.join(APP_DIR, "stam_bg.png")


def save_picture(src, dst):
    """Copy a picture the user picked into the app folder as a PNG (shrunk, so it loads fast)."""
    from PIL import Image
    im = Image.open(src)
    im.load()
    im = im.convert("RGB")
    im.thumbnail((1600, 1600))
    os.makedirs(APP_DIR, exist_ok=True)
    im.save(dst)


def cover(path, w_, h_, dim=0.0):
    """The picture scaled to fill w x h (cropped in the middle), darkened toward BG by dim (0-1)."""
    from PIL import Image
    im = Image.open(path).convert("RGB")
    k = max(w_ / im.width, h_ / im.height)
    im = im.resize((max(w_, round(im.width * k)), max(h_, round(im.height * k))), Image.LANCZOS)
    x, y = (im.width - w_) // 2, (im.height - h_) // 2
    im = im.crop((x, y, x + w_, y + h_))
    return Image.blend(im, Image.new("RGB", im.size, _rgb(BG)), dim) if dim else im


def resource(rel):
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), rel)


def mix(a, b, t):
    """Blend two #rrggbb colours (t=0 -> a, t=1 -> b)."""
    a, b = int(a[1:], 16), int(b[1:], 16)
    return "#%02x%02x%02x" % tuple(round(((a >> s) & 255) + (((b >> s) & 255) - ((a >> s) & 255)) * t)
                                   for s in (16, 8, 0))


# the code is public, so only a hash of the access password is kept here
PASS_HASH = "2be93929366bbc8feb197c59de2edb21edd88ff06eb8b29b958a7d13a583033c"


def password_ok(pw):
    import hashlib
    import hmac
    got = hashlib.pbkdf2_hmac("sha256", pw.encode(), b"clam-macro-gate", 200000).hex()
    return hmac.compare_digest(got, PASS_HASH)


def ask_password():
    """First-launch gate: True once the right password is typed, False if the window is closed."""
    import tkinter as tk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    root.title("Clam Macro")
    root.configure(bg=BG, padx=28, pady=24)
    root.resizable(False, False)
    try:
        root.iconbitmap(default=resource("assets/clam.ico"))
    except tk.TclError:
        pass
    ok = []
    tk.Label(root, text="Clam Macro", font=("Segoe UI Semibold", 16), bg=BG, fg=TEXT).pack(anchor="w")
    tk.Label(root, text="Enter the access password. You only need it once.",
             font=("Segoe UI", 10), bg=BG, fg=MUTED).pack(anchor="w", pady=(2, 12))
    box = tk.Entry(root, show="\u2022", width=32, font=("Segoe UI", 11), bg=PANEL, fg=TEXT,
                   insertbackground=TEXT, relief="flat", highlightthickness=1,
                   highlightbackground=BORDER, highlightcolor=ACCENT)
    box.pack(fill="x", ipady=6)
    msg = tk.Label(root, text="", font=("Segoe UI", 9), bg=BG, fg=RED)
    msg.pack(anchor="w", pady=(6, 0))

    def submit(_e=None):
        if password_ok(box.get()):
            ok.append(True)
            root.destroy()
        else:
            msg.config(text="Wrong password.")
            box.delete(0, "end")
    tk.Button(root, text="Unlock", command=submit, font=("Segoe UI Semibold", 10), bg=ACCENT, fg="#ffffff",
              activebackground=ACCENT, activeforeground="#ffffff", relief="flat", cursor="hand2",
              padx=18, pady=6).pack(anchor="e", pady=(10, 0))
    root.bind("<Return>", submit)
    root.after(50, lambda: (root.lift(), root.focus_force(), box.focus_set()))
    root.mainloop()
    return bool(ok)


def run_ui(engine, tray=None):
    import math
    import random
    import tkinter as tk

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    S = root.winfo_fpixels("1i") / 96
    px = lambda n: int(round(n * S))  # noqa: E731
    k = 2 if S >= 1.5 else 1
    from PIL import ImageTk
    apply_theme(engine.cfg["theme"])
    images = {n: ImageTk.PhotoImage(im) for n, im in theme_images(k).items()}
    images["logo"] = tk.PhotoImage(file=resource(f"assets/logo@{k}x.png"))
    root.images = images  # Tk forgets images that Python garbage-collects

    root.title("Clam Macro")
    root.configure(bg=BG)
    root.resizable(True, True)
    root.attributes("-alpha", 0.0)  # fades in once built
    try:
        root.iconbitmap(default=resource("assets/clam.ico"))
    except tk.TclError:
        pass
    F = "Segoe UI"
    F_H, F_B, F_S = (F + " Semibold", 11), (F + " Semibold", 10), (F, 9)
    COL = 300                 # width of one content column (dip)
    WRAP = px(COL - 100)      # description text beside a toggle
    cfg = engine.cfg

    # -- animation: one running animation per key; starting a new one cancels the old
    gen = {}

    def animate(key, ms, step, done=None):
        gen[key] = gen.get(key, 0) + 1
        me, start = gen[key], time.perf_counter()

        def frame():
            if gen.get(key) != me:
                return
            t = min(1.0, (time.perf_counter() - start) * 1000 / ms)
            step(1 - (1 - t) ** 3)  # ease-out
            if t < 1:
                root.after(15, frame)
            elif done:
                done()
        frame()

    def fade(to, done=None):
        a0 = float(root.attributes("-alpha"))
        animate("fade", 170, lambda t: root.attributes("-alpha", a0 + (to - a0) * t), done)

    def hover_fg(wdg, normal, hot, is_hot=lambda: False):
        wdg.bind("<Enter>", lambda e: wdg.config(fg=hot), add="+")
        wdg.bind("<Leave>", lambda e: wdg.config(fg=hot if is_hot() else normal), add="+")

    def rounded(parent):
        """Borderless card with anti-aliased rounded corners (corner images over a square frame)."""
        f = tk.Frame(parent, bg=PANEL)
        f.corners = []
        for pos, kw in (("tl", dict(x=0, y=0, anchor="nw")), ("tr", dict(relx=1, y=0, anchor="ne")),
                        ("bl", dict(x=0, rely=1, anchor="sw")), ("br", dict(relx=1, rely=1, anchor="se"))):
            c = tk.Label(f, image=images[f"corner_panel_{pos}"], bd=0, bg=BG)
            c.place(**kw)
            f.corners.append((c, pos))
        tk.Frame(f, bg=GLOW, height=1).place(x=px(12), y=0, relwidth=1, width=-px(24))  # light along the top
        return f

    def set_card_bg(f, parts, hot):
        for wdg in parts:
            wdg.config(bg=HOVER if hot else PANEL)
        for c, pos in f.corners:
            c.config(image=images[f"corner_{'hover' if hot else 'panel'}_{pos}"])

    # -- layout: sidebar | main (header, pages, footer)
    SIDE = px(196)
    side = tk.Canvas(root, width=SIDE, height=px(650), bg=BG, highlightthickness=0)
    side.pack(side="left", fill="y")
    main = tk.Frame(root, bg=BG)
    main.pack(side="left", fill="both", expand=True, padx=(px(24), px(22)), pady=(px(18), px(8)))
    head = tk.Frame(main, bg=BG)
    head.pack(fill="x")
    title = tk.Label(head, text="", font=(F + " Black", 22), bg=BG, fg=TEXT)
    title.pack(anchor="w")
    subtitle = tk.Label(head, text="", font=(F + " Semibold", 8), bg=BG, fg=ACCENT)
    subtitle.pack(anchor="w")
    wave = tk.Canvas(head, height=px(6), bg=BG, highlightthickness=0)
    wave.pack(fill="x", pady=(px(4), px(12)))
    body = tk.Frame(main, bg=BG)
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    hot_lbl = tk.Label(main, text="", font=F_S, bg=BG, fg=FAINT)  # filled in by refresh_slots
    hot_lbl.pack(anchor="w", pady=(px(4), 0))

    tabs, current = {}, [None]
    SUBS = {}

    def columns(page):
        page.columnconfigure(0, weight=1, uniform="col", minsize=px(COL))
        page.columnconfigure(1, weight=1, uniform="col", minsize=px(COL))
        left, right = tk.Frame(page, bg=BG), tk.Frame(page, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(7)))
        right.grid(row=0, column=1, sticky="nsew", padx=(px(7), 0))
        return left, right

    def add_tab(name, icon, sub):
        page = tk.Frame(body, bg=BG)
        page.grid(row=0, column=0, sticky="nsew")  # pages share one cell, so the window never resizes
        tabs[name] = (page, icon)
        SUBS[name] = sub
        return page

    def card(parent, pad=14):
        outer = rounded(parent)
        outer.pack(fill="x", pady=(0, px(12)))
        inner = tk.Frame(outer, bg=PANEL)
        inner.pack(fill="x", padx=px(16), pady=px(pad))
        return inner

    def toggle(parent, key=None, get=None, put=None, bg=PANEL):
        """An animated on/off switch for cfg[key], or for any get()/put(value) pair."""
        get = get or (lambda: cfg[key])
        pos = [float(TOGGLE_LAST if get() else 0)]
        lbl = tk.Label(parent, bg=bg, cursor="hand2", bd=0, image=images[f"toggle_{int(pos[0])}"])

        def slide():
            a, b = pos[0], float(TOGGLE_LAST if get() else 0)

            def step(t):
                pos[0] = a + (b - a) * t
                lbl.config(image=images[f"toggle_{round(pos[0])}"])
            animate(("toggle", id(lbl)), 200, step)

        def flip(_):
            if put:
                put(not get())
            else:
                cfg[key] = not cfg[key]
                if key == "autorun" and not cfg[key]:
                    engine.release_all()
            engine.save()
            slide()
        lbl.bind("<Button-1>", flip)
        lbl.slide = slide
        return lbl

    def line(parent):
        tk.Frame(parent, bg=BORDER, height=1).pack(fill="x", pady=px(10))

    def toggle_row(parent, title_, desc, key, first=False):
        """Title, small description and a switch on the right; a hairline between rows."""
        if not first:
            line(parent)
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x")
        toggle(row, key).pack(side="right", padx=(px(10), 0))
        tk.Label(row, text=title_, font=F_H, bg=PANEL, fg=TEXT).pack(anchor="w")
        if desc:
            tk.Label(row, text=desc, font=F_S, bg=PANEL, fg=MUTED, justify="left",
                     wraplength=WRAP).pack(anchor="w", pady=(px(2), 0))
        return row

    def setting(parent, title_, desc, key):
        c = card(parent)
        toggle_row(c, title_, desc, key, first=True)
        return c

    slider_sync = {}  # key -> redraw a slider after cfg[key] changed elsewhere

    def slider(parent, label, unit, key, on_change=None):
        lo, hi = LIMITS[key]
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=(px(10), 0))
        tk.Label(row, text=label, font=F_S, bg=PANEL, fg=TEXT).pack(side="left")
        val = tk.Label(row, text=f"{cfg[key]} {unit}", font=F_B, bg=PANEL, fg=ACCENT)
        val.pack(side="right")
        cw, ch, pad = px(COL - 34), px(24), px(10)
        cv = tk.Canvas(parent, width=cw, height=ch, bg=PANEL, highlightthickness=0, cursor="hand2")
        cv.pack(fill="x", pady=(px(2), 0))
        span = lambda: max(1, cv.winfo_width() if cv.winfo_width() > 1 else cw) - 2 * pad  # noqa: E731
        xof = lambda v: pad + (v - lo) / (hi - lo) * span()  # noqa: E731
        shown = [float(cfg[key])]  # drawn position, glides toward the real value

        def draw():
            cv.delete("all")
            y, t, x = ch / 2, max(2, px(4)), xof(shown[0])
            cv.create_line(pad, y, pad + span(), y, fill=TRACK, width=t, capstyle="round")
            cv.create_line(pad, y, x, y, fill=ACCENT, width=t, capstyle="round")
            cv.create_image(x, y, image=images["knob"])

        def drag(e, glide=False):
            v = round(lo + min(1, max(0, (e.x - pad) / span())) * (hi - lo))
            cfg[key] = v
            val.config(text=f"{v} {unit}")
            if on_change:
                on_change()
            a = shown[0]

            def step(t):
                shown[0] = a + (v - a) * t
                draw()
            if glide:
                animate(("slider", key), 180, step)  # click on the track: knob glides there
            else:
                gen[("slider", key)] = gen.get(("slider", key), 0) + 1  # dragging: follow exactly
                step(1)
        cv.bind("<Button-1>", lambda e: drag(e, True))
        cv.bind("<B1-Motion>", drag)
        cv.bind("<ButtonRelease-1>", lambda e: engine.save())

        def sync():
            shown[0] = float(cfg[key])
            val.config(text=f"{cfg[key]} {unit}")
            draw()
        slider_sync[key] = sync
        cv.bind("<Configure>", lambda e: draw())  # the window was resized: stretch the track
        draw()

    def dropdown(parent, title_):
        hdr = tk.Label(parent, text="\u25b8  " + title_, font=F_B, bg=PANEL, fg=MUTED, cursor="hand2")
        hdr.pack(anchor="w", pady=(px(10), 0))
        holder = tk.Frame(parent, bg=PANEL, height=1)
        holder.pack_propagate(False)  # we animate its height to slide the contents open
        inner = tk.Frame(holder, bg=PANEL)
        inner.pack(fill="x")
        is_open = [False]
        hover_fg(hdr, MUTED, TEXT, lambda: is_open[0])

        def flip(_=None):
            is_open[0] = not is_open[0]
            hdr.config(text=("\u25be  " if is_open[0] else "\u25b8  ") + title_, fg=TEXT)
            if is_open[0] and not holder.winfo_ismapped():
                holder.config(height=1)
                holder.pack(fill="x", after=hdr)
            root.update_idletasks()
            h0, h1 = holder.winfo_height(), inner.winfo_reqheight() if is_open[0] else 1

            def done():
                if not is_open[0]:
                    holder.pack_forget()
            animate(("dropdown", title_), 240, lambda t: holder.config(height=max(1, int(h0 + (h1 - h0) * t))),
                    done)
        hdr.bind("<Button-1>", flip)
        return inner

    def note(parent, text):
        tk.Label(parent, text=text, font=F_S, bg=BG, fg=MUTED, justify="left",
                 wraplength=px(COL - 8)).pack(anchor="w", pady=(0, px(8)))

    # -- Combat page
    cp = add_tab("Combat", "\u2694", "RUN \u00b7 CLICK \u00b7 DASH")
    left, right = columns(cp)
    setting(left, "Light mode", "For the smoothest game: stops every screen check (stamina bar, skip moves "
            "on cooldown, stat check, gank alert, reading the hotbar). Auto-run, the auto-clicker, hold dash, "
            "keybinds, back to your style and anti-AFK keep working.", "light_mode")
    c = setting(left, "Auto-run", "Hold W and it double-taps for you, so you start running. "
                "Double-tapping W yourself still works.", "autorun")
    timing = dropdown(c, "Double-tap timing")
    slider(timing, "Hold before it runs", "ms", "run_hold")
    slider(timing, "Time until second press", "ms", "tap_gap")
    setting(left, "Only in Roblox", "Ignore everything unless the Roblox window is focused. Turn off "
            "only if your game isn't detected.", "only_roblox")
    c = setting(right, "Auto-clicker", "Hold M1 to keep attacking. A single click sends a quick burst, "
                "so laggy clicks still land.", "autoclick")
    slider(c, "Clicks per second", "", "cps")
    slider(c, "Clicks per single click", "", "burst")
    toggle_row(c, "Hold dash", "While you hold Q it presses Q over and over at the speed above.", "q_click")

    # -- Skills page
    kp_ = add_tab("Skills", "\u26a1", "BACK TO YOUR STYLE")
    left, right = columns(kp_)
    c = card(left)
    toggle_row(c, "Back to your style", "After a skill it switches back to your style slot.",
               "style_return", first=True)
    toggle_row(c, "Skip moves on cooldown", "Their key does nothing, so you stay in your style.", "skip_cd")
    toggle_row(c, "Auto use", "One key press switches to the skill and clicks it for you.", "auto_use")
    c = card(left)
    srow = tk.Frame(c, bg=PANEL)
    srow.pack(fill="x")
    tk.Label(srow, text="Your style is on key", font=F_H, bg=PANEL, fg=TEXT).pack(side="left")
    step_box = tk.Frame(srow, bg=BG)
    step_box.pack(side="right")

    def bump(n):
        i = (DIGITS.index(cfg["style_slot"]) + n) % 10
        cfg["style_slot"] = DIGITS[i]
        engine.save()
        style_lbl.config(text=cfg["style_slot"])
        animate("style", 400, lambda t: style_lbl.config(fg=mix(GREEN, ACCENT, t)))
        refresh_skills()
    for txt, n in (("\u2212", -1), (None, 0), ("+", 1)):
        if txt is None:
            style_lbl = tk.Label(step_box, text=cfg["style_slot"], font=(F + " Semibold", 12), bg=BG,
                                 fg=ACCENT, width=3)
            style_lbl.pack(side="left")
            continue
        b = tk.Label(step_box, text=txt, font=(F + " Semibold", 12), bg=BG, fg=MUTED, cursor="hand2",
                     padx=px(8))
        b.pack(side="left")
        b.bind("<Button-1>", lambda e, n=n: bump(n))
        hover_fg(b, MUTED, TEXT)
    c = card(left)
    tk.Label(c, text="Timing", font=F_H, bg=PANEL, fg=TEXT).pack(anchor="w")
    slider(c, "Auto use: click after", "ms", "use_delay")
    slider(c, "Go back to the style after", "ms", "return_delay")
    note(left, "Turn off the game's own auto use, or you'll attack twice with every skill. If a skill gets "
         "cut short, raise the second time.")

    c = card(right)
    top = tk.Frame(c, bg=PANEL)
    top.pack(fill="x", pady=(0, px(6)))
    tk.Label(top, text="Your slots", font=F_H, bg=PANEL, fg=TEXT).pack(side="left")
    tk.Label(top, text="On", font=F_S, bg=PANEL, fg=MUTED).pack(side="right", padx=(0, px(10)))
    skill_rows = {}

    def slot_on(d):
        return d not in cfg["slots_off"]

    def set_slot(d, on):
        cfg["slots_off"] = [x for x in DIGITS if (x in cfg["slots_off"] and x != d) or (x == d and not on)]

    for d in DIGITS:
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=px(3))
        badge = tk.Label(row, text=d, font=(F + " Semibold", 10), bg=BG, fg=ACCENT, width=3, pady=px(3))
        badge.pack(side="left")
        state = tk.Label(row, text="\u25cf", font=(F, 7), bg=PANEL, fg=FAINT)
        state.pack(side="left", padx=(px(8), px(4)))
        nm = tk.Label(row, text="", font=F_B, bg=PANEL, fg=TEXT, anchor="w")
        nm.pack(side="left")
        right_part = tk.Frame(row, bg=PANEL)
        right_part.pack(side="right")
        sw = toggle(right_part, get=lambda d=d: slot_on(d), put=lambda v, d=d: set_slot(d, v))
        style_tag = tk.Label(right_part, text="Style", font=F_B, bg=PANEL, fg=ACCENT, padx=px(8))
        skill_rows[d] = {"name": nm, "state": state, "sw": sw, "style": style_tag, "badge": badge}

    def refresh_skills():
        seen = bool(engine.slots)
        for d, r in skill_rows.items():
            s = engine.slots.get(d)
            style = d == cfg["style_slot"]
            r["name"].config(text=(s["name"] or f"Slot {d}") if s else ("Empty" if seen else f"Slot {d}"),
                             fg=TEXT if s else MUTED)
            col = {"ready": GREEN, "equipped": AMBER, "cooldown": RED}.get(s["state"]) if s else FAINT
            r["state"].config(fg=col)
            if style:
                r["sw"].pack_forget()
                r["style"].pack(side="right")
            else:
                r["style"].pack_forget()
                r["sw"].pack(side="right")
            r["badge"].config(bg=mix(BG, ACCENT, 0.18) if style else BG)
    note(right, "Open Roblox and your hotbar shows up here by itself. A switched-off slot does nothing, so "
         "you keep what you have.")

    # -- Keybinds page
    kp = add_tab("Keybinds", "\u2328", "ANY KEY \u00b7 ANY SLOT")
    tk.Label(kp, text="Click a slot, then press the key you want to fire it.",
             font=F_B, bg=BG, fg=TEXT).pack(anchor="w")
    tk.Label(kp, text="Esc cancels  \u00b7  Backspace or right-click clears  \u00b7  "
             "Mouse side buttons work too", font=F_S, bg=BG, fg=MUTED).pack(anchor="w", pady=(px(2), px(12)))
    grid = tk.Frame(kp, bg=BG)
    grid.pack(fill="x")
    grid.columnconfigure(0, weight=1, uniform="c")
    grid.columnconfigure(1, weight=1, uniform="c")
    slots = {}

    def click_slot(d):
        engine.capture = None if engine.capture == d else d
        refresh_slots()

    def clear_slot(d):
        engine.capture = None
        engine.set_bind(d, None)
        refresh_slots()

    def flash(d):  # a bind was just set: the badge pops green and fades back
        badge = slots[d]["badge"]
        animate(("flash", d), 700, lambda t: badge.config(bg=mix(GREEN, BG, t), fg=mix(BG, ACCENT, t)))

    for i, d in enumerate(DIGITS):
        f = rounded(grid)
        f.config(cursor="hand2")
        f.grid(row=i % 5, column=i // 5, sticky="ew", padx=(0 if i < 5 else px(7), px(7) if i < 5 else 0),
               pady=(0, px(10)))
        badge = tk.Label(f, text=d, font=(F + " Semibold", 14), bg=BG, fg=ACCENT, width=2)
        badge.pack(side="left", padx=px(12), pady=px(10), ipady=px(2))
        col = tk.Frame(f, bg=PANEL)
        col.pack(side="left", fill="x", expand=True)
        sub = tk.Label(col, text=f"Slot {d}", font=F_S, bg=PANEL, fg=MUTED)
        sub.pack(anchor="w")
        name = tk.Label(col, text="", font=F_H, bg=PANEL, fg=TEXT)
        name.pack(anchor="w")
        parts = (f, col, sub, name)
        for wdg in parts + (badge,) + tuple(c for c, _ in f.corners):
            wdg.bind("<Button-1>", lambda e, d=d: click_slot(d))
            wdg.bind("<Button-3>", lambda e, d=d: clear_slot(d))
            wdg.bind("<Enter>", lambda e, f=f, p=parts: set_card_bg(f, p, True))
            wdg.bind("<Leave>", lambda e, f=f, p=parts: set_card_bg(f, p, False))
        slots[d] = {"name": name, "badge": badge, "sub": sub}

    def refresh_slots():
        for which, btn in key_btns.items():
            btn.config(text="Press a key\u2026" if engine.capture == which else cfg[which + "_name"])
        hot_lbl.config(text=f"{cfg['menu_name']} show / hide  \u00b7  {cfg['toggle_name']} auto features "
                       "on / off  \u00b7  X keeps it in the tray")
        for d, s in slots.items():
            b = cfg["binds"].get(d)
            sk = engine.slots.get(d)
            s["sub"].config(text=f"Slot {d}" + (f"  \u00b7  {sk['name']}" if sk and sk["name"] else ""))
            if engine.capture != d:
                s["badge"].config(bg=BG, fg=ACCENT)
                s["name"].config(text=b["name"] if b else "Not set", fg=TEXT if b else MUTED)
            else:
                s["name"].config(text="Press a key\u2026")

    clear_all = tk.Label(kp, text="Clear all", font=F_B, bg=BG, fg=MUTED, cursor="hand2")
    clear_all.pack(anchor="e")
    hover_fg(clear_all, MUTED, RED)

    def do_clear_all(_):
        engine.capture = None
        engine.cfg["binds"] = {}
        engine.rebuild()
        engine.save()
        refresh_slots()
    clear_all.bind("<Button-1>", do_clear_all)

    # -- On screen page
    op = add_tab("On screen", "\u25ce", "STAMINA \u00b7 DOT")
    left, right = columns(op)
    c = card(left)
    toggle_row(c, "Stamina bar", "Your stamina next to you. Drag it wherever you want; drag its corner to resize.", "stamina_bar",
               first=True)
    toggle_row(c, "Show the number", "Percent, under the bar.", "stam_num")
    toggle_row(c, "Lock in place", "Clicks go straight through it to the game.", "stam_lock")
    slider(c, "Width", "px", "stam_w")
    slider(c, "Height", "px", "stam_h")
    c = card(left)
    prev_row = tk.Frame(c, bg=PANEL)
    prev_row.pack(fill="x")
    PW, PH = px(22), px(96)
    preview = tk.Canvas(prev_row, width=PW + px(4), height=PH + px(4), bg=PANEL, highlightthickness=0)
    preview.pack(side="left")
    pv_txt = tk.Label(prev_row, text="", font=F_B, bg=PANEL, fg=TEXT, justify="left", wraplength=px(COL - 90))
    pv_txt.pack(side="left", padx=(px(14), 0))
    tk.Label(c, text="The light divider at 75% is where you start sweating. Below 20% the bar turns red.",
             font=F_S, bg=PANEL, fg=MUTED, justify="left", wraplength=px(COL - 34)).pack(anchor="w",
                                                                                   pady=(px(8), 0))
    c = setting(right, "On/off dot", "A small dot over Roblox: green when the auto features are on, red "
                "when they're off. It can't be clicked.", "dot")
    slider(c, "Left to right", "%", "dot_x")
    slider(c, "Top to bottom", "%", "dot_y")
    c = card(right)
    tk.Label(c, text="Stamina bar shows", font=F_H, bg=PANEL, fg=TEXT).pack(anchor="w", pady=(0, px(8)))
    toggle_row(c, "Only in combat", "Shows while the combat tag is up under your name.", "stam_combat", first=True)
    toggle_row(c, "Only in shift lock", "Shows while your mouse is locked in the middle (shift lock or "
               "first person).", "stam_shiftlock")

    # -- Stat check page
    stp = add_tab("Stat check", "\u2261", "YOUR GAINS")
    left, right = columns(stp)
    setting(left, "Auto stat check", "Open your stats menu in Roblox and Clam Macro saves a picture of "
            "it here. Each new one replaces the last.", "stat_check")

    def picture(parent, path, empty, max_h):
        """A saved screenshot with the time it was taken; returns a function that reloads it."""
        when = tk.Label(parent, text="", font=F_S, bg=BG, fg=MUTED)
        when.pack(anchor="w", pady=(0, px(6)))
        img = tk.Label(parent, bg=BG)
        img.pack(anchor="w")
        keep = [None]  # tk drops an image nobody holds

        def load():
            try:
                from PIL import Image, ImageTk
                im = Image.open(path)
                im.load()
            except (OSError, ImportError):
                when.config(text=empty)
                return
            k_ = min(px(COL) / im.width, px(max_h) / im.height, 1.5)
            im = im.resize((max(1, round(im.width * k_)), max(1, round(im.height * k_))), Image.LANCZOS)
            keep[0] = ImageTk.PhotoImage(im)
            img.config(image=keep[0])
            when.config(text="Taken " + time.strftime("%b %#d, %#I:%M %p", time.localtime(os.path.getmtime(path))))
        load()
        return load
    gc = card(left)
    gains_head = tk.Label(gc, text="", font=F_H, bg=PANEL, fg=TEXT, anchor="w", justify="left",
                          wraplength=px(COL - 34))
    gains_head.pack(fill="x")
    gains_lbl = tk.Label(gc, text="", font=F_B, bg=PANEL, fg=GREEN, justify="left", anchor="w",
                         wraplength=px(COL - 34))
    gains_lbl.pack(fill="x", pady=(px(6), 0))

    def load_gains():
        try:
            with open(STATS_JSON, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = None
        body_, col_ = "", GREEN
        if not d:
            head_ = "No stat checks yet."
        elif not d.get("read"):
            head_ = "Couldn't read the numbers on this one, so no gains."
        elif d.get("gains") is None:
            head_ = "First check saved: gains show from your next one."
        else:
            head_ = "Gains since " + time.strftime("%b %#d, %#I:%M %p", time.localtime(d["since"]))
            g = d["gains"]
            body_ = "\n".join(f"{k_}  {v:+,.2f}".rstrip("0").rstrip(".") for k_, v in g.items()) \
                or "No change since last check."
            col_ = GREEN if g and min(g.values()) > 0 else TEXT
        gains_head.config(text=head_)
        gains_lbl.config(text=body_, fg=col_)
        gains_lbl.pack(fill="x", pady=(px(6), 0)) if body_ else gains_lbl.pack_forget()
    load_gains()
    load_stats = picture(right, STATS_PATH, "No stats yet: open your stats menu in Roblox.", 440)

    # -- Ganks page
    gp = add_tab("Ganks", "\u2620", "CAUGHT IN COMBAT")
    left, right = columns(gp)
    c = setting(left, "Gank alert", "While on, getting put in combat after you've been AFK takes a "
                "screenshot and shows a notification. Normal fights don't count. Roblox must be in front.",
                "gank_alert")
    slider(c, "Counts as AFK after", "s", "gank_afk")
    c = setting(left, "Send to Discord", "Posts the screenshot to your server and pings you.", "gank_discord")

    def field(label, key, show=""):
        tk.Label(c, text=label, font=F_S, bg=PANEL, fg=TEXT, justify="left",
                 wraplength=px(COL - 34)).pack(anchor="w", pady=(px(10), px(3)))
        var = tk.StringVar(value=cfg[key])
        tk.Entry(c, textvariable=var, font=F_S, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat",
                 show=show).pack(fill="x", ipady=px(5))

        def save(*_):
            cfg[key] = var.get().strip()
            engine.save()
        var.trace_add("write", save)
    field("Webhook link", "webhook_url", show="\u2022")  # hidden: anyone with it can post to the channel
    field("Your Discord ID (turn on Developer Mode, right-click your name, Copy User ID)", "discord_id")
    trow = tk.Frame(c, bg=PANEL)
    trow.pack(fill="x", pady=(px(12), 0))
    test_btn = tk.Label(trow, text="Send test", font=F_B, bg=BG, fg=ACCENT, cursor="hand2",
                        padx=px(12), pady=px(4))
    test_btn.pack(side="left")
    hook_lbl = tk.Label(trow, text="", font=F_S, bg=PANEL, fg=MUTED)
    hook_lbl.pack(side="left", padx=(px(10), 0))

    def send_test(_):
        hook_lbl.config(text="Sending\u2026", fg=MUTED)
        threading.Thread(target=webhook_job, args=(engine, cfg["webhook_url"], cfg["discord_id"], None,
                                                   "test from Clam Macro: gank alerts will ping you here."),
                         daemon=True).start()
    test_btn.bind("<Button-1>", send_test)
    load_gank = picture(right, GANK_PATH, "No ganks yet.", 300)

    # -- More page
    ap = add_tab("More", "\u2699", "ANTI-AFK \u00b7 HOTKEYS")
    left, right = columns(ap)
    key_btns = {}  # capture id -> its key button: "afk", "menu", "toggle"

    def key_row(parent, label, which):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=(px(12), 0))
        tk.Label(row, text=label, font=F_B, bg=PANEL, fg=TEXT).pack(side="left")
        btn = tk.Label(row, text="", font=F_B, bg=BG, fg=ACCENT, cursor="hand2", padx=px(12), pady=px(4))
        btn.pack(side="right")
        btn.bind("<Button-1>", lambda e: click_slot(which))
        key_btns[which] = btn
    c = setting(left, "Anti-AFK", "Stops the 20-minute idle kick. After 14 minutes with no input in Roblox "
                "it taps a key. If you're tabbed out, it waits until you stop typing for 3 s, flicks "
                "Roblox up for a split second, then puts your window back.", "anti_afk")
    key_row(c, "Key it taps", "afk")
    c = card(right)
    tk.Label(c, text="Hotkeys", font=F_H, bg=PANEL, fg=TEXT).pack(anchor="w")
    tk.Label(c, text="Click a key, then press the new one. They work anywhere, even with Roblox "
             "in the background.", font=F_S, bg=PANEL, fg=MUTED, justify="left",
             wraplength=px(COL - 34)).pack(anchor="w", pady=(px(4), 0))
    key_row(c, "Show / hide menu", "menu")
    key_row(c, "Auto features on / off", "toggle")

    # -- Look page: themes and your own pictures
    lk = add_tab("Look", "\u25d0", "THEMES \u00b7 BACKGROUNDS")
    left, right = columns(lk)
    c = card(left)
    tk.Label(c, text="Theme", font=F_H, bg=PANEL, fg=TEXT).pack(anchor="w")
    tk.Label(c, text="Click one: Clam Macro restarts in it. Your settings stay.", font=F_S, bg=PANEL,
             fg=MUTED, justify="left", wraplength=px(COL - 34)).pack(anchor="w", pady=(px(4), px(8)))

    def pick_theme(name):
        if name == cfg["theme"]:
            return
        cfg["theme"] = name
        engine.save()
        restart_updated()  # the new copy waits for this one to close, then opens in the new theme
        quit_app()

    for name, t in THEMES.items():
        row = tk.Frame(c, bg=PANEL, cursor="hand2")
        row.pack(fill="x", pady=px(3))
        sw = tk.Canvas(row, width=px(62), height=px(24), bg=PANEL, highlightthickness=0, cursor="hand2")
        sw.pack(side="left")
        for i, col in enumerate((t["SIDE_TOP"], t["PANEL"], t["ACCENT"])):
            sw.create_oval(px(2 + i * 19), px(2), px(22 + i * 19), px(22), fill=col, outline=t["BORDER"])
        lbl = tk.Label(row, text=name, font=F_B, bg=PANEL, fg=TEXT, cursor="hand2")
        lbl.pack(side="left", padx=(px(10), 0))
        if name == cfg["theme"]:
            tk.Label(row, text="In use", font=F_S, bg=PANEL, fg=ACCENT).pack(side="right")
        for wdg in (row, sw, lbl):
            wdg.bind("<Button-1>", lambda e, n=name: pick_theme(n))

    def picture_card(parent, title_, desc, key, path, after):
        c = card(parent)
        tk.Label(c, text=title_, font=F_H, bg=PANEL, fg=TEXT).pack(anchor="w")
        tk.Label(c, text=desc, font=F_S, bg=PANEL, fg=MUTED, justify="left",
                 wraplength=px(COL - 34)).pack(anchor="w", pady=(px(4), 0))
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(px(12), 0))
        msg = tk.Label(row, text="", font=F_S, bg=PANEL, fg=MUTED)

        def choose(_):
            from tkinter import filedialog
            src = filedialog.askopenfilename(parent=root, title=title_, filetypes=[
                ("Pictures", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"), ("All files", "*.*")])
            if not src:
                return
            try:
                save_picture(src, path)
            except (OSError, ValueError) as ex:
                msg.config(text=f"Couldn't open that picture ({type(ex).__name__})", fg=RED)
                return
            cfg[key] = True
            engine.save()
            msg.config(text="Set", fg=GREEN)
            after()

        def remove(_):
            cfg[key] = False
            engine.save()
            msg.config(text="Removed", fg=MUTED)
            after()
        for text, fn in (("Choose picture", choose), ("Remove", remove)):
            b = tk.Label(row, text=text, font=F_B, bg=BG, fg=ACCENT, cursor="hand2", padx=px(12), pady=px(4))
            b.pack(side="left", padx=(0, px(8)))
            b.bind("<Button-1>", fn)
        msg.pack(side="left", padx=(px(4), 0))
    picture_card(right, "Menu background", "Your own picture behind the side menu, darkened a little so "
                 "the menu stays easy to read.", "ui_bg", UI_BG, lambda: draw_bg(side_h[0] or side.winfo_height()))
    picture_card(right, "Stamina bar background", "Your own picture inside the on-screen stamina bar, "
                 "behind the stamina fill.", "stam_bg", STAM_BG,
                 lambda: (stam_pics.clear(), stam_state.__setitem__(0, None)))

    # -- sidebar: gradient, rising bubbles, logo, nav with a gliding highlight, macro switch, status
    side.create_image(px(22), px(24), image=images["logo"], anchor="nw", tags="fixed")
    side.create_text(px(22) + px(64), px(36), text="CLAM", font=(F + " Black", 19), fill=TEXT, anchor="w",
                     tags="fixed")
    side.create_text(px(22) + px(66), px(62), text="M A C R O", font=(F + " Semibold", 8), fill=ACCENT,
                     anchor="w", tags="fixed")
    NAV0, NAVH = px(112), px(38)
    order = list(tabs)

    def rrect(x0, y0, x1, y1, r, **kw):
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
               x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return side.create_polygon(pts, smooth=True, **kw)
    hl = rrect(px(12), 0, SIDE - px(12), NAVH - px(4), px(10), fill=NAVHL, outline="")
    hlbar = side.create_rectangle(px(12), px(8), px(15), NAVH - px(12), fill=ACCENT, outline="")
    hl_y, first_show = [0.0], [True]
    nav = {}
    for i, name in enumerate(order):
        y = NAV0 + i * NAVH + (NAVH - px(4)) // 2
        tg = f"nav{i}"
        ic = side.create_text(px(32), y, text=tabs[name][1], font=("Segoe UI Symbol", 12), fill=MUTED, tags=tg)
        tx = side.create_text(px(58), y, text=name, font=F_B, fill=MUTED, anchor="w", tags=tg)
        hit = side.create_rectangle(px(12), y - NAVH // 2 + px(2), SIDE - px(12), y + NAVH // 2 - px(2),
                                    fill="", outline="", tags=tg)
        nav[name] = (ic, tx, hit)
        side.tag_bind(tg, "<Button-1>", lambda e, n=name: show(n))
        side.tag_bind(tg, "<Enter>", lambda e, n=name: [side.itemconfig(x, fill=TEXT) for x in nav[n][:2]])
        side.tag_bind(tg, "<Leave>", lambda e, n=name: [side.itemconfig(x, fill=TEXT if current[0] == n else MUTED)
                                                        for x in nav[n][:2]])
        side.config(cursor="")
        side.tag_bind(tg, "<Enter>", lambda e: side.config(cursor="hand2"), add="+")
        side.tag_bind(tg, "<Leave>", lambda e: side.config(cursor=""), add="+")

    def show(name):
        current[0] = name
        page, _ = tabs[name]
        page.tkraise()
        for n, (ic, tx, _) in nav.items():
            side.itemconfig(ic, fill=ACCENT if n == name else MUTED)
            side.itemconfig(tx, fill=TEXT if n == name else MUTED)
        title.config(text=name.upper())
        subtitle.config(text=SUBS[name])
        animate("title", 260, lambda t: (title.config(fg=mix(BG, TEXT, t)), subtitle.config(fg=mix(BG, ACCENT, t))))
        y1, y0 = NAV0 + order.index(name) * NAVH, hl_y[0]

        def step(t):  # the highlight glides to the new item
            y = y0 + (y1 - y0) * t
            side.move(hl, 0, y - hl_y[0])
            side.move(hlbar, 0, y - hl_y[0])
            hl_y[0] = y
        if first_show[0]:
            first_show[0] = False
            step(1)
        else:
            animate("nav", 260, step)
        if name == "Skills":
            refresh_skills()

    # bottom of the sidebar: auto features switch, status, version / update
    side_bottom = []

    def place_bottom(h):
        side.delete("bottom")
        y = h - px(118)
        side.create_line(px(18), y, SIDE - px(18), y, fill=BORDER, tags="bottom")
        side.create_text(px(20), y + px(22), text="Auto features", font=F_B, fill=TEXT, anchor="w", tags="bottom")
        side_bottom[:] = [
            side.create_image(SIDE - px(20), y + px(22), image=images[f"toggle_{TOGGLE_LAST if engine.enabled else 0}"],
                              anchor="e", tags=("bottom", "mswitch")),
            side.create_text(px(20), y + px(44), text="", font=(F, 8), fill=MUTED, anchor="w", tags="bottom"),
            side.create_text(px(20), y + px(66), text="\u25cf", font=F_B, fill=MUTED, anchor="w", tags="bottom"),
            side.create_text(px(34), y + px(66), text="", font=(F, 8), fill=MUTED, anchor="w", tags="bottom",
                             width=SIDE - px(46)),
            side.create_text(px(20), y + px(94), text=f"v{VERSION}", font=(F, 8), fill=MUTED, anchor="w",
                             tags=("bottom", "upd"), width=SIDE - px(30)),
        ]
        side.tag_bind("mswitch", "<Button-1>", lambda e: engine.toggle_enabled())
        side.tag_bind("mswitch", "<Enter>", lambda e: side.config(cursor="hand2"))
        side.tag_bind("mswitch", "<Leave>", lambda e: side.config(cursor=""))
        side.tag_bind("upd", "<Button-1>", upd_click)
        side.tag_bind("upd", "<Enter>", lambda e: (side.itemconfig(side_bottom[4], fill=TEXT), side.config(
            cursor="hand2")) if upd_click_ok[0] else None)
        side.tag_bind("upd", "<Leave>", lambda e: (side.itemconfig(side_bottom[4], fill=upd_col[0]),
                                                    side.config(cursor="")))
        side.itemconfig(side_bottom[4], text=upd_text[0], fill=upd_col[0])

    bubbles = []

    def draw_bg(h):
        side.delete("bg")
        pic = None
        if cfg["ui_bg"] and os.path.exists(UI_BG):
            try:
                pic = ImageTk.PhotoImage(cover(UI_BG, SIDE, h, dim=0.5))  # darkened so the menu stays readable
            except (OSError, ValueError):
                pic = None
        root.side_pic = pic  # Tk forgets images Python lets go of
        if pic:
            side.create_image(0, 0, image=pic, anchor="nw", tags="bg")
        else:
            for y in range(0, h, 2):
                side.create_rectangle(0, y, SIDE, y + 2, fill=mix(SIDE_TOP, SIDE_BOT, y / max(1, h)), outline="",
                                      tags="bg")
        side.create_line(SIDE - 1, 0, SIDE - 1, h, fill=BORDER, tags="bg")
        side.tag_lower("bg")
        side.delete("bubble")
        bubbles.clear()
        for _ in range(14):
            r = random.uniform(px(2), px(6))
            b = {"x": random.uniform(px(10), SIDE - px(10)), "y": random.uniform(0, h), "r": r,
                 "v": random.uniform(0.25, 0.7) * S, "ph": random.uniform(0, 6.3)}
            b["id"] = side.create_oval(0, 0, 0, 0, outline=mix(BUBBLE, BG, 0.2), width=1, tags="bubble")
            bubbles.append(b)
        side.tag_lower("bubble")  # behind the nav and logo, just above the gradient
        side.tag_lower("bg")
        place_bottom(h)

    def move_bubbles(h, now):
        for b in bubbles:
            b["y"] -= b["v"]
            if b["y"] < -px(10):
                b["y"], b["x"] = h + px(10), random.uniform(px(10), SIDE - px(10))
            x = b["x"] + math.sin(now * 1.3 + b["ph"]) * px(4)
            side.coords(b["id"], x - b["r"], b["y"] - b["r"], x + b["r"], b["y"] + b["r"])

    def draw_wave(now):
        wave.delete("all")
        w_ = wave.winfo_width()
        pts = []
        for i in range(0, w_ + 8, 8):
            pts += [i, px(3) + math.sin(i / px(28) + now * 2.2) * px(2)]
        if len(pts) >= 4:
            wave.create_line(*pts, fill=mix(ACCENT, BG, 0.55), width=max(1, px(1.5)), smooth=True)

    # -- overlays: the on/off dot and the stamina bar
    KEY = "#010203"  # colour made see-through

    def overlay(clicks_through=True):
        win = tk.Toplevel(root, bg=KEY)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-transparentcolor", KEY)
        cv = tk.Canvas(win, bg=KEY, highlightthickness=0)
        cv.pack(fill="both", expand=True)
        win.update_idletasks()
        hwnd = user32.GetParent(win.winfo_id())
        # layered (+ transparent: clicks go through) + tool window (no taskbar) + never takes focus
        user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | 0x80000 | 0x80 | 0x8000000
                              | (0x20 if clicks_through else 0))
        win.withdraw()
        return win, cv, hwnd

    DOT = px(12)
    dotwin, dcv, dot_hwnd = overlay()
    dcv.config(width=DOT, height=DOT)
    oval = dcv.create_oval(1, 1, DOT - 1, DOT - 1, fill=GREEN, outline="#000000")
    dot_state = [None]  # (x, y, colour) currently shown, None = hidden
    stamwin, scv, stam_hwnd = overlay(clicks_through=False)
    stam_state = [None]

    def game_or_us():
        """The Roblox client rect when Roblox or one of our windows is in front (so things stay placeable)."""
        rbx = find_roblox()
        fg = user32.GetForegroundWindow()
        if rbx and fg in (rbx, mine(), stam_hwnd):
            return client_rect(rbx)
        return None

    def update_dot(rect):
        if not (rect and cfg["dot"]):
            if dot_state[0]:
                dotwin.withdraw()
                dot_state[0] = None
            return
        x, y = dot_pos(rect, cfg["dot_x"], cfg["dot_y"], DOT)
        state = (x, y, GREEN if engine.enabled else RED)
        if state != dot_state[0]:
            if not dot_state[0]:
                dotwin.deiconify()
                dotwin.attributes("-topmost", True)
            dotwin.geometry(f"+{x}+{y}")
            dcv.itemconfig(oval, fill=state[2])
            dot_state[0] = state

    stam_pics = {}

    def stam_pic(bw, bh):
        """The user's stamina bar picture at this size (made once per size), or None."""
        if not (cfg["stam_bg"] and os.path.exists(STAM_BG)):
            return None
        if (bw, bh) not in stam_pics:
            try:
                stam_pics[(bw, bh)] = cover(STAM_BG, bw * 3, bh * 3)
            except (OSError, ValueError):
                return None
        return stam_pics[(bw, bh)]

    def draw_stam_bar(cv, x, y, bw, bh, pct):
        img = ImageTk.PhotoImage(stamina_image(bw, bh, pct, stam_pic(bw, bh)))
        cv.stam_img = img  # Tk forgets images Python lets go of (one per canvas: preview and overlay)
        cv.create_image(x, y, image=img, anchor="nw")

    stam_shown = [None]  # what the bar shows: eases toward the real value instead of jumping

    def eased_stamina():
        real = engine.stamina
        if real is None or stam_shown[0] is None:
            stam_shown[0] = real
        else:
            d = real - stam_shown[0]
            stam_shown[0] = real if abs(d) < 0.15 else stam_shown[0] + d * 0.22
        return stam_shown[0]

    def stam_wanted(rect):
        """Shown, unless "only in combat" / "only in shift lock" say no (with the menu open it always shows,
        so it can be placed)."""
        if user32.GetForegroundWindow() in (mine(), stam_hwnd) or dragging[0] or resizing[0]:
            return True
        return ((not cfg["stam_combat"] or engine.fighting)
                and (not cfg["stam_shiftlock"] or cursor_locked(rect)))

    def update_stam(rect):
        pct = eased_stamina()
        if not (rect and cfg["stamina_bar"] and pct is not None and stam_wanted(rect)):
            if stam_state[0]:
                stamwin.withdraw()
                stam_state[0] = None
            return
        k_ = max(0.7, min(1.6, cfg["stam_w"] / 14))  # the number grows with the bar's width
        bw, bh = px(cfg["stam_w"]), px(cfg["stam_h"])
        ww, wh = bw + px(12), bh + px(12) + (px(22 * k_) if cfg["stam_num"] else 0)
        if dragging[0]:
            x, y = stam_state[0][0], stam_state[0][1]
        elif resizing[0]:
            x, y = resizing[0][4:6]  # the top-left stays put while the corner is dragged
        else:
            x = rect[0] + round((rect[2] - ww) * cfg["stam_x"] / 100)
            y = rect[1] + round((rect[3] - wh) * cfg["stam_y"] / 100)
        state = (x, y, ww, wh, round(pct, 1), cfg["stam_num"], cfg["stam_lock"], cfg["stam_bg"])
        if state == stam_state[0]:
            return
        if not stam_state[0]:
            stamwin.deiconify()
            stamwin.attributes("-topmost", True)
        if not stam_state[0] or stam_state[0][6] != cfg["stam_lock"]:
            ex = user32.GetWindowLongW(stam_hwnd, -20)
            user32.SetWindowLongW(stam_hwnd, -20, (ex | 0x20) if cfg["stam_lock"] else (ex & ~0x20))
        stamwin.geometry(f"{ww}x{wh}+{x}+{y}")
        scv.config(cursor="" if cfg["stam_lock"] else "fleur")
        scv.delete("all")
        draw_stam_bar(scv, px(6), px(6), bw, bh, pct)
        if not cfg["stam_lock"]:  # resize grip: drag the bottom-right corner
            gx, gy = px(6) + bw + px(4), px(6) + bh + px(4)
            for i in (3, 6, 9):
                scv.create_line(gx - px(i), gy, gx, gy - px(i), fill="#dff3ff")
        if cfg["stam_num"]:
            ty = px(6) + bh + px(13 * k_)
            fnt = (F + " Semibold", max(7, round(10 * k_)))
            scv.create_text(ww // 2 + 1, ty + 1, text=str(round(pct)), font=fnt, fill="#000000")
            scv.create_text(ww // 2, ty, text=str(round(pct)), font=fnt, fill="#ffffff")
        stam_state[0] = state

    dragging, grab_off, resizing = [False], [0, 0], [None]

    def stam_press(e):
        if cfg["stam_lock"] or not stam_state[0]:
            return
        gx, gy = px(6) + px(cfg["stam_w"]) + px(4), px(6) + px(cfg["stam_h"]) + px(4)
        if abs(e.x - gx) <= px(12) and abs(e.y - gy) <= px(12):
            resizing[0] = (e.x_root, e.y_root, cfg["stam_w"], cfg["stam_h"]) + tuple(stam_state[0][:2])
            return
        dragging[0] = True
        grab_off[:] = [e.x_root - stam_state[0][0], e.y_root - stam_state[0][1]]

    def stam_move(e):
        if resizing[0]:
            x0, y0, w0, h0 = resizing[0][:4]
            for key, v in (("stam_w", w0 + (e.x_root - x0) / S), ("stam_h", h0 + (e.y_root - y0) / S)):
                lo, hi = LIMITS[key]
                cfg[key] = min(hi, max(lo, round(v)))
                slider_sync[key]()
            return  # update_stam redraws it at the new size on the next tick
        if dragging[0] and stam_state[0]:
            x, y = e.x_root - grab_off[0], e.y_root - grab_off[1]
            stam_state[0] = (x, y) + stam_state[0][2:]
            stamwin.geometry(f"+{x}+{y}")

    def stam_release(_):
        if resizing[0]:  # keep the top-left where it is: save the spot for the new size too
            resizing[0] = None
        elif not dragging[0]:
            return
        dragging[0] = False
        rect = client_rect(find_roblox())
        if rect and stam_state[0]:
            x, y, ww, wh = stam_state[0][:4]
            cfg["stam_x"] = min(100, max(0, round((x - rect[0]) * 100 / max(1, rect[2] - ww))))
            cfg["stam_y"] = min(100, max(0, round((y - rect[1]) * 100 / max(1, rect[3] - wh))))
            engine.save()
        stam_state[0] = None  # redraw at the saved spot
    def stam_hover(e):
        if cfg["stam_lock"]:
            return
        gx, gy = px(6) + px(cfg["stam_w"]) + px(4), px(6) + px(cfg["stam_h"]) + px(4)
        scv.config(cursor="size_nw_se" if abs(e.x - gx) <= px(12) and abs(e.y - gy) <= px(12) else "fleur")
    scv.bind("<Motion>", stam_hover)
    scv.bind("<ButtonPress-1>", stam_press)
    scv.bind("<B1-Motion>", stam_move)
    scv.bind("<ButtonRelease-1>", stam_release)

    def update_preview():
        pct = stam_shown[0] if stam_shown[0] is not None else engine.stamina
        preview.delete("all")
        draw_stam_bar(preview, px(4), px(2), PW - px(6), PH, pct or 0)
        if pct is None:
            pv_txt.config(text="Open Roblox to see your stamina here.", fg=MUTED)
        else:
            pv_txt.config(text=f"It sees your bar: {engine.stamina}% stamina.", fg=TEXT)

    # -- show / hide / quit
    came_from = [None]  # window F5 opened the menu from, to return to on hide
    told = [False]      # tray balloon shown once per launch

    def mine():
        return user32.GetParent(root.winfo_id())

    def hide(back_to_game):
        if back_to_game:  # hand focus back ourselves rather than leave it to Windows
            back = came_from[0] if came_from[0] and user32.IsWindow(came_from[0]) \
                else user32.FindWindowW(None, "Roblox")
            if back:
                bring_to_front(back)
        fade(0.0, root.withdraw)  # off screen and off the taskbar; hooks keep running

    def show_menu(fg=None):
        if fg and fg != mine():
            came_from[0] = fg
        if root.state() != "normal":
            root.attributes("-alpha", 0.0)
            root.deiconify()
        bring_to_front(mine())
        root.focus_force()
        fade(1.0)

    def quit_app():
        engine.release_all()
        if tray:
            tray.remove()
        root.destroy()

    def on_close():
        if not (tray and tray.ok):  # no tray icon to come back from: really quit
            quit_app()
            return
        hide(False)
        if not told[0]:
            told[0] = True
            tray.balloon("Still running in the tray, so your keybinds keep working. "
                         f"{cfg['menu_name']} opens it again. Right-click the tray icon to quit.")

    # -- updates: the version line is the button; network work runs on a thread, results come back via upd_q
    upd_q, offer, busy = queue.Queue(), [None], [False]
    upd_col, upd_text, upd_click_ok = [MUTED], [f"v{VERSION}"], [False]

    def upd_show(text, col=MUTED, clickable=True):
        upd_col[0], upd_text[0], upd_click_ok[0] = col, f"v{VERSION}  \u00b7  {text}", clickable
        if side_bottom:
            side.itemconfig(side_bottom[4], text=upd_text[0], fill=col)

    def upd_work(fn, *args):
        busy[0] = True

        def run():
            try:
                upd_q.put((fn.__name__, fn(*args)))
            except Exception as ex:  # no internet, GitHub down, bad download...
                log(traceback.format_exc())
                upd_q.put(("error", ex))
        threading.Thread(target=run, daemon=True).start()

    def upd_click(_=None):
        if busy[0] or not (REPO and FROZEN):
            return
        if offer[0]:
            upd_show(f"Downloading v{offer[0][0]}\u2026", ACCENT, False)
            upd_work(install_update, offer[0][1])
        else:
            upd_show("Checking\u2026", MUTED, False)
            upd_work(latest_release)

    def upd_result(kind, val, quiet=False):
        busy[0] = False
        if kind == "latest_release":
            if val and version_tuple(val[0]) > version_tuple(VERSION):
                offer[0] = val
                upd_show(f"Update to v{val[0]} - click to install", GREEN)
            elif not quiet:
                upd_show("Up to date")
            else:
                upd_show("Check for updates")
        elif kind == "install_update":
            upd_show("Restarting\u2026", GREEN, False)
            restart_updated()
            quit_app()
        elif not quiet:
            upd_show(("Update failed" if offer[0] else "Couldn't check for updates")
                     + f" ({why_failed(val)})", RED)
        else:
            upd_show("Check for updates")

    if REPO and FROZEN:
        upd_show("Checking\u2026", MUTED, False)
        upd_work(latest_release)  # quiet check at start
        startup_check = [True]
    else:
        startup_check = [False]
        upd_text[0] = f"v{VERSION}" + ("" if FROZEN else "  \u00b7  updates work in the .exe")

    last_skills = [0.0]
    side_h = [0]

    def tick():
        while True:
            try:
                kind, val = upd_q.get_nowait()
            except queue.Empty:
                break
            upd_result(kind, val, quiet=startup_check[0])
            startup_check[0] = False
        while True:
            try:
                d, b = engine.captured.get_nowait()
            except queue.Empty:
                break
            if d in key_btns:  # Esc / Backspace / a mouse button keep the old key
                other = {"menu": "toggle", "toggle": "menu"}.get(d)
                vk = int(b["src"][1:]) if b and b["src"].startswith("k") else None
                if vk and not (other and vk == cfg[other + "_vk"]):  # two hotkeys can't share a key
                    cfg.update({d + "_vk": vk, d + "_name": b["name"]})
                    engine.save()
                    if tray:
                        tray.update()
            elif b is not False:
                engine.set_bind(d, b)
            refresh_slots()
            if b and d not in key_btns:
                flash(d)
        while True:  # F5, tray clicks, second launches, screen events
            try:
                kind, fg = engine.ui_events.get_nowait()
            except queue.Empty:
                break
            if kind == "stats":
                load_stats()
                load_gains()
                continue
            if kind == "gank":
                load_gank()
                continue
            if kind == "slots":
                refresh_skills()
                refresh_slots()
                continue
            if kind == "webhook":
                hook_lbl.config(text=fg, fg=RED if "failed" in fg else GREEN)
                continue
            if kind == "quit":
                quit_app()
                return
            # F5 hides only if the menu is on screen with focus (a minimized window can stay "active")
            if kind == "f5" and fg == mine() and root.state() == "normal":
                hide(True)
            else:
                show_menu(fg)

        now = time.perf_counter()
        mono = time.monotonic()
        slow, fast = (math.sin(now * 3) + 1) / 2, (math.sin(now * 8) + 1) / 2
        rect = game_or_us()
        update_dot(rect)
        update_stam(rect)
        if root.state() == "normal":  # only animate what can be seen
            h = side.winfo_height()
            if h != side_h[0] and h > 1:
                side_h[0] = h
                draw_bg(h)
            move_bubbles(h, now)
            draw_wave(now)
            if engine.capture in slots:  # the slot waiting for a key pulses
                s = slots[engine.capture]
                s["badge"].config(bg=mix(BG, ACCENT, 0.12 + 0.3 * fast), fg=ACCENT)
                s["name"].config(fg=mix(MUTED, ACCENT, fast))
            if current[0] == "Skills" and now - last_skills[0] > 0.2:
                last_skills[0] = now
                refresh_skills()
            if current[0] == "On screen":
                update_preview()

            mark, col, pulse = "\u25cf", MUTED, None
            if engine.hook_error:
                text, col = "Input hook failed - try Run as administrator", RED
            elif not engine.enabled:
                text, col = "Auto features off (keybinds still on)", RED
            elif engine.capture is not None:
                text, col, pulse = "Listening for a key\u2026", ACCENT, fast
            elif engine.chat:
                text, col = "Paused while chatting (Enter / Esc)", AMBER
            elif not cfg["only_roblox"]:
                text, col, pulse = "Active everywhere", GREEN, slow
            elif engine.focused():
                text, col, pulse = "Active in Roblox", GREEN, slow
            else:
                text, mark = "Waiting for Roblox", "\u25cb"
            if side_bottom:
                sw_img = images[f"toggle_{TOGGLE_LAST if engine.enabled else 0}"]
                if side.itemcget(side_bottom[0], "image") != str(sw_img):
                    side.itemconfig(side_bottom[0], image=sw_img)
                side.itemconfig(side_bottom[1], text=f"{cfg['toggle_name']} turns them on / off")
                side.itemconfig(side_bottom[2], text=mark,
                                fill=col if pulse is None else mix(mix(col, BG, 0.65), col, pulse))
                side.itemconfig(side_bottom[3], text=text, fill=col)
        root.after(40, tick)

    show("Combat")
    refresh_slots()
    refresh_skills()
    root.update_idletasks()
    draw_bg(max(side.winfo_reqheight(), root.winfo_reqheight()))
    tick()
    try:  # dark title bar on Windows 10/11
        ctypes.windll.dwmapi.DwmSetWindowAttribute(mine(), 20, ctypes.byref(ctypes.c_int(1)), 4)
    except (AttributeError, OSError):
        pass
    root.update_idletasks()
    root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())  # bigger is fine, smaller would cut cards off
    root.after(30, lambda: fade(1.0))
    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


# ---- self-test (logic only: injects nothing) --------------------------------
def selftest():
    import tempfile
    out, beeps = [], []
    focus, own = [True], [False]
    tmp = os.path.join(tempfile.mkdtemp(), "s.json")
    e = Engine(cfg=load_cfg(tmp), send_key=lambda vk, up=False: out.append((vk, "u" if up else "d")),
               send_mouse=lambda d: out.append(("M", "d" if d else "u")),
               focused=lambda: focus[0], own=lambda: own[0], cfg_path=tmp,
               beep=lambda on: beeps.append(on))
    W_, D, U = VK_W, "d", "u"
    # the mouse hook is only wanted for features that use the mouse
    assert not e.wants_mouse()
    for k_, v_ in (("autoclick", True), ("style_return", True)):
        e.cfg[k_] = v_
        assert e.wants_mouse(), k_
        e.cfg[k_] = False
    e.cfg["style_return"] = e.cfg["auto_use"] = True
    assert not e.wants_mouse()  # auto use clicks for you: no need to wait for your click
    e.cfg["style_return"] = e.cfg["auto_use"] = False
    e.chat = True
    assert e.wants_mouse()  # a click closes chat
    e.chat = False
    e.cfg["skip_cd"] = True
    e.slots = {"5": {"box": None, "state": "cooldown", "name": ""}}
    assert e.slot_blocked("5")
    e.cfg["light_mode"] = True
    assert not e.slot_blocked("5")  # light mode: no skipping (it needs screen checks)
    e.cfg["skip_cd"] = e.cfg["light_mode"] = False
    e.slots = {}

    # auto-run: real W passes through; a hold gets an added up + down after run_hold
    e.cfg.update(autorun=True, run_hold=30, tap_gap=15)
    assert not e.on_key(VK_W, 17, 0, True) and not e.on_key(VK_W, 17, 0, True)  # + auto-repeat
    time.sleep(0.1)
    assert out == [(W_, U), (W_, D)], out
    assert not e.on_key(VK_W, 17, 0, False) and out == [(W_, U), (W_, D)]
    # a quick tap adds nothing
    out.clear()
    e.on_key(VK_W, 17, 0, True); e.on_key(VK_W, 17, 0, False)
    time.sleep(0.1)
    assert out == [], out
    # ...and the second press of your own double-tap adds nothing, even if you keep holding
    e.on_key(VK_W, 17, 0, True)
    time.sleep(0.1)
    assert out == [], out
    e.on_key(VK_W, 17, 0, False)
    # let go during the gap: the second press is never sent, so W can't stick
    time.sleep(MANUAL_TAP + 0.05)
    e.cfg.update(run_hold=20, tap_gap=100)
    e.on_key(VK_W, 17, 0, True); time.sleep(0.05); e.on_key(VK_W, 17, 0, False)
    time.sleep(0.15)
    assert out == [(W_, U)], out
    # autorun off -> W passes through untouched
    out.clear(); e.cfg["autorun"] = False
    assert not e.on_key(VK_W, 17, 0, True) and not e.on_key(VK_W, 17, 0, False) and out == []

    # capture: L -> slot 7; Esc cancels; Backspace clears
    e.capture = "7"
    assert e.on_key(0x4C, 0x26, 0, True)
    d, b = e.captured.get_nowait()
    assert d == "7" and b["src"] == "k76" and b["name"] == "L" and e.capture is None, b
    e.set_bind(d, b)
    e.capture = "3"; e.on_key(VK_ESCAPE, 1, 0, True)
    assert e.captured.get_nowait() == ("3", False)
    e.capture = "3"; e.on_key(VK_BACK, 14, 0, True)
    assert e.captured.get_nowait() == ("3", None)

    # remap: L fires 7, repeats swallowed, release always sent even after focus loss
    out.clear()
    assert e.on_key(0x4C, 0x26, 0, True) and e.on_key(0x4C, 0x26, 0, True)
    focus[0] = False
    assert e.on_key(0x4C, 0x26, 0, False)
    assert out == [(0x37, D), (0x37, U)], out
    out.clear()
    assert not e.on_key(0x4C, 0x26, 0, True) and out == []  # not in Roblox -> untouched
    e.on_key(0x4C, 0x26, 0, False)
    focus[0] = True

    # rebinding the same key to another slot moves it
    e.set_bind("2", {"src": "k76", "name": "L"})
    assert list(e.cfg["binds"]) == ["2"]

    # chat: '/' pauses binds until Enter
    out.clear()
    assert not e.on_key(VK_SLASH, 53, 0, True) and e.chat
    assert not e.on_key(0x4C, 0x26, 0, True) and out == []
    e.on_key(0x4C, 0x26, 0, False)
    e.on_key(VK_RETURN, 28, 0, True)
    assert not e.chat

    # mouse side button bind
    e.set_bind("5", {"src": "m1", "name": "Mouse 4"})
    out.clear()
    assert e.on_mouse(WM_XBUTTONDOWN, 1) and e.on_mouse(WM_XBUTTONUP, 1)
    assert out == [(0x35, D), (0x35, U)], out

    # auto-clicker: a tap sends a burst of 3 and blocks the physical click
    e.cfg.update(autoclick=True, burst=3, cps=30)
    threading.Thread(target=e.clicker_loop, daemon=True).start()
    out.clear()
    assert e.on_mouse(WM_LBUTTONDOWN, 0) and e.on_mouse(WM_LBUTTONUP, 0)
    time.sleep(0.4)
    assert out.count(("M", D)) == 3 and out.count(("M", U)) == 3, out
    # holding keeps clicking
    out.clear()
    e.on_mouse(WM_LBUTTONDOWN, 0); time.sleep(0.4); e.on_mouse(WM_LBUTTONUP, 0); time.sleep(0.1)
    assert out.count(("M", D)) >= 8 and out[-1] == ("M", U), len(out)
    # autoclick off -> clicks pass through
    e.cfg["autoclick"] = False
    assert not e.on_mouse(WM_LBUTTONDOWN, 0) and not e.on_mouse(WM_LBUTTONUP, 0)

    # hold Q: spams Q taps at cps while held, no burst, no mouse clicks, works with the M1 clicker off
    QS = 0x10
    assert not e.on_key(VK_Q, QS, 0, True) and not e.on_key(VK_Q, QS, 0, False)  # off -> Q passes
    e.cfg.update(q_click=True, cps=20, burst=6)
    out.clear()
    assert e.on_key(VK_Q, QS, 0, True)
    time.sleep(0.02)
    assert e.on_key(VK_Q, QS, 0, False)  # a quick tap: one Q press, not a burst of 6
    time.sleep(0.25)
    assert out == [(VK_Q, D), (VK_Q, U)], out
    out.clear()
    e.on_key(VK_Q, QS, 0, True)
    for _ in range(10):  # auto-repeat while held
        assert e.on_key(VK_Q, QS, 0, True)
        time.sleep(0.05)
    e.on_key(VK_Q, QS, 0, False)
    time.sleep(0.1)
    n = out.count((VK_Q, D))
    assert 8 <= n <= 13 and out.count((VK_Q, U)) == n and out[-1] == (VK_Q, U), (n, out[-3:])
    assert not any(ev[0] == "M" for ev in out) and not e.q_held, out
    # chat and slot binds win over hold-Q
    e.chat = True
    assert not e.on_key(VK_Q, QS, 0, True) and not e.on_key(VK_Q, QS, 0, False)
    e.chat = False
    e.set_bind("9", {"src": "k81", "name": "Q"})
    out.clear()
    assert e.on_key(VK_Q, QS, 0, True) and e.on_key(VK_Q, QS, 0, False)
    time.sleep(0.1)
    assert out == [(0x39, D), (0x39, U)], out
    e.set_bind("9", None)
    e.cfg["q_click"] = False

    # auto-run timing: first tap length and wait before the second press are separate
    stamps = []
    e2 = Engine(cfg=load_cfg(tmp + "2"), send_key=lambda vk, up=False: stamps.append(time.monotonic()),
                focused=lambda: True, own=lambda: False, cfg_path=tmp + "2", beep=lambda on: None)
    e2.cfg.update(autorun=True, run_hold=80, tap_gap=15)
    t0 = time.monotonic()
    e2.on_key(VK_W, 17, 0, True)
    time.sleep(0.2)
    hold, gap = stamps[0] - t0, stamps[1] - stamps[0]
    assert 0.07 <= hold < 0.13 and gap < 0.06, (hold, gap)
    e2.on_key(VK_W, 17, 0, False)

    # F6: auto features off/on with a beep; holding F6 doesn't flip it again; keybinds keep working
    assert e.on_key(VK_F6, 64, 0, True) and not e.enabled and beeps == [False]
    assert e.on_key(VK_F6, 64, 0, True) and not e.enabled  # auto-repeat
    assert e.on_key(VK_F6, 64, 0, False)
    out.clear()
    assert e.on_key(0x4C, 0x26, 0, True) and e.on_key(0x4C, 0x26, 0, False)  # L bound to 2 still fires
    assert out == [(0x32, D), (0x32, U)], out
    out.clear()
    e.cfg.update(autorun=True, autoclick=True, q_click=True)
    assert not e.on_key(VK_W, 17, 0, True) and not e.on_key(VK_W, 17, 0, False)
    assert not e.on_key(VK_Q, 0x10, 0, True) and not e.on_key(VK_Q, 0x10, 0, False)
    assert not e.on_mouse(WM_LBUTTONDOWN, 0) and not e.on_mouse(WM_LBUTTONUP, 0)
    time.sleep(0.1)
    assert out == [], out
    e.cfg.update(autoclick=False, q_click=False)
    e.on_key(VK_F6, 64, 0, True); e.on_key(VK_F6, 64, 0, False)
    assert e.enabled and beeps == [False, True]
    e.cfg["autorun"] = False

    # F5: one UI event per press (carrying the focused window), none for auto-repeat
    e.on_key(VK_F5, 63, 0, True); e.on_key(VK_F5, 63, 0, True); e.on_key(VK_F5, 63, 0, False)
    e.on_key(VK_F5, 63, 0, True); e.on_key(VK_F5, 63, 0, False)
    assert e.ui_events.qsize() == 2, e.ui_events.qsize()
    assert e.ui_events.get_nowait()[0] == "f5" and e.ui_events.get_nowait()[0] == "f5"
    # updater: version compare, and download-and-swap using local file:// "downloads"
    import pathlib
    import tempfile
    assert version_tuple("v1.10.0") > version_tuple("1.9.3") > version_tuple("1.9") and version_tuple("x") == ()
    tmpd = tempfile.mkdtemp()
    exe, good, bad = (os.path.join(tmpd, n) for n in ("app.exe", "good.bin", "bad.bin"))
    for path, data in ((exe, b"MZold" * 300_000), (good, b"MZnew" * 300_000), (bad, b"<html>nope")):
        with open(path, "wb") as f:
            f.write(data)
    try:
        install_update(pathlib.Path(bad).as_uri(), exe)
        raise AssertionError("bad download accepted")
    except ValueError:
        pass
    assert open(exe, "rb").read(5) == b"MZold" and not os.path.exists(exe + ".new")
    install_update(pathlib.Path(good).as_uri(), exe)
    assert open(exe, "rb").read(5) == b"MZnew" and open(exe + ".old", "rb").read(5) == b"MZold"
    install_update(pathlib.Path(good).as_uri(), exe)  # a second update replaces the stale .old
    shutil.rmtree(tmpd, ignore_errors=True)

    # anti-AFK: quiet until 14 min idle in Roblox; taps when focused, flicks when tabbed out
    out.clear()
    flicks, rbx = [], [1]
    e.find_roblox = lambda: rbx[0]
    e.flick = lambda hwnd, tap: (flicks.append(hwnd), tap(), True)[2]
    e.capture, e.chat, e.enabled = None, False, True
    t0 = 1000.0
    e.last_real = e.last_game = t0
    assert e.afk_step(t0 + AFK_SECS + 1) is None and e.last_game == t0 + AFK_SECS + 1  # off: no clock
    e.cfg["anti_afk"] = True
    focus[0] = True
    e.last_game = t0
    assert e.afk_step(t0 + AFK_SECS - 1) is None and not out
    assert e.afk_step(t0 + AFK_SECS + 1) == "tap" and out == [(VK_AFK, D), (VK_AFK, U)], out
    assert e.afk_step(t0 + AFK_SECS + 2) is None  # clock restarted
    e.last_real = t0 + 2 * AFK_SECS  # playing in Roblox resets it
    assert e.afk_step(t0 + 2 * AFK_SECS + 1) is None and e.last_game == t0 + 2 * AFK_SECS + 1
    focus[0], out[:] = False, []
    e.last_game, e.last_real = t0, t0 + AFK_SECS  # tabbed out and typing elsewhere: wait
    assert e.afk_step(t0 + AFK_SECS + 1) is None and not flicks
    assert e.afk_step(t0 + AFK_SECS + AFK_QUIET + 1) == "flick" and flicks == [1] and len(out) == 2
    e.flick = lambda hwnd, tap: False
    e.last_game = t0
    assert e.afk_step(t0 + 2 * AFK_SECS) == "refused"
    assert e.afk_step(t0 + 2 * AFK_SECS + 1) is None  # retries in 30 s, not every second
    rbx[0] = 0
    e.last_game = t0
    assert e.afk_step(t0 + 2 * AFK_SECS) is None  # no Roblox open: nothing, clock reset
    e.cfg["anti_afk"], focus[0] = False, True
    out.clear()

    # the dot sits flush in the corners at 0 % / 100 % and in the middle at 50 %
    assert dot_pos((100, 200, 800, 600), 0, 0, 12) == (100, 200)
    assert dot_pos((100, 200, 800, 600), 100, 100, 12) == (888, 788)
    assert dot_pos((100, 200, 800, 600), 50, 50, 12) == (494, 494)

    # stat check: finds a drawn stats panel (any size), crops it with its border and top tab,
    # and ignores a scene without one or plain grey with no border
    from PIL import Image, ImageChops, ImageDraw
    for scale in (1.0, 1.6):
        S = lambda v: round(v * scale)  # noqa: E731
        scr = Image.new("RGB", (S(1280), S(720)), (40, 60, 110))
        d = ImageDraw.Draw(scr)
        d.rectangle((S(60), S(60), S(260), S(400)), fill=(184, 184, 184))   # borderless grey wall
        L, T, R, B = S(500), S(120), S(900), S(620)
        d.rectangle((L + S(130), T - S(30), R - S(130), T + S(10)), fill=(100, 100, 100))  # top tab
        d.rectangle((L, T, R, B), fill=(100, 100, 100))
        d.rectangle((L + S(14), T + S(14), R - S(14), B - S(14)), fill=(184, 184, 184))
        for k in range(12):  # lines of stat text
            d.rectangle((L + S(40), T + S(40 + k * 35), L + S(330), T + S(55 + k * 35)), fill=(0, 0, 0))
        box = find_stats_panel(scr)
        want = (L - 2, T - S(30) - 2, R + 3, B + 3)
        assert box and all(abs(a - b) <= 3 for a, b in zip(box, want)), (scale, box, want)
    assert find_stats_panel(Image.new("RGB", (1280, 720), (40, 60, 110))) is None
    scr = Image.new("RGB", (1280, 720), (40, 60, 110))
    ImageDraw.Draw(scr).rectangle((400, 100, 800, 600), fill=(184, 184, 184))
    assert find_stats_panel(scr) is None

    # stat gains: reads the numbers off a real panel, at its size and bigger; gains skip unchanged stats
    ref = Image.open(resource("assets/stat_font.png"))
    want = {"Durability": 2850.19, "StrikingPower": 1059.38, "StrikingSpeed": 486.12, "Stamina": 3022.36,
            "UpperBodyMuscle": 120.80, "LowerBodyMuscle": 120.01,
            "RunningSpeed": 974, "BoneCondition": 0, "Fat": 0, "Total Power": 273.12}
    for k in (1, 1.5, 2.2):
        got = read_stats(ref.resize((round(ref.width * k), round(ref.height * k)), Image.LANCZOS))
        assert all(got.get(n, v) == v for n, v in want.items()), got  # never a wrong number
        assert len(set(got) & set(want)) >= 9, got
    assert read_stats(Image.new("RGB", (459, 560), (184, 184, 184))) == {}
    got = read_stats(Image.open(resource("assets/stat_font2.png")))  # a second panel, smaller
    want = {"Durability": 2850.19, "StrikingPower": 1158.92, "UpperBodyMuscle": 121.19,
            "StrikingSpeed": 486.12, "LowerBodyMuscle": 120.01, "Stamina": 3023.73, "RunningSpeed": 977.21,
            "BoneCondition": 0, "Fat": 0, "Total Power": 278.24}
    assert all(want[n] == v for n, v in got.items()) and len(got) >= 8, got
    assert stat_gains({"Fat": 0, "Stamina": 3000.5}, {"Fat": 0, "Stamina": 3022.36, "New": 1}) == {"Stamina": 21.86}
    assert stat_gains({"Stamina": 302414.11, "Total Power": 280.69}, {"Stamina": 3025.14, "Total Power": 280.42}) == {"Total Power": -0.27}

    # hotbar: slots found by their fill, at any screen size; ready / equipped / cooldown by colour
    for W_, H_ in ((1920, 1080), (1280, 720)):
        k = W_ / 1920
        scr = Image.new("RGB", (W_, H_), (186, 148, 120))
        d = ImageDraw.Draw(scr)
        fills = ["equipped", "ready", "ready", "ready", "cooldown", "ready", "ready", "ready"]
        for i, f in enumerate(fills):
            x = round((620 + i * 69) * k)
            d.rectangle((x, round(985 * k), x + round(56 * k), round(1036 * k)), fill=SLOT_FILLS[f])
            d.text((x + 4, round(990 * k)), str(i + 1), fill=(255, 255, 255))
        boxes = find_hotbar(scr)
        assert len(boxes) == 8 and [st for st, _ in slot_states(scr, boxes)] == fills, (W_, boxes)
        # names are read again only when a slot's text changes
        b2 = boxes[1]
        sig = slot_sig(scr, b2)
        assert sig_same(sig, slot_sig(scr, b2)) and not sig_same(None, sig)
        cx, cy = (b2[0] + b2[2]) // 2, (b2[1] + b2[3]) // 2
        d.text((cx - round(18 * k), cy - round(4 * k)), "Kick", fill=(255, 255, 255))
        assert not sig_same(sig, slot_sig(scr, b2))
        assert read_stamina(scr.crop(hud_box(W_, H_))) is None
        d.rectangle((round(40 * k), round(220 * k), round(500 * k), round(236 * k)), fill=(60, 140, 245))
        d.rectangle((round(500 * k), round(220 * k), round(615 * k), round(236 * k)), fill=(66, 66, 66))
        assert abs(read_stamina(scr.crop(hud_box(W_, H_))) - 80) <= 1, read_stamina(scr.crop(hud_box(W_, H_)))
        d.rectangle((round(40 * k), round(220 * k), round(150 * k), round(236 * k)), fill=(60, 140, 245))
        d.rectangle((round(150 * k), round(220 * k), round(615 * k), round(236 * k)), fill=(89, 89, 89))  # lighter grey
        assert abs(read_stamina(scr.crop(hud_box(W_, H_))) - 19) <= 1, read_stamina(scr.crop(hud_box(W_, H_)))
        # the fill can fade from blue through pink to red
        for x in range(round(40 * k), round(500 * k)):
            t = (x - 40 * k) / (460 * k)
            d.line((x, round(220 * k), x, round(236 * k)), fill=(round(80 + 165 * t), round(170 - 80 * t),
                                                                 round(240 - 145 * t)))
        d.rectangle((round(500 * k), round(220 * k), round(615 * k), round(236 * k)), fill=(89, 89, 89))
        assert abs(read_stamina(scr.crop(hud_box(W_, H_))) - 80) <= 1, read_stamina(scr.crop(hud_box(W_, H_)))
        assert read_stamina(scr.crop(hud_box(W_, H_))) == 80  # mostly red but not a flash (row now known)
        # very low: the game flashes the whole bar red
        d.rectangle((round(40 * k), round(220 * k), round(615 * k), round(236 * k)), fill=(252, 71, 72))
        assert read_stamina(scr.crop(hud_box(W_, H_))) == 0
    assert find_hotbar(Image.new("RGB", (1920, 1080), (36, 36, 36))) == []  # a grey wall isn't a hotbar
    # numbers: empty slots are hidden, so they skip, but always go up left to right
    near = lambda d: {x: (0.0 if x == d else 0.3) for x in DIGITS}  # noqa: E731
    vague = {x: 0.3 for x in DIGITS}
    assert number_slots([near("1"), near("2"), near("3"), near("5"), near("6")]) == ["1", "2", "3", "5", "6"]
    assert number_slots([near("1"), near("3"), near("3"), near("5")]) == ["1", "2", "3", "5"]  # 3,3 can't be
    assert number_slots([vague] * 10) == DIGITS and number_slots([]) == []
    for k_ in (1, 1.5):  # real slot numbers from a 10-slot hotbar, with slot 4 missing
        hb = Image.new("RGB", (round(760 * k_), round(70 * k_)), (40, 40, 60))
        dd = ImageDraw.Draw(hb)
        boxes = []
        slot_digit_costs(hb, (0, 0, 9, 9))  # loads the glyphs
        for i, dgt in enumerate("1235678"):
            x = round((10 + i * 69) * k_)
            b_ = (x, round(10 * k_), x + round(56 * k_), round(61 * k_))
            dd.rectangle(b_, fill=SLOT_FILLS["ready"])
            gl = _slot_digits[dgt]
            gl = gl.resize((max(1, round(gl.width * 0.8 * k_)), round(8 * k_)), Image.LANCZOS)
            box_ = hb.crop((x + round(4 * k_), b_[1] + round(3 * k_), x + round(4 * k_) + gl.width,
                            b_[1] + round(3 * k_) + gl.height))
            hb.paste(ImageChops.lighter(box_, gl.convert("RGB")), (x + round(4 * k_), b_[1] + round(3 * k_)))
            boxes.append(b_)
        assert number_slots([slot_digit_costs(hb, b_) for b_ in boxes]) == list("1235678"), k_
    assert parse_slot(["5", "Question", "Mark Kick"]) == ("5", "Question Mark Kick")
    assert parse_slot(["Pancakes x8"]) == (None, "Pancakes") and parse_slot([]) == (None, "")
    # the red cooldown fill drains from the bottom up: how much is left = how much time is left
    scr = Image.new("RGB", (200, 100), (0, 0, 0))
    dd = ImageDraw.Draw(scr)
    for i, frac in enumerate((1.0, 0.5, 0.1, 0.0)):
        dd.rectangle((10 + i * 45, 10, 50 + i * 45, 50), fill=SLOT_FILLS["ready"])
        if frac:
            dd.rectangle((10 + i * 45, 10, 50 + i * 45, 10 + round(41 * frac) - 1), fill=SLOT_FILLS["cooldown"])
    got = slot_states(scr, [(10 + i * 45, 10, 51 + i * 45, 51) for i in range(4)])
    assert [g[0] for g in got] == ["cooldown"] * 3 + ["ready"] and abs(got[1][1] - 0.5) < 0.05, got
    # misread names snap to the Mighty Omega move list; unknown names stay as read
    assert known_name("Kick Flurr") == "Kick Flurry" and known_name("Paging Blow") == "Raging Blow"
    assert known_name("Icebreake") == "Icebreaker" and known_name("Zzzz Top") == "Zzzz Top"
    assert chime(True)[:4] == b"RIFF" and chime(True) != chime(False)

    # skills: slot keys, disabled slots, skip on cooldown, back to your style
    out.clear()
    kept_binds = e.cfg["binds"]
    e.cfg.update(binds={}, style_slot="1", use_delay=30, return_delay=20, style_return=False, skip_cd=False,
                 auto_use=False, slots_off=["3"])
    e.rebuild()
    R = ("ready", 0.0)
    e.update_slots([(0, 0, 9, 9)] * 3, [R] * 3, ["1", "2", "3"], ["Taekwondo", "Icebreaker", "Kick"], 0.0)
    assert e.on_key(0x33, 4, 0, True) and e.on_key(0x33, 4, 0, False) and out == []  # 3 is off: swallowed
    assert not e.on_key(0x32, 3, 0, True) and not e.on_key(0x32, 3, 0, False)  # 2 passes
    e.update_states([R, ("cooldown", 0.95), R], 1.0)
    assert not e.on_key(0x32, 3, 0, True) and not e.on_key(0x32, 3, 0, False)  # skip off: still passes
    e.cfg["skip_cd"] = True
    assert e.on_key(0x32, 3, 0, True) and e.on_key(0x32, 3, 0, False)  # on cooldown: blocked
    e.update_states([R, ("cooldown", 0.1), R], 2.0)  # almost drained: still on cooldown
    assert e.on_key(0x32, 3, 0, True) and e.on_key(0x32, 3, 0, False)
    e.update_states([R, R, R], 3.0)
    # auto use on its own: switch and click, nothing else
    e.cfg.update(auto_use=True, slots_off=[], skip_cd=False)
    e.on_key(0x32, 3, 0, True); e.on_key(0x32, 3, 0, False)
    time.sleep(0.15)
    assert out == [("M", "d"), ("M", "u")], out
    out.clear()
    # auto use + back to style: switch, click, then back to the style slot (1)
    e.cfg.update(style_return=True, auto_use=True, slots_off=[])
    assert not e.on_key(0x32, 3, 0, True)
    e.on_key(0x32, 3, 0, False)
    time.sleep(0.15)
    assert out == [("M", "d"), ("M", "u"), (0x31, "d"), (0x31, "u")], out
    # auto use off: back to the style after you click
    out.clear()
    e.cfg["auto_use"] = False
    e.on_key(0x32, 3, 0, True); e.on_key(0x32, 3, 0, False)
    time.sleep(0.1)
    assert out == [], out
    e.on_mouse(WM_LBUTTONDOWN, 0); e.on_mouse(WM_LBUTTONUP, 0)
    time.sleep(0.1)
    assert out == [(0x31, "d"), (0x31, "u")], out
    # pressing the style key, or another slot, cancels the trip back
    out.clear()
    e.on_key(0x32, 3, 0, True); e.on_key(0x32, 3, 0, False); e.on_key(0x31, 2, 0, True); e.on_key(0x31, 2, 0, False)
    e.on_mouse(WM_LBUTTONDOWN, 0); e.on_mouse(WM_LBUTTONUP, 0)
    time.sleep(0.1)
    assert out == [], out
    # a bound key (L -> 2) goes through the same rules
    e.set_bind("2", {"src": "k76", "name": "L"})
    e.cfg["auto_use"] = True
    e.on_key(0x4C, 0x26, 0, True); e.on_key(0x4C, 0x26, 0, False)
    time.sleep(0.15)
    assert out == [(0x32, "d"), (0x32, "u"), ("M", "d"), ("M", "u"), (0x31, "d"), (0x31, "u")], out
    e.cfg.update(style_return=False, skip_cd=False, binds=kept_binds)
    e.rebuild()
    e.save()
    out.clear()

    # gank: the combat marker (muted red band right above the black health bar) at any screen size
    for W_, H_ in ((1920, 1080), (1280, 720)):
        k = W_ / 1920
        scr = Image.new("RGB", (W_, H_), (24, 34, 70))
        d = ImageDraw.Draw(scr)
        d.rectangle((0, round(70 * k), round(800 * k), round(110 * k)), fill=(10, 10, 10))  # health bar
        assert not in_combat(scr), W_
        d.rectangle((round(30 * k), round(15 * k), round(500 * k), round(66 * k)), fill=(152, 64, 62))
        assert in_combat(scr), W_
        assert in_combat(scr.crop(combat_box(W_, H_)), (W_, H_)), W_  # just the top-left, as the stamina bar reads it
    scr = Image.new("RGB", (1920, 1080), (24, 34, 70))
    ImageDraw.Draw(scr).rectangle((0, 100, 1300, 300), fill=(150, 62, 60))  # red wall, no bar
    assert not in_combat(scr)
    for x in range(0, 900, 60):  # red-and-white awning stripes behind the name, above the bar
        ImageDraw.Draw(scr).rectangle((x, 0, x + 30, 60), fill=(152, 64, 62))
    ImageDraw.Draw(scr).rectangle((0, 70, 800, 110), fill=(10, 10, 10))
    assert not in_combat(scr)
    assert not password_ok("") and not password_ok("password")
    # Discord: only real webhook links and IDs; the upload carries the ping and the picture
    for bad_url, bad_id in (("https://evil.example/api/webhooks/1/x", ""),
                            ("https://discord.com/api/webhooks/123/abc", "12ab")):
        try:
            send_discord(bad_url, bad_id)
            raise AssertionError("bad webhook input accepted")
        except ValueError:
            pass
    sent = {}

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    real_get = globals()["https_get"]
    globals()["https_get"] = lambda url, timeout, data=None, **h: sent.update(url=url, data=data, h=h) or _Resp()
    try:
        send_discord("https://discord.com/api/webhooks/123/abc-DEF", "123456789012345678", b"\x89PNGfake")
    finally:
        globals()["https_get"] = real_get
    assert b'"content": "<@123456789012345678> got ganked!"' in sent["data"]
    assert b'"users": ["123456789012345678"]' in sent["data"] and b"\x89PNGfake" in sent["data"]
    assert sent["h"]["Content-Type"].startswith("multipart/form-data; boundary=")

    # hotkeys can be moved: F8 now toggles, F6 is an ordinary key again
    e.cfg["toggle_vk"] = 0x77
    was = e.enabled
    assert not e.on_key(VK_F6, 64, 0, True) and e.enabled == was
    e.on_key(VK_F6, 64, 0, False)
    assert e.on_key(0x77, 66, 0, True) and e.enabled != was
    e.on_key(0x77, 66, 0, False); e.on_key(0x77, 66, 0, True); e.on_key(0x77, 66, 0, False)
    assert e.enabled == was
    e.cfg["toggle_vk"] = VK_F6
    beeps.clear()

    # F5/F6 stay hotkeys during capture, never bound
    e.capture = "4"
    e.on_key(VK_F5, 63, 0, True); e.on_key(VK_F5, 63, 0, False)
    assert e.capture == "4" and e.captured.empty()
    e.capture = None
    e.ui_events.get_nowait()

    # settings round-trip + bad file tolerated
    c2 = load_cfg(tmp)
    assert c2["binds"]["2"]["name"] == "L" and c2["binds"]["5"]["src"] == "m1", c2
    with open(tmp, "w") as f:
        f.write("{not json")
    assert load_cfg(tmp)["cps"] == DEFAULTS["cps"]
    assert key_name(0x4C, 0x26, 0) == "L"
    print("selftest OK")


def main():
    if sys.platform != "win32":
        sys.exit("Clam Macro runs on Windows only.")
    if "--selftest" in sys.argv:
        selftest()
        return
    # after an update the old copy is still closing: wait for it instead of opening it
    deadline = time.time() + (20 if "--updated" in sys.argv else 0)
    while True:
        ctypes.set_last_error(0)
        mutex = kernel32.CreateMutexW(None, False, "ClamMacroSingleInstance")
        if ctypes.get_last_error() != 183 or time.time() > deadline:  # 183: already exists
            break
        kernel32.CloseHandle(mutex)
        time.sleep(0.25)
    if ctypes.get_last_error() == 183:  # two copies = double inputs
        hwnd = user32.FindWindowW(TRAY_CLASS, None)
        if hwnd:  # running (maybe hidden in the tray): open that window instead
            user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY: let it take focus
            user32.PostMessageW(hwnd, WM_SHOW_EXISTING, 0, 0)
        else:
            user32.MessageBoxW(None, "Clam Macro is already running.", "Clam Macro", 0x40)
        return
    if FROZEN:
        try:
            os.remove(sys.executable + ".old")  # the copy an update replaced
        except OSError:
            pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClamMacro")
    except (AttributeError, OSError):
        pass
    cfg = load_cfg()
    if not cfg["unlocked"]:
        if not ask_password():
            return
        cfg["unlocked"] = True
        save_cfg(cfg)
    engine = Engine(cfg)
    tray = Tray(engine, resource("assets/clam.ico"))
    engine.on_toggle = tray.update
    started = threading.Event()
    threading.Thread(target=engine.hook_loop, args=(started, tray), daemon=True).start()
    threading.Thread(target=engine.clicker_loop, daemon=True).start()
    threading.Thread(target=engine.afk_loop, daemon=True).start()
    threading.Thread(target=screen_loop, args=(engine, tray), daemon=True).start()
    threading.Thread(target=hotbar_loop, args=(engine,), daemon=True).start()
    started.wait(2)
    try:
        run_ui(engine, tray)
    except Exception:
        log(traceback.format_exc())
        raise
    finally:
        engine.release_all()
        tray.remove()  # os._exit skips cleanup; don't leave a ghost icon
    os._exit(0)  # stop the daemon hook threads immediately


if __name__ == "__main__":
    main()
