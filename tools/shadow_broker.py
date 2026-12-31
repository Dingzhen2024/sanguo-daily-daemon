# -*- coding: utf-8 -*-
"""Shadow-session command broker (v2).

Runs INSIDE the Doubao pip shadow session (virtual desktop). Polls
tmp\\shadow_queue\\job_*.json, executes sequentially, writes done_<id>.json.
v2 fixes:
  - single-instance mutex (Local\\SanguoShadowBrokerV2) -> no duplicate brokers
  - finished legacy jobs are archived at startup -> a restart never replays history
2026-12-28: heartbeat file removed (user: 不要用心跳).
"""
import ctypes
import glob
import json
import os
import shutil
import subprocess
import sys
import time

BASE = r"D:\sanguo_daemon"
QUEUE = os.path.join(BASE, "tmp", "shadow_queue")
ARCHIVE = os.path.join(QUEUE, "archive")
STARTED = os.path.join(BASE, "tmp", "shadow_broker_started.json")
LOG = os.path.join(BASE, "logs", "shadow_broker.log")
CREATE_NO_WINDOW = 0x08000000
MUTEX_NAME = "Local\\SanguoShadowBrokerV2"

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_mutex_handle = None  # keep alive for the whole process lifetime


def log(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} [broker pid={os.getpid()}] {msg}\n")
    except Exception:
        pass


def wjson(path: str, obj) -> None:
    tmp = path + f".{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def archive(*paths: str) -> None:
    os.makedirs(ARCHIVE, exist_ok=True)
    for p in paths:
        if not p or not os.path.exists(p):
            continue
        try:
            shutil.move(p, os.path.join(ARCHIVE, os.path.basename(p)))
        except Exception:
            pass


def startup_archive() -> None:
    """Archive any legacy job that was already attempted (done or started file exists)."""
    for jp in sorted(glob.glob(os.path.join(QUEUE, "job_*.json"))):
        name = os.path.basename(jp)
        jid = name[len("job_"):-len(".json")]
        done_p = os.path.join(QUEUE, f"done_{jid}.json")
        started_p = os.path.join(QUEUE, f"started_{jid}.json")
        if os.path.exists(done_p) or os.path.exists(started_p):
            archive(jp, done_p, started_p)
            log(f"startup-archived legacy job {jid}")


def main() -> int:
    global _mutex_handle
    os.makedirs(QUEUE, exist_ok=True)
    os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)

    _mutex_handle = _k32.CreateMutexW(None, False, MUTEX_NAME)
    err = ctypes.get_last_error()
    if not _mutex_handle or err == 183:  # NULL handle or ERROR_ALREADY_EXISTS
        log(f"another broker instance or mutex failed (handle={_mutex_handle}, err={err}) -> exit")
        return 0

    try:
        startup_archive()
    except Exception as e:  # noqa: BLE001
        log(f"startup_archive exception {e!r}")

    wjson(STARTED, {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": os.getpid(), "v": 2})
    log("broker v2 started")

    processed = set()
    while True:
        try:
            jobs = sorted(glob.glob(os.path.join(QUEUE, "job_*.json")))
            for jp in jobs:
                name = os.path.basename(jp)
                if name in processed:
                    continue
                jid = name[len("job_"):-len(".json")]
                done_path = os.path.join(QUEUE, f"done_{jid}.json")
                try:
                    with open(jp, "r", encoding="utf-8-sig") as f:
                        job = json.load(f)
                except Exception as e:  # noqa: BLE001
                    log(f"bad job {name}: {e!r}")
                    processed.add(name)
                    archive(jp)
                    continue
                processed.add(name)
                cmdline = job["cmdline"]
                cwd = job.get("cwd", BASE)
                log_path = job.get("log") or os.path.join(BASE, "logs", f"shadow_job_{jid}.log")
                timeout_s = float(job.get("timeout_s") or 1800)
                t0 = time.time()
                rc = None
                pid = None
                try:
                    os.makedirs(os.path.dirname(log_path), exist_ok=True)
                    with open(log_path, "ab") as lf:
                        lf.write(f"\n===== job {jid} start {time.strftime('%Y-%m-%d %H:%M:%S')} cmd={cmdline} =====\n".encode("utf-8"))
                        lf.flush()
                        p = subprocess.Popen(cmdline, cwd=cwd, stdout=lf, stderr=subprocess.STDOUT,
                                             creationflags=CREATE_NO_WINDOW)
                        pid = p.pid
                        started_path = os.path.join(QUEUE, f"started_{jid}.json")
                        wjson(started_path, {"id": jid, "pid": pid, "ts": t0})
                        log(f"job {jid} started pid={pid}")
                        try:
                            rc = p.wait(timeout=timeout_s)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            rc = -9
                            log(f"job {jid} TIMEOUT")
                except Exception as e:  # noqa: BLE001
                    rc = -1
                    log(f"job {jid} exception {e!r}")
                    try:
                        with open(log_path, "ab") as lf:
                            lf.write(f"\n[job exception] {e!r}\n".encode("utf-8"))
                    except Exception:
                        pass
                t1 = time.time()
                wjson(done_path, {"id": jid, "pid": pid, "rc": rc, "start": t0, "end": t1,
                                  "dur": round(t1 - t0, 2), "log": log_path})
                log(f"job {jid} done rc={rc} dur={t1 - t0:.1f}s")
                archive(jp, os.path.join(QUEUE, f"started_{jid}.json"))
        except Exception as e:  # noqa: BLE001
            log(f"loop exception {e!r}")
        time.sleep(0.6)
    return 0


if __name__ == "__main__":
    sys.exit(main())