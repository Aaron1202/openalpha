"""本地计算工具：只使用调用方显式提供的输入，不内置任何市场数据。"""

from __future__ import annotations

import math
from typing import Any

from ..models import Evidence

METRIC_LABEL = {
    "pe": "市盈率 PE",
    "pb": "市净率 PB",
    "peg": "PEG",
    "cagr": "复合年增长率 CAGR",
    "margin": "利润率",
    "growth": "同比/环比增速",
    "roe": "净资产收益率 ROE",
}


def _compute(metric: str, values: dict[str, float]) -> tuple[float, str]:
    """返回 (数值, 单位)，输入不合法时抛 ValueError。"""
    try:
        v = {k: float(x) for k, x in values.items()}
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{metric} 的输入必须为数字: {values}") from exc

    if metric in {"pe", "pb"}:
        denominator = v.get("eps") if metric == "pe" else v.get("bvps")
        if denominator is None or denominator == 0:
            raise ValueError(f"{metric} 需要非零的 eps/bvps 输入")
        return v["price"] / denominator, "×"
    if metric == "peg":
        growth = v.get("growth_pct")
        if growth is None or growth == 0:
            raise ValueError("peg 需要非零的 growth_pct 输入（百分数数值，如 20 表示 20%）")
        pe = v.get("pe", v.get("price", 0) / v.get("eps", 1))
        return pe / growth, ""
    if metric == "cagr":
        start, years = v.get("start"), v.get("years")
        if start is None or start <= 0 or years is None or years <= 0:
            raise ValueError("cagr 需要正的 start 和 years 输入")
        return (v["end"] / start) ** (1 / years) - 1, "%"
    if metric == "margin":
        revenue = v.get("revenue")
        if revenue is None or revenue == 0:
            raise ValueError("margin 需要非零的 revenue 输入")
        return v["profit"] / revenue, "%"
    if metric == "growth":
        previous = v.get("previous")
        if previous is None or previous == 0:
            raise ValueError("growth 需要非零的 previous 输入")
        return v["current"] / previous - 1, "%"
    if metric == "roe":
        equity = v.get("equity")
        if equity is None or equity == 0:
            raise ValueError("roe 需要非零的 equity 输入")
        return v["net_profit"] / equity, "%"
    raise ValueError(f"不支持的指标: {metric}；支持: {', '.join(METRIC_LABEL)}")


class CalculatorTool:
    name = "calculator"
    description = "按调用方提供的数字计算估值/增长/盈利指标，不访问外部数据。"

    def run(
        self, *, metrics: dict[str, dict[str, Any]], as_of: str | None = None
    ) -> list[Evidence]:
        evidence: list[Evidence] = []
        for metric, values in metrics.items():
            value, unit = _compute(metric, values)
            if not math.isfinite(value):
                raise ValueError(f"{metric} 计算结果非有限数，请检查输入")
            display = f"{value * 100:.2f}%" if unit == "%" else f"{value:.2f}{unit}"
            inputs = ", ".join(f"{k}={v}" for k, v in values.items())
            label = METRIC_LABEL.get(metric, metric)
            evidence.append(
                Evidence(
                    statement=f"按调用方提供的输入计算，{label} = {display}（输入：{inputs}）",
                    source="调用方提供的输入（本地计算，非外部数据源）",
                    as_of=as_of,
                    metric=metric,
                    quality="unverified",
                )
            )
        return evidence
