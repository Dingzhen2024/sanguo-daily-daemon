# -*- coding: utf-8 -*-
"""离线回归：演武入口模板识别 + 点击节奏。"""
import glob
import os
import sys

SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)

from src.vision import read_image, to_canonical
from src.arena_entry import (
    ArenaEntry, ArenaEntryPolicy,
    PAGE_LOBBY, PAGE_MENU, PAGE_MAP, PAGE_PICK, PAGE_STARTER,
    PAGE_VICTORY_NEXT, PAGE_PICK_DEPUTY, PAGE_PICK_SKILL, PAGE_UNKNOWN,
)

REC_DIR = os.path.join(SYS, "tests", "recordings", "play_0101_171316_演武")


def frame(n: int):
    paths = sorted(glob.glob(os.path.join(REC_DIR, f"f{n:05d}_*.png")))
    assert paths, f"missing frame {n}"
    return to_canonical(read_image(paths[0]))


def test_classify_and_decide():
    entry = ArenaEntry()
    pol = ArenaEntryPolicy(settle_s=1.2)

    v1 = entry.classify(frame(1))
    assert v1.page == PAGE_LOBBY, v1
    assert v1.point and 20 <= v1.point[0] <= 80 and 690 <= v1.point[1] <= 725, v1
    a = pol.decide(v1, now=10.0)
    assert a.kind == "click" and a.semantic == "lobby_arena", a
    assert pol.decide(v1, now=10.3).kind == "wait"
    assert pol.decide(v1, now=11.4).kind == "click"

    v2 = entry.classify(frame(2))
    assert v2.page == PAGE_MENU and v2.point == (109, 187), v2

    v3 = entry.classify(frame(3))
    assert v3.page == PAGE_MAP and v3.point == (223, 552), v3

    v4 = entry.classify(frame(4))
    assert v4.page == PAGE_PICK and not v4.selected, v4
    assert v4.point == (57, 447), v4
    a4 = pol.decide(v4, now=20.0)
    assert a4.kind == "click" and a4.semantic == "pick_card", a4
    assert pol.decide(v4, now=20.2).kind == "wait"  # 等选中动画，不连点

    v5 = entry.classify(frame(5))
    assert v5.page == PAGE_PICK and v5.selected, v5
    assert v5.point == (231, 805), v5
    a5 = pol.decide(v5, now=20.2)
    assert a5.kind == "click" and a5.semantic == "pick_confirm", a5

    v6 = entry.classify(frame(6))
    assert v6.page == PAGE_STARTER and not v6.give_gold, v6
    assert v6.point == (117, 400), v6
    a6 = pol.decide(v6, now=30.0)
    assert a6.kind == "click" and a6.semantic == "starter_stack", a6
    assert pol.decide(v6, now=30.2).kind == "wait"

    v7 = entry.classify(frame(7))
    assert v7.page == PAGE_STARTER and v7.give_gold, v7
    assert v7.point and 170 <= v7.point[0] <= 270 and 552 <= v7.point[1] <= 590, v7
    a7 = pol.decide(v7, now=30.2)
    assert a7.kind == "click" and a7.semantic == "starter_give", a7

    v8 = entry.classify(frame(8))
    assert v8.page == PAGE_UNKNOWN, v8  # 战斗页交给 ArenaVision
    assert pol.decide(v8, now=40.0).kind == "wait"

    # 胜利页 -> 下一关
    v15 = entry.classify(frame(15))
    assert v15.page == PAGE_VICTORY_NEXT and v15.point == (229, 814), v15
    a15 = pol.decide(v15, now=50.0)
    assert a15.kind == "click" and a15.semantic == "victory_next", a15

    # 第2关选副将：不能被误判成选主将
    v16 = entry.classify(frame(16))
    assert v16.page == PAGE_PICK_DEPUTY and not v16.selected, v16
    assert v16.point == (220, 302), v16
    a16 = pol.decide(v16, now=60.0)
    assert a16.kind == "click" and a16.semantic == "deputy_card", a16
    assert pol.decide(v16, now=60.2).kind == "wait"

    v17 = entry.classify(frame(17))
    assert v17.page == PAGE_PICK_DEPUTY and v17.selected, v17
    assert v17.point == (231, 644), v17
    a17 = pol.decide(v17, now=60.2)
    assert a17.kind == "click" and a17.semantic == "deputy_confirm", a17

    # 第3关：地图 → 选传说技能（勤国）→ 技能槽
    v18 = entry.classify(frame(18))
    assert v18.page == PAGE_MAP and v18.point == (223, 552), v18
    v19 = entry.classify(frame(19))
    assert v19.page == PAGE_PICK_SKILL and not v19.slot_ready, v19
    assert v19.point and 25 <= v19.point[0] <= 80 and 120 <= v19.point[1] <= 175, v19
    a19 = pol.decide(v19, now=70.0)
    assert a19.kind == "click" and a19.semantic == "skill_row", a19
    assert pol.decide(v19, now=70.2).kind == "wait"

    v20 = entry.classify(frame(20))
    assert v20.page == PAGE_PICK_SKILL and v20.slot_ready, v20
    assert v20.point and 153 <= v20.point[0] <= 202 and 587 <= v20.point[1] <= 637, v20
    a20 = pol.decide(v20, now=70.2)
    assert a20.kind == "click" and a20.semantic == "skill_slot", a20

    # 技能装配成功后过渡地图（标题被滚走）仍应识别成地图；然后进入第4关起始手牌
    v21 = entry.classify(frame(21))
    assert v21.page == PAGE_MAP and v21.point == (223, 552), v21
    v22 = entry.classify(frame(22))
    assert v22.page == PAGE_STARTER and not v22.give_gold, v22

    # 第6关第二次选技能：这次应该选猛进（勤国已在槽里，列表里没有勤国）
    v72 = entry.classify(frame(72))
    assert v72.page == PAGE_PICK_SKILL and not v72.slot_ready, v72
    assert v72.point and 25 <= v72.point[0] <= 80 and 190 <= v72.point[1] <= 245, v72
    assert "猛进" in v72.reason, v72
    v73 = entry.classify(frame(73))
    assert v73.page == PAGE_PICK_SKILL and v73.slot_ready, v73
    assert v73.point and 223 <= v73.point[0] <= 272 and 587 <= v73.point[1] <= 637, v73


if __name__ == "__main__":
    test_classify_and_decide()
    print("ALL ARENA ENTRY OFFLINE TESTS PASSED")
