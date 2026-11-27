"""资深交易员技能：从上下文读取 numbers.trader，调用 TradingTool 产出证据。

默认不启用，需通过 --skills trader_playbook 或注册接口显式开启。
"""

from __future__ import annotations

from typing import Any

from ..models import Evidence
from ..tools.trading import TradingTool
from .base import Skill


class TraderPlaybookSkill:
    name = "trader_playbook"
    description = "资深交易员：交易计划、仓位反推、三维止损、持仓体检、压力测试、监控规则与复盘"

    def __init__(self) -> None:
        self.tool = TradingTool()

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        data = (context.get("numbers") or {}).get("trader")
        if data is None:
            return []
        gaps = context.setdefault("gaps", [])
        try:
            return self.tool.run(data, as_of=context.get("as_of"), gaps=gaps)
        except ValueError as exc:
            gaps.append(f"交易员技能：输入不合法，已跳过（{exc}）")
            return []


__all__ = ["TraderPlaybookSkill"]
