# -*- coding: utf-8 -*-
"""monitor_gui.py — 主程序状态与 OCR 结果监控窗（只读，手动开关，默认关闭）。

只显示：
  1. 当前任务程序：运行状态 + 当前阶段
  2. 最近一次 OCR 结果（来自 live_status.json 的 ocr_last）
不抓屏、不点击、不输入、不控制主程序。
"""
import argparse
import json
import os
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_STATUS = os.path.join(ROOT, "live_status.json")

STAGE_TITLES = {
    "s_tree": "元宝树收获/浇水",
    "s_draw": "抽签",
    "s_qiri": "七日礼可领取",
    "s_taoyuan": "桃源种植与一键收获",
    "s_market": "集市免费礼包",
    "s_copper": "铜币商店",
    "s_clan": "战队擂鼓",
    "s_friend": "好友一键赠送",
    "s_world": "世界频道好友申请",
    "s_welfare": "超值福利金豆礼包",
    "s_daily": "每日任务领奖",
}
STATE_TITLES = {
    "running": "运行中",
    "finished": "已完成",
    "failed": "失败",
}


def read_status(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def format_state(st):
    if not isinstance(st, dict):
        return "程序状态：离线（未找到状态文件）"
    raw = str(st.get("state") or "").strip()
    return "程序状态：" + (STATE_TITLES.get(raw) or raw or "未知")


def format_stage(st):
    if not isinstance(st, dict):
        return "当前阶段：—"
    key = st.get("stage")
    if not key:
        return "当前阶段：等待进入任务"
    title = STAGE_TITLES.get(key)
    return f"当前阶段：{title}（{key}）" if title else f"当前阶段：{key}"


def format_ocr(st):
    if not isinstance(st, dict):
        return "暂无 OCR 结果"
    ocr = st.get("ocr_last")
    if not isinstance(ocr, dict):
        return "暂无 OCR 结果"
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ocr.get("ts"))))
    except Exception:
        ts = "-"
    kind = str(ocr.get("kind") or "OCR")
    lines = ocr.get("summary") or []
    if not isinstance(lines, list):
        lines = [str(lines)]
    parts = [f"时间：{ts}", f"类型：{kind}", ""]
    if lines:
        parts.extend(f"- {ln}" for ln in lines)
    else:
        parts.append("- （无结果）")
    return "\n".join(parts)


class MonitorApp:
    REFRESH_MS = 500

    def __init__(self, root, status_path):
        self.root = root
        self.status_path = status_path
        self.monitoring = False
        self._after_id = None
        self._last_ocr_text = None

        root.title("任务监控")
        sw = root.winfo_screenwidth()
        x = max(0, sw - 560 - 40)
        root.geometry(f"560x420+{x}+80")
        root.minsize(460, 320)

        top = tk.Frame(root, padx=12, pady=10)
        top.pack(fill="x")
        self.btn = tk.Button(top, text="开启监控", width=12, command=self.toggle)
        self.btn.pack(side="right")

        info = tk.Frame(top)
        info.pack(side="left", fill="x", expand=True)
        self.state_var = tk.StringVar(value="程序状态：未监控")
        self.stage_var = tk.StringVar(value="当前阶段：—")
        tk.Label(info, textvariable=self.state_var, anchor="w",
                 font=("Microsoft YaHei UI", 11, "bold")).pack(fill="x")
        tk.Label(info, textvariable=self.stage_var, anchor="w",
                 font=("Microsoft YaHei UI", 11)).pack(fill="x", pady=(4, 0))

        box = tk.LabelFrame(root, text="OCR 结果", padx=8, pady=8)
        box.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        wrap = tk.Frame(box)
        wrap.pack(fill="both", expand=True)
        scroll = tk.Scrollbar(wrap)
        scroll.pack(side="right", fill="y")
        self.ocr_text = tk.Text(wrap, wrap="word", height=12, state="disabled",
                                font=("Microsoft YaHei UI", 10),
                                yscrollcommand=scroll.set)
        self.ocr_text.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.ocr_text.yview)
        self._set_ocr_text("点击“开启监控”开始读取")

        root.protocol("WM_DELETE_WINDOW", self.close)

    def _set_ocr_text(self, text):
        if text == self._last_ocr_text:
            return
        self._last_ocr_text = text
        self.ocr_text.config(state="normal")
        self.ocr_text.delete("1.0", "end")
        self.ocr_text.insert("1.0", text)
        self.ocr_text.config(state="disabled")

    def toggle(self):
        if self.monitoring:
            self.stop()
        else:
            self.start()

    def start(self):
        self.monitoring = True
        self.btn.config(text="停止监控")
        self._refresh()
        self._schedule()

    def stop(self):
        self.monitoring = False
        self.btn.config(text="开启监控")
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        self.state_var.set("程序状态：监控已停止")

    def close(self):
        self.stop()
        self.root.destroy()

    def _schedule(self):
        if self.monitoring:
            self._after_id = self.root.after(self.REFRESH_MS, self._tick)

    def _tick(self):
        self._after_id = None
        if not self.monitoring:
            return
        self._refresh()
        self._schedule()

    def _refresh(self):
        st = read_status(self.status_path)
        self.state_var.set(format_state(st))
        self.stage_var.set(format_stage(st))
        self._set_ocr_text(format_ocr(st))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status-path", default=DEFAULT_STATUS)
    ap.add_argument("--auto-start", action="store_true",
                    help="启动后自动开启监控（主程序拉起时使用）；默认关闭，需手动点开启")
    args = ap.parse_args()
    root = tk.Tk()
    app = MonitorApp(root, args.status_path)
    if args.auto_start:
        root.after(100, app.start)
    root.mainloop()


if __name__ == "__main__":
    main()
