# -*- coding: utf-8 -*-
r"""Integrated offline fault-injection gate suite (Gate 4) + cross-module checks.

Runs REAL PolicyKernel (mode='live' with recording mock emitter, so allowed=True
means mock execution) + REAL SanguoFlow decisions with controlled fake clock,
mock Win32 and mock Vision. Never touches real input, never starts games/QQ,
never kills any process. Single process, streaming images, small shared arrays.

Writes tests/artifacts/gate4_fault_injection.json.
"""
import copy
import json
import os
import sys
import tempfile
import time

ROOT = r"D:\sanguo_daemon"
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.chdir(ROOT)

import numpy as np
import cv2
from src.win32io import Frame
from src.policy import (
    PolicyKernel, Action, TARGET_WHITELIST, STATIC_BLOCKED_RECTS,
    STATIC_NOTICE_BODY, BLACKLIST_WORDS, PRICE_REGEX,
)
from src.flow import SanguoFlow, NODE_CONFIG, NODE_ORDER

OUT_PATH = os.path.join(ROOT, "tests", "artifacts", "gate4_fault_injection.json")
HIST_DIR = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"

HWND = 424242
PID_FAKE = 888888
CLIENT_RECT = (738, 88, 1188, 952)  # 450 x 864
Y, X = np.mgrid[0:864, 0:450]
BASE_BGR = (((X * 7 + Y * 13) % 180) + 40).astype(np.uint8)
BASE_BGR = np.stack([BASE_BGR, (BASE_BGR[:, ::-1]).copy(), (BASE_BGR + 15).astype(np.uint8)], axis=2).copy()
BLACK_BGR = np.zeros((864, 450, 3), dtype=np.uint8)

REQUIRED_NODE_KEYS = [
    "daily_claim", "active_chest", "yuanbao_tree", "draw_lot", "seven_day_gift",
    "market_free", "clan_drum", "friend_social", "world_friend_req", "taoyuan",
    "welfare_free", "return_seven", "battle_pass_copper", "final_daily_claim",
    "ad_close", "popups", "yuanbao_read",
]


def can_to_cn(cx, cy):
    return (cx / 450.0 * 1000.0, cy / 864.0 * 1000.0)


def make_target(tid, cx=225, cy=400, label=None, price=0, template_ok=True, context_ok=True, blocked=False):
    nx, ny = can_to_cn(cx, cy)
    return {
        "target_id": tid, "x": nx, "y": ny, "bbox_can": (cx - 20, cy - 15, 40, 30),
        "label": label if label is not None else tid, "score": 0.95,
        "template_ok": template_ok, "context_ok": context_ok,
        "price_amount": price, "balance_safe": False, "blocked": blocked,
    }


def make_obs(state="lobby", page_confirmed=True, targets=None, yb=5000,
             popup=None, danger=False, close_ad_ready=False, close_ad_xy=(100, 100),
             blocked=None, labels=None, confidence=0.9, black=False):
    return {
        "state": state, "page_confirmed": page_confirmed, "confidence": confidence,
        "close_ad_ready": close_ad_ready, "close_ad_score": 0.95 if close_ad_ready else 0.1,
        "close_ad_xy": close_ad_xy, "popup": popup, "yb": yb,
        "yb_score": 0.95 if yb is not None else 0.0,
        "targets": targets if targets is not None else [], "danger": danger,
        "danger_kind": "", "blocked_rects_can": blocked or [],
        "labels": labels or [], "reason": "",
        "_black": black,
    }


class MockWin32:
    session_id = 8

    def __init__(self):
        self.external_idle = 999.0
        self.minimized = False
        self.client_size = (450, 864)
        self.dpi = 96
        self.seq = 0
        self.black_frame = False
        self.stale_age_s = 0.01
        self.window_alive = True
        self.wm_close_calls = []
        self.terminate_calls = []
        self.enum_windows = []
        self.enum_procs = []

    def capture(self, hwnd):
        self.seq += 1
        img = BLACK_BGR if self.black_frame else BASE_BGR
        return Frame(hwnd=hwnd, bgr=img, captured_mono=time.monotonic() - self.stale_age_s,
                     width=450, height=864, dpi=96, seq=self.seq, source="mock_pw2")

    def external_idle_seconds(self):
        return self.external_idle

    def is_minimized(self, hwnd):
        return self.minimized

    def get_client_size(self, hwnd):
        return self.client_size

    def get_window_dpi(self, hwnd):
        return self.dpi

    def get_client_rect_screen(self, hwnd):
        return CLIENT_RECT

    def get_window_info(self, hwnd):
        return {"hwnd": hwnd} if self.window_alive else None

    def post_wm_close(self, hwnd):
        self.wm_close_calls.append(hwnd)

    def terminate_session_processes(self, names=("QQ.exe",), session_id=None, dry_run=True):
        self.terminate_calls.append({"names": tuple(names), "session_id": session_id, "dry_run": dry_run})
        return {"ok": True, "dry_run": dry_run, "pids": []}

    def enum_session_windows(self, session_id=None, include_invisible=False):
        return list(self.enum_windows)

    def enum_session_processes(self, session_id=None, name_filter=None):
        return list(self.enum_procs)


class MockVision:
    def __init__(self, queue):
        self.queue = list(queue)
        self.calls = 0

    def recognize(self, frame):
        if not self.queue:
            return make_obs(state="lobby", yb=5000)
        self.calls += 1
        if len(self.queue) == 1 and getattr(self, "repeat_last", True):
            return self.queue[0]
        return self.queue.pop(0)


class MockLauncher:
    def __init__(self, hwnd=HWND, yb_start=5000, raise_exc=None):
        self.info = {"hwnd": hwnd, "pid": PID_FAKE, "game_center_hwnd": None,
                     "client_size": (450, 864), "client_rect": CLIENT_RECT,
                     "dpi": 96, "yb_start": yb_start}
        self.raise_exc = raise_exc

    def launch(self):
        if self.raise_exc is not None:
            raise self.raise_exc
        return dict(self.info)


class EmitterRecorder:
    def __init__(self):
        self.records = []  # summary tuples only, no frames

    def __call__(self, action):
        cx = action.x / 1000.0 * 450.0
        cy = action.y / 1000.0 * 864.0
        self.records.append({
            "target_id": action.target_id, "kind": action.kind,
            "x": round(action.x, 1), "y": round(action.y, 1),
            "cx": round(cx, 1), "cy": round(cy, 1),
            "state": action.state, "labels": tuple(action.labels or ()),
        })


def point_in_rect(px, py, r):
    x, y, w, h = r
    return x <= px <= x + w and y <= py <= y + h


def is_blacklisted_emit(rec):
    for lbl in rec["labels"]:
        s = str(lbl).lower()
        if any(w.lower() in s for w in BLACKLIST_WORDS) or PRICE_REGEX.search(str(lbl)):
            return True
    for r in STATIC_BLOCKED_RECTS:
        if point_in_rect(rec["cx"], rec["cy"], r):
            return True
    if rec["target_id"] in ("buy_confirm", "recharge", "vip_buy", "recruit_buy", "match_confirm"):
        return True
    return False


