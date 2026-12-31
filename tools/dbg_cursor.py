# -*- coding: utf-8 -*-
"""Debug: replicate _raw_click_client cursor path for a client-norm target."""
import ctypes
import sys
import time

sys.path.insert(0, r"D:\sanguo_daemon")
from src.win32io import Win32IO, user32, POINT  # noqa: E402


def main():
    hwnd = int(sys.argv[1])
    nx = float(sys.argv[2]); ny = float(sys.argv[3])
    do_fg = "--fg" in sys.argv
    io = Win32IO()
    if do_fg:
        print("set_foreground ->", io.set_foreground(hwnd))
        time.sleep(0.3)
    l, t, r, b = io.get_client_rect_screen(hwnd)
    cw, ch = io.get_client_size(hwnd)
    sx = int(round(l + nx / 1000.0 * cw)); sy = int(round(t + ny / 1000.0 * ch))
    print("rect", l, t, r, b, "client", cw, ch, "target", sx, sy)
    pt = POINT(); user32.GetCursorPos(ctypes.byref(pt)); print("cursor before", pt.x, pt.y)
    print("SetCursorPos ->", user32.SetCursorPos(sx, sy))
    time.sleep(0.005)
    pt2 = POINT(); user32.GetCursorPos(ctypes.byref(pt2)); print("after 5ms", pt2.x, pt2.y)
    time.sleep(0.05)
    pt3 = POINT(); user32.GetCursorPos(ctypes.byref(pt3)); print("after 55ms", pt3.x, pt3.y)


if __name__ == "__main__":
    main()