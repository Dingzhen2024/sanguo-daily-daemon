# -*- coding: utf-8 -*-
"""Pure ctypes Win32 layer for the sanguo_daemon daemon.

Contract: ARCH_SPEC.md section 2 and 6B.

Safety red lines
----------------
* No real ``SendInput`` / ``mouse_event`` / ``SetCursorPos`` / ``keybd_event``
  is ever triggered from offline unit tests. Every real input method starts
  with :meth:`Win32IO.ensure_live_input_allowed`, which refuses when the
  current session is the physical console session.
* Session ids are resolved dynamically (``os.getpid()`` ->
  ``ProcessIdToSessionId``); no session number (5 / 7 / 8 ...) is hard-coded.
* Process termination only targets PIDs that are re-verified to belong to the
  requested session; never a global name-based kill.

Notes on system windows
------------------------
``Progman`` / ``Shell_TrayWnd`` / ``WorkerW`` / input-experience windows etc.
are shell-owned; ``PrintWindow`` on them typically returns a fully black frame
(std == 0). Enumeration keeps them by default (``exclude_system_windows=False``)
so the launcher can inspect the full desktop; callers that only look for the
game window should filter by PID / title / narrow client aspect ratio.
"""

import ctypes
import ctypes.wintypes as w
import dataclasses
import os
import time
from collections import deque
from typing import Optional, Sequence, Tuple, List, Dict, Any

import numpy as np

# ---------------------------------------------------------------------------
# Win32 constants
# ---------------------------------------------------------------------------
WM_CLOSE = 0x0010

PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002

SW_RESTORE = 9
SW_MINIMIZE = 6
SW_SHOW = 5

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
KEYEVENTF_KEYUP = 0x0002

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000

TH32CS_SNAPPROCESS = 0x00000002
ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x00000102
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0000
IDI_ARROW = 32512

PM_REMOVE = 0x0001

# Class names of shell / system windows that PrintWindow renders as black.
SYSTEM_WINDOW_CLASSES = frozenset({
    "Progman", "Program Manager", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "WorkerW", "Windows.UI.Core.CoreWindow", "InputHost", "Cascadia",
    "ApplicationFrameWindow",
})

# ---------------------------------------------------------------------------
# DLL handles
# ---------------------------------------------------------------------------
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
try:
    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
except OSError:  # pragma: no cover - wtsapi32 present on supported Windows
    wtsapi32 = None


# ---------------------------------------------------------------------------
# Structures
# ---------------------------------------------------------------------------
class RECT(ctypes.Structure):
    _fields_ = [
        ("left", w.LONG), ("top", w.LONG),
        ("right", w.LONG), ("bottom", w.LONG),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD),
        ("dwFlags", w.DWORD), ("dwTime", w.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD),
        ("dwTime", w.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    """64-bit INPUT: 4 (type) + 4 pad + 32 (union) = 40 bytes."""
    _fields_ = [("type", w.DWORD), ("_u", _INPUT_UNION)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
        ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
        ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG),
        ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
        ("biClrImportant", w.DWORD),
    ]


class RGBQUAD(ctypes.Structure):
    _fields_ = [
        ("rgbBlue", w.BYTE), ("rgbGreen", w.BYTE),
        ("rgbRed", w.BYTE), ("rgbReserved", w.BYTE),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", RGBQUAD * 1)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("dwTime", w.DWORD)]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", w.DWORD), ("cntUsage", w.DWORD),
        ("th32ProcessID", w.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_size_t)),
        ("th32ModuleID", w.DWORD), ("cntThreads", w.DWORD),
        ("th32ParentProcessID", w.DWORD), ("pcPriClassBase", w.LONG),
        ("dwFlags", w.DWORD), ("szExeFile", ctypes.c_wchar * 260),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", w.HWND), ("message", w.UINT),
        ("wParam", w.WPARAM), ("lParam", w.LPARAM),
        ("time", w.DWORD), ("pt", POINT),
    ]


LRESULT = ctypes.c_ssize_t
WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


# ---------------------------------------------------------------------------
# Function prototypes (argtypes / restype explicit, 64-bit safe)
# ---------------------------------------------------------------------------
kernel32.GetCurrentProcessId.argtypes = []
kernel32.GetCurrentProcessId.restype = w.DWORD

kernel32.ProcessIdToSessionId.argtypes = [w.DWORD, ctypes.POINTER(w.DWORD)]
kernel32.ProcessIdToSessionId.restype = w.BOOL

kernel32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = w.HANDLE

kernel32.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = w.BOOL
kernel32.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = w.BOOL

kernel32.CloseHandle.argtypes = [w.HANDLE]
kernel32.CloseHandle.restype = w.BOOL

kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
kernel32.OpenProcess.restype = w.HANDLE

kernel32.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
kernel32.TerminateProcess.restype = w.BOOL

kernel32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
kernel32.WaitForSingleObject.restype = w.DWORD

kernel32.GetLastError.argtypes = []
kernel32.GetLastError.restype = w.DWORD

# user32 prototypes
user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
user32.GetWindowThreadProcessId.restype = w.DWORD

user32.IsIconic.argtypes = [w.HWND]
user32.IsIconic.restype = w.BOOL
user32.IsWindowVisible.argtypes = [w.HWND]
user32.IsWindowVisible.restype = w.BOOL

user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = w.BOOL
user32.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.restype = w.BOOL
user32.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(POINT)]
user32.ClientToScreen.restype = w.BOOL

user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = w.BOOL
user32.SetCursorPos.argtypes = [w.LONG, w.LONG]
user32.SetCursorPos.restype = w.BOOL
user32.WindowFromPoint.argtypes = [POINT]
user32.WindowFromPoint.restype = w.HWND

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = w.HWND
user32.SetForegroundWindow.argtypes = [w.HWND]
user32.SetForegroundWindow.restype = w.BOOL

user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int

user32.PrintWindow.argtypes = [w.HWND, w.HDC, w.UINT]
user32.PrintWindow.restype = w.BOOL

user32.GetDC.argtypes = [w.HWND]
user32.GetDC.restype = w.HDC
user32.GetWindowDC.argtypes = [w.HWND]
user32.GetWindowDC.restype = w.HDC
user32.GetDCEx.argtypes = [w.HWND, w.HRGN, w.DWORD]
user32.GetDCEx.restype = w.HDC
user32.ReleaseDC.argtypes = [w.HWND, w.HDC]
user32.ReleaseDC.restype = ctypes.c_int

gdi32.BitBlt.argtypes = [
    w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD,
]
gdi32.BitBlt.restype = w.BOOL

user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = w.UINT

user32.EnumWindows.argtypes = [WNDENUMPROC, w.LPARAM]
user32.EnumWindows.restype = w.BOOL

gdi32.CreateCompatibleDC.argtypes = [w.HDC]
gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateCompatibleBitmap.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = w.HBITMAP
gdi32.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
gdi32.SelectObject.restype = w.HGDIOBJ
gdi32.DeleteObject.argtypes = [w.HGDIOBJ]
gdi32.DeleteObject.restype = w.BOOL
gdi32.DeleteDC.argtypes = [w.HDC]
gdi32.DeleteDC.restype = w.BOOL

gdi32.GetDIBits.argtypes = [
    w.HDC, w.HBITMAP, w.UINT, w.UINT, w.LPVOID,
    ctypes.POINTER(BITMAPINFO), w.UINT,
]
gdi32.GetDIBits.restype = ctypes.c_int

user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

user32.SetWindowPos.argtypes = [
    w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, w.UINT,
]
user32.SetWindowPos.restype = w.BOOL
user32.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
user32.ShowWindow.restype = w.BOOL
user32.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
user32.AttachThreadInput.restype = w.BOOL

user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.PostMessageW.restype = w.BOOL

user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
user32.GetLastInputInfo.restype = w.BOOL

kernel32.CreateMutexW.argtypes = [w.LPVOID, w.BOOL, w.LPCWSTR]
kernel32.CreateMutexW.restype = w.HANDLE

user32.GetDpiForWindow.argtypes = [w.HWND]
user32.GetDpiForWindow.restype = w.UINT

user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetProcessDpiAwarenessContext.restype = w.BOOL
user32.SetProcessDPIAware.argtypes = []
user32.SetProcessDPIAware.restype = w.BOOL

user32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DefWindowProcW.restype = LRESULT

user32.LoadCursorW.argtypes = [w.HINSTANCE, w.LPVOID]
user32.LoadCursorW.restype = w.HCURSOR

user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), w.HWND, w.UINT, w.UINT, w.UINT]
user32.PeekMessageW.restype = w.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.TranslateMessage.restype = w.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.restype = LRESULT

kernel32.WTSGetActiveConsoleSessionId.argtypes = []
kernel32.WTSGetActiveConsoleSessionId.restype = w.DWORD


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------
class SafetyError(RuntimeError):
    """Raised when a requested operation would violate a hard safety gate."""


class CaptureError(RuntimeError):
    """Raised when a window frame cannot be captured."""


# ---------------------------------------------------------------------------
# DPI awareness (must run before any GetWindowRect, see 6B.1)
# ---------------------------------------------------------------------------
def _set_dpi_awareness() -> bool:
    """PerMonitorV2 first, fall back to system DPI aware. Never raises."""
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except (AttributeError, OSError):
        pass
    try:
        return bool(user32.SetProcessDPIAware())
    except (AttributeError, OSError):
        return False


