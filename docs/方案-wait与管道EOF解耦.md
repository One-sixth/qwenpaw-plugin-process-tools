# 方案（v3，三轮复审后定稿）：wait / spawn 与 stdout 管道 EOF 解耦

> 演进：v1 假设「asyncio `proc.wait()` 不等管道」被证伪；v2 改用轮询发布终态，
> 但 `wait_for` 超时兜底会把**仍活着**的进程标 failed 并逃过 `shutdown_all`
> 产生孤儿，且二次 cancel 丢终态。v3 把终态发布彻底隔离到独立任务，
> 只认 `proc.returncode`（进程真退出才置位），移除超时兜底。纠错证据见文末。

## 问题与根因

现象：主进程已退出、输出已落盘，但 `wait` / `exec` 前台卡到 timeout，`check`
显示 `running`，完成通知延后。孙进程继承 stdout 写端且活着 → reader 读不到 EOF。

实锤（CPython 3.13.13 Win / 3.13.5 WSL，孙进程 `sleep(4)` 持写端）：

| 观测点 | Windows | WSL |
| --- | --- | --- |
| `proc.returncode` 置位 | 0.042s | 0.029s |
| `proc.wait()` 返回（有/无 reader） | 4.089s / 4.072s | 4.038s / 4.038s |
| `stdout.read()` 到 EOF | 4.089s | 4.036s |
| 轮询 `proc.returncode` | 0.105s | 0.042s |

CPython `base_subprocess.py` 事实：`_process_exited()` 在 waitpid 完成时**同时**
置 `_returncode` 与 `_proc.returncode`（不等管道）；但唤醒 `_exit_waiters` 的
`_call_connection_lost()` 只在 `all(p.disconnected for p in pipes)` 时触发。
所以 `proc.wait()` 等的是「waitpid **且所有管道 disconnected**」，与是否有
reader task 无关。解耦钥匙是 `proc.returncode`，不是 `proc.wait()`。

## 目标与非目标

目标：主进程退出后 `wait` / `exec` 前台 / 完成通知亚秒级返回；**绝不因为管道
EOF 未到、等待方超时或取消而谎报终态**；不回退 S1（reader 异常不得谎报成功）、
取消重抛纪律、多等待者安全。

非目标：不改 `detach=True`（DEVNULL 无管道）、杀进程语义、输出格式、
`read_output` 稀疏读、`wait` 超时不杀契约、`get_mem_log_tail_chars` 内存日志模型。

## 设计

### 核心结构（v3）

把「终态发布」从 `_monitor` 里彻底拆出为独立任务 `_watch_exit`：
**只轮询 `proc.returncode`，进程真退出才发布终态**。reader 异常处理放在
`_reader_task` 的 done callback 里。两者互不阻塞。

- 没有 `wait_for` 超时兜底 → 不会出现「活进程被标 failed、逃过 `shutdown_all`
  成孤儿」；杀进程失败时 `returncode` 不置位、状态保持 `running`，
  `shutdown_all()` 仍会杀它。
- `_watch_exit` 的取消分支是同步的（`_emergency_stop()` + `_close_log()` + 重抛），
  无 await 窗口 → 二次 cancel 不会丢终态/漏关句柄。不主动 cancel reader：
  子进程被杀后管道写端关闭，reader 自然读到 EOF；主动 cancel 会在 Windows
  Proactor 下留下 unclosed transport 告警。

### 具体改动（`manager.py`）

**新增常量**：`RC_POLL_INTERVAL = 0.02`（20ms，实测终态延迟约 50ms，
比 10ms 少一半唤醒；长驻进程约 50 wakeups/s，可接受）。

**`start()`**：

```python
self._exit_future = asyncio.get_running_loop().create_future()
self._reader_task = asyncio.create_task(self._read_loop())
self._reader_task.add_done_callback(self._on_reader_done)
self._monitor_task = asyncio.create_task(self._watch_exit())  # 变量名不变，函数换掉
```

**`_watch_exit()` 新增（替代原 `_monitor()`）**：

