# -*- coding: utf-8 -*-
"""Print a quick read-only snapshot of the current desktop session windows."""
import sys

sys.path.insert(0, r"D:\sanguo_daemon")
from src.win32io import Win32IO  # noqa: E402


def main():
    w = Win32IO()
    sid = w.session_id
    print("session_id:", sid)
    wins = w.enum_session_windows(session_id=sid)
    print("windows total:", len(wins))
    for wi in wins:
        t = (wi.title or "").strip()
        if not t:
            continue
        if any(k in t for k in ("三国杀", "QQ", "Chrome", "Edge", "WPS", "豆包")):
            print(f"  hwnd={wi.hwnd} pid={wi.pid} vis={wi.visible} iconic={wi.is_iconic} "
                  f"cls={wi.cls!r} title={t[:28]!r} size={wi.client_size}")
    for nm in ("QQ.exe", "python.exe"):
        try:
            ps = w.enum_session_processes(session_id=sid, name_filter=nm)
            print(f"procs {nm}: {len(ps)}", [getattr(p, 'pid', None) for p in ps][:12])
        except Exception as e:
            print("proc enum fail", nm, e)


if __name__ == "__main__":
    main()