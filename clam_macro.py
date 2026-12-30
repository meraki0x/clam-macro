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
             ((405, 422, 107, 135), "1.69", [107, 113, 116, 125, 135])]}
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
            if cost <= STAT_MAX_COST and re.fullmatch(r"\d+(\.\d+)?", text):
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


def in_combat(img):
    """True if the HUD shows the combat marker: a wide band of muted red right above the black health bar."""
    from PIL import Image, ImageChops
    W_, H_ = img.size
    hud = img.convert("RGB").crop((0, 0, int(W_ * 0.7), int(H_ * 0.45))).reduce(2)

    def mask(lo, hi):  # pixels with every channel in its (lo, hi) range
        ch = [c.point(lambda v, a=a, b=b: 255 if a <= v <= b else 0)
              for c, a, b in zip(hud.split(), lo, hi)]
        return ImageChops.multiply(ImageChops.multiply(ch[0], ch[1]), ch[2])

    def rows(m):  # fraction of each row that is set
        return [v / 255 for v in m.resize((1, hud.height), Image.BOX).tobytes()]
    rm = mask((132, 42, 42), (172, 78, 78))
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
                max(solid(r) for r in range(top, y)) >= w * 0.15:
            return True
    return False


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
    stats_open = fighting = False
    last_gank = -GANK_COOLDOWN
    while True:
        time.sleep(1)
        try:
            c = engine.cfg
            want = c["stat_check"] or c["gank_alert"]
            rect = client_rect(find_roblox()) if want and engine.focused() else None
            if not rect:
                stats_open = fighting = False
                continue
            bbox = (rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3])
            img = ImageGrab.grab(bbox)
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
            if now_fighting and not fighting and time.monotonic() - last_gank >= GANK_COOLDOWN:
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
            fighting = now_fighting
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


def beep(on):
    import winsound
    threading.Thread(target=winsound.Beep, args=(1100 if on else 550, 110), daemon=True).start()


# ---- settings --------------------------------------------------------------
DEFAULTS = {"autorun": False, "autoclick": False, "q_click": False, "only_roblox": True,
            "run_hold": 150, "tap_gap": 40, "cps": 15, "burst": 3, "binds": {},
            "anti_afk": False, "afk_vk": VK_AFK, "afk_name": "]",
            "dot": True, "dot_x": 50, "dot_y": 2, "stat_check": True,
            "menu_vk": VK_F5, "menu_name": "F5", "toggle_vk": VK_F6, "toggle_name": "F6",
            "gank_alert": False, "gank_discord": False, "webhook_url": "", "discord_id": "", "unlocked": False}
