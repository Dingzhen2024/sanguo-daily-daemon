# -*- coding: utf-8 -*-
"""从录制帧裁出战利品/手牌数数字模板（队友手牌数 0-5）。"""
import sys, os
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, write_image, to_canonical
rec = r"D:\sanguo_daemon\tests\recordings\play_0101_171316_演武"
out = r"D:\sanguo_daemon\templates\arena\digits"
os.makedirs(out, exist_ok=True)
src = {"0": "f00063", "1": "f00035", "2": "f00091", "3": "f00056", "4": "f00024", "5": "f00149"}
for digit, key in src.items():
    fn = [f for f in os.listdir(rec) if f.startswith(key + "_")][0]
    can = to_canonical(read_image(os.path.join(rec, fn)))
    crop = can[491:511, 16:36]
    write_image(os.path.join(out, f"digit_{digit}.png"), crop)
    print("saved", digit, key)
