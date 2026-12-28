# 项目记忆

> 关键决策、踩坑与裁决。按主题分类；历史轮次的**过程细节**已压缩为结论行，完整叙事见 git 历史中的旧版（file_tools 历史 #69 可回溯）。

---

## 当前状态速览
> - **wait / exec 不再卡在 stdout 管道 EOF（架构决策，作者裁决）**：终态发布从「等 reader 读到管道 EOF + `proc.wait()`」改为独立 `_watch_exit()` 轮询 `proc.returncode`——asyncio `Process.wait()` 除 waitpid 外还要等所有管道 disconnected，孙进程握写端时会卡到它退出；而 `_process_exited` 置 `returncode` 不受管道影响。reader 异常移交 `_on_reader_done` 回调（终态未发布才同步杀进程，S1 不回退）；目标进程退出后 `_drop_reader()` = cancel reader + 显式 `proc.stdout._transport.close()` + 关日志句柄，孙进程残留输出不再入日志（其 EPIPE/SIGPIPE 退出作者裁决不关心）。守卫用 `returncode is not None` 而非 `_exit_future.done()`，消除 rc 置位到终态发布间 ≤轮询间隔的误标窗口。`wait()` 共享 `_exit_future` + shield 与「超时不杀」语义不变；正常管道链不受影响（shell 等所有成员结束才退出，reader 先读到完整 EOF）。三轮无上下文复审：v1/v2 UNSAFE（核心前提错误 / 超时兜底谎报 failed 成孤儿）、v3/v4 SAFE。方案与纠错链见 `docs/方案-wait与管道EOF解耦.md`，回归测试 `tests/test_pipe_drain.py`，机制见知识库《asyncio子进程管道与终态解耦.md》。


> - **前端气泡探测降频 + 后台休眠（架构决策，2026-12-20）**：`frontend/index.js` 的 `PROBE_INTERVAL_MS` 1000ms→6000ms，新增 `visibilitychange` 监听（`document.hidden` → `stopProbe()` 清定时器零请求；回前台立即补探一次 + `startProbe()` 恢复），原 `setInterval` 改幂等启停。动机=降低两插件对后端 `/console/push-messages` 的轮询请求量（合计约 2.4/s→0.73/s；宿主自身 2.5s 轮询保留）。**不漏消息的关键**：气泡在宿主 `console_push_store` 存活 60s，6s 轮询在存活窗内有 10 次机会。气泡格式/`chat_id` 反查父会话/T1/T2 判据/两道安全闸/单次闸/去重 key `qptBubbleProbeSeen`/SPA 标记全未动，后端无改动。**已知边界（改动前同样存在）**：气泡产生后页面在后台超过 60s → 气泡被 TTL prune、前端补探拿不到、不触发刷新（通知仍经唤醒通道送达会话）。两路无上下文子代理复审 PASS，实机探针实测前台 0.79/s、后台 65s 仅 0.18/s（21s 大空白）、切回恢复 0.79/s。详见 CHANGELOG 0.9.1 段。


- **12-06 后半程（稀疏读 / 体验修复 / 测试并行）**：① 稀疏读：`manager.read_log_from` 每次流式扫描只留稀疏检查点（65536 字符间隔，`字符序号 → tell() 位置令牌`）+ bisect + seek 读目标区间，不全文驻留；32MB 实测 57.8ms / 0.78MB（原全文读 24ms / 128MB）、逐字一致。已加固 CRLF 后 `tell()` 不透明 cookie 哨兵问题（bisect 改显式字符键）与负 `max_chars`；`dist/process-tools-sparse-read.zip` detached 热装 active/enabled。② 实机体验三坑修复：`read_size<=0` 显式报错、超限在定位行注明「因超限已截断到 10000」、`check` 内容改为内存日志（落盘正文 + 未换行残段）拼好后截末尾 N 字符（stdout 分隔线与头部元数据不变；wait/notifier 残段展示不动）；全量 0 failed；后续已打包 `dist/process-tools-experience-fixes.zip`（55 条目）detached 热装 active/enabled 并重测确认新版形态（残段在分隔线内无占位）。③ 测试并行：作者批准后装 pytest-xdist，默认 `D:\Software\miniconda3\envs\qwenpaw\python.exe -m pytest tests -n 4 -q`（约 54s，串行约 175s），`-n 8` 约 50s 收益小；conftest autouse 隔离保证多进程安全。详见今日笔记 ㊲~㊶、知识库《大文件按字符寻址与稀疏索引.md》。

- **12-07 残段并入正文扩展到全部输出工具（已热装验证，未 commit）**：在 check 已用内存日志基础上，把 wait `::_describe`、notifier 完成/周期、exec 超时/前台结束共 5 处由「落盘正文 + 末尾单独一行残段」改为 `get_mem_log_tail_chars`（残段拼进正文截末尾 N），`pending_line` 定义/import/测试全部删除（死代码彻底清零）；check/wait 的 `max_output_chars=0` 分支改**纯元数据**（正文/残段/占位都不输出），各工具原有占位文案（「无输出」/「暂无输出」）与 stdout 分隔线保留。作者三项拍板：保留原文案 / 0 分支 check+wait 同改 / 接受残段无 160 截断与转义（受 max_output_chars 截尾）。加固：`get_mem_log_tail_chars(max_chars<=0)` 显式返回空串（避免 `mem[-0:]` 退化全文，六调用点虽规避 0 仍补防御）。两路无上下文复审：代码路 0 HIGH/1 MEDIUM(已修)/2 LOW；测试路变异全 RED，报 1 HIGH（exec 前台结束零覆盖——抽验确认真实路径 pending 必空、无行为差异，记已知边界）、2 MEDIUM（0 分支正向断言、正文非空+残段拼接顺序——均已补测试）、2 LOW（mock 完成态不可达既存、hint/note 共存低优先）。全量 0 failed、名称扫描全 0；README/CHANGELOG 同步。详见今日笔记 ㊷。


- **12-06 前半程（v0.8.0 之后的批次，已热装）**：schema 显式脱钩（`schemas.py` 唯一契约来源、`tools_schema.json` 只读快照不设守门员、`show_tool_schema.py` 删 `--check`、docstring 极短）；`group` 支持 send_sigkill 默认 True（`group=False` 只杀主留孤儿，`status != running` 短路保留）；`read_size` 上限 65536→10000 反向同步；`utils.AGG_SEPARATOR` 24 个 `─` 供 notifier/wait 共用、header 到首块不加；四路无上下文复审 + 修复批复审全通过（0 HIGH/MEDIUM：POSIX 测试假绿改纯 mock、32MB 闸门移除不提示不引导、CHANGELOG 过时值同步）。全量 0 failed、名称扫描双轮全 0。验证局限：两条 POSIX 专测本机 Windows skip，需 POSIX CI 覆盖。详见今日笔记 ㉝~㉟。

- **12-05 系列改造（历史，已热装并实机验收）**：SDK 注册面迁移（6 工具 ToolSpec/ToolResult/ToolContext、`api.effect` 退出清理、每会话 `.cnt`）；exec 前台超时转后台（不杀进程、`_wait_race` 三段竞速）；Linux 杀组 P0（缓存 pgid，setsid 逃逸允许）；通知驱动自动刷新（官方 chat-status、三行气泡 `[进程通知]\n…\nchat_id=…`、T1/T2 事件驱动 reload + `reloadTriggered` 单次闸、无流程级互斥）；输出末尾统一字符截断（`max_output_chars` 默认 4096、`————stdout/stderr————`）。多轮无上下文复审全通过。细节见下方长条、2026-12-05 今日笔记与知识库《通用开发经验》《QwenPaw源码聊天系统架构》。



- ~~**日志路径条件显示（2026-12-06）**：曾把「日志文件」简写为「日志」、路径改为仅超长显示（check/exec×2/notifier 四处），三路复审发现 H1（wait/周期超长有 note 无路径）。~~ **已废弃，被下方「路径仅 check」方案覆盖**——保留仅为沿革，不再是当前有效状态。

- **废弃环形缓冲 + `read_output`（2026-12-06 已实施）**：废弃 512KB 环形缓冲，`read_stdout` → `read_output` 读日志（无状态稀疏检查点 + seek，不全文驻留）、`read_offset` 字节→**字符**偏移、`max_bytes`→**`read_size`**（曾短暂命名 `max_chars`，作者定稿改 `read_size`；8192/65536）；32MB 闸门已移除（不提示、不引导）；路径**仅 check 无条件给**（含空输出分支），其余工具全移除；note 改指 `communicate read_output 从左读`。**`read_output` 回显格式（作者重新梳理定稿：内存日志切片模型）**：开头定位行 `[日志共 N 字符（含末端可变段 P 字符），当前正在阅读 X -> Y 区间]`（P=0 不显示括号，括号=给 AI 的末尾不稳提示）；**有内容时**上下两条 `————————` 包裹，**空切片只写「（无内容）」、不画分隔线**；**内存日志 = 真实落盘日志 + 净化后可变段**（调用时临时拼出、结束即丢；半行在程序结束前不落盘），`N`/`X`/`Y` 都是内存日志偏移，`X = min(read_offset, N)`、`Y = min(X + read_size, N)`（越界截断到 N->N 不报错）；**输出内容 = 内存日志 `[X,Y)` 切片**，可变段只在区间内显示（可部分切片、**不截 160**，仍受 `read_size` 上限），空切片写「（无内容）」。半行落盘后占正文原位，按原 Y 续读不重不漏。废弃旧口径：半行快照无条件重复显示、空内容留空无占位、越界报错。未换行残段展示：`check` 改为与落盘正文拼成内存日志后截末尾 N 字符、不再单独一行（stdout 分隔线与头部元数据不变，正文与残段都为空才写「暂无输出」）；`wait` / notifier 等仍以**普通行**（无标签、克隆+加\n+清洗、160 字符）在分隔线下方输出段末尾展示（read_output 可续读内容不截 160）；`sanitizer.feed()` 中间悬空 `\r` 源头折叠防累积，**末尾 `\r` 必须保留给下个 chunk 拼 `\n`**（CRLF 跨 chunk 不能丢行）；日志写失败 `mp.log_lost` 暴露给 check/read_output。实施中实测修复：CRLF 跨 chunk 静默丢行（源头折叠边界）、测试依赖宿主 PYTHONUTF8 的环境脆弱性（加 `python_utf8=True`）、恰好读完误报「未读完」+多余空行、README 过时文案、`read_log_from` 的 OSError 显式报错。方案文档：`docs/方案-废弃环形缓冲与read_output.md`（详细论证+复审台账）+ `...-精简版.md`（实施依据）。破坏性 API 变更在 CHANGELOG `[Unreleased]` 醒目标注，不保留旧别名。详见今日笔记与主题笔记。



