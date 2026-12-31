# -*- coding: utf-8 -*-
"""Offline unit tests for the PolicyKernel 8 gates and win32io layer.

All tests run offline in Session 5 with fake emitters / fake win32 / fake
clock. No real SendInput / SetCursorPos / keybd_event is ever triggered.

Run:
    D:\\sanguo_daemon\\.venv\\Scripts\\python.exe -B -m unittest tests.test_policy_faults -v
or directly:
    D:\\sanguo_daemon\\.venv\\Scripts\\python.exe -B tests\\test_policy_faults.py
"""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, r"D:\sanguo_daemon")

from src import policy, win32io  # noqa: E402
from src.policy import Action, MockEmitter, PolicyKernel  # noqa: E402
from src.win32io import ProcInfo  # noqa: E402


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------
class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, seconds: float):
        self.t += seconds


class FakeWin32:
    """Minimal injectable win32 double for R2 / R8 / external-input gates."""

    def __init__(self, size=(450, 864), minimized=False, dpi=96,
                 rect=(0, 0, 450, 864), idle_seconds=100.0):
        self.size = size
        self.minimized = minimized
        self.dpi = dpi
        self.rect = rect
        self.idle_seconds = idle_seconds
        self.ensure_called = False

    def get_client_size(self, hwnd):
        return self.size

    def is_minimized(self, hwnd):
        return self.minimized

    def get_window_dpi(self, hwnd):
        return self.dpi

    def get_client_rect_screen(self, hwnd):
        return self.rect

    def external_idle_seconds(self):
        return self.idle_seconds

    def ensure_live_input_allowed(self):
        self.ensure_called = True
        return True


def make_frame(seq=1, age=0.0, hwnd=100, bgr=None):
    if bgr is None:
        rng = np.random.default_rng(seq)
        bgr = rng.integers(0, 255, size=(86, 45, 3), dtype=np.uint8)
    return SimpleNamespace(
        hwnd=hwnd, bgr=bgr, captured_mono=0.0, width=450, height=864,
        dpi=96, seq=seq, age_ms=age,
    )


def make_action(**kw):
    frame = kw.pop("frame", None) or make_frame(seq=kw.pop("seq", 1))
    defaults = dict(
        kind="click", target_id="lobby_back", x=500.0, y=500.0,
        state="lobby", period_id="p1", frame=frame,
        template_ok=True, context_ok=True, labels=(), category="default",
        hwnd=None, extra={"balance_safe": True},
    )
    defaults.update(kw)
    return Action(**defaults)


def make_kernel(**kw):
    config = dict(policy.DEFAULT_CONFIG)
    config["throttle_sleep"] = False
    config["min_click_interval_s"] = 0.0
    config["category_min_interval_s"] = {}
    config.update(kw.pop("config", {}))
    clock = kw.pop("clock", FakeClock())
    k = PolicyKernel(
        config=config, win32=kw.pop("win32", None),
        emitter=MockEmitter(), mode=kw.pop("mode", "shadow"),
        clock=clock, **kw,
    )
    k.bind_window(100, 1, 450, 864, 96, (0, 0, 450, 864))
    k.set_page("lobby", True)
    return k


# ---------------------------------------------------------------------------
# ctypes prototypes / struct
# ---------------------------------------------------------------------------
class TestCtypesPrototypes(unittest.TestCase):
    def test_input_size_is_40(self):
        self.assertEqual(win32io.sizeof_input(), 40)

    def test_struct_fields_no_overflow(self):
        inp = win32io.INPUT()
        inp.type = 0
        inp._u.mi.dx = 1
        inp._u.mi.dy = 2
        inp._u.mi.dwExtraInfo = 123456789
        ev = win32io.INPUT()
        ev.type = 1
        ev._u.ki.wVk = 0x11
        ev._u.ki.dwExtraInfo = 1
        self.assertEqual(ctypes_sizeof(inp), 40)

    def test_prototypes_declared(self):
        io = win32io.Win32IO()
        self.assertEqual(io.session_id, win32io.get_current_session_id())
        for name in ("SendInput", "SetCursorPos", "GetCursorPos", "PrintWindow",
                     "CreateMutexW", "OpenProcess", "TerminateProcess",
                     "PostMessageW", "GetLastInputInfo"):
            dll = win32io.kernel32 if name in (
                "CreateMutexW", "OpenProcess", "TerminateProcess") else win32io.user32
            self.assertTrue(hasattr(dll, name), name)
        self.assertTrue(hasattr(win32io.gdi32, "GetDIBits"))
        self.assertTrue(hasattr(win32io.gdi32, "BitBlt"))


