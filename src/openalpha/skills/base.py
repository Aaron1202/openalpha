"""分析技能接口。技能是对证据做加工的分析单元，由社区贡献。"""

from __future__ import annotations

from typing import Any, Protocol

from ..models import Evidence


class Skill(Protocol):
    name: str
    description: str

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        """可读取上下文中的 question/evidence/numbers，返回新证据。"""
        ...
