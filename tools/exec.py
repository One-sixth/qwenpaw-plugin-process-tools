# -*- coding: utf-8 -*-
"""process_tools_exec — 启动托管 shell 进程（前台等待 / 后台运行）。"""

import asyncio
import json
import logging
import os
import time
from typing import Optional, Union

try:
    from ..manager import get_manager
    from ..utils import (
        escape_ctrl,
        get_tool_base_dir,
        make_error,
        make_success,
        mojibake_hint,
        parse_argv,
        parse_env,
        parse_int,
        ps_quote_call_fix,
        resolve_cwd,
        resolve_encoding,
        resolve_shell_argv,
        tail_limit_note,
        truncate_line,
        windows_utf8_prefix,
    )
except ImportError:  # 兼容 pytest 直接以项目根导入
    from manager import get_manager
    from utils import (
        escape_ctrl,
        get_tool_base_dir,
        make_error,
        make_success,
        mojibake_hint,
        parse_argv,
        parse_env,
        parse_int,
        ps_quote_call_fix,
        resolve_cwd,
        resolve_encoding,
        resolve_shell_argv,
        tail_limit_note,
        truncate_line,
        windows_utf8_prefix,
    )

logger = logging.getLogger(__name__)

OUTPUT_HARD_CAP = 16384  # 前台输出字符上限（超出落日志给路径）

# 宿主 cancel 协作桥：无 coordinator（SDK 直调 / 单测）时安全返回 None。
try:
    from qwenpaw.tool_calls import get_call_context
except ImportError:  # pragma: no cover — 非 QwenPaw 宿主环境
    def get_call_context():  # type: ignore[misc]
        return None


