# -*- coding: utf-8 -*-
"""Crop live page/button anchor templates from reference canonical screenshots
and register them into templates/manifest.json.

Usage: python build_live_templates.py [--dry]

Template spec fields:  name, src, cx, cy, w, h, kind, target_id, states, thresh, roi, label
  kind = "target" (clickable, returned by VisionEngine.find_targets)
       | "page"   (page anchor only; not clickable)
  cx/cy = canonical (450x864) centre of the crop box == click point for targets.
"""
import json
import os
import shutil
import sys

import cv2
import numpy as np

DS = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)
from src.vision import find_game_client, to_canonical, read_image  # noqa: E402

TDIR = os.path.join(SYS, "templates")
LIVE_DIR = os.path.join(TDIR, "live")
MANIFEST = os.path.join(TDIR, "manifest.json")

# (name, src, cx, cy, w, h, kind, target_id, states, thresh, roi_can, label)
SPECS = [
    # ---------------- lobby ----------------
    ("lobby_daily",   "e1221_lobby.png",  44, 252, 38, 18, "target", "daily_entry",   ["lobby"], 0.72, [0, 110, 130, 420], "日常"),
    ("lobby_daily_b", "d1224_02.png",     44, 311, 56, 46, "target", "daily_entry",   ["lobby"], 0.72, [0, 110, 130, 420], "日常"),
    ("lobby_market",  "e1221_lobby.png", 422, 165, 52, 46, "target", "market_entry",  ["lobby"], 0.72, [380, 110, 70, 120], "集市"),
    ("lobby_taoyuan", "e1221_lobby.png", 340, 826, 40, 18, "target", "taoyuan_entry", ["lobby"], 0.72, [300, 790, 90, 60], "桃源"),
    ("lobby_team",    "e1221_lobby.png", 263, 826, 40, 18, "target", "drum_entry",    ["lobby"], 0.72, [225, 790, 80, 60], "战队"),
    ("lobby_friend",  "e1221_lobby.png", 184, 826, 40, 18, "target", "friend_entry",  ["lobby"], 0.72, [150, 790, 80, 60], "好友"),
    # ---------------- daily family (tabs shared by daily/tree/draw/qiri) ----------------
    ("tab_daily", "d1222_28_daily.png",  53, 714, 56, 46, "target", "tab_daily", ["daily", "yuanbao_tree", "draw_lot", "seven_day_gift"], 0.75, [14, 688, 70, 60], "每日任务tab"),
    ("tab_tree",  "d1222_28_daily.png", 113, 714, 52, 46, "target", "tab_tree",  ["daily", "yuanbao_tree", "draw_lot", "seven_day_gift"], 0.75, [84, 688, 56, 60], "元宝树tab"),
    ("tab_draw",  "d1222_28_daily.png", 180, 714, 50, 46, "target", "tab_draw",  ["daily", "yuanbao_tree", "draw_lot", "seven_day_gift"], 0.75, [152, 688, 56, 60], "抽签tab"),
    ("tab_seven", "d1222_28_daily.png", 245, 714, 50, 46, "target", "tab_seven", ["daily", "yuanbao_tree", "draw_lot", "seven_day_gift"], 0.75, [218, 688, 56, 60], "七日礼tab"),
    ("daily_back", "d1222_28_daily.png", 30, 812, 40, 38, "target", "lobby_back",
     ["daily", "yuanbao_tree", "draw_lot", "seven_day_gift", "market_free", "clan_drum", "friend_social", "taoyuan"],
     0.78, [0, 780, 80, 72], "返回箭头"),
    # daily task claim (golden 领奖 button)
    ("daily_claim_btn", "d1222_28_daily.png", 368, 317, 88, 36, "target", "daily_claim", ["daily"], 0.80, [300, 280, 150, 420], "领奖"),
    # ---------------- tree ----------------
    ("tree_harvest_btn", "d1220_tree1.png", 232, 620, 158, 44, "target", "tree_harvest", ["yuanbao_tree"], 0.80, [140, 590, 190, 70], "收获"),
    ("tree_water_btn",   "ta_tree_final.png", 84, 622, 70, 34, "target", "tree_water", ["yuanbao_tree"], 0.80, [40, 595, 175, 60], "浇水"),
    # ---------------- draw ----------------
    ("draw_big_btn", "d1220_draw1.png", 228, 468, 110, 100, "target", "draw_start", ["draw_lot"], 0.80, [150, 400, 170, 140], "抽签"),
    # ---------------- qiri ----------------
    ("qiri_claimable", "d1222_31_qiri.png", 225, 442, 56, 18, "target", "daily_claim", ["seven_day_gift"], 0.80, [40, 360, 380, 300], "七日礼可领取"),
    # ---------------- page-content anchors (idle states) ----------------
    ("page_daily_hdr",  "d1222_28_daily.png", 75, 160, 72, 24, "page", "", [], 0.80, [20, 130, 170, 70], None),
    ("page_tree_prod",  "d1220_tree1.png", 412, 512, 68, 20, "page", "", [], 0.80, [340, 470, 110, 80], None),
    ("page_tree_prod_b", "ta_tree_final.png", 414, 494, 68, 18, "page", "", [], 0.80, [350, 465, 100, 60], None),
    ("page_draw_strip", "d1220_draw1.png", 240, 568, 220, 22, "page", "", [], 0.80, [80, 530, 330, 80], None),
    ("page_qiri_sign",  "d1220_qiri1.png", 85, 336, 70, 20, "page", "", [], 0.80, [30, 300, 130, 70], None),
    ("ad_badge",        "d1222_16_water.png", 62, 122, 104, 42, "page", "", [], 0.86, [0, 92, 140, 64], None),
    ("ad_countdown",    "d1222_16_water.png", 314, 119, 62, 32, "page", "", [], 0.72, [255, 88, 175, 62], None),
    ("reward_title",    "d1222_27_draw0_res.png", 225, 305, 170, 56, "page", "", [], 0.70, [100, 245, 260, 130], None),
    # ---------------- market ----------------
    ("market_title",    "d1220_market1.png", 50, 72, 60, 30, "page",   "", [], 0.80, None, None),
    ("market_free_btn", "d1220_market1.png", 155, 335, 96, 30, "target", "market_free_card", ["market_free"], 0.80, [100, 300, 120, 70], "免费"),
    # ---------------- clan / drum ----------------
    ("team_tab_drum", "d1222_60_drum1.png", 205, 768, 48, 50, "target", "team_tab_drum", ["clan_drum"], 0.78, [160, 740, 100, 68], "战鼓tab"),
    ("drum_hit_btn",  "d1222_61_drum6.png", 390, 643, 64, 26, "target", "drum_hit", ["clan_drum"], 0.78, [330, 600, 110, 120], "擂鼓"),
    # ---------------- friend / world ----------------
    ("friend_tab_game", "e1221_like1.png", 350, 770, 56, 44, "target", "friend_tab_game", ["friend_social"], 0.78, [300, 740, 140, 60], "游戏好友tab"),
    ("world_tab_world", "e1221_world4.png", 44, 178, 60, 34, "target", "world_tab", ["world_friend_req"], 0.78, [0, 150, 450, 60], "世界tab"),
    # ---------------- taoyuan ----------------
    ("ty_title",          "d1222_76_taoyuan.png", 50, 72, 60, 34, "page",   "", [], 0.80, [0, 40, 120, 80], None),
    # 2026-12-27: live layout of 桃源 changed (old ty_harvest_all_btn scored
    # only 0.53, old ty_bag_btn 0.56); re-cropped from live frame game_now3.png
    ("ty_harvest_all_btn", r"D:\sanguo_daemon\tmp\game_now3.png", 403, 805, 64, 56, "target", "ty_harvest_all", ["taoyuan"], 0.78, [350, 750, 100, 114], "一键收获"),
    ("ty_bag_btn",         r"D:\sanguo_daemon\tmp\game_now3.png", 328, 813, 40, 33, "target", "ty_bag", ["taoyuan"], 0.78, [290, 770, 100, 94], "背包"),
    ("ty_back_btn",        r"D:\sanguo_daemon\tmp\game_now3.png", 47, 744, 50, 58, "target", "lobby_back", ["taoyuan"], 0.80, [10, 695, 80, 90], "桃源返回"),
    # ---------------- toasts (transient text bars) ----------------
    ("toast_ad_limit", r"D:\sanguo_daemon\evidence\live_t8\004_post.png", 223, 375, 160, 26, "page", "", [], 0.62, [130, 345, 190, 60], None),
    ("toast_nothing",  r"D:\sanguo_daemon\evidence\live_t9\001_post.png", 226, 379, 190, 26, "page", "", [], 0.62, [115, 350, 220, 60], None),
]


