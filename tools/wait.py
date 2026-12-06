# -*- coding: utf-8 -*-
"""process_tools_wait — 前台主动等待后台进程结束（单/多，all 语义，超时不杀）。"""

import asyncio
import logging
from typing import Optional

try:
    from ..manager import STATUS_RUNNING, get_manager
    from ..utils import (
        AGG_SEPARATOR,
        escape_ctrl,
        make_error,
        make_success,
        parse_int,
        parse_process_ids,
        tail_limit_note,
        truncate_line,
    )
except ImportError:  # 兼容 pytest 直接以项目根导入
    from manager import STATUS_RUNNING, get_manager
    from utils import (
        AGG_SEPARATOR,
        escape_ctrl,
        make_error,
        make_success,
        parse_int,
        parse_process_ids,
        tail_limit_note,
        truncate_line,
    )

logger = logging.getLogger(__name__)


async def process_tools_wait(
    process_id,
    timeout: int = 60,
    max_output_chars: int = 4096,
):
    """前台等待一批进程结束（all 语义）；超时只报仍运行，绝不杀进程。

    Args:
        process_id: 单个编号或列表；列表全结束才返回。
        timeout: 总预算秒数（整批共享）；≤0=一直等。
        max_output_chars: 每进程日志末尾字符数；0=只回状态行。
    """
    nums, err = parse_process_ids(process_id)
    if err:
        return make_error("等待进程", err)
    t, terr = parse_int(timeout, "timeout")
    if terr:
        return make_error("等待进程", terr)
    timeout_s: Optional[float] = float(t) if t and t > 0 else None
    chars, cerr = parse_int(max_output_chars, "max_output_chars")
    if cerr:
        return make_error("等待进程", cerr)
    chars = max(chars if chars is not None else 4096, 0)

    manager = get_manager()
    mps = []
    for n in nums:
        mp = manager.get(n)
        if mp is None:
            return make_error(
                "等待进程",
                f"本会话不存在进程 #{n}（detach 脱离进程不可等待）",
                "用 process_tools_list 查看当前会话的全部进程编号",
            )
        mps.append(mp)

    running = [m for m in mps if m.status == STATUS_RUNNING]
    waited = 0.0
    if running:
        waited = await _await_all(running, timeout_s)
        if waited is None:
            # 超时：报「仍运行中」，不杀、不给任何杀进程引导（W1/W3 拍板）
            still = "、".join(
                f"#{m.num}「{escape_ctrl(m.name)}」" if m.name else f"#{m.num}"
                for m in mps if m.status == STATUS_RUNNING
            )
            finished = [m for m in mps if m.status != STATUS_RUNNING]
            done_part = ""
            if finished:
                done_part = "\n已结束：" + "、".join(
                    f"#{m.num} {m.status} exit={m.exit_code}" for m in finished
                )
            return make_error(
                "等待进程",
                f"进程 {still} 仍运行中（等待 {int(timeout_s or 0)} 秒超时，"
                f"进程不受影响）{done_part}",
                "可再次 process_tools_wait，或挂 process_tools_notice 等异步通知",
            )

    header = (
        f"{len(mps)} 个进程全部结束（本次等待 {int(waited)}s）："
        if len(mps) > 1
        else ""
    )
    blocks = [_describe(m, chars) for m in mps]
    body = AGG_SEPARATOR.join(blocks)
    return make_success("\n\n".join(x for x in [header, body] if x))


async def _await_all(running: list, timeout_s: Optional[float]) -> Optional[float]:
    """等全部 running 进程结束；返回实际等待秒数，超时返回 None。

    每个进程包一层 task 等 shield 化的 mp.wait()——超时/取消时只毁包装
    task，共享的 _exit_future 毫发无损（多等待者安全）。
    """
    import time

    t0 = time.time()
    tasks = [asyncio.create_task(m.wait()) for m in running]
    try:
        done, pending = await asyncio.wait(tasks, timeout=timeout_s)
        if pending:
            for tk in pending:
                tk.cancel()
            return None
        # 收集退出码（异常路径也照常收尾，让调用方看到终态）
        await asyncio.gather(*tasks, return_exceptions=True)
    except asyncio.CancelledError:
        for tk in tasks:
            tk.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    finally:
        for tk in tasks:
            if not tk.done():
                tk.cancel()
    return time.time() - t0


def _describe(mp, max_chars: int) -> str:
    """单进程结果块（check 同风格，多进程时作为小节）。"""
    mins, secs = divmod(int(mp.elapsed()), 60)
    code = "" if mp.exit_code is None else f" exit={mp.exit_code}"
    label = f"「{escape_ctrl(mp.name)}」" if mp.name else ""
    head = (
        f"#{mp.num}{label} [{mp.status}{code}] "
        f"{mins // 60:02d}:{mins % 60:02d}:{secs:02d}  "
        f"$ {escape_ctrl(truncate_line(mp.command, 120))}"
    )
    lost = "\n（日志落盘失败，内容可能缺失）" if mp.log_lost else ""
    if max_chars <= 0:
        # 只看状态：纯元数据，正文与残段都不输出。
        return head + lost
    # 内容 = 内存日志（落盘正文 + 未换行可变段）末尾 max_chars 字符，不分开显示。
    body, total = mp.get_mem_log_tail_chars(max_chars)
    if not body:
        return head + lost + "\n（暂无输出）"
    note = tail_limit_note(total, min(len(body), max_chars))
    return (
        head + lost + (f"\n{note}" if note else "")
        + "\n————stdout/stderr————\n" + body
    )
