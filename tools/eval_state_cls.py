# -*- coding: utf-8 -*-
"""Evaluate state prototype classifier on labeled historical screenshots (sample)."""
import csv
import os
import sys
from collections import defaultdict

import cv2
import numpy as np

sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import VisionEngine, find_game_client, to_canonical, read_image  # noqa: E402

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
LABELS = r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat\技术路径验证_20261227\04_vision_state_machine\data\labels.csv"
PER = int(sys.argv[1]) if len(sys.argv) > 1 else 12

ve = VisionEngine()
rows = list(csv.DictReader(open(LABELS, encoding="utf-8-sig")))
by = defaultdict(list)
for r in rows:
    by[r["label"]].append(r["file"])

conf = defaultdict(lambda: defaultdict(int))
tot = 0
ok = 0
for lab, files in sorted(by.items()):
    if lab == "unknown":
        continue
    for f in files[:PER]:
        p = os.path.join(DS, f)
        bgr = read_image(p)
        if bgr is None:
            continue
        h, w = bgr.shape[:2]
        if w >= 1500:
            rect, _ = find_game_client(bgr)
            if rect is not None:
                x0, y0, x1, y1 = rect
                bgr = bgr[y0:y1, x0:x1]
        can = to_canonical(bgr)
        st, cf = ve._classify_state(can)
        conf[lab][st] += 1
        tot += 1
        if st == lab:
            ok += 1
print("total", tot, "correct", ok, "acc", round(ok / max(1, tot), 3))
for lab in sorted(conf):
    parts = ", ".join("%s:%d" % (k, v) for k, v in sorted(conf[lab].items(), key=lambda kv: -kv[1])[:4])
    print("%-14s -> %s" % (lab, parts))