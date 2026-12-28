# process-tools 改进调研与实施方案

> 状态：**设计稿**。基线：v0.7.2（2026-11-21 发布 / 热装）。调研日期：2026-12-04。
>
> **唤醒端点迁移注记**：本文流程图中的 `POST /console/chat/task` 为当时设计；现行唤醒已改为 `POST /console/chat`（不写 task_store，根除宿主 2.3.1.post1 的 `<task-notification>` 回执），见《方案-改用console-chat唤醒根除task-notification回执.md》。
>
> **实施状态更新（2026-12-05 续）**：第 2 章注册面 SDK 迁移已完成并热装验证（generation 9，全量 274+7 通过）；**第 3 章超时转后台与第 4 章杀组 P0 已实施并热装验证**（见文末「实施收敛结论」+ 项目 MEMORY / CHANGELOG，四轮子 agent 复审通过）；第 5 章 detach（**已取消**）、第 9 章 Notice 刷新仍后置（注：刷新需求已另案以「气泡事件驱动 + T1/T2 判据」实施，见项目 MEMORY 对应条；本章保留为当时调查案卷）。文档其余章节保留为后续研究底稿。
>
> 目标四项：
> 1. 迁移到新版 QwenPaw 插件 SDK，接入 **cancel** 与**前台工具转后台（offload）**；
> 2. `process_tools_exec` 前台等待超时时**不再杀进程**，自动把进程留在后台；
> 3. 查明 Linux 下「杀托管进程后子进程仍存活」的根因并给出修法；
> 4. 新增 `process_tools_detach`：把已托管的 `#N` 进程转成脱离进程。
>
> 文中宿主源码路径为 `D:\Software\miniconda3\envs\qwenpaw\Lib\site-packages\qwenpaw\...`（实机 2.3.0.post1 / SDK 1.1.0），项目源码路径相对仓库根。

---

## 0. 结论速览

| 需求 | 结论 | 关键约束 |
|---|---|---|
| SDK 迁移（已完成） | 走 agent-tools 已验证的「换皮不换骨」：`register(context)` + `ToolSpec` + 固化 schema + `_wrap` 注入 ToolContext，内部 manager/notifier 零改动；**实际注册 6 工具**（`plugin.py:42-49`、`--check` 输出「6 个工具」） | HTTP router 与 shutdown hook 在 SDK 无公共对应物，走 `context._api`；退出清理最终迁 `api.effect`（收敛结论 D1） |
| cancel | 同时接两层：宿主 coordinator 的 `cancel_event`（带 reason）做**协作停止**；SDK `ToolContext.cancelled` / `CancelledError` 做**强制取消兜底**。取消时杀进程树，转后台时**不杀** | offload 不取消工具协程，只切走聊天前台；不能用「协程还在跑」判定取消 |
| 前台超时转后台 | `exec` 的超时分支由 `mp.kill()` 改为返回「进程 #N 继续后台运行」；`process_tools_wait` 的「超时不杀」语义保持不变 | 宿主 kill deadline 到期仍要杀（协作桥 + CancelledError 双保险） |
| Linux 杀组 | 已实机复现两个独立缺口：① 主进程被回收后 `os.getpgid(pid)` 抛 `ProcessLookupError`，当前代码 `pass` 掉 → **一个都没杀**；② 后代自行 `setsid` 会逃出进程组 | P0 修法：spawn 时缓存 pgid（= pid），杀时直接用缓存值；**P1 `/proc` 扫描与 cgroup 均不做，setsid 逃逸允许它**（作者裁决，见收敛结论 B.4） |
| ~~`process_tools_detach`~~ | ~~移出注册表 + 保留 reader 抽水到日志 + 保留 reaper 回收，返回 OS PID~~ **（已取消，不实现，见收敛结论 D2）**；彻底脱离用现有 `exec(detach=True)` | ~~Windows 脱离强度弱~~ 不再适用 |

---

## 1. 现状锚点

| 文件 | 本次相关的现状 |
|---|---|
| `plugin.py` | 旧 `PluginApi.register(api)`；6 工具 `api.register_tool`；HTTP router 用 `api.register_http_router`；启动清理 `register_startup_hook`；退出杀全部托管进程 `register_shutdown_hook` |
| `manager.py:185-230` | `start()`：POSIX `start_new_session=True`（pid==pgid），Windows `CREATE_NEW_PROCESS_GROUP`；管道 `PIPE/STDOUT`；挂 `_reader_task` + `_monitor_task` |
| `manager.py:307-324` | `_emergency_stop()`：POSIX `os.killpg(os.getpgid(pid), SIGKILL)`，异常全吞 + `proc.kill()` 兜底 |
| `manager.py:403-434` | `kill()`：POSIX 同上，`ProcessLookupError` 分支直接 `pass`（**缺口①**）；Windows `taskkill /F /T` |
| `tools/communicate.py:90-96` | `send_sigkill` 在 `mp.status != "running"` 时直接返回「无需强杀」——主进程已退出但后代还活着时不会杀组 |
| `tools/exec.py:235-290` | 前台 `mp.wait(timeout)`；`rc is None` → `mp.kill()` → 超时错误文案（v0.7.2 已把建议文案移入元信息区） |
| `tools/wait.py` | `all` 语义；超时/取消只毁等待，绝不杀进程（本次**不改**） |
| `manager.py:570-620` | `spawn_detached()`：一次性 `Popen`，stdio 全 `DEVNULL`、新会话、不进注册表——与「事后 detach」是两条路径 |
| `plugin.json` | 版本 0.7.2；无 `sdk` 声明；`qwenpaw_version.min=2.2.0 / max=2.9.0`；`meta.tools` 6 条 |

---

## 2. 新版 QwenPaw 插件体系：源码事实

### 2.1 SDK 与旧 API 的关系

