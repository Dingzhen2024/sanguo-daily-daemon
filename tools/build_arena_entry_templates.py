# -*- coding: utf-8 -*-
"""生成演武入口阶段模板（全部裁自 play_0101_171316_演武 关键帧，canonical 450x864）。"""
import os
import sys

import cv2

SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)

from src.vision import read_image, write_image, to_canonical  # noqa: E402

REC_DIR = os.path.join(SYS, "tests", "recordings", "play_0101_171316_演武")
OUT_DIR = os.path.join(SYS, "templates", "arena", "entry")

# name -> (frame_no, x, y, w, h)
CROPS = {
    "lobby_arena": (1, 26, 694, 48, 28),       # 大厅底部「演武」文字
    "menu_lianwu": (2, 29, 134, 90, 34),      # 沙场演武菜单「练武场」标题
    "title_shatang": (2, 13, 63, 95, 28),     # 「沙场演武」左上标题（菜单/地图共有）
    "map_bottom": (3, 285, 755, 150, 95),     # 关卡地图右下角「战场/我的」标志
    "pick_title": (4, 163, 321, 124, 22),     # 「请选择你的主武将」
    "pick_lubu": (4, 111, 402, 62, 90),       # 神吕布武将卡
    "pick_confirm": (4, 177, 800, 94, 30),    # 「确定选择」文字
    "starter_title": (6, 169, 158, 112, 22),  # 「选择起始手牌」
    "give_main": (6, 190, 555, 72, 30),       # 「给主将」文字
    "pick_deputy_title": (16, 164, 190, 124, 22),  # 「请选择你的副武将」
    "pick_guanyu": (16, 186, 232, 70, 118),        # 神关羽武将卡
    "skill_title": (19, 205, 71, 92, 22),          # 「选传说技能」（不含第N关）
    "skill_qinguo": (19, 95, 113, 40, 24),         # 技能名「勤国」（第3关）
    "skill_mengjin": (72, 95, 193, 40, 22),        # 技能名「猛进」（第6关）
    "skill_plus": (20, 160, 594, 34, 34),          # 技能槽亮起「+」
}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for name, (fno, x, y, w, h) in CROPS.items():
        import glob
        paths = sorted(glob.glob(os.path.join(REC_DIR, f"f{fno:05d}_*.png")))
        if not paths:
            raise SystemExit(f"frame {fno} not found in {REC_DIR}")
        im = to_canonical(read_image(paths[0]))
        crop = im[y:y + h, x:x + w]
        out = os.path.join(OUT_DIR, name + ".png")
        write_image(out, crop)
        print(f"{name}: {crop.shape[1]}x{crop.shape[0]} -> {out}")


if __name__ == "__main__":
    main()
