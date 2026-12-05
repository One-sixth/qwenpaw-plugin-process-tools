# -*- coding: utf-8 -*-
"""Process Tools 插件入口（SDK 形态，qwenpaw 2.3.0+）。

以 ToolSpec 注册 6 个工具到 QwenPaw（换皮不换骨：manager/notifier/tools
内部实现零改动）。SDK 公共面没有 HTTP router / 生命周期 hook 的对应物，
这两项继续走 ``context._api``（旧 PluginApi，宿主兼容保留）。

- schema 唯一来源：``schemas.py`` 固化的 description + input_schema
  （含 additionalProperties=False）；docstring 只是代码注释。
- handler 适配：SDK 以 ``(ToolContext, arguments dict)`` 调用——``_wrap``
  解包回原签名 kwargs，并把 SDK ToolContext 注入 ``utils._CALL_CTX``，
  ``get_current_context()`` 优先读它（user_id 公共面缺口仍从内核补齐）。
- 退出清理：改用 ``api.effect`` / runtime ledger（作者 2026-12-05 拍板）。
  ⚠️ 语义变更：teardown 在**应用退出**与**插件卸载/热重载**时都会执行，
  都会在那一刻杀掉仍在跑的托管进程；安装请走 detach 以免当前工具被连坐。
- 启动清理：旧 startup hook；激活时把 ``context.storage`` 注入 manager，
  仅用于「进程序号」这类轻量状态（每会话一个 .cnt 文件）。
"""

import asyncio
import inspect
import logging
import sys

from qwenpaw.plugins import PluginContext
from qwenpaw.plugins.tools import ToolSpec

from .manager import get_manager
from .schemas import _TOOL_SCHEMAS
from .utils import _CALL_CTX
from .web_api import create_router
from .tools.exec import process_tools_exec
from .tools.check import process_tools_check
from .tools.list import process_tools_list
from .tools.wait import process_tools_wait
from .tools.communicate import process_tools_communicate
from .tools.notice import process_tools_notice

logger = logging.getLogger(__name__)

# (name, handler, icon, tool_type, target_param)
_TOOLS = (
    ("process_tools_exec", process_tools_exec, "🚀", "shell", "command"),
    ("process_tools_list", process_tools_list, "📋", "shell", ""),
    ("process_tools_check", process_tools_check, "🔍", "shell", ""),
    ("process_tools_wait", process_tools_wait, "⏳", "shell", ""),
    ("process_tools_communicate", process_tools_communicate, "🔌", "shell", ""),
    ("process_tools_notice", process_tools_notice, "🔔", "shell", ""),
)


def _wrap(handler):
    """SDK handler 适配：arguments dict → 原签名 kwargs 解包。

    同时把 SDK ToolContext set 进 request-local contextvar（finally reset），
    使 ``get_current_context()`` 的 agent_id/session_id 走公共面；
    user_id 仍从内核 contextvar 补齐（ToolContext 无 user_id 字段）。
    """

    async def invoke(context, arguments):
        token = _CALL_CTX.set(context)
        try:
            result = handler(**dict(arguments))
            if inspect.isawaitable(result):
                result = await result
            return result
        finally:
            _CALL_CTX.reset(token)

    return invoke


class ProcessToolsPlugin:
    """Process Tools 插件主类（SDK Plugin Protocol）。"""

    def register(self, context: PluginContext) -> None:
        logger.info("注册 Process Tools 插件（6 个工具，SDK 形态）...")

        if sys.platform == "win32":
            try:
                loop_policy = asyncio.get_event_loop_policy()
                name = type(loop_policy).__name__
                if "Proactor" not in name and "Windows" in name:
                    logger.warning(
                        "当前事件循环策略为 %s，asyncio 子进程需要 "
                        "WindowsProactorEventLoopPolicy，托管进程可能启动失败",
                        name,
                    )
            except Exception:  # noqa: BLE001
                pass

        api = context._api  # SDK 无 router / 生命周期 hook 的公共对应物

        for name, handler, icon, tool_type, target_param in _TOOLS:
            spec = _TOOL_SCHEMAS[name]
            context.register_tool(ToolSpec(
                name=name,
                description=spec["description"],
                input_schema=spec["input_schema"],
                handler=_wrap(handler),
                enabled=True,
                tool_type=tool_type,
                target_param=target_param,
                icon=icon,
            ))

        api.register_http_router(
            create_router(), prefix="/process-tools", tags=["process-tools"],
        )
        api.register_startup_hook(
            "process_tools_cleanup", self._startup_cleanup, priority=90,
        )
        # 作者拍板迁到 hosted teardown：消除 register_shutdown_hook 的
        # DeprecationWarning。⚠️ 语义变更：effect teardown 在应用退出与
        # 插件卸载/热重载时都会执行（lifecycle._runtime_entries_for_mode），
        # 都会在那一刻杀掉在跑的托管进程；安装务必走 detach，避免当前工具
        # 调用被连坐。teardown 必须幂等（_shutdown_all 已满足）。
        api.effect("process_tools_shutdown", None, self._shutdown_all)

        context.on_activate(self._activate)
        logger.info("✓ Process Tools 插件注册完成（6 个工具）")

    def _activate(self, context: PluginContext) -> None:
        """激活：注入插件级 storage（轻量状态），资源创建只在 on_activate。

        ⚠️ 新 .cnt 的死会话回收必须在这里做：旧 startup hook priority=90
        早于宿主的 sdk:activate(100)，那时 storage 还没注入，调用会直接
        被 `storage is None` 短路（假绿）。
        """
        get_manager().storage = context.storage
        try:
            get_manager().cleanup_stale_storage_counters()
        except Exception as e:  # noqa: BLE001
            logger.warning("process-tools storage 计数器清理出错: %s", e)

    def _startup_cleanup(self) -> None:
        """启动清理：30 天龄日志/计数器 + 死会话（索引或文件已没）数据即除。"""
        try:
            get_manager().cleanup_old_logs(days=30)
        except Exception as e:  # noqa: BLE001
            logger.warning("process-tools 启动清理出错: %s", e)
        try:
            get_manager().cleanup_stale_sessions()
        except Exception as e:  # noqa: BLE001
            logger.warning("process-tools 死会话数据清理出错: %s", e)

    async def _shutdown_all(self) -> None:
        """应用退出时终止所有仍在运行的托管进程（防孤儿）。"""
        try:
            await get_manager().shutdown_all()
        except Exception as e:  # noqa: BLE001
            logger.warning("process-tools 退出清理出错: %s", e)


plugin = ProcessToolsPlugin()
