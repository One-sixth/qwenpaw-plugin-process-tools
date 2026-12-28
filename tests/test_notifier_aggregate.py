# -*- coding: utf-8 -*-
"""会话聚合器（0.6.0）核心行为回归。

钉死作者拍板的状态机：
- 首条通知启动 3s 聚合窗口（测试压缩为毫秒级）；
- 窗口到点会话忙 → 以窗口粒度忙等，**无上限、永不放弃**，期间新
  通知继续累积，重试时聚合文本包含新到的通知；
- 空闲时取走累积全部一口气投出（console=一气泡+一唤醒；IM=一回合）；
- 真失败（fail）消费本批不重试；
- console 气泡只在最终投递时发（busy 重试期间不重复刷气泡）；
- flusher 投递完退出，新通知懒启动（生命周期闭环）。
"""

import asyncio
import os

import pytest

import notifier as notifier_mod
from manager import ManagedProcess
from notifier import Notifier, PendingNotice

WINDOW = 0.01  # 聚合窗口压缩到毫秒级


def wait_done(nt, acc_key, rounds=800):
    """返回 async 等待 flusher 消费完并退出的协程。"""

    async def _main():
        acc = nt._accumulators.get(acc_key)
        assert acc is not None, "enqueue 必须建立累积器"
        for _ in range(rounds):
            if not acc.items and (
                acc.flusher_task is None or acc.flusher_task.done()
            ):
                return
            await asyncio.sleep(0.01)
        raise AssertionError("flusher 未在预期时间内完成")

    return _main()


def run(coro):
    return asyncio.run(coro)


def test_busy_waits_forever_and_accumulates(monkeypatch):
    """忙 → 忙等（窗口粒度）→ 期间新通知累积 → 重试批次含新通知。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", WINDOW)

    attempts = []

    async def flaky_ms_once(self, a, u, s, channel, text):
        attempts.append(text)
        if len(attempts) < 3:  # 前两次忙，第三次成功
            return "busy", "会话忙"
        return "ok", ""

    monkeypatch.setattr(Notifier, "_messenger_once", flaky_ms_once)

    nt = Notifier()
    key = ("a", "u", "sess-busy")
    acc_key = ("a", "u", "sess-busy", "wecom")

    async def main():
        await nt.deliver(key, PendingNotice(text="第一条"), wake_channel="wecom")
        # 等 flusher 进入忙等（前两次尝试）
        for _ in range(50):
            if len(attempts) >= 1:
                break
            await asyncio.sleep(0.01)
        await nt.deliver(key, PendingNotice(text="第二条"), wake_channel="wecom")  # 忙等期间入队
        await wait_done(nt, acc_key)

    run(main())
    assert len(attempts) == 3
    assert "第一条" in attempts[0] and "第二条" not in attempts[0], (
        "首投时第二条尚未入队"
    )
    assert "第一条" in attempts[1] and "第二条" in attempts[1], (
        "忙等期间新通知聚合进重试批次（作者设计语义）"
    )
    assert attempts[2] == attempts[1], "第三次尝试成功，批次一致"


def test_fail_consumes_batch_without_retry(monkeypatch):
    """真失败（频道未配置等）：消费本批、不重试、flusher 退出。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", WINDOW)

    attempts = []

    async def failing_ms_once(self, a, u, s, channel, text):
        attempts.append(text)
        return "fail", "IM唤醒❌(频道未配置: wecom)"

    monkeypatch.setattr(Notifier, "_messenger_once", failing_ms_once)

    nt = Notifier()
    key = ("a", "u", "sess-fail")
    acc_key = ("a", "u", "sess-fail", "wecom")

    async def main():
        await nt.deliver(key, PendingNotice(text="孤批通知"), wake_channel="wecom")
        await wait_done(nt, acc_key)
        # flusher 已退出（items 空），再入队会懒启动新 flusher
        await nt.deliver(key, PendingNotice(text="第二批"), wake_channel="wecom")
        await wait_done(nt, acc_key)

    run(main())
    assert len(attempts) == 2, "fail 不重试；新通知懒启动新批次"
    assert attempts[0] == "孤批通知"
    assert attempts[1] == "第二批"


