# -*- coding: utf-8 -*-
"""公共工具函数。

提供会话上下文定位、workspace 解析、SDK ToolResult 结果封装、
整数参数兼容解析、日志尾部读取等工具共享的底层能力。
"""

import json
import logging
import os
import re
from contextvars import ContextVar
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

# SDK 调用链注入的 ToolContext（仅工具调用期间有效）；无注入时回落内核
# contextvar。ContextVar 定义在底层模块，避免与 plugin.py 循环导入。
_CALL_CTX: ContextVar = ContextVar("process_tools_sdk_context", default=None)

# ── 常量 ──────────────────────────────────────────────────

LINE_CONTENT_TRUNCATE = 160
DEFAULT_MAX_CHARS = 2048
OUTPUT_TAIL_CHARS = 4096

# ── 日志尾部字符读取（统一「输出末尾」语义） ─────────────────


def read_log_tail_chars(path: str, max_chars: int = OUTPUT_TAIL_CHARS) -> Tuple[str, int]:
    """读日志末尾若干字符 + 全文字符数（不做行内截断，无 <<<TRUNCATED>>>）。

    Returns: ``(tail_text, total_chars)``；文件不存在/读取失败返回 ``("", 0)``。
    """
    if not os.path.isfile(path):
        return "", 0
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:  # TOCTOU：isfile 过后被删/锁，与"不存在"同语义
        return "", 0
    total = len(text)
    return (text[-max_chars:], total) if total > max_chars else (text, total)


def tail_limit_note(total_chars: int, shown_chars: int) -> str:
    """日志超长时生成分隔线上方的括号提示行（未超长返回空串）。"""
    if total_chars <= shown_chars:
        return ""
    return (f"（日志共 {total_chars} 字符，以下只输出末尾 {shown_chars} 字符，"
            "若要读取更早的数据，请用 communicate read_output 从左读）")


# ── 聚合文本统一分隔（通知聚合 / wait 多进程共用）──────────────
# 前后各一个空行；两处必须同一形态，抽常量避免字面量漂移。
AGG_SEPARATOR = "\n\n" + "─" * 24 + "\n\n"


# ── 会话上下文定位 ────────────────────────────────────────


def get_current_context() -> Tuple[str, str, str]:
    """获取当前工具调用的 (agent_id, user_id, session_id) 上下文。

    优先读 plugin._wrap 注入的 SDK ToolContext（workspace_id=agent_id、
    session_id 同源）；user_id 是 SDK 公共面缺口，仍从内核 contextvar 补。
    无注入（单测/直调/启动清理）时回落 QwenPaw 内核 contextvar；
    两者都取不到时回落为 "default"。
    """
    ctx = _CALL_CTX.get()
    if ctx is not None:
        try:
            from qwenpaw.app.agent_context import get_current_user_id

            user_id = get_current_user_id() or "default"
        except Exception:
            user_id = "default"
        return (
            str(getattr(ctx, "workspace_id", "") or "default"),
            str(user_id),
            str(getattr(ctx, "session_id", "") or "default"),
        )

    try:
        from qwenpaw.app.agent_context import (
            get_current_agent_id,
            get_current_session_id,
            get_current_user_id,
        )

        agent_id = get_current_agent_id() or "default"
        session_id = get_current_session_id() or "default"
        user_id = get_current_user_id() or "default"
        return str(agent_id), str(user_id), str(session_id)
    except Exception:
        return "default", "default", "default"


