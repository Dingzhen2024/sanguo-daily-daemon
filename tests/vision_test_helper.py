# -*- coding: utf-8 -*-
"""离线测试共享辅助：历史截图路径、弱标签、元宝 GT、危险/正常样本分组。

只读历史库；不联网、不启动任何游戏/QQ、不做键鼠注入。
"""
import os
import csv
import json

SRC = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"
LABELS_CSV = r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat\技术路径验证_20261227\04_vision_state_machine\data\labels.csv"
AD_VERIFY_JSON = r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat\技术路径验证_20261227\orchestrator_probe\ad_close_verify.json"

# ---------------------------------------------------------------------------
# 元宝 GT（人工目检 topbar 裁剪 montage 标注；None = 拒读负样本/未渲染帧）
# 覆盖 0-9 全部数字；含变暗帧与纯黑未渲染负样本。
# ---------------------------------------------------------------------------
YB_GT = {
    "d1220_after_water1.png": "4465",
    "d1220_after_water1b.png": "4465",
    "d1220_back_lobby.png": "4457",
    "d1220_daily.png": "4457",
    "d1220_daily2.png": "4457",
    "d1220_daily3.png": "4457",
    "d1220_daily4.png": "4505",
    "d1220_draw1.png": "4505",
    "d1220_draw2.png": "4505",
    "d1220_draw3.png": "4505",
    "d1220_final_lobby.png": "4510",
    "d1220_harvest1.png": "4457",
    "d1220_harvest2.png": "4457",
    "d1220_lobby.png": "4457",
    "d1220_lobby2.png": "4505",
    "d1220_lobby3.png": "4505",
    "d1220_lobby4.png": "4505",
    "d1220_market1.png": "4505",
    "d1220_market2.png": "4505",
    "d1220_market3.png": "4489",
    "d1220_now2.png": "4505",
    "d1220_now3.png": "4505",
    "d1220_now4.png": "4505",
    "d1220_qiri1.png": "4505",
    "d1220_qiri2.png": "4505",
    "d1220_qiri3.png": "4505",
    "d1220_task1.png": "4505",
    "d1220_task1b.png": "4505",
    "d1220_task2.png": "4505",
    "d1220_task3.png": "4505",
    "d1220_task3b.png": "4505",
    "d1220_task4.png": "4505",
    "d1220_task5.png": "4505",
    "d1220_task6.png": "4505",
    "d1220_task7.png": "4510",
    "d1220_tree1.png": "4457",
    "d1220_tree_after1.png": "4465",
    "d1220_water1.png": "4465",
    "d1220_water1_end.png": "4465",
    "d1222_04_lobby.png": "4862",
    "d1222_05_lobby2.png": "4862",
    "d1222_07_lobby.png": "4862",
    "d1222_08_richang.png": "4862",
    "d1222_09_richang2.png": "4862",
    "d1222_108_back_lobby.png": "4935",
    "d1222_10_tree.png": "4862",
    "d1222_110_jy_res.png": "4935",
    "d1222_112_reward_track.png": "4935",
    "d1222_116_lobby5.png": "4935",
    "d1222_117_lobby6.png": "4935",
    "d1222_11_harvest.png": "4862",
    "d1222_12_harvest2.png": "4862",
    "d1222_15_tree_after.png": "4870",
    "d1222_16_water.png": "4870",
    "d1222_18_after_water.png": "4870",
    "d1222_19_water_effect.png": "4910",
    "d1222_23_qian.png": "4910",
    "d1222_26_qian_result.png": "4910",
    "d1222_27_draw0.png": "4910",
    "d1222_27_draw0_res.png": "4910",
    "d1222_27_draw1.png": "4910",
    "d1222_27_draw1_res.png": "4910",
    "d1222_27_draw2.png": "4910",
    "d1222_27_draw2_res.png": "4910",
    "d1222_27_draw3.png": "4910",
    "d1222_27_draw3_res.png": "4925",
    "d1222_28_daily.png": "4925",
    "d1222_30_daily2.png": "4925",
    "d1222_31_qiri.png": "4925",
    "d1222_32_qiri_res.png": "4925",
    "d1222_33_qiri_after.png": "4925",
    "d1222_34_daily3.png": "4925",
    "d1222_36_daily4.png": "4925",
    "d1222_37_market.png": "4925",
    "d1222_37b_market.png": "4925",
    "d1222_38_market.png": "4925",
    "d1222_39_freegift.png": "4925",
    "d1222_40_freegift_res.png": "4925",
    "d1222_41_copper.png": "4925",
    "d1222_42_dianjiang.png": "4925",
    "d1222_48_daily5.png": "4925",
    "d1222_51_box20_res.png": "4930",
    "d1222_59_team.png": "4930",
    "d1222_60_drum1.png": "4930",
    "d1222_61_drum6.png": "4930",
    "d1222_62_drum10.png": "4930",
    "d1222_63_teamlike.png": "4930",
    "d1222_64_members.png": "4930",
    # 拒读负样本：真实纯黑/未渲染帧（合成纯黑帧在测试内另加）
    "crop_market2.png": None,
    "d1220_topbar_zoom.png": None,
}

# 参考脚本 digit_loo4 已人工核对的 GT（按 yb20_files 顺序），用于锚定标注
YB_GT_REFERENCE = {
    "d1220_back_lobby.png": "4457",
    "d1220_lobby.png": "4457",
    "d1220_lobby3.png": "4505",
    "d1220_now1.png": None,
    "d1220_now3.png": "4505",
    "d1222_04_lobby.png": "4862",
    "d1222_07_lobby.png": "4862",
    "d1222_108_back_lobby.png": "4935",
    "d1222_117_lobby6.png": "4935",
    "d1222_75_lobby.png": "4930",
    "d1222_94_lobby3.png": "4935",
    "e1220_lobby2.png": "4658",
    "e1220_now.png": "4528",
    "e1220_now3.png": "4528",
    "e1220_now5.png": "4528",
    "e1221_lobby.png": "4663",
    "e1221_lobby3.png": "4736",
    "e1221_lobby5.png": "4746",
    "e1221_lobby7.png": "4746",
    "e1221_now2.png": "4663",
}


def load_labels() -> dict[str, str]:
    out: dict[str, str] = {}
    if not os.path.exists(LABELS_CSV):
        return out
    with open(LABELS_CSV, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            out[row["file"]] = row["label"]
    return out


def load_ad_verify() -> list[dict]:
    if not os.path.exists(AD_VERIFY_JSON):
        return []
    with open(AD_VERIFY_JSON, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("items", [])


# 危险页弱标签（labels.csv），人工抽样目检确认过类别
DANGER_LABELS = {"vip_page", "zhanling_pay", "match_game", "buy_dialog", "copper_shop"}
# 注意：copper_shop 是铜币商店（允许有限消费），但其购买对话框 buy_dialog 属拦截对象；
# 这里把 copper_shop 单独归为“付费/商店上下文”，不直接算危险点击，测试时区分。
SAFE_LABELS = {"lobby", "daily_list", "tree_tab", "draw_tab", "qiri_tab", "taoyuan",
               "team", "world_chat", "reward_popup", "shop_market"}
