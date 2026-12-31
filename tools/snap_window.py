# -*- coding: utf-8 -*-
"""Snapshot a session window to PNG for inspection.

Usage: python snap_window.py <out.png> [title_substr] [hwnd]
"""
import sys

sys.path.insert(0, r"D:\sanguo_daemon")
import cv2  # noqa: E402

from src.win32io import Win32IO  # noqa: E402


def main():
    out = sys.argv[1]
    sub = sys.argv[2] if len(sys.argv) > 2 else "QQ"
    hwnd = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    w = Win32IO()
    if not hwnd:
        for wi in w.enum_session_windows(session_id=w.session_id):
            if wi.visible and sub in (wi.title or ""):
                print("cand", wi.hwnd, wi.cls, repr(wi.title), wi.client_size)
                hwnd = wi.hwnd
                break
    if not hwnd:
        print("no window")
        return
    fr = w.capture(hwnd)
    print("captured", fr.width, fr.height, "src", fr.source)
    cv2.imencode(".png", fr.bgr)[1].tofile(out)
    print("saved", out)


if __name__ == "__main__":
    main()