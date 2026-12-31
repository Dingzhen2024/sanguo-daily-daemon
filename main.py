# -*- coding: utf-8 -*-
"""Entry point for the sanguo-daemon.

Owns: main.py (FlowDaemon package). Per ARCH_SPEC.md §6 / §6B.

Runs under pythonw.exe (no console): sys.stdout / sys.stderr may be None, so all
logging goes to D:\\sanguo_daemon\\logs\\daemon_last.log; uncaught exceptions are
captured and written to result.json / the log instead of dying silently.
"""

import argparse
import ctypes
import json
import os
import sys
import traceback

# ---------------------------------------------------------------------------
# Early bootstrap: DPI awareness + console-less log streams.
# ---------------------------------------------------------------------------

LOG_PATH = r"D:\sanguo_daemon\logs\daemon_last.log"
try:
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
except Exception:
    pass


class _LogStream:
    """Minimal write-only stream appended to the daemon log file."""

    def __init__(self, path):
        self.path = path

    def write(self, s):
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(str(s))
        except Exception:
            pass

    def flush(self):
        pass

    def isatty(self):
        return False


def _bootstrap_streams():
    if sys.stdout is None:
        sys.stdout = _LogStream(LOG_PATH)
    if sys.stderr is None:
        sys.stderr = _LogStream(LOG_PATH)


_bootstrap_streams()


def _log_exc():
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n===== %s =====\n" % __import__("time").strftime("%Y-%m-%d %H:%M:%S"))
            f.write(traceback.format_exc())
    except Exception:
        pass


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


_DPI_OK = _set_dpi_awareness()


