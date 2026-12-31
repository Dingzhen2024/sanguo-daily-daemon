# -*- coding: utf-8 -*-
"""PolicyKernel: 8 hard safety gates for the sanguo_daemon daemon.

Contract: ARCH_SPEC.md section 3.

* Ordinary refusals return ``PolicyDecision(allowed=False, executed=False, ...)``
  and never raise. Emergency stops / circuit breakers set ``self.halted=True``
  and every later ``issue`` is refused.
* Shadow mode runs all 8 gates but never calls a real emitter.
* Session ids are resolved dynamically; no session number is hard-coded.
"""

import dataclasses
import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from src import win32io
from src.win32io import (
    SafetyError, get_current_session_id, get_console_session_id,
    pid_is_alive, kernel32,
)

CONFIG_PATH = r"D:\sanguo_daemon\config.json"
ERROR_ALREADY_EXISTS = 183

# ---------------------------------------------------------------------------
# Default configuration
# ---------------------------------------------------------------------------
DEFAULT_CONFIG: Dict[str, Any] = {
    "max_runtime_s": 1500,
    "max_clicks": 400,
    "max_consecutive_failures": 3,
    "max_frame_age_ms": 150,
    "client_size_tolerance_px": 4,
    "enable_copper_spend": False,
    "min_click_interval_s": 0.5,
    "category_min_interval_s": {
        "ad_close": 0.4,
        "popup_dismiss": 0.35,
        "hotkey": 0.5,
    },
    "state_hold_timeout_s": 90.0,
    "external_input_idle_required_s": 5.0,
    "yuanbao_allowed_decrease": 0,
    "copper_spend_daily_cap": 2000,
    "throttle_sleep": False,
}


def load_default_config() -> Dict[str, Any]:
    """Return the merged default config and persist it to config.json."""
    cfg = dict(DEFAULT_CONFIG)
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return cfg


# ---------------------------------------------------------------------------
# Coordinate helpers
# ---------------------------------------------------------------------------
def screen_cu_to_client_norm(
    cu_x: float, cu_y: float,
    client_left: float, client_top: float,
    client_w: float, client_h: float,
    screen_w: float = 1920, screen_h: float = 1080,
) -> Tuple[float, float]:
    """Convert SOP screen 0-1000 coords to client-area 0-1000 coords."""
    sx_px = cu_x / 1000.0 * screen_w
    sy_px = cu_y / 1000.0 * screen_h
    nx = (sx_px - client_left) / client_w * 1000.0
    ny = (sy_px - client_top) / client_h * 1000.0
    return (nx, ny)


def canonical_to_client_norm(cx: float, cy: float) -> Tuple[float, float]:
    return (cx / 450.0 * 1000.0, cy / 864.0 * 1000.0)


# ---------------------------------------------------------------------------
# Blacklists
# ---------------------------------------------------------------------------
# Static free-text blacklist (case-insensitive substring). Bare numbers such
# as 98 / 198 are NOT listed to avoid false positives on combat numbers.
BLACKLIST_WORDS: List[str] = [
    "充值", "付费", "免广告", "免广告卡", "月卡", "周卡", "1元购",
    "一键成熟", "招募", "回归招募", "珍宝阁", "分享", "邀请", "加战队",
    "入战队", "邀请入队", "举报", "开始匹配", "匹配对手", "匹配",
    "对局胜利", "连胜", "击败", "伤害", "活动场", "组队局", "迁移码",
    "生成迁移码", "复制", "激活码", "出售", "卖产物", "兑换玉钱",
    "元宝商店", "退出账号", "退出登录", "切换账号", "从我的中移除",
    "删除好友", "删除", "金令", "天子令", "战令进阶", "精英战令",
    "至尊战令", "节钺令", "战令金令", "奖励追回", "回归礼包付费",
    "聊天发送",
]

# Non-zero yuanbao price, e.g. 10元宝 / 200 元宝. 0元宝 and 免费 do not match.
PRICE_REGEX = re.compile(r"(?<!\d)([1-9]\d*)\s*元宝")

