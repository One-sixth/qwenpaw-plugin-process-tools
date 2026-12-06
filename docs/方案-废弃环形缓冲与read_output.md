# 方案：废弃 512KB 环形缓冲，`read_stdout` → `read_output`（读日志文件）

> 状态：**方案已多路复审 + 作者五轮拍板，仍未实施**。作者 2026-12-06 拍板方向：环形缓冲废弃；新 action 名 `read_output`；对外口径统一按字符（`read_offset` 字符偏移 + `max_chars`）。五轮收敛：① 残段场景经真实进程模拟证实存在，全工具展示——五轮改为**普通行显示**（克隆+加 `\n`+清洗，无标签）+ **sanitizer.feed 源头折叠 `\r`** 防累积（§3.7）；② 二轮"note 塞真实编号 + `read_offset=N-M` 精确偏移"已撤回，改最短版"用 `communicate read_output` 从头读"（§3.3）；③ 第四/五轮复审的 HIGH/MEDIUM（§3.2 误列删 pending_output、早退分支丢残段、标签语义、schema 说明等）全部补进本文档（§七）。实施前须再过一遍作者确认。
>
> 本方案与当前未提交改动（「日志文件」→「日志」、路径仅超长显示）是**同一批改造的延续**；实施时应一并收口，不分层提交。

---

## 一、背景与动机

当前输出体系有**两套口径**：

| 通道 | 数据源 | 口径 | 容量 |
|---|---|---|---|
| `check` / `wait` / `exec` / notifier | 日志文件（净化后文本） | 字符，取末尾 N 字符 | 无上限（30 天清理） |
| `communicate read_stdout` | 512KB 环形缓冲（原始字节） | 字节偏移，增量续读 | 512KB，旧字节被挤出 |

问题：

1. **双轨认知负担**：README 专设"两者不可混用"对照段，模型/用户要记住哪条命令看哪个口径。
2. **512KB 滑出**：`dropped_bytes` 挤出后历史读不回，`read_stdout` 的"增量续读"承诺有上限陷阱。
3. **H1（本轮复审发现）**：`wait` / 周期通知在日志超长时提示"请用 read 工具读取日志"却不给路径——提示不可落地。**准确成因**：note 是六个调用点共享的，但路径只在 check / exec（×2）/ 完成通知四处补了，wait / 周期通知从来就没有路径（不是"被改成仅超长显示"造成的）。

**作者裁决**：环形缓冲废弃。"读更早数据"改由插件自己的 `communicate read_output` 直接读日志文件——不需要路径、不需要 file_tools，H1 随之消失；路径可安心"仅 check 显示"（配合降低上下文 token 的目标）。

**关于"无换行残段"的裁定（五轮定稿）**：三轮曾判"场景不存在、保持现状"；四轮真实进程模拟证实场景存在（日志空、`pending_output()=='>>> '`、`read_stdout` 读到、`check` 读不到）。五轮作者进一步拍板展示形态：**不要"（尚未换行：…）"标签**，改为把残段克隆+加 `\n`+清洗、作为**普通一行输出**展示（就是普通回车输出的样子）；同时改 `sanitizer.feed()` 遇悬空 `\r` 源头折叠防累积（落盘本就折叠，无历史损失）。定稿：**保留 `pending_output()`，全工具统一支持普通行残段展示**，详见 §3.7。环形缓冲仍废弃。

---

## 二、目标形态

| 工具 | 职责 |
|---|---|
| `check` | 状态 + 净化后日志尾部 + **路径（无条件显示，恢复改动前行为）** + 残段行（§3.7） |
| `wait` / `exec` / notifier | 状态/通知 + 净化后日志尾部（路径按 D3 全移除）+ 残段行（§3.7） |
| `communicate read_output` | **读日志文件全文，字符偏移增量续读**（新 action，取代 `read_stdout`）+ 残段行（§3.7） |
| `communicate write_stdin` / `send_sigint` / `send_sigkill` | 不变 |

输出体系从"双轨"收敛为"单轨"：**一切输出读取都走日志文件，一切口径都是字符**。

---

## 三、详细改动

### 3.1 `read_output` 新语义（核心，破坏性 API 变更）

