"""发布前质量审计：拦截无来源、无时点、未核实和操作类表述。"""

from __future__ import annotations

import re

from ..models import Report

ADVICE_PATTERN = re.compile(r"买入|卖出|加仓|减仓|目标价|仓位|建议持有|逢低|止盈|止损")
NUMBER_PATTERN = re.compile(r"\d")


def audit(report: Report) -> list[str]:
    flags: list[str] = []
    for finding in report.findings:
        if NUMBER_PATTERN.search(finding.statement) and not finding.evidence:
            flags.append(f"结论含数字但无证据：{finding.statement[:60]}")
        for item in finding.evidence:
            if not item.as_of:
                flags.append(f"证据缺少数据时点：{item.source}")
            if item.quality == "unverified":
                flags.append(f"证据来自未核实输入：{item.source}")
    if any(ADVICE_PATTERN.search(f.statement) for f in report.findings):
        flags.append("报告包含操作类表述，已强制附加免责声明")
    # 保序去重
    return list(dict.fromkeys(flags))
