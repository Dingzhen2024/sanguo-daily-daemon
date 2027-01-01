# -*- coding: utf-8 -*-
"""LiveNodesEngine — template-anchor driven LIVE engine (trial phase).

Why a separate engine: VisionEngine._classify_state (prototype nearest
neighbour) scores only ~52% on the historical dataset, so the old flow cannot
drive real clicks.  This engine decides the page from *template anchors*
(templates/live/*, registered in templates/manifest.json) and feeds that page
explicitly into PolicyKernel.set_page(); every click is still issued through
PolicyKernel.issue() (all 8 gates: binding, fresh frame, double factor,
blacklist, balance, one-shot token, interval, mouse guard).

Scope of the trial run (stage list):
  s_daily   daily page       -> golden 「领奖」 buttons         (daily_claim)
  s_tree    元宝树 page       -> 「收获」 / 「浇水」              (tree_harvest / tree_water)
  s_draw    抽签 page        -> big 「抽签」 button (plays an ad) (draw_start)
  s_qiri    七日礼 page       -> 「可领取」                       (daily_claim)
  s_taoyuan 桃源 page        -> 「一键收获」                     (ty_harvest_all)

Everything else the engine meets is handled mechanically:
  * popups (vision popup dict)          -> click its dismiss target
  * ad finished (close_ad template)     -> click ad_close
  * ad playing (ad_badge template)      -> wait
  * unknown page that still shows the bottom-left back arrow -> click it
Unhandled pages / missing anchors stop the run (halt reason recorded).
"""
import json
import os
import re
import time

import cv2
import numpy as np

from src import policy as policy_mod
from src.policy import Action, PolicyKernel
from src.vision import VisionEngine, canonical_to_client_norm, write_image
from src.win32io import CaptureError, SafetyError

LIVE_PREFIX = "live/"
LOBBY_KEYS = ("lobby_daily", "lobby_daily_b", "lobby_market", "lobby_taoyuan", "lobby_team", "lobby_friend")
DAILY_FAMILY = ("daily", "yuanbao_tree", "draw_lot", "seven_day_gift")
TAB_FOR_PAGE = {"daily": "tab_daily", "yuanbao_tree": "tab_tree",
                "draw_lot": "tab_draw", "seven_day_gift": "tab_seven"}
TAB_CANON = {"tab_daily": "tab_daily", "tab_tree": "tab_tree",
             "tab_draw": "tab_draw", "tab_seven": "tab_seven"}

# Bottom tab bar of the 日常 family (canonical 450x864).  Measured live:
# all four icons sit at y=723 on every daily-family page; the SELECTED tab is
# drawn with a golden glow + diamond marker, which drops its template score
# (e.g. tab_draw 0.98 -> 0.69), so clicks use these fixed positions once the
# bar is visible (>=2 tab templates hit).
TAB_POS = {"tab_daily": (54.0, 723.0), "tab_tree": (113.0, 723.0),
           "tab_draw": (180.0, 723.0), "tab_seven": (244.0, 723.0)}

# Per-template caps (max executed clicks in one run).
CAPS = {
    "daily_claim_btn": 12,
    "qiri_claimable": 4,
    "qiri_brightest": 3,
    "qiri_milestone": 4,
    "tree_harvest_btn": 15,
    "tree_water_btn": 10,
    "tree_claim_btn": 15,
    # 2026-12-29 用户确认：抽签每天要抽 5 次（每次看广告抽 1 次），不再只抽 1 次
    "draw_big_btn": 5,
    "ty_harvest_all_btn": 1,
    "ty_exit": 4,
    "tab_daily": 12,
    "tab_tree": 8,
    "tab_draw": 8,
    "tab_seven": 8,
    "daily_back": 12,
    "lobby_back": 12,
    "daily_go_btn": 6,
    # 2026-12-30 每日任务「前往」后重新启用阶段时，这些模板的计数/耗尽要清零
    # （映射见 DAILY_GO_REARM_TEMPLATES）
    # 2026-12-29 旧 SOP 功能接入
    "market_free_btn": 1,
    "market_buy_btn": 1,
    "market_dialog_x": 4,
    "market_back": 3,
    "drum_hit_btn": 10,
    "team_tab_drum": 3,
    "clan_back": 3,
    "friend_tab_game": 3,
    "friend_gift_btn": 1,
    "friend_back": 3,
    "chest_claim_btn": 6,
    "chest_close_x": 6,
    "chest_preview_x": 6,
    "copper_tab": 4,
    "copper_card_dj": 2,
    "copper_card_sx": 2,
    "copper_dialog_x": 4,
    # 2026-12-30 超值福利（金豆礼包→斗地主金豆任务）/ 世界频道好友申请
    "welfare_entry": 2,
    "welfare_jindou_card": 2,
    "welfare_back": 2,
    "jindou_popup_x": 3,
    "jindou_claim_btn": 4,
    "jindou_login_claim": 2,
    "doudizhu_back": 2,
    "doudizhu_getbean": 2,
    "chat_bar_entry": 2,
    "chat_overlay_x": 3,
    "profile_add_friend": 1,
    "profile_close": 4,
}

# 超值福利「金豆礼包」锚点(文字/图标)中心 -> 同卡片「前往」按钮中心的偏移
WELFARE_JINDOU_DX = 247.5
WELFARE_JINDOU_DY = 30.0
# 世界频道聊天列表头像列候选点击点（规范 450x864；点中任意玩家头像即开资料卡）
WORLD_AVATAR_POS = [(42.0, 390.0), (42.0, 300.0), (42.0, 465.0), (42.0, 540.0)]

# 元宝树/抽签之外，旧 SOP 页面（集市、战队、好友）选中的 tab 模板不稳时用的固定坐标
CLAN_DRUM_TAB_POS = (205.0, 768.0)
# 擂鼓按钮模板 drum_hit_btn 的匹配中心 (388,652) 偏鼓边，实测点鼓心 (375,660) 才稳定生效
DRUM_HIT_DX = -13.0
DRUM_HIT_DY = 8.0
# 每日任务页顶部活跃宝箱 20/40/60/80/100 的固定中心（规范 450x864）
CHEST_IDS = (20, 40, 60, 80, 100)
CHEST_POS = [(143.0, 174.0), (202.0, 174.0), (262.0, 174.0), (323.0, 174.0), (388.0, 174.0)]
# 铜币商店依次购买的商品模板（价格：点将卡800 + 升星丹1200 = 2000铜币）
COPPER_BUYS = (("copper_card_dj", "点将卡"), ("copper_card_sx", "升星丹"))

# 2026-12-30 每日任务页「前往」：每日任务每天不同，不写死任务名→按旧 SOP 允许做的
# 任务标题白名单（模板）在列表里找同行「前往」按钮点进去做；列表可拖动翻更多行。
# 白名单外的任务（演武/分享/牌局胜利/连胜宝箱/击败/活动场/用牌/伤害/消耗元宝/礼盒…）不碰。
DAILY_GO_REF_FILES = (("daily_go_btn.png", "go"),
                      ("daily_task_drum.png", "drum"),
                      ("daily_task_friend.png", "friend"))
DAILY_GO_ROI = (300, 250, 150, 470)          # 「前往/领奖」按钮列 (x,y,w,h)
DAILY_GO_THRESH = 0.90                       # 蓝「前往」≥0.97；金「领奖」灰度误匹配约 0.85
DAILY_TITLE_ROI = (40, 250, 280, 480)        # 任务标题列
DAILY_TITLE_THRESH = 0.80
# 标题文字中心比同行「前往」按钮中心高约 41px（实测 278 vs 319）；相邻行按钮距 101px
DAILY_GO_ROW_DY = 52.0
# 白名单 key -> (点「前往」后要做活的阶段, 其规则模板)
DAILY_GO_WHITELIST = {
    "drum": "s_clan",       # 战队敲鼓N次
    "friend": "s_friend",   # 赠送友情/点赞
}
DAILY_DRAG_FROM_TO = ((240.0, 640.0), (240.0, 360.0))   # 上滑一屏（规范 450x864）
DAILY_MAX_SCROLL = 10
# 第一步「读全部每日任务」：专用滚动状态（不影响上面「前往」的滚动计数）
DAILY_SCAN_TOP_FROM_TO = ((240.0, 360.0), (240.0, 640.0))  # 下滑回顶部
DAILY_SCAN_MAX_SCROLL = 10
DAILY_SCAN_TOP_MAX = 10
# 重新启用某阶段时要清掉耗尽标记/点击计数的模板
DAILY_GO_REARM_TEMPLATES = {
    "s_clan": ("drum_hit_btn", "team_tab_drum", "clan_back"),
    "s_friend": ("friend_gift_btn", "friend_gift_new", "friend_tab_game", "friend_back"),
}
# 2027-01-01 每日任务分选：只把明确列入的标题判为“要做”，其余默认为跳过。
# kind="stage" 表示已有独立阶段负责，s_daily 只核对完成状态；
# kind="handler" 表示需要点“前往”后交给新处理器（arena=演武场，执行流程待接入）。
DAILY_TASK_SELECT_RULES = (
    (re.compile(r"^完成七日礼签到$"), "stage", "s_qiri"),
    (re.compile(r"^收获\d+次元宝树$"), "stage", "s_tree"),
    (re.compile(r"^抽签\d+次$"), "stage", "s_draw"),
    (re.compile(r"^集市购买任意商品$"), "stage", "s_market"),
    (re.compile(r"^战队敲鼓\d+次$"), "stage", "s_clan"),
    (re.compile(r"^桃源收获\d+次植物$"), "stage", "s_taoyuan"),
    (re.compile(r"^赠送友情或为任意玩家点赞$"), "stage", "s_friend"),
    (re.compile(r"^消耗\d+铜币$"), "stage", "s_copper"),
    (re.compile(r"^击败\d+名玩家$"), "handler", "arena"),
    (re.compile(r"^累计使用\d+张牌$"), "handler", "arena"),
    (re.compile(r"^累计造成\d+点伤害$"), "handler", "arena"),
)
# 命中即标为禁止项（红线优先于标题规则；当前分选里红线标题本来也不在白名单）
DAILY_TASK_BLOCK_RULES = (
    (re.compile(r"^(消耗|花费|使用)\d+元宝$"), "涉及消耗元宝红线"),
    (re.compile(r"分享"), "分享红线"),
    (re.compile(r"充值|免广告"), "付费红线"),
)
DAILY_TASK_SELECT_VERSION = "2027-01-01.1"
# 看到这些页面不算“换了主页面”（弹层/广告/加载中）
TRANSIENT_PAGES = ("reward_popup", "ad_badge", "ad_finished_ready",
                   "daily_family_blank", "page_loading",
                   "tree_harvest_dialog", "tree_harvest_dialog_no_claim")

# Colour gates: after a grayscale template match, also check the matched
# patch's colour signature, because CV_TM_CCOEFF_NORMED on gray images gives
# a blue 「前往」 button 0.777 against the golden 「领奖」 template (threshold
# 0.80) — far too close.  Golden 领奖: mean R-B ≈ +90; blue 前往: R-B ≈ -60.
COLOR_GATES = {
    "daily_claim_btn": ("r_minus_b", 30.0),
}

# 2026-12-30 元宝树按钮「金=可点 / 灰=冷却或今日次数用完」：
# 灰度模板对金/灰同分（实测都 0.944），必须另看颜色：模板框内 R-B 均值
# 实测金 74~78 / 灰 1~4（阈值 40）。灰就不点、等变金；连续灰超时判该按钮今日耗尽。
# 浇水上限按「有效浇水次数」计（点击后帧差大=真触发浇水动画/广告，实测 60~80；
# 点到灰按钮只 diff≈1.24 不算有效）。
TREE_LIT_GATE = {"tree_water_btn": 40.0, "tree_harvest_btn": 40.0}
TREE_GREY_MAX_WAIT_S = 12.0
TREE_WATER_EFFECTIVE_CAP = 10
TREE_WATER_CLICK_SAFETY = 30
TREE_WATER_EFFECTIVE_MIN_DIFF = 5.0

# Toasts (transient text bars) -> which rule templates must be given up:
#   今日看视频次数已达上限  : 元宝树自己的看视频上限 —— 只跳过元宝树本阶段
#                             (浇水/收获/领取奖励)，绝不禁用抽签 draw_big_btn
#                             (2026-12-28 用户明确纠正：上限不共享)
#   无产物可领取，请稍后再点击 : 桃源 一键收获 has nothing to collect
TOAST_BLOCKS = {
    "toast_ad_limit": ("tree_water_btn", "tree_harvest_btn", "tree_claim_btn"),
    "toast_nothing": ("ty_harvest_all_btn",),
}

# 「领取奖励」完整闭环后顶栏元宝应涨 3(基础)+5(广告) = 8
TREE_HARVEST_FULL_DELTA = 8

# Clicks that navigate to another page / overlay -> wait longer for it to load.
NAV_TEMPLATES = ("daily_entry", "taoyuan_entry", "tab_daily", "tab_tree", "tab_draw",
                 "tab_seven", "lobby_back", "daily_back", "ty_back_btn", "ad_close", "lobby_daily",
                 "lobby_daily_b", "lobby_taoyuan", "ty_exit",
                 "lobby_market", "lobby_team", "lobby_friend",
                 "market_free_btn", "market_buy_btn", "market_dialog_x", "market_back",
                 "drum_entry", "drum_hit_btn", "team_tab_drum", "clan_back",
                 "friend_entry", "friend_tab_game", "friend_gift_btn", "friend_back",
                 "chest_claim_btn", "chest_close_x",
                 "welfare_entry", "welfare_jindou_card", "welfare_back",
                 "jindou_popup_x", "doudizhu_back",
                 "chat_bar_entry", "chat_overlay_x",
                 "daily_go_btn")
SETTLE_NAV_S = 2.8
SETTLE_ACT_S = 2.2

# Ordered stages.  A stage is "done" once none of its rule templates match on
# its page (or the per-template cap is reached).
# 2026-12-28: s_daily 放最后——先跑元宝树/抽签/七日礼/桃源完成任务行为，
# 最后统一进每日任务页领「领奖」（每项 +5 元宝）。桃源排第四，完成后走 ty_exit 回大厅。
ALL_STAGES = [
    {"key": "s_tree", "page": "yuanbao_tree", "title": "元宝树收获/浇水",
     "rules": [("tree_harvest_btn", "tree_harvest", "default", "收获"),
               ("tree_water_btn", "tree_water", "default", "浇水")]},
    {"key": "s_draw", "page": "draw_lot", "title": "抽签",
     "rules": [("draw_big_btn", "draw_start", "default", "抽签")]},
    {"key": "s_qiri", "page": "seven_day_gift", "title": "七日礼可领取",
     "rules": [("qiri_claimable", "daily_claim", "default", "七日礼可领取")]},
    {"key": "s_taoyuan", "page": "taoyuan", "title": "桃源种植与一键收获",
     "rules": [("ty_harvest_all_btn", "ty_harvest_all", "default", "一键收获")]},
    # 2026-12-29 旧 SOP 功能：集市免费礼包 / 战队擂鼓 / 好友一键赠送（都从大厅进、做完返回大厅）
    {"key": "s_market", "page": "market_free", "title": "集市免费礼包",
     "rules": [("market_free_btn", "market_free_card", "default", "免费礼包")]},
    # 2026-12-29 用户拍板启用铜币商店：买 点将卡800 + 升星丹1200 = 2000 铜币（日限2000）
    {"key": "s_copper", "page": "copper_shop", "title": "铜币商店(点将卡800+升星丹1200)",
     "rules": []},
    {"key": "s_clan", "page": "clan_drum", "title": "战队擂鼓",
     "rules": [("drum_hit_btn", "drum_hit", "default", "擂鼓")]},
    {"key": "s_friend", "page": "friend_social", "title": "好友一键赠送",
     "rules": [("friend_gift_btn", "friend_gift_all", "default", "一键赠送"),
               ("friend_gift_new", "friend_gift_all", "default", "一键赠送(新版)")]},
    # 2026-12-30 新功能：世界频道点玩家头像发好友申请 / 超值福利金豆礼包→斗地主金豆任务
    {"key": "s_world", "page": "world_friend_req", "title": "世界频道好友申请", "rules": []},
    {"key": "s_welfare", "page": "welfare", "title": "超值福利金豆礼包", "rules": []},
    {"key": "s_daily", "page": "daily", "title": "每日任务领奖",
     "rules": [("daily_claim_btn", "daily_claim", "default", "领奖")]},
]