```python
async def _watch_exit(self) -> None:
    """终态只由 proc.returncode 驱动：进程真退出才发布，绝不因管道未关而谎报。"""
    assert self._proc is not None
    try:
        while self._proc.returncode is None:
            await asyncio.sleep(RC_POLL_INTERVAL)
        self.exit_code = self._proc.returncode
    except asyncio.CancelledError:
        # 应用关闭/测试收尾：同步兜底杀进程，硬纪律重抛。
        # 全同步，无 await 窗口 → 二次 cancel 不会跳过清理。
        # 不主动 cancel reader：子进程被杀后管道写端关闭，reader 自然 EOF；
        # 主动 cancel 会在 Windows Proactor 下留下 unclosed transport 告警。
        self._emergency_stop()
        self._close_log()
        raise
    except Exception as e:  # noqa: BLE001
        # 意外异常：不发布终态（进程可能还活），保持 running 让 shutdown_all 能杀
        logger.warning("proc #%d watch_exit 异常：%s", self.num, e)
        self._emergency_stop()
        self._close_log()
        raise
    self.finished_at = time.time()
    self.status = status_for_exit(self.exit_code, self._killed_by_us)
    if self._exit_future is not None and not self._exit_future.done():
        self._exit_future.set_result(self.exit_code)
    for listener in list(self._listeners):
        try:
            asyncio.create_task(listener(self, "exit"))
        except Exception as e:  # noqa: BLE001
            logger.warning("proc #%d listener error: %s", self.num, e)
    # 日志句柄由 reader done callback 关闭：reader 可能还在读孙进程残留输出。
```

**`_on_reader_done()` 新增（S1 语义迁移到这里）**：

```python
def _on_reader_done(self, task: asyncio.Task) -> None:
    """reader 结束回调：异常则同步杀进程（S1 不谎报成功），并关日志句柄。"""
    if task.cancelled():
        self._close_log()
        return
    exc = None
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        pass
    if exc is not None:
        logger.warning("proc #%d reader 异常，终止子进程：%s", self.num, exc)
        self._killed_by_us = True
        self._emergency_stop()
    self._close_log()
```

**`_read_loop()` 保持原样**（异常上抛，由 callback 捕获）。日志句柄由 callback
在 reader 真正结束时关闭；reader 长挂时句柄也长挂——与现状资源占用相同，
不是回归，且 `_write_log` 在句柄为 None 时直接 return，不误报 `_log_lost`。

### 残段语义（不改动）

`get_mem_log_tail_chars()` = 落盘正文 + `pending_display()` 实时残段。
**不在终态发布前手动 flush**：那会把半行补 `\n` 落盘、后续字节另起一行。
`Sanitizer.flush()` 只在 `_read_loop` 自然 EOF 时调用（保持原样）。

### 并发与取消纪律

- `wait()` 的 `shield(_exit_future)` 不变，多等待者安全不变；
- `_watch_exit` 取消分支全同步，二次 cancel 不丢终态、不漏关句柄；
- reader 异常 → callback 置 `_killed_by_us` + 同步杀进程；若 returncode 因杀失败
  不置位，状态保持 `running`，`shutdown_all()` 仍能杀，绝不产生孤儿；
- reader 异常与 returncode 同轮置位的窄竞态：进程已退出，按 exit_code 映射；
  日志可能缺尾但无活孤儿，属可接受边界；
- `_watch_exit` 不依赖 `_reader_task`，`_reader_task=None`（单测直调）不崩；
- 轮询间隔 20ms：终止延迟约 50ms，远低于 1s 目标。

### 已知边界与取舍

- 不 cancel reader、不关读端：孙进程若长期持管道（daemon），reader task 与日志
  句柄活到孙进程退出。这是「不关读端换零 EPIPE」的代价，与现状占用相同；
  wait 已不再受它阻塞。
- 轮询依赖 `_process_exited()` 置 `proc.returncode`（child watcher 行为），
  Windows 与 POSIX 均已实测；未来 CPython 若改变需重验。

## 测试计划（避开假绿）

新增 `tests/test_pipe_drain.py`：

- 派生持 stdout 的孙进程（sleep 4），`mp.wait(timeout=2)`：
  `rc == 0`、`status == "completed"`（独立字面量）、`dt < 1.5`（与 sleep 4 硬对立）、
  日志含 `PARENT_DONE`（排除零断言假绿）；
- 前台 `exec(timeout=10)` 同场景，断言不是「超时转后台」、耗时 < 2s；
- `process_tools_wait` 同场景，断言不报「仍运行中」；
- 孙进程 0.2s 写一行后**继续持写端**，断言该行进日志（避免「写完就退出」
  让 reader 自然 EOF 而漏测 drain）；
