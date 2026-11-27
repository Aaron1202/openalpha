"""报告渲染：结论、引用、数据缺口、质量审计与免责声明一体化输出。"""

from __future__ import annotations

import json

from ..models import Report


def render_markdown(report: Report) -> str:
    lines = [
        f"# 投研报告：{report.question}",
        "",
        f"> 生成时间（UTC）：{report.generated_at}",
        "",
        "## 结论与证据",
    ]
    if report.findings:
        for idx, finding in enumerate(report.findings, start=1):
            lines.append(f"{idx}. {finding.statement}")
            for item in finding.evidence:
                lines.append(f"   - 来源：{item.citation}")
            if finding.caveat:
                lines.append(f"   - 注意：{finding.caveat}")
    else:
        lines.append("_无可用结论。_")

    lines.extend(["", "## 证据分歧"])
    if report.conflicts:
        lines.extend(f"- {conflict.get('note', '')}" for conflict in report.conflicts)
    else:
        lines.append("- 无")

    lines.extend(["", "## 数据缺口"])
    if report.gaps:
        lines.extend(f"- {gap}" for gap in report.gaps)
    else:
        lines.append("- 无")

    lines.extend(["", "## 质量审计"])
    if report.flags:
        lines.extend(f"- ⚠️ {flag}" for flag in report.flags)
    else:
        lines.append("- 未发现问题")

    lines.extend(["", "## 免责声明", "", report.disclaimer, ""])
    return "\n".join(lines)


def render_json(report: Report) -> str:
    """输出机器可读的证据链；字段与 Markdown 报告一致。"""
    return json.dumps(report.to_dict(), ensure_ascii=False, indent=2)