def session_key(
    agent_id: Optional[str] = None,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Tuple[str, str, str]:
    """构建进程注册表的会话隔离键。

    不传参时自动读当前 contextvar。键内任一维度缺失回 "default"，
    保证不同会话的 #N 编号与进程列表互不可见。
    """
    if agent_id is None or user_id is None or session_id is None:
        d_agent, d_user, d_session = get_current_context()
        agent_id = agent_id or d_agent
        user_id = user_id or d_user
        session_id = session_id or d_session
    return (str(agent_id), str(user_id), str(session_id))


def current_channel() -> str:
    """读当前工具调用上下文的频道名（contextvar），取不到回落 "console"。

    用于唤醒投递的频道守卫：/console/chat/task 只服务 console 会话。
    """
    try:
        from qwenpaw.app.agent_context import get_current_channel

        return str(get_current_channel() or "console")
    except Exception:  # noqa: BLE001
        return "console"


def sanitize_session_token(text: str) -> str:
    """把会话标识压成可作文件名的短标记（非字母数字→_，截断+crc32 防冲突）。

    用 zlib.crc32 而非内置 hash()：后者随 PYTHONHASHSEED 每进程随机化，
    重启后同一会话会算出不同文件名，历史日志就对不上了。
    """
    import zlib

    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:40]
    digest = format(zlib.crc32(text.encode("utf-8")) & 0xFFFFFFFF, "08x")
    return f"{safe}_{digest}" if safe else digest


# ── 目录解析（workspace / 工具基准 / cwd）─────────────────


def get_workspace_dir() -> Optional[str]:
    """获取 QwenPaw 默认工作区目录。

    优先 kernel contextvar，其次 tool_config，兜底 agent profiles 配置。
    插件内部状态（数据目录/清理扫描）专用；工具 cwd 语义用 get_tool_base_dir。
    """
    try:
        from qwenpaw.config.context import current_workspace_dir

        ws = current_workspace_dir.get()
        if ws:
            return str(Path(ws).expanduser().resolve())
    except Exception:
        pass

    try:
        from qwenpaw.plugins.api import get_tool_config

        config = get_tool_config("process_tools_exec")
        if config and isinstance(config, dict):
            ws = config.get("workspace_dir")
            if ws:
                return str(ws)
    except Exception:
        pass

    try:
        from qwenpaw.config.utils import load_config

        cfg = load_config()
        profiles = cfg.agents.profiles
        if "default" in profiles:
            return str(Path(profiles["default"].workspace_dir).expanduser().resolve())
        if profiles:
            first = next(iter(profiles.values()))
            return str(Path(first.workspace_dir).expanduser().resolve())
    except Exception:
        pass
    return None


def get_tool_base_dir() -> str:
    """获取用户工具基准目录（对齐内核 qwenpaw.config.context.get_tool_base_dir）。

    内核优先级：effective project dir → workspace dir → 全局 WORKING_DIR，
    会话配置了 project dir 时 cwd 默认值跟随之。内核导入失败（无 qwenpaw
    环境）回落 get_workspace_dir()。仅供工具 cwd 语义使用；插件内部状态
    （get_data_dir/清理扫描）必须走 get_workspace_dir，避免数据落进用户
    项目目录。
    """
    try:
        from qwenpaw.config.context import get_tool_base_dir as _kernel_base_dir

        return str(_kernel_base_dir())
    except Exception:  # noqa: BLE001
        return get_workspace_dir() or ""


def get_project_dir_paths() -> List[str]:
    """当前会话生效的项目目录列表（第一个为主目录）。

    对齐内核 get_all_project_dir_paths；未配置/无上下文返回空列表，
    调用方据此回落 get_tool_base_dir()。
    """
    try:
        from qwenpaw.config.context import get_all_project_dir_paths

        return [str(p) for p in get_all_project_dir_paths()]
    except Exception:  # noqa: BLE001
        return []


def resolve_cwd(path: str) -> str:
    """解析 cwd 参数，语义对齐内核 execute_shell_command。

    空串返回 ""（调用方回落基准目录）；相对路径挂第一个项目目录
    （无项目目录配置时挂 get_tool_base_dir()）；绝对路径 expanduser 后
    照用。resolve() 真实走文件系统（断连网络盘可阻塞数十秒），事件循环
    上调用请丢 asyncio.to_thread。
    """
    if not path:
        return ""
    candidate = Path(os.path.expanduser(str(path)))
    if not candidate.is_absolute():
        roots = get_project_dir_paths()
        base = roots[0] if roots else get_tool_base_dir()
        if not base:
            return ""
        candidate = Path(base) / candidate
    return str(candidate.resolve())


def get_data_dir() -> str:
    """插件数据根目录 {ws}/process_tools_data。测试时被 mock。"""
    ws = get_workspace_dir() or os.path.join(os.path.expanduser("~"), ".qwenpaw")
    return os.path.join(ws, "process_tools_data")