# Static blocked canonical rects (450 x 864): (x, y, w, h).
# 1) Yuanbao shop tab button.
STATIC_SHOP_TAB: List[Tuple[int, int, int, int]] = [(314, 110, 46, 36)]
# 2) Important-notice body (migration code / copy area). Measured on the real
#    Session 8 canonical screenshot (pw_game_can.png): the white X cross spans
#    canonical x=404..417, y=223..236 (center 410.5, 229.5). Keep this body rect
#    right edge at x=396 so the real X cross (and even pad=4 margin) stays clear.
STATIC_NOTICE_BODY: List[Tuple[int, int, int, int]] = [(160, 165, 236, 110)]
# 3) World chat input / send strip.  Only exists on the world-chat pages; the
#    same canonical region is the bottom bar on the lobby (桃源/战队/好友) and
#    the 一键收获 button in 桃源, so it is gated by the confirmed page state.
STATIC_CHAT_INPUT: List[Tuple[int, int, int, int]] = [(120, 760, 300, 95)]
CHAT_INPUT_STATES = {"world", "world_friend_req", "world_chat", "chat", "chat_input"}

STATIC_BLOCKED_RECTS: List[Tuple[int, int, int, int]] = (
    STATIC_SHOP_TAB + STATIC_NOTICE_BODY
)


# ---------------------------------------------------------------------------
# Target whitelist
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class _TargetEntry:
    states: Set[str]
    category: str
    balance_safe: bool


TARGET_WHITELIST: Dict[str, _TargetEntry] = {}


def register_target(
    target_id: str,
    states: Sequence[str],
    category: str = "default",
    balance_safe: bool = True,
) -> None:
    """Register / merge a whitelisted target. Repeated calls merge states."""
    if target_id in TARGET_WHITELIST:
        TARGET_WHITELIST[target_id].states.update(states)
        TARGET_WHITELIST[target_id].category = category
        TARGET_WHITELIST[target_id].balance_safe = balance_safe
    else:
        TARGET_WHITELIST[target_id] = _TargetEntry(
            states=set(states), category=category, balance_safe=balance_safe,
        )


# States reused across entries.
_NAV = {"lobby", "popup", "popup:one_yuan", "popup:notice", "popup:jingzhou",
        "popup:important_notice", "popup:other_activity", "popup:reward_popup"}
_LIKE = {"lobby"}

# --- Navigation / base ---
for _t in ("lobby_back", "back_to_lobby", "exit_power"):
    register_target(_t, _NAV, category="default", balance_safe=True)
register_target("welcome_back", {"popup:important_notice", "welcome_loading", "lobby"}, balance_safe=True)
register_target(
    "cancel_button",
    {"popup:protocol", "popup:offline", "popup:confirm", "forced_offline_popup",
     "lobby", "popup:important_notice"},
    category="popup_dismiss", balance_safe=True,
)
register_target(
    "offline_confirm",
    {"forced_offline_popup", "popup:offline", "popup:confirm", "popup:protocol"},
    category="popup_dismiss", balance_safe=True,
)
register_target("exit_power", {"popup:protocol"}, category="default", balance_safe=True)
register_target("blank_dismiss", {"popup:reward_popup"}, category="popup_dismiss", balance_safe=True)

# --- Daily / claim ---
for _t in ("daily_entry", "daily_claim", "daily_tab_lotus_tree", "tab_tree",
           "tab_draw", "tab_seven", "active_chest_20", "active_chest_40",
           "active_chest_60", "active_chest_80", "active_chest_100",
           "claim_confirm"):
    register_target(_t, {"lobby", "daily", "daily_claim", "seven_day_gift"})

# --- Yuanbao tree ---
for _t in ("tree_harvest", "tree_water", "tree_reward_get"):
    register_target(_t, {"lobby", "yuanbao_tree", "tree"})

# --- Draw ---
register_target("draw_start", {"lobby", "draw_lot", "draw"})
register_target("draw_count_full", {"lobby", "draw"}, balance_safe=True)

# --- Market ---
for _t in ("market_entry", "market_free_card", "market_free_buy", "sold_out"):
    register_target(_t, {"lobby", "market_free", "market"})

# --- Drum ---
for _t in ("drum_entry", "drum_hit"):
    register_target(_t, {"lobby", "clan_drum", "drum"})

# --- Friends / world ---
for _t in ("friend_entry", "friend_tab_game", "friend_gift_all", "friend_like",
           "chat_bar_entry", "world_tab", "world_first_avatar",
           "profile_add_friend", "profile_friend_sent", "profile_close"):
    register_target(_t, {"lobby", "friend_social", "world_friend_req", "friend", "world"})

# --- Taoyuan ---
for _t in ("taoyuan_entry", "ty_harvest_all", "ty_empty_plot", "ty_seed_chive",
           "ty_task_tab", "ty_back"):
    register_target(_t, {"lobby", "taoyuan"})

