# -*- coding: utf-8 -*-
"""Cross-check ad_badge / ad_countdown / reward_title over the full dataset.

Usage: python check_ad_logic.py [stride=1]
"""
import json
import os
import sys

import cv2

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)
from src.vision import find_game_client, to_canonical, read_image  # noqa: E402

TDIR = os.path.join(SYS, "templates")
NAMES = ("ad_badge", "ad_countdown", "reward_title")


def canonical_of(path):
    bgr = read_image(path)
    if bgr is None:
        return None
    h, w = bgr.shape[:2]
    if w >= 1500:
        rect, _ = find_game_client(bgr)
        if rect is not None:
            x0, y0, x1, y1 = rect
            if y1 - y0 > 300 and x1 - x0 > 200:
                bgr = bgr[y0:y1, x0:x1]
    return to_canonical(bgr)


def main():
    stride = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    with open(os.path.join(TDIR, "manifest.json"), "r", encoding="utf-8") as f:
        raw = json.load(f)
    man = raw.get("templates", raw)
    tm = {}
    for n in NAMES:
        e = man[n]
        g = cv2.cvtColor(read_image(os.path.join(TDIR, e["file"])), cv2.COLOR_BGR2GRAY)
        tm[n] = (g, e.get("roi_can"), float(e["thresh"]))
    files = sorted(f for f in os.listdir(DS) if f.lower().endswith(".png"))[::stride]
    rows = []
    for fn in files:
        can = canonical_of(os.path.join(DS, fn))
        if can is None or can.size == 0:
            continue
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        if float(gray.std()) < 3.0:
            continue
        sc = {}
        for n in NAMES:
            t, roi, thr = tm[n]
            if roi:
                x, y, w, h = roi
                sub = gray[y:y + h, x:x + w]
            else:
                sub = gray
            if sub.shape[0] < t.shape[0] or sub.shape[1] < t.shape[1]:
                sc[n] = 0.0
                continue
            sc[n] = float(cv2.matchTemplate(sub, t, cv2.TM_CCOEFF_NORMED).max())
        rows.append((fn, sc))
    with open(os.path.join(SYS, "tmp", "ad_logic_scan.json"), "w", encoding="utf-8") as f:
        json.dump([(fn, {k: round(v, 4) for k, v in sc.items()}) for fn, sc in rows], f, indent=0)
    b = lambda sc: sc["ad_badge"] >= tm["ad_badge"][2]
    c = lambda sc: sc["ad_countdown"] >= tm["ad_countdown"][2]
    r = lambda sc: sc["reward_title"] >= tm["reward_title"][2]
    cats = {"badge+count": [], "badge_only": [], "count_only": [], "reward": []}
    for fn, sc in rows:
        if b(sc) and c(sc):
            cats["badge+count"].append(fn)
        elif b(sc) and not c(sc):
            cats["badge_only"].append((fn, sc["ad_badge"], sc["ad_countdown"]))
        elif c(sc) and not b(sc):
            cats["count_only"].append((fn, sc["ad_badge"], sc["ad_countdown"]))
        if r(sc):
            cats["reward"].append((fn, sc["reward_title"]))
    print("total scanned:", len(rows))
    print("badge+count (playing):", len(cats["badge+count"]))
    print("badge ONLY (ready candidates):", len(cats["badge_only"]))
    for x in cats["badge_only"]:
        print("   READY?", x)
    print("count ONLY (anomaly):", len(cats["count_only"]))
    for x in cats["count_only"]:
        print("   ", x)
    print("reward_title hits:", len(cats["reward"]))
    for x in cats["reward"]:
        print("   REWARD", x)


if __name__ == "__main__":
    main()