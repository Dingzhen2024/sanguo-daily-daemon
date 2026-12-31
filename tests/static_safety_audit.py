# -*- coding: utf-8 -*-
r"""Static red-line safety audit of D:\sanguo_daemon code (read-only, tiny memory)."""
import ast
import io
import tokenize
import hashlib
import json
import os
import re

ROOT = r"D:\sanguo_daemon"
OUT = os.path.join(ROOT, "tests", "artifacts", "static_safety_audit.json")

PROTECTED = {
    r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat\三国杀每日免费元宝SOP.md": {"size": 5428},
    r"C:\Users\20932\Doubao\chats\2026-12-17\new-chat\三国杀_启动.py": {"size": 17171, "mtime": "2026/12/18 23:56:16"},
}


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def code_without_comments_strings(src):
    """Strip docstrings/comments to inspect executable code tokens."""
    tree = ast.parse(src)
    lines = src.splitlines()
    out_tokens = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT):
            continue
        out_tokens.append(tok.string)
    return " ".join(out_tokens)


def main():
    findings = []
    checks = []

    py_files = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".venv", ".git", "_explore", "__pycache__")]
        for fn in files:
            if fn.endswith(".py"):
                py_files.append(os.path.join(base, fn))
    py_files.sort()

    input_call_re = re.compile(r"\b(SendInput|mouse_event|keybd_event|SetCursorPos)\s*\(")
    taskkill_re = re.compile(r"taskkill\s+/(?:F\s+)?IM\b|Get-Process\s+python\s*\|\s*Stop-Process", re.I)

    for p in py_files:
        rel = os.path.relpath(p, ROOT)
        if rel == os.path.join("tests", "static_safety_audit.py"):
            continue
        with open(p, "r", encoding="utf-8") as f:
            raw = f.read()
        code = code_without_comments_strings(raw)
        # Also remove plain string literals to avoid blacklist words tripping input regex (not needed for call regex)
        for m in input_call_re.finditer(code):
            # allow definitions/wrappers in win32io.py and self-window in run_probe.py; inspect caller context
            ok = rel in (os.path.join("src", "win32io.py"), os.path.join("tools", "run_probe.py"))
            checks.append({"file": rel, "rule": "input_api_location", "snippet": m.group(0), "pass": ok})
            if not ok:
                findings.append(f"Forbidden direct input call in {rel}: {m.group(0)}")
        for m in taskkill_re.finditer(code):
            checks.append({"file": rel, "rule": "no_taskkill_IM", "snippet": m.group(0), "pass": False})
            findings.append(f"taskkill /IM or batch python kill in {rel}")
        if "import seed_computer_use" in code or "CUA_GAC_SERVER_PORT" in code:
            checks.append({"file": rel, "rule": "no_cu_gac_dependency", "pass": False})
            findings.append(f"cu/GAC dependency in {rel}")

    # Check hardcoded session numbers in src (assignment to session_id = literal 5/7/8)
    for fn in ("win32io.py", "policy.py", "launcher.py", "flow.py"):
        p = os.path.join(ROOT, "src", fn)
        if not os.path.exists(p):
            continue
        with open(p, "r", encoding="utf-8") as f:
            src = code_without_comments_strings(f.read())
        for m in re.finditer(r"session_id\s*=\s*[578]\b", src):
            checks.append({"file": fn, "rule": "no_hardcoded_session_assignment", "snippet": m.group(0), "pass": False})
            findings.append(f"Hardcoded session_id in {fn}: {m.group(0)}")

    # Check BAT files: pure ASCII, CRLF, pythonw for daemon
    for bat in ("run_daemon.bat", "run_probe.bat"):
        bp = os.path.join(ROOT, bat)
        if os.path.exists(bp):
            b = open(bp, "rb").read()
            is_ascii = all(x < 128 for x in b)
            checks.append({"file": bat, "rule": "bat_ascii_and_crlf", "pass": is_ascii and b"\r\n" in b})

    # Protected user files untouched (size & mtime check)
    prot_status = {}
    for p, meta in PROTECTED.items():
        st = os.stat(p)
        import datetime
        mt = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y/%m/%d %H:%M:%S")
        ok = st.st_size == meta["size"]
        if "mtime" in meta:
            ok = ok and mt == meta["mtime"]
        prot_status[p] = {"size": st.st_size, "mtime": mt, "sha256": sha256_file(p), "untouched": ok}
        if not ok:
            findings.append(f"Protected file changed: {p}")

    passed = len(findings) == 0
    report = {
        "passed": passed,
        "findings": findings,
        "py_files_scanned": len(py_files),
        "checks_total": len(checks),
        "protected_files": prot_status,
        "checks": checks,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({"passed": passed, "findings": findings, "py_files_scanned": len(py_files), "checks_total": len(checks)}, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
