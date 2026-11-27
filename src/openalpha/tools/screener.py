"""三周期选股工具：把选股结果转为可审计、带溯源的 Evidence。

评分结论标记 unverified（本地规则计算）；观测值继承行情/基本面 provider 的
source / as_of / quality，保证每个数字都能追到出处。
"""

from __future__ import annotations

from typing import Any

from .. import screener
from ..models import Evidence

SOURCE = "选股规则引擎（本地规则计算，非外部数据源）"

STATUS_LABEL = {
    "pass": "入选观察",
    "watch": "观察",
    "insufficient_data": "数据不足",
}


class ScreenerTool:
    name = "screener"
    description = "三周期选股：超短线 / 短线 / 中长线规则评分、命中理由与证据链"

    def run(
        self,
        config: dict[str, Any],
        *,
        as_of: str | None = None,
        gaps: list[str] | None = None,
    ) -> list[Evidence]:
        if not isinstance(config, dict):
            raise ValueError("screener 配置必须是对象")
        outcome = screener.run_screen(
            config.get("horizon"),
            config.get("candidates"),
            top_n=config.get("top_n", 5),
            data_sources=config.get("data_sources"),
        )
        sink = gaps if gaps is not None else []
        sink.extend(f"选股引擎：{gap}" for gap in outcome.gaps)

        evidence: list[Evidence] = []
        seen: set[tuple[str, str, float, str, str]] = set()
        for candidate in outcome.candidates:
            if candidate.score is not None:
                reason = "；".join(candidate.reasons[:3]) or "无命中理由"
                evidence.append(
                    Evidence(
                        statement=(
                            f"{candidate.symbol} 在{outcome.label}周期（{outcome.holding_period}）"
                            f"规则评分 {candidate.score:.2f} 分，状态 {STATUS_LABEL[candidate.status]}，"
                            f"排名 {candidate.rank}；主要命中：{reason}。"
                            "该分数为规则化排序，不构成买入建议"
                        ),
                        source=SOURCE,
                        as_of=outcome.as_of or as_of,
                        metric=f"screener.{outcome.horizon}.{candidate.symbol}.score",
                        quality="unverified",
                        value=candidate.score,
                        unit="score",
                    )
                )
            observations = list(candidate.observations)
            for factor in candidate.factors:
                observations.extend(factor.observations)
            for observation in observations:
                key = (
                    candidate.symbol,
                    observation.metric,
                    observation.value,
                    observation.source,
                    observation.as_of,
                )
                if key in seen:
                    continue
                seen.add(key)
                evidence.append(
                    Evidence(
                        statement=(
                            f"{candidate.symbol} {observation.label} = "
                            f"{observation.value:g} {observation.unit}".rstrip()
                            + f"（{observation.source}，{observation.as_of}）"
                        ),
                        source=observation.source,
                        as_of=observation.as_of,
                        metric=(
                            f"screener.{outcome.horizon}.{candidate.symbol}.{observation.metric}"
                        ),
                        quality=observation.quality,
                        value=observation.value,
                        unit=observation.unit or None,
                    )
                )
        return evidence


__all__ = ["ScreenerTool", "SOURCE"]