async def _wait_race(mp, wait_timeout):
    """前台等待的三段竞速：正常退出 / 协作取消 / 插件超时。

    返回 ``(rc, cancelled)``：
      - ``(int, False)`` 正常退出；
      - ``(None, False)`` 插件 timeout 到期（进程仍 running，转后台）；
      - ``(None, True)``  宿主 cancel_event 置位（协作取消）。

    唯一杀点在调用方（取消分支），本函数不杀进程。协作桥 task 必须
    在 finally 里无条件取消并回收，避免宽限期内没协作、强制取消又漏网。
    """
    ctx = get_call_context()
    waiter = None
    wait_task = None
    if ctx is not None:
        async def _on_cancel():
            await ctx.cancel_event.wait()
        waiter = asyncio.create_task(_on_cancel())
    try:
        if waiter is None:
            rc = await mp.wait(timeout=wait_timeout)
            return rc, False
        wait_task = asyncio.create_task(mp.wait(timeout=wait_timeout))
        done, pending = await asyncio.wait(
            {wait_task, waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if waiter in done:
            return None, True
        return wait_task.result(), False
    finally:
        # 无条件回收两个 task：取消命中时 wait_task 仍在 pending，必须取消，
        # 否则 unawaited task 泄漏 + 事件循环关闭告警。
        for t in (waiter, wait_task):
            if t is not None and not t.done():
                t.cancel()
        to_gather = [t for t in (waiter, wait_task) if t is not None]
        if to_gather:
            await asyncio.gather(*to_gather, return_exceptions=True)


def _background_on_timeout_message(mp, timeout, shell_line, enc_note, mo_chars=0) -> dict:
    """前台超时：进程留后台，返回 success 文案（不杀、不含「已终止」）。"""
    # 内容 = 内存日志（落盘正文 + 未换行可变段）末尾 N 字符，残段不单独显示。
    body, total = mp.get_mem_log_tail_chars(mo_chars if mo_chars > 0 else 4096)
    hint = mojibake_hint(body)
    note = tail_limit_note(total, min(len(body), mo_chars if mo_chars > 0 else 4096))
    lost = "\n（日志落盘失败，内容可能缺失）" if mp.log_lost else ""
    out_part = f"\n————stdout/stderr————\n{body}" if body else "\n（无输出）"
    label = f"「{escape_ctrl(mp.name)}」" if mp.name else ""
    return make_success(
        f"进程 #{mp.num}{label} 前台等待 {timeout} 秒超时 → 后台继续运行\n"
        f"命令：{escape_ctrl(truncate_line(mp.command, 120))}\n"
        f"{shell_line}"
        f"{enc_note}\n"
        f"可以 wait 等待、communicate 管理、notice 挂完成通知"
        + lost
        + (f"\n{note}" if note else "")
        + (f"\n{hint}" if hint else "")
        + out_part,
    )


async def process_tools_exec(
    command: Union[str, list],
    background: bool = False,
    timeout: int = 60,
    cwd: str = "",
    max_output_chars: int = 4096,
    name: str = "",
    env: dict = {},
    hide_window: bool = False,
    detach: bool = False,
    encoding: str = "auto",
    patch_win_py_utf8: bool = False,
    no_shell: bool = False,
    shell: str = "auto",
):
    """启动托管 shell 命令；前台等待结束（超时转后台不杀进程）或后台立即返回编号。

    Args:
        command: shell 命令字符串；no_shell=True 时传 argv 列表。
        background: False=前台等待（默认），True=后台立即返回编号。
        timeout: 前台等待秒数；超时转后台不杀、返回末尾输出；≤0=一直等。后台忽略。
        cwd: 工作目录；相对路径挂第一个项目目录，空串=项目目录。
        max_output_chars: 返回末尾字符数，0 视为 1，上限 16384。
        name: 进程标签（≤80 字符），纯展示。
        env: 增量环境变量字典，只对本进程生效。
        hide_window: Windows 隐藏控制台窗口；POSIX 忽略。
        detach: 脱离托管，只回 PID、无日志无管道、不受管理；其余参数失效。
        encoding: 管道编解码 codec；auto=本机原生编码。
        patch_win_py_utf8: Windows 跑 Python 推荐开启，强制 UTF-8 并忽略 encoding。
        no_shell: 原生 argv 直启，无 shell 语义。
        shell: auto / pwsh / bash / cmd；显式指定不可用时报错，不静默换壳。
    """
    # ── Windows Python UTF-8 补丁（非 Windows 忽略）──
    patch_utf8 = bool(patch_win_py_utf8) and os.name == "nt"
    if patch_utf8:
        enc_name = "utf-8"
        enc_note = (
            'stdin/stdout/stderr encoding="utf-8" '
            "(patch_win_py_utf8=true：已强制 UTF-8，encoding 参数被忽略)"
        )
    else:
        enc_name, enc_auto, enc_err = resolve_encoding(encoding)
        if enc_err:
            return make_error("启动进程", enc_err)
        if enc_auto:
            enc_note = (
                f'stdin/stdout/stderr encoding="{enc_name}" '
                '(auto=本机编码；若输出很多 "??" 或 乱码请显式调整 encoding，如 utf-8)'
            )
        else:
            enc_note = f'stdin/stdout/stderr encoding="{enc_name}"'

    # ── 参数规范化 ──
    display_command = ""
    shell_used: Optional[str] = None
    prefix: Optional[list] = None  # no_shell 分支不赋值，shell_line 段会读
    if no_shell:
        argv, argv_err = parse_argv(command)
        if argv_err:
            return make_error("启动进程", argv_err)
        spawn_target: Union[str, list] = argv
        display_command = " ".join(argv)
    else:
        if isinstance(command, (list, tuple)):
            return make_error(
                "启动进程", "command 传 argv 列表需同时设 no_shell=True",
            )
        if not command or not str(command).strip():
            return make_error("启动进程", "command 为空", "请提供要执行的命令")
        display_command = str(command)
        # 通道会把 list 参数 JSON 字符串化（schema 声明 command 是 string）：
        # 用户传 ["echo","x"] 时这里收到 '["echo","x"]'，直接喂 shell 只会报
        # 莫名其妙的语法错（PowerShell: “[”后缺少类型名称）。识别出来给正确用法。
        if display_command.lstrip().startswith("["):
            try:
                parsed = json.loads(display_command)
            except ValueError:
                parsed = None
            if (
                isinstance(parsed, list)
                and parsed
                and all(isinstance(x, str) for x in parsed)
            ):
                return make_error(
                    "启动进程",
                    "command 收到 argv 列表形态（列表或其 JSON 字符串）",
                    "传 argv 列表需同时设 no_shell=True；或改传普通命令字符串",
                )
        # shell 枚举：auto→按平台可用性选壳，包装成 argv 直启
        # （不经 create_subprocess_shell 的系统默认壳）
        prefix, shell_used, shell_err = resolve_shell_argv(shell)
        if shell_err:
            return make_error("启动进程", shell_err)
        if shell_used == "cmd":
            # cmd 的 /c 引号规则：命令以引号开头且引号多于两个时，会把首尾各
            # 剥掉一个（旧行为）——`"C:\a b\x.exe" -c "print(1)"` 会被拆坏。
            # 而 argv 形式还会叠一层 list2cmdline 的 `\"` 转义，cmd 不认。
            # 故交原始命令行给 create_subprocess_shell：Windows 上它拼成
            # `COMSPEC /c "<命令>"`，外层引号被剥离后正好还原用户原文。
            spawn_target = str(command)
        else:
            utf8_prefix = windows_utf8_prefix(shell_used) if patch_utf8 else ""
            # 引号开头的路径命令：PowerShell 会当字符串表达式解析（后跟参数即
            # ParserError），补 `&` 调用运算符；cmd/bash 与其他写法不动。
            shell_command = ps_quote_call_fix(str(command), shell_used)
            spawn_target = [*prefix, utf8_prefix + shell_command]
    shell_line = f'shell="{shell_used}"\n' if shell_used else ""
    # Windows 上 bash 常解析到 System32\bash.exe（WSL 启动器）：实测它会把
    # `$变量` 与引号提前吞掉（`X=42; echo "VAR-$X"` 输出 VAR-，exit=0），
    # 属静默错果——这里必须显式提示，不能让人当正常结果用。
    bash_exe = str(prefix[0]) if prefix else ""
    if (
        os.name == "nt"
        and shell_used == "bash"
        and "system32" in bash_exe.lower()
    ):
        shell_line += (
            "⚠️ Windows 的 bash 解析到 WSL 启动器（System32\\bash.exe）："
            "$变量与引号可能被提前吞掉（实测 `X=42; echo $X` 输出空值）。"
            "要可靠脚本请用 no_shell 原生直启，或改用 pwsh / cmd。\n"
        )

    clean_env, env_err = parse_env(env)

    if env_err:
        return make_error("启动进程", env_err)

    parsed_timeout, err = parse_int(timeout, "timeout")
    if err:
        return make_error("启动进程", err)
    timeout = parsed_timeout or 0
    parsed_max, err = parse_int(max_output_chars, "max_output_chars")
    if err:
        return make_error("启动进程", err)
    mo_chars = min(max(parsed_max if parsed_max is not None else 4096, 1),
                   OUTPUT_HARD_CAP)

    # resolve() 真实走文件系统（断连网络盘可阻塞数十秒），丢线程防卡事件
    # 循环（内核 execute_shell_command 同款处理）；空串回落基准目录。
    resolved_cwd = await asyncio.to_thread(resolve_cwd, cwd)
    if not resolved_cwd:
        resolved_cwd = get_tool_base_dir() or ""

    manager = get_manager()

    # ── detach：脱离托管，一次性 spawn，不进注册表 ──
    if detach:
        try:
            pid = await asyncio.to_thread(
                manager.spawn_detached, spawn_target, resolved_cwd, clean_env,
                patch_utf8,
            )
        except RuntimeError as e:
            return make_error("启动进程", str(e))
        except OSError as e:
            return make_error("启动进程", f"无法启动：{e}")
        except Exception as e:  # noqa: BLE001
            logger.exception("process_tools_exec detach 启动失败")
            return make_error("启动进程", f"启动出错：{e}")
        label = f"「{escape_ctrl(str(name or '').strip()[:80])}」" if str(name or "").strip() else ""
        shell_part = f'，shell="{shell_used}"' if shell_used else ""
        return make_success(
            f"分离进程 {label}已启动（pid={pid}{shell_part}）\n"
            f"命令：{escape_ctrl(truncate_line(display_command, 120))}"
        )

    try:
        mp = await manager.start(
            spawn_target,
            cwd=resolved_cwd,
            name=name,
            env=clean_env,
            hide_window=hide_window,
            encoding=enc_name,
            python_utf8=patch_utf8,
            display=display_command,
        )
    except RuntimeError as e:
        # 典型场景：no_shell 传了内建命令（echo）或路径写错。manager 把
        # 启动异常统一包成 RuntimeError，原始类型在 __cause__ 里——点出是
        # 哪个可执行文件找不到，比裸 [WinError 2] 有用。
        cause = getattr(e, "__cause__", None)
        if (
            isinstance(cause, FileNotFoundError)
            and isinstance(spawn_target, list)
            and spawn_target
        ):
            return make_error(
                "启动进程", f"找不到可执行文件「{spawn_target[0]}」", str(e),
            )
        return make_error("启动进程", str(e))
    except OSError as e:
        # Windows 坏 cwd 抛 NotADirectoryError（与 FileNotFoundError 是兄弟，
        # 只捕 FileNotFoundError 永不命中——审查 R2），统一收 OSError
        return make_error("启动进程", f"无法启动：{e}")
    except Exception as e:  # noqa: BLE001
        logger.exception("process_tools_exec 启动失败")
        return make_error("启动进程", f"启动出错：{e}")

    # ── 后台模式：立即返回编号 ──
    if background:
        return make_success(
            f"进程 #{mp.num}{'「' + escape_ctrl(mp.name) + '」' if mp.name else ''} "
            f"已启动（pid={mp.pid}）\n"
            f"命令：{escape_ctrl(truncate_line(mp.command, 120))}\n"
            f"{shell_line}"
            f"{enc_note}\n"
            f"后续可用 process_tools_check({mp.num}) 查状态、"
            f"process_tools_communicate({mp.num}, ...) 交互、"
            f"process_tools_notice({mp.num}) 挂完成通知。"
        )

    # ── 前台模式 ──
    start_ts = time.time()
    wait_timeout: Optional[float] = float(timeout) if timeout > 0 else None
    try:
        rc, cancelled = await _wait_race(mp, wait_timeout)
    except asyncio.CancelledError:
        # 强制取消兜底（复审 M4）：绕过 cancel_event 直接 task.cancel() 时，
        # 宿主 coordinator 已 set cancel_event 的路径会更好，但不依赖它——
        # 这里尽力 kill，_killed_by_us 由 kill() 自身置位，不重复杀。
        if not mp._killed_by_us:
            try:
                await asyncio.shield(mp.kill())
            except Exception:  # noqa: BLE001 — 保底：kill 异常不能顶替原 CancelledError
                pass
        raise
    if cancelled:
        # 协作取消（用户点停止 / cancel_event）：唯一杀点在这里。
        # 上抛 CancelledError 让宿主按 cancel reason 收口；except 分支靠
        # _killed_by_us 避免重复杀。
        await asyncio.shield(mp.kill())
        raise asyncio.CancelledError("tool cancelled")

    if rc is None and wait_timeout is not None:
        # 超时 → 不杀，留后台（0.8.0 语义变更）→ success 文案。
        # 插件文本全部留在元信息区（分隔线之前），输出段只放程序输出。
        return _background_on_timeout_message(mp, timeout, shell_line, enc_note, mo_chars)

    # 正常退出（rc 非 None）——沿用既有成功返回分支

    elapsed = time.time() - start_ts
    mins, secs = divmod(int(elapsed), 60)
    body, total = mp.get_mem_log_tail_chars(mo_chars if mo_chars > 0 else 4096)
    label = f"「{escape_ctrl(mp.name)}」" if mp.name else ""
    header = (
        f"进程 #{mp.num}{label} 结束（exit={mp.exit_code}，用时 {mins}m{secs:02d}s）\n"
        f"命令：{escape_ctrl(truncate_line(mp.command, 120))}\n"
        f"{shell_line}"
        f"{enc_note}"
    )
    limit = mo_chars if mo_chars > 0 else 4096
    note = tail_limit_note(total, min(len(body), limit))
    hint = mojibake_hint(body)
    lost = "\n（日志落盘失败，内容可能缺失）" if mp.log_lost else ""
    return make_success(
        header
        + lost
        + (f"\n{hint}" if hint else "")
        + (f"\n{note}" if note else "")
        + (f"\n————stdout/stderr————\n{body}" if body else "\n（无输出）")
    )


