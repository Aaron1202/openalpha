"""三周期选股技能：从上下文 numbers.screener 读取候选与日 K，产出证据。

默认不启用，需通过 --skills stock_screener 或注册接口显式开启。
本技能不联网、不内置股票池；所有 bars 与出处必须由调用方提供。
"""

from __future__ import annotations

from typing import Any

from ..models import Evidence
from ..tools.screener import ScreenerTool
from .base import Skill


class StockScreenerSkill:
    name = "stock_screener"
    description = "三周期选股：超短线 / 短线 / 中长线规则评分、命中理由与证据链"

    def __init__(self) -> None:
        self.tool = ScreenerTool()

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        data = (context.get("numbers") or {}).get("screener")
        if data is None:
            return []
        gaps = context.setdefault("gaps", [])
        try:
            return self.tool.run(data, as_of=context.get("as_of"), gaps=gaps)
        except ValueError as exc:
            gaps.append(f"选股技能：输入不合法，已跳过（{exc}）")
            return []


__all__ = ["StockScreenerSkill"]
