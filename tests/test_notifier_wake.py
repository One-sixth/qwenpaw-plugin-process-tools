# -*- coding: utf-8 -*-
"""唤醒投递回归测试（v0.1.2 幽灵会话 bug 钉死）。

背景（实机踩坑）：/console/chat 端点用
``(session_id, user_id, channel)`` 三元组**全等**匹配 chat，找不到就
``get_or_create_chat`` 静默新建。v0.1.1 的 payload 把 user_id 写死为
"main"，与 console 会话真实 user_id（如 "default"）错配，导致完成通知
唤醒投递到一个凭空创建的幽灵 chat，而不是注册通知的原会话。
2.3.1.post1 起改走 /console/chat（不写 task_store），根除宿主
``<task-notification>`` 二次回执；HTTP sink 一律用 MockTransport 钉死。
"""

import asyncio
import json

import httpx
import pytest

import notifier as notifier_mod
import utils as utils_mod
from helpers import chunk_text, is_error, py_cmd, run
from manager import get_manager
from tools.notice import process_tools_notice
from tools.exec import process_tools_exec

Notifier = notifier_mod.Notifier
PendingNotice = notifier_mod.PendingNotice


# ── 1) payload 保真：真实 user_id/session_id，绝不再写死 "main" ──


class _SseStream(httpx.SyncByteStream):
    """httpx SyncByteStream 替身：记录 close 与是否被迭代（不得迭代 SSE）。"""

    def __init__(self, closed: list, iterated: list):
        self._closed = closed
        self._iterated = iterated

    def __iter__(self):
        self._iterated.append(True)
        yield b'data: {"type": "chunk"}\n\n'

    def close(self):
        self._closed.append(True)


def _install_console_sink(monkeypatch, handler, base="http://127.0.0.1:9"):
    """把内核 client 指向 MockTransport；返回请求/超时记录。"""
    am = pytest.importorskip(
        "qwenpaw.agents.tools.agent_management",
        reason="唤醒 kit 依赖 QwenPaw 内核",
    )
    calls = {"requests": [], "urls": [], "timeouts": []}
    monkeypatch.setattr(am, "resolve_agent_api_base_url", lambda: base)

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls["requests"].append(request)
        return handler(request)

    monkeypatch.setattr(
        am, "create_agent_api_client",
        lambda url: (
            calls["urls"].append(url) or
            httpx.Client(
                base_url=url if url.endswith("/api") else url + "/api",
                transport=httpx.MockTransport(wrapped),
            )
        ),
    )
    orig_stream = httpx.Client.stream

    def spy_stream(self, method, url, **kwargs):
        calls["timeouts"].append(kwargs.get("timeout"))
        return orig_stream(self, method, url, **kwargs)

    monkeypatch.setattr(httpx.Client, "stream", spy_stream)
    return calls


def test_submit_wake_task_payload_uses_real_user(monkeypatch):
    """payload 三元组与 X-Agent-Id 保真；走 /console/chat，无 task_id。"""
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/console/chat"
        assert request.headers.get("X-Agent-Id") == "agent-A"
        payloads.append(json.loads(request.content))
        return httpx.Response(200, content=b"data: ok\n\n")

    calls = _install_console_sink(monkeypatch, handler)
    out = Notifier._submit_wake_task("agent-A", "user-real", "sess-1", "正文")
    assert out == {"ok": True}, "不登记 task_store，不再返回 task_id"
    assert len(payloads) == 1
    payload = payloads[0]
    assert payload["user_id"] == "user-real", "user_id 必须来自会话真实维度"
    assert payload["user_id"] != "main", "v0.1.1 写死 main 是幽灵会话根因"
    assert payload["session_id"] == "sess-1"
    assert payload["channel"] == "console"
    assert payload["request_context"] == {"source": "process_tools_notice"}
    assert len(calls["requests"]) == 1
    assert calls["urls"][-1] == "http://127.0.0.1:9", "必须用内核解析的 base_url"


def test_submit_wake_task_empty_user_falls_back_default(monkeypatch):
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, content=b"data: ok\n\n")

    _install_console_sink(monkeypatch, handler)
    assert Notifier._submit_wake_task("agent-A", "", "s", "正文") == {"ok": True}
    assert payloads[0]["user_id"] == "default"


