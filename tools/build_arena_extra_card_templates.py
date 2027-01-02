# -*- coding: utf-8 -*-
"""从 2027-01-01 晚间两段录制裁剪新增手牌牌名条模板（无损 PNG）。

牌名条区域与 arena_hand.ArenaHandReader 对齐：
  普通牌 y=770..838（68px），x=切槽 left..left+27；
  选中的上移牌按 y_off 相对正常位置 34 的差值上移。
"""
import os
import sys

sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, to_canonical, write_image

REC = r"D:\sanguo_daemon\tests\recordings"
OUT = r"D:\sanguo_daemon\templates\arena\cards"
os.makedirs(OUT, exist_ok=True)

# key, 录制目录, 帧文件, left x, y, x偏移, 宽度
# 选中牌左侧有蓝色高亮边框，裁剪时向右避让 4px、宽度收窄到 23px，
# 这样同一模板在牌未被选中（无蓝边）时也能稳定匹配。
CARDS = [
    # 演武1（曹彰）
    ("bingliang", "play_0101_224440_演武1", "f00009_224516.png", 11, 770, 0, 27),
    ("shandian", "play_0101_224440_演武1", "f00009_224516.png", 52, 770, 0, 27),
    ("jiu", "play_0101_224440_演武1", "f00009_224516.png", 176, 770, 0, 27),
    ("chitu", "play_0101_224440_演武1", "f00026_224618.png", 217, 770, 0, 27),
    ("hanbing", "play_0101_224440_演武1", "f00052_224730.png", 52, 757, 0, 27),
    ("wanjian", "play_0101_224440_演武1", "f00087_224942.png", 224, 770, 0, 27),
    # 旧录制（神吕布）
    ("renwang", "play_0101_171316_演武", "f00099_172052.png", 159, 770, 4, 23),
    # 用于牌库（界张角/神吕布）
    ("zhuque", "play_0101_225459_用于牌库", "f00008_225555.png", 10, 770, 4, 23),
    ("jiedao", "play_0101_225459_用于牌库", "f00009_225556.png", 73, 770, 0, 27),
    ("huosha", "play_0101_225459_用于牌库", "f00001_225521.png", 176, 770, 0, 27),
    ("zixing", "play_0101_225459_用于牌库", "f00020_225735.png", 11, 770, 0, 27),
    ("leisha", "play_0101_225459_用于牌库", "f00020_225735.png", 135, 770, 0, 27),
    ("bagua", "play_0101_225459_用于牌库", "f00046_230017.png", 215, 754, 4, 23),
    ("qinglong", "play_0101_225459_用于牌库", "f00075_230313.png", 112, 752, 4, 23),
]

for key, rec_dir, fn, left, y, dx, w in CARDS:
    im = read_image(os.path.join(REC, rec_dir, fn))
    if im is None:
        raise RuntimeError("missing frame " + fn)
    can = to_canonical(im)
    x = left + dx
    tile = can[y:y + 68, x:x + w].copy()
    if tile.shape[:2] != (68, w):
        raise RuntimeError(f"bad crop {key}: {tile.shape}")
    out = os.path.join(OUT, f"card_{key}.png")
    if not write_image(out, tile):
        raise RuntimeError("write failed " + out)
    print("saved", key, fn, "left", left, "y", y, tile.shape)
print("done", OUT)
