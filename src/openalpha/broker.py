"""券商下单适配层：默认纸面交易，真实券商客户端必须由调用方显式注入。

安全边界：
- 本模块不内置任何券商 API 协议、地址、密钥，也不联网；
- 默认 dry_run=True，任何下单请求先过交易引擎风控闸门；
- 即使关闭 dry_run，也只把订单转交给调用方注入的 broker 适配器；
- 真实券商适配器只有在调用方提供官方客户端且 allow_live=True 时才可提交；
- 全流程写审计台账，拒绝原因可见，绝不静默下单。
"""

from __future__ import annotations

import json
import math
import os
import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from . import trading

ORDER_SIDES = ("buy", "sell")
ORDER_TYPES = ("limit", "market")
CONFIRM_PHRASE = "CONFIRM-PAPER"
BROKER_DISCLAIMER = (
    "⚠️ 下单风险提示：本模块默认仅做纸面撮合与风控预演，不连接任何真实券商；"
    "真实交易适配器需由使用者自行注入持牌券商的官方客户端并承担全部合规与资金责任。"
    "所有订单均经风控闸门检查，但风控规则不能保证盈利或避免亏损。"
    "市场有风险，投资需谨慎，本工具不构成投资建议或交易邀约。"
)


def _number(value: Any, name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数")
    if minimum is not None and number < minimum:
        raise ValueError(f"{name} 不能小于 {minimum}")
    return number


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: str
    quantity: float
    order_type: str = "limit"
    price: float | None = None
    stop_price: float | None = None
    plan_id: str | None = None
    note: str = ""
    client_order_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def __post_init__(self) -> None:
        symbol = str(self.symbol or "").strip().upper()
        if not symbol:
            raise ValueError("symbol 不能为空")
        object.__setattr__(self, "symbol", symbol)
        if self.side not in ORDER_SIDES:
            raise ValueError(f"side 必须是 {', '.join(ORDER_SIDES)}")
        if self.order_type not in ORDER_TYPES:
            raise ValueError(f"order_type 必须是 {', '.join(ORDER_TYPES)}")
        quantity = _number(self.quantity, "quantity", minimum=0)
        if quantity <= 0:
            raise ValueError("quantity 必须大于 0")
        object.__setattr__(self, "quantity", quantity)
        price = None if self.price is None else _number(self.price, "price", minimum=0.01)
        if self.order_type == "limit" and price is None:
            raise ValueError("限价单必须提供 price")
        if price is not None and price <= 0:
            raise ValueError("price 必须大于 0")
        object.__setattr__(self, "price", price)
        if self.stop_price is not None:
            stop = _number(self.stop_price, "stop_price", minimum=0.01)
            object.__setattr__(self, "stop_price", stop)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "quantity": self.quantity,
            "order_type": self.order_type,
            "price": self.price,
            "stop_price": self.stop_price,
            "plan_id": self.plan_id,
            "note": self.note,
            "client_order_id": self.client_order_id,
        }


@dataclass(frozen=True)
class OrderResult:
    order_id: str
    client_order_id: str
    status: str  # dry_run / paper_filled / manual / rejected / submitted
    message: str
    broker: str
    filled_price: float | None = None
    filled_quantity: float | None = None
    submitted_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "client_order_id": self.client_order_id,
            "status": self.status,
            "message": self.message,
            "broker": self.broker,
            "filled_price": self.filled_price,
            "filled_quantity": self.filled_quantity,
            "submitted_at": self.submitted_at,
        }


class BrokerAdapter(Protocol):
    """券商适配器协议：place 只接受已通过风控的 OrderRequest。"""

    name: str
    supports_live: bool

    def place(self, order: OrderRequest, *, fill_price: float | None = None) -> OrderResult: ...

    def orders(self) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class GuardCheck:
    key: str
    label: str
    value: str | float | int | None
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "passed": self.passed,
            "detail": self.detail,
        }


@dataclass
class GuardDecision:
    approved: bool
    order: OrderRequest
    checks: list[GuardCheck] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    computed: dict[str, Any] = field(default_factory=dict)

    def add(self, key: str, label: str, passed: bool, value: Any, detail: str = "") -> None:
        self.checks.append(GuardCheck(key, label, value, passed, detail))
        if not passed:
            self.blocks.append(f"{label}：{detail}" if detail else label)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "openalpha.broker/v1",
            "approved": self.approved,
            "order": self.order.to_dict(),
            "checks": [check.to_dict() for check in self.checks],
            "blocks": list(self.blocks),
            "gaps": list(self.gaps),
            "computed": dict(self.computed),
            "disclaimer": BROKER_DISCLAIMER,
        }


