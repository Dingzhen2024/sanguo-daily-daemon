# -*- coding: utf-8 -*-
"""Run as SYSTEM (scheduled task). Finds the active non-console session
(the Doubao shadow / virtual desktop session) and launches a command line
inside it with that session user's token.

Usage:  python shadow_launch.py --job-file <json>
job json: {"cmdline": "...", "cwd": "D:\\sanguo_daemon", "out": "D:\\...\\out.json"}
"""
import argparse
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes as w

LOG = r"D:\sanguo_daemon\logs\shadow_launch.log"
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
adv = ctypes.WinDLL("advapi32", use_last_error=True)
wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
userenv = ctypes.WinDLL("userenv", use_last_error=True)

WTS_CURRENT_SERVER_HANDLE = w.HANDLE(0)
WTS_ACTIVE = 0


class WTS_SESSION_INFO_W(ctypes.Structure):
    _fields_ = [("SessionId", w.DWORD), ("pWinStationName", w.LPWSTR), ("State", w.WORD)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR),
                ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD),
                ("dwXSize", w.DWORD), ("dwYSize", w.DWORD), ("dwXCountChars", w.DWORD),
                ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD), ("dwFlags", w.DWORD),
                ("wShowWindow", w.WORD), ("cbReserved2", w.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE),
                ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


def log(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [shadow_launch pid={os.getpid()}] {msg}\n")
    except Exception:
        pass


def list_sessions():
    sessions = []
    p = ctypes.POINTER(WTS_SESSION_INFO_W)()
    n = w.DWORD(0)
    ok = wts.WTSEnumerateSessionsW(WTS_CURRENT_SERVER_HANDLE, 0, 1, ctypes.byref(p), ctypes.byref(n))
    if not ok:
        return sessions, ctypes.get_last_error()
    try:
        for i in range(n.value):
            s = p[i]
            sessions.append({"sid": int(s.SessionId), "name": s.pWinStationName or "",
                             "state": int(s.State)})
    finally:
        wts.WTSFreeMemory(p)
    return sessions, 0


def get_user_of_session(sid: int) -> str:
    buf = ctypes.c_wchar_p()
    n = w.DWORD(0)
    r = wts.WTSQuerySessionInformationW(WTS_CURRENT_SERVER_HANDLE, sid, 5, ctypes.byref(buf), ctypes.byref(n))
    if not r:
        return ""
    try:
        return buf.value or ""
    finally:
        wts.WTSFreeMemory(buf)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job-file", required=True)
    args = ap.parse_args()
    with open(args.job_file, "r", encoding="utf-8-sig") as f:
        job = json.load(f)
    cmdline = job["cmdline"]
    cwd = job.get("cwd", r"D:\sanguo_daemon")
    out_path = job["out"]

    result = {"ok": False, "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "sessions": []}
    try:
        console_sid = int(k32.WTSGetActiveConsoleSessionId())
        sessions, err = list_sessions()
        result["console_sid"] = console_sid
        result["sessions"] = sessions
        candidates = [s for s in sessions
                      if s["state"] == WTS_ACTIVE and s["sid"] != 0 and s["sid"] != console_sid]
        result["candidates"] = candidates
        log(f"console={console_sid} sessions={sessions}")

        if not candidates:
            result["reason"] = "no_shadow_session"
        else:
            sid = candidates[0]["sid"]
            result["target_sid"] = sid
            hTok = w.HANDLE()
            ok = wts.WTSQueryUserToken(sid, ctypes.byref(hTok))
            err = ctypes.get_last_error()
            log(f"WTSQueryUserToken(sid={sid}) ok={ok} err={err}")
            if not ok:
                result["reason"] = f"WTSQueryUserToken_failed_err_{err}"
            else:
                hDup = w.HANDLE()
                ok = adv.DuplicateTokenEx(hTok, 0xF01FF, None, 2, 1, ctypes.byref(hDup))
                err = ctypes.get_last_error()
                log(f"DuplicateTokenEx ok={ok} err={err}")
                if not ok:
                    result["reason"] = f"DuplicateTokenEx_failed_err_{err}"
                else:
                    envp = ctypes.c_void_p()
                    cre = userenv.CreateEnvironmentBlock(ctypes.byref(envp), hDup, False)
                    si = STARTUPINFOW()
                    si.cb = ctypes.sizeof(si)
                    si.lpDesktop = "winsta0\\default"
                    pi = PROCESS_INFORMATION()
                    buf = ctypes.create_unicode_buffer(cmdline)
                    flags = 0x00000400 | 0x08000000  # CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
                    ok = adv.CreateProcessAsUserW(hDup, None, buf, None, None, False, flags,
                                                  envp if cre else None, cwd, ctypes.byref(si), ctypes.byref(pi))
                    err = ctypes.get_last_error()
                    log(f"CreateProcessAsUserW(sid={sid}) ok={ok} err={err} pid={pi.dwProcessId}")
                    if ok:
                        result["ok"] = True
                        result["child_pid"] = int(pi.dwProcessId)
                        try:
                            with open(out_path, "w", encoding="utf-8") as f:
                                json.dump(result, f, ensure_ascii=False, indent=1)
                        except Exception as e:  # noqa: BLE001
                            log(f"early out write failed: {e!r}")
                        if job.get("wait"):
                            log(f"waiting for child pid={pi.dwProcessId}")
                            k32.WaitForSingleObject(pi.hProcess, 0xFFFFFFFF)
                            ec = w.DWORD(0)
                            k32.GetExitCodeProcess(pi.hProcess, ctypes.byref(ec))
                            result["exit_code"] = int(ec.value)
                            log(f"child exited code={ec.value}")
                    else:
                        result["reason"] = f"CreateProcessAsUserW_failed_err_{err}"
    except Exception as e:  # noqa: BLE001
        result["reason"] = f"exception:{type(e).__name__}:{e}"
        log(f"EXC {e!r}")

    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
    except Exception as e:  # noqa: BLE001
        log(f"write out failed: {e!r}")
    log("result " + json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())