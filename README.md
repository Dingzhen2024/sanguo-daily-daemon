# 卡牌小游戏每日免费元宝 本地守护进程（原型 v1）

> 重要边界：
> - 本目录代码运行在**游戏所在的影子 Windows 会话**内部（会话号运行时动态获取，不写死 5/7/8）。
> - 物理桌面（Console Session，如 Session 5）硬禁止真实 `SendInput` 键鼠注入、硬禁止真实结束本会话进程；在物理桌面只允许 `--mode shadow`（只识别+提议记录，0 真实点击）或离线测试。
> - 所有点击 100% 经过 `PolicyKernel` 八道硬安全闸；`--mode live` 也必须先过物理会话检查与单实例互斥。
> - 结束 QQ 绝不点主菜单「退出账号」，而是先关面板再按 Toolhelp32 枚举核对 `SessionId == 自身会话` 的 `QQ.exe` 进程树 PID 结束；禁止 `taskkill /IM QQ.exe`。

## 目录结构
- `src/win32io.py`：纯 ctypes Win32 封装（DPI 感知、客户区 PrintWindow 抓帧、BitBlt 前台兜底、句柄窗口规整、SendInput、Toolhelp32 同会话进程枚举与受保护结束）。
- `src/policy.py`：Policy Kernel 8 道硬闸（R1 会话互斥、R2 窗口指纹、R3 新鲜帧+双因子+页面白名单、R4 黑名单矩形/词表/元宝价格正则、R5 元宝余额红线、R6 一次性令牌、R7 预算与三连败熔断、R8 鼠标位置护栏 + 外部物理键鼠活动挂起）。
- `src/vision.py` + `templates/` + `coverage.json`：归一化客户区视觉、关闭广告双帧模板谓词、弹窗标题+体双签名、0–9 真实字形元宝读数与低置信拒读、各业务节点锚点与危险页黑名单。
- `src/launcher.py`：会话内原生 QQ 启动（已开面板 / 仅托盘 Ctrl+Alt+Z / 蓝「登录」快登钮最多点一次+15s 等待 / 二维码页最长 120s 等用户扫码；按模板双击《卡牌小游戏》行，不点固定行；按句柄最小化游戏中心；弹窗链清理到干净大厅）。
- `src/flow.py` + `main.py`：业务流程状态机、统一广告模块（双帧确认关广告、75s 超时熔断）、安全收尾退出、原子写 `status.json` 与 `result.json`。
- `config.json`：默认配置（`max_runtime_s=1500`, `max_clicks=400`, `enable_copper_spend=false` 等）。

## 文件与运行命令（MainAgent 在影子桌面执行）
Python 解释器固定：`D:\sanguo_daemon\.venv\Scripts\python.exe -B`（无 PIL，全部用 OpenCV imdecode/imencode 兼容路径读写）。

### 1. 只读实机探针（上线前第一步）
- 脚本：`D:\sanguo_daemon\tools\run_probe.py`
- 批处理：`D:\sanguo_daemon\run_probe.bat`
- 作用：
  - 记录当前进程 `session_id` 与物理会话号 `console_session_id`，列出本会话可见窗口（hwnd/pid/class/title/client rect）。
  - 若找到本会话游戏窗口：做 100 帧只读 `PrintWindow` 抓屏测试（非黑率、FPS、P50/P95 ms），并跑一次元宝读数和页面识别；找不到游戏则 `game_window_found:false`，并在自建的测试小窗上跑 100 帧抓屏基准。
  - `SendInput` 30 次点击测试：**只点脚本自己创建的测试窗口**，且必须同时满足 ①bat 传入 `--allow-self-window-input` ②当前不在物理 Console Session ③目标 hwnd 为自有测试窗。在物理桌面 Session 5 下永远自动跳过真实输入（`skipped:true`）。
- 输出：
  - `D:\sanguo_daemon\probe_result.json`
  - 存证图：`D:\sanguo_daemon\evidence\probe_*.png`
- 直接命令行只读测试（无真实键鼠）：
  `D:\sanguo_daemon\.venv\Scripts\python.exe -B D:\sanguo_daemon\tools\run_probe.py --own-test-window-only`

### 2. 守护进程（影子模式 / 实机模式，后台 pythonw 无窗口运行）
- 批处理：`D:\sanguo_daemon\run_daemon.bat [shadow|live]`（不传参数默认 `shadow`）。
  - bat 内部使用 `start "" /B "D:\sanguo_daemon\.venv\Scripts\pythonw.exe" -B "D:\sanguo_daemon\main.py" --mode %MODE%`：**不在桌面留 cmd 黑窗（防遮挡 QQ 面板和抢焦点）**，bat 拉起后台进程后立即返回。因此 **bat 返回 ≠ 跑完**，必须看 `status.json` 和 `result.json` 判断进度与结束。
  - 注意：QQ 面板失去焦点会自动收起，所以必须由 daemon 启动后在会话内部自己 `Ctrl+Alt+Z` 唤面板并立即操作（MainAgent 不要在 Win+R 前替它预先唤好面板）。
  - `main.py` 日志落盘：`D:\sanguo_daemon\logs\daemon_last.log`（pythonw 无控制台 stdout）。
