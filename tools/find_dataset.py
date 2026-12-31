# -*- coding: utf-8 -*-
"""Locate historical screenshot dataset (read-only)."""
import os

TARGETS = {"d1220_daily.png", "d1220_after_water1.png", "00_start.png", "d1222_04_lobby.png"}
ROOTS = [
    r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat",
    r"D:\sanguo_daemon",
    r"D:\sg_probe_boot",
    r"C:\Users\20932\AppData\Local\Temp",
]
hits = []
for root in ROOTS:
    if not os.path.isdir(root):
        continue
    for dp, dn, fn in os.walk(root):
        # skip heavy dirs
        dn[:] = [d for d in dn if d not in (".venv", "venv", "node_modules", "__pycache__", ".git")]
        for f in fn:
            if f in TARGETS:
                hits.append(os.path.join(dp, f))
        if len(hits) > 20:
            break
print("hits:", len(hits))
for h in hits[:20]:
    print(" ", h)