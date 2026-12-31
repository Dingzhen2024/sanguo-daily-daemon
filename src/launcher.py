# -*- coding: utf-8 -*-
"""launcher.py — 纯 ctypes Win32 原生启动器（Launcher 包，2026-12-27）。

本模块严格按 ``docs/ARCH_SPEC.md`` 第 0/1/3/4/5/6A 节实现对外契约：

    Launcher.launch() -> dict
        {'ok': True, 'hwnd': int, 'pid': int, 'yb_start': int|None,
         'client_size': (w, h), 'client_rect': (l, t, r, b), 'elapsed_s': float}

安全边界（开发离线自测全程遵守）
================================
* 不引入 cu 远程运行时依赖，不引用任何远程 GAC server 端口 / 环境变量。
* 所有点击 / 双击 / 热键只通过注入的 ``policy.issue(Action(...))`` 发送，
  业务层严禁直接调 ``win32._raw_click_client`` / ``_raw_hotkey``。
* 进程枚举只查本会话（``session_id`` 动态取自 win32 / ProcessIdToSessionId，
  严禁写死 5/7/8）；绝不按进程名批量杀进程，不重启 QQ（除冷启一次 QQ.exe）。
* 模板定位《三国杀》行，绝不双击固定第几行 / 固定死坐标。
* 扫码页绝不点「登录」；蓝钮快登单次 ``launch()`` 内最多点击 1 次。

可选依赖
========
``src.win32io`` / ``src.policy`` / ``src.vision`` 由其他并行构建包交付；
本模块全部做可选导入与 ``hasattr`` 保护，缺失时降级为本地兜底实现，
保证离线 mock 测试在依赖未落地时仍可运行。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

# ---------------------------------------------------------------------------
# 可选导入（并行包尚未落地时降级，不报错）
# ---------------------------------------------------------------------------

try:  # pragma: no cover - 取决于并行包交付进度
    from src import win32io  # type: ignore
except Exception:  # pragma: no cover
    win32io = None  # type: ignore

try:  # pragma: no cover - 取决于 Policy 包交付进度
    from src.policy import Action  # type: ignore
    from src.policy import register_target as _policy_register_target  # type: ignore
except Exception:  # pragma: no cover
    Action = None  # type: ignore
    _policy_register_target = None  # type: ignore


# ---------------------------------------------------------------------------
# 常量（启动入口实证见 launch_entries_evidence.json，只读参考）
# ---------------------------------------------------------------------------

QQ_EXE = r"C:\Program Files (x86)\Tencent\QQNT\QQ.exe"
QQ_WORKDIR = r"C:\Program Files (x86)\Tencent\QQNT"

PANEL_CLASS = "Chrome_WidgetWin_1"
PANEL_TITLE = "QQ"

# Ctrl(0x11) + Alt(0x12) + Z(0x5A)
PANEL_HOTKEY_VKS: Tuple[int, ...] = (0x11, 0x12, 0x5A)

# 《三国杀》行模板文件名（纯 ASCII，位于 templates_dir）
SANGUO_ROW_TEMPLATE = "launch_sanguo_row.png"
# 2026-12-28: 模板改为纯「杀图标+三国杀标题」(36x124)。悬停时标题字变蓝 NCC≈0.805，
# 未悬停≈1.0；相邻其它游戏行最高仅≈0.62，阈值取 0.72 兼顾悬停态且不误配其它行。
DEFAULT_ROW_THRESHOLD = 0.72

# 轮询节奏与超时（秒）。QR 等待不计入 max_total_s。
TIMEOUTS = {
    "hotkey_panel": 8.0,      # 单次热键后等主面板
    "hotkey_interval": 2.0,   # 两次热键之间的最小间隔
    "login_wait": 15.0,       # 蓝钮快登后等主面板
    "qr_wait": 120.0,         # 扫码等待上限
    "cold_start_window": 18.0,  # 冷启后等首个窗口
    "game_window": 25.0,     # 双击后等游戏窗
    "popup_cleanup": 30.0,    # 启动弹窗链清理
}

SW_MINIMIZE = 6

# 系统窗口类名（PrintWindow 全黑 std=0 / 尺寸各异，枚举候选时一律排除）
SYSTEM_CLASSES = {
    "Progman", "Program Manager", "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd", "WorkerW", "Windows.InputApp",
    "CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass",
    "Default IME", "MSCTFIME UI", "IME",
}

# 实测 QQ 主面板两种形态：
#   * 旧版窄长面板：w=450, h=1020（rect [1170,2,1620,1022]）
#   * QQNT 9.9 新版紧凑面板：client 400 x 560（2026-12-27 实测 hwnd 23530024）
# 主面板实测 client≈450×1020（宽高比≈0.44）。400×560 / 400×600 的 QQ 登录窗
# （多账号选择页在未渲染完蓝钮时 _qq_frame_is_login 会判 False）此前落在宽区间里
# 被误当主面板，导致 2026-12-28 panel_lost。收紧结构尺寸+宽高比，从根上排除登录窗。
PANEL_SIZE_W = (380, 520)
PANEL_SIZE_H = (900, 1150)
PANEL_ASPECT = (0.36, 0.50)

# 小程序游戏窗：宽≈450、高≈864–920，宽高比≈0.45–0.52
GAME_ASPECT = (0.45, 0.52)
GAME_SIZE_H = (560, 1150)


# ---------------------------------------------------------------------------
# 异常类型（沿用草稿命名，补充 status_code / reason）
# ---------------------------------------------------------------------------


class LaunchError(RuntimeError):
    """启动流程基类错误。"""

    def __init__(self, message: str = "", status_code: Optional[str] = None,
                 reason: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason or message


class NeedScanCode(LaunchError):
    """需要用户扫码 / 手动登录后重试（不盲操作、不重启 QQ）。"""

    def __init__(self, message: str = "", status_code: str = "need_user_qr",
                 reason: Optional[str] = None):
        super().__init__(message, status_code=status_code, reason=reason)


class TimeoutExpired(LaunchError):
    """句柄 / 谓词等待超时。"""


class BootstrapRequired(LaunchError):
    """本地纯 Win32 后端不在目标交互会话内，需要先 bootstrap 进影子会话。"""


# ---------------------------------------------------------------------------
# 进程 / 窗口快照（后端抽象，兼容 WinInfo / ProcInfo 与 mock 对象）
# ---------------------------------------------------------------------------


@dataclass
class Proc:
    pid: int
    ppid: int
    session_id: int
    name: str
    cmd: str = ""


@dataclass
class Win:
    hwnd: int
    pid: int
    visible: bool
    cls: str
    title: str
    rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
    client_size: Tuple[int, int] = (0, 0)


@dataclass
class Snapshot:
    processes: List[Proc] = field(default_factory=list)
    windows: List[Win] = field(default_factory=list)


# 本地兜底 Action（当 src.policy.Action 尚未落地时使用；字段与契约一致）
@dataclass
class _Action:
    kind: str = "click"
    target_id: str = ""
    x: float = 0.0
    y: float = 0.0
    state: str = ""
    period_id: str = ""
    frame: Any = None
    template_ok: bool = False
    context_ok: bool = False
    labels: tuple = ()
    category: str = "default"
    hwnd: Optional[int] = None
    extra: Dict[str, Any] = field(default_factory=dict)


class _MinimalObs:
    """vision 未注入时的兜底 PageObs（字段与契约对齐）。"""

    def __init__(self, state: str = "unknown", page_confirmed: bool = False,
                 popup: Optional[Dict[str, Any]] = None):
        self.state = state
        self.page_confirmed = page_confirmed
        self.popup = popup
        self.yb: Any = None
        self.targets: List[Dict[str, Any]] = []
        self.blocked_rects_can: List[Tuple[int, int, int, int]] = []
        self.labels: List[str] = []
        self.canonical_bgr: Any = None
        self.confidence: float = 0.0
        self.reason: str = ""


class Win32Backend:
    """后端适配器：封装 win32 句柄查询与 policy 发射原语。

    真实输入能力全部收敛到 ``policy.issue``；本类不直接调
    ``_raw_click_client`` / ``_raw_hotkey``。
    """

    def __init__(self, win32: Any, policy: Any, session_id: int):
        self.win32 = win32
        self.policy = policy
        self.session_id = session_id
        self.popen_handles: List[subprocess.Popen] = []

    # ---- 进程 / 窗口枚举 -------------------------------------------------

    def list_processes(self, name: str = "QQ.exe") -> List[Proc]:
        w = self.win32
        fn = getattr(w, "enum_session_processes", None)
        raw: List[Any] = []
        if callable(fn):
            try:
                raw = fn(session_id=self.session_id, name_filter=name)
            except TypeError:
                try:
                    raw = fn(name_filter=name)
                except Exception:
                    raw = []
        elif win32io is not None:
            try:
                raw = win32io.enum_session_processes(
                    session_id=self.session_id, name_filter=name)
            except Exception:
                raw = []
        out: List[Proc] = []
        for item in raw:
            if isinstance(item, Proc):
                out.append(item)
            else:
                out.append(Proc(
                    pid=getattr(item, "pid", 0),
                    ppid=getattr(item, "ppid", 0),
                    session_id=getattr(item, "session_id", self.session_id),
                    name=getattr(item, "name", "") or "",
                    cmd=getattr(item, "cmd", "") or getattr(item, "commandline", "") or "",
                ))
        return out

    def enum_windows(self) -> List[Win]:
        w = self.win32
        fn = getattr(w, "enum_session_windows", None)
        raw: List[Any] = []
        if callable(fn):
            try:
                raw = fn(session_id=self.session_id)
            except TypeError:
                try:
                    raw = fn()
                except Exception:
                    raw = []
        elif win32io is not None:
            try:
                raw = win32io.enum_session_windows(session_id=self.session_id)
            except Exception:
                raw = []
        out: List[Win] = []
        for item in raw:
            if isinstance(item, Win):
                out.append(item)
            else:
                cr = getattr(item, "client_rect", None) or (0, 0, 0, 0)
                cs = getattr(item, "client_size", None)
                if not cs:
                    cs = (cr[2] - cr[0], cr[3] - cr[1])
                out.append(Win(
                    hwnd=getattr(item, "hwnd", 0),
                    pid=getattr(item, "pid", 0),
                    visible=bool(getattr(item, "visible", False)),
                    cls=getattr(item, "cls", "") or "",
                    title=getattr(item, "title", "") or "",
                    rect=tuple(cr),
                    client_size=tuple(cs),
                ))
        return out

    # ---- 进程拉起（只保存自己 Popen 句柄，绝不杀非自己进程） -------------

    def spawn(self, exe: str, workdir: str) -> subprocess.Popen:
        # 优先走 win32 注入的 mock spawn；真实路径才用 subprocess.Popen。
        if hasattr(self.win32, "spawn"):
            p = self.win32.spawn(exe, workdir)
            self.popen_handles.append(p)
            return p
        p = subprocess.Popen([exe], cwd=workdir)
        self.popen_handles.append(p)
        return p

    # ---- 帧 / 窗口原语 ---------------------------------------------------

    def get_frame(self, hwnd: int) -> Any:
        return self.win32.capture(hwnd)

    def foreground(self, hwnd: int) -> None:
        fn = getattr(self.win32, "set_foreground", None)
        if callable(fn):
            try:
                fn(hwnd)
            except Exception:
                pass

    def minimize_hwnd(self, hwnd: int) -> None:
        """按 HWND 最小化窗口；优先走 win32 封装，兜底 ctypes ShowWindow。"""
        fn = getattr(self.win32, "_minimize_hwnd", None)
        if callable(fn):
            try:
                fn(hwnd)
                return
            except Exception:
                pass
        try:
            ctypes.windll.user32.ShowWindow(hwnd, SW_MINIMIZE)
        except Exception:
            pass

    def restore_and_place(self, hwnd: int) -> None:
        fn = getattr(self.win32, "restore_and_place", None)
        if callable(fn):
            try:
                fn(hwnd)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Launcher 主状态机
# ---------------------------------------------------------------------------


class Launcher:
    """QQ → 面板 → 游戏中心 → 三国杀小游戏窗 → 干净大厅 的启动状态机。

    参数（依赖注入，便于离线 mock）
    -------------------------------
    win32: Win32IO 实例或 mock 后端（窗口 / 进程枚举、抓帧、窗口激活）。
    policy: PolicyKernel 或 FakePolicy；所有发射经 ``policy.issue``。
    vision: VisionEngine 或 FakeVision；可空（降级为最小观察对象）。
    status_cb: ``status_cb(phase=..., state=...)`` 关键字回调，外层写 status.json。
    clock / sleep: 可注入 fake 时钟与睡眠。
    templates_dir: 模板目录（``launch_sanguo_row.png`` 所在）。
    max_total_s: 启动总超时（不含 QR 等待），默认 75s。
    """

    def __init__(self, win32: Any, policy: Any, vision: Any = None,
                 status_cb: Optional[Callable[..., None]] = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep,
                 templates_dir: str = r"D:\sanguo_daemon\templates",
                 max_total_s: float = 75.0):
        self.win32 = win32
        self.policy = policy
        self.vision = vision
        self.status_cb = status_cb
        self.clock = clock
        self.sleep = sleep
        self.templates_dir = templates_dir
        self.max_total_s = float(max_total_s)
        self.row_threshold = DEFAULT_ROW_THRESHOLD

        self.session_id = self._resolve_session_id()
        self.backend = Win32Backend(win32, policy, self.session_id)

        # 单次 launch() 运行期状态
        self._quick_login_clicked = False
        self._hotkey_total = 0
        self._deadline = self.clock() + self.max_total_s
        self._row_template = self._load_row_template()
        self._last_decision: Any = None
        self._last_frame: Any = None
        self.trace: List[str] = []

        self._register_targets()

    # =======================================================================
    # 初始化与基础原语
    # =======================================================================

    def _log(self, msg: str) -> None:
        self.trace.append(msg)

    def _status(self, phase: str, state: str) -> None:
        if self.status_cb is None:
            return
        try:
            self.status_cb(phase=phase, state=state)
        except TypeError:
            try:
                self.status_cb(phase, state)
            except Exception:
                pass

    def _resolve_session_id(self) -> int:
        """动态取本会话号；严禁写死 5/7/8。

        6B.2：用 ``os.getpid()`` 调 ``ProcessIdToSessionId``
        （伪句柄 ``GetCurrentProcess()`` 在该调用下不可靠）。
        """
        w = self.win32
        for attr in ("session_id", "session"):
            v = getattr(w, attr, None)
            if isinstance(v, int):
                return v
        if win32io is not None:
            try:
                return int(win32io.get_current_session_id())
            except Exception:
                pass
        try:
            k32 = ctypes.windll.kernel32
            sess = wt.DWORD()
            k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sess))
            return int(sess.value)
        except Exception:
            return 0

    def _load_row_template(self) -> Optional[np.ndarray]:
        path = os.path.join(self.templates_dir, SANGUO_ROW_TEMPLATE)
        if not os.path.exists(path):
            return None
        try:
            img = cv2.imdecode(np.fromfile(path, dtype=np.uint8),
                               cv2.IMREAD_COLOR)
            if img is None or img.size == 0:
                return None
            return img
        except Exception:
            return None

    def _register_targets(self) -> None:
        """向 Policy 注册启动期白名单 target（hasattr 保护）。

        ``register_target`` 在 Policy 包中是模块级函数（非内核实例方法），
        实例取不到时回退到模块级导入。
        """
        reg = getattr(self.policy, "register_target", None)
        if not callable(reg):
            reg = _policy_register_target
        if not callable(reg):
            return
        specs = [
            ("qq_panel_hotkey",
             ["launch_qq_panel", "launch_quick_login", "lobby"], "hotkey", True),
            ("qq_panel_expand", ["launch_qq_panel"], "default", True),
            ("qq_panel_game_entry", ["launch_qq_panel"], "default", True),
            ("qq_quick_login", ["launch_quick_login"], "default", True),
            ("qq_select_main_avatar", ["launch_quick_login"], "default", True),
            ("launch_game_entry",
             ["launch_qq_panel", "launch_sanguo_list"], "default", True),
            ("popup_x", ["*"], "popup_dismiss", True),
            ("popup_important_x", ["*"], "popup_dismiss", True),
            ("welcome_back", ["*"], "default", True),
            ("lobby_back", ["*"], "default", True),
        ]
        for target_id, states, category, safe in specs:
            try:
                reg(target_id, states, category=category, balance_safe=safe)
            except TypeError:
                try:
                    reg(target_id, states)
                except Exception:
                    pass
            except Exception:
                pass

    def _register_hwnd_whitelist(self, hwnd: int, allowed: Sequence[str]) -> None:
        reg = getattr(self.policy, "register_whitelist_hwnd", None)
        if callable(reg):
            try:
                reg(hwnd, list(allowed))
            except Exception:
                pass

    # ---- 枚举封装（mock 可子类化 / monkeypatch） -------------------------

    def _enum_windows(self) -> List[Win]:
        return self.backend.enum_windows()

    def _enum_procs(self, name: str = "QQ.exe") -> List[Proc]:
        return self.backend.list_processes(name)

    def _capture(self, hwnd: int) -> Any:
        frame = self.backend.get_frame(hwnd)
        self._last_frame = frame
        return frame

    def _bind_window(self, win: Win) -> None:
        """把 Policy 指纹绑定到当前交互窗口（R2 需要绑定存在且帧 hwnd 匹配）。"""
        if not hasattr(self.policy, "bind_window"):
            return
        info = None
        if hasattr(self.win32, "get_window_info"):
            try:
                info = self.win32.get_window_info(win.hwnd)
            except Exception:
                info = None
        if info is not None:
            cw, ch = info.client_size
            rect = tuple(info.client_rect)
            dpi = getattr(info, "dpi", None)
            if not dpi:
                try:
                    dpi = int(self.win32.get_window_dpi(win.hwnd))
                except Exception:
                    dpi = 96
            pid = info.pid
        else:
            cw, ch = win.client_size
            rect = tuple(win.rect)
            try:
                dpi = int(self.win32.get_window_dpi(win.hwnd))
            except Exception:
                dpi = 96
            pid = win.pid
        try:
            self.policy.bind_window(win.hwnd, pid, cw, ch, dpi, rect)
        except Exception:
            pass

    def _ensure_bound(self, win: Win) -> None:
        current = getattr(self.policy, "bind_hwnd", None)
        if current != win.hwnd:
            self._bind_window(win)

    # ---- 轮询原语 ---------------------------------------------------------

    def _poll(self, predicate: Callable[[], Optional[Any]], timeout_s: float,
              interval_s: float) -> Optional[Any]:
        deadline = self.clock() + timeout_s
        while self.clock() < deadline:
            hit = predicate()
            if hit is not None:
                return hit
            self.sleep(interval_s)
        return None

    def _check_total_timeout(self) -> None:
        if self.clock() > self._deadline:
            raise TimeoutExpired(
                f"启动总超时 {self.max_total_s}s（不含 QR 等待）")

    # =======================================================================
    # 窗口谓词
    # =======================================================================

    @staticmethod
    def _is_system_window(w: Win) -> bool:
        if w.cls in SYSTEM_CLASSES:
            return True
        low = w.cls.lower()
        return ("cascadia" in low or "terminal" in low
                or "输入体验" in w.title)

    def _is_panel(self, w: Win) -> bool:
        if not w.visible:
            return False
        if self._is_system_window(w):
            return False
        if w.cls != PANEL_CLASS or w.title.strip() != PANEL_TITLE:
            return False
        cw, ch = w.client_size
        if cw <= 0 or ch <= 0:
            return False
        if not (PANEL_SIZE_W[0] <= cw <= PANEL_SIZE_W[1]
                and PANEL_SIZE_H[0] <= ch <= PANEL_SIZE_H[1]):
            return False
        aspect = cw / ch
        if not (PANEL_ASPECT[0] <= aspect <= PANEL_ASPECT[1]):
            return False
        # QQ 收起面板时可能把窗口挪到屏幕外上方（client rect=(1170,-1020,1620,0)，
        # 2026-12-28 实测；IsWindowVisible 仍可能为 True）——不算可用面板。
        cr = tuple(getattr(w, "rect", ()) or ())
        if len(cr) == 4:
            try:
                sw = int(ctypes.windll.user32.GetSystemMetrics(0))
                sh = int(ctypes.windll.user32.GetSystemMetrics(1))
                if cr[0] < 0 or cr[1] < 0 or cr[2] > sw or cr[3] > sh:
                    return False
            except Exception:
                pass
        return True

    def _qq_frame_is_login(self, hwnd: int) -> bool:
        """QQNT 登录窗与主面板可能同名 'QQ'：用帧内 QR / 蓝钮做大类判别。"""
        try:
            fr = self._capture(hwnd)
            bgr = getattr(fr, "bgr", fr)
        except Exception:
            return False
        try:
            if self._detect_qr(bgr):
                return True
            return self._find_blue_button(bgr) is not None
        except Exception:
            return False

    def _find_panel(self) -> Optional[Win]:
        for w in self._enum_windows():
            if self._is_panel(w):
                # 同名 'QQ' 的 QQNT 登录窗（400x560）也会落在面板尺寸范围里
                if self._qq_frame_is_login(w.hwnd):
                    continue
                return w
        return None

    def _ensure_panel_ready(self, panel: Optional[Win],
                            allow_hotkey: bool = True) -> Optional[Win]:
        """操作面板前重新枚举：面板可能因失焦被自动收起（6B.6）。

        - 旧句柄仍可见有效 → 激活并返回新快照；
        - 不可见 / 尺寸异常 → 先尝试前台激活旧句柄，仍无则重发一次热键
          （受单次 launch() 最多 2 次限制）；
        - 句柄可能在登录后重建，一律以最新枚举到的面板为准，不用缓存坐标。
        """
        fresh = self._find_panel()
        if fresh is not None:
            self.backend.foreground(fresh.hwnd)
            return fresh

        # 不再 restore_and_place 旧句柄：屏外收起窗会被原样摆回屏外并显示出来，
        # 反而让随后热键的显示/收起状态颠倒（2026-12-28 实测）。直接热键唤出。
        if allow_hotkey and self._hotkey_total < 2:
            self._issue_hotkey()
            fresh = self._poll(self._find_panel,
                               TIMEOUTS["hotkey_panel"], 0.5)
            if fresh is not None:
                self.backend.foreground(fresh.hwnd)
                return fresh
        return None

    def _is_login_window(self, w: Win) -> bool:
        if not w.visible:
            return False
        if self._is_system_window(w):
            return False
        if w.cls != PANEL_CLASS and "Chrome_WidgetWin" not in w.cls:
            return False
        cw, ch = w.client_size
        if cw <= 0 or ch <= 0:
            return False
        if w.title.strip() == PANEL_TITLE:
            # QQNT 登录窗也可能叫 'QQ'：尺寸落在面板区间时用帧判别
            if not (300 <= cw <= 600 and 430 <= ch <= 1150):
                return False
            return self._qq_frame_is_login(w.hwnd)
        # 登录 / 扫码窗典型尺寸区间（启发式，配合帧内 QR/蓝钮判定）；
        # 高度上限 700 避开游戏窗（864+）。
        return 260 <= cw <= 640 and 360 <= ch <= 700

    def _find_login_window(self) -> Optional[Win]:
        for w in self._enum_windows():
            if self._is_login_window(w):
                return w
        return None

    @staticmethod
    def _is_game_center_title(title: str) -> bool:
        t = (title or "").strip()
        return ("游戏中心" in t) or ("QQ游戏" in t) or t.upper() == "QQGAME"

    def _find_game_center(self) -> Optional[Win]:
        for w in self._enum_windows():
            if not w.visible or self._is_system_window(w):
                continue
            if self._is_game_center_title(w.title):
                return w
        return None

    def _is_game_window(self, w: Win, panel: Win) -> bool:
        if not w.visible:
            return False
        if self._is_system_window(w):
            return False
        if w.hwnd == panel.hwnd:
            return False
        if self._is_game_center_title(w.title):
            return False
        cw, ch = w.client_size
        if cw <= 0 or ch <= 0:
            return False
        if "三国杀" in w.title:
            return True
        # 小程序游戏窗：窄高（类名 Chrome_WidgetWin，宽高比 0.45–0.52）
        if "Chrome_WidgetWin" in w.cls and GAME_SIZE_H[0] <= ch <= GAME_SIZE_H[1]:
            aspect = cw / ch
            return GAME_ASPECT[0] <= aspect <= GAME_ASPECT[1]
        return False

    # =======================================================================
    # 帧内启发式：QR 码 / 蓝「登录」按钮
    # =======================================================================

    @staticmethod
    def _detect_qr(bgr: np.ndarray) -> bool:
        if bgr is None:
            return False
        try:
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            ok, _ = cv2.QRCodeDetector().detect(gray)
            if ok:
                return True
            # 兜底：中心 ROI 黑白方块密度（QR 矩阵高对比、黑白占比接近）
            h, w = gray.shape
            roi = gray[int(h * 0.25):int(h * 0.75), int(w * 0.25):int(w * 0.75)]
            if roi.size:
                dark = float((roi < 80).mean())
                light = float((roi > 180).mean())
                if dark > 0.15 and light > 0.15 and abs(dark - light) < 0.35:
                    return True
            return False
        except Exception:
            return False

    @staticmethod
    def _find_blue_button(bgr: np.ndarray) -> Optional[Tuple[float, float, int, int]]:
        """在下中部 ROI 找蓝色「登录」按钮连通块。

        返回 (中心 x, 中心 y, 宽, 高)（客户区像素）；未命中返回 None。
        """
        if bgr is None:
            return None
        h, w = bgr.shape[:2]
        x0, x1 = int(w * 0.2), int(w * 0.8)
        y0, y1 = int(h * 0.50), int(h * 0.85)
        roi = bgr[y0:y1, x0:x1]
        if roi.size == 0:
            return None
        b = roi[..., 0].astype(np.int16)
        g = roi[..., 1].astype(np.int16)
        r = roi[..., 2].astype(np.int16)
        mask = ((b > 110) & (b - r > 45) & (b - g > 15)).astype("uint8")
        if int(mask.sum()) < 60:
            return None
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        best: Optional[Tuple[int, int, int, int, int]] = None
        for i in range(1, n):
            x, y, bw, bh, area = stats[i]
            if area < 80 or bh <= 0:
                continue
            ratio = bw / bh
            if 2.2 <= ratio <= 6.5 and bw >= 50 and bh >= 10:
                if best is None or area > best[4]:
                    best = (x, y, bw, bh, area)
        if best is None:
            return None
        x, y, bw, bh, _ = best
        return (x0 + x + bw / 2.0, y0 + y + bh / 2.0, int(bw), int(bh))

    def _classify_login(self, win: Win) -> str:
        """返回 ``'qr'`` / ``'blue_login'`` / ``'unknown'``。"""
        frame = self._capture(win.hwnd)
        bgr = getattr(frame, "bgr", frame)
        if self._detect_qr(bgr):
            return "qr"
        if self._find_blue_button(bgr) is not None:
            return "blue_login"
        return "unknown"

    # =======================================================================
    # Action 构造与发射（全部经 policy.issue）
    # =======================================================================

    def _make_action(self, **kw: Any) -> Any:
        if Action is not None:
            try:
                return Action(**kw)
            except TypeError:
                pass
        return _Action(**kw)

    def _observe(self, frame: Any) -> Any:
        if self.vision is not None and hasattr(self.vision, "recognize"):
            try:
                return self.vision.recognize(frame)
            except Exception:
                return _MinimalObs()
        return _MinimalObs()

    def _issue(self, kind: str, target_id: str, nx: float, ny: float,
               frame: Any, obs: Any, category: str = "default",
               extra: Optional[Dict[str, Any]] = None,
               labels: Optional[Sequence[str]] = None) -> Any:
        state = getattr(obs, "state", "") or ""
        period_id = f"launch_{state}_{int(self.clock() * 1000)}"
        blocked = getattr(obs, "blocked_rects_can", None)
        if hasattr(self.policy, "set_page"):
            try:
                self.policy.set_page(
                    state, bool(getattr(obs, "page_confirmed", False)),
                    frame, blocked)
            except Exception:
                pass
        action = self._make_action(
            kind=kind,
            target_id=target_id,
            x=float(nx), y=float(ny),
            state=state,
            period_id=period_id,
            frame=frame,
            template_ok=True,
            context_ok=True,
            labels=tuple(labels or getattr(obs, "labels", []) or ()),
            category=category,
            hwnd=getattr(frame, "hwnd", None),
            extra=dict(extra or {"balance_safe": True}),
        )
        decision = self.policy.issue(action)
        self._last_decision = decision
        allowed = getattr(decision, "allowed", True)
        if not allowed:
            code = getattr(decision, "code", "?")
            reason = getattr(decision, "reason", "")
            self._log(f"policy reject {action.target_id} {code} {reason}")
            # 热键是托盘恢复的尽力而为动作，拒绝只记录；点击/双击被拒则不能盲点继续。
            if action.kind != "hotkey":
                raise LaunchError(
                    f"Policy 拒绝启动动作 {action.target_id}: {code} {reason}",
                    status_code="policy_rejected")
        return decision

    # ---- 启动期白名单动作 -------------------------------------------------

    def _issue_hotkey(self) -> None:
        # 单次 launch() 内 Ctrl+Alt+Z 最多 2 次（6A.3 状态 b / 6B.6 失焦重唤）
        if self._hotkey_total >= 2:
            raise LaunchError("Ctrl+Alt+Z 单次 launch() 内最多 2 次")
        self._hotkey_total += 1
        obs = _MinimalObs(state="launch_qq_panel", page_confirmed=True)
        frame = self._last_frame or self._current_frame()
        self._issue(
            kind="hotkey", target_id="qq_panel_hotkey",
            nx=0.0, ny=0.0, frame=frame, obs=obs,
            category="hotkey",
            # 热键按下间隔 80ms 由 Policy 发射器在 win32 侧保证；launcher 只发 Action。
            extra={"vks": PANEL_HOTKEY_VKS, "balance_safe": True,
                   "press_pause_ms": 80},
        )

    def _current_frame(self) -> Any:
        """热键等无绑定窗场景使用的占位帧（mock 可覆盖）。"""
        return getattr(self, "_placeholder_frame", None)

    def _issue_quick_login(self, win: Win, button: Tuple[float, float, int, int]) -> None:
        self._ensure_bound(win)
        frame = self._capture(win.hwnd)
        bgr = getattr(frame, "bgr", frame)
        h, w = bgr.shape[:2]
        cx, cy, _, _ = button
        nx = cx / w * 1000.0 if w else 0.0
        ny = cy / h * 1000.0 if h else 0.0
        obs = _MinimalObs(state="launch_quick_login", page_confirmed=True)
        self._issue(
            kind="click", target_id="qq_quick_login",
            nx=nx, ny=ny, frame=frame, obs=obs,
            category="default",
            extra={"balance_safe": True, "point_pixel": (cx, cy)},
        )

    def _issue_row_double_click(self, win: Win, frame: Any,
                               bbox: Tuple[int, int, int, int],
                               score: Optional[float] = None) -> None:
        """单击《三国杀》行即可进入小程序（2026-12-27 用户确认：单击就能进）。

        改为 kind="click" 单次左键：此前的 double_click 会开出两个小程序实例，
        第二个「顶号」并和主窗重叠。"""
        bgr = getattr(frame, "bgr", frame)
        h, w = bgr.shape[:2]
        x, y, bw, bh = bbox
        cx = x + bw / 2.0
        cy = y + bh / 2.0
        nx = cx / w * 1000.0 if w else 0.0
        ny = cy / h * 1000.0 if h else 0.0
        obs = _MinimalObs(
            state="launch_sanguo_list" if self._is_game_center_title(win.title)
            else "launch_qq_panel",
            page_confirmed=True)
        self._issue(
            kind="click", target_id="launch_game_entry",
            nx=nx, ny=ny, frame=frame, obs=obs,
            category="default",
            extra={"balance_safe": True, "row_bbox": bbox, "row_score": score},
        )

    # =======================================================================
    # 主流程
    # =======================================================================

    def launch(self) -> Dict[str, Any]:
        self._status(phase="launcher_start", state="launcher_start")
        self._log("launcher start")

        reused = self._try_reuse_running_game()
        if reused is not None:
            return reused

        panel = self._find_panel()
        if panel is None:
            login = self._find_login_window()
            if login is not None:
                # 状态 c1 / c3：登录窗（蓝钮快登页或二维码页）
                panel = self._handle_login_window(login)
            else:
                procs = self._enum_procs()
                if procs:
                    # 状态 b：托盘驻留，先 Ctrl+Alt+Z 唤面板；热键两次无效时
                    # 再跑一次 QQ.exe（已驻留时再启动会让既有实例弹出主面板）
                    try:
                        panel = self._recover_panel_via_hotkey()
                    except LaunchError as exc:
                        self._log(f"hotkey recover failed ({exc}); fallback: re-run QQ.exe")
                        panel = self._cold_start_qq()
                else:
                    # 状态 c3：完全无进程，冷启一次 QQ.exe
                    panel = self._cold_start_qq()

        if panel is None:
            raise LaunchError("未能进入 QQ 主面板")

        self._status(phase="launcher_panel", state="launcher_qq_panel")
        self._bind_window(panel)
        game_win = self._enter_game_from_panel(panel)

        result = self._wait_game_ready(game_win)
        result["elapsed_s"] = self.clock() - self._deadline + self.max_total_s
        self._log(f"READY hwnd={result['hwnd']} pid={result['pid']}")
        return result

    def _try_reuse_running_game(self) -> Optional[Dict[str, Any]]:
        """若本会话已有可见且抓帧非黑的三国杀游戏窗，直接复用，不再唤 QQ/游戏中心。"""
        try:
            wins = self._enum_windows()
        except Exception as exc:
            self._log(f"reuse probe enum_windows failed: {exc}")
            return None
        try:
            import ctypes
            is_iconic = ctypes.windll.user32.IsIconic
        except Exception:
            is_iconic = None
        cands = []
        for w in wins:
            try:
                if not w.visible or "三国杀" not in (w.title or ""):
                    continue
                if w.cls != "Chrome_WidgetWin_1":
                    continue
                cw, ch = w.client_size or (0, 0)
                if cw <= 0 or ch <= 0:
                    continue
                aspect = float(cw) / float(ch)
                if not (0.45 <= aspect <= 0.65):
                    continue
                if is_iconic is not None and is_iconic(int(w.hwnd)):
                    continue
                cands.append(w)
            except Exception:
                continue
        best = None
        for w in sorted(cands, key=lambda x: int(x.hwnd)):
            try:
                fr = self.win32.capture(w.hwnd)
                bgr = getattr(fr, "bgr", fr)
                if bgr is None or getattr(bgr, "size", 0) == 0:
                    continue
                import numpy as np
                arr = np.asarray(bgr)
                std = float(arr.std())
                mean = float(arr.mean())
            except Exception:
                continue
            if std < 3.0 or mean < 8.0:
                continue
            if best is None or std > best[0]:
                best = (std, w, bgr)
        if best is None:
            self._log("reuse probe: no non-blank game window found, continue normal QQ flow")
            return None
        std, game_win, bgr = best
        info = None
        if hasattr(self.win32, "get_window_info"):
            try:
                info = self.win32.get_window_info(game_win.hwnd)
            except Exception:
                info = None
        cw, ch = game_win.client_size
        rect = tuple(game_win.rect)
        dpi = 96
        pid = game_win.pid
        if info is not None:
            cw, ch = info.client_size
            rect = tuple(info.client_rect)
            try:
                dpi = int(self.win32.get_window_dpi(game_win.hwnd))
            except Exception:
                dpi = 96
            pid = info.pid
        self._bind_window(game_win)
        for w in cands:
            if int(w.hwnd) == int(game_win.hwnd):
                continue
            try:
                ok = self.win32.post_wm_close(int(w.hwnd))
                self._log(f"reuse: post WM_CLOSE other game window hwnd={w.hwnd} pid={w.pid} ok={ok}")
            except Exception as exc:  # noqa: BLE001
                self._log(f"reuse: close other hwnd={w.hwnd} failed: {exc}")
        yb_start = None
        if self.vision is not None and hasattr(self.vision, "read_yuanbao"):
            try:
                yb_start, _sc = self.vision.read_yuanbao(bgr)
            except Exception:
                yb_start = None
        self._status(phase="launcher_reuse_running", state="launcher_reuse_running")
        self._log(f"reuse running game hwnd={game_win.hwnd} pid={pid} std={std:.1f} yb={yb_start} (skip QQ panel)")
        return {
            "ok": True,
            "hwnd": game_win.hwnd,
            "pid": pid,
            "yb_start": yb_start,
            "client_size": (int(cw), int(ch)),
            "client_rect": rect,
            "elapsed_s": 0.0,
            "already_running": True,
            "dpi": dpi,
            "game_center_hwnd": None,
        }

    # ---- 状态 b：托盘唤面板 ----------------------------------------------

    def _recover_panel_via_hotkey(self) -> Win:
        self._status(phase="launcher_tray_probe", state="launcher_tray_probe")
        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            self._check_total_timeout()
            self._issue_hotkey()
            panel = self._poll(self._find_panel,
                               TIMEOUTS["hotkey_panel"], 0.5)
            if panel is not None:
                return panel
            login = self._find_login_window()
            if login is not None:
                return self._handle_login_window(login)
            if attempt < max_attempts:
                self.sleep(TIMEOUTS["hotkey_interval"])
        # 两轮热键后仍无面板：最后再看一次登录窗
        login = self._find_login_window()
        if login is not None:
            return self._handle_login_window(login)
        raise LaunchError(
            "托盘唤面板失败：本会话无 QQ 主面板可见，且未识别到登录窗",
            status_code="panel_recover_failed",
            reason="Ctrl+Alt+Z 两次后仍无主面板，未按进程名杀 QQ")

    # ---- 状态 c3：冷启 QQ.exe --------------------------------------------

    def _cold_start_qq(self) -> Win:
        self._status(phase="launcher_spawn_qq", state="launcher_spawn_qq")
        self._log("cold start QQ.exe")
        try:
            self.backend.spawn(QQ_EXE, QQ_WORKDIR)
        except Exception as exc:
            raise LaunchError(f"冷启 QQ.exe 失败: {exc}")

        def pred() -> Optional[Tuple[str, Win]]:
            panel = self._find_panel()
            if panel is not None:
                return ("panel", panel)
            login = self._find_login_window()
            if login is not None:
                return ("login", login)
            return None

        hit = self._poll(pred, TIMEOUTS["cold_start_window"], 0.5)
        if hit is None:
            raise LaunchError("冷启 QQ 后未出现任何窗口",
                              status_code="cold_start_no_window")
        kind, win = hit
        if kind == "panel":
            return win
        return self._handle_login_window(win)

    # ---- 登录窗分流：c1 蓝钮快登 / c3 扫码 -------------------------------

    def _handle_login_window(self, win: Win) -> Win:
        kind = self._classify_login(win)
        if kind == "qr":
            return self._wait_qr_login()
        if kind == "blue_login":
            return self._handle_blue_login(win)
        # 未知登录窗：保守转入扫码等待，绝不盲点
        self._status(phase="need_user_qr", state="need_user_qr")
        raise NeedScanCode(
            "未识别的登录窗类型，保守转入扫码等待，未做任何点击",
            status_code="need_user_qr")

    def _ensure_main_avatar_selected(self, win: Win) -> None:
        """多账号选择页固定选右侧主号头像（用户 2026-12-28 确认黑色相机头像是三国杀大号）。

        只在确认是 400×560 双头像页、右侧头像已画出、且右下角无蓝色 ✓ 时才点一次右侧头像中心，
        避免重复点击把已选中状态取消；其它登录页（单账号/扫码）一律不动。
        """
        try:
            bgr = getattr(self._capture(win.hwnd), "bgr", None)
            if bgr is None or bgr.ndim != 3:
                return
            h, w = bgr.shape[:2]
            if abs(w - 400) > 24 or abs(h - 560) > 40:
                return
            sx, sy = w / 400.0, h / 560.0
            # 右侧头像圆盘区域（排除背景白）
            av = bgr[int(195 * sy):int(255 * sy), int(250 * sx):int(310 * sx)]
            if av.size == 0 or float(av.mean()) > 165:
                return
            # 右下角蓝色选中角标区域
            badge = bgr[int(238 * sy):int(268 * sy), int(294 * sx):int(324 * sx)]
            b = badge[:, :, 0].astype(int)
            g = badge[:, :, 1].astype(int)
            r = badge[:, :, 2].astype(int)
            blue_px = int(np.count_nonzero((b > 200) & (r < 110) & (g > 80) & (g < 200)))
            if blue_px >= 15:
                self._log(f"main avatar already selected (blue_badge_px={blue_px})")
                return
            cx, cy = 280.0 * sx, 225.0 * sy
            self._register_hwnd_whitelist(win.hwnd, ["qq_quick_login", "qq_select_main_avatar"])
            self._ensure_bound(win)
            frame = self._capture(win.hwnd)
            obs = _MinimalObs(state="launch_quick_login", page_confirmed=True)
            self._issue(
                kind="click", target_id="qq_select_main_avatar",
                nx=cx / w * 1000.0, ny=cy / h * 1000.0, frame=frame, obs=obs,
                category="default",
                extra={"balance_safe": True, "point_pixel": (cx, cy)},
            )
            self._log("clicked right main avatar to select account")
            self.sleep(1.0)
        except Exception as exc:
            self._log(f"_ensure_main_avatar_selected skipped: {exc}")

    def _handle_blue_login(self, win: Win) -> Win:
        self._status(phase="launcher_quick_login", state="launcher_quick_login")
        if self._quick_login_clicked:
            raise LaunchError("蓝钮快登单次 launch() 内只允许点击 1 次")
        self._ensure_main_avatar_selected(win)
        button = self._find_blue_button(getattr(self._capture(win.hwnd), "bgr", None))
        if button is None:
            # 帧内未再确认蓝钮 → 不盲点，转扫码
            self._status(phase="need_user_qr", state="need_user_qr")
            raise NeedScanCode("蓝钮特征二次确认失败，未点击登录")
        self._issue_quick_login(win, button)
        self._quick_login_clicked = True
        self._log("quick login button clicked once")

        # 点完 ≤15s 只读轮询
        deadline = self.clock() + TIMEOUTS["login_wait"]
        while self.clock() < deadline:
            self._check_total_timeout()
            panel = self._find_panel()
            if panel is not None:
                return panel
            login = self._find_login_window()
            if login is not None and self._classify_login(login) == "qr":
                return self._wait_qr_login()
            self.sleep(0.5)

        # 超时：复查进程 / 窗口；托盘无面板可再热键唤一次（等 5s）
        procs = self._enum_procs()
        if procs:
            self._issue_hotkey()
            panel = self._poll(self._find_panel, 5.0, 0.5)
            if panel is not None:
                return panel
        self._status(phase="need_user_qr", state="need_user_qr")
        raise NeedScanCode(
            "QQ快捷登录后未留存进程/面板，需用户在影子桌面登录或扫码",
            status_code="need_user_qr",
            reason="蓝钮点击 1 次后 15s 内无主面板；未第二次点登录、未重启 QQ")

    def _wait_qr_login(self) -> Win:
        self._status(phase="need_user_qr", state="need_user_qr")
        self._log("wait for user scan code (120s, read-only)")
        deadline = self.clock() + TIMEOUTS["qr_wait"]
        while self.clock() < deadline:
            panel = self._find_panel()
            if panel is not None:
                return panel
            self.sleep(1.0)
        self._status(phase="need_user_qr", state="need_user_qr")
        raise NeedScanCode("等待扫码 120s 超时", status_code="need_user_qr")

    # ---- 面板内定位《三国杀》行并双击 ------------------------------------

    def _match_sanguo_row(self, bgr: np.ndarray) -> Optional[Dict[str, Any]]:
        tpl = self._row_template
        if tpl is None or bgr is None:
            return None
        th, tw = tpl.shape[:2]
        h, w = bgr.shape[:2]
        if h < th or w < tw:
            return None
        res = cv2.matchTemplate(bgr, tpl, cv2.TM_CCOEFF_NORMED)
        _, maxv, _, loc = cv2.minMaxLoc(res)
        if maxv < self.row_threshold:
            return None
        return {"bbox": (int(loc[0]), int(loc[1]), int(tw), int(th)),
                "score": float(maxv)}

    def _enter_game_from_panel(self, panel: Win) -> Win:
        self.backend.foreground(panel.hwnd)
        self._register_hwnd_whitelist(
            panel.hwnd,
            ["qq_panel_hotkey", "qq_quick_login", "launch_game_entry",
             "qq_panel_expand", "qq_panel_game_entry"])

        entry_win = panel
        row: Optional[Dict[str, Any]] = None
        frame: Any = None
        self._ensure_bound(entry_win)

        if self._row_template is None:
            raise LaunchError("未加载到《三国杀》行模板，无法匹配",
                              status_code="row_template_missing")

        # 2026-12-28：行匹配不设超时（用户：把超时删了）。面板在屏内就一直等到
        # 匹配到《三国杀》行；期间每 2.5s 试一次点侧栏手柄图标打开 QQGAME。
        last_open_center_t: Optional[float] = None
        while True:
            # QQGAME 游戏中心窗若已出现：切过去找《三国杀》行（左侧「在玩游戏」）
            gc = self._find_game_center()
            if gc is not None and gc.hwnd != entry_win.hwnd:
                # QQGAME 被最小化（收起成 199x34 小条）时抓帧是黑/不可用：
                # 先还原窗口再绑定抓帧，否则永远匹配不到《三国杀》行。
                try:
                    if self.win32.is_minimized(gc.hwnd):
                        self.backend.restore_and_place(gc.hwnd)
                        self.backend.foreground(gc.hwnd)
                        self.sleep(0.9)
                except Exception as exc:
                    self._log(f"restore game center failed: {exc}")
                entry_win = gc
                self._register_hwnd_whitelist(gc.hwnd, ["launch_game_entry"])
                self._ensure_bound(entry_win)
                self.sleep(0.6)
                continue
            # 面板可能失焦收起：每次操作前重新枚举确认可见句柄（6B.6）
            if entry_win.hwnd == panel.hwnd:
                refreshed = self._ensure_panel_ready(panel)
                if refreshed is None:
                    raise LaunchError("QQ 面板已收起且未能重新唤出",
                                      status_code="panel_lost")
                entry_win = refreshed
                panel = refreshed
                self._ensure_bound(entry_win)
            try:
                frame = self._capture(entry_win.hwnd)
            except Exception as exc:
                self._log(f"capture fail on entry window {entry_win.hwnd}: {exc}")
                self.sleep(0.4)
                continue
            bgr = getattr(frame, "bgr", frame)
            row = self._match_sanguo_row(bgr)
            if row is not None:
                break
            if entry_win.hwnd == panel.hwnd:
                now = self.clock()
                if last_open_center_t is None or (now - last_open_center_t) >= 2.5:
                    last_open_center_t = now
                    self._try_open_game_center(panel, frame, bgr)
            self.sleep(0.5)

        self._issue_row_double_click(entry_win, frame, row["bbox"], row["score"])
        self._log(f"single-click (was double) sanguo row score={row['score']:.3f}")

        game_win = self._poll(lambda: self._find_game_window(panel),
                              TIMEOUTS["game_window"], 0.5)
        if game_win is None:
            raise LaunchError("双击后未等到三国杀游戏窗口",
                              status_code="game_window_timeout")

        # 2026-12-27 实测：双击《三国杀》行有时会开出两个小程序窗（第二个稍后
        # 变成「顶号」提示，或被最小化成 129x28 残留窗）。拿到主窗后把其余
        # 同款游戏窗 WM_CLOSE 掉，避免顶号、避免下次复用探测抓到残留窗。
        self._close_extra_game_windows(panel, int(game_win.hwnd))

        gc = self._find_game_center()
        if gc is not None:
            self.backend.minimize_hwnd(gc.hwnd)
        return game_win

    def _close_extra_game_windows(self, panel: Win, keep_hwnd: int) -> None:
        """WM_CLOSE any 三国杀 game window other than keep_hwnd (duplicate spawns)."""
        for _ in range(4):
            try:
                extras = [w for w in self._enum_windows()
                          if self._is_game_window(w, panel) and int(w.hwnd) != int(keep_hwnd)]
            except Exception as exc:  # noqa: BLE001
                self._log(f"dedupe enum failed: {exc}")
                return
            if not extras:
                return
            for w in extras:
                try:
                    ok = self.win32.post_wm_close(int(w.hwnd))
                    self._log(f"dedupe: post WM_CLOSE extra game window hwnd={w.hwnd} pid={w.pid} ok={ok}")
                except Exception as exc:  # noqa: BLE001
                    self._log(f"dedupe: close extra hwnd={w.hwnd} failed: {exc}")
            self.sleep(1.2)

    def _try_open_game_center(self, panel: Win, frame: Any, bgr: Any) -> None:
        """QQNT 9.9 面板左侧栏「游戏」手柄图标（中心约 36,386 @450x1020）→ QQGAME 游戏中心窗。

        2026-12-27 虚拟桌面(v11 干净会话)实测：早先的 ☰(40,1000)+手柄(40,396) 不生效——
        (40,1000) 打开的是主菜单弹层，(40,396) 偏出图标命中区；直接点手柄中心 (36,386) 一次命中。
        仅在面板 client 恰为 450x1020 时按实测像素坐标点击（其它尺寸不盲点）。
        """
        try:
            h, w = bgr.shape[:2]
        except Exception:
            return
        # 2026-12-28 16:43 新虚拟桌面会话实测 panel client = 450x1021（比 1020 多 1px，
        # DPI/边框取整）→ 原精确比较直接跳过点手柄、永远匹配不到三国杀行。
        # 放宽到 ±6px，点击坐标按实际 w/h 归一化，不受这 1px 影响。
        if abs(w - 450) > 6 or abs(h - 1020) > 6:
            self._log(f"panel size {w}x{h} not ~450x1020, skip game-center open clicks")
            return
        # 注意：这里绝不发 Ctrl+Alt+Z —— 那是 QQ 的显示/收起切换键，面板正在显示时
        # 一按就被收起到屏外（2026-12-28 实测，3 次实跑全挂在这）。
        # 屏内检查读 panel.rect（enum 出来的 client rect），不在屏内就直接不点、等下一轮。
        try:
            rect = tuple(getattr(panel, "rect", ()) or ())
            import ctypes as _ct
            u32 = _ct.windll.user32
            sw, sh = int(u32.GetSystemMetrics(0)), int(u32.GetSystemMetrics(1))
            on_screen = (len(rect) == 4 and rect[0] >= 0 and rect[1] >= 0
                         and rect[2] <= sw and rect[3] <= sh)
            if not on_screen:
                self._log(f"panel rect {rect} not on screen=({sw},{sh}); skip game-entry click")
                return
        except Exception as exc:
            self._log(f"panel on-screen check warn: {exc}")
        # 点击前重抓一帧（避免 stale_frame > 500ms 被 Policy 拒绝）。
        try:
            frame = self._capture(panel.hwnd)
        except Exception as exc:
            self._log(f"recapture before game-entry click failed: {exc}; use old frame")
        obs = _MinimalObs(state="launch_qq_panel", page_confirmed=True)
        try:
            self._issue(kind="click", target_id="qq_panel_game_entry",
                        nx=36.0 / w * 1000.0, ny=386.0 / h * 1000.0,
                        frame=frame, obs=obs, category="default",
                        extra={"balance_safe": True})
        except Exception as exc:
            self._log(f"game-entry click failed: {exc}")
            return
        self.sleep(1.5)
        self._log("clicked panel gamepad icon (36,386) to open QQGAME")

    # ---- 游戏窗绑定、弹窗清理、读起始元宝 -------------------------------

    @staticmethod
    def _candidate_struct_score(w: Win) -> int:
        score = 0
        try:
            import ctypes
            from ctypes import wintypes as wt
            u32 = ctypes.windll.user32
            u32.GetForegroundWindow.restype = wt.HWND
            u32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
            u32.GetAncestor.restype = wt.HWND
            u32.GetWindow.argtypes = [wt.HWND, wt.UINT]
            u32.GetWindow.restype = wt.HWND
            u32.GetWindowLongW.argtypes = [wt.HWND, wt.c_int]
            u32.GetWindowLongW.restype = wt.LONG
            h = wt.HWND(int(w.hwnd))
            fg = u32.GetForegroundWindow()
            fg_root = u32.GetAncestor(fg, 3) if fg else None  # GA_ROOTOWNER
            my_root = u32.GetAncestor(h, 3)
            if fg and (int(fg) == int(w.hwnd) or (fg_root and my_root and int(fg_root) == int(my_root))):
                score += 100
            owner = u32.GetWindow(h, 4)  # GW_OWNER
            if not owner:
                score += 30
            style = int(u32.GetWindowLongW(h, -16)) & 0xFFFFFFFF  # GWL_STYLE
            exstyle = int(u32.GetWindowLongW(h, -20)) & 0xFFFFFFFF  # GWL_EXSTYLE
            if style & 0x00C00000:  # WS_CAPTION
                score += 10
            if exstyle & 0x00040000:  # WS_EX_APPWINDOW
                score += 20
            if exstyle & 0x00000080:  # WS_EX_TOOLWINDOW
                score -= 40
        except Exception:
            pass
        return score

    def _candidate_capture_ok(self, hwnd: int) -> bool:
        """Read-only capture probe: accept candidate only if frame is non-blank."""
        try:
            cap = getattr(self.win32, "capture", None)
            if not callable(cap):
                return False
            fr = cap(hwnd)
            bgr = getattr(fr, "bgr", fr)
            if bgr is None or not hasattr(bgr, "size") or bgr.size == 0:
                return False
            import numpy as np
            arr = np.asarray(bgr)
            return float(arr.std()) >= 3.0 and float(arr.mean()) >= 8.0
        except Exception:
            return False

    def _find_game_window(self, panel: Win) -> Optional[Win]:
        cands = [w for w in self._enum_windows() if self._is_game_window(w, panel)]
        if not cands:
            return None
        if len(cands) == 1:
            return cands[0]
        # Multiple top-level windows share title="三国杀" & identical rect (host shell
        # vs embedded renderer): rank by window structure (foreground root owner,
        # GW_OWNER==0, WS_CAPTION, WS_EX_APPWINDOW) with deterministic HWND tie-break,
        # then prefer the candidate whose PrintWindow capture is non-blank.
        ranked = sorted(cands, key=lambda w: (-self._candidate_struct_score(w), int(w.hwnd)))
        for w in ranked:
            if self._candidate_capture_ok(w.hwnd):
                return w
        return ranked[0]

    def _close_popup(self, frame: Any, obs: Any) -> None:
        pop = obs.popup or {}
        kind = pop.get("kind", "")
        target_id = "popup_important_x" if kind == "important_notice" else "popup_x"
        nx = float(pop.get("x", 0.0))
        ny = float(pop.get("y", 0.0))
        self._issue(
            kind="click", target_id=target_id, nx=nx, ny=ny,
            frame=frame, obs=obs, category="popup_dismiss",
            extra={"balance_safe": True})
        if kind == "important_notice":
            # 穿透重要通知后等 loading，再由 welcome_back 返回
            self.sleep(0.6)

    def _issue_back_target(self, frame: Any, obs: Any,
                           target_id: str = "welcome_back") -> None:
        for t in obs.targets or []:
            if t.get("target_id") == target_id and t.get("template_ok"):
                self._issue(
                    kind="click", target_id=target_id,
                    nx=float(t.get("x", 0.0)), ny=float(t.get("y", 0.0)),
                    frame=frame, obs=obs, category="default",
                    extra={"balance_safe": True})
                return

    def _wait_game_ready(self, game_win: Win) -> Dict[str, Any]:
        # 绑定（重绑）游戏窗指纹
        self._bind_window(game_win)
        info = self.win32.get_window_info(game_win.hwnd) if hasattr(
            self.win32, "get_window_info") else None
        cw, ch = game_win.client_size
        if info is not None:
            cw, ch = info.client_size
            rect = tuple(info.client_rect)
            try:
                dpi = int(self.win32.get_window_dpi(game_win.hwnd))
            except Exception:
                dpi = 96
            pid = info.pid
        else:
            rect = tuple(game_win.rect)
            dpi = 96
            pid = game_win.pid
        self.backend.restore_and_place(game_win.hwnd)

        clean_frames = 0
        yb_start: Any = None
        deadline = self.clock() + TIMEOUTS["popup_cleanup"]
        obs: Any = _MinimalObs()
        frame: Any = None
        while self.clock() < deadline:
            self._check_total_timeout()
            frame = self._capture(game_win.hwnd)
            obs = self._observe(frame)
            if obs.state == "lobby" and obs.page_confirmed and obs.popup is None:
                clean_frames += 1
                if clean_frames >= 2:
                    break
            else:
                clean_frames = 0
                if obs.popup is not None:
                    self._close_popup(frame, obs)
                else:
                    back_tid = "welcome_back" if any(
                        t.get("target_id") == "welcome_back" for t in obs.targets or []) else "lobby_back"
                    if any(t.get("target_id") in ("welcome_back", "lobby_back")
                           for t in obs.targets or []):
                        self._issue_back_target(frame, obs, back_tid)
            self.sleep(0.6)

        if self.vision is not None and hasattr(self.vision, "read_yuanbao"):
            can = getattr(obs, "canonical_bgr", None)
            if can is None:
                can = getattr(frame, "bgr", None)
            try:
                yb_start, _score = self.vision.read_yuanbao(can)
            except Exception:
                yb_start = None

        return {
            "ok": True,
            "hwnd": game_win.hwnd,
            "pid": pid,
            "yb_start": yb_start,
            "client_size": (int(cw), int(ch)),
            "client_rect": rect,
            "elapsed_s": 0.0,
        }
