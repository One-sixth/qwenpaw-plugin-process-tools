# -*- coding: utf-8 -*-
"""process_tools_communicate — 与托管进程交互：stdin / stdout / 信号。"""

import logging
from typing import Optional

try:
    from ..manager import get_manager
    from ..utils import (
        escape_ctrl,
        make_error,
        make_success,
        parse_int,
        parse_process_id,
    )
except ImportError:  # 兼容 pytest 直接以项目根导入
    from manager import get_manager
    from utils import (
        escape_ctrl,
        make_error,
        make_success,
        parse_int,
        parse_process_id,
    )

logger = logging.getLogger(__name__)

ACTIONS = ("write_stdin", "read_output", "send_sigint", "send_sigkill")


async def process_tools_communicate(
    process_id,
    action: str,
    text: str = "",
    append_newline: bool = True,
    read_offset: int = 0,
    read_size: int = 8192,
    group: bool = True,
):
    """与托管进程交互：写 stdin / 读净化日志 / 中断 / 强杀进程（可指定是否含子进程）。send_sigint 对 shell 包装常无效，要确定终止用 send_sigkill。

    Args:
        process_id: 进程编号 #N（1 / "1" / "#1"）。
        action: write_stdin / read_output / send_sigint / send_sigkill 四选一。
        text: 仅 write_stdin 使用。
        append_newline: write_stdin 自动补尾换行；已以换行结尾则不重复。
        read_offset: read_output 起始字符偏移，0=从头。
        read_size: read_output 单次字符数，上限 10000。
        group: sigint / sigkill 是否连同子进程，默认 True；Windows 下 sigint 总是整组。
    """
    num, err = parse_process_id(process_id)
    if err or num is None:
        return make_error("进程交互", err or "process_id 无效")
    if action not in ACTIONS:
        return make_error(
            "进程交互",
            f"action「{action}」无效，仅支持 {' / '.join(ACTIONS)}",
        )

    mp = get_manager().get(num)
    if mp is None:
        return make_error(
            "进程交互",
            f"本会话不存在进程 #{num}",
            "用 process_tools_list 查看当前会话的全部进程编号",
        )

    if action == "write_stdin":
        return await _do_write_stdin(mp, text, append_newline)
    if action == "read_output":
        return await _do_read_output(mp, read_offset, read_size)
    if action == "send_sigint":
        if mp.status != "running":
            return make_error(
                "发送中断", f"进程 #{num} 已不存在（状态 {mp.status}）",
            )
        note = mp.signal_interrupt(group=bool(group))
        # 实测校验：Windows 下 CTRL_BREAK 对 shell 包装的命令常无效
        # （2026-11-21 复现：pwsh → cmd → ping 三层，连发两次仍 running）。
        # 只报"已发送"是实话，报"已终止"就是谎话——所以等一小会儿看结果。
        exited = await mp.wait(timeout=1.0)
        observed = (
            "实测：1 秒内已结束"
            if exited is not None
            else "实测：1 秒后仍在运行（该事件没送达，需要终止请用 send_sigkill）"
        )
        return make_success(f"{note}\n{observed}")
    # send_sigkill
    if mp.status != "running":
        return make_success(
            f"进程 #{num} 已经是结束状态（{mp.status}），无需强杀"
        )
    note = await mp.kill(group=bool(group))
    return make_success(f"{note}，进程 #{num} 状态 → {mp.status}")


def _unencodable_count(text: str, encoding: str) -> int:
    """目标 codec 无法表示的字符数（逐字符试编码；codec 名无效时返回 0）。"""
    n = 0
    for ch in text:
        try:
            ch.encode(encoding)
        except UnicodeEncodeError:
            n += 1
        except LookupError:
            return 0
    return n


async def _do_write_stdin(mp, text: str, append_newline: bool):
    if not text:
        return make_error(
            "写入 stdin", "text 为空", "write_stdin 需要提供要写入的文本",
        )
    payload = text
    if append_newline and not payload.endswith("\n"):
        payload += "\n"
    # 目标 codec 表示不了的字符会被 errors="replace" 静默换成 ?：写之前数一下，
    # 有损时明确告知（否则调用方以为原样送达，实际丢了字）。
    lossy = _unencodable_count(payload, mp.encoding)
    error = await mp.write_stdin(payload)
    if error:
        return make_error("写入 stdin", error)
    note = ""
    if lossy:
        note = f"\n（注意：{lossy} 个字符无法用 {mp.encoding} 编码，已替换为 ?）"
    return make_success(f"已向进程 #{mp.num} 的 stdin 写入 {len(payload)} 字符" + note)


async def _do_read_output(mp, read_offset: Optional[int], read_size: Optional[int]):
    offset, oerr = parse_int(read_offset, "read_offset")
    if oerr:
        return make_error("读取输出", oerr)
    size, serr = parse_int(read_size, "read_size")
    if serr:
        return make_error("读取输出", serr)
    if size is not None and size < 1:
        return make_error(
            "读取输出", f"read_size 必须 ≥ 1，收到 {size}",
            "read_size 是本次读取的字符数，至少为 1",
        )
    clamped = size is not None and size > 10000
    size = min(size if size is not None else 8192, 10000)
    offset = max(offset or 0, 0)

    try:
        text, next_offset, total = mp.read_log_from(offset, size)
    except ValueError as e:
        return make_error("读取输出", str(e))
    except OSError as e:
        return make_error("读取输出", f"读取日志文件失败：{e}")

    # 内存日志 = 真实落盘日志 + 净化后可变段（本次调用临时拼出，用完即丢）。
    # N 与 X/Y 都是内存日志的字符偏移；输出内容即内存日志的 [X,Y) 切片。
    pend_text = mp.pending_display()
    pend_len = len(pend_text)
    mem_total = total + pend_len
    x = min(offset, mem_total)
    y = min(x + size, mem_total)
    notes = []
    if mp.log_lost:
        notes.append("日志落盘失败，内容可能缺失")
    note_head = "".join(f"（{n}）\n" for n in notes)
    pending_note = f"（含末端可变段 {pend_len} 字符）" if pend_len else ""
    cap_note = "；read_size 因超限已截断到 10000" if clamped else ""
    locator = (
        f"[日志共 {mem_total} 字符{pending_note}，"
        f"当前正在阅读 {x} -> {y} 区间{cap_note}]\n"
    )
    # 内容 = 内存日志 [X,Y) 切片：正文段 + 可变段段（只取落在区间内的部分）。
    # 可变段不落盘，下次调用重新拼内存日志时它仍在原位（或已变正文），不重不漏。
    parts = []
    if x < total:
        # text 是 read_log_from 从 offset 起的片段（x==offset），不是全文
        seg = text[:min(y, total) - x]
        if seg:
            parts.append(seg if seg.endswith("\n") else seg + "\n")
    if y > total and pend_len:
        pend_seg = pend_text[max(0, x - total): y - total]
        if pend_seg:
            # 可续读内容不做 160 行截断：N/X/Y 按完整可变段算，显示必须同步，
            # 否则半行落盘后按回显 Y 续读会跳过被截掉的部分（静默丢字）。
            parts.append(escape_ctrl(pend_seg) + "\n")
    if not parts:
        # 空切片只写占位，不画两条分隔线
        return make_success(note_head + locator + "（无内容）")
    sep = "————————"
    return make_success(
        note_head + locator + sep + "\n" + "".join(parts) + sep
    )
