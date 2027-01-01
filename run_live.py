# -*- coding: utf-8 -*-
"""run_live.py — live trial runner for the template-anchor engine.

Usage (trial, real desktop session):
  python run_live.py --allow-console --max-runtime-s 900 --max-clicks 120

Flow: PolicyKernel(live, mutex) -> reuse running game window or Launcher() ->
LiveEngine.run() -> result JSON + 6-line daily report printed to stdout.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import traceback

SYS = r"D:\sanguo_daemon"
sys.path.insert(0, SYS)

LOG_PATH = os.path.join(SYS, "logs", "live_last.log")


def start_monitor_window(status_path, log):
    """拉起独立只读监控窗（不等待、不影响主循环时序）。"""
    script = os.path.join(SYS, "tools", "debug", "monitor_gui.py")
    if not os.path.isfile(script):
        log(f"monitor window skipped: script missing {script}")
        return None
    exe = sys.executable
    if os.name == "nt":
        pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(pyw):
            exe = pyw
    cmd = [exe, script, "--status-path", status_path, "--auto-start"]
    kw = {}
    if os.name == "nt":
        if exe.lower().endswith("python.exe"):
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kw["close_fds"] = True
    try:
        proc = subprocess.Popen(
            cmd, cwd=SYS, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        log(f"monitor window started pid={proc.pid}")
        return proc
    except Exception as e:
        log(f"monitor window start failed: {e}")
        return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-console", action="store_true",
                    help="Trial phase: allow real SendInput on the physical console session.")
    ap.add_argument("--max-runtime-s", type=float, default=900.0)
    ap.add_argument("--max-clicks", type=int, default=120)
    ap.add_argument("--yuanbao-decrease", type=int, default=100,
                    help="Trial tolerance for small yuanbao decreases (logged).")
    ap.add_argument("--yuanbao-guard", action="store_true",
                    help="Re-enable the yuanbao-read -> PolicyKernel balance halt coupling (default OFF: observe-only).")
    ap.add_argument("--nodes", default=None, help="Comma list of stage keys or pages (default all)")
    ap.add_argument("--ignore-done", action="store_true",
                    help="Testing: ignore & do not update state/daily_done.json (run all stages fresh).")
    ap.add_argument("--use-done", action="store_true",
                    help="With --nodes: still honor/write state/daily_done.json (default when --nodes given: bypass it).")
    ap.add_argument("--hwnd", type=int, default=0, help="Attach to an existing hwnd (skip launcher)")
    ap.add_argument("--no-launch", action="store_true", help="Never run the launcher")
    ap.add_argument("--keep-open", action="store_true",
                    help="Debug: do NOT WM_CLOSE the game window at the end of the run")
    ap.add_argument("--tag", default=None)
    ap.add_argument("--result-path", default=None)
    ap.add_argument("--status-path", default=None)
    ap.add_argument("--evidence-dir", default=None)
    ap.add_argument("--no-monitor", action="store_true",
                    help="不自动拉起监控窗口（默认随主程序启动）")
    args = ap.parse_args(argv)

    tag = args.tag or time.strftime("%m%d_%H%M%S")
    os.makedirs(os.path.join(SYS, "logs"), exist_ok=True)
    result_path = args.result_path or os.path.join(SYS, "live_result.json")
    status_path = args.status_path or os.path.join(SYS, "live_status.json")
    evidence_dir = args.evidence_dir or os.path.join(SYS, "evidence", f"live_{tag}")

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
    log(f"run_live start argv={sys.argv[1:] if argv is None else argv}")

    from src.win32io import Win32IO
    from src.policy import PolicyKernel
    from src.vision import VisionEngine
    from src.launcher import Launcher

    cfg_path = os.path.join(SYS, "config.json")
    with open(cfg_path, "r", encoding="utf-8") as f:
        config = json.load(f)
    config["max_runtime_s"] = args.max_runtime_s
    config["max_clicks"] = args.max_clicks
    config["yuanbao_allowed_decrease"] = args.yuanbao_decrease
    config["yuanbao_guard_enabled"] = bool(args.yuanbao_guard)
    # 测试灵活度：显式指定 --nodes 时默认绕过 state/daily_done.json（既不读也不写），
    # 保证想测哪一阶段就真跑哪一阶段；--ignore-done 用于全阶段强制重走。
    if args.ignore_done or (args.nodes and not args.use_done):
        config["persist_daily_state"] = False
        log("daily_done persistence: OFF (test mode)")

    # 2026-12-31 限制 evidence 截图缓存：超出 evidence_max_mb 时按最旧优先删
    # （保留 keep_hours 小时内的目录与本次 evidence_dir；只动 evidence 下的子目录/文件）
    try:
        from src.evidence_gc import prune_evidence
        gc = prune_evidence(os.path.dirname(os.path.abspath(evidence_dir)),
                            max_mb=float(config.get("evidence_max_mb", 300)),
                            keep_hours=float(config.get("evidence_keep_hours", 24)),
                            protect=evidence_dir, log=log)
        log(f"evidence gc: {gc['before_mb']:.1f}MB -> {gc['after_mb']:.1f}MB "
            f"removed={gc['removed_count']} freed={gc['freed_mb']:.1f}MB")
    except Exception as e:
        log(f"evidence gc exception: {e}")

    win32 = Win32IO()
    if args.allow_console:
        win32.allow_console_session = True
        log("win32.allow_console_session = True (trial, real desktop)")
    session_id = win32.session_id
    log(f"session_id={session_id}")

    lock_dir = os.path.join(SYS, "locks")
    os.makedirs(lock_dir, exist_ok=True)
    policy = PolicyKernel(config=config, win32=win32, mode="live",
                          session_id=session_id, lock_dir=lock_dir, require_mutex=True)
    if not policy.acquire_mutex():
        log("another instance holds the mutex -> abort")
        return 4
    launcher = None
    vision = VisionEngine()

    hwnd = args.hwnd or 0
    pid = 0
    yb0 = None
    try:
        if not hwnd:
            if args.no_launch:
                # attach to an existing 三国杀 window (first non-blank candidate)
                found = []
                for wi in win32.enum_session_windows(session_id=session_id):
                    title = getattr(wi, "title", "") or ""
                    cls = getattr(wi, "cls", "") or ""
                    if "三国杀" in title and cls == "Chrome_WidgetWin_1" and getattr(wi, "visible", False):
                        found.append(wi)
                if not found:
                    log("no game window and --no-launch given -> abort")
                    return 3
                hwnd = int(found[0].hwnd)
                log(f"attach existing game window hwnd={hwnd} title={found[0].title!r}")
            else:
                # Launcher: reuses a running non-blank game window if any, else
                # QQ quick-login -> panel -> QQGAME -> 双击三国杀行 -> game window
                def status_cb(phase=None, state=None):
                    log(f"  launcher status: phase={phase} state={state}")
                launcher = Launcher(win32, policy, vision, status_cb=status_cb)
                info = launcher.launch()
                for ln in getattr(launcher, "trace", [])[-80:]:
                    log(f"  launcher trace: {ln}")
                hwnd = int(info["hwnd"])
                yb0 = info.get("yb_start")
                log(f"launcher returned: hwnd={hwnd} pid={info.get('pid')} yb_start={yb0} "
                    f"client={info.get('client_size')} rect={info.get('client_rect')}")
    except Exception as e:
        log("launch phase exception:\n" + traceback.format_exc())
        if launcher is not None:
            for ln in getattr(launcher, "trace", [])[-120:]:
                log(f"  launcher trace: {ln}")
        policy.release_mutex()
        return 3

    # Make sure the window is foreground / restored before the live loop.
    try:
        info = win32.get_window_info(hwnd)
        log(f"game window: cls={info.cls!r} title={info.title!r} pid={info.pid} "
            f"client={info.client_size} rect={info.client_rect} iconic={info.is_iconic}")
        pid = info.pid
        if info.is_iconic:
            win32.restore_and_place(hwnd)
        win32.set_foreground(hwnd)
        time.sleep(0.4)
    except Exception:
        log("window info exception:\n" + traceback.format_exc())

    from src.live_engine import LiveEngine

    stages = None
    if args.nodes:
        stages = [s.strip() for s in args.nodes.split(",") if s.strip()]

    engine = LiveEngine(
        config=config, win32=win32, policy=policy, vision=vision,
        hwnd=hwnd, pid=pid, evidence_dir=evidence_dir,
        status_path=status_path, result_path=result_path,
        stages=stages, log_fn=log,
    )
    if yb0 is not None:
        engine.yb_start = yb0
    monitor_proc = None
    if not args.no_monitor:
        monitor_proc = start_monitor_window(status_path, log)
        try:
            # 监控窗启动可能短暂抢前台；立即把游戏窗切回前台再进主循环
            win32.set_foreground(hwnd)
            time.sleep(0.2)
        except Exception:
            pass
    try:
        result = engine.run()
    except Exception:
        log("engine exception:\n" + traceback.format_exc())
        result = {"success": False, "halt_reason": "engine_exception"}
    finally:
        try:
            policy.release_mutex()
        except Exception:
            pass

    # 6-line daily report (no title / table / blank lines / emoji)
    d = time.strftime("%Y-%m-%d")
    ok = "成功" if result.get("success") else "失败"
    yb_s = result.get("start_yb"); yb_e = result.get("end_yb"); net = result.get("net_yb")
    net_s = ("+" if (net is not None and net >= 0) else "") + str(net) if net is not None else "?"
    day_net = result.get("day_net_yb")
    day_s = ("+" if (day_net is not None and day_net >= 0) else "") + str(day_net) if day_net is not None else "?"
    th = result.get("tree_harvests") or []
    th_ok = sum(1 for r in th if r.get("ok"))
    lines = [
        f"日期｜{d}｜{ok}",
        f"元宝｜{yb_s}→{yb_e}，{net_s}，日积累{day_s}",
        f"来源｜驱动{result.get('clicks')}次点击，阶段完成{','.join(result.get('stages_done') or []) or '无'}",
        f"其它｜广告{result.get('ads_seen')}次，弹窗关闭{result.get('popup_dismissed')}次，元宝波动{len(result.get('yb_spend_events') or [])}次，元宝树收获闭环{th_ok}/{len(th)}",
        f"未做｜{result.get('halt_reason') or '无'}",
        f"待定｜详见 {result_path}",
    ]
    log("---- daily report ----")
    for ln in lines:
        log(ln)
    # 收尾：WM_CLOSE 关掉游戏窗 —— 下次从 QQ 重新走一遍干净流程，也不给复用探测
    # 留半路状态的残留窗（2026-12-27 起）。
    try:
        if hwnd and not args.keep_open:
            ok = win32.post_wm_close(int(hwnd))
            time.sleep(1.2)
            still = [int(w.hwnd) for w in win32.enum_session_windows(session_id=session_id)
                     if int(w.hwnd) == int(hwnd) and getattr(w, "visible", False)]
            log(f"post-run: WM_CLOSE game hwnd={hwnd} ok={ok} still_visible={bool(still)}")
            # 2026-12-29 用户偏好：退出时 QQ 一并退出（只结束本会话内 QQ.exe；
            # 物理主桌面会话会被安全闸拒绝，不影响用户正在用的 QQ；虚拟桌面会话生效）。
            try:
                tr = win32.terminate_session_processes(
                    names=("QQ.exe",), session_id=session_id, dry_run=False)
                rem = [p for p in win32.enum_session_processes(
                    session_id=session_id, name_filter="QQ.exe")]
                log(f"post-run: QQ exit session={session_id} ok={tr.get('ok')} "
                    f"terminated={tr.get('terminated_pids')} reason={tr.get('reason')} "
                    f"remaining={len(rem)}")
            except Exception as qe:
                log(f"post-run: QQ exit exception: {qe}")
        elif args.keep_open:
            log("post-run: --keep-open, game window left open")
    except Exception:
        log("post-run close exception:\n" + traceback.format_exc())
    log(f"run_live end exit={'0' if result.get('success') else '3'}")
    return 0 if result.get("success") else 3


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(traceback.format_exc() + "\n")
        except Exception:
            pass
        sys.exit(3)