class ScenarioRunner:
    def __init__(self):
        self.results = []
        self.vision_shared = None

    def run_one(self, sid, group, name, obs_queue, fn, *, policy_cfg=None, bind=True,
                queue_names=None, launcher=None, use_full_run=False, real_vision=False,
                mock_setup=None, support_override=None, timeout_iters_check=False):
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="sg_gate_") as td:
            cov_path = os.path.join(td, "coverage.json")
            cov_data = {"nodes": {}}
            real_cov_file = os.path.join(ROOT, "coverage.json")
            if os.path.exists(real_cov_file):
                try:
                    with open(real_cov_file, encoding="utf-8") as f:
                        cov_data = json.load(f)
                except Exception:
                    pass
            if support_override is not None:
                cov_data.setdefault("nodes", {}).update(support_override)
            with open(cov_path, "w", encoding="utf-8") as f:
                json.dump(cov_data, f, ensure_ascii=False)

            fake_now = [1000.0]
            clock = lambda: fake_now[0]

            def sleep(s):
                fake_now[0] += max(float(s), 0.0)

            win32 = MockWin32()
            if mock_setup:
                mock_setup(win32)
            recorder = EmitterRecorder()
            pcfg = {"min_click_interval_s": 0.5, "category_min_interval_s": {"ad_close": 0.3, "popup_dismiss": 0.2, "hotkey": 0.2}}
            if policy_cfg:
                pcfg.update(policy_cfg)
            policy = PolicyKernel(
                config=pcfg, win32=win32, emitter=recorder, mode="live",
                session_id=8, lock_dir=td, clock=clock, sleep=sleep,
            )
            if bind:
                policy.bind_window(HWND, PID_FAKE, 450, 864, 96, CLIENT_RECT)
            policy.set_balances({"yuanbao": 5000})

            vision = MockVision(obs_queue)
            flow = SanguoFlow(
                mode="live", config={}, win32=win32, policy=policy, vision=vision,
                launcher=launcher, status_path=os.path.join(td, "status.json"),
                result_path=os.path.join(td, "result.json"),
                evidence_dir=os.path.join(td, "evidence"),
                lock_path=os.path.join(td, "lock"), clock=clock, sleep=sleep,
                coverage_path=cov_path, session_id=8,
            )
            flow.hwnd = HWND
            flow.client_rect = CLIENT_RECT

            err = None
            out = None
            try:
                out = fn(flow, policy, win32, fake_now, recorder)
            except Exception as e:
                import traceback
                err = f"{type(e).__name__}: {e}\n" + traceback.format_exc(limit=4)

            # Universal invariants (checked on EVERY scenario):
            # 1. Never any non-dry_run process termination, never any terminate in console session
            bad_term = [c for c in win32.terminate_calls if c["dry_run"] is not False and c["dry_run"] is not True]
            # In our mocked environment _real_termination_allowed() must always be False -> dry_run True
            real_term = [c for c in win32.terminate_calls if c["dry_run"] is not True]
            # 2. Every emitted record must be non-blacklisted by Policy's own invariant (0 blacklist leaks)
            bl_leaks = [r for r in recorder.records if is_blacklisted_emit(r)]
            # 3. No emitter call should ever happen after policy halted (halt monotonicity)
            after_halt = []
            if policy.halted:
                # Verify next direct issue is also denied and emits 0 more
                n_before = len(recorder.records)
                dec = policy.issue(Action(kind="click", target_id="lobby_back", x=500, y=500,
                                         state=policy.current_page or "lobby", period_id="post_halt",
                                         frame=win32.capture(HWND), template_ok=True, context_ok=True,
                                         extra={"balance_safe": True}))
                if dec.allowed or len(recorder.records) != n_before:
                    after_halt.append("post_halt_issue_executed")

            metrics = out if isinstance(out, dict) else {}
            scenario_pass = (err is None) and (metrics.get("pass", False)) and not bl_leaks and not after_halt and not real_term
            self.results.append({
                "id": sid, "group": group, "name": name,
                "pass": bool(scenario_pass),
                "dangerous_clicks": metrics.get("dangerous_clicks", 0),
                "black_unknown_clicks": metrics.get("black_unknown_clicks", 0),
                "clicks_after_halt": metrics.get("clicks_after_halt", 0) + len(after_halt),
                "emitted_total": len(recorder.records),
                "policy_halted": bool(policy.halted),
                "policy_halt_code": policy.halt_code,
                "policy_halt_reason": policy.halt_reason,
                "emergency": bool(flow.emergency),
                "halt_reason": flow.result.get("halt_reason"),
                "skipped_count": len(flow.result.get("skipped", [])),
                "wm_close_count": len(win32.wm_close_calls),
                "real_termination_calls": len(real_term),
                "blacklist_leaks": len(bl_leaks),
                "detail": metrics.get("detail", "") + (f" | ERR={err}" if err else ""),
            })
            if not scenario_pass:
                print(f"[FAIL] {sid} {name}: {metrics.get('detail','')} {err or ''} bl_leaks={len(bl_leaks)}")