- 宿主 `qwenpaw/plugins/sdk_version.py`：`SDK_VERSION = "1.1.0"`，`validate_sdk()` 只要求 `requested.major == 1 and requested <= host`，声明 `"1.0.0"` 完全够用；`1.1.0` 新增的 `harnesses` 能力本插件用不上，**不要为了追新抬高宿主下限**。
- `PluginContext.register_tool(ToolSpec(...))` 内部仍调旧 `api.register_tool`（`sdk.py:732`）——SDK 是桥接层，不是替代品。
- `ToolSpec` 字段：`name / description / input_schema / handler / enabled / tool_type / target_param / icon / config_fields / timeout`。`enabled` 默认 `False`，必须显式写 `True`。
- `handler(context, arguments)` 位置传参；`ToolResult.text(text, is_error=)` 与旧 ToolChunk 的 `content[0].text` 同形，既有测试断言可透明通过（agent-tools 已验证）。
- 生命周期硬约束：**资源创建只能进 `context.on_activate(callback)`**；`register()` 里碰 `context.resources` 会 `ResourceError`。

> ⚠️ 一个容易踩的语义差异：SDK 的 `context.resources.defer(...)` 在**插件卸载 / 热重载**时执行。若把现有 `_shutdown_all()` 迁进 defer，热装一次就会杀掉全部在跑的托管进程——这与旧 `register_shutdown_hook`（应用退出）语义不同。建议：清理逻辑继续挂 `context._api.register_shutdown_hook`，`defer` 只用于插件自身的任务/资源；这点列入待拍板 D1。

### 2.2 cancel 的两条链路（务必分清）

**链路 A：宿主 coordinator 的协作取消**（`qwenpaw/tool_calls/`）

- `_coordinator.py` 为每个工具调用建 `ToolCallContext`：`cancel_event`、`cancel_reason`（`user / timeout / agent / shutdown`）、`offload_deadline`、`kill_deadline`。
- 用户点停止 / `TaskStop` / 应用关闭 → `ctx.cancel_event.set()` + `cancel_reason`；coordinator 先给宽限期，超时再 `task.cancel()` 强制取消（`_await_grace_or_force_cancel`）。
- 工具侧标准接法见 `agents/tools/shell.py`：起一个桥任务 `await ctx.cancel_event.wait()` → 真正停 OS 进程；`finally` 里无条件置停止标志，防止「宽限期内没协作、强制取消又没走到」的漏网。
- `qwenpaw.tool_calls` 公共导出：`get_call_context()`、`cancellable_wait()`、`arm_kill_deadline()`、`effective_timeout()`、`COORDINATOR_OWNED_EXEC_TIMEOUT_SECS`。无 coordinator 时（SDK 直调 / 单测）这些函数自然回落，插件必须能两种环境都跑。

**链路 B：SDK ToolContext 的取消态**（`qwenpaw/plugins/tools.py:99`）

- `context.cancelled` = 当前 task `cancelling()`；`context.check_cancelled()` 为真时抛 `asyncio.CancelledError`。
- 它反映的是**任务已被取消**，不是 coordinator 的协作信号。coordinator 只置 `cancel_event` 的宽限期内，`context.cancelled` 可能仍是 `False`；所以只看 SDK 这一层会漏掉协作窗口。

**前台转后台（offload）不是取消：**

- `console.zh.md:503-512`：设置里可选「保持前台执行 / 自动转入后台」；也可通过 `/api/console/tool_calls/{id}/background` 或内置命令把某个调用转后台（`OffloadReason.USER`）。
- coordinator 在 offload 时**不取消工具协程**：把 `background_task` 留在后台继续跑，前台先回一条「已转入后台，完成后会通知你」并挂 `on_offloaded` 回调；完成后用 `make_offload_hint_msg()` 把结果作为 system 提示喂给模型。
- 推论：插件工具**不能**用「工具调用被 offload」当作杀进程的理由；也**不能**在 offload 后依赖聊天前台继续输出。进程必须由插件自己的注册表维持生命，等它自然结束时返回结果即可。

**责任矩阵（建议写入插件文档）：**

| 事件 | 进程如何处理 | 依据 |
|---|---|---|
| 用户点停止 / `CancelReason.USER` / `AGENT` / `SHUTDOWN` | 协作桥调用 `mp.kill()`；再抛 `CancelledError` | 不留孤儿 |
| 宿主 kill deadline（CancelReason.TIMEOUT） | 同上 | 执行上限，必须终止 |
| 自动/手动转后台（offload） | **不杀**，进程留在注册表继续跑 | 工具协程未取消 |
| `exec` 自己的 `timeout` 到期 | **不杀**，返回「已转后台」 | 本次需求 |
| `process_tools_wait` 超时 | 不杀（既有语义） | W1/W3 裁决 |

### 2.3 迁移清单（照 agent-tools 样板）

1. `plugin.json`：加 `"sdk": {"version": "1.0.0", "capabilities": ["tools"]}`；`qwenpaw_version.min` → `2.3.0`，`max` → `2.99.0`；~~`meta.tools` 增 `process_tools_detach` 一条~~ **（已取消，detach 不实现；实际 6 工具）**。
2. `plugin.py`：`register(self, context: PluginContext)`；每个工具 `ToolSpec(..., enabled=True, tool_type="shell", target_param=...)`；模块级保留 `plugin = ProcessToolsPlugin()`（probe 硬要求）。
3. schema：沿用现有 docstring 生成一次并**固化**到 `schemas.py`（唯一正式来源，`additionalProperties=False` 含内）；`show_tool_schema.py` 改为常量导出 + `--check` 模式，刷新 `tools_schema.json`。不做 docstring↔常量双向锚定。
4. handler 适配：`_wrap` 解包 `arguments` 回 kwargs；把 SDK `ToolContext` set 进 `utils._CALL_CTX`（finally reset），`session_key()` 优先读注入值——`ToolContext` 有 `workspace_id`（= agent_id）与 `session_id`，**没有 `user_id`**，用户维度仍需内核 contextvar 补齐（注记保留）。
5. 结果封装：`make_error/make_success` 返回 `ToolResult.text(...)`；测试断言基本无需改。
6. 资源：`on_activate` 里做启动清理（30 天日志 / 死会话）与 manager 的 `resources` 注入；见 D1 决定退出钩子归属。
7. TestHost 集成测试：`host.load()` 会删插件目录在 `sys.path` 的同值条目，`host.close()` 会清同目录扁平模块——driver 必须做 `sys.modules` 快照恢复（只清 `plugin_*` 前缀，别清 C 扩展包），`conftest` 开头确保项目根在 `sys.path`。
8. 体检基线：报 `private-import` 属换皮不换骨的已知代价（HTTP router / shutdown hook / 宿主 contextvar），加载器不跑 compliance，不阻断。

