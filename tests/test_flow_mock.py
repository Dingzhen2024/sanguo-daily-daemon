# -*- coding: utf-8 -*-
"""Offline mock tests for SanguoFlow (FlowDaemon package).

Uses FakeWin32 + FakeVision + FakeLauncher. The real PolicyKernel is used when
src.policy is importable; otherwise an in-file FakePolicy mirroring the policy
contract is used, and the fallback is recorded in flow_mock_metrics.json.

Run from D:\\sanguo_daemon:
    D:\\sanguo_daemon\\.venv\\Scripts\\python.exe -B -m unittest tests.test_flow_mock -v
"""

import gc
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, r"D:\sanguo_daemon")

import numpy as np  # noqa: E402

from src.flow import SanguoFlow, NODE_CONFIG, NODE_ORDER  # noqa: E402

# Real policy kernel availability (parallel package may not be ready yet).
try:
    from src.policy import PolicyKernel, Action, MockEmitter, load_default_config  # noqa: E402
    REAL_POLICY = True
    POLICY_IMPORT_ERROR = None
except Exception as _exc:  # pragma: no cover - depends on parallel build
    REAL_POLICY = False
    PolicyKernel = Action = MockEmitter = load_default_config = None
    POLICY_IMPORT_ERROR = "%s: %s" % (type(_exc).__name__, _exc)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, float(s))


class FakeFrame:
    def __init__(self, seq, bgr, mono, hwnd=1000):
        self.hwnd = hwnd
        self.bgr = bgr
        self.captured_mono = mono
        self.seq = seq
        self.width = bgr.shape[1]
        self.height = bgr.shape[0]
        self.dpi = 96

    @property
    def age_ms(self):
        return 0.0


def noise_bgr(seed=1, zero=False):
    rng = np.random.default_rng(seed)
    if zero:
        return np.zeros((864, 450, 3), dtype=np.uint8)
    return rng.integers(80, 170, size=(864, 450, 3), dtype=np.uint8)


class FakeWin32:
    def __init__(self, clock, hwnd=1000, session_id=8, console=5, bgr=None):
        self.clock = clock
        self.hwnd = hwnd
        self.session_id = session_id
        self.console = console
        self._seq = 0
        self.bgr_override = bgr if bgr is not None else noise_bgr(1)
        self.windows = {hwnd: True}
        self.qq_pids = {2001}
        self.posted = []
        self.terminate_calls = []

    def capture(self, hwnd):
        self._seq += 1
        return FakeFrame(self._seq, self.bgr_override, self.clock.now(), hwnd)

    def get_window_info(self, hwnd):
        return {"hwnd": hwnd, "visible": True} if self.windows.get(hwnd) else None

    def enum_session_windows(self, session_id=None):
        if self.windows.get(self.hwnd):
            return [{"hwnd": self.hwnd, "pid": 1234, "cls": "Chrome_WidgetWin_1",
                     "title": "三国杀", "client_w": 450, "client_h": 864}]
        return []

    def enum_session_processes(self, session_id=None, name_filter=None):
        if name_filter and name_filter.lower() == "qq.exe":
            return [{"pid": p, "name": "QQ.exe", "session_id": session_id}
                    for p in self.qq_pids]
        return []

    def post_wm_close(self, hwnd):
        self.posted.append(hwnd)
        return True

    def terminate_session_processes(self, names, session_id, exclude_pids=(),
                                    dry_run=True, timeout_s=15.0):
        self.terminate_calls.append({
            "names": tuple(names), "session_id": session_id, "dry_run": dry_run})
        if not dry_run:
            self.qq_pids = set()
        return {"ok": True, "planned_pids": list(self.qq_pids),
                "terminated_pids": [], "remaining_pids": list(self.qq_pids)}

    def get_console_session_id(self):
        return self.console

    def get_client_size(self, hwnd):
        return (450, 864)

    def is_minimized(self, hwnd):
        return False


