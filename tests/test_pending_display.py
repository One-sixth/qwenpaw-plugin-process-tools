# -*- coding: utf-8 -*-
"""未换行残段（pending）跨工具展示：普通行、空输出早退、无标签。

场景锚点：进程只输出 `>>> `（不换行）时日志为空、pending 非空——
正是各工具"暂无输出"早退分支；必须把残段作为普通一行显示在输出段末尾。
"""

import asyncio
import os
import time

from helpers import chunk_text, run
from manager import STATUS_COMPLETED, ManagedProcess
from notifier import Notifier
from tools.check import process_tools_check
from tools.communicate import process_tools_communicate
from tools.exec import _background_on_timeout_message
from tools.wait import process_tools_wait


def _mp_with_pending(tmp_dir, pending=b">>> "):
    """构造带残段、空日志的进程对象（不 spawn）。"""
    log = os.path.join(tmp_dir, "out.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write("")
    mp = ManagedProcess(1, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(pending)
    mp.status = STATUS_COMPLETED
    mp.exit_code = 0
    mp.finished_at = time.time()
    return mp


class _FakeMgr:
    def __init__(self, mp):
        self.mp = mp

    def get(self, num):
        return self.mp if num == 1 else None


def test_check_empty_log_shows_pending_unlabeled(tmp_dir, monkeypatch):
    mp = _mp_with_pending(tmp_dir)
    import tools.check as check_mod

    monkeypatch.setattr(check_mod, "get_manager", lambda: _FakeMgr(mp))
    text = chunk_text(run(process_tools_check(1)))
    assert "（暂无输出）" not in text, "内存日志含残段，不再报暂无输出"
    assert "————stdout/stderr————" in text, "stdout 分隔线保持"
    assert ">>> " in text
    assert text.rstrip().endswith(">>>"), "残段拼进内容末尾，不单独一行显示"
    assert "pending" not in text.lower(), "残段是无标签普通行"
    assert f"日志：{mp.log_path}" in text, "check 空输出分支也无条件给路径"


def test_wait_empty_log_shows_pending(tmp_dir, monkeypatch):
    mp = _mp_with_pending(tmp_dir)
    import tools.wait as wait_mod

    monkeypatch.setattr(wait_mod, "get_manager", lambda: _FakeMgr(mp))
    text = chunk_text(run(process_tools_wait(1, timeout=0)))
    assert "（暂无输出）" not in text, "内存日志含残段，不再报暂无输出"
    assert "————stdout/stderr————" in text, "stdout 分隔线保持"
    assert ">>> " in text
    assert text.rstrip().endswith(">>>"), "残段拼进内容末尾，不单独一行显示"
    assert "日志：" not in text, "wait 保持无路径"


def test_check_and_wait_chars_zero_pure_metadata(tmp_dir, monkeypatch):
    """max_output_chars=0：纯元数据，正文与残段都不输出。"""
    mp = _mp_with_pending(tmp_dir)
    import tools.check as check_mod
    import tools.wait as wait_mod

    monkeypatch.setattr(check_mod, "get_manager", lambda: _FakeMgr(mp))
    monkeypatch.setattr(wait_mod, "get_manager", lambda: _FakeMgr(mp))
    checked = chunk_text(run(process_tools_check(1, max_output_chars=0)))
    waited = chunk_text(run(process_tools_wait(1, timeout=0, max_output_chars=0)))
    for text in (checked, waited):
        assert ">>>" not in text, "残段不输出"
        assert "————stdout/stderr————" not in text, "分隔线不出"
        assert "暂无输出" not in text and "无输出" not in text, "占位也不出"
    # 正向：元数据（状态行 / 命令 / 路径）仍必须在
    assert "#1" in checked and "[completed exit=0]" in checked, "check 状态行保留"
    assert f"日志：{mp.log_path}" in checked, "check 路径保留"
    assert "#1" in waited and "exit=0" in waited, "wait 状态行保留"


def test_read_output_empty_log_shows_pending(tmp_dir, monkeypatch):
    mp = _mp_with_pending(tmp_dir)
    import tools.communicate as comm_mod

    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))
    text = chunk_text(run(process_tools_communicate(1, "read_output")))
    assert ">>> \n————————" in text, "可变段紧贴下分隔线"
    assert "日志：" not in text, "read_output 不给路径"
    # N 含净化后末端可变段(空日志 + 4 字符可变段 = 4)；Y=min(0+read_size,N)=4
    assert "[日志共 4 字符（含末端可变段 4 字符），当前正在阅读 0 -> 4 区间]" in text
    assert text.count("————————") == 2, "内容上下各一条分隔线"
    assert text.split("————————\n", 1)[1].startswith(">>> "), "内容在两条分隔线之间"
    assert "无新输出" not in text, "有可变段时输出段就是可变段，不加占位"
    assert "未读完" not in text, "定位行已够，去掉续读提示"


