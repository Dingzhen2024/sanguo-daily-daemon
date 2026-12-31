# -*- coding: utf-8 -*-
"""Read-only: list visible top-level windows of current session (Session 5)."""
import sys
sys.path.insert(0, r"D:\sanguo_daemon")
from src.win32io import enum_session_windows

wins = enum_session_windows(session_id=5, include_invisible=False)
print("total visible windows:", len(wins))
for w in wins:
    if w.title or w.cls in ("Chrome_WidgetWin_1",):
        print("hwnd=%s pid=%s cls=%r title=%r size=%s rect=%s iconic=%s" % (
            w.hwnd, w.pid, w.cls, w.title[:60], w.client_size, w.client_rect, w.is_iconic))