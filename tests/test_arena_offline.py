# -*- coding: utf-8 -*-
"""演武对局感知/决策离线回归测试（基于 play_0101_171316_演武 录制帧，不联网不点鼠标）。

运行：D:\\sanguo_daemon\\.venv\\Scripts\\python.exe D:\\sanguo_daemon\\tests\\test_arena_offline.py
"""
from __future__ import annotations

import copy
import dataclasses
import os
import sys

sys.path.insert(0, r"D:\sanguo_daemon")

from src.arena_battle import ArenaPolicy, Action, decide
from src.arena_hand import HandCard
from src.arena_prompt import (
    PromptKind, classify_target_name, parse_prompt, trick_nature,
)
from src.arena_vision import ArenaFrame, ArenaVision, ButtonView
from src.vision import read_image, to_canonical

REC = r"D:\sanguo_daemon\tests\recordings\play_0101_171316_演武"
VIS = ArenaVision()
_FILES = sorted(f for f in os.listdir(REC) if f.startswith("f") and f.endswith(".png"))
_BY_KEY = {f[:6]: os.path.join(REC, f) for f in _FILES}


def load_can(key: str):
    return to_canonical(read_image(_BY_KEY[key]))


def build_frame(key: str, prompt_text: str = "", **over) -> ArenaFrame:
    can = load_can(key)
    buttons = VIS.read_buttons(can)
    modal = VIS.read_modal(can, page="battle")
    hand = VIS.hand_reader.read_hand(can)
    page, _ = VIS.detect_page(can, buttons=buttons, modal=modal,
                              hand_count=len(hand), prompt_text=prompt_text)
    if page == "unknown" and prompt_text and hand:
        page = "battle"
    if page in ("victory", "clear"):
        modal.detected = False
    actors = VIS.read_actors(can, check_dead=False)
    frame = ArenaFrame(page=page, prompt_text=prompt_text, prompt_digest=key,
                       buttons=buttons, actors=actors, hand=hand, modal=modal)
    for k, v in over.items():
        setattr(frame, k, v)
    return frame


def test_parse_prompt():
    cases = [
        ("当前应当你出牌了", PromptKind.OWN_IDLE, {}),
        ("请选择杀的目标", PromptKind.SELECT_TARGET, {}),
        ("请选目标，弃掉目标一张牌", PromptKind.SELECT_TARGET, {}),
        ("请选目标，大概率暂停目标一回合出牌", PromptKind.SELECT_TARGET, {}),
        ("请出1张闪", PromptKind.RESPOND_CARD, {"n": 1, "card_type": "闪"}),
        ("请出2张闪", PromptKind.RESPOND_CARD, {"n": 2, "card_type": "闪"}),
        ("请出1张杀", PromptKind.RESPOND_CARD, {"n": 1, "card_type": "杀"}),
        ("吕布对你使用决斗，诗请出2张杀", PromptKind.RESPOND_CARD, {"n": 2, "card_type": "杀"}),
        ("神关羽濒死，请出1张桃", PromptKind.RESPOND_CARD, {"n": 1, "card_type": "桃", "respond_target": "神关羽"}),
        ("请弃牌4张", PromptKind.DISCARD, {"n": 4}),
        ("点击确定弃牌", PromptKind.DISCARD_CONFIRM, {}),
        ("你发动无谋，请请弃置1枚暴怒标记或失去1点体力", PromptKind.WUMOU, {}),
        ("你可以发动勤国，选择1名目标并视为对其出杀", PromptKind.OPTIONAL_QINGUO, {}),
        ("是否发动猛进，弃置凌统1张牌", PromptKind.OPTIONAL_SKILL, {}),
        ("无中生有对刀斧手即将生效是否使用无解可击?", PromptKind.WUXIE, {"effect": "无中生有", "target": "刀斧手"}),
        ("防御马：装备后其他角色与你计算距离时+1", PromptKind.CARD_DESC, {}),
        ("使用后回复1体力", PromptKind.CARD_DESC, {}),
    ]
    for txt, kind, extra in cases:
        info = parse_prompt(txt)
        assert info.kind == kind, (txt, info.kind, kind)
        for k, v in extra.items():
            assert getattr(info, k) == v, (txt, k, getattr(info, k), v)
    # 武将不固定：按本场读到的名单做关系判断
    roster = dict(self_name="神吕布", ally_name="神关羽",
                  enemy_names=("刀斧手", "侦察兵", "界貂蝉", "吕布"))
    assert classify_target_name("神关羽", **roster) == "ally"
    assert classify_target_name("神吕布", **roster) == "self"
    assert classify_target_name("刀斧手", **roster) == "enemy"
    assert classify_target_name("未知角色", **roster) == "unknown"
    # 任意武将名同样生效
    roster2 = dict(self_name="界甄姬", ally_name="陆逊",
                   enemy_names=("许褚", "界孙尚香"))
    assert classify_target_name("界甄姬", **roster2) == "self"
    assert classify_target_name("陆逊", **roster2) == "ally"
    assert classify_target_name("许褚", **roster2) == "enemy"
    # 同长度 OCR 错字容错；不同长度不模糊（吕布≠神吕布）
    assert classify_target_name("刀爷手", **roster) == "enemy"
    assert classify_target_name("吕布", self_name="神吕布", ally_name="神关羽",
                                enemy_names=()) == "unknown"
    assert trick_nature("无中生有") == "beneficial"
    assert trick_nature("决斗") == "harmful"
    print("ok parse_prompt")