- **action 名**：`read_stdout` → `read_output`（`ACTIONS` 四元组同步）。
- **数据源**：日志文件 `mp.log_path`（净化后 UTF-8 文本），不再是环形缓冲原始字节。
- **偏移参数**：`read_offset` 改为**字符偏移**（0 = 从文件开头）。"上一次返回的下一偏移"继续可读。⚠️ 这是破坏性变更：旧调用按字节偏移传值会错位——CHANGELOG 与 README 必须显式标注。
- **单次上限参数**：`max_bytes` → **`max_chars`**（默认 8192 字符，上限 65536）。名字与口径一致，不再有"字节上限但读字符"的错配。
- **回显分隔线**：`————以下为净化输出 [{start},{next_offset}) 共 N 字符————`（原为"共 N 字节"）；去掉 `dropped_note`（无缓冲滑出概念）。
- **续读提示**：`（未读完，续读传 read_offset={next_offset}）` 保留。
- **乱码提示 `mojibake_hint`**：不移除。日志以 `errors="replace"` 落盘，U+FFFD 仍在净化文本里，检测照样可做；但 check 已提示过，**read_output 不重复提示**（避免噪声）。理由修正：不是"信息已丢"，而是"不重复"；README/MEMORY 既有"read_stdout 有乱码提示"描述须同步（见 D4）。
- **待换行残段（五轮定稿：普通行展示）**：残段场景经四轮真实进程模拟证实存在。定案：**保留 `pending_output()`，所有输出工具统一支持普通行残段展示**——check / wait / exec 正常 / exec 超时 / notifier 完成 / 周期 / read_output 全部；把残段克隆+加 `\n`+清洗后作为**普通一行输出**（无标签）放在分隔线下方输出段末尾；同时改 `sanitizer.feed()` 遇 `\r` 源头折叠防累积；空时不显示。详见 §3.7。
- **实现契约**（`mp.read_log_from(offset_chars, max_chars)`）：
  - 返回**三元组** `(text, next_offset, total_chars)`——`total_chars` 供"是否还有更多"判断，替代已删的 `total_out`（见 M1）。
  - 用 `open(path, "r", encoding="utf-8", errors="replace", newline="")`—**必须 `newline=""`**，否则 universal newline 把 `\r\n`→`\n` 会改变字符数、偏移错位（见 M2）。
  - **全文读 + 切片**（与 `read_log_tail_chars` / check / wait / notifier 同口径），**不用流式 seek**：UTF-8 流式按字符定位仍要扫前缀字节、IO 也是 O(N)，U+FFFD 映射更不稳，复杂度不划算（D5 已裁定反对流式）。但**加单文件大小闸门**：超阈值（如 32MB）显式报错并提示用 check 看尾部，避免 OOM（见 M5）。
  - 空日志 / 文件不存在：返回 `("", 0, 0)`，回显走"（暂无输出）"占位（与 check 一致）。
  - **必须删掉** `tools/communicate.py:143` 的 `sanitize_full(data, encoding=mp.encoding)`：新数据源是 str，传进去会在 `Sanitizer.feed()` 的 `decode(str)` 处 TypeError；且二次 strip_ansi/collapse_cr 会损坏已净化内容、让 `next_offset` 与实际字符数脱节（见 A 路 H3 / B 路 M4）。
  - `_do_read_stdout` 改名为 `_do_read_output`。
  - **旧字节偏移迁移**：`read_offset` 旧值（字节）在新口径下会静默跳位（中文日志跳过约 2/3）。对 `read_offset > 文件字符总数` 返回显式提示"偏移口径已改为字符，请从 0 重读"；回显头固定标注"字符偏移"（见 M4）。

### 3.2 `manager.py` 删除环形缓冲

删除：`RING_LIMIT`、`READ_CHUNK`（READ_CHUNK 若 `_read_loop` 仍需管道读取块大小则保留为普通常量，但不再属缓冲语义）、`self._ring`/`_ring_bytes`/`_dropped_bytes`/`_total_out`、`_push_ring()`、`get_buffer()`、`dropped_bytes`/`total_out` property。

⚠️ **`pending_output()` 不删**（五轮复审 H1）：它只读 `_sanitizer.get_pending()`、与环形缓冲无关，四轮定稿为全工具 pending 段（§3.7）的核心依赖，删了会 `AttributeError`。

`_read_loop` 简化为：读管道 → `sanitizer.feed(data)` → `_write_log(text)`；EOF 后 `sanitizer.flush()` 补残段（保留，保证末尾无 `\n` 的输出不丢）。

