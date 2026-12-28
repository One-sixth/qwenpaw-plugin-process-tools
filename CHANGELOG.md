# Changelog

## [0.9.3] - 2026-12-28

### Fixed

- **周期通知长忙等不再聚合出 N 份同快照（A+B）**：`_start_periodic` 入队时即固化周期快照（时间戳取入队时刻，非投递时刻），并对快照构建的偶发 I/O 异常做 per-tick 隔离（失败跳过本轮、下轮重试，不终止周期任务）；`Notifier._fold_periodic` 按 `notice.process_num` 把同会话同进程待发周期条目折叠为最新一条，接入 `deliver` 入队与 `_flusher` busy 整表替换两处。完成通知、不同进程周期条目与直通条目不受影响，`cancel` 三道闸保持原语义；补回归用例钉死。
- **根除宿主 `<task-notification>` 二次回执**：唤醒提交由 `POST /console/chat/task` 改为 `POST /console/chat`（经内核 `create_agent_api_client` 归一，拿 200/409 即关闭 SSE、run 在后台继续；不写 `task_store` ⇒ 宿主 2.3.1.post1 不再为唤醒轮注入完成回执）。409 按 detail 三分类（`"already running"` → busy，其余 JSON 409 与非 JSON 409 → fail，防会话删除窗口无限忙等）；`httpx.Timeout(read=120)` 覆盖宿主响应压缩中间件缓存响应头至首个 SSE body 的等待。busy 409、短气泡三行、忙等不发气泡、三元组归属与 `request_context.source` 均不变；已知取舍＝失去 3600s 超时守护与后台任务取消/谱系面。方案与验证清单见 `docs/方案-改用console-chat唤醒根除task-notification回执.md`。


## [0.9.2] - 2026-12-22

### Fixed

- **wait / exec 前台不再卡在 stdout 管道 EOF**：`manager.py` 的终态发布由「等 reader 读完管道 + `proc.wait()`」改为独立任务轮询 `proc.returncode`（新增 `RC_POLL_INTERVAL=0.02`）。孙进程继承 stdout 写端时，主进程退出后 `wait` / 前台 `exec` / 完成通知亚秒级返回（Windows 实测 0.079s、WSL 0.041s，原为等到孙进程退出或 3s 超时转后台），`check` 不再长时间误报 `running`。根因：CPython asyncio `Process.wait()` 除 waitpid 外还要等所有管道 `disconnected`，而 `_process_exited` 置 `proc.returncode` 不受管道影响。
  - **S1 不回退**：reader 异常改由 `_reader_task` 的 `_on_reader_done` 回调处理——同步杀进程、状态按 `killed` 映射；杀失败时 returncode 不置位、状态保持 `running`，`shutdown_all()` 仍能杀，不产生孤儿。
  - 移除所有 `wait_for` 超时兜底：历史方案会把仍活着的进程标成 `failed`，逃过只杀 `running` 的 `shutdown_all()` 形成孤儿。
  - **目标进程退出后 cancel reader 并显式关闭 stdout 读端**（`_drop_reader()`）：`reader.cancel()` 不会触发 asyncio transport 的 `connection_lost`，必须再 `proc.stdout._transport.close()` 才真正释放管道 FD；孙进程若因此收到 EPIPE / SIGPIPE 退出，作者裁决不关心。不再抽孙进程残留输出。
  - `wait()` 共享 `_exit_future` + `shield` 的多等待者安全、`wait` 超时不杀语义均不变。
- **新增 `tests/test_pipe_drain.py`**：覆盖孙进程持写端亚秒返回、前台 exec、`wait` 工具、drain 窗内输出、活进程不误标终态、reader 异常 S1、二次 cancel 清理、末尾无换行输出。
- 方案定稿与三轮无上下文复审的纠错记录见 `docs/方案-wait与管道EOF解耦.md`。


## [0.9.1] - 2026-12-20

### Changed

- **前端气泡探测降频 + 后台休眠**：`frontend/index.js` 的 `PROBE_INTERVAL_MS` 由 1000ms 改为 6000ms；气泡在宿主 `console_push_store` 存活 60s，6s 轮询在存活窗内有 10 次机会、不会漏消息。新增 `visibilitychange` 监听——页面切后台（`document.hidden`）`stopProbe()` 清定时器（零请求）、回前台立即补探一次并恢复；原 `setInterval` 改为幂等启停 `startProbe/stopProbe`（反复横跳不重复建定时器、不漏恢复）。两插件合计轮询频率由约 2.4 次/s 降到约 0.73 次/s（宿主自身 2.5s 轮询 0.4 + 两插件各 6s）。
- **未动部分**：气泡格式 `[进程通知]`、`chat_id` 反查父会话、T1/T2 判据、两道安全闸、`reloadTriggered` 单次闸、sessionStorage 去重 key `qptBubbleProbeSeen`、SPA 标记——全部保留。后端无改动。
- **验证**：两路无上下文子代理复审（A 代码正确性 / B 运行时契约）均 PASS，无 HIGH/MEDIUM；node 语法检查、双文件 diff 对称、node:vm 定时器启停推演通过。实机：进程 #14/#15 完成通知投递成功；internal-debug 探针实测前台约 0.79 次/s、后台 65s 内仅 0.18 次/s（出现 21s 大空白）、切回前台恢复 0.79 次/s。
- **已知边界**：气泡产生后页面在后台超过 60s，气泡被 TTL prune、前端补探拿不到、不触发刷新（通知仍经唤醒通道送达会话）——改动前同样存在，非本次引入。



## [0.9.0] - 2026-12-07

> ⚠️ **破坏性 API 变更**：`read_stdout` → `read_output`、`read_offset` 由**字节**偏移改为**字符**偏移、`max_bytes` → **`read_size`**（曾短暂命名 `max_chars`，已定稿为 `read_size`）；**不保留旧别名**，依赖旧接口的外部脚本会失效。越界 `read_offset` 截断到 N->N、不报错。

### Changed

- **废弃 512KB 环形缓冲，输出统一读净化日志**：`read_output` 从日志全文按字符偏移增量读（0=从头），单次上限 `read_size`（默认 8192、上限 10000）；删除 `RING_LIMIT`/`get_buffer`/`dropped_bytes`/`total_out` 与内存环形缓冲，不再有旧数据被挤出的上限陷阱。
- **日志路径策略收敛为「仅 check」**：`check` 无条件给路径（含空输出分支）；exec 正常/超时、notifier 完成/周期、wait、communicate、list 均不给路径。超长提示改指 `communicate read_output 从左读`——不再需要路径也能读全文，上批「路径仅超长显示」的方案随之废弃。
- **未换行残段以普通行展示（7 工具）**：check / wait / exec 正常 / exec 超时 / notifier 完成 / 周期 / read_output 在输出段末尾显示未换行残段的普通行（无标签、克隆+加 `\n`+清洗），空输出早退分支也拼；最多 160 字符、不计入 `max_output_chars`。`sanitizer.feed()` 对中间悬空 `\r` 源头折叠防进度条残段累积；末尾 `\r` 保留给下个 chunk 拼 `\n`（CRLF 跨 chunk 不丢行）。
- **日志写失败不再静默**：`_log_lost` 暴露给 check / read_output，显示「日志落盘失败，内容可能缺失」；告警文案由「仅存环形缓冲」改为「不可恢复」。
- **`read_output` 回显加开头定位行**：格式改为 `[日志共 N 字符（含末端可变段 P 字符），当前正在阅读 X -> Y 区间]`（P=0 不显示括号，括号=给 AI 的「末尾不稳」提示）；**有内容时**上下两条 `————————` 包裹，**空切片只写「（无内容）」、不画分隔线**；去掉末尾「未读完，续读传 read_offset=Y」提示。
- **内存日志切片模型（用户重新梳理定稿）**：内存日志 = 真实落盘日志 + 净化后可变段（调用时临时拼出、结束即丢；半行在程序结束前不落盘）；`N`/`X`/`Y` 都是内存日志的字符偏移，`X = min(read_offset, N)`、`Y = min(X + read_size, N)`（越界截断到 N->N，不报错）；**输出内容 = 内存日志 `[X,Y)` 切片**，可变段只在落在区间内时显示（可部分切片），空切片写「（无内容）」。半行落盘后占正文原位，按原 Y 续读不重不漏。
- **超长可变段不再截 160（复审发现）**：`read_output` 的可续读内容不做 160 行截断（仍受 `read_size` 上限），N/X/Y 与显示一致；此前从 `pending_line()` 照搬的 160 截断会让半行落盘后按回显 Y 续读跳过被截部分（静默丢字）。check / wait 等工具的残段展示仍保留 160 截断。
- **schema 与代码注释显式脱钩**：`schemas.py` 是 LLM 可见契约唯一来源，`tools_schema.json` 保留为可读快照供人工核查；`show_tool_schema.py` 移除 `--check` 漂移守门（含 meta.tools 逐字同源校验），只留无参数生成。6 个工具 docstring 改为「一句话用途 + 每参数一行极短注释」，不再复述 schema；`plugin.json meta.tools` 6 条改为独立的 UI 一句话短文案。改 schema 后仍需重生成快照，但不再有工具强制校验副本一致。
- **`group` 支持 `send_sigkill`、默认改为 True**：`communicate` 把 `group` 传进 `mp.kill(group=...)`；`kill()` 新增 `group=False` 分支（POSIX `os.kill(pid, SIGKILL)` / Windows `proc.kill()`，只杀主进程、会留孤儿），默认 True 保持整组/整树。`send_sigint` 默认值同改 True（POSIX 从只中断主进程变整组；Windows 本来就整组无变化）。`send_sigkill` 的 `status != "running"` 短路按作者裁决保留不动。`tools_schema.json` 由作者手工同步（该子步骤未再动快照）。
- **`read_size` 上限 65536 → 10000（契约反向同步）**：作者手改 `tools_schema.json` 将上限写为 10000，本批把该快照**反向同步**回 `schemas.py`（一次性反转方向，之后仍以 `schemas.py` 为唯一来源），并把 `communicate` 实际 clamp 同步改为 10000；docstring 上限同步。该子步骤未再改快照文件；快照由作者手工同步时更新。本批改名/参数类子步骤已重生成快照，仅 `group`/`read_size` 两步为手工同步。
- **wait 多进程聚合改用统一分隔线**：多个进程的结果块之间改用与通知聚合相同的 `────────────────────────`（前后各一空行）；抽取 `utils.AGG_SEPARATOR` 常量供 `notifier._join_notice_text` 与 `wait` 共用，避免两处字面量漂移。首行 header 到第一块之间仍是空行、不加分隔线。
- **`read_output` 大日志改无状态流式索引读**：`manager.read_log_from` 每次调用流式扫描一遍日志、只保留稀疏检查点（每 65536 字符一条「字符序号 → 字节偏移」，不驻留全文），再 `seek` 到目标处读所需区间；`(text, next_offset, total_chars)` 返回契约与字符偏移口径不变。32MB 日志实测每次读约 60ms（原全文读约 24ms）、峰值内存 <1MB（原 128MB）、输出与全文切片逐字一致；无跨调用状态，进程重启无需重建。
- **`read_output` 参数校验 + `check` 内容模型**：`read_size` 非正数（0 / 负数）显式报错，不再静默夹成 1；超限（>10000）在定位行注明「read_size 因超限已截断到 10000」。`check` 的输出内容改为「落盘正文 + 未换行残段」拼成的内存日志末尾 N 字符，残段不再单独一行展示；stdout 分隔线与头部元数据不变，正文与残段都为空才显示「（暂无输出）」。
- **残段并入正文扩展到全部输出工具（check / wait / exec / 完成与周期通知）**：上述五处由「落盘正文 + 末尾单独一行残段」改为与 check 相同的内存日志模型——`get_mem_log_tail_chars` 拼出正文+残段再截末尾 N 字符，残段不再单独一行、不再有「（暂无输出）下挂变尾」的割裂输出；各工具原有占位文案（「无输出」/「暂无输出」）与 stdout 分隔线保持不变。**`max_output_chars=0`（只看状态）语义收紧**：check 与 wait 的 0 分支不再单独显示残段，纯元数据、正文与残段都不输出。残段随内存日志受 `max_output_chars` 截尾、不再单独做 160 字符截断与控制符转义（与 check 现状一致）；`read_output` 的可续读内容仍不截 160。上文「未换行残段以普通行展示（7 工具）」条目所述残段单独一行展示已被本条覆盖（仅 `read_output` 的切片内可变段仍保留）。复审加固：`get_mem_log_tail_chars(max_chars<=0)` 显式返回空串（避免 `mem[-0:]` 退化全文的静默陷阱，六个调用点虽已规避 0 但作为公共方法补防御），并补直接边界测试（空正文+残段、截尾、0/负数、悬空 `\r`）。