# Apply at import time: any module that imports win32io becomes DPI aware
# before it touches window geometry.
_set_dpi_awareness()


def set_dpi_awareness() -> bool:
    """Public re-entry point (idempotent; repeated calls are harmless)."""
    return _set_dpi_awareness()


# ---------------------------------------------------------------------------
# Module-level session helpers
# ---------------------------------------------------------------------------
def get_current_session_id() -> int:
    """Session id of the calling process (uses os.getpid(), see 6B.2)."""
    sid = w.DWORD(0)
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
        return -1
    return sid.value


def get_console_session_id() -> int:
    """Physical console session id; falls back to current session if unavailable."""
    try:
        return int(kernel32.WTSGetActiveConsoleSessionId())
    except (AttributeError, OSError):
        return get_current_session_id()


def pid_session_id(pid: int) -> int:
    sid = w.DWORD(0)
    if not kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
        return -1
    return sid.value


def sizeof_input() -> int:
    """Size of the INPUT struct; must be 40 on 64-bit Python."""
    return ctypes.sizeof(INPUT)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class WinInfo:
    hwnd: int
    pid: int
    cls: str
    title: str
    visible: bool
    client_rect: Tuple[int, int, int, int]  # screen coords (l, t, r, b)
    client_size: Tuple[int, int]
    session_id: int
    is_iconic: bool


@dataclasses.dataclass
class ProcInfo:
    pid: int
    ppid: int
    session_id: int
    name: str


@dataclasses.dataclass
class Frame:
    hwnd: int
    bgr: np.ndarray
    captured_mono: float
    width: int
    height: int
    dpi: int
    seq: int
    source: str = "printwindow2"

    @property
    def age_ms(self) -> float:
        return (time.monotonic() - self.captured_mono) * 1000.0

    @property
    def gray(self) -> np.ndarray:
        cached = getattr(self, "_gray", None)
        if cached is None:
            cached = np.asarray(self.bgr, dtype=np.uint8)
            if cached.ndim == 3:
                cached = cached.mean(axis=2)
            self._gray = cached
        return cached


@dataclasses.dataclass
class WindowFingerprint:
    hwnd: int
    pid: int
    client_w: int
    client_h: int
    dpi: int


# ---------------------------------------------------------------------------
# Window / process enumeration
# ---------------------------------------------------------------------------
def enum_session_windows(
    session_id: Optional[int] = None,
    include_invisible: bool = False,
    exclude_system_windows: bool = False,
) -> List[WinInfo]:
    """Enumerate top-level windows belonging to ``session_id`` (default self)."""
    target_sid = session_id if session_id is not None else get_current_session_id()
    out: List[WinInfo] = []

    def _cb(hwnd: w.HWND, _lparam: w.LPARAM) -> w.BOOL:
        pid = w.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        sid = pid_session_id(pid.value)
        if sid != target_sid:
            return True
        visible = bool(user32.IsWindowVisible(hwnd))
        if not include_invisible and not visible:
            return True

        cls_buf = ctypes.create_unicode_buffer(256)
        title_buf = ctypes.create_unicode_buffer(512)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        user32.GetWindowTextW(hwnd, title_buf, 512)
        cls = cls_buf.value
        title = title_buf.value

        if exclude_system_windows and cls in SYSTEM_WINDOW_CLASSES:
            return True

        rc = RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rc))
        cw = rc.right - rc.left
        ch = rc.bottom - rc.top
        tl = POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(tl))
        br = POINT(cw, ch)
        user32.ClientToScreen(hwnd, ctypes.byref(br))
        client_rect = (tl.x, tl.y, br.x, br.y)

        out.append(WinInfo(
            hwnd=int(hwnd), pid=pid.value, cls=cls, title=title, visible=visible,
            client_rect=client_rect, client_size=(cw, ch), session_id=sid,
            is_iconic=bool(user32.IsIconic(hwnd)),
        ))
        return True

    enum_proc = WNDENUMPROC(_cb)
    user32.EnumWindows(enum_proc, 0)
    return out


def enum_session_processes(
    session_id: Optional[int] = None,
    name_filter: Optional[Sequence[str]] = None,
) -> List[ProcInfo]:
    """Toolhelp32 snapshot; every PID is re-verified against its session id."""
    target_sid = session_id if session_id is not None else get_current_session_id()
    if isinstance(name_filter, str):
        name_filter = [name_filter]
    names = {n.lower() for n in (name_filter or [])}
    out: List[ProcInfo] = []

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap:
        return out
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            sid = pid_session_id(entry.th32ProcessID)
            name = entry.szExeFile or ""
            if sid == target_sid:
                if not names or name.lower() in names:
                    out.append(ProcInfo(
                        pid=entry.th32ProcessID, ppid=entry.th32ParentProcessID,
                        session_id=sid, name=name,
                    ))
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return out


