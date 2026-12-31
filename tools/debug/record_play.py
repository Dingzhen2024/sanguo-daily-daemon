# -*- coding: utf-8 -*-
r"""record_play.py — 被动录屏采样器：用户在玩游戏时按固定间隔抓帧留作样本。

只调用 Win32IO.capture() 读窗口画面，不点击、不拖拽、不发按键、不抢前台、
不关窗口；不参与 Policy，也不改 state/daily_done.json。

用法:
  python tools/debug/record_play.py
  python tools/debug/record_play.py --interval 1.0 --minutes 30 --wait 600
  python tools/debug/record_play.py --hwnd 0x123456 --out tests\\recordings\\play_xxx

输出目录（默认 D:\sanguo_daemon\recordings\play_mmdd_HHMMSS）:
  f00001_143205.jpg   规范 450x864 JPG
  index.csv           seq,time,diff（与上一帧的灰度平均差，便于挑页面切换点）
  meta.json           窗口信息与起止统计
  record.log          运行日志
"""
import argparse
import csv
import json
import os
import sys
import time

SYS = r"D:\sanguo_daemon"
if SYS not in sys.path:
    sys.path.insert(0, SYS)

import cv2  # noqa: E402

from src.win32io import Win32IO  # noqa: E402

CANON_W, CANON_H = 450, 864


