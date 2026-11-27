"""本地 Web 工作台：零第三方运行时依赖，使用标准库 http.server 提供 UI 与 API。"""

from .server import WebApp, main

__all__ = ["WebApp", "main"]