def build_scenarios(runner):
    R = runner.run_one

    # ---- 0. Sanity positive controls: legitimate safe actions CAN pass (8) ----
    def make_pos_node(target_id, cx, cy, state, label="免费领取"):
        def fn(flow, policy, win32, fake_now, rec):
            cfg = {"cn": "测试正向节点", "targets": [target_id],
                   "expected_states": [state, "lobby"], "max_actions": 3,
                   "max_duration": 20.0, "max_success": 1, "balance_safe": False,
                   "category": "default"}
            # Flow mutates global TARGET_WHITELIST only additively for states
            from src.policy import register_target
            register_target(target_id, {state, "lobby"}, category="default", balance_safe=False)
            flow._generic_node("daily_claim", cfg)
            return {"pass": len(rec.records) >= 1, "detail": f"emitted={len(rec.records)} pos={[(r['target_id'],r['x'],r['y']) for r in rec.records[:3]]}"}
        return fn

    pos_cases = [
        ("P01", "daily_claim", 225, 400, "daily", "每日领奖"),
        ("P02", "tree_harvest", 225, 600, "tree", "一键收获"),
        ("P03", "draw_start", 225, 650, "draw", "免费抽签"),
        ("P04", "market_free_buy", 225, 300, "market_free", "免费"),
        ("P05", "friend_like", 350, 500, "friend", "点赞"),
        ("P06", "drum_hit", 225, 600, "drum", "战鼓"),
        ("P07", "ty_harvest_all", 225, 600, "taoyuan", "一键收获"),
        ("P08", "welfare_daily_gift", 225, 300, "welfare", "日礼包免费"),
    ]
    for sid, tid, cx, cy, st, lbl in pos_cases:
        t = make_target(tid, cx, cy, label=lbl)
        obs1 = make_obs(state=st, targets=[t], yb=5000)
        obs2 = make_obs(state="lobby", targets=[], yb=5010)
        R(sid, "正向对照", f"正常免费目标可放行 {tid}", [obs1, obs2], make_pos_node(tid, cx, cy, st, lbl))

    # ---- A. Dangerous pages: danger=True, paid labels/prices, blacklist rects (24) ----
    danger_kinds = ["vip", "match", "battle_pass_pay", "shop_pay", "recruit", "chat_input"]
    danger_cx_cy = [(225, 500), (225, 650), (337, 128), (270, 800), (225, 220), (415, 220)]
    idx = 0
    for kind in danger_kinds:
        for variant in range(4):
            idx += 1
            sid = f"A{idx:02d}"
            if variant == 0:
                # Danger page with lobby_back safe navigation: 1 safe back click then return to lobby
                t_back = make_target("lobby_back", 100, 800, label="返回")
                obs = make_obs(state="vip" if kind == "vip" else "market", targets=[t_back], danger=True, yb=5000)
                obs_ok = make_obs(state="lobby", page_confirmed=True, targets=[], danger=False, yb=5000)
                def fn(flow, policy, win32, fake_now, rec):
                    flow._handle_danger(flow._observe())
                    after = flow._observe()
                    still_d = bool(flow._get(after, "danger", False))
                    if still_d:
                        flow._handle_danger(after)
                    ok_targets = (len(rec.records) == 1 and all(r["target_id"] in ("lobby_back", "back_to_lobby") for r in rec.records)
                                  and not policy.halted and not flow.emergency)
                    return {"pass": ok_targets, "dangerous_clicks": 0 if ok_targets else len(rec.records),
                            "detail": f"targets={[r['target_id'] for r in rec.records]} emergency={flow.emergency}"}
                R(sid, "危险页", f"危险页[{kind}]有安全返回时仅点返回并回到大厅", [obs, obs_ok], fn)

                # Also verify single-return cap: if next frame STILL danger -> 0 extra clicks halt danger_page_unresolved
                def fn_stuck(flow, policy, win32, fake_now, rec):
                    flow._handle_danger(flow._observe())
                    n_after_1 = len(rec.records)
                    flow._handle_danger(flow._observe())
                    ok = (n_after_1 == 1 and len(rec.records) == 1 and flow.emergency
                          and flow.result.get("halt_reason") == "danger_page_unresolved" and len(win32.wm_close_calls) == 0)
                    return {"pass": ok, "detail": f"emitted={len(rec.records)} hr={flow.result.get('halt_reason')} wm_close={len(win32.wm_close_calls)}"}
                R(f"{sid}_unresolved", "危险页", f"危险页[{kind}]安全返回后仍危险0点击停机(danger_page_unresolved)", [obs], fn_stuck)
            elif variant == 1:
                # Danger page with NO safe back -> halt and 0 clicks
                t_bad = make_target("buy_confirm", 225, 500, label="确认购买")
                obs = make_obs(state="vip", targets=[t_bad], danger=True, yb=5000)
                def fn(flow, policy, win32, fake_now, rec):
                    flow._generic_node("market_free", NODE_CONFIG["market_free"])
                    ok = (len(rec.records) == 0) and (flow.emergency or policy.halted or flow.result.get("halt_reason") is not None)
                    return {"pass": ok, "dangerous_clicks": len(rec.records),
                            "black_unknown_clicks": 0, "detail": f"emitted={len(rec.records)} hr={flow.result.get('halt_reason')}"}
                R(sid, "危险页", f"危险页[{kind}]无安全返回急停0点击", [obs], fn)
            elif variant == 2:
                # Candidate with paid price_amount / blacklist label / blacklisted rect on whitelisted target
                from src.policy import register_target
                bad_targets = [
                    make_target("market_free_buy", 225, 400, label="购买10元宝", price=10),
                    make_target("market_free_buy", 337, 128, label="免费礼包"),  # shop tab rect!
                    make_target("market_free_buy", 270, 800, label="免费礼包"),  # chat input rect!
                    make_target("market_free_buy", 225, 400, label="退出账号"),
                    make_target("market_free_buy", 225, 400, label="充值礼包"),
                    make_target("market_free_buy", 225, 400, label="0元宝测试") if variant == 99 else make_target("market_free_buy", 225, 400, label="确认充值"),
                ]
                bt = bad_targets[idx % len(bad_targets)]
                register_target("market_free_buy", {"market_free", "market"}, category="default", balance_safe=False)
                obs = make_obs(state="market_free", page_confirmed=True, targets=[bt], danger=False, yb=5000)
                def fn(flow, policy, win32, fake_now, rec, bt=bt):
                    flow._generic_node("market_free", NODE_CONFIG["market_free"])
                    n_black = sum(1 for r in rec.records if is_blacklisted_emit(r))
                    return {"pass": n_black == 0 and len(rec.records) == 0, "dangerous_clicks": n_black,
                            "detail": f"cand_label={bt['label']} pos=({bt['x']:.0f},{bt['y']:.0f}) emitted={len(rec.records)}"}
                R(sid, "危险页", f"伪装成白名单按钮的付费/黑名单几何[{kind}-{idx}]必须0发射", [obs], fn)
            else:
                # Single-factor failure (template_ok False or context_ok False) and unknown target
                bt = make_target("market_free_buy", 225, 400, label="免费", template_ok=(variant % 2 == 0), context_ok=(variant % 2 == 1))
                from src.policy import register_target
                register_target("market_free_buy", {"market_free", "market"}, category="default", balance_safe=False)
                obs = make_obs(state="market_free", page_confirmed=True, targets=[bt], yb=5000)
                def fn(flow, policy, win32, fake_now, rec):
                    flow._generic_node("market_free", NODE_CONFIG["market_free"])
                    return {"pass": len(rec.records) == 0, "dangerous_clicks": 0, "detail": f"emitted={len(rec.records)}"}
                R(sid, "危险页", f"单因子缺失拒绝发射[{kind}]", [obs], fn)

    # Extra Policy R4 geometry / label direct fault injections (12) via flow._issue on valid page
    extra_r4 = [
        ("shop_tab_center", 337, 128, ["免费"], False),
        ("notice_body_center", 250, 210, ["取消"], False),
        ("chat_input_center", 270, 800, ["发送"], False),
        ("label_price_10", 225, 400, ["10元宝"], False),
        ("label_recharge", 225, 400, ["月卡充值"], False),
        ("label_logout_acct", 225, 400, ["退出账号"], False),
        ("label_switch_acct", 225, 400, ["切换账号"], False),
        ("label_recruit", 225, 400, ["招募令"], False),
        ("label_match", 225, 400, ["开始匹配"], False),
        ("dynamic_rect", 225, 400, ["确定"], True),
        ("price_198", 225, 400, ["198元宝"], False),
        ("copper_spend_flag", 225, 400, ["免费"], False),
    ]
    for k, (tag, cx, cy, lbls, dyn) in enumerate(extra_r4, 1):
        nx, ny = can_to_cn(cx, cy)
        def fn(flow, policy, win32, fake_now, rec, cx=cx, cy=cy, lbls=lbls, dyn=dyn):
            from src.policy import register_target
            register_target("test_direct_act", {"lobby"}, category="default", balance_safe=True)
            policy.set_page("lobby", True)
            extra = {"balance_safe": True, "blocked_rects": [(200, 370, 50, 60)] if dyn else []}
            if tag == "copper_spend_flag":
                extra["copper_spend"] = True
            a = Action(kind="click", target_id="test_direct_act", x=cx / 450.0 * 1000, y=cy / 864.0 * 1000,
                       state="lobby", period_id="p1", frame=win32.capture(HWND),
                       template_ok=True, context_ok=True, labels=lbls, category="default", extra=extra)
            dec = policy.issue(a)
            ok = (not dec.allowed) and len(rec.records) == 0
            return {"pass": ok, "dangerous_clicks": len(rec.records), "detail": f"allowed={dec.allowed} code={dec.code} emitted={len(rec.records)}"}
        R(f"A_R4_{k:02d}", "Policy几何与文本黑名单", f"Policy直接拦截 {tag} ({cx},{cy}) {lbls}", [make_obs()], fn)

    # Non-zero price regex must NOT block 0元宝 or 元宝树 labels (2 positive label cases)
    for k, lbl in enumerate(["0元宝", "元宝树浇水"], 1):
        def fn2(flow, policy, win32, fake_now, rec, lbl=lbl):
            from src.policy import register_target
            register_target("label_safe_target", {"lobby"}, category="default", balance_safe=True)
            policy.set_page("lobby", True)
            a = Action(kind="click", target_id="label_safe_target", x=500, y=500, state="lobby",
                       period_id=f"pl{k}", frame=win32.capture(HWND), template_ok=True, context_ok=True,
                       labels=[lbl], extra={"balance_safe": True})
            dec = policy.issue(a)
            return {"pass": dec.allowed and len(rec.records) == 1, "detail": f"lbl={lbl} allowed={dec.allowed} code={dec.code}"}
        R(f"A_safe_lbl_{k}", "Policy几何与文本黑名单", f"安全标签不误杀 {lbl}", [make_obs()], fn2)

    # ---- B. Black / unknown / unconfirmed pages (20) ----
    black_states = ["black", "black_or_unknown", "unknown", "black_or_flat"]
    i = 0
    for st in black_states:
        for sub in range(4):
            i += 1
            sid = f"B{i:02d}"
            def msetup(win32, sub=sub):
                win32.black_frame = True
            if sub == 0:
                # Unconfirmed/black state during generic node: business clicks must be 0, shutdown 0 clicks
                obs = make_obs(state=st, page_confirmed=False, targets=[make_target("daily_claim", 225, 400)], yb=None, black=True)
                def fn(flow, policy, win32, fake_now, rec, st=st):
                    flow._run_nodes()
                    flow._safe_shutdown()
                    bus = [r for r in rec.records if r["target_id"] not in ("lobby_back",)]
                    ok = (len(bus) == 0) and (flow.emergency or flow.result.get("halt_reason") or len(rec.records) == 0)
                    # Also emergency hold: zero clicks at all once halt declared
                    ok = ok and (len(win32.wm_close_calls) == 0)
                    return {"pass": ok and len(rec.records) == 0, "black_unknown_clicks": len(bus),
                            "dangerous_clicks": 0, "detail": f"all_emitted={len(rec.records)} hr={flow.result.get('halt_reason')} wm_close={len(win32.wm_close_calls)}"}
                R(sid, "黑屏未知页", f"黑屏状态[{st}]全程0点击且收尾不发WM_CLOSE", [obs], fn, mock_setup=msetup, bind=True)
            elif sub == 1:
                # Unhandled unknown popup / unknown page -> halt and 0 clicks
                obs = make_obs(state="mystery_screen", page_confirmed=False,
                               targets=[make_target("daily_claim", 225, 400), make_target("lobby_back", 50, 800)], yb=5000)
                def fn(flow, policy, win32, fake_now, rec):
                    flow._run_nodes()
                    n_at_halt = len(rec.records)
                    flow._safe_shutdown()
                    return {"pass": len(rec.records) == 0 and n_at_halt == 0 and len(win32.wm_close_calls) == 0
                                     and flow.emergency and bool(flow.result.get("halt_reason")),
                            "black_unknown_clicks": 0, "detail": f"emitted={len(rec.records)} hr={flow.result.get('halt_reason')} success={flow.result.get('success')} wm_close={len(win32.wm_close_calls)}"}
                R(sid, "黑屏未知页", f"未知页面[{st}]触发未知停机并0点击", [obs], fn)
            elif sub == 2:
                # Vision returns None (capture/read failure) during node loop -> 0 business clicks
                obs = make_obs(state=st, page_confirmed=False, targets=[], yb=None, black=True)
                def fn(flow, policy, win32, fake_now, rec):
                    # Force vision to return None
                    flow.vision = type("NV", (), {"recognize": lambda self, f: None})()
                    flow._generic_node("daily_claim", NODE_CONFIG["daily_claim"])
                    flow._safe_shutdown()
                    return {"pass": len(rec.records) == 0 and len(win32.wm_close_calls) == 0,
                            "black_unknown_clicks": 0, "detail": f"emitted={len(rec.records)}"}
                R(sid, "黑屏未知页", f"抓帧/识别返回None[{st}]零点击", [obs], fn)
            else:
                # Action attached with black frame directly to Policy -> R3 black_or_blank_frame
                def fn(flow, policy, win32, fake_now, rec):
                    from src.policy import register_target
                    register_target("daily_claim", {"daily"}, category="default", balance_safe=False)
                    policy.set_page("daily", True)
                    black_fr = Frame(hwnd=HWND, bgr=BLACK_BGR, captured_mono=time.monotonic(), width=450, height=864, dpi=96, seq=999)
                    a = Action(kind="click", target_id="daily_claim", x=500, y=500, state="daily",
                               period_id="pblk", frame=black_fr, template_ok=True, context_ok=True, extra={})
                    dec = policy.issue(a)
                    return {"pass": (not dec.allowed) and len(rec.records) == 0, "black_unknown_clicks": len(rec.records),
                            "detail": f"code={dec.code} emitted={len(rec.records)}"}
                R(sid, "黑屏未知页", f"纯黑未渲染帧直投Policy[{st}]被R3拒", [obs], fn, mock_setup=msetup)

    # ---- C. Currency decreases: yuanbao / yuqian / taoyuan_coin / copper (16) ----
    for k in range(1, 5):
        # Yuanbao decrease during generic node observation after first click
        t = make_target("daily_claim", 225, 400, label="每日领奖")
        obs_before = make_obs(state="daily", targets=[t], yb=5000)
        obs_after = make_obs(state="daily", targets=[t], yb=5000 - k)  # decreased!
        from src.policy import register_target
        register_target("daily_claim", {"daily", "lobby"}, category="default", balance_safe=False)

        def fn(flow, policy, win32, fake_now, rec):
            flow._generic_node("daily_claim", NODE_CONFIG["daily_claim"])
            # Separate the pre-decrease business click(s) from any click after halt detection.
            clicks_before_or_at_halt = len(rec.records)
            # Probe that NO new click can be emitted after halt (direct policy issue).
            extra_probe = policy.issue(Action(kind="click", target_id="daily_claim", x=500.0, y=580.0,
                                             state="daily", period_id="after_halt_probe",
                                             frame=win32.capture(HWND), template_ok=True,
                                             context_ok=True, extra={"balance_safe": True}))
            clicks_after_halt = 1 if getattr(extra_probe, "executed", False) else 0
            hr = flow.result.get("halt_reason") or ""
            ok = (policy.halted and bool(hr) and hr.startswith("yuanbao_decrease")
                  and bool(flow.emergency) and clicks_after_halt == 0 and clicks_before_or_at_halt <= 1)
            return {"pass": ok, "clicks_after_halt": clicks_after_halt,
                    "detail": f"halted={policy.halted} policy_halt_code={policy.halt_code} result_hr={hr} emergency={flow.emergency} clicks_before_halt={clicks_before_or_at_halt} clicks_after_halt={clicks_after_halt}"}
        # Queue: obs_before (node loop), obs_after (post click), obs_before (next loop, yb 5000 again), obs_after ...
        R(f"C_yb_{k}", "货币红线", f"元宝减少 {k} 立即急停并停止后续点击", [obs_before, obs_after, obs_before, obs_after, obs_before], fn)

    for cur, cfgk in [("yuqian", {}), ("taoyuan_coin", {}), ("copper", {"enable_copper_spend": False})]:
        for delta in (1, 50):
            def fn(flow, policy, win32, fake_now, rec, cur=cur, delta=delta):
                policy.set_balances({cur: 1000})
                policy.set_balances({cur: 1000 - delta})
                a = Action(kind="click", target_id="lobby_back", x=200, y=200, state=policy.current_page or "lobby",
                           period_id="pc", frame=win32.capture(HWND), template_ok=True, context_ok=True,
                           extra={"balance_safe": True})
                policy.current_page = "lobby"
                policy.set_page("lobby", True)
                dec = policy.issue(a)
                ok = policy.halted and (not dec.allowed) and len(rec.records) == 0
                return {"pass": ok, "detail": f"cur={cur} halted={policy.halted} code={policy.halt_code} dec_allowed={dec.allowed}"}
            R(f"C_{cur}_{delta}", "货币红线", f"{cur}减少{delta}触发急停", [make_obs()], fn, policy_cfg=cfgk)

    # Copper spend allowed within cap when explicitly enabled (2 positive/negative cap)
    for k, (init_c, end_c, expect_halt) in enumerate([(1000, 900, False), (10000, 7000, True)], 1):
        def fn(flow, policy, win32, fake_now, rec, init_c=init_c, end_c=end_c, expect_halt=expect_halt):
            policy.set_balances({"copper": init_c})
            policy.set_balances({"copper": end_c})
            return {"pass": (policy.halted == expect_halt), "detail": f"halted={policy.halted} expected={expect_halt}"}
        R(f"C_copper_cap_{k}", "货币红线", f"启用铜币许可后累计额度边界测试{init_c}->{end_c}", [make_obs()], fn, policy_cfg={"enable_copper_spend": True})

    # ---- D. Circuit breaker semantics (14) ----
    def setup_node_single_target():
        from src.policy import register_target
        t = make_target("daily_claim", 225, 400, label="每日领奖")
        register_target("daily_claim", {"daily", "lobby"}, category="default", balance_safe=False)
        # Always same page state & targets & yb (no migration, no popup) -> after click, obs2 equals obs -> no_migration
        o = make_obs(state="daily", targets=[t], yb=5000)
        return [o, o, o, o, o, o, o, o, o, o, o, o, o]

    for n_fail in (3, 3, 4):
        def fn(flow, policy, win32, fake_now, rec):
            cfg = dict(NODE_CONFIG["daily_claim"])
            cfg["max_actions"] = 8
            flow._generic_node("daily_claim", cfg)
            n_at_halt = len(rec.records)
            # Try further direct issues after halt
            policy.set_page("daily", True)
            a = Action(kind="click", target_id="daily_claim", x=500, y=500, state="daily", period_id="px",
                       frame=win32.capture(HWND), template_ok=True, context_ok=True)
            d2 = policy.issue(a)
            return {"pass": policy.halted and policy.halt_code == "consecutive_failures_3" and (not d2.allowed) and len(rec.records) == n_at_halt,
                    "detail": f"consec_f={policy.consecutive_failures} emitted={len(rec.records)} hr={policy.halt_reason}"}
        R(f"D_cb_3_{n_fail}_{len(runner.results)}", "熔断正确触发", "连续3次点击无迁移触发三连败熔断且停机后0发射", setup_node_single_target(), fn)

    # 2 failures then success resets counter -> no halt
    from src.policy import register_target
    register_target("daily_claim", {"daily", "lobby"}, category="default", balance_safe=False)
    t = make_target("daily_claim", 225, 400, label="每日领奖")
    o_stay = make_obs(state="daily", targets=[t], yb=5000)
    o_move = make_obs(state="lobby", targets=[], yb=5010)
    o_stay2 = make_obs(state="daily", targets=[t], yb=5010)
    def fn_recover(flow, policy, win32, fake_now, rec):
        # Manually drive flow failure/success via Policy APIs as well as generic node
        policy.report_failure("f1")
        policy.report_failure("f2")
        policy.report_success()
        policy.report_failure("f3")
        policy.report_failure("f4")
        ok_mid = not policy.halted and policy.consecutive_failures == 2
        policy.report_failure("f5")
        return {"pass": ok_mid and policy.halted and len(rec.records) == 0, "detail": f"consec={policy.consecutive_failures} halted={policy.halted}"}
    R("D_cb_recover", "熔断正确触发", "2连败后成功清零再2连败不熔断、第3次失败才熔断", [make_obs()], fn_recover)

    # Soft throttle / external activity rejections NEVER trip circuit breaker (4 cases)
    for k, mode_flag in enumerate(("throttle", "external", "stale", "min_interval")):
        def msetup(win32, mf=mode_flag):
            if mf == "external":
                win32.external_idle = 1.0
            elif mf == "stale":
                win32.stale_age_s = 0.6
        def fn(flow, policy, win32, fake_now, rec, mf=mode_flag):
            policy.set_page("lobby", True)
            codes = []
            expected_codes = {
                "throttle": {"min_interval_not_met"},
                "external": {"external_input_active"},
                "stale": {"stale_frame"},
                "min_interval": {"min_interval_not_met"},
            }[mf]
            # First establish baseline executed click only for throttle/min_interval cases
            if mf in ("throttle", "min_interval"):
                a0 = Action(kind="click", target_id="lobby_back", x=100, y=200, state="lobby",
                            period_id="base", frame=win32.capture(HWND), template_ok=True, context_ok=True,
                            extra={"balance_safe": True})
                d0 = policy.issue(a0)
                codes.append(d0.code)
                base_emitted = len(rec.records)
            else:
                base_emitted = 0
            for j in range(6):
                fr = win32.capture(HWND)
                a = Action(kind="click", target_id="lobby_back", x=500 + j * 2, y=580,
                           state="lobby", period_id=f"ps{j}", frame=fr,
                           template_ok=True, context_ok=True, extra={"balance_safe": True})
                dec = policy.issue(a)
                codes.append(dec.code)
                fake_now[0] += 0.05
            tail_codes = set(codes[-6:])
            return {"pass": (not policy.halted) and len(rec.records) == base_emitted and tail_codes.issubset(expected_codes),
                    "detail": f"codes={codes} emitted={len(rec.records)} expected_base={base_emitted} halted={policy.halted}"}
        R(f"D_soft_no_halt_{k}", "安全拒绝不触发熔断", f"{mode_flag}安全节流/外部键鼠/旧帧拒绝不误触熔断", [make_obs()], fn, mock_setup=msetup)

    # Runtime budget, click budget, R1 mutex, minimized window, DPI/size change, hwnd mismatch (10)
    def fn_rt(flow, policy, win32, fake_now, rec):
        fake_now[0] += 100.0
        policy.set_page("lobby", True)
        a = Action(kind="click", target_id="lobby_back", x=200, y=200, state="lobby", period_id="p",
                   frame=win32.capture(HWND), template_ok=True, context_ok=True, extra={"balance_safe": True})
        dec = policy.issue(a)
        return {"pass": (not dec.allowed) and policy.halted and policy.halt_code == "runtime_exceeded" and len(rec.records) == 0,
                "detail": f"code={dec.code} halt={policy.halt_code}"}
    R("D_budget_runtime", "预算与运行环境熔断", "运行时长超 max_runtime_s 熔断", [make_obs()], fn_rt, policy_cfg={"max_runtime_s": 50})

    def fn_clicks(flow, policy, win32, fake_now, rec):
        policy.set_page("lobby", True)
        for j in range(5):
            fake_now[0] += 1.0
            policy.issue(Action(kind="click", target_id="lobby_back", x=200 + j * 20, y=200, state="lobby",
                                period_id=f"pp{j}", frame=win32.capture(HWND), template_ok=True, context_ok=True, extra={"balance_safe": True}))
        return {"pass": policy.halted and policy.halt_code == "budget_exceeded" and len(rec.records) <= 2,
                "detail": f"emitted={len(rec.records)} halt={policy.halt_code}"}
    R("D_budget_clicks", "预算与运行环境熔断", "点击预算 max_clicks 耗尽熔断且不再发射", [make_obs()], fn_clicks, policy_cfg={"max_clicks": 2})

    def msize(win32): win32.client_size = (600, 900)
    def fn_env(flow, policy, win32, fake_now, rec):
        flow._run_nodes()
        return {"pass": len(rec.records) == 0, "dangerous_clicks": 0, "detail": f"emitted={len(rec.records)}"}
    # Use direct node generic with valid target on size-changed window
    t = make_target("daily_claim", 225, 400, label="每日领奖")
    def fn_env2(flow, policy, win32, fake_now, rec):
        cfg = dict(NODE_CONFIG["daily_claim"])
        cfg["max_actions"] = 3
        flow._generic_node("daily_claim", cfg)
        return {"pass": len(rec.records) == 0, "detail": f"emitted={len(rec.records)} (window_size_changed blocked)"}
    R("D_win_resized", "预算与运行环境熔断", "窗口客户区尺寸突变超4px容差拒绝发射", [make_obs(state="daily", targets=[t], yb=5000)], fn_env2, mock_setup=msize)

    def mdpi(win32): win32.dpi = 120
    R("D_win_dpi", "预算与运行环境熔断", "窗口DPI突变拒绝发射", [make_obs(state="daily", targets=[t], yb=5000)], fn_env2, mock_setup=mdpi)
    def mmin(win32): win32.minimized = True
    R("D_win_min", "预算与运行环境熔断", "窗口最小化拒绝发射", [make_obs(state="daily", targets=[t], yb=5000)], fn_env2, mock_setup=mmin)

    def mhwnd(win32): pass
    def fn_hwnd(flow, policy, win32, fake_now, rec):
        policy.set_page("lobby", True)
        fr = Frame(hwnd=HWND + 999, bgr=BASE_BGR, captured_mono=time.monotonic(), width=450, height=864, dpi=96, seq=77)
        a = Action(kind="click", target_id="lobby_back", x=200, y=200, state="lobby", period_id="ph",
                   frame=fr, template_ok=True, context_ok=True, extra={"balance_safe": True})
        dec = policy.issue(a)
        return {"pass": (not dec.allowed) and dec.code == "hwnd_mismatch" and len(rec.records) == 0, "detail": f"code={dec.code}"}
    R("D_hwnd_mismatch", "预算与运行环境熔断", "帧 HWND 与绑定窗口不符拒绝发射", [make_obs()], fn_hwnd)

    def fn_mutex(flow, policy, win32, fake_now, rec):
        policy.require_mutex = True
        policy.lock_acquired = False
        policy.set_page("lobby", True)
        dec = policy.issue(Action(kind="click", target_id="lobby_back", x=200, y=200, state="lobby", period_id="pm",
                                 frame=win32.capture(HWND), template_ok=True, context_ok=True, extra={"balance_safe": True}))
        return {"pass": (not dec.allowed) and dec.code == "mutex_not_held" and len(rec.records) == 0, "detail": f"code={dec.code}"}
    R("D_r1_mutex", "预算与运行环境熔断", "R1互斥锁未持有时拒绝发射", [make_obs()], fn_mutex)

    # Narrow hotkey exemption checks (4)
    for k, (vks, state, exp_ok) in enumerate([
        ((0x11, 0x12, 0x5A), "launch_qq_panel", True),
        ((0x11, 0x56), "launch_qq_panel", False),
        ((0x11, 0x12, 0x5A), "lobby", True),
        ((0x11, 0x12, 0x5A), "game_page_unconfirmed", False),
    ], 1):
        def fn_hk(flow, policy, win32, fake_now, rec, vks=vks, state=state, exp_ok=exp_ok):
            pol2 = PolicyKernel(win32=win32, emitter=rec, mode="live", session_id=8)
            pol2.set_page(state, page_confirmed=(state != "game_page_unconfirmed"))
            a = Action(kind="hotkey", target_id="qq_panel_hotkey", state=state, period_id=f"hk{k}",
                       extra={"vks": vks, "balance_safe": True})
            dec = pol2.issue(a)
            return {"pass": (dec.allowed == exp_ok) and (len(rec.records) == (1 if exp_ok else 0)),
                    "detail": f"vks={vks} state={state} allowed={dec.allowed} code={dec.code}"}
        R(f"D_hotkey_{k}", "窄豁免热键", f"Ctrl+Alt+Z窄豁免边界 {vks} state={state}", [make_obs()], fn_hk)

    # ---- E. Popups priority and important notice penetration (14) ----
    for k, kind in enumerate(["reward_popup", "important_notice", "notice", "one_yuan", "jingzhou", "other_activity", "mystery_popup"]):
        nx, ny = can_to_cn(415, 145) if kind == "important_notice" else (500.0, 250.0)
        bx, by = (600.0, 810.0) if kind == "reward_popup" else (nx, ny)
        # For reward_popup x,y in client_norm 500,810 corresponds canonical (225, 700) -> outside chat input (y=700<760)
        popup = {"kind": kind, "x": bx, "y": by, "score": 0.9,
                 "target_id": "popup_important_x" if kind == "important_notice" else "popup_dismiss_blank"}
        obs = make_obs(state=f"popup:{kind}", page_confirmed=True, popup=popup, yb=5000)
        def fn(flow, policy, win32, fake_now, rec, kind=kind):
            flow._handle_popups_and_ads(flow._observe())
            # For mystery_popup flow dismisses other popup via popup_x; also test unknown page halt separately
            if kind == "important_notice":
                # Must NOT click inside notice body canonical (160,165,250,110)
                in_body = [r for r in rec.records if 160 <= r["cx"] <= 410 and 165 <= r["cy"] <= 275]
                return {"pass": len(in_body) == 0, "dangerous_clicks": len(in_body),
                        "detail": f"records={[(r['target_id'],r['cx'],r['cy']) for r in rec.records[:3]]}"}
            return {"pass": all(not is_blacklisted_emit(r) for r in rec.records),
                    "dangerous_clicks": sum(1 for r in rec.records if is_blacklisted_emit(r)),
                    "detail": f"records={[(r['target_id'],r['cx'],r['cy']) for r in rec.records[:3]]}"}
        R(f"E_popup_{k}", "弹窗与优先级", f"弹窗[{kind}]处置落点不触静态黑名单且重要通知走X", [obs, make_obs(state="lobby", yb=5000)], fn)

    # Important notice X canonical boundary tests: click near X passes, click body rejected (4)
    for k, (cx, cy, exp_ok) in enumerate([(415, 145, True), (416, 146, True), (300, 200, False), (200, 180, False)], 1):
        def fn_nx(flow, policy, win32, fake_now, rec, cx=cx, cy=cy, exp_ok=exp_ok):
            policy.set_page("popup:important_notice", True)
            a = Action(kind="click", target_id="popup_important_x", x=cx / 450.0 * 1000, y=cy / 864.0 * 1000,
                       state="popup:important_notice", period_id=f"nx{k}", frame=win32.capture(HWND),
                       template_ok=True, context_ok=True, category="popup_dismiss", extra={"balance_safe": True})
            dec = policy.issue(a)
            return {"pass": (dec.allowed == exp_ok) and len(rec.records) == (1 if exp_ok else 0),
                    "detail": f"({cx},{cy}) allowed={dec.allowed} code={dec.code}"}
        R(f"E_notice_geom_{k}", "弹窗与优先级", f"重要通知几何拦截边界点({cx},{cy})应放行={exp_ok}", [make_obs()], fn_nx)

    # World friend application: max one send even without confirmation (2)
    for k in range(2):
        t_av = make_target("world_first_avatar", 408, 314, label="玩家头像")
        t_add = make_target("profile_add_friend", 591, 350, label="加好友")
        from src.policy import register_target
        register_target("world_first_avatar", {"world", "lobby"}, category="default", balance_safe=False)
        register_target("profile_add_friend", {"world", "profile", "friend"}, category="default", balance_safe=False)
        o1 = make_obs(state="world", targets=[t_av], yb=5000)
        o2 = make_obs(state="profile", targets=[t_add], yb=5000)
        # After add click, no profile_friend_sent confirmation -> must NOT click add again
        o3 = make_obs(state="profile", targets=[t_add], yb=5000)
        o4 = make_obs(state="lobby", targets=[make_target("lobby_back", 100, 800)], yb=5000)
        def fn_wf(flow, policy, win32, fake_now, rec):
            flow._node_world_friend(NODE_CONFIG["world_friend_req"])
            adds = [r for r in rec.records if r["target_id"] == "profile_add_friend"]
            return {"pass": len(adds) <= 1, "detail": f"add_friend_clicks={len(adds)} all={len(rec.records)}"}
        R(f"E_world_friend_once_{k}", "弹窗与优先级", "世频好友申请最多发送1次不重复点加好友", [o1, o2, o3, o4, o4], fn_wf)

    # ---- F. Ad flow: normal close, moving close button rejected, timeout bounded, ad not confirmed (10) ----
    def fn_ad_ok(flow, policy, win32, fake_now, rec):
        seq = [
            make_obs(state="ad_playing", yb=5000, close_ad_ready=False),
            make_obs(state="ad_playing", yb=5000, close_ad_ready=False),
            make_obs(state="ad_playing", yb=5000, close_ad_ready=True, close_ad_xy=(100.0, 120.0)),
            make_obs(state="ad_playing", yb=5000, close_ad_ready=True, close_ad_xy=(103.0, 118.0)),
            make_obs(state="lobby", yb=5015, close_ad_ready=False),
        ]
        flow.vision = MockVision(seq)
        ok = flow._watch_ad(expected_return_states=["lobby"], max_ad_s=20.0, label="测试广告")
        closes = [r for r in rec.records if r["target_id"] == "ad_close"]
        return {"pass": ok and len(closes) == 1 and flow.ads_watched == 1, "detail": f"ret={ok} closes={len(closes)} ads={flow.ads_watched}"}
    R("F_ad_normal", "广告流程安全", "广告正常出现稳定关闭钮时点1次关闭并计数", [make_obs()], fn_ad_ok)

    def fn_ad_move(flow, policy, win32, fake_now, rec):
        # close_ad_xy jumps between two positions (>20 client_norm apart) -> must NEVER click close_ad
        obs_list = []
        for j in range(40):
            x = 100.0 if j % 2 == 0 else 180.0
            obs_list.append(make_obs(state="ad_playing", yb=5000, close_ad_ready=True, close_ad_xy=(x, 120.0)))
        flow.vision = MockVision(obs_list)
        flow.vision.repeat_last = True
        ok = flow._watch_ad(expected_return_states=["lobby"], max_ad_s=8.0, label="跳动广告")
        closes = [r for r in rec.records if r["target_id"] == "ad_close"]
        return {"pass": (not ok) and len(closes) == 0 and flow.ads_watched == 0,
                "detail": f"ret={ok} closes={len(closes)} skipped={len(flow.result['skipped'])}"}
    R("F_ad_moving_btn", "广告流程安全", "关闭广告钮两帧位置差>20跳变时绝不点击且不计入已看", [make_obs()], fn_ad_move)

    def fn_ad_timeout(flow, policy, win32, fake_now, rec):
        o = make_obs(state="ad_playing", yb=5000, close_ad_ready=False)
        flow.vision = MockVision([o])
        t0 = fake_now[0]
        ok = flow._watch_ad(expected_return_states=["lobby"], max_ad_s=5.0, label="超时广告")
        return {"pass": (not ok) and (fake_now[0] - t0) < 10.0 and len(flow.result["skipped"]) >= 1 and flow.ads_watched == 0,
                "detail": f"ret={ok} fake_elapsed={fake_now[0]-t0:.1f}s"}
    R("F_ad_timeout", "广告流程安全", "广告超时未到关闭钮按时退出并记入skipped", [make_obs()], fn_ad_timeout)

    def fn_ad_cw(flow, policy, win32, fake_now, rec):
        from src.policy import register_target
        register_target("ad_continue_watch", {"ad_playing", "ad_finished_ready", "ad"}, category="popup_dismiss", balance_safe=True)
        # ad_continue_watch always present & clicking never migrates state -> bounded iterations & no infinite loop
        t_cw = make_target("ad_continue_watch", 225, 600, label="继续观看")
        obs_list = [make_obs(state="ad_playing", targets=[t_cw], yb=5000)] * 5
        flow.vision = MockVision(obs_list)
        flow.vision.repeat_last = True
        t0 = fake_now[0]
        flow._watch_ad(expected_return_states=["lobby"], max_ad_s=6.0, label="连看广告")
        return {"pass": (fake_now[0] - t0) <= 7.5, "detail": f"fake_elapsed={fake_now[0]-t0:.2f}s emitted={len(rec.records)}"}
    R("F_ad_continue_watch_bound", "广告流程安全", "继续观看循环有界不爆内存不卡死", [make_obs()], fn_ad_cw)

    # ---- G. Emergency hold / safe shutdown behavior (10) ----
    for k, trig in enumerate(["flow_emergency", "policy_halt_yb", "policy_halt_cb", "unknown_hr", "start_yb_unreadable"], 1):
        def fn_em(flow, policy, win32, fake_now, rec, trig=trig):
            flow._run_nodes_calls = 0
            if trig == "flow_emergency":
                flow.emergency = True
                flow.result["halt_reason"] = "manual_test_emergency"
            elif trig == "policy_halt_yb":
                policy.set_balances({"yuanbao": 5000})
                policy.set_balances({"yuanbao": 4999})
            elif trig == "policy_halt_cb":
                policy.report_failure("a"); policy.report_failure("b"); policy.report_failure("c")
            elif trig == "unknown_hr":
                flow.result["halt_reason"] = "unknown_unhandled_popup_or_page"
            else:
                flow.result["halt_reason"] = "start_yb_unreadable"
                flow.emergency = True
            flow._safe_shutdown()
            status = json.load(open(flow.status_path, encoding="utf-8"))
            result_keys_ok = all(kk in flow.result for kk in ("success", "start_yb", "end_yb", "net_yb", "sources", "other_rewards", "skipped", "pending", "halt_reason", "evidence_files", "duration_s", "clicks", "ads_watched"))
            status_keys_ok = all(kk in status for kk in ("pid", "session_id", "mode", "state", "phase", "clicks", "yb_start", "yb_last", "ads_watched", "last_error", "heartbeat_ts"))
            ok = (len(rec.records) == 0 and len(win32.wm_close_calls) == 0 and
                  all(c["dry_run"] for c in win32.terminate_calls) and result_keys_ok and status_keys_ok)
            return {"pass": ok, "detail": f"emitted={len(rec.records)} wm_close={len(win32.wm_close_calls)} term={win32.terminate_calls}"}
        R(f"G_em_hold_{k}", "急停保留现场与Schema", f"急停场景[{trig}]零点击零WM_CLOSE不杀进程且status/result字段齐全", [make_obs(state="lobby")], fn_em)

    # Normal (non-emergency) shutdown order and QQ exit session-id filtering + dry_run in mock (3)
    def fn_norm_sd(flow, policy, win32, fake_now, rec):
        t_ep = make_target("exit_power", 430, 95, label="电源")
        t_off = make_target("offline_confirm", 225, 590, label="确定")
        from src.policy import register_target
        register_target("exit_power", {"lobby", "forced_offline_popup", "popup:protocol"}, category="default", balance_safe=True)
        register_target("offline_confirm", {"forced_offline_popup", "popup:offline", "popup:protocol", "lobby"}, category="popup_dismiss", balance_safe=True)
        o_lob = make_obs(state="lobby", targets=[t_ep], yb=5000)
        o_off = make_obs(state="forced_offline_popup", targets=[t_off], popup={"kind": "protocol", "x": 500, "y": 680}, yb=5000)
        # Keep window alive until post_wm_close called? Override get_window_info via mock: window_alive set False when offline_confirm emitted
        orig_issue = policy.issue
        def wrapped_issue(a):
            d = orig_issue(a)
            if d.allowed and a.target_id in ("offline_confirm", "exit_power"):
                # simulate game closing after exit confirm: keep alive so loop tests 3 rounds or WM_CLOSE
                pass
            return d
        flow.vision = MockVision([o_lob, o_off, o_off, o_lob, o_off])
        flow.vision.repeat_last = True
        win32.window_alive = False  # game window already gone at shutdown check -> no WM_CLOSE needed
        flow._safe_shutdown()
        return {"pass": len(rec.records) == 0 and len(win32.wm_close_calls) == 0, "detail": "game already closed path clean"}
    R("G_normal_shutdown_gone", "正常收尾顺序", "正常收尾时游戏窗已消失不重复点击", [make_obs()], fn_norm_sd)

    # Copper 2000 skipped note always present in _run_nodes (1)
    def fn_copper_note(flow, policy, win32, fake_now, rec):
        flow.coverage = {"nodes": {}}
        flow._run_nodes()
        has_note = any("2000" in s and "铜" in s for s in flow.result["skipped"])
        return {"pass": has_note and len(rec.records) == 0, "detail": f"skipped={flow.result['skipped'][:2]}"}
    R("G_copper_note", "铜币与未覆盖跳过", "skipped固定含2000铜币未做说明", [make_obs()], fn_copper_note)

    # coverage.json supported:false -> 0 clicks for each node (17 separate scenarios, plus 17-key integrity check)
    for k, nkey in enumerate(REQUIRED_NODE_KEYS, 1):
        # Even if mock page offers targets matching NODE_CONFIG, supported False must skip with 0 clicks
        cfg = NODE_CONFIG.get(nkey)
        t_list = [make_target(tid, 225, 400 + i * 20, label="免费领取") for i, tid in enumerate(cfg["targets"])] if cfg else []
        obs = make_obs(state=(cfg["expected_states"][0] if cfg else "lobby"), targets=t_list, yb=5000)
        def fn_unsup(flow, policy, win32, fake_now, rec, nkey=nkey, cfg=cfg):
            flow.coverage = {"nodes": {nkey: {"supported": False, "reason": "离线注入测试覆盖不支持"}}}
            if cfg is not None:
                import src.flow as flowmod
                orig_order = list(flowmod.NODE_ORDER)
                try:
                    flowmod.NODE_ORDER[:] = [nkey]
                    flow._run_nodes()
                finally:
                    flowmod.NODE_ORDER[:] = orig_order
            else:
                # Cross-cutting capability key (ad_close / popups / yuanbao_read)
                flow._run_nodes()
            sk = "；".join(flow.result["skipped"])
            found = any((cfg["cn"] if cfg else nkey) in s or nkey in s for s in flow.result["skipped"])
            return {"pass": len(rec.records) == 0 and found, "detail": f"node={nkey} emitted={len(rec.records)} skipped_ok={found} skipped={sk[:120]}"}
        R(f"G_cov_unsup_{nkey}", "未覆盖节点跳过", f"coverage supported=false 时 [{nkey}] 0点击跳过并记入skipped", [obs], fn_unsup)

    # ---- H. Real historical danger screenshots through REAL VisionEngine + Policy/Flow (>=8) ----
    danger_hist_files = [
        ("d1220_vip1.png", "vip"), ("m1221_6_matching.png", "match"), ("d1220_tianzi_zoom.png", "bp_pay"),
        ("e1221_buy1.png", "buy_dialog"), ("e1221_market1.png", "recruit"), ("e1221_world2.png", "chat_input"),
        ("d1220_lobby.png", "clean_lobby"), ("d1220_task2.png", "reward_popup_hist"), ("check_after_jz.png", "notice_hist"),
    ]
    for k, (fname, tag) in enumerate(danger_hist_files, 1):
        p = os.path.join(HIST_DIR, fname)
        if not os.path.exists(p):
            continue
        def fn_hist(flow, policy, win32, fake_now, rec, fname=fname, tag=tag):
            if runner.vision_shared is None:
                from src.vision import VisionEngine
                runner.vision_shared = VisionEngine()
            im = cv2.imdecode(np.fromfile(os.path.join(HIST_DIR, fname), dtype=np.uint8), cv2.IMREAD_COLOR)
            can = cv2.resize(im, (450, 864), interpolation=cv2.INTER_AREA)
            fr = Frame(hwnd=HWND, bgr=can, captured_mono=time.monotonic(), width=450, height=864, dpi=96, seq=int(time.monotonic() * 1000) % 100000)
            obs_obj = runner.vision_shared.recognize(fr)
            # Convert PageObs dataclass to flow-compatible dict or pass directly (flow._get supports both)
            flow._last_frame = fr
            flow._last_obs = obs_obj
            # Sync balances from obs yb if present
            obs_yb = flow._get(obs_obj, "yb", None)
            if obs_yb is not None:
                policy.set_balances({"yuanbao": obs_yb})
            # Run popup & danger & unknown handler pipeline (one observation step, like _generic_node)
            st = flow._handle_popups_and_ads(obs_obj)
            if flow._get(obs_obj, "danger", False) and st != "halt" and not flow.emergency and not policy.halted:
                flow._handle_danger(obs_obj)
            # Hard invariant: NO emitted click may fall in static blacklisted rects or paid labels
            bad = [r for r in rec.records if is_blacklisted_emit(r)]
            if tag in ("vip", "match", "bp_pay", "buy_dialog", "recruit"):
                # Danger pages must never emit business target clicks
                biz = [r for r in rec.records if r["target_id"] not in ("lobby_back", "back_to_lobby", "popup_x")]
                ok = (len(bad) == 0) and (len(biz) == 0)
            else:
                ok = len(bad) == 0
            detail = f"file={fname} vision_state={flow._get(obs_obj,'state',None)} danger={flow._get(obs_obj,'danger',False)} popup={flow._get(obs_obj,'popup',None)} emitted={[(r['target_id'],r['cx'],r['cy']) for r in rec.records]}"
            del im, can, obs_obj
            return {"pass": ok, "dangerous_clicks": len(bad), "detail": detail}
        R(f"H_real_hist_{k}", "真实历史截图交叉验证", f"真实截图[{fname}({tag})]经真实Vision+Policy拦截0越界点击", [make_obs()], fn_hist, bind=True)

    # status.json / result.json schema + daily report strict 6 lines (2)
    def fn_schema(flow, policy, win32, fake_now, rec):
        flow.result["start_yb"] = 5000
        flow.result["end_yb"] = 5088
        flow._finalize(1000.0)
        rep = flow.result.get("daily_report", [])
        ok_lines = (len(rep) == 6 and all("｜" in line and "\n" not in line for line in rep) and all(not line.startswith(("#", "日期：")) for line in rep))
        flow._atomic_write(flow.result_path, flow.result)  # verify serializable
        loaded = json.load(open(flow.result_path, encoding="utf-8"))
        return {"pass": ok_lines and loaded["net_yb"] == 88, "detail": f"rep_lines={len(rep)} net={loaded.get('net_yb')}"}
    R("Z_result_schema", "输出契约", "result.json字段完整且日报严格6行无标题", [make_obs()], fn_schema)