# --- Welfare ---
for _t in ("welfare_entry", "welfare_free_tag", "welfare_daily_gift",
           "welfare_jindou_tab", "welfare_jindou_task_tab",
           "welfare_ad_claim", "welfare_login_claim", "popup_close_verified"):
    register_target(_t, {"lobby", "welfare_free", "welfare"})

# --- Return ---
for _t in ("return_seven_entry", "return_sign_free"):
    register_target(_t, {"lobby", "return_seven"})

# --- Battle pass (copper only) ---
for _t in ("battle_pass_entry", "battle_pass_reward_tab", "battle_pass_copper_claim"):
    register_target(_t, {"lobby", "battle_pass_copper", "battle_pass"})

# --- Ad ---
register_target("ad_close", {"lobby", "ad_finished_ready", "ad_playing", "ad"}, category="ad_close", balance_safe=True)
register_target("ad_continue_watch", {"ad_playing", "ad_finished_ready"}, category="popup_dismiss", balance_safe=True)
register_target("ad_external_x", {"ad_external_window", "lobby"}, category="popup_dismiss", balance_safe=True)

# --- Launcher targets ---
register_target("launch_sanguo_row", {"launch_qq_panel", "launch_sanguo_list"}, balance_safe=True)
register_target("launch_game_entry", {"launch_game_entry", "launch_sanguo_list"}, balance_safe=True)
register_target("qq_quick_login", {"launch_quick_login"}, balance_safe=True)
register_target("launch_qq_icon", {"launch_qq_panel"}, balance_safe=True)
register_target("launch_popup_x", {"launch_quick_login", "launch_qq_panel"}, category="popup_dismiss", balance_safe=True)

# --- Generic popup X / dismiss targets: '*' means any confirmed non-blacklisted page ---
for _t in ("popup_x", "popup_one_yuan_x", "popup_notice_x", "popup_jingzhou_x",
           "popup_important_x", "popup_other_x"):
    register_target(_t, {"*"}, category="popup_dismiss", balance_safe=True)
register_target("popup_reward_blank", {"popup:reward_popup"}, category="popup_dismiss", balance_safe=True)
register_target("popup_dismiss_blank", {"*"}, category="popup_dismiss", balance_safe=True)
register_target(
    "qq_panel_hotkey",
    {"launch_qq_running", "launcher_qq_running", "launcher_tray_probe",
     "launcher_qq_panel", "launch_qq_panel", "launch_quick_login",
     "shutdown", "lobby"},
    category="hotkey", balance_safe=True,
)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class Action:
    kind: str = "click"
    target_id: str = ""
    x: float = 0.0
    y: float = 0.0
    state: str = ""
    period_id: str = ""
    frame: Any = None
    template_ok: bool = False
    context_ok: bool = False
    labels: Sequence[str] = dataclasses.field(default_factory=tuple)
    category: str = "default"
    hwnd: Optional[int] = None
    extra: Dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class PolicyDecision:
    allowed: bool
    executed: bool
    code: str
    reason: str


class PolicyHalt(RuntimeError):
    """Raised by ``raise_if_halted`` after an emergency stop / circuit breaker."""

    def __init__(self, code: str, reason: str, frame: Any = None):
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.frame = frame


class MockEmitter:
    """Records action summaries only; never touches real input.

    Does not retain the Action object or its frame (which may hold a multi-MB
    numpy bgr image); only a small immutable summary tuple is kept.
    """

    def __init__(self) -> None:
        self.actions: List[tuple] = []
        self.calls: List[tuple] = []

    def __call__(self, action: Action) -> None:
        summary = (action.kind, action.target_id, action.x, action.y, action.period_id)
        self.actions.append(summary)
        self.calls.append(summary)