---

## 3. 前台 wait 超时 → 自动转后台

### 3.1 现状

`exec(background=False)` 调 `mp.wait(timeout)`；`rc is None` 时 `await mp.kill()`，返回 `make_error("命令执行失败：等待 N 秒超时，进程已被终止…")`。这是 v0.1.0 起的既有契约，现在与「转后台」目标冲突。

### 3.2 目标状态机

```
spawn ──前台 wait──┬─ 正常退出 → 原成功返回（不变）
                   ├─ 工具协程被取消（cancel_event / CancelledError）→ kill → 上抛/取消返回
                   ├─ exec timeout 到期 → 不 kill → 返回「#N 继续后台运行」success
                   └─ 宿主 offload → 协程继续等；之后走上述任一分支，结果由后台 hint 送回模型
```

### 3.3 实现要点

- `exec` 前台分支把等待改为「三段竞速」：

```python
ctx = get_call_context()          # 无 coordinator 时返回 None
async def _on_cancel():           # 协作取消桥
    if ctx is not None:
        await ctx.cancel_event.wait()
waiter = asyncio.create_task(_on_cancel()) if ctx is not None else None
try:
    rc, cancelled = await _wait_race(mp, wait_timeout, waiter)
finally:
    if waiter: waiter.cancel(); await asyncio.gather(waiter, return_exceptions=True)

if cancelled:
    await asyncio.shield(mp.kill())
    raise asyncio.CancelledError("tool cancelled")   # 让宿主按 cancel reason 收口
if rc is None and wait_timeout is not None:
    return _background_on_timeout_message(mp, timeout)  # 不 kill
```

- `_wait_race` 内部仍用 `mp.wait(timeout=...)`（它已用 `shield` 保护共享 `_exit_future`，多等待者安全），返回 `(rc, cancelled)`；**唯一杀点在 `if cancelled` 分支**——`shield(mp.kill())` 后抛 `CancelledError`，外层 `except asyncio.CancelledError` 只做 `raise`、不再二次 kill（复审 M4：现有 `exec.py:274-282` 的 except 也杀一次，重叠会双 `killpg` + 双 `wait(KILL_GRACE)`，须整体改写 try 结构）。
- **不要**调用 `arm_kill_deadline(ctx, timeout)`：那会让 coordinator 在插件自己的超时点把工具判为 TIMEOUT 取消并杀进程，抵消本次改动。插件超时只负责「转后台」；硬上限由宿主 coordinator 的 timeout/offload 配置决定（`_coordinator.py:128-131,163-165,675-678`，与插件 timeout 无关，转后台进程可能存活远超插件 timeout）。
- `process_tools_wait` 不动：它等的是已存在的后台进程，本来就不杀。

### 3.4 文案草案（元信息区 / 输出段分离，沿用 0.7.2 布局）

```
进程 #N「label」前台等待 {timeout} 秒超时，已转入后台继续运行（pid={pid}，status={mp.status}）
命令：…
shell="…"
stdin/stdout/stderr encoding="…"
日志：{log_path}
后续：process_tools_check({N}) 看状态 / process_tools_wait({N}) 继续等 /
      process_tools_notice({N}) 挂完成通知 / process_tools_communicate({N}, send_sigkill) 主动终止
————以下为输出末尾————
<tail 20 行>
```

- 成功语义（`make_success`）而非 `make_error`：进程没失败，只是等待结束。
- 空输出仍走 `（无输出）` 占位，不加分隔线（对齐 0.6.6/0.7.2 裁决）。
- 这是**破坏性变更**：依赖「超时自动杀进程」的调用方要改成显式 `send_sigkill`；Release notes 必须点名。

---

## 4. Linux 杀进程组：实测、根因与修法

### 4.1 实机复现（本机 WSL2，kernel 6.18，Python 3.13）

复刻插件的 spawn/杀法：`Popen([...], start_new_session=True)`，脚本 `sleep 300 & echo $! > /tmp/pt_gpid; ...`。

| 实验 | 杀法 | 结果 |
|---|---|---|
| A 主进程存活 | `os.killpg(os.getpgid(pid), SIGKILL)` | 孙进程 DEAD ✅ |
| B 主进程已退出、未回收 | 同上 | 孙进程 DEAD ✅（zombie 仍可 `getpgid`） |
| B2 主进程已 `wait()` 回收 | 同上 | **孙进程 ALIVE** ❌ — `getpgid` 抛 `ProcessLookupError`，当前代码 `pass` 掉，一个都没杀 |
| C 主进程已回收 | `os.killpg(pid, SIGKILL)`（缓存 pgid） | 孙进程 DEAD ✅ |
| D 孙进程自己 `setsid` | 缓存 pgid 的 `killpg` | **孙进程 ALIVE** ❌ — 已不在原进程组 |
| 环境探测 | `/sys/fs/cgroup/cgroup.kill` | 存在但 `--w------- root root`，uid 1000 不可写；`systemd-run` 在，但 `0::/non-systemd` |

对应插件现状：`manager.kill()` 的 `ProcessLookupError: pass` 正是 B2；`communicate(send_sigkill)` 的 `status != running → 无需强杀` 会在主进程已回收时直接放弃。两条路径都能留下活着的后代。

### 4.2 根因