# ── 会话生死判定（死会话数据清理用）─────────────────────

_FILENAME_UNSAFE_RE = re.compile(r'[\\/:*?"<>|]')


def kernel_sanitize_filename(name: str) -> str:
    """复用内核会话文件名净化（非法字符→"--"），导入失败本地同规则回落。"""
    try:
        from qwenpaw.app.chats.session import sanitize_filename as _k

        return _k(name)
    except Exception:  # noqa: BLE001
        return _FILENAME_UNSAFE_RE.sub("--", name)


def session_file_candidates(
    sessions_dir: str,
    session_id: str,
    user_id: str = "",
    channel: str = "",
) -> List[str]:
    """一条 chat 记录对应的真实会话文件候选路径。

    命名规则对齐内核 session_filename()（非法字符→"--"、uid==sid 省段），
    含现行 channel 子目录布局与旧版 sessions/ 根目录兜底。
    """
    safe_sid = kernel_sanitize_filename(str(session_id or ""))
    safe_uid = kernel_sanitize_filename(str(user_id or "")) if user_id else ""
    if safe_uid and safe_uid == safe_sid:
        safe_uid = ""
    fname = f"{safe_uid}_{safe_sid}.json" if safe_uid else f"{safe_sid}.json"
    rels: List[str] = []
    safe_ch = kernel_sanitize_filename(str(channel or ""))
    if safe_ch and safe_ch not in (".", ".."):
        rels.append(os.path.join(safe_ch, fname))
    rels.append(fname)
    return [os.path.join(sessions_dir, r) for r in rels]


def workspaces_root() -> Optional[str]:
    """全部 agent 工作区的公共父目录 …/.qwenpaw/workspaces。

    从当前 workspace 向上推导；结构不符回落 ~/.qwenpaw/workspaces；
    仍不存在返回 None（调用方据此跳过清理）。
    """
    ws = get_workspace_dir()
    if ws:
        parent = os.path.dirname(os.path.normpath(str(ws)))
        if os.path.basename(parent).lower() == "workspaces" and os.path.isdir(parent):
            return parent
    cand = os.path.join(os.path.expanduser("~"), ".qwenpaw", "workspaces")
    return cand if os.path.isdir(cand) else None


def agent_aliases(ws_dir: str) -> List[str]:
    """workspace 目录下 agent_id 的可能取值（agent.json["id"] 优先，目录名兜底）。

    运行期 contextvar 实际值必居其一；两个都作候选键是防误判措施——
    live 集合多留无害，多删有害。
    """
    aliases: List[str] = []
    try:
        with open(os.path.join(ws_dir, "agent.json"), encoding="utf-8") as f:
            aid = json.load(f).get("id")
        if isinstance(aid, str) and aid:
            aliases.append(aid)
    except (OSError, ValueError, AttributeError):
        pass
    base = os.path.basename(os.path.normpath(ws_dir))
    if base and base not in aliases:
        aliases.append(base)
    return aliases


# ── 截断与展示 ──────────────────────────────────────────────

_CTRL_NAMED_ESCAPES = {
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\b": "\\b",
    "\f": "\\f",
}


def escape_ctrl(text: str) -> str:
    """控制字符反斜杠转义显示（不改原串）。

    常用者命名转义（\\n \\r \\t \\b \\f），其余控制字符（C0/DEL/C1）
    用 \\xNN；非 ASCII（中文等）原样保留。
    """
    out = []
    for ch in text:
        o = ord(ch)
        if ch in _CTRL_NAMED_ESCAPES:
            out.append(_CTRL_NAMED_ESCAPES[ch])
        elif o < 0x20 or o == 0x7F or 0x80 <= o <= 0x9F:
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    return "".join(out)


def truncate_line(line: str, max_len: int = LINE_CONTENT_TRUNCATE) -> str:
    """截断超长行内容。"""
    if len(line) > max_len:
        return line[:max_len] + "<<<TRUNCATED>>>"
    return line


