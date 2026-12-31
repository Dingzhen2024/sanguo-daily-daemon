# -*- coding: utf-8 -*-
"""Render a canonical (450x864) view of a dataset screenshot with a labelled 50px grid.

Usage: python grid_view.py <out.png> <src_basename> [x0 y0 x1 y1]
Optional crop rectangle in canonical coordinates, drawn at 3x zoom.
"""
import os
import sys

import cv2
import numpy as np

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import find_game_client, to_canonical, read_image  # noqa: E402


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
    out = sys.argv[1]
    src = os.path.join(DS, sys.argv[2])
    can = canonical_of(src)
    x0, y0, x1, y1 = 0, 0, 450, 864
    zoom = 2
    if len(sys.argv) >= 7:
        x0, y0, x1, y1 = [int(v) for v in sys.argv[3:7]]
        zoom = 3
    crop = can[y0:y1, x0:x1]
    big = cv2.resize(crop, (crop.shape[1] * zoom, crop.shape[0] * zoom),
                     interpolation=cv2.INTER_CUBIC)
    # grid every 50 canonical px (global canonical coords)
    for gx in range(0, 451, 25):
        if gx < x0 or gx > x1:
            continue
        px = (gx - x0) * zoom
        major = (gx % 50 == 0)
        cv2.line(big, (px, 0), (px, big.shape[0]), (0, 255, 255) if major else (120, 120, 0),
                 1 if not major else 1, cv2.LINE_AA)
        if major:
            cv2.putText(big, str(gx), (px + 2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42,
                        (0, 255, 255), 1, cv2.LINE_AA)
    for gy in range(0, 865, 25):
        if gy < y0 or gy > y1:
            continue
        py = (gy - y0) * zoom
        major = (gy % 50 == 0)
        cv2.line(big, (0, py), (big.shape[1], py), (0, 255, 255) if major else (120, 120, 0),
                 1, cv2.LINE_AA)
        if major:
            cv2.putText(big, str(gy), (2, py + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.42,
                        (0, 255, 255), 1, cv2.LINE_AA)
    cv2.imencode(".png", big)[1].tofile(out)
    print("ok", out, big.shape[:2])


if __name__ == "__main__":
    main()