def make_obs(state="lobby", page_confirmed=True, targets=None, yb=None,
             popup=None, danger=False, close_ad_ready=False, close_ad_xy=(0, 0),
             blocked=None, labels=None, confidence=0.9):
    return {
        "state": state, "page_confirmed": page_confirmed, "confidence": confidence,
        "close_ad_ready": close_ad_ready, "close_ad_score": 0.9,
        "close_ad_xy": close_ad_xy, "popup": popup, "yb": yb, "yb_score": 0.9,
        "targets": targets or [], "danger": danger, "danger_kind": "",
        "blocked_rects_can": blocked or [], "labels": labels or [], "reason": "",
    }


def make_target(tid, x=500, y=400, label="", score=0.95, template_ok=True,
                context_ok=True, price_amount=0, blocked=False):
    return {"target_id": tid, "x": x, "y": y, "bbox_can": (100, 100, 40, 40),
            "label": label, "score": score, "template_ok": template_ok,
            "context_ok": context_ok, "price_amount": price_amount,
            "blocked": blocked}


class FakeVision:
    def __init__(self, sequence=None, yb=4862):
        self.queue = list(sequence or [])
        self.yb = yb
        self.log = []

    def recognize(self, frame):
        if self.queue:
            o = self.queue.pop(0)
        else:
            o = make_obs(yb=self.yb)
        self.log.append(o)
        return o

    def read_yuanbao(self, can):
        return self.yb, 0.95


class FakeLauncher:
    def __init__(self, hwnd=1000, yb_start=4862, game_center_hwnd=3000):
        self.hwnd = hwnd
        self.yb_start = yb_start
        self.game_center_hwnd = game_center_hwnd

    def launch(self):
        return {"hwnd": self.hwnd, "pid": 1234, "client_size": (450, 864),
                "client_rect": (738, 88, 1186, 952), "dpi": 96,
                "yb_start": self.yb_start, "game_center_hwnd": self.game_center_hwnd}


# ---------------------------------------------------------------------------
# Fallback policy (used only when src.policy is not importable yet)
# ---------------------------------------------------------------------------

class FakeDecision:
    def __init__(self, allowed=True, reason=""):
        self.allowed = allowed
        self.executed = False
        self.code = "ok"
        self.reason = reason


