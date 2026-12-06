# 方案（精简版）：废弃环形缓冲，`read_output` 读日志

> 本版只写**最终决定**，通俗易懂；详细论证、四轮复审台账、踩坑过程见原版 `方案-废弃环形缓冲与read_output.md`（保留不动，供对照）。
> 状态：**未实施**。作者 2026-12-06 五轮讨论拍板。

---

## 一句话

把读输出从"两套口径"（日志文件 + 512KB 环形缓冲）合并成**一套**：全部读日志、全部按字符算，顺带修复路径提示与残段显示。详情见下表与原版对照文档。

## 最终决定速览

| 议题 | 决定 |
|---|---|
| 环形缓冲 | **废弃**（512KB 上限、旧数据被挤出、字节偏移全部消失） |
| `read_stdout` | 改名 **`read_output`**，改读日志文件全文 |
| 偏移量 | `read_offset` 从**字节**改**字符**（0 = 从文件开头）；`max_bytes` 改名 `max_chars` |
| 日志路径 | **只有 `check` 给**（无条件），其余工具都不给 |
| 超长提示 | 改指 `read_output`（文案见第 3 节） |
| 无换行残段 | **保留 `pending_output()`**，所有输出工具在输出段末尾显示**普通一行**（无标签）；`sanitizer` 遇 `\r` 源头折叠防超长 |

---

## 具体改动

### 1. `communicate.py`：`read_stdout` → `read_output`

- 数据源：日志文件（净化后的 UTF-8 文本），不再读缓冲。
- `read_offset` = **字符偏移**（从文件开头数），省略或 0 = 从头读；`max_bytes` → `max_chars`（默认 8192，上限 65536）。
- 回显分隔线里"共 N 字节"→"共 N 字符"；去掉"缓冲范围/滑出"提示。
- 删掉三处 import：`RING_LIMIT`、`sanitize_full`、`mojibake_hint`（不再需要；日志已是净化文本，乱码提示 check 已有）。**同时删掉读输出函数里 `sanitize_full(data, encoding=...)` 的调用**——数据源是文本字符串，再净化会报错/错乱（留着必崩）。
- 旧代码用字节偏移调用会错位：对明显超限的旧值给提示"请从 0 重读"。
- 大日志：文件超过 32MB 时显式报错、提示用 check 看尾部（防止一次读进内存太大）。

### 2. `manager.py` + `sanitizer.py`：删缓冲、保残段

- `manager.py` 删掉：`_ring`/`_ring_bytes`/`_dropped_bytes`/`_total_out`、`_push_ring()`、`get_buffer()`、`dropped_bytes`/`total_out` 属性、`RING_LIMIT`。**`pending_output()` 保留**（只读 `_sanitizer._pending`，与缓冲无关）。
- 新增 `mp.read_log_from(offset, max_chars)`：读日志、按字符切片，返回 `(文本, 下一偏移, 全文字符数)`。读文件时用 `newline=""`，避免把 `\r\n` 转成 `\n` 导致字符数对不上。
- 日志写失败时：告警文案"后续输出仅存环形缓冲"改成"不可恢复"，并把已有的 `_log_lost` 暴露给 check / read_output 显示提示——否则用户不知道内容丢了（静默丢段）。
- `sanitizer.py` 的 `feed()`：**遇到悬空 `\r` 就把暂存残段折叠成最后一段**（进度条只留最新进度）。这样残段不会越攒越长；落盘本来就折叠，所以日志历史没有任何损失。末尾恰好停在 `\r`（后面没内容）时折叠为空，不会显示成空行。
- 新增 `pending_display()`：把残段**克隆一份、末尾加 `\n`、清洗**（去 ANSI、折 `\r`、处理退格），作为普通一行展示；**不动原残段**。`manager.py` 加一层转发 `mp.pending_display()`（内部调 sanitizer 的），供工具层调用。

### 3. 路径与提示

- `check`：路径改成**无条件显示**，包括"暂无输出"的空输出分支。
- `exec`（正常结束 + 超时）、notifier 完成通知：路径行**全部移除**。
- `wait`、notifier 周期通知本来就没路径，保持不变。
- `utils.py` 的 `tail_limit_note` 签名不变，只改文案：

  ```
  改前：（日志共 N 字符，以下只输出末尾 M 字符，若要读取更早的数据，请用 read 工具读取日志）
  改后：（日志共 N 字符，以下只输出末尾 M 字符，若要读取更早的数据，请用 communicate read_output 从左读）
  ```


### 4. 残段普通行展示（7 个工具）

- `utils.py` 新增 `pending_line(mp)`：有残段时返回普通一行（无标签），依次截取 160 字符 + `escape_ctrl` 转义；没有则不显示。
- **7 个工具都要接**：check / wait / exec 正常 / exec 超时 / notifier 完成 / 周期 / read_output（后台启动回执、`list`、信号回执没有输出段，不接）。
- 放在**分隔线下方、输出段末尾**。**空输出早退分支也要拼**——进程只输出 `>>> ` 不换行时，日志是空的，正好走这些分支，漏了就看不到残段。
- 五个工具的 import 要同步加 `pending_line`。

### 5. 文档同步

`schemas.py`（唯一来源）改完重生成 `tools_schema.json`；**`plugin.json` 的 meta.tools 要手工改**（脚本不管，漏了校验会报漂移）。README、AGENTS.md、CHANGELOG 同步：删掉环形缓冲/`read_stdout` 的说法，补一句残段行的含义（"当前未完成输出的实时快照，换行到达后落盘为完整日志"）。

schema 里几处过时描述一并改（否则盲测会答错）：`max_output_chars` 的"提示完整日志路径"（路径已移除）、`timeout` 的"倒数 20 行"（实为末尾 N 字符）、`max_output_chars=0` 语义（exec 视为 1、check/wait 为 0=不看）；`read_offset`/`max_chars` 新描述写清单位与用途区别。

---

## 测试与验收

- 删掉纯环形缓冲测试；**改写**用 `get_buffer` 轮询的 `write_stdin` 回声测试（改为轮询 `read_log_from`/`get_log_tail_chars`，别整条删）；`read_stdout` 相关测试改为 `read_output`（字符偏移续读，含中文）。
- 新增：字符偏移续读、空日志、`\r` 折叠不累积、残段普通行显示（含空输出分支）、超长提示与路径条件。
- **路径断言要钉超长分支**：当前"短输出无路径"断言改前后都绿、抓不到残留，必须补"超长日志下 exec/notifier 也不给路径"的断言（防假绿）。
- 全量测试无失败、schema 校验一致、内部名称扫描 0 命中、实机验收。
- 记忆按规则六/七融合（不记测试通过数、不记发布状态）。

## 破坏性变更提醒

`read_stdout` 改名、`read_offset` 字节→字符、`max_bytes` 改名——外部脚本若依赖旧接口会失效，CHANGELOG 顶部要醒目标注。**不保留 `read_stdout` 别名**（别名会让两套口径复活）。
