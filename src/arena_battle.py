# -*- coding: utf-8 -*-
"""演武对局决策层：根据 ArenaFrame 输出一次点击动作（不直接操作键鼠）。

设计：感知层每帧重建 ArenaFrame，ArenaPolicy 只保存极少量跨帧状态
（弃牌/应牌已选卡、选目标阶段、本回合已用杀、装备诸葛连弩等），
每一步只产生一个 Action，由执行层点击后重新感知再决策。
"""
from __future__ import annotations

import dataclasses
from typing import Optional

from .arena_hand import HandCard
from .arena_prompt import (
    PromptInfo, PromptKind, classify_target_name, parse_prompt, trick_nature,
)

# 出牌阶段优先级（从高到低；每组内部取最左边一张）
PLAY_RULE_ORDER = (
    "无中生有", "装备", "顺手牵羊", "过河拆桥", "乐不思蜀",
    "决斗", "杀", "南蛮入侵", "五谷丰登",
)

EQUIP_KEYS = {
    "zhangba", "jueying", "qinggang", "liannu",
    "hanbing", "renwang", "bagua", "chitu", "zixing", "zhuque", "qinglong",
}
EQUIP_NAMES = {
    "丈八蛇矛", "绝影", "青釭剑", "诸葛连弩", "雌雄双股剑", "寒冰剑", "仁王盾",
    "八卦阵", "的卢", "爪黄飞电", "赤兔", "紫骍", "朱雀羽扇", "青龙偃月刀",
}
SHA_NAMES = {"杀", "火杀", "雷杀"}
SHA_KEYS = {"sha", "huosha", "leisha"}

# 弃牌保留价值（越低越先弃）
KEEP_VALUE = {
    "桃": 100, "闪": 92, "酒": 88, "无懈可击": 85, "杀": 72, "火杀": 72, "雷杀": 72,
    "诸葛连弩": 60, "青釭剑": 55, "绝影": 50, "丈八蛇矛": 50,
    "青龙偃月刀": 58, "朱雀羽扇": 56, "八卦阵": 58, "仁王盾": 58,
    "赤兔": 50, "紫骍": 50,
    "过河拆桥": 45, "顺手牵羊": 45, "无中生有": 50, "决斗": 42,
    "乐不思蜀": 40, "南蛮入侵": 30, "五谷丰登": 28, "万箭齐发": 34,
    "兵粮寸断": 38, "闪电": 32, "借刀杀人": 40,
    "未知": 20,
}


@dataclasses.dataclass
class Action:
    kind: str                 # click / confirm / cancel / end_turn / modal_pick / terminal_* / wait / stuck
    point: Optional[tuple[int, int]] = None
    card_index: Optional[int] = None
    reason: str = ""

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


