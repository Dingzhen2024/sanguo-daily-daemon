# -*- coding: utf-8 -*-
"""Resize an image (or dataset file) to a max side for quick viewing.

Usage: python view_small.py <src path or dataset basename> <out.png> [max_side=760]
"""
import os
import sys

sys.path.insert(0, r"D:\sanguo_daemon")
import cv2  # noqa: E402
import numpy as np  # noqa: E402

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"


def main():
    src = sys.argv[1]
    out = sys.argv[2]
    max_side = int(sys.argv[3]) if len(sys.argv) > 3 else 760
    p = src if os.path.exists(src) else os.path.join(DS, src)
    im = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
    h, w = im.shape[:2]
    s = min(1.0, float(max_side) / max(h, w))
    if s < 1.0:
        im = cv2.resize(im, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    cv2.imencode(".png", im)[1].tofile(out)
    print("src", w, h, "->", im.shape[1], im.shape[0], out)


if __name__ == "__main__":
    main()