# 2026-12-29 用户要求：同一天多次启动时跳过当天已真正做完的限额型阶段
# （测试会多次重启，不必每次重走已完成的路）。s_daily 不持久化：任务完成后
# 还会不断冒出新领奖，必须每次检查。只记录“本次确实点过工作类按钮”的阶段。
PERSIST_STAGES = ("s_tree", "s_draw", "s_qiri", "s_taoyuan", "s_market", "s_copper", "s_clan", "s_friend", "s_world", "s_welfare")
WORK_TARGET_STAGE = {
    "tree_water": "s_tree", "tree_harvest": "s_tree", "tree_reward_get": "s_tree",
    "draw_start": "s_draw",
    "ty_plant_seed1": "s_taoyuan", "ty_harvest_all": "s_taoyuan",
    "market_free_buy": "s_market",
    "copper_buy": "s_copper",
    "drum_hit": "s_clan",
    "friend_gift_all": "s_friend",
    "welfare_jindou_tab": "s_welfare",
    "welfare_ad_claim": "s_welfare",
    "welfare_login_claim": "s_welfare",
    "welfare_jindou_task_tab": "s_welfare",
    "world_first_avatar": "s_world",
    "profile_add_friend": "s_world",
}

# 七日礼「当天可领」卡片检测（OpenCV 颜色法，2026-12-29 用户定：
# 当天卡片是亮黄底，其余格子灰绿/暗色，不受亮度差异影响、不用写死每一天位置）
QIRI_YELLOW_LO = (20, 100, 160)     # HSV H,S,V 下限
QIRI_YELLOW_HI = (36, 255, 255)
QIRI_YELLOW_MIN_AREA = 2000.0       # 黄色连通域最小面积(450x864 下当天卡片约 1 万)
QIRI_ROI = (20, 340, 410, 360)      # 七日礼格子区域 x,y,w,h
# 七日礼上方「累计签到」里程碑（2天/4天…）可领时图标右上角有红点
QIRI_MILE_ROI = (160, 250, 280, 100)
QIRI_MILE_RED_MIN_AREA = 15.0

# 桃源免费种植：4 个已开垦深棕色地块精确中心（规范 450x864，连通域分割实测）。
# 流程：点空地 -> 底部种子栏弹 ty_seed1_icon（只认图标匹配位置点击）-> 等 7.5s 成熟 -> 一键收获。
# 只点种子槽1（库存 x190 的免费韭菜苗），绝不碰右侧「前往商城」/桃源币/玉钱。
TY_PLOTS = [(248.0, 462.0), (186.0, 494.0), (311.0, 494.0), (248.0, 525.0)]
# 只有这些页面顶栏显示的才是元宝（桃源顶栏最左是桃源币，不纳入元宝记账）
YB_BAR_PAGES = ("lobby", "daily", "yuanbao_tree", "draw_lot",
                "seven_day_gift", "daily_family_blank")

# 2026-12-30: 固定元宝截图（日报看图用）。每轮在 _write_result 时写 state\yb_daily.png：
#   上半 START = 本轮第一帧「顶栏显示元宝且未变暗」的帧；下半 END = 最后一帧同类帧（关窗之前落盘）。
# 区域为规范 450x864 坐标 (y0, y1, x0, x1)，含元宝图标+4位数字，放大4倍便于直接读数字。
YB_SHOT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state")
YB_SHOT_NAME = "yb_daily.png"
YB_SHOT_CROP = (50, 100, 140, 260)
YB_BAR_ROI = (62, 90, 170, 235)       # 顶栏元宝区亮度测量窗 (y0,y1,x0,x1)
YB_BAR_BRIGHT_MIN = 45.0              # 低于此值=广告/弹窗遮罩压暗帧，不取（亮帧实测 60~86，暗帧 6~20）


def _register_live_targets():
    """Merge the live-engine page states into the Policy target whitelist."""
    fam_states = ["lobby", "daily", "daily_claim", "yuanbao_tree", "draw_lot",
                  "seven_day_gift", "tree", "draw"]
    for t in ("tab_daily", "tab_tree", "tab_draw", "tab_seven"):
        policy_mod.register_target(t, fam_states, category="default", balance_safe=True)
    policy_mod.register_target("team_tab_drum", ["clan_drum"], category="default", balance_safe=True)
    policy_mod.register_target("ty_bag", ["taoyuan"], category="default", balance_safe=True)
    # 2026-12-27 实测：桃源左下角土黄色「↩」返回箭头（规范坐标 46,818，颜色接近草地）
    # → 点击回大厅（真正的桃源退出键；ty_back_btn 那个黄色圆按钮只是切 UI 显示）。
    policy_mod.register_target("ty_exit", ["taoyuan"], category="navigation", balance_safe=True)
    policy_mod.register_target("ty_plot_click", ["taoyuan"], category="default", balance_safe=True)
    policy_mod.register_target("ty_plant_seed1", ["taoyuan"], category="default", balance_safe=True)
    # 元宝树「收获」后的对话框（本次预计收获 3 / 观看广告还可获得 5）：只允许点
    # 金色「领取奖励」(tree_reward_get)，绝不点「狠心放弃」或弹窗 X。
    policy_mod.register_target("tree_reward_get", ["tree_harvest_dialog"],
                               category="default", balance_safe=True)
    # bottom-left back arrow on any page (pure navigation, balance safe)
    policy_mod.register_target("lobby_back", ["*"], category="navigation", balance_safe=True)
    # 2026-12-29 铜币商店
    policy_mod.register_target("copper_tab_click", ["market_free"], category="default", balance_safe=True)
    policy_mod.register_target("copper_card_dj", ["copper_shop"], category="default", balance_safe=True)
    policy_mod.register_target("copper_card_sx", ["copper_shop"], category="default", balance_safe=True)
    policy_mod.register_target("copper_buy", ["copper_shop"], category="default", balance_safe=True)
    policy_mod.register_target("market_entry", ["copper_shop"], category="default", balance_safe=True)
    # 2026-12-30 超值福利（金豆礼包→斗地主金豆任务）
    policy_mod.register_target("welfare_entry", ["daily"], category="default", balance_safe=True)
    policy_mod.register_target("welfare_jindou_tab", ["welfare", "doudizhu"], category="default", balance_safe=True)
    policy_mod.register_target("welfare_jindou_task_tab", ["doudizhu_task"], category="default", balance_safe=True)
    policy_mod.register_target("welfare_ad_claim", ["doudizhu_task"], category="default", balance_safe=True)
    policy_mod.register_target("welfare_login_claim", ["doudizhu_task"], category="default", balance_safe=True)
    # 2026-12-30 世界频道好友申请
    policy_mod.register_target("chat_bar_entry", ["lobby"], category="default", balance_safe=True)
    policy_mod.register_target("world_first_avatar", ["world_friend_req"], category="default", balance_safe=True)
    policy_mod.register_target("profile_add_friend", ["world_friend_req"], category="default", balance_safe=True)
    policy_mod.register_target("profile_close", ["world_friend_req"], category="default", balance_safe=True)
    policy_mod.register_target("lobby_back", ["welfare", "doudizhu", "world_friend_req"],
                               category="navigation", balance_safe=True)
    # 2026-12-30 每日任务页「前往」按钮
    policy_mod.register_target("daily_go", ["daily"], category="navigation", balance_safe=True)


