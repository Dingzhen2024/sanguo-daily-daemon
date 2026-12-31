# -*- coding: utf-8 -*-
"""Offline logic check of LiveEngine page decisions / chosen actions on dataset screenshots."""
import json
import os
import sys

SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)
import cv2  # noqa: E402

from src.vision import VisionEngine, to_canonical, read_image, find_game_client  # noqa: E402
from src.live_engine import LiveEngine, ALL_STAGES  # noqa: E402

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"


def canonical_of(path):
    bgr = read_image(path)
    h, w = bgr.shape[:2]
    if w >= 1500:
        rect, _ = find_game_client(bgr)
        if rect is not None:
            x0, y0, x1, y1 = rect
            bgr = bgr[y0:y1, x0:x1]
    return to_canonical(bgr)


class _Obs:
    pass


def main():
    files = sys.argv[1:]
    vision = VisionEngine()
    cfg = json.load(open(os.path.join(SYS, "config.json"), encoding="utf-8"))
    eng = LiveEngine(config=cfg, win32=None, policy=None, vision=vision, hwnd=0, pid=0,
                     evidence_dir=os.path.join(SYS, "tmp", "ev_dummy"),
                     status_path=os.path.join(SYS, "tmp", "st.json"),
                     result_path=os.path.join(SYS, "tmp", "res.json"))
    for fn in files:
        can = canonical_of(os.path.join(DS, fn))
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        # emulate VisionEngine.recognize pieces needed by decide_page
        obs = vision.recognize_canonical(can)
        hits = eng.scan(gray)
        page = eng.decide_page(obs, hits)
        act = eng.choose_action(page, hits, obs)
        if isinstance(act, dict):
            act_s = (f"target={act.get('target_id')} @({act.get('cx', 0):.0f},{act.get('cy', 0):.0f}) "
                     f"tmpl={act.get('tmpl')} wait={act.get('wait')} fail={act.get('fail')}")
        else:
            act_s = str(act)
        print(f"{fn:26s} yb={obs.yb} popup={bool(obs.popup)} close_ad={obs.close_ad_ready} "
              f"page={page:22s} hits={sorted(hits.keys())}")
        print(f"      -> {act_s}")


if __name__ == "__main__":
    main()