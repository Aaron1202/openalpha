"""监控告警 → 交易计划草案 → 风控预演的编排层。

铁律：

- **告警不是买入信号**，只是"值得复核"的提醒；本层不根据行情跳变自动推断方向、价位或逻辑；
- 所有计划要素（entry / stop / target / 四项入场依据 / 市场环境 / 板块状态）必须由人提供；
- 默认只生成草案并可选做风控预演，**从不自动下单**。即使显式打开提交开关，
  仍需调用方传入券商闸门要求的确认短语，且只走调用方注入的 adapter。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from . import broker, trading
from .models import DISCLAIMER

WORKFLOW_DISCLAIMER = (
    "告警编排只做复核清单与预演，不把告警当作交易理由；"
    "方向、价位、止损与逻辑必须人工填写并承担决策责任。" + DISCLAIMER
)

# 告警类型 -> 复核意图；卖出/风险类告警不生成入场计划
EXIT_KINDS = frozenset({"cost_stop_loss", "cost_take_profit", "trailing_stop"})
OBSERVE_KINDS = frozenset(
    {"day_change", "volume_spike", "gap", "capital_flow", "ma_cross", "rsi", "macd", "kdj", "bollinger"}
)

REQUIRED_PLAN_FIELDS = (
    "entry",
    "stop",
    "target",
    "catalyst",
    "trend",
    "volume",
    "market_support",
    "sector_support",
    "stop_confirm",
    "on_invalidation",
)


@dataclass
class PlanDraft:
    alert_id: str
    symbol: str
    kind: str
    intent: str  # exit_review / observe / manual_review
    plan_config: dict[str, Any] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "symbol": self.symbol,
            "kind": self.kind,
            "intent": self.intent,
            "intent_label": {
                "exit_review": "退出/减仓复核",
                "observe": "观察候选（需人工确认）",
                "manual_review": "人工判断",
            }[self.intent],
            "plan_config": self.plan_config,
            "missing_fields": self.missing_fields,
            "gaps": self.gaps,
            "decision": "待人工确认" if self.missing_fields else "可提交复核",
        }


def alert_to_plan(alert: Any, *, plan: dict[str, Any] | None = None) -> PlanDraft:
    """把一条告警转成待人工确认的计划草案；缺的要素如实列出。"""
    if not isinstance(alert, dict):
        raise ValueError("alert 必须是对象")
    alert_id = str(alert.get("id") or alert.get("alert_id") or "").strip()
    symbol = str(alert.get("symbol") or "").strip().upper()
    kind = str(alert.get("kind") or "").strip().lower()
    if not symbol:
        raise ValueError("alert 缺少 symbol")
    if not kind:
        raise ValueError("alert 缺少 kind")

    if kind in EXIT_KINDS:
        intent = "exit_review"
    elif kind in OBSERVE_KINDS:
        intent = "observe"
    else:
        intent = "manual_review"

    supplied = dict(plan or {})
    supplied["symbol"] = symbol
    missing = [name for name in REQUIRED_PLAN_FIELDS if supplied.get(name) is None]
    gaps: list[str] = []
    if intent == "exit_review":
        gaps.append("该告警属于退出/减仓类：本引擎只支持多头入场计划，请人工执行退出纪律复核")
    if intent == "manual_review":
        gaps.append(f"告警类型 {kind} 没有预设映射，必须人工判断是否需要行动")
    if missing:
        gaps.append("计划要素缺失：" + "、".join(missing) + "；未补全前不得提交交易计划")

    return PlanDraft(
        alert_id=alert_id,
        symbol=symbol,
        kind=kind,
        intent=intent,
        plan_config=supplied,
        missing_fields=missing,
        gaps=gaps,
    )


def run_workflow(
    alerts: Any,
    *,
    guard: broker.TradeGuard | None = None,
    plans: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    preview_orders: dict[str, Any] | None = None,
    auto_submit: bool = False,
    confirm: str | None = None,
) -> dict[str, Any]:
    """批量编排告警：生成草案 → 可选登记计划/风控预演 → 默认不提交。

    ``plans`` 按 ``alert_id`` 索引人工填写的计划要素；``preview_orders`` 按
    ``alert_id`` 索引要预演的订单（symbol/side/quantity/price/stop_price 等）。
    """
    if not isinstance(alerts, (list, tuple)):
        raise ValueError("alerts 必须是数组")
    if not isinstance(auto_submit, bool):
        raise ValueError("auto_submit 必须是 true/false")

    cfg = dict(config or {})
    drafts: list[PlanDraft] = []
    previews: list[dict[str, Any]] = []
    submissions: list[dict[str, Any]] = []
    gaps: list[str] = []
    # 双闸门：显式开关 + 显式知情确认，缺一不可；且仍需 broker 自己的 confirm 短语
    effective_submit = bool(auto_submit and cfg.get("acknowledge_auto_submit"))
    if auto_submit and not effective_submit:
        gaps.append("auto_submit 已打开但未设置 acknowledge_auto_submit：本轮只预演、未提交订单")

    for index, alert in enumerate(alerts):
        alert_id = str((alert or {}).get("id") or (alert or {}).get("alert_id") or f"alert-{index}")
        provided = (plans or {}).get(alert_id)
        if provided is not None and not isinstance(provided, dict):
            raise ValueError(f"plans[{alert_id}] 必须是对象")
        try:
            draft = alert_to_plan(alert, plan=provided)
        except ValueError as exc:
            gaps.append(f"第 {index + 1} 条告警无法生成草案：{exc}")
            continue
        drafts.append(draft)
        if guard is None or draft.missing_fields or draft.intent == "exit_review":
            continue

        plan_id = f"alert-{draft.alert_id or index}"
        plan_payload = guard.register_plan(plan_id, draft.plan_config)
        decision = next((item for item in plan_payload["items"] if item["key"] == "decision"), None)
        if decision is not None and decision["value"] == "不执行或降仓":
            gaps.append(f"{draft.symbol} 计划判定不执行，已跳过预演")
            continue

        raw_order = (preview_orders or {}).get(alert_id)
        if not isinstance(raw_order, dict):
            gaps.append(f"{draft.symbol} 未提供订单参数，仅登记计划、未做风控预演")
            continue
        try:
            order = broker.OrderRequest(
                symbol=str(raw_order.get("symbol") or draft.symbol),
                side=str(raw_order.get("side") or "buy"),
                quantity=float(raw_order["quantity"]),
                order_type=str(raw_order.get("order_type") or "limit"),
                price=raw_order.get("price"),
                stop_price=raw_order.get("stop_price"),
                plan_id=plan_id,
                note=f"告警编排 {draft.kind}",
            )
        except (KeyError, ValueError, TypeError) as exc:
            gaps.append(f"{draft.symbol} 订单参数非法：{exc}")
            continue
        checked = guard.preview(order)
        previews.append(
            {
                "alert_id": alert_id,
                "symbol": draft.symbol,
                "approved": checked.approved,
                "blocks": checked.blocks,
                "gaps": checked.gaps,
            }
        )
        if effective_submit and checked.approved:
            # 只有显式打开开关且确认短语匹配才会走到 broker；默认永远不触发
            result = guard.submit(order, confirm=confirm)
            submissions.append(
                {
                    "alert_id": alert_id,
                    "status": result["result"]["status"],
                    "message": result["result"]["message"],
                }
            )
        elif effective_submit:
            gaps.append(f"{draft.symbol} 风控未通过，未提交任何订单")

    return {
        "schema_version": "openalpha.workflow/v1",
        "workflow_id": uuid.uuid4().hex[:12],
        "drafts": [item.to_dict() for item in drafts],
        "previews": previews,
        "submissions": submissions,
        "auto_submit": bool(auto_submit),
        "gaps": gaps,
        "disclaimer": WORKFLOW_DISCLAIMER,
    }


__all__ = [
    "EXIT_KINDS",
    "OBSERVE_KINDS",
    "REQUIRED_PLAN_FIELDS",
    "WORKFLOW_DISCLAIMER",
    "PlanDraft",
    "alert_to_plan",
    "run_workflow",
]