**`tools/communicate.py` 的 import 清理（A 路 H3，删常量后会 ImportError、插件加载失败）**：
- `:8,18` 两处 `from ...manager import RING_LIMIT, get_manager` → 只保留 `get_manager`；
- `:9,19` 的 `sanitize_full` import 删除（§3.1 已说明必须删调用）；
- `:13,23` 的 `mojibake_hint` import 按 §3.1"不重复提示"删除或保留（若 read_output 仍需提示则保留；建议删，check 已提示）。

⚠️ `_write_log` 的"日志写失败降级为丢段 + 告警"逻辑：原文案"后续输出仅存环形缓冲"须改为"后续输出不可恢复"；且仅 `logger.warning` 用户不可见——**须暴露 `mp.log_lost` 状态**，check / read_output 返回里加"日志落盘失败，内容可能缺失"提示，否则静默丢段违反"静默兜底禁止"（见 D6 / A 路 M3）。
⚠️ `manager.py:25` 的 `import collections` 删 ring 后无用，同步删；顶部 docstring `:9-10`"输出三路之两路：512KB 环形缓冲…"过期，改写（A 路 L1）。

### 3.3 `tail_limit_note` 提示改指 `read_output`

`utils.py` 的 `tail_limit_note(total, shown)`——**函数签名不变**（作者三轮拍板，撤回二轮的 num 参数/精确偏移设计）：

```
改前：（日志共 N 字符，以下只输出末尾 M 字符，若要读取更早的数据，请用 read 工具读取日志）
改后：（日志共 N 字符，以下只输出末尾 M 字符，若要读取更早的数据，请用 communicate read_output 从头读取更早的输出）
```

**裁定链**（作者三轮讨论收敛）：
- 二轮曾拍板"塞真实编号 + `read_offset=N-M` 精确偏移"，**现已撤回**，原因两条：① `#N` 是显然的占位符，模型不会原样传参——"照抄报错"的担心不存在；② **`read_offset=N-M` 方向写反了**——`read_offset` 是从文件开头的绝对偏移，被省略的是**开头 [0, N-M)** 段，`N-M` 指向的恰恰是末尾已显示区的起点（重复内容）；正确应是 `read_offset=0` + `max_chars=N-M`。子 agent B 路 H2 的建议本身有 bug，二轮抽验只验了 `#N` 没验算偏移方向，被作者抓出。
- 三轮定稿用**最短版**：`read_output` 的 `read_offset` 默认就是 0 = 从头读，模型只要调 `communicate(action="read_output")`（省略参数）天然就读到未显示的前缀——**不用算偏移、不用塞编号**，note 只把空话"用 read 工具"换成确切工具名即可。
- N、M 数字 note 已给，模型可自行推算"前面还有 N-M 字符"；不再在 note 里塞完整调用示例（避免 note 变长、多进程聚合重复）。
- 六个调用点（check:71 / wait:147 / exec:107,377 / notifier:220,236）共享这一条文案，**自动一致**，H1 消失（提示指明了确切工具，且 read_output 不需要路径）。

### 3.4 `check` 路径恢复无条件显示

**决策点 D3 已定（作者二次拍板）= 选项 A：路径只在 check，其他全移除。**

路径行 `+ (f"\n日志：{mp.log_path}" if note else "")` 实际有 **4 处**（A 路 H1，文档原只列 1 处）：
- `tools/check.py:74` → 无条件给路径（恢复改动前行为）。⚠️ **还要改空输出早退分支 `check.py:68`**：`if not body: return head + "\n（暂无输出）"` 目前无路径——把路径拼进 `head` 才是真无条件（A 路 M6 / B 路 M1）。
- `tools/exec.py:118`（超时分支）→ **移除**路径行。
- `tools/exec.py:381`（正常结束分支）→ **移除**路径行。⚠️ 同时改 `schemas.py` / `exec.py:147` 的 `max_output_chars` 描述"超出则截断并**提示完整日志路径**"（D3 后成假承诺，B 路 H4）。
- `notifier.py:221`（完成通知）→ **移除**路径行（周期通知 `notifier.py:236` 本就无路径）。

⚠️ 验收断言要覆盖**超长分支**：当前"短输出无路径"断言在改动前后都绿，抓不到残留；必须补"超长日志下 exec / notifier 也不给路径"的断言。

结果：路径只在 check 无条件给（想拿路径 = 调 check，规则简单可预测）；其余工具不显示路径，配合 note 引导的 `read_output`，读全文不需要路径。

