"""工具接口。社区贡献的新工具只要实现该协议即可注册。"""

from __future__ import annotations

from typing import Any, Protocol

from ..models import Evidence


class Tool(Protocol):
    name: str
    description: str

    def run(self, **kwargs: Any) -> list[Evidence]:
        """返回带来源和时点的证据；无数据时返回空列表。"""
        ...
