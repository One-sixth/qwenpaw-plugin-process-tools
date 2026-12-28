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
  **完成通知投递前一刻渲染、周期通知入队即固化快照**（A+B：同会话
  同进程待发周期条目折叠为最新一条；撤回不可及窗口按 kind 分述：
  完成＝渲染完成→HTTP 发出，周期＝入队快照构建→HTTP 发出）：
    1. 首条通知启动 flusher，睡 ``FLUSH_WINDOW_SECONDS``（3s）聚合
       后续通知；
    2. 窗口到点**原子拿走全部累积并清空队列**（拿走即消费）→ 渲染
       时过滤已取消条目（三道闸之二）→ 空则退出；队列已空，投递
       期间新通知直接入队、不受本批影响；
    3. 会话忙（console 唤醒 409 / 信使 gate+tracker）→ 存活条目与
       投递期间新到条目**一并折叠后放回队首**（保持顺序，同进程周期
       只留最新，已取消的不放回）再等 3s **忙等无上限、永不放弃**；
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
  2. 唤醒 agent：POST ``/console/chat`` 流式对话端点（内核官方 kit；
     拿 200/409 后立即关闭 SSE，run 在后台继续，不写 task_store ⇒
     宿主 2.3.1.post1 不再为唤醒轮注入 ``<task-notification>`` 回执；
     忙 409 → flusher 忙等）。**约束**：该端点按 (session_id,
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

import httpx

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
    items 入队即折叠同进程周期条目；flusher 按窗口 swap-and-clear
    原子拿走并清空（单线程操作，无 await 点）。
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
    # 注册时的频道快照（contextvar）：console 走气泡 + /console/chat 流式唤醒双投递；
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
        """直通/已固化文本原样；仅完成通知与兜底分支投递前一刻构建。

        完成通知在进程结束后渲染，exit_code/时长/日志尾部已冻结，
        内容与前置生成一致；周期通知由 _start_periodic 入队时即固化
        快照（A+B），延迟渲染分支仅作兜底。完成通知渲染的日志读取
        在 read_log_tail 源头兜底；周期快照构建的偶发 I/O 异常由
        _start_periodic per-tick 隔离，不终止周期任务。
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

        通知对象进入所属会话的累积器，由 flusher 聚合投递：入队即把
        同会话同进程的待发周期通知折叠为最新一条（A+B）；首条通知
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
        acc.items[:] = self._fold_periodic([*acc.items, pending])
        if acc.flusher_task is None or acc.flusher_task.done():
            acc.flusher_task = asyncio.create_task(self._flusher(key, acc))
        logger.info(
            "proc-tools 通知入队：会话 %s（累积 %d 条，聚合投递中）",
            session_id[:30], len(acc.items),
        )
        return f"已入队聚合（会话累积 {len(acc.items)} 条）"

    @staticmethod
    def _fold_periodic(items: list) -> list:
        """同会话同进程的待发周期通知只保留最新一条（完成通知不动）。

        周期通知是进度播报，过时的中间快照无价值；忙等期间按固定间隔
        持续入队会攒出 N 份重复文本。按 notice.process_num 折叠（兼容
        重复注册重建 Notice 对象）；直通条目（notice=None）不参与折叠。
        各进程保留最新一条，按其在输入中最后一次出现的顺序排列。
        """
        seen = set()
        kept = []
        for p in reversed(items):
            if p.kind == "periodic" and p.notice is not None:
                key = p.notice.process_num
                if key in seen:
                    continue
                seen.add(key)
            kept.append(p)
        kept.reverse()
        return kept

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
        survivors 一一对应；无 per-item try——正常路径周期条目已固化
        快照、完成通知的日志读取在源头兜底，兜底分支的偶发异常由
        _flusher 外层捕获（详见已知边界）。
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
        → 全被取消则退出 → 投递（仅 ok/fail 时队列已空，新通知直接
        入队不受本批影响）→ busy 则将 survivors 与投递期间新入队条目
        一并折叠后整表替换、下轮重试 → ok/fail 批次自然消失（无删除
        操作）；队列空则退出（下条通知懒启动）。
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
                    # 忙：存活条目与 _deliver_once 期间新入队的条目一并
                    # 折叠（整表替换，非队首插入），下轮重新聚合
                    acc.items[:] = self._fold_periodic(
                        [*survivors, *acc.items]
                    )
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

        ``/console/chat`` 端点 409 且 detail 含 "already running" = 会话忙
        → "busy"；其余 409（如会话删除中）→ "fail"，防无限忙等。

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
        """同步提交 console 唤醒（放 to_thread 跑）。

        user_id 必须是 contextvar 的真实用户维度：``/console/chat``
        用 (session_id, user_id, channel) 三元组**全等**匹配 chat，
        任何一维写死都会在错配时静默新建一个幽灵会话（v0.1.1 实机
        踩坑：写死 "main" 导致通知投递到凭空创建的新 chat）。

        POST /console/chat（相对内核 client base ≡ 绝对 /api/console/chat）
        拿 200/409 后立即关闭 SSE，run 在后台继续；不写 task_store ⇒
        宿主 2.3.1.post1 不再为唤醒轮注入 <task-notification> 回执。

        Returns:
            {"ok": True} | {"conflict": True} | {"ok": False, "error": ...}
        """
        try:
            from qwenpaw.agents.tools.agent_management import (
                create_agent_api_client,
                resolve_agent_api_base_url,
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
        headers = {"X-Agent-Id": agent_id} if agent_id else {}
        # 响应压缩中间件缓存响应头直到首个 SSE body，read 需覆盖首事件等待
        timeout = httpx.Timeout(connect=5, read=120, write=15, pool=5)
        try:
            base_url = resolve_agent_api_base_url()
            with create_agent_api_client(base_url) as client, client.stream(
                "POST", "/console/chat", json=payload,
                headers=headers, timeout=timeout,
            ) as resp:
                if resp.status_code == 409:
                    try:
                        body = resp.json()
                        detail = (
                            body.get("detail") if isinstance(body, dict) else None
                        )
                    except Exception:  # noqa: BLE001
                        # 非 JSON 响应（异常反代/网关）不得折叠成 busy 无限忙等
                        return {"ok": False, "error": "409: 响应体解析失败"}
                    # 仅「已有任务在跑」判 busy；会话删除中归 fail 防无限忙等
                    if not detail or "already running" in str(detail).lower():
                        return {"conflict": True}
                    return {"ok": False, "error": f"409: {detail}"}
                resp.raise_for_status()
                return {"ok": True}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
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
                    try:
                        text = self.build_periodic_text(mp)
                    except Exception:  # noqa: BLE001
                        # 日志读失败等偶发 I/O 不终止周期任务，下轮重试
                        logger.exception(
                            "process-tools 周期快照构建失败（跳过本轮）"
                        )
                        continue
                    pending = PendingNotice(
                        notice=notice, mp=mp, kind="periodic",
                        text=text,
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