def test_notifier_both_texts_show_pending(tmp_dir):
    mp = _mp_with_pending(tmp_dir)
    nt = Notifier()
    comp = nt.build_completion_text(mp)
    peri = nt.build_periodic_text(mp)
    for text in (comp, peri):
        assert "————stdout/stderr————" in text, "stdout 分隔线保持"
        assert ">>> " in text
        assert "无输出" not in text, "残段拼进正文，不再报占位"
        assert text.split("————stdout/stderr————\n", 1)[1].startswith(">>> "), "残段在分隔线内"


def test_exec_timeout_shows_pending(tmp_dir):
    mp = _mp_with_pending(tmp_dir)
    text = chunk_text(_background_on_timeout_message(mp, 5, "", ""))
    assert "————stdout/stderr————" in text, "stdout 分隔线保持"
    assert ">>> " in text
    assert "无输出" not in text, "残段拼进正文，不再报占位"
    assert text.split("————stdout/stderr————\n", 1)[1].startswith(">>> "), "残段在分隔线内"
    assert "日志：" not in text, "exec 超时不给路径"



def test_mem_log_tail_chars_boundaries(tmp_dir):
    """直接覆盖 get_mem_log_tail_chars：正文+残段拼接、截尾、0 边界、悬空 \\r。"""
    import os
    log = os.path.join(tmp_dir, "mem.log")
    mp = ManagedProcess(7, "python", ("a",), tmp_dir, log)
    # 无落盘文件、只有残段
    mp._sanitizer.feed(b"hello progress 50%")
    body, total = mp.get_mem_log_tail_chars(100)
    assert body == "hello progress 50%" and total == 18, "空正文+残段不误报占位"
    # 正文+残段拼接、截尾取末尾（独立 mp，避免上一段残段残留叠加）
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("line1\r\nline2\r\n")  # 与函数 open(newline="") 的读取口径一致
    mp_join = ManagedProcess(9, "python", ("a",), tmp_dir, log)
    mp_join._sanitizer.feed(b"TAIL")
    body, total = mp_join.get_mem_log_tail_chars(8)
    assert len(body) == 8 and body.endswith("TAIL"), "截末尾 8 字符"
    assert total == 18, "total = 落盘 14 + 残段 4，自洽"  # line1\r\nline2\r\n = 14
    # 0 边界：mem[-0:] 会退化全文，须显式返回空串但仍报 total
    body, total = mp_join.get_mem_log_tail_chars(0)
    assert body == "" and total == 18, "max_chars=0 返回空串、total 仍统计"
    # 负数同样防御
    body, _ = mp_join.get_mem_log_tail_chars(-1)
    assert body == "", "负数不返回全文"
    # 悬空 \\r 折叠：只保留最后一段
    mp2 = ManagedProcess(8, "python", ("a",), tmp_dir, log)
    mp2._sanitizer.feed(b"old\rnew")
    body, _ = mp2.get_mem_log_tail_chars(100)
    assert body.endswith("new") and "old" not in body, "悬空 \\r 折叠生效"


def test_log_lost_hint_in_check_and_read_output(tmp_dir, monkeypatch):
    mp = _mp_with_pending(tmp_dir, b"")
    mp._log_lost = True
    import tools.check as check_mod
    import tools.communicate as comm_mod

    monkeypatch.setattr(check_mod, "get_manager", lambda: _FakeMgr(mp))
    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))
    checked = chunk_text(run(process_tools_check(1)))
    output = chunk_text(run(process_tools_communicate(1, "read_output")))
    assert "日志落盘失败，内容可能缺失" in checked
    assert "日志落盘失败，内容可能缺失" in output