@dataclass(frozen=True)
class LivePrice:
    """真实行情 provider 返回的最新价及其证据链；不含任何推测或占位值。"""

    symbol: str
    price: float
    source: str
    as_of: str | None
    quality: str
    statement: str
    provider: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "price": self.price,
            "source": self.source,
            "as_of": self.as_of,
            "quality": self.quality,
            "statement": self.statement,
            "provider": self.provider,
        }


class PriceProvider(Protocol):
    """行情取价协议：fetch 返回带 metric/value/source/as_of/quality 的证据列表。"""

    def fetch(self, ticker: str) -> list[Any]: ...


def resolve_live_price(provider: Any, symbol: str) -> LivePrice:
    """从注入的行情 provider 提取最新价；缺失或非正数一律报错，绝不回退占位价。

    broker 模块本身不联网、不内置任何行情地址：真实取数完全由调用方注入的
    provider 完成，这里只做证据解析与校验。
    """
    if provider is None:
        raise ValueError("未注入行情 provider，无法取得真实最新价")
    try:
        evidence = provider.fetch(symbol)
    except Exception as exc:  # provider 的 DataUnavailable / 网络异常统一收敛
        raise ValueError(f"真实行情取价失败（{symbol}）：{exc}") from exc
    if not evidence:
        raise ValueError(f"真实行情源未返回 {symbol} 的任何证据")
    for item in evidence:
        if getattr(item, "metric", None) != "last_price":
            continue
        raw = getattr(item, "value", None)
        if raw is None:
            raise ValueError(f"真实行情源返回的 {symbol} 最新价为空")
        price = _number(raw, "last_price", minimum=0.01)
        return LivePrice(
            symbol=symbol,
            price=price,
            source=str(getattr(item, "source", "未知行情源")),
            as_of=getattr(item, "as_of", None),
            quality=str(getattr(item, "quality", "unverified")),
            statement=str(getattr(item, "statement", "")),
            provider=str(getattr(provider, "name", type(provider).__name__)),
        )
    raise ValueError(f"真实行情源未返回 {symbol} 的 last_price 指标")


def with_live_price(order: OrderRequest, live: LivePrice) -> OrderRequest:
    """限价单未给价时用真实最新价填充；已给价则原样保留。"""
    if order.price is not None:
        return order
    return replace(order, price=live.price)


