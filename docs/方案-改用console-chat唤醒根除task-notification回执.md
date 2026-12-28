# 方案：改用 `/console/chat` 唤醒，根除宿主 `<task-notification>` 二次回执

## 背景与证据

宿主升级到官方 `qwenpaw 2.3.1.post1` 后新增 `qwenpaw/app/task_notification_delivery.py`（lifespan 无条件启动 `run_task_sweep`，每 5s 扫一次 `task_store`）。process-tools 的 `Notifier._submit_wake_task` 通过 `submit_agent_chat_task` POST `/console/chat/task` 唤醒会话，宿主因此把**每一轮唤醒处理**登记为 `task-<12hex>` 后台任务；该轮完成后 sweep 发现终态且 `notified_at` 为空，注入一轮 `<task-notification>` 回执（title = 通知首段，summary = 助手回复摘要），造成每次进程通知多一个 agent 回合与 token 开销。回执走普通 console turn，不循环，但属语义错配的附带成本。

端点对照（宿主 `qwenpaw/app/routers/console.py`；`api_router` 另挂 `/api` 前缀，故 `/api/console/chat` 与 `/console/chat` 同一 handler）：

| 维度 | `/console/chat`（`post_console_chat`, :884） | `/console/chat/task`（`post_console_chat_task`, :1546） |
|---|---|---|
| 响应 | `StreamingResponse`（SSE）；客户端断开后 run 仍在后台继续 | JSON `{"task_id",...}` 立即返回 |
| 409 busy | **同源**：`attach_or_start(..., can_start_run)` 抛 `RunUnavailableError` 或 `not is_new_run` | **同源**：相同 `attach_or_start` |
| 任务登记 | **不写 `task_store`**，无 task_id、无完成回执 | 写 `background_tasks.json`，终态欠通知触发 `<task-notification>`，7 天保留、大结果落 `task_artifacts` |
| 控制面 | `POST /console/chat/stop?chat_id=...`、`reconnect=true` | `POST /task/{id}/cancel`、列表/详情/等待/附件 |

## 目标与不变量

- **目标**：进程/周期通知唤醒不再产生 `<task-notification>` 回执；既有通知语义与前端刷新链路零回归。
- **不变量**：
  - `_wake_once` 三态 `ok/busy/fail` 不变（busy 409 仍驱动 flusher 忙等重试，忙等期间不发气泡）；
  - 短气泡三行格式 `[进程通知] / <首行或聚合头> / chat_id=<真 UUID>`、`sticky=True`、唤醒 ok 才发气泡不变；
  - `session_id/user_id/channel` 三元组精确归属不变（不得新建幽灵会话）；
  - `request_context.source="process_tools_notice"` 透传；
  - `cancel` 三道闸、`AGG_SEPARATOR`、A+B 周期折叠、IM 信使路由 `_messenger_once` 全部不动。

## 方案

只改 `notifier.py::_submit_wake_task`（及其单测），把唤醒提交从 `POST /console/chat/task` 改为 `POST /console/chat`：

1. payload 不变：`{"session_id", "user_id": user_id or "default", "channel": "console", "input": [{"role": "user", "content": [{"type": "text", "text": prompt}]}], "request_context": {"source": "process_tools_notice"}}`。
2. 惰性 import 宿主内核客户端 `qwenpaw.agents.tools.agent_management` 的两个**公共**函数 `resolve_agent_api_base_url`、`create_agent_api_client`（保留 `try/except` fail-closed；后者把 base 归一到 `<root>/api` 并注入 runtime token、loopback 绕代理，相对路径 `/console/chat` ≡ 绝对 `/api/console/chat`，禁止换成裸 `httpx.Client`）；header 内联 `{"X-Agent-Id": agent_id} if agent_id else {}`，不依赖宿主私有 `_request_headers`。
3. 用 `client.stream("POST", "/console/chat", json=payload, headers=headers, timeout=httpx.Timeout(connect=5, read=120, write=15, pool=5))` 进入响应上下文，**先判 `status_code == 409` 再 `raise_for_status()`**，不迭代 `iter_lines()`，随即退出 `with` 关闭 SSE 连接。read=120 是必需的：`app/_app.py:1000` 无条件挂 `ResponseCompressionMiddleware`，它在 `response_compression.py:52-54,81-83` 缓存 `http.response.start` 直到首个 `http.response.body`，而 `/console/chat` 的首个 body 要等 `_producer` 产出首个 SSE 事件；沿用 15s 会把「已成功启动的唤醒」误判为 fail，且 `_flusher` 对 fail 消费本批不重试。
4. 409 分类沿用旧语义（不一刀切判 busy）：读 `response.json().get("detail")`，仅含 `"already running"`（或空 detail 兼容）→ `{"conflict": True}` → `_wake_once` 返回 busy；其余 409（如 `task_tracker.py:734-735` 的 `"Conversation was deleted or deletion needs retry"`、`console.py:574` 的 `"Session disappeared before saving"`）→ `{"ok": False, "error": f"409: {detail}"}` → fail，避免在会话删除窗口无限忙等。其他非 2xx 与异常归 `{"ok": False, "error": ...}`，单次 HTTP 调用。
5. 因 `post_console_chat` 不调用 `task_store.create_task`（全宿主唯一写入点 `console.py:1724` 属 `/console/chat/task`），不会生成 `task-<12hex>`，`task_notification_delivery` 的 `list_notifiable` 永远看不到这轮唤醒 ⇒ `<task-notification>` 从源头根除。