def test_read_output_exact_end_no_false_continuation(tmp_dir):
    """恰好读完（next==total）时不报「未读完」，也不留多余空行。"""
    from tests.helpers import chunk_text as ct
    from tools.communicate import _do_read_output

    log = os.path.join(tmp_dir, "exact.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("x" * 10)
    mp = ManagedProcess(9, "python", ("a", "u", "s"), tmp_dir, log)
    text = ct(asyncio.run(_do_read_output(mp, 0, 10)))
    assert "未读完" not in text
    assert "[日志共 10 字符，当前正在阅读 0 -> 10 区间]" in text, "无可变段时不加括号"
    assert text.count("————————") == 2, "内容上下各一条分隔线"



def test_read_output_locator_counts_pending(tmp_dir, monkeypatch):
    """定位行 N=日志字符数+净化后残段长度；Y=min(read_offset+read_size,N)。"""
    import tools.communicate as comm_mod

    log = os.path.join(tmp_dir, "locator.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("abcdefgh\n")  # 9 字符
    mp = ManagedProcess(5, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(b">>> ")  # 净化后残段 4 字符
    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))

    text = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=0, read_size=4)))
    assert "[日志共 13 字符（含末端可变段 4 字符），当前正在阅读 0 -> 4 区间]" in text, text
    assert text.count("————————") == 2, "内容上下各一条分隔线"
    assert text.split("————————\n", 1)[1].startswith("abcd")
    assert ">>> " not in text.split("————————\n", 1)[1], "读取区间未覆盖可变段，不显示"
    assert "未读完" not in text



def test_read_output_locator_y_clamped_by_read_size(tmp_dir, monkeypatch):
    """Y 严格 = min(read_offset + read_size, N)，且大 read_size 收敛到 N。"""
    import tools.communicate as comm_mod

    log = os.path.join(tmp_dir, "y.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("abcdefghijklmnop\n")  # 17 字符
    mp = ManagedProcess(6, "python", ("a", "u", "s"), tmp_dir, log)
    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))

    a = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=3, read_size=5)))
    assert "[日志共 17 字符，当前正在阅读 3 -> 8 区间]" in a, a
    b = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=14, read_size=100)))
    assert "[日志共 17 字符，当前正在阅读 14 -> 17 区间]" in b, b



def test_read_output_resume_at_reported_y_not_misreported(tmp_dir, monkeypatch):
    """有末端可变段时，按回显的 Y（=N）续读不应误报越界（复审回归）。"""
    import tools.communicate as comm_mod

    log = os.path.join(tmp_dir, "resume.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("abcdefghi\n")  # 10 字符 + 残段 4 字符 => N=14
    mp = ManagedProcess(7, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(b">>> ")
    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))

    first = chunk_text(run(process_tools_communicate(1, "read_output", read_size=100)))
    assert "[日志共 14 字符（含末端可变段 4 字符），当前正在阅读 0 -> 14 区间]" in first, first
    resumed = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=14, read_size=100)))
    assert "偏移超出日志范围" not in resumed, "越界不再报错，改为截断到末尾"
    assert "请从 0 重读" not in resumed
    assert "[日志共 14 字符（含末端可变段 4 字符），当前正在阅读 14 -> 14 区间]" in resumed, resumed
    assert "（无内容）" in resumed and "————————" not in resumed, "空切片只写占位、不画分隔线，也不重复显示可变段"

    over = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=30, read_size=100)))
    assert "[日志共 14 字符（含末端可变段 4 字符），当前正在阅读 14 -> 14 区间]" in over, over
    assert "（无内容）" in over and "————————" not in over and "请从 0 重读" not in over, "越界截断到末尾、不画分隔线"


def test_read_output_pending_landed_no_gap(tmp_dir, monkeypatch):
    """半行落盘后按原 Y 续读：上轮读过的 >>> 不重读，新增 hello 不漏（内存日志模型）。"""
    import tools.communicate as comm_mod

    log = os.path.join(tmp_dir, "landed.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("abcdefghi\n")  # 正文 10 字符
    mp = ManagedProcess(8, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(b">>> ")  # 内存日志 14 字符
    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))

    first = chunk_text(run(process_tools_communicate(1, "read_output", read_size=100)))
    assert "[日志共 14 字符（含末端可变段 4 字符），当前正在阅读 0 -> 14 区间]" in first, first

    # 模拟半行落盘：>>> hello 进正文，可变段清空（程序结束前半行不落盘，这是唯一落盘时机）
    with open(log, "a", encoding="utf-8", newline="") as f:
        f.write(">>> hello\n")
    mp._sanitizer._pending = ""

    nxt = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=14, read_size=100)))
    assert "[日志共 20 字符，当前正在阅读 14 -> 20 区间]" in nxt, nxt
    body = nxt.split("————————\n", 1)[1].split("\n————————")[0]
    assert body == "hello", body

    empty = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=20, read_size=100)))
    assert "[日志共 20 字符，当前正在阅读 20 -> 20 区间]" in empty, empty
    assert "（无内容）" in empty and "————————" not in empty, "空切片不画分隔线"


