# qwenpaw-plugin-process-tools

QwenPaw增强多进程工具。注册 6 个 Agent 工具，提供托管后台进程、
会话隔离、stdin/stdout 交互、信号控制与通知系统。

## 快速导航

| 文件 | 用途 |
|------|------|
| `plugin.py` | SDK 插件入口（qwenpaw 2.3.0+）：ToolSpec 注册 6 工具 + ToolContext 注入 + HTTP 端点/启动清理/退出杀进程钩子（后三者仍走 `context._api`） |
| `schemas.py` | 6 工具 LLM 可见契约的唯一正式来源（description + input_schema，含 additionalProperties=False）；与代码 docstring 刻意脱钩（互不校验） |
| `utils.py` | 公共函数：SDK ToolResult 封装、SDK ToolContext 注入 `_CALL_CTX` + 会话定位（user_id 仍走内核）、parse_int/env/argv/ids、encoding 解析（auto/显式 codec）、Python UTF-8 补丁的 PS 前缀、乱码提示（仅 Windows）、shell 枚举解析、PowerShell 调用运算符补丁、日志尾读 |
| `sanitizer.py` | 输出净化：ANSI 剥离、CRLF 归一、`\r` 覆写折叠、增量解码（codec 可配，默认 utf-8） |
| `manager.py` | ProcessManager 注册表 + ManagedProcess 内核（净化日志/守护等待/杀树）+ 子进程 env 构造（PYTHONUTF8 注入） |
| `notifier.py` | 通知系统：注册制、完成幂等、周期任务、气泡+唤醒双投递 |
| `web_api.py` | HTTP 端点：只挂 POST /wake-channel（IM 信使）；原 chat-status 与临时 bubble-probe 均已于 2026-12-05 退役（官方 /api/chats/{id}/status 替代 + 前端直接读宿主气泡端点） |
| `frontend/index.js` | 浏览器脚本（零构建 ESM）：1s 读宿主非消费气泡端点、解析 chat_id → T1/T2 判据驱动 reload（前端 loading 类 + 官方 status，3~4s 随机等待 + URL 复核） |
| `tools/exec.py` | process_tools_exec（前台/后台/detach + env/name/hide_window/encoding/no_shell/shell） |
| `tools/check.py` | process_tools_check（状态+输出尾部+日志路径） |
| `tools/list.py` | process_tools_list（会话进程清单） |
| `tools/wait.py` | process_tools_wait（单/批 all 等待，超时不杀） |
| `tools/communicate.py` | process_tools_communicate（write_stdin / read_output / send_sigint / send_sigkill） |
| `tools/notice.py` | process_tools_notice（完成/周期通知注册 + cancel 取消/撤回） |
| `show_tool_schema.py` | tools_schema.json 快照导出（供人工核查，无 `--check` 守门；源为 schemas.py） |
| `docs/` | 深度调研归档：框架 execute_shell_command 调查报告、改进方案-SDK迁移与进程生命周期、废弃环形缓冲与 read_output 方案（原版详细论证 + 精简版实施依据）、减少无效自动刷新方案 |
| `tests/` | pytest 用例（qwenpaw 环境运行；含 read_output 字符偏移 / 稀疏索引 seek / 残段普通行） |

## 6 个工具清单

1. `process_tools_exec` — 启动托管进程（前台等待 / 后台即返 / detach 脱离）
2. `process_tools_list` — 本会话全部进程一览
3. `process_tools_check` — 单进程状态 + 输出日志尾部
4. `process_tools_wait` — 前台等待一个/一批进程结束（all 语义，超时不杀）
5. `process_tools_communicate` — stdin 写入 / 净化日志字符偏移增量读（read_output）/ sigint / sigkill
6. `process_tools_notice` — 注册完成/周期通知（气泡 + 唤醒 agent）；
   cancel=True 取消注册并撤回尚未投出的通知（通知仅会话空闲时投递）。
   时态三分：notice 只管**未来事件**（仅运行中可注册，已结束→error），
   **当下与过去**归 check，**未完成**归 wait。

## 测试

```bash
D:\Software\miniconda3\envs\qwenpaw\python.exe -m pytest tests -q
```
