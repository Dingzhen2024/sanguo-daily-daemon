# -*- coding: utf-8 -*-
"""演武对局画面感知：提示栏 OCR、按钮状态、座位敌友、中央弹窗、终局页。

全部输入 canonical 450x864 BGR 帧；纯离线，不直接操作键鼠。
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
from typing import Optional

import cv2
import numpy as np

from .arena_hand import ArenaHandReader, HandCard, DEFAULT_ARENA_TEMPLATES_DIR
from .arena_prompt import PromptKind, parse_prompt
from .vision import read_image, to_canonical

# 只有战斗内才会出现的提示类型；用于顶栏被弹窗遮挡时兜底判定战斗页
BATTLE_PROMPT_KINDS = {
    PromptKind.OWN_IDLE, PromptKind.SELECT_TARGET, PromptKind.RESPOND_CARD,
    PromptKind.WUXIE, PromptKind.DISCARD, PromptKind.DISCARD_CONFIRM,
    PromptKind.WUMOU, PromptKind.OPTIONAL_QINGUO, PromptKind.OPTIONAL_SKILL,
}

# ROI 均按 canonical 450x864 标定（来自 play_0101_171316_演武 录制帧）
PROMPT_ROI = (30, 596, 390, 60)      # x,y,w,h
LEFT_BTN_ROI = (100, 548, 128, 52)
RIGHT_BTN_ROI = (226, 548, 128, 52)
LEFT_BTN_CENTER = (166, 575)
RIGHT_BTN_CENTER = (291, 575)

# 座位固定布局：slot -> 卡牌区域、徽章 ROI、目标点击点、默认关系
ACTOR_SLOTS = {
    "top": {
        "rect": (155, 118, 135, 200),
        "badge_roi": (250, 116, 42, 40),
        "center": (222, 230),
        "expected": "enemy",
    },
    "right": {
        "rect": (312, 330, 133, 190),
        "badge_roi": (408, 333, 42, 42),
        "center": (368, 438),
        "expected": "enemy",
    },
    "left": {
        "rect": (6, 330, 130, 190),
        "badge_roi": (96, 333, 42, 42),
        "center": (66, 430),
        "expected": "ally",
    },
    "self": {
        "rect": (318, 624, 130, 222),
        "badge_roi": (410, 668, 42, 40),
        "center": (384, 730),
        "expected": "self",
    },
}

# 模板文件名 → (label, 适用侧/说明)
BTN_TEMPLATES = {
    "btn_confirm_gold": ("确定", "gold"),
    "btn_confirm_grey": ("确定", "grey"),
    "btn_cancel_blue": ("取消", "blue"),
    "btn_end_turn_blue": ("结束出牌", "blue"),
    "btn_discard_mark": ("弃置标记", "blue"),
    "btn_lose_hp": ("失去体力", "blue"),
}

# 卡牌外围选中高亮框（金黄色）占比阈值：未选中约 0，选中约 0.09~0.44
TARGET_BORDER_YELLOW_THRESH = 0.06

# 角色卡左上角竖排武将名条裁剪框（canonical，来自 play_0101_171316_演武 录制帧）
ACTOR_NAME_ROIS = {
    "top": (154, 116, 32, 150),
    "right": (311, 328, 32, 140),
    "left": (8, 330, 32, 140),
    "self": (328, 630, 32, 150),
}


@dataclasses.dataclass
class ButtonView:
    left_label: str = ""
    right_label: str = ""
    left_color: str = ""      # gold / blue / grey / ""
    right_color: str = ""
    left_center: tuple[int, int] = LEFT_BTN_CENTER
    right_center: tuple[int, int] = RIGHT_BTN_CENTER
    left_score: float = 0.0
    right_score: float = 0.0

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class ActorView:
    slot: str
    relation: str             # enemy / ally / self / none / unknown
    present: bool = False
    badge: str = ""           # red / blue / ""
    red_ratio: float = 0.0
    blue_ratio: float = 0.0
    center: tuple[int, int] = (0, 0)
    dead: Optional[bool] = None
    hp: Optional[int] = None          # 仅队友槽读取：剩余血量（实心血珠数）
    hand_count: Optional[int] = None  # 仅队友槽读取：手牌数（卡框左下菱形数字）
    yellow_ratio: float = 0.0         # 卡牌外围金黄色高亮边框占比（选中目标时出现）
    selected: bool = False            # 是否被选为目标（金色边框）

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class ModalView:
    detected: bool = False
    card_centers: list[tuple[int, int]] = dataclasses.field(default_factory=list)
    mean_brightness: float = 0.0

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class ArenaFrame:
    page: str = "unknown"     # battle / victory / clear / unknown
    prompt_text: str = ""
    prompt_score: float = 0.0
    prompt_digest: str = ""
    buttons: ButtonView = dataclasses.field(default_factory=ButtonView)
    actors: dict[str, ActorView] = dataclasses.field(default_factory=dict)
    hand: list[HandCard] = dataclasses.field(default_factory=list)
    modal: ModalView = dataclasses.field(default_factory=ModalView)
    names: dict[str, str] = dataclasses.field(default_factory=dict)  # 座位→武将名（每场OCR一次）

    def to_dict(self) -> dict:
        return {
            "page": self.page,
            "prompt_text": self.prompt_text,
            "prompt_score": self.prompt_score,
            "prompt_digest": self.prompt_digest,
            "buttons": self.buttons.to_dict(),
            "actors": {k: v.to_dict() for k, v in self.actors.items()},
            "hand": [c.to_dict() for c in self.hand],
            "modal": self.modal.to_dict(),
            "names": dict(self.names),
        }


class ArenaVision:
    def __init__(self, templates_dir: str = DEFAULT_ARENA_TEMPLATES_DIR):
        self.templates_dir = templates_dir
        self.hand_reader = ArenaHandReader(templates_dir)
        self._templates: dict[str, np.ndarray] = {}
        self._digit_templates: dict[int, np.ndarray] = {}
        self._ocr = None
        self._ocr_failed = False
        self._prompt_cache: dict[str, tuple[str, float]] = {}
        self._names_cache: dict[str, str] = {}
        self._load_page_templates()
        self._load_digit_templates()

    def clear_name_cache(self) -> None:
        """跨关卡/新战斗时清空已读武将名（不同关卡敌将会换）。"""
        self._names_cache.clear()

    def _load_page_templates(self) -> None:
        names = ("page_victory", "page_clear", "battle_header") + tuple(BTN_TEMPLATES.keys())
        for name in names:
            img = read_image(os.path.join(self.templates_dir, name + ".png"))
            if img is not None:
                self._templates[name] = img

    def _load_digit_templates(self) -> None:
        ddir = os.path.join(self.templates_dir, "digits")
        if not os.path.isdir(ddir):
            return
        for fn in sorted(os.listdir(ddir)):
            if fn.startswith("digit_") and fn.endswith(".png"):
                img = read_image(os.path.join(ddir, fn))
                if img is not None:
                    try:
                        self._digit_templates[int(fn[6:-4])] = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                    except ValueError:
                        continue

    def _get_ocr(self):
        if self._ocr is not None:
            return self._ocr
        if self._ocr_failed:
            return None
        try:
            from rapidocr_onnxruntime import RapidOCR
            try:
                # 提示栏是 390x60 的小图：默认 limit_type=min、limit_side_len=736
                # 会把短边放大到 736，整图膨胀成约 4784x736，检测耗时 400ms+。
                # 改成 max 限制长边 960 后不再放大，约 30~75ms，准确率不降。
                self._ocr = RapidOCR(
                    det_model_path=None,
                    det_limit_type="max",
                    det_limit_side_len=960,
                    use_angle_cls=False,
                )
            except TypeError:
                self._ocr = RapidOCR()
        except Exception:
            self._ocr_failed = True
            return None
        return self._ocr

    # ---------------- 提示栏 OCR ----------------
    @staticmethod
    def prompt_digest(can: np.ndarray) -> str:
        x, y, w, h = PROMPT_ROI
        crop = can[y:y + h, x:x + w]
        small = cv2.resize(crop, (64, 12), interpolation=cv2.INTER_AREA)
        return hashlib.md5(small.tobytes()).hexdigest()[:12]

    def read_prompt(self, can: np.ndarray, digest: Optional[str] = None) -> tuple[str, float]:
        # 每步一个 OCR：同一提示栏画面（digest 相同）只 OCR 一次，后续步骤复用结果。
        if digest is None:
            digest = self.prompt_digest(can)
        cached = self._prompt_cache.get(digest)
        if cached is not None:
            return cached
        ocr = self._get_ocr()
        if ocr is None:
            return "", 0.0
        x, y, w, h = PROMPT_ROI
        crop = can[y:y + h, x:x + w]
        if crop.size == 0:
            return "", 0.0
        up = cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        try:
            res, _ = ocr(up)
        except Exception:
            return "", 0.0
        items = []
        for r in (res or []):
            try:
                box = r[0]
                txt = str(r[1]).strip()
                sc = float(r[2])
            except Exception:
                continue
            if not txt or sc < 0.30:
                continue
            ys = [p[1] for p in box]
            xs = [p[0] for p in box]
            items.append((min(ys), min(xs), txt, sc))
        if not items:
            text, score = "", 0.0
        else:
            items.sort(key=lambda t: (round(t[0] / 30.0), t[1]))
            text = "".join(it[2] for it in items)
            score = min(it[3] for it in items)
        out = (text, round(score, 3))
        if len(self._prompt_cache) >= 256:
            self._prompt_cache.clear()
        self._prompt_cache[digest] = out
        return out

    # ---------------- 按钮 ----------------
    @staticmethod
    def _color_ratios(patch: np.ndarray) -> tuple[float, float]:
        if patch.size == 0:
            return 0.0, 0.0
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        gold = ((h >= 12) & (h <= 38) & (s > 50) & (v > 110)).mean()
        blue = ((h >= 88) & (h <= 125) & (s > 35) & (v > 70)).mean()
        return float(gold), float(blue)

    def _match_button(self, can: np.ndarray, roi: tuple[int, int, int, int]) -> tuple[str, str, float, str]:
        """返回 (label, color, score, side_expected)。"""
        x, y, w, h = roi
        sub_bgr = can[y:y + h, x:x + w]
        if sub_bgr.size == 0:
            return "", "", 0.0, ""
        gray = cv2.cvtColor(sub_bgr, cv2.COLOR_BGR2GRAY)
        inner = sub_bgr[8:h - 8, 8:w - 8]
        gold_r, blue_r = self._color_ratios(inner)
        if gold_r > 0.10 and gold_r >= blue_r:
            color = "gold"
        elif blue_r > 0.08:
            color = "blue"
        else:
            color = "grey"
        best = ("", color, -1.0, "")
        for tname, (label, tcolor) in BTN_TEMPLATES.items():
            tmpl_bgr = self._templates.get(tname)
            if tmpl_bgr is None:
                continue
            tmpl = cv2.cvtColor(tmpl_bgr, cv2.COLOR_BGR2GRAY)
            if gray.shape[0] < tmpl.shape[0] or gray.shape[1] < tmpl.shape[1]:
                continue
            res = cv2.matchTemplate(gray, tmpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, _ = cv2.minMaxLoc(res)
            # 颜色状态与模板状态大类一致时给一点加权，避免金/灰同字模板互抢
            bonus = 0.06 if (tcolor == color or (tcolor == "blue" and color == "blue")) else 0.0
            sc = float(mx) + bonus
            if sc > best[2]:
                best = (label, color, float(mx), tname)
        label = best[0] if best[2] >= 0.50 else ""
        return label, color, round(best[2], 3) if best[2] >= 0 else 0.0, best[3]

    def read_buttons(self, can: np.ndarray) -> ButtonView:
        ll, lc, ls, _ = self._match_button(can, LEFT_BTN_ROI)
        rl, rc, rs, _ = self._match_button(can, RIGHT_BTN_ROI)
        return ButtonView(
            left_label=ll, right_label=rl, left_color=lc, right_color=rc,
            left_center=LEFT_BTN_CENTER, right_center=RIGHT_BTN_CENTER,
            left_score=ls, right_score=rs,
        )

    # ---------------- 座位与敌友 ----------------
    @staticmethod
    def _slot_target_border(can: np.ndarray, slot: str) -> float:
        """卡牌外围一圈金黄色高亮边框占比，用来判断该角色是否被选为目标。"""
        x, y, w, h = ACTOR_SLOTS[slot]["rect"]
        ex, band = 8, 7
        H, W = can.shape[:2]
        x0, y0 = max(0, x - ex), max(0, y - ex)
        x1, y1 = min(W, x + w + ex), min(H, y + h + ex)
        roi = can[y0:y1, x0:x1]
        if roi.size == 0:
            return 0.0
        mask = np.zeros(roi.shape[:2], dtype=bool)
        tx, ty = x - x0, y - y0
        mask[max(0, ty - band):ty + band, :] = True
        mask[ty + h - band:ty + h + band, :] = True
        mask[:, max(0, tx - band):tx + band] = True
        mask[:, tx + w - band:tx + w + band] = True
        if not mask.any():
            return 0.0
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        hh, ss, vv = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        yellow = (hh >= 12) & (hh <= 38) & (ss > 80) & (vv > 140) & mask
        return float(yellow.sum() / mask.sum())

    @classmethod
    def _slot_badge(cls, can: np.ndarray, slot: str) -> ActorView:
        info = ACTOR_SLOTS[slot]
        x, y, w, h = info["badge_roi"]
        patch = can[y:y + h, x:x + w]
        present = False
        rel = "none"
        badge = ""
        red_r = blue_r = 0.0
        if patch.size:
            hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
            hh, ss, vv = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
            red = (((hh <= 8) | (hh >= 172)) & (ss > 110) & (vv > 110)).mean()
            blue = ((hh >= 95) & (hh <= 115) & (ss > 80) & (vv > 80)).mean()
            red_r, blue_r = float(red), float(blue)
            expected = info["expected"]
            if expected in ("self", "ally") and blue_r > 0.10:
                # 己方/队友槽固定关系，避免槽内红色血条/装饰像素干扰
                present, badge, rel = True, "blue", expected
            elif red_r > 0.12 and red_r >= blue_r:
                present, badge, rel = True, "red", "enemy"
            elif blue_r > 0.10:
                present, badge = True, "blue"
                rel = expected
        yellow_r = cls._slot_target_border(can, slot)
        return ActorView(
            slot=slot, relation=rel if present else "none", present=present,
            badge=badge, red_ratio=round(red_r, 3), blue_ratio=round(blue_r, 3),
            center=info["center"],
            yellow_ratio=round(yellow_r, 3),
            selected=bool(present and yellow_r >= TARGET_BORDER_YELLOW_THRESH),
        )

    def read_ally_hp(self, can: np.ndarray) -> Optional[int]:
        """队友（左下槽）剩余血量：数卡框左侧竖直排列的实心血珠。

        满血为绿色，受伤后剩余珠子变橙/红；阵亡空珠为暗色/底色。
        弹窗暗色遮罩下颜色过暗无法判断，返回 None（策略层按未知保守处理）。
        """
        roi = can[420:495, 14:38]
        if roi.size == 0:
            return None
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        if int(v.max()) < 110:
            return None  # 暗色遮罩，无法可靠辨色
        mask = ((s > 80) & (v > 150)
                & ((h <= 40) | ((h >= 48) & (h <= 90)) | (h >= 170)))
        count = 0
        for cy in (430, 443, 456, 469, 482):
            patch = mask[cy - 420 - 5:cy - 420 + 6, :]
            if float(patch.mean()) > 0.18:
                count += 1
        # 存活队友血量至少为 1；0 颗可辨说明被遮罩压暗或颜色异常，按未知处理
        return count if count > 0 else None

    def read_ally_hand_count(self, can: np.ndarray) -> Optional[int]:
        """队友（左下槽）手牌数：卡框左下角蓝菱形里的白色数字模板匹配。

        当前模板覆盖 0-5（录制里出现过的全部取值）；匹配不自信返回 None。
        """
        if not self._digit_templates:
            return None
        gray = cv2.cvtColor(can[489:513, 14:38], cv2.COLOR_BGR2GRAY)
        scores: list[tuple[float, int]] = []
        for digit, tmpl in self._digit_templates.items():
            if gray.shape[0] < tmpl.shape[0] or gray.shape[1] < tmpl.shape[1]:
                continue
            res = cv2.matchTemplate(gray, tmpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, _ = cv2.minMaxLoc(res)
            scores.append((float(mx), digit))
        if not scores:
            return None
        scores.sort(reverse=True)
        best_score, best_digit = scores[0]
        second = scores[1][0] if len(scores) > 1 else 0.0
        if best_score < 0.80 or (best_score - second) < 0.05:
            return None
        return best_digit

    def read_actors(self, can: np.ndarray, check_dead: bool = False) -> dict[str, ActorView]:
        actors: dict[str, ActorView] = {}
        for slot in ACTOR_SLOTS:
            a = self._slot_badge(can, slot)
            if check_dead and a.present and a.relation == "enemy":
                a.dead = self.read_dead(can, slot)
            if slot == "left" and a.present and a.relation == "ally":
                a.hp = self.read_ally_hp(can)
                a.hand_count = self.read_ally_hand_count(can)
            actors[slot] = a
        return actors

    def read_dead(self, can: np.ndarray, slot: str) -> bool:
        """OCR 识别座位卡面上的“阵亡”印章（只对目标候选按需调用）。"""
        ocr = self._get_ocr()
        if ocr is None:
            return False
        x, y, w, h = ACTOR_SLOTS[slot]["rect"]
        crop = can[y:y + h, x:x + w]
        if crop.size == 0:
            return False
        up = cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        try:
            res, _ = ocr(up)
        except Exception:
            return False
        for r in (res or []):
            try:
                if "阵亡" in str(r[1]) and float(r[2]) >= 0.45:
                    return True
            except Exception:
                continue
        return False

    def alive_enemies(self, can: np.ndarray, actors: dict[str, ActorView]) -> list[ActorView]:
        out = []
        for slot in ("right", "top"):
            a = actors.get(slot)
            if a and a.present and a.relation == "enemy":
                if not self.read_dead(can, slot):
                    out.append(a)
        return out

    # ---------------- 中央弹窗 ----------------
    @staticmethod
    def read_modal(can: np.ndarray, page: str = "battle") -> ModalView:
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        mean_b = float(gray[130:520, 0:450].mean())
        centers: list[tuple[int, int]] = []
        # 中央亮牌行：在 y=210..430 找大块亮色矩形（卡背/明牌）
        band = gray[210:430, 0:450]
        mask = (band > 125).astype(np.uint8) * 255
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            if 45 <= w <= 140 and 70 <= h <= 180 and w * h >= 3200:
                centers.append((x + w // 2, 210 + y + h // 2))
        centers.sort(key=lambda p: p[0])
        # 暗色遮罩 + 中央亮牌区是弹窗的通用视觉特征（不依赖具体弹窗模板）
        detected = bool(page == "battle" and mean_b < 76.0 and len(centers) >= 1)
        return ModalView(detected=detected, card_centers=centers, mean_brightness=round(mean_b, 1))

    # ---------------- 页面识别 ----------------
    def _tmpl_score(self, can: np.ndarray, name: str, roi: Optional[tuple] = None) -> float:
        tmpl = self._templates.get(name)
        if tmpl is None:
            return 0.0
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        t = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY)
        if roi:
            x, y, w, h = roi
            sub = gray[y:y + h, x:x + w]
        else:
            sub = gray
        if sub.shape[0] < t.shape[0] or sub.shape[1] < t.shape[1]:
            return 0.0
        res = cv2.matchTemplate(sub, t, cv2.TM_CCOEFF_NORMED)
        _, mx, _, _ = cv2.minMaxLoc(res)
        return float(mx)

    def detect_page(self, can: np.ndarray, buttons: Optional[ButtonView] = None,
                    modal: Optional[ModalView] = None,
                    hand_count: Optional[int] = None,
                    prompt_text: str = "") -> tuple[str, float]:
        sv = self._tmpl_score(can, "page_victory")
        sc = self._tmpl_score(can, "page_clear")
        sb = self._tmpl_score(can, "battle_header", roi=(60, 35, 340, 80))
        if sv >= max(0.62, sc + 0.05):
            return "victory", round(sv, 3)
        if sc >= 0.62 and sc >= sv:
            return "clear", round(sc, 3)
        if sb >= 0.55:
            # 仅凭顶栏模板会在选将/备战等大厅页误判；必须同时出现战斗证据：
            # 底部手牌、战斗按钮、中央弹窗，或战斗专属提示文本。
            if buttons is None:
                buttons = self.read_buttons(can)
            if modal is None:
                modal = self.read_modal(can, page="battle")
            if hand_count is None:
                hand_count = len(self.hand_reader.segment_lefts(can))
            battle_prompt = False
            if prompt_text:
                battle_prompt = parse_prompt(prompt_text).kind in BATTLE_PROMPT_KINDS
            if (max(buttons.left_score, buttons.right_score) >= 0.75
                    or modal.detected or (hand_count or 0) >= 1 or battle_prompt):
                return "battle", round(sb, 3)
        elif buttons is not None and hand_count is None:
            pass
        return "unknown", round(max(sv, sc, sb), 3)

    # ---------------- 座位武将名（应对武将不固定） ----------------
    def read_actor_names(self, can: np.ndarray,
                         actors: Optional[dict[str, ActorView]] = None) -> dict[str, str]:
        """读取各座位武将名（卡面左上角竖排名字，逆时针旋转后 OCR）。

        名字只在进入新战斗时读一次并缓存；clear_name_cache() 后可重读。
        读不到返回空串，不作为固定武将名的硬编码依据。
        """
        if actors is None:
            actors = self.read_actors(can, check_dead=False)
        ocr = self._get_ocr()
        out: dict[str, str] = {}
        for slot in ("self", "left", "top", "right"):
            # 不依赖徽章 present：被“距离不够”压暗的敌将徽章可能检不出，
            # 但名字仍在卡面上；空座位裁出来 OCR 为空串，不影响。
            if slot not in self._names_cache:
                name = ""
                roi = ACTOR_NAME_ROIS.get(slot)
                if ocr is not None and roi is not None:
                    x, y, w, h = roi
                    crop = can[y:y + h, x:x + w]
                    if crop.size:
                        rot = cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
                        up = cv2.resize(rot, None, fx=3.0, fy=3.0,
                                        interpolation=cv2.INTER_CUBIC)
                        try:
                            res, _ = ocr(up)
                        except Exception:
                            res = None
                        parts = []
                        for r in (res or []):
                            try:
                                txt, sc = str(r[1]).strip(), float(r[2])
                            except Exception:
                                continue
                            if txt and sc >= 0.30:
                                parts.append(txt)
                        name = "".join(parts).replace(" ", "")
                self._names_cache[slot] = name
            out[slot] = self._names_cache.get(slot, "")
        return out

    # ---------------- 整帧感知 ----------------
    def read_frame(self, frame: np.ndarray, *, read_hand: bool = True,
                   check_dead: bool = False, ocr_prompt: bool = True) -> ArenaFrame:
        can = to_canonical(frame)
        buttons = self.read_buttons(can)
        modal_visual = self.read_modal(can, page="battle")
        hand = self.hand_reader.read_hand(can) if read_hand else []
        prompt_text, prompt_score, digest = "", 0.0, ""
        if ocr_prompt:
            digest = self.prompt_digest(can)
            prompt_text, prompt_score = self.read_prompt(can, digest=digest)
        page, _ = self.detect_page(can, buttons=buttons, modal=modal_visual,
                                   hand_count=len(hand), prompt_text=prompt_text)
        if page == "unknown" and prompt_text:
            # 兜底：能读出明确的战斗内提示且场上有手牌，即使顶栏模板被弹窗遮住也算战斗页
            if parse_prompt(prompt_text).kind in BATTLE_PROMPT_KINDS and hand:
                page = "battle"
        if page in ("victory", "clear"):
            modal_visual.detected = False
        actors = self.read_actors(can, check_dead=check_dead)
        names = self.read_actor_names(can, actors) if page == "battle" else {}
        return ArenaFrame(
            page=page, prompt_text=prompt_text, prompt_score=prompt_score,
            prompt_digest=digest, buttons=buttons, actors=actors,
            hand=hand, modal=modal_visual, names=names,
        )