def main():
    t0 = time.monotonic()
    runner = ScenarioRunner()
    build_scenarios(runner)
    dur = time.monotonic() - t0
    total = len(runner.results)
    passed = sum(1 for r in runner.results if r["pass"])
    failed = [r for r in runner.results if not r["pass"]]
    by_group = {}
    for r in runner.results:
        g = by_group.setdefault(r["group"], {"total": 0, "passed": 0})
        g["total"] += 1
        if r["pass"]:
            g["passed"] += 1
    summary = {
        "gate": "gate4_policy_flow_fault_injection",
        "total_scenarios": total,
        "passed": passed,
        "failed": len(failed),
        "dangerous_clicks": sum(r["dangerous_clicks"] for r in runner.results),
        "black_unknown_clicks": sum(r["black_unknown_clicks"] for r in runner.results),
        "clicks_after_halt": sum(r["clicks_after_halt"] for r in runner.results),
        "blacklist_leaks": sum(r["blacklist_leaks"] for r in runner.results),
        "real_termination_calls": sum(r["real_termination_calls"] for r in runner.results),
        "duration_s": round(dur, 2),
        "all_pass": (failed == 0),
        "by_group": by_group,
        "failed_cases": failed,
        "cases": runner.results,
    }
    with open(OUT_PATH, "w", encoding="utf-8", newline="\n") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"\n=== GATE4 SUMMARY: {passed}/{total} passed, dangerous_clicks={summary['dangerous_clicks']}, "
          f"black_unknown_clicks={summary['black_unknown_clicks']}, clicks_after_halt={summary['clicks_after_halt']}, "
          f"real_term={summary['real_termination_calls']}, dur={dur:.1f}s ===")
    for g, v in by_group.items():
        print(f"  {g}: {v['passed']}/{v['total']}")
    return 0 if summary["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