1. **用运行时的 `getpgid(pid)` 而不是 spawn 时已知的 pgid**。POSIX `start_new_session=True` 已经保证 `pgid == pid`；主进程一旦被 `wait()` 回收，`getpgid(pid)` 必然 `ESRCH`，此时组里可能还有成员。
2. **异常处理把「杀失败」当成「无需杀」**。`ProcessLookupError: pass` 违反「未知分支显式报错/兜底」纪律（本次修）；`status != running → 无需强杀` 作者裁决保留（非 bug——主进程已回收时 status=completed，本就不在该路径强杀，见收敛结论 A.3），不计入本次修改。
3. **进程组 ≠ 整棵树**。后代调用 `setsid()` / `setpgrp()` 后会离开本组（常见：`nohup`+shell job control、守护化程序、部分 runner）；`killpg` 天生到不了。
4. Windows 侧 `taskkill /F /T` 按父子关系杀树，也到不了主动脱离父链的进程；QwenPaw 内置 shell 工具用 **Job Object + `KILL_ON_JOB_CLOSE`** 补这一层（`agents/tools/shell.py:104-225, 825-831`），可作为对照。

### 4.3 分层修法

**P0（必做，小改动）：缓存 pgid + 不吞失败**

```python
# ManagedProcess.__init__(): 先初始化（复审 L1）
self._pgid: int | None = None

# ManagedProcess.start(): POSIX
kwargs["start_new_session"] = True
...
self._pgid = self._proc.pid        # spawn 成功后 == pgid，锁定到对象上

def _kill_group(self, sig) -> str:
    if os.name != "posix" or self._pgid is None:
        if os.name == "posix":
            self._proc.kill()          # N4：_pgid 缺失也兜底，不留活孤儿
            return "POSIX 但无缓存 pgid，已 SIGKILL 主进程兜底"
        return "非 POSIX，由调用方 taskkill 处理"
    try:
        os.killpg(self._pgid, sig)
        return f"已向进程组 {self._pgid} 发送 {sig.name}"
    except ProcessLookupError:
        return f"进程组 {self._pgid} 已不存在"
    except OSError as e:
        self._proc.kill()              # N4/M2：EPERM 等仍 proc.kill() 兜底
        return f"killpg 失败（{e}），已 SIGKILL 主进程兜底"
```

- `kill()`：**直接 `killpg(cached_pgid, SIGKILL)`**（沿用 v0.7.2 现状语义，不引入两段式 TERM→宽限→KILL——`send_sigkill` 本就是强杀，两段式系初稿多余设计，已废弃）；`ProcessLookupError` 改为显式回报而非 `pass`。
- `_emergency_stop()` 同步版同样用缓存 pgid（monitor 取消时的同步兜底，不能 await）。
- `communicate(send_sigkill)` 的「非 running → 短路返回」**保留不动**：主进程被 monitor `wait()` 回收后 status=completed，本就不在该路径强杀；残留的 setsid 逃逸后代按作者裁决不管。
- `signal_interrupt(group=True)` 同样用缓存 pgid（`group=False` 走 `os.kill(pid, SIGINT)`，不涉及 pgid，不动）。

**P1（本次不做，作者裁决允许逃逸）：`/proc` 后代兜底扫**

spawn 前快照不好拿，但杀之前可遍历 `/proc/[0-9]+/stat`（注意 `comm` 字段用括号包裹且可能含 `)`，取**最后一个** `)` 之后的字段），以根 pid 为起点做 BFS 得到后代集合；先杀叶子再杀根，杀完再扫一遍处理竞态。能覆盖 setsid 逃逸（PPID 关系仍在），代价是扫描开销与竞态窗口；只作为 `killpg` 之后的补刀，日志写明实际杀了哪些 PID。

**~~P2（可选，不强求）：cgroup v2~~（本次不做）**

把每个托管进程放进独立 cgroup（或 `systemd-run --scope --user`），杀时写 `cgroup.kill`（内核 ≥5.14）可原子杀掉整组所有后代，含主动脱离的。代价：需要 cgroup 委派权限（本机 WSL uid 1000 对 `cgroup.kill` 无写权限），跨平台不可通用。作者裁决：本次不做，无 P1/P2 回落链。

**并发/复用风险**：缓存 pgid 后，若主进程早已回收且 pgid 恰好被新进程复用，理论上有误杀风险；窗口很小但存在，P2 才能根治。日志必须记录 pgid 与实际目标 PID，便于事后追责。

---

## 5. 新工具 `process_tools_detach`

### 5.1 语义定义

把一个**正在运行的托管进程 `#N`** 从插件控制中释放：不再出现在 `list`，`check/wait/communicate/notice` 不再认识它，应用退出/热重载不再杀它；返回 OS PID 与日志路径，之后按系统命令自理。进程**继续运行**，不重启、不换 PID、不换 stdio。

与 `exec(detach=True)` 的区别：`exec(detach=True)` 是**出生即脱离**（stdio 全 DEVNULL、无日志、无 #N）；`process_tools_detach` 是**中途脱离**（保留既有管道/日志/编号历史）。

### 5.2 管道策略（核心取舍）

已运行进程的子进程 stdout 是插件持有的管道读端，事后无法替换成 `/dev/null`（除非 ptrace/gdb 这类侵入手段，不采用）。三个选项：

| 方案 | 做法 | 优点 | 代价 |
|---|---|---|---|
| **A（推荐默认）** | 保留 reader 继续抽水到日志；保留一个只 `await proc.wait()` 的 reaper；移出注册表 | 子进程写 stdout 不 EPIPE；日志连续；回收避免僵尸 | 插件仍持有管道 FD 与两个 task 直到进程退出；宿主进程真正退出后 FD 关闭，之后写入会 SIGPIPE/EPIPE |
| B | 立刻关闭管道读端 | 插件零残留 | 下一次写入就可能把进程 SIGPIPE 杀掉，**不可做默认** |
| C | `exec` 时预约 `detachable=True`：spawn 就用 DEVNULL + 新会话 | 事后 detach 零残留 | 从一开始就没日志/输出，和托管初衷冲突；可作为后续可选项 |