### 3.5 schema 三件套 + 文档同步

**自动重生成**（`show_tool_schema.py` 只写 `tools_schema.json`，`--check` 只做漂移检测）：
- 改 `schemas.py`（唯一来源）→ 运行 `show_tool_schema.py` 重生成 `tools_schema.json`。

**必须手工同步**（脚本不管，漏了 `--check` 漂移失败 / 文档仍过时，B 路 H4）：
- `plugin.json:51` 的 meta.tools 短描述（手工改，否则 `--check` 报漂移）；
- `schemas.py` / `exec.py:147` 的 `max_output_chars` 描述去"提示完整日志路径"假承诺（D3 后无效）；
- `schemas.py:26` / `exec.py:145` 的 `timeout` 描述"倒数 20 行" → "末尾 N 字符（默认 4096，与 max_output_chars 同）"；
- `max_output_chars=0` 语义写明差异：exec 视为 1、check/wait 为 0=不看；
- `read_offset` 描述："字符偏移。省略或 0=从日志文件开头读；续读传上次回显的 next_offset；单位=字符不是字节"；
- `max_chars` 描述："read_output 单次最多返回的字符数（默认 8192，上限 65536）；与 max_output_chars（日志尾部显示）用途不同"；
- `README.md`：:44/:77/:120 的 `read_stdout` / 环形缓冲表述、:111 乱码提示位置（改为 check/exec 两处，read_output 不再提示）、:123"两者不可混用"整段删除、:31"暂无输出"口径、:111 超时分支分隔线旧名仅改 README 文案（代码 `exec.py:121` 已是纯符号，别去改代码）；
- **残段展示说明（五轮 B 路 M2）**：`README.md` 六工具表附近新增小节、`communicate`/`check` 等 docstring、`plugin.json:51` 短描述补一句——"输出段末尾可能出现未换行残段的普通行快照；它是当前未完成输出的实时镜像，后续换行到达即落盘为完整行、可在日志正文读到，进程结束时补入日志；最多展示 160 字符，不计入 max_output_chars"（避免 LLM 把残段误当程序已完成的结论）；
- `AGENTS.md`:14/:22/:34 三处"环形缓冲/read_stdout"同步；
- `CHANGELOG.md`：新条目标注破坏性变更（action 名 + offset 字节→字符 + 参数名 + 路径策略）；
- `MEMORY.md` / 知识库：实施后按规则六/七融合（不记测试通过数、不记发布状态）；既有"read_stdout 有乱码提示"描述同步。

### 3.6 测试迁移

删除：`test_manager.py` 的 `test_ring_buffer_offset_semantics`（:148）/ `test_ring_buffer_evicts_old`（:164）/ `RING_LIMIT` 导入（:12）等环形缓冲相关用例。

**改写（A 路 H2 / B 路 H3，原清单漏了这些，不改会直接跑红）**：
- `test_manager.py::test_write_stdin_and_read_buffer`（:109）——用 `mp.get_buffer(0, RING_LIMIT)` + `sanitize_full(data, final=False)` 轮询回声，删 `get_buffer` 后崩；改写为轮询 `mp.get_log_tail_chars(...)` 或新 `read_log_from`。
- `tests/test_tools.py::test_communicate_write_read_sigkill`（:213）——`read_stdout` → `read_output`、字节偏移→字符、验证增量续读 + 分隔线。
- `tests/test_exec_params.py` 两处 `read_stdout`（:341/:364）。
- `tests/test_tools.py:53`（超长 exec 断言旧 note 文案"请用 read 工具读取日志"）→ 新文案独立常量断言。
- `tests/test_tools.py:117`（超时超长同上）。
- `tests/test_tools.py:174`（check 短输出断言无路径）→ 改为"check 无条件有路径"。
- `tests/test_notifier_aggregate.py:332-334`（完成通知超长时有路径）→ 改为"不显示路径"。

新增：
- `read_output` 从文件开头读、字符偏移续读正确（含中文多字节）；
- `max_chars` 上限钳制；
- 空日志/不存在日志文件的行为（返回 `("",0,0)` + "（暂无输出）"）；
- 大日志单次读取有 32MB 闸门（超限显式报错）；
- note 文案含 **`communicate read_output` 从左读**字样（独立常量断言，钉死 H1；三轮撤回"真实编号+N-M 偏移"后不再断言这些）；
- **超长日志下 exec / notifier / wait 也不给路径**（钉死 D3，避免假绿）；
- 旧字节偏移超出文件字符数时的显式提示。