def test_console_bubble_only_on_final_delivery(monkeypatch):
    """console：busy 重试期间不发气泡；最终成功才发一条聚合气泡。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", WINDOW)
    cps = pytest.importorskip("qwenpaw.app.console_push_store")

    pushed = []

    async def fake_push(session_id, text, *, sticky=False):
        pushed.append(text)

    attempts = []

    async def busy_then_ok(self, a, u, s, text):
        attempts.append(text)
        if len(attempts) < 2:
            return "busy", "会话忙"
        return "ok", ""

    # 显式让 resolver 返回空：unknown 路径确定可复现，不靠虚构 session 碰运气
    async def fake_find_empty(cfg, session_id, agent_id):
        return []

    import sys

    resolver_mod = sys.modules.get("qwenpaw.app.chats.resolver")
    if resolver_mod is None:
        import qwenpaw.app.chats.resolver as resolver_mod
    monkeypatch.setattr(resolver_mod, "find_chat_matches", fake_find_empty)

    monkeypatch.setattr(cps, "append", fake_push)
    monkeypatch.setattr(Notifier, "_wake_once", busy_then_ok)

    nt = Notifier()
    key = ("a", "u", "sess-bubble")
    acc_key = ("a", "u", "sess-bubble", "console")

    async def main():
        await nt.deliver(key, PendingNotice(text="通知A"), wake_channel="console")
        for _ in range(50):
            if len(attempts) >= 1:
                break
            await asyncio.sleep(0.01)
        await nt.deliver(key, PendingNotice(text="通知B"), wake_channel="console")
        await wait_done(nt, acc_key)

    run(main())
    assert len(pushed) == 1, "只有最终成功那次发气泡"
    # 2026-12-05 气泡格式：[进程通知] 前缀 + 聚合头 + chat_id 行；
    # 聚合正文（含通知B）只走唤醒 prompt，不进 UI 气泡。
    lines = pushed[0].split("\n")
    assert lines[0] == "[进程通知]", "首行是固定前缀，区分其他程序的通知"
    # 聚合文本首行是 _join_notice_text 的聚合头（单条通知时才是 [进程 #N...]）
    assert lines[1].startswith("【进程通知聚合"), "第二行是聚合头"
    # 本测已显式 mock resolver 返回空（fake_find_empty）→ 必须写 unknown，绝不降级 session_id
    assert lines[-1] == "chat_id=unknown", "反查失败写 unknown，不降级 session_id"
    assert "chat_id=sess-bubble" not in pushed[0], "降级的 session_id 不得进气泡"
    assert "通知B" not in pushed[0], "新格式：聚合正文不进气泡"


def test_bubble_chat_id_uses_resolved_uuid(monkeypatch):
    """反查成功时气泡尾行是真 chat UUID（精确断言，防降级回归无牙）。"""
    cps = pytest.importorskip("qwenpaw.app.console_push_store")
    resolved = "d1f37ada-d32b-45a0-9d04-a9dcfbdc63f8"

    class _Chat:
        id = resolved

    class _Match:
        chat = _Chat()

    async def fake_find(cfg, session_id, agent_id):
        return [_Match()]

    pushed = []

    async def fake_push(session_id, text, *, sticky=False):
        pushed.append(text)

    async def ok(self, a, u, s, text):
        return "ok", ""

    monkeypatch.setattr(cps, "append", fake_push)
    monkeypatch.setattr(Notifier, "_wake_once", ok)
    # resolver 是运行时 import，patch 到模块源头上
    import sys

    resolver_mod = sys.modules.get("qwenpaw.app.chats.resolver")
    if resolver_mod is None:
        import qwenpaw.app.chats.resolver as resolver_mod
    monkeypatch.setattr(resolver_mod, "find_chat_matches", fake_find)

    nt = Notifier()
    key = ("a", "u", "sess-uuid")
    acc_key = ("a", "u", "sess-uuid", "console")

    async def main():
        await nt.deliver(key, PendingNotice(text="通知X"), wake_channel="console")
        await wait_done(nt, acc_key)

    run(main())
    assert len(pushed) == 1
    lines = pushed[0].split("\n")
    # 三行格式：固定前缀 / 单条直通的通知首行 / chat_id 尾行
    assert lines[0] == "[进程通知]", "首行是固定前缀"
    assert lines[1] == "通知X", "单条通知第二行是通知首行，非聚合头"
    assert lines[-1] == f"chat_id={resolved}", "尾行必须是 resolver 反查的真 UUID"
    assert lines[-1] != "chat_id=sess-uuid", "不得用 session_id 冒充 chat_id"


def test_join_notice_text_shapes():
    """聚合文本：单条直通；多条带数量标头 + 分隔线。"""
    assert Notifier._join_notice_text(["单条"]) == "单条"
    joined = Notifier._join_notice_text(["A", "B", "C"])
    assert joined.startswith("【进程通知聚合 ×3】")
    assert "A" in joined and "B" in joined and "C" in joined
    assert joined.count("─" * 24) == 2  # 3 条之间 2 道分隔线


def test_flusher_exception_drops_taken_batch_and_resets_task(monkeypatch):
    """flusher 异常路径（0.6.5 swap-and-clear 语义变更）：批次已拿走
    即已消费，异常时批次丢弃（与 fail 不重试同哲学，杜绝毒丸批次
    反复炸 flusher）、flusher_task 复位、新通知懒启动正常投出。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", WINDOW)

    attempts = []

    async def broken_then_ok(self, a, u, s, channel, text):
        attempts.append(text)
        if len(attempts) == 1:
            raise RuntimeError("信使通道瞬时崩坏")
        return "ok", ""

    monkeypatch.setattr(Notifier, "_messenger_once", broken_then_ok)

    nt = Notifier()
    key = ("a", "u", "sess-crash")
    acc_key = ("a", "u", "sess-crash", "wecom")

    async def main():
        await nt.deliver(key, PendingNotice(text="幸存通知"), wake_channel="wecom")
        # 等 flusher 异常退出（拿走的批次随异常丢弃）
        acc = nt._accumulators[acc_key]
        for _ in range(200):
            if acc.flusher_task is None or acc.flusher_task.done():
                break
            await asyncio.sleep(0.01)
        assert acc.flusher_task is None or acc.flusher_task.done()
        assert not acc.items, "拿走即消费：异常批次不回流累积器"
        # 新通知入队 → 懒启动新 flusher → 正常投出
        await nt.deliver(key, PendingNotice(text="后续通知"), wake_channel="wecom")
        await wait_done(nt, acc_key)

    run(main())
    assert len(attempts) == 2
    assert attempts[0] == "幸存通知"
    assert attempts[1] == "后续通知", "异常批次已丢弃，只投新通知"