def find_game_window(win32, title_sub="三国杀", cls="Chrome_WidgetWin_1"):
    for wi in win32.enum_session_windows(session_id=win32.session_id):
        if not getattr(wi, "visible", False):
            continue
        t = getattr(wi, "title", "") or ""
        if title_sub and title_sub not in t:
            continue
        if cls and getattr(wi, "cls", "") != cls:
            continue
        return wi
    return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None, help="输出目录（默认 recordings/play_mmdd_HHMMSS）")
    ap.add_argument("--interval", type=float, default=1.0, help="抓帧间隔秒（默认 1.0）")
    ap.add_argument("--minutes", type=float, default=30.0, help="最长录制分钟（默认 30）")
    ap.add_argument("--max-frames", type=int, default=3000)
    ap.add_argument("--wait", type=float, default=600.0,
                    help="等待游戏窗口出现的秒数（默认 600，0 表示不等待）")
    ap.add_argument("--hwnd", type=lambda s: int(s, 0), default=0)
    ap.add_argument("--title", default="三国杀")
    ap.add_argument("--class-name", default="Chrome_WidgetWin_1")
    ap.add_argument("--format", default="png", choices=("png", "jpg"), help="帧格式（默认 png，无损，适合裁模板）")
    ap.add_argument("--quality", type=int, default=90)
    ap.add_argument("--min-diff", type=float, default=0.0,
                    help="只保存与上一帧灰度平均差 >= 此值的帧（默认 0 全存）")
    args = ap.parse_args(argv)

    tag = time.strftime("%m%d_%H%M%S")
    out_dir = args.out or os.path.join(SYS, "tests", "recordings", f"play_{tag}")
    os.makedirs(out_dir, exist_ok=True)
    log_path = os.path.join(out_dir, "record.log")
    meta_path = os.path.join(out_dir, "meta.json")
    index_path = os.path.join(out_dir, "index.csv")
    logf = open(log_path, "a", encoding="utf-8")

    def log(msg):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        try:
            print(line, flush=True)
        except Exception:
            pass
        logf.write(line + "\n")
        logf.flush()

    win32 = Win32IO()
    log(f"record_play start argv={argv if argv is not None else sys.argv[1:]} session={win32.session_id}")

    hwnd = int(args.hwnd or 0)
    info = None
    deadline = time.time() + max(0.0, args.wait)
    while True:
        if not hwnd:
            wi = find_game_window(win32, args.title, args.class_name)
            if wi is not None:
                hwnd = int(wi.hwnd)
        if hwnd:
            try:
                info = win32.get_window_info(hwnd)
            except Exception:
                info = None
            if info is not None and getattr(info, "visible", True):
                break
            hwnd = 0
        if time.time() >= deadline:
            log(f"未找到游戏窗口（title含 {args.title!r}, class={args.class_name!r}），退出")
            logf.close()
            return 2
        time.sleep(0.5)

    log(f"attach hwnd={hwnd} cls={getattr(info, 'cls', '?')!r} title={getattr(info, 'title', '?')!r} "
        f"client={getattr(info, 'client_size', '?')}")
    meta = {
        "start": time.strftime("%Y-%m-%d %H:%M:%S"),
        "end": None,
        "hwnd": hwnd,
        "pid": getattr(info, "pid", None),
        "cls": getattr(info, "cls", None),
        "title": getattr(info, "title", None),
        "client_size": list(getattr(info, "client_size", []) or []),
        "interval": args.interval,
        "minutes": args.minutes,
        "max_frames": args.max_frames,
        "min_diff": args.min_diff,
        "format": args.format,
        "frames": 0,
        "saved": 0,
        "stopped": None,
        "out_dir": out_dir,
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    csvf = open(index_path, "w", newline="", encoding="utf-8")
    writer = csv.writer(csvf)
    writer.writerow(["seq", "time", "diff", "saved", "file"])

    t0 = time.time()
    end_at = t0 + max(0.0, args.minutes) * 60.0
    seq = 0
    saved = 0
    prev_small = None
    gone = 0
    stopped = "time_limit"

    try:
        while True:
            now = time.time()
            if now >= end_at:
                stopped = "time_limit"
                break
            if seq >= args.max_frames:
                stopped = "max_frames"
                break
            tick = time.time()
            try:
                fr = win32.capture(hwnd)
                can = cv2.resize(fr.bgr, (CANON_W, CANON_H), interpolation=cv2.INTER_AREA)
            except Exception as e:
                gone += 1
                log(f"capture failed ({gone}): {e}")
                if gone >= 3:
                    stopped = "window_gone"
                    break
                time.sleep(0.5)
                continue
            gone = 0
            seq += 1
            small = cv2.cvtColor(cv2.resize(can, (112, 216), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            diff = 0.0 if prev_small is None else float(cv2.absdiff(small, prev_small).mean())
            prev_small = small
            fname = ""
            if diff >= args.min_diff:
                ext = ".jpg" if args.format == "jpg" else ".png"
                fname = f"f{seq:05d}_{time.strftime('%H%M%S')}{ext}"
                params = ([int(cv2.IMWRITE_JPEG_QUALITY), int(args.quality)] if args.format == "jpg"
                          else [int(cv2.IMWRITE_PNG_COMPRESSION), 3])
                ok, buf = cv2.imencode(ext, can, params)
                if ok:
                    buf.tofile(os.path.join(out_dir, fname))
                    saved += 1
                else:
                    fname = ""
            writer.writerow([seq, time.strftime("%Y-%m-%d %H:%M:%S"), f"{diff:.2f}",
                             1 if fname else 0, fname])
            csvf.flush()
            if seq % 30 == 0:
                log(f"frames={seq} saved={saved} diff={diff:.2f} elapsed={time.time()-t0:.0f}s")
                meta["frames"] = seq
                meta["saved"] = saved
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=2)
            nxt = tick + args.interval
            if nxt > time.time():
                time.sleep(nxt - time.time())
    except KeyboardInterrupt:
        stopped = "ctrl_c"
    except Exception as e:
        stopped = f"exception: {e}"
        log(f"exception: {e!r}")
    finally:
        csvf.close()
        meta["end"] = time.strftime("%Y-%m-%d %H:%M:%S")
        meta["frames"] = seq
        meta["saved"] = saved
        meta["stopped"] = stopped
        meta["elapsed_s"] = round(time.time() - t0, 1)
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        log(f"record_play end frames={seq} saved={saved} stopped={stopped} out={out_dir}")
        logf.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())