def pid_is_alive(pid: int) -> bool:
    """True if the process exists and has not exited."""
    if pid <= 0:
        return False
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        r = kernel32.WaitForSingleObject(handle, 0)
        return r == WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


def terminate_session_processes(
    names: Sequence[str] = ("QQ.exe",),
    session_id: Optional[int] = None,
    exclude_pids: Sequence[int] = (),
    dry_run: bool = True,
    timeout_s: float = 15.0,
) -> Dict[str, Any]:
    """Terminate matching processes that belong to the requested session.

    Hard gate: targeting the physical console session is always refused, even
    in dry_run. Real termination re-checks the PID session before
    ``TerminateProcess``. Never uses ``taskkill /IM`` or a global name kill.
    """
    sid = session_id if session_id is not None else get_current_session_id()
    refused: Dict[str, Any] = {
        "ok": False, "session_id": sid, "planned_pids": [],
        "terminated_pids": [], "remaining_pids": [],
        "reason": "refuse_console_session_termination",
    }
    if sid == get_console_session_id():
        return refused

    if isinstance(names, str):
        names = [names]
    name_set = {n.lower() for n in names}
    exclude = {int(p) for p in exclude_pids}
    exclude.add(os.getpid())

    # Exclude our own parent chain.
    proc_map = {p.pid: p.ppid for p in enum_session_processes(sid)}
    parent = proc_map.get(os.getpid())
    guard = 0
    while parent and guard < 64:
        exclude.add(parent)
        parent = proc_map.get(parent)
        guard += 1

    candidates = [
        p.pid for p in enum_session_processes(sid)
        if p.name.lower() in name_set and p.pid not in exclude
        and pid_session_id(p.pid) == sid  # double-verify session
    ]
    planned: List[int] = list(candidates)

    if dry_run:
        return {
            "ok": True, "session_id": sid, "planned_pids": planned,
            "terminated_pids": [], "remaining_pids": planned,
            "reason": "dry_run",
        }

    terminated: List[int] = []
    for pid in planned:
        # Re-verify session right before termination.
        if pid_session_id(pid) != sid:
            continue
        handle = kernel32.OpenProcess(
            PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid,
        )
        if not handle:
            continue
        try:
            if kernel32.TerminateProcess(handle, 1):
                terminated.append(pid)
        finally:
            kernel32.CloseHandle(handle)

    remaining = [p for p in planned if p not in terminated]
    return {
        "ok": len(remaining) == 0, "session_id": sid,
        "planned_pids": planned, "terminated_pids": terminated,
        "remaining_pids": remaining, "reason": "terminated",
    }


# ---------------------------------------------------------------------------
# Frame validation
# ---------------------------------------------------------------------------
def is_valid_frame_bgr(bgr: Any) -> Tuple[bool, str]:
    """Reject black / flat frames. Returns (ok, reason)."""
    if bgr is None:
        return False, "frame_bgr_none"
    arr = np.asarray(bgr)
    if arr.ndim != 3:
        return False, "frame_bgr_not_3ch"
    if arr.shape[0] == 0 or arr.shape[1] == 0:
        return False, "frame_bgr_empty"
    gray = arr.mean(axis=2) if arr.ndim == 3 else arr
    if float(gray.std()) < 3.0:
        return False, "std_below_3"
    if float(gray.mean()) < 8.0:
        return False, "near_black"
    return True, "ok"