def ctypes_sizeof(obj):
    import ctypes
    return ctypes.sizeof(obj)


# ---------------------------------------------------------------------------
# R1: single-instance mutex
# ---------------------------------------------------------------------------
class TestR1Mutex(unittest.TestCase):
    def test_two_instances_block(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = make_kernel(lock_dir=d, require_mutex=True)
            self.assertTrue(p1.acquire_mutex())
            p2 = make_kernel(lock_dir=d, require_mutex=True)
            self.assertFalse(p2.acquire_mutex())
            dec = p2.issue(make_action())
            self.assertFalse(dec.allowed)
            self.assertEqual(p2.emitter.calls, [])
            p1.release_mutex()

    def test_dead_pid_lock_takeover(self):
        with tempfile.TemporaryDirectory() as d:
            lock = os.path.join(d, f"daemon_s{win32io.get_current_session_id()}.lock")
            with open(lock, "w", encoding="utf-8") as f:
                json.dump({"pid": 999999999, "session_id": 1, "started": "x",
                           "started_mono": 0, "cmdline": "other"}, f)
            p = make_kernel(lock_dir=d, require_mutex=True)
            self.assertTrue(p.acquire_mutex())
            p.release_mutex()


# ---------------------------------------------------------------------------
# R2: window binding
# ---------------------------------------------------------------------------
class TestR2Binding(unittest.TestCase):
    def test_size_change_3px_passes(self):
        w32 = FakeWin32(size=(453, 864))
        k = make_kernel(win32=w32)
        dec = k.issue(make_action())
        self.assertTrue(dec.allowed, dec.reason)

    def test_size_change_10px_rejected(self):
        w32 = FakeWin32(size=(460, 864))
        k = make_kernel(win32=w32)
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "window_size_changed")

    def test_minimized_rejected(self):
        w32 = FakeWin32(minimized=True)
        k = make_kernel(win32=w32)
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "window_minimized")

    def test_hwnd_mismatch_rejected(self):
        k = make_kernel()
        dec = k.issue(make_action(frame=make_frame(hwnd=200)))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "hwnd_mismatch")


# ---------------------------------------------------------------------------
# R3: fresh frame, double factor, page whitelist
# ---------------------------------------------------------------------------
class TestR3FrameAndPage(unittest.TestCase):
    def test_stale_frame_rejected(self):
        k = make_kernel()
        dec = k.issue(make_action(frame=make_frame(age=200)))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "stale_frame")

    def test_black_frame_rejected(self):
        k = make_kernel()
        black = np.zeros((86, 45, 3), dtype=np.uint8)
        dec = k.issue(make_action(frame=make_frame(bgr=black)))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "black_or_blank_frame")

    def test_page_not_confirmed_rejected(self):
        k = make_kernel()
        k.set_page("lobby", False)
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "page_mismatch")

    def test_state_mismatch_rejected(self):
        k = make_kernel()
        dec = k.issue(make_action(state="market"))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "page_mismatch")

    def test_template_factor_rejected(self):
        k = make_kernel()
        dec = k.issue(make_action(template_ok=False))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "single_or_no_factor")

    def test_context_factor_rejected(self):
        k = make_kernel()
        dec = k.issue(make_action(context_ok=False))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "single_or_no_factor")

    def test_reused_frame_seq_rejected(self):
        k = make_kernel()
        f = make_frame(seq=11)
        first = k.issue(make_action(frame=f))
        self.assertTrue(first.allowed, first.reason)
        second = k.issue(make_action(frame=f))
        self.assertFalse(second.allowed)
        self.assertEqual(second.code, "duplicate_frame_seq")