class LiveEngine:
    def __init__(self, *, config, win32, policy, vision, hwnd, pid,
                 evidence_dir, status_path, result_path,
                 stages=None, clock=time.monotonic, sleep=time.sleep, log_fn=None,
                 ocr_log_path=None):
        self.config = config
        self.win32 = win32
        self.policy = policy
        self.vision = vision
        # 2026-12-31 元宝 OCR 按需：recognize(read_yb=False) 先不读元宝，判完页面再决定读不读
        try:
            import inspect as _inspect
            self._vision_supports_read_yb = "read_yb" in _inspect.signature(self.vision.recognize).parameters
        except Exception:
            self._vision_supports_read_yb = False
        self.hwnd = hwnd
        self.pid = pid
        self.evidence_dir = evidence_dir
        self.status_path = status_path
        self.result_path = result_path
        if ocr_log_path is None:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            ocr_log_path = os.path.join(root, "logs", "ocr_results.md")
        self.ocr_log_path = ocr_log_path
        self.clock = clock
        self.sleep = sleep
        self.log_fn = log_fn or (lambda m: None)

        keys = [s["key"] for s in ALL_STAGES]
        if stages:
            # Honor the caller's order (lets `--nodes s_taoyuan,s_daily` test the
            # 桃源 → 大厅 exit path); unknown keys are ignored.
            want = list(stages)
            ordered = []
            for key in want:
                for s in ALL_STAGES:
                    if (s["key"] == key or s["page"] == key) and s not in ordered:
                        ordered.append(s)
            self.stages = ordered
        else:
            self.stages = list(ALL_STAGES)
        self._all_keys = [s["key"] for s in self.stages]

        _register_live_targets()

        self.man = vision.manifest
        self.tmpl = {}
        for n, e in self.man.items():
            if str(e.get("file", "")).startswith(LIVE_PREFIX):
                g = vision._load_template(n)
                if g is not None:
                    self.tmpl[n] = g
        self.log(f"live templates loaded: {len(self.tmpl)}")

        # runtime state
        self.done = set()
        self.stage_acted = set()
        self.daily_skipped = []
        self._load_daily_done()
        self.exhausted = set()
        # 监控用：当前阶段名 + 最近一次 OCR 摘要（上一次运行的不带入本轮）
        self.current_stage = None
        self.last_ocr = None
        self._status_state = "running"
        self._status_phase = None
        self._status_error = None
        # 大厅「日常」入口首击偶发不生效（2026-12-28 r 轮实况）：同一 tmpl 失败 1 次先重试，第 2 次才 exhaust
        self.lobby_entry_miss = {}
        self.click_counts = {}
        self.period_idx = 0
        self.fam_guess = None
        self.last_yb = None
        self.yb_start = None
        self.yb_spend_events = []
        # 固定元宝截图用的两帧（第一帧/最后一帧「顶栏元宝亮着」的规范帧）
        self._yb_first_frame = None
        self._yb_last_frame = None
        # 元宝树金/灰判定与有效浇水计数（2026-12-30）
        self._cur_can = None
        self.tree_water_ok = 0
        self._grey_since = {}
        self.actions_log = []
        self.evidence_files = []
        self.blank_loops = 0
        self.unknown_loops = 0
        self.loading_loops = 0
        self.settle_until = 0.0
        self.clean_streak = {}
        self.ad_wait_s = 0.0
        self.popup_clicks = 0
        self.capture_fail = 0
        self.step = 0
        self.started = clock()
        self.stop_reason = None
        self.ads_seen = 0
        self._click_seq = 0
        self._was_ad = False
        # 桃源免费种植状态机（自计数、不依赖 click_counts[tmpl]）
        self.ty_idx = 0
        self.ty_phase = "open_plot"
        self.ty_wait_until = 0.0
        self.ty_attempts = {}
        self.ty_planted = 0
        self.ty_harvested = 0
        # 元宝树收获闭环台账：点收获 → 弹「领取奖励」→ 看广告 → 关广告 →
        # 「恭喜获得」弹层 → 点空白 → 回读顶栏元宝实涨。缺任一环记「未领到」。
        self.harvest_attempts = []
        self._harvest_cur = None
        self._harvest_seq = 0
        # 2026-12-29 旧 SOP 功能状态
        self.market_armed = False   # 只有点了「免费礼包」卡后才允许点商品详情里的购买
        # self.chest_idx = 0        # 活跃宝箱顺序（在 __init__ 里统一初始化）
        self.chest_idx = 0
        self.copper_armed = False
        self.copper_armed_at = 0.0
        self.copper_buy_count = 0
        self.copper_miss = 0
        # 2026-12-30 超值福利 / 世界频道
        self.welfare_entry_fixed = 0
        self.wf_card_clicked_at = 0.0
        self.wf_task_tab_tries = 0
        self.wf_bean_reopen_tries = 0
        self.world_entry_fixed = 0
        self.world_avatar_tries = 0
        self.world_friend_clicked = False
        self.world_success = False
        self._profile_refs = {}
        try:
            td = os.path.join(getattr(vision, "templates_dir", r"D:\sanguo_daemon\templates"), "live")
            for fn, key in (("profile_add_ref.png", "add"), ("profile_sent_ref.png", "sent")):
                p = os.path.join(td, fn)
                g = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_GRAYSCALE)
                if g is not None:
                    self._profile_refs[key] = (g > 150).astype(np.float32)
        except Exception:
            pass
        # 2026-12-30 每日任务页「前往」白名单（标题模板 + 前往按钮模板，不进 manifest 扫描）
        self._daily_refs = {}
        try:
            td = os.path.join(getattr(vision, "templates_dir", r"D:\sanguo_daemon\templates"), "live")
            for fn, key in DAILY_GO_REF_FILES:
                p = os.path.join(td, fn)
                g = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_GRAYSCALE)
                if g is not None:
                    self._daily_refs[key] = g
        except Exception:
            pass
        self.log(f"daily refs loaded: {sorted(self._daily_refs.keys())}")
        self.daily_go_tried = set()      # 本次运行已点过「前往」的白名单 key
        self.daily_scrolled = 0          # 当前这次进入日常页后已上滑次数
        self.daily_at_bottom = False     # 已滑到底（再拖无变化）
        self._daily_post_gray = None     # 上一轮拖完稳定后的灰帧（判橡胶回弹到底）
        # 2026-12-31 第一步：先把每日任务列表全部 OCR 读下来（第二步筛选明天做）
        self.daily_tasks = {}            # title -> {title, progress, done, cur, total}
        self.daily_scan_collected = False
        self.daily_scan_done = False
        self.daily_scan_scrolled = 0
        self.daily_scan_at_bottom = False
        self.daily_scan_returning = False
        self.daily_scan_top_steps = 0
        self._daily_scan_prev_gray = None
        self._daily_scan_top_gray = None
        # 2027-01-01 第二步：全量任务分选结果（title -> 计划项；summary 落盘）
        self.daily_task_plan = {}
        self.daily_selection = {}
        self._prev_main_page = None

    # ---------------------------------------------------------------- utils
    def log(self, msg):
        try:
            self.log_fn(f"[live {time.strftime('%H:%M:%S')}] {msg}")
        except Exception:
            pass

    def _period(self):
        return f"live_{time.strftime('%Y%m%d')}_{self.period_idx}"

    # ------------------------------------------- 当日已完成阶段持久化
    def _daily_state_path(self):
        return self.config.get("daily_state_path") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "state", "daily_done.json")

    def _load_daily_done(self):
        if not self.config.get("persist_daily_state", True):
            return
        try:
            with open(self._daily_state_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("date") == time.strftime("%Y-%m-%d"):
                keys = [k for k in data.get("done", [])
                        if k in PERSIST_STAGES and k in self._all_keys]
                self.done.update(keys)
                self.daily_skipped = list(keys)
                if keys:
                    self.log(f"today-done skip: {keys}")
        except Exception:
            pass

    def _save_daily_done(self):
        if not self.config.get("persist_daily_state", True):
            return
        try:
            p = self._daily_state_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            data = {"date": time.strftime("%Y-%m-%d"),
                    "done": sorted(k for k in self.done if k in PERSIST_STAGES)}
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
        except Exception as e:
            self.log(f"daily_done save failed: {e}")

    def _daily_yb_state_path(self):
        return self.config.get("daily_yb_state_path") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "state", "daily_yb.json")

    def _update_daily_yb(self, yb_start, yb_end, net, success, halt_reason):
        """按自然日累计元宝净增：当天多次运行（含失败重试）逐段相加。
        返回 {"date","start_yb","end_yb","net_yb"}；测试模式不读不写状态文件。"""
        today = time.strftime("%Y-%m-%d")
        seg_net = net
        if seg_net is None and yb_start is not None and yb_end is not None:
            seg_net = yb_end - yb_start
        cur = {"date": today, "start_yb": yb_start, "end_yb": yb_end, "net_yb": seg_net}
        if not self.config.get("persist_daily_state", True):
            return cur
        path = self._daily_yb_state_path()
        data = None
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as f:
                    old = json.load(f)
                if old.get("date") == today:
                    data = old
        except Exception as e:
            self.log(f"daily_yb state read failed: {e}")
        if data is None:
            data = {"date": today, "start_yb": None, "end_yb": None,
                    "net_yb": None, "segments": []}
        segs = data.get("segments")
        if not isinstance(segs, list):
            segs = []
        # 兼容只有汇总字段、没有 segments 的旧格式：把已有汇总视为当天第一段。
        if not segs and data.get("net_yb") is not None and data.get("date") == today:
            segs.append({"time": "", "start_yb": data.get("start_yb"),
                         "end_yb": data.get("end_yb"),
                         "net_yb": data.get("net_yb"), "legacy": True})
        if yb_start is not None or yb_end is not None or seg_net is not None:
            segs.append({
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "start_yb": yb_start, "end_yb": yb_end,
                "net_yb": seg_net, "success": bool(success),
                "halt_reason": halt_reason,
            })
        if data.get("start_yb") is None and yb_start is not None:
            data["start_yb"] = yb_start
        if yb_end is not None:
            data["end_yb"] = yb_end
        nets = [s.get("net_yb") for s in segs
                if isinstance(s.get("net_yb"), (int, float))]
        data["segments"] = segs
        data["net_yb"] = int(sum(nets)) if nets else None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception as e:
            self.log(f"daily_yb state save failed: {e}")
        return {"date": data.get("date"), "start_yb": data.get("start_yb"),
                "end_yb": data.get("end_yb"), "net_yb": data.get("net_yb")}

    def mark_done(self, key):
        self.done.add(key)
        if key in PERSIST_STAGES and key in getattr(self, "stage_acted", set()):
            self._save_daily_done()

    def _match(self, gray, tmpl, roi):
        th, tw = tmpl.shape[:2]
        if roi:
            x, y, w, h = roi
            sub = gray[y:y + h, x:x + w]
            ox, oy = x, y
        else:
            sub = gray
            ox, oy = 0, 0
        if sub.shape[0] < th or sub.shape[1] < tw:
            return -1.0, (ox, oy)
        r = cv2.matchTemplate(sub, tmpl, cv2.TM_CCOEFF_NORMED)
        _, mx, _, ml = cv2.minMaxLoc(r)
        return float(mx), (ox + int(ml[0]), oy + int(ml[1]))

    def scan(self, gray, can=None):
        hits = {}
        for n, t in self.tmpl.items():
            e = self.man[n]
            score, loc = self._match(gray, t, e.get("roi_can"))
            thr = float(e.get("thresh", 0.7))
            if score < thr:
                continue
            th, tw = t.shape[:2]
            if can is not None and n in COLOR_GATES:
                gate, lim = COLOR_GATES[n]
                if gate == "r_minus_b":
                    patch = can[loc[1]:loc[1] + th, loc[0]:loc[0] + tw]
                    if patch.size:
                        mb = float(patch[:, :, 0].mean())
                        mr = float(patch[:, :, 2].mean())
                        if (mr - mb) < lim:
                            continue
            hits[n] = {"score": round(score, 4),
                       "cx": loc[0] + tw / 2.0, "cy": loc[1] + th / 2.0}
        return hits

    def decide_page(self, obs, hits):
        # 1) popup recognised by VisionEngine (important notice etc.) -> dismiss
        if getattr(obs, "popup", None):
            return "popup:" + str(obs.popup.get("kind", "unknown"))
        # 2) ad overlay: 「关闭广告」 button always shows while the ad is up;
        #    a 「倒计时…s」 label means the ad is still counting down -> do NOT click.
        if "ad_badge" in hits or obs.close_ad_ready:
            if "ad_countdown" in hits:
                return "ad_badge"          # still playing -> wait
            return "ad_finished_ready"     # countdown gone -> click 关闭广告
        # 3) reward popup 「恭喜获得 / 点击空白区域关闭」 (no countdown text involved)
        if "reward_title" in hits or "dismiss_hint" in hits:
            return "reward_popup"
        # 4) 元宝树「收获」之后的对话框：「本次预计收获 3，观看广告还可获得 5」
        #    + 狠心放弃 / 领取奖励。必须认成独立页去点「领取奖励」看广告拿 8；
        #    否则会被当成 yuanbao_tree 再点一次「收获」→ 只拿基础 3
        #    (2026-12-28 实测今天每次只 +3 的根因)。
        if "tree_claim_btn" in hits:
            return "tree_harvest_dialog"
        if "tree_claim_dialog" in hits:
            # 弹窗在、但「领取奖励」模板没命中：不盲点收获/放弃，直接停
            return "tree_harvest_dialog_no_claim"
        lobby_hits = sum(1 for k in LOBBY_KEYS if k in hits)
        if lobby_hits >= 2:
            return "lobby"
        if "ty_harvest_all_btn" in hits or "ty_title" in hits or "ty_bag_btn" in hits:
            return "taoyuan"
        # 2026-12-30 超值福利页 / 斗地主金豆任务弹窗 / 斗地主主页
        if "welfare_title" in hits:
            return "welfare"
        if ("jindou_claim_btn" in hits or "jindou_login_task" in hits
                or "jindou_login_claim" in hits
                or ("jindou_popup_x" in hits and "doudizhu_title" in hits)):
            return "doudizhu_task"
        if "doudizhu_title" in hits or "doudizhu_getbean" in hits:
            return "doudizhu"
        # 2026-12-30 修正：doudizhu_back 是通用左下返回箭头，在战队页/好友页/日常页也会
        # 命中(0.97)，不能单独判 doudizhu（会把点「前往」到的战队页/好友页误判成斗地主）。
        # 它挪到所有具体页面判完之后当兜底（见 decide_page 末尾）。
        if "profile_marker" in hits:
            return "world_friend_req"
        if "drum_hit_btn" in hits or "team_tab_drum" in hits or "team_main_tag" in hits or "clan_title" in hits:
            return "clan_drum"
        # 2026-12-29 铜币商店：商品详情弹窗 X 命中，或铜币页签高亮(底色比折扣页签亮)+商品卡命中
        if "copper_dialog_x" in hits and ("copper_tab" in hits or "market_back" in hits):
            return "copper_shop"
        if ("market_title" in hits or "market_free_btn" in hits) and self._copper_tab_selected(obs):
            return "copper_shop"
        # 2026-12-29：集市「商品详情」弹窗（market_title 被盖住不命中）→ 仍归 market_free 处理
        if "market_buy_btn" in hits or "market_dialog_x" in hits:
            return "market_free"
        if "market_free_btn" in hits or "market_title" in hits:
            return "market_free"
        if "friend_tab_game" in hits or "friend_gift_btn" in hits or "friend_gift_new" in hits or "friend_title" in hits:
            return "friend_social"
        if "world_tab_world" in hits:
            return "world_friend_req"
        if "draw_big_btn" in hits or "page_draw_strip" in hits:
            return "draw_lot"
        if ("tree_harvest_btn" in hits or "tree_water_btn" in hits
                or "page_tree_prod" in hits or "page_tree_prod_b" in hits):
            return "yuanbao_tree"
        if "qiri_claimable" in hits or "page_qiri_sign" in hits:
            return "seven_day_gift"
        if "daily_claim_btn" in hits or "page_daily_hdr" in hits:
            return "daily"
        tabs = sum(1 for k in ("tab_daily", "tab_tree", "tab_draw", "tab_seven") if k in hits)
        if tabs >= 2:
            return "daily_family_blank"
        if "doudizhu_back" in hits:
            return "doudizhu"
        if "daily_back" in hits:
            return "unknown_with_back"
        return "unknown"

    def _mk(self, target_id, cx, cy, category="default", label=None, tmpl=None,
            balance_safe=True, extra=None):
        nx, ny = canonical_to_client_norm(cx, cy)
        d = {"target_id": target_id, "cx": float(cx), "cy": float(cy),
             "nx": float(nx), "ny": float(ny), "category": category,
             "label": label, "tmpl": tmpl, "balance_safe": balance_safe}
        if extra:
            d["extra"] = extra
        return d

    def _stage(self, key):
        for s in self.stages:
            if s["key"] == key:
                return s
        return None

    def _pending_fam(self):
        for s in self.stages:
            if s["page"] in DAILY_FAMILY and s["key"] not in self.done:
                return s
        return None

    def _btn_lit(self, tmpl, h):
        """元宝树按钮是否金色(亮)可点：模板框内 mean(R)-mean(B) >= 阈值。金色≈75，灰色≈1~4。"""
        can = self._cur_can
        t = self.tmpl.get(tmpl)
        if can is None or t is None:
            return True
        th, tw = t.shape[:2]
        x0 = int(round(h["cx"] - tw / 2.0)); y0 = int(round(h["cy"] - th / 2.0))
        x0 = max(0, min(x0, can.shape[1] - tw)); y0 = max(0, min(y0, can.shape[0] - th))
        patch = can[y0:y0 + th, x0:x0 + tw]
        if patch.size == 0:
            return True
        lim = TREE_LIT_GATE.get(tmpl, 40.0)
        return (float(patch[:, :, 2].mean()) - float(patch[:, :, 0].mean())) >= lim

    def _rule_action(self, st, hits):
        for (tmpl, tid, cat, label) in st["rules"]:
            if tmpl in self.exhausted:
                continue
            if tmpl == "tree_water_btn":
                # 浇水按「有效浇水次数」封顶（每日 x/10），外加点击安全上限防死循环
                if self.tree_water_ok >= TREE_WATER_EFFECTIVE_CAP:
                    continue
                if self.click_counts.get(tmpl, 0) >= TREE_WATER_CLICK_SAFETY:
                    continue
            elif self.click_counts.get(tmpl, 0) >= CAPS.get(tmpl, 6):
                continue
            if tmpl in hits:
                h = hits[tmpl]
                if tmpl in TREE_LIT_GATE and not self._btn_lit(tmpl, h):
                    # 灰按钮（冷却中 / 今日次数用完）：绝不点，等它变金
                    t0 = self._grey_since.setdefault(tmpl, self.clock())
                    waited = self.clock() - t0
                    if waited >= TREE_GREY_MAX_WAIT_S:
                        self.exhausted.add(tmpl)
                        self._grey_since.pop(tmpl, None)
                        self.log(f"{tmpl} stayed grey {waited:.1f}s -> exhaust")
                        continue
                    self.log(f"{tmpl} grey (cooldown {waited:.1f}s), wait...")
                    return {"wait": 0.6}
                self._grey_since.pop(tmpl, None)
                return self._mk(tid, h["cx"], h["cy"], category=cat, label=label, tmpl=tmpl)
        return None

    # --------------------------------------------------------- decisions
    def choose_action(self, page, hits, obs):
        if page == "ad_finished_ready":
            if "ad_badge" in hits:
                h = hits["ad_badge"]
                return self._mk("ad_close", h["cx"], h["cy"], category="ad_close",
                                label="ad_close", tmpl="ad_badge")
            xy = obs.close_ad_xy
            return self._mk("ad_close", xy[0] / 1000.0 * 450.0, xy[1] / 1000.0 * 864.0,
                            category="ad_close", label="ad_close", tmpl="close_ad")
        if page == "reward_popup":
            # 「点击空白区域关闭」: the popup is modal, click a blank spot.
            # Must stay OUTSIDE policy STATIC_CHAT_INPUT rect (120,760,300,95)
            # and NOTICE_BODY (160,165,236,110) -> (95, 790) bottom-left blank.
            return self._mk("popup_dismiss_blank", 95.0, 790.0, category="popup_dismiss",
                            label=None, tmpl=None)
        if page.startswith("popup:"):
            pop = obs.popup or {}
            tid = pop.get("target_id") or "popup_dismiss_blank"
            if tid not in policy_mod.TARGET_WHITELIST:
                tid = "popup_dismiss_blank"
            x = float(pop.get("x", 0.0)); y = float(pop.get("y", 0.0))
            return self._mk(tid, x / 1000.0 * 450.0, y / 1000.0 * 864.0,
                            category="popup_dismiss", label=None, tmpl=None)
        if page == "ad_badge":
            return {"wait": 1.0}
        if page == "tree_harvest_dialog":
            if "tree_claim_btn" in self.exhausted:
                # 今日看视频次数已达上限：弹窗还挂着也不盲点其它按钮，交给上层汇报
                return {"fail": "tree_claim_ad_limit"}
            h = hits.get("tree_claim_btn")
            if h is None:
                return {"wait": 0.4}
            if self.click_counts.get("tree_claim_btn", 0) >= CAPS["tree_claim_btn"]:
                return {"fail": "tree_claim_btn_cap"}
            return self._mk("tree_reward_get", h["cx"], h["cy"], category="default",
                            label="领取奖励", tmpl="tree_claim_btn")
        if page == "tree_harvest_dialog_no_claim":
            return {"fail": "tree_harvest_dialog_claim_btn_missing"}
        if page == "daily_family_blank":
            return {"wait": 0.5}
        if page == "unknown_with_back":
            if "daily_back" in hits:
                h = hits["daily_back"]
                return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                                label="返回", tmpl="daily_back")
            return {"fail": "unknown_page_without_back"}
        if page == "lobby":
            for s in self.stages:
                if s["key"] in self.done:
                    continue
                if s["page"] in DAILY_FAMILY:
                    for t in ("lobby_daily", "lobby_daily_b"):
                        if t in hits and t not in self.exhausted:
                            h = hits[t]
                            return self._mk("daily_entry", h["cx"], h["cy"], label="日常", tmpl=t)
                    continue
                if s["page"] == "taoyuan" and "lobby_taoyuan" in hits:
                    h = hits["lobby_taoyuan"]
                    return self._mk("taoyuan_entry", h["cx"], h["cy"], label="桃源", tmpl="lobby_taoyuan")
                if s["page"] in ("market_free", "copper_shop") and "lobby_market" in hits:
                    h = hits["lobby_market"]
                    return self._mk("market_entry", h["cx"], h["cy"], label="集市", tmpl="lobby_market")
                if s["page"] == "clan_drum" and "lobby_team" in hits:
                    h = hits["lobby_team"]
                    return self._mk("drum_entry", h["cx"], h["cy"], label="战队", tmpl="lobby_team")
                if s["page"] == "friend_social" and "lobby_friend" in hits:
                    h = hits["lobby_friend"]
                    return self._mk("friend_entry", h["cx"], h["cy"], label="好友", tmpl="lobby_friend")
                if s["page"] == "welfare":
                    for t in ("lobby_daily", "lobby_daily_b"):
                        if t in hits and t not in self.exhausted:
                            h = hits[t]
                            return self._mk("daily_entry", h["cx"], h["cy"], label="日常(去超值福利)", tmpl=t)
                    continue
                if s["page"] == "world_friend_req":
                    if "chat_bar_entry" in hits and "chat_bar_entry" not in self.exhausted:
                        h = hits["chat_bar_entry"]
                        return self._mk("chat_bar_entry", h["cx"] + 100.0, h["cy"],
                                        label="大厅聊天条", tmpl="chat_bar_entry")
                    if self.world_entry_fixed < 1:
                        self.world_entry_fixed += 1
                        return self._mk("chat_bar_entry", 210.0, 772.0, label="大厅聊天条(固定)", tmpl=None)
                    continue
            if all(k in self.done for k in self._all_keys):
                return "ALL_DONE"
            return {"fail": "lobby_entry_anchor_missing"}
        if page == "welfare":
            return self._welfare_step(hits, obs)
        if page == "doudizhu_task":
            return self._welfare_doudizhu_step(hits, obs)
        if page == "doudizhu":
            return self._welfare_doudizhu_exit(hits, obs)
        if page == "world_friend_req":
            return self._world_step(hits, obs)
        if page == "copper_shop":
            return self._copper_step(hits, obs)
        if page == "market_free":
            return self._market_step(hits)
        if page == "clan_drum":
            return self._clan_step(hits)
        if page == "friend_social":
            return self._friend_step(hits)
        if page in DAILY_FAMILY:
            self.fam_guess = page
            # 2026-12-30 超值福利阶段：在每日任务页点底部「超值福利」入口，先于日常领奖执行
            if page == "daily":
                _sw = self._stage("s_welfare")
                if _sw is not None and _sw["key"] not in self.done:
                    if ("welfare_entry" in hits and "welfare_entry" not in self.exhausted
                            and self.click_counts.get("welfare_entry", 0) < CAPS["welfare_entry"]):
                        h = hits["welfare_entry"]
                        self.clean_streak.pop("s_welfare", None)
                        return self._mk("welfare_entry", h["cx"], h["cy"],
                                        label="超值福利入口", tmpl="welfare_entry")
                    if "welfare_entry" in self.exhausted:
                        self.mark_done("s_welfare")
                        self.log("s_welfare skipped: welfare_entry unreachable")
                    elif self.welfare_entry_fixed < 1:
                        self.welfare_entry_fixed += 1
                        self.clean_streak.pop("s_welfare", None)
                        return self._mk("welfare_entry", 296.0, 800.0,
                                        label="超值福利入口(固定)", tmpl="welfare_entry")
            if page == "daily":
                # 奖励宝箱预览弹窗（未达标/已领宝箱）：先点右上 X 关掉再继续下一个宝箱
                if ("chest_preview_x" in hits and "chest_preview_x" not in self.exhausted
                        and self.click_counts.get("chest_preview_x", 0) < CAPS["chest_preview_x"]):
                    h = hits["chest_preview_x"]
                    return self._mk("popup_dismiss_blank", h["cx"], h["cy"], category="popup_dismiss",
                                    label="关闭奖励宝箱预览", tmpl="chest_preview_x")
                # 观看有礼弹窗（活跃宝箱领取）：先在弹窗内领取/关闭，绝不点被遮住的领奖/宝箱
                if "chest_claim_btn" in hits or "chest_close_x" in hits:
                    dlg = self._chest_dialog_step(hits)
                    if dlg is not None:
                        return dlg
            st = None
            for s in self.stages:
                if s["page"] == page:
                    st = s
                    break
            if st is not None and st["key"] not in self.done:
                if st["key"] == "s_qiri":
                    q = self._qiri_yellow_act(obs)
                    if q is None:
                        q = self._qiri_milestone_act(obs)
                    if q is not None:
                        self.clean_streak.pop(st["key"], None)
                        return q
                act = self._rule_action(st, hits)
                if act is not None:
                    self.clean_streak.pop(st["key"], None)
                    return act
                # 只有 s_daily 排在最后时允许延迟判 done（刚进日常页先切去其它
                # 标签做任务）；s_tree/s_draw/s_qiri 规则耗尽后正常判 done。
                others_pending = any(
                    s["key"] != st["key"] and s["key"] not in self.done
                    for s in self.stages)
                defer_done = (st["key"] == "s_daily" and others_pending)
                # 2026-12-30 每日任务「前往」：无领奖可点时，扫当前视口的白名单任务
                # 点同行「前往」去做（必要时拖动列表看下面）；命中即返回 click/drag
                if page == "daily" and st["key"] == "s_daily" and not others_pending:
                    # 2026-12-31 第一步：先把每日任务全部读下来，再进入筛选/前往
                    if not self.daily_scan_done:
                        scan_act = self._daily_scan_step(obs)
                        if isinstance(scan_act, dict) and "drag" in scan_act:
                            self.clean_streak.pop(st["key"], None)
                            return scan_act
                        if scan_act is not None:
                            self.clean_streak.pop(st["key"], None)
                            return scan_act
                    go = self._daily_go_step(obs)
                    if isinstance(go, dict) and "drag" in go:
                        self.clean_streak.pop(st["key"], None)
                        return go
                    if go is not None:
                        self.clean_streak.pop(st["key"], None)
                        return go
                # 2026-12-29 活跃宝箱 20/40/60/80/100：等其它阶段都做完、日活跃最高时再逐个尝试
                if page == "daily" and not others_pending:
                    ch = self._daily_chest_step(hits)
                    if ch is not None:
                        self.clean_streak.pop(st["key"], None)
                        return ch
                if not defer_done:
                    # A stage is only "done" after TWO consecutive settled frames
                    # show none of its rule anchors (animations / dimmed overlays
                    # otherwise make buttons vanish for a frame).
                    n = self.clean_streak.get(st["key"], 0) + 1
                    self.clean_streak[st["key"]] = n
                    if n < 2:
                        return {"wait": 0.35}
                    self.mark_done(st["key"])
                    self.log(f"stage done: {st['key']} ({st['title']})")
            nxt = self._pending_fam()
            if nxt is not None and nxt["page"] == page:
                # 兜底：当前页规则阶段若刚判 done 后 _pending_fam 仍指回当前页，
                # 选下一个页面不同的未完成日常阶段，绝不原地狂点当前 tab。
                alt = next((s for s in self.stages
                            if s["page"] in DAILY_FAMILY
                            and s["key"] not in self.done
                            and s["page"] != page), None)
                if alt is not None:
                    nxt = alt
                else:
                    nxt = None
            if nxt is None:
                if "daily_back" in hits and self.click_counts.get("daily_back", 0) < CAPS["daily_back"]:
                    h = hits["daily_back"]
                    return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                                    label="返回", tmpl="daily_back")
                return {"fail": "daily_family_back_missing"}
            tab = TAB_FOR_PAGE[nxt["page"]]
            tabs_now = sum(1 for k in TAB_POS if k in hits)
            if self.click_counts.get(tab, 0) >= CAPS.get(tab, 8):
                return {"fail": f"tab_click_cap:{tab}"}
            if tab in hits and tab not in self.exhausted:
                h = hits[tab]
                return self._mk(TAB_CANON[tab], h["cx"], h["cy"], label=tab, tmpl=tab)
            if tabs_now >= 2 and tab not in self.exhausted:
                # bar visible but this icon is in its "selected" look -> fixed pos
                x, y = TAB_POS[tab]
                return self._mk(TAB_CANON[tab], x, y, label=tab, tmpl=tab)
            return {"fail": f"tab_missing:{tab}"}
        if page == "taoyuan":
            st = self._stage("s_taoyuan")
            if st is not None and st["key"] not in self.done:
                return self._taoyuan_step(st, hits)
            # 桃源 is the LAST stage: when nothing is left to do anywhere the
            # run is complete right here (exit from 桃源 is not needed for a
            # successful run).
            if all(k in self.done for k in self._all_keys):
                return "ALL_DONE"
            # 2026-12-27 实测（虚拟桌面，用户提示）：桃源左下角土黄色「↩」返回箭头
            # （规范坐标 46,818，颜色接近草地，不显眼）才是真正的退出键 → 点它回大厅；
            # 之前误判的黄色圆按钮 (ty_back_btn) 只是切 UI 显示。
            if "ty_exit" not in self.exhausted and self.click_counts.get("ty_exit", 0) < CAPS["ty_exit"]:
                return self._mk("ty_exit", 46.0, 818.0, category="navigation",
                                label="桃源返回", tmpl="ty_exit")
            return {"fail": "taoyuan_exit_failed_other_stages_pending"}
        return {"fail": f"unhandled_page:{page}"}

    # ------------------------------------- 旧 SOP 新阶段：集市/战队/好友/宝箱
    def _qiri_yellow_act(self, obs):
        """七日礼：HSV 黄色阈值找当天最黄/最亮的卡片格子，点它底部「可领取」处。"""
        if ("qiri_brightest" in self.exhausted
                or self.click_counts.get("qiri_brightest", 0) >= CAPS["qiri_brightest"]):
            return None
        can = getattr(obs, "canonical_bgr", None)
        if can is None:
            return None
        hsv = cv2.cvtColor(can, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array(QIRI_YELLOW_LO, np.uint8),
                           np.array(QIRI_YELLOW_HI, np.uint8))
        rx, ry, rw, rh = QIRI_ROI
        roi = np.zeros_like(mask)
        roi[ry:ry + rh, rx:rx + rw] = mask[ry:ry + rh, rx:rx + rw]
        cs, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cs:
            return None
        c = max(cs, key=cv2.contourArea)
        area = float(cv2.contourArea(c))
        if area < QIRI_YELLOW_MIN_AREA:
            return None
        bx, by, bw, bh = cv2.boundingRect(c)
        if bw < 50 or bh < 50:
            return None
        px = float(bx + bw / 2.0)
        py = float(by + bh - 14.0)   # 卡片底部「可领取」文字带
        self.log(f"qiri yellow card area={area:.0f} bbox=({bx},{by},{bw},{bh}) -> ({px:.0f},{py:.0f})")
        return self._mk("daily_claim", px, py, label="七日礼可领取(最黄格)", tmpl="qiri_brightest")

    def _qiri_milestone_act(self, obs):
        """累计签到里程碑：图标右上角红点 → 点该图标中心（红点左下约 (-20,+16)）。"""
        if ("qiri_milestone" in self.exhausted
                or self.click_counts.get("qiri_milestone", 0) >= CAPS["qiri_milestone"]):
            return None
        can = getattr(obs, "canonical_bgr", None)
        if can is None:
            return None
        hsv = cv2.cvtColor(can, cv2.COLOR_BGR2HSV)
        rx, ry, rw, rh = QIRI_MILE_ROI
        sub = hsv[ry:ry + rh, rx:rx + rw]
        m1 = cv2.inRange(sub, np.array((0, 120, 120), np.uint8), np.array((10, 255, 255), np.uint8))
        m2 = cv2.inRange(sub, np.array((168, 120, 120), np.uint8), np.array((180, 255, 255), np.uint8))
        mask = cv2.bitwise_or(m1, m2)
        cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best = None
        for c in cs:
            a = float(cv2.contourArea(c))
            if a >= QIRI_MILE_RED_MIN_AREA and (best is None or a > best[0]):
                bx, by, bw, bh = cv2.boundingRect(c)
                best = (a, rx + bx + bw / 2.0, ry + by + bh / 2.0)
        if best is None:
            return None
        a, dx, dy = best
        px, py = dx - 20.0, dy + 16.0
        self.log(f"qiri milestone red dot area={a:.0f} at ({dx:.0f},{dy:.0f}) -> click ({px:.0f},{py:.0f})")
        return self._mk("daily_claim", px, py, label="累计签到里程碑", tmpl="qiri_milestone")

    def _market_step(self, hits):
        """集市免费礼包：仅点免费卡(market_free_btn) → 商品详情里 0 价购买 → 返回。
        market_armed 保证只有紧跟在「免费礼包卡」之后才允许点购买按钮，绝不买其它商品。"""
        st = self._stage("s_market")
        if "market_buy_btn" in hits or "market_dialog_x" in hits:
            if (self.market_armed and "market_buy_btn" in hits
                    and self.click_counts.get("market_buy_btn", 0) < CAPS["market_buy_btn"]):
                h = hits["market_buy_btn"]
                return self._mk("market_free_buy", h["cx"], h["cy"],
                                label="免费礼包购买(0价)", tmpl="market_buy_btn")
            if "market_dialog_x" in hits and self.click_counts.get("market_dialog_x", 0) < CAPS["market_dialog_x"]:
                self.market_armed = False
                h = hits["market_dialog_x"]
                return self._mk("popup_dismiss_blank", h["cx"], h["cy"], category="popup_dismiss",
                                label="关闭商品详情", tmpl="market_dialog_x")
            return {"wait": 0.4}
        if st is not None and st["key"] not in self.done:
            act = self._rule_action(st, hits)
            if act is not None:
                self.clean_streak.pop(st["key"], None)
                return act
            n = self.clean_streak.get(st["key"], 0) + 1
            self.clean_streak[st["key"]] = n
            if n < 2:
                return {"wait": 0.35}
            self.mark_done(st["key"])
            self.log(f"stage done: {st['key']} ({st['title']})")
        sc = self._stage("s_copper")
        if (sc is not None and sc["key"] not in self.done and "copper_tab" in hits
                and "copper_tab" not in self.exhausted
                and self.click_counts.get("copper_tab", 0) < CAPS["copper_tab"]):
            h = hits["copper_tab"]
            return self._mk("copper_tab_click", h["cx"], h["cy"], label="铜币商店tab", tmpl="copper_tab")
        if "market_back" in hits and self.click_counts.get("market_back", 0) < CAPS["market_back"]:
            h = hits["market_back"]
            return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                            label="集市返回", tmpl="market_back")
        return {"fail": "market_back_missing"}

    @staticmethod
    def _copper_tab_selected(obs):
        can = getattr(obs, "canonical_bgr", None)
        if can is None:
            return False
        try:
            reg = can[122:146, 216:296]
            return float(reg.mean()) > 96.0
        except Exception:
            return False

    @staticmethod
    def _copper_buy_blob(obs):
        """铜币商品详情弹窗里的金色价格/购买按钮：HSV 最大金色连通域中心（排除无弹窗时的大块背景）。"""
        can = getattr(obs, "canonical_bgr", None)
        if can is None:
            return None
        try:
            x0, y0, w, h = 140, 500, 200, 95
            hsv = cv2.cvtColor(can[y0:y0 + h, x0:x0 + w], cv2.COLOR_BGR2HSV)
            m = cv2.inRange(hsv, np.array([12, 60, 140], np.uint8), np.array([35, 255, 255], np.uint8))
            m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
            n, _lab, st, _c = cv2.connectedComponentsWithStats(m, 8)
            best = None
            for i in range(1, n):
                x, y, ww, hh, a = st[i]
                if a < 1500 or a > 8000 or ww < 60 or ww > 160 or hh < 20 or hh > 60:
                    continue
                if best is None or a > best[0]:
                    best = (int(a), x0 + x + ww / 2.0, y0 + y + hh / 2.0)
            if best is None:
                return None
            return (float(best[1]), float(best[2]))
        except Exception:
            return None

    def _copper_step(self, hits, obs):
        """铜币商店：点铜币页签 → 点将卡(800) → 商品详情金色购买 → 升星丹(1200) → 返回。
        购买动作带 extra.copper_spend（Policy 按 2000 铜币日上限与 enable_copper_spend 管控）。"""
        st = self._stage("s_copper")
        now = self.clock()
        if st is not None and st["key"] not in self.done:
            blob = self._copper_buy_blob(obs)
            if (self.copper_armed and blob is not None
                    and self.copper_buy_count < len(COPPER_BUYS)):
                return self._mk("copper_buy", blob[0], blob[1], label="铜币购买", tmpl=None,
                                balance_safe=True, extra={"copper_spend": True})
            if (not self.copper_armed and "copper_dialog_x" in hits
                    and "copper_dialog_x" not in self.exhausted
                    and self.click_counts.get("copper_dialog_x", 0) < CAPS["copper_dialog_x"]):
                self.copper_armed = False
                h = hits["copper_dialog_x"]
                return self._mk("popup_dismiss_blank", h["cx"], h["cy"], category="popup_dismiss",
                                label="关闭铜币商品详情", tmpl="copper_dialog_x")
            if self.copper_armed and now - self.copper_armed_at > 8.0:
                self.copper_armed = False
            if not self.copper_armed:
                if self.copper_buy_count < len(COPPER_BUYS):
                    for want, wlabel in COPPER_BUYS:
                        if want in hits and self.click_counts.get(want, 0) < 1:
                            h = hits[want]
                            self.copper_miss = 0
                            self.copper_armed = True
                            self.copper_armed_at = now
                            return self._mk(want, h["cx"], h["cy"], label=wlabel, tmpl=want)
                    # 卡片都未出现（已购/售罄）：最多等 10 帧后离开
                    self.copper_miss += 1
                    if self.copper_miss < 10:
                        return {"wait": 0.5}
            else:
                return {"wait": 0.4}
            n = self.clean_streak.get(st["key"], 0) + 1
            self.clean_streak[st["key"]] = n
            if n < 2:
                return {"wait": 0.35}
            self.mark_done(st["key"])
            self.log(f"stage done: {st['key']} ({st['title']}, bought={self.copper_buy_count})")
        if "market_back" in hits and self.click_counts.get("market_back", 0) < CAPS["market_back"]:
            h = hits["market_back"]
            return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                            label="铜币商店返回", tmpl="market_back")
        return {"fail": "copper_back_missing"}

    # ------------------------------------- 2026-12-30 超值福利 / 世界频道
    def _welfare_step(self, hits, obs):
        """超值福利页：只点「金豆礼包」同卡片「前往」（锚点+偏移），
        不碰日礼包/周礼包/免广告卡/元宝树加速等任何其它卡片。"""
        st = self._stage("s_welfare")
        if st is not None and st["key"] not in self.done:
            if ("welfare_jindou_card" in hits and "welfare_jindou_card" not in self.exhausted
                    and self.click_counts.get("welfare_jindou_card", 0) < CAPS["welfare_jindou_card"]):
                h = hits["welfare_jindou_card"]
                bx = h["cx"] + WELFARE_JINDOU_DX
                by = h["cy"] + WELFARE_JINDOU_DY
                self.clean_streak.pop("s_welfare", None)
                self.wf_card_clicked_at = self.clock()
                return self._mk("welfare_jindou_tab", bx, by,
                                label="金豆礼包前往", tmpl="welfare_jindou_card")
            n = self.clean_streak.get("s_welfare", 0) + 1
            self.clean_streak["s_welfare"] = n
            if n < 2:
                return {"wait": 0.35}
            self.mark_done("s_welfare")
            self.log("stage done: s_welfare (未发现金豆礼包卡片，跳过)")
        if "welfare_back" in hits and self.click_counts.get("welfare_back", 0) < CAPS["welfare_back"]:
            h = hits["welfare_back"]
            return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                            label="超值福利返回", tmpl="welfare_back")
        return {"fail": "welfare_back_missing"}

    def _welfare_doudizhu_step(self, hits, obs):
        """斗地主「金豆任务」弹窗：广告tab 领取(3次，每次看广告)→任务tab 登录游戏领取→X关闭。
        绝不点开始匹配/商店/付费入口。"""
        st = self._stage("s_welfare")
        if st is None or st["key"] in self.done:
            if "jindou_popup_x" in hits and "jindou_popup_x" not in self.exhausted \
                    and self.click_counts.get("jindou_popup_x", 0) < CAPS["jindou_popup_x"]:
                h = hits["jindou_popup_x"]
                return self._mk("popup_dismiss_blank", h["cx"], h["cy"], category="popup_dismiss",
                                label="关闭金豆任务", tmpl="jindou_popup_x")
            return {"wait": 0.4}
        if ("jindou_claim_btn" in hits and "jindou_claim_btn" not in self.exhausted
                and self.click_counts.get("jindou_claim_btn", 0) < CAPS["jindou_claim_btn"]):
            h = hits["jindou_claim_btn"]
            self.clean_streak.pop("s_welfare", None)
            return self._mk("welfare_ad_claim", h["cx"], h["cy"],
                            label="金豆广告领取", tmpl="jindou_claim_btn")
        if ("jindou_login_claim" in hits and "jindou_login_claim" not in self.exhausted
                and self.click_counts.get("jindou_login_claim", 0) < CAPS["jindou_login_claim"]):
            h = hits["jindou_login_claim"]
            self.clean_streak.pop("s_welfare", None)
            return self._mk("welfare_login_claim", h["cx"], h["cy"],
                            label="金豆登录领取", tmpl="jindou_login_claim")
        if "jindou_login_task" in hits:
            # 已在任务tab：若登录领取按钮不在（今天已领过）则走收尾
            n = self.clean_streak.get("s_welfare", 0) + 1
            self.clean_streak["s_welfare"] = n
            if n < 2:
                return {"wait": 0.35}
        elif self.wf_task_tab_tries < 2:
            # 广告tab 领取耗尽/不在：切到左下「任务」tab 找登录游戏领取
            self.wf_task_tab_tries += 1
            self.clean_streak.pop("s_welfare", None)
            return self._mk("welfare_jindou_task_tab", 36.0, 740.0,
                            label="切到金豆任务tab", tmpl=None)
        else:
            n = self.clean_streak.get("s_welfare", 0) + 1
            self.clean_streak["s_welfare"] = n
            if n < 2:
                return {"wait": 0.35}
        if ("jindou_popup_x" in hits and "jindou_popup_x" not in self.exhausted
                and self.click_counts.get("jindou_popup_x", 0) < CAPS["jindou_popup_x"]):
            self.mark_done("s_welfare")
            self.log(f"stage done: s_welfare (金豆任务: 广告领取{self.click_counts.get('jindou_claim_btn', 0)}次, "
                     f"登录领取{self.click_counts.get('jindou_login_claim', 0)}次)")
            h = hits["jindou_popup_x"]
            return self._mk("popup_dismiss_blank", h["cx"], h["cy"], category="popup_dismiss",
                            label="关闭金豆任务", tmpl="jindou_popup_x")
        return {"wait": 0.4}

    def _welfare_doudizhu_exit(self, hits, obs):
        """斗地主主页：若金豆任务弹窗没弹出则点「获取金豆」打开；完成后点左下返回箭头回大厅。"""
        st = self._stage("s_welfare")
        if st is not None and st["key"] not in self.done:
            if (self.wf_bean_reopen_tries < 1 and "doudizhu_getbean" in hits
                    and "doudizhu_getbean" not in self.exhausted):
                self.wf_bean_reopen_tries += 1
                h = hits["doudizhu_getbean"]
                return self._mk("welfare_jindou_tab", h["cx"], h["cy"],
                                label="获取金豆", tmpl="doudizhu_getbean")
            if self.clock() - self.wf_card_clicked_at < 6.0:
                return {"wait": 0.4}
        if ("doudizhu_back" in hits and "doudizhu_back" not in self.exhausted
                and self.click_counts.get("doudizhu_back", 0) < CAPS["doudizhu_back"]):
            h = hits["doudizhu_back"]
            return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                            label="斗地主返回", tmpl="doudizhu_back")
        if self.click_counts.get("doudizhu_back", 0) == 0 and "doudizhu_back" in self.exhausted:
            return self._mk("lobby_back", 38.0, 790.0, category="navigation",
                            label="斗地主返回(固定)", tmpl=None)
        return {"fail": "doudizhu_back_missing"}

    def _profile_btn_state(self, obs):
        """资料卡右侧「加好友」vs「申请中」文字二值化相关分类（灰度模板区分度不够）。"""
        can = getattr(obs, "canonical_bgr", None)
        if can is None or not self._profile_refs:
            return None
        try:
            g = cv2.cvtColor(can[300:336, 374:424], cv2.COLOR_BGR2GRAY)
            cur = (g > 150).astype(np.float32)
            def ncorr(x, y):
                x = x - x.mean(); y = y - y.mean()
                d = float(np.sqrt((x * x).sum() * (y * y).sum()))
                return float((x * y).sum() / d) if d > 0 else 0.0
            sa = ncorr(cur, self._profile_refs["add"]) if "add" in self._profile_refs else -1.0
            ss = ncorr(cur, self._profile_refs["sent"]) if "sent" in self._profile_refs else -1.0
            if max(sa, ss) < 0.75 or abs(sa - ss) < 0.15:
                return None
            return "add" if sa > ss else "sent"
        except Exception:
            return None

    def _world_step(self, hits, obs):
        """世界频道好友申请：大厅聊天条→世界tab(默认)→点玩家头像→资料卡加好友→关资料卡→关聊天浮层。
        只点头像/加好友/空白/关闭X，绝不点输入框、发送、聊天内容链接。"""
        st = self._stage("s_world")
        if st is None or st["key"] in self.done:
            if "chat_overlay_x" in hits and "chat_overlay_x" not in self.exhausted \
                    and self.click_counts.get("chat_overlay_x", 0) < CAPS["chat_overlay_x"]:
                h = hits["chat_overlay_x"]
                return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                                label="关闭聊天浮层", tmpl="chat_overlay_x")
            return {"wait": 0.4}
        # 资料卡已打开
        if "profile_marker" in hits:
            if not self.world_friend_clicked:
                pstate = self._profile_btn_state(obs)
                self.log(f"world profile btn state={pstate}")
                if pstate == "add" and self.click_counts.get("profile_add_friend", 0) < CAPS["profile_add_friend"]:
                    self.world_friend_clicked = True
                    self.world_success = True
                    self.clean_streak.pop("s_world", None)
                    return self._mk("profile_add_friend", 401.0, 303.0,
                                    label="加好友", tmpl="profile_add_friend")
            # 关闭资料卡：点卡片外空白处回聊天浮层（不点举报/任何链接）
            return self._mk("profile_close", 410.0, 650.0, label="关闭资料卡", tmpl=None)
        # 聊天浮层
        if self.world_success:
            if ("chat_overlay_x" in hits and "chat_overlay_x" not in self.exhausted
                    and self.click_counts.get("chat_overlay_x", 0) < CAPS["chat_overlay_x"]):
                self.mark_done("s_world")
                self.log("stage done: s_world (已发送好友申请)")
                h = hits["chat_overlay_x"]
                return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                                label="关闭聊天浮层", tmpl="chat_overlay_x")
            return {"wait": 0.4}
        if self.world_avatar_tries < len(WORLD_AVATAR_POS):
            x, y = WORLD_AVATAR_POS[self.world_avatar_tries]
            self.world_avatar_tries += 1
            self.clean_streak.pop("s_world", None)
            return self._mk("world_first_avatar", x, y, label="世界频道玩家头像", tmpl=None)
        # 多个头像都已是申请中/好友：收尾离开
        if ("chat_overlay_x" in hits and "chat_overlay_x" not in self.exhausted
                and self.click_counts.get("chat_overlay_x", 0) < CAPS["chat_overlay_x"]):
            self.mark_done("s_world")
            self.log(f"stage done: s_world (尝试{self.world_avatar_tries}个头像均无加好友按钮，跳过)")
            h = hits["chat_overlay_x"]
            return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                            label="关闭聊天浮层", tmpl="chat_overlay_x")
        return {"fail": "world_chat_close_missing"}

    def _clan_step(self, hits):
        """战队擂鼓：战鼓页点擂鼓最多 10 次；未在战鼓 tab 时先点战鼓 tab（模板或固定坐标）。"""
        st = self._stage("s_clan")
        if st is not None and st["key"] not in self.done:
            if ("drum_hit_btn" in hits and "drum_hit_btn" not in self.exhausted
                    and self.click_counts.get("drum_hit_btn", 0) < CAPS["drum_hit_btn"]):
                h = hits["drum_hit_btn"]
                self.clean_streak.pop(st["key"], None)
                return self._mk("drum_hit", h["cx"] + DRUM_HIT_DX, h["cy"] + DRUM_HIT_DY,
                                label="擂鼓", tmpl="drum_hit_btn")
            if "team_tab_drum" in hits and "team_tab_drum" not in self.exhausted \
                    and self.click_counts.get("team_tab_drum", 0) < CAPS["team_tab_drum"]:
                h = hits["team_tab_drum"]
                self.clean_streak.pop(st["key"], None)
                return self._mk("team_tab_drum", h["cx"], h["cy"], label="战鼓tab", tmpl="team_tab_drum")
            if getattr(self, "team_tab_tries", 0) < 2 and self.click_counts.get("drum_hit_btn", 0) == 0:
                self.team_tab_tries = getattr(self, "team_tab_tries", 0) + 1
                self.clean_streak.pop(st["key"], None)
                x, y = CLAN_DRUM_TAB_POS
                return self._mk("team_tab_drum", x, y, label="战鼓tab(固定)", tmpl=None)
            n = self.clean_streak.get(st["key"], 0) + 1
            self.clean_streak[st["key"]] = n
            if n < 2:
                return {"wait": 0.35}
            self.mark_done(st["key"])
            self.log(f"stage done: {st['key']} ({st['title']})")
        if "clan_back" in hits and self.click_counts.get("clan_back", 0) < CAPS["clan_back"]:
            h = hits["clan_back"]
            return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                            label="战队返回", tmpl="clan_back")
        return {"fail": "clan_back_missing"}

    def _friend_step(self, hits):
        """好友互动：切到游戏好友 tab → 点一次一键赠送（送友情点）。"""
        st = self._stage("s_friend")
        if st is not None and st["key"] not in self.done:
            # friend_gift_new 与 friend_gift_btn 现在是同一张「一键赠送」金按钮图，
            # 两者计数合并只允许点 1 次（2026-12-30 修复旧模板裁成「获赠记录》」文字的错）
            used = (self.click_counts.get("friend_gift_btn", 0)
                    + self.click_counts.get("friend_gift_new", 0))
            for gname in ("friend_gift_btn", "friend_gift_new"):
                if (gname in hits and gname not in self.exhausted
                        and used < CAPS["friend_gift_btn"]):
                    h = hits[gname]
                    self.clean_streak.pop(st["key"], None)
                    return self._mk("friend_gift_all", h["cx"], h["cy"], label="一键赠送",
                                    tmpl="friend_gift_btn")
            if ("friend_tab_game" in hits and "friend_tab_game" not in self.exhausted
                    and self.click_counts.get("friend_tab_game", 0) < CAPS["friend_tab_game"]):
                h = hits["friend_tab_game"]
                self.clean_streak.pop(st["key"], None)
                return self._mk("friend_tab_game", h["cx"], h["cy"], label="游戏好友tab", tmpl="friend_tab_game")
            n = self.clean_streak.get(st["key"], 0) + 1
            self.clean_streak[st["key"]] = n
            if n < 2:
                return {"wait": 0.35}
            self.mark_done(st["key"])
            self.log(f"stage done: {st['key']} ({st['title']})")
        if "friend_back" in hits and self.click_counts.get("friend_back", 0) < CAPS["friend_back"]:
            h = hits["friend_back"]
            return self._mk("lobby_back", h["cx"], h["cy"], category="navigation",
                            label="好友返回", tmpl="friend_back")
        return {"fail": "friend_back_missing"}

    # --------------------------------------- 每日任务「前往」白名单 + 拖动
    def _rearm_stage(self, key):
        """把「前往」要做活的阶段重新置为未完成，清掉上次留下的耗尽标记/点击计数。"""
        self.done.discard(key)
        self.clean_streak.pop(key, None)
        for t in DAILY_GO_REARM_TEMPLATES.get(key, ()):
            self.exhausted.discard(t)
            self.click_counts.pop(t, None)
        if key == "s_clan":
            self.team_tab_tries = 0
        self.stage_acted.discard(key)

    # ---------------------------------------- 每日任务 OCR 全量读取（第一步）
    def _daily_tasks_path(self):
        return self.config.get("daily_tasks_path") or os.path.join(
            os.path.dirname(self._daily_state_path()), "daily_tasks.json")

    def _merge_daily_tasks(self, tasks):
        """把当前视口 OCR 到的任务并进当日任务表；同名任务保留非空进度。"""
        for t in (tasks or []):
            title = (t.get("title") or "").strip()
            if not title:
                continue
            prev = self.daily_tasks.get(title)
            if prev is None:
                self.daily_tasks[title] = {
                    "title": title,
                    "progress": t.get("progress") or "",
                    "cur": t.get("cur"),
                    "total": t.get("total"),
                    "done": bool(t.get("done")),
                    "score": t.get("score", 0.0),
                }
            else:
                if t.get("progress"):
                    prev["progress"] = t["progress"]
                    prev["cur"] = t.get("cur")
                    prev["total"] = t.get("total")
                    prev["done"] = bool(t.get("done"))
                prev["score"] = max(float(prev.get("score") or 0.0),
                                    float(t.get("score") or 0.0))

    @staticmethod
    def _classify_daily_task(task):
        """按分选规则判定单条任务：allowed 才做；红线/未列入默认跳过。"""
        title = str((task or {}).get("title") or "").strip()
        done = bool((task or {}).get("done"))
        for pat, reason in DAILY_TASK_BLOCK_RULES:
            if pat.search(title):
                return {"selected": False, "status": "blocked", "kind": "",
                        "target": "", "reason": reason}
        for pat, kind, target in DAILY_TASK_SELECT_RULES:
            if pat.search(title):
                if done:
                    return {"selected": True, "status": "done", "kind": kind,
                            "target": target, "reason": "已完成"}
                status = "pending_handler" if kind == "handler" else "todo"
                reason = ("待接入%s执行" % target) if kind == "handler" else ("由%s负责" % target)
                return {"selected": True, "status": status, "kind": kind,
                        "target": target, "reason": reason}
        return {"selected": False, "status": "skipped", "kind": "",
                "target": "", "reason": "未列入可做清单"}

    def _build_daily_selection(self):
        """全量扫描结束后生成分选结果：selected/todo/pending/skipped 与逐条计划。"""
        plan = {}
        selected = []
        todo = []
        pending = []
        skipped = []
        for title, t in self.daily_tasks.items():
            c = self._classify_daily_task(t)
            item = {
                "title": title,
                "progress": t.get("progress") or "",
                "done": bool(t.get("done")),
                "selected": c["selected"],
                "status": c["status"],
                "kind": c["kind"],
                "target": c["target"],
                "reason": c["reason"],
            }
            plan[title] = item
            if item["selected"]:
                selected.append(title)
                if item["status"] == "todo":
                    todo.append({"title": title, "target": item["target"],
                                 "kind": item["kind"]})
                elif item["status"] == "pending_handler":
                    todo.append({"title": title, "target": item["target"],
                                 "kind": item["kind"]})
                    pending.append({"title": title, "target": item["target"]})
            else:
                skipped.append({"title": title, "reason": item["reason"],
                                "status": item["status"]})
        self.daily_task_plan = plan
        self.daily_selection = {
            "version": DAILY_TASK_SELECT_VERSION,
            "selected": selected,
            "todo": todo,
            "pending_handler": pending,
            "skipped": skipped,
            "by_title": plan,
        }
        self.log(f"daily selection: 选中 {len(selected)} 条（待做 {len(todo)}，"
                 f"其中待接入处理器 {len(pending)}），跳过 {len(skipped)} 条")
        for title in selected:
            it = plan[title]
            self.log(f"  daily select[{it['status']}/{it['target'] or it['kind']}] "
                     f"{title} {it['progress'] or '-'}")
        for it in skipped:
            self.log(f"  daily skip[{it['status']}] {it['title']}: {it['reason']}")

    def _save_daily_tasks(self):
        tasks = list(self.daily_tasks.values())
        if not self.daily_selection:
            self._build_daily_selection()
        payload = {
            "date": time.strftime("%Y-%m-%d"),
            "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(tasks),
            "tasks": tasks,
            "selection": self.daily_selection,
        }
        path = self._daily_tasks_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception as e:
            self.log(f"daily tasks save failed: {e}")
        self.log(f"daily tasks read: {len(tasks)} 条 -> {path}")
        for i, t in enumerate(tasks, 1):
            state = "已完成" if t.get("done") else (
                "未完成" if t.get("progress") else "进度未知")
            self.log(f"  daily[{i}] {t['title']} {t.get('progress') or '-'} {state}")

    def _finish_daily_scan_collect(self):
        if self.daily_scan_collected:
            return
        self.daily_scan_collected = True
        self._save_daily_tasks()
        self.daily_scan_returning = True

    def _finish_daily_scan_done(self):
        if not self.daily_scan_collected:
            self.daily_scan_collected = True
            self._save_daily_tasks()
        self.daily_scan_returning = False
        self.daily_scan_done = True
        # 回到顶部后复位「前往」流程的滚动状态，让后续从第一屏重新扫
        self.daily_scrolled = 0
        self.daily_at_bottom = False
        self._daily_post_gray = None
        self.log(f"daily scan done: {len(self.daily_tasks)} 条 → 回到列表顶部，"
                 f"开始原有筛选/前往流程")

    def _daily_scan_step(self, obs):
        """第一步：OCR 当前视口任务 → 上滑一屏 → 到底读全 → 下滑回顶部。"""
        can = getattr(obs, "canonical_bgr", None) if obs is not None else None
        if can is None:
            return None
        if self.daily_scan_returning:
            if self.daily_scan_top_steps >= DAILY_SCAN_TOP_MAX:
                self._finish_daily_scan_done()
                return None
            return {"drag": "scan_down"}
        if self.daily_scan_at_bottom:
            self._finish_daily_scan_collect()
            return {"drag": "scan_down"}
        view = self.daily_scan_scrolled + 1
        try:
            tasks = self.vision.read_daily_tasks(can)
            self._record_ocr(f"每日任务扫描（第{view}屏）",
                             self._daily_tasks_to_ocr_lines(tasks))
        except Exception as e:
            self.log(f"daily scan OCR exception: {e}")
            self._record_ocr(f"每日任务扫描（第{view}屏）", [f"OCR 异常: {e}"])
            tasks = []
        self._merge_daily_tasks(tasks)
        self.log(f"daily scan view #{self.daily_scan_scrolled + 1}: OCR {len(tasks)} 条"
                 f"（累计 {len(self.daily_tasks)}）")
        if self.daily_scan_scrolled >= DAILY_SCAN_MAX_SCROLL:
            self.daily_scan_at_bottom = True
            self._finish_daily_scan_collect()
            return {"drag": "scan_down"}
        return {"drag": "scan_up"}

    def _do_daily_scan_drag(self, pre_gray, direction):
        """第一步全量读取专用拖动：direction='up' 上滑看下面；'down' 滑回顶部。"""
        if direction == "up":
            (x0, y0), (x1, y1) = DAILY_DRAG_FROM_TO
        else:
            (x0, y0), (x1, y1) = DAILY_SCAN_TOP_FROM_TO
        nx0, ny0 = canonical_to_client_norm(x0, y0)
        nx1, ny1 = canonical_to_client_norm(x1, y1)
        try:
            self.win32.drag_client(self.hwnd, nx0, ny0, nx1, ny1)
        except Exception as e:
            self.log(f"daily scan drag({direction}) failed: {e}")
            if direction == "up":
                self.daily_scan_at_bottom = True
            else:
                self._finish_daily_scan_done()
            return "drag"
        pg = pre_gray.astype(np.int16)
        if direction == "up":
            self.daily_scan_scrolled += 1
            t0 = self.clock()
            moved = False
            diff = 0.0
            while self.clock() - t0 < 2.0:
                self.sleep(0.12)
                try:
                    fr = self.win32.capture(self.hwnd)
                    can = cv2.resize(fr.bgr, (450, 864), interpolation=cv2.INTER_AREA)
                    g = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY).astype(np.int16)
                except Exception:
                    continue
                diff = float(np.mean(np.abs(g - pg)))
                if diff > 1.2:
                    moved = True
                    break
            if not moved:
                self.daily_scan_at_bottom = True
                self.log(f"daily scan drag #{self.daily_scan_scrolled}: no change "
                         f"(diff={diff:.2f}) -> bottom")
                return "drag"
            self.settle_until = self.clock() + 0.6
            self.sleep(0.45)
            try:
                fr2 = self.win32.capture(self.hwnd)
                can2 = cv2.resize(fr2.bgr, (450, 864), interpolation=cv2.INTER_AREA)
                g2 = cv2.cvtColor(can2, cv2.COLOR_BGR2GRAY).astype(np.int16)
                prev = self._daily_scan_prev_gray
                d2 = (float(np.mean(np.abs(g2 - prev)))
                      if prev is not None and prev.shape == g2.shape else None)
                self._daily_scan_prev_gray = g2
                if d2 is not None and d2 <= 1.5:
                    self.daily_scan_at_bottom = True
                    self.log(f"daily scan drag #{self.daily_scan_scrolled}: moved"
                             f"(diff={diff:.2f}) but same as previous stable "
                             f"(diff={d2:.2f}) -> bottom")
                    return "drag"
            except Exception:
                pass
            self.log(f"daily scan drag #{self.daily_scan_scrolled}: moved (diff={diff:.2f})")
            return "drag"
        # down: 滑回顶部
        self.daily_scan_top_steps += 1
        t0 = self.clock()
        moved = False
        diff = 0.0
        while self.clock() - t0 < 1.5:
            self.sleep(0.12)
            try:
                fr = self.win32.capture(self.hwnd)
                can = cv2.resize(fr.bgr, (450, 864), interpolation=cv2.INTER_AREA)
                g = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY).astype(np.int16)
            except Exception:
                continue
            diff = float(np.mean(np.abs(g - pg)))
            if diff > 1.2:
                moved = True
                break
        if not moved:
            self.log(f"daily scan return-top #{self.daily_scan_top_steps}: no change "
                     f"(diff={diff:.2f}) -> top")
            self._finish_daily_scan_done()
            return "drag"
        self.sleep(0.45)
        try:
            fr2 = self.win32.capture(self.hwnd)
            can2 = cv2.resize(fr2.bgr, (450, 864), interpolation=cv2.INTER_AREA)
            g2 = cv2.cvtColor(can2, cv2.COLOR_BGR2GRAY).astype(np.int16)
            prev = self._daily_scan_top_gray
            d2 = (float(np.mean(np.abs(g2 - prev)))
                  if prev is not None and prev.shape == g2.shape else None)
            self._daily_scan_top_gray = g2
            if d2 is not None and d2 <= 1.5:
                self.log(f"daily scan return-top #{self.daily_scan_top_steps}: same as "
                         f"previous stable (diff={d2:.2f}) -> top")
                self._finish_daily_scan_done()
                return "drag"
        except Exception:
            pass
        if self.daily_scan_top_steps >= DAILY_SCAN_TOP_MAX:
            self._finish_daily_scan_done()
        return "drag"

    def _daily_go_step(self, obs):
        """每日任务页：在「前往」按钮列找与白名单标题同行的「前往」→ 点它去做任务。
        当前视口没有候选 → 返回 {"drag": True} 交给 _iteration 上滑一屏；
        滑到底 / 滑够次数 → None（交给后续活跃宝箱与收尾）。
        白名单外的任务一律不点。"""
        can = getattr(obs, "canonical_bgr", None) if obs is not None else None
        go_t = self._daily_refs.get("go") if getattr(self, "_daily_refs", None) else None
        if go_t is None or can is None:
            return None
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        x, y, w, h = DAILY_GO_ROI
        sub = gray[y:y + h, x:x + w]
        th, tw = go_t.shape[:2]
        if sub.shape[0] <= th or sub.shape[1] <= tw:
            return None
        r = cv2.matchTemplate(sub, go_t, cv2.TM_CCOEFF_NORMED)
        rr = r.copy()
        go_pts = []
        while True:
            _, mx, _, ml = cv2.minMaxLoc(rr)
            if mx < DAILY_GO_THRESH:
                break
            go_pts.append((float(mx), float(x + ml[0] + tw / 2.0),
                           float(y + ml[1] + th / 2.0)))
            a = max(0, ml[1] - 28)
            b = min(rr.shape[0], ml[1] + 29)
            rr[a:b, :] = -1.0     # 同一按钮的下移峰值抑制（行高约 101，按钮高 38）
        tx, ty, tw3, th3 = DAILY_TITLE_ROI
        tsub = gray[ty:ty + th3, tx:tx + tw3]
        for key, stage_key in DAILY_GO_WHITELIST.items():
            if key in self.daily_go_tried:
                continue
            t = self._daily_refs.get(key)
            if t is None:
                continue
            th2, tw2 = t.shape[:2]
            if tsub.shape[0] <= th2 or tsub.shape[1] <= tw2:
                continue
            tr = cv2.matchTemplate(tsub, t, cv2.TM_CCOEFF_NORMED)
            _, tmx, _, tml = cv2.minMaxLoc(tr)
            if float(tmx) < DAILY_TITLE_THRESH:
                continue
            tcy = ty + tml[1] + th2 / 2.0
            best = None
            for (sc, cx, cy) in go_pts:
                if abs(cy - tcy) <= DAILY_GO_ROW_DY and (
                        best is None or abs(cy - tcy) < abs(best[2] - tcy)):
                    best = (sc, cx, cy)
            if best is None:
                continue      # 标题在但同行没有「前往」（已完成/已领奖行）
            self.daily_go_tried.add(key)
            self._rearm_stage(stage_key)
            self.log(f"daily go: '{key}' title={float(tmx):.3f} -> 前往 "
                     f"({best[1]:.0f},{best[2]:.0f}) rearm {stage_key}")
            return self._mk("daily_go", best[1], best[2], category="navigation",
                            label=f"前往({key})", tmpl="daily_go_btn")
        # 当前视口没有可做任务 → 上滑列表（也可能已经到底）
        if self.daily_at_bottom or self.daily_scrolled >= DAILY_MAX_SCROLL:
            return None
        return {"drag": True}

    def _do_daily_drag(self, pre_gray):
        """拖动每日任务列表上滑一屏。
        判定到底：①拖前后帧差≤1.2（纹丝不动）；②列表到底后继续拖会橡胶回弹，
        拖中帧“变了”但回弹后与上一轮稳定帧一致 → 也判到底。"""
        (x0, y0), (x1, y1) = DAILY_DRAG_FROM_TO
        nx0, ny0 = canonical_to_client_norm(x0, y0)
        nx1, ny1 = canonical_to_client_norm(x1, y1)
        try:
            self.win32.drag_client(self.hwnd, nx0, ny0, nx1, ny1)
        except Exception as e:
            self.log(f"daily drag failed: {e}")
            self.daily_at_bottom = True
            return "idle"
        self.daily_scrolled += 1
        pg = pre_gray.astype(np.int16)
        t0 = self.clock()
        moved = False
        diff = 0.0
        while self.clock() - t0 < 2.0:
            self.sleep(0.12)
            try:
                fr = self.win32.capture(self.hwnd)
            except Exception:
                continue
            can = cv2.resize(fr.bgr, (450, 864), interpolation=cv2.INTER_AREA)
            g = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY).astype(np.int16)
            diff = float(np.mean(np.abs(g - pg)))
            if diff > 1.2:
                moved = True
                break
        if not moved:
            self.daily_at_bottom = True
            self.log(f"daily drag #{self.daily_scrolled}: no change (diff={diff:.2f}) -> at bottom")
            return "drag"
        self.settle_until = self.clock() + 0.6
        self.sleep(0.45)   # 等惯性滚动/回弹结束，取稳定帧
        try:
            fr2 = self.win32.capture(self.hwnd)
            can2 = cv2.resize(fr2.bgr, (450, 864), interpolation=cv2.INTER_AREA)
            g2 = cv2.cvtColor(can2, cv2.COLOR_BGR2GRAY).astype(np.int16)
            prev = getattr(self, "_daily_post_gray", None)
            d2 = (float(np.mean(np.abs(g2 - prev)))
                  if prev is not None and prev.shape == g2.shape else None)
            self._daily_post_gray = g2
            if d2 is not None and d2 <= 1.5:
                self.daily_at_bottom = True
                self.log(f"daily drag #{self.daily_scrolled}: moved(diff={diff:.2f}) but same as "
                         f"previous stable frame (diff={d2:.2f}) -> at bottom")
                return "drag"
        except Exception:
            pass
        self.log(f"daily drag #{self.daily_scrolled}: moved (diff={diff:.2f})")
        return "drag"

    def _chest_dialog_step(self, hits):
        """观看有礼弹窗：点「领取」；领取按钮灰掉/不在时点右上 X 关闭。"""
        if ("chest_claim_btn" in hits and "chest_claim_btn" not in self.exhausted
                and self.click_counts.get("chest_claim_btn", 0) < CAPS["chest_claim_btn"]):
            h = hits["chest_claim_btn"]
            return self._mk("claim_confirm", h["cx"], h["cy"], label="观看有礼领取", tmpl="chest_claim_btn")
        if ("chest_close_x" in hits and "chest_close_x" not in self.exhausted
                and self.click_counts.get("chest_close_x", 0) < CAPS["chest_close_x"]):
            h = hits["chest_close_x"]
            return self._mk("popup_dismiss_blank", h["cx"], h["cy"], category="popup_dismiss",
                            label="关闭观看有礼", tmpl="chest_close_x")
        return {"wait": 0.4}

    def _daily_chest_step(self, hits):
        """每日任务页顶部活跃宝箱 20/40/60/80/100：按固定中心顺序各试一次。
        点中「可领」宝箱会弹观看有礼（由 _chest_dialog_step 接管）；锁住的宝箱点了无事发生也继续下一个。"""
        if self.chest_idx >= len(CHEST_POS):
            return None
        i = self.chest_idx
        self.chest_idx += 1
        x, y = CHEST_POS[i]
        tid = f"active_chest_{CHEST_IDS[i]}"
        return self._mk(tid, x, y, label=f"活跃宝箱{CHEST_IDS[i]}", tmpl=None)

    # ------------------------------------------------- 桃源免费种植状态机
    def _taoyuan_finish(self):
        self.mark_done("s_taoyuan")
        self.log(f"stage done: s_taoyuan (桃源免费种植 {self.ty_planted} 次，"
                 f"一键收获 {self.ty_harvested} 次)")

    def _taoyuan_step(self, st, hits):
        """点指定空地 -> 确认 ty_seed1_icon 出现 -> 点图标种免费种子 -> 等熟 -> 一键收获。
        所有动作 tmpl=None（不触发 _iteration 的 no-change 自动 exhaust），由自计数和
        阶段超时兜底防死循环。绝不点「前往商城」(370,596) 或任何桃源商城物品。
        """
        # 安全兜底：若误开「商品详情」购买弹窗，只点右上 X 关闭（绝不点购买），不计种植次数。
        bx0 = hits.get("ty_buy_dialog_x")
        if bx0 is not None:
            self.ty_phase = "open_plot"
            self.log("taoyuan buy-dialog detected -> close via X (never buy)")
            return self._mk("popup_dismiss_blank", float(bx0["cx"]), float(bx0["cy"]),
                            category="default", label="关闭购买弹窗", tmpl=None)

        if self.ty_idx >= len(TY_PLOTS):
            self._taoyuan_finish()
            # 若还有别的阶段（如 s_daily）未完成，继续走下面的 ty_exit 回大厅逻辑
            return self._taoyuan_after_done()

        px, py = TY_PLOTS[self.ty_idx]
        now = self.clock()

        if self.ty_phase == "open_plot":
            # 点空地打开种子栏；若上一块收获后栏残留导致本次未弹出，允许隔 3.5s 补点一次再放弃
            self.ty_phase = "seed"
            self.ty_wait_until = now + 4.0
            self.ty_open_retries = 0
            return self._mk("ty_plot_click", px, py, category="default",
                            label="桃源点空地", tmpl=None)

        if self.ty_phase == "seed":
            # 种子栏垂直位置会浮动，用「前往商城」信号锚点(cx,cy)的固定相对偏移(-286,-9)
            # 定位左侧槽1库存种子图标中心（两档高度实图均验证命中槽1）；x 微调避开重复令牌。
            # 绝不点击「前往商城」本身，也绝不点槽2（x0 会弹出购买弹窗）。
            hbar = hits.get("ty_seedbar_open")
            if hbar is not None:
                tx = float(hbar["cx"]) - 286.0 + float(self.ty_idx % 3) * 2.0
                ty_ = float(hbar["cy"]) - 9.0
                self.ty_phase = "grow"
                self.ty_wait_until = now + 8.0
                self.ty_planted += 1
                self.log(f"taoyuan plot {self.ty_idx} ({px:.0f},{py:.0f}) bar open -> slot1 ({tx:.0f},{ty_:.0f})")
                return self._mk("ty_plant_seed1", tx, ty_,
                                category="default", label="种免费种子", tmpl=None)
            if now < self.ty_wait_until:
                return {"wait": 0.4}
            # 首次 4 秒未弹出且尚未补点过：补点一次该地块再等 4 秒，仍不行才换下一地防死循环
            if getattr(self, "ty_open_retries", 0) < 1:
                self.ty_open_retries = 1
                self.ty_wait_until = now + 4.0
                self.log(f"taoyuan plot {self.ty_idx} ({px:.0f},{py:.0f}) no bar yet -> retry plot click once")
                return self._mk("ty_plot_click", px + 2.0, py, category="default",
                                label="桃源补点空地", tmpl=None)
            self.log(f"taoyuan plot {self.ty_idx} ({px:.0f},{py:.0f}) seed bar not detected, skip")
            self.ty_idx += 1
            self.ty_phase = "open_plot"
            if self.ty_idx >= len(TY_PLOTS):
                self._taoyuan_finish()
                return self._taoyuan_after_done()
            return {"wait": 0.2}

        if self.ty_phase == "grow":
            if now < self.ty_wait_until:
                return {"wait": 0.5}
            self.ty_phase = "harvest"
            self.ty_attempts[("harvest", self.ty_idx)] = 0
            return {"wait": 0.2}

        if self.ty_phase == "harvest":
            h = hits.get("ty_harvest_all_btn")
            if h is not None:
                self.ty_harvested += 1
                self.ty_wait_until = now + 2.0
                self.ty_phase = "post_harvest"
                return self._mk("ty_harvest_all", float(h["cx"]) + float(self.ty_idx % 3),
                                h["cy"], category="default", label="一键收获", tmpl=None)
            n = self.ty_attempts.get(("harvest", self.ty_idx), 0) + 1
            self.ty_attempts[("harvest", self.ty_idx)] = n
            if n > 8:
                # 找不到一键收获按钮也推进下一块，避免卡死
                self.ty_wait_until = 0.0
                self.ty_phase = "post_harvest"
            return {"wait": 0.4}

        if self.ty_phase == "post_harvest":
            if now < self.ty_wait_until:
                return {"wait": 0.4}
            self.ty_idx += 1
            self.ty_phase = "open_plot"
            return {"wait": 0.2}

        # 未知内部状态兜底复位
        self.ty_phase = "open_plot"
        return {"wait": 0.3}

    def _taoyuan_after_done(self):
        if all(k in self.done for k in self._all_keys):
            return "ALL_DONE"
        if "ty_exit" not in self.exhausted and self.click_counts.get("ty_exit", 0) < CAPS["ty_exit"]:
            return self._mk("ty_exit", 46.0, 818.0, category="navigation",
                            label="桃源返回", tmpl="ty_exit")
        return {"fail": "taoyuan_exit_failed_other_stages_pending"}

    # --------------------------------------------- 元宝树收获闭环台账
    def _begin_harvest_attempt(self):
        if self._harvest_cur is not None:
            self._finish_harvest_attempt(delta=None, note="superseded_by_next_harvest")
        self._harvest_seq += 1
        self._harvest_cur = {
            "id": self._harvest_seq, "ts": time.strftime("%H:%M:%S"),
            "t0": self.clock(), "yb_before": self.last_yb,
            "dialog_seen": False, "claim_clicked": False,
            "ad_seen": False, "ad_closed": False, "reward_popup_seen": False,
        }
        self.log(f"tree harvest #{self._harvest_seq} begin yb_before={self.last_yb}")

    def _observe_harvest(self, page, obs, can=None):
        """每帧调用：记录这条收获走到了闭环的哪一环并在顶栏实涨时结案。"""
        cur = self._harvest_cur
        if cur is None:
            return
        if page == "tree_harvest_dialog":
            cur["dialog_seen"] = True
        elif page in ("ad_badge", "ad_finished_ready"):
            cur["ad_seen"] = True
        elif page == "reward_popup":
            cur["reward_popup_seen"] = True
        if page in YB_BAR_PAGES and obs.yb is not None:
            if cur["yb_before"] is None:
                cur["yb_before"] = obs.yb
            else:
                delta = obs.yb - cur["yb_before"]
                if delta > 0:
                    self._finish_harvest_attempt(delta=delta, can=can)
                    return
        if self.clock() - cur["t0"] > 45.0:
            self._finish_harvest_attempt(delta=None, note="timeout_45s", can=can)

    def _finish_harvest_attempt(self, delta=None, note=None, can=None):
        cur = self._harvest_cur
        if cur is None:
            return
        self._harvest_cur = None
        missing = []
        if not cur["dialog_seen"]:
            missing.append("未见领取奖励弹窗")
        if not cur["claim_clicked"]:
            missing.append("未点领取奖励")
        if not cur["ad_seen"]:
            missing.append("未看广告")
        if not cur["ad_closed"]:
            missing.append("未关广告")
        if not cur["reward_popup_seen"]:
            missing.append("未见恭喜获得")
        if delta is None or delta <= 0:
            missing.append("顶栏元宝未涨")
        elif delta < TREE_HARVEST_FULL_DELTA:
            missing.append(f"只涨{delta}(应+{TREE_HARVEST_FULL_DELTA})")
        ok = not missing
        rec = {"id": cur["id"], "ts": cur["ts"], "yb_before": cur["yb_before"],
               "delta": delta, "ok": ok, "missing": missing, "note": note}
        self.harvest_attempts.append(rec)
        self.log(f"tree harvest #{cur['id']} {'OK' if ok else 'FAIL'} delta={delta} "
                 f"missing={missing or '无'}" + (f" note={note}" if note else ""))
        if not ok and can is not None:
            self._save_ev(f"harvest_fail{cur['id']}", can)

    # ------------------------------------------------------------ evidence
    def _write_yb_shot(self):
        """固定元宝截图 state\\yb_daily.png（关窗之前落盘，供日报直接看图读元宝数）。
        上半 START=本轮第一帧顶栏元宝，下半 END=最后一帧顶栏元宝，各裁顶栏放大4倍。"""
        y0, y1, x0, x1 = YB_SHOT_CROP
        panels = []
        for tag, fr in (("START", self._yb_first_frame), ("END", self._yb_last_frame)):
            if fr is None:
                continue
            crop = fr[y0:y1, x0:x1]
            big = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
            strip = np.zeros((30, big.shape[1], 3), np.uint8)
            cv2.putText(strip, tag, (6, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                        (0, 255, 255), 2, cv2.LINE_AA)
            panels.append(np.vstack([strip, big]))
        if not panels:
            self.log("yb shot: no yuanbao-bar frame captured, skip")
            return
        gap = np.zeros((12, panels[0].shape[1], 3), np.uint8)
        parts = []
        for i, p in enumerate(panels):
            if i:
                parts.append(gap)
            parts.append(p)
        img = np.vstack(parts)
        try:
            os.makedirs(YB_SHOT_DIR, exist_ok=True)
            dst = os.path.join(YB_SHOT_DIR, YB_SHOT_NAME)
            tmp = os.path.join(YB_SHOT_DIR, YB_SHOT_NAME + ".tmp.png")
            cv2.imencode(".png", img)[1].tofile(tmp)
            os.replace(tmp, dst)
            self.log(f"yb shot written -> {dst} size={img.shape[1]}x{img.shape[0]}")
        except Exception as e:
            self.log(f"yb shot write fail: {e}")

    def _save_ev(self, tag, can):
        try:
            os.makedirs(self.evidence_dir, exist_ok=True)
            # 2026-12-31: 证据帧改存 .jpg（质量 82）以压缩体积
            name = f"{self._click_seq:03d}_{tag}.jpg"
            p = os.path.join(self.evidence_dir, name)
            write_image(p, can)
            self.evidence_files.append(name)
        except Exception:
            pass

    def _append_ocr_md(self, kind, lines, ts):
        path = self.ocr_log_path
        if not path:
            return
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
        body = list(lines or [])
        if not body:
            body = ["（无结果）"]
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"## {stamp} {kind}\n")
            for ln in body:
                f.write(f"- {str(ln).replace(chr(10), ' ')}\n")
            f.write("\n")

    def _record_ocr(self, kind, lines):
        """记录一次 OCR 结果：追加到 logs/ocr_results.md，并刷新状态供监控窗读取。"""
        now = time.time()
        lines = [str(x) for x in (lines or [])]
        self.last_ocr = {
            "ts": now,
            "kind": str(kind),
            "summary": lines,
        }
        try:
            self._append_ocr_md(kind, lines, now)
        except Exception as e:
            self.log(f"ocr md append failed: {e}")
        try:
            self._write_status(self._status_state, phase=self._status_phase,
                               error=self._status_error)
        except Exception:
            pass

    def _daily_tasks_to_ocr_lines(self, tasks):
        lines = []
        for t in (tasks or []):
            title = str(t.get("title") or "").strip()
            if not title:
                continue
            state = "已完成" if t.get("done") else (
                "未完成" if t.get("progress") else "进度未知")
            lines.append(f"{title} {t.get('progress') or '-'} {state}")
        return lines or ["（未识别到任务）"]

    def _update_stage_for_page(self, page):
        key = None
        for s in self.stages:
            if s.get("page") == page:
                key = s.get("key")
                break
        if key is None and page == "doudizhu_task":
            if any(s.get("key") == "s_welfare" for s in self.stages):
                key = "s_welfare"
        if key and key != self.current_stage:
            self.current_stage = key
            self._write_status("running")

    def _write_status(self, state, phase=None, error=None):
        try:
            self._status_state = state
            self._status_phase = phase
            self._status_error = error
            st = {
                "pid": os.getpid(), "mode": "live",
                "state": state, "phase": phase or state,
                "clicks": int(getattr(self.policy, "total_clicks", 0)),
                "yb_start": self.yb_start, "yb_last": self.last_yb,
                "done": sorted(self.done), "last_error": error,
                "stage": self.current_stage,
                "ocr_last": self.last_ocr,
                "heartbeat_ts": time.time(),
            }
            tmp = self.status_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.status_path)
        except Exception:
            pass

    def _write_result(self, success, halt_reason):
        if self._harvest_cur is not None:
            self._finish_harvest_attempt(delta=None, note="run_end_unresolved")
        # 关窗之前把固定元宝截图落盘（START/END）
        try:
            self._write_yb_shot()
        except Exception as e:
            self.log(f"yb shot exception: {e}")
        yb_end = self.last_yb
        net = None
        if self.yb_start is not None and yb_end is not None:
            net = yb_end - self.yb_start
        day_yb = {"date": time.strftime("%Y-%m-%d"), "start_yb": self.yb_start,
                  "end_yb": yb_end, "net_yb": net}
        try:
            day_yb = self._update_daily_yb(self.yb_start, yb_end, net,
                                          success, halt_reason)
            self.log(f"daily yb accum {day_yb.get('date')}: "
                     f"{day_yb.get('start_yb')}->{day_yb.get('end_yb')} "
                     f"net={day_yb.get('net_yb')} (this run {self.yb_start}->"
                     f"{yb_end} net={net})")
        except Exception as e:
            self.log(f"daily_yb accum exception: {e}")
        th_ok = sum(1 for r in self.harvest_attempts if r.get("ok"))
        th_delta = sum((r.get("delta") or 0) for r in self.harvest_attempts if r.get("ok"))
        res = {
            "success": bool(success),
            "mode": "live",
            "start_yb": self.yb_start, "end_yb": yb_end, "net_yb": net,
            "day_start_yb": day_yb.get("start_yb"),
            "day_end_yb": day_yb.get("end_yb"),
            "day_net_yb": day_yb.get("net_yb"),
            "day_yb": day_yb,
            "halt_reason": halt_reason,
            "duration_s": round(self.clock() - self.started, 1),
            "clicks": int(getattr(self.policy, "total_clicks", 0)),
            "total_proposed": int(getattr(self.policy, "total_proposed", 0)),
            "ads_seen": self.ads_seen,
            "popup_dismissed": self.popup_clicks,
            "stages_done": sorted(self.done),
            "stages_skipped_today": sorted(self.daily_skipped),
            "click_counts": dict(self.click_counts),
            "yb_spend_events": self.yb_spend_events,
            "tree_harvests": self.harvest_attempts,
            "tree_harvest_summary": {"attempts": len(self.harvest_attempts),
                                     "full_ok": th_ok,
                                     "full_delta_sum": th_delta},
            "tree_water_effective": self.tree_water_ok,
            "actions": self.actions_log[-400:],
            "evidence_files": self.evidence_files[:400],
            "evidence_dir": self.evidence_dir,
            "policy_audit_tail": getattr(self.policy, "audit_log", [])[-40:],
        }
        try:
            tmp = self.result_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.result_path)
        except Exception:
            pass
        return res

    # --------------------------------------------------------------- loop
    def _bind(self):
        info = self.win32.get_window_info(self.hwnd)
        if info is None:
            raise SafetyError("window gone")
        try:
            dpi = int(self.win32.get_window_dpi(self.hwnd))
        except Exception:
            dpi = int(getattr(info, "dpi", 96) or 96)
        self.policy.bind_window(self.hwnd, info.pid, info.client_size[0], info.client_size[1],
                                dpi, tuple(info.client_rect))

    def _wait_change(self, pre_gray, timeout_s=5.0):
        """After an executed click: poll until the canonical frame changes.
        2026-12-29: 观察窗 3s -> 5s（元宝树浇水广告加载慢于 3s 会被误判无变化而 exhaust）。"""
        t0 = self.clock()
        last_can = None
        while self.clock() - t0 < timeout_s:
            self.sleep(0.12)
            try:
                fr = self.win32.capture(self.hwnd)
            except Exception:
                continue
            can = cv2.resize(fr.bgr, (450, 864), interpolation=cv2.INTER_AREA)
            g = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY).astype(np.int16)
            diff = float(np.mean(np.abs(g - pre_gray)))
            last_can = can
            if diff > 1.2:
                return True, diff, last_can
        return False, diff if last_can is not None else 0.0, last_can

    def run(self):
        self.started = self.clock()
        # 清掉上一轮遗留的固定元宝截图，避免本轮没取到帧时被误读成今天的数
        try:
            stale = os.path.join(YB_SHOT_DIR, YB_SHOT_NAME)
            if os.path.exists(stale):
                os.remove(stale)
        except Exception:
            pass
        max_runtime = float(self.config.get("max_runtime_s", 900))
        max_clicks = int(self.config.get("max_clicks", 150))
        self._write_status("running")
        self.log(f"engine start hwnd={self.hwnd} stages={self._all_keys} "
                 f"max_runtime={max_runtime}s max_clicks={max_clicks}")
        result = None
        halt = None
        try:
            self._bind()
        except Exception as e:
            halt = f"bind_failed:{e}"
        idle_waits = 0
        while halt is None:
            if self.policy.halted:
                halt = self.policy.halt_code or "policy_halted"
                break
            if self.clock() - self.started > max_runtime:
                halt = "runtime_exceeded"
                break
            if int(self.policy.total_clicks) >= max_clicks:
                halt = "max_clicks_reached"
                break
            try:
                out = self._iteration(max_clicks)
            except Exception as e:
                import traceback
                self.log("iteration exception: " + traceback.format_exc())
                halt = f"exception:{type(e).__name__}:{e}"
                break
            if out == "done":
                break
            if isinstance(out, str) and out.startswith("fatal:"):
                halt = out.split(":", 1)[1]
                break
            if out == "idle":
                idle_waits += 1
                if idle_waits > 40:
                    halt = "too_many_idle_waits"
                    break
            else:
                idle_waits = 0
        success = halt is None
        result = self._write_result(success, halt)
        self._write_status("finished" if success else "failed", phase=halt or "done", error=halt)
        self.log(f"engine end success={success} halt={halt} clicks={result['clicks']} "
                 f"yb {self.yb_start}->{self.last_yb} net={result['net_yb']} done={sorted(self.done)}")
        return result

    def _iteration(self, max_clicks):
        self.step += 1
        t0 = self.clock()
        try:
            frame = self.win32.capture(self.hwnd)
        except (CaptureError, SafetyError, Exception) as e:
            self.capture_fail += 1
            self.log(f"capture fail #{self.capture_fail}: {e}")
            self.sleep(0.4)
            return "idle" if self.capture_fail < 6 else "fatal:capture_failed"
        self.capture_fail = 0
        # feed the external-input monitor (GetLastInputInfo based)
        try:
            self.win32.external_input_active()
        except Exception:
            pass
        try:
            if self._vision_supports_read_yb:
                obs = self.vision.recognize(frame, read_yb=False)
            else:
                obs = self.vision.recognize(frame)
        except Exception as e:
            self.log(f"vision exception: {e}")
            self.sleep(0.3)
            return "idle"
        can = obs.canonical_bgr
        self._cur_can = can          # 元宝树按钮金/灰判定用当前规范帧
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY).astype(np.uint8)
        hits = self.scan(gray, can)
        page = self.decide_page(obs, hits)
        self._update_stage_for_page(page)
        # 2026-12-31 用户指示「OCR 根本不用每帧都跑」：元宝读数改按需触发。
        #   只在「顶栏确实显示元宝」的页面(YB_BAR_PAGES) 且顶栏未被广告/弹窗压暗时读一次；
        #   广告页/弹窗/桃源/福利等页面完全不跑 OCR（广告页单帧省 ~330ms，
        #   否则识别+扫描 >400ms 会顶穿 Policy 的 max_frame_age_ms 帧龄闸 → stale_frame）。
        if self._vision_supports_read_yb and page in YB_BAR_PAGES:
            try:
                by0, by1, bx0, bx1 = YB_BAR_ROI
                if float(gray[by0:by1, bx0:bx1].mean()) >= YB_BAR_BRIGHT_MIN:
                    yb_v, yb_sc = self.vision.read_yuanbao(can)
                    if yb_v is None:
                        yb_v2, yb_sc2 = self.vision.read_yuanbao(can, loose=True)
                        if yb_v2 is not None:
                            yb_v, yb_sc = yb_v2, yb_sc2
                    obs.yb = yb_v
                    obs.yb_score = yb_sc
                    self._record_ocr("元宝识别", [
                        f"元宝 {yb_v}" if yb_v is not None else "未识别到元宝",
                        f"置信度 {float(yb_sc or 0.0):.2f}",
                    ])
            except Exception as e:
                self.log(f"yb read exception: {e}")
        # 元宝树收获闭环台账：每帧登记走到了哪一环（弹窗/广告/恭喜获得/顶栏实涨）
        try:
            self._observe_harvest(page, obs, can)
        except Exception as e:
            self.log(f"observe_harvest exception: {e}")

        # After any click the UI is often mid-animation or mid-load on the very
