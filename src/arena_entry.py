# -*- coding: utf-8 -*-
"""演武入口阶段：大厅→沙场演武→练武场→当前关卡→选主将→选起始手牌。

只负责战前页面识别与安全点击建议；不直接操作键鼠。
输入统一为 canonical 450x864 BGR 帧，输出 EntryView / EntryAction。
"""
from __future__ import annotations

import dataclasses
import os
import time
from typing import Optional

import cv2
import numpy as np

from .arena_hand import DEFAULT_ARENA_TEMPLATES_DIR
from .vision import to_canonical

DEFAULT_ENTRY_TEMPLATES_DIR = os.path.join(DEFAULT_ARENA_TEMPLATES_DIR, "entry")

PAGE_LOBBY = "lobby"
PAGE_MENU = "arena_menu"
PAGE_MAP = "arena_map"
PAGE_PICK = "pick_main"
PAGE_STARTER = "starter_hand"
PAGE_VICTORY_NEXT = "victory_next"
PAGE_PICK_DEPUTY = "pick_deputy"
PAGE_PICK_SKILL = "pick_skill"
PAGE_POPUP = "popup_notice"
PAGE_UNKNOWN = "unknown"

# 固定安全点击点（canonical 450x864，来自录制与实机验证）
POINT_MENU_LIANWU = (109, 187)
POINT_MAP_CURRENT_CARD = (223, 552)
POINT_PICK_CONFIRM = (231, 805)
# 主将/副将都不固定：不按某个武将模板点，改为点固定可用的免费卡位。
# 主将默认点武将网格左上第一张（当前录制帧为界甄姬）；副将默认点上方三个免费卡位中间那张。
POINT_PICK_CARD_DEFAULT = (57, 447)
POINT_STARTER_STACK = (117, 400)
POINT_STARTER_GIVE_FALLBACK = (207, 570)
POINT_VICTORY_NEXT_LEVEL = (229, 814)
POINT_PICK_DEPUTY_CONFIRM = (231, 644)
POINT_PICK_DEPUTY_CARD_DEFAULT = (220, 302)

# 金/灰按钮颜色检测 ROI
PICK_CONFIRM_ROI = (150, 790, 150, 55)
PICK_DEPUTY_CONFIRM_ROI = (150, 620, 170, 55)
STARTER_GIVE_ROI = (155, 550, 120, 40)
GOLD_RATIO_THRESHOLD = 0.25


@dataclasses.dataclass
class EntryView:
    page: str = PAGE_UNKNOWN
    point: Optional[tuple[int, int]] = None
    reason: str = ""
    selected: bool = False          # pick_main/pick_deputy：已选中（确定按钮变金）
    give_gold: bool = False         # starter_hand：给主将按钮变金（手牌已选）
    slot_ready: bool = False        # pick_skill：技能已选中，可点亮的技能槽
    scores: dict = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class EntryAction:
    kind: str                       # click / wait
    point: Optional[tuple[int, int]] = None
    reason: str = ""
    page: str = PAGE_UNKNOWN
    semantic: str = ""

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


def _gold_ratio(can: np.ndarray, roi: tuple[int, int, int, int]) -> float:
    x, y, w, h = roi
    patch = can[y:y + h, x:x + w]
    if patch.size == 0:
        return 0.0
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    hh, ss, vv = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    gold = (hh >= 12) & (hh <= 38) & (ss > 50) & (vv > 110)
    return float(gold.mean())