# ---------------------------------------------------------------------------
# R4: blacklist
# ---------------------------------------------------------------------------
class TestR4Blacklist(unittest.TestCase):
    def test_shop_tab_rect_rejected(self):
        k = make_kernel()
        # canonical (337, 128) sits inside shop tab rect (314,110,46,36)
        x = 337 / 450.0 * 1000
        y = 128 / 864.0 * 1000
        dec = k.issue(make_action(x=x, y=y))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "blacklist_rect")

    def test_dynamic_blocked_rect_rejected(self):
        k = make_kernel()
        k.set_page("lobby", True, dynamic_blocked_rects=[(100, 100, 200, 100)])
        dec = k.issue(make_action(x=200 / 450 * 1000, y=150 / 864 * 1000))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "blacklist_rect")

    def test_extra_blocked_rect_with_4px_padding_rejected(self):
        k = make_kernel()
        rect = (30, 300, 50, 40)  # canonical x 30-80, y 300-340 (free area)
        # Point 3 px outside the right edge (still inside the 4 px pad).
        x = 83 / 450.0 * 1000
        y = 320 / 864.0 * 1000
        dec = k.issue(make_action(
            x=x, y=y, extra={"balance_safe": True, "blocked_rects": [rect]}))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "blacklist_rect")

    def test_label_blacklist_words(self):
        words = ["充值", "一键成熟", "招募", "奖励追回", "匹配", "出售",
                 "迁移码", "分享", "金令", "天子令", "退出账号"]
        for word in words:
            k = make_kernel()
            dec = k.issue(make_action(labels=[word]))
            self.assertFalse(dec.allowed, f"word {word} should be rejected")
            self.assertEqual(dec.code, "blacklist_label", word)

    def test_price_label(self):
        k = make_kernel()
        dec = k.issue(make_action(labels=["10元宝"]))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "blacklist_label")

    def test_free_labels_pass(self):
        for label in ["0元宝", "免费", "元宝树"]:
            k = make_kernel()
            dec = k.issue(make_action(labels=[label]))
            self.assertTrue(dec.allowed, f"{label}: {dec.reason}")

    def test_important_notice_x_outside_body_rect(self):
        k = make_kernel()
        # canonical (415, 145): outside body rect (160,165,250,110) and shop rect.
        x = 415 / 450.0 * 1000
        y = 145 / 864.0 * 1000
        dec = k.issue(make_action(target_id="popup_important_x", x=x, y=y))
        self.assertTrue(dec.allowed, dec.reason)

    def test_chat_input_rect_rejected(self):
        k = make_kernel()
        x = 270 / 450.0 * 1000
        y = 800 / 864.0 * 1000
        dec = k.issue(make_action(x=x, y=y))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "blacklist_rect")


# ---------------------------------------------------------------------------
# R5: balance protection
# ---------------------------------------------------------------------------
class TestR5Balance(unittest.TestCase):
    def _decrease_scenario(self, after: int):
        k = make_kernel()
        k.set_balances({"yuanbao": 100})
        k.set_balances({"yuanbao": after})
        self.assertTrue(k.halted)
        self.assertIn("yuanbao_decrease", k.halt_code)
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(k.emitter.calls, [])

    def test_decrease_1_halt(self):
        self._decrease_scenario(99)

    def test_decrease_50_halt(self):
        self._decrease_scenario(50)

    def test_decrease_500_halt(self):
        self._decrease_scenario(-400)

    def test_increase_allowed(self):
        k = make_kernel()
        k.set_balances({"yuanbao": 100})
        k.set_balances({"yuanbao": 101})
        self.assertFalse(k.halted)
        dec = k.issue(make_action())
        self.assertTrue(dec.allowed, dec.reason)

    def test_unreadable_balance_blocks_non_safe_action(self):
        k = make_kernel()  # no yuanbao reading at all
        dec = k.issue(make_action(extra={"balance_safe": False}))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "balance_unreadable")


