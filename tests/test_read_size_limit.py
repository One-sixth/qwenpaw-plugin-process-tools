# -*- coding: utf-8 -*-
"""read_size 上限 10000 的契约测试（独立常量，精确 mock 断言）。"""
import asyncio
from unittest import mock as _mock

from tools.communicate import _do_read_output

_LIMIT = 10000   # 独立常量，不从被测函数反推
_OVER = 20000    # 独立常量


def test_read_size_over_limit_clamped():
    mp = _mock.MagicMock()
    mp.read_log_from.return_value = ("", 0, 0)
    asyncio.run(_do_read_output(mp, 0, _OVER))
    mp.read_log_from.assert_called_once_with(0, _LIMIT)


def test_read_size_below_limit_unchanged():
    mp = _mock.MagicMock()
    mp.read_log_from.return_value = ("", 0, 0)
    asyncio.run(_do_read_output(mp, 0, 5000))
    mp.read_log_from.assert_called_once_with(0, 5000)


def test_read_size_at_and_over_limit_boundary():
    """10000 临界、10001 刚好超 1：都必须 clamp 到 10000（独立常量）。"""
    at_limit = 10000
    over_by_one = 10001
    for value in (at_limit, over_by_one):
        mp = _mock.MagicMock()
        mp.read_log_from.return_value = ("", 0, 0)
        asyncio.run(_do_read_output(mp, 0, value))
        mp.read_log_from.assert_called_once_with(0, _LIMIT)



def test_read_size_nonpositive_rejected():
    """read_size=0/负数显式报错，不静默给 1 字符。"""
    from helpers import chunk_text, is_error

    for bad in (0, -5):
        mp = _mock.MagicMock()
        out = asyncio.run(_do_read_output(mp, 0, bad))
        assert is_error(out)
        assert "read_size 必须" in chunk_text(out)
        mp.read_log_from.assert_not_called()


def test_read_size_over_limit_note_in_locator():
    """超限截断在定位行显式说明；恰好 10000 不提示。"""
    from helpers import chunk_text

    mp = _mock.MagicMock()
    mp.read_log_from.return_value = ("", 0, 0)
    text = chunk_text(asyncio.run(_do_read_output(mp, 0, 10001)))
    assert "read_size 因超限已截断到 10000" in text

    mp2 = _mock.MagicMock()
    mp2.read_log_from.return_value = ("", 0, 0)
    text2 = chunk_text(asyncio.run(_do_read_output(mp2, 0, _LIMIT)))
    assert "因超限" not in text2
