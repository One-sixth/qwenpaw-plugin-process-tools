# -*- coding: utf-8 -*-
"""通知系统：注册制 + 完成/周期通知 + 会话聚合投递。

核心语义：

- **opt-in**：后台进程不自动推送任何东西，必须显式 notice 注册；
  0.6.5 起支持 ``cancel=True`` 取消注册并撤回待发通知；
- **完成通知幂等**：``completion_sent`` 标记防重复；``cancelled``
  注册后 exit 不再入队完成通知（三道闸之一）；
- **周期通知**：interval_seconds ≥ 30 才生效，进程退出即取消；
- **会话聚合投递**（0.6.0 统一逻辑，0.6.5 swap-and-clear 化）：
  通知不直接投递，以 PendingNotice 对象进入所属会话的**累积器**
  （内存态，仅本进程内有效，宿主关闭/崩溃即丢弃、无恢复），
  **投递前一刻才渲染文本**（撤回的最小窗口 = 渲染完成到 HTTP 发出）：
    1. 首条通知启动 flusher，睡 ``FLUSH_WINDOW_SECONDS``（3s）聚合
       后续通知；
    2. 窗口到点**原子拿走全部累积并清空队列**（拿走即消费）→ 渲染
       时过滤已取消条目（三道闸之二）→ 空则退出；队列已空，投递
       期间新通知直接入队、不受本批影响；
    3. 会话忙（console 唤醒 409 / 信使 gate+tracker）→ 渲染存活的
       条目**放回队首**（保持顺序，已取消/渲染失败的不放回）再等
       3s **忙等无上限、永不放弃**；
    4. 会话空闲 → 取走批次聚合为一条文本一口气投出；ok/fail 批次
       自然消失（无删除操作）；队列空则 flusher 退出，下条通知懒启动。
  真失败（频道未配置/回合异常）不重试，记日志；busy 是唯一重试态。
  投递函数全部单次语义（无内部重试循环），重试节奏单点归 flusher。
  无锁设计：单线程事件循环 + 全同步原子段（cancel/拿走/放回均无
  await 点），交错安全由「三道闸」保证，见 cancel/_render_batch。

console 会话（双投递）：
  1. 通知气泡：``console_push_store.append(session_id, text, sticky=True)``
     （QwenPaw 前端 2.5s 轮询展示，用户可见）——短气泡三行：`[进程通知]`
     固定前缀 + 通知首行/聚合头 + chat_id；聚合正文只走唤醒 prompt 的 text；
  2. 唤醒 agent：POST ``/console/chat/task`` 后台任务端点（内核官方
     kit；忙 409 → flusher 忙等）。**约束**：该端点按 (session_id,
     user_id, channel) 三元组**全等**匹配会话、找不到就新建——payload
     必须带 contextvar 真实维度（v0.1.2 幽灵会话教训）。

非 console 会话（信使路由，0.5.0）：
  POST ``/api/process-tools/wake-channel``（messenger.py）——agent 跑
  一轮真实回合，回复经 ``channel_manager.send_event`` 送回注册频道
  （cron agent job 同款链路）。会话级门闩 + tracker 双重忙检。
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # pragma: no cover
    from .manager import ManagedProcess

try:
    from .utils import AGG_SEPARATOR, escape_ctrl, tail_limit_note, truncate_line
except ImportError:  # 兼容 pytest 直接以项目根导入
    from utils import AGG_SEPARATOR, escape_ctrl, tail_limit_note, truncate_line

logger = logging.getLogger(__name__)

MIN_INTERVAL_SECONDS = 30  # 周期通知最小间隔（同设计文档）
RECOMMENDED_INTERVAL_SECONDS = 900
TAIL_CHARS_IN_NOTICE = 4096
# 信使 HTTP 超时须大于 messenger.WAKE_AGENT_TIMEOUT_SECONDS（300s）
MESSENGER_HTTP_TIMEOUT = 330.0
# 聚合窗口（秒）：首条通知后至少等这么久，收集同会话后续通知；
# 会话忙时同样以该粒度忙等（0.6.0：忙等无上限、永不放弃）
FLUSH_WINDOW_SECONDS = 3.0


@dataclass
class _NoticeAccumulator:
    """一个会话的通知累积器（key = agent/user/session/channel 四元组）。

    仅内存态：宿主关闭/崩溃即丢，无恢复语义（0.6.0 作者拍板）。
    items 只 append + 头部按已投递数量删除（flusher 单线程操作）。
    """

    channel: str = "console"  # 首条通知的频道快照（同 key 恒定）
    items: list = field(default_factory=list)
    flusher_task: Optional[asyncio.Task] = None


@dataclass
class Notice:
    """一个进程的通知注册记录。"""

    process_num: int
    session_key: tuple
    interval_seconds: int = 0  # 0 = 仅完成通知
    # 注册时的频道快照（contextvar）：console 走气泡+chat/task 双投递；
    # 非 console 走信使路由（messenger.py，0.5.0），频道名即投递目标。
    # 任何一维写死都会造成三元组错配（v0.1.2 教训），必须用真实值。
    wake_channel: str = "console"
    completion_sent: bool = False
    exit_listener_added: bool = False  # 防重复注册叠加监听（R9）
    periodic_task: Optional[asyncio.Task] = None
    # 0.6.5 cancel 闸①：置位后 exit 不再入队完成通知、渲染段跳过其
    # 待发条目。注册记录同时已从 _notices 弹出，标志兜底仍在途引用。
    cancelled: bool = False
    registered_at: float = field(default_factory=time.time)

    def interval_active(self) -> bool:
        return self.interval_seconds >= MIN_INTERVAL_SECONDS


@dataclass(eq=False)
class PendingNotice:
    """聚合缓存条目：注册引用（可撤回）+ 延迟渲染上下文（0.6.5）。

    eq=False：flusher/cancel 按对象身份过滤（swap-and-clear 拿走即
    消费，不做字段相等比较）。notice=None 表示**不可撤回**的直通
    条目（预渲染文本，测试/外部直通用）。
    """

    notice: Optional[Notice] = None
    mp: Optional["ManagedProcess"] = None
    kind: str = "completion"  # completion | periodic
    text: Optional[str] = None  # 直通模式（预渲染文本，优先于延迟渲染）

    def render(self, notifier: "Notifier") -> str:
        """投递前一刻渲染：直通文本原样；否则按 kind 构建最新文本。

        完成通知在进程结束后渲染，exit_code/时长/日志尾部已冻结，
        内容与前置生成一致；周期通知时间戳取投递时刻（更新鲜）。
        渲染链路全兜底（read_log_tail TOCTOU 已在源头修），不可失败。
        """
        if self.text is not None:
            return self.text
        if self.kind == "periodic":
            return notifier.build_periodic_text(self.mp)
        return notifier.build_completion_text(self.mp)


class Notifier:
    """通知调度器（应用内单例，挂在 ProcessManager 之外）。"""

    def __init__(self) -> None:
        # key: (agent_id, user_id, session_id) -> {num: Notice}
        self._notices: dict = {}
        # key: (agent_id, user_id, session_id, channel) -> _NoticeAccumulator
        self._accumulators: dict = {}

    # ── 注册 ──

    def register(self, mp: "ManagedProcess", notice: Notice) -> None:
        """注册通知并把退出监听挂到进程上；按需启动周期任务。

        重复注册（如更新间隔）不会叠加 exit 监听——用
        exit_listener_added 标志去重（监听闭包捕获的就是这个 notice）。
        """
        key = mp.key
        self._notices.setdefault(key, {})[mp.num] = notice
        if not notice.exit_listener_added:
            mp.add_listener(self._make_exit_listener(mp, notice))
            notice.exit_listener_added = True
        if notice.interval_active():
            self._start_periodic(mp, notice)

    def get(self, key: tuple, num: int) -> Optional[Notice]:
        return self._notices.get(key, {}).get(num)

    def set_notice(self, key: tuple, notice: Notice) -> None:
        """登记 Notice 对象（不挂监听不启动周期任务，用于恢复/补记场景）。

        ⚠️ list 通知标记按 interval_active() 显示（0.6.9）：经此登记
        带 interval≥30 的记录会显示「🔔周期Ns」标记但无实际周期任务
        ——恢复/补记方需自行保证周期任务就绪（当前全仓无调用点）。
        """
        self._notices.setdefault(key, {})[notice.process_num] = notice

    def cancel(self, key: tuple, num: int) -> int:
        """取消注册并撤回待发通知（0.6.5，同步原子段）。

        弹出注册记录 + 停周期任务 + 置 cancelled（闸①）+ 清扫聚合
        队列中本 notice 的待发条目（闸②）。全程无 await 点——单线程
        事件循环下 flusher 不可能交错进本段，无需锁。

        Returns:
            撤回的待发条数；-1 = 该编号无注册通知。
        """
        notice = self._notices.get(key, {}).pop(num, None)
        if notice is None:
            return -1
        notice.cancelled = True
        self._stop_periodic(notice)
        acc = self._accumulators.get((*key, notice.wake_channel))
        if acc is None:
            return 0
        before = len(acc.items)
        acc.items[:] = [p for p in acc.items if p.notice is not notice]
        return before - len(acc.items)

    def _make_exit_listener(self, mp: "ManagedProcess", notice: Notice):
        async def _on_exit(proc: "ManagedProcess", event: str) -> None:
            if event != "exit":  # pragma: no cover
                return
            self._stop_periodic(notice)
            await self._send_completion(mp, notice)

        return _on_exit

    # ── 消息构建（同设计文档 §4.6 完成通知内容）──

    def build_completion_text(self, mp: "ManagedProcess") -> str:
        mins, secs = divmod(int(mp.elapsed()), 60)
        state_cn = {
            "completed": "✅ 已完成",
            "failed": "❌ 失败",
            "killed": "🛑 已终止",
        }.get(mp.status, mp.status)
        label = f"「{escape_ctrl(mp.name)}」" if mp.name else ""
        head = (
            f"[进程 #{mp.num}{label} {state_cn}]"
            f" exit={mp.exit_code} 用时 {mins}m{secs:02d}s\n"
            f"命令：{escape_ctrl(truncate_line(mp.command, 120))}"
        )
        # 内容 = 内存日志（落盘正文 + 未换行可变段）末尾 N 字符，残段不单独显示。
        body, total = mp.get_mem_log_tail_chars(TAIL_CHARS_IN_NOTICE)
        lost = "\n（日志落盘失败，内容可能缺失）" if mp.log_lost else ""
        if not body:
            return head + lost + "\n（无输出）"
        note = tail_limit_note(total, min(len(body), TAIL_CHARS_IN_NOTICE))
        return (head + lost + (f"\n{note}" if note else "")
                + "\n————stdout/stderr————\n" + body)

    def build_periodic_text(self, mp: "ManagedProcess") -> str:
        mins, secs = divmod(int(mp.elapsed()), 60)
        body, total = mp.get_mem_log_tail_chars(TAIL_CHARS_IN_NOTICE)
        label = f"「{escape_ctrl(mp.name)}」" if mp.name else ""
        head = (
            f"[进程 #{mp.num}{label} 运行中] 已运行 {mins}m{secs:02d}s\n"
            f"命令：{escape_ctrl(truncate_line(mp.command, 120))}"
        )
        lost = "\n（日志落盘失败，内容可能缺失）" if mp.log_lost else ""
        if not body:
            return head + lost + "\n（暂无输出）"
        note = tail_limit_note(total, min(len(body), TAIL_CHARS_IN_NOTICE))
        return (
            head + lost + (f"\n{note}" if note else "")
            + "\n————stdout/stderr————\n" + body
        )

    # ── 聚合投递（0.6.0：全部会话类型统一逻辑）──

    async def deliver(
        self,
        mp_key: tuple,
        pending: PendingNotice,
        wake_channel: str = "console",
    ) -> str:
        """通知入队（聚合器统一入口，0.6.5 起收 PendingNotice 对象）。

        通知对象进入所属会话的累积器，由 flusher 聚合投递：首条通知
        启动 3s 聚合窗口；窗口到点原子拿走全部累积并清空队列，渲染
        后投递；会话忙则 3s 忙等（**无上限、永不放弃**）。仅内存态：
        宿主关闭/崩溃则未投递通知丢弃，无恢复语义。

        mp_key = (agent_id, user_id, session_id)

        Returns: 入队描述（非投递结果——投递结果由 flusher 记日志）。
        """
        agent_id, user_id, session_id = mp_key
        key = (agent_id, user_id, session_id, wake_channel)
        acc = self._accumulators.get(key)
        if acc is None:
            acc = _NoticeAccumulator(channel=wake_channel)
            self._accumulators[key] = acc
        acc.items.append(pending)
        if acc.flusher_task is None or acc.flusher_task.done():
            acc.flusher_task = asyncio.create_task(self._flusher(key, acc))
        logger.info(
            "proc-tools 通知入队：会话 %s（累积 %d 条，聚合投递中）",
            session_id[:30], len(acc.items),
        )
        return f"已入队聚合（会话累积 {len(acc.items)} 条）"

    @staticmethod
    def _join_notice_text(items: list) -> str:
        """多条通知聚合为一条文本；单条原样直通。"""
        if len(items) == 1:
            return items[0]
        sep = AGG_SEPARATOR
        return f"【进程通知聚合 ×{len(items)}】\n\n" + sep.join(items)

    def _render_batch(self, batch: list) -> tuple:
        """渲染批次：过滤已取消条目，返回 (texts, survivors)。

        0.6.5 三道闸之三：渲染前按注册引用跳过 cancelled 条目——
        兜底「flusher 拿走批次之后 cancel 才发生」的窗口。texts 与
        survivors 一一对应；渲染链路全兜底不可失败（read_log_tail
        TOCTOU 已在源头修），无 per-item try。
        """
        texts, survivors = [], []
        for p in batch:
            if p.notice is not None and p.notice.cancelled:
                continue
            texts.append(p.render(self))
            survivors.append(p)
        return texts, survivors

    async def _flusher(self, key: tuple, acc: _NoticeAccumulator) -> None:
        """会话聚合投递循环（0.6.5 swap-and-clear：拿走即消费）。

        节奏：睡一个聚合窗口 → **原子拿走全部累积并清空队列**（本段
        与渲染均无 await 点，cancel 不可能交错）→ 渲染（过滤已取消）
        → 全被取消则退出 → 投递（队列已空，新通知直接入队不受本批
        影响）→ busy 则渲染存活的条目放回队首下轮重试 → ok/fail 批次
        自然消失（无删除操作）；队列空则退出（下条通知懒启动）。
        """
        try:
            while True:
                await asyncio.sleep(FLUSH_WINDOW_SECONDS)
                batch, acc.items = acc.items, []  # 原子拿走+清空
                if not batch:
                    return  # 队列空 → flusher 退出
                texts, survivors = self._render_batch(batch)
                if not texts:
                    return  # 全被取消 → 批次丢弃，flusher 退出
                text = self._join_notice_text(texts)
                status, detail = await self._deliver_once(
                    key, text, acc.channel,
                )
                if status == "busy":
                    # 忙：渲染存活的条目放回队首（保持顺序），下轮重新聚合
                    acc.items[:0] = survivors
                    logger.info(
                        "proc-tools 会话 %s 忙，%ds 后重试聚合投递",
                        key[2][:30], int(FLUSH_WINDOW_SECONDS),
                    )
                    continue
                # ok / fail 都消费本批（fail 不重试，作者拍板）——
                # 批次已拿走即已消费，无需任何删除操作
                if status == "ok":
                    logger.info(
                        "proc-tools 会话 %s 聚合投递成功（%d 条）：%s",
                        key[2][:30], len(texts), detail,
                    )
                else:
                    logger.warning(
                        "proc-tools 会话 %s 聚合投递失败（%d 条，"
                        "不重试）：%s",
                        key[2][:30], len(texts), detail,
                    )
                # 回到外层：投递期间新到的通知再睡一个窗口聚合
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("proc-tools 聚合 flusher 异常")
        finally:
            acc.flusher_task = None  # 允许下条通知懒启动新 flusher

    async def _deliver_once(
        self, key: tuple, text: str, wake_channel: str,
    ) -> tuple:
        """单次聚合投递（无内部重试）。Returns (status, detail)。

        status ∈ "ok" | "busy" | "fail"；detail 为投递报告。
        console：唤醒成功才发气泡（busy 重试期间不重复刷气泡）；
        fail 时仍尽力发气泡（通知文本至少可见）。
        """
        # key = (agent_id, user_id, session_id, channel)——channel 已由
        # wake_channel 参数显式传入，这里只取前三维
        agent_id, user_id, session_id = key[:3]
        if wake_channel == "console":
            status, reason = await self._wake_once(
                agent_id, user_id, session_id, text,
            )
            if status == "busy":
                return "busy", "唤醒busy(会话忙)"
            bubble = await self._push_bubble(agent_id, session_id, text)
            if status == "ok":
                return "ok", f"{bubble} 唤醒✅"
            return "fail", f"{bubble} 唤醒❌({reason})"
        status, reason = await self._messenger_once(
            agent_id, user_id, session_id, wake_channel, text,
        )
        if status == "ok":
            return "ok", "IM唤醒✅"
        if status == "busy":
            return "busy", "IM唤醒busy(会话忙)"
        return "fail", f"IM唤醒❌({reason})"

    @staticmethod
    async def _push_bubble(agent_id: str, session_id: str, text: str) -> str:
        """投一条 console 气泡（尽力，失败不阻断）。Returns 描述。

        气泡格式（2026-12-05，事件驱动刷新改造）：三行——
        ``[进程通知]`` 固定前缀 + 通知首行(单条)或聚合头(多条) +
        ``chat_id=<真 chat UUID>``。固定前缀让前端能区分本插件气泡与其他
        程序的通知，命令/日志/输出末尾只走唤醒 prompt 的 text，不进 UI 气泡。
        chat_id 用宿主 resolver 从 session_id 反查（agent-tools 同款）。

        ⚠️ 反查失败（无匹配 / 异常）**不降级用 session_id**（那会静默错
        数据）：气泡 chat_id 写 ``unknown`` + WARNING 留痕待查；前端解析到
        unknown 与页面 UUID 对不上会自然略过，绝不误刷。
        """
        chat_id = "unknown"
        try:
            from qwenpaw.config.utils import load_config
            from qwenpaw.app.chats.resolver import find_chat_matches

            matches = await find_chat_matches(load_config(), session_id, agent_id)
            for m in matches:
                if getattr(getattr(m, "chat", None), "id", None):
                    chat_id = str(m.chat.id)
                    break
            else:
                logger.warning(
                    "气泡 chat_id 反查无匹配：session=%s agent=%s（气泡写 unknown，待查）",
                    session_id[:40], agent_id,
                )
        except Exception as e:  # noqa: BLE001  反查异常不阻断气泡
            logger.warning(
                "气泡 chat_id 反查异常：%s（session=%s，气泡写 unknown，待查）",
                type(e).__name__, session_id[:40], exc_info=True,
            )
        try:
            from qwenpaw.app.console_push_store import append as push_append

            first_line = (text or "").split("\n", 1)[0] or "进程通知"
            bubble_text = f"[进程通知]\n{first_line}\nchat_id={chat_id}"
            await push_append(session_id, bubble_text, sticky=True)
            return "气泡✅"
        except Exception as e:  # noqa: BLE001
            logger.debug("process-tools 通知气泡投递失败: %s", e)
            return f"气泡❌({type(e).__name__})"

    async def _send_completion(self, mp: "ManagedProcess", notice: Notice) -> None:
        if notice.completion_sent or notice.cancelled:
            # cancelled（0.6.5 闸①）：已取消注册，完成通知不再入队
            return
        notice.completion_sent = True
        pending = PendingNotice(notice=notice, mp=mp, kind="completion")
        result = await self.deliver(mp.key, pending, notice.wake_channel)
        logger.info("proc #%d 完成通知已入队：%s", mp.num, result)

    async def _wake_once(
        self, agent_id: str, user_id: str, session_id: str, text: str,
    ) -> tuple:
        """单次提交 console 唤醒（无内部重试，重试节奏归 flusher）。

        ``/console/chat/task`` 端点 409 = 会话忙 → "busy"。

        Returns:
            ("ok"|"busy"|"fail", reason)：fail 时 reason 为具体死因。
        """
        try:
            submitted = await asyncio.to_thread(
                self._submit_wake_task,
                agent_id, user_id, session_id, text,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("process-tools 唤醒提交异常: %s", e)
            return "fail", f"{type(e).__name__}: {e}"
        if submitted.get("ok"):
            return "ok", ""
        if submitted.get("conflict"):
            return "busy", "会话忙"
        return "fail", str(submitted.get("error") or "未知失败")

    @staticmethod
    def _submit_wake_task(
        agent_id: str, user_id: str, session_id: str, text: str,
    ) -> dict:
        """同步提交唤醒任务（放 to_thread 跑）。

        user_id 必须是 contextvar 的真实用户维度：``/console/chat/task``
        用 (session_id, user_id, channel) 三元组**全等**匹配 chat，
        任何一维写死都会在错配时静默新建一个幽灵会话（v0.1.1 实机
        踩坑：写死 "main" 导致通知投递到凭空创建的新 chat）。

        Returns:
            {"ok": True, "task_id": ...} | {"conflict": True} | {"ok": False, "error": ...}
        """
        try:
            from qwenpaw.agents.tools.agent_management import (
                resolve_agent_api_base_url,
                submit_agent_chat_task,
            )
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"内核客户端不可用: {e}"}

        prompt = (
            "【后台进程通知】以下托管进程状态发生变化，请查看并按需处理"
            "（可用 process_tools_check / process_tools_list 获取详情）：\n\n"
            f"{text}"
        )
        payload = {
            "session_id": session_id,
            "user_id": user_id or "default",
            "channel": "console",
            "input": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": prompt}],
                },
            ],
            "request_context": {"source": "process_tools_notice"},
        }
        base_url = resolve_agent_api_base_url()
        try:
            resp = submit_agent_chat_task(
                base_url, payload, to_agent=agent_id, timeout=15,
            )
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        if isinstance(resp, dict) and "error" in resp:
            if resp.get("error") == 409:
                return {"conflict": True}
            # submit_agent_chat_task 把 409 的 detail 装进 error 字段
            if "already running" in str(resp.get("error", "")).lower():
                return {"conflict": True}
            return {"ok": False, "error": str(resp.get("error"))}
        if isinstance(resp, dict) and resp.get("task_id"):
            return {"ok": True, "task_id": resp["task_id"]}
        return {"ok": False, "error": f"未知响应: {resp!r}"}
    # ── IM 信使（非 console 频道，0.5.0；单次化于 0.6.0）──

    async def _messenger_once(
        self,
        agent_id: str,
        user_id: str,
        session_id: str,
        channel: str,
        text: str,
    ) -> tuple:
        """单次提交信使请求（无内部重试，重试节奏归 flusher）。

        信使端点 busy（会话门闩/tracker 忙）→ "busy"。

        Returns:
            ("ok"|"busy"|"fail", reason)：fail 时 reason 为具体死因。
        """
        try:
            submitted = await asyncio.to_thread(
                self._submit_messenger_task,
                agent_id, user_id, session_id, channel, text,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("process-tools 信使提交异常: %s", e)
            return "fail", f"{type(e).__name__}: {e}"
        if submitted.get("ok"):
            return "ok", ""
        if submitted.get("busy"):
            return "busy", "会话忙"
        return "fail", str(submitted.get("error") or "未知失败")

    @staticmethod
    def _submit_messenger_task(
        agent_id: str,
        user_id: str,
        session_id: str,
        channel: str,
        text: str,
    ) -> dict:
        """同步提交信使请求（放 to_thread 跑）。

        X-Agent-Id 携带注册时的 agent 维度：信使端点经
        get_agent_for_request 按它路由回注册会话所属 workspace
        （多 agent 场景不串台）。

        Returns:
            {"ok": True} | {"busy": True} | {"ok": False, "error": ...}
        """
        try:
            import httpx

            from qwenpaw.agents.tools.agent_management import (
                resolve_agent_api_base_url,
            )

            base_url = resolve_agent_api_base_url()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"内核客户端不可用: {e}"}

        payload = {
            "channel": channel,
            "user_id": user_id or "default",
            "session_id": session_id,
            "text": text,
        }
        try:
            with httpx.Client(timeout=MESSENGER_HTTP_TIMEOUT) as client:
                resp = client.post(
                    f"{base_url}/api/process-tools/wake-channel",
                    json=payload,
                    headers={"X-Agent-Id": agent_id or "default"},
                )
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        if resp.status_code == 409:
            return {"busy": True}
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail")
            except Exception:  # noqa: BLE001
                detail = None
            return {
                "ok": False,
                "error": (
                    f"{resp.status_code}: "
                    f"{detail or resp.text[:120]}"
                ),
            }
        try:
            data = resp.json()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"响应解析失败: {e}"}
        if isinstance(data, dict) and data.get("ok"):
            return {"ok": True}
        return {
            "ok": False,
            "error": str(
                (data or {}).get("error") if isinstance(data, dict)
                else f"未知响应: {data!r}"
            ),
        }

    # ── 周期通知 ──

    def _start_periodic(self, mp: "ManagedProcess", notice: Notice) -> None:
        async def _loop() -> None:
            try:
                while mp.status == "running":
                    await asyncio.sleep(notice.interval_seconds)
                    if mp.status != "running":
                        break
                    pending = PendingNotice(
                        notice=notice, mp=mp, kind="periodic",
                    )
                    await self.deliver(
                        mp.key, pending,
                        notice.wake_channel,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("process-tools 周期通知任务异常")

        notice.periodic_task = asyncio.create_task(_loop())

    def _stop_periodic(self, notice: Notice) -> None:
        task = notice.periodic_task
        if task and not task.done():
            task.cancel()
        notice.periodic_task = None


# ── 单例 ──────────────────────────────────────────────────

_NOTIFIER: Optional[Notifier] = None


def get_notifier() -> Notifier:
    global _NOTIFIER
    if _NOTIFIER is None:
        _NOTIFIER = Notifier()
    return _NOTIFIER


def reset_notifier() -> None:
    """测试用：重置单例。"""
    global _NOTIFIER
    _NOTIFIER = None