- 等价前台调试命令（仅排查时本地 PowerShell 用）：
  - 影子模式（只识别、记录“本要点什么”，0 真实点击、0 真实杀 QQ）：
    `D:\sanguo_daemon\.venv\Scripts\python.exe -B D:\sanguo_daemon\main.py --mode shadow`
  - 实机模式（过全部 8 闸真实执行；严禁在物理桌面运行，代码内已硬拒）：
    `D:\sanguo_daemon\.venv\Scripts\python.exe -B D:\sanguo_daemon\main.py --mode live`
- 运行输出（原子写，先写 tmp 再 replace）：
  - `D:\sanguo_daemon\status.json`：运行中每 ≤2 秒更新心跳，字段 `{pid, session_id, mode, state, phase, clicks, yb_start, yb_last, ads_watched, last_error, heartbeat_ts}`。扫码/登录等待时 `state` 和 `phase` 为 `need_user_qr`。
  - `D:\sanguo_daemon\result.json`：结束写一次，字段 `{success, start_yb, end_yb, net_yb, sources, other_rewards, skipped, pending, halt_reason, evidence_files, duration_s, clicks, ads_watched}`（另附 `daily_report` 6 行日报参考文本）。只把回读确认的元宝增量计入 `sources` 金额。
  - 存证图：`D:\sanguo_daemon\evidence\*.png`（黑屏/未知/超时/熔断停机时自动保存现场截图）。

## MainAgent 引导步骤（实测可用：剪贴板粘贴，不用 cu.type）
前提：`cu.switch_desktop` 不存在，`cu` 的截图和点击直接作用在影子桌面。每次影子会话重建后都要重新投递，守护进程会自动识别新会话号。

1. 确认运行框前准备干净环境（若当前影子桌面有残留弹窗先让 cu 关闭；若 QQ 蓝钮登录失败进入 `need_user_qr`，按日报提示让用户扫码/登录）。
2. **探针投递（仅首次或实机验证前）**：
   - 打开运行框（`Win+R`）。
   - `cu.set_clipboard(r"D:\sanguo_daemon\run_probe.bat")`（在 bat 路径外不要带多余字符；传参可用文本 `D:\sanguo_daemon\run_probe.bat --own-test-window-only`）。
   - `cu.hotkey("ctrl", "a")` → `cu.hotkey("ctrl", "v")`。
   - **截图核对运行框内文本逐字正确**（粘贴后如有 rdpclip 延迟稍等 0.3s 再截图核对），确认无误再 `Enter`。
   - 探针 bat 使用 pythonw 后台跑，拉起后立即返回；探针窗口测试完自动关闭并写 `probe_result.json`。MainAgent 在本地 PowerShell 按 `probe_result.json` 修改时间晚于本次投递时间来确认本轮已跑完，直接读 `D:\sanguo_daemon\probe_result.json` 和 `evidence\` 图（共享磁盘，不用截图看 JSON）。
3. **守护进程投递**（每次投递前若 `result.json` 已存在，先记下旧修改时间或删除旧 result 以便识别本次新文件）：
   - 影子模式先跑：`cu.set_clipboard("D:\\sanguo_daemon\\run_daemon.bat shadow")` → Win+R → `Ctrl+A` → `Ctrl+V` → 截图核对运行框文本 → `Enter`。
   - 验收通过后实机：`cu.set_clipboard("D:\\sanguo_daemon\\run_daemon.bat live")` → 同上核对后 `Enter`。
   - 也可不带 bat 直接投 pythonw（剪贴板文本）：`"D:\sanguo_daemon\.venv\Scripts\pythonw.exe" -B D:\sanguo_daemon\main.py --mode shadow`（注意剪贴板含双引号路径）。
4. **本地阻塞监护（MainAgent 在本地 PowerShell 执行，0 次模型看图）**：
   - 每 5 秒读 `D:\sanguo_daemon\status.json` 检查 `heartbeat_ts` 新鲜度、`state`（若 `need_user_qr` 则提醒用户去影子桌面扫码）及 `D:\sanguo_daemon\result.json` 是否生成且修改时间属于本次运行；总超时上限 1500s（25 分钟）。
   - 读到 `result.json` 后按用户固定 **6 行日报格式**汇报（成功失败都严格 6 行，不加解释）：
     ```
     日期｜YYYY-MM-DD｜成功或失败（失败写卡点+画面）
     元宝｜起始→结束，+净增
     来源｜元宝来源+数量；无则无
     其它｜非元宝奖励+数量；无则无
     未做｜项目(原因)；无则无
     待定｜需拍板事项；无则无
     ```