- **SDK 迁移（Unreleased，2026-12-04 已热装验证）**：换皮不换骨——6 工具改 `PluginContext.register_tool(ToolSpec)`，schema 固化到 `schemas.py`（唯一正式来源，`show_tool_schema.py --check` 守门），`_wrap` 注入 SDK ToolContext 到 `utils._CALL_CTX`（user_id 仍内核补齐），结果工厂 ToolChunk → `ToolResult`。`plugin.json` 加 `sdk 1.0.0 / capabilities=["tools"]`，版本区间 2.3.0~2.99.0。HTTP router / 启动清理仍走 `context._api`；**退出清理按作者 2026-12-05 拍板已迁到 `api.effect`**（消除 shutdown hook 的 DeprecationWarning）；⚠️ 代价=effect teardown 在应用退出与插件卸载/热重载时都会执行、都会杀在跑的托管进程，安装须走 detach 避免当前工具被连坐。进程序号迁 PluginStorage：`counters/<session_token>.cnt` 纯 ASCII 数字、每会话一文件只写目标会话，旧 `.cnt` 双写兼容；日志/清理扫描不动。范围裁决：detach 新工具取消、杀组修复后置且只杀进程组（setsid 逃逸不管）、Notice 刷新改造最后排期；这些仍停留在 `docs/改进方案-SDK迁移与进程生命周期.md`。全量 **276 passed + 5 skipped**（+1 用例：get_log_text 统一字符口径钉死大中文日志不重叠/省略数正确；不可达 return 与过期 ToolChunk docstring 已清；crc32 token 按作者裁决不动；子 agent 对抗复审后 +4 用例：ToolContext 注入、空 workspaces fail-closed、CRLF/无尾换行行数、api.effect 卸载杀进程；同时修掉 2 个 HIGH——新 `.cnt` 回收在旧 startup hook priority=90 时早于 sdk:activate(100)、storage 未注入导致死代码（已挪进 `_activate`），空 workspaces 导致空 live 差集误删（已 fail-closed）；M1 meta.tools 描述已同步 schemas.py 且 `--check` 一并守门，M3 `_alloc_id` 改为无条件与日志最大号取 max；环境中 2 条 PYTHONUTF8 守卫由 skip 转 passed；exec 超长提示现含「从第 X 行开始读取，共 Y 行，完整日志路径：Z」，X=被截行、Y 按真实文件流式统计）。热装：zip 50 条目，首次调用瞬时 exit=1、重试成功（已知竞态）；runtime 实测 `PluginContext` 生效（generation=2、6 工具）、manager.storage root=`~/.qwenpaw/plugin-data/qwenpaw-plugin-process-tools`。插件版本号未改、未 commit、未发 release。


