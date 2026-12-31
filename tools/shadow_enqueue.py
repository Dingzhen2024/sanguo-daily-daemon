# -*- coding: utf-8 -*-
"""Enqueue a command for the shadow-session broker and wait for completion.

Usage (run from the console session 5 shell):
  python -B tools\\shadow_enqueue.py --id probe2 --cmdline "..." [--wait-s 60] [--timeout-s 1800] [--log path]
Prints the done_<id>.json content (or exits 2 on wait timeout).
"""
import argparse
import json
import os
import sys
import time

QUEUE = r"D:\sanguo_daemon\tmp\shadow_queue"
BASE = r"D:\sanguo_daemon"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", default=None)
    ap.add_argument("--cmdline", required=True)
    ap.add_argument("--cwd", default=BASE)
    ap.add_argument("--log", default=None)
    ap.add_argument("--timeout-s", type=float, default=1800)
    ap.add_argument("--wait-s", type=float, default=60)
    ap.add_argument("--no-wait", action="store_true")
    args = ap.parse_args()
    os.makedirs(QUEUE, exist_ok=True)
    jid = args.id or time.strftime("%Y%m%d_%H%M%S")
    job = {"id": jid, "cmdline": args.cmdline, "cwd": args.cwd, "timeout_s": args.timeout_s}
    if args.log:
        job["log"] = args.log
    jp = os.path.join(QUEUE, f"job_{jid}.json")
    tmp = jp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False)
    os.replace(tmp, jp)
    print(f"enqueued {jid}")
    if args.no_wait:
        return 0
    done = os.path.join(QUEUE, f"done_{jid}.json")
    deadline = time.time() + args.wait_s
    while time.time() < deadline:
        if os.path.exists(done):
            with open(done, "r", encoding="utf-8") as f:
                d = json.load(f)
            print(json.dumps(d, ensure_ascii=False))
            return 0 if d.get("rc") == 0 else 3
        time.sleep(0.4)
    print(f"WAIT_TIMEOUT after {args.wait_s}s (job still running?)")
    return 2


if __name__ == "__main__":
    sys.exit(main())