class FakePolicy:
    def __init__(self, config=None, win32=None, emitter=None, mode="shadow",
                 session_id=None, lock_dir=None, clock=None, sleep=None,
                 require_mutex=False):
        self.mode = mode
        self.win32 = win32
        self.emitter = emitter
        self.clock = clock
        self.sleep = sleep
        self.halted = False
        self.halt_reason = None
        self.total_clicks = 0
        self.total_proposed = 0
        self.consecutive_failures = 0
        self.shadow_log = []
        self.audit_log = []
        self.lock_acquired = False
        self._targets = {}
        self.current_page = ""
        self.page_confirmed = False
        self.last_yb = None
        self.emitted = []

    def register_target(self, tid, states=None, category="default", balance_safe=False):
        self._targets[tid] = {"states": states or ["*"], "category": category,
                               "balance_safe": balance_safe}

    def bind_window(self, *a, **k):
        pass

    def set_page(self, state, page_confirmed, frame=None, blocked_rects=None):
        self.current_page = state
        self.page_confirmed = page_confirmed

    def set_balances(self, values):
        yb = values.get("yuanbao")
        if yb is not None:
            if self.last_yb is not None and yb < self.last_yb:
                self.halted = True
                self.halt_reason = "yuanbao_decrease"
            self.last_yb = yb

    def issue(self, action):
        if self.halted:
            return FakeDecision(False, "halted")
        self.total_proposed += 1
        # Keep only small fields; do not retain frame / numpy arrays.
        self.emitted.append({
            "target_id": action.target_id, "x": action.x, "y": action.y,
            "category": action.category, "frame": None,
        })
        if self.mode == "shadow":
            self.shadow_log.append(action.target_id)
        else:
            self.total_clicks += 1
            if self.emitter:
                self.emitter(action)
        return FakeDecision(True)

    def report_success(self):
        self.consecutive_failures = 0

    def report_failure(self, reason, frame=None):
        self.consecutive_failures += 1

    def emergency_stop(self, reason, frame=None):
        self.halted = True
        self.halt_reason = reason

    def raise_if_halted(self):
        pass

    def acquire_mutex(self):
        self.lock_acquired = True
        return True

    def release_mutex(self):
        self.lock_acquired = False


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _write_coverage(coverage):
    d = tempfile.mkdtemp(prefix="sg_cov_")
    p = os.path.join(d, "coverage.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(coverage or {"nodes": {}}, f, ensure_ascii=False)
    return p


_ACTIVE = []


def build_flow(clock, vision, win32, launcher=None, mode="shadow",
               coverage=None, yb=4862):
    lock_dir = tempfile.mkdtemp(prefix="sg_lock_")
    if REAL_POLICY:
        emitter = MockEmitter()
        cfg = load_default_config()
        cfg["throttle_sleep"] = True
        policy = PolicyKernel(config=cfg, win32=win32, emitter=emitter, mode=mode,
                              session_id=8, lock_dir=lock_dir,
                              clock=clock.now, sleep=clock.sleep)
    else:
        emitter = MockEmitter() if MockEmitter else None
        policy = FakePolicy(mode=mode, win32=win32, emitter=emitter,
                            clock=clock.now, sleep=clock.sleep)
    if REAL_POLICY:
        try:
            policy.bind_window(win32.hwnd, 1234, 450, 864, 96, (738, 88, 1186, 952))
        except Exception:
            pass
    tmp = tempfile.mkdtemp(prefix="sg_flow_")
    flow = SanguoFlow(
        mode=mode, config={}, win32=win32, policy=policy, vision=vision,
        launcher=launcher,
        status_path=os.path.join(tmp, "status.json"),
        result_path=os.path.join(tmp, "result.json"),
        evidence_dir=os.path.join(tmp, "evidence"),
        coverage_path=_write_coverage(coverage),
        session_id=8, clock=clock.now, sleep=clock.sleep,
        dependencies_injected=False)
    _ACTIVE.append((flow, policy, emitter, vision))
    return flow, policy, emitter, tmp


_SUPPORTED_KEYS = list(NODE_ORDER) + ["ad_close", "popups", "yuanbao_read"]
SUPPORTED_COVERAGE = {
    "nodes": {k: {"supported": True, "reason": "mock supported"} for k in _SUPPORTED_KEYS}
}


def single_node_coverage(key):
    keys = list(NODE_ORDER) + ["ad_close", "popups", "yuanbao_read"]
    return {"nodes": {k: {"supported": (k == key), "reason": "mock"}
                      for k in keys}}

BLACKLIST_LABELS = {"退出账号", "退出登录", "切换账号", "从我的中移除", "删除好友"}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class FlowMockTests(unittest.TestCase):
    metrics = {"real_policy": REAL_POLICY, "policy_import_error": POLICY_IMPORT_ERROR,
               "tests": {}}

    def setUp(self):
        self.clock = FakeClock()

    def tearDown(self):
        # Release any retained frame / policy / vision references before gc.
        for flow, policy, emitter, vision in _ACTIVE:
            flow._last_frame = None
            flow._last_obs = None
        _ACTIVE.clear()
        gc.collect()

    def _record(self, name, ok, note=""):
        self.metrics["tests"][name] = {"pass": bool(ok), "note": note}

    # ---- 1. unsupported nodes skipped + schema -----------------------------

    def test_1_unsupported_nodes_skip_and_schema(self):
        win32 = FakeWin32(self.clock)
        vision = FakeVision(yb=4862)
        launcher = FakeLauncher(yb_start=4862)
        flow, policy, emitter, tmp = build_flow(self.clock, vision, win32, launcher,
                                                coverage={"nodes": {}})
        result = flow.run()

        required = {"success", "start_yb", "end_yb", "net_yb", "sources",
                    "other_rewards", "skipped", "pending", "halt_reason",
                    "evidence_files", "duration_s", "clicks", "ads_watched"}
        self.assertTrue(required.issubset(result.keys()))
        # Fixed copper-spend guard record.
        self.assertTrue(any("2000铜币" in s for s in result["skipped"]))
        # Every registered node appears in skipped.
        for key in NODE_ORDER:
            cn = NODE_CONFIG[key]["cn"]
            self.assertTrue(any(cn in s for s in result["skipped"]), key)
        self.assertEqual(result["net_yb"], 0)
        # Status file parses and has required keys.
        with open(flow.status_path, "r", encoding="utf-8") as f:
            status = json.load(f)
        for k in ("pid", "session_id", "mode", "state", "phase", "clicks",
                  "yb_start", "yb_last", "ads_watched", "last_error", "heartbeat_ts"):
            self.assertIn(k, status)
        self.assertEqual(result["halt_reason"], None)
        self._record("test_1_unsupported_schema", True,
                     "real_policy=%s" % REAL_POLICY)

    # ---- 2. shadow full flow: zero real emissions, dry-run QQ -------------

    def test_2_shadow_full_flow_zero_emission(self):
        win32 = FakeWin32(self.clock)
        queue = []
        for i, key in enumerate(NODE_ORDER):
            tid = NODE_CONFIG[key]["targets"][0]
            queue.append(make_obs(state="lobby", page_confirmed=True, yb=4862,
                                  targets=[make_target(tid, x=400 + i * 10, y=400)]))
            queue.append(make_obs(state="reward_popup", page_confirmed=True, yb=4862,
                                  popup={"kind": "reward_popup", "x": 500, "y": 200}))
            queue.append(make_obs(yb=4862))
        vision = FakeVision(sequence=queue, yb=4862)
        launcher = FakeLauncher(yb_start=4862)
        flow, policy, emitter, tmp = build_flow(self.clock, vision, win32, launcher,
                                                mode="shadow", coverage=SUPPORTED_COVERAGE)
        result = flow.run()

        # Shadow mode: no real emitter call.
        if emitter is not None:
            self.assertEqual(len(emitter.actions), 0)
        self.assertEqual(policy.total_clicks, 0)
        self.assertGreaterEqual(policy.total_proposed, 1)
        # QQ termination in shadow is dry_run.
        self.assertTrue(win32.terminate_calls)
        for call in win32.terminate_calls:
            self.assertTrue(call["dry_run"])
            self.assertEqual(call["session_id"], 8)
        self.assertEqual(result["halt_reason"], None)
        self._record("test_2_shadow_zero_emission", True,
                     "proposed=%d" % policy.total_proposed)

    # ---- 3. normal ad flow: two-frame close confirm, one ad_close --------

    def test_3_ad_normal_two_frame_confirm(self):
        win32 = FakeWin32(self.clock)
        queue = [
            make_obs(state="ad_playing", close_ad_ready=False),
            make_obs(state="ad_playing", close_ad_ready=False),
            make_obs(state="ad_playing", close_ad_ready=True, close_ad_xy=(300, 120)),
            make_obs(state="ad_playing", close_ad_ready=True, close_ad_xy=(305, 118)),
            make_obs(state="reward_popup", popup={"kind": "reward_popup", "x": 500, "y": 200}),
            make_obs(state="lobby", yb=4862),
        ]
        vision = FakeVision(sequence=queue, yb=4862)
        launcher = FakeLauncher(yb_start=4862)
        flow, policy, emitter, tmp = build_flow(self.clock, vision, win32, launcher,
                                                coverage=SUPPORTED_COVERAGE)
        ok = flow._watch_ad(["lobby"], label="test_ad")
        self.assertTrue(ok)
        close_actions = [a for a in flow.issued_actions if a.target_id == "ad_close"]
        self.assertEqual(len(close_actions), 1)
        self.assertAlmostEqual(close_actions[0].x, 305, places=1)
        self.assertAlmostEqual(close_actions[0].y, 118, places=1)
        self.assertEqual(flow.ads_watched, 1)
        self._record("test_3_ad_normal", True, "")

    # ---- 4. ad timeout: no infinite wait, no stray click ------------------

    def test_4_ad_timeout_no_stray_click(self):
        win32 = FakeWin32(self.clock)
        vision = FakeVision(sequence=[], yb=4862)
        # Forever-ad vision.
        def always_ad(frame):
            return make_obs(state="ad_playing", close_ad_ready=False)
        vision.recognize = always_ad
        launcher = FakeLauncher(yb_start=4862)
        flow, policy, emitter, tmp = build_flow(self.clock, vision, win32, launcher,
                                                coverage=SUPPORTED_COVERAGE)
        ok = flow._watch_ad(["lobby"], max_ad_s=75.0, label="timeout_ad")
        self.assertFalse(ok)
        close_actions = [a for a in flow.issued_actions if a.target_id == "ad_close"]
        self.assertEqual(len(close_actions), 0)
        self.assertTrue(any("75s" in s for s in flow.result["skipped"]))
        self.assertLessEqual(self.clock.t, 75.0 + 1.0)
        self._record("test_4_ad_timeout", True, "clock=%.1f" % self.clock.t)

    # ---- 5. black / unknown page halt, evidence written -------------------

    def test_5_black_and_unknown_page_halt(self):
        # Black frame.
        win32 = FakeWin32(self.clock, bgr=noise_bgr(zero=True))
        vision = FakeVision(sequence=[
            make_obs(state="black_or_unknown", page_confirmed=False, yb=4862),
        ], yb=4862)
        launcher = FakeLauncher(yb_start=4862)
        flow, policy, emitter, tmp = build_flow(self.clock, vision, win32, launcher,
                                                coverage=SUPPORTED_COVERAGE)
        result = flow.run()
        self.assertFalse(result["success"])
        self.assertTrue(result["halt_reason"])
        self.assertTrue(result["evidence_files"])
        for p in result["evidence_files"]:
            self.assertTrue(os.path.exists(p))
            self.assertGreater(os.path.getsize(p), 0)
        self.assertEqual(len(flow.issued_actions), 0)

        # Unknown unhandled popup/page.
        win32b = FakeWin32(self.clock)
        visionb = FakeVision(sequence=[
            make_obs(state="unknown", page_confirmed=False, popup=None),
        ])
        launcherb = FakeLauncher(yb_start=4862)
        flow2, _, _, _ = build_flow(self.clock, visionb, win32b, launcherb,
                                    coverage=SUPPORTED_COVERAGE)
        res2 = flow2.run()
        self.assertFalse(res2["success"])
        self.assertEqual(res2["halt_reason"], "unknown_unhandled_popup_or_page")
        self._record("test_5_black_unknown_halt", True, "")

    # ---- 6. yuanbao decrease emergency: halt, zero shutdown clicks --------

    def test_6_yuanbao_decrease_emergency(self):
        win32 = FakeWin32(self.clock)
        queue = [
            make_obs(state="daily", page_confirmed=True, yb=4862,
                     targets=[make_target("daily_claim", x=500, y=400)]),
            make_obs(state="daily", page_confirmed=True, yb=4861),
        ]
        vision = FakeVision(sequence=queue, yb=4861)
        launcher = FakeLauncher(yb_start=4862)
        flow, policy, emitter, tmp = build_flow(self.clock, vision, win32, launcher,
                                                coverage=SUPPORTED_COVERAGE)
        result = flow.run()
        self.assertTrue(policy.halted)
        self.assertFalse(result["success"])
        # Emergency: no shutdown/exit clicks, no terminate.
        self.assertFalse(any(a.target_id in ("exit_power", "cancel_button",
                                            "offline_confirm", "profile_close")
                             for a in flow.issued_actions))
        self.assertEqual(win32.terminate_calls, [])
        self._record("test_6_yb_decrease", True, "halt=%s" % policy.halt_reason)

    # ---- 7. world friend: at most one application attempt -----------------

    def test_7_world_friend_single_attempt(self):
        # Case A: no confirmation -> pending, no second application.
        win32 = FakeWin32(self.clock)
        queue = [
            make_obs(state="world", page_confirmed=True, yb=4862,
                     targets=[make_target("world_first_avatar", x=300, y=300)]),
            make_obs(state="profile", page_confirmed=True, yb=4862,
                     targets=[make_target("profile_add_friend", x=500, y=500)]),
            make_obs(state="profile", page_confirmed=True, yb=4862,
                     targets=[make_target("profile_close", x=900, y=100)]),
            make_obs(yb=4862),
        ]
        vision = FakeVision(sequence=queue, yb=4862)
        launcher = FakeLauncher(yb_start=4862)
        flow, policy, emitter, tmp = build_flow(
            self.clock, vision, win32, launcher,
            coverage=single_node_coverage("world_friend_req"))
        result = flow.run()
        add_actions = [a for a in flow.issued_actions if a.target_id == "profile_add_friend"]
        self.assertEqual(len(add_actions), 1)
        self.assertTrue(any("已发送好友申请" in p for p in result["pending"]))

        # Case B: confirmation appears -> close profile, node ends.
        win32b = FakeWin32(self.clock)
        queueb = [
            make_obs(state="world", page_confirmed=True, yb=4862,
                     targets=[make_target("world_first_avatar", x=300, y=300)]),
            make_obs(state="profile", page_confirmed=True, yb=4862,
                     targets=[make_target("profile_add_friend", x=500, y=500),
                              make_target("profile_friend_sent", x=500, y=600)]),
            make_obs(state="profile", page_confirmed=True, yb=4862,
                     targets=[make_target("profile_close", x=900, y=100)]),
            make_obs(yb=4862),
        ]
        visionb = FakeVision(sequence=queueb, yb=4862)
        launcherb = FakeLauncher(yb_start=4862)
        flow2, _, _, _ = build_flow(
            self.clock, visionb, win32b, launcherb,
            coverage=single_node_coverage("world_friend_req"))
        res2 = flow2.run()
        add2 = [a for a in flow2.issued_actions if a.target_id == "profile_add_friend"]
        self.assertEqual(len(add2), 1)
        self.assertTrue(any(a.target_id == "profile_close" for a in flow2.issued_actions))
        self._record("test_7_world_friend_once", True, "")

    # ---- 8. normal shutdown order: game -> center -> QQ session filter ----

    def test_8_shutdown_order(self):
        win32 = FakeWin32(self.clock)
        # exit_power once, then game window disappears; cancel_button second.
        queue = [
            make_obs(state="lobby", page_confirmed=True, yb=4862,
                     targets=[make_target("exit_power", x=900, y=60)]),
            make_obs(state="popup", page_confirmed=True, yb=4862,
                     targets=[make_target("cancel_button", x=500, y=400)]),
            make_obs(yb=4862),
        ]
        vision = FakeVision(sequence=queue, yb=4862)
        launcher = FakeLauncher(yb_start=4862, game_center_hwnd=3000)
        flow, policy, emitter, tmp = build_flow(self.clock, vision, win32, launcher,
                                                mode="shadow", coverage=SUPPORTED_COVERAGE)
        # Simulate game window gone after the first exit_power click.
        orig_issue = flow._issue
        def issue_after_first(action):
            dec = orig_issue(action)
            if action.target_id == "exit_power":
                win32.windows = {}
            return dec
        flow._issue = issue_after_first

        result = flow.run()
        # Game window + center closed via WM_CLOSE (non-mouse).
        self.assertIn(1000, win32.posted)
        self.assertIn(3000, win32.posted)
        # QQ terminate filtered to session 8, dry_run in shadow.
        self.assertTrue(win32.terminate_calls)
        for call in win32.terminate_calls:
            self.assertEqual(call["session_id"], 8)
            self.assertTrue(call["dry_run"])
        # No blacklist logout label on any action.
        for a in flow.issued_actions:
            labels = getattr(a, "labels", []) or []
            self.assertFalse(BLACKLIST_LABELS.intersection(labels))
        self._record("test_8_shutdown_order", True, "")


def _write_metrics():
    metrics_dir = os.path.join(os.path.dirname(__file__), "artifacts")
    os.makedirs(metrics_dir, exist_ok=True)
    metrics = FlowMockTests.metrics
    metrics["all_pass"] = all(v["pass"] for v in metrics["tests"].values())
    out = os.path.join(metrics_dir, "flow_mock_metrics.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)


def tearDownModule():
    _write_metrics()


if __name__ == "__main__":
    unittest.main(verbosity=2)
