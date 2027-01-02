# -*- coding: utf-8 -*-
"""record_gui.py — 悬浮录制控制窗（被动抓帧，只读不点击）。

功能：
  - 选择要抓帧的窗口（显示 HWND / 标题 / 客户区），可勾选显示全部窗口并重新扫描
  - 默认「按频率录帧」关闭：只在目标窗口内点击鼠标时录下那一帧
  - 勾选「按频率录帧」后：按设置的秒/帧连续抓帧
  - 帧格式默认 PNG（无损，适合裁模板）；同时记录点击位置 clicks.csv
输出：D:\\sanguo_daemon\\tests\\recordings\\play_mmdd_HHMMSS\\
  f00001_HHMMSS.png (或 .jpg), index.csv, clicks.csv, meta.json, record.log
  clicks.csv：seq,time,ts,button,screen_x,screen_y,client_x,client_y,canon_x,canon_y,
              inside,client_w,client_h（被动记录左右键按下位置，不拦截）
"""
import csv
import ctypes
import json
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

SYS = r"D:\sanguo_daemon"
if SYS not in sys.path:
    sys.path.insert(0, SYS)

import cv2  # noqa: E402
from src.win32io import Win32IO  # noqa: E402

CANON_W, CANON_H = 450, 864
GAME_TITLE = "三国杀"
GAME_CLASS = "Chrome_WidgetWin_1"


def clean_label(label):
    """备注名转成安全的 Windows 目录名片段（空则返回空串）。"""
    s = str(label or "").strip()
    for ch in '<>:"/\\|?*':
        s = s.replace(ch, "")
    s = "".join(c for c in s if ord(c) >= 32)
    s = s.strip().strip(".")[:24]
    return s


class MousePoller(threading.Thread):
    """被动轮询全局鼠标左右键按下（GetAsyncKeyState），不安装钩子、不拦截输入。"""

    def __init__(self, stop_ev, on_click):
        super().__init__(daemon=True)
        self.stop_ev = stop_ev
        self.on_click = on_click

    def run(self):
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        u = ctypes.windll.user32
        prev = {0x01: False, 0x02: False}
        while not self.stop_ev.is_set():
            for vk, name in ((0x01, "L"), (0x02, "R")):
                try:
                    down = bool(u.GetAsyncKeyState(vk) & 0x8000)
                except Exception:
                    down = False
                if down and not prev[vk]:
                    pt = POINT()
                    try:
                        u.GetCursorPos(ctypes.byref(pt))
                        self.on_click(name, int(pt.x), int(pt.y), time.time())
                    except Exception:
                        pass
                prev[vk] = down
            self.stop_ev.wait(0.01)