def make_result(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """构建结果文本，超出 max_chars 时截断并提示。"""
    if len(text) > max_chars:
        return text[:max_chars] + "\n<<<TRUNCATED>>> 内容已超出 max_chars 限制。"
    return text


# ── 错误与结果封装 ────────────────────────────────────────


def format_error(action: str, reason: str = "", suggestion: str = "") -> str:
    """三段式错误：操作失败 + 原因 + 建议。"""
    parts = [f"{action}失败" + (f"：{reason}" if reason else "")]
    if suggestion:
        parts.append(suggestion)
    return "\n".join(p for p in parts if p)


_ToolResult = None


def _import_toolresult():
    """延迟导入 SDK ToolResult，避免模块级 qwenpaw 依赖。"""
    global _ToolResult
    if _ToolResult is None:
        from qwenpaw.plugins.tools import ToolResult

        _ToolResult = ToolResult


def make_success(text: str) -> "ToolResult":
    """构建成功结果 SDK ToolResult。

    Args:
        text: 显示文本内容
    """
    _import_toolresult()
    return _ToolResult.text(text, is_error=False)


def make_error(text: str, reason: str = "", suggestion: str = "") -> "ToolResult":
    """构建错误结果 SDK ToolResult。支持两种调用方式：
    - make_error("错误文本")
    - make_error("操作名", "原因", "建议")  # 自动调用 format_error 拼接

    Args:
        text: 错误文本，或 format_error 的 action 参数
        reason: 当提供时，与 text 一起传给 format_error
        suggestion: 当提供时，传给 format_error
    """
    _import_toolresult()
    if reason:
        text = format_error(text, reason, suggestion)
    return _ToolResult.text(text, is_error=True)


# ── 参数兼容解析 ──────────────────────────────────────────


def parse_int(value, param_name: str) -> Tuple[Optional[int], Optional[str]]:
    """将 int 或十进制数字字符串转换为 int。

    兼容 LLM 将数字参数传成字符串（如 "123"）及 "#12" 带井号的情况。
    - int → 原样返回
    - str → strip、可去前导 "#"，匹配十进制（可选负号），合法转 int
    - None → 原样返回（用于 Optional 参数未指定）
    - 其他 / 非法字符串 → 返回错误消息

    Args:
        value: 原始值，int / str / None
        param_name: 参数名，用于错误消息

    Returns:
        (int_or_None, None) 成功；(None, 错误消息) 非法输入
    """
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, f"{param_name} 参数应当输入整数，收到「{value}」"
    if isinstance(value, int):
        return value, None
    if isinstance(value, str):
        s = value.strip().lstrip("#")
        if re.fullmatch(r"-?\d+", s):
            return int(s), None
    return None, f"{param_name} 参数应当输入整数，收到「{value}」"


def parse_process_id(value) -> Tuple[Optional[int], Optional[str]]:
    """解析 process_id 参数（支持 1 / "1" / "#1"）。"""
    return parse_int(value, "process_id")


def parse_env(value) -> Tuple[Optional[dict], Optional[str]]:
    """把 env 参数解析成 {str: str} 增量环境（空→None），非法给错误消息。

    兼容 dict 与 JSON 对象字符串（通道字符串化防御：LLM 常把 dict 整体
    传成字符串）；键值统一转 str——subprocess 要求如此，LLM 传
    {"PORT": 8080} 这类数值也很常见。
    """
    if value is None:
        return None, None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None, None
        import json

        # 通道/LLM 字符串化防御：参数可能被 JSON 编码一到两层（实测
        # 双层形态 '"{\"A\": \"1\"}"'，外围引号+内部转义）。逐层 loads
        # （最多 2 次），得到 dict 即用；否则报解析失败。
        obj = None
        cur = s
        for _ in range(2):
            if not cur or cur[0] not in '{["':
                break
            try:
                decoded = json.loads(cur)
            except ValueError:
                # 病态变体兜底：'"{"A": "1"}"'（外围引号+内部无转义）——
                # 手工剥一次，仅当剥完能 loads 出 dict 才接受。
                if len(cur) >= 2 and cur[0] == '"' and cur[-1] == '"':
                    inner = cur[1:-1].strip()
                    if inner.startswith("{"):
                        try:
                            cand = json.loads(inner)
                            if isinstance(cand, dict):
                                obj = cand
                                break
                        except ValueError:
                            pass
                break
            if isinstance(decoded, dict):
                obj = decoded
                break
            if isinstance(decoded, str):
                cur = decoded.strip()
            else:
                break
        if obj is not None:
            value = obj
        else:
            return None, f"env 参数应为 dict（或 JSON 对象字符串），「{truncate_line(s, 60)}」解析不了"
    if isinstance(value, dict):
        cleaned = {}
        for k, v in value.items():
            key = str(k).strip()
            if not key:
                return None, "env 含空变量名"
            cleaned[key] = str(v)
        return cleaned or None, None
    return None, f"env 参数应为 dict，收到「{type(value).__name__}」"


def resolve_encoding(value) -> Tuple[str, bool, Optional[str]]:
    """encoding 参数 → (规范化 codec 名, 是否 auto, 错误消息)。

    auto/空 = 本机原生编码：Windows 取控制台输出码页（GetConsoleOutputCP，
    中文系统 936→gbk——不能用 locale.getpreferredencoding，宿主常设
    PYTHONUTF8=1 会谎报 utf-8，而 cmd 原生输出仍是 GBK）；POSIX 取
    locale 首选编码。显式值经 codecs.lookup 校验并取规范名。
    `local` 是 auto 的旧名，已在 0.7.1 移除（两者同义，留两个只会混乱）。
    """
    s = str(value or "").strip().lower()
    if s in ("", "auto"):
        return _auto_codec(), True, None
    if s == "local":
        return "", False, (
            'encoding="local" 已移除；本机编码就是默认值 auto，'
            "省略该参数即可"
        )
    import codecs

    try:
        return codecs.lookup(s).name, False, None
    except LookupError:
        return "", False, (
            f"未知 encoding「{value}」，"
            "可用值如 auto / utf-8 / gbk / cp936 / latin-1"
        )


def _auto_codec() -> str:
    """auto 的实际解析：Windows 控制台码页优先，POSIX locale 兜底。"""
    import codecs

    candidates = []
    if os.name == "nt":
        try:
            import ctypes

            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            if cp:
                candidates.append(f"cp{cp}")
        except Exception:  # noqa: BLE001
            pass
    import locale

    candidates.append(locale.getpreferredencoding(False))
    candidates.append("utf-8")
    for c in candidates:
        if not c:
            continue
        try:
            return codecs.lookup(c).name
        except LookupError:
            continue
    return "utf-8"


def parse_argv(value) -> Tuple[Optional[list], Optional[str]]:
    """把 no_shell 模式的 command 解析成 argv 字符串列表。

    接受 list 或 JSON 数组字符串（通道字符串化防御）；元素统一 str。
    """
    v = value
    if isinstance(v, str):
        import json

        try:
            v = json.loads(v)
        except ValueError:
            return None, (
                "no_shell=True 时 command 需为 argv 列表"
                "（如 [\"python\", \"-c\", \"print(1)\"]）或其 JSON 数组字符串"
            )
    if isinstance(v, (list, tuple)) and v:
        return [str(x) for x in v], None
    return None, "no_shell=True 时 command 需为非空 argv 列表（或其 JSON 数组字符串）"


def parse_process_ids(value) -> Tuple[Optional[list], Optional[str]]:
    """把 process_id / process_ids 参数解析成去重保序的编号列表。

    接受单个编号（1 / "1" / "#1"）、编号列表（或其 JSON 数组字符串，
    通道字符串化防御）；元素逐个走 parse_int 兼容 "#N" 写法。
    """
    v = value
    if isinstance(v, str):
        s = v.strip()
        import json

        # 通道/LLM 字符串化防御：参数可能被 JSON 编码一到两层。实测通道
        # 会把 list 参数变成 '"[\"21\", \"20\"]"'（外围引号+内部转义），
        # 它本身是合法 JSON 字符串字面量——逐层 loads（最多 2 次）：
        # 得到 list 直接用；得到 str 继续解；失败且以 [ 开头报专用
        # 解析错，其余回落单编号 parse_int（'"3"' → "3" → 3）。
        decoded = None
        for _ in range(2):
            if not s or s[0] not in '["':
                break
            try:
                decoded = json.loads(s)
            except ValueError:
                # 病态变体兜底：'"["1", "2"]"'（外围引号+内部无转义，非
                # 合法 JSON）——手工剥一次，仅当剥完能 loads 出 list 才
                # 接受；'""5""' 剥完不是数组仍拒绝（维持只剥一次裁决）。
                if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
                    inner = s[1:-1].strip()
                    if inner.startswith("["):
                        try:
                            cand = json.loads(inner)
                            if isinstance(cand, list):
                                decoded = cand
                                break
                        except ValueError:
                            pass
                if s[0] == "[":
                    return None, f"process_id 参数无法解析：「{truncate_line(s, 60)}」"
                break
            if isinstance(decoded, str):
                s = decoded.strip()
            else:
                break
        if isinstance(decoded, (list, tuple, str)):
            v = decoded
        else:
            v = s
    items = list(v) if isinstance(v, (list, tuple)) else [v]
    if not items:
        return None, "process_id 列表为空"
    nums = []
    for item in items:
        n, err = parse_int(item, "process_id")
        if err or n is None:
            return None, err or "process_id 无效"
        if n not in nums:
            nums.append(n)
    return nums, None


# ── shell 选择 ──────────────────────────────────────────

SHELL_CHOICES = ("auto", "pwsh", "bash", "cmd")

_PWSH_FLAGS = ["-NoProfile", "-NonInteractive", "-Command"]


def resolve_shell_argv(spec: str) -> Tuple[Optional[list], Optional[str], Optional[str]]:
    """shell 参数 → (argv 前缀, 实际使用的 shell 名, 错误消息)。

    auto：Windows pwsh > powershell > cmd.exe；Linux bash > /bin/sh；
    macOS zsh > bash > /bin/sh。显式选 pwsh/bash/cmd 但不适用或找不到 →
    报错引导改用 auto，不静默换壳。旧值 "default" 等同 auto（升级兼容别名）。
    """
    import shutil
    import sys

    spec = str(spec or "auto").strip().lower()
    if spec == "default":
        # 0.4.4 起 default 改名 auto；旧值静默映射，防升级期调用报错
        spec = "auto"
    if spec not in SHELL_CHOICES:
        return None, None, f"shell 参数应为 {' / '.join(SHELL_CHOICES)}，收到「{spec}」"
    if os.name == "posix":
        if spec == "cmd":
            # cmd.exe 是 Windows 原生壳，POSIX 没有等价物（不拿 wine 之类凑）
            return None, None, 'cmd 仅 Windows 可用，可改 shell="auto"(bash)'
        if spec == "pwsh":
            exe = shutil.which("pwsh") or shutil.which("powershell")
            if not exe:
                return None, None, '未找到 pwsh/powershell，可改 shell="auto"(bash)'
            return [exe, *_PWSH_FLAGS], "pwsh", None
        bash = shutil.which("bash")
        if spec == "bash":
            if not bash:
                return None, None, '未找到 bash，可改 shell="auto"'
            return [bash, "-c"], "bash", None
        # auto：macOS zsh > bash > /bin/sh；Linux bash > /bin/sh
        if sys.platform == "darwin":
            zsh = shutil.which("zsh")
            if zsh:
                return [zsh, "-c"], "zsh", None
        return [bash or "/bin/sh", "-c"], ("bash" if bash else "sh"), None
    # Windows
    if spec == "bash":
        bash = shutil.which("bash")
        if not bash:
            return None, None, '未找到 bash（Git Bash?），可改 shell="auto"(pwsh)'
        return [bash, "-c"], "bash", None
    if spec == "cmd":
        # cmd 是 Windows 原生壳：%ComSpec% 恒指向 cmd.exe；极端环境退回裸名让系统解析
        cmd_exe = os.environ.get("ComSpec") or shutil.which("cmd.exe") or "cmd.exe"
        return [cmd_exe, "/c"], "cmd", None
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if spec == "pwsh":
        if not pwsh:
            return None, None, '未找到 pwsh/powershell，可改 shell="auto" 或 "bash"'
        return [pwsh, *_PWSH_FLAGS], "pwsh", None
    if pwsh:
        return [pwsh, *_PWSH_FLAGS], "pwsh", None
    cmd = shutil.which("cmd.exe") or "cmd.exe"
    return [cmd, "/c"], "cmd", None
# ── Windows UTF-8 预热 ──────────────────────────────────
# ── Windows Python UTF-8 补丁 ─────────────────────────────

# 只钉 PowerShell 控制台 IO 编码：$OutputEncoding 管「喂给原生命令的输入」，
# [Console]::InputEncoding/OutputEncoding 管本进程读控制台与写 stdout 的
# 字节编码。设 [Console]::OutputEncoding 会连带 SetConsoleOutputCP，所以
# 不需要额外的 chcp（Python 的管道输出由 PYTHONUTF8 决定，与码页无关）。
_PS_UTF8_INIT = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "[Console]::InputEncoding=[Text.Encoding]::UTF8;"
    "$OutputEncoding=[Console]::OutputEncoding"
)