def test_ocr_prompt():
    """提示栏 OCR 回归：det 改为 max 限制后，短提示/两行提示都要读得准。"""
    checks = [
        ("f00009", ("杀", "目标")),
        ("f00014", ("无谋", "暴怒")),
        ("f00033", ("无中生有", "生效")),
        ("f00060", ("回复", "体力")),
        ("f00062", ("决斗", "杀")),
        ("f00090", ("请出", "闪")),
        ("f00157", ("目标", "一张牌")),
    ]
    for key, needles in checks:
        fr = VIS.read_frame(load_can(key), read_hand=False, ocr_prompt=True)
        txt = fr.prompt_text
        for needle in needles:
            assert needle in txt, (key, txt, needle)
        # 同一画面第二次走缓存，结果一致
        assert VIS.read_prompt(load_can(key))[0] == txt
    # 角色卡竖排武将名读取（不写死：任意武将都从画面读本场名单）
    VIS.clear_name_cache()
    f24 = VIS.read_frame(load_can("f00024"), read_hand=False, ocr_prompt=False)
    assert f24.names.get("self") == "神吕布", f24.names
    assert f24.names.get("left") == "神关羽", f24.names
    VIS.clear_name_cache()
    f57 = VIS.read_frame(load_can("f00057"), read_hand=False, ocr_prompt=False)
    assert f57.names.get("top") == "界貂蝉", f57.names
    assert f57.names.get("right") == "吕布", f57.names
    print("ok ocr_prompt")


def test_vision():
    assert build_frame("f00006").page == "unknown"       # 选将页不是战斗
    assert build_frame("f00024").page == "battle"
    assert build_frame("f00015").page == "victory"
    assert build_frame("f00172").page == "clear"
    assert build_frame("f00080", prompt_text="你发动无谋，请弃置1枚暴怒标记或失去1点体力").page == "battle"

    f24 = build_frame("f00024")
    assert [c.name for c in f24.hand] == ["闪", "无懈可击", "杀", "桃", "杀", "丈八蛇矛"], [c.name for c in f24.hand]
    assert f24.buttons.left_label == "确定" and f24.buttons.left_color == "grey"
    assert f24.buttons.right_label == "结束出牌" and f24.buttons.right_color == "blue"
    assert f24.actors["top"].relation == "enemy" and f24.actors["right"].relation == "enemy"
    assert f24.actors["left"].relation == "ally" and f24.actors["self"].relation == "self"

    f39 = build_frame("f00039")
    assert f39.buttons.left_label == "确定" and f39.buttons.left_color == "gold"
    assert [c.name for c in f39.hand] == ["杀", "杀", "杀"], [c.name for c in f39.hand]

    f64 = build_frame("f00064")
    assert f64.actors["right"].relation == "none"
    assert f64.actors["top"].relation == "enemy"

    f87 = build_frame("f00087")
    assert f87.modal.detected and len(f87.modal.card_centers) == 3
    assert not f24.modal.detected

    f160 = build_frame("f00160")
    assert f160.buttons.left_label == "弃置标记" and f160.buttons.left_color == "blue"
    assert f160.buttons.right_label == "失去体力" and f160.buttons.right_color == "blue"

    f155 = build_frame("f00155")
    assert [c.name for c in f155.hand] == ["闪", "闪"], [c.name for c in f155.hand]

    # 目标自动选中：第一关点“杀”后敌人卡出现黄色高亮框、确定变金
    assert not build_frame("f00008").actors["top"].selected
    f9 = build_frame("f00009")
    assert f9.buttons.left_color == "gold"
    assert f9.actors["top"].selected and f9.actors["top"].yellow_ratio < 0.15
    assert not build_frame("f00010").actors["top"].selected
    assert build_frame("f00011").actors["top"].selected

    # 队友血量/手牌数读取
    assert (f24.actors["left"].hp, f24.actors["left"].hand_count) == (5, 4)
    f65 = build_frame("f00065")
    assert (f65.actors["left"].hp, f65.actors["left"].hand_count) == (4, 0), f65.actors["left"]
    f95 = build_frame("f00095")
    assert (f95.actors["left"].hp, f95.actors["left"].hand_count) == (3, 1), f95.actors["left"]
    f87_ally = build_frame("f00087").actors["left"]
    assert f87_ally.hp is None and f87_ally.hand_count == 4, f87_ally
    print("ok vision")