class RecordWorker:
    def __init__(self, on_update):
        self.on_update = on_update
        self.thread = None
        self.stop_ev = threading.Event()
        self.lock = threading.Lock()
        self.state = {
            "running": False, "frames": 0, "saved": 0, "clicks": 0, "out_dir": "",
            "last_error": "", "status": "空闲", "started": "", "periodic": False,
            "label": "",
        }

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)
        try:
            self.on_update()
        except Exception:
            pass

    def start(self, hwnd, interval, fmt, quality, periodic=False, label=""):
        if self.thread is not None and self.thread.is_alive():
            return False
        self.stop_ev.clear()
        tag = time.strftime("%m%d_%H%M%S")
        lab = clean_label(label)
        dirname = f"play_{tag}" + (f"_{lab}" if lab else "")
        out_dir = os.path.join(SYS, "tests", "recordings", dirname)
        n = 2
        while os.path.exists(out_dir):
            out_dir = os.path.join(SYS, "tests", "recordings", f"{dirname}_{n}")
            n += 1
        os.makedirs(out_dir, exist_ok=True)
        self._set(running=True, frames=0, saved=0, clicks=0, out_dir=out_dir,
                  last_error="", status="录制中", periodic=bool(periodic),
                  started=time.strftime("%Y-%m-%d %H:%M:%S"), label=lab)
        self.thread = threading.Thread(
            target=self._run, args=(hwnd, interval, fmt, quality, periodic, out_dir, lab),
            daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.stop_ev.set()

    def _run(self, hwnd, interval, fmt, quality, periodic, out_dir, label=""):
        log_path = os.path.join(out_dir, "record.log")
        meta_path = os.path.join(out_dir, "meta.json")
        index_path = os.path.join(out_dir, "index.csv")

        def log(msg):
            line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
            try:
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                pass

        win32 = Win32IO()
        info = win32.get_window_info(hwnd)
        meta = {
            "start": time.strftime("%Y-%m-%d %H:%M:%S"),
            "end": None, "hwnd": hwnd, "hwnd_hex": hex(hwnd),
            "pid": getattr(info, "pid", None),
            "cls": getattr(info, "cls", None),
            "title": getattr(info, "title", None),
            "client_size": list(getattr(info, "client_size", []) or []),
            "interval": interval, "format": fmt, "quality": quality,
            "periodic": bool(periodic), "label": label, "note": label,
            "frames": 0, "saved": 0, "stopped": None, "out_dir": out_dir,
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        log(f"record start hwnd={hex(hwnd)} periodic={periodic} interval={interval} "
            f"format={fmt} label={label!r} out={out_dir}")

        ext = ".jpg" if fmt == "jpg" else ".png"
        enc_params = [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)] if fmt == "jpg" \
            else [int(cv2.IMWRITE_PNG_COMPRESSION), 3]
        csvf = open(index_path, "w", newline="", encoding="utf-8")
        writer = csv.writer(csvf)
        writer.writerow(["seq", "time", "diff", "file"])
        clicks_path = os.path.join(out_dir, "clicks.csv")
        click_csvf = open(clicks_path, "w", newline="", encoding="utf-8")
        click_writer = csv.writer(click_csvf)
        click_writer.writerow(["seq", "time", "ts", "button", "screen_x", "screen_y",
                               "client_x", "client_y", "canon_x", "canon_y",
                               "inside", "client_w", "client_h"])
        click_lock = threading.Lock()
        click_count = [0]
        pending_clicks = []
        click_evt = threading.Event()

        def write_click_row(d, seq_val):
            with click_lock:
                click_count[0] += 1
                click_writer.writerow([
                    seq_val, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(d["ts"])),
                    f"{d['ts']:.3f}", d["button"], d["sx"], d["sy"], d["cx"], d["cy"],
                    f"{d['canx']:.1f}", f"{d['cany']:.1f}", d["inside"],
                    d["cw"], d["ch"]])
                click_csvf.flush()
                n = click_count[0]
            self._set(clicks=n)
            log(f"click {d['button']} seq={seq_val} screen=({d['sx']},{d['sy']}) "
                f"client=({d['cx']},{d['cy']}) canon=({d['canx']:.1f},{d['cany']:.1f}) "
                f"inside={d['inside']}")

        def on_click(button, sx, sy, ts):
            try:
                l, t, r, b = win32.get_client_rect_screen(hwnd)
                cw, ch = max(1, r - l), max(1, b - t)
                cx, cy = sx - l, sy - t
                inside = 1 if (0 <= cx < cw and 0 <= cy < ch) else 0
                canx = cx * CANON_W / cw
                cany = cy * CANON_H / ch
                d = {"ts": ts, "button": button, "sx": sx, "sy": sy, "cx": cx, "cy": cy,
                     "canx": canx, "cany": cany, "inside": inside, "cw": cw, "ch": ch}
                if (not periodic) and inside:
                    pending_clicks.append(d)
                    click_evt.set()
                else:
                    write_click_row(d, self.snapshot().get("frames", 0))
            except Exception as e:
                log(f"click log failed: {e}")

        seq = 0
        saved = 0
        prev_small = None
        gone = 0
        stopped = "stop_button"

        def save_frame(can):
            nonlocal seq, saved, prev_small
            seq += 1
            small = cv2.cvtColor(
                cv2.resize(can, (112, 216), interpolation=cv2.INTER_AREA),
                cv2.COLOR_BGR2GRAY)
            diff = 0.0 if prev_small is None else float(cv2.absdiff(small, prev_small).mean())
            prev_small = small
            fname = f"f{seq:05d}_{time.strftime('%H%M%S')}{ext}"
            ok, buf = cv2.imencode(ext, can, enc_params)
            if not ok:
                log(f"encode failed seq={seq}")
                fname = ""
            else:
                buf.tofile(os.path.join(out_dir, fname))
                saved += 1
            writer.writerow([seq, time.strftime("%Y-%m-%d %H:%M:%S"),
                             f"{diff:.2f}", fname])
            csvf.flush()
            return seq

        clicker = MousePoller(self.stop_ev, on_click)
        clicker.start()
        try:
            if periodic:
                while not self.stop_ev.is_set():
                    tick = time.time()
                    try:
                        fr = win32.capture(hwnd)
                        can = cv2.resize(fr.bgr, (CANON_W, CANON_H), interpolation=cv2.INTER_AREA)
                    except Exception as e:
                        gone += 1
                        self._set(last_error=str(e))
                        log(f"capture failed ({gone}): {e}")
                        if gone >= 3:
                            stopped = "window_gone"
                            break
                        self.stop_ev.wait(0.5)
                        continue
                    gone = 0
                    s = save_frame(can)
                    self._set(frames=s, saved=saved, last_error="")
                    wait = interval - (time.time() - tick)
                    if wait > 0:
                        self.stop_ev.wait(wait)
            else:
                last_alive_check = 0.0
                while not self.stop_ev.is_set():
                    click_evt.wait(0.2)
                    click_evt.clear()
                    if pending_clicks:
                        batch = pending_clicks[:]
                        pending_clicks.clear()
                        for d in batch:
                            if self.stop_ev.is_set():
                                break
                            try:
                                fr = win32.capture(hwnd)
                                can = cv2.resize(fr.bgr, (CANON_W, CANON_H),
                                                 interpolation=cv2.INTER_AREA)
                            except Exception as e:
                                gone += 1
                                self._set(last_error=str(e))
                                log(f"click capture failed ({gone}): {e}")
                                # 帧抓不到仍记录点击
                                write_click_row(d, seq)
                                if gone >= 3:
                                    stopped = "window_gone"
                                    break
                                continue
                            gone = 0
                            s = save_frame(can)
                            write_click_row(d, s)
                            self._set(frames=s, saved=saved, last_error="")
                        if stopped == "window_gone":
                            break
                    # 没点击时低频检查窗口是否还在
                    if time.time() - last_alive_check >= 1.0:
                        last_alive_check = time.time()
                        try:
                            wi = win32.get_window_info(hwnd)
                            if wi is None or not getattr(wi, "visible", True):
                                gone += 1
                                if gone >= 3:
                                    stopped = "window_gone"
                                    break
                            else:
                                gone = 0
                        except Exception:
                            gone += 1
                            if gone >= 3:
                                stopped = "window_gone"
                                break
        except Exception as e:
            stopped = f"exception: {e}"
            self._set(last_error=str(e))
            log(f"exception: {e!r}")
        finally:
            self.stop_ev.set()
            try:
                clicker.join(timeout=1.0)
            except Exception:
                pass
            with click_lock:
                click_csvf.close()
            csvf.close()
            n_clicks = click_count[0]
            meta["end"] = time.strftime("%Y-%m-%d %H:%M:%S")
            meta["frames"] = seq
            meta["saved"] = saved
            meta["clicks"] = n_clicks
            meta["stopped"] = stopped
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            log(f"record end frames={seq} saved={saved} clicks={n_clicks} stopped={stopped}")
            label = {"stop_button": "已停止", "window_gone": "窗口已关闭，已停止"}.get(
                stopped, f"异常停止: {stopped}")
            self._set(running=False, frames=seq, saved=saved, clicks=n_clicks, status=label)