# ── 1b) 信使提交（0.5.0 非 console 通道）：payload 保真 + 409/错误映射 ──


def test_submit_messenger_task_payload_and_header():
    """信使提交：真实三元组进 payload；X-Agent-Id 携带注册 agent 维度。"""
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("qwenpaw.agents.tools.agent_management")

    captured = {}

    class FakeResp:
        status_code = 200

        def json(self):
            return {"ok": True}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, headers=None, **kw):
            captured["url"] = url
            captured["payload"] = json
            captured["headers"] = headers
            return FakeResp()

    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(httpx, "Client", FakeClient)
        monkey.setattr(
            "qwenpaw.agents.tools.agent_management."
            "resolve_agent_api_base_url",
            lambda: "http://127.0.0.1:9",
        )
        out = Notifier._submit_messenger_task(
            "agent-A", "user-real", "wecom:user-real", "wecom", "正文",
        )
    finally:
        monkey.undo()
    assert out == {"ok": True}
    assert captured["url"].endswith("/api/process-tools/wake-channel")
    payload = captured["payload"]
    assert payload == {
        "channel": "wecom",
        "user_id": "user-real",
        "session_id": "wecom:user-real",
        "text": "正文",
    }
    assert captured["headers"]["X-Agent-Id"] == "agent-A"


def test_submit_messenger_task_maps_409_and_error():
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("qwenpaw.agents.tools.agent_management")

    class FakeResp:
        def __init__(self, status_code, body):
            self.status_code = status_code
            self._body = body
            self.text = str(body)

        def json(self):
            if isinstance(self._body, dict):
                return self._body
            raise ValueError("not json")

    class FakeClient:
        def __init__(self, responder):
            self._responder = responder

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **kw):
            return self._responder()

    responses = iter([
        FakeResp(409, {"detail": "busy"}),
        FakeResp(404, {"detail": "频道未配置: wecom"}),
    ])
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(
            httpx, "Client", lambda *a, **kw: FakeClient(
                lambda: next(responses),
            ),
        )
        monkey.setattr(
            "qwenpaw.agents.tools.agent_management."
            "resolve_agent_api_base_url",
            lambda: "http://127.0.0.1:9",
        )
        busy = Notifier._submit_messenger_task("a", "u", "s", "wecom", "t")
        err = Notifier._submit_messenger_task("a", "u", "s", "wecom", "t")
    finally:
        monkey.undo()
    assert busy == {"busy": True}, "409 必须映射为 busy（触发重试）"
    assert err["ok"] is False
    assert "频道未配置" in err["error"]


def test_messenger_once_busy_mapping(monkeypatch):
    """_messenger_once：busy 响应映射为 "busy"（重试归 flusher）。"""
    nt = Notifier()

    async def fake_to_thread(fn, *args):
        return {"busy": True}

    monkeypatch.setattr(notifier_mod.asyncio, "to_thread", fake_to_thread)

    async def main():
        return await nt._messenger_once("a", "u", "s", "wecom", "t")

    status, _reason = run(main())
    assert status == "busy"


def test_messenger_once_error_passthrough(monkeypatch):
    """_messenger_once：非 busy 错误 → "fail" 且 reason 原样（不重试）。"""
    nt = Notifier()
    calls = []

    async def fake_to_thread(fn, *args):
        calls.append(1)
        return {"ok": False, "error": "500: 内部错误"}

    monkeypatch.setattr(notifier_mod.asyncio, "to_thread", fake_to_thread)

    async def main():
        return await nt._messenger_once("a", "u", "s", "wecom", "t")

    status, reason = run(main())
    assert status == "fail"
    assert reason == "500: 内部错误"
    assert len(calls) == 1, "单次语义：不得内部重试"



# ── 2) deliver 双投递语义：气泡按 session_id；唤醒仅 console 且带真实 user ──


