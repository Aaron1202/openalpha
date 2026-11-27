"""量化分析工具：把调用方提供的序列算成带来源与时点的证据。

不内置任何行情数据，不联网；所有指标来自 openalpha.quant 的确定性计算。
"""

from __future__ import annotations

from typing import Any

from ..models import Evidence
from ..quant import QuantResult, analyze

QUANT_SOURCE = "调用方提供的价格/收益序列（本地量化计算，非外部数据源）"


def render(result: QuantResult) -> str:
    if result.unit == "%":
        display = f"{result.value:.2f}%"
    else:
        display = f"{result.value:.4g}"
    detail = f"，{result.detail}" if result.detail else ""
    return f"按调用方提供的序列计算，{result.label} = {display}{detail}"


class QuantTool:
    name = "quant"
    description = "基于调用方提供的价格/收益序列计算收益、风险与技术指标，不访问外部数据。"

    def run(
        self,
        *,
        config: dict[str, Any] | None = None,
        as_of: str | None = None,
        gaps: list[str] | None = None,
    ) -> list[Evidence]:
        if not config:
            return []
        outcome = analyze(config)
        sink = gaps if gaps is not None else []
        sink.extend(f"量化计算：{error}" for error in outcome.errors)
        return [
            Evidence(
                statement=render(result),
                source=QUANT_SOURCE,
                as_of=as_of,
                metric=result.metric,
                quality="unverified",
                value=result.value,
                unit=result.unit,
            )
            for result in outcome.results
        ]


__all__ = ["QuantTool", "QUANT_SOURCE"]
