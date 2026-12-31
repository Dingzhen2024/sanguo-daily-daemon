# -*- coding: utf-8 -*-
"""Make a sheet of arbitrary template images for visual inspection."""
import os
import sys

import cv2
import numpy as np

out = sys.argv[1]
files = sys.argv[2:]
items = []
for f in files:
    im = cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)
    if im is None:
        continue
    h, w = im.shape[:2]
    scale = max(1, int(round(200.0 / max(1, h))))  # scale up for small templates
    big = cv2.resize(im, (w * scale, h * scale), interpolation=cv2.INTER_NEAREST)
    canvas = np.zeros((big.shape[0] + 20, max(big.shape[1], 180), 3), np.uint8)
    canvas[:] = 30
    canvas[:big.shape[0], :big.shape[1]] = big
    cv2.putText(canvas, os.path.basename(f)[:28], (2, canvas.shape[0] - 5),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1, cv2.LINE_AA)
    items.append(canvas)
cols = 4
cw = max(i.shape[1] for i in items)
ch = max(i.shape[0] for i in items)
rows = (len(items) + cols - 1) // cols
sheet = np.zeros((rows * ch, cols * cw, 3), np.uint8)
sheet[:] = 15
for i, c in enumerate(items):
    r, cc = divmod(i, cols)
    sheet[r * ch:r * ch + c.shape[0], cc * cw:cc * cw + c.shape[1]] = c
cv2.imencode(".png", sheet)[1].tofile(out)
print("ok", out, sheet.shape[:2])