def test_deliver_enqueues_and_flusher_aggregates_console(monkeypatch):
    """0.6.0：deliver 入队；flusher 把窗口内多条通知聚合为一次双投递。"""
    cps = pytest.importorskip("qwenpaw.app.console_push_store")
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", 0.01)

    pushed = []

    async def fake_push(session_id, text, *, sticky=False):
        pushed.append((session_id, text))

    woken = []

    async def fake_wake_once(self, agent_id, user_id, session_id, text):
        woken.append((agent_id, user_id, session_id, text))
        return "ok", ""

    monkeypatch.setattr(cps, "append", fake_push)
    monkeypatch.setattr(Notifier, "_wake_once", fake_wake_once)

    nt = Notifier()
    key = ("agent-1", "user-x", "sess-9")
    acc_key = ("agent-1", "user-x", "sess-9", "console")

    async def main():
        await nt.deliver(key, PendingNotice(text="通知A"), wake_channel="console")
        await nt.deliver(key, PendingNotice(text="通知B"), wake_channel="console")
        await _wait_flusher_done(nt, acc_key)

    run(main())
    assert len(woken) == 1, "窗口内两条通知必须聚合为一次唤醒"
    assert "通知A" in woken[0][3] and "通知B" in woken[0][3]
    assert len(pushed) == 1, "一条聚合气泡"
    assert "进程通知聚合 ×2" in pushed[0][1]
    assert pushed[0][0] == "sess-9"


def test_deliver_enqueues_messenger_path(monkeypatch):
    """0.6.0：非 console 走 _messenger_once（聚合文本整条投出）。"""
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", 0.01)

    called = []

    async def fake_ms_once(self, a, u, s, channel, text):
        called.append((channel, a, u, s, text))
        return "ok", ""

    monkeypatch.setattr(Notifier, "_messenger_once", fake_ms_once)

    nt = Notifier()
    key = ("agent-1", "user-x", "wecom-sess")
    acc_key = ("agent-1", "user-x", "wecom-sess", "wecom")

    async def main():
        await nt.deliver(key, PendingNotice(text="通知A"), wake_channel="wecom")
        await _wait_flusher_done(nt, acc_key)

    run(main())
    assert len(called) == 1
    assert called[0][0] == "wecom"
    assert called[0][1:4] == ("agent-1", "user-x", "wecom-sess")
    assert "通知A" in called[0][4]


async def _wait_flusher_done(nt, acc_key, rounds=500):
    """轮询等待 flusher 消费完并退出（测试辅助）。"""
    import asyncio

    acc = nt._accumulators.get(acc_key)
    assert acc is not None, "enqueue 必须建立累积器"
    for _ in range(rounds):
        if not acc.items and (
            acc.flusher_task is None or acc.flusher_task.done()
        ):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("flusher 未在预期时间内完成")


def test_deliver_surfaces_wake_failure_detail(monkeypatch):
    """0.6.0：console 唤醒 fail 时气泡仍发（通知文本至少可见）。"""
    cps = pytest.importorskip("qwenpaw.app.console_push_store")
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", 0.01)

    pushed = []

    async def fake_push(session_id, text, *, sticky=False):
        pushed.append(text)

    async def fake_wake_fail(self, agent_id, user_id, session_id, text):
        return "fail", "RuntimeError: 连接被拒绝"

    monkeypatch.setattr(cps, "append", fake_push)
    monkeypatch.setattr(Notifier, "_wake_once", fake_wake_fail)

    nt = Notifier()
    key = ("a", "u", "sess-fail")

    async def main():
        await nt.deliver(key, PendingNotice(text="正文"), wake_channel="console")
        await _wait_flusher_done(nt, ("a", "u", "sess-fail", "console"))

    run(main())
    assert len(pushed) == 1 and "正文" in pushed[0], (
        "fail 时气泡仍尽力发出"
    )


def test_wake_once_exception_reason(monkeypatch):
    """_wake_once 异常路径：("fail", 类型: 消息)。"""
    nt = Notifier()

    def boom(*args, **kwargs):
        raise RuntimeError("模拟挂掉")

    monkeypatch.setattr(nt, "_submit_wake_task", boom)
    status, reason = run(nt._wake_once("a", "u", "s", "正文"))
    assert status == "fail"
    assert "RuntimeError" in reason and "模拟挂掉" in reason


def test_wake_once_error_passthrough(monkeypatch):
    """非 409 错误响应 → "fail"，reason 原样（单次语义不重试）。"""
    nt = Notifier()
    calls = []

    def fake_submit(*args, **kwargs):
        calls.append(1)
        return {"ok": False, "error": "404: 端点不存在"}

    monkeypatch.setattr(nt, "_submit_wake_task", fake_submit)
    status, reason = run(nt._wake_once("a", "u", "s", "正文"))
    assert status == "fail"
    assert reason == "404: 端点不存在"
    assert len(calls) == 1, "单次语义：不得内部重试"