# ---------------------------------------------------------------------------
# Win32IO facade
# ---------------------------------------------------------------------------
class Win32IO:
    """Thin ctypes facade. Holds cached GDI objects for repeated captures."""

    def __init__(self, session_id: Optional[int] = None):
        # 6B.1: DPI awareness first, before any geometry query.
        _set_dpi_awareness()
        self.session_id = session_id if session_id is not None else get_current_session_id()
        self._seq = 0
        self._gdi_cache: Dict[Tuple[int, int, int], Dict[str, Any]] = {}
        self._own_li_ticks: deque = deque(maxlen=64)
        self._last_li_ticks: Optional[int] = None
        self._last_external_change_mono: Optional[float] = None
        # Explicit opt-in only (trial phase on the real desktop, session 5):
        # run_live.py --allow-console sets this True after the user's
        # "直接跑，试验阶段不要怕误消费" authorisation (2026-12-27).
        self.allow_console_session: bool = False

    # -- adapter-compatible delegates (used by flow.py / launcher.py / main.py) --
    def enum_session_windows(self, session_id=None, **kw):
        kw.setdefault("exclude_system_windows", False)
        return enum_session_windows(
            session_id=session_id if session_id is not None else self.session_id, **kw)

    def enum_session_processes(self, session_id=None, name_filter=None, **kw):
        if isinstance(name_filter, str):
            name_filter = [name_filter]
        return enum_session_processes(
            session_id=session_id if session_id is not None else self.session_id,
            name_filter=name_filter, **kw)

    def terminate_session_processes(self, names=("QQ.exe",), session_id=None, dry_run=True, **kw):
        if isinstance(names, str):
            names = [names]
        return terminate_session_processes(
            names=names,
            session_id=session_id if session_id is not None else self.session_id,
            dry_run=dry_run, **kw)

    def spawn(self, exe, workdir=None, **kw):
        import subprocess
        return subprocess.Popen([exe], cwd=workdir) if workdir else subprocess.Popen([exe])

    # -- safety gate -------------------------------------------------------
    def ensure_live_input_allowed(self) -> bool:
        """Only return True off the physical console session, unless the caller
        explicitly opted in via ``allow_console_session`` (live trial)."""
        if self.session_id != get_console_session_id():
            return True
        if getattr(self, "allow_console_session", False):
            return True
        raise SafetyError("Refusing real SendInput in physical console session")

    # -- window queries ----------------------------------------------------
    def _hwnd_rect(self, hwnd: int) -> Optional[RECT]:
        rc = RECT()
        if not user32.GetWindowRect(w.HWND(hwnd), ctypes.byref(rc)):
            return None
        return rc

    def get_window_info(self, hwnd: int) -> Optional[WinInfo]:
        if not hwnd:
            return None
        pid = w.DWORD(0)
        user32.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(pid))
        rc = self._hwnd_rect(hwnd)
        if rc is None:
            return None
        cr = RECT()
        user32.GetClientRect(w.HWND(hwnd), ctypes.byref(cr))
        cls_buf = ctypes.create_unicode_buffer(256)
        title_buf = ctypes.create_unicode_buffer(512)
        user32.GetClassNameW(w.HWND(hwnd), cls_buf, 256)
        user32.GetWindowTextW(w.HWND(hwnd), title_buf, 512)
        tl = POINT(0, 0)
        br = POINT(cr.right - cr.left, cr.bottom - cr.top)
        user32.ClientToScreen(w.HWND(hwnd), ctypes.byref(tl))
        user32.ClientToScreen(w.HWND(hwnd), ctypes.byref(br))
        return WinInfo(
            hwnd=hwnd, pid=pid.value, cls=cls_buf.value, title=title_buf.value,
            visible=bool(user32.IsWindowVisible(w.HWND(hwnd))),
            client_rect=(tl.x, tl.y, br.x, br.y),
            client_size=(cr.right - cr.left, cr.bottom - cr.top),
            session_id=pid_session_id(pid.value),
            is_iconic=bool(user32.IsIconic(w.HWND(hwnd))),
        )

    def get_client_size(self, hwnd: int) -> Tuple[int, int]:
        rc = RECT()
        if not user32.GetClientRect(w.HWND(hwnd), ctypes.byref(rc)):
            return (0, 0)
        return rc.right - rc.left, rc.bottom - rc.top

    def get_client_rect_screen(self, hwnd: int) -> Tuple[int, int, int, int]:
        cr = RECT()
        user32.GetClientRect(w.HWND(hwnd), ctypes.byref(cr))
        tl = POINT(0, 0)
        br = POINT(cr.right - cr.left, cr.bottom - cr.top)
        user32.ClientToScreen(w.HWND(hwnd), ctypes.byref(tl))
        user32.ClientToScreen(w.HWND(hwnd), ctypes.byref(br))
        return (tl.x, tl.y, br.x, br.y)

    def get_window_dpi(self, hwnd: int) -> int:
        try:
            dpi = user32.GetDpiForWindow(w.HWND(hwnd))
            return int(dpi) if dpi else 96
        except (AttributeError, OSError):
            return 96

    def is_minimized(self, hwnd: int) -> bool:
        return bool(user32.IsIconic(w.HWND(hwnd)))

    def foreground_hwnd(self) -> int:
        return int(user32.GetForegroundWindow())

    def set_foreground(self, hwnd: int) -> bool:
        if not hwnd:
            return False
        target = w.HWND(hwnd)
        cur_thread = kernel32.GetCurrentProcessId()
        fg = user32.GetForegroundWindow()
        fg_thread = user32.GetWindowThreadProcessId(fg, None)
        user32.AttachThreadInput(fg_thread, cur_thread, True)
        user32.ShowWindow(target, SW_RESTORE)
        ok = user32.SetForegroundWindow(target)  # type: ignore[attr-defined]
        user32.AttachThreadInput(fg_thread, cur_thread, False)
        return bool(ok)

    def restore_and_place(
        self, hwnd: int, x: Optional[int] = None, y: Optional[int] = None,
        w: Optional[int] = None, h: Optional[int] = None,
    ) -> bool:
        if not hwnd:
            return False
        target = ctypes.wintypes.HWND(hwnd)
        user32.ShowWindow(target, SW_RESTORE)
        if x is None or y is None or w is None or h is None:
            rc = self._hwnd_rect(hwnd)
            if rc is not None:
                x = x if x is not None else rc.left
                y = y if y is not None else rc.top
                w = w if w is not None else rc.right - rc.left
                h = h if h is not None else rc.bottom - rc.top
        SWP_NOZORDER = 0x0004
        return bool(user32.SetWindowPos(target, None, int(x), int(y), int(w), int(h), SWP_NOZORDER))

    def fingerprint(self, hwnd: int) -> WindowFingerprint:
        pid = w.DWORD(0)
        user32.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(pid))
        cw, ch = self.get_client_size(hwnd)
        return WindowFingerprint(
            hwnd=hwnd, pid=pid.value, client_w=cw, client_h=ch,
            dpi=self.get_window_dpi(hwnd),
        )

    # -- GDI cache ---------------------------------------------------------
    def _acquire_cache(self, hwnd: int, win_w: int, win_h: int) -> Dict[str, Any]:
        key = (hwnd, win_w, win_h)
        cached = self._gdi_cache.get(key)
        if cached is not None:
            return cached

        src_dc = user32.GetWindowDC(w.HWND(hwnd))
        mem_dc = gdi32.CreateCompatibleDC(src_dc)
        bitmap = gdi32.CreateCompatibleBitmap(src_dc, win_w, win_h)
        gdi32.SelectObject(mem_dc, bitmap)
        if src_dc:
            user32.ReleaseDC(w.HWND(hwnd), src_dc)

        stride = (win_w * 3 + 3) // 4 * 4
        buf = ctypes.create_string_buffer(stride * win_h)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = win_w
        bmi.bmiHeader.biHeight = -win_h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 24
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        entry: Dict[str, Any] = {
            "mem_dc": mem_dc, "bitmap": bitmap, "buf": buf,
            "bmi": bmi, "stride": stride, "win_w": win_w, "win_h": win_h,
        }
        self._gdi_cache[key] = entry
        return entry

    def release_cache(self, hwnd: Optional[int] = None) -> None:
        """Release cached GDI objects for one hwnd or the whole cache."""
        for key in list(self._gdi_cache.keys()):
            if hwnd is not None and key[0] != hwnd:
                continue
            entry = self._gdi_cache.pop(key)
            if entry.get("bitmap"):
                gdi32.DeleteObject(entry["bitmap"])
            if entry.get("mem_dc"):
                gdi32.DeleteDC(entry["mem_dc"])

    # -- capture ------------------------------------------------------------
    def capture(self, hwnd: int, allow_fallback: bool = True) -> Frame:
        if not hwnd:
            raise CaptureError("invalid hwnd")
        cw, ch = self.get_client_size(hwnd)
        if cw <= 0 or ch <= 0:
            raise CaptureError("client size is zero")
        wr = self._hwnd_rect(hwnd)
        if wr is None:
            raise CaptureError("window gone")
        win_w = wr.right - wr.left
        win_h = wr.bottom - wr.top

        # Non-client offset: screen client origin minus window origin.
        tl = POINT(0, 0)
        user32.ClientToScreen(w.HWND(hwnd), ctypes.byref(tl))
        off_x = tl.x - wr.left
        off_y = tl.y - wr.top

        entry = self._acquire_cache(hwnd, win_w, win_h)
        mem_dc = entry["mem_dc"]
        buf = entry["buf"]
        bmi = entry["bmi"]
        stride = entry["stride"]

        def _extract_full() -> np.ndarray:
            gdi32.GetDIBits(
                mem_dc, entry["bitmap"], 0, win_h, buf,
                ctypes.byref(bmi), DIB_RGB_COLORS,
            )
            raw = np.frombuffer(buf, dtype=np.uint8).reshape(win_h, stride)
            return np.ascontiguousarray(raw[:, :win_w * 3].reshape(win_h, win_w, 3), dtype=np.uint8)

        def _crop_client(full: np.ndarray) -> np.ndarray:
            x0 = max(0, off_x)
            y0 = max(0, off_y)
            x1 = min(off_x + cw, win_w)
            y1 = min(off_y + ch, win_h)
            crop = full[y0:y1, x0:x1, :]
            if crop.shape[0] != ch or crop.shape[1] != cw:
                import cv2
                crop = cv2.resize(crop, (cw, ch), interpolation=cv2.INTER_AREA)
            return np.ascontiguousarray(crop, dtype=np.uint8)

        src_dc = user32.GetWindowDC(w.HWND(hwnd))
        user32.PrintWindow(w.HWND(hwnd), mem_dc, PW_RENDERFULLCONTENT)
        if src_dc:
            user32.ReleaseDC(w.HWND(hwnd), src_dc)

        full = _extract_full()
        bgr = _crop_client(full)
        source = "printwindow2"
        valid, reason = is_valid_frame_bgr(bgr)

        if not valid and allow_fallback and not self.is_minimized(hwnd):
            fg = self.foreground_hwnd()
            if fg == hwnd or fg == 0:
                l, t, _, _ = self.get_client_rect_screen(hwnd)
                screen_dc = user32.GetDC(None)
                try:
                    gdi32.BitBlt(
                        mem_dc, 0, 0, cw, ch, screen_dc, l, t, SRCCOPY,
                    )
                    bgr = np.ascontiguousarray(_extract_full()[0:ch, 0:cw, :], dtype=np.uint8)
                    valid, reason = is_valid_frame_bgr(bgr)
                    source = "bitblt_screen_fallback"
                finally:
                    if screen_dc:
                        user32.ReleaseDC(None, screen_dc)

        if not valid:
            raise CaptureError(f"invalid frame: {reason}")

        self._seq += 1
        self._last_li_ticks = self._read_last_input_ticks()
        return Frame(
            hwnd=hwnd, bgr=bgr, captured_mono=time.monotonic(),
            width=cw, height=ch, dpi=self.get_window_dpi(hwnd),
            seq=self._seq, source=source,
        )

    # -- external input detection -----------------------------------------
    def _read_last_input_ticks(self) -> int:
        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if user32.GetLastInputInfo(ctypes.byref(info)):
            return int(info.dwTime)
        return 0

    def external_input_active(self) -> bool:
        """True if the most recent input tick was produced by an external source."""
        cur = self._read_last_input_ticks()
        if self._last_li_ticks is None:
            self._last_li_ticks = cur
            return False
        if cur == self._last_li_ticks:
            return False
        self._last_li_ticks = cur
        if cur in self._own_li_ticks:
            return False
        self._last_external_change_mono = time.monotonic()
        return True

    def last_external_input_mono(self) -> Optional[float]:
        return self._last_external_change_mono

    def external_idle_seconds(self) -> float:
        """Seconds since the last detected external input; inf if none seen."""
        if self._last_external_change_mono is None:
            return float("inf")
        return time.monotonic() - self._last_external_change_mono

    # -- internal real input (PolicyKernel emitter only) -------------------
    def _record_own_tick(self) -> None:
        tick = self._read_last_input_ticks()
        self._own_li_ticks.append(tick)
        self._last_li_ticks = tick

    def _raw_click_client(
        self, hwnd: int, nx: float, ny: float, double: bool = False,
        move_sleep_s: float = 0.005, press_ms: Tuple[int, int] = (8, 15),
    ) -> Dict[str, Any]:
        self.ensure_live_input_allowed()
        self.set_foreground(hwnd)
        cw, ch = self.get_client_size(hwnd)
        l, t, _, _ = self.get_client_rect_screen(hwnd)
        sx = int(round(l + nx / 1000.0 * cw))
        sy = int(round(t + ny / 1000.0 * ch))

        if not user32.SetCursorPos(sx, sy):
            raise SafetyError("SetCursorPos failed")
        if move_sleep_s > 0:
            time.sleep(move_sleep_s)
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        if max(abs(pt.x - sx), abs(pt.y - sy)) > 2:
            sw = int(user32.GetSystemMetrics(0))
            sh = int(user32.GetSystemMetrics(1))
            raise SafetyError(
                f"cursor deviation >2px, aborting click (target=({sx},{sy}) actual=({pt.x},{pt.y}) "
                f"client_tl=({l},{t}) client_wh=({cw},{ch}) screen=({sw},{sh}))")

        target_pid = w.DWORD(0)
        user32.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(target_pid))
        hit = user32.WindowFromPoint(POINT(pt.x, pt.y))
        hit_pid = w.DWORD(0)
        user32.GetWindowThreadProcessId(hit, ctypes.byref(hit_pid))
        if hit_pid.value not in (0, target_pid.value):
            raise SafetyError("cursor over a different process window")

        def _click_once() -> None:
            down = INPUT()
            down.type = INPUT_MOUSE
            down._u.mi.dx = 0
            down._u.mi.dy = 0
            down._u.mi.mouseData = 0
            down._u.mi.dwFlags = MOUSEEVENTF_LEFTDOWN
            down._u.mi.dwTime = 0
            down._u.mi.dwExtraInfo = 0
            up = INPUT()
            up.type = INPUT_MOUSE
            up._u.mi.dwFlags = MOUSEEVENTF_LEFTUP
            user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
            time.sleep(press_ms[0] / 1000.0)
            user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))

        _click_once()
        if double:
            time.sleep(0.060)
            _click_once()
        self._record_own_tick()
        return {"ok": True, "x": sx, "y": sy, "press_ms": press_ms}

    def drag_client(self, hwnd: int, nx0: float, ny0: float, nx1: float, ny1: float,
                    steps: int = 18, hold_s: float = 0.15,
                    step_sleep_s: float = 0.02) -> Dict[str, Any]:
        """Press-drag-release inside the client area (list scrolling).

        Same 0..1000 client-normalised coordinates as clicks.  Used by the live
        engine to scroll the daily-task list (the game ignores wheel messages).
        """
        self.ensure_live_input_allowed()
        self.set_foreground(hwnd)
        cw, ch = self.get_client_size(hwnd)
        l, t, _, _ = self.get_client_rect_screen(hwnd)
        x0 = int(round(l + nx0 / 1000.0 * cw))
        y0 = int(round(t + ny0 / 1000.0 * ch))
        x1 = int(round(l + nx1 / 1000.0 * cw))
        y1 = int(round(t + ny1 / 1000.0 * ch))
        if not user32.SetCursorPos(x0, y0):
            raise SafetyError("SetCursorPos failed")
        time.sleep(0.12)
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        if max(abs(pt.x - x0), abs(pt.y - y0)) > 2:
            raise SafetyError(f"cursor deviation >2px, aborting drag (want=({x0},{y0}) got=({pt.x},{pt.y}))")
        target_pid = w.DWORD(0)
        user32.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(target_pid))
        hit = user32.WindowFromPoint(POINT(pt.x, pt.y))
        hit_pid = w.DWORD(0)
        user32.GetWindowThreadProcessId(hit, ctypes.byref(hit_pid))
        if hit_pid.value not in (0, target_pid.value):
            raise SafetyError("drag start over a different process window")

        def _mouse(flag: int) -> None:
            ev = INPUT()
            ev.type = INPUT_MOUSE
            ev._u.mi.dx = 0
            ev._u.mi.dy = 0
            ev._u.mi.mouseData = 0
            ev._u.mi.dwFlags = flag
            ev._u.mi.dwTime = 0
            ev._u.mi.dwExtraInfo = 0
            user32.SendInput(1, ctypes.byref(ev), ctypes.sizeof(INPUT))

        _mouse(MOUSEEVENTF_LEFTDOWN)
        time.sleep(hold_s)
        for i in range(1, steps + 1):
            xx = int(round(x0 + (x1 - x0) * i / float(steps)))
            yy = int(round(y0 + (y1 - y0) * i / float(steps)))
            user32.SetCursorPos(xx, yy)
            time.sleep(step_sleep_s)
        time.sleep(hold_s)
        _mouse(MOUSEEVENTF_LEFTUP)
        self._record_own_tick()
        return {"ok": True, "from": (x0, y0), "to": (x1, y1)}

    def _raw_hotkey(self, vks: Tuple[int, ...]) -> Dict[str, Any]:
        self.ensure_live_input_allowed()
        vk_list = list(vks)

        def _key(vk: int, key_up: bool) -> None:
            ev = INPUT()
            ev.type = INPUT_KEYBOARD
            ev._u.ki.wVk = vk
            ev._u.ki.wScan = 0
            ev._u.ki.dwFlags = KEYEVENTF_KEYUP if key_up else 0
            ev._u.ki.dwTime = 0
            ev._u.ki.dwExtraInfo = 0
            user32.SendInput(1, ctypes.byref(ev), ctypes.sizeof(INPUT))

        for vk in vk_list:
            _key(vk, False)
        # Hold the chord 80 ms before reversing up (avoids missed keys).
        time.sleep(0.080)
        for vk in reversed(vk_list):
            _key(vk, True)
        self._record_own_tick()
        return {"ok": True, "vks": list(vk_list)}

    def post_wm_close(self, hwnd: int) -> bool:
        """Non-injection close message. Never a mouse event."""
        if not hwnd:
            return False
        return bool(user32.PostMessageW(w.HWND(hwnd), WM_CLOSE, 0, 0))
