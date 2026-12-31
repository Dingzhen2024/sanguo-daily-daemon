# -*- coding: utf-8 -*-
"""Scratch: zoom specific canonical rects from selected frames for ROI/template verification."""
import os, sys, json, cv2, numpy as np
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, from_fullscreen, write_image

SRC = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
OUT = r"D:\sanguo_daemon\tests\artifacts\_explore"
os.makedirs(OUT, exist_ok=True)

# (file, rect(x,y,w,h) canonical, label, zoom)
PROBES = [
    ("d1222_62_drum10.png", (330, 560, 110, 140), "drum_hit", 3),
    ("e1221_drum1.png", (330, 560, 110, 140), "drum_hit", 3),
    ("d1222_60_drum1.png", (330, 560, 110, 140), "drum_hit", 3),
    ("d1220_lobby.png", (0, 0, 450, 110), "topbar", 2),
    ("d1220_lobby.png", (0, 760, 450, 104), "bottomnav", 2),
    ("d1222_39_freegift.png", (120, 60, 320, 260), "market_cards", 2),
    ("e1221_market1.png", (120, 60, 320, 260), "market_cards", 2),
    ("d1222_107_zhanling.png", (0, 100, 450, 500), "zhanling", 2),
    ("d1220_ad1_end.png", (0, 30, 160, 140), "close_ad", 3),
]

def main():
    canvas = None
    for fn, rect, label, zoom in PROBES:
        bgr = read_image(os.path.join(SRC, fn))
        if bgr is None:
            print("missing", fn); continue
        can = from_fullscreen(bgr)
        x, y, w, h = rect
        crop = can[y:y+h, x:x+w]
        z = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
        p = os.path.join(OUT, f"zoom_{label}_{fn}")
        write_image(p + ".png", z)
        print("saved", p + ".png", z.shape)

if __name__ == "__main__":
    main()
