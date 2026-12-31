# -*- coding: utf-8 -*-
"""Build a labelled contact sheet from historical screenshots.

Usage: python contact_sheet.py <out.png> <cols> <cell_w> <pattern1> [pattern2 ...]
Patterns are matched against file basenames with fnmatch. Images are converted to
client-only canonical (450x864) when they look like fullscreen captures, then
resized to cell_w.
"""
import fnmatch
import os
import sys

import cv2
import numpy as np

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import find_game_client, to_canonical, read_image  # noqa: E402


def to_cell(path, cell_w):
    bgr = read_image(path)
    if bgr is None:
        return None, "read_fail"
    h, w = bgr.shape[:2]
    if w >= 1500:  # fullscreen capture -> locate game client area
        rect, how = find_game_client(bgr)
        if rect is not None:
            x0, y0, x1, y1 = rect
            bgr = bgr[y0:y1, x0:x1]
    can = to_canonical(bgr)
    ch = int(round(can.shape[0] * cell_w / can.shape[1]))
    return cv2.resize(can, (cell_w, ch), interpolation=cv2.INTER_AREA), "ok"


def main():
    out = sys.argv[1]
    cols = int(sys.argv[2])
    cell_w = int(sys.argv[3])
    pats = sys.argv[4:]
    files = sorted(f for f in os.listdir(DS) if f.lower().endswith(".png"))
    sel = []
    for f in files:
        if any(fnmatch.fnmatch(f.lower(), p.lower()) for p in pats):
            sel.append(f)
    cells = []
    for f in sel:
        img, how = to_cell(os.path.join(DS, f), cell_w)
        if img is None:
            continue
        h = img.shape[0]
        canvas = np.zeros((h + 22, cell_w, 3), np.uint8)
        canvas[:] = (40, 40, 40)
        canvas[:h] = img
        cv2.putText(canvas, f[:40], (2, h + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.42,
                    (255, 255, 255), 1, cv2.LINE_AA)
        cells.append(canvas)
    if not cells:
        print("no cells")
        return
    ch = max(c.shape[0] for c in cells)
    rows = (len(cells) + cols - 1) // cols
    sheet = np.zeros((rows * ch, cols * cell_w, 3), np.uint8)
    sheet[:] = (20, 20, 20)
    for i, c in enumerate(cells):
        r, cc = divmod(i, cols)
        sheet[r * ch:r * ch + c.shape[0], cc * cell_w:cc * cell_w + c.shape[1]] = c
    cv2.imencode(".png", sheet)[1].tofile(out)
    print("sheet:", out, "cells:", len(cells), "size:", sheet.shape[:2])


if __name__ == "__main__":
    main()