def canonical_of(path: str) -> np.ndarray:
    bgr = read_image(path)
    if bgr is None:
        raise SystemExit("cannot read " + path)
    h, w = bgr.shape[:2]
    if w >= 1500:
        rect, _ = find_game_client(bgr)
        if rect is not None:
            x0, y0, x1, y1 = rect
            bgr = bgr[y0:y1, x0:x1]
    return to_canonical(bgr)


def main():
    dry = "--dry" in sys.argv
    os.makedirs(LIVE_DIR, exist_ok=True)
    with open(MANIFEST, "r", encoding="utf-8") as f:
        raw = json.load(f)
    templates = raw.get("templates", raw)
    cache = {}
    added = 0
    for (name, src, cx, cy, w, h, kind, tid, states, thresh, roi, label) in SPECS:
        p = src if os.path.isabs(src) else os.path.join(DS, src)
        if p not in cache:
            cache[p] = canonical_of(p)
        can = cache[p]
        x0 = int(round(cx - w / 2.0)); y0 = int(round(cy - h / 2.0))
        crop = can[y0:y0 + h, x0:x0 + w]
        if crop.shape[0] != h or crop.shape[1] != w:
            raise SystemExit(f"bad crop {name}: {crop.shape}")
        if float(crop.std()) < 4.0:
            raise SystemExit(f"flat crop {name}: std={crop.std():.2f}")
        out_rel = f"live/{name}.png"
        if not dry:
            ok, buf = cv2.imencode(".png", crop)
            buf.tofile(os.path.join(TDIR, out_rel))
        entry = {"file": out_rel, "kind": kind, "thresh": thresh}
        if kind == "target":
            entry["target_id"] = tid
            entry["states"] = list(states)
            entry["label"] = label
            if roi is not None:
                entry["roi_can"] = list(roi)
        elif roi is not None:
            entry["roi_can"] = list(roi)
        if name in templates:
            templates[name].update(entry)
        else:
            templates[name] = entry
            added += 1
    if not dry:
        if "templates" in raw:
            raw["templates"] = templates
            out = raw
        else:
            out = templates
        with open(MANIFEST, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"built {len(SPECS)} templates, new={added}, manifest entries={len(templates)}")


if __name__ == "__main__":
    main()