# -*- coding: utf-8 -*-
"""Offline back-test of the live templates over the historical dataset.

For every live template, run NCC inside its ROI over a subsample of dataset
screenshots and report hit counts + top scorers, so thresholds can be judged
before any real click happens.

Usage: python eval_live_templates.py [stride=2] [max_files=0]
"""
import json
import os
import sys
import time

import cv2
import numpy as np

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)
from src.vision import find_game_client, to_canonical, read_image  # noqa: E402

TDIR = os.path.join(SYS, "templates")
OUT = os.path.join(SYS, "tmp", "eval_live_templates.json")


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
    stride = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    max_files = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    with open(os.path.join(TDIR, "manifest.json"), "r", encoding="utf-8") as f:
        raw = json.load(f)
    man = raw.get("templates", raw)
    names = [n for n, e in man.items() if str(e.get("file", "")).startswith("live/")]
    tmpl = {}
    for n in names:
        e = man[n]
        g = cv2.cvtColor(read_image(os.path.join(TDIR, e["file"])), cv2.COLOR_BGR2GRAY)
        tmpl[n] = (g, e.get("roi_can"))
    files = sorted(f for f in os.listdir(DS) if f.lower().endswith(".png"))
    files = files[::stride]
    if max_files:
        files = files[:max_files]
    res = {n: [] for n in names}
    t0 = time.time()
    for i, fn in enumerate(files):
        can = canonical_of(os.path.join(DS, fn))
        if can is None or can.size == 0:
            continue
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        if float(gray.std()) < 3.0:
            continue
        for n in names:
            t, roi = tmpl[n]
            th, tw = t.shape[:2]
            if roi:
                x, y, w, h = roi
                sub = gray[y:y + h, x:x + w]
            else:
                sub = gray
            if sub.shape[0] < th or sub.shape[1] < tw:
                continue
            r = cv2.matchTemplate(sub, t, cv2.TM_CCOEFF_NORMED)
            mx = float(r.max())
            res[n].append((mx, fn))
        if (i + 1) % 50 == 0:
            print(f"  scanned {i+1}/{len(files)} in {time.time()-t0:.1f}s", flush=True)
    summary = {}
    for n in names:
        arr = sorted(res[n], reverse=True)
        thresh = float(man[n].get("thresh", 0.7))
        hits = [a for a in arr if a[0] >= thresh]
        scores = np.array([a[0] for a in arr], dtype=np.float32) if arr else np.zeros(1)
        summary[n] = {
            "thresh": thresh,
            "n": len(arr),
            "hits": len(hits),
            "p50": round(float(np.percentile(scores, 50)), 4),
            "p95": round(float(np.percentile(scores, 95)), 4),
            "top": [(round(a[0], 4), a[1]) for a in arr[:8]],
        }
        print(f"{n:20s} th={thresh:.2f} hits={len(hits):4d}/{len(arr)} p50={summary[n]['p50']:.3f} "
              f"p95={summary[n]['p95']:.3f} top={summary[n]['top'][:3]}", flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print("saved", OUT)


if __name__ == "__main__":
    main()