def windows_utf8_prefix(shell_name: Optional[str]) -> str:
    r"""Python UTF-8 补丁的 shell 前缀（非 Windows / 非 PowerShell 返回空串）。

    挂在用户命令前面一并交给 shell，保证 PowerShell 不会按 ANSI 码页把
    子进程输出的 UTF-8 字节反解成替换符。cmd 壳无需前缀（内建命令随码页，
    跑 Python 时码页无关）。
    """
    if os.name != "nt" or shell_name not in ("pwsh", "powershell"):
        return ""
    return _PS_UTF8_INIT + "; "

# ── PowerShell 调用运算符补丁 ─────────────────────────────
#
# PowerShell 里 `"C:\a b\tool.exe" -x` 的第一段是**字符串表达式**，紧跟的
# `-x` 不是合法运算符 → ParserError（表达式或语句中存在意外的标记）。补上
# `&` 调用运算符才能当命令执行。只在「引号开头 + 后面还跟参数」时补：
# 纯字面量、管道/重定向、字符串比较等本来就合法的写法一字不动。

# 引号字符串后面跟这些词是 PowerShell 运算符（合法语法），不算参数
_PS_STRING_OPERATORS = frozenset(
    """-eq -ne -gt -lt -ge -le -like -notlike -match -notmatch -contains
    -notcontains -in -notin -replace -split -join -is -isnot -as -and -or
    -xor -not -f -band -bor -bxor -bnot -shl -shr -ceq -cne -cgt -clt
    -cge -cle -clike -cnotlike -cmatch -cnotmatch -ccontains -cin -creplace
    -csplit -ieq -ine -igt -ilt -ige -ile -ilike -inotlike -imatch
    -inotmatch -icontains -iin -ireplace -isplit""".split()
)

