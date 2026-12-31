# -*- coding: utf-8 -*-
"""Quick probe: score one or more manifest templates against some dataset files.

Usage: python probe_tmpl.py <tmpl>[,<tmpl>...] <file1> [file2 ...] [--roi x,y,w,h]
Prints per-file best score + canonical location for each template.
"""
import json
import os
import sys

import cv2
import numpy as np

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)
from src.vision import find_game_client, to_canonical, read_image  # noqa: E402

TDIR = os.path.join(SYS, "templates")


def canonical_of(path):
    bgr = read_image(path)
    h, w = bgr.shape[:2]
    if w >= 1500:
        rect, _ = find_game_client(bgr)
        if rect is not None:
            x0, y0, x1, y1 = rect
            bgr = bgr[y0:y1, x0:x1]
    return to_canonical(bgr)


def main():
    args = sys.argv[1:]
    roi_override = None
    if "--roi" in args:
        i = args.index("--roi")
        roi_override = [int(v) for v in args[i + 1].split(",")]
        del args[i:i + 2]
    names = args[0].split(",")
    files = args[1:]
    with open(os.path.join(TDIR, "manifest.json"), "r", encoding="utf-8") as f:
        raw = json.load(f)
    man = raw.get("templates", raw)
    tmpls = {}
    for n in names:
        e = man[n]
        g = cv2.cvtColor(read_image(os.path.join(TDIR, e["file"])), cv2.COLOR_BGR2GRAY)
        tmpls[n] = (g, roi_override or e.get("roi_can"))
    for fn in files:
        gray = cv2.cvtColor(canonical_of(os.path.join(DS, fn)), cv2.COLOR_BGR2GRAY)
        outs = []
        for n in names:
            t, roi = tmpls[n]
            if roi:
                x, y, w, h = roi
                sub = gray[y:y + h, x:x + w]
                ox, oy = x, y
            else:
                sub = gray
                ox, oy = 0, 0
            r = cv2.matchTemplate(sub, t, cv2.TM_CCOEFF_NORMED)
            _, mx, _, ml = cv2.minMaxLoc(r)
            cx = ox + ml[0] + t.shape[1] / 2.0
            cy = oy + ml[1] + t.shape[0] / 2.0
            outs.append(f"{n}={mx:.3f}@({cx:.0f},{cy:.0f})")
        print(f"{fn:28s} " + "  ".join(outs))


if __name__ == "__main__":
    main()