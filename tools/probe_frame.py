# -*- coding: utf-8 -*-
"""Probe LiveEngine decisions on a saved frame (any size -> canonical 450x864).

usage: probe_frame.py <img.png> [more.png ...]
"""
import json
import os
import sys

SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)
import cv2  # noqa: E402

from src.vision import VisionEngine, to_canonical, read_image  # noqa: E402
from src.live_engine import LiveEngine  # noqa: E402


def canonical_of(path):
    bgr = read_image(path)
    h, w = bgr.shape[:2]
    if (w, h) != (450, 864):
        bgr = cv2.resize(bgr, (450, 864), interpolation=cv2.INTER_AREA)
    return bgr


def main():
    vision = VisionEngine()
    cfg = json.load(open(os.path.join(SYS, "config.json"), encoding="utf-8"))
    eng = LiveEngine(config=cfg, win32=None, policy=None, vision=vision, hwnd=0, pid=0,
                     evidence_dir=os.path.join(SYS, "tmp", "ev_dummy"),
                     status_path=os.path.join(SYS, "tmp", "st.json"),
                     result_path=os.path.join(SYS, "tmp", "res.json"))
    # full score table for every template regardless of threshold
    for path in sys.argv[1:]:
        can = canonical_of(path)
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        obs = vision.recognize_canonical(can)
        scores = []
        for n, t in eng.tmpl.items():
            e = eng.man[n]
            sc, loc = eng._match(gray, t, e.get("roi_can"))
            thr = float(e.get("thresh", 0.7))
            th, tw = t.shape[:2]
            scores.append((sc, thr, n, loc[0] + tw / 2.0, loc[1] + th / 2.0))
        scores.sort(reverse=True)
        hits = eng.scan(gray, can)
        page = eng.decide_page(obs, hits)
        act = eng.choose_action(page, hits, obs)
        print("=" * 70)
        print(os.path.basename(path), "yb=", getattr(obs, "yb", None),
              "popup=", getattr(obs, "popup", None), "close_ad_ready=", obs.close_ad_ready,
              "state=", getattr(obs, "state", None))
        print("HITS:", {k: (v["score"], round(v["cx"]), round(v["cy"])) for k, v in hits.items()})
        print("PAGE:", page)
        print("ACT :", act)
        print("TOP SCORES (score/thr/name/cx/cy):")
        for sc, thr, n, cx, cy in scores[:22]:
            mark = "HIT " if sc >= thr else "    "
            print(f"  {mark}{sc:.3f} / {thr:.2f}  {n:24s} @({cx:.0f},{cy:.0f})")


if __name__ == "__main__":
    main()