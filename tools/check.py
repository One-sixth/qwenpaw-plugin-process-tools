# -*- coding: utf-8 -*-
"""process_tools_check — 查看托管进程状态与输出。"""

import logging

try:
    from ..manager import get_manager
    from ..utils import (
        escape_ctrl,
        make_error,
        make_success,
        mojibake_hint,
        parse_int,
        parse_process_id,
        tail_limit_note,
        truncate_line,
    )
except ImportError:  # 兼容 pytest 直接以项目根导入
    from manager import get_manager
    from utils import (
        escape_ctrl,
        make_error,
        make_success,
        mojibake_hint,
        parse_int,
        parse_process_id,
        tail_limit_note,
        truncate_line,
    )

logger = logging.getLogger(__name__)


async def process_tools_check(process_id, max_output_chars: int = 4096):
    """查看托管进程状态与日志尾部（已结束进程同样可查）。

    Args:
        process_id: 进程编号 #N（1 / "1" / "#1"）。
        max_output_chars: 日志末尾字符数；0=只看状态。
    """
    num, err = parse_process_id(process_id)
    if err or num is None:
        return make_error("查看进程", err or "process_id 无效")
    chars, cerr = parse_int(max_output_chars, "max_output_chars")
    if cerr:
        return make_error("查看进程", cerr)
    chars = max(chars if chars is not None else 4096, 0)

    mp = get_manager().get(num)
    if mp is None:
        return make_error(
            "查看进程",
            f"本会话不存在进程 #{num}",
            "用 process_tools_list 查看当前会话的全部进程编号",
        )

    mins, secs = divmod(int(mp.elapsed()), 60)
    code = f" exit={mp.exit_code}" if mp.exit_code is not None else ""
    label = f"「{escape_ctrl(mp.name)}」" if mp.name else ""
    head = (
        f"#{mp.num}{label} [{mp.status}{code}] "
        f"已运行 {mins // 60:02d}:{mins % 60:02d}:{secs:02d}\n"
        f"命令：{escape_ctrl(truncate_line(mp.command, 120))}\n"
        f"日志：{mp.log_path}"
    )
    lost = "\n（日志落盘失败，内容可能缺失）" if mp.log_lost else ""
    if chars == 0:
        # 只看状态：纯元数据，正文与残段都不输出。
        return make_success(head + lost)
    # 内容 = 内存日志（落盘正文 + 未换行可变段）末尾 chars 字符，不分开显示。
    body, total = mp.get_mem_log_tail_chars(chars)
    if not body:
        return make_success(head + lost + "\n（暂无输出）")
    hint = mojibake_hint(body)
    note = tail_limit_note(total, min(len(body), chars))
    return make_success(
        f"{head}{lost}"
        + (f"\n{hint}" if hint else "")
        + (f"\n{note}" if note else "")
        + f"\n————stdout/stderr————\n{body}"
    )
