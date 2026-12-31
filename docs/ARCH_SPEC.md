# ARCH_SPEC — 卡牌小游戏守护进程模块接口契约（冻结 v1.0）

本文件是四个并行构建包的唯一接口基准。除自己负责的文件外，**禁止新建/修改其他构建包拥有的文件**；如需跨模块辅助函数，写在自己文件里或在自己 `tests/` 私有测试辅助文件里。

## 0. 环境与绝对安全红线（所有包必须遵守）
- Python 解释器（跑测试/脚本唯一指定）：`D:\sanguo_daemon\.venv\Scripts\python.exe -B`。
  - venv 有 `cv2`(5.1.0) 和 `numpy`(2.5.5)，**没有 PIL**、不要联网 pip、不要重建 `.venv`、不要碰 `F:\Lackey3\.venv`。
  - 读图：`cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)`（兼容中文路径）。
  - 写图：`cv2.imencode('.png', img)[1].tofile(path)`。生产代码文件名/脚本/bat/模板文件名一律**纯 ASCII 英文**（代码内部字符串可中文，UTF-8 无 BOM）。
  - 所有脚本开头可 `sys.path.insert(0, r'D:\sanguo_daemon')` 以便 `from src.xxx import ...`；`src` 内模块间用 `from src.xxx import ...` 或相对导入兼容方式（推荐直接 `from src.policy import ...`，测试也统一从 `D:\sanguo_daemon` 根运行）。
- **当前开发与离线测试全部在 Windows Session 5（用户物理桌面，Console Session）执行**：
  - **严禁在开发/离线测试中调用真实 `SendInput` / `mouse_event` / `SetCursorPos` 移动 / `keybd_event` 发送真实键鼠**。离线测试一律用 mock emitter / fake clock / 合成或历史帧。
  - **严禁启动 QQ、游戏、QQ 游戏中心**；严禁点击任何游戏/QQ 控件。
  - **严禁按进程名批量杀进程**（如 `Get-Process python | Stop-Process`、`taskkill /IM ...`）。只可终止自己 `subprocess.Popen` 对象持有的句柄（且 finally 里清理），Toolhelp32 结束 QQ 的真实路径只写代码并在测试中 mock/校验过滤逻辑，绝不在 Session 5 真执行结束 QQ。
  - 严禁修改 `C:\Users\20932\Doubao\chats\2026-12-17\new-chat\卡牌小游戏每日免费元宝SOP.md`、`卡牌小游戏_启动.py`、任何定时任务；严禁调用 `computer_use_tool`。
  - PowerShell 5.1 中调用 python **不要加 `2>&1`**，不要写 PS7 语法。
- 若写文件，UTF-8 **无 BOM**（推荐 Python 或 `[IO.File]::WriteAllText($p,$s,(New-Object Text.UTF8Encoding $false))`）。

## 1. 坐标系约定（极易错，严格区分）
1. `canonical`（模板坐标系）：游戏客户区归一化到宽 **450**、高 **864** 的 BGR 图（shape `(864, 450, 3)`）。模板坐标 `cx, cy` 即此图上的像素坐标。
   - 历史 1920×1080 全屏截图对应客户区框约为 `(L=738,T=88,R=1186,B=952)`（宽 448–450，高 864；内部顶部 0–35px 是小程序自带标题栏 `卡牌小游戏` 和 ⏻ 按钮，元宝数字中心 canonical `(194.0/200.5/206.5/213.0, 74.5)`，「关闭广告」模板在左上 ROI `gray[40:170, 0:150]` 匹配模板块 `can[90:140, 10:140]`，命中位置约 x=10, y=50–58，阈值 0.8）。
   - 生产 Frame.bgr 已是**纯客户区截图**，直接 `cv2.resize(bgr, (450,864), interpolation=cv2.INTER_AREA)` 得到 canonical；全屏历史图先用 `find_game_client` 或客户区框裁剪再 resize。
2. `client_norm`（0–1000 客户区相对坐标）：`nx = cx / 450 * 1000`, `ny = cy / 864 * 1000`。Action 与 targets 中的 `x, y` 一律用 `client_norm`。
3. `cu_screen_norm`（SOP 与 policy_kernel_rules.json 的 0–1000 屏幕坐标）：以 **1920×1080** 屏幕为基准，SOP 的 `(411,193)` 指屏幕像素 `(411*1.92, 193*1.08)`。换算到当前客户区 `client_norm`：
   `sx_px = cu_x/1000*screen_w`, `sy_px = cu_y/1000*screen_h`
   `nx = (sx_px - client_left_screen) / client_w_px * 1000`, `ny = (sy_px - client_top_screen) / client_h_px * 1000`。
   - 在典型客户区屏幕框 `(738,88)-(1186,952)`（448×864）下，SOP `(598,193)` 弹窗 X ≈ client_norm `(1009, 160)`？注意：验证：598*1.92=1148.16, (1148.16-738)/448*1000=915.5；193*1.08=208.44, (208.44-88)/864*1000=139.4。所以换算必须按真实公式算，不能心算硬编码！`vision.py` 与 `policy.py` 都必须提供统一的换算函数：
     `screen_cu_to_client_norm(cu_x, cu_y, client_left, client_top, client_w, client_h, screen_w=1920, screen_h=1080) -> tuple[float,float]`。

## 2. `src/win32io.py` 契约（Owner: PolicyWin32 包）
必须纯 `ctypes` 且所有 Win32 函数显式声明 `argtypes`/`restype`（含 `DefWindowProcW`、回调 `WNDPROC`、`SendInput` 等；`INPUT` 结构体大小在 64 位必须为 **40**，提供 `sizeof_input()` 返回 `ctypes.sizeof(INPUT)`）。

模块级函数/类：
- `get_current_session_id() -> int`：`GetCurrentProcessId` + `ProcessIdToSessionId`。
- `get_console_session_id() -> int`：`WTSGetActiveConsoleSessionId()`（返回用户物理桌面会话号，如 5）。
- `set_dpi_awareness() -> bool`：声明 PerMonitorV2（失败回退 `SetProcessDpiAwareness(2)`）。
- `Dataclass WinInfo`：字段 `hwnd:int, pid:int, cls:str, title:str, visible:bool, client_rect:tuple, client_size:tuple, session_id:int, is_iconic:bool`（`client_rect` 为屏幕坐标 `(l,t,r,b)`）。
- `Dataclass ProcInfo`：字段 `pid:int, ppid:int, session_id:int, name:str`。
- `enum_session_windows(session_id=None, include_invisible=False) -> list[WinInfo]`：只枚举属于指定（默认自身）session_id 的窗口，核对每个窗口进程 PID 的 SessionId。
- `enum_session_processes(session_id=None, name_filter=None) -> list[ProcInfo]`：Toolhelp32 快照（`CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS,0)` + `Process32FirstW/NextW`），逐个用 `ProcessIdToSessionId` 核实会话号。
- `terminate_session_processes(names=('QQ.exe',), session_id=None, exclude_pids=(), dry_run=True, timeout_s=15.0) -> dict`：
  - Toolhelp32 枚举候选，**逐一双重核验** `ProcessIdToSessionId(pid)==session_id` 且进程镜像 basename 在 `names`（大小写不敏感）内；排除 `exclude_pids` 和自身 PID 及其父进程链。
  - **安全硬门**：若目标 `session_id == get_console_session_id()`，直接拒绝真实结束（抛 `SafetyError` 或返回 `{'ok':False,'reason':'refuse_console_session_termination'}`，dry_run 只列计划也不真杀）。
  - `dry_run=True` 只返回计划 PID 列表，0 终止。真实终止用 `OpenProcess(PROCESS_TERMINATE|PROCESS_QUERY_LIMITED_INFORMATION,...)` 终止前再查一次 PID 的 SessionId，返回 `{'ok':bool,'session_id':int,'planned_pids':[...],'terminated_pids':[...],'remaining_pids':[...],'reason':str}`。绝不使用 `taskkill /IM` 或按名全局杀。
