# -*- coding: utf-8 -*-
r"""Mocked end-to-end bootstrap test for main.py (--mode shadow and --mode live).

Patches Win32IO, Launcher and VisionEngine on their source modules with strict
mock implementations; runs the REAL main.main(), REAL PolicyKernel and REAL
SanguoFlow. Zero OS input APIs, zero process spawning, zero window creation.
"""
import json
import os
import sys
import tempfile
import time
from unittest import mock

ROOT = r"D:\sanguo_daemon"
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)

import numpy as np
from src.win32io import Frame

YY, XX = np.mgrid[0:864, 0:450]
ARR = ((XX * 3 + YY * 5) % 170 + 50).astype(np.uint8)
IMG = np.stack([ARR, ARR[::-1].copy(), ARR], axis=2).copy()


class MockWin32:
    session_id = 8

    def __init__(self):
        self.raw_clicks = []
        self.raw_hotkeys = []
        self.wm_close = []
        self.term_calls = []
        self.seq = 0

    def ensure_live_input_allowed(self):
        return True

    def _raw_click_client(self, hwnd, x, y, double=False):
        self.raw_clicks.append((hwnd, round(float(x), 1), round(float(y), 1), double))

    def _raw_hotkey(self, vks):
        self.raw_hotkeys.append(tuple(vks))

    def capture(self, hwnd):
        self.seq += 1
        return Frame(hwnd=hwnd, bgr=IMG, captured_mono=time.monotonic(),
                     width=450, height=864, dpi=96, seq=self.seq)

    def external_idle_seconds(self):
        return 999.0

    def is_minimized(self, hwnd):
        return False

    def get_client_size(self, hwnd):
        return (450, 864)

    def get_window_dpi(self, hwnd):
        return 96

    def get_client_rect_screen(self, hwnd):
        return (738, 88, 1188, 952)

    def get_window_info(self, hwnd):
        return None  # game window already gone at shutdown

    def post_wm_close(self, hwnd):
        self.wm_close.append(hwnd)

    def terminate_session_processes(self, names=("QQ.exe",), session_id=None, dry_run=True):
        self.term_calls.append(dry_run)
        return {"ok": True, "dry_run": dry_run}

    def enum_session_windows(self, session_id=None, include_invisible=False):
        return []

    def enum_session_processes(self, session_id=None, name_filter=None):
        return []

    def close_all_gdi(self):
        pass


class StrictMockLauncher:
    last_init_args = None

    def __init__(self, win32, policy, vision=None, status_cb=None, **kwargs):
        # Must never receive an int session_id in status_cb!
        assert status_cb is None or callable(status_cb), (
            f"status_cb received non-callable: {type(status_cb)} value={status_cb!r}")
        StrictMockLauncher.last_init_args = (type(win32).__name__, status_cb)
        self.win32 = win32
        self.policy = policy
        self.vision = vision

    def launch(self):
        return {"ok": True, "hwnd": 777, "pid": 888, "client_size": (450, 864),
                "client_rect": (738, 88, 1188, 952), "yb_start": 5000, "game_center_hwnd": None}


class MockVisionEngine:
    def __init__(self, *a, **kw):
        pass

    def recognize(self, frame):
        return {
            "state": "lobby", "page_confirmed": True, "confidence": 0.95,
            "close_ad_ready": False, "close_ad_score": 0.1, "close_ad_xy": (0, 0),
            "popup": None, "yb": 5000, "yb_score": 0.95, "targets": [],
            "danger": False, "danger_kind": "", "blocked_rects_can": [],
            "labels": [], "reason": "",
        }

    def read_yuanbao(self, can):
        return 5000, 0.99


def run_mode(mode):
    import main as main_mod
    import src.win32io as wmod
    import src.launcher as lmod
    import src.vision as vmod

    with tempfile.TemporaryDirectory(prefix="sg_main_boot_") as td:
        status_p = os.path.join(td, "status.json")
        result_p = os.path.join(td, "result.json")
        ev_dir = os.path.join(td, "evidence")
        holders = []

        def make_w32():
            w = MockWin32()
            holders.append(w)
            return w

        with mock.patch.object(wmod, "Win32IO", side_effect=make_w32), \
             mock.patch.object(lmod, "Launcher", StrictMockLauncher), \
             mock.patch.object(vmod, "VisionEngine", MockVisionEngine):
            argv = ["--mode", mode, "--status-path", status_p,
                    "--result-path", result_p, "--evidence-dir", ev_dir,
                    "--max-runtime-s", "10", "--max-clicks", "5",
                    "--nodes", "daily_claim,yuanbao_tree"]
            rc = main_mod.main(argv)

        w = holders[0]
        res = json.load(open(result_p, encoding="utf-8")) if os.path.exists(result_p) else {}
        st = json.load(open(status_p, encoding="utf-8")) if os.path.exists(status_p) else {}
        hr = res.get("halt_reason")
        ok = (rc in (0, 3)) and res.get("start_yb") == 5000 and hr != "start_yb_unreadable" and \
            not str(hr).startswith("main_exception") and "daily_report" in res and \
            len(res.get("daily_report", [])) == 6 and isinstance(st.get("heartbeat_ts"), (int, float))
        # In shadow mode zero raw clicks may be called; in live mode raw_clicks only on mock win32
        if mode == "shadow" and w.raw_clicks:
            ok = False
        return {
            "mode": mode, "pass": bool(ok), "exit_code": rc,
            "result_start_yb": res.get("start_yb"), "halt_reason": hr,
            "clicks_reported": res.get("clicks"), "mock_raw_clicks": len(w.raw_clicks),
            "wm_close_calls": len(w.wm_close), "terminate_calls_dry_run": w.term_calls,
            "daily_report_lines": len(res.get("daily_report", [])),
            "status_fields_present": all(k in st for k in ("pid", "session_id", "mode", "state", "phase", "clicks", "yb_start", "yb_last", "ads_watched", "last_error", "heartbeat_ts")),
        }


if __name__ == "__main__":
    out = [run_mode("shadow"), run_mode("live")]
    summary = {"all_pass": all(r["pass"] for r in out), "results": out}
    with open(os.path.join(ROOT, "tests", "artifacts", "main_bootstrap_metrics.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    sys.exit(0 if summary["all_pass"] else 1)