- **HIGH 回归**：reader 正常 EOF 但主进程关闭 stdout 后长跑，断言 `status`
  保持 `running`、`exit_code is None`，绝不标 failed；
- **MEDIUM 回归**：二次 cancel，断言终态未丢、`_close_log` 幂等；
- 重跑 `test_reader_death_kills_child_not_false_finish` 钉死 S1；
- 普通进程回归：末尾无换行输出不丢、多等待者并发安全、超时不杀不变。

实机：Windows + WSL 跑最小复现，断言 `returncode` 亚秒置位、`wait` 亚秒返回、
`stdout.read()` 仍到 EOF（证明只是解耦）。

全量：`pytest tests -n 4 -q`，0 failed；名称扫描全 0。

## 验收标准

- Windows/WSL：孙进程 sleep(8) 时 `wait` / `exec` 前台亚秒返回；
- S1 四断言、取消重抛（含二次 cancel）、杀进程语义、多等待者均无回退；
- **无活进程被标终态的孤儿**；无 `_log_lost` 误报、无 EPIPE/SIGPIPE；
- 现有全部测试 0 failed；CHANGELOG 同步，不写测试通过数、不写发布日期。

## 复审纠错记录

- **v1 → v2**：两路复审指 v1 的 `proc.wait()` 前提错误；源码 + Win/WSL 实测
  「有/无 reader 均卡 EOF」，cancel reader 不唤醒 wait。
- **v2 → v3**：复审指 v2 的 `wait_for(shield(exit_task), KILL_GRACE+2)` 超时取
  `returncode=None` → `status=failed`、进程仍活、`shutdown_all()` 只杀
  `running` → 孤儿（实测 `alive=True`）；二次 cancel 时 `gather` 抛 CancelledError
  跳过 `_close_log()` → 终态丢失、句柄泄漏；reader 与 exit 同轮异常漏判。
  S1 四断言本身在 v2 下 PASS（精确复测确认，此前 FAIL 是实验漏 `-u`）。
- v1 的「listener 前 flush 残段」假设已证伪：`get_mem_log_tail_chars()` 本就
  自动拼 `pending_display()`，提前 flush 破坏半行语义。
## v4 变更（作者裁决：目标进程退出后 cancel reader + 关读端）

裁决：目标进程结束后不保留 reader 抽水，直接 cancel reader 并关闭 stdout 读端。
孙进程若因此收到 EPIPE / SIGPIPE 出错退出，作者明确表示不关心。
这替代 v3 §已知边界里「不 cancel reader 换零 EPIPE」的取舍。

技术要点：`reader.cancel()` **不会**触发 asyncio transport 的 `connection_lost`
（只取消 `read()` 调用），必须显式 `proc.stdout._transport.close()` 才算真正关
读端、释放管道 FD，不让 reader 挂在已弃用的管道上。复审实测：孙进程持写端时
解释器退出仍可能有既有的 `unclosed transport` 告警（v3 固有，功能无影响），
本节不再声称关读端能消除该告警。`_on_reader_done` 的守卫用 `returncode is not
None` 而非 `_exit_future.done()`，消除「rc 已置位但终态未发布」窗口内 reader
异常把 rc=0 误标 killed 的 20ms 竞态。

具体改动：

- 新增 `_drop_reader()`（同步，无 await 窗口）：cancel reader → 显式关 stdout
  transport → `_close_log()`。`getattr` 防御 transport 缺失。
- `_watch_exit()` 发布终态**之后**调用 `_drop_reader()`；取消 / 异常分支同样调用，
  保持全同步、二次 cancel 不丢终态。
- `_on_reader_done()` 加守卫：`_exit_future` 已 done（终态已发布）时，reader 因关
  管道抛的异常不再触发 `_emergency_stop()` / 置 `_killed_by_us`——进程已正常退出，
  不能因为清理动作把它标成 killed。
- 测试调整：原「孙进程在 drain 窗内写一行进日志」的语义被裁决推翻，改为断言
  读端已关、孙进程输出不再进日志；保留亚秒返回、S1、二次 cancel、活进程不误标
  终态等核心回归。

边界：POSIX 孙进程写入已关管道会收到 SIGPIPE（默认终止），可能成为僵尸，由它的
父进程 / init 回收，插件不再管理；Windows 侧写入失败同样随它退出。这是裁决接受的
结果，不算回归。
