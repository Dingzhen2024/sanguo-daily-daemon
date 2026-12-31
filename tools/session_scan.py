# -*- coding: utf-8 -*-
"""Read-only: list WTS sessions and process counts per session (no input, no window ops)."""
import ctypes
import ctypes.wintypes as wt
import os
import sys

sys.path.insert(0, r"D:\sanguo_daemon")

from src.win32io import (  # noqa: E402
    get_current_session_id, get_console_session_id,
    enum_session_processes, pid_session_id,
)

print("self_session =", get_current_session_id())
print("console_session =", get_console_session_id())

wts = ctypes.windll.wtsapi32
WTS_CURRENT_SERVER_HANDLE = 0
WTSActive = 0
WTSConnected = 1
WTSConnectQuery = 2
WTSShadow = 3
WTSDisconnected = 4
WTSIdle = 5
WTSListen = 6
WTSReset = 7
WTSDown = 8
WTSInit = 9
STATE_NAMES = {v: k for k, v in dict(
    Active=WTSActive, Connected=WTSConnected, ConnectQuery=WTSConnectQuery,
    Shadow=WTSShadow, Disconnected=WTSDisconnected, Idle=WTSIdle, Listen=WTSListen,
    Reset=WTSReset, Down=WTSDown, Init=WTSInit).items()}


class WTS_SESSION_INFOW(ctypes.Structure):
    _fields_ = [
        ("SessionId", wt.DWORD),
        ("pWinStationName", wt.LPWSTR),
        ("State", ctypes.c_int),
    ]


pp = ctypes.POINTER(WTS_SESSION_INFOW)()
count = wt.DWORD(0)
ok = wts.WTSEnumerateSessionsW(WTS_CURRENT_SERVER_HANDLE, 0, 1, ctypes.byref(pp), ctypes.byref(count))
sessions = []
if ok:
    for i in range(count.value):
        s = pp[i]
        sessions.append((int(s.SessionId), s.pWinStationName, STATE_NAMES.get(int(s.State), str(s.State))))
    wts.WTSFreeMemory(pp)
print("sessions:", sessions)

ALL = None
for sid, name, st in sessions:
    try:
        procs = enum_session_processes(session_id=sid)
    except Exception as e:
        print("sid", sid, "enum err", e)
        continue
    names = {}
    for p in procs:
        names[p.name] = names.get(p.name, 0) + 1
    interesting = {k: v for k, v in names.items()
                   if any(x in k.lower() for x in ("qq", "python", "sanguo", "sg", "game", "browser", "chrome", "millennium", "sanguo"))}
    print("sid=%s(%s,%s) total=%d interesting=%s" % (sid, name, st, len(procs), interesting))