LIMITS = {"afk_vk": (1, 254), "menu_vk": (1, 254), "toggle_vk": (1, 254), "dot_x": (0, 100), "dot_y": (0, 100), "run_hold": (70, 300), "tap_gap": (10, 200), "cps": (1, 30), "burst": (1, 6)}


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
        self.wake = threading.Event()
        self.last_cb = kernel32.GetTickCount()
        self.hook_error = None
        self.rebuild()

    # -- settings
    def rebuild(self):
        self._src = {b["src"]: ord(d) for d, b in self.cfg["binds"].items()}  # '0'-'9' vk == ascii

    def save(self):
        save_cfg(self.cfg, self.cfg_path)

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
        if tgt:
            if src not in self.held:  # swallow auto-repeat
                self.held[src] = tgt
                self.send_key(tgt)
            return True
        if vk == VK_SLASH:
            self.chat = True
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
            if not (self.cfg["autoclick"] and self.enabled):
                return False
            self.m1 = self.m1_blocked = True
            self.pending = max(self.pending, self.cfg["burst"])
            self.wake.set()
            return True
        src = f"m{xbtn}"
        tgt = None if self.chat else self._src.get(src)
        if tgt and src not in self.held:
            self.held[src] = tgt
            self.send_key(tgt)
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
        while True:
            time.sleep(1)
            try:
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
            if wp != WM_MOUSEMOVE and m.dwExtraInfo != TAG:
                try:
                    if self.on_mouse(wp, (m.mouseData >> 16) & 0xFFFF):
                        return 1
                except Exception:
                    log(traceback.format_exc())
        return user32.CallNextHookEx(None, n, wp, lp)

    def hook_loop(self, ready_evt=None, tray=None):
        procs = (HOOKPROC(self._kb_cb), HOOKPROC(self._ms_cb))  # keep refs alive
        hmod = kernel32.GetModuleHandleW(None)
        hooks = []

        def install():
            for h in hooks:
                user32.UnhookWindowsHookEx(h)
            hooks[:] = [user32.SetWindowsHookExW(WH_KEYBOARD_LL, procs[0], hmod, 0),
                        user32.SetWindowsHookExW(WH_MOUSE_LL, procs[1], hmod, 0)]
            if not all(hooks):
                self.hook_error = f"hook install failed (error {ctypes.get_last_error()})"
                log(self.hook_error)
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
            # Windows silently drops a low-level hook that ever times out; reinstall if input
            # kept arriving but our callbacks stopped.
            if msg.message == WM_TIMER and not msg.hWnd and user32.GetLastInputInfo(ctypes.byref(lii)):
                gap = (lii.dwTime - self.last_cb) & 0xFFFFFFFF
                if 1500 < gap < 0x80000000:  # also fires harmlessly while an admin window has focus
                    install()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


# ---- system tray -------------------------------------------------------------
TRAY_CLASS = "ClamMacroTray"
WM_TRAY, WM_SHOW_EXISTING = 0x8001, 0x8002  # WM_APP + n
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
VERSION = "1.9.0"          # bump for every release; the tag is "v" + VERSION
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
    subprocess.Popen([sys.executable, "--updated"], env=env, close_fds=True)


