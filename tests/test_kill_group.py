# -*- coding: utf-8 -*-
"""group 对 send_sigkill 生效的契约测试（默认 True；group=False 只杀主）。"""
import asyncio
import os
import signal as _signal
from unittest import mock as _mock

import pytest

import manager as manager_mod
from manager import ManagedProcess
from tools import communicate as comm

_FIXED_PID = 9999   # 独立常量，不从被测对象反推
_FIXED_PGID = 4242  # 独立常量
_RUN = asyncio.run


def _fast_wait(monkeypatch):
    real_sleep = asyncio.sleep

    async def fake_sleep(_secs):
        return await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)


def _mp(tmp_dir, pgid=_FIXED_PGID):
    mp = ManagedProcess(
        7, "group-probe", ("a", "u", "s"), tmp_dir,
        os.path.join(tmp_dir, "p.log"),
    )
    mp._proc = _mock.MagicMock()
    mp._proc.pid = _FIXED_PID
    mp._pgid = pgid
    return mp


@pytest.mark.skipif(os.name != "posix", reason="POSIX 进程组语义专测")
def test_posix_group_false_only_kills_main(tmp_dir, monkeypatch):
    """group=False → os.kill(pid, SIGKILL)，不碰 killpg、不走 proc.kill 兜底。"""
    async def main():
        mp = _mp(tmp_dir)
        _fast_wait(monkeypatch)
        with _mock.patch("os.kill") as k, \
             _mock.patch("os.killpg") as kpg, \
             _mock.patch.object(mp, "wait", return_value=0):
            note = await mp.kill(group=False)
        k.assert_called_once_with(_FIXED_PID, _signal.SIGKILL)
        kpg.assert_not_called()
        mp._proc.kill.assert_not_called()
        assert str(_FIXED_PID) in note and "不含子进程" in note

    _RUN(main())


@pytest.mark.skipif(os.name != "posix", reason="POSIX 进程组语义专测")
def test_posix_default_true_still_kills_group(tmp_dir, monkeypatch):
    """不传 group 时保持旧行为：仍 killpg(缓存 pgid)。"""
    async def main():
        mp = _mp(tmp_dir)
        _fast_wait(monkeypatch)
        with _mock.patch("os.killpg") as kpg, \
             _mock.patch.object(mp, "wait", return_value=0):
            note = await mp.kill()
        kpg.assert_called_once_with(_FIXED_PGID, _signal.SIGKILL)
        assert str(_FIXED_PGID) in note

    _RUN(main())


def test_windows_group_false_only_kills_main(tmp_dir, monkeypatch):
    """Windows group=False → proc.kill()，不走 taskkill /F /T。"""
    async def main():
        mp = _mp(tmp_dir)
        _fast_wait(monkeypatch)
        with _mock.patch.object(manager_mod.os, "name", "nt"), \
             _mock.patch.object(manager_mod, "_taskkill_tree") as tk, \
             _mock.patch.object(mp, "wait", return_value=0):
            note = await mp.kill(group=False)
        tk.assert_not_called()
        mp._proc.kill.assert_called_once()
        assert str(_FIXED_PID) in note and "不含子进程" in note

    _RUN(main())


def test_windows_default_true_still_taskkill_tree(tmp_dir, monkeypatch):
    """Windows 不传 group 时保持旧行为：仍 taskkill /F /T 整树。"""
    async def main():
        mp = _mp(tmp_dir)
        _fast_wait(monkeypatch)
        with _mock.patch.object(manager_mod.os, "name", "nt"), \
             _mock.patch.object(manager_mod, "_taskkill_tree") as tk, \
             _mock.patch.object(mp, "wait", return_value=0):
            note = await mp.kill()
        tk.assert_called_once_with(_FIXED_PID)
        mp._proc.kill.assert_not_called()
        assert str(_FIXED_PID) in note and "taskkill" in note

    _RUN(main())


def test_communicate_passes_group_to_kill():
    """communicate 把 group 透传；默认 True，显式 False 也生效。"""
    async def main():
        mp = _mock.MagicMock()
        mp.status = "running"
        mp.num = 7
        mp.kill = _mock.AsyncMock(return_value="已杀")
        fake_manager = _mock.MagicMock()
        fake_manager.get.return_value = mp

        with _mock.patch.object(comm, "get_manager", return_value=fake_manager):
            await comm.process_tools_communicate(7, "send_sigkill")
            mp.kill.assert_awaited_once_with(group=True)

            mp.kill.reset_mock()
            await comm.process_tools_communicate(7, "send_sigkill", group=False)
            mp.kill.assert_awaited_once_with(group=False)

    _RUN(main())


def test_communicate_passes_group_to_interrupt():
    """send_sigint 通道同样把 group 透传（group=False 只中断主进程）。"""
    async def main():
        mp = _mock.MagicMock()
        mp.status = "running"
        mp.num = 7
        mp.signal_interrupt = _mock.MagicMock(return_value="已中断")
        mp.wait = _mock.AsyncMock(return_value=0)
        fake_manager = _mock.MagicMock()
        fake_manager.get.return_value = mp

        with _mock.patch.object(comm, "get_manager", return_value=fake_manager):
            await comm.process_tools_communicate(7, "send_sigint", group=False)
            mp.signal_interrupt.assert_called_once_with(group=False)

    _RUN(main())


def test_communicate_short_circuits_when_not_running():
    """结束态直接短路，不调 kill（保持作者裁决的现状）。"""
    async def main():
        mp = _mock.MagicMock()
        mp.status = "finished"
        mp.num = 7
        mp.kill = _mock.AsyncMock()
        fake_manager = _mock.MagicMock()
        fake_manager.get.return_value = mp

        with _mock.patch.object(comm, "get_manager", return_value=fake_manager), \
             _mock.patch.object(comm, "make_success", side_effect=lambda *a: a) as ok:
            await comm.process_tools_communicate(7, "send_sigkill", group=False)
            mp.kill.assert_not_awaited()
            assert ok.call_count == 1
            assert "无需强杀" in ok.call_args[0][0]

    _RUN(main())
