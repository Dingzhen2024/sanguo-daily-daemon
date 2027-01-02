# -*- coding: utf-8 -*-
"""演武对局手牌识别：切牌槽 + 牌名条模板匹配。

不依赖 OCR：每张牌左侧白底竖排牌名做成无损 PNG 模板（templates/arena/cards），
在牌名条范围内做带平移容差的灰度模板匹配；选中/高亮牌会上移，因此搜索区域
覆盖 y=735..845 以兼容上移。识别失败返回 unknown，交由对局策略走“试出”兜底。
"""
from __future__ import annotations

import dataclasses
import os
from typing import Optional

import cv2
import numpy as np

from .vision import read_image

DEFAULT_ARENA_TEMPLATES_DIR = r"D:\sanguo_daemon\templates\arena"

# 模板文件名（去 card_ 前缀）→ 标准牌名
CARD_NAMES = {
    "sha": "杀",
    "huosha": "火杀",
    "leisha": "雷杀",
    "shan": "闪",
    "tao": "桃",
    "jiu": "酒",
    "wuxie": "无懈可击",
    "zhangba": "丈八蛇矛",
    "juedou": "决斗",
    "jueying": "绝影",
    "wugu": "五谷丰登",
    "nanman": "南蛮入侵",
    "shunshou": "顺手牵羊",
    "guohe": "过河拆桥",
    "qinggang": "青釭剑",
    "leshu": "乐不思蜀",
    "wuzhong": "无中生有",
    "liannu": "诸葛连弩",
    "bingliang": "兵粮寸断",
    "shandian": "闪电",
    "jiedao": "借刀杀人",
    "wanjian": "万箭齐发",
    "hanbing": "寒冰剑",
    "renwang": "仁王盾",
    "bagua": "八卦阵",
    "chitu": "赤兔",
    "zixing": "紫骍",
    "zhuque": "朱雀羽扇",
    "qinglong": "青龙偃月刀",
}

CARD_CATEGORY = {
    "杀": "basic",
    "火杀": "basic",
    "雷杀": "basic",
    "闪": "basic",
    "桃": "basic",
    "酒": "basic",
    "无懈可击": "trick",
    "决斗": "trick",
    "五谷丰登": "trick",
    "南蛮入侵": "trick",
    "顺手牵羊": "trick",
    "过河拆桥": "trick",
    "乐不思蜀": "trick",
    "无中生有": "trick",
    "兵粮寸断": "trick",
    "闪电": "trick",
    "借刀杀人": "trick",
    "万箭齐发": "trick",
    "火攻": "trick",
    "桃园结义": "trick",
    "铁索连环": "trick",
    "丈八蛇矛": "equip",
    "绝影": "equip",
    "青釭剑": "equip",
    "诸葛连弩": "equip",
    "雌雄双股剑": "equip",
    "寒冰剑": "equip",
    "仁王盾": "equip",
    "八卦阵": "equip",
    "的卢": "equip",
    "爪黄飞电": "equip",
    "赤兔": "equip",
    "紫骍": "equip",
    "朱雀羽扇": "equip",
    "青龙偃月刀": "equip",
}


@dataclasses.dataclass
class HandCard:
    index: int
    left: int
    click_point: tuple[int, int]
    name: str = "未知"
    key: str = "unknown"
    score: float = 0.0
    margin: float = 0.0
    y_offset: int = 0
    raised: bool = False
    category: str = "unknown"

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


