"""交易员规则工具：把 trading.py 的结构化结果转为可审计的 Evidence。"""

from __future__ import annotations

from typing import Any

from .. import trading
from ..models import Evidence

SOURCE = "交易员规则引擎（调用方输入，本地计算，非外部数据源）"


class TradingTool:
    name = "trading"
    description = "资深交易员规则：交易计划、仓位、止损、持仓体检、压力测试、监控规则、复盘"

    def run(
        self,
        config: dict[str, Any] | list[dict[str, Any]],
        *,
        as_of: str | None = None,
        gaps: list[str] | None = None,
    ) -> list[Evidence]:
        if not isinstance(config, (dict, list)):
            raise ValueError("trader 配置必须是对象或对象数组")
        requests = config if isinstance(config, list) else [config]
        evidence: list[Evidence] = []
        target_gaps = gaps if gaps is not None else []
        for index, request in enumerate(requests):
            prefix = f"trader[{index}]" if isinstance(config, list) else "trader"
            if not isinstance(request, dict):
                target_gaps.append(f"{prefix} 必须是对象，已跳过")
                continue
            capability = str(request.get("capability") or "").strip()
            inner = request.get("config")
            if inner is None:
                inner = {key: value for key, value in request.items() if key != "capability"}
            if not isinstance(inner, dict):
                target_gaps.append(f"{prefix}.config 必须是对象，已跳过")
                continue
            try:
                outcome = trading.run(capability, inner)
            except ValueError as exc:
                target_gaps.append(f"{prefix}：{exc}，已跳过")
                continue
            target_gaps.extend(f"{prefix}：{gap}" for gap in outcome.gaps)
            for item in outcome.items:
                numeric = item.value if isinstance(item.value, (int, float)) and not isinstance(item.value, bool) else None
                statement = f"{item.label}：{item.value}"
                if item.detail:
                    statement += f"（{item.detail}）"
                evidence.append(
                    Evidence(
                        statement=statement,
                        source=SOURCE,
                        as_of=as_of,
                        metric=f"{prefix}.{capability}.{item.key}",
                        quality="unverified",
                        value=float(numeric) if numeric is not None else None,
                    )
                )
        return evidence


__all__ = ["TradingTool"]
