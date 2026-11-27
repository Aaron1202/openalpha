"""同一指标多值分歧检测。

只比较带结构化数值（Evidence.value）且时点区间一致的证据。数值差异超过
容差时输出结构化 Conflict，由报告显式展示，绝不静默挑选其中一条。
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable

from ..models import Evidence

REL_TOL = 1e-6
ABS_TOL = 1e-9


@dataclass(frozen=True)
class Observation:
    evidence_id: str
    source: str
    value: float
    unit: str | None
    quality: str

    def to_dict(self) -> dict[str, object]:
        return {
            "evidence_id": self.evidence_id,
            "source": self.source,
            "value": self.value,
            "unit": self.unit,
            "quality": self.quality,
        }


@dataclass(frozen=True)
class Conflict:
    metric: str
    as_of: str
    observations: tuple[Observation, ...]

    @property
    def note(self) -> str:
        values = "、".join(
            f"{item.value:g}{item.unit or ''}（{item.source}）"
            for item in self.observations
        )
        return f"{self.metric} 在 {self.as_of} 存在多值分歧：{values}"

    def to_dict(self) -> dict[str, object]:
        return {
            "metric": self.metric,
            "as_of": self.as_of,
            "note": self.note,
            "observations": [item.to_dict() for item in self.observations],
        }


def detect_conflicts(
    evidence: Iterable[Evidence],
    *,
    rel_tol: float = REL_TOL,
    abs_tol: float = ABS_TOL,
) -> list[Conflict]:
    """按「指标 + 时点区间」分组，返回存在显著数值分歧的组。"""
    groups: dict[tuple[str, str, str], list[Evidence]] = defaultdict(list)
    for item in evidence:
        if item.metric is None or item.value is None or item.as_of_detail is None:
            continue
        detail = item.as_of_detail
        key = (item.metric, detail.start.isoformat(), detail.end.isoformat())
        groups[key].append(item)

    conflicts: list[Conflict] = []
    for (metric, _, _), items in sorted(groups.items()):
        if len(items) < 2:
            continue
        baseline = items[0].value
        if all(
            math.isclose(item.value, baseline, rel_tol=rel_tol, abs_tol=abs_tol)
            for item in items[1:]
        ):
            continue
        conflicts.append(
            Conflict(
                metric=metric,
                as_of=items[0].as_of_detail.label,  # type: ignore[union-attr]
                observations=tuple(
                    Observation(
                        evidence_id=item.id,
                        source=item.source,
                        value=item.value,  # type: ignore[arg-type]
                        unit=item.unit,
                        quality=item.quality,
                    )
                    for item in items
                ),
            )
        )
    return conflicts