class ArenaHandReader:
    """手牌区切槽 + 牌名模板匹配。"""

    SEARCH_Y0 = 735
    SEARCH_Y1 = 845
    MATCH_THRESH = 0.72
    MARGIN_THRESH = 0.04

    def __init__(self, templates_dir: str = DEFAULT_ARENA_TEMPLATES_DIR):
        self.templates_dir = templates_dir
        self.cards_dir = os.path.join(templates_dir, "cards")
        self._templates: list[tuple[str, str, np.ndarray]] = []
        self._load_templates()

    def _load_templates(self) -> None:
        for key, cn_name in CARD_NAMES.items():
            path = os.path.join(self.cards_dir, f"card_{key}.png")
            img = read_image(path)
            if img is None:
                continue
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            self._templates.append((key, cn_name, gray))

    # ---------------- 手牌切槽 ----------------
    @staticmethod
    def segment_lefts(can: np.ndarray) -> list[int]:
        """返回底部手牌每张牌左边界的 x 列表（canonical 450x864）。

        原理：每张牌左侧是白底牌名条；在 y=770..830 求水平方向
        “右侧 12 列比左侧 6 列亮多少”的梯度，取满足白条条件的局部峰。
        """
        if can is None or can.size == 0:
            return []
        if can.shape[1] != 450 or can.shape[0] != 864:
            can = cv2.resize(can, (450, 864), interpolation=cv2.INTER_AREA)
        x1 = min(335, can.shape[1])
        band = cv2.cvtColor(can[770:830, 0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
        if band.shape[1] < 20:
            return []
        bright = (band > 115).mean(axis=0)
        n = band.shape[1]
        score = np.zeros(n, dtype=np.float32)
        for x in range(6, n - 12):
            score[x] = float(band[:, x:x + 12].mean() - band[:, x - 6:x].mean())
        peaks: list[int] = []
        max_x = min(280, n - 14)
        for x in range(6, max_x):
            if score[x] <= 80:
                continue
            if score[x] < score[max(0, x - 3):x + 4].max():
                continue
            if bright[x:x + 14].mean() <= 0.60:
                continue
            if not peaks or x - peaks[-1] >= 26:
                peaks.append(x)
            elif score[x] > score[peaks[-1]]:
                peaks[-1] = x
        # 左侧第一张可能是深色牌（如紫骍）：白底牌名条仍很亮，但底色暗使
        # 梯度分数低于 80；只在没有靠近左边的峰时，用更宽松的梯度补回首位。
        if not peaks or peaks[0] > 16:
            cand = [(float(score[x]), x) for x in range(6, 16)
                    if bright[x:x + 14].mean() > 0.75 and score[x] >= 35]
            if cand:
                peaks.insert(0, max(cand)[1])
        return peaks

    # ---------------- 牌名匹配 ----------------
    def _match_card(self, gray: np.ndarray, left: int) -> tuple[str, str, float, float, int]:
        x0 = max(0, left - 5)
        x1 = min(gray.shape[1], x0 + 38)
        sub = gray[self.SEARCH_Y0:self.SEARCH_Y1, x0:x1]
        if sub.size == 0:
            return "unknown", "未知", 0.0, 0.0, 0
        results: list[tuple[float, str, str, int]] = []
        for key, cn_name, tmpl in self._templates:
            if sub.shape[0] < tmpl.shape[0] or sub.shape[1] < tmpl.shape[1]:
                continue
            res = cv2.matchTemplate(sub, tmpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, ml = cv2.minMaxLoc(res)
            results.append((float(mx), key, cn_name, int(ml[1])))
        if not results:
            return "unknown", "未知", 0.0, 0.0, 0
        results.sort(key=lambda t: t[0], reverse=True)
        best = results[0]
        second_score = results[1][0] if len(results) > 1 else 0.0
        margin = best[0] - second_score
        if best[0] < self.MATCH_THRESH or margin < self.MARGIN_THRESH:
            return "unknown", "未知", round(best[0], 3), round(margin, 3), best[3]
        return best[1], best[2], round(best[0], 3), round(margin, 3), best[3]

    def read_hand(self, can: np.ndarray) -> list[HandCard]:
        if can is None or can.size == 0:
            return []
        if can.shape[1] != 450 or can.shape[0] != 864:
            can = cv2.resize(can, (450, 864), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        cards: list[HandCard] = []
        for i, left in enumerate(self.segment_lefts(can)):
            key, cn_name, score, margin, y_off = self._match_card(gray, left)
            cards.append(HandCard(
                index=i,
                left=int(left),
                click_point=(int(left) + 14, 786),
                name=cn_name,
                key=key,
                score=score,
                margin=margin,
                y_offset=y_off,
                raised=(y_off <= 30),
                category=CARD_CATEGORY.get(cn_name, "unknown"),
            ))
        return cards