- **版本**：v0.7.2（exec 前台超时返回的插件文本与程序输出混杂修复）：建议文案「如果是长时间任务，可加大 timeout 或改用 background=True 后台运行；完整日志：…」原作为三段式 `format_error` 的建议段拼接、永远落在消息末尾（=程序输出 tail 之后，被误读为程序 stdout），现并入元信息区（超时说明之后、乱码提示之前）；「输出末尾 20 行：」升级为分隔线 `————以下为输出末尾————`（与 check/wait 同款融合式；空输出仍走「（无输出）」占位不加分隔线）。全仓 grep 确认仅此一处违规——check/wait/read_stdout/notifier 要么用分隔线要么提示在元信息区。新增 2 测试钉死（建议文案在分隔线之前 + 超时空输出占位）。v0.7.1（UTF-8 收敛为显式开关）：`encoding` 默认恢复 `auto`（本机编码，0.6.x 老行为），`local` 移除（与 auto 同义，显式传报错并提示省略）；新增 `patch_win_py_utf8=False`——**仅 Windows 生效**、跑 Python 推荐开启：① 子进程注 `PYTHONUTF8=1`（只补不盖、不改宿主 os.environ、detach 同注）；② PowerShell 控制台编码三钉（`[Console]::OutputEncoding/InputEncoding` + `$OutputEncoding`，**无 chcp**）；③ 工具侧强制 utf-8 解码并忽略 encoding（返回信息注明「encoding 参数被忽略」）。新增 U+FFFD 乱码提示（**仅 Windows**——提示指向的参数是 Windows 专属；exec 前台含截断/超时 + check + read_stdout）。0.7.0 的「默认 utf-8 + 无条件补丁」经实机矩阵判定副作用过大已回退（见陷阱 14）。全量 **262 passed + 5 skipped**。pwsh 引号路径命令 `ParserError` 修复（`ps_quote_call_fix`，只处理开头一条语句）、`shell="cmd"` 支持（仅 Windows，走原始命令行）、以及三轮子 agent 黑盒测试后的六处修复（`&` 判定收紧 / JSON argv 引导 / sigint 实测回报 / write_stdin 有损告知 / no_shell 缺程序点名 / bash 落到 WSL 启动器时警告）均属同一 0.7.1 批次，见下方对应条目。0.6.9（list 通知注册标记：running 进程状态方括号内 🔔 标记——`[running 🔔周期900s+完成通知]`/`[running 🔔完成通知]`，作者定稿周期注册两个都显示、header 不加计数；已结束进程注册记录残留于 _notices 需 list 侧按状态过滤，cancel 后天然不显示；`summary_line(state_tag="")` 加可选参数、manager 不 import notifier 分层不破坏；`set_notice` docstring 补隐式不变量标注；check/wait 不加标记（作者拍板：🔔 只属 list 视图）；**三路无上下文对抗复审 A/B/C 后修复**：test mock 补 self 参（类属性挂载休眠地雷）、tools_schema.json 按最终 docstring 重生成（生成产物历史惯例每版同步）、断言位置化、补混合状态/恒等 2 用例；新增 tests/test_list_notice_tag.py 7 用例，全量 210 passed + 3 skipped——旧集合 1 条 importorskip 环境守卫转 passed 总数守恒；**2026-11-16 docstring 精简**：6 工具全砍 50-66%（exec/check/wait/communicate/list），子 agent 模糊请求盲测零试错通过）。0.6.8（exec cwd 语义对齐内核 `get_tool_base_dir`：空串默认值走 project dir→workspace→WORKING_DIR 三级回落；相对路径修 bug——旧 `os.path.abspath` 实际挂宿主进程启动目录、与文档不符，新挂第一个项目目录；resolve 丢 to_thread 防断连网络盘卡事件循环；get_data_dir 等内部状态保持 get_workspace_dir 不动；plugin.json qwenpaw_version min 2.2.0/max 2.9.0 由作者手改；2026-10-17 已双树提交，重启生效，实机冒烟 3/3 PASS：默认 cwd→workspace、相对 cwd="tools"→{workspace}\tools（宿主 cwd bug 修复实锤）、~→<用户主目录>）。0.6.7：输出分隔线家族统一（check/wait 标签、read_stdout 净化输出标签、notifier 完成通知/周期通知文本融合式分隔线，已装机同步）。0.6.6：exec 前台返回新增输出分隔线 `————以下为stdout/stderr输出————`。0.6.5：notice 新增 `cancel` 参数（取消注册 + 撤回聚合缓存待发通知；swap-and-clear 无锁聚合器 + 三道闸；`read_log_tail` 修 TOCTOU）。0.6.4：meta.tools 逐条补 `category: "runtime"` + 插件更名「QwenPaw增强多进程工具」。0.6.3：命令/name 控制字符转义显示 `escape_ctrl` + 截断标记统一 `<<<TRUNCATED>>>`。历史：0.4.4 → 0.5.0 信使装机成功（prefix 踩坑后合并 router）→ 0.5.1 会话门闩修并发丢失 → 0.6.0 会话聚合器（双链路实机闭环）→ 0.6.1 notice 批量 → 0.6.2 meta.tools → 0.6.3 转义+标记 → 0.6.4 category+更名 → 0.6.5 notice cancel → 0.6.6 exec 分隔线 → 0.6.7 分隔线家族统一 → 0.6.9 list 通知标记。
- **测试**：**261 passed + 7 skipped**（0.7.2：1 个既有超时用例升级布局断言 + 新增 1 个超时空输出用例，总数 268=基线 267+1；passed 262→261、skips 5→7——翻转为 skip 的是 2 条「宿主已设 PYTHONUTF8」环境守卫，宿主环境漂移所致，与代码改动无关；必须用 `D:\Software\miniconda3\envs\qwenpaw\python.exe` 跑（系统 python 缺 agentscope））。
- **装机**：zip 热装方式（`git ls-files -z` 导出**无顶层目录** zip → `qwenpaw plugin install <zip> --force`，2026-11-16 切换，替代旧 git 工作树方式）。**0.7.2 已热装 + 发布（2026-11-21）**：47 条目 zip 热装（active; enabled=True；装包窗口一次 governance 瞬时拒绝、重试恢复——已知现象）；四文件哈希与工作树全 SAME；实机双路径验收全过（超时+有输出=建议入元信息区+分隔线、超时空输出=占位无分隔线）；tag v0.7.2 + gh release（Latest）。三路无上下文子 agent 复审（代码/文档/回归）全 PASS，文档路抓出 MEMORY 测试行算术不自洽、抽验属实后修正。**0.7.1 已热装（2026-11-21）**：装机目录 `%USERPROFILE%\.qwenpaw\plugins\qwenpaw-plugin-process-tools` 实测版本 0.7.1 + 新语义在盘上（`resolve_encoding(None)→utf-8 auto` / `local` 报错 / PS 前缀不含 chcp / `patch_win_py_utf8` 默认 False）；打包脚本 `%TEMP%\build_pt_zip.py`（版本号取 plugin.json），回滚包 `dist/process-tools-0.6.9-rollback.zip`。⚠️ **工具绑定按回合装配 + 旧代际被卸载（2026-12-05 实测）**：热装发生在回合中途时，旧代际工具在宿主内被卸载，本回合后续调用直接报 `Plugin 'qwenpaw-plugin-process-tools' generation N is no longer active`——**不是继续用旧版，而是报错**；下一回合重新装配后才用新版。改动验证要么下一回合跑，要么用 internal-debug REPL 直调新实例。**0.7.1 实机验收（下一回合，全过）**：默认路径 `auto→utf-8`（本机 OutCP 65001）子进程 3.13 出 gbk → 乱码且**提示如期出现**（老行为随机性的兜底生效）；`patch_win_py_utf8=True` → 中文+emoji 正常、头部注明「已强制 UTF-8，encoding 参数被忽略」、子进程 `utf8_mode=1`；显式 `encoding="gbk"` → 中文正常无提示；`encoding="local"` → 干净报错；py315 默认 → 正常；`write_stdin` emoji 往返正常；`check` 与 `no_shell` 两路提示一致生效。**零上下文子 agent 盲测（2026-11-21）**：① 直接说「用 Python 算…带中文」→ 子 agent 首次调用即自带 `patch_win_py_utf8=true`（schema 里的参数说明可发现性生效，零乱码）；② 只给一个内含 python 的 `.bat`（看不出是 Python）→ 默认路径出乱码 + 提示 → 自行改 `encoding="gbk"` 与 `patch_win_py_utf8=true` 两条路都试并都验证通过，还复述了「子进程 GBK / 工具按 UTF-8 解」的机理——**默认关 + 提示兜底对零上下文 agent 可自愈**。附带发现（既有坑，与本次改造无关）：pwsh 包装对带引号的 exe 路径仍抛 `ParserError`（`"path" -c` 需 `&` 调用符），子 agent 改 `no_shell=True` 绕过——**已在同批次修复**（见上方「pwsh 调用运算符补丁」条）。0.6.9 已装机 e2e 验证通过（🔔 标记 + 周期通知 + 完成通知全链路正常）。**0.7.1 重装（2026-11-21，并入 pwsh `&` 补丁 + 提示仅 Windows）**：zip **47 条目**——打包脚本改为**自动收集未跟踪文件**（清单 = `git ls-files -z` ∪ `git ls-files --others --exclude-standard -z`），此前手写 EXTRA 漏了 `tests/test_windows_utf8.py` 导致装机目录缺该测试；重装后 `utils.py` / `tools/exec.py` / 两个测试 / CHANGELOG / README 哈希与工作树全 SAME。⚠️ **装包建议走 `detach=True` + 装完另起命令看日志**：2026-11-21 两次观察到「装包期间/紧随其后启动的托管进程被同刻杀掉（exit=1、无输出）」；同期用 `Start-Sleep` 探针在装包前启动的 2 个进程则全部存活——**属于竞态，不是必杀**，机理未定；detached 装包自身不受影响，装完再起新命令读 `%LOCALAPPDATA%\Temp\pt_install*.log` 即可。打包脚本 `%LOCALAPPDATA%\Temp\build_pt_zip.py` 属临时文件（旧的在 `%TEMP%` 被系统清掉过），丢失后按上述清单重写。**`shell="cmd"` 实机验收（2026-11-21 下一回合，全过）**：`echo` 内建 / `%ComSpec%` 展开 / cmd 专属 `if exist … (…) else (…)` / 引号路径+参数 / 带空格目录里的 `.bat` + 参数 / 后台 + check + read_stdout 双行输出 / detach 写文件 / `exit /b 3`→exit=3 / 不存在命令→exit=1 且 stderr 合并进输出 / sigkill 杀 cmd 树（cmd 与子 `ping` 均 0 存活）/ `write_stdin` 中文+emoji 由子进程 `-u` python 读回（`GOT:中文输入😀`）；cmd + `patch_win_py_utf8` 中文正常；`auto` 下 cmd 内建中文随控制台码页（本机 CP 已漂到 65001，故 utf-8 正确、显式 gbk 反成乱码并触发提示）。回归：`auto`→pwsh 引号路径正常、`bash` 正常。**936 码页整轮复测（2026-11-21，`chcp 936` 后，全过）**：默认 3.13 中文 → auto→gbk **正常无提示**；强制 `encoding="utf-8"` → 乱码 + 提示；cmd 内建 `echo 中文` → gbk 正确；pwsh 引号路径（`&` 补丁）→ 正常；后台 + `check` + `read_stdout` 中文 → 正确；py315（`utf8_mode=1`）默认 → 乱码 + 提示（正是提示要引的那种场景）；开补丁后 3.13 / cmd / 引号路径三路 `中文😀` 全正常。**副作用实测**：开补丁后 `GetConsoleOutputCP()` 由 936 变 **65001**（PS 前缀 `[Console]::OutputEncoding` 连带改整机码页），与本机作者设定一致，故测完无需回滚。
  - **四路子 agent 黑盒测试（2026-11-21）**：A 生命周期/并发、B 编码与壳、C 通知/视图、D 异常与文档。**C 全 PASS**（通知投递须会话空闲，测试内观测不到属预期）；A/B 的 FAIL 主要指向 `auto` 码页漂移（作者已定不改，README 补「已知局限」）；**D 抓出两个真 bug + 一个文案谎话，均已修**：① `ps_quote_call_fix` 把字符串表达式（`'A'+'B'`、`"abc".Length`）误当命令补 `&` → 判定收紧为「引号内像程序路径（含 `\`/`/` 或程序扩展名）」；② `command` 传 list 未设 `no_shell` 时通道 JSON 字符串化直接喂 shell，报 `“[”后缺少类型名称` → 新增识别并提示 `no_shell=True`；③ `send_sigint` 对 `pwsh→cmd→ping` 连发两次仍 running，旧文案却称「0xC000013A 已终止」→ 改为发送后等 1 秒实测并回报结果。另有若干 WARN 未改（`max_output_chars=0/-1` 归一为 1、命令回显与输出截断共用 `<<<TRUNCATED>>>`、no_shell 回显丢 argv 边界、list 不含 pid/日志路径、`wait` 为 all 语义），记入 README 已知限制/本文件。**第二轮盲测（2026-11-21 收尾）**：文档核对员 10 项全 PASS 并给出「能发布」结论（另提两处措辞已补：check 按日志行呈现、乱码提示在 check/read_stdout/超时分支的具体位置）；新用户视角复测核心路径通过，剩余问题全是已记录的限制（默认 auto 码页错配、多语句只修首条、argv 的 JSON 转义叠加、no_shell 不认内建命令）。连带补的两处修复：`write_stdin` 目标 codec 无法表示的字符不再静默（回执注明「注意：N 个字符无法用 <codec> 编码，已替换为 ?」，不附补充建议——作者 2026-11-21 定稿）；`no_shell` 找不到程序时点名 `argv[0]`。另实测记录：**热装进行中调用 `process_tools_exec` 可能被 governance 拒一次（`'ProcessToolsExec' is denied by policy`），重试即恢复**——属热装窗口内的瞬时态，不要当故障。

- **v0.7.1 已发布（2026-11-21）**：三轮子 agent 盲测 + 全量 **262 passed + 5 skipped** → 提交（16 文件 +1159/−77）→ tag `v0.7.1` → push main/tag → `gh release create v0.7.1 --title "v0.7.1" --notes-file <md> --latest`（正文走文件，避免 pwsh 引号问题），Release 正文沿用既往风格（Full Changelog 链接 + 三行重点差异：`patch_win_py_utf8` 开关 / `shell="cmd"` 与 `&` 补丁 / 乱码提示与 sigint·write_stdin 如实回报）。**第三轮盲测的关键发现**：`shell="bash"` 在本机（无 Git Bash）解析到 `System32\bash.exe` WSL 启动器，它会把 `$变量` 与引号提前吞掉（`X=42; echo "VAR-$X"` → `VAR-`，exit=0 静默错果）——**直调 create_subprocess_exec 同样复现，属启动器而非插件**；已加返回头警告 + README 说明 + 1 条用例，未改解析顺序（装了 Git Bash 的机器不受影响）。另两条观测写入 README「已知限制」：`check` 的「日志共 N 字节」是落盘文件大小（已解码/UTF-8/LF 归一），与 `read_stdout` 的环形缓冲原始字节偏移**不可混用**；日志按解码后文本落盘，codec 配错时原始字节不可恢复。
- **历史清洗（2026-11-21，作者授权）**：重写前的 `origin/main`（v0.6.9）历史里有 23 个提交的 MEMORY.md 含真实称呼/用户名。处置：`git bundle` 备份 → `E:\Data\backups\qwenpaw-plugin-process-tools-pre-filter-20261121.bundle`（298KB，`git bundle verify` 通过）→ 临时克隆里 `filter-branch --tree-filter`（脚本对**全部文件**做替换：真实称呼 → 「作者」/「助手」，邮箱与系统用户名 → 占位串）`--tag-name-filter cat -- --branches --tags` → 重写后 refs 命中 0 → 本地 `git fetch + reset --mixed`（**不动工作树**，未提交改动保持原样）→ `git push --force origin main / run / --tags` 全部成功（main 已重写并强推，标签全量重指；重写前的完整快照见 bundle 备份）。复扫：工作树 0 / 提交内容 0 / 提交消息 0 / 历史路径 0 / 身份仅 OneSixth。⚠️ GitHub 侧旧提交在 GC 前仍可能按 SHA 访问，彻底抹除需联系 GitHub 支持。**注意**：filter-branch 会在 clone 里留 `refs/original/*`，校验历史必须用 `rev-list main run --tags`（用 `--all` 会把 refs/original 与旧的 origin/* 算进来，误报命中）。

- **两轮零上下文子 Agent 复查均通过**（第二轮 A–H 八项 + 双解析器 18+15 用例实测零缺陷）。



---

## 装机与更新流程（重要）

- **zip 热装方式（2026-11-16 切换，替代旧 git 工作树方式）**：
  - 打包：`git ls-files -z` 导出**无顶层目录** zip（plugin.json 在 zip 根，arcname = git 相对路径）
  - 安装：`qwenpaw plugin install <zip> --force`（QwenPaw 运行时经 API 立即生效，无需重启）
  - 未 commit 变更需手动追加到打包列表（git ls-files 只含已跟踪文件）
  - 装机目录变干净拷贝（.git 消失），不再做 git 操作
- **打包必须保留目录层级**：用 Python zipfile 按 `git ls-files -z` 相对路径写（正斜杠、无顶层目录）；`Compress-Archive` 会把子目录拍平到 zip 根、同名 `__init__.py` casefold 重名 → 宿主 Zip Slip 拒装（报 "unsafe plugin archive path"）。

- **⚠️ DEPENDENCY_ORIGIN_INVALID 根因（2026-11-16 实测）**：手动同步文件到装机目录（如 plugin.json version 变化）导致磁盘与宿主内存注册快照不一致 → QwenPaw 2.3.0b2 热装 reload 路径 `_read_source_identity` manifest 比对拒绝。**规则：不再手动同步文件到装机目录，一律走 zip 热装**。重启 QwenPaw 可临时解决（内存快照从磁盘重建）。
- **⚠️ 热加载不刷新已运行会话**：热装替换宿主模块，但当前会话工具绑定是启动时快照——改完工具行为后当前会话调工具仍返回旧结果，需新开会话（或重启）才用上新版。
- 历史：0.4.4-0.6.8 为 git 工作树方式（装机目录是工作树，严禁 qwenpaw plugin install）；0.6.9 起切换 zip 热装。

---

## 架构决策

- **subprocess + 管道，无 PTY**（跨平台优先）；无前端 xterm 控制台；**零外部 pip 依赖**（纯标准库 + QwenPaw 自带 agentscope/httpx）。
- **终态发布与 reader 解耦（作者裁决）**：核心不变量=终态只由 `proc.returncode` 驱动，绝不因管道未关 / 等待方超时而谎报终态。reader 故障只在终态未发布时杀进程；关读端只在目标进程退出后。`_exit_future` 共享 + shield 的多等待者安全、`wait` 超时不杀语义不变。详见「当前状态速览」对应条与知识库《asyncio子进程管道与终态解耦.md》。
- **注册表 key = (agent_id, user_id, session_id)** 三元组；contextvar 由内核 `hooks/request_setup/contextvars_hook.py` 每请求注入，工具内直读 `qwenpaw.app.agent_context`。后台 asyncio.Task 创建时快照 context。
- **通知双投递**：气泡 `qwenpaw.app.console_push_store.append(session_id, text, sticky=True)`；唤醒 `agents.tools.agent_management.create_agent_api_client` POST `/console/chat`（httpx stream 拿 200/409 后即关 SSE，run 在后台继续；不写 task_store ⇒ 根除宿主 2.3.1.post1 的 `<task-notification>` 回执；read timeout 120s 覆盖响应压缩首包头延迟；409 仅 `"already running"` 判 busy → 3s 忙等无上限，其余 409 归 fail）。**0.4.4 起无开关，气泡+唤醒固定双投递**（wake_agent 参数已删：False 时 agent 行动链断裂，自由度弊大于利）。
- **通知投递时机 = 会话空闲才 flush（行为契约，0.6.5 起写进工具描述）**：通知入队后，agent 连续调工具期间（会话活跃）唤醒端点 409 → flusher 忙等挂起、气泡也不发——**活跃时通知压在队列里不出现，停手/回合结束那一刻才补发**。docstring ⚠️ 行只保留投递时机一句（作者定稿：够用即可）；两条推论留记忆不进描述：①验证「是否投出」勿连续 sleep/轮询等气泡（活跃永远等不到，两次实测误判 E1 的根源），等自己回合结束自然补发；②活跃时 cancel 几乎必中撤回（批次未消费或渲染前被 cancelled 标志过滤），停手超聚合窗口（约 3s）即投出失效。教训：**工具行为中 agent 不可见的时序特性必须前置写进描述**，只记项目记忆对零上下文 agent 无效。

- 导入与 file-tools 同款：相对导入 + try/except ImportError 双模式；schema 唯一来源已是 `schemas.py`（docstring 降级注释）；`make_success/make_error` 统一 SDK `ToolResult`（旧 ToolChunk 已退役，测试 helpers 双兼容）；6 工具全 async。
- 治理：全工具 `tool_type="shell"`；仅 exec `target_param="command"`。
- **工具时态三分（作者定稿）**：notice=未来事件（仅运行中可注册，已结束→error 引导 check）／check=当下与过去／wait=未完成。**勿回退**成 wait/check 并列引导。
- **notice 结果三段式（作者定稿 0.6.1）**：固定三段「已生效→不存在→已结束」按序拼接、空段跳过，单/批/混合共用一条生成规则；**逐个独立校验，有生效即 success、全失败才 error**，勿回退成整批连坐或逐行逐条引导（引导语每类最多一次）。
- **命令控制字符展示转义（0.6.3）**：`escape_ctrl`（`\n\r\t\b\f` 命名转义、C0/DEL/C1 用 `\xNN`、非 ASCII 原样）只包在展示层，存储 `mp.command`/`mp.name` 原串不动（spawn 用原文）；**先截断后转义**（控制字符单字符，截断点不劈开转义序列）；截断标记统一 `<<<TRUNCATED>>>`（对齐框架风格，历史条目不改写）。用户可控字段 = command + name 两个，展示点全仓 grep 枚举（命令 8 处 + name 10 处）；`log_path` 等插件自构路径无控制字符风险不处理。
- **pwsh 调用运算符补丁（0.7.1 同批次）**：PowerShell 把「引号开头的字符串」当**表达式**，后面跟参数即 `ParserError`（`表达式或语句中存在意外的标记`）——`"C:\Program Files\x.exe" -a` 必炸，补 `&` 才能执行。`utils.ps_quote_call_fix(command, shell_used)` 在 exec 组装 spawn 时**单点**调用（detach 走同一 spawn_target，一并生效）：只补「引号开头 + 引号后还跟参数」的形态（双/单引号都认；反引号与 `""`/`''` 双写按 PS 转义规则找闭合，未闭合不补）；纯字面量、`| ; , ) } > #`、`-eq/-like/-match/-replace…` 等字符串运算符一律原样；cmd/bash/sh/None 壳不处理。**显示层 `display_command` 保持原文**（回显不带 `&`），只有 spawn 串被改。测试 `tests/test_ps_quote_fix.py`（22 纯函数 + 2 接线：真跑引号路径命令成功、字符串管道不被改写）。**只处理开头那一条语句**（作者 2026-11-21 拍板「只补一句」）：多语句用 `;`/换行拼接时，后续引号路径不会被改写，属已知限制、已写入 README；扩展需 quote-aware 语句切分，暂不做。

- **`shell="cmd"`（0.7.1，仅 Windows）**：`SHELL_CHOICES` 加 `cmd`；Windows 返 `[%ComSpec% 或 cmd.exe, "/c"]`，POSIX 显式传报错「cmd 仅 Windows 可用」。**cmd 不能走 argv 形式**：① cmd 的 `/c` 有「命令以引号开头且引号多于两个 → 剥首尾各一个」的旧规则；② argv 还会叠 `list2cmdline` 的 `\"` 转义，cmd 不认（实测报 `'"...python.exe\"' is not recognized`）。故 exec 对 cmd **直接交原始命令行给 `create_subprocess_shell`**（Windows 上即 `COMSPEC /c "<命令>"`，外层引号剥离后正好还原原文）。cmd 分支不挂 PS UTF-8 前缀（`windows_utf8_prefix` 对 cmd 返回空），开关打开时靠 env 的 `PYTHONUTF8=1` 生效，实测中文+emoji 正常。

- **编码策略（0.7.1 作者定稿）**：默认 `encoding="auto"`＝本机编码（0.6.x 老行为，`GetConsoleOutputCP`），**子进程一个字节都不动**；跑 Python 时由 `patch_win_py_utf8=True` 显式开新世界：子进程注 `PYTHONUTF8=1` + PowerShell 控制台编码三钉 + 工具侧强制 utf-8 解码（忽略 `encoding`）。开关仅 Windows 生效，其他系统整体忽略。裁决链：0.7.0 的「默认 utf-8 + 无条件补丁」被实机矩阵否掉（GBK 资产被毁、`open()` 默认编码被改、码页被动漂移、`param()` 失效），收敛为 opt-in；`chcp` 移除（PS 的 `[Console]::OutputEncoding` 本身会调 `SetConsoleOutputCP`，chcp 冗余）；`local` 移除（与 auto 同义）。**禁止**把补丁改回无条件——副作用面已实测。乱码兜底＝输出含 U+FFFD 时追加一行提示（exec 前台/check/read_stdout 三处，**仅 Windows 触发**——提示指向的 `patch_win_py_utf8` 是 Windows 专属参数，其他系统不弹以免噪声）；**提示位置定死在元信息区**——编码行之后、`————以下为…————` 分隔线之前（超时分支则在分隔线 `————以下为输出末尾————` 之前，0.7.2 起；此前为「输出末尾 20 行：」文字标签），程序输出段里绝不混入插件文本。**`auto` 语义作者拍板（2026-11-21）保持 `GetConsoleOutputCP` 不改绑 `GetACP`**：码页漂移属已知代价，靠提示兜底；改绑会让 `cmd /c` 内建在 65001 控制台解错。**漂移机制已实测闭环**：控制台先 `chcp 936`（OutCP=936、auto→gbk），再跑一次 `patch_win_py_utf8=True`，随后 `GetConsoleOutputCP()` 变回 **65001**——补丁的 `[Console]::OutputEncoding=[Text.Encoding]::UTF8` 会连带 `SetConsoleOutputCP`，且控制台码页是整机共享属性（子进程改完全局生效）。本机 65001 是作者故意设置（2026-11-21 说明），不属 bug。


---

## 已知陷阱与限制

1. asyncio 子进程 Windows 参数名是 `creationflags`（写 `creation_flags` 直接 TypeError）。
2. **Sanitizer 必须先归一 CRLF**（Windows 全灭级）：`\r\n` 是行尾不是覆写；不归一直接按 `\r` 切会吃掉整行，表现为「exit=0 但日志为空」。
3. `_monitor` 吞 CancelledError 后继续 await = 死锁：捕获 → 同步 `_emergency_stop()` → `raise`。
4. cmd.exe 不认单引号，`> < & |` 是元字符；跨平台命令按目标 shell 自行转义（no_shell 可绕开）。
5. 内核 `write_stdin` 不补换行，工具层 `append_newline=True` 才补。
6. 测试 mock 必须逐模块 setattr 覆盖（`from .utils import x` 值绑定，file-tools 同款教训）。
7. 前台超时后 kill + `wait(timeout=3)` 收尾，否则名额释放有延迟窗口。
8. **Windows sigint ≠ 优雅中断**：一律 `0xC000013A` 被 OS 硬杀（映射为 `killed`），≈第二档硬杀；优雅退出走 `write_stdin` 约定指令。无控制台宿主里 sigint 静默无效。POSIX 相反：SIGINT 可捕获（Debian 实测 37/37）。
9. **终态只认 `proc.returncode`（作者裁决，取代旧「SIGINT 后状态滞后 / 输出完整性优先」）**：旧的「`_monitor` 先拉干管道再取退出码」已废弃。asyncio `Process.wait()` 除 waitpid 外还要等所有管道 disconnected，孙进程握 stdout 写端时卡到 EOF；`_process_exited` 置 `proc.returncode` 不受管道影响。现由 `_watch_exit` 轮询 returncode 发布终态，主进程退出即返回；reader 异常由 `_on_reader_done` 同步杀进程；目标进程退出后 `_drop_reader` cancel reader + 显式关 stdout transport，孙进程残留输出不再入日志（EPIPE 退出作者裁决不关心）。正常管道链不受影响：shell 等所有成员结束才退出，reader 先读到完整 EOF。详见 `docs/方案-wait与管道EOF解耦.md`。
10. **编码三坑（0.7.1 定稿）**：① `locale.getpreferredencoding` 会谎报 utf-8（宿主常设 PYTHONUTF8 时）；② `GetConsoleOutputCP` 会被子进程 `chcp` 等操作改写而漂移（本机实测 936→65001），`auto` 的结果因此不稳定——这正是补丁存在的理由，也是「默认 auto」的固有随机性，靠 U+FFFD 提示兜底；③ Python 3.15 管道默认 UTF-8 而 3.13 在中文 Windows 管道默认 GBK，错配时 `errors="replace"` 写进 U+FFFD 不可还原。
11. **通道双层 JSON 编码**（实链路实测）：工具参数会被通道字符串化成「外围引号+内部转义引号」双层（如 `"[\"35\", \"36\"]"`）——parse_process_ids/parse_env 均以**逐层 json.loads（最多 2 次）+ 病态变体受限兜底**（剥一次仅当剥完能解出目标类型才接受）处理；`""5""` 双层引号仍拒绝。
12. 已接受不修：半条 OSC/CSI 跨行残留裸 ESC；shutdown 最后一批 exit-listener 投递可能被取消；后台进程永不超时（timeout=0 前台真等，靠 description 提醒）；exec 超时错误分支不带 shell/encoding 行（聚焦超时本身）。
13. **`start` 拉常驻程序前台假超时（2026-11-02 auto_run 实测）**：`cmd /c 'start "" charmap.exe'` 前台必超时——charmap 继承 stdout 管道句柄不放手，`_read_loop` 等 EOF 等不到，`_monitor` 永不完成 → 前台 timeout 杀进程树（纯显示假象，charmap 本身正常）。对照实验：`ping -t` 继承管道同样超时；子进程三管道全 DEVNULL 则父进程退出即返回。**调用方加固**：拉起常驻程序的 Popen 加 `stdout/stderr/stdin=DEVNULL`（不继承句柄）；pythonw 无管道宿主天然免疫。

14. **0.7.0 实机矩阵观测（设计已被 0.7.1 回退，观测仍有效）**：0.7.0 曾「默认 utf-8 + 无条件补丁」，矩阵结论直接促成回退——以下条目只有**开关打开时**才会重现，或属于跨改造的固有事实：
    - **`PYTHONUTF8=1` 连带效应（开关打开时）**：子进程 `open()` 默认改 UTF-8——写文件变 UTF-8 字节，读 GBK 文件 `UnicodeDecodeError`；逃生阀 `env={"PYTHONUTF8":"0"}`。
    - **pwsh 管线内的原生命令依旧有损**（与本改造无关的固有事实）：PS 先按 `[Console]::OutputEncoding` 解码再编码，GBK 原生程序（ipconfig 等）中文会变 U+FFFD → 要原始字节只能 `no_shell` 或 `cmd /c` 直出。
    - **`chcp` 前缀已删除**（0.7.1），其全局码页副作用随之消失；`param()` 块失效同因消失。
    - **`local` 已删除**（0.7.1）：0.7.0 实测四个反例（py315 管道恒 UTF-8、`cmd /c` 内建跟码页、pwsh cmdlet 输出 UTF-8、经 PS 管线被转码）说明「按 GetACP 解」并不可靠——这是删掉它的实证依据。
    - **PS 管道喂中文给原生工具仍不可靠**：`"中文" | findstr "中文"` 无匹配（`$OutputEncoding` 变了但对方按 ANSI 比）。

---
    - **全量 pytest 期间桌面偶发 `0xc0000142` 弹框（2026-12-05，环境噪声非 bug）**：测试内部几百次快速 spawn 子进程时，Windows 偶发 `STATUS_DLL_INIT_FAILED` GUI 弹框（`pwsh.exe`/`python.exe` 进程名随机），但 pytest 全绿、工具输出干净（弹框走 GUI 不进管道，失败进程不在断言链上）。`hide_window=True` 全量复跑仍弹、桌面无窗口堆积、事件日志/WER 全空、无第三方 DLL 注入、纯逻辑测试不弹 → 判定为系统级高频 spawn 竞态，非本插件缺陷。手法与判据已入知识库《Windows应用故障排查.md》。


## 版本沿革与关键裁决

| 版本 | 内容 | 核心教训/裁决 |
|---|---|---|
| 0.1.0 | 6 工具骨架；对抗审查修 S1-S4 + R1-R10 | **幂等标记与检查必须同一同步段（await 之前）**；测试全绿≠世界正确，孤儿路径要「失败注入+存活性外证」钉 |
| 0.1.1 | Windows sigint 语义诚实化 | 见陷阱 8 |
| 0.1.2 | 幽灵会话修复 | **投递寻址每维必须用 contextvar 真实值，写死=造鬼**；内核 get_or_create 是「查不到就新建」，不会报错救你 |
| 0.2.0 | 前端伴生（session-fp 端点 + 轮询脚本） | 前端调 API 三件套：原生 fetch + `host.getApiUrl()` + Bearer token + X-Agent-Id；**不能用 host.fetch**（内部再拼 /api → 404） |
| 0.2.1 | 编号落盘续号（counters/{token}.cnt） | 修「宿主重启编号复用→日志混排」；启动失败也占号（烧号语义） |
| 0.3.0-0.3.2 | 及时刷新判据三轮迭代定稿 | 见下节「刷新判据演化」 |
| 0.4.0 | exec 参数扩展：detach/env/name/hide_window/encoding/no_shell/shell | **PATH 前置 sys.executable 目录无条件常开**（框架同款）；detach不能用 DETACHED_PROCESS；schema 探针：dict/list/Union 全支持 |
| 0.4.1 | 唤醒失败 reason 埋点 | 定谳「已结束进程 notice 卡 10 分钟」真凶=前台 run 自锁 409×20 重试 |
| 0.4.2 | notice 语义收口 | 已结束→error 引导 **check**（当时作者纠偏：误写 wait）；异步到期投递不变 |
| 0.4.3 | 死会话数据清理 | **双判据**（chats.json 条目 ∧ 真实会话文件）防两种死法漏杀；agent 维度双别名（多留无害多删有害）；Linux Debian 实机 37/37 核销 |
| 0.4.4 | 见下节详解 | 见下节 |
| 0.5.0 | IM 信使（非 console 频道通知投递） | 见「观察项与待办」 |
| 0.5.1 | 会话门闩修并发完成通知丢失 | 见「观察项与待办」 |
| 0.6.0 | 会话聚合器（3s 窗口聚合投递，忙等无上限） | 见「观察项与待办」 |
| 0.6.1 | notice 批量注册：逐个独立校验（部分成功语义，有生效即 success）、三段式结果消息（已生效/不存在/已结束，空段跳过零特例） | 消息表经三轮迭代定稿：逐行→分组同类项→三段式；引导语每类最多一次；「新注册 vs 更新」合并为「已生效」；单进程旧文案同步退役 |
| 0.6.3 | 命令/name 控制字符转义显示（`escape_ctrl`）+ 截断标记统一 `<<<TRUNCATED>>>` | 只动展示层，存储 `mp.command`/`mp.name` 原串不动；**先截断后转义**（控制字符单字符，截断点不劈开转义序列，无悬空反斜杠）；list/wait 摘要原"换行→空格"均换同款转义；name 10 处展示点同款包转义；标记对齐框架风格。**双盲复审教训：用户可控字段（command、name）的展示点枚举必须全仓 grep**——首版漏 wait.py 展示点 + summary_line 转义截断反序（悬空反斜杠），name 点位子 agent 也只列了 7/10 |
| 0.6.4 | meta.tools 逐条补 `"category": "runtime"`（UI 分组「运行与自动化」）+ 更名「QwenPaw增强多进程工具」+ description 焕新 | category 走 `GET /tools` 端点实时读 PluginRegistry 缓存的 manifest，**不进 agent.json 快照**——存量 agent 无需直改 agent.json，重启即生效（与 meta.tools 补快照条目机制分属两层，见知识库《QwenPaw插件工具可见性机制》）；与 file-tools v1.8.2 同款做法；更名同步 plugin.json/README/AGENTS，CHANGELOG 0.1.0 历史条目原文保留；复验脚本 workspace `tools/review_process_tools_v064.py` |
| 0.6.5 | notice 新增 `cancel` 参数（取消注册 + 撤回聚合缓存待发通知）+ 聚合器 swap-and-clear 化 + `read_log_tail` 修 TOCTOU | 设计与作者五轮推演定稿：PendingNotice 对象缓存 + **投递前一刻渲染**（完成通知冻结一致、周期通知时间戳更新鲜）+ 无锁三道闸（cancelled 短路 / cancel 清扫 / 渲染前过滤），cancel 全程无 await 点与 flusher 天然互斥；拿走即消费（ok/fail/异常均无删除操作），**异常批次从"保留"改"丢弃"**（杜绝毒丸批次，测试语义同步变更）；busy 放回仅 survivors（渲染失败不回炉）；互斥量方案因"flusher 消费含 HTTP 最长 330s、同步段本就原子"被无锁方案替代 |
| 0.6.6 | exec 前台返回新增输出分隔线 `————以下为stdout/stderr输出————`（元信息段与程序输出划界） | 范围四分：前台正常 + 超长截断均加（截断提示留分隔线上方）；**空输出不加**（`（无输出）`占位——"以下为输出"后面空荡荡反而误导）；后台启动不加（无输出段）；前台超时不加（已有「输出末尾 20 行：」引导）。改返回格式前先 grep 测试断言 |
| 0.6.7 | 分隔线家族统一：check/wait「输出末尾：」→ `————以下为输出末尾————`；read_stdout → `————以下为净化输出 [start,next) 共 N 字节————`；notifier 完成通知/周期通知文本同款补齐（零上下文复审抓漏） | **融合式**：标签语义合并进分隔线行，一行两用不增行数；偏移量/字节数/滑出提示是续读必需信息，不能因美化丢失；空输出占位与 exec 对齐（周期通知原"占位也套标签"一并修正）。**教训：改返回格式先全仓 grep 拼装点，别只盯 tools/ 主链——notifier 通知文本是独立演化的隐藏成员**；零上下文复审的价值=枚举完备性 |
| 0.6.8 | exec cwd 语义对齐内核 `get_tool_base_dir`：空串默认值三级回落（project dir→workspace→WORKING_DIR）、相对路径挂第一个项目目录（修旧 abspath 挂宿主 cwd 的 bug）、resolve 丢 to_thread 防网络盘卡事件循环、绝对路径 expanduser+resolve；get_data_dir/清理扫描等内部状态保持 get_workspace_dir 不动 | **对齐≠全盘照抄**：内核 docstring 明确 internal subsystems 禁用 get_tool_base_dir——插件数据跟着 project dir 走会落进用户项目目录且随会话漂移，工具 cwd 与内部状态要分家；wrapper 统一 try-import+回落保住无 qwenpaw 环境（测试/独立运行）；`resolve()` 真实走文件系统，断连映射盘符一碰就是 SMB 超时级阻塞，事件循环上必须丢线程（内核 run_sync_io 同款学费） |
| 0.7.2 | exec 前台超时消息布局修复：建议文案移元信息区 + 「输出末尾 20 行：」升级分隔线 | 三段式 `format_error` 把建议段永远钉在消息末尾——恰好是程序输出 tail 之后，被误读为程序 stdout（0.1.0 起潜伏，0.6.6/0.6.7 分隔线统一时明确排除超时路径才没被发现）。修复：建议并入 reason（超时说明之后、乱码提示之前）+ 单参透传形式；输出段改 `————以下为输出末尾————`（与 check/wait 同款）；空输出走占位不加分隔线（0.6.6 裁决对齐）。全仓 grep 确认仅此一处违规。强断言钉布局（index 相对位置比较，非弱 in）。三路无上下文复审（代码/文档/回归）全 PASS；**文档路抓出 MEMORY 测试行算术不自洽（「基线外新增 3 条 skip」推不出 261+7），抽验属实后修正**——复审双向价值（既能抓漏也能纠错，自己的结论也要验）又一次实证 |
| 0.9.1 | 前端气泡探测降频（1s→6s）+ 后台休眠（`visibilitychange` 停/补探） | 轮询频率 2.4/s→0.73/s；**不漏消息靠宿主 store 60s TTL（6s 轮询有 10 次机会），不靠 run id 去重**；降频若改定时盲猜判据会踩回 0.3.0 连环闪老坑，故 T1/T2 事件驱动判据与两道闸全部保留；已知边界=气泡产生后后台 >60s 被 prune 不刷新（改动前同样存在）；两路子代理复审 PASS + 探针实测（前台 0.79/s、后台 21s 空白） |




### 刷新判据演化（0.3.2 终稿，防走回头路）

| 轮 | 判据 | 死因（用户实测） |
|---|---|---|
| 0.2.0 | session 文件指纹 | 落盘=完整结束，刷新太晚还误刷 |
| 0.3.0-1 | running × MutationObserver DOM 静止 | 等待吐字期误判活跃页，连环闪 |
| **0.3.2** | running × **发送按钮 loading态** × **run身份键** | 现行，装机验收通过 |

终稿三要素：chat-status 端点转发 `task_tracker`（run_key=chat.id，纯内存）+ `run_at`；按钮 class `qwenpaw-sender-actions-btn-loading-button` 覆盖整个 run（含思考空窗）；sessionStorage 三标记保证**每 run 至多两刷**（接管一刷+落沿补看），15s 最小间隔。教训：①判该不该刷新直接量原始变量；②要量**语义状态**（组件渲染的 loading）而非行为代理；③**刷新上限（身份键去重）是独立于判据的最后一道闸**。

### 框架对齐（0.4.0 子 Agent 调查 execute_shell_command，全文在 docs/）

采纳：PATH 前置（无条件）；不跟：timeout 相等判断回填、env 黑名单置空、smart_decode 用 locale（我们用控制台码页，差异有意——auto 诚实标注单一 codec，混码交 agent 显式切换）。框架 stdout/stderr 分临时文件捕获的「Windows 管道句柄挂死」坑已留档。

---

## 0.4.4 详解（当前版本）

### 行为五连改（作者点名）
- **exec 并发上限移除**：`MAX_RUNNING_PER_SESSION=5` 删除（常量+start 检查+list 显示）；`test_many_concurrent_processes` 8 进程并存钉死；`_running_count` 方法保留（测试仍用，语义自洽检查）。
- **shell 默认值 default→auto**：Windows pwsh>powershell>cmd、Linux bash>sh、**macOS zsh>bash>sh**（darwin 分支，未实机验证）；旧值 `"default"` 静默映射 auto（升级兼容别名）。**exec 返回新增 `shell="…"` 行**（后台/前台/detach 三分支，no_shell 不报）。
- **list 新增 limit 参数（默认 10）**：新→旧 = **num 降序**（编号单调永不复用，等价创建顺序且无同秒精度问题；首版误用 registered_at——那是 Notice 的字段——被测试当场抓）；limit≤0 全列（None 同，parse_int 自然结果，agent 不可达不进描述）。
- **描述语义校准**：「主动收口」→「等待进程结束」（exec/wait/plugin.json/README）；env 描述显著写「传 JSON 字典」。
- **描述减负原则（多轮拍板汇总）**：agent 可见描述只留「怎么传参」，潜在收益/机制细节运行时自解释或静默容错，**不增加决策难度**。

### 描述与格式
- notice docstring 重写（240→130 字）：首句「若要动态接收后台进程状态的周期通知或结束通知，必须调用本工具注册进程状态通知」；「注册后无需再用 wait 等待进程结束——系统会自动把通知发到用户侧并唤醒 agent」；成功消息去掉 `（wake_agent=…）` 与复读句。
- encoding 报告：`encoding="gbk" (auto=本机编码；若输出很多 "??" 或 乱码请显式调整 encoding，如 utf-8)`——引号+空格+半角括号；显式值同格式；拼接点仅 exec.py `enc_note` 一处。
- **README/AGENTS.md/plugin.py/notifier/sanitizer/manager 全部去蓝本化**（AI_MED_UI/v1 字样清零，技术教训保留）；CHANGELOG 0.1.0 历史条目按作者拍板保留不改。

### 双层编码修复（实链路冒烟抓到）
- 现象与修法见陷阱 11；**教训：单测用 json.dumps 构造的「无转义变体」没模拟真实通道——冒烟才暴露**；补 `test_parse_process_ids_channel_double_encoded`。
- 修复中两个 self-bug（replace 写入手滑）：env 漏 `obj = decoded` 分支（标准形式都挂）；process_ids 兜底 `v = cand` 被循环后收口覆盖（改 `decoded = cand`）。**教训：改解析器必须清 `__pycache__` 直测**；工具调用 JSON 层会把测试字面量的 `\"` 失真成 `\\"`，构造用 `json.dumps` 嵌套绕开。

### 两轮零上下文复查
- 第一轮：抓到 manager 等 4 模块 docstring 蓝本残留、plugin.py「5 个工具」、test 注释 registered_at 遗物——全修。
- 第二轮（终审）：A–H 八项过，132 绿核对一致，双解析器 18+15 用例零缺陷；抓到 CHANGELOG Tests 段数字失真（131→132）+漏双层测试名、smoke_fail.txt 误入 commit（已删）、test 注释旧措辞、README encoding 样式——全修。
- **裁决不修留档**：`_running_count` 无生产调用者（测试用）；limit=null 全列；exec 超时分支不带 shell 行；notifier.py:149 变更注释保留；双层坏 JSON 报错显示内层串。

### 附：chat-status「请求消失」未复现存档
- 现象：QwenPaw 重启 + 页面不刷新后 chat-status 轮询停发（其他请求正常）。事后无法复现，作者拍板搁置。
- 已排除（实测）：端点 200 正常；路由即时 include 且插 SPA 兜底前；jwt_secret 持久化 auth.json（token 跨重启有效）；前端 tick 全 try/catch 不会自死。另：qwenpaw.log 只记 governance 不记 HTTP 访问，服务端无记录≠请求未到达。
- 头号嫌疑（未证实）：SPA 内部导航致 `chatIdFromUrl()` null → 静默 return（唯一不发请求路径）。复现先跑 Console：`location.pathname`、`window.__qptLiveRefreshInstalled`、`sessionStorage.getItem("qptRe...")`。
- 可选增强（未做）：`if (!chat) return` 加一次性 warn；fetch 加 `AbortSignal.timeout(5000)`。

---

## 数据布局与钩子

- 日志：`{workspace}/process_tools_data/logs/proc_{crc32token}_{N}.log`（恒 UTF-8 落盘，解码在前）；token=`zlib.crc32` 三元组（hash() 受 PYTHONHASHSEED 随机化，勿用）。
- startup hook：30 天龄日志清理 + 死会话数据清理（双判据，宽限 600s，chats.json 坏则整工作区跳过）；shutdown hook：`shutdown_all()` 杀全部托管进程。
- detach 进程不进注册表、不占编号、宿主退出不清理（agent 按 OS PID 自理）。

---

## 观察项与待办

- **事件驱动自动刷新改造（2026-12-05 实施）**：取代旧「每 3s 盲猜状态 + runKey 去重」（全局 last_run_at 漂移坑）。气泡格式 `[进程通知]\n + 首行状态/聚合头 + chat_id=<真 chat UUID>` 三行（固定前缀区分其他程序通知，前端先查前缀再尾行锚定解析 chat_id；后端 `_push_bubble(agent_id, session_id, text)` 用宿主 `find_chat_matches` 反查 chat.id，agent-tools 同款；**反查失败不降级用 session_id**——显式 WARNING 留痕待查，气泡 chat_id 写 `unknown`，前端比对不上自然略过）；**唤醒 prompt 的完整 text 一字不动**（含命令/日志/输出末尾）。前端 `index.js` 气泡探针升级为事件驱动：1s 读非消费气泡端点 → 解析 chat_id → 会话匹配 → **T1/T2 判据（2026-12-05 实机改定）**：T1 查 A1=前端活跃(发送按钮 loading 类)+B1=后端活跃(官方 status)，**都活跃才略过**；否则等 3~4s 随机（2026-12-05 实机后缩短，原 3~6s）→ T2 查 A2+B2，**B2 活跃且 A2 不活跃才 reload**（后端在跑、页面没跟上），其余略过；reload 前 URL 复核 chat_id 未切会话。**第二轮复审后幂等化（2026-12-05）**：去掉 inFlight 互斥与 pending 补跑——首个 reload 销毁页面 JS 上下文连同在途流程，天然幂等、无卡死/丢气泡风险；isChatRunning 加 AbortController 3s 超时（超时略过、不进后续检查）；chatIdFromUrl 正则统一允许下划线。**第三轮复审补单次闸**：reload() 是异步导航（MDN），"首个 reload 销毁上下文天然幂等"时序论断不成立，加 `reloadTriggered` 只在 reload 那一行置位的显式单次闸（非流程级 inFlight，不阻塞/不丢气泡/不卡死）；测试注释同步"已显式 mock 空 resolver"。三轮双路复审全部收官（无 HIGH，变异有牙），当时 275 passed + 11 skipped（后经测试融合删 1 个重复用例 → 274+11），热装 `dist/process-tools-reload-guard.zip`。旧「只看后端 idle 双检查」被实机否决（气泡到达时 agent 已跑完、页面没跟上却漏刷）。旧轮询/tick/runKey 死代码全删。测试改 `test_notifier_aggregate` 短气泡契约（注意聚合时首行是 `【进程通知聚合 ×N】` 聚合头）。全量 274 passed + 11 skipped，JS/schema 过，打包 `dist/process-tools-event-reload.zip`（50 文件）detached 热装 active/enabled。未 commit、未发版。待下一回合实机验收（触发 notice → 气泡短格式 → 前端 refresh 流程）。


- **官方活跃状态端点发现 + 自造 chat-status 端点已退役移除（2026-12-05 实施）**：实测 QwenPaw 官方 `GET /api/chats/{chat_id}/status` → `{"status":"running"|"idle"}`（`app/chats/api.py:826`，直接 `task_tracker.get_status`，不读持久化/消息，最轻量），精确到 chat UUID；`/api/chats/{chat_id}` 返回完整 ChatHistory（重）、`/api/chats?archived=false&include_app_owned=false` 列表（无 chat_id 参数只能全查，但每条 status 逐条查 tracker）。自造 `GET /api/process-tools/chat-status`（web_api.py `chat_probe`）多的 `run_at` 是 workspace 全局 `last_run_at`（跨会话漂移坑、无效刷新根因）——**已按作者拍板全清移除**：删 `chat_probe` + `/chat-status` 路由 + `tests/test_web_api.py`（6 用例），前端 `probe()` 改指向官方 `/chats/{id}/status`、runKey 降级固定占位（reload 仍关闭，恢复须补 per-chat 身份键），AGENTS/CHANGELOG/两份 docs 顶部注记同步。全量 274 passed + 11 skipped，JS/schema 过，打包 `dist/process-tools-chatstatus-retired.zip`（50 文件）detached 热装 active/enabled。气泡探针（POST /bubble-probe）保留。〔2026-12-05 后续：此中转端点也已清理，前端改为直读宿主气泡端点，见上方 T1/T2 改造条；本条保留为当时状态〕`GET /api/config/heartbeat`（config 前缀）只返回心跳调度配置与活跃无关。详见知识库《QwenPaw源码聊天系统架构.md》第十一节；实测锚点：8088 端口 curl + api.py/models.py/config.py 行号。


- **0.5.0 已实施：IM 信使（非 console 频道通知投递）**（2026-09-12 调查→实弹→落地，当日闭环）：
  **演进**：原 0.4.5 候选方案 messages/send（单向推送，作者否决——要
  agent 回复）→ 三方法调查 → 方法 1 实测（`/console/chat/task` +
  payload `channel` 透传 wecom 三元组：agent 真跑 15s、WebUI 会话可见、
  **不造幽灵**——但 stream_one 无频道路由，IM 收不到）→ 方法 3 落地
  「信使路由」。
  **实现**：messenger.py `run_wake(workspace, channel, user_id,
  session_id, text)` = cron agent job 同款链路——get_channel 预检
  （未配置分类报错）→ get_or_create_chat 幂等取 chat（三元组全等）→
  task_tracker.get_status(chat.id) 忙检 → workspace.stream_query(req)
  （dict 形态，request_context.suppress_console_push=True）→
  channel_manager.send_event 逐事件转发（基类只放行 message+Completed，
  base.py:2302；wecom 底层 aibot WS SEND_MSG 主动推送，无 webhook
  过期问题）。handler = POST /api/process-tools/wake-channel（**并入
  web_api 既有 router**，见下方踩坑；get_agent_for_request 按
  X-Agent-Id 路由 workspace；忙→409）；notifier 侧 _wake_via_messenger
  （409→30s×20 重试，同 console 唤醒）+ _submit_messenger_task
  （httpx，MESSENGER_HTTP_TIMEOUT=330s > 端点
  WAKE_AGENT_TIMEOUT_SECONDS=300s）。deliver 分流：console=气泡+
  chat/task 双投递不动；非 console=无气泡（死信废弃）+信使，报告
  「IM唤醒✅/❌(原因)」。
  **关键内核锚点**：chat/task 的 payload channel 字段透传（console.py
  `_extract_session_and_payload`）；get_agent_for_request 优先级含
  X-Agent-Id header（agent_context.py:54）；stream_query 无并发保护
  （忙检必须插件自己做）；cron executor.py 是 stream_query+send_event
  的官方范本。全量 146 passed + 4 skipped。
  **待实机冒烟**：wecom 真实通知触发（装机重启后验证手机收到）。
- **踩坑：插件 HTTP prefix 插件级唯一**（0.5.0 首次装机实机踩坑，
  2026-09-12）：内核 `plugins/registry.py:262` 对同 prefix 二次注册
  raise ValueError——**同一插件也不行**，且失败导致整个插件加载回滚
  （loader 清理 startup/shutdown/tool 全部登记项，日志锚「Cleaning up
  failed plugin load」+「Unregistered all entries for plugin」）。
  修复=多端点全部挂同一 router（web_api.create_router 里
  messenger.add_wake_route(router)）。教训：**插件路由注册逻辑单测
  测不到**（单测只验证 APIRouter 本身）——涉及 register_http_router
  的改动必须实机重启验证。相关：pytest 项目根直导的相对 import
  （web_api import messenger）要 try/except 兜底（notifier 同款）。
- **0.5.1 踩坑+修复：并发完成通知丢失**（2026-09-12 作者实机 bug 报告）：
  现象=多进程「仅完成通知」触发时刻接近时只达一条（#8/#9 同刻 2/2
  复现；#6 先触发反被丢——agent 正处理前一条通知的唤醒回合）。根因=
  **stream_query 不向 task_tracker 登记**（running 只有 console 路径
  attach_or_start 写）→ run_wake 忙检对信使自身并发失明 → 同 session
  并发多个 agent 回合（未定义行为）。修复=`_SESSION_GATES` 会话门闩
  （键四元组 agent/channel/user/session）：locked 检查→acquire 同步
  原子（asyncio 单线程无 await 间隙），撞锁回 busy → notifier 复用
  30s×20 重试；finally 释放（完成/失败/超时全覆盖）。附：周期快照
  「0m50s 而非 0m30s」不是 bug——sleep 从注册时刻起算，注册前进程已
  跑 ~20s（报告判断「行为可解释」正确）。教训：**忙检依赖的信号源
  要验证「谁在写」**——tracker 是 console 专写的，信使不能白嫖。
- **0.6.0 已实施：会话聚合器**（2026-09-12 作者设计拍板，当日闭环）：
  语义=同会话通知进累积器（内存态，宿主关/崩即丢无恢复——作者明确）
  → 首条通知启动 flusher 睡 3s（FLUSH_WINDOW_SECONDS）聚合 → 忙则
  3s 粒度忙等**无上限永不放弃**（期间新通知继续累积，重试批次含新
  到者）→ 空闲取走全部聚合一条投出（标头「【进程通知聚合 ×N】」+
  分隔线；console=一气泡+一唤醒；IM=一信使回合）。**结构简化**：
  `_try_wake/_wake_via_messenger` 单次化（`_wake_once/_messenger_once`
  三态 ok/busy/fail），删 30s×20 重试循环——重试节奏单点归 flusher。
  气泡时序=唤醒 ok 才发（busy 重试不刷屏）；fail 消费本批不重试。
  flusher 生命周期=items 空 return + flusher_task=None，新通知懒启动。
  **实现坑**：deliver 的 key 是四元组（+channel），_deliver_once 拆包
  必须 key[:3]（首跑 too many values to unpack 炸了 flusher）。聚合器
  天然串行化同会话投递（0.5.1 gate 的上层加固）。**子 agent 盲审**（零
  上下文 10 项清单全 PASS，可发布）：4 低危已闭环——messenger 三处
  「30s×20」过时注释修正、notifier 重复注释行删除、补 flusher 异常
  路径测试（items 保留+task 复位+懒启动再投）；dict 永不回收记录为
  已知权衡（受会话数约束，符合内存态拍板）。156+4 测试。
- **0.6.1 已实施+实机闭环：notice 批量注册**（2026-09-12 当日设计→落地→复审→冒烟）：
  语义三轮迭代定稿：逐行报告→同类项分组→**三段式**（作者拍板）：固定三段
  「已生效→不存在→已结束」按序拼接、空段跳过，单/批/混合共用 _build_text
  （一个函数三个 if 零特例）；**逐个独立校验（部分成功语义）**：有效编号照常
  注册，无效编号单独报告不连坐；**有生效即 success、全失败才 error**（作者
  拍板；区别于 wait 的 all 语义，同插件两种批量语义并存合理）。批量全成功
  一行枚举；「新注册 vs 幂等更新」合并为「已生效」；单进程旧文案退役统一。
  实现：归档（oks/missing/ended）与注册均无 await 无并发缝隙；模式文本复用
  MIN_INTERVAL_SECONDS。**教训×2**：①凭记忆重写旧文案差点丢「进程 」前缀——
  行为等价性核对必须 `git show HEAD:file` 逐字比对；②测试断言把一行枚举误写
  成每进程一行（实现没错断言错）——debug dump 实值核对再改。**零上下文终审
  （第三轮）**：A-E 全 PASS（契约 7 条逐核对、schema 与 docstring 逐字一致、
  170+4 复现）；F 组扫出存量规约违规（真实名称字样一行，历史提交遗留）已修——
  **真实名称全仓 grep 应为发布终审固定项**。装机实机冒烟 5 项命中 + killed
  聚合 ×2 E2E（投递等 agent 回合结束，忙等时序正确）。170+4 测试。
- **macOS zsh 分支未实机验证**（Linux 已 Debian 37/37 核销，同 POSIX 路径风险低）。
- 0.6.1 复审遗留测试缺口（轻微不阻塞，后续版本补）：编号 0/负数路径、interval=30 边界、已注册 900→改 0 的反向更新、exit=None 理论路径（实际不可达）。
- 远期组：PTY 双后端、`qwenpaw:chat-reload` 上游需求、周期通知 token 实测、气泡 60s 过期补偿、run_at workspace 级键漂移、「按 OS PID 操作任意进程」搁置。
- 多 agent 真机并发隔离未测（单测+子代理双向不可见已过）。
- 通知投递最终形态（0.6.0 实机闭环）：全部会话统一「聚合器」——3s 窗口聚合一口气投递，忙等无上限（内存态，宿主关/崩即丢）。console=聚合气泡+单唤醒回合（agent 亲验）；非 console=信使回合回复送回 IM（wecom 作者实测）。0.5.1 gate 保留为 API 直调的兜底防并发层。
- **长忙等 + 周期通知聚合出 N 份同快照（已由 A+B 修复，保留作回归背景）**：busy 重试按设计把 survivors 放回队首并继续累积新周期通知（`test_notifier_aggregate` 钉死），旧实现 `PendingNotice.render()` 对 `kind="periodic"` 延迟到投递时刻才 `build_periodic_text`；会话长时间忙、空闲那一刻一次性渲染全批时，N 条待发周期通知全部取到同一时刻的 `elapsed()` 与日志尾部，产出 `【进程通知聚合 ×N】` 下 N 份逐字节相同文本（实机 ×25：900s 周期、约 6h20m 忙等）。不是重复入队竞态。A+B 落地＝周期通知入队即固化快照（时间戳为入队时刻，非投递时刻）+ 同会话同进程待发周期条目折叠为最新一条（接入 `deliver` 与 busy 整表替换两处）+ 周期快照构建 per-tick I/O 异常隔离；7 条回归用例钉死，未热装。