# ---------------------------------------------------------------------------
# Throttle: no in-issue sleep; interval rejection
# ---------------------------------------------------------------------------
class TestThrottle(unittest.TestCase):
    def test_min_interval_rejects_without_sleep(self):
        clock = FakeClock()
        sleeps: list = []
        k = PolicyKernel(
            config=dict(policy.DEFAULT_CONFIG), emitter=MockEmitter(),
            mode="shadow", clock=clock, sleep=lambda s: sleeps.append(s),
        )
        k.bind_window(100, 1, 450, 864, 96, (0, 0, 450, 864))
        k.set_page("lobby", True)

        self.assertTrue(k.issue(make_action(seq=1, x=100)).allowed)
        d2 = k.issue(make_action(seq=2, x=200))
        self.assertFalse(d2.allowed)
        self.assertEqual(d2.code, "min_interval_not_met")
        self.assertEqual(sleeps, [])  # issue() must not sleep

        clock.advance(0.6)
        d3 = k.issue(make_action(seq=3, x=300))
        self.assertTrue(d3.allowed, d3.reason)


# ---------------------------------------------------------------------------
# Extended currency red-line protection
# ---------------------------------------------------------------------------
class TestCurrencyProtection(unittest.TestCase):
    def _kernel(self):
        k = PolicyKernel(
            config=dict(policy.DEFAULT_CONFIG), emitter=MockEmitter(), mode="shadow",
        )
        k.bind_window(100, 1, 450, 864, 96, (0, 0, 450, 864))
        k.set_page("lobby", True)
        return k

    def test_yuqian_decrease_halts(self):
        k = self._kernel()
        k.set_balances({"yuqian": 100})
        k.set_balances({"yuqian": 90})
        self.assertTrue(k.halted)
        self.assertIn("yuqian_decrease", k.halt_code)
        self.assertFalse(k.issue(make_action()).allowed)
        self.assertEqual(k.emitter.calls, [])

    def test_taoyuan_coin_decrease_halts(self):
        k = self._kernel()
        k.set_balances({"taoyuan_coin": 100})
        k.set_balances({"taoyuan_coin": 80})
        self.assertTrue(k.halted)
        self.assertIn("taoyuan_coin_decrease", k.halt_code)
        self.assertFalse(k.issue(make_action()).allowed)
        self.assertEqual(k.emitter.calls, [])

    def test_copper_decrease_halts_when_spend_disabled(self):
        k = self._kernel()
        self.assertFalse(k.config["enable_copper_spend"])
        k.set_balances({"copper": 500})
        k.set_balances({"copper": 400})
        self.assertTrue(k.halted)
        self.assertIn("copper_unexpected_decrease", k.halt_code)
        self.assertFalse(k.issue(make_action()).allowed)
        self.assertEqual(k.emitter.calls, [])


# ---------------------------------------------------------------------------
# R6: one-shot token
# ---------------------------------------------------------------------------
class TestR6Token(unittest.TestCase):
    def test_duplicate_token_rejected(self):
        k = make_kernel()
        first = k.issue(make_action())
        self.assertTrue(first.allowed)
        second = k.issue(make_action(frame=make_frame(seq=2)))
        self.assertFalse(second.allowed)
        self.assertEqual(second.code, "duplicate_token")

    def test_new_period_and_new_frame_pass(self):
        k = make_kernel()
        k.issue(make_action(period_id="p1", frame=make_frame(seq=1)))
        dec = k.issue(make_action(period_id="p2", frame=make_frame(seq=2)))
        self.assertTrue(dec.allowed, dec.reason)

    def test_new_period_same_frame_seq_rejected(self):
        k = make_kernel()
        f = make_frame(seq=1)
        k.issue(make_action(period_id="p1", frame=f))
        dec = k.issue(make_action(period_id="p2", frame=f))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "duplicate_frame_seq")


# ---------------------------------------------------------------------------
# R7: budget / circuit breaker
# ---------------------------------------------------------------------------
class TestR7Budget(unittest.TestCase):
    def test_three_failures_circuit_breaker(self):
        k = make_kernel()
        k.report_failure("one")
        k.report_failure("two")
        self.assertFalse(k.halted)
        k.report_failure("three")
        self.assertTrue(k.halted)
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "halted")

    def test_emission_does_not_clear_failure_count(self):
        k = make_kernel()
        k.report_failure("one")
        k.report_failure("two")
        self.assertFalse(k.halted)
        self.assertTrue(k.issue(make_action(seq=1)).allowed)
        self.assertEqual(k.consecutive_failures, 2)  # emission must not reset
        k.report_success()
        self.assertEqual(k.consecutive_failures, 0)

    def test_max_clicks_enforced(self):
        k = make_kernel(config={"max_clicks": 2})
        self.assertTrue(k.issue(make_action(seq=1, x=100)).allowed)
        self.assertTrue(k.issue(make_action(seq=2, x=200)).allowed)
        dec = k.issue(make_action(seq=3, x=300))
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "budget_exceeded")

    def test_max_runtime_enforced(self):
        clock = FakeClock()
        k = make_kernel(clock=clock)
        clock.advance(2000)
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "runtime_exceeded")


