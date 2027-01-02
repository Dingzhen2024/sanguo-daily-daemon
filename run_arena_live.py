# -*- coding: utf-8 -*-
"""run_arena_live.py — 演武单局实机执行器（入口 + 战斗 + 胜利收尾）。

流程：
  Launcher/复用窗口 → [ArenaEntry 入口点击] → [ArenaVision + ArenaPolicy 战斗]
  → 胜利页落盘 → 关闭游戏窗口（--keep-open 可保留）。

入口阶段覆盖：重要通知右上角X、大厅「演武」、沙场演武「练武场」、
关卡地图当前关卡卡片、选主将（默认免费卡位 + 确定选择）、起始手牌（左侧牌堆 + 给主将）。
战斗阶段只点击 ArenaPolicy 给出的卡牌/按钮/目标/中央亮牌坐标。
"""
import argparse
import json
import os
import sys
import time
import traceback

SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)

import numpy as np  # noqa: E402

from src.win32io import Win32IO  # noqa: E402
from src.policy import PolicyKernel, canonical_to_client_norm  # noqa: E402
from src.vision import VisionEngine, write_image  # noqa: E402
from src.launcher import Launcher  # noqa: E402
from src.arena_entry import (  # noqa: E402
    ArenaEntry, ArenaEntryPolicy,
    PAGE_LOBBY, PAGE_MENU, PAGE_MAP, PAGE_PICK, PAGE_STARTER, PAGE_POPUP,
    PAGE_VICTORY_NEXT, PAGE_PICK_DEPUTY, PAGE_PICK_SKILL,
)
from src.arena_vision import ArenaVision  # noqa: E402
from src.arena_battle import ArenaPolicy  # noqa: E402

LOG_PATH = os.path.join(SYS, "logs", "arena_live.log")