def test_read_output_partial_pending_slice(tmp_dir, monkeypatch):
    """只读到可变段的一部分时，内容就是那部分的切片。"""
    import tools.communicate as comm_mod

    log = os.path.join(tmp_dir, "partial.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("abcdefghi\n")  # 正文 10 字符
    mp = ManagedProcess(10, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(b">>> ")  # 内存日志 14 字符
    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))

    t = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=10, read_size=2)))
    assert "[日志共 14 字符（含末端可变段 4 字符），当前正在阅读 10 -> 12 区间]" in t, t
    body = t.split("————————\n", 1)[1].split("\n————————")[0]
    assert body == ">>", body


def test_read_output_long_pending_no_truncation_gap(tmp_dir, monkeypatch):
    """超长可变段不再截 160：按回显 Y 续读，落盘后的中间段不丢（复审回归）。"""
    import tools.communicate as comm_mod

    log = os.path.join(tmp_dir, "long.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("")
    mp = ManagedProcess(11, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(b"Z" * 5000)
    monkeypatch.setattr(comm_mod, "get_manager", lambda: _FakeMgr(mp))

    first = chunk_text(run(process_tools_communicate(1, "read_output", read_size=8192)))
    assert "[日志共 5000 字符（含末端可变段 5000 字符），当前正在阅读 0 -> 5000 区间]" in first, first
    assert "<<<TRUNCATED>>>" not in first, "可续读内容不做 160 行截断"
    body = first.split("————————\n", 1)[1].split("\n————————")[0]
    assert body.count("Z") == 5000, len(body)

    with open(log, "a", encoding="utf-8", newline="") as f:
        f.write("Z" * 5000 + "\n")
    mp._sanitizer._pending = ""
    nxt = chunk_text(run(process_tools_communicate(1, "read_output", read_offset=5000, read_size=8192)))
    assert "[日志共 5001 字符，当前正在阅读 5000 -> 5001 区间]" in nxt, nxt
    # 首轮已完整读到 5000 个 Z，落盘后从 5000 续读只剩换行——中间段不丢
    assert nxt.split("————————\n", 1)[1].split("\n————————")[0] == ""


def test_check_tail_uses_memory_log(tmp_dir, monkeypatch):
    """check 内容 = 落盘正文 + 残段拼好后截末尾，不再分开显示。"""
    import tools.check as check_mod

    log = os.path.join(tmp_dir, "tail.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("abcdefghi\n")
    mp = ManagedProcess(1, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(b">>> ")
    mp.status = STATUS_COMPLETED
    mp.exit_code = 0
    mp.finished_at = time.time()
    monkeypatch.setattr(check_mod, "get_manager", lambda: _FakeMgr(mp))

    # 内存日志 = "abcdefghi\n" + ">>> "（14 字符）；末尾 8 字符 = "ghi\n>>> "
    text = chunk_text(run(process_tools_check(1, max_output_chars=8)))
    assert text.rstrip().endswith("ghi\n>>>")
    assert "（暂无输出）" not in text
    assert "————stdout/stderr————" in text


def test_body_nonempty_pending_at_end_all_tools(tmp_dir, monkeypatch):
    """正文非空 + 残段非空：残段必须拼在正文末尾，不前置。"""
    log = os.path.join(tmp_dir, "body.log")
    with open(log, "w", encoding="utf-8", newline="") as f:
        f.write("abcdefghi\n")
    mp = ManagedProcess(1, "python", ("a", "u", "s"), tmp_dir, log)
    mp._sanitizer.feed(b">>> ")
    mp.status = STATUS_COMPLETED
    mp.exit_code = 0
    mp.finished_at = time.time()

    import tools.wait as wait_mod
    monkeypatch.setattr(wait_mod, "get_manager", lambda: _FakeMgr(mp))
    waited = chunk_text(run(process_tools_wait(1, timeout=0)))

    nt = Notifier()
    comp = nt.build_completion_text(mp)
    peri = nt.build_periodic_text(mp)

    timeout = chunk_text(_background_on_timeout_message(mp, 5, "", ""))

    for text, label in ((waited, "wait"), (comp, "完成通知"),
                        (peri, "周期通知"), (timeout, "exec 超时")):
        assert "————stdout/stderr————" in text, f"{label} 分隔线"
        # 正文在前、残段在末尾：endswith 抓"残段前置"的变异
        assert text.rstrip().endswith("abcdefghi\n>>>"), f"{label} 残段在正文末尾"

