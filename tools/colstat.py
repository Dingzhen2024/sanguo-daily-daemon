# -*- coding: utf-8 -*-
import sys
import cv2
import numpy as np
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image

t = read_image(r"D:\sanguo_daemon\templates\live\daily_claim_btn.png")
print("tmpl shape", t.shape, "mean BGR", t.reshape(-1, 3).mean(axis=0).round(1))
g = read_image(r"D:\sanguo_daemon\tmp\game_daily_now.png")
g = cv2.resize(g, (450, 864), interpolation=cv2.INTER_AREA)
# 前往 button center approx: crop from z_qianwang: canonical x 280+ (150..410)/3 => 330..416, y 560+(110..225)/3 => 596..635
for name, (x0, y0, x1, y1) in {
    "qianwang": (332, 600, 398, 632),
    "goldtmpl_region_on_page": (330, 610, 400, 645),
}.items():
    p = g[y0:y1, x0:x1]
    print(name, p.shape, "mean BGR", p.reshape(-1, 3).mean(axis=0).round(1))
# where the template image sits on daily page: check template color stats in B,G,R channels
print("tmpl R-B:", float(t[:, :, 2].mean() - t[:, :, 0].mean()))