- `Dataclass Frame`：字段 `hwnd:int, bgr:np.ndarray, captured_mono:float, width:int, height:int, dpi:int, seq:int, source:str='printwindow2'`；property `age_ms -> float` 返回 `(time.monotonic()-captured_mono)*1000.0`；property `gray -> np.ndarray`（可缓存 grayscale）。
- `Dataclass WindowFingerprint`：`hwnd:int, pid:int, client_w:int, client_h:int, dpi:int`。
- `class SafetyError(RuntimeError)` / `class CaptureError(RuntimeError)`。
- `class Win32IO`：
  - `__init__(self, session_id=None)`：只记录 session_id，**默认不开启任何真实输入能力**。
  - `ensure_live_input_allowed() -> bool`：**仅当** `self.session_id != get_console_session_id()` 才返回 True，否则抛 `SafetyError('Refusing real SendInput in physical console session')`。所有真实键鼠方法第一行都必须调用它。
  - 窗口查询：`get_window_info(hwnd)->WinInfo|None`、`get_client_size(hwnd)->(w,h)`、`get_client_rect_screen(hwnd)->(l,t,r,b)`、`get_window_dpi(hwnd)->int`、`is_minimized(hwnd)->bool`、`foreground_hwnd()->int`、`set_foreground(hwnd)->bool`（用 AttachThreadInput/ShowWindow 合规激活）、`restore_and_place(hwnd,x=None,y=None,w=None,h=None)->bool`（`SW_RESTORE`+`SetWindowPos`；禁双击标题栏；x/y/w/h 为 None 时保持当前宽高）。
  - `fingerprint(hwnd)->WindowFingerprint`。
  - `capture(hwnd, allow_fallback=True)->Frame`：用 `PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT|PW_CLIENTONLY(3))`（若 flag 3 测试异常可回退 flag 2 后裁客户区；确保返回 `bgr` 是纯客户区尺寸 `client_w×client_h`）抓帧；GDI 资源（CreateCompatibleDC/CreateCompatibleBitmap/SelectObject/DeleteObject/DeleteDC）必须在 finally 正确释放；`GetDIBits` 输出转 BGR numpy；若帧无效（尺寸为 0、`gray.std()<3.0` 或亮度全近黑）且 `allow_fallback` 且窗口未最小化且前台无遮挡（前台是自身或绑定 hwnd），降级用**纯 ctypes 屏幕 DC BitBlt 客户区**（因无 PIL，不能依赖 PIL.ImageGrab；如环境有 PIL 可用 ImageGrab 非硬性）。`seq` 用实例自增计数器，`captured_mono` 在抓帧完成时刻记录 `time.monotonic()`。提供静态/独立判定 `is_valid_frame_bgr(bgr)->tuple[bool,str]`（拒纯黑/纯平 `std<3`）。
  - **仅供 PolicyKernel 发射器调用的底层输入方法**（flow/launcher 业务层严禁直接调用，命名带下划线表示内部，内部仍强制 `ensure_live_input_allowed()`）：
    - `_raw_click_client(hwnd, nx, ny, double=False, move_sleep_s=0.005, press_ms=(8,15))->dict`：激活 hwnd → 按客户区 `nx/1000*w, ny/1000*h` 换算屏幕像素 → `SetCursorPos` → sleep(move_sleep) → `GetCursorPos` 回读偏差 ≤2px（超限抛 `SafetyError` 不发按下）→ 检查 `WindowFromPoint` 归属进程与目标窗口一致（或目标为其子窗）→ `SendInput` 按下 → sleep 8–15ms → `SendInput` 抬起（double 则间隔 60ms 做第二次）→ 记录自身注入 tick 到 `_own_li_ticks` 有界集合。返回 `{'ok':True,'x':sx,'y':sy,'press_ms':...}`。
    - `_raw_hotkey(vks: tuple[int,...])->dict`：按下顺序 SendInput KEYEVENTF，抬起反序；记录 tick。
  - 外部键鼠检测：`external_input_active()->bool`：用 `GetLastInputInfo` 取 `dwTime`；若与上次记录值不同且不在 `_own_li_ticks` 内，更新 `_last_external_change_mono=time.monotonic()` 并返回 True（忽略自身注入造成的 tick 变化）；若距 `_last_external_change_mono` 超过配置静止阈值仍算 True 的逻辑放到 Policy/Flow，方法本体返回“最近一次新输入是否为外部输入”加 `last_external_input_mono()` 时间戳供上层判断空闲秒数。测试时可 monkeypatch。
  - `post_wm_close(hwnd)->bool`：`PostMessageW(hwnd, WM_CLOSE, 0, 0)`（关窗消息，非鼠标注入；仅用于退出阶段关游戏中心/游戏/QQ面板窗口）。

## 3. `src/policy.py` 契约（Owner: PolicyWin32 包）
模块级函数：
- `screen_cu_to_client_norm(cu_x, cu_y, client_left, client_top, client_w, client_h, screen_w=1920, screen_h=1080) -> tuple[float,float]`。
- `canonical_to_client_norm(cx, cy) -> tuple[float,float]`：`cx/450*1000, cy/864*1000`。
- `load_default_config() -> dict`：返回默认配置 dict（同时落盘 `D:\sanguo_daemon\config.json` 由本包维护）：
  - `mode` 由构造参数决定（不写 config 也行），`max_runtime_s:1500`, `max_clicks:400`, `max_consecutive_failures:3`, `max_frame_age_ms:150`, `client_size_tolerance_px:4`, `enable_copper_spend:false`, `min_click_interval_s:1.2`, `category_min_interval_s:{"ad_close":0.3, "popup_dismiss":0.3, "hotkey":0.5}`, `state_hold_timeout_s:90.0`（单状态超时；广告专用 75s 由 flow 管）, `external_input_idle_required_s:5.0`, `yuanbao_allowed_decrease:0`。
- `Dataclass Action`（字段顺序与默认值兼容位置参数与关键字）：
  - `kind:str='click'`（`'click'|'double_click'|'hotkey'`）
  - `target_id:str=''`
  - `x:float=0.0, y:float=0.0`（client_norm 0–1000）
  - `state:str=''`（当前页面/节点状态标签，由 Policy `set_page` 核对）
  - `period_id:str=''`（状态周期 ID，一次性令牌键组成部分）
  - `frame:Any=None`（Frame 或具有 `.hwnd,.bgr,.captured_mono,.width,.height,.dpi,.seq,.age_ms` 属性的 mock 对象）
  - `template_ok:bool=False`（目标局部模板已命中）
  - `context_ok:bool=False`（上下文页面签名第二因子已确认）
  - `labels:tuple|list=field(default_factory=tuple)`（目标附近 OCR/模板识别出的文字标签）
  - `category:str='default'`（`'ad_close'|'popup_dismiss'|'hotkey'|'default'`）
  - `hwnd:Optional[int]=None`（目标窗口；默认绑定游戏 HWND，只有注册过的白名单外部广告窗才允许非绑定 HWND）
  - `extra:dict=field(default_factory=dict)`（可带 `blocked_rects`（canonical px 矩形列表 `[(x,y,w,h),...]`，用于目标邻近元宝价格按钮/动态黑名单检查）、`point_canonical` 可选精确 canonical 坐标）
- `Dataclass PolicyDecision`：`allowed:bool, executed:bool, code:str, reason:str`。
- 异常类：`PolicyHalt(RuntimeError)`（携带 `.code`、`.reason`、`.frame` 属性；紧急停机/熔断后抛出或返回拒绝——统一约定：**普通拒绝返回 `PolicyDecision(allowed=False, executed=False, ...)` 不抛异常；触发急停/熔断（余额减少、连续失败达 3 次、预算耗尽、未知严重错误需终止）时返回 `allowed=False` 且将 `self.halted=True` 并置 `self.halt_reason`，若传入 `raise_on_halt=True` 可抛 `PolicyHalt`；为方便测试与 flow 统一，采用：所有拒绝返回 `PolicyDecision` 不抛异常，flow 每步后检查 `if policy.halted: break`；另外提供 `policy.raise_if_halted()`**）。

`class PolicyKernel`：
- `__init__(self, config:dict|None=None, win32:Any=None, emitter:Callable[[Action],None]|None=None, mode:str='shadow', session_id:int|None=None, lock_dir:str|None=None, clock:Callable[[],float]=time.monotonic, sleep:Callable[[float],None]=time.sleep, evidence_cb:Callable[[str,Any],list]|None=None)`：
  - `mode` 为 `'shadow'` 时：所有 8 闸照常判定，通过后**绝不调用真实 emitter**，返回 `PolicyDecision(allowed=True, executed=False, code='shadow_allow', ...)`，并把提议记入 `self.shadow_log`（list），同时按 live 一样消费一次性令牌、累计 `proposed_clicks`、受预算约束（便于影子验证完整流程不循环卡死）。
  - `mode` 为 `'live'` 时：所有 8 闸通过后调用 `self.emitter(action)`；若未提供 emitter 且传了 `win32`，默认 emitter 执行 `win32._raw_click_client` / `_raw_hotkey`（调用前先过 R8 `win32.set_foreground` 由 `_raw_click_client` 内部完成），且必须先确认 `win32.ensure_live_input_allowed()` 通过（物理桌面 Session 直接拒绝并置 halted，防误跑）。
  - `self.clock` 和 `self.sleep` 全部用于内核内部计时（测试用 fake clock 注入时无需真实等待；点击间隔节流：若距上次点击 < 类别最小间隔，默认用 `self.sleep` 等待差额——但仅当 `config.get('throttle_sleep', True)` 为 True 时 sleep，测试可设 `throttle_sleep=False` 直接检查间隔判断或配合 fake clock）。
- R1 单实例互斥：`acquire_mutex() -> bool` / `release_mutex()`（支持 `with policy:`）。
  - 互斥名按会话命名：`Local\SanguoDaemonMutex_S{session_id}`（CreateMutexW + GetLastError()==ERROR_ALREADY_EXISTS 判重），锁文件在 `lock_dir`（默认 `%TEMP%\sanguo_daemon`）下 `daemon_s{session_id}.lock`，内容 JSON `{pid,session_id,started,started_mono,cmdline}`；检测到旧锁文件时，仅当对应 PID 已死 **且** 不是其他活跃 python 守护进程时才允许接管（用 OpenProcess SYNCHRONIZE + WaitForSingleObject(0) 判活；若 PID 存活且 cmdline 不含本守护标识视为异常拒绝而非乱删别人锁）。**测试必须传独立临时 `lock_dir` 隔离**，避免多个测试互踩。重复 acquire 同一实例幂等返回 True。第二实例 `issue` 在持有锁之前一律拒绝（`self.lock_acquired` 未 True 时，除 R1 测试专门构造的无锁测试模式外——提供构造参数 `require_mutex:bool=False` 默认 False 方便纯单元测试；`main.py` 启动时设 True 先抢锁）。锁文件里的 PID 若被回收重用导致误拒风险，用创建时间戳比对缓解。