# ---- UI --------------------------------------------------------------------
BG, PANEL, HOVER, BORDER, TRACK = "#0e1014", "#161920", "#1c2029", "#252a35", "#2d3340"
TEXT, MUTED, ACCENT, GREEN, AMBER, RED = "#eef0f4", "#8a90a0", "#ff7a59", "#3ddc84", "#ffb84d", "#ff5c5c"
TOGGLE_LAST = 8  # assets/toggle_0..8: the slide animation frames from make_assets.py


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
    import tkinter as tk

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    S = root.winfo_fpixels("1i") / 96
    px = lambda n: int(round(n * S))  # noqa: E731
    k = 2 if S >= 1.5 else 1
    names = (["logo", "knob"] + [f"toggle_{i}" for i in range(TOGGLE_LAST + 1)]
             + [f"corner_{c}_{p}" for c in ("panel", "hover") for p in ("tl", "tr", "bl", "br")])
    images = {n: tk.PhotoImage(file=resource(f"assets/{n}@{k}x.png")) for n in names}
    root.images = images  # Tk forgets images that Python garbage-collects

    root.title("Clam Macro")
    root.configure(bg=BG)
    root.resizable(False, False)
    root.attributes("-alpha", 0.0)  # fades in once built
    try:
        root.iconbitmap(default=resource("assets/clam.ico"))
    except tk.TclError:
        pass
    F = "Segoe UI"
    F_TITLE, F_H, F_B, F_S = (F + " Semibold", 17), (F + " Semibold", 11), (F + " Semibold", 10), (F, 9)
    W = 420  # content width (dip)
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
        return f

    def set_card_bg(f, parts, hot):
        for wdg in parts:
            wdg.config(bg=HOVER if hot else PANEL)
        for c, pos in f.corners:
            c.config(image=images[f"corner_{'hover' if hot else 'panel'}_{pos}"])

    # -- header
    head = tk.Frame(root, bg=BG)
    head.pack(fill="x", padx=px(20), pady=(px(18), px(12)))
    tk.Label(head, image=images["logo"], bg=BG).pack(side="left")
    tbox = tk.Frame(head, bg=BG)
    tbox.pack(side="left", padx=(px(14), 0))
    tk.Label(tbox, text="Clam Macro", font=F_TITLE, bg=BG, fg=TEXT).pack(anchor="w")
    srow = tk.Frame(tbox, bg=BG)
    srow.pack(anchor="w")
    dot = tk.Label(srow, text="\u25cf", font=F_B, bg=BG, fg=MUTED)
    dot.pack(side="left")
    status = tk.Label(srow, text="", font=F_B, bg=BG, fg=MUTED)
    status.pack(side="left", padx=(px(4), 0))

    # -- tabs with a sliding underline
    tabbar = tk.Frame(root, bg=BG)
    tabbar.pack(fill="x", padx=px(20))
    tk.Frame(root, bg=BORDER, height=1).pack(fill="x", padx=px(20))
    underline = tk.Frame(tabbar, bg=ACCENT, height=px(2))
    body = tk.Frame(root, bg=BG)
    body.pack(fill="both", expand=True, padx=px(20), pady=px(14))
    body.columnconfigure(0, weight=1)
    tabs, current, ul = {}, [None], [0.0, 0.0]

    def show(name):
        current[0] = name
        for n, (lbl, page) in tabs.items():
            lbl.config(fg=TEXT if n == name else MUTED)
        tabs[name][1].tkraise()  # pages share one grid cell, so the window never resizes
        root.update_idletasks()
        lbl = tabs[name][0]
        # reqwidth: before the window is first drawn, winfo_width is still 1
        x0, w0, x1, w1 = ul[0], ul[1], lbl.winfo_x(), lbl.winfo_reqwidth()

        def step(t):
            ul[:] = [x0 + (x1 - x0) * t, w0 + (w1 - w0) * t]
            underline.place(x=int(ul[0]), rely=1, anchor="sw", width=max(1, int(ul[1])))
        if not w0:
            step(1)
        else:
            animate("tab", 240, step)

    def add_tab(name):
        lbl = tk.Label(tabbar, text=name, font=F_H, bg=BG, fg=MUTED, cursor="hand2")
        lbl.pack(side="left", padx=(0, px(22)), pady=(0, px(8)))
        lbl.bind("<Button-1>", lambda e: show(name))
        lbl.bind("<Enter>", lambda e: lbl.config(fg=TEXT if current[0] == name else "#c4c9d4"))
        lbl.bind("<Leave>", lambda e: lbl.config(fg=TEXT if current[0] == name else MUTED))
        page = tk.Frame(body, bg=BG)
        page.grid(row=0, column=0, sticky="nsew")
        tabs[name] = (lbl, page)
        return page

    def card(parent):
        outer = rounded(parent)
        outer.pack(fill="x", pady=(0, px(10)))
        inner = tk.Frame(outer, bg=PANEL)
        inner.pack(fill="x", padx=px(16), pady=px(14))
        return inner

    def toggle(parent, key):
        pos = [float(TOGGLE_LAST if cfg[key] else 0)]
        lbl = tk.Label(parent, bg=PANEL, cursor="hand2", bd=0, image=images[f"toggle_{int(pos[0])}"])

        def flip(_):
            cfg[key] = not cfg[key]
            if key == "autorun" and not cfg[key]:
                engine.release_all()
            engine.save()
            a, b = pos[0], float(TOGGLE_LAST if cfg[key] else 0)

            def step(t):
                pos[0] = a + (b - a) * t
                lbl.config(image=images[f"toggle_{round(pos[0])}"])
            animate(("toggle", key), 200, step)
        lbl.bind("<Button-1>", flip)
        return lbl

    def setting(parent, title, desc, key):
        c = card(parent)
        top = tk.Frame(c, bg=PANEL)
        top.pack(fill="x")
        tk.Label(top, text=title, font=F_H, bg=PANEL, fg=TEXT).pack(side="left")
        toggle(top, key).pack(side="right")
        tk.Label(c, text=desc, font=F_S, bg=PANEL, fg=MUTED, justify="left",
                 wraplength=px(W - 90)).pack(anchor="w", pady=(px(4), 0))
        return c

    def slider(parent, label, unit, key):
        lo, hi = LIMITS[key]
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=(px(12), 0))
        tk.Label(row, text=label, font=F_S, bg=PANEL, fg=TEXT).pack(side="left")
        val = tk.Label(row, text=f"{cfg[key]} {unit}", font=F_B, bg=PANEL, fg=ACCENT)
        val.pack(side="right")
        cw, ch, pad = px(W - 34), px(24), px(10)
        cv = tk.Canvas(parent, width=cw, height=ch, bg=PANEL, highlightthickness=0, cursor="hand2")
        cv.pack(fill="x", pady=(px(4), 0))
        xof = lambda v: pad + (v - lo) / (hi - lo) * (cw - 2 * pad)  # noqa: E731
        shown = [float(cfg[key])]  # drawn position, glides toward the real value

        def draw():
            cv.delete("all")
            y, t, x = ch / 2, max(2, px(4)), xof(shown[0])
            cv.create_line(pad, y, cw - pad, y, fill=TRACK, width=t, capstyle="round")
            cv.create_line(pad, y, x, y, fill=ACCENT, width=t, capstyle="round")
            cv.create_image(x, y, image=images["knob"])

        def drag(e, glide=False):
            v = round(lo + min(1, max(0, (e.x - pad) / (cw - 2 * pad))) * (hi - lo))
            cfg[key] = v
            val.config(text=f"{v} {unit}")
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
        draw()

    def dropdown(parent, title):
        hdr = tk.Label(parent, text="\u25b8  " + title, font=F_B, bg=PANEL, fg=MUTED, cursor="hand2")
        hdr.pack(anchor="w", pady=(px(10), 0))
        holder = tk.Frame(parent, bg=PANEL, height=1)
        holder.pack_propagate(False)  # we animate its height to slide the contents open
        inner = tk.Frame(holder, bg=PANEL)
        inner.pack(fill="x")
        is_open = [False]
        hover_fg(hdr, MUTED, TEXT, lambda: is_open[0])

        def flip(_=None):
            is_open[0] = not is_open[0]
            hdr.config(text=("\u25be  " if is_open[0] else "\u25b8  ") + title, fg=TEXT)
            if is_open[0] and not holder.winfo_ismapped():
                holder.config(height=1)
                holder.pack(fill="x", after=hdr)
            root.update_idletasks()
            h0, h1 = holder.winfo_height(), inner.winfo_reqheight() if is_open[0] else 1

            def done():
                if not is_open[0]:
                    holder.pack_forget()
            animate(("dropdown", title), 240, lambda t: holder.config(height=max(1, int(h0 + (h1 - h0) * t))),
                    done)
        hdr.bind("<Button-1>", flip)
        return inner

    # -- Settings page
    sp = add_tab("Settings")
    c = setting(sp, "Auto-run", "Hold W and Clam Macro double-taps it for you, so you start running. "
                "Double-tapping W yourself still works normally.", "autorun")
    timing = dropdown(c, "Double-tap timing")
    slider(timing, "Hold before it runs", "ms", "run_hold")
    slider(timing, "Time until second press", "ms", "tap_gap")
    c = setting(sp, "Auto-clicker", "Hold M1 to keep attacking. A single click also sends a quick "
                "burst, so laggy clicks still land.", "autoclick")
    slider(c, "Clicks per second", "", "cps")
    slider(c, "Clicks per single click", "", "burst")
    tk.Frame(c, bg=BORDER, height=1).pack(fill="x", pady=(px(16), px(12)))
    qrow = tk.Frame(c, bg=PANEL)
    qrow.pack(fill="x")
    tk.Label(qrow, text="Hold dash", font=F_B, bg=PANEL, fg=TEXT).pack(side="left")
    toggle(qrow, "q_click").pack(side="right")
    tk.Label(c, text="While you hold Q, it presses Q over and over at the speed above, with no burst.",
             font=F_S, bg=PANEL, fg=MUTED, justify="left",
             wraplength=px(W - 90)).pack(anchor="w", pady=(px(4), 0))
    setting(sp, "Only in Roblox", "Ignore everything unless the Roblox window is focused. Turn off "
            "only if your game isn't detected.", "only_roblox")

    # -- Keybinds page
    kp = add_tab("Keybinds")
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
        f.grid(row=i % 5, column=i // 5, sticky="ew", padx=(0 if i < 5 else px(5), px(5) if i < 5 else 0),
               pady=(0, px(10)))
        badge = tk.Label(f, text=d, font=(F + " Semibold", 14), bg=BG, fg=ACCENT, width=2)
        badge.pack(side="left", padx=px(12), pady=px(12), ipady=px(2))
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
        slots[d] = {"name": name, "badge": badge}

    def refresh_slots():
        for which, btn in key_btns.items():
            btn.config(text="Press a key\u2026" if engine.capture == which else cfg[which + "_name"])
        hot_lbl.config(text=f"{cfg['menu_name']} show / hide  \u00b7  {cfg['toggle_name']} auto features "
                       "on / off  \u00b7  X keeps it in the tray")
        for d, s in slots.items():
            b = cfg["binds"].get(d)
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

    hot_lbl = tk.Label(root, text="", font=F_S, bg=BG, fg="#4a5060")  # filled in by refresh_slots
    hot_lbl.pack(pady=(0, px(2)))
    upd = tk.Label(root, text=f"v{VERSION}", font=F_S, bg=BG, fg=MUTED)
    upd.pack(pady=(0, px(10)))

    # -- Anti-AFK page (own tab: Settings is already as tall as a 1080p screen)
    ap = add_tab("More")
    key_btns = {}  # capture id -> its key button: "afk", "menu", "toggle"

    def key_row(parent, label, which):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=(px(12), 0))
        tk.Label(row, text=label, font=F_B, bg=PANEL, fg=TEXT).pack(side="left")
        btn = tk.Label(row, text="", font=F_B, bg=BG, fg=ACCENT, cursor="hand2", padx=px(12), pady=px(4))
        btn.pack(side="right")
        btn.bind("<Button-1>", lambda e: click_slot(which))
        key_btns[which] = btn
    c = setting(ap, "On/off dot", "A small dot over Roblox: green when the auto features are on, red "
                "when the on/off hotkey has them off. It can't be clicked, so it never gets in the way.", "dot")
    slider(c, "Left to right", "%", "dot_x")
    slider(c, "Top to bottom", "%", "dot_y")
    c = setting(ap, "Anti-AFK", "Stops the 20-minute idle kick. After 14 minutes with no input in Roblox "
                "it taps a key. If you're tabbed out, it waits until you stop typing for 3 s, flicks "
                "Roblox up for a split second, then puts your window back.", "anti_afk")
    key_row(c, "Key it taps", "afk")
    c = card(ap)
    tk.Label(c, text="Hotkeys", font=F_H, bg=PANEL, fg=TEXT).pack(anchor="w")
    tk.Label(c, text="Click a key, then press the new one. They work anywhere, even with Roblox "
             "in the background.", font=F_S, bg=PANEL, fg=MUTED, justify="left",
             wraplength=px(W - 90)).pack(anchor="w", pady=(px(4), 0))
    key_row(c, "Show / hide menu", "menu")
    key_row(c, "Auto features on / off", "toggle")

    # -- the on/off dot: a click-through window that follows the Roblox window
    DOT, KEY = px(12), "#010203"  # KEY: colour made see-through
    dotwin = tk.Toplevel(root, bg=KEY)
    dotwin.overrideredirect(True)
    dotwin.attributes("-topmost", True)
    dotwin.attributes("-transparentcolor", KEY)
    dcv = tk.Canvas(dotwin, width=DOT, height=DOT, bg=KEY, highlightthickness=0)
    dcv.pack()
    oval = dcv.create_oval(1, 1, DOT - 1, DOT - 1, fill=GREEN, outline="#000000")
    dotwin.update_idletasks()
    dot_hwnd = user32.GetParent(dotwin.winfo_id())
    # layered + transparent (clicks go through) + tool window (no taskbar) + never takes focus
    user32.SetWindowLongW(dot_hwnd, -20, user32.GetWindowLongW(dot_hwnd, -20) | 0x80000 | 0x20 | 0x80 | 0x8000000)
    dotwin.withdraw()
    dot_state = [None]  # (x, y, colour) currently shown, None = hidden

    def update_dot():
        rbx = find_roblox() if cfg["dot"] else 0
        # over Roblox while you play, and while the menu is open so you can place it
        rect = client_rect(rbx) if rbx and user32.GetForegroundWindow() in (rbx, mine()) else None
        if not rect:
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

    # -- Stat check page
    stp = add_tab("Stat check")
    setting(stp, "Auto stat check", "Open your stats menu in Roblox and Clam Macro saves a picture of "
            "it here. Each new one replaces the last.", "stat_check")

    def picture(parent, path, empty, max_h):
        """A saved screenshot with the time it was taken; returns a function that reloads it."""
        when = tk.Label(parent, text="", font=F_S, bg=BG, fg=MUTED)
        when.pack(anchor="w", pady=(0, px(6)))
        img = tk.Label(parent, bg=BG)
        img.pack()
        keep = [None]  # tk drops an image nobody holds

        def load():
            try:
                from PIL import Image, ImageTk
                im = Image.open(path)
                im.load()
            except (OSError, ImportError):
                when.config(text=empty)
                return
            k = min(px(W - 40) / im.width, px(max_h) / im.height, 1.5)
            im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
            keep[0] = ImageTk.PhotoImage(im)
            img.config(image=keep[0])
            when.config(text="Taken " + time.strftime("%b %#d, %#I:%M %p", time.localtime(os.path.getmtime(path))))
        load()
        return load
    gains_head = tk.Label(stp, text="", font=F_B, bg=BG, fg=TEXT, anchor="w")
    gains_head.pack(fill="x")
    gains_lbl = tk.Label(stp, text="", font=F_S, bg=BG, fg=GREEN, justify="left", anchor="w",
                         wraplength=px(W - 40))
    gains_lbl.pack(fill="x", pady=(px(2), px(8)))

    def load_gains():
        try:
            with open(STATS_JSON, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = None
        body, col = "", GREEN
        if not d:
            head = ""
        elif not d.get("read"):
            head = "Couldn't read the numbers on this one, so no gains."
        elif d.get("gains") is None:
            head = "First check saved: gains show from your next one."
        else:
            head = "Gains since " + time.strftime("%b %#d, %#I:%M %p", time.localtime(d["since"]))
            g = d["gains"]
            body = "   \u00b7   ".join(f"{k} {v:+,.2f}".rstrip("0").rstrip(".") for k, v in g.items()) \
                or "No change since last check."
            col = GREEN if g and min(g.values()) > 0 else TEXT
        gains_head.config(text=head)
        gains_lbl.config(text=body, fg=col)
        gains_lbl.pack(fill="x", pady=(px(2), px(8))) if body else gains_lbl.pack_forget()
    load_gains()
    load_stats = picture(stp, STATS_PATH, "No stats yet: open your stats menu in Roblox.", 430)

    # -- Ganks page
    gp = add_tab("Ganks")
    setting(gp, "Gank alert", "While on, getting put in combat takes a screenshot and shows a "
            "notification. Turn it off for normal fights. Roblox must be in front.", "gank_alert")
    c = setting(gp, "Send to Discord", "Posts the screenshot to your server and pings you.",
                "gank_discord")

    def field(label, key, show=""):
        tk.Label(c, text=label, font=F_S, bg=PANEL, fg=TEXT, justify="left",
                 wraplength=px(W - 90)).pack(anchor="w", pady=(px(10), px(3)))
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
    load_gank = picture(gp, GANK_PATH, "No ganks yet.", 220)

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

    # -- updates: the label is the button; network work runs on a thread, results come back via upd_q
    upd_q, offer, busy = queue.Queue(), [None], [False]

    upd_col = [MUTED]

    def upd_show(text, col=MUTED, clickable=True):
        upd_col[0] = col
        upd.config(text=f"v{VERSION}  \u00b7  {text}", fg=col, cursor="hand2" if clickable else "")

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
                upd_show(f"Update to v{val[0]} available - click to install", GREEN)
            elif not quiet:
                upd_show("Up to date")
        elif kind == "install_update":
            upd_show("Restarting\u2026", GREEN, False)
            restart_updated()
            quit_app()
        elif not quiet:
            upd_show(("Update failed" if offer[0] else "Couldn't check for updates")
                     + f" ({why_failed(val)})", RED)

    upd.bind("<Button-1>", upd_click)
    upd.bind("<Enter>", lambda e: upd.config(fg=TEXT) if str(upd.cget("cursor")) else None)
    upd.bind("<Leave>", lambda e: upd.config(fg=upd_col[0]))
    if REPO and FROZEN:
        upd_show("Check for updates")
        upd_work(latest_release)  # quiet check at start
        startup_check = [True]
    else:
        startup_check = [False]
        upd.config(text=f"v{VERSION}" + ("" if FROZEN else "  \u00b7  updates work in the .exe"))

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
        while True:  # F5, tray clicks, second launches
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
        slow, fast = (math.sin(now * 3) + 1) / 2, (math.sin(now * 8) + 1) / 2
        if engine.capture in slots:  # the slot waiting for a key pulses
            s = slots[engine.capture]
            s["badge"].config(bg=mix(BG, ACCENT, 0.12 + 0.3 * fast), fg=ACCENT)
            s["name"].config(fg=mix(MUTED, ACCENT, fast))

        mark, col, pulse = "\u25cf", MUTED, None
        if engine.hook_error:
            text, col = "Input hook failed - try Run as administrator", RED
        elif not engine.enabled:
            text, col = f"Auto features OFF (keybinds still on) - {cfg['toggle_name']}", RED
        elif engine.capture is not None:
            text, col, pulse = "Listening for a key\u2026", ACCENT, fast
        elif engine.chat:
            text, col = "Paused while chatting (Enter / Esc)", AMBER
        elif not cfg["only_roblox"]:
            text, col, pulse = "Active everywhere", GREEN, slow
        elif engine.focused():
            text, col, pulse = "Active in Roblox", GREEN, slow
        else:
            text, mark = "Waiting for Roblox window", "\u25cb"
        update_dot()
        status.config(text=text, fg=col)
        dot.config(text=mark, fg=col if pulse is None else mix(mix(col, BG, 0.65), col, pulse))
        root.after(40, tick)

    show("Settings")
    refresh_slots()
    tick()
    root.update_idletasks()
    try:  # dark title bar on Windows 10/11
        ctypes.windll.dwmapi.DwmSetWindowAttribute(mine(), 20, ctypes.byref(ctypes.c_int(1)), 4)
    except (AttributeError, OSError):
        pass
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
    from PIL import Image, ImageDraw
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

    # gank: the combat marker (muted red band right above the black health bar) at any screen size
    for W_, H_ in ((1920, 1080), (1280, 720)):
        k = W_ / 1920
        scr = Image.new("RGB", (W_, H_), (24, 34, 70))
        d = ImageDraw.Draw(scr)
        d.rectangle((0, round(70 * k), round(800 * k), round(110 * k)), fill=(10, 10, 10))  # health bar
        assert not in_combat(scr), W_
        d.rectangle((round(30 * k), round(15 * k), round(500 * k), round(66 * k)), fill=(152, 64, 62))
        assert in_combat(scr), W_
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
