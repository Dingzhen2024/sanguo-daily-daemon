# -*- coding: utf-8 -*-
"""Scratch exploration: build canonical montages grouped by filename keyword for visual inspection.
Only reads the history screenshot library; writes contact sheets under tests/artifacts/_explore/.
"""
import os, sys, csv, json, cv2, numpy as np

sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import (read_image, to_canonical, from_fullscreen)  # noqa

SRC = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
OUT = r"D:\sanguo_daemon\tests\artifacts\_explore"
os.makedirs(OUT, exist_ok=True)

GROUPS = {
    "lobby": ["lobby", "back_lobby", "final_lobby"],
    "daily": ["daily", "task", "claim", "richang"],
    "tree": ["tree", "water", "harvest", "harv"],
    "draw": ["draw", "lottery", "qian"],
    "qiri": ["qiri"],
    "market": ["market", "freegift", "shop"],
    "drum": ["drum", "team"],
    "friend": ["addfr", "like", "card", "members"],
    "world": ["world"],
    "taoyuan": ["taoyuan", "plant", "bag", "tytask", "ty_exit"],
    "welfare": ["jy", "jindou", "jiu", "duanliang", "shijin", "redpack"],
    "return": ["ret", "huigui"],
    "zhanling": ["zhanling", "tianzi", "jieyue"],
    "vip": ["vip"],
    "match": ["match", "game1", "game2", "pick", "rank"],
    "buy": ["buy", "copper", "dianjiang", "xingsheng"],
    "reward": ["chest", "box", "guili", "track"],
    "notice": ["notice", "jz", "after_notice", "cont_close", "dahua_close"],
    "ad": ["ad", "after_ad", "ad_end", "close"],
    "qq": ["desktop", "qq", "tray", "gamecenter", "repanel", "list", "gamewin"],
}


def match_groups(fn):
    low = fn.lower()
    return [g for g, keys in GROUPS.items() if any(k in low for k in keys)]


def main():
    files = sorted(f for f in os.listdir(SRC) if f.lower().endswith(".png"))
    by = {g: [] for g in GROUPS}
    for fn in files:
        for g in match_groups(fn):
            by[g].append(fn)
    summary = {}
    for g, fns in by.items():
        fns = fns[:24]
        if not fns:
            continue
        cols = 4
        rows = (len(fns) + cols - 1) // cols
        cw, ch = 200, 384
        canvas = np.full((rows * (ch + 24), cols * cw, 3), 230, np.uint8)
        for i, fn in enumerate(fns):
            bgr = read_image(os.path.join(SRC, fn))
            if bgr is None:
                continue
            try:
                can = from_fullscreen(bgr)
            except Exception:
                can = to_canonical(bgr)
            small = cv2.resize(can, (cw, ch), interpolation=cv2.INTER_AREA)
            r, c = divmod(i, cols)
            canvas[r * (ch + 24):r * (ch + 24) + ch, c * cw:(c + 1) * cw] = small
            cv2.putText(canvas, f"{i}:{fn[:22]}", (c * cw + 3, r * (ch + 24) + ch + 16),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 0), 1, cv2.LINE_AA)
        p = os.path.join(OUT, f"explore_{g}.png")
        cv2.imencode(".png", canvas)[1].tofile(p)
        summary[g] = {"n": len(fns), "sheet": p}
    json.dump(summary, open(os.path.join(OUT, "explore_summary.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(json.dumps({g: v["n"] for g, v in summary.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