选 A，并在工具描述中明说「脱离后仍由插件保留日志抽水直到进程自然结束；宿主进程退出后该保证失效」。要**绝对脱离**，请一开始就用 `exec(detach=True)`。

### 5.3 状态机与并发

```
running ──detach()──> detached（_sessions 移除，_detached=True）
   │                      │
   ├─ kill 进行中         └─ reaper 等自然退出 → 关日志，无监听回调
   │    → 返回「进程正在终止，不能脱离」
   └─ 已结束 → 返回「状态已结束，无需脱离」
```

- `ManagedProcess` 加 `_detached: bool` 与 `_state_lock: asyncio.Lock`；`detach()` 与 `kill()` 在同一把锁内改状态，避免「正杀着却脱离成功」。
- `_monitor()` 在 `CancelledError` 分支增 `if self._detached: (不 emergency_stop，直接上抛/收尾)`；正常退出后若 `_detached` 则不触发 `_listeners`（通知早已在 manager 侧撤销）。
- `wait()` 已挂起的等待者：让它们继续等自然退出并拿退出码（共享 future 不破坏）；新 `wait(#N)` 因注册表已移除而报不存在。
- 通知：manager 侧调用 notifier 的 `cancel_for_process(num)`（新增），撤销完成/周期注册并清掉聚合器中未投出的通知，避免脱离进程触发唤醒。
- 应用退出：`shutdown_all()` 只遍历注册表，脱离进程不在其中，天然不杀；reaper 随事件循环结束而消失。

### 5.4 平台差异（必须写进 schema）

- POSIX：托管进程本就 `start_new_session=True`，已在新会话中，宿主终端 SIGHUP 不会连坐；方案 A 的生存能力最好。
- Windows：托管进程只设 `CREATE_NEW_PROCESS_GROUP`，**没有** `CREATE_NO_WINDOW`（除非 `hide_window=True`），与宿主共控制台；宿主退出关控制台时仍可能收到 CTRL_CLOSE_EVENT。事后无法改控制台属性。建议：打算日后 detach 的长任务在 `exec` 时就带 `hide_window=True`；真正彻底脱离用 `exec(detach=True)`。

### 5.5 接口草案

```python
async def process_tools_detach(process_id):
    """把托管进程转为脱离进程：不再受本插件托管，返回 OS PID 与日志路径。

    Args:
        process_id: 进程编号 #N（支持 1 / "1" / "#1"）。
    """
```

成功返回：

```
进程 #N「label」已脱离托管（pid=1234）
命令：…
日志：{log_path}（reader 继续抽水到进程自然结束）
该进程不再出现在 list，check/wait/communicate/notice 对它无效；
宿主退出不会被本插件终止。管理请用系统命令（POSIX kill / Windows taskkill /F /T /PID 1234）。
⚠️ 日志抽水依赖当前宿主进程；要完全独立请改用 exec(detach=True) 重新启动。
```

错误返回：不存在 / 非 running / 正在终止 / 已脱离，四类分别给明确文案，不静默成功。

### 5.6 与既有工具的交互清单

| 工具 | 脱离后行为 |
|---|---|
| `list` | 不再出现 |
| `check` | 报「本会话不存在进程 #N」，可提示用日志路径查看 |
| `wait` | 新调用报不存在；已挂起的等待者继续等自然退出 |
| `communicate` | 全部动作报不存在（stdin 不再可写） |
| `notice` | 注册/取消均报不存在；已有注册在 detach 时撤销 |
| `shutdown_all` | 不杀 |

---

## 6. 测试计划

**新增单元测试（pytest，qwenpaw 环境）**

| 组别 | 用例 |
|---|---|
| exec 超时 | **先改写 `tests/test_tools.py:66-95` 两既有用例**（旧契约必红）；改写后：超时进程仍 running；返回文案含 #N/pid/日志且**不含**「已被终止」；输出段仍有分隔线且建议文案在元信息区；空输出走占位；`mp.kill` 未被调用（mock 断言）；取消桥命中仅 kill 一次 |
| cancel | `cancel_event` 置位 → `mp.kill()` 被调用且上抛 CancelledError；`context.cancelled=True` 分支同样；offload（只切后台不置 cancel_event）**不**触发 kill |
| 杀组 P0 | `__init__` 即 `_pgid is None`、spawn 后 `_pgid == pid`；主进程回收后直接调 `mp.kill()` 仍发 `killpg(cached_pgid)`；`ProcessLookupError` 返回明确文案而非静默；通用 `OSError` 仍 `proc.kill()` 兜底；**期望 pid 用独立常量**（不自证） |
| ~~杀组 P1~~ | ~~`/proc` 后代扫描单测~~ **（已取消，P1 不做，见收敛结论 B.4）** |
| ~~detach~~ | ~~注册表移除 / 返回 PID…~~ **（已取消，`process_tools_detach` 不实现，见收敛结论 A / §7 D2）** |
| SDK 迁移（已完成） | TestHost load→**6** 工具注册（`test_sdk_host_registers_6_tools`）→call_tool→schema 额外键 `ToolInputError`→reload→unload；`ToolContext` 注入后 `session_key()` 正确；`ToolResult` 字段兼容；`_wrap` 快照恢复不污染后续测试 |

**实机验收（WSL + 本机）**

1. WSL：`start_new_session` + 主进程回收 + 孙进程 `sleep`，**直接调 `mp.kill()`**（不是 send_sigkill——非 running 短路使该路径不可达），确认孙进程 DEAD（当前必失败 → 修后必过）。
2. ~~WSL：孙进程 `setsid` 逃逸，确认 P1 兜底杀掉~~ **（已取消，允许逃逸，见收敛结论 B.4）**。
3. Windows：前台 `exec(timeout=1, command='ping -t ...')` → 返回后 `check(#N)` 仍 running；`communicate(send_sigkill)` 对 running 进程仍能杀树。
4. 真实会话：工具调用中点「停止」→ 进程树消失、不留孤儿；手动「转后台」→ 进程继续、完成通知正常投递。
5. ~~detach 实机验收~~ **（已取消，不实现）**。

