# -*- coding: utf-8 -*-
"""Send WM_CLOSE to given hwnds (window management, not a click).

usage: close_windows.py <hwnd> [<hwnd> ...]
"""
import ctypes
import sys
import time

user32 = ctypes.windll.user32
WM_CLOSE = 0x0010


def alive(h):
    return bool(user32.IsWindow(h))


def main():
    hs = [int(x) for x in sys.argv[1:]]
    for h in hs:
        if alive(h):
            ok = user32.PostMessageW(h, WM_CLOSE, 0, 0)
            print(f"WM_CLOSE -> {h} posted={bool(ok)}")
        else:
            print(f"{h} not a window")
    for _ in range(20):
        time.sleep(0.5)
        left = [h for h in hs if alive(h)]
        if not left:
            break
    print("still alive:", [h for h in hs if alive(h)])


if __name__ == "__main__":
    main()