## [0.8.0] - 2026-12-05

> 本次三大变更：**exec 前台超时转后台（破坏性）**、**自动刷新从盲轮询改为通知事件驱动（行为变更）**、SDK 注册面迁移（换皮不换骨）。另含 Linux 杀组 P0 修复与 detach 返回文案精简。

### Changed（行为变更）

- **日志路径改为仅超长时显示 + 「日志文件」简写为「日志」**：括号提示文案由 `（日志文件共 N 字符…请用 read 工具读取日志文件）` 精简为 `（日志共 N 字符…请用 read 工具读取日志）`；日志路径不再无条件输出，改为与括号提示同一判断（`total > 显示字数`）才显示——`check`（原先无条件）、`exec` 正常结束（原先无路径，现条件显示）、`exec` 超时（原先无条件，且「日志文件：」改「日志：」）、notifier 完成通知（原先无条件）均如此；exec 后台启动分支移除路径行，wait / notifier 周期 / communicate / list 本就无路径、保持。`chars=0` 或无输出时不显示路径。目的=减少路径反复出现占用的上下文 token，超长需读全文时仍保留路径锚点。测试同步：短输出断言无路径、超长断言有路径，新增 notifier 完成通知条件显示专测。

- **自动刷新改为通知事件驱动**：前端不再每 3s 盲猜状态 + runKey 去重（全局 `last_run_at` 跨会话漂移致重复刷/丢补刷），改为读宿主非消费气泡端点、按 `[进程通知]` 固定前缀与尾行 `chat_id=<真 UUID>` 识别本插件通知，再做 T1/T2 双次检查（前端 loading 态 + 官方 `GET /api/chats/{id}/status`）决定是否 reload；3s AbortController 超时略过、`reloadTriggered` 单次闸，无流程级互斥。气泡只改 UI 文本，唤醒 prompt 全文不变；chat_id 反查失败写 `unknown` + WARNING、不降级 session_id。
- **detach 返回文案精简**：成功消息只留「分离进程 … 已启动（pid=…）+ 命令」两行，移除「不受本插件托管 / 无管道无日志 / 管理请自理」等保护说明句。
- **输出末尾统一为字符截断（发版后未提交改动，破坏性 API 变更）**：`check` / `wait` 移除 `tail_lines` 参数，统一改为 `max_output_chars`（默认 4096，0=不看输出）；exec 正常分支与超时分支、notifier 完成/周期通知也统一取日志末尾 4096 字符。彻底移除 `read_log_tail` 的行内 `<<<TRUNCATED>>>` 标记（超长日志行不再半截显示）；日志段分隔线统一为 `————stdout/stderr————`（纯符号、无中文）；日志超长时在分隔线**上方**单独一行提示 `（日志文件共 N 字符，以下只输出末尾 M 字符，若要读取更早的数据，请用 read 工具读取日志文件）`，未超长不显示。内部 `read_log_tail`（按行）保留供既有用途，`get_log_tail_chars` 为新统一入口。schema 三件套同步。
- **exec 前台超时文案重排（发版后未提交改动；截断提示文案随后被上方「输出末尾统一为字符截断」条替换，本条保留为当时状态）**：首行改极简 `进程 #N「name」 前台等待 N 秒超时 → 后台继续运行`（去掉 pid/status 括号）；元信息区改为 `日志文件：...` + `可以 wait 等待、communicate 管理、notice 挂完成通知` 简称引导行；超字数时**真正倒取输出末尾 N 字**（原先取开头再截断，与「以下为输出末尾」标题矛盾），截断提示 `（输出只显示末尾 N 字，完整内容见日志文件）` 只在触发时出现于分隔线之前，输出段不再有 `<<<TRUNCATED>>>` 标记。测试同步：旧弱断言改精确钉首行/引导行，新增倒取末尾专测。

### Removed（2026-12-05）
- **`GET /api/process-tools/chat-status` 端点退役移除**：QwenPaw 官方已有 `GET /api/chats/{chat_id}/status`（`task_tracker.get_status` 直接返回 running/idle，精确到 chat、轻量），自造端点的 `run_at` 是 workspace 全局 `last_run_at`（跨会话漂移坑、无效刷新根因），不再需要。删除 `web_api.py:chat_probe` + `/chat-status` 路由 + `tests/test_web_api.py`，前端 `probe()` 改指向官方端点。详见知识库《QwenPaw源码聊天系统架构.md》第十一节。
- **临时 `POST /bubble-probe` 端点 + 前端上报清理**：前端改为直接读宿主非消费气泡端点（`GET /console/push-messages`）驱动 T1/T2 自动刷新，无需插件中转上报。删后端端点 + 前端上报 fetch + X-Probe 头 + 装机日志 `bubble_probe.log`；dist 临时 zip/安装日志清掉（仅留 0.6.9/0.7.1/0.7.2 三个正式包）。`tests/test_messenger.py` 路由断言同步为只挂 wake-channel。注：上一条里「气泡探针保留、自动刷新仍关闭」为当时状态，现已更新为「事件驱动 reload 启用、中转端点移除」。

### Added（v0.8.0 前置，2026-12-05）
- **exec 前台超时自动转后台**：`background=False` 的 `exec` 超时不再杀进程，改为返回 success 文案「已转入后台继续运行」（含 #N/pid/status/日志/后续操作提示），进程留在后台。`schemas.py`/`tools_schema.json`/`plugin.json meta.tools`/docstring 文案同步为「超时不杀、转后台」。
  ⚠️ **破坏性变更**：依赖「超时自动杀进程」的调用方需改显式 `process_tools_communicate(send_sigkill)` 或 `kill()`；不加 `timeout_action` 兼容开关（作者裁决）。
- **Linux 杀组 P0 修复**：`ManagedProcess` spawn 时缓存 pgid（`start_new_session=True` → pgid==pid），`kill()` / `_emergency_stop()` / `signal_interrupt(group=True)` 三处改用缓存值，不再运行时 `getpgid(pid)`（主进程被 `wait()` 回收后必抛 ESRCH、旧代码静默 pass 导致孙进程残留）；`ProcessLookupError` 显式回报、`OSError` 仍 `proc.kill()` 兜底。`communicate(send_sigkill)` 非 running 短路按裁决保留；P1 `/proc` 扫描与 cgroup 不做（setsid 逃逸允许它）。


SDK 注册面迁移（换皮不换骨）：6 工具改走 `PluginContext.register_tool(ToolSpec)`，
内部 manager/notifier/tools 实现零改动。

### Changed
- `plugin.json` 加 `sdk: {version: "1.0.0", capabilities: ["tools"]}`；
  `qwenpaw_version` 放宽为 `2.3.0 ~ 2.99.0`。
- `plugin.py` 改 SDK 入口：ToolSpec + 固化 schema + `_wrap` 注入 SDK
  ToolContext（`utils._CALL_CTX`），结果工厂由 agentscope ToolChunk 改
  `qwenpaw.plugins.tools.ToolResult`。HTTP router / 启动清理仍走
  `context._api`；退出清理按作者 2026-12-05 拍板迁到 `api.effect`
  （消除 `register_shutdown_hook` 的 DeprecationWarning）。
  ⚠️ **语义变更**：effect teardown 在应用退出**与插件卸载/热重载**时都会
  执行，都会在那一刻杀掉在跑的托管进程；安装务必走 detach，避免当前
  工具调用被连坐。
- 弃用 API 全仓核对：只有 `register_shutdown_hook`（已迁离）和
  `register_uninstall_hook`（本插件未用）两个；startup hook / HTTP
  router / register_tool 均未弃用。