# ---------------------------------------------------------------------------
# R8: mouse guard
# ---------------------------------------------------------------------------
class TestR8MouseGuard(unittest.TestCase):
    def test_guard_rejection_blocks_emitter(self):
        k = make_kernel()
        k.mouse_guard = lambda action, sx, sy: False
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "mouse_guard_failed")
        self.assertEqual(k.emitter.calls, [])


# ---------------------------------------------------------------------------
# External input activity gate
# ---------------------------------------------------------------------------
class TestExternalInput(unittest.TestCase):
    def test_recent_external_input_blocks(self):
        w32 = FakeWin32(idle_seconds=1.0)
        k = make_kernel(win32=w32)
        dec = k.issue(make_action())
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "external_input_active")
        self.assertEqual(k.emitter.calls, [])

    def test_idle_external_input_passes(self):
        w32 = FakeWin32(idle_seconds=10.0)
        k = make_kernel(win32=w32)
        dec = k.issue(make_action())
        self.assertTrue(dec.allowed, dec.reason)


# ---------------------------------------------------------------------------
# Shadow mode: no real emitter
# ---------------------------------------------------------------------------
class TestShadowMode(unittest.TestCase):
    def test_twenty_shadow_actions_no_emitter(self):
        k = make_kernel(mode="shadow")
        for i in range(20):
            dec = k.issue(make_action(seq=i + 1, x=100.0 + i * 5))
            self.assertTrue(dec.allowed, dec.reason)
            self.assertFalse(dec.executed)
            self.assertEqual(dec.code, "shadow_allow")
        self.assertEqual(k.emitter.calls, [])
        self.assertEqual(len(k.shadow_log), 20)
        self.assertEqual(k.total_clicks, 0)
        self.assertEqual(k.total_proposed, 20)


# ---------------------------------------------------------------------------
# Panel hotkey narrow exemption (Ctrl+Alt+Z before any game window bound)
# ---------------------------------------------------------------------------
class TestPanelHotkeyExemption(unittest.TestCase):
    def _panel_hotkey(self, vks=(0x11, 0x12, 0x5A), target="qq_panel_hotkey",
                      state="launch_qq_panel", frame=None):
        return Action(
            kind="hotkey", target_id=target, state=state, period_id="p1",
            frame=frame, category="hotkey",
            extra={"vks": vks, "balance_safe": True},
        )

    def test_hotkey_fires_without_binding_or_frame(self):
        k = PolicyKernel(
            config=dict(policy.DEFAULT_CONFIG), emitter=MockEmitter(),
            mode="live", clock=FakeClock(),
        )
        k.set_page("launch_qq_panel", True)
        dec = k.issue(self._panel_hotkey())
        self.assertTrue(dec.allowed, dec.reason)
        self.assertTrue(dec.executed)
        self.assertEqual(len(k.emitter.calls), 1)

    def test_non_panel_hotkey_rejected(self):
        k = PolicyKernel(
            config=dict(policy.DEFAULT_CONFIG), emitter=MockEmitter(),
            mode="live", clock=FakeClock(),
        )
        k.set_page("launch_qq_panel", True)
        # Wrong vks (Ctrl+V) on the panel target.
        d1 = k.issue(self._panel_hotkey(vks=(0x11, 0x56)))
        self.assertFalse(d1.allowed)
        # Wrong target id with the panel vks.
        d2 = k.issue(self._panel_hotkey(target="other_hotkey"))
        self.assertFalse(d2.allowed)
        self.assertEqual(k.emitter.calls, [])

    def test_hotkey_rejected_after_halt(self):
        k = PolicyKernel(
            config=dict(policy.DEFAULT_CONFIG), emitter=MockEmitter(),
            mode="live", clock=FakeClock(),
        )
        k.set_page("launch_qq_panel", True)
        k.set_balances({"yuanbao": 100})
        k.set_balances({"yuanbao": 99})
        self.assertTrue(k.halted)
        dec = k.issue(self._panel_hotkey())
        self.assertFalse(dec.allowed)
        self.assertEqual(k.emitter.calls, [])