- 绑定与页面状态：
  - `bind_window(hwnd:int, pid:int, client_w:int, client_h:int, dpi:int, client_rect_screen:tuple|None=None)`：保存 R2 指纹与屏幕客户区框（若有 client_rect_screen 用它，否则 client_norm 换算基于客户区尺寸）。
  - `set_page(state:str, page_confirmed:bool, frame:Any=None, dynamic_blocked_rects:list|None=None)`：记录当前页面状态与页面签名确认标志，保存当前帧上识别出的动态黑名单矩形（canonical px 格式 `(x,y,w,h)`，例如「元宝商店 tab」「元宝价格按钮」「出售按钮」「聊天输入框」等 bounding box）。
  - `register_whitelist_hwnd(hwnd:int, allowed_target_ids:set|list)`：允许外置广告窗等白名单子目标在特定 target_id 下操作。
  - `set_balances(values:dict)` 或 `check_balances(values:dict, frame=None, balance_required=True) -> bool`：记录最新可信货币读数（`yuanbao`, `yuqian`, `taoyuan_coin`, `copper` 可只传 `yuanbao`）。**元宝红线**：首次有效非 None 读数作为基准 `yuanbao_baseline`/`last_yuanbao`；之后任何时刻读到有效整数且比上次可信读数**减少 >0**（如减 1、50、500）→ **立即 `self.halted=True`、`self.halt_reason='yuanbao_decrease:...'`、记录证据、之后所有 `issue` 一律拒绝 `executed=False`**。读数为 None（低置信拒读）时不更新基线、不当作减少，但对 `extra.get('balance_safe', False) != True` 的动作（非纯导航/关弹窗类）按 R5 拒绝（`code='balance_unreadable'`）。白名单纯关弹窗/广告关闭/导航类 target 标 `extra={'balance_safe':True}` 可在余额被弹窗临时遮暗时放行，但恢复后必须尽快重新读到基线确认无减少。
- `issue(action:Action) -> PolicyDecision` 严格按 R1→R8 顺序检查（任一失败即 `allowed=False, executed=False`，写 `self.audit_log` list，记录 ts/帧龄/target_id/state/reason/code；不得调用 emitter）：
  - **前置熔断/预算（R7）**：`self.halted` → 拒；`clock()-self.started_mono > max_runtime_s` 或 `total_attempted_actions >= max_clicks` → 置 `halted=True`（`code='budget_exceeded'`/`'runtime_exceeded'`）拒；连续失败计数 `self.consecutive_failures >= max_consecutive_failures` → `halted=True`（`code='circuit_breaker'`）拒。
  - **R1**：`require_mutex=True` 且未持有锁 → 拒。
  - **R2 窗口指纹**：绑定存在；`action.frame` 非 None 且 `action.frame.hwnd` 匹配绑定 hwnd（或 `action.hwnd` 已注册白名单 hwnd 且 `action.target_id` 在该 hwnd 允许集合内）；当前 `win32.get_client_size(hwnd)` 若 `win32` 可用（在 mock 测试中可通过 `win32=None` 或 mock win32 返回尺寸控制）与绑定宽高差 **>4px**（`abs(w-bw)>4 or abs(h-bh)>4`）→ 拒（并若尺寸变 >4px 设 code `'window_size_changed'`；同时若尺寸与绑定不同，拒绝而不自动改指纹，除非显式调用 `rebind_window`）。最小化（`win32.is_minimized(hwnd)` 为 True）→ 拒（code `'window_minimized'`）。DPI 变化且非重新绑定 → 拒。
  - **R3 新鲜帧 + 双因子 + 页面白名单**：`action.frame.age_ms > max_frame_age_ms`（或 `age_ms < 0` 异常）→ 拒（code `'stale_frame'`）；`frame.bgr` 黑屏/纯平（`std<3.0` 或形状非法）→ 拒（code `'black_or_blank_frame'`）；`action.seq` 若 `frame.seq <= self._last_executed_frame_seq`（同一帧序号已被用于发射过一次真实点击）→ 拒（防同帧重复发射；不同动作需新抓帧）；`action.state != self.current_page` 或 `not self.page_confirmed` → 拒（code `'page_mismatch'`）；目标 `target_id` 必须在 Policy 内置**白名单目标表 `TARGET_WHITELIST`** 中，且 `action.state` 在该 target 允许的状态集合 `states` 内（target 白名单表要覆盖 flow/launcher 用到的所有 target_id，并提供 `register_target(target_id, states, category='default', balance_safe=True)` 供扩展）；点击类必须有 `action.template_ok and action.context_ok`（双因子），否则拒（`code='single_or_no_factor'`）。hotkey 类只允许白名单组合（如 Ctrl+Alt+Z：`tuple(action.extra.get('vks',())) == (0x11,0x12,0x5A)` 且 `target_id` 为 `'qq_panel_hotkey'`）且状态在启动/退出阶段白名单内。
  - **R4 黑名单**：
    - 静态黑名单文字词表（大小写不敏感包含）：涵盖用户所有禁区词：充值/付费/免广告/免广告卡/月卡/周卡/1元购/一键成熟/招募/回归招募/珍宝阁/分享/邀请/加战队/入战队/邀请入队/举报/开始匹配/匹配对手/对局胜利/连胜/击败/伤害/活动场/组队局/迁移码/生成迁移码/复制/激活码/出售/卖产物/兑换玉钱/元宝商店/退出账号/退出登录/切换账号/从我的中移除/删除好友/删除/金令/天子令/战令进阶/精英战令/至尊战令/节钺令/战令金令/奖励追回/回归礼包付费/聊天发送。**注意**：`'元宝'` 单词本身不在纯文本黑名单（因为“元宝树”含元宝二字），改用正则 `(?<!\d)([1-9]\d*)\s*元宝` 匹配任何非 0 元宝价格文字（如 `10元宝`、`200 元宝`）；`0元宝` 与 `免费` 不命中。
    - `action.labels` 中任一字符串命中词表或正价元宝价格正则 → 拒（`code='blacklist_label'`），即使页面 state 在白名单也不放行。
    - 目标点（client_norm 转 canonical px：`cx=x/1000*450, cy=y/1000*864`；若 `action.extra.get('point_canonical')` 提供则以它为准）落入任一静态黑名单 canonical 矩形或 `set_page` 的 `dynamic_blocked_rects` 或 `action.extra.get('blocked_rects')` 矩形内 → 拒（`code='blacklist_rect'`）。静态矩形至少包含（按 canonical 450×864 直接标定，不要混用 SOP 屏幕 0–1000）：
      1. 元宝商店 tab 区：`can` 顶部货币/商店栏右侧元宝店按钮区域——从历史截图和 SOP 公式计算：SOP `(557,199)` 对应典型窗口 canonical `(1070-738, 215-88)=(332,127)`，矩形取 `[(314,110,46,36)]`（宽 46 高 36，覆盖 x314–360,y110–146）；
      2. 重要通知正文区（迁移码/复制区）：SOP `(420..585, 250..330)` 用公式换算后取 canonical 中上部正文区域 `[(160,165,250,110)]`（上线时以动态黑名单+非白名单点兜底，重要通知只允许精确弹窗 X target `popup_x`）；
      3. 世界聊天输入/发送区底部：`[(120,760,300,95)]`（聊天条/输入框区域；允许点列表内白名单头像模板，禁止目标落入聊天输入框 rect）。
      - 另支持目标邻近检查：若目标矩形中心与任一 `blacklist` 矩形距离小于 `extra.get('min_blacklist_clearance_px', 0)`（测试可传明确重叠矩形或邻近元宝价格矩形使点落入拒绝即可，同时若 `extra.get('blocked_rects')` 提供且点在其外扩 4px 范围内也拒）。
  - **R5 余额保护**：调用内部余额检查逻辑（见上），元宝减少已置 halted 直接拒；`action.extra.get('balance_safe', False)` 为 False 且最近可信元宝读数为 None/未知时拒（`code='balance_unreadable'`）——注意：若从未读过元宝（`self.last_yuanbao is None` 且 `self.require_balance_for_spend`），同样只对非 `balance_safe` 动作拒；业务 flow 对涉及商店/购买/领奖按钮动作标 `balance_safe=False`，对导航/关窗/关广告标 True。
  - **R6 一次性动作令牌**：key `(action.period_id, action.target_id, round(action.x), round(action.y))`；本周期已消费 → 拒（`code='duplicate_token'`）。`period_id` 变化时清空 token 集合（但若 `action.frame` 的像素/序号完全等于上一次发射帧且 page 未迁移，禁止仅凭换 period_id 连点——记录 `_last_executed_frame_seq` 已在上一步拒掉同帧发射）。类别最小点击间隔检查（用 clock 与 `last_action_time_by_cat`；`throttle_sleep=True` 时 sleep 等待差额后再复核新鲜帧）。
  - **R7 动作预算**：发射成功后（live 执行成功或 shadow 允许）累计 `self.total_clicks`（真实发射次数，`self.total_proposed` 记录含 shadow 的通过次数），更新 `last_action_time_by_cat`，重置 `consecutive_failures=0`（或仅对明确成功回读由 flow 调 `report_success` 重置；简单口径：通过 8 闸成功执行即重置连续失败计数，flow 在动作后页面未迁移或回读失败时调 `policy.report_failure(reason, frame)` 累加 `consecutive_failures`，达到 3 置 `halted=True`，`halt_reason='consecutive_failures_3'`）。
  - **R8 鼠标护栏**：点击前计算目标屏幕坐标 `screen_x, screen_y`（由绑定客户区 client_norm 与 win32 客户区 rect 换算），调用可注入的 `self.mouse_guard` 回调 `(action, screen_x, screen_y) -> bool`：默认实现若 `win32` 存在则检查目标点在客户区内、目标 HWND 有效且前台激活可达（真实逐像素 GetCursorPos 回读放在 `win32._raw_click_client` 发射前强制执行，若回读偏差 >2px 抛异常 → emitter 异常被 Policy `issue` 捕获记 `consecutive_failures+=1` 并返回拒绝，**绝不带着异常继续连点**）；在 mock 测试中可替换 `policy.mouse_guard = lambda action, sx, sy: False` 模拟光标回读偏差超限，Policy 必须拒点且 0 发射。