变异验证：把 note 里的 `read_output` 改回"read 工具"、把 offset 单位改回字节——对应测试须抓红。


### 3.7 残段跨工具展示（五轮定稿：普通行显示 + sanitizer 源头折叠）

**核心设计（作者五轮拍板）**：不要"尚未换行"标签——把未换行残段**克隆一份、末尾加 `\n`、清洗**，作为**普通一行输出**显示在输出段末尾（就是普通回车输出的样子）。同时改 `sanitizer.feed()` 从源头折叠 `\r`，防残段累积超长。落盘历史不受影响（落盘本就走 `collapse_cr` 只留最后一段）。

#### A. sanitizer 改造（`sanitizer.py`）

- **`feed()` 遇悬空 `\r` 立即折叠 `_pending`**：暂存残段时，若 `_pending` 含 `\r`（且不以 `\n` 结尾），折叠成最后一个 `\r` 之后的内容（进度条只留最新段）。实测：旧行为 `_pending` 累积 51 字符（4 段进度），改造后不累积；且末尾停在 `\r`（后无内容）时折叠为空，不会显示成空行。
- **落盘不重复折叠**：折叠后的 `_pending` 与后续完整行拼接再走 `collapse_cr` 仍安全（实测 `DONE\n` 正常落盘）。落盘历史与旧行为一致（本来就是折叠的），无信息损失。
- 新增展示辅助（`sanitizer.py`，供 mp 层调用）：
  ```python
  def pending_display(pending: str) -> str:
      """克隆残段 + 加 \n + 清洗，作为普通行展示（不动原 pending）。"""
      if not pending:
          return ""
      return apply_backspace(collapse_cr(strip_ansi(pending + "\n"))).rstrip("\n")
  ```
  实测：`strip_ansi` 去 ANSI、`collapse_cr` 折 `\r`、`apply_backspace` 退格；返回单行内容（不含末尾 `\n`）。等价于 `flush()` 的处理但**不清空**原 pending（探针确认原 `_pending` 仍在）。
- `manager.py` 新增 `mp.pending_display()` → `sanitizer.pending_display(self._sanitizer._pending)`；`pending_output()` 保留（返回净化残段，供测试/内部用）。

#### B. 展示辅助函数（`utils.py`）

```python
def pending_line(mp) -> str:
    """有未换行残段时返回普通展示行，否则空串。"""
    text = mp.pending_display()
    return escape_ctrl(truncate_line(text, 160)) if text else ""
```

- 显示层 `escape_ctrl`（剩余控制字符）+ `truncate_line(160)`（超长防 token 膨胀）；净化已在 `sanitizer.pending_display()` 完成，不重复净化。
- **截断顺序**（五轮复审 L3）：先 `truncate_line` 后 `escape_ctrl` 会让 `\t`→`\\t` 膨胀超 160，故采用 `truncate_line` 在 `escape_ctrl` 之前（如上方写法，最终可能被转义轻微超长但可接受；若严格守 160 则先转义再截）。

#### C. 接入位置与早退分支（五轮复审 H2，四轮遗漏的 8 处必须补）

**位置**：分隔线**下方**输出段末尾，作为普通一行（无标签）。**空输出早退分支也要拼**——这正是残段场景的核心（进程输出 `>>> ` 不换行 → 日志空、pending 非空 → 命中早退）：

| 工具 | 非早退拼装处 | 早退分支（必须补 pending_line） |
|---|---|---|
| `check` | `:72-78` body 后 | `:66`（`chars==0`）、`:68`（`if not body` → "暂无输出"） |
| `wait::_describe` | `:148` body 后 | `:143`（`max_chars<=0`）、`:145-146`（`if not body`） |
| `exec` 正常 | `:384` 输出段末尾 | `:386` else "（无输出）" 分支 |
| `exec` 超时 | `:108-121` out_part | `:109` else "\n（无输出）" 分支 |
| `notifier` 完成 | `:223` body 后 | `:224` "（无输出）" |
| `notifier` 周期 | `:237` body 后 | `:235` "（暂无输出）" |
| `read_output` | `:155-165` 回显末尾 | `:144-149` `if not data` "无新输出" 早退 |

