# -*- coding: utf-8 -*-
"""从录制 PNG 帧裁剪演武对局模板（无损 PNG）。"""
import os, sys, json
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, write_image

REC = r"D:\sanguo_daemon\tests\recordings\play_0101_171316_演武"
OUT = r"D:\sanguo_daemon\templates\arena"
os.makedirs(os.path.join(OUT, "cards"), exist_ok=True)

def crop(fn, x, y, w, h):
    im = read_image(os.path.join(REC, fn))
    if im is None:
        raise RuntimeError("missing frame " + fn)
    return im[y:y + h, x:x + w].copy()

def save(name, img):
    path = os.path.join(OUT, name)
    ok = write_image(path, img)
    if not ok:
        raise RuntimeError("write failed " + path)
    print("saved", name, img.shape)

# 手牌牌名条模板：与 segment_hand 检测的 left 对齐，区域 y=770..838, x=left..left+27
CARDS = [
    # 卡名, 帧, 左边x
    ("sha",        "f00024_171458.png", 93),
    ("shan",       "f00024_171458.png", 11),
    ("tao",        "f00024_171458.png", 136),
    ("wuxie",      "f00024_171458.png", 52),
    ("zhangba",    "f00024_171458.png", 217),
    ("juedou",     "f00008_171340.png", 52),
    ("jueying",    "f00008_171340.png", 134),
    ("wugu",       "f00008_171340.png", 177),
    ("nanman",     "f00008_171340.png", 218),
    ("shunshou",   "f00156_172329.png", 113),
    ("guohe",      "f00064_171826.png", 113),
    ("qinggang",   "f00061_171719.png", 113),
    ("leshu",      "f00040_171610.png", 209),
    ("wuzhong",    "f00096_172046.png", 135),
    ("liannu",     "f00107_172113.png", 209),
]
for name, fn, left in CARDS:
    tile = crop(fn, left, 770, 27, 68)
    save(os.path.join("cards", f"card_{name}.png"), tile)

# 按钮状态（左按钮 / 右按钮）
save("btn_confirm_gold.png",  crop("f00039_171602.png", 108, 553, 116, 43))
save("btn_confirm_grey.png",  crop("f00156_172329.png", 108, 553, 116, 43))
save("btn_cancel_blue.png",   crop("f00039_171602.png", 231, 553, 116, 43))
save("btn_end_turn_blue.png", crop("f00156_172329.png", 231, 553, 116, 43))
save("btn_discard_mark.png",  crop("f00160_172333.png", 108, 553, 116, 43))
save("btn_lose_hp.png",       crop("f00160_172333.png", 231, 553, 116, 43))

# 页面锚点
save("page_victory.png", crop("f00015_171406.png", 148, 168, 162, 110))
save("page_clear.png",   crop("f00172_172402.png", 148, 128, 162, 110))
save("battle_header.png", crop("f00024_171458.png", 172, 48, 170, 48))
save("modal_title_plate.png", crop("f00087_171918.png", 168, 158, 120, 52))

# 徽章
save("badge_enemy.png", crop("f00024_171458.png", 256, 122, 30, 29))
save("badge_ally.png",  crop("f00024_171458.png", 101, 338, 30, 31))
save("badge_self.png",  crop("f00024_171458.png", 415, 674, 30, 29))

# 危险/红线按钮
save("forbidden_share.png", crop("f00172_172402.png", 150, 712, 160, 52))
save("btn_next_level.png",  crop("f00015_171406.png", 148, 798, 160, 52))

manifest = {
    "version": 1,
    "card_roi": {"x": 0, "y": 770, "w": 27, "h": 68},
    "cards": [c[0] for c in CARDS],
    "note": "cropped from tests/recordings/play_0101_171316_演武 keyframes; PNG lossless",
}
with open(os.path.join(OUT, "manifest.json"), "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
print("done", OUT)
