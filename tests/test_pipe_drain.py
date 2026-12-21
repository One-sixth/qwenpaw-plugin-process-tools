# -*- coding: utf-8 -*-
"""wait / spawn 与 stdout 管道 EOF 解耦的回归测试。

核心不变量：终态只由主进程的 returncode 驱动，与 reader 是否读到管道 EOF 无关。
孙进程持有 stdout 写端时，wait 必须亚秒返回；任何情况下都不得把仍活着的进程
标成终态（否则 shutdown_all 只杀 running，会留下孤儿）。
"""

import asyncio
import time

from helpers import chunk_text, is_error, py_cmd, run
from manager import get_manager
from tools.exec import process_tools_exec
from tools.wait import process_tools_wait

# 孙进程持有 stdout 写端 4 秒；主进程打印 PARENT_DONE 后立即退出。
GRANDCHILD_HOLD = (
    "import subprocess,sys;"
    "subprocess.Popen([sys.executable,'-c','import time;time.sleep(4)']);"
    "print('PARENT_DONE',flush=True)"
)


def test_wait_decoupled_from_grandchild_holding_stdout():
    """孙进程持写端时 mp.wait 亚秒返回；rc/status/日志三独立证据。"""
    async def _t():
        mp = await get_manager().start(py_cmd(GRANDCHILD_HOLD))
        t0 = time.time()
        rc = await mp.wait(timeout=2)
        return mp, rc, time.time() - t0

    mp, rc, dt = run(_t())
    assert rc == 0  # 独立字面量，不用 mp.exit_code 自证
    assert mp.status == "completed"  # 独立字面量
    assert dt < 1.5, f"卡在管道 EOF 时会等到 ~4s，实际 {dt:.2f}s"
    assert "PARENT_DONE" in mp.get_log_text()  # 排除「进程根本没跑」的假绿


def test_exec_foreground_not_blocked_by_grandchild():
    """前台 exec 不因孙进程持写端而走到超时转后台。"""
    async def _t():
        t0 = time.time()
        chunk = await process_tools_exec(py_cmd(GRANDCHILD_HOLD), timeout=10)
        return chunk, time.time() - t0

    chunk, dt = run(_t())
    assert not is_error(chunk)
    text = chunk_text(chunk)
    assert "超时" not in text, text
    assert "exit=0" in text, text
    assert "PARENT_DONE" in text, text
    assert dt < 2, f"前台等待被管道拖住 {dt:.2f}s"


def test_wait_tool_not_reports_running_with_grandchild():
    """process_tools_wait 不因孙进程而误报「仍运行中」。"""
    async def _t():
        await process_tools_exec(py_cmd(GRANDCHILD_HOLD), background=True)
        return await process_tools_wait(1, timeout=2)

    chunk = run(_t())
    assert not is_error(chunk)
    text = chunk_text(chunk)
    assert "仍运行中" not in text, text
    assert "completed" in text, text


def test_read_pipe_closed_after_exit():
    """作者裁决：主进程退出后 cancel reader + 关读端，孙进程残留输出不进日志。

    孙进程 0.3s 后才写，主进程 0.05s 就退出并关管道——若读端没关，4242
    会进日志。用数字 print 规避跨 shell 的引号嵌套。孙进程此后写失败退出
    属裁决明确接受的结果，不视为回归。
    """
    cmd = (
        "import subprocess,sys;"
        "subprocess.Popen([sys.executable,'-u','-c',"
        "'import time;time.sleep(0.3);print(4242,flush=True);time.sleep(3)']);"
        "print('PARENT_DONE',flush=True)"
    )

    async def _t():
        mp = await get_manager().start(py_cmd(cmd))
        t0 = time.time()
        rc = await mp.wait(timeout=2)
        dt = time.time() - t0
        await asyncio.sleep(0.6)  # 孙进程写入时刻已过
        return mp, rc, dt

    mp, rc, dt = run(_t())
    assert rc == 0
    assert dt < 1.5, f"卡管道 EOF：{dt:.2f}s"
    assert mp._reader_task is not None and mp._reader_task.done()
    transport = getattr(mp._proc.stdout, "_transport", None)
    assert transport is not None and transport.is_closing(), "读端未关闭"
    assert "PARENT_DONE" in mp.get_log_text()
    assert "4242" not in mp.get_log_text(), "关读端后孙进程输出仍进了日志"


def test_reader_gone_longrun_never_marked_failed(monkeypatch):
    """HIGH 回归：reader 提前结束但主进程长跑时，状态必须保持 running。

    patch KILL_GRACE_SECONDS=0 让历史 v2 的 2s wait_for 兜底在本测试窗口内
    触发——v2 会把仍活的进程标 failed 并逃过 shutdown_all 成孤儿；v3 不该。
    断言放在协程内，避免 run() 收尾的 shutdown_all 先把进程改成 killed。
    """
    import manager as manager_mod

    monkeypatch.setattr(manager_mod, "KILL_GRACE_SECONDS", 0)

    async def _t():
        mp = await get_manager().start(py_cmd("import time;time.sleep(8)"))
        mp._reader_task.cancel()  # reader 提前结束（cancelled 分支不杀进程）
        await asyncio.sleep(0.2)
        rc = await mp.wait(timeout=2.5)
        assert rc is None, "长跑进程不该被报成已结束"
        assert mp.status == "running", f"活进程被误标 {mp.status}"
        assert mp.exit_code is None
        return True

    assert run(_t())


def test_reader_death_still_kills_child():
    """S1 不回退：reader 异常 → 杀子进程 → status=killed、exit_code 非 None。"""
    async def _t():
        mp = await get_manager().start(
            py_cmd("import time;[print(i) or time.sleep(0.1) for i in range(200)]")
        )

        def boom(_data):
            raise OSError("simulated disk full")

        mp._sanitizer.feed = boom
        deadline = time.time() + 20
        while time.time() < deadline and mp.status == "running":
            await asyncio.sleep(0.2)
        return mp

    mp = run(_t())
    assert mp.status == "killed", mp.status
    assert mp.exit_code is not None
    assert get_manager()._running_count(mp.key) == 0
    rc = run(mp.wait(timeout=10))
    assert rc == mp.exit_code


def test_double_cancel_closes_log_and_kills_child():
    """二次 cancel 不跳过清理：CancelledError 重抛、句柄关闭、进程真死。"""
    async def _t():
        mp = await get_manager().start(py_cmd("import time;time.sleep(30)"))
        await asyncio.sleep(0.15)  # 等 _watch_exit 真正进入轮询再取消
        task = mp._monitor_task
        task.cancel()
        task.cancel()  # 连续二次 cancel：清理路径全同步，不会被打断
        cancelled = False
        try:
            await task
        except asyncio.CancelledError:
            cancelled = True
        await asyncio.sleep(0.3)  # 等 _emergency_stop 后的退出码落定
        # 断言在协程内，避开 run() 收尾 shutdown_all 的二次杀
        assert cancelled, "取消必须重抛，不能吞"
        assert mp._log_handle is None, "日志句柄未关（二次 cancel 跳过清理）"
        assert mp._proc is not None and mp._proc.returncode is not None, "进程未终止"
        return True

    assert run(_t())


def test_no_trailing_newline_output_preserved():
    """普通进程末尾无换行输出不丢（flush 语义不因解耦改变）。"""
    cmd = "import sys;sys.stdout.write('NO_NEWLINE_XYZ')"

    async def _t():
        mp = await get_manager().start(py_cmd(cmd))
        await mp.wait(timeout=5)
        await asyncio.sleep(0.2)
        return mp.get_log_text()

    assert "NO_NEWLINE_XYZ" in run(_t())
