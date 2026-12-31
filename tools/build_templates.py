# -*- coding: utf-8 -*-
"""从历史截图构建模板库（离线，只读历史库；不联网、不启动游戏）。

输出：
  templates/digits/d0.png..d9.png  固定运行时数字字库（16x8 灰度）
  templates/<anchor>.png           UI 锚点模板
  templates/manifest.json          模板元数据
  tests/artifacts/_explore/templates_sheet.png  模板目检拼图
"""
import os
import sys
import json
import cv2
import numpy as np

sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, from_fullscreen, write_image, YB_CENTERS, CANON_W, CANON_H
from tests.vision_test_helper import YB_GT, SRC

TPL_DIR = r"D:\sanguo_daemon\templates"
ART = r"D:\sanguo_daemon\tests\artifacts\_explore"
os.makedirs(os.path.join(TPL_DIR, "digits"), exist_ok=True)
os.makedirs(ART, exist_ok=True)


def sop_c(cu_x, cu_y):
    L, T, W, H = 738.0, 88.0, 448.0, 864.0
    sx = cu_x / 1000.0 * 1920.0
    sy = cu_y / 1000.0 * 1080.0
    return (sx - L) / W * CANON_W, (sy - T) / H * CANON_H


def canon_from_full(fn):
    bgr = read_image(os.path.join(SRC, fn))
    if bgr is None:
        return None
    return from_fullscreen(bgr)


def digit_slot(gray, slot_idx):
    cx, cy = YB_CENTERS[slot_idx]
    x0 = int(round(cx)) - 4
    y0 = int(round(cy)) - 8
    big = gray[y0 - 2:y0 + 18, x0 - 2:x0 + 10]
    return big[2:18, 2:10].astype(np.float32)


DIGIT_STD_MIN = 3.0


def build_digits(manifest):
    """为 0-9 各选一个真实字形 exemplar（首个可读样本中出现该数字的槽位）。"""
    chosen = {}
    for fn, gt in YB_GT.items():
        if gt is None:
            continue
        can = canon_from_full(fn)
        if can is None:
            continue
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        for si, ch in enumerate(gt):
            d = int(ch)
            if d in chosen:
                continue
            inner = digit_slot(gray, si)
            if float(inner.std()) < DIGIT_STD_MIN:
                continue
            chosen[d] = (fn, inner)
    missing = [d for d in range(10) if d not in chosen]
    for d, (fn, inner) in chosen.items():
        out = np.clip(inner, 0, 255).astype(np.uint8)
        write_image(os.path.join(TPL_DIR, "digits", f"d{d}.png"), out)
        manifest["templates"][f"digit_{d}"] = {
            "file": os.path.join("digits", f"d{d}.png"),
            "kind": "digit",
            "source_files": [fn],
            "notes": f"digit {d} exemplar from {fn}",
        }
    return missing


# ---------------------------------------------------------------------------
# 锚点模板规格：name, source, rect(canonical x,y,w,h), kind, thresh, target_id, states
# rect 由 SOP 屏幕 cu 坐标推导后，目检拼图微调。
# ---------------------------------------------------------------------------

def R(cu_x, cu_y, w=110, h=48):
    cx, cy = sop_c(cu_x, cu_y)
    return (int(round(cx - w / 2)), int(round(cy - h / 2)), w, h)


ANCHOR_SPECS = [
    # 仅保留目检确认、裁剪可靠的锚点；其余节点在 coverage.json 标 supported:false。
    ("anchor_exit_power", "d1220_lobby.png", R(599, 96, 70, 56), "anchor", 0.65, "exit_power", ["*"], "右上电源按钮"),
]

# 弹窗 / 危险模板（单签名占位；双签名由 manifest 标注）
POPUP_SPECS = [
    ("popup_reward", "d1220_task2.png", (60, 180, 330, 300), "popup", 0.60, "reward_popup", ["*"], "恭喜获得浮层"),
    ("popup_notice", "check_after_jz.png", (90, 60, 270, 360), "popup", 0.60, "important_notice", ["*"], "重要通知弹窗"),
]

DANGER_SPECS = [
    ("danger_vip", "d1220_vip1.png", (0, 100, 450, 500), "danger", 0.60, "vip", ["*"], "会员/V1 充值页"),
    ("danger_match", "m1221_6_matching.png", (0, 300, 450, 400), "danger", 0.60, "match", ["*"], "排位/匹配成功页"),
    ("danger_zhanling_pay", "d1220_tianzi_zoom.png", (0, 100, 450, 500), "danger", 0.60, "battle_pass_pay", ["*"], "付费战令/金令天子令页"),
    ("danger_buy_dialog", "e1221_buy1.png", (120, 150, 220, 300), "danger", 0.60, "shop_pay", ["*"], "商品详情购买对话框"),
    ("danger_recruit", "e1221_market1.png", (120, 120, 140, 220), "danger", 0.60, "recruit", ["*"], "珍宝招募令卡片"),
    ("danger_chat_bar", "e1221_world2.png", (120, 760, 300, 95), "danger", 0.58, "chat_input", ["*"], "世界聊天输入/发送区"),
]


