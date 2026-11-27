"""核心数据结构。所有进入报告的数值都必须封装为 Evidence。"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .asof import AsOf, try_parse_as_of

DISCLAIMER = (
    "**免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。"
    "市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标"
    "独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。"
)

SOURCE_QUALITY = ("primary", "secondary", "unverified")
QUALITY_LABEL = {
    "primary": "一手来源",
    "secondary": "非一手来源/需核实原文",
    "unverified": "未核实",
}


@dataclass(frozen=True)
class Evidence:
    """一条可追溯的证据。source 与 as_of 缺失时不允许静默进入报告。"""

    statement: str
    source: str
    as_of: str | None = None
    metric: str | None = None
    quality: str = "unverified"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    value: float | None = None
    unit: str | None = None
    as_of_detail: AsOf | None = field(default=None, init=False, compare=False)
    as_of_error: str | None = field(default=None, init=False, compare=False)

    def __post_init__(self) -> None:
        if not self.statement.strip():
            raise ValueError("Evidence.statement 不能为空")
        if not self.source.strip():
            raise ValueError("Evidence.source 不能为空：禁止无来源数据进入报告")
        if self.quality not in SOURCE_QUALITY:
            raise ValueError(f"未知来源质量等级: {self.quality}")
        if self.value is not None and not math.isfinite(self.value):
            raise ValueError("Evidence.value 必须是有限数")
        detail, error = try_parse_as_of(self.as_of)
        object.__setattr__(self, "as_of_detail", detail)
        object.__setattr__(self, "as_of_error", error)

    @property
    def citation(self) -> str:
        as_of = self.as_of or "时点缺失"
        return f"{self.source}（{as_of}，{QUALITY_LABEL[self.quality]}）"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "statement": self.statement,
            "source": self.source,
            "as_of": self.as_of,
            "as_of_structured": (
                self.as_of_detail.to_dict() if self.as_of_detail is not None else None
            ),
            "as_of_error": self.as_of_error,
            "metric": self.metric,
            "value": self.value,
            "unit": self.unit,
            "quality": self.quality,
            "citation": self.citation,
        }


@dataclass
class Finding:
    """一个结论，必须由若干证据支撑。"""

    statement: str
    evidence: list[Evidence] = field(default_factory=list)
    caveat: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "statement": self.statement,
            "evidence": [item.to_dict() for item in self.evidence],
            "caveat": self.caveat,
        }


@dataclass
class Report:
    question: str
    findings: list[Finding] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    generated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    disclaimer: str = DISCLAIMER
    conflicts: list[dict[str, object]] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": "openalpha.report/v1",
            "question": self.question,
            "generated_at": self.generated_at,
            "findings": [finding.to_dict() for finding in self.findings],
            "conflicts": [dict(item) for item in self.conflicts],
            "gaps": list(self.gaps),
            "flags": list(self.flags),
            "disclaimer": self.disclaimer,
        }