def test_single_notice_passes_through_verbatim(monkeypatch):
    """单条通知不套聚合标头，原样投递（console 唤醒文本保真）。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", WINDOW)

    woken = []

    async def fake_wake_once(self, a, u, s, text):
        woken.append(text)
        return "ok", ""

    monkeypatch.setattr(Notifier, "_wake_once", fake_wake_once)

    nt = Notifier()
    key = ("a", "u", "sess-single")
    acc_key = ("a", "u", "sess-single", "console")

    async def main():
        await nt.deliver(key, PendingNotice(text="[进程 #1 ✅ 已完成] exit=0"), wake_channel="console")
        await wait_done(nt, acc_key)

    run(main())
    assert woken == ["[进程 #1 ✅ 已完成] exit=0"]


def test_notifier_texts_separator_line(tmp_dir):
    """v0.6.7：通知文本输出段同款分隔线家族；占位不加分隔线。"""
    nt = Notifier()
    # 有输出：完成/周期通知文本均含分隔线
    log = os.path.join(tmp_dir, "p.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write("notice-line\n")
    mp = ManagedProcess(1, "python -c pass", ("a", "u", "s"), tmp_dir, log)
    comp = nt.build_completion_text(mp)
    peri = nt.build_periodic_text(mp)
    assert "————stdout/stderr————" in comp
    assert "————stdout/stderr————" in peri
    assert "notice-line" in comp and "notice-line" in peri
    # 短输出（未超长）：完成通知不显示路径（条件显示，省 token）；周期本就无路径
    assert "日志：" not in comp
    assert "日志：" not in peri
    # 空日志：占位，无分隔线
    empty_log = os.path.join(tmp_dir, "empty.log")
    open(empty_log, "w", encoding="utf-8").close()
    mp2 = ManagedProcess(2, "python -c pass", ("a", "u", "s"), tmp_dir, empty_log)
    comp2 = nt.build_completion_text(mp2)
    peri2 = nt.build_periodic_text(mp2)
    assert "（无输出）" in comp2 and "以下为" not in comp2
    assert "（暂无输出）" in peri2 and "以下为" not in peri2


def test_notifier_completion_no_path_even_when_truncated(tmp_dir):
    """完成通知：日志超长也不给路径（路径仅 check），note 改指 read_output。"""
    nt = Notifier()
    from notifier import TAIL_CHARS_IN_NOTICE
    log = os.path.join(tmp_dir, "long.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write("x" * (TAIL_CHARS_IN_NOTICE + 100))
    mp = ManagedProcess(3, "python -c pass", ("a", "u", "s"), tmp_dir, log)
    comp = nt.build_completion_text(mp)
    assert "日志：" not in comp, "完成通知不给路径"
    assert "请用 communicate read_output 从左读" in comp, "超长→括号提示指 read_output"


# ── A+B：周期通知入队固化快照 + 同进程折叠为最新一条 ──


def _fake_mp(num=1, key=("a", "u", "sess-fold"), elapsed=60.0, tail="log-1\n"):
    """轻量进程替身：可推进 elapsed 与日志尾，验证快照固化时点。"""
    from types import SimpleNamespace

    state = {"elapsed": elapsed, "tail": tail}

    def get_mem_log_tail_chars(max_chars):
        return state["tail"][-max_chars:], len(state["tail"])

    mp = SimpleNamespace(
        num=num, name="", command="python job.py", key=key,
        status="running", log_lost=False,
        elapsed=lambda: state["elapsed"],
        get_mem_log_tail_chars=get_mem_log_tail_chars,
        add_listener=lambda fn: None,
    )
    mp._state = state
    return mp


def test_periodic_snapshot_frozen_at_enqueue(monkeypatch):
    """方案 A：周期通知入队即固化快照，投递/渲染时刻变化不刷新文本。"""
    from notifier import Notice

    nt = Notifier()
    mp = _fake_mp(elapsed=60.0, tail="first-log\n")
    notice = Notice(process_num=1, session_key=mp.key, interval_seconds=0)
    captured = []

    async def fake_deliver(self, key, pending, wake_channel="console"):
        captured.append(pending)
        mp.status = "completed"  # 首轮后让 _loop 退出，只产一条
        return "记录"

    monkeypatch.setattr(Notifier, "deliver", fake_deliver)

    async def main():
        nt._start_periodic(mp, notice)
        for _ in range(100):
            if captured:
                break
            await asyncio.sleep(0.01)
        assert captured, "周期循环应入队一条"
        await asyncio.wait_for(notice.periodic_task, 1.0)

    run(main())
    p = captured[0]
    assert p.kind == "periodic" and p.notice is notice and p.mp is mp
    assert p.text is not None and "已运行 1m00s" in p.text
    assert "first-log" in p.text
    # 入队后进程继续跑、日志变化：render 仍返回入队时固化的快照
    mp._state["elapsed"] = 600.0
    mp._state["tail"] = "second-log\n"
    rendered = p.render(nt)
    assert rendered == p.text
    assert "已运行 10m00s" not in rendered and "second-log" not in rendered


def test_fold_periodic_keeps_latest_per_process_only():
    """方案 B：同进程待发周期条目折叠为最新一条；不同进程与完成/直通条目不动。"""
    from notifier import Notice

    n1 = Notice(process_num=1, session_key=("a", "u", "s"))
    n2 = Notice(process_num=2, session_key=("a", "u", "s"))
    p1_old = PendingNotice(notice=n1, kind="periodic", text="p1-A")
    p2 = PendingNotice(notice=n2, kind="periodic", text="p2-A")
    p1_new = PendingNotice(notice=n1, kind="periodic", text="p1-B")
    comp = PendingNotice(notice=n1, kind="completion", text="comp-1")
    direct = PendingNotice(text="direct")

    kept = Notifier._fold_periodic([p1_old, p2, p1_new, comp, direct])
    assert kept == [p2, p1_new, comp, direct], (
        "同进程周期只留最新；其他条目原序保留"
    )


def test_busy_periodic_queue_folds_to_latest_snapshot(monkeypatch):
    """A+B 联合：长忙等期间多次周期通知只投最新一条固化快照（防 ×N 刷屏）。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", WINDOW)
    from notifier import Notice

    nt = Notifier()
    mp = _fake_mp(elapsed=60.0, tail="log-1\n")
    notice = Notice(process_num=1, session_key=mp.key, interval_seconds=900)
    attempts = []

    async def busy_then_ok(self, a, u, s, text):
        attempts.append(text)
        return ("busy", "会话忙") if len(attempts) < 4 else ("ok", "")

    monkeypatch.setattr(Notifier, "_wake_once", busy_then_ok)
    key, acc_key = mp.key, (*mp.key, "console")

    async def main():
        for i in range(1, 6):
            mp._state["elapsed"] = i * 60.0
            mp._state["tail"] = f"log-{i}\n"
            pending = PendingNotice(
                notice=notice, mp=mp, kind="periodic",
                text=nt.build_periodic_text(mp),
            )
            await nt.deliver(key, pending)
            await asyncio.sleep(WINDOW)
        await wait_done(nt, acc_key)

    run(main())
    final = attempts[-1]
    assert "【进程通知聚合" not in final, "同进程周期通知折叠为单条，不出现聚合头"
    assert "已运行 5m00s" in final and "log-5" in final
    assert all(f"已运行 {i}m00s" not in final for i in range(1, 5))
    assert final.count("————stdout/stderr————") == 1