def _atomic_write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _write_failure_result(args, halt_reason, state="error"):
    try:
        os.makedirs(args.evidence_dir, exist_ok=True)
        result = {
            "success": False,
            "start_yb": None,
            "end_yb": None,
            "net_yb": None,
            "sources": {},
            "other_rewards": [],
            "skipped": [],
            "pending": [],
            "halt_reason": halt_reason,
            "evidence_files": [],
            "duration_s": 0.0,
            "clicks": 0,
            "ads_watched": 0,
        }
        _atomic_write_json(args.result_path, result)
        status = {
            "pid": os.getpid(),
            "session_id": None,
            "mode": args.mode,
            "state": state,
            "phase": halt_reason,
            "clicks": 0,
            "yb_start": None,
            "yb_last": None,
            "ads_watched": 0,
            "last_error": halt_reason,
            "heartbeat_ts": __import__("time").time(),
        }
        _atomic_write_json(args.status_path, status)
    except Exception:
        _log_exc()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["shadow", "live"], default="shadow")
    ap.add_argument("--status-path", default=r"D:\sanguo_daemon\status.json")
    ap.add_argument("--result-path", default=r"D:\sanguo_daemon\result.json")
    ap.add_argument("--evidence-dir", default=r"D:\sanguo_daemon\evidence")
    ap.add_argument("--config", default=None)
    ap.add_argument("--max-runtime-s", type=float, default=None,
                    help="Stop after this many seconds (soft cap).")
    ap.add_argument("--max-clicks", type=int, default=None,
                    help="Stop after this many issued actions (soft cap).")
    ap.add_argument("--nodes", default=None,
                    help="Comma-separated subset of node keys to run.")
    args = ap.parse_args(argv)
    node_filter = ([s.strip() for s in args.nodes.split(",") if s.strip()]
                   if args.nodes else None)

    exit_code = 3
    flow = None
    win32 = None
    policy = None

    try:
        from src.win32io import Win32IO
        from src.policy import PolicyKernel, load_default_config
        from src.vision import VisionEngine
        from src.launcher import Launcher
        from src.flow import SanguoFlow

        if args.config and os.path.exists(args.config):
            with open(args.config, "r", encoding="utf-8") as f:
                config = json.load(f)
        else:
            config = load_default_config()

        win32 = Win32IO()
        if args.mode == "live":
            # Hard refuse real input on the physical console session.
            win32.ensure_live_input_allowed()

        session_id = getattr(win32, "session_id", None)

        # 3-second read-only adapter self-check (guards against Mock drift at startup).
        win32_selfcheck = {"ok": False, "session_id": session_id, "checks": {}}
        try:
            win32_selfcheck["checks"]["session_id_matches"] = (
                win32.session_id == session_id and session_id is not None)
            for m in ("enum_session_windows", "enum_session_processes",
                      "terminate_session_processes", "spawn"):
                win32_selfcheck["checks"][f"callable_{m}"] = callable(getattr(win32, m, None))
            try:
                qp = win32.enum_session_processes(session_id=session_id, name_filter="QQ.exe")
                win32_selfcheck["qq_proc_count"] = len(qp)
                win32_selfcheck["checks"]["enum_processes_call_ok"] = True
            except Exception as e:
                win32_selfcheck["checks"]["enum_processes_call_ok"] = False
                win32_selfcheck["enum_processes_error"] = str(e)
            try:
                ws = win32.enum_session_windows(session_id=session_id)
                win32_selfcheck["window_count"] = len(ws)
                win32_selfcheck["checks"]["enum_windows_call_ok"] = True
            except Exception as e:
                win32_selfcheck["checks"]["enum_windows_call_ok"] = False
                win32_selfcheck["enum_windows_error"] = str(e)
            win32_selfcheck["ok"] = all(bool(v) for v in win32_selfcheck["checks"].values())
        except Exception as e:
            win32_selfcheck["error"] = str(e)
        win32.selfcheck_result = win32_selfcheck
        try:
            _atomic_write_json(args.status_path, {
                "pid": os.getpid(), "session_id": session_id, "mode": args.mode,
                "state": "selfcheck", "phase": "selfcheck", "clicks": 0,
                "yb_start": None, "yb_last": None, "ads_watched": 0,
                "last_error": None if win32_selfcheck["ok"] else "win32_selfcheck_failed",
                "heartbeat_ts": __import__("time").time(),
                "win32_selfcheck": win32_selfcheck,
            })
        except Exception:
            pass

        def _status_cb(phase=None, state=None):
            try:
                _atomic_write_json(args.status_path, {
                    "pid": os.getpid(),
                    "session_id": session_id,
                    "mode": args.mode,
                    "state": state or "launching",
                    "phase": phase,
                    "clicks": 0,
                    "yb_start": None,
                    "yb_last": None,
                    "ads_watched": 0,
                    "last_error": phase,
                    "heartbeat_ts": __import__("time").time(),
                })
            except Exception:
                _log_exc()

        lock_dir = r"D:\sanguo_daemon\locks"
        os.makedirs(lock_dir, exist_ok=True)

        policy = PolicyKernel(
            config=config, win32=win32, mode=args.mode,
            session_id=session_id, lock_dir=lock_dir, require_mutex=True)

        if hasattr(policy, "acquire_mutex"):
            if not policy.acquire_mutex():
                _write_failure_result(args, "another_instance_running", state="locked")
                return 4

        vision = VisionEngine()
        launcher = Launcher(win32, policy, vision, status_cb=_status_cb)
        flow = SanguoFlow(
            mode=args.mode, config=config, win32=win32, policy=policy,
            vision=vision, launcher=launcher,
            status_path=args.status_path, result_path=args.result_path,
            evidence_dir=args.evidence_dir, session_id=session_id,
            dependencies_injected=False,
            max_runtime_s=args.max_runtime_s, max_clicks=args.max_clicks,
            node_filter=node_filter)

        result = flow.run()
        hr = result.get("halt_reason")
        if hr == "need_user_qr":
            exit_code = 2
        elif result.get("success"):
            exit_code = 0
        else:
            exit_code = 3
    except Exception as e:
        _log_exc()
        status_code = getattr(e, "status_code", None)
        if status_code == "need_user_qr":
            _write_failure_result(args, "need_user_qr", state="need_user_qr")
            exit_code = 2
        else:
            _write_failure_result(
                args, "main_exception: %s: %s" % (type(e).__name__, e))
            exit_code = 3
    finally:
        try:
            if policy is not None and hasattr(policy, "release_mutex"):
                policy.release_mutex()
        except Exception:
            _log_exc()

    return exit_code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        _log_exc()
        sys.exit(3)