# 引号后紧跟这些字符是合法接续（管道 / 语句分隔 / 重定向 / 括号收尾 / 注释）
_PS_STMT_SEPARATORS = "|;,)}>#"

# 判「引号里是程序路径」用：含分隔符，或以这些扩展名结尾
_PS_PROGRAM_HINTS = (
    ".exe", ".bat", ".cmd", ".com", ".ps1", ".py", ".sh",
)


def _looks_like_program(inner: str) -> bool:
    """引号内文本像不像一个可执行文件路径（决定要不要补 `&`）。

    只认两种形态：含路径分隔符（`\\` 或 `/`）、或以常见程序扩展名结尾。
    这样 `'A'+'B'`、`"abc" -eq "x"`、`"abc".Length` 这类**字符串表达式**
    不会被误当成命令。
    """
    if "\\" in inner or "/" in inner:
        return True
    return inner.strip().lower().endswith(_PS_PROGRAM_HINTS)


def _quoted_end(text: str) -> Optional[int]:
    """text 以引号开头，返回闭合引号下标（未闭合返回 None）。

    PowerShell 同引号连写两次表示字面引号（`''` / `""`），反引号转义下一
    个字符。
    """
    quote = text[0]
    i = 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == quote:
            if i + 1 < n and text[i + 1] == quote:
                i += 2  # 转义的同种引号，继续找闭合
                continue
            return i
        if quote == '"' and ch == "`":
            i += 2  # 反引号吞掉下一个字符
            continue
        i += 1
    return None