def test_decisions():
    # 1) 自己回合：先上装备（丈八蛇矛）
    p = ArenaPolicy()
    a = p.decide(build_frame("f00024", "当前应当你出牌了"))
    assert a.kind == "click" and a.point == (231, 786), a

    # 2) 杀目标：灰 -> 点敌人 -> 金（右侧敌人黄框）-> 确定
    p = ArenaPolicy()
    f38 = build_frame("f00038", "请选择杀的目标")
    assert f38.buttons.left_color == "grey"
    assert not any(e.selected for e in p._alive_enemies(f38))
    a = p.decide(f38)
    assert a.kind == "click" and a.point == (368, 438), a   # right 优先
    f39 = build_frame("f00039", "请选择杀的目标")
    assert f39.buttons.left_color == "gold" and f39.actors["right"].selected
    a = p.decide(f39)
    assert a.kind == "confirm" and a.point == (166, 575), a

    # 2b) 第一关自动选中：直接确定，不再点敌人把选中态取消
    p = ArenaPolicy()
    f9 = build_frame("f00009", "请选择杀的目标")
    assert f9.buttons.left_color == "gold" and f9.actors["top"].selected
    a = p.decide(f9)
    assert a.kind == "confirm" and a.point == (166, 575), a
    assert "自动选中" in a.reason, a

    # 3) 顺手牵羊：目标已自动选中（金色+黄框）-> 直接确定
    p = ArenaPolicy()
    f157 = build_frame("f00157", "请选目标，获得目标角色牌区一张牌")
    assert f157.buttons.left_color == "gold" and f157.actors["top"].selected
    a = p.decide(f157)
    assert a.kind == "confirm" and a.point == (166, 575), a
    # 若金色但检测到选中的是队友：绝不确认，改点敌人，选中敌人后再确定
    f_ally = build_frame("f00038", "请选择杀的目标")
    f_ally.buttons.left_color = "gold"
    f_ally.actors["left"].selected = True
    p = ArenaPolicy()
    a = p.decide(f_ally)
    assert a.kind == "click" and a.point == (368, 438), a
    f_ally.actors["left"].selected = False
    f_ally.actors["right"].selected = True
    f_ally.prompt_digest = "ally_switched"
    a = p.decide(f_ally)
    assert a.kind == "confirm" and a.point == (166, 575), a

    # 4) 无懈：敌人获得无中生有 -> 出无懈（动态名单，不写死神吕布/神关羽）
    names_std = {"self": "神吕布", "left": "神关羽", "top": "刀斧手", "right": "侦察兵"}
    p = ArenaPolicy()
    a = p.decide(build_frame("f00033", "无中生有对刀斧手即将生效是否使用无解可击?",
                             names=names_std))
    assert a.kind == "confirm", a
    # 对己方有益的桃园 -> 不无懈（右边取消蓝）
    f = build_frame("f00033", "桃园结义对神吕布即将生效是否使用无懈可击",
                    names=names_std)
    a = ArenaPolicy().decide(f)
    assert a.kind == "cancel", a
    # 换成任意武将名，逻辑仍成立：敌人许褚吃无中 -> 无懈；队友陆逊有难 -> 无懈
    names_new = {"self": "界甄姬", "left": "陆逊", "top": "许褚", "right": "界孙尚香"}
    f = build_frame("f00033", "无中生有对许褚即将生效是否使用无懈可击",
                    names=names_new)
    assert ArenaPolicy().decide(f).kind == "confirm"
    f = build_frame("f00033", "决斗对陆逊即将生效是否使用无懈可击",
                    names=names_new)
    assert ArenaPolicy().decide(f).kind == "confirm"

    # 5) 应牌：手里有闪且确定金 -> 确认；需要2闪但没有 -> 取消
    p = ArenaPolicy()
    a = p.decide(build_frame("f00155", "请出1张闪"))
    assert a.kind == "confirm", a
    a = p.decide(build_frame("f00061", "请出2张闪"))
    assert a.kind == "cancel", a
    # 对非敌人出杀（借刀杀人）-> 拒绝；即使武将换人，名字读不清也拒绝
    f = build_frame("f00039", "借刀杀人：请对神关羽出杀", names=names_std)
    a = ArenaPolicy().decide(f)
    assert a.kind == "cancel", a
    f = build_frame("f00039", "借刀杀人：请对陆逊出杀", names=names_new)
    a = ArenaPolicy().decide(f)
    assert a.kind == "cancel", a
    f = build_frame("f00039", "借刀杀人：请对某读不清的人出杀", names=names_new)
    a = ArenaPolicy().decide(f)
    assert a.kind == "cancel", a
    # 请对任意敌人出杀 -> 可以出杀（需手里有杀；f39 有三张杀）
    f = build_frame("f00039", "借刀杀人：请对许褚出杀", names=names_new)
    a = ArenaPolicy().decide(f)
    assert a.kind in ("confirm", "click"), a
    # 桃：队友陆逊濒死 -> 可以救；敌人许褚/读不清名字 -> 不救
    f = build_frame("f00024", "陆逊濒死，请出1张桃", names=names_new)
    a = ArenaPolicy().decide(f)
    assert a.kind in ("confirm", "click") and a.card_index is not None, a
    f = build_frame("f00024", "许褚濒死，请出1张桃", names=names_new)
    a = ArenaPolicy().decide(f)
    assert a.kind == "cancel", a
    f = build_frame("f00024", "某人濒死，请出1张桃", names=names_new)
    a = ArenaPolicy().decide(f)
    assert a.kind == "cancel", a

    # 6) 弃牌：4张，提示中途变“点击确定弃牌”也要选够4张再确认
    p = ArenaPolicy()
    f = build_frame("f00149", "请弃牌4张")
    a1 = p.decide(f)
    assert a1.kind == "click", a1
    f2 = copy.deepcopy(f)
    f2.prompt_text = "点击确定弃牌"
    f2.buttons.left_color = "gold"
    f2.prompt_digest = "discard2"
    clicks = [a1]
    for i in range(3):
        f2.prompt_digest = f"discard_sel_{i}"
        a = p.decide(f2)
        assert a.kind == "click", a
        clicks.append(a)
    assert len({c.card_index for c in clicks}) == 4, clicks
    f2.prompt_digest = "discard_confirm"
    a = p.decide(f2)
    assert a.kind == "confirm", a

    # 7) 无谋：弃置暴怒标记（点左键）
    a = ArenaPolicy().decide(build_frame("f00160", "你发动无谋，请请弃置1枚暴怒标记或失去1点体力"))
    assert a.kind == "confirm" and a.point == (166, 575), a

    # 8) 勤国：灰时点敌人目标，金时确认
    p = ArenaPolicy()
    f26 = build_frame("f00026", "你可以发动勤国，选择1名目标并视为对其出杀")
    f26.buttons.left_color = "grey"
    a = p.decide(f26)
    assert a.kind == "click" and a.point == (368, 438), a
    f27 = copy.deepcopy(f26)
    f27.buttons.left_color = "gold"
    f27.prompt_digest = "f00027"
    a = p.decide(f27)
    assert a.kind == "confirm", a

    # 9) 弹窗：点中央亮牌
    a = ArenaPolicy().decide(build_frame("f00087"))
    assert a.kind == "modal_pick" and a.point in [(119, 291), (221, 291), (323, 291)], a

    # 10) 终局页停止
    a = ArenaPolicy().decide(build_frame("f00015"))
    assert a.kind == "terminal_victory", a
    a = ArenaPolicy().decide(build_frame("f00172"))
    assert a.kind == "terminal_clear", a

    # 11) 未知界面不乱点：不点分享/放弃类区域
    f = build_frame("f00024", "完全看不懂的新提示")
    f.buttons = ButtonView(left_label="", right_label="", left_color="grey", right_color="grey")
    a = ArenaPolicy().decide(f)
    assert a.kind == "wait", a
    print("ok decisions")