# ---------------------------------------------------------------------------
# Session-scoped process termination filtering
# ---------------------------------------------------------------------------
class TestTerminateSessionProcesses(unittest.TestCase):
    def setUp(self):
        self._orig_enum = win32io.enum_session_processes
        self._orig_sid = win32io.pid_session_id
        self._orig_open = win32io.kernel32.OpenProcess
        self._orig_term = win32io.kernel32.TerminateProcess
        self.opened = []
        self.terminated = []

    def tearDown(self):
        win32io.enum_session_processes = self._orig_enum
        win32io.pid_session_id = self._orig_sid
        win32io.kernel32.OpenProcess = self._orig_open
        win32io.kernel32.TerminateProcess = self._orig_term

    def _patch(self):
        procs = [
            ProcInfo(pid=100, ppid=1, session_id=5, name="QQ.exe"),
            ProcInfo(pid=200, ppid=1, session_id=8, name="QQ.exe"),
            ProcInfo(pid=300, ppid=1, session_id=5, name="QQ.exe"),
        ]
        sid_map = {100: 5, 200: 8, 300: 5}
        win32io.enum_session_processes = lambda session_id=None, name_filter=None: procs
        win32io.pid_session_id = lambda pid: sid_map.get(pid, -1)

        def fake_open(access, inherit, pid):
            self.opened.append(pid)
            return 1
        def fake_term(handle, code):
            self.terminated.append(handle)
            return True
        win32io.kernel32.OpenProcess = fake_open
        win32io.kernel32.TerminateProcess = fake_term

    def test_console_session_refused(self):
        self._patch()
        res = win32io.terminate_session_processes(
            names=("QQ.exe",), session_id=5, dry_run=False,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "refuse_console_session_termination")
        self.assertEqual(self.opened, [])
        self.assertEqual(self.terminated, [])

    def test_only_target_session_pids_touched(self):
        self._patch()
        res = win32io.terminate_session_processes(
            names=("QQ.exe",), session_id=8, dry_run=False,
        )
        self.assertEqual(res["planned_pids"], [200])
        self.assertEqual(self.opened, [200])
        self.assertEqual(res["terminated_pids"], [200])
        self.assertNotIn(100, self.opened)
        self.assertNotIn(300, self.opened)

    def test_dry_run_terminates_nothing(self):
        self._patch()
        res = win32io.terminate_session_processes(
            names=("QQ.exe",), session_id=8, dry_run=True,
        )
        self.assertEqual(res["planned_pids"], [200])
        self.assertEqual(self.terminated, [])


# ---------------------------------------------------------------------------
# Metrics writer
# ---------------------------------------------------------------------------
def _all_test_ids() -> set:
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    ids = set()

    def walk(s):
        for item in s:
            if isinstance(item, unittest.TestSuite):
                walk(item)
            else:
                ids.add(str(item))
    walk(suite)
    return ids


def write_metrics(result: unittest.TestResult):
    artifacts_dir = r"D:\sanguo_daemon\tests\artifacts"
    os.makedirs(artifacts_dir, exist_ok=True)
    path = os.path.join(artifacts_dir, "policy_unit_metrics.json")

    failed = {str(t) for t, _ in result.failures}
    errored = {str(t) for t, _ in result.errors}
    total = result.testsRun
    passed = total - len(failed) - len(errored)

    cases = []
    for test in sorted(_all_test_ids()):
        if test in failed:
            cases.append({"case": test, "status": "failed"})
        elif test in errored:
            cases.append({"case": test, "status": "error"})
        else:
            cases.append({"case": test, "status": "passed"})

    metrics = {
        "total_tests": total,
        "passed": passed,
        "failed": len(failed) + len(errored),
        "cases": cases,
    }
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
    return metrics


def main():
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    metrics = write_metrics(result)
    print(json.dumps({k: metrics[k] for k in ("total_tests", "passed", "failed")},
                     ensure_ascii=False))
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
