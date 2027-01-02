# -*- coding: utf-8 -*-
"""演武对局提示栏 OCR 文本解析与敌我名称/锦囊性质判定。"""
from __future__ import annotations

import dataclasses
import re
from difflib import SequenceMatcher
from typing import Optional, Sequence

# 注意：演武中主将/副将/敌人武将都不固定，不能写死“神吕布/神关羽/敌将名单”。
# 关系判定改为由 ArenaVision 从画面读取本场各座位武将名后传入（见 classify_target_name）。

HARMFUL_TRICKS = (
    "顺手牵羊", "过河拆桥", "决斗", "借刀杀人", "乐不思蜀",
    "兵粮寸断", "火攻", "南蛮入侵", "万箭齐发", "铁索连环",
)
BENEFICIAL_TRICKS = ("无中生有", "桃园结义", "五谷丰登", "桃")


class PromptKind:
    OWN_IDLE = "own_idle"
    SELECT_TARGET = "select_target"
    RESPOND_CARD = "respond_card"
    WUXIE = "wuxie"
    DISCARD = "discard"
    DISCARD_CONFIRM = "discard_confirm"
    MODAL_PICK = "modal_pick"
    WUMOU = "wumou"
    OPTIONAL_QINGUO = "optional_qinguo"
    OPTIONAL_SKILL = "optional_skill"
    CARD_DESC = "card_desc"
    UNKNOWN = "unknown"


@dataclasses.dataclass
class PromptInfo:
    kind: str
    raw: str = ""
    n: int = 0
    card_type: str = ""
    effect: str = ""
    target: str = ""
    respond_target: str = ""

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


def normalize_prompt(text: str) -> str:
    s = str(text or "")
    s = s.replace("，", ",").replace("。", ".").replace("：", ":").replace("；", ";")
    s = re.sub(r"\s+", "", s)
    return s.strip()


def _norm_name(name: str) -> str:
    return re.sub(r"[\s，。,.：:；;！!？?、·\-]", "", str(name or ""))


def classify_target_name(name: str, self_name: str = "",
                         ally_name: str = "",
                         enemy_names: Sequence[str] = ()) -> str:
    """把提示文字里的武将名归类为 self / ally / enemy / unknown。

    武将不固定：使用本场从角色卡 OCR 得到的 self/ally/enemy 名单做匹配。
    先精确匹配；再允许“同长度且相似度高”的 OCR 错字容错（如 刀爷手→刀斧手）。
    不同长度不做模糊匹配，避免把敌将“吕布”误认成主将“神吕布”。
    """
    s = _norm_name(name)
    if not s:
        return "unknown"
    candidates: list[tuple[str, str]] = [
        (_norm_name(self_name), "self"),
        (_norm_name(ally_name), "ally"),
    ]
    for en in enemy_names:
        candidates.append((_norm_name(en), "enemy"))

    # 1) 精确匹配优先
    for nm, rel in candidates:
        if nm and nm == s:
            return rel

    # 2) 同长度 OCR 错字容错
    best_rel, best_sc = "unknown", 0.0
    for nm, rel in candidates:
        if not nm or len(nm) != len(s) or len(nm) < 2:
            continue
        sc = SequenceMatcher(None, s, nm).ratio()
        if sc > best_sc:
            best_rel, best_sc = rel, sc
    if best_sc >= 0.66:
        return best_rel
    return "unknown"


def trick_nature(effect: str) -> str:
    s = str(effect or "")
    for t in HARMFUL_TRICKS:
        if t in s:
            return "harmful"
    for t in BENEFICIAL_TRICKS:
        if t in s:
            return "beneficial"
    return "unknown"


