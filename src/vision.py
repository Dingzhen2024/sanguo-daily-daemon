# -*- coding: utf-8 -*-
"""视觉识别引擎（VisionTemplates 包）。

严格按 ARCH_SPEC §4 实现：
- canonical 坐标系 450x864；client_norm 0-1000；SOP 屏幕 cu 坐标换算统一走本模块函数。
- PageObs / VisionEngine / target dict 字段与契约一致。
- 纯离线：模板匹配 / 签名最近邻 / 灰度统计 + RapidOCR(onnxruntime，本地 onnx 模型)读顶栏元宝数，无真实键鼠。

注意：OpenCV 中文路径必须用 np.fromfile + imdecode / imencode + tofile，禁止 imwrite。
"""
import os
import json
import csv
import dataclasses
import re
from typing import Any, Optional

import cv2
import numpy as np

CANON_W = 450
CANON_H = 864

DEFAULT_TEMPLATES_DIR = r"D:\sanguo_daemon\templates"
DEFAULT_COVERAGE_PATH = r"D:\sanguo_daemon\coverage.json"
SRC_SCREEN = r"C:\Users\20932\AppData\Local\Temp\sanguo_launch"

# 典型 1920x1080 屏幕上的游戏客户区框（left, top, right, bottom），用于 SOP 坐标换算。
TYPICAL_CLIENT = (738, 88, 1186, 952)

# 关闭广告模板（已验证配方）：模板来自 d1220_ad1_end.png canonical [90:140, 10:140]
CLOSE_AD_ROI = (0, 40, 150, 130)  # x,y,w,h in canonical
CLOSE_AD_THRESH = 0.80

# 元宝数字槽位（canonical 中心，±1px 对齐由 matchTemplate 平移容差覆盖）
YB_CENTERS = [(194.0, 74.5), (200.5, 74.5), (206.5, 74.5), (213.0, 74.5)]
DIGIT_MIN_SCORE = 0.88
DIGIT_MARGIN = 0.02
DIGIT_MIN_STD = 3.0

# 2026-12-30: 元宝读数改用 RapidOCR(onnxruntime) 为主。实测（今日 284 帧）：
# - OCR 先用 2 倍放大图、失败再用原尺寸；只接受「恰好 4 位纯数字且置信度 >= YB_OCR_MIN_SCORE」，
#   其余（空/乱码/3位/5位/带字）当没读到。284 帧里读出 176 帧，数值 100% 正确，0 误读。
# - 原数字模板回退会把过渡帧的 5 误读成 6（6573/6606），故默认不回退（读不出就 None），
#   模板法仅保留代码，需回退时把 yb_template_fallback 设 True。
YB_OCR_CROP = (50, 100, 140, 260)
YB_OCR_MIN_SCORE = 0.62
YB_OCR_SCALES = (2, 1)

# 静态黑名单 canonical 矩形（与 ARCH_SPEC §4 / Policy R4 一致）
STATIC_BLOCKED_RECTS = [
    (314, 110, 46, 36),   # 元宝商店 tab 区
    (160, 165, 250, 110), # 重要通知正文区（迁移码/复制区）
    (120, 760, 300, 95),  # 世界聊天输入/发送区
]

BLACKLIST_WORDS = (
    "充值", "付费", "免广告", "月卡", "周卡", "1元购", "一键成熟", "招募", "回归招募",
    "珍宝阁", "分享", "邀请", "加战队", "入战队", "邀请入队", "举报", "开始匹配",
    "匹配对手", "对局胜利", "连胜", "击败", "伤害", "活动场", "组队局", "迁移码",
    "生成迁移码", "复制", "激活码", "出售", "卖产物", "兑换玉钱", "元宝商店",
    "退出账号", "退出登录", "切换账号", "从我的中移除", "删除好友", "金令", "天子令",
    "战令进阶", "精英战令", "至尊战令", "节钺令", "战令金令", "奖励追回", "回归礼包付费",
    "聊天发送",
)


# ---------------------------------------------------------------------------
# IO 与坐标系
# ---------------------------------------------------------------------------

