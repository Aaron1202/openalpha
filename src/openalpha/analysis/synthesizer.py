"""默认综合器：把证据整理成结论。社区可替换为 LLM 驱动的实现。"""

from __future__ import annotations

from ..models import Evidence, Finding


def synthesize(
    question: str,
    evidence: list[Evidence],
    gaps: list[str] | None = None,
) -> tuple[list[Finding], list[str]]:
    """确定性综合：每条证据对应一条结论，不推断证据之外的事实。"""
    gaps = list(gaps or [])
    findings: list[Finding] = []
    seen: set[str] = set()
    for item in evidence:
        if item.statement in seen:
            continue
        seen.add(item.statement)
        findings.append(
            Finding(
                statement=item.statement,
                evidence=[item],
                caveat=(
                    "该证据来自非一手来源，需核实原文"
                    if item.quality == "secondary"
                    else None
                ),
            )
        )
    if not findings:
        gaps.append("当前数据源未覆盖该问题，未产出任何结论。请配置数据源或补充研究笔记。")
    return findings, gaps