- 其他公共方法/属性：`report_failure(reason:str, frame=None)`、`report_success()`、`emergency_stop(reason:str, frame=None)`、`release_all_tokens_for_period(period_id)`、`raise_if_halted()`、属性 `halted, halt_reason, total_clicks, total_proposed, consecutive_failures, shadow_log, audit_log, lock_acquired`。
- **测试友好**：提供 `MockEmitter` 类（在本模块或测试文件均可，放 `src/policy.py` 导出方便 flow/launcher 测试复用）：记录 `self.actions: list[Action]` 与 `self.calls: list[tuple]`，永不碰真实输入。

## 4. `src/vision.py` 契约（Owner: VisionTemplates 包）
- 模块常量：`CANON_W=450, CANON_H=864`；函数 `to_canonical(bgr)->np.ndarray`（输入纯客户区或已 450×864 图 → resize (450,864)）；`from_fullscreen(bgr)->np.ndarray`（用内置窗口亮带定位裁剪后 resize，不要 import 外部技术验证目录脚本——把窗口定位算法拷进 `vision.py` 自己实现）；`read_image(path)->np.ndarray`（np.fromfile+imdecode）；`write_image(path,img)->bool`（imencode().tofile 并 makedirs）。
- `Dataclass PageObs` 字段（全部有合理默认值）：
  - `state:str='unknown'`, `page_confirmed:bool=False`, `confidence:float=0.0`
  - `canonical_bgr:Any=None`
  - `close_ad_ready:bool=False`（当前单帧是否匹配关闭广告模板）
  - `close_ad_score:float=0.0`, `close_ad_xy:tuple=(0,0)`（client_norm 中心坐标，未命中给默认 `(82, 186)` 仅作诊断，未命中时绝不可点击）
  - `popup:Any=None`（dict `{kind, x, y, score}`，`x,y` 为该弹窗右上 X 的 client_norm 坐标；仅标题+弹窗体签名双确认后才非 None；裸 X 绝不返回）
  - `yb:Any=None`（int 或 None，元宝读数，低置信 None）
  - `yb_score:float=0.0`
  - `copper:Any=None`
  - `targets:list=field(default_factory=list)`（本页可用候选目标列表，元素 dict 字段见下）
  - `danger:bool=False`（当前页是否属于危险页：充值/元宝商店/招募/匹配/付费战令/重要通知迁移码正文/出售页/聊天输入聚焦等）
  - `danger_kind:str=''`（危险类型标签）
  - `blocked_rects_can:list=field(default_factory=list)`（当前帧识别出的价格按钮/出售/输入框等 canonical px 矩形 `(x,y,w,h)`，供 Policy R4 拦截）
  - `labels:list=field(default_factory=list)`（页面已知的标签文字列表，供 Policy R4 文本黑名单交叉检查）
  - `reason:str=''`
- target dict 标准结构（`find_targets` 与 `PageObs.targets` 内元素一致）：
  `{'target_id':str, 'x':float, 'y':float, 'bbox_can':(bx,by,bw,bh), 'label':str, 'score':float, 'template_ok':bool, 'context_ok':bool, 'price_amount':int(0表示免费/无价格, None表示未知), 'balance_safe':bool}`。
  - `price_amount` 若 >0（非免费）则 `blocked=True` 且 `flow` 绝不把它发给 Policy（若发 Policy 也会拒）；若按钮标签是「免费」或「0元宝」则 `price_amount=0`。