def test_nanman_rule():
    """南蛮入侵：队友存活时按 队友血量+手牌数 决定是否使用。"""
    base = build_frame("f00024", "当前应当你出牌了")
    nanman = next(c for c in build_frame("f00008").hand if c.name == "南蛮入侵")
    nanman0 = dataclasses.replace(nanman, index=0)

    def run(hp, hand_count, present=True):
        f = copy.deepcopy(base)
        f.hand = [nanman0]
        ally = f.actors["left"]
        ally.present = present
        ally.relation = "ally" if present else "none"
        ally.hp = hp
        ally.hand_count = hand_count
        return ArenaPolicy().decide(f)

    # 血>=3 可用（不管手牌多少）
    for hp, hc in [(5, 4), (3, 0), (3, 1)]:
        a = run(hp, hc)
        assert a.kind == "click" and "南蛮入侵" in a.reason, (hp, hc, a)
    # 血==2：手牌>=2 才用
    a = run(2, 2)
    assert a.kind == "click" and "南蛮入侵" in a.reason, a
    for hc in (0, 1):
        a = run(2, hc)
        assert a.kind == "end_turn", (hc, a)
    # 血==1：一律不用（哪怕手牌很多）
    for hc in (0, 2, 5):
        a = run(1, hc)
        assert a.kind == "end_turn", (hc, a)
    # 血量/手牌数读不到：保守不用
    for hp, hc in [(None, 3), (4, None), (None, None)]:
        a = run(hp, hc)
        assert a.kind == "end_turn", (hp, hc, a)

    # 队友不在场（1v1）：可以直接用
    f = build_frame("f00008", "当前应当你出牌了")
    f.hand = [nanman0]
    assert f.actors["left"].present is False
    a = ArenaPolicy().decide(f)
    assert a.kind == "click" and "南蛮入侵" in a.reason, a
    print("ok nanman rule")