def test_wake_once_busy_mapping(monkeypatch):
    """409 conflict → "busy"（flusher 忙等的信号源）。"""
    nt = Notifier()

    def fake_submit(*args, **kwargs):
        return {"conflict": True}

    monkeypatch.setattr(nt, "_submit_wake_task", fake_submit)
    status, _reason = run(nt._wake_once("a", "u", "s", "正文"))
    assert status == "busy"


# ── 3) notice 工具接线：频道快照贯穿注册；已结束进程改报错引导 wait ──


def test_notice_snapshots_channel_for_running_process(monkeypatch):
    import tools.notice as notice_tool

    monkeypatch.setattr(notice_tool, "current_channel", lambda: "wecom")

    async def main():
        await process_tools_exec(
            py_cmd("import time; time.sleep(30)"), background=True,
        )
        mp = get_manager().get(1)
        await asyncio.sleep(0.5)
        c = await process_tools_notice(1, interval_seconds=0)
        assert not is_error(c)
        stored = notifier_mod.get_notifier().get(mp.key, 1)
        assert stored.wake_channel == "wecom", "注册时应快照 contextvar 频道"
        await mp.kill()

    run(main())


def test_notice_immediate_path_retired_no_delivery(monkeypatch):
    """0.4.2 设计：已结束进程 notice → error，不投递任何东西
    （旧立即投递路径会撞前台 run 的会话忙自锁，唤醒 10 分钟空转）。"""
    import tools.notice as notice_tool

    calls = []

    async def fake_deliver(self, mp_key, pending, wake_channel="console"):
        calls.append(wake_channel)
        return "记录✅"

    monkeypatch.setattr(notice_tool, "current_channel", lambda: "telegram")
    monkeypatch.setattr(Notifier, "deliver", fake_deliver)

    async def main():
        await process_tools_exec(py_cmd("print('chan')"), background=True)
        mp = get_manager().get(1)
        assert await mp.wait(timeout=60) == 0
        c = await process_tools_notice(1)
        assert is_error(c) and "check" in chunk_text(c)
        assert calls == [], "已结束进程不得触发投递"

    run(main())


# ── 4) utils.current_channel 兜底 ──


def test_current_channel_fallback_default_console(monkeypatch):
    # 无请求上下文（contextvar 未设值/内核不可用）→ 回落 console
    assert utils_mod.current_channel() == "console"

    # contextvar 可设值时透传真实频道
    ac = pytest.importorskip("qwenpaw.app.agent_context")
    monkeypatch.setattr(
        ac, "get_current_channel", lambda: "dingtalk", raising=True,
    )
    assert utils_mod.current_channel() == "dingtalk"


# ── 1c) /console/chat 唤醒 sink 契约（根除 <task-notification> 回执）──


def test_submit_wake_task_closes_sse_without_iterating(monkeypatch):
    """200 立即关 SSE，不迭代事件流；read 超时覆盖响应压缩首包头延迟。"""
    closed, iterated = [], []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, stream=_SseStream(closed, iterated),
            headers={"content-type": "text/event-stream"},
        )

    calls = _install_console_sink(monkeypatch, handler)
    assert Notifier._submit_wake_task("agent-A", "u", "s", "正文") == {"ok": True}
    assert iterated == [], "只取状态即关闭，不得迭代 SSE"
    assert closed == [True], "SSE 流必须关闭归还连接"
    assert calls["timeouts"] and calls["timeouts"][0].read >= 120


def test_submit_wake_task_409_running_vs_deletion(monkeypatch):
    """409 仅 'already running' 判 busy；删除窗口归 fail 防无限忙等。"""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        detail = seen.pop(0)
        return httpx.Response(409, json={"detail": detail})

    calls = _install_console_sink(monkeypatch, handler)
    seen[:] = ["A task is already running for this chat. Wait for it to finish."]
    assert Notifier._submit_wake_task("a", "u", "s", "正文") == {"conflict": True}
    seen[:] = ["Conversation was deleted or deletion needs retry"]
    out = Notifier._submit_wake_task("a", "u", "s", "正文")
    assert out["ok"] is False and "409:" in out["error"]
    assert len(calls["requests"]) == 2