def ps_quote_call_fix(command: str, shell_name: Optional[str]) -> str:
    """PowerShell 专用：以引号开头的路径命令自动补 `&` 调用运算符。

    `"C:\\Program Files\\x.exe" -a` 在 PowerShell 里是「字符串表达式 + 意外
    标记」→ ParserError；补成 `& "..." -a` 才能执行。

    只在「引号里像程序路径（含分隔符/程序扩展名）且后面还跟参数」时补；
    字符串表达式（`'A'+'B'`、`"abc" -eq "x"`、`"abc"[0]`、`"abc".Length`）、
    纯字面量、管道/重定向一律原样。非 pwsh/powershell 壳不处理。
    """
    if shell_name not in ("pwsh", "powershell") or not command:
        return command
    stripped = command.lstrip()
    if not stripped or stripped[0] not in ('"', "'"):
        return command
    end = _quoted_end(stripped)
    if end is None:
        return command  # 引号未闭合：交给 PowerShell 自己报错
    rest = stripped[end + 1:].lstrip()
    if not rest:
        return command  # 纯字符串字面量，本来就合法
    if rest[0] in _PS_STMT_SEPARATORS:
        return command  # 管道 / 重定向 / 语句分隔 / 注释
    if rest.split(None, 1)[0].lower() in _PS_STRING_OPERATORS:
        return command  # 字符串比较 / 匹配等运算符
    if not _looks_like_program(stripped[1:end]):
        return command  # 字符串表达式（'A'+'B' / "abc".Length 等），别动
    indent = command[: len(command) - len(stripped)]
    return f"{indent}& {stripped}"




