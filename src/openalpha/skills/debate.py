"""多角色辩论技能：看多/看空论点必须引用已登记证据 ID。

技能不自行生成行情判断。默认模式只把已有证据按质量与风险属性整理成两方论点；
调用方也可提供自定义论点，但必须引用存在的 Evidence ID，否则整条论点丢弃。
"""

from __future__ import annotations

from typing import Any

from ..models import Evidence, QUALITY_LABEL
from .base import Skill

DEBATE_SOURCE = "辩论技能（由已登记证据派生，非独立数据源）"
MAX_POINTS_PER_SIDE = 5


def _fallback_as_of(references: list[Evidence], as_of: Any) -> str | None:
    for item in references:
        if item.as_of:
            return item.as_of
    return as_of if isinstance(as_of, str) else None


def _build_point(
    side: str,
    statement: str,
    references: list[Evidence],
    as_of: Any,
) -> Evidence:
    ids = ", ".join(item.id for item in references)
    prefix = "看多论点" if side == "bull" else "看空/风险论点"
    return Evidence(
        statement=f"[{prefix}] {statement}（依据证据 {ids}）",
        source=DEBATE_SOURCE,
        as_of=_fallback_as_of(references, as_of),
        metric="debate_point",
        quality="unverified",
    )


class DebateSkill:
    """把证据整理成正反两方论点，任何论点都不得脱离证据存在。"""

    name = "debate"
    description = "多角色辩论：看多/看空论点，逐条引用证据 ID"

    def run(self, context: dict[str, Any]) -> list[Evidence]:
        evidence: list[Evidence] = list(context.get("evidence") or [])
        gaps: list[str] = context.setdefault("gaps", [])
        as_of = context.get("as_of")
        by_id = {item.id: item for item in evidence}
        out: list[Evidence] = []

        custom = (context.get("numbers") or {}).get("debate") or context.get("debate")
        if custom is not None:
            if not isinstance(custom, dict):
                gaps.append("辩论技能：debate 输入必须是对象，已跳过")
                return out
            for side in ("bull", "bear"):
                for index, point in enumerate(custom.get(side) or [], start=1):
                    if not isinstance(point, dict) or not str(
                        point.get("statement", "")
                    ).strip():
                        gaps.append(f"辩论技能：{side} 第 {index} 条论点缺少正文，已跳过")
                        continue
                    ids = point.get("evidence_ids") or []
                    references = [by_id.get(str(item_id)) for item_id in ids]
                    invalid = [
                        str(item_id)
                        for item_id, ref in zip(ids, references)
                        if ref is None
                    ]
                    if invalid:
                        gaps.append(
                            f"辩论技能：{side} 第 {index} 条论点引用了未登记证据"
                            f" {invalid}，已跳过"
                        )
                        continue
                    if not references:
                        gaps.append(
                            f"辩论技能：{side} 第 {index} 条论点未引用证据，已跳过"
                        )
                        continue
                    out.append(
                        _build_point(
                            side,
                            str(point["statement"]).strip(),
                            [item for item in references if item is not None],
                            as_of,
                        )
                    )
            return out

        # 默认模式：一手证据进入看多方；质量或时点有瑕疵的证据进入风险方
        bull = [item for item in evidence if item.quality == "primary"]
        bear = [
            item
            for item in evidence
            if item.quality != "primary" or item.as_of_error
        ]
        for item in bull[:MAX_POINTS_PER_SIDE]:
            out.append(
                _build_point("bull", f"存在一手证据：{item.statement}", [item], as_of)
            )
        for item in bear[:MAX_POINTS_PER_SIDE]:
            reason = (
                "时点无法结构化"
                if item.as_of_error
                else f"来源等级为{QUALITY_LABEL[item.quality]}"
            )
            out.append(
                _build_point("bear", f"{reason}，需谨慎对待：{item.statement}", [item], as_of)
            )
        return out


__all__ = ["DebateSkill"]
