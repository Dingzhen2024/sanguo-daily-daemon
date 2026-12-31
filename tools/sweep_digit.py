# -*- coding: utf-8 -*-
"""扫描元宝数字接受判据：0 错读、黑帧 100% 拒读前提下，可读接受率最大化。"""
import os, sys, json, gc, cv2, numpy as np
sys.path.insert(0, r"D:\sanguo_daemon")
from src.vision import read_image, from_fullscreen, YB_CENTERS, DIGIT_MIN_STD
from tests.vision_test_helper import YB_GT, YB_GT_REFERENCE, SRC

GT = {**YB_GT, **YB_GT_REFERENCE}


def slot_big(gray, si):
    cx, cy = YB_CENTERS[si]
    x0 = int(round(cx)) - 4
    y0 = int(round(cy)) - 8
    return gray[y0 - 2:y0 + 18, x0 - 2:x0 + 10].astype(np.float32)


def inner(b):
    return b[2:18, 2:10]


def main():
    samples = []
    for fname, label in GT.items():
        bgr = read_image(os.path.join(SRC, fname))
        if bgr is None:
            continue
        can = from_fullscreen(bgr)
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        bigs = [slot_big(gray, i) for i in range(4)]
        samples.append({"file": fname, "gt": label, "bigs": bigs,
                        "stds": [float(b.std()) for b in bigs]})
        del bgr, can
    gc.collect()

    # 预计算每样本每槽位的 (score, digit) 排序列表（LOO 库）
    slot_scores = []
    for i, s in enumerate(samples):
        lib = {d: [] for d in range(10)}
        for j, o in enumerate(samples):
            if j == i or o["gt"] is None:
                continue
            for si, ch in enumerate(o["gt"]):
                lib[int(ch)].append(inner(o["bigs"][si]))
        per = []
        for si in range(4):
            sc = []
            for d, arr in lib.items():
                if not arr:
                    continue
                best = max(float(cv2.matchTemplate(s["bigs"][si], t.astype(np.float32),
                                                  cv2.TM_CCOEFF_NORMED).max()) for t in arr)
                sc.append((best, d))
            sc.sort(reverse=True)
            per.append(sc)
        slot_scores.append(per)

    def eval(min_score, margin):
        correct = misread = reject_read = neg_reject = neg_wrong = 0
        readable = neg = 0
        for s, per in zip(samples, slot_scores):
            if s["gt"] is None:
                neg += 1
                pred = None
            else:
                readable += 1
            if any(st < DIGIT_MIN_STD for st in s["stds"]):
                pred = None
            else:
                digs, minsc, ok = [], 1.0, True
                for sc in per:
                    if not sc:
                        ok = False; break
                    bs, bc = sc[0]
                    second = sc[1][0] if len(sc) > 1 else -1.0
                    if bs < min_score or (bs - second) < margin:
                        ok = False; break
                    minsc = min(minsc, bs); digs.append(str(bc))
                pred = int("".join(digs)) if ok else None
            if s["gt"] is None:
                neg_reject += int(pred is None)
                neg_wrong += int(pred is not None)
            else:
                if pred is None:
                    reject_read += 1
                elif str(pred) == s["gt"]:
                    correct += 1
                else:
                    misread += 1
        return dict(readable=readable, correct=correct, misread=misread,
                    reject_read=reject_read, neg=neg, neg_reject=neg_reject, neg_wrong=neg_wrong,
                    accept=round(correct / max(1, readable), 3))

    for ms in [0.70, 0.72, 0.75, 0.78, 0.80, 0.82, 0.85, 0.88]:
        for mg in [0.0, 0.005, 0.01, 0.015, 0.02, 0.03]:
            r = eval(ms, mg)
            flag = "OK " if r["misread"] == 0 and r["neg_wrong"] == 0 else "BAD"
            print(f"{flag} ms={ms} mg={mg:.3f} accept={r['accept']} correct={r['correct']} "
                  f"misread={r['misread']} reject={r['reject_read']} negW={r['neg_wrong']}")

    # 保存明细供调参
    out = []
    for s, per in zip(samples, slot_scores):
        rows = []
        for sc in per:
            rows.append([[round(x, 3), d] for x, d in sc[:3]])
        out.append({"file": s["file"], "gt": s["gt"], "scores": rows})
    json.dump(out, open(r"D:\sanguo_daemon\tests\artifacts\_explore\loo_slot_scores.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
