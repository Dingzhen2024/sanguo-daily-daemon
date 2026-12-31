# -*- coding: utf-8 -*-
"""Crop the 《三国杀》 row template from the QQGAME game-center snapshot.

Source: tmp/qqgame.png (client 1566x868).  Row 1 block: x 20..262, y 376..456.
Writes templates/launch_sanguo_row.png and prints self-match score.
"""
import os
import sys

sys.path.insert(0, r"D:\sanguo_daemon")
import cv2  # noqa: E402
import numpy as np  # noqa: E402

SRC = r"D:\sanguo_daemon\tmp\qqgame.png"
OUT = r"D:\sanguo_daemon\templates\launch_sanguo_row.png"
X0, Y0, W, H = 24, 376, 240, 80


def main():
    im = cv2.imdecode(np.fromfile(SRC, dtype=np.uint8), cv2.IMREAD_COLOR)
    h, w = im.shape[:2]
    print("src", w, h)
    crop = im[Y0:Y0 + H, X0:X0 + W]
    cv2.imencode(".png", crop)[1].tofile(OUT)
    res = cv2.matchTemplate(im, crop, cv2.TM_CCOEFF_NORMED)
    mn, mx, mnl, mxl = cv2.minMaxLoc(res)
    print("saved", OUT, crop.shape, "max", round(mx, 4), "at", mxl)


if __name__ == "__main__":
    main()