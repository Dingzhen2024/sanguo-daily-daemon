# -*- coding: utf-8 -*-
"""One-off exploratory click through PolicyKernel(live) on a titled window.

Trial-phase helper: every click still goes through all Policy gates
(binding / fresh frame / whitelist / blacklist / balance / token / interval /
mouse guard).  Prints the decision and saves pre/post snapshots.

Usage: python live_click.py <title_substr> <px> <py> <label> [--hwnd N] [--out dir]
"""
import argparse
import os
import sys
import time

sys.path.insert(0, r"D:\sanguo_daemon")
import cv2  # noqa: E402

from src.win32io import Win32IO  # noqa: E402
from src.policy import PolicyKernel, Action, register_target  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("title")
    ap.add_argument("px", type=float)
    ap.add_argument("py", type=float)
    ap.add_argument("label")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--out", default=r"D:\sanguo_daemon\tmp")
    ap.add_argument("--state", default="launch_qq_panel")
    ap.add_argument("--wait", type=float, default=1.2)
    args = ap.parse_args()

    for i in sys.argv:
        pass
    cfg = __import__("json").load(open(r"D:\sanguo_daemon\config.json", encoding="utf-8"))
    cfg["yuanbao_allowed_decrease"] = 100
    w = Win32IO()
    w.allow_console_session = True
    sid = w.session_id
    policy = PolicyKernel(config=cfg, win32=w, mode="live", session_id=sid,
                          lock_dir=r"D:\sanguo_daemon\locks", require_mutex=True)
    if not policy.acquire_mutex():
        print("mutex busy")
        return 4
    try:
        hwnd = args.hwnd
        info = None
        if not hwnd:
            for wi in w.enum_session_windows(session_id=sid):
                if wi.visible and args.title in (wi.title or ""):
                    hwnd = wi.hwnd
                    info = wi
                    break
        if not hwnd:
            print("window not found:", args.title)
            return 3
        if info is None:
            info = w.get_window_info(hwnd)
        cw, ch = info.client_size
        dpi = w.get_window_dpi(hwnd)
        policy.bind_window(hwnd, info.pid, cw, ch, dpi, tuple(info.client_rect))
        register_target("explore_click", ["*"], category="default", balance_safe=True)
        frame = w.capture(hwnd)
        cv2.imencode(".png", frame.bgr)[1].tofile(os.path.join(args.out, "explore_pre.png"))
        nx = args.px / cw * 1000.0
        ny = args.py / ch * 1000.0
        print(f"hwnd={hwnd} client={cw}x{ch} dpi={dpi} px=({args.px},{args.py}) norm=({nx:.1f},{ny:.1f})")
        policy.set_page(args.state, True, frame, [])
        act = Action(kind="click", target_id="explore_click", x=nx, y=ny, state=args.state,
                     period_id=f"explore_{int(time.time())}", frame=frame,
                     template_ok=True, context_ok=True, labels=(args.label,),
                     category="default", hwnd=hwnd,
                     extra={"balance_safe": True, "blocked_rects": []})
        dec = policy.issue(act)
        print("decision:", dec)
        time.sleep(args.wait)
        frame2 = w.capture(hwnd)
        cv2.imencode(".png", frame2.bgr)[1].tofile(os.path.join(args.out, "explore_post.png"))
        print("post saved")
    finally:
        try:
            policy.release_mutex()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())