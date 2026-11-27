"""内置分析技能集合。所有技能只输出带来源与时点的证据。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .backtest import BacktestOverfitSkill
from .base import Skill
from .debate import DebateSkill
from .financials import FinancialStatementSkill
from .quant import QuantitativeSkill
from .screener import StockScreenerSkill
from .trading import TraderPlaybookSkill
from .valuation import ValuationSkill

if TYPE_CHECKING:
    from ..registry import Registry

BUILTIN_SKILLS = (
    ValuationSkill,
    FinancialStatementSkill,
    DebateSkill,
    BacktestOverfitSkill,
    QuantitativeSkill,
    TraderPlaybookSkill,
    StockScreenerSkill,
)


def builtin_skills() -> list[Skill]:
    """创建全部内置技能的实例。"""
    return [skill_class() for skill_class in BUILTIN_SKILLS]


def register_builtin_skills(
    registry: "Registry", names: set[str] | None = None
) -> "Registry":
    """把内置技能注册到注册表；names 为 None 时注册全部。"""
    for skill in builtin_skills():
        if names is None or skill.name in names:
            registry.register_skill(skill)
    return registry


__all__ = [
    "BUILTIN_SKILLS",
    "BacktestOverfitSkill",
    "DebateSkill",
    "FinancialStatementSkill",
    "QuantitativeSkill",
    "StockScreenerSkill",
    "TraderPlaybookSkill",
    "Skill",
    "ValuationSkill",
    "builtin_skills",
    "register_builtin_skills",
]
