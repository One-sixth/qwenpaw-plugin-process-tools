# -*- coding: utf-8 -*-
"""SDK 迁移验收：TestHost 加载链路 + 轻量状态按会话独立存储。"""

import asyncio
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from qwenpaw.plugins.testing import PluginTestHost

PLUGIN_DIR = Path(__file__).resolve().parent.parent
PLUGIN_ID = "qwenpaw-plugin-process-tools"

EXPECTED_TOOLS = {
    "process_tools_exec",
    "process_tools_list",
    "process_tools_check",
    "process_tools_wait",
    "process_tools_communicate",
    "process_tools_notice",
}


def _run(coro):
    """TestHost 双副作用恢复：sys.path 条目 + sys.modules 旧对象回填。"""
    mods_before = dict(sys.modules)
    try:
        return asyncio.run(coro)
    finally:
        root = str(PLUGIN_DIR)
        if root not in sys.path:
            sys.path.insert(0, root)
        for name in list(sys.modules):
            if name.startswith("plugin_"):
                del sys.modules[name]
        for name, mod in mods_before.items():
            if name not in sys.modules:
                sys.modules[name] = mod


async def _driver(checker):
    with tempfile.TemporaryDirectory(prefix="process-tools-host-") as tmp:
        async with PluginTestHost(Path(tmp)) as host:
            await host.load(PLUGIN_DIR)
            return await checker(host)


def test_sdk_host_registers_6_tools():
    async def check(host):
        tools = await host.available_tools()
        return {t for t in tools if t.startswith("process_tools_")}

    assert _run(_driver(check)) == EXPECTED_TOOLS


def test_sdk_host_list_tool_runs():
    async def check(host):
        r = await host.call_tool("process_tools_list", {})
        assert not r.is_error
        text = r.content[0].text
        assert "暂无托管进程" in text or "#" in text

    _run(_driver(check))


def test_sdk_host_extra_argument_rejected():
    from qwenpaw.plugins.errors import ToolInputError

    async def check(host):
        with pytest.raises(ToolInputError):
            await host.call_tool("process_tools_list", {"bogus": 1})

    _run(_driver(check))


class _FakeStorage:
    """只实现 PluginStorage 的按名读写字节接口，记录写过哪些文件。"""

    def __init__(self):
        self.files = {}
        self.written = []

    def read_bytes(self, name):
        return self.files[name]

    def write_bytes(self, name, data):
        assert isinstance(data, bytes)
        self.files[name] = data
        self.written.append(name)


def test_counter_storage_per_session_cnt():
    import manager as manager_mod

    manager = manager_mod.get_manager()
    fake = _FakeStorage()
    manager.storage = fake

    a = ("agent", "user", "session-a")
    b = ("agent", "user", "session-b")
    name_a, name_b = manager._storage_counter_name(a), manager._storage_counter_name(b)
    fake.files[name_a] = b"12"

    n1 = manager._alloc_id(a)
    assert n1 == 13
    assert fake.files[name_a] == b"13"
    assert name_b not in fake.written

    n2 = manager._alloc_id(b)
    assert n2 == 1
    assert fake.files[name_b] == b"1"
    # 写 B 时没有回头写 A：每会话一个文件、只写目标会话
    assert fake.written == [name_a, name_b]

    manager.storage = None


def test_counter_storage_restart_and_legacy_fallback():
    import manager as manager_mod

    fake = _FakeStorage()

    key = ("agent", "user", "session-a")
    first = manager_mod.get_manager()
    first.storage = fake
    name = first._storage_counter_name(key)
    fake.files[name] = b"41"
    assert first._alloc_id(key) == 42

    # 模拟宿主重启：内存计数归零，storage 仍保留 42
    manager_mod.reset_manager()
    second = manager_mod.get_manager()
    second.storage = fake
    assert second._alloc_id(key) == 43

    # 无 storage 注入时旧 .cnt 文件照旧生效
    second.storage = None
    legacy = os.path.join(
        os.path.dirname(first._counter_path(key)), "legacy.cnt",
    )
    with open(legacy, "w", encoding="utf-8") as f:
        f.write("77")
    original = second._counter_path
    second._counter_path = lambda k: legacy
    try:
        assert second._alloc_id(key) == 78
    finally:
        second._counter_path = original
        second.storage = None


def test_sdk_context_injection_priority():
    """_wrap 注入的 ToolContext 决定 agent/session，user 仍从内核补齐。"""
    from types import SimpleNamespace

    import utils as utils_mod

    ctx = SimpleNamespace(workspace_id="sdk-agent", session_id="sdk-sid")
    token = utils_mod._CALL_CTX.set(ctx)
    try:
        agent, user, session = utils_mod.get_current_context()
        assert agent == "sdk-agent"
        assert session == "sdk-sid"
        assert user == "default"  # 测试环境内核 contextvar 缺省值
    finally:
        utils_mod._CALL_CTX.reset(token)


def test_storage_counter_cleanup_fails_closed_without_workspaces():
    """扫不到工作区时绝不按空 live 差集删掉活会话的 .cnt。"""
    from types import SimpleNamespace

    import manager as manager_mod

    with tempfile.TemporaryDirectory(prefix="pt_counter_failclosed_") as tmp:
        mgr = manager_mod.get_manager()
        mgr.storage = SimpleNamespace(_root=tmp)
        d = os.path.join(tmp, "counters")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "alive.cnt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("7")
        past = 123.0
        os.utime(path, (past, past))
        try:
            assert mgr.cleanup_stale_storage_counters(workspaces=[]) == 0
            assert os.path.exists(path)
        finally:
            mgr.storage = None


def test_sdk_host_unload_kills_running_process():
    """api.effect 的卸载收尾：host.unload 时杀掉在跑的托管进程。"""

    def _alive(pid):
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}"],
                capture_output=True, text=True,
            ).stdout
            return str(pid) in out
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    async def check(host):
        r = await host.call_tool("process_tools_exec", {
            "command": [sys.executable, "-u", "-c", "import time; time.sleep(300)"],
            "no_shell": True,
            "background": True,
            "name": "unload-kill-probe",
        })
        assert not r.is_error
        match = re.search(r"pid=(\d+)", r.content[0].text)
        assert match, r.content[0].text
        pid = int(match.group(1))
        await asyncio.sleep(0.5)
        assert _alive(pid), "后台进程应先活着，否则测试无意义"

        await host.unload(PLUGIN_ID)
        host.assert_quiescent(PLUGIN_ID)
        await asyncio.sleep(1.0)
        assert not _alive(pid), "卸载后 effect teardown 应杀掉托管进程"

    _run(_driver(check))