def parse_prompt(text: str) -> PromptInfo:
    raw = normalize_prompt(text)
    if not raw:
        return PromptInfo(PromptKind.UNKNOWN, raw="")

    # 1) 自己出牌空闲
    if "当前应当你出牌" in raw:
        return PromptInfo(PromptKind.OWN_IDLE, raw=raw)

    # 2) 无谋二选一（必须在“请弃置”之前判断）
    if "无谋" in raw or ("暴怒标记" in raw and "失去" in raw):
        return PromptInfo(PromptKind.WUMOU, raw=raw)

    # 3) 勤国可选技能
    if "勤国" in raw and ("发动" in raw or "目标" in raw or "视为" in raw):
        return PromptInfo(PromptKind.OPTIONAL_QINGUO, raw=raw)

    # 4) 无懈可击询问（OCR 容易把“懈”识别成“解”，两种都认）
    if ("无懈可击" in raw or "无懈" in raw or "无解可击" in raw or "无解" in raw) and (
            "是否" in raw or "即将生效" in raw or "使用" in raw or "可击" in raw):
        eff, tgt = "", ""
        m = re.search(r"([\u4e00-\u9fffA-Za-z]{2,8}?)对([\u4e00-\u9fffA-Za-z0-9]{1,8}?)(?:即将生效|生效|使用|出)", raw)
        if m:
            eff, tgt = m.group(1), m.group(2)
        return PromptInfo(PromptKind.WUXIE, raw=raw, effect=eff, target=tgt)

    # 5) 弹窗选牌
    if "当前该你在选牌" in raw or ("请弃置" in raw and ("张牌" in raw or "一张牌" in raw)):
        return PromptInfo(PromptKind.MODAL_PICK, raw=raw)

    # 6) 请出 N 张牌 / 借刀杀人“请对某角色出杀” / 濒死求桃
    m = re.search(r"请对\s*([\u4e00-\u9fffA-Za-z0-9]{1,8}?)\s*(?:出|使用|打出?)\s*([闪杀桃酒])", raw)
    if m:
        return PromptInfo(PromptKind.RESPOND_CARD, raw=raw, n=1,
                          card_type=m.group(2), respond_target=m.group(1))
    m = re.search(r"请(?:出|打出)\s*(\d+)\s*张\s*([闪杀桃酒])", raw)
    if m:
        return PromptInfo(
            PromptKind.RESPOND_CARD, raw=raw, n=max(1, int(m.group(1))),
            card_type=m.group(2),
            respond_target=_extract_respond_target(raw) or _extract_dying_target(raw),
        )
    if "濒死" in raw and "桃" in raw:
        tgt = _extract_dying_target(raw)
        return PromptInfo(
            PromptKind.RESPOND_CARD, raw=raw, n=1, card_type="桃",
            respond_target=tgt or _extract_respond_target(raw),
        )
    m = re.search(r"请(?:出|打出).*?([闪杀桃酒])", raw)
    if m:
        return PromptInfo(PromptKind.RESPOND_CARD, raw=raw, n=1, card_type=m.group(1),
                          respond_target=_extract_respond_target(raw))

    # 7) 请选择目标（含弹窗/牌面提示“请选目标，弃掉目标一张牌”等写法）
    if ("请选择" in raw or "请选" in raw) and "目标" in raw:
        return PromptInfo(PromptKind.SELECT_TARGET, raw=raw)

    # 8) 弃牌阶段
    m = re.search(r"请弃牌\s*(\d+)\s*张", raw)
    if m:
        return PromptInfo(PromptKind.DISCARD, raw=raw, n=max(1, int(m.group(1))))
    if "点击确定弃牌" in raw or ("弃牌" in raw and "确定" in raw):
        return PromptInfo(PromptKind.DISCARD_CONFIRM, raw=raw)

    # 9) 牌/装备描述提示（例如“使用后回复1体力”“防御马：装备后…”“武器：出杀时…”）
    if any(k in raw for k in ("使用后", "装备后", "武器:", "武器：", "防具:", "防具：",
                              "防御马", "进攻马", "出杀时", "范围")):
        return PromptInfo(PromptKind.CARD_DESC, raw=raw)

    # 10) 其他“是否发动/你可以发动”可选技能
    if ("是否发动" in raw or "你可以发动" in raw or "是否使用" in raw):
        return PromptInfo(PromptKind.OPTIONAL_SKILL, raw=raw)

    return PromptInfo(PromptKind.UNKNOWN, raw=raw)


def _extract_respond_target(raw: str) -> str:
    # 例：借刀杀人：请对神关羽出杀 / 请对曹操使用杀
    m = re.search(r"对\s*([\u4e00-\u9fffA-Za-z0-9]{1,8}?)\s*(?:出|使用|打|出牌)", raw)
    if m:
        return m.group(1)
    return ""


def _extract_dying_target(raw: str) -> str:
    # 例：神关羽濒死，请出1张桃
    m = re.search(r"([\u4e00-\u9fffA-Za-z]{2,6}?)濒死", raw)
    if m:
        return m.group(1)
    return ""
