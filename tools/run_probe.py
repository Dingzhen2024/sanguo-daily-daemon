# -*- coding: utf-8 -*-
"""Self-contained probe for the sanguo-daemon.

Owns: tools/run_probe.py (FlowDaemon package). Per ARCH_SPEC.md §6 / §6B.

- Lists visible windows of the current session (metadata only, no image capture
  of QQ / game windows unless explicitly allowed).
- Read-only PrintWindow benchmark on the game window, or on an owned self-test
  window when --own-test-window-only is given.
- Real SendInput click test behind a three-way hard gate:
    1) explicit --allow-self-window-input
    2) current session != console session (physical desktop)
    3) target hwnd is the owned self-test window created by this process
  Otherwise no real SendInput / SetCursorPos is called at all.

Run from D:\\sanguo_daemon with the venv python. Offline self-test in Session 5:
    D:\\sanguo_daemon\\.venv\\Scripts\\python.exe -B D:\\sanguo_daemon\\tools\\run_probe.py --own-test-window-only
"""

import argparse
import ctypes
import json
import os
import statistics
import sys
import time
from ctypes import wintypes

# Python 3.14 wintypes may lack LRESULT/WPARAM/LPARAM; define safe aliases.
LRESULT = getattr(wintypes, "LRESULT", ctypes.c_ssize_t)
WPARAM = getattr(wintypes, "WPARAM", ctypes.c_size_t)
LPARAM = getattr(wintypes, "LPARAM", ctypes.c_ssize_t)

sys.path.insert(0, r"D:\sanguo_daemon")

# ---------------------------------------------------------------------------
# DPI awareness: first thing this process does.
# ---------------------------------------------------------------------------

def _set_dpi_awareness():
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return True
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            return True
        except Exception:
            return False


DPI_OK = _set_dpi_awareness()

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32

# ---- ctypes signatures (64-bit safe) --------------------------------------

user32.GetCurrentProcessId = kernel32.GetCurrentProcessId
kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD

user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = wintypes.INT
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, wintypes.INT]
user32.GetWindowTextW.restype = wintypes.INT
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, wintypes.INT]
user32.GetClassNameW.restype = wintypes.INT
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = wintypes.INT
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                              WPARAM, LPARAM)
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                  WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, wintypes.INT, wintypes.INT]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                             wintypes.LPVOID, wintypes.LPVOID, wintypes.UINT]
gdi32.GetDIBits.restype = wintypes.INT

user32.SetProcessDPIAware.argtypes = []
user32.SetProcessDPIAware.restype = wintypes.BOOL

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wintypes.HCURSOR
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = wintypes.HGDIOBJ
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi32.BitBlt.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = ctypes.c_uint64


def _handle(h):
    """GDI/USER handles may come back with stale high bits in RAX on this
    build; the valid opaque handle lives in the low 32 bits. Mask to be safe."""
    return int(h) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Session / screen helpers
# ---------------------------------------------------------------------------

def current_session_id():
    pid = kernel32.GetCurrentProcessId()
    sid = wintypes.DWORD()
    kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid))
    return sid.value


def console_session_id():
    return kernel32.WTSGetActiveConsoleSessionId()


def screen_size():
    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)
    return sw, sh


EXCLUDE_CLS = {
    "progman", "shell_traywnd", "shell_secondarytraywnd", "workerw",
    "inputhost", "windows.inputexperience", "applicationframehost",
    "casadiacad", "terminal", "openinputwindow",
    "thumbnaildevicehelperwnd", "pip.virtualcursorwindow",
    "computerusepiphhostwindow", "dummydwmlistenerwindow",
    "edgeuiinputtopwndclass", "ashotplugctrl", "internet explorer_hidden",
    "hookconfigcenterclass", "windows.ui.core.corewindow",
}
EXCLUDE_TITLE = {"program manager", "windows input experience", "casadia",
                 "terminal", "powershell", "cmd", "search", "startmenushell",
                 "pipvirtualcursor", "ashotplugctrl", "hook config center",
                 "settings", "设置"}


def _window_excluded(cls, title):
    c = (cls or "").lower()
    t = (title or "").lower()
    if c in EXCLUDE_CLS:
        return True
    for bad in EXCLUDE_TITLE:
        if bad in t:
            return True
    return False