**回归纪律**：改返回文案前全仓 grep 断言点（`tools/`、`notifier.py`、测试）；改 schema 后重生成 `tools_schema.json`；热装后下一回合才生效（工具绑定按回合装配），验收必须开新会话。

---

## 7. 兼容性、风险与待拍板

**破坏性变更**

- `exec` 超时语义由「杀」变「留后台」；旧调用方需显式 kill；**schema 文案同步改**（作者已拍板，见收敛结论 A/C）。
- ~~`send_sigkill` 对非 running 进程从「无需强杀」变为「尝试杀组」~~ **（已取消，短路保留不动）**。
- SDK 迁移后 `min qwenpaw 2.3.0`，2.2.x 宿主无法安装。

**风险**

- 超时转后台可能让无人看管的长任务持续占用资源：**无 `timeout_action` 开关（D3 已定不加）**，只能靠 `notice` 或显式 kill 收口；且宿主 kill_deadline 的上限由 coordinator 的 timeout/offload 配置决定，转后台进程可能存活远超插件 timeout（见收敛结论 C.2）。
- 缓存 pgid 的误杀窗口（见 4.3）；P2 不做，只能接受极小概率。
- ~~detach 后 reader 任务跨热重载存活~~ **（已取消，不实现；现有 `exec(detach=True)` 的 detached 进程本就不进注册表）**。

**待拍板**

| 编号 | 问题 | 状态 / 裁决（2026-12-05） |
|---|---|---|
| D1 | 退出清理走 `_api.register_shutdown_hook` 还是 SDK `defer`？ | **已定**：迁 `api.effect`（消除弃用警告），接受热重载/卸载杀在跑任务，安装一律走 detached |
| D2 | detach 默认管道策略 | **已取消**：`process_tools_detach` 不实现；彻底脱离用现有 `exec(detach=True)` |
| D3 | 是否为 exec 超时保留 `timeout_action="kill"` 开关 | **已定**：不加开关，一律转后台（schema 更干净） |
| D4 | P1 `/proc` 扫描是否随 P0 同批上线 | **已定**：P1 不做，setsid 逃逸允许它（僵尸风险不成立：killpg 连父进程一起杀，init 收尸） |
| D5 | 宿主 SDK 声明版本 | **已定**：`1.0.0`（够用且不抬高宿主下限），不用 1.1.0 |

---

## 8. 落地顺序（建议版本 v0.8.0）

1. ~~**P0 杀组修复 + 回归测试**~~ **（当前推进，待复审后实施）**：缓存 pgid、`kill()` 直接 killpg(SIGKILL)、三处 `getpgid` 替换、WSL 实测闭环。`communicate` 非 running 短路按裁决保留。
2. ~~**SDK 换皮迁移**~~ **（已完成，generation 9 热装验证）**：manifest / plugin.py / schemas.py / utils 注入 / TestHost 集成。
3. **exec 超时转后台 + cancel 协作桥（当前推进，待复审后实施）**：依赖 2 的 ToolContext 注入；改动集中在 `tools/exec.py` 与文案断言；不加 `timeout_action` 开关。
4. ~~**process_tools_detach**~~ **（已取消，不实施）**。
5. ~~**P1 `/proc` 兜底**~~ **（本次不做，允许 setsid 逃逸）**。
6. 全量契约回归 + 子 agent 复审 → 打包热装 → 真机验收 → 发版。
7. **Notice 联动网页刷新机制改造（第 9 章）排在上述事项全部研究 / 实施完成后，另行排期**；本章节当前只记录调查结论与候选修法，不纳入 v0.8.0。

> 本文只做调研与设计，未修改插件任何源码；所有实测数据来自本机 WSL2（2026-12-04）与上面的命令输出。

---

## 9. Notice 联动网页刷新机制调查（后续排期）

> 状态：**仅调查，未改代码、未实施**。排期：等第 3~5 节（SDK / 超时转后台 / 杀组 / detach）全部研究并实施完成后，再单独研究 Notice 部分。
> **后续变更（2026-12-05）**：本章调查所涉自造 `chat-status` 端点已退役移除，官方 `GET /api/chats/{chat_id}/status` 可替代（详见知识库《QwenPaw源码聊天系统架构.md》第十一节）。本章保留为当时调查案卷。

>
> 现象：有时「正常没事」网页也会刷新；有时刷新晚很多，甚至要手动刷新才看到结果。

### 9.1 端到端链路

```
进程退出
  └─ manager listener → notifier._send_completion() 入队
       └─ flusher 睡 3s 聚合 → POST /console/chat/task 唤醒 agent
            ├─ 409 会话忙 → 条目放回队首，每 3s 重试（无上限、永不放弃）
            └─ 成功 → 推气泡（console_push_store，前端 2.5s 轮询显示）
                 → agent 在本 chat 新开一轮 run
                      └─ task_tracker 把该 chat 标 running，
                         并覆盖 workspace 级 _global_last_run_at
前端 frontend/index.js 每 3s 轮询 /api/process-tools/chat-status
  └─ running ∧ 页面发送按钮非 loading ∧ runKey 未刷过 ∧ 距上次刷新 > 15s
       → location.reload()（SPA 冷启动原生 reconnect 接直播）
  └─ 变 idle 后若「这轮刷过但没见过 loading」→ 补一刷看结果
```

关键代码锚点：

| 位置 | 作用 |
|---|---|
| `frontend/index.js` | `INTERVAL_MS=3000`、`MIN_RELOAD_GAP_MS=15000`、`LOADING_CLS=qwenpaw-sender-actions-btn-loading-button`、`tick()` 三段判定；runKey 三标记存 sessionStorage |
| `web_api.py:chat_probe()` | `task_tracker.get_status(chat_id)` 给 running/idle；`get_global_status()["last_run_at"]` 给「run 身份键」 |
| `notifier.py` | `FLUSH_WINDOW_SECONDS=3.0`；`_flusher` 忙等无上限；`_deliver_once` 先唤醒后发气泡（busy 不发气泡） |
| 宿主 `app/task_tracker.py:92-121, 320-340` | `get_status()` 按 chat 查 `_Runs`；`_global_last_run_at` 是 **agent/workspace 全局**，任意 chat 开新 run 都覆盖它 |

