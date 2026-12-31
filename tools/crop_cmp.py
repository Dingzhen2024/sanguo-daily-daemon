# -*- coding: utf-8 -*-
"""Compare the same canonical crop region across several dataset files.

Usage: python crop_cmp.py <out.png> <x,y,w,h> <scale> <file1> [file2 ...]
"""
import os
import sys

import cv2
import numpy as np

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)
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
    x, y, w, h = [int(v) for v in sys.argv[2].split(",")]
    scale = int(sys.argv[3])
    files = sys.argv[4:]
    cells = []
    for fn in files:
        can = canonical_of(os.path.join(DS, fn))
        crop = can[y:y + h, x:x + w]
        big = cv2.resize(crop, (w * scale, h * scale), interpolation=cv2.INTER_NEAREST)
        pad = np.zeros((big.shape[0] + 22, big.shape[1] + 6, 3), np.uint8)
        pad[:] = 25
        pad[:big.shape[0], :big.shape[1]] = big
        cv2.putText(pad, fn[:30], (2, pad.shape[0] - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                    (255, 255, 255), 1, cv2.LINE_AA)
        cells.append(pad)
    cols = 2 if len(cells) > 1 else 1
    rows = (len(cells) + cols - 1) // cols
    ch = max(c.shape[0] for c in cells)
    cw = max(c.shape[1] for c in cells)
    sheet = np.zeros((rows * ch, cols * cw, 3), np.uint8)
    sheet[:] = 10
    for i, c in enumerate(cells):
        r, cc = divmod(i, cols)
        sheet[r * ch:r * ch + c.shape[0], cc * cw:cc * cw + c.shape[1]] = c
    cv2.imencode(".png", sheet)[1].tofile(out)
    print("ok", out, sheet.shape[:2])


if __name__ == "__main__":
    main()