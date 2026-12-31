# -*- coding: utf-8 -*-
"""构建元宝数字中位模板库（固定字库，供生产 read_yuanbao 使用）。

从 YB_GT / YB_GT_REFERENCE 已人工核对的帧逐张提取 inner 16x8 灰度切片，
按数字取中位值，存 templates/digits/lib_{d}.npy（float32）。
单进程顺序跑，逐张读图→提取→del→gc，不常驻整批大图。
"""
import os
import sys
import gc

import cv2
import numpy as np

sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, from_fullscreen, YB_CENTERS  # noqa: E402
from tests.vision_test_helper import SRC, YB_GT, YB_GT_REFERENCE  # noqa: E402

OUT_DIR = r"D:\sanguo_daemon\templates\digits"
INNER = (2, 18, 2, 10)  # y0,y1,x0,x1 within 20x12 big patch


def _inner(big: np.ndarray) -> np.ndarray:
    y0, y1, x0, x1 = INNER
    return big[y0:y1, x0:x1]


def main() -> None:
    gt = {**YB_GT, **YB_GT_REFERENCE}
    groups: dict[int, list[np.ndarray]] = {d: [] for d in range(10)}
    for fname, label in gt.items():
        if label is None:
            continue
        bgr = read_image(os.path.join(SRC, fname))
        if bgr is None:
            continue
        can = from_fullscreen(bgr)
        g = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        for si, ch in enumerate(label):
            cx, cy = YB_CENTERS[si]
            x0 = int(round(cx)) - 4
            y0 = int(round(cy)) - 8
            big = g[y0 - 2:y0 + 18, x0 - 2:x0 + 10]
            groups[int(ch)].append(_inner(big))
        del bgr, can, g
    gc.collect()

    os.makedirs(OUT_DIR, exist_ok=True)
    for d, plist in groups.items():
        if not plist:
            continue
        stack = np.stack(plist, 0)
        med = np.median(stack, 0).astype(np.float32)
        np.save(os.path.join(OUT_DIR, f"lib_{d}.npy"), med)
        print(f"digit {d}: exemplars={len(plist)} saved")
    print("done")


if __name__ == "__main__":
    main()
