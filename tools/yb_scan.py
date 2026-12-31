# -*- coding: utf-8 -*-
"""Scratch: assemble yuanbao topbar band montage from in-game frames for manual GT labeling.
Writes tests/artifacts/_explore/yb_candidates.png and yb_candidate_files.json.
"""
import os, sys, csv, json, cv2, numpy as np
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, from_fullscreen

SRC = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
LAB = r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat\技术路径验证_20261227\04_vision_state_machine\data\labels.csv"
OUT = r"D:\sanguo_daemon\tests\artifacts\_explore"
os.makedirs(OUT, exist_ok=True)

SAFE = {"lobby", "daily_list", "tree_tab", "draw_tab", "qiri_tab", "shop_market",
        "taoyuan", "team", "world_chat", "reward_popup", "copper_shop"}

def main():
    rows = []
    with open(LAB, "r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["label"] in SAFE and r["fullscreen"] == "True":
                rows.append(r["file"])
    rows = sorted(set(rows))
    # de-dup similar: keep up to 90
    picks = rows[:90]
    cols = 6
    cw, ch = 195, 34
    zoom = 3
    records = []
    cells = []
    for fn in picks:
        bgr = read_image(os.path.join(SRC, fn))
        if bgr is None:
            continue
        try:
            can = from_fullscreen(bgr)
        except Exception:
            continue
        band = can[55:86, 180:245]
        if float(cv2.cvtColor(band, cv2.COLOR_BGR2GRAY).std()) < 3.0:
            continue
        cells.append((fn, band))
    rows_n = (len(cells) + cols - 1) // cols
    canvas = np.full((rows_n * (ch * zoom + 22), cols * cw * zoom, 3), 235, np.uint8)
    for i, (fn, band) in enumerate(cells):
        z = cv2.resize(band, (cw * zoom, ch * zoom), interpolation=cv2.INTER_CUBIC)
        r, c = divmod(i, cols)
        canvas[r * (ch * zoom + 22):r * (ch * zoom + 22) + ch * zoom,
               c * cw * zoom:(c + 1) * cw * zoom] = z
        cv2.putText(canvas, f"{i}:{fn[:18]}", (c * cw * zoom + 3, r * (ch * zoom + 22) + ch * zoom + 15),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 0), 1, cv2.LINE_AA)
        records.append(fn)
    cv2.imencode(".png", canvas)[1].tofile(os.path.join(OUT, "yb_candidates.png"))
    json.dump(records, open(os.path.join(OUT, "yb_candidate_files.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("n=", len(records))

if __name__ == "__main__":
    main()