- **生命周期**（五轮复审 M3）：运行中的 pending 是当前未换行尾部的快照；后续换行到达即落盘为完整行（出现在 check/read_output 日志正文），pending 随之更新/清空；进程结束 `flush()` 补入日志、pending 清空。它不是独立保存的内容，下一次通知可能已变化或消失。
- **排除项**（五轮复审 L1）：`exec` 后台启动回执、`list`、`communicate` 的 write_stdin/sigint/sigkill 回执均无输出段，不接 pending（合理）。
- **多进程 wait**：每个 `_describe` 块各显各的 pending（每进程块独立拼装）。
- **import 同步**（五轮复审 M4）：check/wait/exec/notifier/communicate 五个工具的 `try/except` 双导入分支各加 `pending_line`。

#### D. 测试与变异

- 构造带 pending 残段的 mp（给 sanitizer.feed(b'>>> ')），逐个工具断言输出段**末尾含普通行 `>>>`**（无标签）；空 pending 不显示；
- **空日志 + 有 pending** 的早退用例（check/wait/notifier/read_output 的"暂无输出"分支仍显示残段行）——钉死 H2；
- ANSI/退格/`\r` 折叠后展示正确；`\r` 结尾不显示空行；超长截断 160；
- feed 折叠 `\r` 用例：多段进度后 `_pending` 不累积；落盘 `collapse_cr` 不重复折叠出错；
- **变异验证**：把 pending_line 接入删掉、把 feed 折叠去掉、把截断去掉——对应测试须抓红。


---

## 四、决策点清单（供复审）

| 编号 | 决策点 | 最终裁定（复审后） |
|---|---|---|
| D1 | `read_offset` 口径 = 字符偏移 | 是；另加旧字节偏移超限的显式提示（A 路 M4） |
| D2 | `max_bytes` → `max_chars` | 是；schema 硬拒绝旧名是显式失败，可接受 |
| D3 | 非 check 工具的路径 | 全部移除（作者二次拍板）；补 4 处路径行 + check 空输出分支 |
| D4 | `mojibake_hint` | **不移除**（理由修正：U+FFFD 仍在净化文本，但 check 已提示→read_output 不重复）；同步 README/MEMORY 旧描述 |
| D5 | 大日志读取 | **全文切片 + 32MB 闸门**（反对流式：IO 仍 O(N)、U+FFFD 映射更不稳） |
| D6 | `_write_log` 失败告警 | 改文案 + 暴露 `mp.log_lost` 给 check/read_output（否则静默丢段违反规则） |

---

## 五、风险与回退

- **风险 1（破坏性）**：外部若已有脚本依赖 `read_stdout` 或字节偏移，升级后行为变。缓解：CHANGELOG 顶部醒目标注 + 旧偏移超限显式提示（M4）；**不保留 `read_stdout` 别名**（别名会让双轨幽灵复活，违背单轨目标）。
- **风险 2（编码）**：日志文件是"解码后按 UTF-8/LF 归一落盘"，codec 配错时原始字节不可恢复（既存限制，非本方案引入）。`read_output` 读的是净化文本，与 check 完全一致。
- **风险 3（实时性）**：无换行残段已由全工具普通行展示覆盖（§3.7，五轮定稿：克隆+加\n+清洗 + feed 源头折叠 `\r`）；`newline=""` 契约（M2）须守住，否则偏移错位。
- **边界说明**：三轮撤回 note 里塞 `#N` 调用示例后，本条失效已删除（#N 跨重启失效是既有约束，与 note 无关）。
- **回退**：本方案未提交前，可整体丢弃；已提交后回退需恢复环形缓冲相关代码——建议实施前留 commit 锚点（按作者规则，不代为 commit）。

---

## 六、验收清单（实施后）

1. 全量测试无失败；schema `--check` 一致；JS/AST 检查过；
2. 内部名称扫描工作树 + git 历史 0 命中；
3. 实机：`read_output` 中文字符偏移续读正确、大日志续读正常、note 指明 `communicate read_output` 从左读；
4. 实机：`check` 无条件给路径（含空输出分支）；wait/周期/exec/notifier **超长时也不给路径**；
5. 实机：不带换行的残段（如 `>>> `）在 check/wait/read_output 的输出段末尾显示为**普通一行**（无标签）；空日志+有 pending 的早退分支也显示；进度条 `\r` 不累积、不显示空行；
6. 记忆融合按规则六/七执行（不记测试通过数、不记发布状态）。

---

## 七、两路复审意见处理台账（均已抽验属实并补进本文档）