class ArenaEntry:
    """入口页面模板识别。"""

    def __init__(self, templates_dir: str = DEFAULT_ENTRY_TEMPLATES_DIR,
                 root_templates_dir: Optional[str] = None) -> None:
        self.templates_dir = templates_dir
        self.root_templates_dir = root_templates_dir or os.path.dirname(
            os.path.dirname(os.path.abspath(templates_dir)))
        self._t: dict[str, np.ndarray] = {}
        self._load()

    def _load_gray(self, path: str) -> Optional[np.ndarray]:
        from .vision import read_image
        img = read_image(path)
        if img is None:
            return None
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    def _load(self) -> None:
        for name in ("lobby_arena", "menu_lianwu", "title_shatang", "map_bottom",
                     "pick_title", "pick_confirm", "starter_title",
                     "give_main", "pick_deputy_title",
                     "skill_title", "skill_qinguo", "skill_mengjin", "skill_plus"):
            t = self._load_gray(os.path.join(self.templates_dir, name + ".png"))
            if t is not None:
                self._t[name] = t
        # 胜利页与「下一关」模板复用 templates/arena 下已有文件
        arena_dir = os.path.dirname(os.path.abspath(self.templates_dir))
        for name, fn in (("page_victory", "page_victory.png"),
                         ("btn_next_level", "btn_next_level.png")):
            t = self._load_gray(os.path.join(arena_dir, fn))
            if t is not None:
                self._t[name] = t
        # 复用现有重要通知模板（标题文字 + 白 X）
        for name, fn in (("notice_title_text", "notice_title_text.png"),
                         ("popup_close_x", "popup_close_x.png")):
            t = self._load_gray(os.path.join(self.root_templates_dir, fn))
            if t is not None:
                self._t[name] = t

    @staticmethod
    def _match(gray: np.ndarray, tmpl: np.ndarray,
               roi: Optional[tuple[int, int, int, int]] = None) -> tuple[float, tuple[int, int]]:
        if tmpl is None or gray.size == 0:
            return 0.0, (0, 0)
        ox, oy = 0, 0
        sub = gray
        if roi is not None:
            x, y, w, h = roi
            x = max(0, int(x)); y = max(0, int(y))
            w = min(int(w), gray.shape[1] - x)
            h = min(int(h), gray.shape[0] - y)
            if w < tmpl.shape[1] or h < tmpl.shape[0]:
                return 0.0, (0, 0)
            sub = gray[y:y + h, x:x + w]
            ox, oy = x, y
        res = cv2.matchTemplate(sub, tmpl, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        _, mx, _, loc = cv2.minMaxLoc(res)
        return float(mx), (int(loc[0]) + ox, int(loc[1]) + oy)

    @staticmethod
    def _match_peaks(gray: np.ndarray, tmpl: np.ndarray,
                     roi: tuple[int, int, int, int], threshold: float,
                     max_peaks: int = 8, suppress_radius: int = 22
                     ) -> list[tuple[float, tuple[int, int]]]:
        """返回 ROI 内所有超过阈值的局部峰（用于同一行多个「+」技能槽）。"""
        x, y, w, h = roi
        x = max(0, int(x)); y = max(0, int(y))
        w = min(int(w), gray.shape[1] - x)
        h = min(int(h), gray.shape[0] - y)
        if w < tmpl.shape[1] or h < tmpl.shape[0]:
            return []
        sub = gray[y:y + h, x:x + w]
        res = cv2.matchTemplate(sub, tmpl, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        peaks: list[tuple[float, tuple[int, int]]] = []
        for _ in range(max_peaks):
            _, mx, _, loc = cv2.minMaxLoc(res)
            if mx < threshold:
                break
            peaks.append((float(mx), (int(loc[0]) + x, int(loc[1]) + y)))
            cv2.circle(res, (int(loc[0]), int(loc[1])), suppress_radius, 0.0, -1)
        return peaks

    def classify(self, frame: np.ndarray) -> EntryView:
        can = to_canonical(frame) if frame.shape[:2] != (864, 450) else frame
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        scores: dict[str, float] = {}

        # 1) 重要通知弹窗：只点右上角白 X（绝不点迁移码/复制）
        if "notice_title_text" in self._t and "popup_close_x" in self._t:
            t_title = self._t["notice_title_text"]
            t_x = self._t["popup_close_x"]
            ts, tl = self._match(gray, t_title, (0, 80, 450, 420))
            scores["notice_title"] = round(ts, 3)
            if ts >= 0.85:
                tcx = tl[0] + t_title.shape[1] / 2.0
                tcy = tl[1] + t_title.shape[0] / 2.0
                rx = int(round(tcx + 140))
                ry = int(round(tcy - 22))
                xs, xl = self._match(gray, t_x, (rx, ry, 95, 44))
                scores["popup_close_x"] = round(xs, 3)
                if xs >= 0.80:
                    px = int(round(xl[0] + t_x.shape[1] / 2.0))
                    py = int(round(xl[1] + t_x.shape[0] / 2.0))
                    return EntryView(page=PAGE_POPUP, point=(px, py),
                                     reason="重要通知：关闭右上角X", scores=scores)

        # 2) 大厅「演武」按钮
        if "lobby_arena" in self._t:
            sc, loc = self._match(gray, self._t["lobby_arena"])
            scores["lobby_arena"] = round(sc, 3)
            if sc >= 0.78:
                th, tw = self._t["lobby_arena"].shape[:2]
                pt = (int(round(loc[0] + tw / 2.0)), int(round(loc[1] + th / 2.0)))
                return EntryView(page=PAGE_LOBBY, point=pt,
                                 reason="大厅：点击演武", scores=scores)

        # 3) 沙场演武菜单「练武场」
        if "menu_lianwu" in self._t:
            sc, loc = self._match(gray, self._t["menu_lianwu"])
            scores["menu_lianwu"] = round(sc, 3)
            if sc >= 0.75:
                return EntryView(page=PAGE_MENU, point=POINT_MENU_LIANWU,
                                 reason="沙场演武：点击练武场", scores=scores)

        # 4) 练武场关卡地图：左上「沙场演武」标题 + 右下角「战场/我的」标志
        if "title_shatang" in self._t and "map_bottom" in self._t:
            ts, _ = self._match(gray, self._t["title_shatang"])
            ms, _ = self._match(gray, self._t["map_bottom"])
            scores["title_shatang"] = round(ts, 3)
            scores["map_bottom"] = round(ms, 3)
            # 正常地图用「标题+右下角图标」；技能装配成功后的过渡地图可能
            # 顶部标题被裁掉/滚走，此时右下角图标分数接近 1.0（副将页仅约0.84）。
            if (ts >= 0.80 and ms >= 0.75) or ms >= 0.90:
                return EntryView(page=PAGE_MAP, point=POINT_MAP_CURRENT_CARD,
                                 reason="关卡地图：点击当前关卡卡片", scores=scores)

        # 5) 选传说技能：未选技能时点亮起的「+」技能槽；否则点勤国/猛进行
        if "skill_title" in self._t:
            ts, _ = self._match(gray, self._t["skill_title"])
            scores["skill_title"] = round(ts, 3)
            if ts >= 0.85:
                if "skill_plus" in self._t:
                    peaks = self._match_peaks(gray, self._t["skill_plus"],
                                              (140, 580, 240, 68), 0.85)
                    scores["skill_plus"] = round(peaks[0][0], 3) if peaks else 0.0
                    if peaks:
                        # 同一行可能有多个可用槽，选最左边一个（与录制点击一致）
                        best = sorted(peaks, key=lambda p: (p[1][0], p[1][1]))[0]
                        th, tw = self._t["skill_plus"].shape[:2]
                        px = int(round(best[1][0] + tw / 2.0))
                        py = int(round(best[1][1] + th / 2.0))
                        return EntryView(page=PAGE_PICK_SKILL, point=(px, py),
                                         reason="选技能：点击可用技能槽", slot_ready=True,
                                         scores=scores)
                best_name = ""
                best_sc = 0.0
                best_loc = (0, 0)
                best_tmpl = None
                for name, label in (("skill_qinguo", "勤国"), ("skill_mengjin", "猛进")):
                    if name not in self._t:
                        continue
                    sc, loc = self._match(gray, self._t[name])
                    scores[name] = round(sc, 3)
                    if sc > best_sc:
                        best_name, best_sc, best_loc = label, sc, loc
                        best_tmpl = self._t[name]
                if best_tmpl is not None and best_sc >= 0.92:
                    th, tw = best_tmpl.shape[:2]
                    cy = best_loc[1] + th / 2.0
                    pt = (48, int(round(cy + 20)))
                    return EntryView(page=PAGE_PICK_SKILL, point=pt,
                                     reason=f"选技能：点击{best_name}", slot_ready=False,
                                     scores=scores)
                return EntryView(page=PAGE_PICK_SKILL, point=None,
                                 reason="选技能：未找到勤国/猛进或技能槽",
                                 slot_ready=False, scores=scores)

        # 6) 选副将（第2关后）：不固定某个副将，点上方免费卡位，确认选择变金后点确认
        if "pick_deputy_title" in self._t:
            sc, _ = self._match(gray, self._t["pick_deputy_title"])
            scores["pick_deputy_title"] = round(sc, 3)
            if sc >= 0.90:
                gold = _gold_ratio(can, PICK_DEPUTY_CONFIRM_ROI)
                scores["pick_deputy_confirm_gold"] = round(gold, 3)
                if gold > GOLD_RATIO_THRESHOLD:
                    return EntryView(page=PAGE_PICK_DEPUTY, point=POINT_PICK_DEPUTY_CONFIRM,
                                     reason="选副将：已选中副将，点击确认选择",
                                     selected=True, scores=scores)
                return EntryView(page=PAGE_PICK_DEPUTY, point=POINT_PICK_DEPUTY_CARD_DEFAULT,
                                 reason="选副将：点击上方免费副将卡位",
                                 selected=False, scores=scores)

        # 6) 选主将：不固定某个主将，点默认免费卡位，确定选择变金后点确定
        #    注意“主武将/副武将”标题文字高度相似：主/副模板都要求 >=0.90，
        #    且副将分支必须先判，避免把副将页误判成主将页。
        if "pick_title" in self._t:
            sc, _ = self._match(gray, self._t["pick_title"])
            scores["pick_title"] = round(sc, 3)
            if sc >= 0.90:
                gold = _gold_ratio(can, PICK_CONFIRM_ROI)
                scores["pick_confirm_gold"] = round(gold, 3)
                if gold > GOLD_RATIO_THRESHOLD:
                    if "pick_confirm" in self._t:
                        cs, _ = self._match(gray, self._t["pick_confirm"])
                        scores["pick_confirm"] = round(cs, 3)
                    return EntryView(page=PAGE_PICK, point=POINT_PICK_CONFIRM,
                                     reason="选主将：已选中主将，点击确定选择",
                                     selected=True, scores=scores)
                return EntryView(page=PAGE_PICK, point=POINT_PICK_CARD_DEFAULT,
                                 reason="选主将：点击默认武将卡位",
                                 selected=False, scores=scores)

        # 7) 选起始手牌：未选时点左侧牌堆，给主将变金后点给主将
        if "starter_title" in self._t:
            sc, _ = self._match(gray, self._t["starter_title"])
            scores["starter_title"] = round(sc, 3)
            if sc >= 0.75:
                gold = _gold_ratio(can, STARTER_GIVE_ROI)
                scores["starter_give_gold"] = round(gold, 3)
                if gold > GOLD_RATIO_THRESHOLD:
                    pt = POINT_STARTER_GIVE_FALLBACK
                    if "give_main" in self._t:
                        gs, gloc = self._match(gray, self._t["give_main"], (155, 548, 140, 48))
                        scores["give_main"] = round(gs, 3)
                        if gs >= 0.60:
                            th, tw = self._t["give_main"].shape[:2]
                            pt = (int(round(gloc[0] + tw / 2.0)),
                                  int(round(gloc[1] + th / 2.0)))
                    return EntryView(page=PAGE_STARTER, point=pt,
                                     reason="起始手牌：已选牌，点击给主将",
                                     give_gold=True, scores=scores)
                return EntryView(page=PAGE_STARTER, point=POINT_STARTER_STACK,
                                 reason="起始手牌：点击左侧牌堆", give_gold=False,
                                 scores=scores)

        # 8) 胜利页：识别「胜利」+ 底部「下一关」按钮，用于继续选副将
        if "page_victory" in self._t and "btn_next_level" in self._t:
            vs, _ = self._match(gray, self._t["page_victory"])
            ns, _ = self._match(gray, self._t["btn_next_level"], (140, 790, 180, 70))
            scores["page_victory"] = round(vs, 3)
            scores["btn_next_level"] = round(ns, 3)
            if vs >= 0.62 and ns >= 0.80:
                return EntryView(page=PAGE_VICTORY_NEXT, point=POINT_VICTORY_NEXT_LEVEL,
                                 reason="胜利结算：点击下一关", scores=scores)

        return EntryView(page=PAGE_UNKNOWN, reason="入口未识别页面", scores=scores)


class ArenaEntryPolicy:
    """入口点击节奏：同页同动作在 settle 时间内只点一次，等待画面变化。"""

    def __init__(self, settle_s: float = 1.2) -> None:
        self.settle_s = settle_s
        self._last_semantic = ""
        self._last_page = ""
        self._last_time = 0.0

    def decide(self, view: EntryView, now: Optional[float] = None) -> EntryAction:
        t = time.monotonic() if now is None else float(now)
        if view.page == PAGE_UNKNOWN:
            return EntryAction("wait", None, view.reason, view.page, "")
        if view.point is None:
            return EntryAction("wait", None, view.reason, view.page, "")

        if view.page == PAGE_PICK:
            semantic = "pick_confirm" if view.selected else "pick_card"
        elif view.page == PAGE_PICK_DEPUTY:
            semantic = "deputy_confirm" if view.selected else "deputy_card"
        elif view.page == PAGE_PICK_SKILL:
            semantic = "skill_slot" if view.slot_ready else "skill_row"
        elif view.page == PAGE_STARTER:
            semantic = "starter_give" if view.give_gold else "starter_stack"
        elif view.page == PAGE_VICTORY_NEXT:
            semantic = "victory_next"
        elif view.page == PAGE_POPUP:
            semantic = "popup_close"
        elif view.page == PAGE_LOBBY:
            semantic = "lobby_arena"
        elif view.page == PAGE_MENU:
            semantic = "menu_lianwu"
        elif view.page == PAGE_MAP:
            semantic = "map_card"
        else:
            semantic = view.page

        if (semantic == self._last_semantic and view.page == self._last_page
                and (t - self._last_time) < self.settle_s):
            return EntryAction("wait", view.point, f"等待页面变化({view.reason})",
                               view.page, semantic)
        self._last_semantic = semantic
        self._last_page = view.page
        self._last_time = t
        return EntryAction("click", view.point, view.reason, view.page, semantic)