class App:
    def __init__(self, root):
        self.root = root
        root.title("录制控制")
        root.geometry("380x430+40+40")
        root.attributes("-topmost", True)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.win32 = Win32IO()
        self.windows = []          # list of (hwnd, label)
        self.worker = RecordWorker(self.refresh_status)
        self.out_dir = ""

        frm = ttk.Frame(root, padding=8)
        frm.pack(fill="both", expand=True)

        row = ttk.Frame(frm); row.pack(fill="x")
        ttk.Label(row, text="目标窗口").pack(side="left")
        self.show_all = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="显示全部窗口", variable=self.show_all,
                        command=self.scan_windows).pack(side="right")
        ttk.Button(row, text="重新扫描", command=self.scan_windows).pack(side="right", padx=4)

        self.combo = ttk.Combobox(frm, state="readonly", height=12)
        self.combo.pack(fill="x", pady=(4, 2))
        self.combo.bind("<<ComboboxSelected>>", lambda e: self.refresh_status())

        self.lbl_info = ttk.Label(frm, text="句柄: -", wraplength=360, justify="left")
        self.lbl_info.pack(fill="x", pady=(2, 6))

        row_name = ttk.Frame(frm); row_name.pack(fill="x", pady=(0, 4))
        ttk.Label(row_name, text="备注名").pack(side="left")
        self.var_label = tk.StringVar(value="")
        self.entry_label = ttk.Entry(row_name, textvariable=self.var_label)
        self.entry_label.pack(side="left", fill="x", expand=True, padx=(4, 0))

        row2 = ttk.Frame(frm); row2.pack(fill="x")
        ttk.Label(row2, text="频率(秒/帧)").pack(side="left")
        self.var_interval = tk.StringVar(value="1.0")
        ttk.Entry(row2, textvariable=self.var_interval, width=6).pack(side="left", padx=(4, 12))
        ttk.Label(row2, text="格式").pack(side="left")
        self.var_fmt = tk.StringVar(value="png")
        ttk.Combobox(row2, textvariable=self.var_fmt, values=("png", "jpg"),
                     state="readonly", width=5).pack(side="left", padx=(4, 12))
        ttk.Label(row2, text="JPG质量").pack(side="left")
        self.var_q = tk.StringVar(value="90")
        ttk.Entry(row2, textvariable=self.var_q, width=4).pack(side="left", padx=4)

        row_freq = ttk.Frame(frm); row_freq.pack(fill="x", pady=(8, 0))
        self.var_periodic = tk.BooleanVar(value=False)
        self.chk_periodic = ttk.Checkbutton(row_freq, text="按频率录帧",
                                            variable=self.var_periodic)
        self.chk_periodic.pack(side="left")
        ttk.Label(row_freq, text="关(默认)=只在点击目标窗口时录一帧",
                  foreground="#666").pack(side="left", padx=(6, 0))

        row3 = ttk.Frame(frm); row3.pack(fill="x", pady=(10, 4))
        self.btn_start = ttk.Button(row3, text="开始录制", command=self.on_start)
        self.btn_start.pack(side="left", expand=True, fill="x")
        self.btn_stop = ttk.Button(row3, text="停止录制", command=self.worker.stop,
                                   state="disabled")
        self.btn_stop.pack(side="left", expand=True, fill="x", padx=6)
        self.btn_open = ttk.Button(row3, text="打开目录", command=self.on_open)
        self.btn_open.pack(side="left", expand=True, fill="x")

        self.lbl_status = ttk.Label(frm, text="状态: 空闲", wraplength=360, justify="left")
        self.lbl_status.pack(fill="x", pady=(8, 2))
        self.lbl_out = ttk.Label(frm, text="输出: -", wraplength=360, justify="left")
        self.lbl_out.pack(fill="x", pady=(2, 2))

        self.scan_windows()
        self.refresh_status()

    # ---- window list ----------------------------------------------------
    def scan_windows(self):
        cur = self.selected_hwnd()
        entries = []
        try:
            for wi in self.win32.enum_session_windows(session_id=self.win32.session_id):
                if not getattr(wi, "visible", False):
                    continue
                title = getattr(wi, "title", "") or ""
                cls = getattr(wi, "cls", "") or ""
                if not self.show_all.get():
                    if cls != GAME_CLASS and GAME_TITLE not in title:
                        continue
                cs = getattr(wi, "client_size", (0, 0))
                entries.append((int(wi.hwnd),
                                f"{title[:18] or '(无标题)'} | {cls[:22]} | {cs[0]}x{cs[1]} | 0x{int(wi.hwnd):X}"))
        except Exception:
            entries = []
        # 优先把含“三国杀”的窗口排前面
        entries.sort(key=lambda t: (GAME_TITLE not in self._title_of(t[0]), t[1]))
        self.windows = entries
        labels = [e[1] for e in entries]
        self.combo["values"] = labels
        if not labels:
            self.combo.set("")
        else:
            idx = 0
            if cur:
                for i, (h, _) in enumerate(entries):
                    if h == cur:
                        idx = i; break
            self.combo.current(idx)
        self.refresh_status()

    def _title_of(self, hwnd):
        try:
            info = self.win32.get_window_info(hwnd)
            return getattr(info, "title", "") or ""
        except Exception:
            return ""

    def selected_hwnd(self):
        i = self.combo.current()
        if 0 <= i < len(self.windows):
            return self.windows[i][0]
        return 0

    def selected_label(self):
        i = self.combo.current()
        if 0 <= i < len(self.windows):
            return self.windows[i][1]
        return ""

    # ---- actions --------------------------------------------------------
    def on_start(self):
        hwnd = self.selected_hwnd()
        if not hwnd:
            self.lbl_status.config(text="状态: 请先选一个窗口")
            return
        try:
            interval = float(self.var_interval.get())
            if interval < 0.05 or interval > 60:
                raise ValueError
        except Exception:
            self.lbl_status.config(text="状态: 频率需为 0.05~60 的秒数")
            return
        fmt = self.var_fmt.get().strip().lower()
        try:
            q = int(self.var_q.get())
            if not (40 <= q <= 100):
                q = 90
        except Exception:
            q = 90
        periodic = bool(self.var_periodic.get())
        label = self.var_label.get().strip()
        if self.worker.start(hwnd, interval, fmt, q, periodic=periodic, label=label):
            self.btn_start.config(state="disabled")
            self.btn_stop.config(state="normal")
            self.combo.config(state="disabled")
            self.chk_periodic.config(state="disabled")
            self.entry_label.config(state="disabled")
            self.refresh_status()

    def on_open(self):
        out = self.worker.snapshot().get("out_dir")
        if out and os.path.isdir(out):
            try:
                os.startfile(out)
            except Exception:
                pass

    def on_close(self):
        self.worker.stop()
        if self.worker.thread is not None:
            self.worker.thread.join(timeout=2.0)
        self.root.destroy()

    # ---- status refresh -------------------------------------------------
    def refresh_status(self):
        hwnd = self.selected_hwnd()
        if hwnd:
            try:
                info = self.win32.get_window_info(hwnd)
                cs = getattr(info, "client_size", (0, 0))
                self.lbl_info.config(
                    text=f"句柄: 0x{hwnd:X} | 标题: {getattr(info, 'title', '')} | "
                         f"客户区: {cs[0]}x{cs[1]}")
            except Exception as e:
                self.lbl_info.config(text=f"句柄: 0x{hwnd:X} | 读取窗口信息失败: {e}")
        else:
            self.lbl_info.config(text="句柄: -（未选到窗口）")

        st = self.worker.snapshot()
        running = st.get("running")
        if not running:
            self.btn_start.config(state="normal")
            self.btn_stop.config(state="disabled")
            self.combo.config(state="readonly")
            self.chk_periodic.config(state="normal")
            self.entry_label.config(state="normal")
        mode = "按频率" if st.get("periodic") else "仅点击帧"
        text = (f"状态: {st.get('status')} | 模式: {mode} | 已录 {st.get('frames', 0)} 帧 / "
                f"保存 {st.get('saved', 0)} 帧 | 点击 {st.get('clicks', 0)} 次")
        if st.get("last_error"):
            text += f" | 错误: {st['last_error']}"
        self.lbl_status.config(text=text)
        out = st.get("out_dir") or "-"
        self.lbl_out.config(text=f"输出: {out}")


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