### Fixed（子 agent 对抗复审）
- **新 `.cnt` 回收原本是死代码**：旧 startup hook priority=90 早于宿主 `sdk:activate`(100)，执行时 `storage` 尚未注入，`cleanup_stale_storage_counters()` 被 `storage is None` 短路。已挪进 `_activate()`（storage 注入之后）执行。
- **空 workspaces 误删**：扫不到工作区时 live 集合为空，差集会把所有 `.cnt`/旧日志当死会话删除；新旧两个 cleanup 均改为 fail-closed（`workspaces` 为空直接返回）。
- `_alloc_id` 改为无条件与日志最大编号取 max，防止计数器被清/回退后 #N 复用导致日志混排。
- `meta.tools` 描述同步为 `schemas.py` 的正式描述，`show_tool_schema.py --check` 一并校验该层漂移。
- 截断提示测试改用独立常量（原期望值由被测表达式反推，属自证测试）；补 CRLF / 无尾换行的行数用例、ToolContext 注入用例、`api.effect` 卸载杀进程用例。
- `get_log_text()` 统一按**字符**口径裁头尾与统计省略量（旧版字节数判断 + 字符读取，大中文日志会 head/tail 重叠、omitted 为负）；补大中文日志回归用例。
- 清掉不可达的重复 `return "utf-8"` 与过期 ToolChunk 文档串（运行期已无 ToolChunk 依赖）。crc32 token 碰撞风险按作者裁决不动。






- 新增 `schemas.py` 作为工具 schema 唯一正式来源；`show_tool_schema.py`
  改为快照导出 + `--check` 漂移校验；`tools_schema.json` 重生成。
- 进程序号（仅此一类轻量状态）迁到 PluginStorage：每会话一个
  `counters/<session_token>.cnt`（纯 ASCII 数字，原子写）；旧 `.cnt` 文件
  继续双写兼容，日志/日志清理/目录扫描仍走原路径。无 SDK 上下文时
  自动回落旧路径。
- 启动清理新增 `cleanup_stale_storage_counters()`：与旧路径同一套判活（chats.json 条目 ∧ 真实会话文件 + 600s 宽限期）清理 PluginStorage 里的 `counters/*.cnt`；任一工作区 chats.json 不可读则整体跳过，绝不误删。补 2 条测试（活会话保留 / 不可读跳过）。


- exec 前台超长输出提示补续读锚点：`（输出超出 N 字符，超出部分截断；如需更多可从完整日志第 X 行开始读取，共 Y 行。完整日志路径：Z）`。X = 被截断的那一行（含半行，从 1 计），Y 按真实日志文件流式统计——不用 `get_log_text()` 的省略版，避免大日志中间省略标记导致行数失真。

### Added
- `tests/test_sdk_migration.py`：TestHost load→6 工具注册→call_tool→
  额外键 `ToolInputError`；序号按会话独立写、重启续号、旧 `.cnt` 回退。


本文件遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 与语义化版本。

## [0.7.2] - 2026-11-21

exec 前台超时返回的**插件文本与程序输出混杂**修复：建议文案从消息末尾
挪回元信息区，「输出末尾 20 行：」升级为分隔线。

### Fixed
- **超时建议文案不再混进程序输出**：旧版把「如果是长时间任务，可加大
  timeout 或改用 background=True 后台运行；完整日志：…」作为三段式
  `format_error` 的建议段拼接，永远落在整条消息末尾——恰好是程序输出
  tail 之后，被误读为程序 stdout。现并入元信息区（超时说明之后、乱码
  提示之前），输出段只放程序输出。

### Changed
- **超时分支输出段改用分隔线**：`输出末尾 20 行：` →
  `————以下为输出末尾————`（与 check/wait 同款融合式分隔线）；
  空输出仍走 `（无输出）` 占位不加分隔线（与前台正常路径对齐）。
  生效范围仅 exec 前台超时分支；其余路径本就合规。

## [0.7.1] - 2026-11-21

`process_tools_exec` 新增 `patch_win_py_utf8` 开关：跑 Python 时一键走 UTF-8，
默认维持原有本机编码行为。`encoding="local"` 移除（与 `auto` 同义）。

> 演进说明：0.7.0 曾把默认编码改成 utf-8 并对所有子进程打补丁，实机矩阵
> 显示副作用大于收益（GBK 文本/`.bat` 被毁、`open()` 默认编码变化、
> 控制台码页被动漂移、`param()` 块失效）。0.7.1 收敛为「默认老行为 +
> 显式开关」，0.7.0 的设计未对外发布。

### Changed
- **`encoding` 默认值恢复 `auto`**：Windows 取控制台输出码页
  （`GetConsoleOutputCP`，中文系统 936→gbk），POSIX 取 locale——即 0.6.x
  的老行为。显式 codec 仍按 `codecs.lookup` 校验取规范名。
- **移除 `encoding="local"`**：与 `auto` 完全同义，留两个只会混乱；
  显式传会报错并提示「省略该参数即可」。

### Added
- **`patch_win_py_utf8: bool = False`**：仅 Windows 有效，其他系统忽略；
  跑 Python 程序时推荐启用。为 true 时：
  - 子进程 env 补 **`PYTHONUTF8=1`**（只补不盖，用户显式值优先；
    不改宿主 `os.environ`；detach 同样注入）；
  - PowerShell 壳把 **`[Console]::OutputEncoding` / `InputEncoding` /
    `$OutputEncoding` 钉成 UTF-8**（挂在命令前，静默失败）；
  - 工具侧**强制按 utf-8 解码并忽略 `encoding` 参数**，返回信息注明
    `(patch_win_py_utf8=true：已强制 UTF-8，encoding 参数被忽略)`。
- **`shell="cmd"` 新增（仅 Windows）**：显式走 `cmd.exe /c`，cmd 内建命令
  （`echo`/`dir`/`set`）与 `%VAR%` 展开原样可用，引号开头的 exe 路径直接写、
  不需要 `&` 调用符。POSIX 上显式传 `cmd` 会报错引导改 `auto`（不静默换壳）。
  实现要点：cmd 的 `/c` 有「命令以引号开头且引号多于两个 → 剥掉首尾各一个」
  的旧规则，argv 形式还会被 `list2cmdline` 插 `\"` 转义，故 cmd 走原始命令行
  （`COMSPEC /c "<命令>"`，外层引号被剥离后正好还原用户原文）。
- **乱码条件提示（仅 Windows）**：输出含 U+FFFD 时，在**元信息区**（编码行之后、
  `————以下为…————` 分隔线之前；超时分支在「输出末尾 20 行」之前）追加一行
  `（疑似发现乱码：若是 Python 程序，推荐使用参数 patch_win_py_utf8=true）`；
  覆盖 exec 前台（含截断/超时）、check、read_stdout。正常输出零噪声；非
  Windows 平台**不弹**——提示指向的参数在那边不存在，给了也没用。

### Removed
- **`chcp 65001` 前缀**：PowerShell 设置 `[Console]::OutputEncoding` 本身就会
  调 `SetConsoleOutputCP`，chcp 冗余（多一个进程、多一次码页写入）；Python
  的管道输出由 `PYTHONUTF8` 决定，与码页无关。副作用随之收敛：不开开关时
  完全不碰控制台码页。

### Fixed

