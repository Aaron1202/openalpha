"""本地计算工具：只使用调用方显式提供的输入，不内置任何市场数据。"""

from __future__ import annotations

import math
from typing import Any

from ..models import Evidence

# 这些字段是内置技能的输入段，不是估值指标，计算器不应尝试计算
NON_METRIC_SECTIONS = frozenset(
    {"dcf", "financials", "backtest", "debate", "quant", "trader", "screener"}
)

METRIC_LABEL = {
    "pe": "市盈率 PE",
    "pb": "市净率 PB",
    "peg": "PEG",
    "cagr": "复合年增长率 CAGR",
    "margin": "利润率",
    "growth": "同比/环比增速",
    "roe": "净资产收益率 ROE",
}


def _required(v: dict[str, float], key: str, metric: str, *, nonzero: bool = False) -> float:
    """取必需输入；缺失或非有限值一律报错，绝不回退成 0。"""
    if key not in v:
        raise ValueError(f"{metric} 缺少必需输入: {key}")
    value = v[key]
    if not math.isfinite(value):
        raise ValueError(f"{metric} 的 {key} 必须是有限数")
    if nonzero and value == 0:
        raise ValueError(f"{metric} 的 {key} 不能为零")
    return value


def _compute(metric: str, values: dict[str, float]) -> tuple[float, str]:
    """返回 (数值, 单位)，输入不合法时抛 ValueError。"""
    try:
        v = {k: float(x) for k, x in values.items()}
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{metric} 的输入必须为数字: {values}") from exc

    if metric in {"pe", "pb"}:
        denominator_key = "eps" if metric == "pe" else "bvps"
        price = _required(v, "price", metric)
        denominator = _required(v, denominator_key, metric, nonzero=True)
        return price / denominator, "×"
    if metric == "peg":
        growth = _required(v, "growth_pct", metric, nonzero=True)
        if "pe" in v:
            pe = _required(v, "pe", metric)
        else:
            price = _required(v, "price", metric)
            eps = _required(v, "eps", metric, nonzero=True)
            pe = price / eps
        return pe / growth, ""
    if metric == "cagr":
        start = _required(v, "start", metric)
        end = _required(v, "end", metric)
        years = _required(v, "years", metric)
        if start <= 0 or end <= 0 or years <= 0:
            raise ValueError("cagr 的 start / end / years 必须为正数")
        return (end / start) ** (1 / years) - 1, "%"
    if metric == "margin":
        profit = _required(v, "profit", metric)
        revenue = _required(v, "revenue", metric, nonzero=True)
        return profit / revenue, "%"
    if metric == "growth":
        current = _required(v, "current", metric)
        previous = _required(v, "previous", metric, nonzero=True)
        return current / previous - 1, "%"
    if metric == "roe":
        net_profit = _required(v, "net_profit", metric)
        equity = _required(v, "equity", metric, nonzero=True)
        return net_profit / equity, "%"
    raise ValueError(f"不支持的指标: {metric}；支持: {', '.join(METRIC_LABEL)}")


class CalculatorTool:
    name = "calculator"
    description = "按调用方提供的数字计算估值/增长/盈利指标，不访问外部数据。"

    def run(
        self, *, metrics: dict[str, dict[str, Any]], as_of: str | None = None
    ) -> list[Evidence]:
        evidence: list[Evidence] = []
        for metric, values in metrics.items():
            if metric in NON_METRIC_SECTIONS:
                continue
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
                    value=value * 100 if unit == "%" else value,
                    unit=unit,
                )
            )
        return evidence