class ArenaPolicy:
    """跨帧决策状态。每场战斗 new 一个。"""

    def __init__(self) -> None:
        self.discard_sig = None
        self.discard_selected: set[int] = set()
        self.discard_required = 0
        self.discard_confirm_attempts = 0

        self.respond_sig = None
        self.respond_selected: set[int] = set()

        self.target_stage = 0          # 0=选目标 1=点确定
        self.target_slot: Optional[str] = None
        self.target_tried: set[str] = set()
        self.target_retry_done = False
        self.qinguo_clicks = 0

        self.prev_prompt_kind: Optional[str] = None
        self.sha_used = 0
        self.liannu_equipped = False
        self.equipped: set[str] = set()
        self.skipped_cards: set[str] = set()
        self.turn_card_count = 0

        self.last_action_key = None
        self.repeat_count = 0

    # ---------- 回合切换重置 ----------
    def _on_prompt_kind_change(self, kind: str) -> None:
        prev = self.prev_prompt_kind
        if prev == kind:
            return
        if prev == PromptKind.SELECT_TARGET:
            self.target_stage = 0
            self.target_slot = None
            self.target_tried = set()
            self.target_retry_done = False
        if prev == PromptKind.OPTIONAL_QINGUO:
            self.qinguo_clicks = 0
        if kind == PromptKind.SELECT_TARGET and prev != PromptKind.SELECT_TARGET:
            self.target_stage = 0
            self.target_slot = None
            self.target_tried = set()
            self.target_retry_done = False
        if prev in (PromptKind.DISCARD, PromptKind.DISCARD_CONFIRM) and kind not in (
                PromptKind.DISCARD, PromptKind.DISCARD_CONFIRM):
            self.discard_selected = set()
            self.discard_sig = None
            self.discard_required = 0
            self.discard_confirm_attempts = 0
        if prev == PromptKind.RESPOND_CARD:
            self.respond_selected = set()
            self.respond_sig = None
        if kind == PromptKind.RESPOND_CARD or kind == PromptKind.DISCARD:
            # 进入别人回合/自己弃牌阶段，本回合的杀次数和跳过记录作废
            self.sha_used = 0
            self.skipped_cards = set()
        if kind == PromptKind.OWN_IDLE and prev is None:
            self.sha_used = 0
            self.skipped_cards = set()
        self.prev_prompt_kind = kind

    def decide(self, view) -> Action:
        if view.page == "victory":
            self.prev_prompt_kind = None
            return Action("terminal_victory", reason="胜利结算页")
        if view.page == "clear":
            self.prev_prompt_kind = None
            return Action("terminal_clear", reason="通关页")
        if view.page != "battle":
            return Action("wait", reason=f"非战斗页({view.page})，等待")
        if view.modal.detected:
            self.prev_prompt_kind = None
            centers = view.modal.card_centers
            if centers:
                pt = centers[len(centers) // 2]
                return Action("modal_pick", point=(int(pt[0]), int(pt[1])),
                              reason=f"中央弹窗选牌(共{len(centers)}张亮牌)")
            return Action("wait", reason="检测到弹窗但未找到中央亮牌")

        info = parse_prompt(view.prompt_text)
        self._on_prompt_kind_change(info.kind)
        action = self._decide_inner(view, info)

        # 同一动作连续未生效的保护
        key = (action.kind, action.point, action.card_index, view.prompt_digest)
        if key == self.last_action_key:
            self.repeat_count += 1
        else:
            self.last_action_key = key
            self.repeat_count = 0
        if self.repeat_count >= 2:
            if (action.kind == "click" and action.card_index is not None
                    and info.kind == PromptKind.OWN_IDLE and view.hand):
                idx = action.card_index
                if 0 <= idx < len(view.hand):
                    self.skipped_cards.add(view.hand[idx].key)
                self.repeat_count = 0
                self.last_action_key = None
                return self._decide_inner(view, info)
            if action.kind in ("modal_pick", "confirm", "click"):
                return Action("stuck", point=action.point,
                              reason=f"动作连续{self.repeat_count + 1}次未生效({action.reason})")
        return action

    # ---------- 主分支 ----------
    def _decide_inner(self, view, info: PromptInfo) -> Action:
        b = view.buttons
        if info.kind == PromptKind.OWN_IDLE:
            return self._decide_play(view)

        if info.kind == PromptKind.WUMOU:
            if b.left_color == "blue" or "弃置" in b.left_label:
                return Action("confirm", point=b.left_center, reason="无谋：弃置暴怒标记")
            if b.right_color == "blue" and "失去" in b.right_label:
                return Action("cancel", point=b.right_center, reason="无谋：无标记可弃则失去体力")
            return Action("wait", reason="无谋二选一按钮未识别")

        if info.kind == PromptKind.WUXIE:
            return self._decide_wuxie(view, info)

        if info.kind == PromptKind.SELECT_TARGET:
            return self._decide_select_target(view)

        if info.kind == PromptKind.RESPOND_CARD:
            return self._decide_respond(view, info)

        if info.kind == PromptKind.DISCARD:
            return self._decide_discard(view, info)

        if info.kind == PromptKind.DISCARD_CONFIRM:
            return self._decide_discard_confirm(view)

        if info.kind == PromptKind.OPTIONAL_QINGUO:
            return self._decide_optional(view, info, "勤国")

        if info.kind == PromptKind.OPTIONAL_SKILL:
            return self._decide_optional(view, info, "可选技能")

        if info.kind == PromptKind.CARD_DESC:
            if b.left_label == "确定" and b.left_color == "gold":
                return Action("confirm", point=b.left_center, reason="牌/技能说明：确认使用")
            if b.right_color == "blue":
                return Action("cancel", point=b.right_center, reason="关闭牌/技能说明")
            return Action("wait", reason="牌/技能说明页等待按钮")

        # UNKNOWN
        if b.left_label == "确定" and b.left_color == "gold":
            return Action("confirm", point=b.left_center, reason="通用确认")
        if b.right_label in ("取消", "结束出牌") and b.right_color == "blue":
            return Action("cancel", point=b.right_center, reason="通用取消/结束")
        return Action("wait", reason=f"未识别提示({info.raw or '空'})")

    # ---------- 自己出牌阶段 ----------
    def _decide_play(self, view) -> Action:
        b = view.buttons
        # 已选牌、确定已亮金：确认打出
        if b.left_label == "确定" and b.left_color == "gold":
            return Action("confirm", point=b.left_center, reason="确认出牌")
        if not view.hand:
            if b.right_label == "结束出牌" or b.right_color == "blue":
                return Action("end_turn", point=b.right_center, reason="无手牌，结束出牌")
            return Action("wait", reason="出牌阶段手牌为空且无结束按钮")

        enemies = self._alive_enemies(view)
        ally_alive = self._ally_alive(view)
        card = self._choose_play_card(view, enemies, ally_alive)
        if card is not None:
            if card.name in SHA_NAMES:
                self.sha_used += 1
            if card.key in EQUIP_KEYS:
                self.equipped.add(card.key)
                if card.key == "liannu":
                    self.liannu_equipped = True
            self.turn_card_count += 1
            return Action("click", point=card.click_point, card_index=card.index,
                          reason=f"出牌：{card.name}")
        if b.right_label == "结束出牌" or b.right_color == "blue":
            return Action("end_turn", point=b.right_center, reason="没有可出的牌，结束出牌")
        return Action("wait", reason="出牌阶段等待结束按钮")

    def _choose_play_card(self, view, enemies, ally_alive) -> Optional[HandCard]:
        hand = [c for c in view.hand if c.key not in self.skipped_cards]
        if not hand:
            return None
        by_key: dict[str, HandCard] = {}
        for c in hand:
            by_key.setdefault(c.key, c)

        def first(pred) -> Optional[HandCard]:
            for c in hand:
                if pred(c):
                    return c
            return None

        # 1) 无中生有：过牌
        c = first(lambda x: x.key == "wuzhong")
        if c:
            return c
        # 2) 装备：武器/防具/坐骑，已装备同类不重复上
        c = first(lambda x: (x.key in EQUIP_KEYS or x.name in EQUIP_NAMES)
                  and x.key not in self.equipped)
        if c:
            return c
        # 3) 过河拆桥/顺手牵羊：拆敌人牌
        c = first(lambda x: x.key in ("guohe", "shunshou"))
        if c and enemies:
            return c
        # 4) 乐不思蜀：限制敌人
        c = first(lambda x: x.key == "leshu")
        if c and enemies:
            return c
        # 5) 决斗：手里有杀才打
        c = first(lambda x: x.key == "juedou")
        if c and enemies and any(x.name in SHA_NAMES for x in hand):
            return c
        # 6) 杀：无连弩每回合 1 次，有连弩不限（火杀/雷杀同样算杀）
        c = first(lambda x: x.name in SHA_NAMES)
        if c and enemies:
            limit = 99 if self.liannu_equipped else 1
            if self.sha_used < limit:
                return c
        # 7) 南蛮入侵：看队友血量和手牌数决定（南蛮会逼队友出杀，否则掉1血）
        c = first(lambda x: x.key == "nanman")
        if c and enemies and self._can_use_nanman(view, ally_alive):
            return c
        # 8) 五谷丰登：仅 1v1 且队友不在时用（避免资敌多打少）
        c = first(lambda x: x.key == "wugu")
        if c and enemies and not ally_alive and len(enemies) == 1:
            return c
        # 闪、桃、无懈可击、未知牌不在主动出牌阶段使用
        return None

    def _can_use_nanman(self, view, ally_alive: bool) -> bool:
        """南蛮入侵会要求所有其他角色出杀，否则掉 1 点体力。

        队友存活时按队友【血量 + 手牌数】判断是否安全：
        - 血 >= 3：可以用（就算没杀掉血也还剩 >=2，不会死）
        - 血 == 2：手牌 >= 2 才用（有牌缓冲；牌太少不打）
        - 血 <= 1：一律不用（可能直接打死队友）
        - 血量或手牌数读不到/被弹窗遮挡：保守不用
        队友不在场（1v1）时与原来一样直接用。
        """
        if not ally_alive:
            return True
        ally = view.actors.get("left")
        if ally is None or not ally.present or ally.relation != "ally":
            return False
        hp, hand_count = ally.hp, ally.hand_count
        if hp is None or hand_count is None:
            return False
        if hp <= 1:
            return False
        if hp == 2:
            return hand_count >= 2
        return True

    # ---------- 武将名关系（不写死主将/副将/敌将） ----------
    @staticmethod
    def _target_rel(view, name: str) -> str:
        if not str(name or "").strip():
            return "unknown"
        names = getattr(view, "names", None) or {}
        enemies = [names.get("top", ""), names.get("right", "")]
        return classify_target_name(
            name,
            self_name=names.get("self", ""),
            ally_name=names.get("left", ""),
            enemy_names=enemies,
        )

    # ---------- 无懈可击 ----------
    def _decide_wuxie(self, view, info: PromptInfo) -> Action:
        b = view.buttons
        effect = info.effect
        tgt = info.target
        tgt_rel = self._target_rel(view, tgt)
        nature = trick_nature(effect)
        should = False
        if tgt_rel in ("self", "ally"):
            should = nature != "beneficial"        # 对己方有害或不明 -> 可无懈
        elif tgt_rel == "enemy":
            should = nature == "beneficial"        # 敌人获益的锦囊 -> 无懈掉
        else:
            should = nature == "harmful"           # 目标不明只挡有害锦囊
        if not should:
            if b.right_label in ("取消", "结束出牌") or b.right_color == "blue":
                return Action("cancel", point=b.right_center,
                              reason=f"无懈判定：{effect or '未知锦囊'}→{tgt or '未知'}，不无懈")
            return Action("wait", reason="无懈询问：选择不使用但取消按钮未识别")
        if b.left_label == "确定" and b.left_color == "gold":
            return Action("confirm", point=b.left_center,
                          reason=f"无懈判定：{effect or '未知锦囊'}→{tgt or '未知'}，使用无懈可击")
        c = next((x for x in view.hand if x.key == "wuxie"), None)
        if c is not None:
            return Action("click", point=c.click_point, card_index=c.index, reason="选择无懈可击")
        if b.right_color == "blue":
            return Action("cancel", point=b.right_center, reason="需要无懈但手里没有，取消")
        return Action("wait", reason="无懈询问等待按钮")

    # ---------- 选择目标 ----------
    def _alive_enemies(self, view) -> list:
        out = []
        for slot in ("right", "top"):
            a = view.actors.get(slot)
            if a and a.present and a.relation == "enemy" and a.dead is not True:
                out.append(a)
        return out

    @staticmethod
    def _ally_alive(view) -> bool:
        a = view.actors.get("left")
        return bool(a and a.present and a.relation == "ally" and a.dead is not True)

    def _reset_target_state(self) -> None:
        self.target_stage = 0
        self.target_slot = None
        self.target_tried = set()
        self.target_retry_done = False

    def _decide_select_target(self, view) -> Action:
        b = view.buttons
        enemies = self._alive_enemies(view)
        if not enemies:
            if b.right_color == "blue":
                return Action("cancel", point=b.right_center, reason="没有存活的敌人，取消选目标")
            return Action("wait", reason="选目标阶段未发现敌人")

        ally = view.actors.get("left")
        ally_selected = bool(
            ally and ally.present and ally.relation == "ally" and ally.selected
        )
        selected_enemy = next((e for e in enemies if e.selected), None)

        # 出牌后游戏常会自动选中一个敌人：此时确定按钮已经是金色、敌人卡带黄色
        # 高亮框，直接点确定即可；不能再点一次敌人，否则会把选中态取消。
        if b.left_label == "确定" and b.left_color == "gold" and not ally_selected:
            slot = selected_enemy.slot if selected_enemy is not None else self.target_slot
            self._reset_target_state()
            if selected_enemy is not None:
                reason = f"目标已自动选中：{slot}，直接确定"
            else:
                reason = f"确定金色且未选中友方，直接确定目标：{slot or '未知'}"
            return Action("confirm", point=b.left_center, reason=reason)

        if self.target_stage == 0:
            remaining = [e for e in enemies if e.slot not in self.target_tried]
            if not remaining:
                self.target_tried = set()
                remaining = enemies
            e = remaining[0]
            self.target_slot = e.slot
            self.target_stage = 1
            self.target_retry_done = False
            return Action("click", point=e.center, reason=f"选择敌人目标：{e.slot}")
        # stage 1: 目标点过后读按钮（若仍是友方被选中则继续换目标，绝不确认友方）
        if b.left_label == "确定" and b.left_color == "gold" and not ally_selected:
            reason = f"确认出牌目标：{self.target_slot}"
            self._reset_target_state()
            return Action("confirm", point=b.left_center, reason=reason)
        # 若提示自带默认目标（左键金色），再点一次目标会把选中态切掉：
        # 同目标再点一次恢复选中，避免直接取消。
        if not self.target_retry_done and self.target_slot:
            self.target_retry_done = True
            e = next((x for x in enemies if x.slot == self.target_slot), enemies[0])
            return Action("click", point=e.center, reason=f"再次点击确认目标：{self.target_slot}")
        if self.target_slot and self.target_slot not in self.target_tried:
            self.target_tried.add(self.target_slot)
        remaining = [e for e in enemies if e.slot not in self.target_tried]
        if remaining:
            e = remaining[0]
            self.target_slot = e.slot
            self.target_retry_done = False
            return Action("click", point=e.center, reason=f"换目标：{e.slot}")
        # 都不合法：取消
        self.target_stage = 0
        self.target_tried = set()
        self.target_slot = None
        self.target_retry_done = False
        if b.right_color == "blue":
            return Action("cancel", point=b.right_center, reason="目标均不合法，取消选目标")
        return Action("stuck", reason="选目标失败且无法取消")

    # ---------- 应牌 ----------
    def _decide_respond(self, view, info: PromptInfo) -> Action:
        b = view.buttons
        needed = info.card_type
        n = max(1, info.n)
        tgt_rel = self._target_rel(view, info.respond_target)
        hand = view.hand
        matching = ([c for c in hand if c.name in SHA_NAMES] if needed == "杀"
                    else [c for c in hand if c.name == needed])

        # 借刀杀人要求对非敌人出杀（队友/自己/名字读不准）-> 拒绝，绝不杀队友
        if needed == "杀" and info.respond_target and tgt_rel != "enemy":
            if b.right_color == "blue" or b.right_label in ("取消", "结束出牌"):
                return Action("cancel", point=b.right_center,
                              reason=f"拒绝向非敌人出杀：{info.respond_target}({tgt_rel})")
            return Action("wait", reason="拒绝出杀但取消按钮未识别")
        # 桃：提示里带了目标名时，只有确认是自己或队友濒死才救；敌人/名字读不准都不救
        if needed == "桃" and info.respond_target and tgt_rel not in ("self", "ally"):
            if b.right_color == "blue" or b.right_label in ("取消", "结束出牌"):
                return Action("cancel", point=b.right_center,
                              reason=f"不救非己方目标：{info.respond_target}({tgt_rel})")
            return Action("wait", reason="不救非己方目标但取消按钮未识别")

        # 已自动选中合法牌（确定金色）直接确认
        if b.left_label == "确定" and b.left_color == "gold":
            self.respond_selected = set()
            return Action("confirm", point=b.left_center, reason=f"响应：出{needed}")

        if len(matching) < n:
            if b.right_color == "blue" or b.right_label in ("取消", "结束出牌"):
                return Action("cancel", point=b.right_center,
                              reason=f"手牌不足：需要{n}张{needed}，手里只有{len(matching)}张，放弃响应")
            return Action("wait", reason=f"需要{n}张{needed}但手牌不足")

        # 逐张点选需要的牌
        sig = (needed, n, tuple(c.name for c in hand))
        if self.respond_sig != sig:
            self.respond_sig = sig
            self.respond_selected = set()
        if len(self.respond_selected) < n:
            for c in matching:
                if c.index not in self.respond_selected:
                    self.respond_selected.add(c.index)
                    return Action("click", point=c.click_point, card_index=c.index,
                                  reason=f"响应选牌：{needed}({len(self.respond_selected)}/{n})")
        # 已选够 N 张但确定未变金：再读一轮；若持续灰色由重复保护接管
        if b.left_label == "确定":
            return Action("confirm", point=b.left_center, reason=f"确认响应出{needed}")
        return Action("wait", reason=f"已选{n}张{needed}，等待确定按钮")

    # ---------- 弃牌 ----------
    def _discard_order(self, hand, n: int):
        # 尽量保留 1 张杀用于进攻，其余按保留价值从低到高弃
        kills = [c.index for c in hand if c.name in SHA_NAMES]
        protect = {kills[0]} if kills and n < len(hand) else set()
        return sorted(hand, key=lambda c: (
            99 if c.index in protect else KEEP_VALUE.get(c.name, 20), -c.index))

    def _next_discard_click(self, view, n: int) -> Optional[Action]:
        hand = view.hand
        order = self._discard_order(hand, n)
        for c in order:
            if c.index not in self.discard_selected:
                self.discard_selected.add(c.index)
                return Action("click", point=c.click_point, card_index=c.index,
                              reason=f"弃牌选牌：{c.name}({len(self.discard_selected)}/{n})")
        return None

    def _decide_discard(self, view, info: PromptInfo) -> Action:
        b = view.buttons
        hand = view.hand
        n = min(max(1, info.n), len(hand)) if hand else max(1, info.n)
        sig = (n, tuple(c.name for c in hand))
        if self.discard_sig != sig:
            self.discard_sig = sig
            self.discard_selected = set()
            self.discard_required = n
            self.discard_confirm_attempts = 0
        if len(self.discard_selected) < n:
            act = self._next_discard_click(view, n)
            if act is not None:
                return act
        self.discard_confirm_attempts += 1
        if self.discard_confirm_attempts > 3:
            return Action("stuck", point=b.left_center, reason="弃牌确认多次未生效")
        return Action("confirm", point=b.left_center, reason=f"确认弃牌{n}张")

    def _decide_discard_confirm(self, view) -> Action:
        """提示变成“点击确定弃牌”时，可能还没选够张数（选牌途中提示就会变），
        需要沿用上一帧记下的应弃张数继续逐张点选，选够再确认。"""
        b = view.buttons
        names = tuple(c.name for c in view.hand)
        if (self.discard_sig is not None and self.discard_required > 0
                and self.discard_sig[1] == names
                and len(self.discard_selected) < self.discard_required):
            act = self._next_discard_click(view, self.discard_required)
            if act is not None:
                return act
        self.discard_confirm_attempts += 1
        if self.discard_confirm_attempts > 4:
            return Action("stuck", point=b.left_center, reason="确定弃牌多次未生效")
        n = self.discard_required or len(self.discard_selected)
        return Action("confirm", point=b.left_center, reason=f"确认弃牌{n}张")

    # ---------- 可选技能（勤国等） ----------
    def _decide_optional(self, view, info: PromptInfo, name: str) -> Action:
        b = view.buttons
        if b.left_label == "确定" and b.left_color == "gold":
            self.qinguo_clicks = 0
            return Action("confirm", point=b.left_center, reason=f"{name}：发动/确认")
        if name == "勤国" and b.left_label == "确定":
            # 勤国要先点一名在攻击范围内的敌人当目标，确定才会变金
            enemies = self._alive_enemies(view)
            if enemies and self.qinguo_clicks < 2:
                self.qinguo_clicks += 1
                e = enemies[0]
                return Action("click", point=e.center, reason=f"勤国：选择目标敌人 {e.slot}")
            self.qinguo_clicks = 0
        if b.right_label == "取消" and b.right_color == "blue":
            self.qinguo_clicks = 0
            return Action("cancel", point=b.right_center, reason=f"{name}：不发动/取消")
        if b.right_label in ("结束出牌",) and b.right_color == "blue":
            return Action("cancel", point=b.right_center, reason=f"{name}：不发动")
        if b.left_color == "blue" and b.left_label:
            return Action("confirm", point=b.left_center, reason=f"{name}：{b.left_label}")
        if b.right_color == "blue" and b.right_label:
            return Action("confirm", point=b.right_center, reason=f"{name}：{b.right_label}")
        return Action("wait", reason=f"{name}提示等待按钮")


def decide(view, state: Optional[ArenaPolicy] = None) -> Action:
    """对外纯入口：未传 state 时用一次性状态决策（无跨帧记忆）。"""
    if state is None:
        return ArenaPolicy().decide(view)
    return state.decide(view)