- `class VisionEngine`：
  - `__init__(self, templates_dir=r'D:\sanguo_daemon\templates', coverage_path=r'D:\sanguo_daemon\coverage.json')`：从 `manifest.json` 和 `coverage.json` 加载元数据；图片懒加载缓存 `self._img_cache`。
  - `recognize(self, frame, extra_canonical_bgr=None) -> PageObs`：输入 Frame（取 `.bgr` 转 canonical；允许测试直接传 numpy BGR 通过 `extra_canonical_bgr` 或提供一个 `recognize_canonical(canonical_bgr)` 方法——**必须实现 `recognize_canonical(canonical_bgr) -> PageObs`** 便于离线历史截图直接回测，`recognize(frame)` 调用它并传 Frame 无关信息）。
    - 每帧都跑：黑屏/平帧检查（`std<3` → `state='black_or_unknown'`, `page_confirmed=False`）、`close_ad` 模板匹配（左上 ROI `gray[40:170,0:150]`，模板取自 `d1220_ad1_end.png` canonical `(10,90,130,50)`，阈值 **0.8**；`close_ad_xy` 输出 client_norm 中心 `canonical_to_client_norm(10+bw/2, match_y+bh/2)`；命中时 `state` 若不在更高优先级已验证弹窗/大厅弹层可标 `'ad_finished_ready'`，但避免覆盖充值危险页——若同时危险特征强优先标危险）。
    - 弹窗优先级高于普通页面：只有「标题模板 + 弹窗体模板」双命中才设 `popup` 非 None 且 `state='popup:<kind>'` 或对应状态，并给出弹窗**相对** X 坐标；覆盖类型（`kind` 值固定）：`'one_yuan'`(1元充值,点X绝不点内容), `'notice'`(公告), `'jingzhou'`(荆州推送), `'important_notice'`(重要通知，点其X；穿透逻辑由 flow 做), `'other_activity'`(其他活动弹窗，需明确模板+体签名匹配，不能随便遇到 X 就报), `'reward_popup'`(恭喜获得奖励浮层：识别标题模板，处置方式点空白 canonical `(455,790)` → client_norm `(1011,914)`？注意 455/450*1000=1011 超出 1000！核实：SOP 的 `(455,790)` 也是屏幕 cu 0–1000 坐标！换算：455*1.92=873.6 → (873.6-738)/448*1000=302.7；790*1.08=853.2 → (853.2-88)/864*1000=885.9。**SOP 所有坐标都是屏幕 0–1000，不是 canonical 像素！** vision 里凡引用 SOP 坐标必须用 `policy.screen_cu_to_client_norm` 或基于典型窗口 rect 换算函数计算，禁止直接拿 455/450*1000。prompt 中写的“按归一化返回(405,824)”与“点空白(455,790)”中的 (405,824)、(455,790) 均为 SOP 屏幕 cu 坐标！）。对重要通知穿透后的新人福利 loading → 提供 target `welcome_back`（对应 SOP 屏幕 cu `(405,824)` 换算后的 client_norm，或模板+返回箭头双确认）。提供 `vision.convert_sop_point(sx, sy, frame_or_client_rect=None)` 辅助函数，默认用典型框 `(738,88,448,864)` 把 SOP 屏幕 cu 坐标换算成 client_norm。
  - `find_targets(canonical_bgr, action_ids=None) -> list[dict]`：在 canonical 图上按已注册模板锚点查找动作候选。必须实现的 `target_id`（在 coverage.json 中按真实模板离线验证结果标 supported 与否）：
    - 导航与基础：`daily_entry`（日常按钮）、`lobby_back`（通用左下返回箭头模板）、`welcome_back`（重要通知穿透返回/返回箭头）、`exit_power`（右上小程序 ⏻ 电源按钮模板，canonical 约 (425,18) 一带）、`cancel_button`（区服/协议「取消」模板）、`offline_confirm`（强制下线「确定」按钮模板，仅 `forced_offline_popup`）、`blank_dismiss`（恭喜获得/浮层空白处置固定安全点，template_ok 用 `reward_popup` 已确认表达）。
    - 日常/领奖：`daily_claim`（点亮「领奖」按钮模板，禁灰色不可领模板）、`daily_tab_lotus_tree`/`tab_tree`（元宝树 tab）、`tab_draw`（抽签 tab）、`tab_seven`（七日礼 tab）、`active_chest_20`/`active_chest_40`/`active_chest_60`/`active_chest_80`/`active_chest_100`（高亮可领宝箱模板+当前活跃值或亮框校验；不能只看灰箱子）、`claim_confirm`（宝箱/弹层「领取」确认按钮模板）。
    - 元宝树：`tree_harvest`（成熟「收获」）、`tree_water`（浇水且需确认非元宝浇水、未达 0/10 且有免费次数标记）、`tree_reward_get`（领取奖励按钮模板）。
    - 抽签：`draw_start`（免费抽签大按钮，需无元宝价格）、`draw_count_full`（仅做 `page_obs` 辅助或 targets 里的 `draw_progress_full` 标记不支持点击——progress 读取可放 `PageObs.reason` 或 helper `read_draw_progress(can)->tuple|None`，测试里验证）。
    - 集市：`market_entry`（集市入口）、`market_free_card`（免费礼包卡片）、`market_free_buy`（**只有识别到按钮上「免费」或「0元宝」模板且附近无 >0 元宝价格才返回 template_ok=True 的购买按钮**；否则不放行或 blocked=True）、`sold_out`（已售罄识别标记，不点击）。
    - 战鼓：`drum_entry`（战鼓入口）、`drum_hit`（擂鼓按钮，**仅当图标/价格区域核实无铜币/元宝消耗时才 template_ok=True**；若历史截图发现擂鼓有消耗，coverage.json 把 `drum_hit` 设 `supported:false`）。
    - 好友/世界：`friend_entry`（大厅好友入口）、`friend_tab_game`（游戏好友分页）、`friend_gift_all`（一键赠送友情）、`friend_like`（可见可点 ❤ 模板）、`chat_bar_entry`（大厅聊天条，注意只点到世界列表的入口不点输入发送区）、`world_tab`（世界分页 tab）、`world_first_avatar`（世界列表首位玩家头像模板/ROI 特征+非聊天区校验）、`profile_add_friend`（资料卡「加好友」按钮模板）、`profile_friend_sent`（「已发送好友申请」模板，仅确认用不点）、`profile_close`（资料卡/聊天窗右上关闭按钮，必须带资料卡标题/框体签名 `context_ok`）。
    - 桃源：`taoyuan_entry`（桃源入口）、`ty_harvest_all`（一键收获）、`ty_empty_plot`（空地块模板）、`ty_seed_chive`（韭菜苗免费种子模板，确认 0 玉钱/元宝消耗）、`ty_task_tab`（桃源任务页 tab）、`ty_back`（桃源返回箭头）。
    - 超值福利：`welfare_entry`（超值福利入口）、`welfare_free_tag`（卡片上「免费」标签模板，只返回免费标签中心或对应卡片可领区域）、`welfare_daily_gift`（日礼包入口/领取）、`welfare_jindou_tab`（金豆礼包 tab）、`welfare_jindou_task_tab`（斗地主「金豆任务」tab）、`welfare_ad_claim`（金豆任务广告 tab 领取按钮）、`welfare_login_claim`（登录游戏领取按钮）、`popup_close_verified` 复用 `popup`。
    - 回归：`return_seven_entry`（回归狂欢入口，需页面内确认识别回归七日签而非奖励追回）、`return_sign_free`（回归免费签到/领取按钮模板，禁奖励追回）。
    - 战令：`battle_pass_entry`（战令入口）、`battle_pass_reward_tab`（奖励分页 tab）、`battle_pass_copper_claim`（**仅铜令当前级亮可领**按钮模板；金令/天子令按钮识别为 `blocked_rects_can` 或直接不返回，且加入黑名单）。
    - 广告专用：`ad_close`（由 `close_ad_ready` 与 `close_ad_xy` 表达，`find_targets` 若包含也仅作兼容）、`ad_continue_watch`（「继续观看」按钮模板，用于“需要观看完视频”弹层）、`ad_external_x`（外置广告窗关闭 X 模板，需窗口上下文确认，不能裸 X）。
  - 元宝读数方法：`read_yuanbao(canonical_bgr) -> tuple[int|None, float]`：中心 `[(194.0,74.5),(200.5,74.5),(206.5,74.5),(213.0,74.5)]`（可微调 ±1 让 30+ 样本准确率最高且稳定），每槽位裁 `(20×12)` 大 patch 与 `templates/digits/0.png..9.png`（16×8 或同尺寸归一化模板）用 `cv2.matchTemplate(..., TM_CCOEFF_NORMED)` 在 20×12 patch 上算 max NCC（天然 ±1px 平移容差），要求 4 槽全部 `min_score >= 0.80`（可按标定数据调到 0.78–0.85 最优值）且每槽大 patch `gray.std() >= 3.0`（平黑拒读），否则返回 `(None, min_score)`。字库文件：`templates/digits/d0.png`..`d9.png`（或 `0.png`..`9.png` 纯 ASCII 数字文件名均可，manifest.json 里写路径），**0–9 十个数字必须全部齐**。支持窗口内整数位数大于 4 时（如过万）——本阶段只标定 4 位整数窗口并注明边界（若首位前检测到亮数字超出固定 4 槽，宁拒读或扩展第 5 槽，不要错切位）。
- 模板构建产物与脚本：
  - `tools/build_templates.py`（可拆子脚本）：从 `C:\Users\20932\AppData\Local\Temp\sanguo_launch\` 历史 1329 张 PNG（以及其他含桌面/QQ 面板的截图目录，若有）和 `05_launcher_opt\launch_entries_evidence.json` 提取模板存到 `D:\sanguo_daemon\templates\`（纯 ASCII 名），写 `templates/manifest.json`（每项含 `file`, `kind`, `thresh`, `roi_can`（可选搜索区域 `(x,y,w,h)`）, `source_files`（来源文件名列表）, `pos_samples`, `neg_samples`, `notes`）。提取后**你自己要用 Read 工具抽样查看关键模板裁剪图和合成的 montage 核对图**（例如大厅入口、元宝树收获/浇水、抽签按钮、集市免费/0元宝按钮、战鼓擂鼓按钮及附近消耗标记、铜令领取 vs 金令区域、退出⏻、弹窗标题+体与X等），确保裁的是正确 UI 元素而不是随机背景！
  - 把每个业务节点的覆盖情况写 `D:\sanguo_daemon\coverage.json`：schema：
    `{"version":"1.0", "nodes": {"<node_or_target_id>": {"supported": true/false, "precision": float|null, "recall": float|null, "pos_samples": int, "neg_samples": int, "reason": "中文原因说明", "evidence_montage": "相对路径或空"}}}`
    业务大节点 key 也要包含（供 `flow.py` 直接查节点 supported 状态）：`daily_claim, active_chest, yuanbao_tree, draw_lot, seven_day_gift, market_free, clan_drum, friend_social, world_friend_req, taoyuan, welfare_free, return_seven, battle_pass_copper, final_daily_claim, ad_close, popups, yuanbao_read`（外加各 target_id 明细 key 不冲突，flow 查大节点 key）。**标准从严**：只有当该节点的关键点击动作模板在离线测试中有可靠正样本且 precision ≥0.90、recall 合理（或经过人工目检确认且负样本不混淆）才标 `supported:true`；缺正样本（如铜币/元宝商店不足同理）或离线 precision 太低的一律 `supported:false` 并写明中文原因。**允许支持面诚实偏保守，绝不虚报 supported:true**。

## 5. `src/launcher.py` 契约（Owner: Launcher 包）
- 整合 `C:\Users\20932\Doubao\chats\2026-12-17\new-chat\技术路径验证_20261227\05_launcher_opt\fast_launcher_draft.py` 的思路与类结构（Backend 抽象、`Proc/Win/Snapshot` dataclass、`NeedScanCode/TimeoutExpired/LaunchError/BootstrapRequired` 异常），**严禁 import `seed_computer_use`、严禁引用 `CUA_GAC_SERVER_PORT` 或任何 GAC 环境变量**。需要的环境辅助信息（exe 路径等）直接常量写死 QQ 官方路径 `r"C:\Program Files (x86)\Tencent\QQNT\QQ.exe"`。
- `class Win32Backend`（默认后端，用纯 ctypes / 传入的 `Win32IO` 实例 + PolicyKernel 发射）：
  - `__init__(self, win32, policy, vision=None, session_id=None)`。
  - 进程枚举只调 `win32.enum_session_processes(session_id=自身session)`（**严禁用 `psutil` 全局杀进程或跨会话找 QQ**；`list_processes(name='QQ.exe', session=...)` 过滤同会话）。
  - `spawn(exe, workdir)`：用 `CreateProcessW` 或 `subprocess.Popen([exe], cwd=workdir)` 在本会话创建新进程（Windows 桌面进程默认继承调用者 session，故在影子会话内运行自然会进影子会话）；保存返回的 Popen 句柄，不杀非自己进程。
  - `enum_windows(pid=None, cls=None, title_contains=None, visible_only=False)`：只列本会话窗口，转 `Win` dataclass（带 `hwnd,pid,visible,cls,title,rect`）。
  - `get_frame(hwnd)`：调 `win32.capture(hwnd).bgr`。
  - `send_hotkey(keys)` / `click(x, y, double=False)` / `foreground(hwnd)`：**必须通过注入的 `policy.issue(Action(...))`**（或明确由 Policy 放行的启动期白名单 target，如 `launch_sanguo_row`, `launch_game_entry`, `launch_qq_icon`, `launch_popup_x` 等；如果对应 target 不在 Policy 白名单，Policy 提供 `register_target` 注册启动专用状态白名单，不要绕过 Policy 调 `_raw_click_client`！）。
    - 启动阶段点击坐标：Backend.click 接收的是目标窗口客户区像素坐标或 `client_norm`？统一约定 `Backend.click(hwnd_or_none, x_norm, y_norm, double=False, target_id='...', template_ok=True, context_ok=True)` 若改造接口不方便，保持原有 `Backend` 接口同时给真实实现用 `LaunchTarget` 结构——**最终对外契约以 `Launcher` 类为准**：`Launcher.launch() -> dict` 返回 `{'ok':True,'hwnd':game_hwnd,'pid':game_pid,'yb_start':int|None,'client_size':(w,h),'client_rect':(l,t,r,b),'elapsed_s':float}`；失败抛 `LaunchError` / `NeedScanCode`（扫码超时也抛 `NeedScanCode` 并设 `.status_code='need_user_qr'`）。
    - 二维码处理：检测到扫码窗模板（若无模板则窗口标题/类名+全屏特征或 OCR 识别「扫码」——可用纯 ctypes WinRT OCR 复杂，优先窗口尺寸/标题+颜色布局谓词并在代码中注明启发式边界）→ 调用可选回调 `status_cb(phase='need_user_qr', state='need_user_qr')` 通知外层写 status.json（外层 main/flow 会把 state 写为 `need_user_qr`），然后**每 1s 只读轮询该扫码窗口是否已消失且进入 QQ 面板/登录后窗口，最长等 120s**（`time.sleep(1.0)`，测试中注入 fake sleep 加速），期间**绝不点击重登、绝不重启 QQ**；120s 仍未登录则抛 `NeedScanCode('等待扫码120s超时')`（带 `status_code='need_user_qr'`）。用户扫码成功后正常继续后续流程。
    - 找《卡牌小游戏》行：**必须按“图标+标题行模板”定位双击**（从 `vision` 模板库加载 `launch_sanguo_row` 模板，匹配 QQ 面板/游戏中心窗口帧中的《卡牌小游戏》行，在模板 bounding box 内双击；找不到模板则继续等直到超时抛 `LaunchError` 或明确 `supported:false` 错误，**绝不双击固定第几行/固定死坐标行号**）。双击后按句柄 `win32.restore_and_place` 或 `ShowWindow(hwnd, SW_MINIMIZE)` **最小化 QQ 游戏中心窗口**（按 HWND，不点死坐标最小化按钮）。
    - 游戏窗识别：按窗口类名/标题/尺寸（如类名含 `Chrome_WidgetWin` 或小程序游戏窗类、标题含 `卡牌小游戏` 或小程序游戏标题特征，且非 QQ 主面板/游戏中心标题）+ 客户区非黑有效帧判定，句柄绑定。游戏内弹窗清理用 `vision` 的 `popup` 结果（`title+body` 双确认后的 X）和 `welcome_back`（重要通知穿透后返回 canonical 对应 client_norm，等 0.5–0.8s loading 后点返回，再确认大厅签名）→ 循环直到 `page_obs.state` 为干净大厅（`lobby` 且 `page_confirmed` 且无 `popup`）→ `vision.read_yuanbao` 读 `yb_start` → 返回。启动总超时建议 `max_total_s=75`（QR 等待不计入这 75s），目标 15–55s。
- `tools/test_launcher_mock.py` 放本包测试（或 `tests/test_launcher_mock.py`），用 fake backend / 合成帧跑通：已运行 QQ 走 Ctrl+Alt+Z 路径、未运行走 spawn QQ.exe 路径、扫码→status_cb(need_user_qr)→模拟用户第 N 秒扫码成功→继续启动成功、扫码 120s 超时→抛 NeedScanCode 且不调用任何 click、找不到《卡牌小游戏》行模板→超时不双击固定行、最小化游戏中心按 HWND、弹窗关闭序列→干净大厅返回。全部在 Session 5 离线 mock，0 真实输入。

## 6. `src/flow.py` + `main.py` + `tools/run_probe.py` 契约（Owner: FlowDaemon 包）
- `class SanguoFlow`：
  - `__init__(self, mode='shadow', config=None, win32=None, policy=None, vision=None, launcher=None, status_path=r'D:\sanguo_daemon\status.json', result_path=r'D:\sanguo_daemon\result.json', evidence_dir=r'D:\sanguo_daemon\evidence', lock_path=None, clock=time.monotonic, sleep=time.sleep, dependencies_injected=True)`：
    - 支持全依赖注入（测试传 mock/fake `win32, policy, vision, launcher, clock, sleep` 时，**不得触碰任何真实窗口/输入/进程终止**；判断依赖注入标志 `self.mocked = (policy is not None and win32 is not None)`，mock 测试里即使 mode='live' 也是 fake policy/fake win32，由测试自己的 fake emitter 记录动作；但 PolicyKernel 自身在 mode='live' 且未注入 emitter 时会调 `win32.ensure_live_input_allowed`）。生产 `main.py` 组装真实对象时：
      - `main.py --mode shadow`：PolicyKernel mode='shadow'，所有动作走 8 闸但只写 `shadow_log`、0 真实发射，状态/结果照常写；允许在影子会话对真实窗口只读识别（抓屏是只读）。
      - `main.py --mode live`：PolicyKernel mode='live'，创建前调 `win32.ensure_live_input_allowed()`（Session 5 物理桌面直接拒绝退出，不写一次点击），所有动作经 policy。
    - 额外方便参数：`ad_watcher` 等可在内部实现。
  - `run() -> dict`：执行完整流程并返回 result dict（同时原子写 `result.json` 和最终 `status.json`），**不抛未捕获异常到命令行导致 result.json 缺失**：内部捕获已知 `LaunchError/NeedScanCode/PolicyHalt/TimeoutError` 与一般 `Exception`，写 `halt_reason` / `success=False` / `evidence_files`（调 `self.save_evidence(tag, frame)` 存 PNG，中文文件名禁止，纯 ASCII 带序号）。
  - 节点顺序严格按用户最新要求：
    1. 启动（`launcher.launch()`，拿 `hwnd, yb_start`，`policy.bind_window(...)`，`policy.set_balances({'yuanbao':yb_start})`；若 `yb_start` 为 None 记 pending 并尝试大厅再读一次，仍 None 则安全停机或按配置拒绝非 balance_safe 操作——首版若起始元宝读不出，安全停机写 `halt_reason='start_yb_unreadable'` 不进入业务点击，保证 R5 可执行）。
    2. 依次执行节点 key（与 `coverage.json` 大节点 key 完全一致）：`daily_claim` → `active_chest` → `yuanbao_tree` → `draw_lot` → `seven_day_gift` → `market_free` → `clan_drum` → `friend_social` → `world_friend_req` → `taoyuan` → `welfare_free` → `return_seven` → `battle_pass_copper` → `final_daily_claim`。
       - 每个节点执行前先查 `self.coverage['nodes'][key]['supported']`：若为 False → **0 点击跳过**，往 `result['skipped']` 加 `"<中文名>(<coverage里的reason>)"`，写 status phase=该节点，继续下一节点。
       - 若 supported=True 但运行中遇到关键模板找不到/未达白名单/超时：安全尝试 `lobby_back`（需 template_ok & context_ok）回大厅或直接停本节点记入 `skipped`（附原因），**连续失败计数通过 `policy.report_failure` 交给 Policy 熔断**；一旦 `policy.halted` 立即跳出所有后续节点。
       - 每日任务/日常奖励来源记录：每次 `reward_popup` 确认或点击领奖后回读余额差值增加，若 `delta_yb > 0` 可记入 `sources`（节点中文名 → 累加 delta）；若读不出单次增量只记入 `other_rewards` 字符串列表（如 `"每日任务领奖(奖励弹层已确认,元宝增量未单独回读)"`），绝不编造具体元宝数。`net_yb = end_yb - start_yb` 仅当两者均非 None，否则 `net_yb=None` 且 `pending` 写未确认说明。
    3. 每个节点内的导航封装 `_goto_state(expected_state, entry_target_id, timeout_s=...)`：从当前帧 `vision.recognize(frame)` → 若已在预期页（`page_confirmed`）直接返回 True；若在已知弹窗先走 `_handle_popups_and_ads`；否则点 `entry_target_id`（必须从 `obs.targets` 找到 `template_ok and context_ok` 且未 blocked 的候选，构造 `Action(state=obs.state, period_id=当前页面周期, frame=新鲜帧, template_ok=True, context_ok=True, category=..., extra={'balance_safe':...,'blocked_rects':obs.blocked_rects_can}, labels=obs.labels)` 经 `policy.issue`）。绝不直接发固定盲坐标（固定安全点只允许空白处置 `popup_dismiss_blank` 在 `reward_popup` 已双确认后，以及重要通知穿透 `welcome_back` 在弹窗刚关+loading 验证后）。
    4. **广告统一模块 `_watch_ad(expected_return_states, max_ad_s=75.0)`**：
       - 触发后状态为 `ad_playing` 或进入广告等待：不静音、不绕倒计时、不中途乱点（除下方明确白名单弹层）。
       - 每 0.15–0.2s 抓一帧识别（真实时间用 `sleep(0.15)`，fake clock 测试注入 fake sleep）：
         - 若 `obs` 识别出「需要观看完视频/继续观看」且 `ad_continue_watch` target 双因子确认 → 发一次 `policy.issue`（category=`'popup_dismiss'`）点后继续等。
         - `close_ad_ready`（单帧 `close_ad_score >= 0.8`）需**连续 2 帧确认且两帧间隔 0.15–0.2s**（两帧都是同一广告流程内连续帧，间隔不足 0.15s 就 sleep 补足再抓一帧）→ 通过 `policy.issue(Action(target_id='ad_close', ...))` 点击左上「关闭广告」（坐标用该帧 `close_ad_xy`，**绝不用右上白点**）→ 点后等待并处理 `reward_popup`（点安全空白）与预期页签名确认返回 True。
         - 若识别为外置广告窗（同会话新顶层窗口或 `obs.state == 'ad_external_window'` 且有双因子 `ad_external_x` 候选）→ 仅对注册白名单 hwnd 或游戏内已确认的外置 X 模板点一次。
         - **单次广告墙钟超时 >75s**：记 `self.skipped` 或失败详情（如 `"某广告超过75s未关闭，安全停止本次广告任务"`），**不无限死等**：若当前仍识别为广告/未知黑屏且无法安全返回则 `halted` 安全停机存证；若能确认大厅/原页面签名则安全返回 False。测试必须验证：模拟广告永远不关时，总循环在 ≤75s(fake clock) 终止且没有超时后乱点（点击数有限）。
    5. **重要通知穿透专项**：`_dismiss_known_popups()` 中当 `obs.popup['kind']=='important_notice'` → 只点 `obs.popup` 的相对 X（target_id 用 Policy 白名单 `'popup_important_x'` 或 `'popup_x'`，必须确保 Policy `TARGET_WHITELIST` 支持且静态通知正文黑名单矩形不覆盖该 X 点！ PolicyWin32 包注意：白名单 X 必须在黑名单矩形之外）；点完后等待 0.5–0.8s → 抓帧若识别为 `welcome_loading` 或新人福利页/loading → 等渲染并确认返回箭头模板后用 target `'welcome_back'`（Policy 白名单含此 id）点一次返回 → 确认大厅签名。严禁盲连点。
    6. **收尾退出 `_safe_shutdown()`**：
       - 前置条件：当前非紧急余额停机、且最近一帧不是 `black` 或纯未知画面（若 `policy.halted` 或最近帧黑/未知 → **0 点击直接跳过退出点击步骤**，在 `result['pending']` 或 `halt_reason` 注明“因急停/黑屏未执行盲点关窗，保留现场”，但仍可在安全模式下用非输入 `win32.post_wm_close` 关游戏中心吗？保守：紧急停机连 WM_CLOSE 也不发，只写状态退出进程，完全 0 干扰）。
       - 正常或普通超时且页面签名已确认时：循环（最多 3 轮）：
         - 点 `exit_power`（⏻ 模板双因子命中；fallback 若模板未命中则跳过，不盲点）；
         - 若弹区服/协议弹窗 → 只点 `cancel_button`（`cancel_button` 白名单 target）；
         - 若弹“被强制下线/账号已通过其他方式登录” → 只点 `offline_confirm`（确定）且**绝不点重登**；
         - 直到游戏窗口 HWND 在 `enum_session_windows` 中消失（或 `win32.get_window_info(hwnd)` 为 None）→ 成功；若仍在且大厅签名确认可再点一次 ⏻；必要时对游戏窗和游戏中心 HWND 发 `post_wm_close`（非鼠标注入）。最后 `win32.post_wm_close` 关闭游戏中心窗口。
         - 退出 QQ 程序：
           - 先关闭本会话 QQ 面板窗口（按 `win32.enum_session_windows` 筛本会话、cls `Chrome_WidgetWin_1`、title 为 `QQ` 且 pid 属于本会话 `QQ.exe` → `post_wm_close`）。
           - **绝不点 QQ 主菜单「退出账号」「切换账号」「从我的中移除」**；也无需强行走脆弱的托盘右键菜单（可直接进入会话内 PID 过滤结束作为可靠主路径，或先尝试托盘模板可选；直接会话内 PID 过滤最稳）。
           - 调 `win32.terminate_session_processes(names=('QQ.exe',), session_id=self.session_id, dry_run=not self._is_real_live())`：在 shadow 模式或 mock 模式 `dry_run=True` 只记录不真杀！在 live 且 `session_id != get_console_session_id()` 时 `dry_run=False` 真结束本会话 QQ.exe。杀后循环核实本会话 `QQ.exe` 进程数为 0（最多 15s），未为 0 再按剩余会话 PID 补一次同函数。
           - 记录 `other_rewards`/日志字段说明 QQ 退出结果；判断“QQ 已退出”硬标准是本会话 `QQ.exe` 进程数 == 0 且游戏窗口句柄不存在。
  - `status.json` 原子写（写 `status.json.tmp` 后 `os.replace`），在运行中**每 ≤2 秒**更新（循环里检查 `now - last_status_write >= 2.0` 或状态变更时立即写），字段恰好包含（可全包含这些 key）：
    `{"pid": os.getpid(), "session_id": int, "mode": mode, "state": str, "phase": str, "clicks": int, "yb_start": int|None, "yb_last": int|None, "ads_watched": int, "last_error": str|None, "heartbeat_ts": float}`。
    （注意 `heartbeat_ts` 写 epoch 秒 `time.time()` 方便外部进程判断新鲜度；内部节流用 monotonic。）
  - `result.json` 原子写，字段（全部包含）：
    `{"success": bool, "start_yb": int|None, "end_yb": int|None, "net_yb": int|None, "sources": {}, "other_rewards": [], "skipped": [], "pending": [], "halt_reason": str|None, "evidence_files": [], "duration_s": float, "clicks": int, "ads_watched": int}`。
    - 可选附加字段 `daily_report`（严格 6 行字符串，格式按用户 SOP：`日期｜YYYY-MM-DD｜成功或失败（失败写卡点+画面）` 等，无则写无；方便 main 或人工参考），不替代以上必需字段。
  - `main.py`：argparse 支持 `--mode {shadow,live}`（默认 `shadow`），以及可选 `--status-path`, `--result-path`, `--config`。`main()` 在真实组装下检查 mutex（`require_mutex=True` 先 `acquire_mutex()`，抢不到写 result `success=False, halt_reason='another_instance_running'` 退出码 4，0 点击）；`finally` 释放 mutex。构造真实 `Win32IO`, `PolicyKernel`, `VisionEngine`, `Launcher`, `SanguoFlow` 并 `run()`。退出码：成功 0；need_user_qr 超时 2；其它失败/急停 3。
- `tools/run_probe.py` 与根目录 `run_probe.bat`：
  - `run_probe.bat` 纯 ASCII 内容（CRLF），调用：`D:\sanguo_daemon\.venv\Scripts\python.exe -B D:\sanguo_daemon\tools\run_probe.py %*`，**并在 bat 中默认附加 `--allow-self-window-input`**（或者把参数放前面固定）以便 MainAgent 在影子桌面双击 bat 时自动执行自有测试窗 30 次输入测试。同时提示：在物理桌面 Session 运行时，脚本自身硬保护仍会拒绝真实 SendInput。
  - `tools/run_probe.py`：
    - 参数 `--allow-self-window-input`（默认 False）、`--frames`（默认 100）。
    - 运行时：记录 `session_id` 与 `console_session_id`；列本 session 可见窗口（hwnd/pid/class/title/客户区rect）写入结果 `windows`。
    - 找游戏/QQ窗口（本会话）：若找到游戏窗口（标题含“卡牌小游戏”或符合小程序游戏窗口）→ 做 100 帧只读 `PrintWindow` 抓屏基准（`nonblack_ratio`, `fps`, `p50_ms`, `p95_ms`），存 1–3 张代表帧 PNG 到 `D:\sanguo_daemon\evidence\probe_*.png`，并对当前帧跑 `VisionEngine.read_yuanbao` 和 `recognize_canonical` 写入 `yuanbao_reading`, `vision_state`；找不到游戏 → `game_window_found:false` 并用自己的测试窗跑 100 帧抓屏基准与 vision 调用（vision 对测试图只跑通用检查不报错）。
    - **SendInput 测试**：只在自己 `CreateWindowExW` 创建的置顶测试窗口上测 30 次点击命中率（该窗口 WNDPROC 统计收到的 `WM_LBUTTONDOWN` 客户区坐标与目标坐标偏差，自己的窗口自己销毁，DestroyWindow + UnregisterClass 释放，不碰任何其他窗口）。**三重硬保护**：必须同时满足 ①命令行显式 `--allow-self-window-input`、②`session_id != get_console_session_id()`、③目标 hwnd 是自己刚创建的测试窗 hwnd——否则**绝不调用真实 SendInput/SetCursorPos**，结果写 `sendinput_test: {"skipped": true, "reason": "..."}`。满足时在影子会话执行 30 次（SetCursorPos→GetCursorPos 复核→SendInput 按下 8–15ms 抬起），记录命中率与延迟 P50/P95，并在结束时把鼠标位置尽量恢复/不影响别人（测试窗居中在屏幕固定角落如 (60,60) 小尺寸 360×280，别全屏抢焦点太久，测试完立即关闭测试窗）。
    - 全部写 `D:\sanguo_daemon\probe_result.json`（UTF-8 无 BOM 原子写）并打印简明摘要。在 Session 5 开发离线自测时只允许用**不带** `--allow-self-window-input` 的方式运行一次验证流程（只抓自己的测试窗，绝不抓用户 QQ/游戏窗做点击——若 Session 5 此刻有 QQ 窗口，只允许对 QQ 做**只读窗口列表枚举**和**只对自有测试窗做 PrintWindow 基准**；注意：在 Session 5 连对游戏/QQ 的 PrintWindow 抓屏都尽量避免，当前 Session 5 也没游戏窗。设计参数 `--own-test-window-only` 供离线自测强制不抓任何 QQ/游戏窗口）。

## 6A. 补充实机信息（2026-12-27 最新实测，优先级高）
1. 影子桌面会话号本次已变为 **Session 8**（上次是 7），随时可能重建再变：`win32` / `launcher` / `policy` / `flow` 一律动态取 `get_current_session_id()`，严禁把 5、7、8 等具体会话号写死为业务目标。物理桌面会话号只通过 `get_console_session_id()`（`WTSGetActiveConsoleSessionId`）动态对比用于安全禁止真实输入/杀进程。
2. MainAgent 的 `cu.switch_desktop` 不存在；`cu` 点击/截图直接作用在影子桌面。给 MainAgent 的 Win+R 引导采用**剪贴板粘贴**：`cu.set_clipboard(r'D:\sanguo_daemon\run_daemon.bat')`（或带参数 `r'D:\sanguo_daemon\run_daemon.bat live'` 放入剪贴板）→ Win+R → `Ctrl+A` → `Ctrl+V` → `cu.screenshot` 核对运行框文本 → `Enter`（不用 `cu.type`，实测丢字符）。
3. **QQ 快登三种状态与蓝「登录」按钮分支（launcher.py 必须实现并单测）**：
   - 状态 a：`Chrome_WidgetWin_1` 标题 `QQ` 的主面板窗口已可见 → 直接使用，不重复启动 QQ、不重复唤面板。
   - 状态 b：本会话存在 `QQ.exe` 进程但**无主面板窗口可见**（可能最小化到托盘）→ 在会话内通过 `policy.issue` 白名单热键发一次 `Ctrl+Alt+Z` 唤面板（最多尝试 2 次、间隔 3s 等面板窗口出现，两次间隔不短于 2s）；若仍无面板且进程在，尝试 `post_wm_close` 关闭残留登录占位窗后走一次干净 QQ.exe 启动或安全报错；绝不按进程名全局杀 QQ。
   - 状态 c：QQ9 **快捷登录按钮页**（窗口特征：QQ9 登录窗尺寸/类名 `Chrome_WidgetWin_1` 或 QQNT 登录窗类，画面有居中蓝色「登录」按钮、上方头像区占位，**且没有二维码扫码区**）→ 仅在通过模板/ROI 特征明确判定是**蓝「登录」快登页**（而非二维码扫码页）时，**每次 `launch()` 调用全程最多点击 1 次蓝「登录」按钮**（点击走 policy 白名单 target `qq_quick_login`，坐标来自蓝钮模板/按钮中心框，需双因子确认）。点完进入最多 **15 秒** 的等待轮询（每 0.5s 只读检查）：
     - 若出现 QQ 主面板 → 成功进入下一步；
     - 若转为二维码扫码页 → 进入下面的 `need_user_qr` 120s 等待；
     - 若 15s 后窗口消失且本会话 QQ 进程为 0，或只剩无面板 QQ 进程 → **立即安全处理**：先查一次本会话 QQ 进程数和可见窗口（以及托盘无面板状态，有托盘无面板可尝试 1 次 Ctrl+Alt+Z 唤出，等 5s）；若仍无面板，**设置 `status_cb(state='need_user_qr', phase='need_user_qr')` 并抛 `NeedScanCode`（`.status_code='need_user_qr'`，`.reason='QQ快捷登录后未留存进程/面板，需用户在影子桌面登录或扫码'`）进入外层 `need_user_qr` 等待逻辑或安全停机存证——绝不再第二次点「登录」、绝不循环重启 QQ！**
   - 二维码扫码页判定（二维码页 vs 蓝钮快登页严格区分）：二维码页有黑白方形 QR 矩阵（高对比黑白像素比例特定、方块纹理多，可用 OpenCV `QRCodeDetector().detect()` 或 ROI 黑白方格密度判定，OpenCV 自带 `cv2.QRCodeDetector` 无需额外依赖！）→ 若是二维码页则**绝不点「登录」**，直接进入 `need_user_qr` 状态并最长等 120s 用户扫码（期间只读轮询面板/主窗口出现），扫码成功继续，超时抛 `NeedScanCode`（`status_code='need_user_qr'`）且不循环重登。
   - 外层 `flow.py` / `main.py` 配合：捕获带 `status_code == 'need_user_qr'` 的 `NeedScanCode` 时，result.json 写 `success=False`、`halt_reason='need_user_qr'`、`pending` 加明确中文说明（"需要用户在影子桌面完成 QQ 登录/扫码后重试"），status.json 的 `state` 和 `phase` 写为 `need_user_qr`（进程即将退出时也写最后一次 `state='need_user_qr'` 到 status.json，保证外部能读到），不伪造启动成功。

## 6B. 第二轮影子 Session 8 实机自检补充（覆盖/优先于前面相关细节）
1. **DPI awareness 必须进程启动第一件事做**：调用 `SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))`（PER_MONITOR_AWARE_V2，失败回退 `SetProcessDPIAware()`），在 `win32io` 模块 import 与 `Win32IO.__init__` 与 `main.py`/`run_probe.py` 入口最早期都执行。否则 `GetWindowRect` 返回 125% 虚拟化的 1536×864 而非物理 1920×1080，导致 PrintWindow 尺寸与点击落点差 1.25 倍。探针结果中验证并记录全屏尺寸（DPI 感知后应为 1920×1080）。
2. **自身会话号必须用 `os.getpid()`**：`ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))`（伪句柄 `GetCurrentProcess()` 在该调用下不可靠）。
3. **64 位 ctypes 回调与窗口函数签名**：`DefWindowProcW`、`PeekMessageW`、`TranslateMessage`、`DispatchMessageW` 和 `WNDPROC` 回调的 WPARAM/LPARAM 必须用 `w.WPARAM`/`w.LPARAM`（或 c_size_t/c_ssize_t）并声明完整 argtypes，防 WM_PAINT 抛 `OverflowError: int too long to convert`；`LoadCursorW` 第二参 `w.LPVOID` 传 `ctypes.c_void_p(32512)`。`win32io.py`、`launcher.py`、`tools/run_probe.py`（自建测试窗）三处都要落实。
4. **PrintWindow 性能与系统窗口排除**：缓存按 `(hwnd, client_w, client_h)` 复用 memDC/HBITMAP/预分配 numpy buffer（抓完 GetDIBits 到复用缓冲或输出拷贝），避免每帧重建（重建实测 P50 24.4ms，缓存目标 ~7ms）；句柄窗口销毁或尺寸变化时释放旧缓存。窗口筛选必须排除系统窗口（Progman/Program Manager、Shell_TrayWnd/Shell_SecondaryTrayWnd、WorkerW、Windows 输入体验/CASCADIA/终端类、输入体验窗等——这些窗口 PrintWindow 全黑 std=0）；游戏窗口按 PID/标题含“卡牌小游戏”或客户区窄窗比例（宽≈450、高≈864–920，宽高比≈0.45–0.52）识别。
5. **无控制台 `pythonw.exe` 防遮挡抢焦点**：`run_daemon.bat` 改为用 `start "" /B "D:\sanguo_daemon\.venv\Scripts\pythonw.exe" -B "D:\sanguo_daemon\main.py" --mode %MODE%`（bat 本身立即返回，daemon 后台无窗口运行，不向控制台 print 依赖输出；`main.py` 捕获全部异常写 `result.json` 与 `D:\sanguo_daemon\logs\daemon_last.log` 文本日志，防止 pythonw 无 stdout 崩溃不可见）。`run_probe.bat` 同理用 `start "" /B ...pythonw.exe ...`（或保留 python.exe 但完成后立即关闭，推荐 pythonw 避免遮挡）。MainAgent 监护时以 `status.json`/`result.json`/`probe_result.json` 文件时间戳与内容为准，不以 bat 进程退出代表 daemon 已结束。
6. **QQ 面板失焦自动隐藏 → 必须由 daemon 在会话内自己唤面板并立即按句柄操作**：
   - 实机已验证：Session 8 冷启 QQ 点一次蓝「登录」可成功快登（6 个 Session 8 QQ.exe 常驻，无需扫码）；但 `Ctrl+Alt+Z` 唤出面板后再由外部打开 Win+R，QQ 面板会因失去焦点自动收起（visible windows 里消失）。
   - 因此流程必须是：MainAgent 用 Win+R 投递 bat 拉起后台 pythonw daemon → **daemon 自己在影子会话里发一次 Ctrl+Alt+Z 唤面板 → 立即对 QQ 面板句柄激活并执行后续点击**，不能依赖 MainAgent 先唤好面板再去 Win+R（那样面板会被 Win+R 抢焦点收起）。
   - launcher 内部：在面板操作前若发现主面板因失焦被收起/不可见，由 daemon 自己重新 Ctrl+Alt+Z 唤出（遵守最多 2 次限制），激活句柄后立即操作；面板内截图 PrintWindow 即使被遮挡也可用。
   - 退出守护时若连不上游戏窗口需退出 QQ：仍严格按 `SessionId == 自身 os.getpid() 对应会话` 过滤 QQ.exe PID（绝不碰物理桌面 Session 5 的 QQ.exe）。

## 7. 离线闸门总集成（由 Organizer 本人编写 `tests/gate_suite.py`）
四个构建包各自交付模块级测试脚本（位于自己名下，互不覆盖）并跑通：
- Vision 包 `tests/test_vision_offline.py` → 输出 `tests/artifacts/vision_gate_metrics.json`（含 131 帧 close_ad 的 TP/FP/FN/TN/P/R、≥30 真实元宝样本读数准确率与纯黑拒读、0–9 模板齐全性、危险页黑名单拦截测试指标、历史截图页面识别准确率 honest 统计、`tests/artifacts/yuanbao_montage.png` 等核对图路径）。
- Policy 包 `tests/test_policy_faults.py` → 输出 `tests/artifacts/policy_unit_metrics.json`（8 闸单测 + R1 双实例锁测试、R4 危险页重叠拒点、R5 元宝减 1/50/500 急停、R6 令牌、R7 3 连败熔断、R8 光标偏差拒绝、帧龄>150ms、黑屏、尺寸突变、外部键鼠等）。
- Launcher 包 `tests/test_launcher_mock.py` → 输出 `tests/artifacts/launcher_mock_metrics.json`。
- Flow 包 `tests/test_flow_mock.py` → 输出 `tests/artifacts/flow_mock_metrics.json`。
Organizer 最后额外写 `tests/gate_suite.py` 做跨模块 100 场景集成故障注入（真实 PolicyKernel + 真实/半 mock Flow 决策 + Mock IO，覆盖用户列出的全部故障类型）并汇总所有子测试 JSON 到 `D:\sanguo_daemon\offline_gate_report.json`。
