# 卡牌小游戏每日免费奖励 · 本地守护进程 v2

Windows 上的本地自动化守护进程：每天定时启动 QQ → 进入小游戏 → 自动领取当日免费奖励（签到、抽签、元宝树、桃源、每日任务宝箱、铜币商店等）→ 关闭窗口 → 由 `state/yb_daily.png` 生成六行日报。

> 只领取免费项，不消费任何付费货币（元宝/玉钱/桃源币），不点击充值/付费/免广告卡/一键成熟，不分享/聊天/邀请/入战队。
> 所有点击 100% 经过 `src/policy.py` 的 PolicyKernel 安全闸。

## 环境要求

- Windows 10/11（x64），窗口坐标按本机 1536×864 虚拟屏调校
- Python 3.11+（项目使用 `D:\sanguo_daemon\.venv`）
- QQ 客户端 + QQ 游戏中心（小游戏入口）

### 安装

```powershell
cd D:\sanguo_daemon
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

依赖清单见 `requirements.txt`（`numpy`、`opencv-python`、`rapidocr-onnxruntime`，后者自动带入 `onnxruntime`、`pillow`、`shapely`、`pyclipper` 等）。
说明：项目代码统一用 `cv2.imdecode(np.fromfile(...))` / `cv2.imencode(...).tofile(...)` 兼容中文路径读写图片，不直接用 PIL；PIL 仅作为 RapidOCR 的依赖存在。

## 目录结构

```
run_live.py            入口：读 config → evidence 回收 → 启动引擎 → 收尾
main.py                旧版入口（flow.py 路线，保留）
config.json            运行参数与阈值
requirements.txt       依赖清单
coverage.json          模板/页面覆盖清单
src/
  live_engine.py       核心引擎：主循环（截图→识别→判页→选动作→Policy→点击→回读）、11 个阶段调度、元宝记账
  vision.py            识别层：页面分类、模板匹配、HSV 颜色锚点、帧差、元宝 OCR（按需触发）
  policy.py            点击安全闸 PolicyKernel（8 道检查）
  launcher.py          启动链路：QQ → 游戏中心 → 游戏窗口 → 干净大厅（模板定位，不点固定坐标）
  win32io.py           Win32 封装：窗口枚举、PrintWindow 截屏、SetCursorPos+SendInput 点击、进程枚举
  flow.py              早期版状态机（旧路线，保留兼容）
  evidence_gc.py       证据截图缓存回收
templates/             识别模板（live/ 页面锚点与按钮、digits/ 数字字形、危险区模板）
tools/                 调试与构建工具（模板构建、探针、虚拟桌面队列 shadow_* 等）
tests/                 离线测试（mock / 故障注入；直接 python tests\xxx.py 运行）
docs/ARCH_SPEC.md      早期模块接口契约（v1 设计文档，部分已过时，以代码为准）
logs/                  运行日志（live_last.log 等）
evidence/<tag>/        运行证据截图（每次点击前后 pre/post，.jpg）
state/                 状态：daily_done.json（当日已完成阶段）、daily_yb.json（当日元宝累计）、yb_daily.png（START/END 元宝截图）
```

## 运行

```powershell
# 主桌面（当前可用路线）
.\.venv\Scripts\python.exe -B run_live.py --allow-console --tag daily `
  --evidence-dir D:\sanguo_daemon\evidence\daily

# 单测某几个阶段（默认不写 daily_done.json）
.\.venv\Scripts\python.exe -B run_live.py --allow-console --nodes s_tree `
  --max-runtime-s 300 --max-clicks 40 --tag tree_test

