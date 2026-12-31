# -*- coding: utf-8 -*-
"""evidence 证据截图缓存回收（2026-12-31 用户要求限制缓存大小）。

规则（保守，只动 evidence 下由本程序生成的截图目录/文件，不碰其它任何路径）：
  - 统计 evidence 根目录下所有文件总大小；
  - 如果总大小 <= max_mb：不动；
  - 否则按「目录/文件里最新文件的修改时间」从旧到新逐个整体删除（目录整棵删），
    直到总大小 <= max_mb，或只剩受保护项为止；
  - 受保护（永不删除）：protect 指定路径（本次运行的 evidence 目录）、
    以及最新文件修改时间在 keep_hours 小时以内的目录/文件。
"""
import os
import shutil
import time


def _entry_stats(path):
    total = 0
    newest = 0.0
    if os.path.isfile(path):
        try:
            st = os.stat(path)
            return st.st_size, st.st_mtime
        except OSError:
            return 0, 0.0
    for dp, _dn, fn in os.walk(path):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            total += st.st_size
            if st.st_mtime > newest:
                newest = st.st_mtime
    return total, newest


def prune_evidence(root, max_mb=300.0, keep_hours=24.0, protect=None,
                   dry_run=False, log=None):
    """回收 evidence 根目录到 max_mb 以内。返回统计 dict。"""
    root = os.path.abspath(root)
    prot_real = os.path.abspath(protect) if protect else None
    now = time.time()
    cutoff = now - float(keep_hours) * 3600.0
    entries = []
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name)
        if not (os.path.isdir(p) or os.path.isfile(p)):
            continue
        size, newest = _entry_stats(p)
        entries.append({"path": p, "name": name, "size": size,
                        "newest": newest, "dir": os.path.isdir(p)})
    before = sum(e["size"] for e in entries)
    target = float(max_mb) * 1024.0 * 1024.0
    freed = 0
    removed = []
    if before <= target:
        return {"before_mb": before / 1048576.0, "after_mb": before / 1048576.0,
                "removed": [], "removed_count": 0, "freed_mb": 0.0, "skipped_protected": []}
    cur = before
    skipped = []
    for e in sorted(entries, key=lambda x: x["newest"]):
        if cur <= target:
            break
        if prot_real and os.path.abspath(e["path"]) == prot_real:
            skipped.append(e["name"])
            continue
        if e["newest"] >= cutoff:
            skipped.append(e["name"])
            continue
        if not dry_run:
            try:
                if e["dir"]:
                    shutil.rmtree(e["path"])
                else:
                    os.remove(e["path"])
            except Exception as exc:  # noqa: BLE001
                if log:
                    log(f"evidence gc: remove {e['name']} failed: {exc}")
                continue
        cur -= e["size"]
        freed += e["size"]
        removed.append(e["name"])
    return {"before_mb": before / 1048576.0, "after_mb": cur / 1048576.0,
            "removed": removed, "removed_count": len(removed),
            "freed_mb": freed / 1048576.0, "skipped_protected": skipped}


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "evidence"))
    ap.add_argument("--max-mb", type=float, default=300.0)
    ap.add_argument("--keep-hours", type=float, default=24.0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    r = prune_evidence(a.root, max_mb=a.max_mb, keep_hours=a.keep_hours, dry_run=a.dry_run)
    print(json.dumps({k: (v if k != "removed" else v) for k, v in r.items()}, ensure_ascii=False, indent=1))
