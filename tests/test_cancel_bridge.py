# -*- coding: utf-8 -*-
"""取消桥（cancel_event 协作停止）测试——复审 M2 补齐零覆盖。

直接测 _wait_race 与 exec 前台取消分支，不依赖宿主 coordinator：
用 fake ctx 注入 cancel_event，验证三段竞速的取消命中路径。
"""

import asyncio
from types import SimpleNamespace
from unittest import mock

from helpers import run


def test_wait_race_cancel_hit_returns_cancelled():
    """cancel_event 置位 → (None, True)，且无 task 泄漏。"""
    from tools import exec as exec_mod

    async def main():
        event = asyncio.Event()
        event.set()  # 立刻取消
        ctx = SimpleNamespace(cancel_event=event)

        class FakeMP:
            async def wait(self, timeout=None):
                await asyncio.sleep(10)  # 永不自然结束
                return 0

        before = len(asyncio.all_tasks())
        with mock.patch.object(exec_mod, "get_call_context", return_value=ctx):
            rc, cancelled = await exec_mod._wait_race(FakeMP(), 60)
        assert rc is None and cancelled is True
        # 给事件循环一轮回收 pending task
        await asyncio.sleep(0)
        after = len(asyncio.all_tasks())
        assert after <= before, "取消命中后不得残留 waiter/wait_task"

    run(main())


def test_wait_race_no_ctx_timeout_path():
    """无 ctx（SDK 直调/单测）：走简单 wait 分支，超时返回 (None, False)。"""
    from tools import exec as exec_mod

    async def main():
        class FakeMP:
            async def wait(self, timeout=None):
                return None  # 模拟超时

        with mock.patch.object(exec_mod, "get_call_context", return_value=None):
            rc, cancelled = await exec_mod._wait_race(FakeMP(), 1)
        assert rc is None and cancelled is False

    run(main())


def test_wait_race_normal_exit():
    """正常退出：(0, False)。"""
    from tools import exec as exec_mod

    async def main():
        event = asyncio.Event()  # 永不置位
        ctx = SimpleNamespace(cancel_event=event)

        class FakeMP:
            async def wait(self, timeout=None):
                return 0

        with mock.patch.object(exec_mod, "get_call_context", return_value=ctx):
            rc, cancelled = await exec_mod._wait_race(FakeMP(), 60)
        assert rc == 0 and cancelled is False

    run(main())


def test_exec_cancel_hit_kills_once():
    """复审 M2 残留：真调 process_tools_exec，取消命中只 kill 一次（非自证）。"""
    import asyncio as _asyncio
    from tools import exec as exec_mod

    async def main():
        kill_calls = []

        class FakeMP:
            num = 7
            name = "cancel-probe"
            pid = 12345
            log_path = "/tmp/cancel-probe.log"
            _killed_by_us = False

            async def kill(self):
                kill_calls.append(1)
                self._killed_by_us = True
                return "probe-killed"

        fake_mp = FakeMP()

        class FakeManager:
            async def start(self, *a, **k):
                return fake_mp

        async def fake_wait_race(mp, wait_timeout):
            return None, True  # 取消命中

        with mock.patch.object(exec_mod, "get_manager", return_value=FakeManager()), \
             mock.patch.object(exec_mod, "_wait_race", fake_wait_race):
            raised = None
            try:
                await exec_mod.process_tools_exec("probe", background=False)
            except _asyncio.CancelledError as e:
                raised = e

        assert raised is not None, "取消命中应上抛 CancelledError"
        assert len(kill_calls) == 1, f"取消只能 kill 一次，实际 {len(kill_calls)} 次"

    run(main())
