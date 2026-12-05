# -*- coding: utf-8 -*-
"""web_api — HTTP 轻量端点。

路由挂载：``register_http_router(prefix="/process-tools")``。

端点：
  · POST /wake-channel — IM 信使唤醒（messenger.py 注册）。

历史：曾挂 GET /chat-status（自造会话活跃查询，0.2.0~0.3.2）与 POST
/bubble-probe（气泡探针上报，2026-12-05 验证用），均已退役移除——前端改为
直接读宿主非消费气泡端点驱动刷新，无需插件中转端点。详见知识库
《QwenPaw源码聊天系统架构.md》第十一节。
"""

def create_router():
    """构造 FastAPI 路由（延迟 import，无 fastapi 环境不破坏模块加载）。

    只挂 /wake-channel（IM 信使，messenger.add_wake_route）——内核约束
    插件 HTTP prefix 插件级唯一，禁止同一插件重复注册 router。
    """
    from fastapi import APIRouter

    try:
        from .messenger import add_wake_route
    except ImportError:  # 兼容 pytest 直接以项目根导入
        from messenger import add_wake_route

    router = APIRouter()
    add_wake_route(router)
    return router
