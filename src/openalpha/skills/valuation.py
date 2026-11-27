"""估值框架技能：DCF 可复核计算与常用估值指标的输入模板校验。

本技能不访问行情接口。所有数字都来自调用方输入，并显式标记为未核实；
输入不完整时只写入数据缺口，不产出占位估值。
"""

from __future__ import annotations

from typing import Any

from ..models import Evidence
from .base import Skill

DCF_SOURCE = "调用方提供的现金流输入（本地 DCF 计算，非外部数据源）"
TEMPLATE_SOURCE = "调用方提供的估值输入（本地模板校验，非外部数据源）"

REQUIRED_INPUTS: dict[str, tuple[str, ...]] = {
    "pe": ("price", "eps"),
    "pb": ("price", "bvps"),
    "cagr": ("start", "end", "years"),
}
SUPPORTED = set(REQUIRED_INPUTS) | {"peg"}


def _number(value: Any, field: str) -> float:
    if value is None:
        raise ValueError(f"缺少 {field}")
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须为数字，不接受布尔值")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 必须为数字") from exc
    if result != result or result in (float("inf"), float("-inf")):
        raise ValueError(f"{field} 必须为有限数")
    return result


def _missing_fields(metric: str, values: dict[str, Any]) -> list[str]:
    if metric in REQUIRED_INPUTS:
        return [key for key in REQUIRED_INPUTS[metric] if key not in values]
    if metric == "peg":
        missing: list[str] = []
        if "growth_pct" not in values:
            missing.append("growth_pct")
        if "pe" not in values and not {"price", "eps"} <= values.keys():
            missing.append("pe 或 price+eps")
        return missing
    return []


def _compute_dcf(values: dict[str, Any]) -> tuple[float, list[float], float, float | None]:
    raw = values.get("cashflows")
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError("dcf 需要非空 cashflows 列表")
    cashflows = [_number(item, f"cashflows[{index}]") for index, item in enumerate(raw)]
    rate = _number(values.get("discount_rate"), "discount_rate")
    if rate <= -1:
        raise ValueError("discount_rate 必须大于 -1")
    terminal_raw = values.get("terminal_value")
    terminal = None if terminal_raw is None else _number(terminal_raw, "terminal_value")
    npv = sum(
        cashflow / (1 + rate) ** period
        for period, cashflow in enumerate(cashflows, start=1)
    )
    if terminal is not None:
        npv += terminal / (1 + rate) ** len(cashflows)
    return npv, cashflows, rate, terminal


class ValuationSkill:
    """按统一模板复核估值输入，并对 DCF 做确定性折现计算。"""

    name = "valuation"
    description = "估值框架：DCF 折现计算，PE/PB/PEG/CAGR 可复核输入模板"

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        numbers = context.get("numbers") or {}
        gaps: list[str] = context.setdefault("gaps", [])
        as_of = context.get("as_of")
        out: list[Evidence] = []

        dcf = numbers.get("dcf")
        if dcf is not None:
            if not isinstance(dcf, dict):
                gaps.append("估值技能：dcf 输入必须是对象，已跳过")
            else:
                try:
                    npv, cashflows, rate, terminal = _compute_dcf(dcf)
                    terminal_text = "无" if terminal is None else f"{terminal:g}"
                    out.append(
                        Evidence(
                            statement=(
                                f"按调用方输入计算，DCF 估值 = {npv:.4f}"
                                f"（现金流 {[round(item, 4) for item in cashflows]}，"
                                f"折现率 {rate:.4f}，终值 {terminal_text}）"
                            ),
                            source=DCF_SOURCE,
                            as_of=as_of,
                            metric="dcf_value",
                            quality="unverified",
                            value=round(npv, 6),
                            unit="元",
                        )
                    )
                except ValueError as exc:
                    gaps.append(f"估值技能：dcf 无法计算（{exc}）")

        for metric, values in numbers.items():
            if metric not in SUPPORTED:
                continue
            if not isinstance(values, dict):
                gaps.append(f"估值技能：{metric} 输入必须是对象，已跳过")
                continue
            missing = _missing_fields(metric, values)
            if missing:
                gaps.append(
                    f"估值技能：{metric} 缺少必需输入 {', '.join(missing)}，未生成估值"
                )
                continue
            try:
                readable = ", ".join(f"{key}={value}" for key, value in values.items())
                for key, value in values.items():
                    _number(value, f"{metric}.{key}")
            except ValueError as exc:
                gaps.append(f"估值技能：{metric} 输入复核失败（{exc}）")
                continue
            out.append(
                Evidence(
                    statement=(
                        f"估值输入复核：{metric.upper()} 使用 {readable}；"
                        "口径为调用方输入，需对照财报原文核实"
                    ),
                    source=TEMPLATE_SOURCE,
                    as_of=as_of,
                    metric="valuation_inputs",
                    quality="unverified",
                )
            )
        return out


__all__ = ["ValuationSkill"]