- **pwsh 壳下「引号开头的路径命令」`ParserError`**：`"C:\Program Files\x.exe" -a`
  被 PowerShell 当成「字符串表达式 + 意外标记」直接报错（`表达式或语句中存在
  意外的标记`）。现在自动补 `&` 调用运算符（`& "..." -a`）。判定收紧为
  **引号里像程序路径**（含 `\` 或 `/`，或以 `.exe/.bat/.cmd/.com/.ps1/.py/.sh`
  结尾）**且后面还跟参数**：字符串表达式（`'A'+'B'`、`"abc" -eq "x"`、
  `"abc"[0]`、`.Length`）、纯字面量、管道/重定向/注释一律原样；仅
  `pwsh`/`powershell` 生效，cmd/bash 壳不受影响。**只补命令开头那一条语句**
  （多语句用 `;`/换行拼接时后面的引号路径不改写，需拆成多次调用或 `no_shell`）。
- **`command` 传 argv 列表却漏了 `no_shell=True`**：通道会把列表 JSON 字符串化
  （`'["echo","x"]'`），旧版直接喂给 shell，报的是 `“[”后缺少类型名称` 这类
  指向命令本身的语法错。现在识别为 JSON 数组并直接报「传 argv 列表需同时设
  `no_shell=True`」。
- **`write_stdin` 有损写入不再静默**：目标 codec 表示不了的字符会被
  `errors="replace"` 换成 `?`，旧版照样回报「写入 N 字符」。现在写入前数一次，
  有损时回执末尾注明「注意：N 个字符无法用 <codec> 编码，已替换为 ?」。
- **`no_shell` 找不到程序时点出是哪个 exe**：旧版只有裸 `[WinError 2]
  系统找不到指定的文件`（传内建命令如 `echo` 时极易误判成路径/权限问题）；
  现在从异常链里取出 `FileNotFoundError` 并报「找不到可执行文件「<argv[0]>」」。
- **Windows 上 `bash` 落到 WSL 启动器时给出警告**：本机无 Git Bash 时
  `shutil.which("bash")` 解析到 `System32\bash.exe`（WSL 启动器），实测它会把
  `$变量` 与引号提前吞掉（`X=42; echo "VAR-$X"` → `VAR-`，exit=0，静默错果）。
  现在返回头会显式标注该风险并建议改用 `no_shell` / `pwsh` / `cmd`。
- **`send_sigint` 谎称已终止**：Windows 下 CTRL_BREAK 对 shell 包装的命令
  （`pwsh -Command` / `cmd /c`）常收不到——实测 `pwsh → cmd → ping` 三层连发两次
  仍 `running`，旧文案却称「进程以 0xC000013A 被 OS 终止」。现在发送后等 1 秒
  实测，返回里明写「实测：1 秒内已结束 / 1 秒后仍在运行（需要终止请用
  `send_sigkill`）」。

### Known trade-offs
- 开关打开时 `PYTHONUTF8=1` 连带把子进程 `open()` 默认编码改成 utf-8：
  写文件变 UTF-8、读 GBK 文件会 `UnicodeDecodeError`。要保留旧行为可传
  `env={"PYTHONUTF8": "0"}`。
- 不开关时 3.13 Python 子进程仍按本机 locale 输出 GBK，而 `auto` 解成什么
  取决于控制台码页（本机曾被漂到 65001）——这是老行为的固有随机性，
  乱码条件提示是兜底。

### Tests
- `tests/test_exec_params.py` encoding 段：默认 auto 标注 / 显式 codec /
  `local` 拒绝 / 未知 codec / 开关强制 utf-8 且标注忽略 / 开关端到端
  中文+emoji / 默认不走补丁 / 乱码提示出现与静默 / `_auto_codec` 钉码页。
- `tests/test_windows_utf8.py` 重写：参数默认值（auto + False）、前缀只钉
  PS 且不含 chcp、cmd/其他壳空前缀、`PYTHONUTF8` 注入与用户优先、
  子进程 `utf8_mode` 开关对照、POSIX 忽略开关。
- `tests/test_ps_quote_fix.py` 18 用例：需补 `&` 的形态（双/单引号、带缩进、
  `2>&1`、反引号与双写引号转义）、原样返回的形态（纯字面量、管道、字符串
  运算符、重定向、注释、未闭合引号、普通命令、非 PS 壳、空命令），以及两条
  接线用例（exec 真跑引号路径命令成功、字符串管道不被改写）。


## [0.6.9] - 2026-11-15

`process_tools_list` 显示运行中进程的通知注册状态。

### Added
- **通知注册标记**：运行中进程已注册通知时，状态方括号内带 🔔 标记
  （`[running 🔔周期900s+完成通知]` / `[running 🔔完成通知]`），插在
  状态之后、exit code 之前——不出现在命令之后。周期注册时周期间隔
  与完成通知**都显示**（作者定稿）；仅完成通知注册只显示完成。
- **显示语义**：仅 `running` 进程显示——已结束进程的注册记录在完成
  通知发出后仍残留于 `_notices`（`completion_sent` 只置位不弹出），
  list 侧按状态过滤；`cancel` 后注册记录已弹出，`get` 返回 None
  天然不显示。header 不加通知计数（作者定稿）。
- **`summary_line(state_tag="")`**：`ManagedProcess` 摘要行新增可选
  状态段标记参数（tag 为空时输出与旧版逐字节一致）；manager 层不
  import notifier，通知查询在 list 工具层完成（分层不破坏）。
- **测试**：新增 `tests/test_list_notice_tag.py` 7 用例（完成标记 /
  周期+完成双标记 / cancel 后消失 / 已结束不显示 / 未注册无标记 /
  多进程混合注册状态 / 空 tag 恒等断言）。全量 **210 passed +
  3 skipped**（旧集合中 1 条 importorskip 环境守卫本机环境变化从
  skip 转 passed，总数守恒，与本次改动无关）。

### Reviewed（2026-11-15 三路无上下文对抗复审 A/B/C）
- **修复 mock 休眠地雷（C-1，中）**：`_silent_deliver` 补 `self`
  首参——挂到 Notifier 类属性后实例调用会绑定 self，缺参则 exit
  listener 真实运行时 TypeError（对齐 test_notice_cancel.py 惯例）。
- **修复 `tools_schema.json` 未重生成（B-1，中）**：该文件是
  `show_tool_schema.py` 生成产物（git 跟踪、历史惯例每版同步），
  已按最终 docstring 重新生成。
- **docstring 补全（B-3）**：明说周期注册时完成通知一并显示。
- **断言增强（C-2）**：标记位置由存在性断言改为 `index("[running")
  < index("$")` 位置断言。
- **`set_notice` docstring 标注（A-1）**：经此登记带 interval 的
  记录会显示周期标记但无实际周期任务（死路径，防未来恢复功能踩坑）。
- **复审确认不修**：负数 interval 未拦截（既有行为，范围外）；notice
  回执「进度通知」与 list 标记「周期Ns」措辞差异（语义已验证无矛盾）。

### Scaled（2026-11-16 docstring 精简）
- **6 工具 docstring 全精简**：exec 350→120 / check 90→50 / wait 150→70 /
  communicate 250→100 / list 200→70 字（notice 已精简不动）。砍掉内部实现
  （session 隔离、shell 回落顺序、环形缓冲容量、Windows 0xC000013A 细节、
  工具关联列表），保留核心行为 + 输出格式 + 参数语义。
- **子 agent 盲测验证**：清晰请求（7 步逐步指引）+ 模糊请求（"帮我跑一个
  命令，跑完告诉我输出了什么"）均零试错通过——精简未丢必要信息，运行时
  输出自解释承接细节。
- **作用域定稿**：check / wait 不显示通知标记（作者 2026-11-15 拍板：
  🔔 标记只属于 list 的列表视图）。


## [0.6.8] - 2026-10-17

`process_tools_exec` 的 cwd 语义对齐内核 `get_tool_base_dir`。

### Changed
- **cwd 默认值（空串）**：`get_workspace_dir()` → `get_tool_base_dir()`
  （utils 新增同名包装，透传内核 `qwenpaw.config.context.get_tool_base_dir`：
  effective project dir → workspace dir → 全局 WORKING_DIR；内核导入失败
  回落 `get_workspace_dir()`）。会话配置了 project dir 时默认目录跟随之。
- **相对路径修 bug**：旧实现 `os.path.abspath` 实际相对**宿主进程启动
  目录**（与文档"相对于 workspace"不符）；新实现对齐内核
  `execute_shell_command`——挂第一个项目目录（`get_all_project_dir_paths`
  的 roots[0]），无项目目录配置挂 base dir，绝不用宿主 cwd 拼相对路径。
- **绝对路径**：expanduser 后 `Path.resolve()`（对齐内核，替代
  normpath+abspath）。
- **resolve 防卡事件循环**：`Path.resolve()` 真实走文件系统（断连网络
  盘/映射盘符可阻塞数十秒），exec 里丢 `asyncio.to_thread`（内核
  `run_sync_io` 同款处理）。
- **内部状态不动**：`get_data_dir`（counters/logs）与 `workspaces_root`
  （stale 清理）继续用 `get_workspace_dir()`——插件数据不落用户项目
  目录、不随 project dir 漂移（内核规约：internal subsystems 禁用
  get_tool_base_dir）。
- 文档同步：tools_schema.json / exec docstring 的 cwd 描述更新；
  plugin.json qwenpaw_version 范围 min 2.2.0 / max 2.9.0。

### Tests
- 新增 11 项：resolve_cwd 钉死 8 项（空串/挂项目目录/回落 base/无
  base 返回空/绝对路径/expanduser/内核不可用回落/内核透传）+ exec
  E2E 3 项（相对 cwd 子进程真实工作目录命中、空串回落 base、坏相对
  cwd 报错）。全量 202 passed + 4 skipped。

## [0.6.7] - 2026-10-16

输出分隔线家族统一（check / wait / communicate read_stdout）。

### Changed
- **融合式分隔线**：原"输出末尾："文字标签升级为分隔线行
  `————以下为输出末尾————`（check、wait 多进程逐段各一条，与
  **notifier 完成通知/周期通知文本**同款；空输出仍走占位不加——
  周期通知顺带对齐为「占位行独立、不套标签」）；read_stdout 标签
  升级为 `————以下为净化输出 [start,next) 共 N 字节————`——偏移
  量/字节数/滑出提示等元信息保留在分隔线行内，一行两用不增行数。
- 与 0.6.6 exec 前台返回的分隔线构成家族统一视觉语言。notifier
  两处由零上下文复审抓漏（通知链路独立，盘点时漏列）后补齐。

## [0.6.6] - 2026-10-16

`process_tools_exec` 前台返回新增输出分隔线。

### Changed
- **输出分隔线**：前台返回的元信息段（exit/命令/shell/encoding）与
  程序输出之间插入 `————以下为stdout/stderr输出————`，明确划界——
  程序输出是任意内容，分隔线让阅读者一眼分清「插件说的」与「程序
  说的」。生效范围：前台正常结束 + 前台超长截断（截断提示留在分隔
  线上方，`<<<TRUNCATED>>>` 仍在输出末尾）；空输出走 `（无输出）`
  占位不加分隔线；后台启动返回与前台超时路径不加（前者无输出段，
  后者已有「输出末尾 20 行：」引导）。

## [0.6.5] - 2026-10-16

`process_tools_notice` 新增 `cancel` 参数：取消注册并撤回待发通知。

### Added
- **cancel 参数**：`process_tools_notice(process_id, cancel=True)` 解除
  已注册通知（停周期任务、exit 不再推送完成通知），并**撤回聚合缓存
  中等待发送的该进程通知**——进程刚结束、完成通知尚在 3s 聚合窗口
  内时同样可撤回（本需求核心场景）。取消模式按有无注册记录三态归
  档报告：已取消 / 无注册 / 不存在（撤回条数不进报告——作者定稿：
  知道取消成功即可），部分成功语义同注册模式；`cancel=True` 时
  `interval_seconds` 静默忽略。
- **`Notifier.cancel(key, num)`**：同步原子段（弹注册 + 停周期 + 置
  `cancelled` 标志 + 清扫聚合队列中本 notice 的待发条目），返回撤回
  条数（-1 = 无注册）。

### Changed
- **聚合器 swap-and-clear 化**（无锁设计，与作者共同推演定稿）：累积
  器条目从预渲染文本改为 `PendingNotice` 对象（注册引用 + 延迟渲染
  上下文），**投递前一刻才渲染文本**（完成通知内容冻结一致，周期通
  知时间戳取投递时刻更新鲜）。flusher 窗口到点**原子拿走全部累积并
  清空队列**（拿走即消费，ok/fail 无删除操作）→ 渲染时过滤已取消条
  目 → busy 则渲染存活条目放回队首（保持顺序）。交错安全由"三道
  闸"保证（cancelled 短路 / cancel 清扫 / 渲染前过滤），cancel 全程
  无 await 点与 flusher 天然互斥，无锁、零阻塞。
- **异常语义变更**：flusher 投递异常时批次随拿走丢弃（旧版保留在累
  积器）——与"fail 不重试"同哲学，杜绝毒丸批次反复炸 flusher。
- **`read_log_tail` 修 TOCTOU**：`isfile` 过后 `getsize`/`open` 之间
  文件被并发删除/锁定时与"不存在"同语义返回空列表（渲染链路从此
  真正不可失败，免去 per-item try 防御层）。
- **工具描述前置投递时机**（实测反馈：零上下文 agent 两次把「自动送
  达」脑补成即时投出，用连续 sleep 等气泡导致验证误判）：docstring
  第一段以 ⚠️ 行前置「通知仅在会话空闲（agent 停手、回合结束）时投
  出」一句；误导句「系统会自动把通知发到用户侧」删除；验证技巧与撤
  回窗口细节不进描述（作者定稿：⚠️ 一句足够，细节留项目记忆）；短
  描述（plugin.py / meta.tools，仅 UI 可见）同步一句话钩子。
  **结构教训**：schema description 只取 docstring 第一段
  （`split('\n\n')[0]`）——多段 Markdown 改写会把要点全部截丢，关
  键信息必须压进第一段内用 `\n` 分行（实测 178 字符三行全可见）。
- notice 工具 description（plugin.py / plugin.json meta.tools）同步
  cancel 能力。

## [0.6.4] - 2026-10-16

工具类别分组 + 插件更名与描述焕新。

### Added
- **工具类别分组**：plugin.json 的 6 条 `meta.tools`（exec/list/check/
  wait/communicate/notice）逐条声明 `"category": "runtime"`，与
  file-tools v1.8.2 同款做法。category 由 `GET /tools` 端点实时从
  PluginRegistry 缓存的 manifest 读取（不进 agent.json 快照），
  **存量 agent 无需直改 agent.json，重启 QwenPaw 生效**。前端只认
  6 个预定义组，进程管理归 `runtime`（运行与自动化）。

### Changed
- **插件更名**：「QwenPaw 增强多进程管理插件」→「QwenPaw增强多进程
  工具」（去空格定稿；plugin.json / README / AGENTS 同步；CHANGELOG
  0.1.0 历史更名记录原文保留）。
- **description 焕新**：能力列举改为动宾对齐（后台/前台启动、状态与
  日志查看、等待结束、stdin/stdout 交互、中断与强杀进程树、通知自动
  唤醒），去掉"（wait）"孤立英文括号，"交流能力"→"交互能力"，
  "no_shell 直启"→"no_shell 原生直启"；前端伴生句去"全程直播"
  行话（"后端活动 × 前端静止"→"agent 忙碌而页面静止"），改为
  "后台任务唤醒后的处理回复实时可见，无需手动刷新"，README 同款
  表述同步；信息面不变（六能力 + 会话隔离编号 + exec 增强参数 +
  前端伴生）。



## [0.6.3] - 2026-10-15

命令/name 控制字符转义显示 + 截断标记统一为大写三箭头。

### Changed
- **命令控制字符转义显示**：utils 新增 `escape_ctrl`（`\n \r \t \b \f`
  命名转义，其余 C0/DEL/C1 控制字符 `\xNN`，非 ASCII 原样保留）。
  命令回显的所有展示点包一层
  `escape_ctrl(truncate_line(...))`（先截断后转义——控制字符是单
  字符，截断点不会劈开转义序列，不出现悬空反斜杠）：exec 三分支
  （detach/后台/前台）的"命令："行、check 结果、wait 结果块、
  完成/周期通知文本、list 摘要（原 `replace("\n", " ")` 与 wait
  原 `replace(chr(10), " ")` 均换同款转义，换行显示为 `\n`
  而非空格）。存储原串 `mp.command` 不动，spawn 仍用原文。
- **name 标签字段同款处理**：`name` 的全部 10 处展示点（exec
  3 处含 detach 裸参数、check、wait 2 处、notice、notifier 2 处、
  list 摘要）均包 `escape_ctrl`；存储原串 `mp.name` 不动，
  summary_line 先截原串 40 再转义（与命令同款模式）。
- **截断标记统一为 `<<<TRUNCATED>>>`**：`truncate_line` /
  `make_result` / `summary_line` / exec 前台截断分支共 4 处
  （对齐 QwenPaw 框架自身截断标记风格）。

### Fixed
- **零上下文子 agent 双盲复审抓出两处遗漏**：wait.py 展示点漏改
  （仍用旧"换行→空格"，`\r` 等控制字符裸出）；`summary_line`
  先转义后截断反序（窄边界截断点出悬空反斜杠）——均已修复并补
  回归测试。

### Tests
- 180 passed + 4 skipped（基线 170+4）：`escape_ctrl` 单测 6 个
  （命名转义 / \xNN 兜底 / 恒等 / 混合 / 新标记 ×2）；新增
  `tests/test_display_escape.py` 展示层回归 4 个（exec 后台 +
  check + wait + list 全单行转义；直接构造 mp 测通知文本；
  summary_line 截断顺序钉死；name 控制字符回归）。

### Notes
- **两轮零上下文子 agent 双盲复审**：第一轮抓出上述 Fixed 两处
  遗漏 + name 展示点只枚举到 7/10（作者全仓 grep 补齐 10 处）；
  第二轮（修复后终审）两 agent 独立 9 项 / 10 项全 PASS、独立
  实跑 180+4 一致，结论可发布。教训：用户可控字段（command、
  name）的展示点枚举必须全仓 grep，不能凭印象列。
- name 存储层既有 `.strip()[:80]` 会剥首尾空白/控制字符（人肉
  标签设计），控制字符只可能出现在 name 中间，转义契约不受影响。

## [0.6.2] - 2026-10-15

plugin.json 补 `meta.tools` 声明，修复 6 个工具在非 default agent 的 UI 工具管理页不可见。

### Fixed
- **插件工具 UI 隐身**：QwenPaw 插件工具进入 agent 配置快照
  （`agent.json` → `tools.builtin_tools`）的唯一通道是 manifest
  `meta.tools` 声明；本插件此前未声明，导致非 default agent 的
  UI 工具列表（`GET /tools` 只读配置快照）完全不显示 6 个工具。
  运行时 ToolRegistry 注入不受影响，LLM 实际可调用——「UI 隐身
  但运行时可用」的迷惑型缺陷。
- **修复**：补 `meta.tools`（6 工具逐个声明 name/description/icon，
  与 `register_tool` 参数一致；不声明 `enabled`——QwenPaw 2.2.1
  忽略该字段并硬编码 enabled=False，新条目一律禁用态，需在 UI
  手动开启）。

### Notes
- 新建 agent 自动获得 6 条禁用态条目；**存量 agent 受 QwenPaw
  `load_agent_config` 指纹缓存影响（agent.json 文件不变则配置
  对象永不重载），重启/卸载重装均无法补条目**，需直接编辑
  agent.json（文件变化即触发缓存失效）。
- 无代码改动，纯 manifest 元数据修复；6 个声明名与 `plugin.py`
  注册名双向校验一致。

## [0.6.1] - 2026-09-12

notice 批量注册 + 三段式结果消息（部分成功语义，作者拍板）。

### Added
- **notice 多进程参数**：`process_id` 接受单个编号或编号列表
  （含 JSON 数组字符串通道防御，解析复用 `parse_process_ids`）。
  **逐个独立校验（部分成功语义）**：有效编号照常注册，不存在/已
  结束的编号单独报告、不整批连坐；**有生效即 success，全失败才
  error**。`interval_seconds` 对整批共享。
- **三段式结果消息**：固定三段「已生效 → 不存在 → 已结束」按序
  拼接、空段跳过，单进程/批量/混合共用同一条生成规则（零特例），
  引导语每类最多出现一次：
  - `已生效：#1、#2（每 900s 进度通知 + 完成通知）`
  - `不存在：#42、#43（用 process_tools_list 查看全部编号）`
  - `已结束：#3「构建」completed exit=0、#4 failed exit=2（用
    process_tools_check 查看结果）`
- 批量全成功压缩为一行枚举；「新注册 vs 幂等更新」合并为
  「已生效」（重复注册本就幂等）；单进程消息同样走新格式（旧
  「进程 #N 已注册通知：…」退役，作者拍板统一）。

### Tests
- 新增 `tests/test_notice_multi.py` 14 例：单/批全成功一行格式、
  去重、JSON 防御、部分成功三种（不存在/已结束/三段齐全定序）、
  已结束段带进程名、全失败两种（全不存在/全已结束）、混合更新+
  注册、空列表与 interval 非法整批拒绝（无半注册）。
  全量 **170 passed + 4 skipped**。

## [0.6.0] - 2026-09-12

会话聚合器：同会话通知聚合为一口气投递（作者设计，全类型会话统一逻辑）。

### Added
- **通知累积器 + flusher**（`Notifier.deliver` 重构为入队语义）：
  通知进入所属会话的累积器（key = agent/user/session/channel 四元组，
  仅内存态——宿主关闭/崩溃即丢，无恢复，作者拍板）；首条通知启动
  flusher 睡 ``FLUSH_WINDOW_SECONDS``（3s）聚合后续通知；窗口到点
  会话忙 → 以窗口粒度忙等（**无上限、永不放弃**，期间新通知继续
  累积并聚合进重试批次）；空闲时取走累积全部，聚合为一条文本
  （「【进程通知聚合 ×N】」标头 + 分隔线）一口气投出。
  console = 一条聚合气泡 + 一个唤醒回合；IM = 一个信使回合（agent
  一条回复覆盖全部通知）。投递期间新到的进下一轮；队列空 flusher
  退出，新通知懒启动。
- 聚合器天然串行化同会话投递（0.5.1 gate 的上层加固）+ 消除 IM 刷屏。

### Changed
- **投递函数全部单次化**：`_try_wake`→`_wake_once`、
  `_wake_via_messenger`→`_messenger_once`（删 30s×20 内部重试循环），
  返回统一三态 `ok/busy/fail`；重试节奏单点归 flusher。
- console 气泡时序：唤醒成功才发气泡（busy 重试期间不重复刷气泡）；
  fail 时仍尽力发气泡（通知文本至少可见）。
- 真失败（fail）消费本批不重试（作者拍板）；busy 是唯一重试态。

### Tests
- 新增 `tests/test_notifier_aggregate.py` 5 例：忙等续聚（重试批次
  含新通知）、fail 消费不重试 + 懒启动、气泡只在最终投递时发、聚合
  文本形状、单条直通；`test_notifier_wake.py` 适配 0.6.0 语义
  （flusher 级断言 + 单次语义映射）。全量 155 passed + 4 skipped。

## [0.5.1] - 2026-09-12

会话门闩：修复并发完成通知丢失（作者实机 bug 报告驱动）。

### Fixed
- **多进程完成通知接近同时触发时仅一条送达，其余静默丢失**（实机
  2/2 复现：#8/#9 同刻触发只达一条；#6 先触发反而被丢）。根因：
  `workspace.stream_query` 是裸跑——**不向 task_tracker 登记**（其
  running 状态只有 console 路径 `attach_or_start` 会写），`run_wake`
  的忙检对信使自身的并发完全失明 → 同窗口多通知并发启动多个 agent
  回合跑在同一 session 上（未定义行为）→ 后到者丢失。
- **修复：`messenger` 会话级门闩**（`_SESSION_GATES`，键 =
  (agent_id, channel, user_id, session_id)）：回合开始前 locked 检查
  （同步原子，单线程事件循环无竞态）→ 撞锁返回 busy → 调用方复用
  现有 30s×20 重试排队；回合结束/失败/超时均 `finally` 释放。
  副产物：同会话通知从「轮询重试」变「gate 拒绝+重试」，409 语义
  保持不变。

### Tests
- 新增 3 例：gate 忙检短路（第一回合跑着时第二通知 busy 且不启动
  stream_query）、完成/失败后 gate 释放（finally 回归）、不同会话键
  互不阻塞。全量 149 passed + 4 skipped。

## [0.5.0] - 2026-09-12

IM 信使：非 console 频道通知从「静默丢失」到「agent 回合 + 回复送达 IM」。

### Added
- **信使路由 `messenger.py` + `POST /api/process-tools/wake-channel`**：
  非 console 会话（wecom/dingtalk/feishu/qq…）注册的通知不再静默丢失。
  端点内完成「忙检 → agent 回合（`workspace.stream_query`，cron agent
  job 同款 dict 形态）→ 回复事件经 `channel_manager.send_event` 送回
  注册频道」。回复落 session 文件（WebUI 可见）+ IM 收到（wecom 底层
  走 aibot WS `SEND_MSG` 主动推送，无需回调帧）。忙碌返回 409。
  **端点并入 web_api 既有 router**（`messenger.add_wake_route`）——
  内核约束插件 HTTP prefix 插件级唯一（registry.py:262），同插件
  第二次 register_http_router 直接 ValueError 使**整个插件加载回滚**
  （0.5.0 首次装机实机踩坑，日志锚 `Cleaning up failed plugin load`）。

### Fixed
- 插件注册失败（上述 prefix 冲突）：拆独立 router → 合并进 web_api
  的单 router；web_api 对 messenger 的 import 用 try/except 兼容
  pytest 项目根直导（notifier 同款手法）。
- **`Notifier._wake_via_messenger` / `_submit_messenger_task`**：
  非 console 投递走信使端点；409 忙碌与 console 唤醒同款 30s×20 重试；
  `X-Agent-Id` 携带注册时 agent 维度（多 agent 不串台）；
  `MESSENGER_HTTP_TIMEOUT=330s`（> 端点内 agent 回合上限 300s）。

### Changed
- **`deliver` 投递按频道分流**：console 会话维持「气泡+chat/task 唤醒」
  双投递不变；非 console 会话**不再写 console_push_store**（死信——该
  session 无网页消费），报告项由「唤醒⏭️」变为「IM唤醒✅/❌(原因)」。
- 调查实证（方法 1 预研）：`/console/chat/task` 的 payload `channel`
  字段可透传真实频道名、三元组全等命中现有会话（不造幽灵），但回复无
  频道路由——因此信使改走 stream_query + send_event 组合。

### Tests
- 新增 `tests/test_messenger.py`（8 例：req 形态保真/忙检短路/频道缺失
  短路/agent_done 语义/超时/参数校验）+ `test_notifier_wake.py` 增补
  5 例（信使 payload/header、409 映射、重试语义、失败原因透传）；全量
  145 passed + 4 skipped。

## [0.4.4] - 2026-09-12

notice 描述减负 + 固定双投递 + wait 列表引号容错。

### Changed
- **`process_tools_notice` 删除 `wake_agent` 参数（作者拍板方案 B）**：
  气泡+唤醒固定双投递（`deliver` 不再收开关，`Notice` 删 `wake_agent`
  字段）。理由：`wake_agent=False` 时 agent 自己收不到通知、行动链断
  裂，这种自由度弊大于利；注册即想被叫醒，不想被周期叫醒就别注册周期
  通知（`interval_seconds=0`）。非 console 频道跳过唤醒的守卫不变。
- **docstring 重写**（240 字 → 130 字）：首句改为作者拍板语义「若要动
  态接收后台进程状态的周期通知或结束通知，必须调用本工具注册」；新增
  「注册后无需再用 wait 等待进程结束」防 agent 注册后挂等；砍投递机制
  细节（气泡/唤醒/忙碌排队/通知内容清单）。已结束进程的报错引导维持
  只指 `check`（0.4.2 裁决）。描述减负追加（同轮作者点名）：notice 删
  「（轮询烧 token）」、wait 的 tail_lines 删「（批量收口时最省
  token）」、list 删「运行中进程超过 5 个时…不占名额」整句（并发上限
  list 运行时输出 `（运行中 N/5）` 自解释）——理由同理：潜在收益信息
  不进描述，不增加决策难度。
- **成功返回消息去掉「（wake_agent=…）」与复读句「不注册则进程结束不
  会有任何推送」**：全局语义归 docstring，单次成功消息只报注册结果。
- **exec 的 encoding 报告格式**（作者点名）：`encoding=gbk（auto=…）`
  → `encoding="gbk" (auto=…)`——codec 名带双引号、加空格、全角括号
  改半角；显式值同格式 `encoding="utf-8"`。前台/后台两分支共用
  `enc_note` 一处拼接，测试三处断言同步。auto 提示语同步细化：
  「若输出一堆 ??? 乱码」→「若输出很多 "??" 或 乱码」——避免 agent
  把乱码窄化成问号堆（作者点名）。
- **README 去蓝本化**（作者点名）：删「蓝本：《AI_MED_UI 进程工具设计》
  （v1 = …）」整段；「三路数据流（v1 两路）」→「三路数据流」；已知限制
  「v1 无前端 xterm 控制台（设计文档…未移植）」→「无前端 xterm 控制台」
  ——README 不再出现内部设计文档名与 v1/v2 阶段叙述。顺带修正 wake_agent
  删除后的失真描述：通知系统「+（可选）唤醒」→「+ 唤醒 agent（固定双投递）」。
  复查轮扩大战果：manager/plugin/notifier/sanitizer 四模块 docstring 的
  蓝本与 v1 引用同批清理（见「零上下文子 Agent 复查轮」节）。
- **exec 并发上限移除（作者点名）**：删 `MAX_RUNNING_PER_SESSION = 5`
  常量与 start 检查、list 不再显示 `N/5`；`_running_count` 方法保留
  （测试仍用作名额语义自洽检查）。
- **shell 默认值 default → auto（作者点名）**：Windows pwsh > powershell >
  cmd、Linux bash > sh、**macOS zsh > bash > sh**（新增 darwin 分支，
  本机实测从未覆盖——装机后 macOS 待验）；旧值 `"default"` 静默映射
  为 auto（升级兼容别名，防装机升级期旧调用报错）。exec 返回信息新增
  `shell="…"` 行报告实际使用的解释器（后台/前台/detach 三分支；
  no_shell 直启无 shell 不报）。
- **process_tools_list 新增 `limit` 参数（默认 10，作者点名）**：新进程
  在前——**num 降序**实现（编号单调分配永不复用，等价创建顺序且无
  同秒时间戳精度问题；首版误用不存在的 registered_at 字段被测试当场
  抓住）；limit≤0 列全部，截断时提示「limit=0 看全部」。
- **描述语义校准（作者点名）**：「主动收口」→「等待进程结束」
  （exec/wait docstring、plugin.json、README）；env 描述显著写明
  「传 JSON 字典」，JSON 对象字符串容错保持静默 + 外围引号剥一次
  （同 parse_process_ids 手法）。
- **`parse_process_ids` 外围引号容错**：LLM 偶发把 JSON 数组字符串整体
  再包一层双引号（`"[\"1\", \"2\"]"`）→ **逐层 json.loads（最多 2 次）**
  解析（实链路实测通道字符串化是「外围引号+内部转义」的双层编码，
  单次剥引号不够——冒烟轮发现后升级为逐层 loads + 病态变体受限
  兜底）；不递归、不扩展单引号（作者拍板：仅兼容这一种）。单个编号
  被引号包裹（`"3"` / `"#4"`）同路受益。`parse_env` 同款双层防御。
  **wait 的 process_id 描述同步
  删去「或 JSON 数组字符串 "[1,2]"」**——容错是潜在包容，不写进
  agent 可见描述增加决策难度（作者拍板）；exec no_shell 的
  command「或其 JSON 数组字符串」是声明的双形态接口，保留不动。

### Tests
- 129 → **132 passed + 4 skipped**：新增
  `test_parse_process_ids_quoted_forms`（标准形式回归 + 剥引号目标场景
  + 单编号引号 + 两层引号只剥一次 + 单引号数组拒绝 + 坏 JSON）、
  `test_parse_process_ids_channel_double_encoded`（实链路双层编码
  回归，json.dumps 嵌套构造与通道产物逐字符一致）、
  `test_parse_env_quoted_json_object`（同款边界，目标场景用 json.dumps
  构造避手写转义）、`test_list_limit_and_newest_first`（新→旧排序 +
  limit=2 截断提示 + limit=0 全列）、`test_many_concurrent_processes`
  （8 进程并存钉死无上限，替代删除的 test_concurrency_cap）；
  `test_deliver_wake_routing_and_channel_guard` 删 wake_agent=False
  段、`fake_deliver`/`_Recorder` 签名同步；`tools_schema.json` 重导出。


## [0.4.3] - 2026-09-05

死会话数据清理：会话没了，它的计数器与日志跟着走。

### Added
- **`ProcessManager.cleanup_stale_sessions()`**（startup hook 自动调用）：
  遍历 `workspaces/` 下全部 agent 工作区，对「会话判活双判据」——
  chats.json 索引条目 **且** 真实会话文件（`sessions/<channel>/<uid>_<sid>.json`，
  兼容旧版根目录布局）——任一已没的会话，**立即删除**其
  `counters/*.cnt` 与 `logs/proc_{token}_*.log`（旧行为：等 30 天龄清理）。
- **为什么必须双判据**：UI 删除 chat 内核只删索引不删会话文件；
  手动删/挪文件则索引可能残留——任一单判据都漏掉一种死法。
- **token 单向不可逆**：`{token}.cnt` 是三元组 crc32，无法从文件名反推
  会话，故正向枚举活会话构建 live 集合、对差集清除；agent 维度取
  agent.json `id` 与目录名双别名（多留无害，多删有害）。
- **防误杀三重闸**：文件 mtime 宽限期 600s（防新建会话索引/文件迟落盘）；
  chats.json 缺失/损坏 → 整个工作区跳过；解析不出 token 的文件名永不碰。
- 零 pip 依赖；工具面与 schema 不变（仍 6 工具）。测试 116 → **128 passed
  + 4 skip**（`tests/test_cleanup_stale.py` 新增 12 项）。

## [0.4.2] - 2026-09-05

notice 语义收口（作者拍板）：**notice 只面向未来事件，获取当下结果归
wait/check**。

### Changed
- **对已结束进程注册通知 → 返回错误**（旧行为：立即投递一次完成通知）。
  实链路定雷：立即投递路径的唤醒 POST 必然撞上「当前前台 run 正占着
  会话」的 409，同步重试 20×30s≈10 分钟后仍失败——工具调用整体卡死
  10 分钟且零产出（0.4.1 埋点实证 `唤醒❌(会话忙，重试 20 次…)`）。
  错误文案引导用 `process_tools_check` 看状态/输出尾——终态已知，
  wait 的等待语义多此一举（作者纠偏：初版误写 wait）。
- **运行中进程注册后到期结束**的异步路径不变：exit-listener 在后台
  投递，唤醒遇会话忙自动排队重试，agent 空闲后即送达（气泡即时可见）。
- 测试维持 **116 passed + 4 skipped**：`test_notice_on_finished_*` 原地
  改为断言 error 且零投递；S3 并发幂等钉死迁移落点至
  `_send_completion`（双调 deliver 仅一次）；频道守卫测试同步退役改造。

## [0.4.1] - 2026-09-05

0.4.0 实链路核收发现：foreground 轮次内对已结束进程 `notice`，完成通知
的唤醒投递**秒回「唤醒❌」**且无任何原因细节（错误文本被 `_try_wake`
吞在 debug 日志里），无法区分「会话忙/端点异常/自锁超时」。本版把死因
surface 到工具报告。

### Changed
- **唤醒失败原因进报告**：`Notifier._try_wake` 返回值 `bool` →
  `(ok, reason)`；`deliver` 报告由 `唤醒❌` 变为
  `唤醒❌(RuntimeError: timed out)` / `唤醒❌(404: ...)` /
  `唤醒❌(会话忙，重试 20 次(约 10 分钟)后仍未成功)` 等具体死因，
  并同步打 `logger.warning`。非冲突错误不重试不睡眠的行为不变。
- 测试 113 → **116 passed + 4 skipped**（`test_notifier_wake.py` +3：
  报告含 reason、异常路径元组、错误透传且不重试）。

## [0.4.0] - 2026-09-05

exec 参数扩展：从「只有 command/background/timeout/cwd/max_output_chars」
升级到暴露 subprocess 的可用能力（含 QwenPaw 框架惯例对齐）。

### Added
- **`env`（增量环境变量）**：dict 或 JSON 字符串（通道字符串化防御），
  键值统一转 str。**对齐框架 execute_shell_command 惯例**（子 Agent
  源码调查报告）：spawn 环境=宿主 `os.environ` ⊕ 用户 env ⊕ PATH 前置
  宿主 `sys.executable` 目录（子进程 `python`/`pip` 命中框架所在环境；
  Windows PATH 键大小写变体不敏感归并，envs.json 注入的变量自动继承）。
- **`encoding`（管道编解码 codec）**：输出解码（Sanitizer 增量解码器 +
  read_stdout 回放）与 stdin 编码共用一个 codec。默认 **`"auto"`=本机
  原生编码**：Windows 用 `ctypes GetConsoleOutputCP()`（中文系统
  936→gbk——不能用 `locale.getpreferredencoding`，宿主 `PYTHONUTF8=1`
  会谎报 utf-8 而 cmd 原生输出仍是 GBK，实测踩过）；POSIX 用 locale。
  启动返回信息写明 `stdin/stdout/stderr encoding=XXX`，auto 时附
  「看到 ??? 乱码请显式调 encoding」提示。日志文件恒为 UTF-8（解码后
  落盘），编码切换不影响存量日志。
- **`no_shell`（原生直启）**：`create_subprocess_exec`（托管）/
  `Popen(argv, shell=False)`（detach），command 改传 **argv 列表**
  （或其 JSON 数组字符串，元素统一 str）。零引号地狱、`< > & |`
  按字面传参（陷阱 #4 的正解）；代价是无重定向/管道/通配符语义。
  list 未配 no_shell、字符串配了 no_shell 均报错引导。
- **`name`（人肉标签）**：≤80 字符，`exec` 返回、`check`、`list` 摘要行、
  通知消息头四处统一渲染 `#N「标签」`；纯展示，不影响执行与寻址。
- **`hide_window`（Windows 压控制台窗）**：`CREATE_NO_WINDOW` +
  STARTUPINFO `SW_HIDE`；POSIX 忽略；detach 模式无需此参数
  （其 spawn 恒带 CREATE_NO_WINDOW，本就没有窗口）。
- **`detach`（脱离托管）**：一次性 `subprocess.Popen`，stdio 全 DEVNULL、
  无 reader/monitor、不进注册表、不占并发名额、宿主退出后继续运行，
  **立即返回 OS 级 PID**（非 #N）。Windows 走
  `CREATE_NEW_PROCESS_GROUP|CREATE_NO_WINDOW`（⚠️ 弃用 `DETACHED_PROCESS`：
  完全无 console 时 PowerShell 0.3s exit 0 静默罢工、-Command 根本不执行，
  变体矩阵实测钉死）、POSIX 走 `start_new_session`。此后
  list/check/communicate/notice 对它全部无效，管理需按 PID 用系统命令
  自理（`taskkill /F /T /PID` / `kill`）。
  `background`/`timeout`/`max_output_chars`/`encoding` 在 detach 下失效。

- **`shell` 枚举（default / pwsh / bash）**：命令解释器选择。
  **行为变更**：default 不再是系统裸壳——Windows 优先 pwsh
  （`-NoProfile -NonInteractive -Command`，powershell 5.1 兜底、再退
  `cmd.exe /c`），POSIX 优先 bash（退 `/bin/sh`）。显式选 pwsh/bash 而机器
  没有 → 报错引导（不静默换壳）。实现=工具层把命令包装成
  `[shell_exe, *flags, command]` argv 走 `create_subprocess_exec`，回显
  显示用户原文（display 不被前缀污染）；`no_shell=True` 时忽略。
  PowerShell 语义提醒：带引号 exe 路径需 `& ` 调用运算符；`$var` 是 PS 插值。
- **detach Windows 标志修正**：`DETACHED_PROCESS` → `CREATE_NO_WINDOW`。
  实测钉死：完全无 console 时 PowerShell（7 与 5.1 同病）无法初始化宿主、
  0.3s exit 0 静默罢工——detach+pwsh 组合全军覆没；CREATE_NO_WINDOW 给
  子进程「有 console 但无窗口」，既保 detach 语义（宿主退出关控制台不连坐）
  又让 PS 正常工作（变体矩阵 3/3 存活）。

### Added（新工具）
- **`process_tools_wait`（第 6 个工具，⏳）**：前台主动等待一个/一批后台
  进程结束（作者点名场景：background 先干别的、快结束时收口）。
  `wait(process_id, timeout=60, tail_lines=20)`：process_id 支持单个
  （1/"1"/"#1"）与列表（[1,2]/JSON 串 "[1,2]"，通道防御），列表为
  **all 语义**（全部结束才返回）。核心纪律（与前台 exec 的本质区别）：
  **超时/被取消都只毁本次等待、绝不杀进程**（shield 共享 future 多等待者
  安全）；已结束进程幂等即返；超时返回 error「进程 #N 仍运行中」——
  **不带任何杀进程引导文案**（作者 W3 拍板）。detach 进程不可等待
  （不在注册表，W4 拍板；「按 OS PID 操作系统内进程」为作者新想法暂搁置）。

### Tests
- 新增 `tests/test_exec_params.py` 36 项：env 注入/JSON串/数值转str/宿主
  合并/非法拒绝/框架 PATH 前置钉；name 三处展示与截断；hide_window 不破坏
  托管链；detach 返 PID 不进注册表不消耗编号/timeout 失效/工具不可见/env
  副作用外证；encoding auto 标注与码页钉（ctypes）/显式 utf-8、gbk 双向往返
  （断言防命令回显污染，chr 码组装）/cmd 原生 GBK 实战钉（chcp 活动代码页，
  非 936 码页机器自动 skip）/stdin gbk 中文回显闭环/未知 codec 拒绝；
  no_shell argv 列表、JSON 串、元字符字面量、双向误配报错引导、detach 组合；
  shell 枚举 default=pwsh(Write-Output)/bash($(( )))/未知值拒绝/缺失不静默
  换壳/no_shell 忽略 shell/回显不被 shell 前缀污染。
- 新增 `tests/test_wait.py` 10 项：单进程收口、已结束幂等即返、超时 error
  「仍运行中」+进程存活+无杀引导、批量 all、JSON 串 process_id、批量超时
  点名分段、tail_lines=0、不存在报错、空列表拒绝、双等待者并发同收。
- **113 passed + 4 skip**（skip 均为平台守卫：POSIX bash 专属/本机无
  bash/本机装有 PowerShell）。

## [0.3.2] - 2026-09-05

刷新判据第三轮迭代（用户实测否决 DOM 静止判据）：**发送按钮
loading 态 × run 身份键**，每个 run 至多一刷，物理杜绝连环闪。

### Added / Changed
- **UI 信号源实证**（CloakBrowser 实测抓包）：chat 库发送按钮
  `qwenpaw-sender-actions-btn-loading-button` 从**发出消息起**覆盖
  整个 run——含等待吐字的思考空窗（该阶段 DOM 无变化，MutationObserver
  判据会误伤活跃页，0.3.1 实测被否）。按钮回到非 loading 态 = 本页
  不处于「正在生成」展示。
- **run 身份键**：`chat-status` 端点新增 `run_at`（workspace 级
  `last_run_at`，同一 run 稳定、新 run 必变）。前端三个 sessionStorage
  run 级标记（`qptReloadRun`/`qptBusyRun`/`qptFallbackRun`）保证
  **任一 run 对本页至多触发一次接管刷新 + 一次落沿补看**；tracker
  信号缺失时退回 30s 时间桶做键。最小 reload 间隔 15s。
- 规则：running ∧ 本页非 loading ∧ 本 run 未刷过 → reload 接直播；
  run 结束 ∧ 刷过但从未见 loading（reconnect 疑似失败）→ 补一刷看
  结果；活跃页永不刷。切换 chat 清空 run 标记。

### Fixed
- 编号续号首装盲区（0.3.1 内容并入本版）：计数文件缺失时兜底扫描
  `logs/` 中本会话 token 的最大既有编号，历史号段不再被复用。

### Tests
- web_api 测试重写 6 项（run_at 透传、global 炸不拖主判定等）。
  **71 passed + 1 skip**。

## [0.3.0] - 2026-09-05

及时刷新（用户实测两轮反馈定稿）：**后端活动 × 前端静止** 双信号，
废弃 session 文件指纹。

### Added
- **状态端点** `GET /api/process-tools/chat-status?chat_id=<UUID>`：
  转发 `task_tracker.get_status(chat.id)` 的实时
  `running`/`idle`（纯内存 O(1)；拿不到宿主状态 → `unknown`）。
- **前端双信号状态机**（`frontend/index.js`）：
  MutationObserver 度量本页 DOM 最后变化时刻——SSE 直播吐字、用户打字
  都算「在动」。规则：① `running` 且本页静止 >5s → reload（SPA 冷启动
  进入 running 会话原生 reconnect 接上进行中的 SSE，用户从「看不到」
  变「全程直播」）；② running→idle 落沿本页仍静止 → reload（整场错过
  的页补看结果）；③ 活跃页（DOM 在动）**永不刷新**。
  sessionStorage 30s reload 冷却防风暴；回到前台立刻查一次。

### Removed
- 0.2.0 的 `session-fp` 文件指纹方案（含 chats.json 索引、
  session_filename 解析、wake 打点表）：**持久化时机 = 生成完整结束**，
  刷新太晚；且正常轮次落盘会误刷正在对话的页面（用户实锤：每次 agent
  正常回复完都白闪一下）。前端伴生的判定信号从「结果落盘」换成
  「后端活动+前端静止」，语义正对需求本身。

### Tests
- `test_web_api.py` 重写为状态转发 6 项（running/idle 透传、run_key
  即 chat UUID、空 id/无 workspace/tracker 炸三兜底、端点形状）。

## [0.2.1] - 2026-09-05

端到端大考通过后的顺带收网：编号跨重启复用 bug（通知日志里的
`^C` 残影实锤）。

### Fixed
- **宿主重启后 `#N` 撞旧日志文件**：`_counters` 是纯内存计数，重启清零
  → 新会话进程 #1 复用重启前 #1 的日志路径（append 模式），两个不同
  进程的输出混进同一文件（且工具描述承诺"编号单调分配"）。现编号
  落盘续号：`{data_dir}/counters/{token}.cnt` 与本会话历史最大号取
  max 续排；磁盘读写失败静默降级纯内存计数（附属功能不阻塞 exec）。
- startup 清理（30 天）现在同时覆盖 `logs/` 与 `counters/` 两目录。

### Added
- 测试 4 项（`tests/test_manager.py`）：模拟重启续号、跨会话 key 计数
  独立、磁盘不可写降级、过期计数器清理。69 → **73 passed + 1 skip**。

## [0.2.0] - 2026-09-05

前端伴生组件：唤醒/后台任务落盘后 WebUI 自动刷新（实机体验缺口修复）。

### Added
- **HTTP 轻量端点** `GET /api/process-tools/session-fp?chat_id=<UUID>`
  （新文件 `web_api.py`）：chat UUID → 遍历 agent workspace 的
  chats.json（mtime+size 缓存）→ stat 会话文件返回 `mtime_ns:size`
  指纹。O(1)，不读 MB 级会话正文。
- **前端轮询脚本** `frontend/index.js`（插件首个前端 bundle，零构建
  纯 JS）：每 3s 对 URL 当前 chat 拉指纹；**基线机制**——进页/切会话
  只记基线不刷新，同会话 fp 变化（= 后台任务生成完成整体落盘）才
  `location.reload()`。输入框草稿由宿主 localStorage 存取不受刷新影响；
  fp 只在生成完整落盘时变化，不会打断进行中的 SSE 流。
- 背景：QwenPaw 前端主对话气泡区同一会话内永不自动重拉
  （SessionLoader 仅切会话触发），agent 被 notice 唤醒并回复后
  用户页面零动静——本组件补上这个感知缺口。
- 测试 `tests/test_web_api.py` 9 项：文件名 sanitize 规则与内核
  `session_filename` 对齐、chat 索引与缓存击穿、坏 chats.json 容错、
  端点 200/404、workspace 枚举兜底。60 → **69 passed + 1 skip**。

## [0.1.2] - 2026-09-05

唤醒闭环实测定雷：完成通知的 agent 唤醒曾投递到**凭空创建的幽灵会话**。

### Fixed
- **唤醒投递幽灵会话 bug（实机唤醒闭环专测发现）**：`/console/chat/task`
  用 `(session_id, user_id, channel)` 三元组**全等**匹配 chat，找不到即
  `get_or_create_chat` 新建。v0.1.1 的 payload 把 `user_id` 写死 `"main"`，
  与 console 会话真实 user_id（contextvar，如 `"default"`）错配 →
  通知落到陌生新 chat。现改为透传注册表 key 里的真实 user_id
  （`mp_key` 本就带着它，此前被 `_user_id` 丢弃）。
- **非 console 频道守卫**：notice 注册时快照 contextvar 频道
  （`utils.current_channel()`），非 console 会话跳过任务唤醒、只发气泡
  ——否则同样三元组错配造幽灵 chat。旧行为是 best-effort 盲投。

### Added
- 回归测试 `tests/test_notifier_wake.py` 6 项：payload 保真（真实 user_id、
  非 "main"、channel=console）、空 user 回落、deliver 双投递路由、
  频道守卫跳过、notice 工具频道快照接线、current_channel 兜底。
  测试 54 → **60 passed + 1 skip**。

## [0.1.1] - 2026-09-05

实机冒烟（另一会话）8/8 通过，修复其发现的 Windows sigint 语义坑。

### Fixed
- **Windows `send_sigint` 语义实锤修正**：CTRL_BREAK 不经 CPython 信号机制，
  自定义 handler 不会执行，进程以 `0xC000013A`（STATUS_CONTROL_C_EXIT）被 OS 终止。
  该退出码（有符号/无符号双形态）现映射为 `killed` 状态而非 `failed`，
  避免 agent 误判任务出错；新增纯函数 `status_for_exit` + 单测 + Windows 实链路测试
- 截断风格统一：`list` 的命令摘要从 `…` 改为 `<<truncated>>`（与其余工具一致）

### Changed
- 插件更名「QwenPaw 增强多进程管理插件」，description 强调
  "增强 QwenPaw 的多进程管理和交流能力"（plugin.json / README / AGENTS 同步）
- communicate docstring / 信号回显 / README 跨平台表：明示
  "Windows sigint ≈ 第二档硬杀，优雅退出走 stdin 指令约定"；POSIX 优雅语义保留

## [0.1.0] - 2026-09-05

首个版本。蓝本《AI_MED_UI 进程工具设计》v1 移植：subprocess + 管道，跨平台，无前端。

### Added
- `process_tools_exec` — 启动托管 shell 进程（前台等待返回净化全文 / 后台立即返回 `#N`），
  前台超时自动杀进程并返回输出末尾 20 行 + 自解释建议
- `process_tools_list` — 本会话全部托管进程一览
- `process_tools_check` — 进程状态 / 退出码 / 运行时长 / 净化日志尾部 / 日志路径
- `process_tools_communicate` — write_stdin / read_stdout（512KB 环形缓冲按偏移增量读）/
  send_sigint（单击语义：主进程或整组）/ send_sigkill（杀进程树）
- `process_tools_notice` — opt-in 完成/周期通知（间隔 ≥30s 生效），双投递：
  通知气泡（console_push_store）+ 唤醒 agent（/console/chat/task，忙则 30s 重试）
- ProcessManager：会话隔离注册表（agent_id, user_id, session_id），`#N` 单调永不复用，
  每会话并发上限 5（已结束不占名额）
- Sanitizer：ANSI/OSC 剥离 + CRLF 归一 + `\r` 覆写折叠 + `\b` + 增量 UTF-8 解码
- 治理集成：`tool_type="shell"`（exec 带 `target_param="command"`）
- 生命周期钩子：启动清理 30 天旧日志；应用退出终止全部托管进程（防孤儿）
- 41 个 pytest 测试（Windows 实测全绿，Linux/macOS 依赖 CI/实机确认）
- `show_tool_schema.py` 工具 schema 离线导出

### Fixed（零上下文对抗审查后，同版本内修复）
- 审查 S1：`_monitor` 遇 reader 异常谎报结束（活进程不占名额、shutdown 漏杀、管道满挂死）
- 审查 S2：`start()` 先 spawn 后建日志目录，目录失败留下无句柄不可追踪孤儿
- 审查 S3：已结束进程立即通知的幂等标记在 await 后置位，并发双调用重复投递
- 审查 S4：`strip_ansi` 提前剥 `\x08` 致退格模拟死代码（净化链自废武功）
- 审查 R1/R2/R6/R7/R8/R9/R10：read_log_tail 错杀完整首行、坏 cwd 异常类型漏捕、
  日志文件名 hash() 跨进程不稳定改 crc32、字节/字符混用、编号消耗提示、
  重复注册叠加 exit 监听、max_output_chars=0 边界
- 审查 R3：read_stdout 字节切片边界语义在 docstring 明示「完整内容以日志为准」

### Known limitations
- 无 TTY：进度条/TUI 按管道降级；未移植前端 xterm 控制台
- 非 console channel 的唤醒为 best-effort
- 不接管应用崩溃遗留的历史孤儿进程
