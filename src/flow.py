# -*- coding: utf-8 -*-
"""SanguoFlow: business state machine for the sanguo-daemon.

Owns: src/flow.py (FlowDaemon package). Interfaces per docs/ARCH_SPEC.md §6 / §6B.

All business decisions go through the injected PolicyKernel; this module never
calls raw SendInput / SetCursorPos / keybd_event, never kills processes by name,
and in emergency shutdown emits zero clicks.
"""

import datetime
import json
import os
import time

try:
    from src.policy import (Action, register_target as _policy_register_target,
                            TARGET_WHITELIST, STATIC_BLOCKED_RECTS,
                            screen_cu_to_client_norm, canonical_to_client_norm)
    _POLICY_IMPORT_OK = True
except Exception:  # parallel package may not be ready yet
    Action = None
    _policy_register_target = None
    TARGET_WHITELIST = {}
    STATIC_BLOCKED_RECTS = []
    screen_cu_to_client_norm = None
    canonical_to_client_norm = None
    _POLICY_IMPORT_OK = False


# ---------------------------------------------------------------------------
# Node registry: big node keys must match coverage.json node keys exactly.
# ---------------------------------------------------------------------------

NODE_CONFIG = {
    "daily_claim": {
        "cn": "每日任务领奖",
        "targets": ["daily_claim", "claim_confirm"],
        "entry": "daily_entry",
        "expected_states": ["daily", "daily_task", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "active_chest": {
        "cn": "活跃宝箱",
        "targets": ["active_chest_20", "active_chest_40", "active_chest_60",
                    "active_chest_80", "active_chest_100", "claim_confirm"],
        "entry": "daily_entry",
        "expected_states": ["active_chest", "daily", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "yuanbao_tree": {
        "cn": "元宝树",
        "targets": ["tree_harvest", "tree_water", "tree_reward_get"],
        "entry": "tab_tree",
        "expected_states": ["tree", "lotus_tree", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "draw_lot": {
        "cn": "抽签",
        "targets": ["draw_start"],
        "entry": "tab_draw",
        "expected_states": ["draw", "lottery", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": 5,
        "balance_safe": False, "category": "default",
    },
    "seven_day_gift": {
        "cn": "七日礼",
        "targets": ["claim_confirm", "seven_day_gift_claim"],
        "entry": "tab_seven",
        "expected_states": ["seven_day", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "market_free": {
        "cn": "集市免费礼包",
        "targets": ["market_free_card", "market_free_buy"],
        "entry": "market_entry",
        "expected_states": ["market", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "clan_drum": {
        "cn": "战队免费战鼓",
        "targets": ["drum_hit"],
        "entry": "drum_entry",
        "expected_states": ["clan", "drum", "lobby"],
        "max_actions": 8, "max_duration": 60.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "friend_social": {
        "cn": "好友赠送与点赞",
        "targets": ["friend_gift_all", "friend_like"],
        "entry": "friend_entry",
        "expected_states": ["friend", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": 2,
        "balance_safe": False, "category": "default",
    },
    "world_friend_req": {
        "cn": "世界好友申请",
        "targets": ["world_first_avatar", "profile_add_friend"],
        "entry": "chat_bar_entry",
        "expected_states": ["world", "profile", "lobby"],
        "max_actions": 6, "max_duration": 60.0, "max_success": 1,
        "balance_safe": False, "category": "default",
    },
    "taoyuan": {
        "cn": "桃源种植收获",
        "targets": ["ty_harvest_all", "ty_seed_chive", "ty_task_tab"],
        "entry": "taoyuan_entry",
        "expected_states": ["taoyuan", "garden", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "welfare_free": {
        "cn": "免费福利与金豆任务",
        "targets": ["welfare_daily_gift", "welfare_ad_claim", "welfare_login_claim"],
        "entry": "welfare_entry",
        "expected_states": ["welfare", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": 3,
        "balance_safe": False, "category": "default",
    },
    "return_seven": {
        "cn": "回归七日签",
        "targets": ["return_sign_free"],
        "entry": "return_seven_entry",
        "expected_states": ["return", "lobby"],
        "max_actions": 8, "max_duration": 60.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "battle_pass_copper": {
        "cn": "战令铜令",
        "targets": ["battle_pass_copper_claim"],
        "entry": "battle_pass_entry",
        "expected_states": ["battle_pass", "lobby"],
        "max_actions": 8, "max_duration": 60.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
    "final_daily_claim": {
        "cn": "日常收尾领奖",
        "targets": ["daily_claim", "claim_confirm"],
        "entry": "daily_entry",
        "expected_states": ["daily", "lobby"],
        "max_actions": 12, "max_duration": 90.0, "max_success": None,
        "balance_safe": False, "category": "default",
    },
}

NODE_ORDER = list(NODE_CONFIG.keys())

# Target ids that are navigation / popup / ad / exit actions: balance_safe True.
NAV_TARGETS = {
    "lobby_back", "welcome_back", "daily_entry", "market_entry", "drum_entry",
    "friend_entry", "chat_bar_entry", "taoyuan_entry", "welfare_entry",
    "return_seven_entry", "battle_pass_entry", "tab_tree", "tab_draw",
    "tab_seven", "exit_power", "cancel_button", "offline_confirm",
    "popup_dismiss_blank", "blank_dismiss", "popup_x", "popup_important_x",
    "popup_notice_x", "popup_jingzhou_x", "popup_one_yuan_x", "popup_other_x",
    "ad_close", "ad_continue_watch", "ad_external_x", "profile_close",
}

AD_STATES = {"ad_playing", "ad_finished_ready", "ad_external_window", "ad"}
BLACK_STATES = {"black_or_unknown", "black", "black_or_flat", "unknown"}
SAFE_LOBBY_STATES = {"lobby", "daily", "lobby_back"}

# Reject codes that are safety/throttling/transient: do NOT burn the circuit
# breaker counter, do not count against the action budget, just sleep and retry.
TRANSIENT_REJECT = {
    "min_interval_not_met", "external_input_active", "stale_frame",
    "duplicate_frame_seq", "page_mismatch",
}
# Deterministic target-level rejects: the button is blocked for good this
# session; record it in the local exclude set instead of looping on it.
DETERMINISTIC_REJECT = {
    "blacklist_rect", "blacklist_label", "copper_spend_disabled",
    "unknown_target", "target_state_not_allowed", "single_or_no_factor",
    "balance_unreadable", "duplicate_token", "copper_spend_cap_exceeded",
}


class _FallbackAction:
    """Stand-in Action used only when src.policy is not importable yet."""

    def __init__(self, kind="click", target_id="", x=0.0, y=0.0, state="",
                 period_id="", frame=None, template_ok=False, context_ok=False,
                 labels=None, category="default", hwnd=None, extra=None):
        self.kind = kind
        self.target_id = target_id
        self.x = x
        self.y = y
        self.state = state
        self.period_id = period_id
        self.frame = frame
        self.template_ok = template_ok
        self.context_ok = context_ok
        self.labels = list(labels or ())
        self.category = category
        self.hwnd = hwnd
        self.extra = dict(extra or {})


class SanguoFlow:
    def __init__(self, mode="shadow", config=None, win32=None, policy=None,
                 vision=None, launcher=None,
                 status_path=r"D:\sanguo_daemon\status.json",
                 result_path=r"D:\sanguo_daemon\result.json",
                 evidence_dir=r"D:\sanguo_daemon\evidence",
                 lock_path=None, clock=time.monotonic, sleep=time.sleep,
                 dependencies_injected=True,
                 coverage_path=r"D:\sanguo_daemon\coverage.json",
                 session_id=None, status_cb=None,
                 max_runtime_s=None, max_clicks=None, node_filter=None):
        self.mode = mode
        self.config = config or {}
        self.win32 = win32
        self.policy = policy
        self.vision = vision
        self.launcher = launcher
        self.clock = clock
        self.sleep = sleep
        self.dependencies_injected = dependencies_injected
        self.status_cb = status_cb
        self.max_runtime_s = max_runtime_s
        self.max_clicks = max_clicks
        self.node_filter = set(node_filter) if node_filter else None
        self._flow_start = None

        self.mocked = (policy is not None and win32 is not None)
        self.coverage_path = coverage_path
        self.status_path = status_path
        self.result_path = result_path
        self.evidence_dir = evidence_dir
        self.lock_path = lock_path

        if session_id is not None:
            self.session_id = int(session_id)
        elif win32 is not None and getattr(win32, "session_id", None) is not None:
            self.session_id = int(win32.session_id)
        else:
            self.session_id = os.getpid()  # placeholder; real win32 resolves it

        os.makedirs(self.evidence_dir, exist_ok=True)
        self.coverage = self._load_coverage()

        self.hwnd = None
        self.game_center_hwnd = None
        self.client_rect = None
        self.ads_watched = 0
        self.period_id = "p0"
        self._period_seq = 0
        self.emergency = False
        self._danger_attempts = 0
        self._last_frame = None
        self._last_obs = None
        self._status_last = 0.0
        self.evidence_files = []
        self.issued_actions = []
        self.qq_exit_result = None

        self.result = {
            "success": None,
            "start_yb": None,
            "end_yb": None,
            "net_yb": None,
            "sources": {},
            "other_rewards": [],
            "skipped": [],
            "pending": [],
            "halt_reason": None,
            "evidence_files": [],
            "duration_s": 0.0,
            "clicks": 0,
            "ads_watched": 0,
        }
        self.status = {
            "pid": os.getpid(),
            "session_id": self.session_id,
            "mode": self.mode,
            "state": "",
            "phase": "",
            "clicks": 0,
            "yb_start": None,
            "yb_last": None,
            "ads_watched": 0,
            "last_error": None,
            "heartbeat_ts": time.time(),
        }

        self._register_flow_targets()

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _atomic_write(self, path, obj):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def _load_coverage(self):
        try:
            with open(self.coverage_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"nodes": {}}

    def _node_supported(self, key):
        node = self.coverage.get("nodes", {}).get(key, {})
        reason = node.get("reason") or "离线模板样本不足，首版保守跳过"
        return bool(node.get("supported", False)), reason

    def _write_status(self, state=None, phase=None, force=False, last_error=None):
        now = self.clock()
        if not force and now - self._status_last < 2.0:
            return
        self._status_last = now
        if state is not None:
            self.status["state"] = state
        if phase is not None:
            self.status["phase"] = phase
        if last_error is not None:
            self.status["last_error"] = last_error
        self.status["clicks"] = getattr(self.policy, "total_clicks",
                                        len(self.issued_actions))
        self.status["yb_start"] = self.result["start_yb"]
        self.status["yb_last"] = self.result["end_yb"]
        self.status["ads_watched"] = self.ads_watched
        sc = getattr(self.win32, "selfcheck_result", None) if self.win32 is not None else None
        if sc is not None:
            self.status["win32_selfcheck"] = sc
        self.status["heartbeat_ts"] = time.time()
        try:
            self._atomic_write(self.status_path, self.status)
        except Exception:
            pass
        if self.status_cb is not None:
            try:
                self.status_cb(state=self.status["state"], phase=self.status["phase"])
            except Exception:
                pass

    def save_evidence(self, tag, frame=None):
        frame = frame if frame is not None else self._last_frame
        safe_tag = "".join(ch if ch.isalnum() else "_" for ch in str(tag))
        path = os.path.join(self.evidence_dir,
                            "evidence_%s_%03d.png" % (safe_tag, len(self.evidence_files)))
        try:
            import cv2
            import numpy as np
            bgr = getattr(frame, "bgr", None)
            if bgr is None:
                bgr = np.zeros((360, 480, 3), dtype=np.uint8)
            if not isinstance(bgr, np.ndarray):
                bgr = np.zeros((360, 480, 3), dtype=np.uint8)
            ok = cv2.imencode(".png", bgr)[1].tofile(path)
            if not ok:
                raise RuntimeError("imencode returned empty")
        except Exception:
            with open(path, "wb") as f:
                f.write(b"PNG-PLACEHOLDER-BYTES")
        self.evidence_files.append(path)
        self.result["evidence_files"].append(path)
        return path

    # ------------------------------------------------------------------
    # Policy / observation thin wrappers
    # ------------------------------------------------------------------

    # Concrete states reused by navigation / popup / ad targets. Never merge "*"
    # into a whitelist entry: "*" would invalidate the R3 state whitelist for
    # that target and overwrite its category / balance_safe on repeated calls.
    NAV_CONCRETE_STATES = {
        "lobby", "daily", "daily_task", "tree", "lotus_tree", "draw", "lottery",
        "market", "taoyuan", "garden", "friend", "world", "clan", "drum",
        "welfare", "return", "battle_pass", "seven_day", "active_chest",
        "profile", "ad_playing", "ad_finished_ready", "ad_external_window", "ad",
        "popup:notice", "popup:important_notice", "popup:one_yuan",
        "popup:jingzhou", "popup:other_activity", "popup:reward_popup",
        "popup:protocol", "popup:offline", "popup:confirm",
        "forced_offline_popup", "welcome_loading",
    }

    def _merge_target_states(self, tid, states, category, balance_safe):
        """Merge `states` into the whitelist without overwriting an existing
        entry's category / balance_safe; only create a fresh entry when absent."""
        states = [s for s in (states or []) if s and s != "*"]
        if not states:
            return
        try:
            entry = TARGET_WHITELIST.get(tid)
            if entry is not None:
                entry.states.update(states)
            elif _policy_register_target is not None:
                _policy_register_target(tid, states=states, category=category,
                                        balance_safe=balance_safe)
            elif self.policy is not None and hasattr(self.policy, "register_target"):
                self.policy.register_target(tid, states=states, category=category,
                                            balance_safe=balance_safe)
        except Exception:
            pass

    def _register_flow_targets(self):
        if self.policy is None and _policy_register_target is None:
            return
        for key, cfg in NODE_CONFIG.items():
            for tid in cfg["targets"]:
                self._merge_target_states(tid, cfg["expected_states"],
                                          cfg["category"], cfg["balance_safe"])
        for tid in NAV_TARGETS:
            self._merge_target_states(tid, self.NAV_CONCRETE_STATES,
                                      "default", True)
        # Safe return-to-lobby navigation targets are allowed on any state:
        # they are balance_safe back buttons, never a business click.
        for tid in ("lobby_back", "back_to_lobby", "welcome_back"):
            self._register_safe_return(tid)

    def _register_safe_return(self, tid):
        try:
            if _policy_register_target is not None:
                _policy_register_target(tid, states=["*"],
                                       category="navigation", balance_safe=True)
            elif self.policy is not None and hasattr(self.policy, "register_target"):
                self.policy.register_target(tid, states=["*"],
                                            category="navigation", balance_safe=True)
        except Exception:
            pass

    def _policy_halted(self):
        halted = self.policy is not None and bool(getattr(self.policy, "halted", False))
        if halted:
            self.emergency = True
            if self.result.get("halt_reason") is None:
                self.result["halt_reason"] = (
                    getattr(self.policy, "halt_code", None)
                    or getattr(self.policy, "halt_reason", None)
                    or "policy_halted")
        return halted

    def _next_period(self):
        self._period_seq += 1
        self.period_id = "p%d" % self._period_seq

    def _dynamic_blocked(self, obs):
        """Blocked rects excluding the Policy's built-in static rects. The
        kernel applies pad=0 to its own STATIC_BLOCKED_RECTS and to
        dynamic_blocked_rects; repeating static rects here would be checked
        with pad=4 and could over-reject the important-notice X."""
        static = {tuple(r) for r in (STATIC_BLOCKED_RECTS or [])}
        out = []
        for r in (self._get(obs, "blocked_rects_can", []) or []):
            try:
                if tuple(r) not in static:
                    out.append(r)
            except Exception:
                out.append(r)
        return out

    def _policy_set_page(self, obs):
        if self.policy is None:
            return
        try:
            self.policy.set_page(self._get(obs, "state", ""),
                                 self._get(obs, "page_confirmed", False),
                                 self._last_frame, self._dynamic_blocked(obs))
        except Exception:
            pass

    def _policy_report_success(self):
        if self.policy is not None and hasattr(self.policy, "report_success"):
            try:
                self.policy.report_success()
            except Exception:
                pass

    def _policy_report_failure(self, reason):
        if self.policy is not None and hasattr(self.policy, "report_failure"):
            try:
                self.policy.report_failure(reason, self._last_frame)
            except Exception:
                pass

    def _observe(self):
        if self.win32 is None or self.vision is None:
            return None
        frame = self.win32.capture(self.hwnd)
        self._last_frame = frame
        obs = self.vision.recognize(frame)
        self._last_obs = obs
        yb = self._get(obs, "yb", None)
        if yb is not None:
            self.result["end_yb"] = yb
            if self.policy is not None and hasattr(self.policy, "set_balances"):
                try:
                    self.policy.set_balances({"yuanbao": yb})
                except Exception:
                    pass
        return obs

    @staticmethod
    def _get(obs, key, default=None):
        if obs is None:
            return default
        if isinstance(obs, dict):
            return obs.get(key, default)
        return getattr(obs, key, default)

    def _has_target(self, obs, tid):
        return self._find_target(obs, [tid]) is not None

    def _find_target(self, obs, tids):
        if isinstance(tids, str):
            tids = [tids]
        for t in self._get(obs, "targets", []) or []:
            if isinstance(t, dict):
                if t.get("target_id") in tids:
                    return t
            elif getattr(t, "target_id", None) in tids:
                return t
        return None

    def _pick_candidate(self, obs, tids):
        for t in self._get(obs, "targets", []) or []:
            if not isinstance(t, dict):
                t = {k: getattr(t, k, None) for k in
                     ("target_id", "x", "y", "bbox_can", "label", "score",
                      "template_ok", "context_ok", "price_amount", "blocked")}
            if t.get("target_id") not in tids:
                continue
            if t.get("blocked"):
                continue
            if not t.get("template_ok") or not t.get("context_ok"):
                continue
            price = t.get("price_amount")
            if price is not None and price != 0:
                continue
            return t
        return None

    def _build_action(self, target, obs, category="default", balance_safe=False,
                      x=None, y=None, target_id=None):
        if Action is not None:
            ActionCls = Action
        else:
            ActionCls = _FallbackAction
        tid = target_id or target.get("target_id") if isinstance(target, dict) else (
            target_id or getattr(target, "target_id", ""))
        if x is None:
            x = target.get("x", 0.0) if isinstance(target, dict) else getattr(target, "x", 0.0)
        if y is None:
            y = target.get("y", 0.0) if isinstance(target, dict) else getattr(target, "y", 0.0)
        lbl = (target.get("label") if isinstance(target, dict)
               else getattr(target, "label", None))
        labels = [lbl] if lbl else []
        return ActionCls(
            kind="click",
            target_id=tid,
            x=float(x),
            y=float(y),
            state=self._get(obs, "state", ""),
            period_id=self.period_id,
            frame=self._last_frame,
            template_ok=bool(target.get("template_ok", True)) if isinstance(target, dict)
            else bool(getattr(target, "template_ok", True)),
            context_ok=bool(target.get("context_ok", True)) if isinstance(target, dict)
            else bool(getattr(target, "context_ok", True)),
            labels=labels,
            category=category,
            extra={"balance_safe": balance_safe,
                   "blocked_rects": list(self._dynamic_blocked(obs))})

    def _issue(self, action):
        self.issued_actions.append(action)
        if self.policy is None:
            class _D:
                allowed = True
                executed = False
                reason = "no_policy"
            return _D()
        try:
            return self.policy.issue(action)
        except Exception as e:
            class _D:
                allowed = False
                executed = False
                reason = str(e)
            return _D()

    def _report_failure(self, reason):
        self._policy_report_failure(reason)

    def _post_action_wait(self):
        return 0.5

    def _migrated(self, obs_before, obs_after):
        if obs_after is None:
            return False
        if self._get(obs_after, "popup", None) is not None:
            return True
        after_yb = self._get(obs_after, "yb", None)
        before_yb = self._get(obs_before, "yb", None)
        if after_yb is not None and before_yb is not None and after_yb > before_yb:
            return True
        return self._get(obs_after, "state", "") != self._get(obs_before, "state", "")

    def _record_reward(self, before_yb, after_yb, cn):
        if after_yb is not None and before_yb is not None and after_yb > before_yb:
            self.result["sources"][cn] = self.result["sources"].get(cn, 0) + (after_yb - before_yb)
        elif after_yb is None:
            self.result["other_rewards"].append(
                "%s(奖励弹层已确认,元宝增量未单独回读)" % cn)

    def _is_ad_state(self, obs):
        if obs is None:
            return False
        if self._get(obs, "close_ad_ready", False):
            return True
        if self._get(obs, "state", "") in AD_STATES:
            return True
        if self._has_target(obs, "ad_continue_watch") or self._has_target(obs, "ad_external_x"):
            return True
        return False

    def _is_unknown_page(self, obs):
        if obs is None:
            return True
        if self._get(obs, "popup", None) is not None:
            return False
        if self._is_ad_state(obs):
            return False
        if self._get(obs, "danger", False):
            return False
        if self._get(obs, "page_confirmed", False):
            return False
        return self._get(obs, "state", "") not in SAFE_LOBBY_STATES

    # ------------------------------------------------------------------
    # Launch
    # ------------------------------------------------------------------

    def _launch(self):
        self._write_status(state="launch", phase="launch", force=True)
        if self.launcher is None:
            self.hwnd = getattr(self.win32, "game_hwnd", None)
            if self.hwnd is None:
                self.hwnd = getattr(self.win32, "hwnd", None)
            return
        try:
            info = self.launcher.launch()
        except Exception as e:
            code = getattr(e, "status_code", None)
            reason = str(getattr(e, "reason", e))
            if code == "need_user_qr":
                self.result["halt_reason"] = "need_user_qr"
                self.result["pending"].append("需要用户在影子桌面完成 QQ 登录/扫码后重试")
                self.result["pending"].append(reason)
                self._write_status(state="need_user_qr", phase="need_user_qr", force=True)
                self.emergency = True
                return
            raise

        self.hwnd = info.get("hwnd")
        self.game_center_hwnd = info.get("game_center_hwnd")
        pid = info.get("pid")
        size = info.get("client_size") or (450, 864)
        rect = info.get("client_rect")
        dpi = info.get("dpi", 96)
        self.client_rect = rect
        if self.policy is not None and hasattr(self.policy, "bind_window"):
            try:
                self.policy.bind_window(self.hwnd, pid, size[0], size[1], dpi, rect)
            except Exception:
                pass

        yb_read_ok, yb_read_reason = self._node_supported("yuanbao_read")
        if not yb_read_ok:
            self.result["skipped"].append(
                "元宝读取(yuanbao_read)未支持: %s，业务点击按余额保护0点击" % yb_read_reason)

        yb_start = info.get("yb_start")
        if yb_start is None:
            obs = self._observe()
            yb_start = self._get(obs, "yb", None)
        if yb_start is not None:
            self.result["start_yb"] = yb_start
            self.result["end_yb"] = yb_start
            if self.policy is not None and hasattr(self.policy, "set_balances"):
                try:
                    self.policy.set_balances({"yuanbao": yb_start})
                except Exception:
                    pass
        else:
            self.result["pending"].append("起始元宝读数未确认，按余额保护原则不进入业务点击")
            self.result["halt_reason"] = "start_yb_unreadable"
            self.emergency = True
            self.save_evidence("start_yb_unreadable", self._last_frame)

    # ------------------------------------------------------------------
    # Node loop
    # ------------------------------------------------------------------

    def _run_nodes(self):
        # Fixed copper-spend guard record (config default False, node not authorized).
        self.result["skipped"].append(
            "消耗2000铜币任务(首版铜/元宝商店双因子未达标且enable_copper_spend=false，保护元宝不自动点)")
        # Cross-cutting capability keys (not in NODE_ORDER): record them as
        # skipped when unsupported, zero clicks.
        cross_cut = {
            "ad_close": "关闭广告能力(ad_close)未支持: %s，相关广告0点击跳过",
            "popups": "弹窗处理(popups)未支持: %s，相关弹窗0点击跳过",
            "yuanbao_read": "元宝读取(yuanbao_read)未支持: %s，业务点击按余额保护0点击跳过",
        }
        for ckey, fmt in cross_cut.items():
            if ckey in NODE_CONFIG:
                continue
            supported, reason = self._node_supported(ckey)
            if not supported:
                self.result["skipped"].append(fmt % reason)
        self._skip_unknown_streak = 0
        has_supported_biz = any(
            NODE_CONFIG.get(k) is not None
            and (self.node_filter is None or k in self.node_filter)
            and self._node_supported(k)[0]
            for k in NODE_ORDER
        )
        for key in NODE_ORDER:
            if self.emergency or self._policy_halted():
                break
            if self.node_filter is not None and key not in self.node_filter:
                continue
            if self.max_runtime_s is not None and \
                    self.clock() - self._flow_start > self.max_runtime_s:
                break
            cfg = NODE_CONFIG.get(key)
            if cfg is None:
                self.result["skipped"].append("节点(%s)未在配置中登记，安全跳过" % key)
                continue
            supported, reason = self._node_supported(key)
            self._write_status(state="node", phase="%s(%s)" % (cfg["cn"], key))
            if not supported:
                if has_supported_biz:
                    # Supported nodes run their own black/unknown health gate in _generic_node.
                    self.result["skipped"].append("%s(%s)" % (cfg["cn"], reason))
                    continue
                # All selected business nodes are unsupported: run explicit health gate so we
                # never spin through unknown/black frames and then exit normally with WM_CLOSE.
                obs_h = self._observe()
                if obs_h is None or self._get(obs_h, "state", "") in BLACK_STATES:
                    self._halt("black_or_capture_unreadable", obs_h)
                    break
                if self._is_unknown_page(obs_h) and not self._get(obs_h, "danger", False) \
                        and self._get(obs_h, "popup", None) is None and not self._is_ad_state(obs_h):
                    self._skip_unknown_streak += 1
                    if self._skip_unknown_streak >= 3:
                        self._halt("unknown_or_black_frame", obs_h)
                        break
                    self.sleep(0.5)
                    continue
                self._skip_unknown_streak = 0
                self.result["skipped"].append("%s(%s)" % (cfg["cn"], reason))
                continue
            try:
                self._run_node(key, cfg)
            except Exception as e:
                self.result["skipped"].append("%s(运行异常: %s)" % (cfg["cn"], e))
                self.save_evidence("node_error", self._last_frame)
            if self.emergency or self._policy_halted():
                break

    def _run_node(self, key, cfg):
        self._danger_attempts = 0
        if key == "world_friend_req":
            self._node_world_friend(cfg)
        else:
            self._generic_node(key, cfg)

    def _generic_node(self, key, cfg):
        start = self.clock()
        success = 0
        actions = 0
        stuck = 0
        iters = 0
        excluded = set()
        max_iters = cfg["max_actions"] * 8 + 20
        targets = [t for t in cfg["targets"] if t not in excluded]
        while (actions < cfg["max_actions"]
               and self.clock() - start < cfg["max_duration"]
               and iters < max_iters):
            iters += 1
            if self._policy_halted():
                break
            released = getattr(self.policy, "total_clicks", None)
            if released is None:
                released = len(self.issued_actions)
            if self.max_clicks is not None and released >= self.max_clicks:
                break
            obs = self._observe()
            if obs is None:
                self._halt("black_or_capture_unreadable", None)
                break
            if self._handle_popups_and_ads(obs) == "halt":
                break
            if self._get(obs, "state", "") in BLACK_STATES:
                self._halt("black_or_capture_unreadable", obs)
                break
            if self._policy_halted():
                break
            if self._get(obs, "danger", False):
                self._handle_danger(obs)
                continue
            if self._is_ad_state(obs):
                self._watch_ad(cfg["expected_states"], label=cfg["cn"])
                continue
            if not self._get(obs, "page_confirmed", False):
                # Page not confirmed: not an action failure; do not burn the
                # circuit-breaker counter. After repeated unconfirmed frames on
                # an unknown/unsafe page, halt and keep the scene (zero clicks,
                # no blind back-button press).
                stuck += 1
                if stuck >= 3:
                    self._halt("unknown_unhandled_popup_or_page", obs)
                    break
                self.sleep(0.5)
                continue
            targets = [t for t in cfg["targets"] if t not in excluded]
            t = self._pick_candidate(obs, targets)
            if t is None:
                if self._node_completed(obs, cfg):
                    break
                # No verified candidate on this page: not an action failure.
                stuck += 1
                if stuck >= 3:
                    self._leave_to_lobby()
                    break
                continue
            self._policy_set_page(obs)
            action = self._build_action(t, obs, category=cfg["category"],
                                        balance_safe=cfg["balance_safe"])
            dec = self._issue(action)
            code = getattr(dec, "code", None) or getattr(dec, "reason", "")
            if not getattr(dec, "allowed", False):
                # Pre-action reject: zero real clicks. Never report_failure for
                # a rejected action; the breaker counts executed actions only.
                if code in TRANSIENT_REJECT:
                    self.sleep(0.4)
                elif code in DETERMINISTIC_REJECT:
                    excluded.add(getattr(action, "target_id", ""))
                # emitter_error: kernel already recorded a failure; do not double
                # report. Other unknown rejects are also skipped here.
                continue
            actions += 1
            self.sleep(self._post_action_wait())
            obs2 = self._observe()
            self._handle_popups_and_ads(obs2)
            before = self._get(obs, "yb", None)
            after = self._get(obs2, "yb", None)
            if self._migrated(obs, obs2):
                self._policy_report_success()
                success += 1
                self._record_reward(before, after, cfg["cn"])
                self._next_period()
                if cfg.get("max_success") and success >= cfg["max_success"]:
                    break
            elif code != "emitter_error":
                self._report_failure("no_migration")
                # Rotate the one-shot token period so the next retry runs on a
                # fresh frame instead of being self-locked by duplicate_token.
                self._next_period()

    def _node_completed(self, obs, cfg):
        # Node-specific completion heuristics.
        if self._has_target(obs, "draw_count_full"):
            return True
        if self._has_target(obs, "sold_out"):
            return True
        return False

    def _node_world_friend(self, cfg):
        """World friend application: at most one application click ever."""
        start = self.clock()
        actions = 0
        sent = False
        friend_attempted = False
        iters = 0
        max_iters = cfg["max_actions"] * 8 + 20
        while (actions < cfg["max_actions"]
               and self.clock() - start < cfg["max_duration"]
               and iters < max_iters):
            iters += 1
            if self._policy_halted():
                break
            obs = self._observe()
            if obs is None:
                break
            if self._handle_popups_and_ads(obs) == "halt":
                break
            if not self._get(obs, "page_confirmed", False):
                self.sleep(0.5)
                continue
            if friend_attempted:
                # Never send a second friend request regardless of outcome.
                break
            t = self._pick_candidate(obs, ["profile_add_friend"])
            if t is None:
                entry = self._pick_candidate(obs, ["world_first_avatar"])
                if entry is not None:
                    self._policy_set_page(obs)
                    dec = self._issue(self._build_action(
                        entry, obs, balance_safe=False))
                    actions += 1
                    if getattr(dec, "allowed", False):
                        self.sleep(0.5)
                    continue
                continue
            self._policy_set_page(obs)
            dec = self._issue(self._build_action(t, obs, balance_safe=False))
            actions += 1
            friend_attempted = True
            if not getattr(dec, "allowed", False):
                # Pre-action reject: no click fired; close the profile and stop
                # this node without retrying the friend button.
                self.result["pending"].append(
                    "世界好友申请被策略拦截，未发射加好友点击，待人工确认")
                self._close_profile(obs)
                break
            self.sleep(0.6)
            obs2 = self._observe()
            if self._has_target(obs2, "profile_friend_sent"):
                sent = True
                self._close_profile(obs2)
            else:
                self.result["pending"].append(
                    "世界好友申请已尝试1次，未见到「已发送好友申请」确认，待人工确认")
                self._close_profile(obs2)
                break
        self._leave_to_lobby()

    def _close_profile(self, obs):
        t = self._pick_candidate(obs, ["profile_close"])
        if t is not None:
            self._policy_set_page(obs)
            self._issue(self._build_action(t, obs, category="popup_dismiss",
                                          balance_safe=True))

    def _leave_to_lobby(self):
        obs = self._observe()
        if obs is None:
            return
        t = self._pick_candidate(obs, ["lobby_back"])
        if t is not None:
            self._policy_set_page(obs)
            self._issue(self._build_action(t, obs, balance_safe=True))
            self.sleep(0.5)

    # ------------------------------------------------------------------
    # Popups and ads
    # ------------------------------------------------------------------

    def _handle_popups_and_ads(self, obs):
        if obs is None:
            return "ok"
        popup = self._get(obs, "popup", None)
        if popup is not None:
            popups_ok, popups_reason = self._node_supported("popups")
            if not popups_ok:
                # Popup dismissal unsupported: zero clicks, hold the scene.
                self._halt("popup_unsupported_hold", obs)
                return "halt"
            kind = self._get(popup, "kind", "other")
            if kind == "reward_popup":
                self._dismiss_reward_popup(obs)
            elif kind == "important_notice":
                self._dismiss_important_notice(obs)
            else:
                self._dismiss_other_popup(obs, kind)
            return "ok"
        if self._is_unknown_page(obs):
            self._halt("unknown_unhandled_popup_or_page", obs)
            return "halt"
        return "ok"

    def _canon_to_client(self, cx, cy):
        if canonical_to_client_norm is not None:
            return canonical_to_client_norm(cx, cy)
        return (cx / 450.0 * 1000.0, cy / 864.0 * 1000.0)

    def _dismiss_reward_popup(self, obs):
        t = self._pick_candidate(obs, ["popup_dismiss_blank", "blank_dismiss"])
        if t is not None:
            self._policy_set_page(obs)
            dec = self._issue(self._build_action(t, obs, category="popup_dismiss",
                                                 balance_safe=True))
        else:
            # Safe blank point (canonical 225,700): outside the static chat
            # input blacklist rect; do not reuse the SOP lower-right blank.
            x, y = self._canon_to_client(225, 700)
            action = self._build_action(
                {"target_id": "popup_dismiss_blank", "x": x, "y": y,
                 "template_ok": True, "context_ok": True},
                obs, category="popup_dismiss", balance_safe=True)
            self._policy_set_page(obs)
            dec = self._issue(action)
        if getattr(dec, "allowed", False):
            self._next_period()
        self.sleep(0.5)

    def _dismiss_important_notice(self, obs):
        popup = self._get(obs, "popup", {})
        x = self._get(popup, "x", 0.0)
        y = self._get(popup, "y", 0.0)
        t = self._find_target(obs, ["popup_important_x", "popup_x"])
        tid = "popup_important_x" if t is not None else "popup_x"
        self._policy_set_page(obs)
        dec = self._issue(self._build_action(
            {"target_id": tid, "x": x, "y": y, "template_ok": True,
             "context_ok": True},
            obs, category="popup_dismiss", balance_safe=True))
        if getattr(dec, "allowed", False):
            self._next_period()
        self.sleep(0.6)
        obs2 = self._observe()
        if obs2 is None:
            return
        state2 = self._get(obs2, "state", "")
        if "welcome" in state2 or "loading" in state2:
            deadline = self.clock() + 8.0
            obs3 = obs2
            welcome_iters = 0
            while self.clock() < deadline and welcome_iters < 30:
                welcome_iters += 1
                obs3 = self._observe()
                if self._has_target(obs3, "welcome_back"):
                    break
                self.sleep(0.3)
            t = self._pick_candidate(obs3, ["welcome_back"])
            if t is not None:
                self._policy_set_page(obs3)
                dec = self._issue(self._build_action(t, obs3, category="popup_dismiss",
                                                     balance_safe=True))
                if getattr(dec, "allowed", False):
                    self._next_period()

    def _dismiss_other_popup(self, obs, kind):
        mapping = {
            "notice": "popup_notice_x",
            "jingzhou": "popup_jingzhou_x",
            "one_yuan": "popup_one_yuan_x",
            "other_activity": "popup_other_x",
        }
        tid = mapping.get(kind, "popup_x")
        popup = self._get(obs, "popup", {})
        x = self._get(popup, "x", 0.0)
        y = self._get(popup, "y", 0.0)
        self._policy_set_page(obs)
        dec = self._issue(self._build_action(
            {"target_id": tid, "x": x, "y": y, "template_ok": True,
             "context_ok": True},
            obs, category="popup_dismiss", balance_safe=True))
        if getattr(dec, "allowed", False):
            self._next_period()

    def _handle_danger(self, obs):
        t = self._pick_candidate(obs, ["lobby_back"])
        if t is None:
            self._halt("danger_page_no_safe_back", obs)
            return
        # One safe-return attempt per danger encounter; a second danger frame
        # means we are still stuck on the dangerous page -> zero-click hold.
        if self._danger_attempts >= 1:
            self._halt("danger_page_unresolved", obs)
            return
        self._danger_attempts += 1
        self._policy_set_page(obs)
        dec = self._issue(self._build_action(t, obs, balance_safe=True))
        if getattr(dec, "allowed", False):
            # The safe back button is not a business action: a successful
            # release counts as success, never as a breaker failure.
            self._next_period()
            self._policy_report_success()
            self.sleep(0.5)
        else:
            self._halt("danger_page_no_safe_back", obs)

    def _watch_ad(self, expected_return_states=None, max_ad_s=75.0, label="ad"):
        expected_return_states = expected_return_states or []
        ad_ok, _ad_reason = self._node_supported("ad_close")
        if not ad_ok:
            # Ad close / continue-watch unsupported: zero ad clicks, skip.
            return False
        start = self.clock()
        closed = False
        ad_iters = 0
        ad_max_iters = int(max_ad_s / 0.1) + 50
        while self.clock() - start < max_ad_s and ad_iters < ad_max_iters:
            ad_iters += 1
            if self._policy_halted():
                return False
            obs = self._observe()
            if obs is None:
                break
            cw = self._pick_candidate(obs, ["ad_continue_watch"])
            if cw is not None:
                self._policy_set_page(obs)
                self._issue(self._build_action(cw, obs, category="popup_dismiss",
                                               balance_safe=True))
                self.sleep(0.3)
                continue
            if self._get(obs, "close_ad_ready", False):
                ts1 = self.clock()
                xy1 = self._get(obs, "close_ad_xy", (0, 0))
                gap = self.clock() - ts1
                if gap < 0.15:
                    self.sleep(0.15 - gap)
                obs2 = self._observe()
                if obs2 is not None and self._get(obs2, "close_ad_ready", False):
                    xy2 = self._get(obs2, "close_ad_xy", xy1)
                    if not self._xy_close(xy1, xy2, 20.0):
                        self.result["skipped"].append(
                            "%s广告关闭钮位置跳变未确认，安全退出本次广告（0乱点）" % label)
                        return False
                    self._policy_set_page(obs2)
                    action = self._build_action(
                        {"target_id": "ad_close", "x": xy2[0], "y": xy2[1],
                         "template_ok": True, "context_ok": True},
                        obs2, category="ad_close", balance_safe=True)
                    dec = self._issue(action)
                    if getattr(dec, "allowed", False):
                        closed = True
                        break
                self.sleep(0.3)
                continue
            if expected_return_states and self._get(obs, "state", "") in expected_return_states \
                    and self._get(obs, "page_confirmed", False):
                return True
            self.sleep(0.15)

        if not closed:
            self.result["skipped"].append(
                "%s广告超过75s未结束，停止本次广告流程" % label)
            return False

        deadline = self.clock() + 8.0
        post_iters = 0
        while self.clock() < deadline and post_iters < 40:
            post_iters += 1
            obs = self._observe()
            if obs is None:
                break
            if self._get(obs, "popup", None) is not None and \
                    self._get(self._get(obs, "popup"), "kind", "") == "reward_popup":
                self._dismiss_reward_popup(obs)
                continue
            if expected_return_states and self._get(obs, "state", "") in expected_return_states \
                    and self._get(obs, "page_confirmed", False):
                break
            self.sleep(0.3)
        self.ads_watched += 1
        return True

    @staticmethod
    def _xy_close(a, b, tol):
        try:
            return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol
        except Exception:
            return False

    def _sop_to_client(self, cu_x, cu_y):
        if screen_cu_to_client_norm is not None:
            rect = self.client_rect or (738, 88, 448, 864)
            l, t, r, b = rect
            return screen_cu_to_client_norm(cu_x, cu_y, l, t, r - l, b - t)
        return (cu_x / 1000.0 * 450 / 450 * 1000,
                cu_y / 1000.0 * 864 / 864 * 1000)

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------

    def _halt(self, reason, obs=None):
        self.emergency = True
        self.result["halt_reason"] = reason
        self.result["success"] = False
        if self.policy is not None and hasattr(self.policy, "emergency_stop"):
            try:
                self.policy.emergency_stop(reason, self._last_frame)
            except Exception:
                pass
        self.save_evidence(reason, self._last_frame)
        self._write_status(state="halt", phase=reason, force=True, last_error=reason)

    def _is_emergency(self):
        if self.emergency:
            return True
        if self._policy_halted():
            return True
        if self._last_obs is not None and self._get(self._last_obs, "state", "") in BLACK_STATES:
            return True
        hr = self.result.get("halt_reason")
        if hr in ("start_yb_unreadable", "unknown_unhandled_popup_or_page",
                  "danger_page_no_safe_back", "danger_page_unresolved",
                  "popup_unsupported_hold", "yuanbao_read_unsupported"):
            return True
        if hr and hr.startswith("black_"):
            return True
        return False

    def _safe_shutdown(self):
        self._write_status(state="shutdown", phase="shutdown", force=True)
        if self._is_emergency():
            # Emergency: zero clicks, zero WM_CLOSE, zero process termination;
            # keep the scene for diagnosis.
            self.result["pending"].append(
                "因急停/黑屏/未知页面异常停机，保留现场供诊断，未执行关窗与退出点击")
            self._write_status(state="emergency_hold", phase="emergency_hold", force=True)
            return
        if self.mode != "live":
            # Non-live (shadow etc.): 100% zero side effects on windows/processes.
            # Never send WM_CLOSE and never terminate QQ; only read PIDs for report.
            rem_pids = sorted(int(p) for p in self._qq_pids() if p is not None)
            self.result["qq_remaining_pids"] = rem_pids
            self.result["qq_exit_incomplete"] = False
            self.result["shadow_zero_side_effect_cleanup"] = True
            self.result["skipped"].append(
                "shadow模式零副作用保护：未发送任何WM_CLOSE/关窗消息，未退出游戏与QQ进程")
            return
        # Normal shutdown only: tell the policy we are in the shutdown phase so
        # exit/close messages are permitted. Emergency path above never reaches
        # here and sends zero WM_CLOSE.
        if self.policy is not None and hasattr(self.policy, "set_phase"):
            try:
                self.policy.set_phase("shutdown")
            except Exception:
                pass
        if self.hwnd is not None:
            self._close_game_window()
        if self.game_center_hwnd is not None and self.mode == "live":
            try:
                self.win32.post_wm_close(self.game_center_hwnd)
            except Exception:
                pass
        self._close_qq()

    def _close_game_window(self):
        rounds = 0
        while rounds < 3 and self._window_exists(self.hwnd):
            if self._is_emergency():
                return
            # Fresh frame per step; the power button and the popup confirm /
            # cancel are mutually exclusive so the same frame must not produce
            # two contradictory clicks.
            obs = self._observe()
            if obs is None:
                break
            t = self._pick_candidate(obs, ["exit_power"])
            if t is not None:
                self._policy_set_page(obs)
                self._issue(self._build_action(t, obs, balance_safe=True))
                self.sleep(0.6)
            obs2 = self._observe()
            if obs2 is None:
                break
            offline = self._pick_candidate(obs2, ["offline_confirm"])
            cancel = self._pick_candidate(obs2, ["cancel_button"])
            if offline is not None:
                # Forced offline / confirm: confirm without re-login.
                self._policy_set_page(obs2)
                self._issue(self._build_action(offline, obs2,
                                               category="popup_dismiss",
                                               balance_safe=True))
            elif cancel is not None:
                # Protocol / server-selection popup: cancel.
                self._policy_set_page(obs2)
                self._issue(self._build_action(cancel, obs2,
                                               category="popup_dismiss",
                                               balance_safe=True))
            self.sleep(0.5)
            rounds += 1
        if self._window_exists(self.hwnd) and self.mode == "live":
            try:
                self.win32.post_wm_close(self.hwnd)
            except Exception:
                pass

    def _window_exists(self, hwnd):
        if hwnd is None or self.win32 is None:
            return False
        try:
            info = self.win32.get_window_info(hwnd)
            return info is not None
        except Exception:
            return False

    def _close_qq(self):
        qq_wins = self._find_qq_panel_windows() if self.mode == "live" else []
        for w in qq_wins:
            try:
                self.win32.post_wm_close(w["hwnd"])
            except Exception:
                pass
        dry_run = not self._real_termination_allowed()
        try:
            self.qq_exit_result = self.win32.terminate_session_processes(
                names=("QQ.exe",), session_id=self.session_id, dry_run=dry_run)
        except Exception as e:
            self.qq_exit_result = {"ok": False, "reason": str(e)}
        deadline = self.clock() + 15.0
        qq_iters = 0
        while self.clock() < deadline and qq_iters < 30:
            qq_iters += 1
            if self._qq_count() == 0:
                break
            self.sleep(1.0)
        if self._qq_count() > 0:
            try:
                self.win32.terminate_session_processes(
                    names=("QQ.exe",), session_id=self.session_id, dry_run=dry_run)
            except Exception:
                pass
        # Hard verification against real session QQ.exe processes (never report false exit success).
        rem_pids = sorted(int(p) for p in self._qq_pids() if p is not None)
        self.result["qq_remaining_pids"] = rem_pids
        self.result["qq_exit_incomplete"] = bool(rem_pids)
        if rem_pids and self.mode == "live":
            self.result["success"] = False
            if not self.result.get("halt_reason"):
                self.result["halt_reason"] = "qq_exit_incomplete"

    def _find_qq_panel_windows(self):
        if self.win32 is None:
            return []
        qq_pids = self._qq_pids()
        try:
            wins = self.win32.enum_session_windows(session_id=self.session_id)
        except Exception:
            return []
        out = []
        for w in wins:
            if isinstance(w, dict):
                cls = w.get("cls", "")
                title = w.get("title", "")
                pid = w.get("pid")
            else:
                cls = getattr(w, "cls", "")
                title = getattr(w, "title", "")
                pid = getattr(w, "pid", None)
            if cls == "Chrome_WidgetWin_1" and title == "QQ" and pid in qq_pids:
                out.append({"hwnd": getattr(w, "hwnd", None) if not isinstance(w, dict)
                            else w.get("hwnd"), "pid": pid})
        return out

    def _qq_pids(self):
        if self.win32 is None:
            return set()
        try:
            procs = self.win32.enum_session_processes(session_id=self.session_id,
                                                      name_filter="QQ.exe")
        except Exception:
            return set()
        pids = set()
        for p in procs:
            if isinstance(p, dict):
                if p.get("name", "").lower() == "qq.exe":
                    pids.add(p.get("pid"))
            else:
                if getattr(p, "name", "").lower() == "qq.exe":
                    pids.add(getattr(p, "pid", None))
        return pids

    def _qq_count(self):
        return len(self._qq_pids())

    def _real_termination_allowed(self):
        if self.mocked:
            return False
        if self.mode != "live":
            return False
        cons = getattr(self.win32, "get_console_session_id", None)
        if callable(cons):
            try:
                if self.session_id == cons():
                    return False
            except Exception:
                return False
        return True

    # ------------------------------------------------------------------
    # Finalize
    # ------------------------------------------------------------------

    def _read_end_balance(self):
        obs = self._observe()
        yb = self._get(obs, "yb", None)
        if yb is not None:
            self.result["end_yb"] = yb

    def _finalize(self, start_mono):
        res = self.result
        res["duration_s"] = round(self.clock() - start_mono, 3)
        res["clicks"] = getattr(self.policy, "total_clicks", len(self.issued_actions))
        res["ads_watched"] = self.ads_watched
        if res["start_yb"] is not None and res["end_yb"] is not None:
            res["net_yb"] = res["end_yb"] - res["start_yb"]
        else:
            res["net_yb"] = None
        if res["halt_reason"] is None and self._policy_halted():
            self.emergency = True
            res["halt_reason"] = (
                getattr(self.policy, "halt_code", None)
                or getattr(self.policy, "halt_reason", None)
                or "policy_halted")
        sc = getattr(self.win32, "selfcheck_result", None) if self.win32 is not None else None
        if sc is not None:
            res["win32_selfcheck"] = sc
        if self.mode == "live" and res.get("qq_exit_incomplete"):
            res["success"] = False
            if not res.get("halt_reason"):
                res["halt_reason"] = "qq_exit_incomplete"
        if res["success"] is None:
            res["success"] = res["halt_reason"] is None
        res["daily_report"] = self._build_daily_report()
        try:
            self._atomic_write(self.result_path, res)
        except Exception:
            pass
        self._write_status(
            state="finished" if res["success"] else "finished_error",
            phase="done", force=True)

    def _build_daily_report(self):
        res = self.result
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        if res["start_yb"] is not None and res["end_yb"] is not None:
            yb_line = "元宝｜%d→%d，+%d" % (
                res["start_yb"], res["end_yb"],
                res["net_yb"] if res["net_yb"] is not None else 0)
        else:
            yb_line = "元宝｜未确认→未确认，+未确认"
        src = "；".join("%s+%s" % (k, v) for k, v in res["sources"].items()) or "无"
        other = "；".join(res["other_rewards"]) or "无"
        seen_labels = set()
        short_items = []
        for raw_item in res["skipped"]:
            s = str(raw_item)
            if s.startswith("shadow模式零副作用保护"):
                continue
            label = s.split("(")[0].split("（")[0].strip()
            if not label or label in seen_labels:
                continue
            seen_labels.add(label)
            if label.startswith("元宝读取"):
                short_items.append("元宝读取(全库字库接受率未达标,仅作只读参考)")
                continue
            inner = s[s.find("(") + 1:s.rfind(")")] if "(" in s else ""
            clause = inner.split("；")[0].split("，")[0] or "样本未达标"
            clause = clause.replace("（", " ").split(" (")[0]
            reason = clause[:18].rstrip("（(")
            short_items.append("%s(%s)" % (label[:12], reason))
        skipped = "；".join(short_items) if short_items else "无"
        pending = "；".join(res["pending"]) or "无"
        ok = "成功" if res["success"] else "失败(%s)" % (res["halt_reason"] or "未知")
        return [
            "日期｜%s｜%s" % (today, ok),
            yb_line,
            "来源｜%s" % src,
            "其它｜%s" % other,
            "未做｜%s" % skipped,
            "待定｜%s" % pending,
        ]

    def run(self):
        start_mono = self.clock()
        self._flow_start = start_mono
        self._write_status(state="starting", phase="init", force=True)
        try:
            self._launch()
            if not self.emergency and not self._policy_halted():
                self._run_nodes()
            self._read_end_balance()
            self._safe_shutdown()
        except Exception as e:
            self.result["success"] = False
            self.result["halt_reason"] = self.result["halt_reason"] or (
                "flow_exception: %s: %s" % (type(e).__name__, e))
            self.save_evidence("exception", self._last_frame)
            self._write_status(state="error", phase="exception", force=True,
                               last_error=str(e))
        self._finalize(start_mono)
        return self.result