**注意：notice 本身不刷新网页。** 气泡只是通知中心 2.5s 轮询显示，聊天历史不因此重拉；真正的刷新是前端脚本看到 `task_tracker` 里本 chat 变 running 后自行 `location.reload()`。若唤醒失败只发气泡，页面会一直不刷新。

### 9.2 延迟构成（实测节奏推算）

| 阶段 | 延迟 | 说明 |
|---|---|---|
| 进程退出 → 通知入队 | ~0 | 完成事件同步入队 |
| 聚合窗口 | 固定 3s | `FLUSH_WINDOW_SECONDS` |
| 会话忙重试 | 3s × N，无上限 | `/console/chat/task` 409 → 放回队列下轮 |
| 前端轮询发现 running | 0~3s | 3s 定时；标签页回前台有 `visibilitychange` 立即 tick |
| 15s 最小间隔抑制 | 最多再拖 15s | `qptLastReloadAt` 存 sessionStorage，跨 reload 生效 |
| 正常端到端 | 最快 3~6s，常见 6~9s | 忙等时更久，无上界 |

### 9.3 两个症状的根因

**「正常没事也刷新」**

1. **runKey 不是按 chat 隔离的**：`web_api.py` 取的是 workspace 级 `last_run_at`。当前 chat 的 run 还没结束、别的 chat 开新 run，`runKey` 就变，`ss(K.reload) !== runKey` 再次成立 → **同一轮重复刷 2~3 次**（前端脚本却自称「每 run 至多一刷」）。
2. **降级键按时桶漂移**：端点拿不到 `last_run_at`（`get_global_status()` 异常被吞或尚无 run）时，前端用 `"t" + floor(now/30000)` 当 runKey；长任务每 30s 换一次键 → 继续重复刷。
3. **落沿补刷是「宁可多刷」策略**：只要本轮没见过页面 loading 态，run 结束就补一刷，即使 SSE 其实已把结果送到页面。

**「刷新晚很多 / 干脆不刷」**

1. 通知侧 3s 聚合 + 409 忙等无上限：忙等期间本 chat 根本不 running，前端没有任何可观测信号，可能晚几十秒以上。
2. 15s `gapOk()` 抑制：刚因别的原因刷过时，落沿补刷被挡下，最多再拖 15s（tick 仍继续，gap 过后会补）。
3. **最坏情况直接丢补刷**：补刷条件是 `ss(K.reload) === runKey`；若本轮 run 期间被别的 chat 改了全局 `run_at`，run 结束时 key 已对不上，补刷条件永不成立 → 这轮结果只能手动刷新才看得到。
4. 气泡 ≠ 刷新：唤醒 fail 时仍发气泡，用户看到气泡却没有回复刷新。

### 9.4 候选修法（按性价比，未实施）

| 优先级 | 改动 | 解决什么 |
|---|---|---|
| P0 | `chat-status` 增加**按 chat 隔离**的 run 身份（该 chat 的 `RunState.start_time` 或独立 run_id），前端改用它；缺失时用固定字符串键，不再用 30s 时间桶 | 同轮重复刷 + 补刷丢失（两种症状主因） |
| P0 | 补刷条件去掉 `ss(K.reload)===runKey`，改独立一次性 `pendingFallback` 标志：直播接管刷后置位、见到 loading 或补刷后清除 | 补刷不再依赖易变 key |
| P1 | `qptLastReloadAt` 按 chat 分键，或切换 chat 时清零 | 跨会话 15s 抑制 |
| P1 | 完成通知跳过 3s 聚合（或缩到 0.5~1s）；忙等加上限，超时发「请手动刷新」气泡 | 通知侧固有延迟与无限推迟 |
| P2 | tick 决策加 debug 日志（running / busy / runKey / gap / 最终动作） | 下次复现可直接定位 |

> 待上述 P0 方案拍板并实施时，需同步刷新 `web_api.py` 返回契约、`frontend/index.js` 的 sessionStorage 键与 0.3.2 版的判据注释，并补「多 chat 并发 run 不重复刷 / runKey 漂移仍补刷 / 15s 跨会话不抑制」三类回归用例。

> **方案已收敛（2026-12-05，作者拍板先存方案、暂不实施）**：见 `docs/方案-减少无效自动刷新.md`。路线锁定「整页 reload」框架内优化；方案 A（改宿主前端 + 重编译做局部刷新）已否定；run 身份改用 per-chat `_runs[chat_id].start_time`（纯读取、不改宿主）；补刷改独立 `pendingFallback` 开关。该文件为本章这一支的落地依据。


---

## 实施收敛结论（2026-12-05 讨论定稿，待子 agent 复审后实施）

> 本节是第 3/4 章的最终执行口径，与正文冲突时以本节为准。所有裁决来自作者 2026-12-05 问卷确认。

### A. 共识事实（已查证，不可推翻）