def build_prototypes(manifest):
    """从 labels.csv train split 抽取每类平均签名（小灰度 + HSV 直方图），供最近邻分类。"""
    import csv as _csv
    lab = r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat\技术路径验证_20261227\04_vision_state_machine\data\labels.csv"
    if not os.path.exists(lab):
        return
    gray_acc: dict[str, list[np.ndarray]] = {}
    hist_acc: dict[str, list[np.ndarray]] = {}
    with open(lab, "r", encoding="utf-8-sig", newline="") as f:
        for r in _csv.DictReader(f):
            if r["split"] != "train":
                continue
            bgr = read_image(os.path.join(SRC, r["file"]))
            if bgr is None:
                continue
            can = from_fullscreen(bgr)
            g = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
            if float(g.std()) < 3.0:
                del bgr, can
                continue
            gray = cv2.resize(g, (24, 46)).astype(np.float32) / 255.0
            hsv = cv2.cvtColor(can, cv2.COLOR_BGR2HSV)
            hist = cv2.normalize(cv2.calcHist([hsv], [0, 1, 2], None, [6, 6, 6],
                                               [0, 180, 0, 256, 0, 256]), None).flatten()
            gray_acc.setdefault(r["label"], []).append(gray.flatten())
            hist_acc.setdefault(r["label"], []).append(hist)
            del bgr, can
    protos = {}
    for cls, arr in gray_acc.items():
        gmean = np.mean(np.stack(arr, 0), 0)
        hmean = np.mean(np.stack(hist_acc[cls], 0), 0)
        protos[cls] = {"gray": gmean.tolist(), "hist": hmean.tolist()}
    out = {"reject": 0.55, "prototypes": protos}
    with open(os.path.join(TPL_DIR, "state_prototypes.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    manifest["state_prototype_classes"] = list(protos.keys())


def main():
    manifest = {"templates": {}}
    missing = build_digits(manifest)

    specs = ANCHOR_SPECS + POPUP_SPECS + DANGER_SPECS
    sheet = []
    for name, src_fn, rect, kind, thresh, target_id, _states, notes in specs:
        can = canon_from_full(src_fn)
        if can is None:
            print("MISSING", src_fn)
            continue
        x, y, w, h = rect
        x = max(0, min(x, CANON_W - 1)); y = max(0, min(y, CANON_H - 1))
        w = min(w, CANON_W - x); h = min(h, CANON_H - y)
        crop = can[y:y + h, x:x + w]
        if crop.size == 0:
            print("EMPTY", name)
            continue
        rel = f"{name}.png"
        write_image(os.path.join(TPL_DIR, rel), crop)
        manifest["templates"][name] = {
            "file": rel, "kind": kind, "thresh": thresh,
            "roi_can": [0, 0, CANON_W, CANON_H],
            "target_id": target_id, "source_files": [src_fn],
            "pos_samples": 1, "neg_samples": 0, "notes": notes,
        }
        sheet.append((name, crop, notes))

    # close_ad 模板（已验证配方）
    can = canon_from_full("d1220_ad1_end.png")
    if can is not None:
        t = can[90:140, 10:140]
        write_image(os.path.join(TPL_DIR, "close_ad.png"), t)
        manifest["templates"]["close_ad"] = {
            "file": "close_ad.png", "kind": "anchor", "thresh": 0.80,
            "roi_can": [0, 40, 150, 130], "target_id": "ad_close",
            "source_files": ["d1220_ad1_end.png"], "pos_samples": 5, "neg_samples": 126,
            "notes": "关闭广告模板，左上 ROI 匹配，阈值 0.8",
        }

    # 模板目检拼图
    cols = 4
    cw, ch = 150, 90
    rows = (len(sheet) + cols - 1) // cols
    canvas = np.full((rows * (ch + 24), cols * cw, 3), 235, np.uint8)
    for i, (name, crop, notes) in enumerate(sheet):
        z = cv2.resize(crop, (cw, ch), interpolation=cv2.INTER_AREA)
        r, c = divmod(i, cols)
        canvas[r * (ch + 24):r * (ch + 24) + ch, c * cw:(c + 1) * cw] = z
        cv2.putText(canvas, f"{name[:20]}", (c * cw + 3, r * (ch + 24) + ch + 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 0, 0), 1, cv2.LINE_AA)
    write_image(os.path.join(ART, "templates_sheet.png"), canvas)

    manifest["digit_missing"] = missing
    build_prototypes(manifest)
    with open(os.path.join(TPL_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print("templates:", len(manifest["templates"]), "digit_missing:", missing)


if __name__ == "__main__":
    main()
