"""OpenAlpha Agent：收集证据 -> 综合结论 -> 质量审计 -> 生成报告。"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from .analysis import audit, detect_conflicts, synthesize
from .asof import try_parse_as_of
from .calendar import CN_CALENDAR, TradingCalendar
from .fiscal import CN_FISCAL, FiscalCalendar
from .models import Evidence, Report
from .providers.base import DataUnavailable, MarketDataProvider
from .providers.contract import validate_provider_quality
from .registry import Registry
from .tools import (
    CalculatorTool,
    LocalNotesTool,
    MarketDataTool,
    QuantTool,
    ScreenerTool,
    TradingTool,
)

Synthesizer = Callable[[str, list[Evidence], list[str]], tuple[list[Any], list[str]]]


def create_default_registry(
    provider: MarketDataProvider | None = None,
    notes_root: str = "data/notes",
) -> Registry:
    registry = Registry()
    registry.register_tool(LocalNotesTool(notes_root))
    registry.register_tool(CalculatorTool())
    registry.register_tool(MarketDataTool(provider))
    registry.register_tool(QuantTool())
    registry.register_tool(TradingTool())
    registry.register_tool(ScreenerTool())
    return registry


class ResearchAgent:
    """不依赖 LLM 的可运行 MVP；社区可注入自己的 synthesizer/skill。"""

    def __init__(
        self,
        registry: Registry | None = None,
        synthesizer: Synthesizer | None = None,
    ) -> None:
        self.registry = registry or create_default_registry()
        self.synthesizer = synthesizer or synthesize

    def run(
        self,
        question: str,
        *,
        numbers: dict[str, dict[str, Any]] | None = None,
        as_of: str | None = None,
        ticker: str | None = None,
        note_keywords: Sequence[str] | None = None,
        trading_calendar: TradingCalendar | None = None,
        fiscal_calendar: FiscalCalendar | None = None,
        strict_as_of: bool = False,
    ) -> Report:
        evidence: list[Evidence] = []
        gaps: list[str] = []

        _, as_of_error = try_parse_as_of(as_of)
        if as_of is not None and as_of_error:
            if strict_as_of:
                raise ValueError(f"输入时点无法结构化：{as_of_error}")
            gaps.append(f"输入时点 {as_of} 无法结构化：{as_of_error}")

        notes = self.registry.get_tool("local_notes")
        if notes is not None:
            evidence.extend(
                notes.run(keywords=list(note_keywords or [question]))
            )

        calculator = self.registry.get_tool("calculator")
        if numbers and calculator is not None:
            evidence.extend(calculator.run(metrics=numbers, as_of=as_of))
        elif numbers and calculator is None:
            gaps.append("未注册 calculator 工具，提供的数字未被计算")

        market = self.registry.get_tool("market_data")
        if ticker and market is not None:
            try:
                market_evidence = market.run(ticker=ticker)
                evidence.extend(market_evidence)
                gaps.extend(
                    validate_provider_quality(
                        getattr(market, "provider", None), market_evidence
                    )
                )
            except DataUnavailable as exc:
                gaps.append(f"{ticker}：{exc}")

        context = {
            "question": question,
            "evidence": evidence,
            "numbers": numbers or {},
            "ticker": ticker,
            "as_of": as_of,
            "gaps": [],
            "fiscal_calendar": fiscal_calendar or CN_FISCAL,
            "trading_calendar": trading_calendar or CN_CALENDAR,
        }
        for name, skill in self.registry.skills.items():
            try:
                evidence.extend(skill.run(context))
            except Exception as exc:  # 单个技能失败不应毁掉整份报告
                gaps.append(f"技能 {name} 执行失败：{exc}")
        gaps.extend(context.get("gaps") or [])

        conflicts = detect_conflicts(evidence)
        findings, synth_gaps = self.synthesizer(question, evidence, gaps)
        conflict_ids = {
            item.evidence_id
            for conflict in conflicts
            for item in conflict.observations
        }
        for finding in findings:
            if any(item.id in conflict_ids for item in finding.evidence):
                note = "该指标存在多值分歧，详见「证据分歧」章节"
                finding.caveat = (
                    f"{finding.caveat}；{note}" if finding.caveat else note
                )
        report = Report(
            question=question,
            findings=list(findings),
            gaps=list(synth_gaps),
            conflicts=[conflict.to_dict() for conflict in conflicts],
        )
        report.flags = audit(
            report,
            trading_calendar=trading_calendar,
            fiscal_calendar=fiscal_calendar,
        )
        return report