def test_folded_periodic_revoked_by_cancel(monkeypatch):
    """B 不破坏 cancel 闸②：折叠后的同进程周期待发条目可被一次撤回。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", 1.0)
    from notifier import Notice

    nt = Notifier()
    mp = _fake_mp()
    notice = Notice(process_num=1, session_key=mp.key, interval_seconds=900)
    key, acc_key = mp.key, (*mp.key, "console")

    async def main():
        nt.register(mp, notice)
        for i in range(3):
            await nt.deliver(
                key, PendingNotice(notice=notice, mp=mp, kind="periodic", text=f"p{i}")
            )
        acc = nt._accumulators[acc_key]
        assert len(acc.items) == 1, "3 条折叠为 1"
        assert nt.cancel(key, 1) == 1, "撤回折叠后的待发条目"
        assert not acc.items
        task = acc.flusher_task
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        nt._stop_periodic(notice)

    run(main())


def test_busy_survivor_folded_with_new_periodic(monkeypatch):
    """忙等 _deliver_once 期间新周期入队：放回 survivors 时一并折叠。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", WINDOW)
    from notifier import Notice

    nt = Notifier()
    mp = _fake_mp(elapsed=60.0, tail="log-1\n")
    notice = Notice(process_num=1, session_key=mp.key, interval_seconds=900)
    attempts = []

    async def busy_with_new_periodic(self, k, text, channel):
        attempts.append(text)
        if len(attempts) == 1:
            mp._state["elapsed"] = 120.0
            mp._state["tail"] = "log-2\n"
            await nt.deliver(
                mp.key, PendingNotice(
                    notice=notice, mp=mp, kind="periodic",
                    text=nt.build_periodic_text(mp),
                ),
                channel,
            )
            return "busy", "会话忙"
        return "ok", ""

    monkeypatch.setattr(Notifier, "_deliver_once", busy_with_new_periodic)
    key, acc_key = mp.key, (*mp.key, "console")

    async def main():
        await nt.deliver(key, PendingNotice(
            notice=notice, mp=mp, kind="periodic",
            text=nt.build_periodic_text(mp),
        ))
        await wait_done(nt, acc_key)

    run(main())
    assert "【进程通知聚合" not in attempts[-1], "旧 survivor 与新快照不得共存"
    assert "已运行 2m00s" in attempts[-1] and "log-2" in attempts[-1]
    assert "已运行 1m00s" not in attempts[-1] and "log-1" not in attempts[-1]