def test_new_card_templates():
    """2027-01-01 晚间录制新增的 14 张牌名模板识别与属性杀/新装备出牌。"""
    rec1 = r"D:\sanguo_daemon\tests\recordings\play_0101_224440_演武1"
    rec2 = r"D:\sanguo_daemon\tests\recordings\play_0101_225459_用于牌库"

    def names(rec, fn):
        can = to_canonical(read_image(os.path.join(rec, fn)))
        return [c.name for c in VIS.hand_reader.read_hand(can)]

    n1 = names(rec1, "f00009_224516.png")
    assert n1 == ["兵粮寸断", "闪电", "杀", "杀", "酒", "丈八蛇矛"], n1
    n26 = names(rec1, "f00026_224618.png")
    assert n26[-1] == "赤兔", n26
    n52 = names(rec1, "f00052_224730.png")
    assert "寒冰剑" in n52, n52
    n87 = names(rec1, "f00087_224942.png")
    assert "万箭齐发" in n87 and "酒" in n87, n87
    assert names(rec1, "f00132_225219.png") == ["仁王盾"]

    n2 = names(rec2, "f00009_225556.png")
    assert n2 == ["朱雀羽扇", "借刀杀人", "闪", "杀"], n2
    n20 = names(rec2, "f00020_225735.png")
    assert n20 == ["紫骍", "闪", "雷杀", "杀"], n20
    assert names(rec2, "f00046_230017.png") == ["杀", "万箭齐发", "八卦阵"]
    assert names(rec2, "f00075_230313.png") == ["杀", "青龙偃月刀"]
    n1b = names(rec2, "f00001_225521.png")
    assert "朱雀羽扇" in n1b and "火杀" in n1b, n1b
    assert "仁王盾" in names(REC, "f00099_172052.png")

    # 火杀/雷杀在出牌和应牌阶段都按“杀”处理
    f = build_frame("f00024", "当前应当你出牌了")
    f.hand = [HandCard(index=0, left=11, click_point=(25, 786), name="火杀",
                       key="huosha", score=1.0, margin=0.2, category="basic")]
    a = ArenaPolicy().decide(f)
    assert a.kind == "click" and "火杀" in a.reason, a

    f = build_frame("f00024", "请出1张杀")
    f.hand = [HandCard(index=0, left=11, click_point=(25, 786), name="雷杀",
                       key="leisha", score=1.0, margin=0.2, category="basic")]
    a = ArenaPolicy().decide(f)
    assert a.kind == "click" and a.card_index == 0, a

    # 新装备在出牌阶段会主动装备
    f = build_frame("f00024", "当前应当你出牌了")
    f.hand = [HandCard(index=0, left=11, click_point=(25, 786), name="八卦阵",
                       key="bagua", score=1.0, margin=0.2, category="equip")]
    a = ArenaPolicy().decide(f)
    assert a.kind == "click" and "八卦阵" in a.reason, a
    print("ok new card templates")


def test_decide_entry():
    a = decide(build_frame("f00015"))
    assert a.kind == "terminal_victory"
    print("ok decide entry")


if __name__ == "__main__":
    test_parse_prompt()
    test_ocr_prompt()
    test_vision()
    test_decisions()
    test_nanman_rule()
    test_new_card_templates()
    test_decide_entry()
    print("ALL ARENA OFFLINE TESTS PASSED")