class _JsonlLedger:
    def __init__(self, path: str | Path | None) -> None:
        self.path = Path(path or ".openalpha/broker_audit.jsonl")
        self._lock = threading.Lock()

    def append(self, payload: dict[str, Any]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def list(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        result: list[dict[str, Any]] = []
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    item = json.loads(line)
                    if isinstance(item, dict):
                        result.append(item)
        except (OSError, json.JSONDecodeError):
            return result
        return result


class PaperBroker:
    """纸面撮合：按调用方给出的成交价记录，不联网、不改真实账户。"""

    name = "paper_broker"
    supports_live = False

    def __init__(self, ledger: str | Path | None = None) -> None:
        self.ledger = _JsonlLedger(ledger or os.getenv("OPENALPHA_PAPER_LEDGER"))

    def place(self, order: OrderRequest, *, fill_price: float | None = None) -> OrderResult:
        price = fill_price if fill_price is not None else order.price
        if price is None:
            return OrderResult(
                order_id=uuid.uuid4().hex[:12],
                client_order_id=order.client_order_id,
                status="rejected",
                message="市价单缺少成交价：纸面撮合不会猜测价格",
                broker=self.name,
            )
        if price <= 0:
            return OrderResult(
                order_id=uuid.uuid4().hex[:12],
                client_order_id=order.client_order_id,
                status="rejected",
                message="成交价必须大于 0",
                broker=self.name,
            )
        result = OrderResult(
            order_id=uuid.uuid4().hex[:12],
            client_order_id=order.client_order_id,
            status="paper_filled",
            message="纸面成交已记录；未连接任何真实券商",
            broker=self.name,
            filled_price=price,
            filled_quantity=order.quantity,
        )
        self.ledger.append({"event": "paper_fill", **result.to_dict(), "order": order.to_dict()})
        return result

    def orders(self) -> list[dict[str, Any]]:
        return self.ledger.list()


class ManualBroker:
    """人工执行清单：只生成待办，不发送订单。"""

    name = "manual_broker"
    supports_live = False

    def __init__(self, ledger: str | Path | None = None) -> None:
        self.ledger = _JsonlLedger(ledger or os.getenv("OPENALPHA_MANUAL_LEDGER"))

    def place(self, order: OrderRequest, *, fill_price: float | None = None) -> OrderResult:
        result = OrderResult(
            order_id=uuid.uuid4().hex[:12],
            client_order_id=order.client_order_id,
            status="manual",
            message="已生成人工下单清单，工具不会自动提交",
            broker=self.name,
            filled_price=None,
            filled_quantity=None,
        )
        self.ledger.append({"event": "manual_order", **result.to_dict(), "order": order.to_dict()})
        return result

    def orders(self) -> list[dict[str, Any]]:
        return self.ledger.list()


class LiveAdapter:
    """真实券商适配器骨架：只转发给调用方注入的官方客户端。

    这里不实现任何券商协议、不保存任何密钥。构造时 client 必须提供
    place_order(payload) 方法，且 allow_live=True；否则一律拒绝。
    """

    supports_live = True

    def __init__(
        self,
        client: Any | None = None,
        *,
        allow_live: bool = False,
        name: str = "external_broker",
        ledger: str | Path | None = None,
    ) -> None:
        self.client = client
        self.allow_live = allow_live
        self.name = name
        self.ledger = _JsonlLedger(ledger or os.getenv("OPENALPHA_LIVE_LEDGER"))

    def place(self, order: OrderRequest, *, fill_price: float | None = None) -> OrderResult:
        if not self.allow_live or self.client is None or not callable(
            getattr(self.client, "place_order", None)
        ):
            return OrderResult(
                order_id=uuid.uuid4().hex[:12],
                client_order_id=order.client_order_id,
                status="rejected",
                message="未注入可用的券商官方客户端或未开启 allow_live；不会发起真实下单",
                broker=self.name,
            )
        # 只传递结构化订单，不猜测券商字段映射，由调用方客户端自行转换
        payload = {**order.to_dict(), "fill_price": fill_price}
        try:
            response = self.client.place_order(payload)
        except Exception as exc:  # 券商异常不能吞掉，写入结果与审计
            result = OrderResult(
                order_id=uuid.uuid4().hex[:12],
                client_order_id=order.client_order_id,
                status="rejected",
                message=f"券商客户端返回异常：{type(exc).__name__}: {exc}",
                broker=self.name,
            )
        else:
            result = OrderResult(
                order_id=str(getattr(response, "order_id", None) or uuid.uuid4().hex[:12]),
                client_order_id=order.client_order_id,
                status="submitted",
                message=str(getattr(response, "message", "已提交至调用方提供的券商客户端")),
                broker=self.name,
                filled_price=getattr(response, "filled_price", None),
                filled_quantity=getattr(response, "filled_quantity", None),
            )
        self.ledger.append({"event": "live_submit", **result.to_dict(), "order": order.to_dict()})
        return result

    def orders(self) -> list[dict[str, Any]]:
        return self.ledger.list()


class TradeGuard:
    """下单风控闸门：所有订单先过交易计划与仓位纪律，再决定是否交给 broker。"""

    def __init__(
        self,
        broker: BrokerAdapter,
        config: dict[str, Any] | None = None,
        *,
        audit: str | Path | None = None,
        price_provider: PriceProvider | None = None,
    ) -> None:
        self.broker = broker
        self.config = dict(config or {})
        self.audit = _JsonlLedger(audit or os.getenv("OPENALPHA_BROKER_AUDIT"))
        self.plans: dict[str, dict[str, Any]] = {}
        self.dry_run = bool(self.config.get("dry_run", True))
        self.confirm_phrase = str(self.config.get("confirm_phrase") or CONFIRM_PHRASE)
        self.price_provider = price_provider
        self.use_live_price = bool(self.config.get("use_live_price", False))

    def live_price(self, symbol: str) -> LivePrice:
        """按订单标的取一次真实最新价；调用方可复用结果避免重复请求。"""
        return resolve_live_price(self.price_provider, symbol)

    def register_plan(self, plan_id: str, config: dict[str, Any]) -> dict[str, Any]:
        """用交易员规则引擎生成计划并登记；不执行其中任何价位判断。"""
        if not isinstance(config, dict):
            raise ValueError("交易计划配置必须是对象")
        outcome = trading.run("trade_plan", config)
        payload = outcome.to_dict()
        decision = next(
            (item for item in payload["items"] if item["key"] == "decision"), None
        )
        self.plans[str(plan_id)] = {
            "config": dict(config),
            "decision": decision["value"] if decision else None,
            "symbol": str(config.get("symbol") or "").upper(),
            "entry": _number(config.get("entry"), "entry", minimum=0.01),
            "stop": _number(config.get("stop"), "stop", minimum=0.01),
        }
        return payload

    def preview(
        self,
        order: OrderRequest,
        *,
        use_live_price: bool | None = None,
        live_price: LivePrice | None = None,
    ) -> GuardDecision:
        decision = GuardDecision(True, order)
        use_live = self.use_live_price if use_live_price is None else bool(use_live_price)
        live: LivePrice | None = None
        if use_live:
            try:
                live = live_price or self.live_price(order.symbol)
            except ValueError as exc:
                decision.add("live_price", "真实行情取价", False, None, str(exc))
                decision.gaps.append(f"真实行情取价失败：{exc}")
            else:
                if live.symbol != order.symbol:
                    raise ValueError("行情证据与订单标的不一致，拒绝使用")
                decision.computed["live_price"] = live.to_dict()
                decision.add(
                    "live_price",
                    "真实行情取价",
                    True,
                    live.price,
                    f"{live.provider} · {live.source} · 时点 {live.as_of or '未提供'} · {live.quality}",
                )
        plan = self.plans.get(str(order.plan_id or ""))
        if plan is None:
            decision.add("plan", "关联交易计划", False, order.plan_id, "订单必须关联已登记的交易计划")
        else:
            decision.add("plan", "关联交易计划", True, order.plan_id, "计划已登记")
            if plan["symbol"] != order.symbol:
                decision.add("symbol_match", "标的与计划一致", False, order.symbol, f"计划标的为 {plan['symbol']}")
            else:
                decision.add("symbol_match", "标的与计划一致", True, order.symbol)
            if plan["decision"] == "不执行或降仓":
                decision.add("plan_decision", "计划执行结论", False, plan["decision"], "计划本身判定不执行")
            else:
                decision.add("plan_decision", "计划执行结论", True, plan["decision"])
            if order.side == "buy" and order.price is not None:
                if order.price > plan["entry"] * 1.01:
                    decision.add(
                        "price_discipline",
                        "买入价不高于计划入场价",
                        False,
                        order.price,
                        f"计划入场价 {plan['entry']:.3f}；追价须重做计划",
                    )
                else:
                    decision.add("price_discipline", "买入价不高于计划入场价", True, order.price)
            if order.side == "buy" and (order.stop_price is None or order.stop_price > plan["stop"]):
                decision.add(
                    "stop_order",
                    "附带止损单",
                    False,
                    order.stop_price,
                    f"买入必须附带不高于计划止损价 {plan['stop']:.3f} 的保护",
                )
            elif order.side == "buy":
                decision.add("stop_order", "附带止损单", True, order.stop_price)

        equity = self.config.get("account_equity")
        if equity is None:
            decision.gaps.append("未提供 account_equity：无法核对仓位上限")
        else:
            equity = _number(equity, "account_equity", minimum=0.01)
            order_value = order.quantity * (order.price or 0)
            if order.order_type == "market" or order_value <= 0:
                decision.gaps.append("市价单或缺少价格：无法预先计算订单金额")
            else:
                cap = _number(self.config.get("max_order_value"), "max_order_value", minimum=0.01) if self.config.get("max_order_value") is not None else None
                if cap is not None and order_value > cap:
                    decision.add("order_cap", "单笔金额上限", False, round(order_value, 2), f"上限 ¥{cap:.2f}")
                else:
                    decision.add("order_cap", "单笔金额上限", True, round(order_value, 2))

            if plan is not None and order.side == "buy":
                sizing = trading.position_size(
                    {
                        "account_equity": equity,
                        "entry": plan["entry"],
                        "stop": plan["stop"],
                        "risk_pct": self.config.get("risk_pct", 1.0),
                        "existing_exposure_pct": self.config.get("existing_exposure_pct"),
                        "max_exposure_pct": self.config.get("max_exposure_pct"),
                        "sector_exposure_pct": self.config.get("sector_exposure_pct"),
                        "max_sector_pct": self.config.get("max_sector_pct"),
                    }
                ).to_dict()
                max_shares_item = next(
                    (item for item in sizing["items"] if item["key"] == "max_shares"), None
                )
                max_shares = int(max_shares_item["value"]) if max_shares_item else 0
                decision.computed["risk_max_shares"] = max_shares
                decision.computed["risk_budget_check"] = sizing
                if order.quantity > max_shares:
                    decision.add(
                        "risk_size",
                        "数量不超过风险预算上限",
                        False,
                        order.quantity,
                        f"风险预算最多 {max_shares} 股；超过须缩仓",
                    )
                else:
                    decision.add("risk_size", "数量不超过风险预算上限", True, order.quantity)
                for item in sizing["items"]:
                    if item["level"] == "block":
                        decision.add(
                            f"sizing_{item['key']}", item["label"], False, item["value"], item["detail"]
                        )
                decision.gaps.extend(sizing["gaps"])

        lot = self.config.get("lot_size", 100)
        if not isinstance(lot, int) or isinstance(lot, bool) or lot < 1:
            raise ValueError("lot_size 必须是正整数")
        if order.quantity % lot != 0:
            decision.add("lot_size", "整手校验", False, order.quantity, f"数量必须是 {lot} 的整数倍")
        else:
            decision.add("lot_size", "整手校验", True, order.quantity)

        reference = live.price if live is not None else self.config.get("reference_price")
        if reference is not None and order.price is not None:
            reference = _number(reference, "reference_price", minimum=0.01)
            deviation = abs(order.price - reference) / reference * 100
            max_deviation = _number(
                self.config.get("max_price_deviation_pct", 2.0),
                "max_price_deviation_pct",
                minimum=0.01,
            )
            decision.computed["price_deviation_pct"] = round(deviation, 3)
            decision.computed["price_deviation_basis"] = (
                "live_price" if live is not None else "config"
            )
            origin = "真实最新价" if live is not None else "配置参考价"
            decision.add(
                "price_deviation",
                "限价偏离不超过阈值",
                deviation <= max_deviation,
                round(deviation, 3),
                f"相对{origin} {reference:.3f} 的偏离上限 {max_deviation:g}%",
            )
        elif use_live and reference is None:
            decision.gaps.append("启用真实行情取价但未取得参考价：跳过限价偏离校验")

        decision.approved = not decision.blocks
        self.audit.append(
            {
                "event": "preview",
                "approved": decision.approved,
                "order": order.to_dict(),
                "blocks": decision.blocks,
                "gaps": decision.gaps,
                "live_price": live.to_dict() if live else None,
            }
        )
        return decision

    def submit(
        self,
        order: OrderRequest,
        *,
        confirm: str | None = None,
        fill_price: float | None = None,
        use_live_price: bool | None = None,
        live_price: LivePrice | None = None,
    ) -> dict[str, Any]:
        decision = self.preview(
            order, use_live_price=use_live_price, live_price=live_price
        )
        if not decision.approved:
            result = OrderResult(
                order_id=uuid.uuid4().hex[:12],
                client_order_id=order.client_order_id,
                status="rejected",
                message="风控闸门拒绝：" + "；".join(decision.blocks),
                broker=getattr(self.broker, "name", "unknown"),
            )
        elif self.dry_run:
            result = OrderResult(
                order_id=uuid.uuid4().hex[:12],
                client_order_id=order.client_order_id,
                status="dry_run",
                message="仅预演，未向任何 broker 提交订单",
                broker=getattr(self.broker, "name", "unknown"),
            )
        elif confirm != self.confirm_phrase:
            result = OrderResult(
                order_id=uuid.uuid4().hex[:12],
                client_order_id=order.client_order_id,
                status="rejected",
                message=f"缺少显式确认：confirm 必须等于 {self.confirm_phrase!r}",
                broker=getattr(self.broker, "name", "unknown"),
            )
        else:
            result = self.broker.place(order, fill_price=fill_price)

        live = decision.computed.get("live_price")
        self.audit.append(
            {
                "event": "submit",
                "approved": decision.approved,
                "dry_run": self.dry_run,
                "confirm_matched": confirm == self.confirm_phrase if not self.dry_run else None,
                "order": order.to_dict(),
                "result": result.to_dict(),
                "blocks": decision.blocks,
                "live_price": live,
            }
        )
        return {
            "schema_version": "openalpha.broker/v1",
            "decision": decision.to_dict(),
            "result": result.to_dict(),
            "live_price": live,
            "disclaimer": BROKER_DISCLAIMER,
        }

    def orders(self) -> list[dict[str, Any]]:
        return self.broker.orders()

    def audit_log(self) -> list[dict[str, Any]]:
        return self.audit.list()


__all__ = [
    "BROKER_DISCLAIMER",
    "CONFIRM_PHRASE",
    "GuardDecision",
    "LiveAdapter",
    "LivePrice",
    "ManualBroker",
    "OrderRequest",
    "OrderResult",
    "PaperBroker",
    "PriceProvider",
    "TradeGuard",
    "resolve_live_price",
    "with_live_price",
]
