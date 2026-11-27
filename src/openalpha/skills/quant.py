"""量化分析技能：从上下文读取 numbers.quant，调用 QuantTool 产出证据。

默认不启用，需通过 --skills quantitative 或注册接口显式开启。
"""

from __future__ import annotations

from typing import Any

from ..models import Evidence
from ..tools.quant import QuantTool
from .base import Skill


class QuantitativeSkill:
    name = "quantitative"
    description = "量化分析：累计/年化收益、波动率、回撤、VaR/CVaR、夏普/索提诺/卡玛与技术指标"

    def __init__(self) -> None:
        self.tool = QuantTool()

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        data = (context.get("numbers") or {}).get("quant")
        if data is None:
            return []
        gaps = context.setdefault("gaps", [])
        if not isinstance(data, dict):
            gaps.append("量化技能：numbers.quant 必须是对象，已跳过")
            return []
        try:
            return self.tool.run(
                config=data, as_of=context.get("as_of"), gaps=gaps
            )
        except ValueError as exc:
            gaps.append(f"量化技能：输入不合法，已跳过（{exc}）")
            return []


__all__ = ["QuantitativeSkill"]