**为什么断开 SSE 不影响 agent 执行**：`post_console_chat` 的 handler docstring 明写 "Run continues in background after disconnect"；`attach_or_start` 在返回 `StreamingResponse` 前已启动 run，`event_generator` 的 `finally` 只做 `detach_subscriber`，不停止 run。

## 风险与验证清单

| 风险点 | 判据 / 验证手法 |
|---|---|
| 409 busy 语义漂移（含删除窗口） | MockTransport 覆盖 `"already running"` → conflict/busy 与 `"Conversation was deleted..."` → fail；真机 busy 用**新端点自身一次长唤醒**制造（勿用 `/console/chat/task` 造忙，避免验收自污染） |
| 响应压缩首包头延迟 | read timeout 120s；真机埋点首个 SSE 事件耗时，断言不因等头超时误判 fail |
| SSE 断开提前终止 run | 真机提交后立即关闭连接，观察 agent 实际处理了该轮通知（会话历史/回复出现、日志无取消） |
| 三元组错配新建幽灵会话 | 两路 `get_or_create_chat(session_id, sender_id, channel_id)` 同源；MockTransport 断言 payload 三元组与 `X-Agent-Id` |
| `request_context.source` 丢失 | 内核客户端 payload 原样透传；宿主 `_extract_session_and_payload` 两路共用；MockTransport 断言 `source == "process_tools_notice"` |
| 气泡与前端自动刷新 | busy 期间 0 气泡；最终 ok 发 1 条三行短气泡；前端 T1/T2 刷新链路不变 |
| cancel 三闸 / 周期 A+B / 信使路由 | 全量回归 + 真机周期累积对照 |
| 丢失 3600s 超时守护 / `task_runtime` 谱系 / 任务取消面（**已知语义变化**） | `/console/chat/task` 的 `_timeout_guard`（`console.py:1927-1944`）与 `_background_task_id`（`:1659-1661`）均只对后台任务生效；本插件无 task_id 消费点、无需级联取消，但唤醒回合卡死时不再 1h 自动取消，需靠 `POST /console/chat/stop?chat_id=...` 人工兜底；唤醒回合内模型派生的子任务无 `parent_task_id` |
| 标题生成副作用 | `/console/chat` 对首轮占位名会起 `generate_and_update_title` 后台任务（不写 task_store，不触发回执）；存量会话基本无 `console_placeholder_name` meta，影响面窄 |
| 存量旧记录补投 | 切换前 `background_tasks.json` 中已欠通知的旧唤醒任务（7 天保留）仍可能被 sweep 补投一次；验收判据取「切换后 `list_notifiable` 新增记录差集 = 0」，非历史存量归零 |

## 回退策略

不常驻双 HTTP sink，回退＝单文件 `notifier.py` 整体还原到旧 `submit_agent_chat_task` 实现并重新打包热装（git/备份可精确回退）；不改宿主源码、不 patch 官方 `task_notification_delivery`。

## 实施与验收步骤

- 改 `notifier.py::_submit_wake_task` 与相关注释/docstring（`/console/chat/task` → `/console/chat`）；改 `tests/test_notifier_wake.py` 两个旧耦合用例并补 MockTransport 真 HTTP sink 用例（200 立即关流不迭代 SSE、409 双分支、异常/其他码映射、内核不可用、端到端 busy→ok），禁自证；全量 `pytest -n 4`。
- 无上下文子代理复审（代码/测试两路），结论逐条抽验。
- 经作者授权后打包热装、逐文件字节核销；真机提交一次只读进程通知（prompt 禁后台工具）核对：会话只收到 1 次唤醒、`task_store` 切换后新增记录差集为 0、无新增 `<task-notification>`、气泡三行格式正确。
- 已知边界：宿主未来若给 `/console/chat` 也加 task_store 登记，需重新评估；方案不修改宿主代码，升级宿主不影响本插件。