ENTRY_PAGES = {PAGE_LOBBY, PAGE_MENU, PAGE_MAP, PAGE_PICK, PAGE_STARTER,
               PAGE_POPUP, PAGE_VICTORY_NEXT, PAGE_PICK_DEPUTY, PAGE_PICK_SKILL}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-console", action="store_true")
    ap.add_argument("--hwnd", type=int, default=0)
    ap.add_argument("--no-launch", action="store_true")
    ap.add_argument("--keep-open", action="store_true")
    ap.add_argument("--max-seconds", type=float, default=300.0)
    ap.add_argument("--max-clicks", type=int, default=120)
    ap.add_argument("--click-wait", type=float, default=0.55)
    ap.add_argument("--wait-sleep", type=float, default=0.4)
    ap.add_argument("--unknown-timeout", type=float, default=20.0)
    ap.add_argument("--tag", default=time.strftime("arena_%m%d_%H%M%S"))
    ap.add_argument("--until", choices=("victory", "deputy", "skill"), default="victory",
                    help="victory=第1关胜利即停；deputy=选完副将（任意免费副将）后停；"
                         "skill=继续到选完传说技能并点技能槽装配后停")
    ap.add_argument("--result-path", default=os.path.join(SYS, "arena_result.json"))
    ap.add_argument("--evidence-dir", default=None)
    args = ap.parse_args(argv)

    evidence_dir = args.evidence_dir or os.path.join(SYS, "evidence", args.tag)
    os.makedirs(evidence_dir, exist_ok=True)
    os.makedirs(os.path.join(SYS, "logs"), exist_ok=True)
    logf = open(LOG_PATH, "a", encoding="utf-8")

    def log(msg):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        try:
            print(line, flush=True)
        except Exception:
            pass
        try:
            logf.write(line + "\n")
            logf.flush()
        except Exception:
            pass

    log("=" * 70)
    log(f"arena live start tag={args.tag}")

    cfg_path = os.path.join(SYS, "config.json")
    with open(cfg_path, "r", encoding="utf-8") as f:
        config = json.load(f)
    config["max_runtime_s"] = max(600.0, args.max_seconds + 120.0)
    config["max_clicks"] = max(400, args.max_clicks * 3)

    win32 = Win32IO()
    if args.allow_console:
        win32.allow_console_session = True
    session_id = win32.session_id
    policy = PolicyKernel(config=config, win32=win32, mode="live",
                          session_id=session_id,
                          lock_dir=os.path.join(SYS, "locks"), require_mutex=True)
    if not policy.acquire_mutex():
        log("another instance holds mutex -> abort")
        logf.close()
        return 4

    hwnd = args.hwnd or 0
    launcher = None
    outcome = "running"
    success = False
    halt_reason = ""
    click_seq = 0
    actions_log = []
    t0 = time.monotonic()
    result = {}

    try:
        if not hwnd:
            if args.no_launch:
                found = [wi for wi in win32.enum_session_windows(session_id=session_id)
                         if "三国杀" in (getattr(wi, "title", "") or "")
                         and getattr(wi, "cls", "") == "Chrome_WidgetWin_1"
                         and getattr(wi, "visible", False)]
                if not found:
                    raise RuntimeError("no game window and --no-launch")
                hwnd = int(found[0].hwnd)
                log(f"attach existing game hwnd={hwnd}")
            else:
                launcher = Launcher(
                    win32, policy, VisionEngine(),
                    status_cb=lambda phase=None, state=None: log(f"  launcher phase={phase} state={state}"))
                info = launcher.launch()
                hwnd = int(info["hwnd"])
                log(f"launcher ready hwnd={hwnd} pid={info.get('pid')} "
                    f"client={info.get('client_size')} elapsed={info.get('elapsed_s')}")
        # restore / foreground
        wi = win32.get_window_info(hwnd)
        if wi is not None:
            if wi.is_iconic:
                win32.restore_and_place(hwnd)
            win32.set_foreground(hwnd)
            time.sleep(0.3)

        entry = ArenaEntry()
        entry_pol = ArenaEntryPolicy(settle_s=1.2)
        arena_vision = ArenaVision()
        battle_pol = ArenaPolicy()

        last_unknown_since = None
        last_frame = None
        last_sec_key = ""
        battle_started = False
        deputy_confirm_pending = False
        skill_slot_pending = False

        while True:
            elapsed = time.monotonic() - t0
            if elapsed > args.max_seconds:
                outcome, halt_reason = "timeout", f"超过 {args.max_seconds:.0f}s 未结束"
                break
            if click_seq >= args.max_clicks:
                outcome, halt_reason = "max_clicks", "达到最大点击数"
                break

            fr = win32.capture(hwnd)
            last_frame = fr
            ev = entry.classify(fr.bgr)

            # --until deputy：副将确认后页面离开选副将页即视为成功（不再继续点下一关）
            if args.until == "deputy" and deputy_confirm_pending and ev.page != PAGE_PICK_DEPUTY:
                success = True
                outcome = "deputy_confirmed"
                halt_reason = ""
                write_image(os.path.join(evidence_dir, "outcome_deputy_confirmed.png"), fr.bgr)
                log(f"OUTCOME deputy_confirmed next_page={ev.page} saved")
                break

            # --until skill：技能槽点击后离开选技能页（装配成功回到地图）即成功
            if args.until == "skill" and skill_slot_pending and ev.page != PAGE_PICK_SKILL:
                success = True
                outcome = "skill_confirmed"
                halt_reason = ""
                write_image(os.path.join(evidence_dir, "outcome_skill_confirmed.png"), fr.bgr)
                log(f"OUTCOME skill_confirmed next_page={ev.page} saved")
                break

            entry_here = ev.page in ENTRY_PAGES
            if ev.page == PAGE_VICTORY_NEXT and args.until != "deputy":
                entry_here = False  # 只打到胜利时交给 ArenaVision 收尾
            if entry_here:
                battle_started = False
                # 进入新关卡/新战斗前清空武将名缓存，保证敌将换人后重新读取
                arena_vision.clear_name_cache()
                act = entry_pol.decide(ev)
                skey = (ev.page, act.semantic, ev.selected, ev.give_gold, ev.point)
                if skey != last_sec_key or act.kind == "click":
                    log(f"[entry] page={ev.page} selected={ev.selected} give_gold={ev.give_gold} "
                        f"scores={ev.scores} -> {act.kind} {act.point} {act.reason}")
                    last_sec_key = skey
                if act.kind == "click" and act.point is not None:
                    cx, cy = int(act.point[0]), int(act.point[1])
                    if not (0 <= cx <= 450 and 0 <= cy <= 864):
                        outcome, halt_reason = "unsafe_point", f"入口点击越界 {act.point}"
                        break
                    nx, ny = canonical_to_client_norm(float(cx), float(cy))
                    r = win32._raw_click_client(hwnd, nx, ny)
                    click_seq += 1
                    actions_log.append({
                        "n": click_seq, "phase": "entry", "page": ev.page,
                        "semantic": act.semantic, "canonical": [cx, cy],
                        "reason": act.reason,
                    })
                    log(f"  CLICK#{click_seq} {ev.page}/{act.semantic} canon=({cx},{cy}) reason={act.reason}")
                    write_image(os.path.join(evidence_dir, f"entry_{click_seq:02d}_{ev.page}.png"), fr.bgr)
                    if ev.page == PAGE_PICK_DEPUTY and act.semantic == "deputy_confirm":
                        deputy_confirm_pending = True
                    if ev.page == PAGE_PICK_SKILL and act.semantic == "skill_slot":
                        skill_slot_pending = True
                    last_unknown_since = None
                    time.sleep(args.click_wait)
                else:
                    time.sleep(args.wait_sleep)
                continue

            # 非入口页：交给战斗感知（战斗/胜利/通关页）
            view = arena_vision.read_frame(fr.bgr)
            if view.page in ("battle", "victory", "clear"):
                last_unknown_since = None
                if not battle_started and view.page == "battle":
                    battle_started = True
                    log(f"[battle] start at elapsed={time.monotonic()-t0:.1f}s")
                if not battle_started and view.page in ("victory", "clear"):
                    # 入口流程直接落到胜利页（例如只复用已有残局）
                    pass
                action = battle_pol.decide(view)
                bkey = (view.page, view.prompt_text, action.kind, action.point, action.card_index)
                if bkey != last_sec_key or action.kind in ("click", "confirm", "cancel", "end_turn", "modal_pick"):
                    log(f"[battle] page={view.page} prompt={view.prompt_text!r} "
                        f"btn={view.buttons.left_label}/{view.buttons.left_color}|"
                        f"{view.buttons.right_label}/{view.buttons.right_color} "
                        f"hand={[c.name for c in view.hand]} modal={view.modal.detected} "
                        f"-> {action.kind} {action.point} {action.reason}")
                    last_sec_key = bkey
                if action.kind in ("terminal_victory", "terminal_clear"):
                    outcome = action.kind
                    success = True
                    halt_reason = ""
                    write_image(os.path.join(evidence_dir, f"outcome_{outcome}.png"), fr.bgr)
                    log(f"OUTCOME {outcome} saved")
                    break
                if action.kind == "stuck":
                    outcome, halt_reason = "stuck", action.reason
                    write_image(os.path.join(evidence_dir, "outcome_stuck.png"), fr.bgr)
                    break
                if action.kind == "wait" or action.point is None:
                    time.sleep(args.wait_sleep)
                    continue
                cx, cy = int(action.point[0]), int(action.point[1])
                if not (0 <= cx <= 450 and 0 <= cy <= 864):
                    outcome, halt_reason = "unsafe_point", f"战斗点击越界 {action.point}"
                    break
                nx, ny = canonical_to_client_norm(float(cx), float(cy))
                r = win32._raw_click_client(hwnd, nx, ny)
                click_seq += 1
                actions_log.append({
                    "n": click_seq, "phase": "battle", "page": view.page,
                    "kind": action.kind, "canonical": [cx, cy],
                    "card_index": action.card_index, "reason": action.reason,
                })
                log(f"  CLICK#{click_seq} battle/{action.kind} canon=({cx},{cy}) "
                    f"card={action.card_index} reason={action.reason}")
                time.sleep(args.click_wait)
                continue

            # 未知页：等待过渡/动画；持续未知则超时失败
            now = time.monotonic()
            if last_unknown_since is None:
                last_unknown_since = now
                log(f"[unknown] entry_scores={ev.scores} page={view.page} prompt={view.prompt_text!r}")
            if now - last_unknown_since > args.unknown_timeout:
                outcome, halt_reason = "unknown_page", f"未知页面持续>{args.unknown_timeout:.0f}s"
                write_image(os.path.join(evidence_dir, "outcome_unknown.png"), fr.bgr)
                break
            time.sleep(args.wait_sleep)

    except Exception as e:
        outcome = "exception"
        halt_reason = repr(e)
        log("EXCEPTION:\n" + traceback.format_exc())
        try:
            if launcher is not None:
                for ln in getattr(launcher, "trace", [])[-80:]:
                    log(f"  launcher trace: {ln}")
        except Exception:
            pass
    finally:
        elapsed = time.monotonic() - t0
        result = {
            "success": bool(success),
            "outcome": outcome,
            "halt_reason": halt_reason,
            "until": args.until,
            "clicks": click_seq,
            "elapsed_s": round(elapsed, 1),
            "hwnd": hwnd,
            "evidence_dir": evidence_dir,
            "actions": actions_log,
        }
        try:
            with open(args.result_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        log(f"END success={success} outcome={outcome} reason={halt_reason!r} "
            f"clicks={click_seq} elapsed={elapsed:.1f}s")
        if hwnd and not args.keep_open:
            try:
                ok = win32.post_wm_close(int(hwnd))
                log(f"post-run WM_CLOSE hwnd={hwnd} ok={ok}")
            except Exception as ce:
                log(f"post-run close exception: {ce}")
        try:
            policy.release_mutex()
        except Exception:
            pass
        logf.close()
    return 0 if success else 3


if __name__ == "__main__":
    sys.exit(main())