**A 路（技术可行性）**：
- H1 路径行 4 处（非 1 处）→ §3.4 列全；H2 `test_write_stdin_and_read_buffer` 依赖 `get_buffer` 未列 → §3.6 补；H3 communicate.py 三个 import（RING_LIMIT/sanitize_full/mojibake_hint）删除后 ImportError / 二次净化 TypeError → §3.2+§3.1 补。
- M1 返回三元组 → §3.1；M2 `newline=""` → §3.1；M3 `log_lost` 可见 → §3.2/D6；M4 旧偏移显式提示 → §3.1；M5 全文切片 + 大小闸门 → §3.1/D5；M6 check 空输出分支路径 → §3.4。
- L1 manager.py docstring/`collections` import → §3.2；L2 README:111 乱码提示位置 → §3.5。
- 两路均确认"未发现"：web_api/前端/信使零依赖；`pending_output()` 五轮定稿后为全工具调用（§3.7，原"生产零调用"结论已作废）；note 六处共享链成立；schema 守门机制属实；字符偏移设计本身成立（前提 `newline=""`）。

**B 路（对齐性 + LLM 易懂性）**：
- H1 REPL 残段能力断言错误（实测 `sanitize_full(b'>>> ', final=True)=='>>> \n'`、`feed()` 返回空）→ 二轮曾拍板回显附残段、三轮改判场景不存在；四轮真实进程模拟证实场景存在（`pending_output()=='>>> '`）；**五轮定稿普通行展示（克隆+加\n+清洗、无标签）+ feed 源头折叠 `\r` 防累积**，§一/§3.1/§3.7 改。
- H2 note 的 `#N` 占位符 / 无精确偏移 → 作者二轮曾拍板加 num 参数 + `read_offset=N-M`；**三轮撤回**：`#N` 照抄担心不存在、且 `N-M` 偏移方向写反（应是 `0`+`max_chars=N-M`），改最短版"用 `communicate read_output` 从头读"，函数签名不变，§3.3 改。
- H3 测试迁移漏 4 处 → §3.6 补；H4 schema 同步漏 plugin.json 手改 + `max_output_chars` 假承诺 → §3.5 拆自动/手工两栏。
- M1 check 路径"无条件"名不副实 → §3.4 空输出分支；M2 H1 成因表述不准 → §一改；M3 mojibake_hint 移除理由不成立 → D4 改；M4 删二次净化 → §3.1；M5 note+全文读叠加性能 → §3.1 大小闸门 + §3.3 最短版文案；M6 schema 文案显式"改了什么" → §3.5。
- L1 note 变长 concern → 三轮改最短版，token 增量可忽略；L2 README:111 仅改文案代码已纯符号 → §3.5；L3 `#N` 重启失效 → note 不再塞 `#N`，条目作废。

**第四/五轮复审台账（均已抽验属实并补进本文档）**：
- 第四轮 A 路 H1（§3.2 误列删 `pending_output()`）→ §3.2 移除该删除项；H2（8 个空输出早退分支丢残段）→ §3.7 C 表逐处列出；M1 `dropped_bytes`/`total_out` 连带引用 → §3.2；M2 §七"生产零调用"残留 → 已订正；M3 pending 用例并入 §3.6/§六 → 已补；M4 五工具 import 同步 → §3.7 C；M5 旧偏移边界 → §3.1。L3 截断顺序 → §3.7 B。
- 第四轮 B 路 M1（pending 段标签语义弱）→ 五轮作者改为**普通行显示、无标签**，问题消解；M2（schema/README 未说明残段）→ §3.5 待实施时补 communicate docstring/schemas/README 说明；M3（`\r` 生命周期未解释）→ §3.7 C 生命周期段。
- 第五轮作者新设计：残段克隆+加 `\n`+清洗普通行显示（实测可行、不动原 pending）+ feed 源头折叠 `\r`（实测防累积、落盘不重复折叠、无历史损失）→ §3.7 A/B。

**结论**：方案核心（单轨 + 字符偏移读日志）技术成立、对 LLM 友好；五轮复审的 HIGH/MEDIUM 全部消化进本文档，作者五轮讨论收敛（统一字符口径 / note 最短版 / 残段普通行展示 + feed 源头折叠 `\r`）已落入对应章节。下一步：作者过一遍修后文档 → 决定是否实施（实施本身仍需按惯例复审 + 全量测试 + 实机验收）。
