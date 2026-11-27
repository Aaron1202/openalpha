"""回测过拟合审计技能：只依据调用方提供的回测结果做确定性检查。

不运行回测、不推测收益，也不把审计意见写成数据事实。
"""

from __future__ import annotations

from typing import Any

from ..models import Evidence
from .base import Skill

BACKTEST_SOURCE = "调用方提供的回测结果（本地过拟合审计，非外部数据源）"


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


class BacktestOverfitSkill:
    """检查样本外衰减、多重检验、样本长度与参数敏感性。"""

    name = "backtest_overfit"
    description = "回测过拟合审计：样本内外衰减、试验次数、样本长度与参数敏感性"

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        data = (context.get("numbers") or {}).get("backtest")
        if data is None:
            return []
        gaps: list[str] = context.setdefault("gaps", [])
        if not isinstance(data, dict):
            gaps.append("回测审计技能：backtest 输入必须是对象，已跳过")
            return []
        as_of = context.get("as_of")
        out: list[Evidence] = []

        def add(note: str) -> None:
            out.append(
                Evidence(
                    statement=note,
                    source=BACKTEST_SOURCE,
                    as_of=as_of,
                    metric="overfit_risk",
                    quality="unverified",
                )
            )

        in_sample = data.get("in_sample") or {}
        out_sample = data.get("out_of_sample") or {}
        for name, block in (("in_sample", in_sample), ("out_of_sample", out_sample)):
            if not isinstance(block, dict):
                gaps.append(f"回测审计技能：{name} 必须是对象，已跳过该部分")
                if name == "in_sample":
                    in_sample = {}
                else:
                    out_sample = {}

        trials = data.get("trials")
        if trials is not None:
            try:
                count = int(_number(trials, "trials"))
                if count < 0:
                    raise ValueError("trials 不能为负")
                if count >= 20 and not out_sample:
                    add(
                        f"进行了 {count} 次参数试验但未提供样本外结果，"
                        "存在多重检验与选择偏差风险"
                    )
            except ValueError as exc:
                gaps.append(f"回测审计技能：trials 跳过（{exc}）")

        for metric, label in (("sharpe", "夏普比率"), ("return", "收益率")):
            if metric not in in_sample or metric not in out_sample:
                continue
            try:
                inside = _number(in_sample[metric], f"in_sample.{metric}")
                outside = _number(out_sample[metric], f"out_of_sample.{metric}")
            except ValueError as exc:
                gaps.append(f"回测审计技能：{metric} 对比跳过（{exc}）")
                continue
            if inside > 0:
                decay = 1 - outside / inside
                if decay >= 0.5:
                    add(
                        f"样本外{label}较样本内衰减 {decay * 100:.1f}%"
                        f"（样本内 {inside:g}，样本外 {outside:g}），存在过拟合风险"
                    )

        observations = data.get("observations")
        if observations is not None:
            try:
                size = int(_number(observations, "observations"))
                if size < 0:
                    raise ValueError("observations 不能为负")
                if size < 60:
                    add(f"回测样本仅 {size} 个观测，统计结论的稳定性不足")
            except ValueError as exc:
                gaps.append(f"回测审计技能：observations 跳过（{exc}）")

        grid = data.get("param_results")
        if grid is not None:
            if not isinstance(grid, (list, tuple)) or len(grid) < 2:
                gaps.append("回测审计技能：param_results 需要至少两个结果，已跳过")
            else:
                try:
                    values = [
                        _number(item, f"param_results[{index}]")
                        for index, item in enumerate(grid)
                    ]
                except ValueError as exc:
                    gaps.append(f"回测审计技能：参数结果跳过（{exc}）")
                else:
                    mean = sum(values) / len(values)
                    spread = max(values) - min(values)
                    if mean > 0 and spread / mean > 0.5:
                        add(
                            f"相邻参数结果极差 {spread:.4g} 相对均值 {mean:.4g} 偏大，"
                            "结果对参数选择敏感"
                        )
        return out


__all__ = ["BacktestOverfitSkill"]