def test_periodic_snapshot_io_error_keeps_task_alive(monkeypatch):
    """A 的 I/O 失败按 tick 隔离：单轮读日志异常不杀死周期任务。"""
    from notifier import Notice

    nt = Notifier()
    mp = _fake_mp(elapsed=60.0)
    notice = Notice(process_num=1, session_key=mp.key, interval_seconds=0)
    captured = []

    async def fake_deliver(self, key, pending, wake_channel="console"):
        captured.append(pending)
        return "记录"

    monkeypatch.setattr(Notifier, "deliver", fake_deliver)
    orig = mp.get_mem_log_tail_chars
    calls = [0]

    def flaky_tail(max_chars):
        calls[0] += 1
        if calls[0] == 1:
            raise OSError("log file vanished / locked")
        return orig(max_chars)

    mp.get_mem_log_tail_chars = flaky_tail

    async def main():
        nt._start_periodic(mp, notice)
        for _ in range(200):
            if captured or notice.periodic_task.done():
                break
            await asyncio.sleep(0.01)
        assert not notice.periodic_task.done(), "单轮 I/O 异常不得终止周期任务"
        assert captured, "下一轮应成功入队"
        notice.periodic_task.cancel()
        await asyncio.gather(notice.periodic_task, return_exceptions=True)

    run(main())
    assert calls[0] >= 2


def test_deliver_folds_periodic_at_enqueue(monkeypatch):
    """B 接入点有牙：连续 deliver 同进程周期通知，累积器只留最新一条。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", 1.0)
    from notifier import Notice

    nt = Notifier()
    mp = _fake_mp()
    notice = Notice(process_num=1, session_key=mp.key, interval_seconds=900)
    key, acc_key = mp.key, (*mp.key, "console")

    async def main():
        nt.register(mp, notice)
        for i in range(2):
            await nt.deliver(
                key, PendingNotice(notice=notice, mp=mp, kind="periodic", text=f"p{i}")
            )
        acc = nt._accumulators[acc_key]
        assert len(acc.items) == 1 and acc.items[0].text == "p1"
        task = acc.flusher_task
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        nt._stop_periodic(notice)

    run(main())
