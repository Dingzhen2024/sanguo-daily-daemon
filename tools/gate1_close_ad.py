# -*- coding: utf-8 -*-
"""闸门① scratch：独立复算关闭广告 131 帧 NCC，与人工核对 GT（参考 json 分数>=0.8 组）比对。"""
import os, sys, json, gc, cv2, numpy as np
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, from_fullscreen, _match_in_roi, CLOSE_AD_ROI, CLOSE_AD_THRESH
from tests.vision_test_helper import load_ad_verify, SRC

items = load_ad_verify()
print("items:", len(items))
eng = __import__("src.vision", fromlist=["VisionEngine"]).VisionEngine()
tmpl = eng._load_template("close_ad")
print("tmpl:", None if tmpl is None else tmpl.shape)

tp = fp = fn_c = tn = 0
scores = []
missing = 0
hist_bins = [0, 0.3, 0.4, 0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 1.01]
hist = {f"{hist_bins[i]:.2f}-{hist_bins[i+1]:.2f}": 0 for i in range(len(hist_bins)-1)}

for it in items:
    fname = it["file"]
    p = os.path.join(SRC, fname)
    bgr = read_image(p)
    if bgr is None:
        missing += 1
        continue
    can = from_fullscreen(bgr)
    gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
    score, _ = _match_in_roi(gray, tmpl, CLOSE_AD_ROI)
    scores.append(score)
    # GT：人工核对分组（参考脚本分数>=0.8 即已出关闭钮的正样本）
    gt_pos = bool(float(it.get("score", 0)) >= CLOSE_AD_THRESH)
    pred = score >= CLOSE_AD_THRESH
    if gt_pos and pred: tp += 1
    elif gt_pos and not pred: fn_c += 1
    elif not gt_pos and pred: fp += 1
    else: tn += 1
    for i in range(len(hist_bins)-1):
        if hist_bins[i] <= score < hist_bins[i+1]:
            hist[f"{hist_bins[i]:.2f}-{hist_bins[i+1]:.2f}"] += 1
            break
    del bgr, can, gray
gc.collect()

n = tp+fp+fn_c+tn
print(f"TP={tp} FP={fp} FN={fn_c} TN={tn} missing={missing}")
print(f"precision={tp/max(1,tp+fp):.4f} recall={tp/max(1,tp+fn_c):.4f} accuracy={(tp+tn)/max(1,n):.4f}")
print("score min/max/mean:", min(scores), max(scores), np.mean(scores))
print("hist:", json.dumps(hist, ensure_ascii=False))