MOJIBAKE_HINT = (
    "（疑似发现乱码：若是 Python 程序，"
    "推荐使用参数 patch_win_py_utf8=true）"
)


def mojibake_hint(text: str) -> str:
    """输出含 U+FFFD 替换符时给一行补救建议（不含则返回空串）。

    只在真的解坏了时出现，正常输出零噪声。**仅 Windows 触发**：提示指向的
    `patch_win_py_utf8` 是 Windows 专属参数，其他系统给了也没用。
    """
    if os.name != "nt" or not text or "\ufffd" not in text:
        return ""
    return MOJIBAKE_HINT


# ── 日志尾部读取 ──────────────────────────────────────────
def count_log_lines(path: str) -> int:
    """统计完整日志的总行数（流式读取，不把大日志一次性装进内存）。

    用于 exec 前台截断提示里的「共 N 行」；读不到文件时返回 0，
    绝不因为附属提示失败而拖垮主流程。
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0





def read_log_tail(path: str, tail_lines: int = 20, max_bytes: int = 65536) -> Tuple[list, int]:
    """反向读取日志文件尾部若干行。

    从文件末尾向前按块定位（默认最多读 64KB），按行拆分并截断超长行。

    Args:
        path: 日志文件路径
        tail_lines: 需要的行数
        max_bytes: 反向读取的字节上限

    Returns:
        (lines, file_size)；文件不存在或读取失败（如 isfile 过后被并发
        删除/锁定，TOCTOU）时 lines 为空列表
    """
    if not os.path.isfile(path):
        return [], 0
    try:
        size = os.path.getsize(path)
        read_len = min(size, max_bytes)
        drop_first = False
        with open(path, "rb") as f:
            if read_len < size:
                # 多探一字节：窗口起点的前一个字符若是 \n，首行是完整的，不能丢
                f.seek(size - read_len - 1)
                probe = f.read(1)
                drop_first = probe != b"\n"
                raw = f.read(read_len)
            else:
                raw = f.read()
    except OSError:  # TOCTOU：isfile 过后被删/锁——与"不存在"同语义
        return [], 0
    text = raw.decode("utf-8", errors="replace")
    if drop_first and "\n" in text:
        text = text.split("\n", 1)[1]
    elif drop_first:
        text = ""
    lines = [ln.rstrip("\r") for ln in text.split("\n")]
    if lines and lines[-1] == "":
        lines.pop()
    lines = [truncate_line(ln) for ln in lines[-tail_lines:] if tail_lines > 0]
    return lines, size