# 忽略当日已完成阶段，全流程重跑
.\.venv\Scripts\python.exe -B run_live.py --allow-console --ignore-done --tag daily_full
```

常用参数：`--allow-console` 允许主桌面会话；`--nodes a,b` 只跑指定阶段；`--ignore-done` 忽略 `state/daily_done.json`；`--max-runtime-s` / `--max-clicks` 预算；`--tag` 证据目录标签；`--evidence-dir` 指定证据目录；`--result-path` / `--status-path` 结果与心跳文件。

虚拟桌面路线脚本在 `tools/shadow_*.py`（broker 注入豆包 pip 影子会话；当前环境该入口不可用）。

### 11 个阶段
`s_clan` 战队 · `s_copper` 铜币商店 · `s_daily` 日常任务（活跃值 100 闭环）· `s_draw` 抽签 · `s_friend` 好友 · `s_market` 免费商城 · `s_qiri` 七日礼 · `s_taoyuan` 桃源 · `s_tree` 元宝树 · `s_welfare` 福利 · `s_world` 世界频道

### 定时任务
每天 12:00 由外部定时任务触发 `run_live.py`；结束后读取 `state/yb_daily.png`（上半 START、下半 END）生成六行日报，日报元宝行附带当日累计 `日积累`（`state/daily_yb.json` 按自然日累加多次运行/重试的净增），失败时首行写卡点与证据截图路径。

## config.json 主要参数

| 键 | 当前值 | 含义 |
|---|---|---|
| `max_runtime_s` | 1500 | 单轮最长运行秒数 |
| `max_clicks` | 400 | 单轮最大点击数 |
| `max_consecutive_failures` | 3 | 连续失败熔断阈值 |
| `max_frame_age_ms` | 400 | 截图到点击的最大允许帧龄（超过判 `stale_frame` 拒点） |
| `min_click_interval_s` | 0.5 | 全局最小点击间隔（同类 `category_min_interval_s` 可单独设） |
| `enable_copper_spend` | true | 是否允许铜币商店购买 |
| `copper_spend_daily_cap` | 2000 | 铜币每日消费上限 |
| `yuanbao_allowed_decrease` | 0 | 元宝只许涨不许跌 |
| `state_hold_timeout_s` | 90 | 页面静止等待超时 |
| `external_input_idle_required_s` | 5 | 检测到真人键鼠后等待空闲秒数 |
| `evidence_max_mb` / `evidence_keep_hours` | 150 / 24 | 证据缓存上限与保护时长 |

## Policy 安全闸（`src/policy.py`）

每次点击前依次校验：halted 标志 → 窗口指纹/尺寸 → 预算与熔断 → 互斥锁 → 外部输入活动 → 动作绑定当前页面白名单/坐标不在危险矩形/不含危险词或价格正则 → 元宝红线 → 帧龄/最小间隔/一次性令牌。任一不满足即拒绝并记录 `policy_audit_tail`。

## 识别与性能要点

- 灰度模板匹配定位按钮/锚点，只接受落在模板 ROI 内的结果；可按亮度/颜色区分的元素用 HSV 连通域（如金/灰按钮、最亮黄卡）
- 元宝数字用 RapidOCR 读取，**按需触发**：每帧先 `recognize(read_yb=False)` 判页，仅 `YB_BAR_PAGES` 且顶栏亮度 ≥45 才 OCR；广告页等不跑 OCR，单帧约 70 ms，避免 `stale_frame`
- 帧差用于确认点击生效、广告倒计时结束、静止等待

## 证据与缓存

- `evidence/<tag>/NNN_pre.jpg` / `NNN_post.jpg`：每次点击前后各一帧（JPEG 质量 82，约 80 KB/张，整轮约 15–20 MB）
- `done.jpg` / `fail.jpg` / `rejected.jpg` / `unknown_page.jpg` 等异常帧
- `state/yb_daily.png`：固定元宝截图（4 倍放大顶栏，START/END 两段），日报依据，保留 PNG
- `evidence_gc.py`：启动时按 `evidence_max_mb` 从最旧目录开始清理，`evidence_keep_hours` 内与本次运行目录受保护

## 测试

```powershell
.\.venv\Scripts\python.exe -B tests\gate_suite.py
.\.venv\Scripts\python.exe -B tests\static_safety_audit.py
# 其余 tests\test_*.py 可单独运行（离线 mock）
```

## 已知限制

- 点击依赖前台窗口：`SendInput` 只作用于当前会话前台，Chromium 小程序不响应后台 `PostMessage`，因此需要窗口在最前且无人抢键鼠（外部输入时 Policy 会等待）
- 主桌面模式收尾时不会结束本会话的 QQ 进程（安全策略拒绝 `refuse_console_session_termination`）
- 代码中的窗口标题关键字（游戏名）、`D:\sanguo_daemon` 路径与坐标按本机环境硬编码，换机器需重新标定
- 虚拟桌面（pip 影子会话）路线当前不可用：`SetCursorPos` 在该会话内被拦截，`gcu.switchDesktop('pip')` 报 `pip_requires_main_session`
- 仅用于个人学习/自动化实践，使用前请自行确认是否符合游戏用户协议