def test_submit_wake_task_error_mapping_single_call(monkeypatch):
    """500 / ReadTimeout / ConnectError 均归 fail，单次 HTTP 调用。"""
    responses = [
        lambda r: httpx.Response(500, text="boom"),
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow first SSE")),
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused")),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)(request)

    calls = _install_console_sink(monkeypatch, handler)
    for _ in range(3):
        out = Notifier._submit_wake_task("a", "u", "s", "正文")
        assert out["ok"] is False and out["error"]
    assert len(calls["requests"]) == 3, "单次提交只打一次 HTTP"


def test_submit_wake_task_kernel_unavailable(monkeypatch):
    """内核客户端不可用时 fail-closed，不抛异常出来。"""
    import sys

    monkeypatch.setitem(
        sys.modules, "qwenpaw.agents.tools.agent_management", None,
    )
    out = Notifier._submit_wake_task("a", "u", "s", "正文")
    assert out["ok"] is False and "内核客户端不可用" in out["error"]


def test_wake_once_busy_then_ok_via_http_sink(monkeypatch):
    """_wake_once 三态由真实 HTTP sink 驱动：busy → ok，非自证。"""
    details = ["A task is already running for this chat."]

    def handler(request: httpx.Request) -> httpx.Response:
        if details:
            return httpx.Response(409, json={"detail": details.pop(0)})
        return httpx.Response(200, content=b"data: ok\n\n")

    calls = _install_console_sink(monkeypatch, handler)
    nt = Notifier()
    assert run(nt._wake_once("a", "u", "s", "正文"))[0] == "busy"
    assert run(nt._wake_once("a", "u", "s", "正文"))[0] == "ok"
    assert len(calls["requests"]) == 2


def test_flusher_busy_to_ok_via_http_sink(monkeypatch):
    """端到端：HTTP 409 忙等期间 0 气泡，200 后发 1 条三行短气泡。"""
    import sys

    cps = pytest.importorskip("qwenpaw.app.console_push_store")
    monkeypatch.setattr(notifier_mod, "FLUSH_WINDOW_SECONDS", 0.01)
    pushed = []
    resolved = "d1f37ada-d32b-45a0-9d04-a9dcfbdc63f8"

    class _Chat:
        id = resolved

    class _Match:
        chat = _Chat()

    async def fake_find(cfg, session_id, agent_id):
        return [_Match()]

    async def fake_push(session_id, text, *, sticky=False):
        pushed.append(text)

    resolver_mod = sys.modules.get("qwenpaw.app.chats.resolver")
    if resolver_mod is None:
        import qwenpaw.app.chats.resolver as resolver_mod
    monkeypatch.setattr(resolver_mod, "find_chat_matches", fake_find)
    monkeypatch.setattr(cps, "append", fake_push)
    state = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(
                409, json={"detail": "A task is already running for this chat."},
            )
        return httpx.Response(200, content=b"data: ok\n\n")

    calls = _install_console_sink(monkeypatch, handler)
    nt = Notifier()
    key = ("agent-A", "user-real", "sess-http")
    acc_key = (*key, "console")

    async def main():
        await nt.deliver(key, PendingNotice(text="通知A"), wake_channel="console")
        for _ in range(400):
            acc = nt._accumulators[acc_key]
            assert len(pushed) == 0 or state["n"] > 1, "busy 期间不得发气泡"
            if not acc.items and (
                acc.flusher_task is None or acc.flusher_task.done()
            ):
                break
            await asyncio.sleep(0.01)

    run(main())
    assert len(calls["requests"]) >= 2
    assert len(pushed) == 1
    lines = pushed[0].split("\n")
    assert lines[0] == "[进程通知]"
    assert lines[1] == "通知A"
    assert lines[-1] == f"chat_id={resolved}"


def test_submit_wake_task_non_json_409_fails(monkeypatch):
    """非 JSON 409（异常反代/网关）归 fail，不折叠成 busy 无限忙等。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, text="<html>gateway conflict</html>")

    _install_console_sink(monkeypatch, handler)
    out = Notifier._submit_wake_task("a", "u", "s", "正文")
    assert out["ok"] is False and "解析失败" in out["error"]
