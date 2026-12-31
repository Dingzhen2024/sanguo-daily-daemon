# -*- coding: utf-8 -*-
"""test_launcher_mock.py — Launcher 离线 mock 测试（Session 5 零真实键鼠 / 零启动 QQ）。

运行（唯一指定解释器）::

    D:\\sanguo_daemon\\.venv\\Scripts\\python.exe -B D:\\sanguo_daemon\\tests\\test_launcher_mock.py

覆盖场景（对应 ARCH_SPEC 5 / 6A / 6B）：
  1. 状态 a：主面板已可见 → 不 spawn、不发热键、模板定位双击坐标在模板中心。
  2. 状态 b：托盘有 QQ 进程无面板 → Ctrl+Alt+Z 唤面板成功，不 spawn。
  3. 状态 c1：蓝「登录」快登页 → 恰好点击 1 次，第 4s 主面板出现 → 成功。
  4. 状态 c1 闪退：点完进程/窗口消失 → 只点 1 次、不重启、need_user_qr + NeedScanCode。
  5. c1 点完转二维码页 → 不再点蓝钮；扫码成功继续 / 120s 超时 NeedScanCode。
  6. 纯二维码页（OpenCV 生成 QR，detect 可检出）→ 绝不点 qq_quick_login。
  7. 行模板匹配不到 → 超时 LaunchError，double_click 次数 0（不盲点固定行）。
  8. 真实 PolicyKernel(mode='shadow') 联测（模块未落地则跳过并记入 metrics）。
  附：系统窗口（Progman/TrayWnd/WorkerW/终端类）被排除，不误判为面板/游戏窗。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

sys.path.insert(0, r"D:\sanguo_daemon")

from src import launcher as L  # noqa: E402

ARTIFACT_DIR = r"D:\sanguo_daemon\tests\artifacts"
METRICS_PATH = os.path.join(ARTIFACT_DIR, "launcher_mock_metrics.json")

SESSION_ID = 8  # 测试夹具会话号；Launcher 自身不写死会话号，从 win32 动态取


# ---------------------------------------------------------------------------
# Fake 时钟 / 帧 / Policy / Vision / Win32
# ---------------------------------------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += float(s)


@dataclass
class FakeFrame:
    hwnd: int
    bgr: np.ndarray
    seq: int = 0
    captured_mono: float = 0.0
    width: int = 0
    height: int = 0
    dpi: int = 96

    @property
    def age_ms(self) -> float:
        return 0.0


class FakeDecision:
    def __init__(self, allowed: bool, executed: bool, code: str, reason: str = ""):
        self.allowed = allowed
        self.executed = executed
        self.code = code
        self.reason = reason


class FakePolicy:
    """记录全部 Action；按预设脚本放行，不碰真实输入。"""

    def __init__(self) -> None:
        self.actions: List[Any] = []
        self.registered_targets: List[Tuple[str, List[str]]] = []
        self.whitelist_hwnds: List[Tuple[int, List[str]]] = []
        self.bound: List[Tuple[Any, ...]] = []
        self.pages: List[Tuple[str, bool]] = []
        self.halted = False

    def issue(self, action: Any) -> FakeDecision:
        self.actions.append(action)
        return FakeDecision(True, False, "shadow_allow")

    def set_page(self, state: str, confirmed: bool, frame: Any = None,
                 blocked: Any = None) -> None:
        self.pages.append((state, confirmed))

    def register_target(self, target_id: str, states: List[str],
                        category: str = "default", balance_safe: bool = True) -> None:
        self.registered_targets.append((target_id, list(states)))

    def register_whitelist_hwnd(self, hwnd: int, allowed: List[str]) -> None:
        self.whitelist_hwnds.append((hwnd, list(allowed)))

    def bind_window(self, *args: Any, **kwargs: Any) -> None:
        self.bound.append(args)

    def report_failure(self, reason: str, frame: Any = None) -> None:
        pass

    def report_success(self) -> None:
        pass


class FakeVision:
    """可排队 PageObs；默认返回干净大厅。"""

    def __init__(self, yb: Optional[int] = 1234,
                 obs_queue: Optional[List[types.SimpleNamespace]] = None):
        self.yb = yb
        self.obs_queue = list(obs_queue or [])
        self.read_calls = 0

    def recognize(self, frame: Any) -> types.SimpleNamespace:
        if self.obs_queue:
            return self.obs_queue.pop(0)
        return types.SimpleNamespace(
            state="lobby", page_confirmed=True, popup=None, yb=None,
            targets=[], blocked_rects_can=[], labels=[],
            canonical_bgr=getattr(frame, "bgr", None), confidence=0.9, reason="")

    def read_yuanbao(self, can: Any) -> Tuple[Optional[int], float]:
        self.read_calls += 1
        return self.yb, 0.9


@dataclass
class FakeWin32:
    clock: FakeClock
    session_id: int = SESSION_ID
    windows: List[L.Win] = field(default_factory=list)
    procs: List[L.Proc] = field(default_factory=list)
    frames: Dict[int, np.ndarray] = field(default_factory=dict)
    pending_wins: Dict[float, List[L.Win]] = field(default_factory=dict)
    pending_procs: Dict[float, List[L.Proc]] = field(default_factory=dict)
    remove_wins_at: Dict[float, set] = field(default_factory=dict)
    remove_procs_at: Dict[float, set] = field(default_factory=dict)
    minimized: List[int] = field(default_factory=list)
    foregrounded: List[int] = field(default_factory=list)
    restored: List[int] = field(default_factory=list)
    spawned: List[str] = field(default_factory=list)
    _seq: int = 0

    # ---- 时间线推进 -------------------------------------------------------

    def _apply(self) -> None:
        for t in sorted(self.pending_wins.keys()):
            if self.clock.now >= t:
                self.windows.extend(self.pending_wins.pop(t))
        for t in sorted(self.pending_procs.keys()):
            if self.clock.now >= t:
                self.procs.extend(self.pending_procs.pop(t))
        for t in sorted(self.remove_wins_at.keys()):
            if self.clock.now >= t:
                gone = self.remove_wins_at.pop(t)
                self.windows = [w for w in self.windows if w.hwnd not in gone]
        for t in sorted(self.remove_procs_at.keys()):
            if self.clock.now >= t:
                gone = self.remove_procs_at.pop(t)
                self.procs = [p for p in self.procs if p.pid not in gone]

    # ---- win32 接口 -------------------------------------------------------

    def enum_session_windows(self, session_id: Optional[int] = None) -> List[L.Win]:
        self._apply()
        return list(self.windows)

    def enum_session_processes(self, session_id: Optional[int] = None,
                               name_filter: Optional[str] = None) -> List[L.Proc]:
        self._apply()
        if name_filter:
            return [p for p in self.procs if p.name.lower() == name_filter.lower()]
        return list(self.procs)

    def spawn(self, exe: str, workdir: str) -> Any:
        self.spawned.append(exe)
        return types.SimpleNamespace(pid=9999)

    def capture(self, hwnd: int) -> FakeFrame:
        self._seq += 1
        bgr = self.frames.get(hwnd)
        if bgr is None:
            bgr = np.full((864, 450, 3), 235, np.uint8)
            bgr[:, :40] = 60
        h, w = bgr.shape[:2]
        return FakeFrame(hwnd=hwnd, bgr=bgr, seq=self._seq,
                          captured_mono=self.clock.now, width=w, height=h)

    def set_foreground(self, hwnd: int) -> bool:
        self.foregrounded.append(hwnd)
        return True

    def restore_and_place(self, hwnd: int) -> bool:
        self.restored.append(hwnd)
        return True

    def _minimize_hwnd(self, hwnd: int) -> None:
        self.minimized.append(hwnd)

    def get_window_info(self, hwnd: int) -> Optional[Any]:
        for w in self.windows:
            if w.hwnd == hwnd:
                return types.SimpleNamespace(
                    hwnd=w.hwnd, pid=w.pid, cls=w.cls, title=w.title,
                    visible=w.visible, client_rect=w.rect, client_size=w.client_size,
                    dpi=96, session_id=self.session_id, is_iconic=False)
        return None

    def get_client_size(self, hwnd: int) -> Tuple[int, int]:
        info = self.get_window_info(hwnd)
        return info.client_size if info else (0, 0)

    def is_minimized(self, hwnd: int) -> bool:
        return False

    def get_window_dpi(self, hwnd: int) -> int:
        return 96


# ---------------------------------------------------------------------------
# 合成图像辅助
# ---------------------------------------------------------------------------

ROW_TPL_SIZE = (120, 36)  # 宽, 高


def _row_template_img() -> np.ndarray:
    tw, th = ROW_TPL_SIZE
    tpl = np.full((th, tw, 3), 200, np.uint8)
    tpl[:, :] = (40, 160, 200)  # BGR  distinctive 色块
    cv2.rectangle(tpl, (10, 8), (50, 28), (255, 255, 255), -1)
    return tpl


def write_row_template(templates_dir: str) -> str:
    os.makedirs(templates_dir, exist_ok=True)
    path = os.path.join(templates_dir, L.SANGUO_ROW_TEMPLATE)
    ok, buf = cv2.imencode(".png", _row_template_img())
    if ok:
        buf.tofile(path)
    return path


def panel_frame(row_x: int = 165, row_y: int = 450) -> np.ndarray:
    h, w = 864, 450
    img = np.full((h, w, 3), 230, np.uint8)
    tpl = _row_template_img()
    th, tw = tpl.shape[:2]
    img[row_y:row_y + th, row_x:row_x + tw] = tpl
    return img


def blue_login_frame() -> np.ndarray:
    h, w = 600, 400
    img = np.full((h, w, 3), 250, np.uint8)
    # 居中偏下蓝色按钮（BGR：蓝高、红低）
    cv2.rectangle(img, (110, 380), (290, 430), (220, 120, 40), -1)
    return img


def qr_login_frame() -> np.ndarray:
    h, w = 600, 400
    img = np.full((h, w, 3), 250, np.uint8)
    enc = cv2.QRCodeEncoder_create()
    qr = enc.encode("https://qq.example.com/login")
    qr_big = cv2.resize(qr, (200, 200), interpolation=cv2.INTER_NEAREST)
    qr_big = (qr_big * 255).astype(np.uint8)
    img[180:380, 100:300, 0] = qr_big
    img[180:380, 100:300, 1] = qr_big
    img[180:380, 100:300, 2] = qr_big
    return img


def system_windows() -> List[L.Win]:
    return [
        L.Win(9001, 400, True, "Progman", "Program Manager", (0, 0, 1920, 1080), (1920, 1080)),
        L.Win(9002, 400, True, "Shell_TrayWnd", "", (0, 1040, 1920, 1080), (1920, 40)),
        L.Win(9003, 400, True, "WorkerW", "", (0, 0, 1920, 1040), (1920, 1040)),
        L.Win(9004, 401, True, "CASCADIA_HOSTING_WINDOW_CLASS", "终端", (100, 100, 800, 500), (700, 400)),
    ]


# ---------------------------------------------------------------------------
# 夹具构造
# ---------------------------------------------------------------------------

PANEL_HWND = 1001
LOGIN_HWND = 1009
GAME_HWND = 1003
QQ_PID = 28328


def make_panel(visible: bool = True) -> L.Win:
    return L.Win(PANEL_HWND, QQ_PID, visible, L.PANEL_CLASS, "QQ",
                 (1170, 2, 1620, 1022), (450, 1020))


def make_login(kind: str = "blue") -> L.Win:
    return L.Win(LOGIN_HWND, QQ_PID, True, L.PANEL_CLASS, "QQ登录",
                 (100, 60, 500, 660), (400, 600))


def make_game() -> L.Win:
    return L.Win(GAME_HWND, QQ_PID, True, L.PANEL_CLASS, "三国杀-小游戏",
                 (738, 88, 1188, 952), (450, 864))


def make_proc() -> L.Proc:
    return L.Proc(QQ_PID, 29088, SESSION_ID, "QQ.exe", '"C:\\...\\QQ.exe"')


def build_launcher(win32: FakeWin32, policy: FakePolicy, vision: FakeVision,
                   templates_dir: str, status_log: List[Tuple[str, str]],
                   clock: FakeClock, max_total_s: float = 75.0) -> L.Launcher:
    def status_cb(phase: str = "", state: str = "") -> None:
        status_log.append((phase, state))

    return L.Launcher(
        win32=win32, policy=policy, vision=vision, status_cb=status_cb,
        clock=clock.monotonic, sleep=clock.sleep,
        templates_dir=templates_dir, max_total_s=max_total_s)


def count_actions(policy: FakePolicy, target_id: str, kind: Optional[str] = None) -> int:
    n = 0
    for a in policy.actions:
        if a.target_id == target_id and (kind is None or a.kind == kind):
            n += 1
    return n


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


class TestLauncherMock(unittest.TestCase):

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.policy = FakePolicy()
        self.status_log: List[Tuple[str, str]] = []
        self.tmp = tempfile.mkdtemp(prefix="sanguo_launcher_")
        self.templates_dir = os.path.join(self.tmp, "templates")
        write_row_template(self.templates_dir)

    # ---- 场景 1：状态 a，主面板已可见 -----------------------------------

    def test_1_state_a_panel_already_visible(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        w32.windows = [make_panel()] + system_windows()
        w32.procs = [make_proc()]
        w32.frames[PANEL_HWND] = panel_frame()
        w32.pending_wins[0.5] = [make_game()]
        vision = FakeVision(yb=1234)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        result = launcher.launch()

        self.assertTrue(result["ok"])
        self.assertEqual(result["hwnd"], GAME_HWND)
        self.assertEqual(result["yb_start"], 1234)
        self.assertEqual(result["client_size"], (450, 864))
        # 不 spawn、不发热键、不点蓝钮
        self.assertEqual(w32.spawned, [])
        self.assertEqual(count_actions(self.policy, "qq_panel_hotkey", "hotkey"), 0)
        self.assertEqual(count_actions(self.policy, "qq_quick_login", "click"), 0)
        # 恰好一次单击进小程序（防双击启动两个实例顶号），坐标落在模板中心
        dbl = [a for a in self.policy.actions if a.kind == "click" and a.target_id == "launch_game_entry"]
        self.assertEqual(len(dbl), 1)
        act = dbl[0]
        self.assertEqual(act.target_id, "launch_game_entry")
        # 模板中心：row_x=165, row_y=450, tw=120, th=36, w=450, h=864
        # cx=225 → nx=500；cy=468 → ny≈541.7
        self.assertAlmostEqual(act.x, 500.0, delta=12.0)
        self.assertAlmostEqual(act.y, 468 / 864 * 1000.0, delta=14.0)
        # 系统窗口未被误判
        self.assertNotIn(9001, [a.hwnd for a in self.policy.actions])
        # 游戏窗已绑定 Policy
        self.assertTrue(self.policy.bound)

    # ---- 场景 2：状态 b，托盘进程无面板，热键唤出 -----------------------

    def test_2_state_b_tray_hotkey(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        # 面板存在但不可见（托盘收起），应被 _is_panel 排除
        hidden = make_panel(visible=False)
        w32.windows = [hidden] + system_windows()
        w32.procs = [make_proc()]
        w32.frames[PANEL_HWND] = panel_frame()
        w32.pending_wins[2.5] = [make_panel()]
        w32.pending_wins[3.0] = [make_game()]
        vision = FakeVision(yb=500)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        result = launcher.launch()

        self.assertTrue(result["ok"])
        self.assertEqual(w32.spawned, [])
        hotkeys = [a for a in self.policy.actions if a.kind == "hotkey"]
        self.assertEqual(len(hotkeys), 1)
        self.assertEqual(hotkeys[0].target_id, "qq_panel_hotkey")
        self.assertEqual(hotkeys[0].extra["vks"], L.PANEL_HOTKEY_VKS)
        self.assertEqual(count_actions(self.policy, "qq_quick_login"), 0)

    # ---- 场景 3：状态 c1，蓝钮快登成功 ----------------------------------

    def test_3_state_c1_blue_login_success(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        w32.windows = [make_login()] + system_windows()
        w32.procs = [make_proc()]
        w32.frames[LOGIN_HWND] = blue_login_frame()
        w32.frames[PANEL_HWND] = panel_frame()
        w32.pending_wins[4.0] = [make_panel()]
        w32.pending_wins[4.5] = [make_game()]
        vision = FakeVision(yb=888)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        result = launcher.launch()

        self.assertTrue(result["ok"])
        self.assertEqual(w32.spawned, [])
        self.assertEqual(count_actions(self.policy, "qq_panel_hotkey"), 0)
        quick = [a for a in self.policy.actions if a.target_id == "qq_quick_login"]
        self.assertEqual(len(quick), 1)
        self.assertEqual(quick[0].kind, "click")
        self.assertTrue(quick[0].template_ok and quick[0].context_ok)

    # ---- 场景 4：c1 点完闪退，进程/窗口消失 -----------------------------

    def test_4_state_c1_crash_proc_gone(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        w32.windows = [make_login()]
        w32.procs = [make_proc()]
        w32.frames[LOGIN_HWND] = blue_login_frame()
        # 点完 1s 后窗口与进程全部消失（真实闪退情形）
        w32.remove_wins_at[1.0] = {LOGIN_HWND}
        w32.remove_procs_at[1.0] = {QQ_PID}
        vision = FakeVision(yb=None)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        with self.assertRaises(L.NeedScanCode) as ctx:
            launcher.launch()

        self.assertEqual(ctx.exception.status_code, "need_user_qr")
        self.assertEqual(count_actions(self.policy, "qq_quick_login"), 1)
        self.assertEqual(w32.spawned, [])
        self.assertEqual(count_actions(self.policy, "qq_panel_hotkey"), 0)
        phases = [s for _, s in self.status_log]
        self.assertIn("need_user_qr", phases)

    # ---- 场景 5a：c1 点完转二维码，扫码成功 ----------------------------

    def test_5a_state_c1_then_qr_scanned(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        w32.windows = [make_login()]
        w32.procs = [make_proc()]
        w32.frames[LOGIN_HWND] = blue_login_frame()
        # 2s 后登录窗换成二维码窗（换新句柄 1010）
        w32.remove_wins_at[2.0] = {LOGIN_HWND}
        qr_win = L.Win(1010, QQ_PID, True, L.PANEL_CLASS, "QQ扫码",
                       (100, 60, 500, 660), (400, 600))
        w32.pending_wins[2.0] = [qr_win]
        w32.frames[1010] = qr_login_frame()
        w32.frames[PANEL_HWND] = panel_frame()
        # 20s 用户扫码成功 → 面板 → 游戏
        w32.pending_wins[20.0] = [make_panel()]
        w32.pending_wins[20.5] = [make_game()]
        vision = FakeVision(yb=2024)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        result = launcher.launch()

        self.assertTrue(result["ok"])
        self.assertEqual(count_actions(self.policy, "qq_quick_login"), 1)
        # 转二维码后绝不再点蓝钮
        self.assertEqual(count_actions(self.policy, "qq_quick_login"), 1)

    # ---- 场景 5b：纯二维码一直不扫，120s 超时 ---------------------------

    def test_5b_qr_timeout_never_scans(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        qr_win = L.Win(1010, QQ_PID, True, L.PANEL_CLASS, "QQ扫码",
                       (100, 60, 500, 660), (400, 600))
        w32.windows = [qr_win]
        w32.procs = [make_proc()]
        w32.frames[1010] = qr_login_frame()
        vision = FakeVision(yb=None)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        with self.assertRaises(L.NeedScanCode) as ctx:
            launcher.launch()

        self.assertEqual(ctx.exception.status_code, "need_user_qr")
        self.assertEqual(count_actions(self.policy, "qq_quick_login"), 0)
        self.assertEqual(w32.spawned, [])
        self.assertLessEqual(self.clock.now, 120.0 + 1.0)

    # ---- 场景 6：纯二维码页，绝不点蓝钮，扫码后成功 ---------------------

    def test_6_pure_qr_detected_no_blue_click(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        qr_win = L.Win(1010, QQ_PID, True, L.PANEL_CLASS, "QQ扫码",
                       (100, 60, 500, 660), (400, 600))
        w32.windows = [qr_win]
        w32.procs = [make_proc()]
        w32.frames[1010] = qr_login_frame()
        w32.frames[PANEL_HWND] = panel_frame()
        w32.pending_wins[10.0] = [make_panel()]
        w32.pending_wins[10.5] = [make_game()]
        vision = FakeVision(yb=666)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        result = launcher.launch()

        self.assertTrue(result["ok"])
        self.assertEqual(count_actions(self.policy, "qq_quick_login"), 0)
        self.assertEqual(w32.spawned, [])

    # ---- 场景 7：行模板匹配不到 → 超时，0 双击 --------------------------

    def test_7_row_template_not_found_no_blind_click(self) -> None:
        empty_dir = os.path.join(self.tmp, "empty_templates")
        os.makedirs(empty_dir, exist_ok=True)
        w32 = FakeWin32(clock=self.clock)
        w32.windows = [make_panel()]
        w32.procs = [make_proc()]
        w32.frames[PANEL_HWND] = panel_frame()
        vision = FakeVision(yb=None)
        launcher = build_launcher(w32, self.policy, vision, empty_dir,
                                   self.status_log, self.clock, max_total_s=40.0)

        with self.assertRaises(L.LaunchError) as ctx:
            launcher.launch()

        self.assertIn("模板", ctx.exception.reason)
        self.assertEqual(count_actions(self.policy, "launch_game_entry", "double_click"), 0)
        self.assertEqual(w32.spawned, [])

    # ---- 场景 9：完全无进程无窗口 → 冷启一次 QQ.exe --------------------

    def test_9_cold_start_spawns_qq(self) -> None:
        w32 = FakeWin32(clock=self.clock)
        w32.windows = []
        w32.procs = []
        w32.frames[PANEL_HWND] = panel_frame()
        w32.pending_wins[1.0] = [make_panel()]
        w32.pending_wins[1.5] = [make_game()]
        vision = FakeVision(yb=4242)
        launcher = build_launcher(w32, self.policy, vision, self.templates_dir,
                                   self.status_log, self.clock)

        result = launcher.launch()

        self.assertTrue(result["ok"])
        self.assertEqual(result["yb_start"], 4242)
        # 冷启只 spawn 一次 QQ.exe，不发热键、不点蓝钮
        self.assertEqual(w32.spawned, [L.QQ_EXE])
        self.assertEqual(count_actions(self.policy, "qq_panel_hotkey", "hotkey"), 0)
        self.assertEqual(count_actions(self.policy, "qq_quick_login", "click"), 0)

    # ---- 场景 8：真实 PolicyKernel shadow 联测（可选落地） ---------------

    def test_8_real_policy_shadow_integration(self) -> None:
        try:
            from src.policy import PolicyKernel  # type: ignore
        except Exception as exc:
            self.skipTest(f"src.policy 尚未落地，待 Organizer 整合复测: {exc}")

        try:
            lock_dir = tempfile.mkdtemp(prefix="sanguo_policy_lock_")
            kernel = PolicyKernel(
                mode="shadow", win32=None, session_id=SESSION_ID,
                lock_dir=lock_dir, clock=self.clock.monotonic,
                sleep=self.clock.sleep, require_mutex=False)
        except Exception as exc:
            self.skipTest(f"PolicyKernel 构造接口待 Organizer 对齐: {exc}")

        w32 = FakeWin32(clock=self.clock)
        w32.windows = [make_panel()] + system_windows()
        w32.procs = [make_proc()]
        w32.frames[PANEL_HWND] = panel_frame()
        w32.pending_wins[0.5] = [make_game()]
        vision = FakeVision(yb=1234)
        launcher = build_launcher(w32, kernel, vision, self.templates_dir,
                                   self.status_log, self.clock)

        result = launcher.launch()

        self.assertTrue(result["ok"])
        # shadow 模式：内核记录的提议均 executed=False（0 真实发射）
        shadow_log = getattr(kernel, "shadow_log", [])
        self.assertTrue(shadow_log, "shadow 内核应记录至少一条放行提议")
        for entry in shadow_log:
            dec = getattr(entry, "decision", entry)
            self.assertFalse(getattr(dec, "executed", False))


# ---------------------------------------------------------------------------
# metrics 写出与自定义运行入口
# ---------------------------------------------------------------------------


def _run_suite() -> Dict[str, Any]:
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromTestCase(TestLauncherMock)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)

    scenarios: List[Dict[str, Any]] = []
    handled = set()
    for test, trace in result.failures + result.errors:
        tid = test.id()
        handled.add(tid)
        scenarios.append({
            "name": tid,
            "ok": False,
            "status": "failed",
            "detail": trace.strip().splitlines()[-1] if trace.strip() else "",
        })
    for test, reason in getattr(result, "skipped", []):
        tid = test.id()
        handled.add(tid)
        scenarios.append({
            "name": tid,
            "ok": False,
            "status": "skipped",
            "detail": reason.strip(),
        })
    # 成功用例从 loader 收集名称
    for test in loader.getTestCaseNames(TestLauncherMock):
        tid = f"TestLauncherMock.{test}"
        if not any(s["name"].endswith(tid) for s in scenarios):
            scenarios.append({"name": tid, "ok": True, "status": "passed", "detail": ""})

    policy_available = True
    try:
        import src.policy  # type: ignore  # noqa: F401
    except Exception:
        policy_available = False

    metrics = {
        "total": result.testsRun,
        "passed": result.testsRun - len(result.failures) - len(result.errors)
                   - len(getattr(result, "skipped", [])),
        "failed": len(result.failures) + len(result.errors),
        "skipped": len(getattr(result, "skipped", [])),
        "scenarios": scenarios,
        "notes": {
            "policy_kernel_available": policy_available,
            "vision_test_double": "FakeVision",  # 真实 VisionEngine 由并行包交付
            "real_input": False,
            "qq_spawned": False,
            "qr_timeout_s": L.TIMEOUTS["qr_wait"],
            "row_template": L.SANGUO_ROW_TEMPLATE,
            "row_threshold": L.DEFAULT_ROW_THRESHOLD,
        },
    }
    os.makedirs(ARTIFACT_DIR, exist_ok=True)
    with open(METRICS_PATH, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
    return metrics


if __name__ == "__main__":
    m = _run_suite()
    sys.exit(0 if m["failed"] == 0 else 1)