# next frame (dark harvest animation, dimmed buttons, page painting, selected
# tab glow).  Do not classify / click anything until the settle window ends.
        # Popups are the exception: they may show up immediately.
        if self.clock() < self.settle_until and not page.startswith("popup:"):
            self.sleep(0.25)
            return "waited"

        # 元宝数监测（只读观察，只写记录/日报/结果 JSON）：
        # 2026-12-28 用户指示「保留监测元宝数，但先打断它，先把主体做好」——
        # 读数不再联动 PolicyKernel 余额熔断（避免一次读数抖动把整轮主流程打断）；
        # 需要时 config["yuanbao_guard_enabled"]=True（或 run_live --yuanbao-guard）可接回。
        # 只在顶栏显示元宝的页面记账（桃源页顶栏是桃源币，不在此列）。
        # 固定元宝截图取帧：只在「顶栏显示元宝」的页面、且顶栏没被广告/弹窗遮罩压暗时登记
        if page in YB_BAR_PAGES:
            try:
                by0, by1, bx0, bx1 = YB_BAR_ROI
                if float(gray[by0:by1, bx0:bx1].mean()) >= YB_BAR_BRIGHT_MIN:
                    if self._yb_first_frame is None:
                        self._yb_first_frame = can.copy()
                    self._yb_last_frame = can.copy()
            except Exception:
                pass

        if obs.yb is not None and page in YB_BAR_PAGES:
            prev = self.last_yb
            if self.yb_start is None:
                self.yb_start = obs.yb
            if prev is not None and obs.yb < prev:
                ev = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": prev, "to": obs.yb,
                      "delta": obs.yb - prev, "step": self.step}
                self.yb_spend_events.append(ev)
                self.log(f"!!! yb decrease {prev} -> {obs.yb} (observe-only)")
            self.last_yb = obs.yb
            if self.config.get("yuanbao_guard_enabled", False):
                self.policy.set_balances({"yuanbao": obs.yb})
                if self.policy.halted:
                    return "fatal:" + (self.policy.halt_code or "policy_halt_balance")

        noise_only = all(k.startswith("toast_") or k == "anchor_exit_power" for k in hits)
        if page == "unknown" and (not hits or noise_only):
            # 启动加载页 / 登录 toast（如「服务器维护中，请稍后再试」黑胶囊会误中 toast_nothing）：
            # 不当作可交互页面，给足约40s让游戏完成登录或自动重试。
            self.unknown_loops += 1
            if self.unknown_loops > 45:  # ~40s
                self._save_ev("unknown_page", can)
                return "fatal:unknown_page"
            if self.unknown_loops in (1, 10, 20, 30, 40):
                self.log(f"loading/unknown page, waiting… ({self.unknown_loops})")
                self._save_ev("loading", can)
            self._write_status("running", phase="loading")
            self.sleep(0.8)
            return "waited"
        self.unknown_loops = 0

        # A daily-family page was recognised (header/strip visible) but its
        # bottom tab bar has not painted yet -> still loading, don't judge it.
        if page in DAILY_FAMILY:
            tabs_now = sum(1 for k in ("tab_daily", "tab_tree", "tab_draw", "tab_seven") if k in hits)
            rule_hit = False
            for st in self.stages:
                if st["page"] == page:
                    for (tmpl, _tid, _cat, _lab) in st["rules"]:
                        if tmpl in hits:
                            rule_hit = True
            if not rule_hit and tabs_now < 2:
                page = "page_loading"
        if page == "page_loading":
            self.loading_loops += 1
            if self.loading_loops > 24:  # ~12 s
                self._save_ev("loading_timeout", can)
                return "fatal:page_loading_timeout"
            self._write_status("running", phase="page_loading")
            self.sleep(0.5)
            return "waited"
        self.loading_loops = 0

        if page == "daily_family_blank":
            self.blank_loops += 1
            if self.blank_loops > 8:
                self._save_ev("unrecognized", can)
                return "fatal:daily_family_page_unrecognized"
        else:
            self.blank_loops = 0

        if page == "ad_badge":
            if not self._was_ad:
                self.ads_seen += 1
                self._was_ad = True
                self.log(f"ad playing (ads_seen={self.ads_seen})")
            self.ad_wait_s += self.clock() - t0
            if self.ad_wait_s > 95.0:
                self._save_ev("ad_timeout", can)
                return "fatal:ad_wait_timeout"
            self._write_status("running", phase="ad_playing")
            self.sleep(1.0)
            return "waited"
        self.ad_wait_s = 0.0
        self._was_ad = False

        # 2026-12-30 主页面切换跟踪：进入日常页（从别的页面/刚启动）时复位
        # 「前往」列表的滚动状态（列表重新打开回到顶部）
        if page not in TRANSIENT_PAGES and not page.startswith("popup:"):
            if page == "daily" and self._prev_main_page != "daily":
                self.daily_scrolled = 0
                self.daily_at_bottom = False
                self._daily_post_gray = None
            self._prev_main_page = page

        self.policy.set_page(page, True, frame, [])

        act = self.choose_action(page, hits, obs)
        if act == "ALL_DONE":
            self._save_ev("done", can)
            return "done"
        if isinstance(act, dict) and "wait" in act:
            self.sleep(float(act["wait"]))
            return "idle"
        if isinstance(act, dict) and "fail" in act:
            self._save_ev("fail", can)
            self.log(f"fail: {act['fail']} page={page} hits={sorted(hits.keys())}")
            return "fatal:" + act["fail"]
        if isinstance(act, dict) and "drag" in act:
            d = act.get("drag")
            if d == "scan_up":
                return self._do_daily_scan_drag(gray, "up")
            if d == "scan_down":
                return self._do_daily_scan_drag(gray, "down")
            return self._do_daily_drag(gray)

        action = Action(
            kind="click", target_id=act["target_id"], x=act["nx"], y=act["ny"],
            state=page, period_id=self._period(), frame=frame,
            template_ok=True, context_ok=True,
            labels=(act["label"],) if act.get("label") else (),
            category=act.get("category", "default"), hwnd=self.hwnd,
            extra={"balance_safe": bool(act.get("balance_safe", True)),
                   "point_canonical": (act["cx"], act["cy"]), "blocked_rects": []},
        )
        if act.get("extra"):
            action.extra.update(act["extra"])
        dec = self.policy.issue(action)
        code = getattr(dec, "code", "?")
        if code in ("executed",):
            self._click_seq += 1
            tmpl = act.get("tmpl")
            if tmpl:
                self.click_counts[tmpl] = self.click_counts.get(tmpl, 0) + 1
            self.actions_log.append({
                "n": self._click_seq, "ts": time.strftime("%H:%M:%S"), "page": page,
                "target_id": act["target_id"], "tmpl": tmpl,
                "canonical": [round(act["cx"], 1), round(act["cy"], 1)],
                "client_norm": [round(act["nx"], 1), round(act["ny"], 1)],
                "score": (hits.get(tmpl, {}) or {}).get("score") if tmpl else None,
                "yb_before": self.last_yb,
            })
            self.log(f"EXEC #{self._click_seq} {act['target_id']} ({tmpl}) at "
                     f"({act['cx']:.0f},{act['cy']:.0f}) page={page} yb={self.last_yb}")
            # 登记“这个阶段今天确实做过活”，供阶段完成时写 daily_done.json
            if act.get("target_id") == "daily_claim" and page == "seven_day_gift":
                self.stage_acted.add("s_qiri")
            # 日常页领完奖后列表会重排回顶部 → 滚动状态复位
            if act.get("target_id") == "daily_claim" and page == "daily":
                self.daily_scrolled = 0
                self.daily_at_bottom = False
                self._daily_post_gray = None
            _stk = WORK_TARGET_STAGE.get(act.get("target_id"))
            if _stk:
                self.stage_acted.add(_stk)
            # 元宝树收获闭环：登记起点与关键按钮
            if tmpl == "tree_harvest_btn":
                self._begin_harvest_attempt()
            elif tmpl == "tree_claim_btn" and self._harvest_cur is not None:
                self._harvest_cur["claim_clicked"] = True
            elif act["target_id"] == "ad_close" and self._harvest_cur is not None:
                self._harvest_cur["ad_closed"] = True
            # 集市免费礼包：只有点过「免费」卡才允许点购买按钮
            if tmpl == "market_free_btn":
                self.market_armed = True
            elif tmpl == "market_buy_btn":
                self.market_armed = False
            if tmpl in ("copper_card_dj", "copper_card_sx"):
                self.copper_armed = True
            elif act["target_id"] == "copper_buy":
                self.copper_buy_count += 1
                self.copper_armed = False
            elif tmpl == "copper_dialog_x":
                self.copper_armed = False
            self._save_ev("pre", can)
            changed, diff, post_can = self._wait_change(gray)
            nav_click = (tmpl in NAV_TEMPLATES) or page.startswith("popup:")
            self.settle_until = self.clock() + (SETTLE_NAV_S if nav_click else SETTLE_ACT_S)
            if post_can is not None:
                # toasts ("今日看视频次数已达上限" / "无产物可领取…") often flash
                # right when the frame changes and are gone after settle.
                try:
                    pg = cv2.cvtColor(post_can, cv2.COLOR_BGR2GRAY)
                    ph = self.scan(pg, post_can)
                    for toast, tmpls in TOAST_BLOCKS.items():
                        if toast in ph:
                            for tt in tmpls:
                                self.exhausted.add(tt)
                            self.log(f"toast {toast} -> stop clicking {list(tmpls)}")
                except Exception:
                    pass
            if post_can is not None:
                self._save_ev("post", post_can)
            self.log(f"   change={changed} diff={diff:.2f}")
            # 2026-12-30：浇水「有效次数」= 点击后帧差大（真触发浇水/广告），否则只是点到灰按钮
            if tmpl == "tree_water_btn" and changed and diff >= TREE_WATER_EFFECTIVE_MIN_DIFF:
                self.tree_water_ok += 1
                self.log(f"tree water effective #{self.tree_water_ok}/{TREE_WATER_EFFECTIVE_CAP} (diff={diff:.1f})")
            if page.startswith("popup:"):
                self.popup_clicks += 1
            if changed:
                self.policy.report_success()
            else:
                if tmpl and tmpl not in ("daily_back", "lobby_back"):
                    retry_once = False
                    if tmpl in ("lobby_daily", "lobby_daily_b"):
                        self.lobby_entry_miss[tmpl] = self.lobby_entry_miss.get(tmpl, 0) + 1
                        if self.lobby_entry_miss[tmpl] <= 1:
                            retry_once = True
                            self.log(f"   no change after click -> retry {tmpl} once")
                    if not retry_once:
                        self.exhausted.add(tmpl)
                        self.log(f"   no change after click -> exhaust {tmpl}")
            self._write_status("running", phase=f"clicked:{act['target_id']}")
            return "acted"

        # rejected decisions
        if code == "external_input_active":
            self.sleep(0.6)
            return "idle"
        if code == "min_interval_not_met":
            self.sleep(0.15)
            return "idle"
        if code == "duplicate_token":
            self.period_idx += 1
            self.log("duplicate token -> new period " + str(self.period_idx))
            return "idle"
        if code == "stale_frame":
            return "idle"
        if code == "duplicate_frame_seq":
            self.sleep(0.1)
            return "idle"
        if code in ("halted", "runtime_exceeded", "budget_exceeded", "circuit_breaker"):
            return "fatal:" + code
        # any other rejection: log + evidence + fatal
        self._save_ev("rejected", can)
        self.log(f"policy reject {act['target_id']} code={code} reason={getattr(dec, 'reason', '')}")
        return f"fatal:policy_reject:{code}"