"""财报解读技能：同比/环比计算与财年口径核对。

只在调用方提供结构化财务数据时计算，绝不从文本里猜测数字。
"""

from __future__ import annotations

from typing import Any

from ..asof import try_parse_as_of
from ..fiscal import CN_FISCAL, FiscalCalendar
from ..models import Evidence
from .base import Skill

FINANCIAL_SOURCE = "调用方提供的财务数据（本地解读，非外部数据源）"
ALIGNMENT_SOURCE = "调用方提供的时点与财年配置（本地口径核对）"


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


class FinancialStatementSkill:
    """对已提供的财务科目计算同比/环比，并核对报告期与财年口径。"""

    name = "financial_statement"
    description = "财报解读：同比/环比计算、报告期与财年边界对齐核对"

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        numbers = context.get("numbers") or {}
        gaps: list[str] = context.setdefault("gaps", [])
        as_of = context.get("as_of")
        out: list[Evidence] = []

        rows = numbers.get("financials")
        if rows is not None and not isinstance(rows, dict):
            gaps.append("财报解读技能：financials 输入必须是对象，已跳过")
            rows = None

        for metric, values in (rows or {}).items():
            if not isinstance(values, dict):
                gaps.append(f"财报解读技能：{metric} 输入必须是对象，已跳过")
                continue
            if "current" not in values:
                gaps.append(f"财报解读技能：{metric} 缺少 current，未计算同比/环比")
                continue
            try:
                current = _number(values["current"], f"{metric}.current")
            except ValueError as exc:
                gaps.append(f"财报解读技能：{metric} 无法计算（{exc}）")
                continue
            for key, label, suffix in (
                ("previous", "同比", "yoy"),
                ("prior", "环比", "qoq"),
            ):
                if key not in values:
                    continue
                try:
                    base = _number(values[key], f"{metric}.{key}")
                except ValueError as exc:
                    gaps.append(f"财报解读技能：{metric} {label} 跳过（{exc}）")
                    continue
                if base == 0:
                    gaps.append(
                        f"财报解读技能：{metric} {label} 基期为 0，无法计算比率"
                    )
                    continue
                rate = current / base - 1
                out.append(
                    Evidence(
                        statement=(
                            f"{metric} {label} = {rate * 100:.2f}%"
                            f"（本期 {current:g}，基期 {base:g}）"
                        ),
                        source=FINANCIAL_SOURCE,
                        as_of=as_of,
                        metric=f"{metric}_{suffix}",
                        quality="unverified",
                        value=round(rate * 100, 4),
                        unit="%",
                    )
                )

        if as_of:
            detail, error = try_parse_as_of(as_of)
            if error:
                gaps.append(
                    f"财报解读技能：时点 {as_of} 无法结构化，跳过财年口径核对"
                )
            elif detail.precision in ("quarter", "half", "year"):
                fiscal: FiscalCalendar = context.get("fiscal_calendar") or CN_FISCAL
                aligned = fiscal.is_aligned(detail)
                matches = fiscal.label_matches(detail)
                if aligned and matches:
                    statement = f"时点 {as_of} 与 {fiscal.name} 的边界和标签口径一致"
                else:
                    reasons: list[str] = []
                    if not aligned:
                        reasons.append("区间端点不在财年边界")
                    if not matches:
                        reasons.append("标签口径与财年不一致")
                    statement = (
                        f"时点 {as_of} 与 {fiscal.name} 口径不符：{'；'.join(reasons)}"
                    )
                out.append(
                    Evidence(
                        statement=statement,
                        source=ALIGNMENT_SOURCE,
                        as_of=as_of,
                        metric="fiscal_alignment",
                        quality="unverified",
                    )
                )
        return out


__all__ = ["FinancialStatementSkill"]