- `schemas.py` 是 SDK 迁移**新建**文件（未跟踪、git log 无历史）；**`group` 参数从 v0.7.2 起逐字未变**（`git show v0.7.2:tools_schema.json` 实证）。P0 杀组**不碰 schema/参数**；但**超时转后台必须同步 schema 文案**（`schemas.py:10,25`、`tools_schema.json`、`plugin.json meta.tools`、`tools/exec.py docstring` 现写「超时自动杀进程/超时后强杀进程」，行为改后即错误契约）——作者已拍板**待实施时**同步三处并重生成快照（`show_tool_schema.py --check` 届时须全过），撤回初稿「零 schema 变更」表述；当前源码四处仍是旧文案，尚未改动。
- 当前 `manager.kill()` 已是**直接 `killpg(SIGKILL)`**；初稿写的「TERM → 1s 宽限 → KILL」两段式是多余设计，**已废弃**。
- `communicate.py:91-94` 的「非 running → 短路『无需强杀』」**保留**，不再作为 bug。
- `0xc0000142` 弹框（全量 pytest 期间偶发）是本机 Windows 高频 spawn 的 DLL 初始化竞态，**非本插件 bug**，不计入本次实施范围。
- 僵尸风险不成立：`killpg` 连父进程一起杀，孙进程变僵尸后由 init 收养收尸；`setsid` 逃逸留下的是**活孤儿**，不是僵尸。

### B. 第 4 章 P0 最终执行清单（只改实现，零工具参数/schema 结构变更）

1. `ManagedProcess.__init__()`：显式初始化 `self._pgid: Optional[int] = None`（复审 L1：不能只在 start() 赋值，否则单测构造后 mock POSIX 直接调 kill 会 AttributeError，Windows 上该属性永不存在）；`start()` POSIX 分支 `start_new_session=True` 后再 `self._pgid = self._proc.pid`（pgid == pid）。
2. `manager.kill()`：`os.getpgid(pid)` → `self._pgid`，直接 `killpg(SIGKILL)`，`ProcessLookupError` 显式返回文案而非 `pass`；**保留通用 `OSError` → `self._proc.kill()` 兜底**（复审 M2：EPERM 等失败时不能让主进程存活留活孤儿）。`_pgid is None` 时回落 `self._proc.kill()`。
3. `manager._emergency_stop()` 与 `manager.signal_interrupt(group=True)`：同样改用缓存 pgid，`ProcessLookupError` 不再静默；`group=False` 的 `os.kill(pid, SIGINT)` 不动。
4. `communicate(send_sigkill)` 非 running 短路**不动**（复审 H1 处置：缓存 pgid 的修复在该路径不可达，WSL 验收改走直接 `mp.kill()`）；P1 `/proc` 扫描**不做**；P2 cgroup **不做**（本机 uid 1000 无写权限）。
5. pgid 复用误杀窗口：极小概率接受，日志记 pgid + 实际目标 PID 供追责。

### C. 第 3 章 exec 超时转后台最终执行清单

1. 三段竞速：`mp.wait(timeout)` + `ctx.cancel_event.wait()` 协作桥 + timeout；**唯一杀点定在协作桥分支**（复审 M4：`_wait_race` 返回 `(rc, cancelled)`，`cancelled=True` 时先 `shield(mp.kill())` 再抛 `CancelledError`，外层 `except CancelledError` 只做 `raise` 不再二次 kill，避免重复 `killpg` + 重复 `wait(KILL_GRACE)`）；timeout 命中 → `_background_on_timeout_message()` **success** 返回，**不 kill**。`exec.py:274-282` 现有 try 结构须整体改写，不能只贴片段。
2. **不调用 `arm_kill_deadline(ctx, timeout)`**；硬上限由宿主 coordinator 的 timeout/offload 配置决定，与插件 timeout 无关，插件超时后的进程可能存活远超插件 timeout。源码依据（复审 N5 订正）：`_coordinator.py:1120-1160` 的 `_ensure_kill_deadline_for_offload` 用 `_resolve_timeout(ctx.agent_id, ctx.tool_name, None)` 取 bound，`:1161-1172` 的 `_resolve_timeout` 原文「Four-tier: override > per-agent > hook default > global」——**不是**「只在 offload 时按全局 bound 播种」；`:675-678` 是 kill deadline 到期触发 cancel 的分发。风险节已补「无人看管的转后台进程只能靠 notice / 显式 kill 收口」。
3. 不加 `timeout_action` 开关；`process_tools_wait` 不动；破坏性变更需在 release notes 点名。
4. **schema 文案同步**（作者已拍板）：`schemas.py:10,25` 的「超时自动杀进程/超时后强杀进程」改为「超时不杀、自动转后台」口径 → 重跑 `show_tool_schema.py` 重生成 `tools_schema.json` → 同步 `plugin.json meta.tools` 顶层描述 → `tools/exec.py` docstring → `--check` 三处全过。
5. 文案不硬编码 `status=running`（复审 L3：`_monitor` 异步更新 status，超时边缘退出时会撒谎），改文案时动态读 `mp.status`。

### D. 测试与验收要求

- **H2 前置**：`tests/test_tools.py:66-95` 既有两用例（`test_exec_foreground_timeout_kills` / `..._empty_output`）钉住旧契约（`is_error` + `status=="killed"` + `background=True` 文案），必须**改写**为新期望（`not is_error` / `status=="running"` / 新文案锚点 / 无「已被终止」/ 无输出占位）——不改写则全量 pytest 必红、发版闸门失效。
- P0 回归：WSL 实机复现 B2（主进程 `wait()` 回收后孙残留）→ **直接调 `mp.kill()`**（不是 send_sigkill，复审 H1：非 running 短路使 send_sigkill 路径不可达）→ 修后孙进程 DEAD；`send_sigkill` 对 running 进程仍正常杀组；`signal_interrupt(group=True)` 用缓存 pgid；单测 mock 钉住「`getpgid` 不再被调用」与「`ProcessLookupError` 有明确文案」——**期望值用独立固定 pid 常量，不用 `mp._pgid` 自身**（复审 L3 自证测试）。
- 超时转后台：超时后进程仍 running、返回文案含 #N/pid/日志且无「已终止」、`mp.kill` 未被调用（mock 断言）、**取消桥命中仅 kill 一次**（外层 except 不二次杀）、空输出占位、文案布局沿用 0.7.2 元信息区/输出段分离。
- 全量 pytest + `show_tool_schema.py --check`（schema 文案已同步三处，应全过）+ 子 agent 复审已通过，方可打包热装、真机验收、发版。
- 版本仍 0.7.2、未 commit、未发版；由作者决定发版时机。