def list_session_windows(session_id):
    pid_filter = session_id
    results = []

    def _enum_cb(hwnd, lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        sid = wintypes.DWORD()
        kernel32.ProcessIdToSessionId(pid.value, ctypes.byref(sid))
        if sid.value != pid_filter:
            return True
        if not user32.IsWindowVisible(hwnd):
            return True
        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        title_len = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(max(1, title_len + 1))
        user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
        rect = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        cls = cls_buf.value
        title = title_buf.value
        if _window_excluded(cls, title):
            return True
        results.append({
            "hwnd": int(hwnd),
            "pid": pid.value,
            "cls": cls,
            "title": title,
            "client_w": w,
            "client_h": h,
            "aspect": round(w / h, 3) if h > 0 else None,
        })
        return True

    cb = ENUMPROC(_enum_cb)
    _KEEPALIVE.append(cb)
    user32.EnumWindows(cb, 0)
    return results


def match_game_window(wins):
    for w in wins:
        if "三国杀" in (w.get("title") or ""):
            return w
    for w in wins:
        h = w.get("client_h") or 0
        asp = w.get("aspect")
        if 800 <= h <= 960 and asp is not None and 0.45 <= asp <= 0.52:
            return w
    return None


# ---------------------------------------------------------------------------
# Own self-test window
# ---------------------------------------------------------------------------

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HCURSOR),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, LPARAM)
user32.EnumWindows.argtypes = [ENUMPROC, LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
user32.UnregisterClassW.restype = wintypes.BOOL


def create_self_test_window():
    click_records = {"count": 0, "coords": []}
    class_name = "SanguoProbeSelfTestWnd"

    def _wndproc(hwnd, msg, wparam, lparam):
        if msg == 0x0201:  # WM_LBUTTONDOWN
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            click_records["count"] += 1
            click_records["coords"].append((x, y))
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    wndproc = WNDPROC(_wndproc)
    _KEEPALIVE.append(wndproc)
    hInstance = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.style = 0
    wc.lpfnWndProc = wndproc
    wc.cbClsExtra = 0
    wc.cbWndExtra = 0
    wc.hInstance = hInstance
    wc.hIcon = None
    wc.hCursor = ctypes.windll.user32.LoadCursorW(None, ctypes.c_void_p(32512))
    wc.hbrBackground = ctypes.windll.gdi32.GetStockObject(0)  # WHITE_BRUSH
    wc.lpszMenuName = None
    wc.lpszClassName = class_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(
        0, class_name, "Sanguo Probe SelfTest",
        0x80000000,  # WS_POPUP
        60, 60, 360, 280, None, None, hInstance, None)
    user32.ShowWindow(hwnd, 1)  # SW_SHOWNORMAL
    pump_messages(hwnd)
    return hwnd, click_records


def pump_messages(hwnd, limit=20):
    msg = MSG()
    n = 0
    while n < limit:
        if not user32.PeekMessageW(ctypes.byref(msg), hwnd, 0, 0, 1):  # PM_REMOVE
            break
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
        n += 1


# Keep window-procedure callbacks alive for the lifetime of the process; the
# registered WNDPROC must not be GC'd while the window still exists.
_KEEPALIVE = []


def destroy_self_test_window(hwnd):
    try:
        user32.DestroyWindow(hwnd)
    except Exception:
        pass
    try:
        user32.UnregisterClassW("SanguoProbeSelfTestWnd", kernel32.GetModuleHandleW(None))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Read-only capture + benchmark
# ---------------------------------------------------------------------------

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.ClientToScreen.restype = wintypes.BOOL

SRCCOPY = 0x00CC0020
PW_RENDERFULLCONTENT = 0x00000002


def _grab_bits(entry):
    import numpy as np
    w, h = entry["w"], entry["h"]
    bgra = np.empty((h, w, 4), dtype=np.uint8)
    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0
    got = gdi32.GetDIBits(wintypes.HDC(entry["memdc"]), wintypes.HBITMAP(entry["hbmp"]),
                          0, h, bgra.ctypes.data, ctypes.byref(bmi), 0)
    if got == 0:
        return None
    return bgra[:, :, :3][:, :, ::-1].copy()


def _frame_valid(bgr):
    """Match win32io.is_valid_frame_bgr: gray std >= 3.0 and mean >= 8.0."""
    import numpy as np
    if bgr is None:
        return False
    gray = bgr.mean(axis=2) if bgr.ndim == 3 else bgr
    return float(gray.std()) >= 3.0 and float(gray.mean()) >= 8.0


def capture_window(hwnd, cache):
    """Return (bgr, source). Source is ``printwindow2`` (primary) or
    ``fallback_bitblt`` (only used when PrintWindow(2) yields a near-black
    frame). BitBlt reads whatever overlays the target, so it can record an
    occluding window."""
    import numpy as np
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None, "none"
    key = (int(hwnd), w, h)
    entry = cache.get(key)
    if entry is None:
        src_dc = _handle(user32.GetDC(hwnd))
        memdc = _handle(gdi32.CreateCompatibleDC(wintypes.HDC(src_dc)))
        hbmp = _handle(gdi32.CreateCompatibleBitmap(wintypes.HDC(src_dc), w, h))
        gdi32.SelectObject(wintypes.HDC(memdc), wintypes.HGDIOBJ(hbmp))
        user32.ReleaseDC(hwnd, wintypes.HDC(src_dc))
        entry = {"memdc": memdc, "hbmp": hbmp, "w": w, "h": h}
        cache[key] = entry

    target = wintypes.HWND(hwnd)
    # Primary: PrintWindow with PW_RENDERFULLCONTENT (flag 2 only; flag 3
    # mixes PW_CLIENTONLY and crashes on some windows).
    user32.PrintWindow(target, wintypes.HDC(entry["memdc"]), PW_RENDERFULLCONTENT)
    bgr = _grab_bits(entry)
    if _frame_valid(bgr):
        return bgr, "printwindow2"

    # Fallback: BitBlt from the screen DC at the target's client origin.
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(target, ctypes.byref(pt))
    screen_dc = _handle(user32.GetDC(None))
    try:
        gdi32.BitBlt(wintypes.HDC(entry["memdc"]), 0, 0, w, h,
                     wintypes.HDC(screen_dc), pt.x, pt.y, SRCCOPY)
        bgr = _grab_bits(entry)
    finally:
        user32.ReleaseDC(None, wintypes.HDC(screen_dc))
    return bgr, "fallback_bitblt"


def free_cache(cache):
    for entry in cache.values():
        try:
            gdi32.DeleteObject(wintypes.HGDIOBJ(entry["hbmp"]))
            gdi32.DeleteDC(wintypes.HDC(entry["memdc"]))
        except Exception:
            pass


def benchmark(hwnd, frames, cache):
    import numpy as np
    pw2_times, fb_times = [], []
    pw2_valid, fb_valid = [], []
    pw2_bright, fb_bright = [], []
    all_valid, all_bright = [], []
    last_bgr = None
    for _ in range(frames):
        t0 = time.perf_counter()
        bgr, source = capture_window(hwnd, cache)
        t1 = time.perf_counter()
        ms = (t1 - t0) * 1000.0
        if bgr is not None:
            valid = _frame_valid(bgr)
            bright = float(np.mean(bgr > 20))
            all_valid.append(valid)
            all_bright.append(bright)
            last_bgr = bgr
            if source == "printwindow2":
                pw2_times.append(ms)
                pw2_valid.append(valid)
                pw2_bright.append(bright)
            else:
                fb_times.append(ms)
                fb_valid.append(valid)
                fb_bright.append(bright)

    def _agg(times, valid, bright):
        n = len(times)
        p50 = statistics.median(times) if times else 0.0
        return {
            "frames": n,
            "frame_ratio": round(n / frames, 4) if frames else 0.0,
            "nonblack_frame_ratio": round(sum(valid) / n, 4) if n else 0.0,
            "bright_pixel_mean": round(sum(bright) / n, 4) if n else 0.0,
            "p50_ms": round(p50, 3),
        }

    pw2 = _agg(pw2_times, pw2_valid, pw2_bright)
    fb = _agg(fb_times, fb_valid, fb_bright)
    pw2_p50 = statistics.median(pw2_times) if pw2_times else 0.0
    pw2_p95 = (sorted(pw2_times)[int(len(pw2_times) * 0.95) - 1]
               if pw2_times else 0.0)

    total = len(all_valid)
    bench = {
        "frames": frames,
        "nonblack_frame_ratio": round(sum(all_valid) / total, 4) if total else 0.0,
        # compat alias: same value as nonblack_frame_ratio.
        "nonblack_ratio": round(sum(all_valid) / total, 4) if total else 0.0,
        "bright_pixel_mean": round(sum(all_bright) / total, 4) if total else 0.0,
        # fps / latency are computed from PrintWindow(2) samples only.
        "fps": round(1000.0 / pw2_p50, 2) if pw2_p50 > 0 else 0.0,
        "p50_ms": round(pw2_p50, 3),
        "p95_ms": round(pw2_p95, 3),
        "printwindow2": pw2,
        "fallback_bitblt": fb,
        "note": ("fallback_bitblt captures whatever overlays the target window; "
                 "an occluding window may be recorded instead of the target."),
    }
    return bench, last_bgr


def save_evidence_bgr(bgr, evidence_dir, tag):
    import cv2
    if bgr is None:
        return None
    os.makedirs(evidence_dir, exist_ok=True)
    path = os.path.join(evidence_dir, "probe_%s.png" % tag)
    cv2.imencode(".png", bgr)[1].tofile(path)
    return path


# ---------------------------------------------------------------------------
# SendInput self-test (only behind the three-way gate)
# ---------------------------------------------------------------------------

def sendinput_self_test(test_hwnd, click_records, clicks=30):
    """Real clicks on the owned window. Called only when the gate passes."""
    results = {"skipped": False, "clicks": 0, "hits": 0,
               "latency_p50_ms": None, "latency_p95_ms": None, "errors": []}
    try:
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class _INPUT(ctypes.Structure):
            class _U(ctypes.Union):
                _fields_ = [("mi", MOUSEINPUT)]
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]

        latencies = []
        user32.SetForegroundWindow(test_hwnd)
        target_x, target_y = 180, 140
        rect = wintypes.RECT()
        user32.GetClientRect(test_hwnd, ctypes.byref(rect))
        # client -> screen
        pt = wintypes.POINT(target_x, target_y)
        user32.ClientToScreen(test_hwnd, ctypes.byref(pt))

        # Safety gate: the owned window must be foreground and the target point
        # must hit it (not be covered by another window). Never click blind.
        fg = _handle(user32.GetForegroundWindow())
        under = _handle(user32.WindowFromPoint(pt))
        if fg != int(_handle(test_hwnd)) or under != int(_handle(test_hwnd)):
            results["skipped"] = True
            results["errors"].append(
                "own_window_not_foreground_or_occluded: fg=%s under=%s"
                % (fg, under))
            return results

        for i in range(clicks):
            t0 = time.perf_counter()
            user32.SetCursorPos(pt.x, pt.y)
            inp_down = _INPUT(type=0)
            inp_down.u.mi.dx = 0
            inp_down.u.mi.dy = 0
            inp_down.u.mi.dwFlags = 0x0002  # MOUSEEVENTF_LEFTDOWN
            inp_up = _INPUT(type=0)
            inp_up.u.mi.dwFlags = 0x0004  # MOUSEEVENTF_LEFTUP
            user32.SendInput(1, ctypes.byref(inp_down), ctypes.sizeof(_INPUT))
            time.sleep(0.01)
            user32.SendInput(1, ctypes.byref(inp_up), ctypes.sizeof(_INPUT))
            t1 = time.perf_counter()
            latencies.append((t1 - t0) * 1000.0)
            pump_messages(test_hwnd)
            results["clicks"] += 1
        results["hits"] = click_records["count"]
        if latencies:
            latencies.sort()
            results["latency_p50_ms"] = round(statistics.median(latencies), 3)
            results["latency_p95_ms"] = round(
                latencies[int(len(latencies) * 0.95) - 1], 3)
    except Exception as e:
        results["errors"].append("%s: %s" % (type(e).__name__, e))
    return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-self-window-input", action="store_true")
    ap.add_argument("--own-test-window-only", action="store_true")
    ap.add_argument("--frames", type=int, default=100)
    args = ap.parse_args(argv)

    evidence_dir = r"D:\sanguo_daemon\evidence"
    result_path = r"D:\sanguo_daemon\probe_result.json"
    os.makedirs(evidence_dir, exist_ok=True)

    session_id = current_session_id()
    console = console_session_id()
    sw, sh = screen_size()

    result = {
        "session_id": session_id,
        "console_session_id": console,
        "dpi_awareness_ok": DPI_OK,
        "screen_size_dpi_aware": [sw, sh],
        "own_test_window_only": args.own_test_window_only,
        "game_window_found": False,
        "game_window": None,
        "windows": [],
        "benchmark_target": None,
        "target_hwnd": None,
        "benchmark": None,
        "yuanbao_reading": None,
        "vision_state": None,
        "evidence_files": [],
        "sendinput_test": {"skipped": True, "reason": "not run"},
    }

    own_hwnd = None
    click_records = {"count": 0, "coords": []}
    capture_cache = {}

    try:
        wins = list_session_windows(session_id)
        result["windows"] = wins
        game = match_game_window(wins) if not args.own_test_window_only else None
        if game is not None:
            result["game_window_found"] = True
            result["game_window"] = game

        # Create the owned self-test window (always, for cleanup symmetry).
        own_hwnd, click_records = create_self_test_window()

        target_hwnd = None
        if result["game_window_found"] and not args.own_test_window_only:
            target_hwnd = game["hwnd"]
            result["benchmark_target"] = "game"
        else:
            target_hwnd = own_hwnd
            result["benchmark_target"] = "own_window"
        result["target_hwnd"] = target_hwnd

        bench, bgr = benchmark(target_hwnd, args.frames, capture_cache)
        result["benchmark"] = bench
        if bgr is not None:
            path = save_evidence_bgr(bgr, evidence_dir, "benchmark")
            if path:
                result["evidence_files"].append(path)

        # Vision probe (optional; parallel package may not be ready yet).
        try:
            import numpy as np
            from src.vision import VisionEngine
            vision = VisionEngine()
            can = bgr
            if can is not None:
                yb, score = vision.read_yuanbao(can)
                result["yuanbao_reading"] = {"yb": yb, "score": round(score, 3)}
                obs = vision.recognize_canonical(can)
                result["vision_state"] = getattr(obs, "state", None) or (
                    obs.get("state") if isinstance(obs, dict) else None)
        except Exception as e:
            result["vision_state"] = "vision_unavailable: %s" % e

        # SendInput gate (independent of the benchmark target window). The
        # self-test only ever clicks the owned self-test window; verify it
        # belongs to this process, runs off the physical console session, and
        # is explicitly enabled.
        own_pid = None
        if own_hwnd is not None:
            pid_dw = wintypes.DWORD()
            user32.GetWindowThreadProcessId(
                wintypes.HWND(own_hwnd), ctypes.byref(pid_dw))
            own_pid = pid_dw.value
        gate = {
            "explicit_flag": bool(args.allow_self_window_input),
            "session_not_console": session_id != console,
            "own_window_present": own_hwnd is not None,
            "own_window_owned_by_pid": own_pid == os.getpid(),
        }
        if all(gate.values()):
            result["sendinput_test"] = sendinput_self_test(own_hwnd, click_records)
        else:
            result["sendinput_test"] = {
                "skipped": True,
                "reason": "gate_not_passed: %s" % gate,
            }
    except Exception as e:
        result["fatal_error"] = "%s: %s" % (type(e).__name__, e)
    finally:
        free_cache(capture_cache)
        if own_hwnd is not None:
            destroy_self_test_window(own_hwnd)

    try:
        tmp = result_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        os.replace(tmp, result_path)
    except Exception:
        pass

    # Minimal stdout summary (harmless under pythonw; guarded by wrapper).
    try:
        print("probe done: session=%s game=%s sendinput_skipped=%s" % (
            session_id, result["game_window_found"],
            result["sendinput_test"].get("skipped")))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