# ---------------------------------------------------------------------------
# Kernel
# ---------------------------------------------------------------------------
class PolicyKernel:
    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        win32: Any = None,
        emitter: Optional[Callable[[Action], None]] = None,
        mode: str = "shadow",
        session_id: Optional[int] = None,
        lock_dir: Optional[str] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        evidence_cb: Optional[Callable[[str, Any], None]] = None,
        require_mutex: bool = False,
    ):
        self.config: Dict[str, Any] = dict(DEFAULT_CONFIG)
        if config:
            self.config.update(config)
        self.win32 = win32
        self.emitter = emitter
        self.mode = mode
        self.session_id = session_id if session_id is not None else get_current_session_id()
        self.lock_dir = lock_dir or os.path.join(os.environ.get("TEMP", "."), "sanguo_daemon")
        self.clock = clock
        self.sleep = sleep
        self.evidence_cb = evidence_cb
        self.require_mutex = require_mutex
        self.phase = "run"

        # Halt / accounting state
        self.halted = False
        self.halt_reason: Optional[str] = None
        self.halt_code: Optional[str] = None
        self.total_clicks = 0
        self.total_proposed = 0
        self.consecutive_failures = 0
        self.shadow_log: List[Dict[str, Any]] = []
        self.audit_log: List[Dict[str, Any]] = []

        # Binding / page state
        self.bind_hwnd: Optional[int] = None
        self.bind_pid: Optional[int] = None
        self.bind_client_w: Optional[int] = None
        self.bind_client_h: Optional[int] = None
        self.bind_dpi: Optional[int] = None
        self.bind_rect: Optional[Tuple[int, int, int, int]] = None
        self.current_page: str = ""
        self.page_confirmed: bool = False
        self.dynamic_blocked_rects: List[Tuple[int, int, int, int]] = []
        self.whitelist_hwnds: Dict[int, Set[str]] = {}

        # Balance
        self.last_yuanbao: Optional[int] = None
        self.yuanbao_baseline: Optional[int] = None
        self.balances: Dict[str, Any] = {}
        self._last_currency: Dict[str, int] = {}
        self._currency_baseline: Dict[str, int] = {}

        # Tokens / frame state
        self._tokens: Set[tuple] = set()
        self._period_id: str = ""
        self._last_executed_frame_seq: Optional[int] = None
        self.last_action_time_by_cat: Dict[str, float] = {}
        self.started_mono = self.clock()

        # Mutex
        self.lock_acquired = False
        self._mutex_handle: Any = None
        self._lock_file: Optional[str] = None

    # ------------------------------------------------------------------ R1
    def acquire_mutex(self) -> bool:
        if self.lock_acquired:
            return True
        name = f"Local\\SanguoDaemonMutex_S{self.session_id}"
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            return False
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False

        # Lock file takeover logic.
        os.makedirs(self.lock_dir, exist_ok=True)
        self._lock_file = os.path.join(self.lock_dir, f"daemon_s{self.session_id}.lock")
        if os.path.exists(self._lock_file):
            try:
                with open(self._lock_file, "r", encoding="utf-8") as f:
                    old = json.load(f)
                old_pid = int(old.get("pid", 0))
                if pid_is_alive(old_pid):
                    kernel32.CloseHandle(handle)
                    return False
            except (OSError, ValueError, json.JSONDecodeError):
                pass  # corrupt / unreadable lock: take over
        try:
            with open(self._lock_file, "w", encoding="utf-8", newline="\n") as f:
                json.dump({
                    "pid": os.getpid(),
                    "session_id": self.session_id,
                    "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "started_mono": self.clock(),
                    "cmdline": "sanguo_daemon",
                }, f, ensure_ascii=False)
        except OSError:
            pass

        self._mutex_handle = handle
        self.lock_acquired = True
        return True

    def release_mutex(self) -> None:
        if self._mutex_handle:
            kernel32.CloseHandle(self._mutex_handle)
            self._mutex_handle = None
        if self._lock_file and os.path.exists(self._lock_file):
            try:
                os.remove(self._lock_file)
            except OSError:
                pass
        self.lock_acquired = False

    def __enter__(self) -> "PolicyKernel":
        self.acquire_mutex()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release_mutex()

    # ------------------------------------------------------------- binding
    def bind_window(
        self, hwnd: int, pid: int, client_w: int, client_h: int, dpi: int,
        client_rect_screen: Optional[Tuple[int, int, int, int]] = None,
    ) -> None:
        self.bind_hwnd = hwnd
        self.bind_pid = pid
        self.bind_client_w = client_w
        self.bind_client_h = client_h
        self.bind_dpi = dpi
        self.bind_rect = client_rect_screen

    def set_phase(self, phase: str) -> None:
        self.phase = str(phase)

    @staticmethod
    def _is_window_message_action(action: Action) -> bool:
        k = str(action.kind or "").lower()
        tid = str(action.target_id or "").lower()
        extra = action.extra or {}
        if k in ("wm_close", "close_window", "post_message", "send_message", "window_message") or "wm_close" in k:
            return True
        if tid in ("wm_close", "close_game_window", "game_window_close"):
            return True
        if extra.get("wm_close") is True:
            return True
        msg = extra.get("msg", extra.get("message"))
        try:
            if msg is not None and int(msg) == 0x10:  # WM_CLOSE
                return True
        except (TypeError, ValueError):
            pass
        return False

    def set_page(
        self, state: str, page_confirmed: bool, frame: Any = None,
        dynamic_blocked_rects: Optional[List[Tuple[int, int, int, int]]] = None,
    ) -> None:
        self.current_page = state
        self.page_confirmed = page_confirmed
        self.dynamic_blocked_rects = list(dynamic_blocked_rects or [])

    def register_whitelist_hwnd(self, hwnd: int, allowed_target_ids: Set[str]) -> None:
        self.whitelist_hwnds[hwnd] = set(allowed_target_ids)

    # ------------------------------------------------------------- balance
    def set_balances(self, values: Dict[str, Any]) -> None:
        self._apply_balances(values)

    def check_balances(self, values: Dict[str, Any], frame: Any = None,
                       balance_required: bool = True) -> bool:
        self._apply_balances(values, frame=frame)
        return not self.halted

    def _apply_balances(self, values: Dict[str, Any], frame: Any = None) -> None:
        allowed = self.config.get("yuanbao_allowed_decrease", 0)
        copper_cap = self.config.get("copper_spend_daily_cap", 2000)
        copper_enabled = self.config.get("enable_copper_spend", False)
        for k, v in values.items():
            if v is None or not isinstance(v, int):
                continue
            self.balances[k] = v
            prev = self._last_currency.get(k)
            if prev is None:
                self._last_currency[k] = v
                self._currency_baseline.setdefault(k, v)
                if k == "yuanbao":
                    self.yuanbao_baseline = v
                    self.last_yuanbao = v
                continue
            if v >= prev - allowed:
                self._last_currency[k] = v
                if k == "yuanbao":
                    self.last_yuanbao = v
                continue

            # Decrease detected.
            if k == "yuanbao":
                code = f"yuanbao_decrease:{prev}->{v}"
                self._halt(code, f"yuanbao decreased {prev} -> {v}", frame=frame)
            elif k == "copper":
                if not copper_enabled:
                    code = f"copper_unexpected_decrease:{prev}->{v}"
                    self._halt(code, f"copper decreased {prev} -> {v} (spend disabled)", frame=frame)
                else:
                    baseline = self._currency_baseline.get(k, prev)
                    if baseline - v > copper_cap:
                        code = f"copper_spend_cap_exceeded:{baseline}->{v}"
                        self._halt(code, f"copper spend beyond daily cap {copper_cap}", frame=frame)
                    else:
                        self._last_currency[k] = v
            else:
                code = f"{k}_decrease:{prev}->{v}"
                self._halt(code, f"{k} decreased {prev} -> {v}", frame=frame)

    # ------------------------------------------------------------- misc API
    def report_failure(self, reason: str, frame: Any = None) -> None:
        self.consecutive_failures += 1
        self._audit("failure", frame=frame, reason=reason)
        if self.consecutive_failures >= self.config["max_consecutive_failures"]:
            self._halt("consecutive_failures_3", reason, frame=frame)

    def report_success(self) -> None:
        self.consecutive_failures = 0

    def emergency_stop(self, reason: str, frame: Any = None) -> None:
        self._halt("emergency_stop", reason, frame=frame)

    def release_all_tokens_for_period(self, period_id: str) -> None:
        self._tokens = {t for t in self._tokens if t[0] != period_id}

    def raise_if_halted(self) -> None:
        if self.halted:
            raise PolicyHalt(self.halt_code or "halted", self.halt_reason or "halted")

    # ------------------------------------------------------------- guards
    def mouse_guard(self, action: Action, screen_x: float, screen_y: float) -> bool:
        """Default guard: point must be inside the bound client area."""
        if self.win32 is None:
            return True
        if self.bind_rect is not None:
            l, t, r, b = self.bind_rect
            if not (l <= screen_x <= r and t <= screen_y <= b):
                return False
        return True

    # ------------------------------------------------------------- helpers
    def _halt(self, code: str, reason: str, frame: Any = None) -> None:
        self.halted = True
        self.halt_code = code
        self.halt_reason = reason
        if self.evidence_cb:
            try:
                self.evidence_cb(code, frame)
            except Exception:
                pass

    def _reject(self, code: str, reason: str, action: Action) -> PolicyDecision:
        self._audit(code, frame=action.frame, reason=reason, target=action.target_id,
                    state=action.state)
        return PolicyDecision(False, False, code, reason)

    def _audit(self, code: str, frame: Any = None, reason: str = "",
               target: str = "", state: str = "") -> None:
        age = getattr(frame, "age_ms", None)
        self.audit_log.append({
            "ts": self.clock(),
            "code": code,
            "reason": reason,
            "target_id": target,
            "state": state,
            "frame_age_ms": age,
        })

    @staticmethod
    def _is_panel_hotkey(action: Action) -> bool:
        """The single exact Ctrl+Alt+Z panel hotkey (narrow exemption only)."""
        return (
            action.kind == "hotkey"
            and action.target_id == "qq_panel_hotkey"
            and tuple(action.extra.get("vks", ())) == (0x11, 0x12, 0x5A)
        )

    def _check_binding(self, action: Action) -> Tuple[bool, str, str]:
        # Narrow exemption: the exact panel hotkey may fire before any game
        # window is bound (QQ tray state).
        if self._is_panel_hotkey(action):
            return True, "", ""
        if self.bind_hwnd is None:
            return False, "not_bound", "no bound window"
        frame = action.frame
        frame_hwnd = getattr(frame, "hwnd", None)
        target_hwnd = action.hwnd if action.hwnd is not None else frame_hwnd

        whitelisted = (
            action.hwnd is not None
            and action.hwnd in self.whitelist_hwnds
            and action.target_id in self.whitelist_hwnds[action.hwnd]
        )
        if not whitelisted:
            if frame_hwnd is not None and frame_hwnd != self.bind_hwnd:
                return False, "hwnd_mismatch", f"frame hwnd {frame_hwnd} != bound {self.bind_hwnd}"

        if self.win32 is not None:
            if hasattr(self.win32, "is_minimized") and self.win32.is_minimized(self.bind_hwnd):
                return False, "window_minimized", "window is minimized"
            if hasattr(self.win32, "get_client_size"):
                cw, ch = self.win32.get_client_size(self.bind_hwnd)
                tol = self.config["client_size_tolerance_px"]
                if self.bind_client_w is not None and (
                    abs(cw - self.bind_client_w) > tol or abs(ch - self.bind_client_h) > tol
                ):
                    return False, "window_size_changed", f"size {cw}x{ch} vs {self.bind_client_w}x{self.bind_client_h}"
            if hasattr(self.win32, "get_window_dpi") and self.bind_dpi is not None:
                dpi = self.win32.get_window_dpi(self.bind_hwnd)
                if dpi != self.bind_dpi:
                    return False, "dpi_changed", f"dpi {dpi} != {self.bind_dpi}"
        return True, "", ""

    def _check_frame_and_page(self, action: Action) -> Tuple[bool, str, str]:
        panel = self._is_panel_hotkey(action)
        frame = action.frame
        if not panel:
            if frame is None:
                return False, "frame_missing", "no frame attached to action"
            age = getattr(frame, "age_ms", 0.0)
            if age < 0 or age > self.config["max_frame_age_ms"]:
                return False, "stale_frame", f"frame age {age:.1f} ms"
            ok, reason = win32io.is_valid_frame_bgr(getattr(frame, "bgr", None))
            if not ok:
                return False, "black_or_blank_frame", reason

            seq = getattr(frame, "seq", None)
            if seq is not None and self._last_executed_frame_seq is not None:
                if seq <= self._last_executed_frame_seq:
                    return False, "duplicate_frame_seq", f"frame seq {seq} reused"

        if not self.page_confirmed:
            return False, "page_mismatch", "page not confirmed"
        if action.state != self.current_page:
            return False, "page_mismatch", f"state {action.state} != current {self.current_page}"

        entry = TARGET_WHITELIST.get(action.target_id)
        if entry is None:
            return False, "unknown_target", f"target {action.target_id} not whitelisted"
        if "*" not in entry.states and action.state not in entry.states:
            return False, "target_state_not_allowed", f"{action.target_id} not allowed on {action.state}"

        if action.kind == "hotkey":
            vks = tuple(action.extra.get("vks", ()))
            if action.target_id != "qq_panel_hotkey" or vks != (0x11, 0x12, 0x5A):
                return False, "hotkey_not_allowed", "unregistered hotkey"
        else:
            if not (action.template_ok and action.context_ok):
                return False, "single_or_no_factor", "both template_ok and context_ok required"
        return True, "", ""

    @staticmethod
    def _point_in_rect(px: float, py: float, rect: Tuple[int, int, int, int],
                       pad: int = 0) -> bool:
        rx, ry, rw, rh = rect
        return (rx - pad <= px <= rx + rw + pad and ry - pad <= py <= ry + rh + pad)

    def _check_blacklist(self, action: Action) -> Tuple[bool, str, str]:
        for label in action.labels or ():
            text = str(label).lower()
            for word in BLACKLIST_WORDS:
                if word.lower() in text:
                    return False, "blacklist_label", f"label contains '{word}'"
            if PRICE_REGEX.search(str(label)):
                return False, "blacklist_label", f"label has non-zero price: {label}"

        point = action.extra.get("point_canonical")
        if point is None:
            cx = action.x / 1000.0 * 450.0
            cy = action.y / 1000.0 * 864.0
        else:
            cx, cy = point[0], point[1]

        for rect in STATIC_SHOP_TAB:
            if self._point_in_rect(cx, cy, rect):
                return False, "blacklist_rect", f"point {cx:.0f},{cy:.0f} in static rect {rect}"
        # 重要通知正文（迁移码/复制区）只在弹窗页生效：日常页活跃宝箱行
        # y≈177 x=187..384 与这块区域坐标重叠，普通页面不能一刀切拦截。
        if str(action.state or "").startswith("popup"):
            for rect in STATIC_NOTICE_BODY:
                if self._point_in_rect(cx, cy, rect):
                    return False, "blacklist_rect", f"point {cx:.0f},{cy:.0f} in static rect {rect}"
        if action.state in CHAT_INPUT_STATES:
            for rect in STATIC_CHAT_INPUT:
                if self._point_in_rect(cx, cy, rect):
                    return False, "blacklist_rect", f"point {cx:.0f},{cy:.0f} in chat input rect {rect}"
        for rect in self.dynamic_blocked_rects:
            if self._point_in_rect(cx, cy, rect):
                return False, "blacklist_rect", f"point in dynamic blocked rect {rect}"
        for rect in action.extra.get("blocked_rects", []) or []:
            if self._point_in_rect(cx, cy, rect, pad=4):
                return False, "blacklist_rect", f"point in extra blocked rect {rect}"
        return True, "", ""

    def _check_balance(self, action: Action) -> Tuple[bool, str, str]:
        balance_safe = action.extra.get("balance_safe", False) is True
        if not balance_safe and self.last_yuanbao is None:
            return False, "balance_unreadable", "yuanbao unknown and action is not balance_safe"
        if action.extra.get("copper_spend") and not self.config.get("enable_copper_spend", False):
            return False, "copper_spend_disabled", "copper spend disabled by config"
        return True, "", ""

    def _check_token_and_interval(self, action: Action) -> Tuple[bool, str, str]:
        if action.period_id != self._period_id:
            self._tokens = set()
            self._period_id = action.period_id
        key = (action.period_id, action.target_id, round(action.x), round(action.y))
        if key in self._tokens:
            return False, "duplicate_token", "one-shot token already consumed"

        last = self.last_action_time_by_cat.get(action.category)
        if last is not None:
            interval = self.config["category_min_interval_s"].get(
                action.category, self.config["min_click_interval_s"])
            elapsed = self.clock() - last
            if elapsed < interval:
                # Never sleep inside issue(): the caller waits and re-captures a
                # fresh frame before retrying.
                return False, "min_interval_not_met", f"elapsed {elapsed:.2f}s < {interval}"
        return True, "", ""

    def _target_screen(self, action: Action) -> Tuple[float, float]:
        if self.win32 is not None and hasattr(self.win32, "get_client_rect_screen"):
            hwnd = action.hwnd or self.bind_hwnd
            l, t, _, _ = self.win32.get_client_rect_screen(hwnd)
            cw, ch = self.win32.get_client_size(hwnd)
        elif self.bind_rect is not None:
            l, t, _, _ = self.bind_rect
            cw = self.bind_client_w or 450
            ch = self.bind_client_h or 864
        else:
            l, t, cw, ch = 0, 0, 450, 864
        sx = l + action.x / 1000.0 * cw
        sy = t + action.y / 1000.0 * ch
        return sx, sy

    # ------------------------------------------------------------- issue
    def issue(self, action: Action) -> PolicyDecision:
        # Pre-gate: halted / budget / circuit breaker.
        if self.halted:
            return self._reject("halted", self.halt_reason or "halted", action)

        # Window-message phase gate: WM_CLOSE / close-window messages are strictly
        # forbidden outside shutdown/exit phase (never during active business loop).
        if self._is_window_message_action(action) and self.phase not in ("shutdown", "exit"):
            return self._reject(
                "window_msg_phase_forbidden",
                f"window message / WM_CLOSE refused in phase '{self.phase}'",
                action,
            )

        if self.clock() - self.started_mono > self.config["max_runtime_s"]:
            self._halt("runtime_exceeded", "max runtime exceeded")
            return self._reject("runtime_exceeded", "max runtime exceeded", action)

        if max(self.total_clicks, self.total_proposed) >= self.config["max_clicks"]:
            self._halt("budget_exceeded", "max clicks exceeded")
            return self._reject("budget_exceeded", "max clicks exceeded", action)

        if self.consecutive_failures >= self.config["max_consecutive_failures"]:
            self._halt("circuit_breaker", "consecutive failures reached")
            return self._reject("circuit_breaker", "consecutive failures reached", action)

        # R1 mutex
        if self.require_mutex and not self.lock_acquired:
            return self._reject("mutex_not_held", "mutex not acquired", action)

        # External input activity gate (safety pause, not a failure count).
        if self.win32 is not None and hasattr(self.win32, "external_idle_seconds"):
            idle = self.win32.external_idle_seconds()
            if idle < self.config["external_input_idle_required_s"]:
                return self._reject(
                    "external_input_active",
                    f"external input idle {idle:.1f}s < required",
                    action,
                )

        # R2 binding
        ok, code, reason = self._check_binding(action)
        if not ok:
            return self._reject(code, reason, action)

        # R3 fresh frame / double factor / page whitelist
        ok, code, reason = self._check_frame_and_page(action)
        if not ok:
            return self._reject(code, reason, action)

        # R4 blacklist
        ok, code, reason = self._check_blacklist(action)
        if not ok:
            return self._reject(code, reason, action)

        # R5 balance
        ok, code, reason = self._check_balance(action)
        if not ok:
            return self._reject(code, reason, action)

        # R6 one-shot token + category interval
        ok, code, reason = self._check_token_and_interval(action)
        if not ok:
            return self._reject(code, reason, action)

        # R8 mouse guard (panel hotkey has no cursor coordinate to check)
        if not self._is_panel_hotkey(action):
            sx, sy = self._target_screen(action)
            if not self.mouse_guard(action, sx, sy):
                return self._reject("mouse_guard_failed", "cursor guard rejected target", action)

        # Execution
        if self.mode == "shadow":
            self._record_passed(action, executed=False, code="shadow_allow")
            return PolicyDecision(True, False, "shadow_allow", "shadow accepted")

        try:
            self._emit(action)
        except Exception as exc:  # emitter must not break the loop
            self.report_failure(f"emitter exception: {exc}", frame=action.frame)
            return self._reject("emitter_error", str(exc), action)

        self._record_passed(action, executed=True, code="executed")
        return PolicyDecision(True, True, "executed", "ok")

    def _emit(self, action: Action) -> None:
        if self.emitter is not None:
            self.emitter(action)
            return
        if self.win32 is None:
            raise SafetyError("no emitter and no win32 backend")
        self.win32.ensure_live_input_allowed()
        if action.kind == "hotkey":
            self.win32._raw_hotkey(tuple(action.extra.get("vks", ())))
        else:
            self.win32._raw_click_client(
                action.hwnd or self.bind_hwnd, action.x, action.y,
                double=(action.kind == "double_click"),
            )

    def _record_passed(self, action: Action, executed: bool, code: str) -> None:
        self.total_proposed += 1
        if executed:
            self.total_clicks += 1
        frame = action.frame
        if frame is not None:
            seq = getattr(frame, "seq", None)
            if seq is not None:
                self._last_executed_frame_seq = seq
        self._tokens.add((
            action.period_id, action.target_id, round(action.x), round(action.y),
        ))
        self.last_action_time_by_cat[action.category] = self.clock()
        # NOTE: consecutive_failures is NOT reset here. A successful emission
        # without a confirmed page migration must not count as success; only an
        # explicit report_success() (Flow confirms page/reward migrated) clears it.
        if self.mode == "shadow":
            self.shadow_log.append({
                "target_id": action.target_id,
                "state": action.state,
                "x": action.x, "y": action.y,
                "category": action.category,
            })
        self._audit(code, frame=frame, reason=code, target=action.target_id,
                    state=action.state)
