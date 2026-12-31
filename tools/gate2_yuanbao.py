# -*- coding: utf-8 -*-
"""闸门② scratch：元宝数字 LOO 交叉验证 + montage 生成。"""
import os, sys, json, gc, cv2, numpy as np
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, from_fullscreen, YB_CENTERS, DIGIT_MIN_SCORE, DIGIT_MIN_STD
from tests.vision_test_helper import YB_GT, YB_GT_REFERENCE, SRC

YB_GT = {**YB_GT, **YB_GT_REFERENCE}

SLOT = 4
DIGIT_MARGIN = 0.08
DIGIT_MIN_SCORE = 0.82


def big_patch(gray, si):
    cx, cy = YB_CENTERS[si]
    x0 = int(round(cx)) - 4
    y0 = int(round(cy)) - 8
    return gray[y0 - 2:y0 + 18, x0 - 2:x0 + 10].astype(np.float32)


def inner(big):
    return big[2:18, 2:10]


def feat_of(can):
    g = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
    # 第 5 位数字检测：紧贴 slot0 左侧的窄条（x184:190），避开左侧元宝图标
    left_band = g[66:84, 184:190]
    fifth = bool((left_band > 150).sum() >= 8)
    bigs = [big_patch(g, i) for i in range(SLOT)]
    stds = [float(b.std()) for b in bigs]
    inners = [inner(b) for b in bigs]
    return bigs, inners, stds, fifth


def match_one(big, tmpl):
    res = cv2.matchTemplate(big, tmpl, cv2.TM_CCOEFF_NORMED)
    return float(res.max())


def main():
    samples = []  # (fname, gt, inners, stds, fifth, bigs)
    for fname, gt in YB_GT.items():
        p = os.path.join(SRC, fname)
        bgr = read_image(p)
        if bgr is None:
            continue
        can = from_fullscreen(bgr)
        bigs, inners, stds, fifth = feat_of(can)
        samples.append({"fname": fname, "gt": gt, "inners": inners,
                         "stds": stds, "fifth": fifth, "bigs": bigs})
        del bgr, can
    gc.collect()
    print("samples:", len(samples))

    # LOO
    results = []
    for i, s in enumerate(samples):
        lib = {d: [] for d in range(10)}
        for j, o in enumerate(samples):
            if j == i or o["gt"] is None:
                continue
            for si, ch in enumerate(o["gt"]):
                lib[int(ch)].append(o["inners"][si])
        gt = s["gt"]
        if any(st < DIGIT_MIN_STD for st in s["stds"]):
            pred, score = None, 0.0
        else:
            digs, minsc = [], 1.0
            ok = True
            for si in range(SLOT):
                scores = []
                for d, arr in lib.items():
                    if not arr:
                        continue
                    tmpl = np.median(np.stack(arr, 0), 0).astype(np.float32)
                    sc = match_one(s["bigs"][si], tmpl)
                    scores.append((sc, d))
                scores.sort(reverse=True)
                if len(scores) < 1:
                    ok = False; break
                best_s, best_ch = scores[0]
                second = scores[1][0] if len(scores) > 1 else -1.0
                if best_s < DIGIT_MIN_SCORE or (best_s - second) < DIGIT_MARGIN:
                    ok = False
                    break
                minsc = min(minsc, best_s)
                digs.append(str(best_ch))
            if ok:
                pred, score = int("".join(digs)), minsc
            else:
                pred, score = None, minsc
        results.append({"fname": s["fname"], "gt": gt, "pred": pred, "score": score,
                         "fifth": s["fifth"], "stds": s["stds"]})

    readable = [r for r in results if r["gt"] is not None]
    negatives = [r for r in results if r["gt"] is None]
    correct = [r for r in readable if str(r["pred"]) == r["gt"]]
    misread = [r for r in readable if r["pred"] is not None and str(r["pred"]) != r["gt"]]
    reject_readable = [r for r in readable if r["pred"] is None]
    neg_reject = [r for r in negatives if r["pred"] is None]
    neg_wrong = [r for r in negatives if r["pred"] is not None]

    print(f"readable={len(readable)} correct={len(correct)} misread={len(misread)} reject_readable={len(reject_readable)}")
    print(f"negatives={len(negatives)} reject={len(neg_reject)} wrong_read={len(neg_wrong)}")
    print(f"readable_acc={len(correct)/max(1,len(readable)):.4f}")
    for r in misread + reject_readable + neg_wrong:
        print("  MISS", r["fname"], "gt=", r["gt"], "pred=", r["pred"], "score=", round(r["score"], 3))

    json.dump(results, open(r"D:\sanguo_daemon\tests\artifacts\_explore\loo_results.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