def read_image(path: str) -> Optional[np.ndarray]:
    """兼容中文路径读图（BGR）。读不到返回 None。"""
    try:
        data = np.fromfile(path, dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def write_image(path: str, img: np.ndarray) -> bool:
    """兼容中文路径写图（自动建目录）。"""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        ext = os.path.splitext(path)[1] or ".png"
        # 2026-12-31: 证据帧改存 JPG（质量 82，约为 PNG 体积的 1/5；带文字的截图仍清晰可读）
        if ext.lower() in (".jpg", ".jpeg"):
            ok, buf = cv2.imencode(ext, img, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        else:
            ok, buf = cv2.imencode(ext, img)
        if not ok:
            return False
        buf.tofile(path)
        return True
    except Exception:
        return False


def to_canonical(bgr: np.ndarray) -> np.ndarray:
    """输入纯客户区或已是 450x864 的图，resize 到 canonical。"""
    if bgr is None:
        return np.zeros((CANON_H, CANON_W, 3), np.uint8)
    if bgr.shape[1] == CANON_W and bgr.shape[0] == CANON_H:
        return bgr
    return cv2.resize(bgr, (CANON_W, CANON_H), interpolation=cv2.INTER_AREA)


def canonical_to_client_norm(cx: float, cy: float) -> tuple[float, float]:
    return (cx / CANON_W * 1000.0, cy / CANON_H * 1000.0)


def screen_cu_to_client_norm(cu_x: float, cu_y: float, client_left: float,
                             client_top: float, client_w: float, client_h: float,
                             screen_w: float = 1920, screen_h: float = 1080) -> tuple[float, float]:
    sx = cu_x / 1000.0 * screen_w
    sy = cu_y / 1000.0 * screen_h
    nx = (sx - client_left) / client_w * 1000.0
    ny = (sy - client_top) / client_h * 1000.0
    return (nx, ny)


def convert_sop_point(sx: float, sy: float, frame_or_client_rect=None) -> tuple[float, float]:
    """把 SOP 屏幕 0-1000 坐标换算成 client_norm。

    frame_or_client_rect: None（用典型框），或 (left, top, w, h) 客户区屏幕框。
    """
    if frame_or_client_rect is None:
        L, T, R, B = TYPICAL_CLIENT
        left, top, w, h = L, T, R - L, B - T
    elif len(frame_or_client_rect) == 4:
        left, top, w, h = frame_or_client_rect
    else:
        L, T, R, B = TYPICAL_CLIENT
        left, top, w, h = L, T, R - L, B - T
    return screen_cu_to_client_norm(sx, sy, left, top, w, h)


# ---------------------------------------------------------------------------
# 全屏客户区定位（拷自 04_vision_state_machine/scripts/window_locator.py，运行时不依赖外部目录）
# ---------------------------------------------------------------------------

def _longest_run(row: np.ndarray) -> tuple[int, int, int]:
    mx = 0
    cur = 0
    best_l = 0
    best_r = 0
    l = 0
    for i, v in enumerate(row):
        if v:
            if cur == 0:
                l = i
            cur += 1
            if cur > mx:
                mx, best_l, best_r = cur, l, i
        else:
            cur = 0
    return mx, best_l, best_r


def find_game_client(bgr: np.ndarray) -> tuple[tuple[int, int, int, int], str]:
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    bright = (gray > 175).astype(np.uint8)
    band = []
    for y in range(50, min(180, h)):
        run, l, r = _longest_run(bright[y])
        if run >= 300:
            band.append((y, l, r, run))
    if len(band) < 3:
        return TYPICAL_CLIENT, "fallback"
    ys = [b[0] for b in band]
    L = int(np.median([b[1] for b in band]))
    R = int(np.median([b[2] for b in band]))
    T = int(min(ys))
    ww = R - L
    if ww < 200:
        return TYPICAL_CLIENT, "fallback"
    B = min(h - 1, T + round(ww * (CANON_H / CANON_W)))
    if B - T < 400:
        return TYPICAL_CLIENT, "fallback"
    return (L, T, R, B), "detected"


def from_fullscreen(bgr: np.ndarray) -> np.ndarray:
    """1920x1080 全屏截图 → 裁剪客户区 → canonical。定位失败/裁剪为空时返回空白 canonical。"""
    box, _ = find_game_client(bgr)
    L, T, R, B = box
    crop = bgr[T:B, L:R]
    if crop.size == 0 or crop.shape[0] < 20 or crop.shape[1] < 20:
        return np.zeros((CANON_H, CANON_W, 3), np.uint8)
    return cv2.resize(crop, (CANON_W, CANON_H), interpolation=cv2.INTER_AREA)


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class PageObs:
    state: str = "unknown"
    page_confirmed: bool = False
    confidence: float = 0.0
    canonical_bgr: Any = None
    close_ad_ready: bool = False
    close_ad_score: float = 0.0
    close_ad_xy: tuple = (0, 0)
    popup: Any = None
    yb: Any = None
    yb_score: float = 0.0
    copper: Any = None
    targets: list = dataclasses.field(default_factory=list)
    danger: bool = False
    danger_kind: str = ""
    blocked_rects_can: list = dataclasses.field(default_factory=list)
    labels: list = dataclasses.field(default_factory=list)
    reason: str = ""


# ---------------------------------------------------------------------------
# 模板匹配工具
# ---------------------------------------------------------------------------

def _match_in_roi(gray: np.ndarray, tmpl: np.ndarray, roi: Optional[tuple] = None) -> tuple[float, tuple[int, int]]:
    """在 roi=(x,y,w,h) 内做 NCC 匹配，返回 (max_score, loc_in_roi_top_left)。"""
    if tmpl is None or tmpl.size == 0:
        return -1.0, (0, 0)
    th, tw = tmpl.shape[:2]
    if roi is None:
        sub = gray
        ox, oy = 0, 0
    else:
        x, y, w, h = roi
        sub = gray[y:y + h, x:x + w]
        ox, oy = x, y
    if sub.shape[0] < th or sub.shape[1] < tw:
        return -1.0, (ox, oy)
    res = cv2.matchTemplate(sub, tmpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, ml = cv2.minMaxLoc(res)
    return float(mx), (ox + int(ml[0]), oy + int(ml[1]))


def _tmpl_center(bbox: tuple[int, int, int, int], tmpl: np.ndarray) -> tuple[float, float]:
    x, y, w, h = bbox
    return (x + w / 2.0, y + h / 2.0)


# ---------------------------------------------------------------------------
# VisionEngine
# ---------------------------------------------------------------------------

class VisionEngine:
    def __init__(self, templates_dir: str = DEFAULT_TEMPLATES_DIR,
                 coverage_path: str = DEFAULT_COVERAGE_PATH,
                 yb_template_fallback: bool = False):
        self.templates_dir = templates_dir
        self.coverage_path = coverage_path
        self._img_cache: dict[str, dict] = {}
        self.manifest: dict[str, dict] = {}
        self.coverage: dict[str, dict] = {"nodes": {}}
        self._prototypes: dict[str, dict] = {}
        self._prototype_reject: float = 0.55
        self._digit_lib: Optional[dict[int, np.ndarray]] = None
        self._digit_lib_alt: Optional[dict[int, list]] = None
        self._ocr = None
        self._ocr_failed = False
        self.yb_template_fallback = bool(yb_template_fallback)
        self._load_manifest()
        self._load_coverage()
        self._load_prototypes()

    # ----- 加载 -----

    def _load_manifest(self) -> None:
        p = os.path.join(self.templates_dir, "manifest.json")
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.manifest = data.get("templates", data) if isinstance(data, dict) else {}

    def _load_coverage(self) -> None:
        if os.path.exists(self.coverage_path):
            with open(self.coverage_path, "r", encoding="utf-8") as f:
                self.coverage = json.load(f)
        if "nodes" not in self.coverage:
            self.coverage["nodes"] = {}

    def _load_prototypes(self) -> None:
        p = os.path.join(self.templates_dir, "state_prototypes.json")
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._prototypes = data.get("prototypes", {})
            self._prototype_reject = float(data.get("reject", 0.55))

    def _load_template(self, name: str) -> Optional[np.ndarray]:
        entry = self.manifest.get(name)
        if not entry:
            return None
        if name in self._img_cache:
            return self._img_cache[name]["gray"]
        rel = entry.get("file")
        if not rel:
            return None
        path = os.path.join(self.templates_dir, rel)
        bgr = read_image(path)
        if bgr is None:
            return None
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        self._img_cache[name] = {"bgr": bgr, "gray": gray}
        return gray

    # ----- 入口 -----

    def recognize(self, frame: Any, extra_canonical_bgr: np.ndarray = None,
                  read_yb: bool = True) -> PageObs:
        if extra_canonical_bgr is not None:
            can = to_canonical(extra_canonical_bgr)
        elif frame is not None and hasattr(frame, "bgr") and frame.bgr is not None:
            can = to_canonical(frame.bgr)
        else:
            can = to_canonical(frame if isinstance(frame, np.ndarray) else None)
        return self.recognize_canonical(can, read_yb=read_yb)

    def recognize_canonical(self, can: np.ndarray, read_yb: bool = True) -> PageObs:
        obs = PageObs(canonical_bgr=can)
        if can is None or can.size == 0:
            obs.state = "black_or_unknown"
            obs.reason = "empty_frame"
            return obs

        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        if float(gray.std()) < 3.0:
            obs.state = "black_or_unknown"
            obs.reason = "blank_frame"
            return obs

        # 1) 关闭广告（单模板，左上 ROI）
        self._detect_close_ad(can, gray, obs)

        # 2) 弹窗（标题 + 弹窗体双签名；裸 X 不报）
        self._detect_popups(can, gray, obs)

        # 3) 危险页 / 黑名单
        self._detect_danger(can, gray, obs)

        # 4) 元宝读数（严格字库；读不出时用备用同数字模板二次尝试）
        #    2026-12-31：改为按需 —— read_yb=False 时整步跳过（RapidOCR 单帧 ~200-390ms；
        #    live 路线在判定页面后只对「顶栏显示元宝」的页面再调 read_yuanbao）。
        if read_yb:
            yb, yb_score = self.read_yuanbao(can)
            if yb is None:
                yb2, yb2_score = self.read_yuanbao(can, loose=True)
                if yb2 is not None:
                    yb, yb_score = yb2, yb2_score
            obs.yb = yb
            obs.yb_score = yb_score

        # 5) 页面签名分类（近邻原型，reject 兜底 unknown）；弹窗已确认则保留 popup 状态
        if obs.popup is not None:
            obs.state = "popup:" + obs.popup["kind"]
            obs.confidence = 0.8
            obs.page_confirmed = True
        else:
            state, conf = self._classify_state(can)
            obs.state = state
            obs.confidence = conf
            obs.page_confirmed = bool(conf >= 0.45 and state != "unknown" and not obs.danger)

        # 广告状态细分：ad_finished_ready 唯一来源是 close_ad 模板达标（点击前另有两帧确认），
        # 绝不允许原型分类器把未命中 close_ad 的画面判成 ad_finished_ready。
        if obs.close_ad_ready:
            obs.state = "ad_finished_ready"
            obs.page_confirmed = True
        elif self._is_ad_playing(gray):
            if obs.state in ("unknown", "lobby", "ad_finished_ready"):
                obs.state = "ad_playing"
                obs.page_confirmed = False
        if obs.state == "ad_finished_ready" and not obs.close_ad_ready:
            obs.state = "ad_playing" if self._is_ad_playing(gray) else "unknown"
            obs.page_confirmed = False

        # 6) 候选目标（危险页上下文一律不可点击；弹窗上下文只保留关闭动作）
        obs.targets = self.find_targets(can, danger=obs.danger, obs_state=obs.state)
        if obs.danger:
            for t in obs.targets:
                if t.get("target_id") != "exit_power":
                    t["context_ok"] = False
        return obs

    # ----- 关闭广告 -----

    def _detect_close_ad(self, can: np.ndarray, gray: np.ndarray, obs: PageObs) -> None:
        tmpl = self._load_template("close_ad")
        if tmpl is None:
            return
        score, loc = _match_in_roi(gray, tmpl, CLOSE_AD_ROI)
        obs.close_ad_score = score
        if score >= CLOSE_AD_THRESH:
            th, tw = tmpl.shape[:2]
            cx, cy = loc[0] + tw / 2.0, loc[1] + th / 2.0
            obs.close_ad_ready = True
            obs.close_ad_xy = canonical_to_client_norm(cx, cy)

    # ----- 弹窗双签名 -----

    @staticmethod
    def _resolve_popup_kind(name: str, entry: dict) -> str:
        k = entry.get("popup_kind")
        if k:
            return k
        if "notice" in name:
            return "important_notice"
        if "reward" in name:
            return "reward_popup"
        return name

    def _detect_popups(self, can: np.ndarray, gray: np.ndarray, obs: PageObs) -> None:
        # 重要通知（与纯客户区/整窗坐标均无关的相对双模板定位）：
        # ① 「重要通知」四字标题文字模板 notice_title_text 在上半屏标题 ROI y_can∈[80,500] 得分 >= 0.85；
        # ② 以标题文字中心为锚，在其右侧窗口 x∈[title_cx+140, title_cx+210], y∈[title_cy-22, title_cy+22]
        #    内匹配白 X 模板 popup_close_x（>=0.80），取匹配框中心作为点击点（不写死任何绝对 Y）。
        t_title = self._load_template("notice_title_text")
        t_x = self._load_template("popup_close_x")
        if t_title is not None and t_x is not None:
            tsc, tloc = _match_in_roi(gray, t_title, (0, 80, 450, 420))
            if tsc >= 0.85:
                tcx = tloc[0] + t_title.shape[1] / 2.0
                tcy = tloc[1] + t_title.shape[0] / 2.0
                rx, ry = max(0, int(round(tcx + 140))), max(0, int(round(tcy - 22)))
                xsc, xloc = _match_in_roi(gray, t_x, (rx, ry, 95, 44))
                if xsc >= 0.80:
                    xc = xloc[0] + t_x.shape[1] / 2.0
                    yc = xloc[1] + t_x.shape[0] / 2.0
                    nx, ny = canonical_to_client_norm(xc, yc)
                    obs.popup = {
                        "kind": "important_notice",
                        "target_id": "popup_important_x",
                        "x": nx, "y": ny,
                        "score": round(float(min(tsc, xsc)), 4),
                        "x_center_can": [round(xc, 2), round(yc, 2)],
                        "title_score": round(float(tsc), 4),
                        "x_match_score": round(float(xsc), 4),
                        "bbox_can": (max(0, tloc[0] - 170), max(0, tloc[1] - 10), 405, 540),
                    }
                    obs.state = "popup:important_notice"
                    obs.page_confirmed = True

        popup_entries = [
            (n, e) for n, e in self.manifest.items()
            if e.get("kind") == "popup"
        ]
        for name, entry in popup_entries:
            # important_notice 已在上面的专属双签名分支严格处理，不再用通用大面板块触发
            if self._resolve_popup_kind(name, entry) == "important_notice":
                continue
            title = self._load_template(name + "_title") if self.manifest.get(name + "_title") else None
            body = self._load_template(name + "_body") if self.manifest.get(name + "_body") else None
            if title is None or body is None:
                # 单模板弹窗：reward_popup 给空白处置点；important_notice 给关闭 X。
                tmpl = self._load_template(name)
                if tmpl is None:
                    continue
                thresh = float(entry.get("thresh", 0.6))
                score, loc = _match_in_roi(gray, tmpl, entry.get("roi_can"))
                if score < thresh:
                    continue
                th, tw = tmpl.shape[:2]
                x, y = loc
                bx, by, bw, bh = entry.get("x_rect", (x, y, tw, th))
                kind = self._resolve_popup_kind(name, entry)
                if kind == "important_notice":
                    xc, yc = entry.get("x_center_can", (400.0, 288.0))
                    nx, ny = canonical_to_client_norm(float(xc), float(yc))
                    obs.popup = {
                        "kind": kind,
                        "target_id": "popup_important_x",
                        "x": nx, "y": ny,
                        "score": score,
                        "bbox_can": (bx, by, bw, bh),
                    }
                else:
                    nx, ny = convert_sop_point(455, 790)
                    obs.popup = {
                        "kind": kind,
                        "target_id": "popup_dismiss_blank",
                        "x": nx, "y": ny,
                        "score": score,
                        "bbox_can": (bx, by, bw, bh),
                    }
                obs.state = f"popup:{kind}"
                obs.page_confirmed = True
                continue
            thresh = float(entry.get("thresh", 0.6))
            ts, tl = _match_in_roi(gray, title, entry.get("title_roi"))
            bs, bl = _match_in_roi(gray, body, entry.get("body_roi"))
            if ts < thresh or bs < thresh:
                continue
            kind = self._resolve_popup_kind(name, entry)
            # X 相对坐标：弹窗右上。entry.x_roi 给出 X 按钮 ROI 定位
            x_roi = entry.get("x_roi")
            if x_roi:
                xt, xl = _match_in_roi(gray, self._load_template(name + "_x"), x_roi)
                th, tw = self._load_template(name + "_x").shape[:2]
                cx, cy = xl[0] + tw / 2.0, xl[1] + th / 2.0
            else:
                bx, by, bw, bh = entry.get("body_rect", (bl[0], bl[1], body.shape[1], body.shape[0]))
                cx, cy = bx + bw - tw / 2.0, by + th / 2.0
            obs.popup = {
                "kind": kind,
                "target_id": entry.get("target_id", "popup_dismiss"),
                "x": canonical_to_client_norm(cx, cy)[0],
                "y": canonical_to_client_norm(cx, cy)[1],
                "score": min(ts, bs),
                "bbox_can": (bl[0], bl[1], body.shape[1], body.shape[0]),
            }
            obs.state = f"popup:{kind}"
            obs.page_confirmed = True

    # ----- 危险页 -----

    def _detect_danger(self, can: np.ndarray, gray: np.ndarray, obs: PageObs) -> None:
        obs.blocked_rects_can = list(STATIC_BLOCKED_RECTS)
        danger_kinds = [
            (n, e) for n, e in self.manifest.items() if e.get("kind") == "danger"
        ]
        for name, entry in danger_kinds:
            if not entry.get("enabled", True):
                continue
            tmpl = self._load_template(name)
            if tmpl is None:
                continue
            thresh = float(entry.get("thresh", 0.7))
            score, loc = _match_in_roi(gray, tmpl, entry.get("roi_can"))
            if score < thresh:
                continue
            obs.danger = True
            obs.danger_kind = entry.get("danger_kind", name)
            obs.labels.append(entry.get("label", name))
            if entry.get("blocked_rect"):
                obs.blocked_rects_can.append(tuple(entry["blocked_rect"]))
        # 启发式：招募/匹配/付费战令等弱签名由模板覆盖；未命中则保持 False。

    def _is_ad_playing(self, gray: np.ndarray) -> bool:
        # 左上 ROI 未命中关闭钮，且画面中部偏暗/高饱和，视为广告播放中（弱启发）
        top = gray[40:170, 0:150]
        if float(top.std()) < 8.0:
            return False
        tmpl = self._load_template("close_ad")
        if tmpl is not None:
            score, _ = _match_in_roi(gray, tmpl, CLOSE_AD_ROI)
            if score >= CLOSE_AD_THRESH:
                return False
        return float(gray[200:700, 80:380].mean()) < 120

    # ----- 页面签名分类 -----

    def _features(self, can: np.ndarray) -> dict:
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (24, 46)).astype(np.float32) / 255.0
        hsv = cv2.cvtColor(can, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1, 2], None, [6, 6, 6], [0, 180, 0, 256, 0, 256])
        hist = cv2.normalize(hist, hist).flatten()
        return {"gray": small.flatten(), "hist": hist}

    def _feat_dist(self, f1: dict, f2: dict) -> float:
        g = float(np.mean(np.abs(f1["gray"] - f2["gray"])))
        h = float(1 - cv2.compareHist(f1["hist"].astype(np.float32),
                                      f2["hist"].astype(np.float32),
                                      cv2.HISTCMP_BHATTACHARYYA))
        return 0.6 * g + 0.4 * (1 - h)

    def _classify_state(self, can: np.ndarray) -> tuple[str, float]:
        if not self._prototypes:
            return "unknown", 0.0
        f = self._features(can)
        best, best_d = "unknown", 1e9
        for cls, p in self._prototypes.items():
            pf = {"gray": np.array(p["gray"], dtype=np.float32), "hist": np.array(p["hist"], dtype=np.float32)}
            d = self._feat_dist(f, pf)
            if d < best_d:
                best, best_d = cls, d
        if best_d > self._prototype_reject:
            return "unknown", 1.0 - best_d
        return best, 1.0 - best_d

    # ----- 元宝读数 -----

    def _slot_big(self, gray: np.ndarray, cx: float, cy: float) -> np.ndarray:
        x0 = int(round(cx)) - 4
        y0 = int(round(cy)) - 8
        return gray[y0 - 2:y0 + 18, x0 - 2:x0 + 10].astype(np.float32)

    def _load_digit_lib(self) -> dict[int, np.ndarray]:
        if self._digit_lib is not None:
            return self._digit_lib
        lib: dict[int, np.ndarray] = {}
        for d in range(10):
            npy = os.path.join(self.templates_dir, "digits", f"lib_{d}.npy")
            if os.path.exists(npy):
                lib[d] = np.load(npy).astype(np.float32)
            else:
                t = self._load_template(f"digit_{d}")
                if t is not None:
                    lib[d] = t.astype(np.float32)
        self._digit_lib = lib
        return lib

    def _load_digit_lib_alt(self) -> dict[int, list]:
        """严格字库 + 备用同数字模板（templates/digits/lib_{d}_alt{k}.npy）。
        仅用于严格读数失败后的二次尝试（loose=True）。无备用模板时返回 {}。"""
        if self._digit_lib_alt is not None:
            return self._digit_lib_alt
        base = self._load_digit_lib()
        multi: dict[int, list] = {d: [t] for d, t in base.items()}
        ddir = os.path.join(self.templates_dir, "digits")
        added = 0
        for d in range(10):
            for k in range(1, 4):
                p = os.path.join(ddir, f"lib_{d}_alt{k}.npy")
                if not os.path.exists(p):
                    continue
                t = np.load(p).astype(np.float32)
                ref = multi.get(d)
                if ref and t.shape != ref[0].shape:
                    continue
                multi.setdefault(d, []).append(t)
                added += 1
        self._digit_lib_alt = multi if added else {}
        return self._digit_lib_alt

    def _read_yuanbao_pass(self, gray: np.ndarray, lib_multi: dict[int, list]) -> tuple[Optional[int], float]:
        digs: list[str] = []
        min_sc = 1.0
        for cx, cy in YB_CENTERS:
            x0 = int(round(cx)) - 4
            y0 = int(round(cy)) - 8
            # 内层字区为 16x8（gray[y0:y0+16, x0:x0+8]），搜索窗设为 模板尺寸 + 左右上下各±3px
            # 即 22x14，保证 matchTemplate 一定执行且输出 7x7 NCC 结果图（绝不因尺寸直接返回0）。
            roi = gray[y0 - 3:y0 + 19, x0 - 3:x0 + 11].astype(np.float32)
            if float(roi.std()) < DIGIT_MIN_STD:
                return None, min_sc
            scores = []
            for d, tlist in lib_multi.items():
                best = -1.0
                for tmpl in tlist:
                    tmpl = np.asarray(tmpl, dtype=np.float32)
                    if roi.shape[0] < tmpl.shape[0] or roi.shape[1] < tmpl.shape[1]:
                        return None, min_sc
                    res = cv2.matchTemplate(roi, tmpl, cv2.TM_CCOEFF_NORMED)
                    v = float(res.max())
                    if v > best:
                        best = v
                scores.append((best, d))
            scores.sort(reverse=True)
            if not scores:
                return None, min_sc
            best_s, best_ch = scores[0]
            second = scores[1][0] if len(scores) > 1 else -1.0
            margin = best_s - second
            # 2026-12-28 实测当前顶栏字体：5/4/0/9/2/1/6 真值全部排 top-1，最低 top-1 分
            # 为 '2'=0.832（margin 0.07），'5'vs'6' margin 最低 0.033。故接受下限放宽至 0.82/0.02。
            accept = ((best_s >= 0.92 and margin >= 0.015)
                      or (best_s >= 0.88 and margin >= 0.02)
                      or (best_s >= 0.86 and margin >= 0.03)
                      or (best_s >= 0.82 and margin >= 0.02))
            if not accept:
                return None, min(min_sc, best_s)
            min_sc = min(min_sc, best_s)
            digs.append(str(best_ch))
        return int("".join(digs)), min_sc

    def _get_ocr(self):
        """懒加载 RapidOCR（主环境 .venv 已装 rapidocr_onnxruntime，内置 onnx 模型，纯离线）。
        导入/初始化失败不影响主流程，自动退回数字模板匹配。"""
        if self._ocr is not None:
            return self._ocr
        if self._ocr_failed:
            return None
        try:
            from rapidocr_onnxruntime import RapidOCR
            self._ocr = RapidOCR()
        except Exception:
            self._ocr_failed = True
            return None
        return self._ocr

    def _read_yuanbao_ocr(self, can: np.ndarray) -> tuple[Optional[int], float]:
        """RapidOCR 读顶栏元宝：先 2 倍放大、失败再原尺寸；只采纳恰好 4 位纯数字且分数达标的结果。"""
        ocr = self._get_ocr()
        if ocr is None:
            return None, 0.0
        y0, y1, x0, x1 = YB_OCR_CROP
        crop = can[y0:y1, x0:x1]
        if crop.size == 0 or crop.shape[0] < 8 or crop.shape[1] < 8:
            return None, 0.0
        for k in YB_OCR_SCALES:
            img = crop if k == 1 else cv2.resize(crop, None, fx=k, fy=k,
                                                interpolation=cv2.INTER_CUBIC)
            try:
                res, _el = ocr(img)
            except Exception:
                continue
            best: Optional[tuple[int, float]] = None
            for r in (res or []):
                try:
                    txt = str(r[1]).strip()
                    sc = float(r[2])
                except Exception:
                    continue
                if len(txt) == 4 and txt.isdigit() and sc >= YB_OCR_MIN_SCORE:
                    if best is None or sc > best[1]:
                        best = (int(txt), sc)
            if best is not None:
                return best[0], best[1]
        return None, 0.0

    def read_yuanbao(self, canonical_bgr: np.ndarray, loose: bool = False) -> tuple[Optional[int], float]:
        if canonical_bgr is None:
            return None, 0.0
        # 统一归一化到 450x864（已是 450x864 时 to_canonical 原样返回，无二次 resize）
        can = to_canonical(canonical_bgr)
        if can is None or can.size == 0:
            return None, 0.0
        # 1) RapidOCR 主读数（loose 二次尝试时不重复 OCR）
        if not loose:
            yb_ocr, sc_ocr = self._read_yuanbao_ocr(can)
            if yb_ocr is not None:
                return yb_ocr, sc_ocr
        if not self.yb_template_fallback:
            return None, 0.0
        # 2) 可选回退：原数字模板匹配（默认关闭：过渡帧会把 5 误读成 6）
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        lib = self._load_digit_lib()
        yb, sc = self._read_yuanbao_pass(gray, {d: [t] for d, t in lib.items()})
        if yb is None and loose:
            alt = self._load_digit_lib_alt()
            if alt:
                yb2, sc2 = self._read_yuanbao_pass(gray, alt)
                if yb2 is not None:
                    return yb2, sc2
        return yb, sc

    # ----- 每日任务 OCR（第一步：把日常任务页当前视口的任务全部读下来）-----
    DAILY_TASK_CROP_Y = (250, 738)   # canonical y0,y1：避开顶栏/活跃条与底部导航
    _DAILY_PROG_RE = re.compile(r"[（(]\s*(\d+)\s*/\s*(\d+)\s*[)）]")

    @staticmethod
    def _clean_daily_title(txt: str) -> str:
        """只清掉 OCR 并进标题框的按钮词/空白，不按“包含前往”整行丢弃。"""
        s = re.sub(r"\s+", "", str(txt or ""))
        s = re.sub(r"[>›→»]+$", "", s)
        s = re.sub(r"(前往|领奖|已领取|已完成)$", "", s)
        s = re.sub(r"[>›→»]+$", "", s)
        if s in ("日常", "每日任务"):
            return ""
        if len(s) < 3 or not re.search(r"[\u4e00-\u9fff]", s):
            return ""
        return s

    def read_daily_tasks(self, canonical_bgr: np.ndarray) -> list[dict]:
        """RapidOCR 读取日常任务页当前视口内所有任务行。

        返回按 y 排序的列表，每项：
          {"title": 任务标题, "progress": "当前/目标" 或 "",
           "cur": int|None, "total": int|None, "done": bool,
           "y": 行中心 y, "score": 标题 OCR 分数}
        只读标题列（x0 40~90）与进度列（x0>300）；过滤奖励 x50/前往/标签等。
        """
        if canonical_bgr is None:
            return []
        can = to_canonical(canonical_bgr)
        if can is None or can.size == 0:
            return []
        ocr = self._get_ocr()
        if ocr is None:
            return []
        y0, y1 = self.DAILY_TASK_CROP_Y
        crop = can[y0:y1, :]
        if crop.size == 0 or crop.shape[0] < 20:
            return []
        try:
            res, _el = ocr(crop)
        except Exception:
            return []
        prog_items = []   # (y_center, cur, total, score)
        rows = []         # (y_center, x0, txt, score)
        for r in (res or []):
            try:
                box = r[0]
                txt = str(r[1]).strip()
                sc = float(r[2])
            except Exception:
                continue
            if not txt:
                continue
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            x_min, x_max = min(xs), max(xs)
            yc = y0 + (min(ys) + max(ys)) / 2.0
            m = self._DAILY_PROG_RE.search(txt)
            if m and x_max > 300:
                prog_items.append((yc, int(m.group(1)), int(m.group(2)), sc))
                # OCR 偶发把“标题+前往/进度”并成一个框：保留进度左侧的标题部分
                prefix = self._clean_daily_title(txt[:m.start()])
                if prefix and 40 <= x_min <= 90:
                    rows.append((yc, x_min, prefix, sc))
                continue
            # 标题：左对齐在 x≈48，排除左侧小标签“日常”(x≈23) 与奖励/按钮文字
            if x_min < 40 or x_min > 90:
                continue
            title = self._clean_daily_title(txt)
            if not title:
                continue
            rows.append((yc, x_min, title, sc))
        rows.sort(key=lambda t: t[0])
        out = []
        seen_y = []
        for yc, x_min, txt, sc in rows:
            if any(abs(yc - sy) < 18.0 for sy in seen_y):
                continue
            seen_y.append(yc)
            best = None
            for py, cur, tot, psc in prog_items:
                if abs(py - yc) <= 22.0 and (best is None or abs(py - yc) < abs(best[0] - yc)):
                    best = (py, cur, tot, psc)
            cur = best[1] if best else None
            tot = best[2] if best else None
            out.append({
                "title": txt,
                "progress": f"{cur}/{tot}" if best is not None else "",
                "cur": cur,
                "total": tot,
                "done": bool(best is not None and tot and cur >= tot),
                "y": round(yc, 1),
                "score": round(sc, 3),
            })
        out.sort(key=lambda d: d["y"])
        return out

    # ----- 目标锚点 -----

    def find_targets(self, canonical_bgr: np.ndarray, action_ids: Optional[list] = None,
                     danger: bool = False, obs_state: Optional[str] = None) -> list[dict]:
        can = to_canonical(canonical_bgr)
        gray = cv2.cvtColor(can, cv2.COLOR_BGR2GRAY)
        obs_state = obs_state if obs_state is not None else self._classify_state(can)[0]
        out: list[dict] = []
        for name, entry in self.manifest.items():
            if entry.get("kind") not in ("anchor", "target"):
                continue
            target_id = entry.get("target_id", name)
            if action_ids and target_id not in action_ids:
                continue
            tmpl = self._load_template(name)
            if tmpl is None:
                continue
            thresh = float(entry.get("thresh", 0.7))
            score, loc = _match_in_roi(gray, tmpl, entry.get("roi_can"))
            if score < thresh:
                continue
            th, tw = tmpl.shape[:2]
            bx, by = loc
            bw, bh = tw, th
            cx, cy = bx + bw / 2.0, by + bh / 2.0
            nx, ny = canonical_to_client_norm(cx, cy)
            states = entry.get("states", ["*"])
            ctx_ok = (obs_state in states or "*" in states) and not danger and not self._detect_danger_light(gray)
            price = entry.get("price_amount", 0)
            # 非免费价格模板命中时，price_amount 标 >0 并进入 blocked
            if entry.get("price_tmpl"):
                pt = self._load_template(entry["price_tmpl"])
                if pt is not None:
                    ps, _ = _match_in_roi(gray, pt, entry.get("price_roi"))
                    if ps >= float(entry.get("price_thresh", 0.7)):
                        price = entry.get("price_amount", 1)
            out.append({
                "target_id": target_id,
                "x": nx,
                "y": ny,
                "bbox_can": (bx, by, bw, bh),
                "label": entry.get("label", target_id),
                "score": round(score, 4),
                "template_ok": True,
                "context_ok": bool(ctx_ok),
                "price_amount": price,
                "balance_safe": bool(entry.get("balance_safe", False)),
            })
        return out

    def _detect_danger_light(self, gray: np.ndarray) -> bool:
        for name, entry in self.manifest.items():
            if entry.get("kind") != "danger" or not entry.get("enabled", True):
                continue
            tmpl = self._load_template(name)
            if tmpl is None:
                continue
            score, _ = _match_in_roi(gray, tmpl, entry.get("roi_can"))
            if score >= float(entry.get("thresh", 0.7)):
                return True
        return False


def load_labels_csv(path: str) -> dict[str, str]:
    """只读：labels.csv 弱标签映射，供离线回测参考（运行时 vision 不依赖）。"""
    out: dict[str, str] = {}
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            out[row["file"]] = row["label"]
    return out
