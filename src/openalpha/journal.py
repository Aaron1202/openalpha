"""本地交易账本与复盘：把券商台账里的成交重建成持仓、已实现盈亏与复盘统计。

数据来源（可同时提供，按成交去重合并）：

- JSONL 台账：``PaperBroker`` / ``ManualBroker`` 写入的 ``paper_fill`` / ``manual_order`` 事件；
- SQLite ``order_events`` 表（可选，传 ``LocalDatabase`` 实例）；
- 调用方直接给的 ``records`` 列表。

约定：

- **FIFO 配对**：先买的先卖，部分卖出按批次消耗；同一标的可有多批买入。
- **不臆造空头**：卖出数量超过持仓时只配对可覆盖部分，超出部分写入 ``gaps``。
- **只统计已平仓**：浮动盈亏必须由 ``mark_to_market`` 显式接行情，不猜价。
- **不评价未提供的交易**：没有成交就返回空账本与缺口说明，不生成「假设收益」。
- 本模块不预测行情、不构成投资建议。
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

SCHEMA = "openalpha.journal/v1"

JOURNAL_DISCLAIMER = (
    "**免责声明**：交易账本与复盘统计基于已记录的成交，仅供参考，不构成投资建议。"
    "已实现盈亏不含浮动盈亏与税费差异；市场有风险，投资需谨慎。"
)

# 视为「已成交」的事件与状态；dry_run / rejected / submitted 不计入账本。
FILL_EVENTS = frozenset(
    {
        "paper_fill",
        "manual_order",
        "manual_fill",
        "live_fill",
        "filled",
        "order_filled",
        "statement_trade",
        "broker_trade",
    }
)
FILL_STATUSES = frozenset({"paper_filled", "manual", "filled"})
BUY_SIDES = frozenset({"buy"})
SELL_SIDES = frozenset({"sell"})

# 补录入口：写独立的 manual_orders.jsonl，用 source 标记来源，便于只撤销本入口的记录。
MANUAL_LEDGER_NAME = "manual_orders.jsonl"
MANUAL_SOURCE = "journal_ui"

TIME_KEYS = ("submitted_at", "recorded_at", "ts", "time", "created_at")


class JournalError(ValueError):
    """账本输入非法。"""


def _num(value: Any, name: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise JournalError(f"{name} 必须是数字：{value!r}") from exc
    return number


def _parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _first_time(payload: dict[str, Any]) -> str | None:
    for key in TIME_KEYS:
        value = payload.get(key)
        if value:
            return str(value)
    order = payload.get("order")
    if isinstance(order, dict):
        for key in TIME_KEYS:
            if order.get(key):
                return str(order[key])
    return None


def normalize_record(record: Any) -> dict[str, Any] | None:
    """把一条台账记录归一成统一成交；不是成交则返回 ``None``。"""
    if not isinstance(record, dict):
        return None
    order = record.get("order") if isinstance(record.get("order"), dict) else {}
    event = str(record.get("event") or "").strip()
    status = str(record.get("status") or order.get("status") or "").strip()

    is_fill = event in FILL_EVENTS or status in FILL_STATUSES
    if not is_fill:
        return None
    if status in {"dry_run", "rejected", "submitted", "blocked"}:
        return None

    symbol = str(record.get("symbol") or order.get("symbol") or "").strip().upper()
    side = str(record.get("side") or order.get("side") or "").strip().lower()
    quantity = _num(
        record.get("filled_quantity")
        if record.get("filled_quantity") not in (None, "")
        else record.get("quantity", order.get("quantity")),
        "quantity",
    )
    price = _num(
        record.get("filled_price")
        if record.get("filled_price") not in (None, "")
        else record.get("price", order.get("price")),
        "price",
    )
    if not symbol or side not in (BUY_SIDES | SELL_SIDES):
        return None
    if not quantity or quantity <= 0 or not price or price <= 0:
        return None

    plan_id = record.get("plan_id") or order.get("plan_id")
    raw_fee = record.get("fees")
    if raw_fee in (None, ""):
        raw_fee = record.get("fee", 0)
    fee = _num(raw_fee, "fee") or 0.0
    return {
        "symbol": symbol,
        "side": side,
        "quantity": float(quantity),
        "price": float(price),
        "fee": float(fee),
        "ts": _first_time(record),
        "plan_id": str(plan_id) if plan_id else None,
        "order_id": record.get("order_id") or record.get("client_order_id") or order.get("client_order_id"),
        "broker": record.get("broker"),
        "event": event or status,
    }


def _dedupe_key(fill: dict[str, Any]) -> tuple:
    return (
        fill["symbol"],
        fill["side"],
        round(fill["quantity"], 6),
        round(fill["price"], 6),
        fill.get("ts") or "",
        fill.get("order_id") or "",
    )


def load_fills(
    *,
    ledgers: Sequence[str] | None = None,
    records: Iterable[Any] | None = None,
    db: Any | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """读取并合并成交，返回 ``(fills, gaps)``；按时间升序、按关键字段去重。"""
    gaps: list[str] = []
    raw: list[Any] = []

    for path in ledgers or []:
        from pathlib import Path

        target = Path(path).expanduser()
        if not target.is_file():
            gaps.append(f"台账文件不存在：{target}")
            continue
        try:
            for line in target.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    import json

                    raw.append(json.loads(line))
        except (OSError, ValueError) as exc:
            gaps.append(f"台账不可读：{target}（{exc}）")

    if records:
        raw.extend([item for item in records if isinstance(item, dict)])

    if db is not None:
        events = "','".join(sorted(FILL_EVENTS))
        sql = f"SELECT * FROM order_events WHERE event IN ('{events}') ORDER BY recorded_at"
        try:
            result = db.query(sql, limit=500)
            rows = result["rows"]
            if result.get("truncated"):
                gaps.append(
                    "order_events 成交记录超过单次查询上限，账本可能不完整；"
                    "请用 --ledger 直接读取原始台账"
                )
        except Exception as exc:  # noqa: BLE001 - 查询失败只记缺口
            gaps.append(f"读取 order_events 失败：{exc}")
            rows = []
        for row in rows:
            item = dict(row)
            payload = item.pop("payload_json", None)
            if payload:
                import json

                try:
                    nested = json.loads(payload)
                    if isinstance(nested, dict):
                        item = {**nested, **item}
                except ValueError:
                    pass
            raw.append(item)

    fills: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for record in raw:
        normalized = normalize_record(record)
        if normalized is None:
            continue
        key = _dedupe_key(normalized)
        if key in seen:
            continue
        seen.add(key)
        fills.append(normalized)

    fills.sort(key=lambda item: (_parse_ts(item.get("ts")) or datetime.min.replace(tzinfo=timezone.utc)))
    return fills, gaps


def _days_between(start: str | None, end: str | None) -> float | None:
    left, right = _parse_ts(start), _parse_ts(end)
    if left is None or right is None:
        return None
    return round((right - left).total_seconds() / 86400.0, 2)


def rebuild(fills: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """FIFO 重建持仓与已平仓交易。"""
    lots: dict[str, list[dict[str, Any]]] = defaultdict(list)
    closed: list[dict[str, Any]] = []
    gaps: list[str] = []

    for fill in fills:
        symbol, side = fill["symbol"], fill["side"]
        quantity, price = fill["quantity"], fill["price"]

        if side in BUY_SIDES:
            fee = float(fill.get("fee") or 0.0)
            unit_cost = (price * quantity + fee) / quantity
            lots[symbol].append(
                {
                    "quantity": quantity,
                    "price": price,
                    "unit_cost": unit_cost,
                    "ts": fill.get("ts"),
                    "plan_id": fill.get("plan_id"),
                }
            )
            continue

        fee = float(fill.get("fee") or 0.0)
        remaining = quantity
        matched_cost = 0.0
        matched_price_cost = 0.0
        matched_qty = 0.0
        weight_days = 0.0
        days_qty = 0.0
        entry_ts = None
        plan_ids: set[str] = set()
        while remaining > 1e-9 and lots[symbol]:
            lot = lots[symbol][0]
            take = min(remaining, lot["quantity"])
            matched_cost += take * lot["unit_cost"]
            matched_price_cost += take * lot["price"]
            matched_qty += take
            days = _days_between(lot.get("ts"), fill.get("ts"))
            if days is not None:
                weight_days += days * take
                days_qty += take
            if entry_ts is None:
                entry_ts = lot.get("ts")
            if lot.get("plan_id"):
                plan_ids.add(str(lot["plan_id"]))
            lot["quantity"] -= take
            remaining -= take
            if lot["quantity"] <= 1e-9:
                lots[symbol].pop(0)

        if matched_qty <= 1e-9:
            gaps.append(
                f"{symbol} 卖出 {quantity:g} 股但账本无对应持仓，未计入已实现盈亏（不臆造空头）"
            )
            continue
        if remaining > 1e-9:
            gaps.append(
                f"{symbol} 卖出超过持仓 {remaining:g} 股，仅配对 {matched_qty:g} 股"
            )

        avg_cost = matched_cost / matched_qty
        avg_entry_price = matched_price_cost / matched_qty
        buy_fee = matched_cost - matched_price_cost
        sell_fee = fee * (matched_qty / quantity) if quantity else 0.0
        total_fee = buy_fee + sell_fee
        pnl = (price - avg_entry_price) * matched_qty - total_fee
        closed.append(
            {
                "symbol": symbol,
                "quantity": round(matched_qty, 6),
                "entry_price": round(avg_entry_price, 4),
                "exit_price": round(price, 4),
                "fee": round(total_fee, 2),
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl / matched_cost * 100.0, 4) if matched_cost else None,
                "holding_days": round(weight_days / days_qty, 2) if days_qty else None,
                "entry_at": entry_ts,
                "exit_at": fill.get("ts"),
                "plan_id": sorted(plan_ids)[0] if plan_ids else None,
                "followed_plan": bool(plan_ids),
            }
        )

    positions: list[dict[str, Any]] = []
    for symbol, items in lots.items():
        quantity = sum(lot["quantity"] for lot in items)
        if quantity <= 1e-9:
            continue
        cost = sum(lot["quantity"] * lot["unit_cost"] for lot in items)
        price_cost = sum(lot["quantity"] * lot["price"] for lot in items)
        positions.append(
            {
                "symbol": symbol,
                "quantity": round(quantity, 6),
                "avg_cost": round(cost / quantity, 4),
                "avg_price": round(price_cost / quantity, 4),
                "cost_value": round(cost, 2),
                "opened_at": items[0].get("ts"),
                "lots": len(items),
                "plan_id": next((lot["plan_id"] for lot in items if lot.get("plan_id")), None),
            }
        )
    positions.sort(key=lambda item: item["symbol"])
    closed.sort(key=lambda item: (_parse_ts(item.get("exit_at")) or datetime.min.replace(tzinfo=timezone.utc)))
    return {"positions": positions, "closed": closed, "gaps": gaps}


def equity_curve(closed: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """按平仓时间累计已实现盈亏，给出曲线与最大回撤（不含浮盈）。"""
    points: list[dict[str, Any]] = []
    cumulative = 0.0
    peak = 0.0
    max_drawdown = 0.0
    for trade in closed:
        cumulative += float(trade["pnl"])
        peak = max(peak, cumulative)
        drawdown = cumulative - peak
        max_drawdown = min(max_drawdown, drawdown)
        points.append(
            {
                "at": trade.get("exit_at"),
                "symbol": trade["symbol"],
                "pnl": trade["pnl"],
                "cumulative": round(cumulative, 2),
                "drawdown": round(drawdown, 2),
            }
        )
    return {
        "points": points,
        "realized_pnl": round(cumulative, 2),
        "max_drawdown": round(max_drawdown, 2),
        "max_drawdown_pct": round(max_drawdown / peak * 100.0, 4) if peak > 0 else None,
    }


def summarize(closed: Sequence[dict[str, Any]], curve: dict[str, Any]) -> dict[str, Any]:
    """复盘统计：只基于已平仓交易。"""
    count = len(closed)
    if not count:
        return {
            "count": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": None,
            "payoff": None,
            "expectation": None,
            "total_pnl": 0.0,
            "worst_streak": 0,
            "avg_holding_days": None,
            "by_symbol": [],
            "plan_coverage_pct": None,
            "disposal_effect": None,
        }

    pnls = [float(trade["pnl"]) for trade in closed]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0

    streak = worst = 0
    for value in pnls:
        streak = streak + 1 if value < 0 else 0
        worst = max(worst, streak)

    holding = [float(trade["holding_days"]) for trade in closed if trade.get("holding_days") is not None]
    covered = [trade for trade in closed if trade.get("followed_plan")]

    by_symbol: list[dict[str, Any]] = []
    grouped: dict[str, list[float]] = defaultdict(list)
    for trade in closed:
        grouped[trade["symbol"]].append(float(trade["pnl"]))
    for symbol, values in sorted(grouped.items()):
        wins_s = [v for v in values if v > 0]
        by_symbol.append(
            {
                "symbol": symbol,
                "trades": len(values),
                "pnl": round(sum(values), 2),
                "win_rate_pct": round(len(wins_s) / len(values) * 100.0, 2),
            }
        )

    disposal = None
    win_days = [float(t["holding_days"]) for t in closed if t.get("holding_days") is not None and t["pnl"] > 0]
    loss_days = [float(t["holding_days"]) for t in closed if t.get("holding_days") is not None and t["pnl"] < 0]
    if win_days and loss_days:
        avg_win_days = sum(win_days) / len(win_days)
        avg_loss_days = sum(loss_days) / len(loss_days)
        disposal = {
            "avg_win_days": round(avg_win_days, 2),
            "avg_loss_days": round(avg_loss_days, 2),
            "flag": avg_loss_days > avg_win_days * 1.5,
            "detail": (
                f"亏损单平均持有 {avg_loss_days:.1f} 天，盈利单 {avg_win_days:.1f} 天"
                + ("；亏损单拿得更久，是典型纪律问题" if avg_loss_days > avg_win_days * 1.5 else "")
            ),
        }

    return {
        "count": count,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(len(wins) / count * 100.0, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "payoff": round(avg_win / avg_loss, 3) if avg_loss > 0 else None,
        "expectation": round(sum(pnls) / count, 2),
        "total_pnl": round(sum(pnls), 2),
        "worst_streak": worst,
        "avg_holding_days": round(sum(holding) / len(holding), 2) if holding else None,
        "by_symbol": by_symbol,
        "plan_coverage_pct": round(len(covered) / count * 100.0, 2) if covered else None,
        "disposal_effect": disposal,
        "realized_pnl": curve.get("realized_pnl", 0.0),
        "max_drawdown": curve.get("max_drawdown", 0.0),
    }


def rules_from_positions(
    positions: Sequence[dict[str, Any]],
    *,
    take_profit_pct: float | None = 8.0,
    stop_loss_pct: float | None = 5.0,
    trailing_pct: float | None = None,
    cooldown_minutes: int = 30,
    level: str = "intraday",
) -> list[dict[str, Any]]:
    """从当前持仓生成止盈 / 止损 / 追踪止盈监控规则草案。

    成本价来自账本平均成本；阈值是纪律模板，不是最优参数。
    """
    rules: list[dict[str, Any]] = []
    for position in positions:
        symbol = position["symbol"]
        cost = position.get("avg_cost")
        if take_profit_pct is not None:
            rules.append(
                {
                    "id": f"{symbol}_take_profit",
                    "symbol": symbol,
                    "kind": "cost_take_profit",
                    "level": level,
                    "threshold": float(take_profit_pct),
                    "params": {"cost": cost},
                    "cooldown_minutes": cooldown_minutes,
                    "note": f"持仓成本 {cost} 的止盈纪律",
                }
            )
        if stop_loss_pct is not None:
            rules.append(
                {
                    "id": f"{symbol}_stop_loss",
                    "symbol": symbol,
                    "kind": "cost_stop_loss",
                    "level": level,
                    "threshold": float(stop_loss_pct),
                    "params": {"cost": cost},
                    "cooldown_minutes": cooldown_minutes,
                    "note": f"持仓成本 {cost} 的止损纪律",
                }
            )
        if trailing_pct is not None:
            rules.append(
                {
                    "id": f"{symbol}_trailing",
                    "symbol": symbol,
                    "kind": "trailing_stop",
                    "level": level,
                    "threshold": float(trailing_pct),
                    "params": {},
                    "cooldown_minutes": cooldown_minutes,
                    "note": "从持仓最高价回撤触发",
                }
            )
    return rules


def mark_to_market(
    positions: Sequence[dict[str, Any]],
    quote_fn: Callable[[str], dict[str, Any] | None],
) -> dict[str, Any]:
    """接行情给持仓算浮动盈亏；取价失败写入 gaps，不猜价。"""
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []
    total_cost = 0.0
    total_value = 0.0
    for position in positions:
        symbol = position["symbol"]
        quote = quote_fn(symbol)
        price = None
        if isinstance(quote, dict):
            for key in ("price", "last", "latest", "close"):
                value = quote.get(key)
                if value not in (None, ""):
                    try:
                        price = float(value)
                    except (TypeError, ValueError):
                        price = None
                    if price:
                        break
        if price is None:
            gaps.append(f"{symbol} 未取到最新价，浮动盈亏不计入")
            rows.append({**position, "price": None, "market_value": None, "unrealized_pnl": None})
            total_cost += float(position.get("cost_value") or 0.0)
            continue
        quantity = float(position["quantity"])
        cost = float(position.get("avg_cost") or 0.0)
        market_value = price * quantity
        unrealized = (price - cost) * quantity
        rows.append(
            {
                **position,
                "price": round(price, 4),
                "market_value": round(market_value, 2),
                "unrealized_pnl": round(unrealized, 2),
                "unrealized_pct": round(unrealized / (cost * quantity) * 100.0, 4) if cost else None,
            }
        )
        total_cost += float(position.get("cost_value") or 0.0)
        total_value += market_value
    return {
        "positions": rows,
        "total_cost": round(total_cost, 2),
        "total_value": round(total_value, 2),
        "unrealized_pnl": round(total_value - total_cost, 2) if total_value else None,
        "gaps": gaps,
    }


def review(
    *,
    ledgers: Sequence[str] | None = None,
    records: Iterable[Any] | None = None,
    db: Any | None = None,
    quote_fn: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """完整复盘：成交 → 持仓 → 已实现 → 统计 →（可选）浮动盈亏。"""
    fills, gaps = load_fills(ledgers=ledgers, records=records, db=db)
    book = rebuild(fills)
    curve = equity_curve(book["closed"])
    stats = summarize(book["closed"], curve)
    payload: dict[str, Any] = {
        "schema_version": SCHEMA,
        "fills_count": len(fills),
        "positions": book["positions"],
        "closed": book["closed"],
        "equity_curve": curve,
        "stats": stats,
        "gaps": gaps + book["gaps"],
        "disclaimer": JOURNAL_DISCLAIMER,
    }
    if quote_fn is not None and book["positions"]:
        marks = mark_to_market(book["positions"], quote_fn)
        payload["marks"] = marks
        payload["gaps"].extend(marks["gaps"])
    if not fills:
        payload["gaps"].append("账本中没有成交记录：先通过 broker 记录纸面/人工成交，或检查 --ledger 路径")
    return payload


def default_manual_ledger(root: str | Path | None = None) -> Path:
    """补录台账的默认路径：``<root>/.openalpha/manual_orders.jsonl``。"""
    base = Path(root) if root is not None else Path(".")
    return base / ".openalpha" / "manual_orders.jsonl"


def build_trade(
    *,
    symbol: Any,
    side: Any,
    quantity: Any,
    price: Any,
    fee: Any = 0.0,
    ts: str | None = None,
    note: str | None = None,
    plan_id: str | None = None,
    source: str = MANUAL_SOURCE,
) -> dict[str, Any]:
    """校验并构造一条 ``manual_order`` 台账记录（只构造，不写盘）。"""
    symbol_text = str(symbol or "").strip().upper()
    if not symbol_text:
        raise JournalError("证券代码不能为空")
    side_text = str(side or "").strip().lower()
    if side_text not in (BUY_SIDES | SELL_SIDES):
        raise JournalError("方向只能是 buy 或 sell")
    qty = _num(quantity, "quantity")
    if not qty or qty <= 0:
        raise JournalError("成交数量必须为正数")
    px = _num(price, "price")
    if not px or px <= 0:
        raise JournalError("成交价必须为正数")
    fee_value = _num(fee, "fee") or 0.0
    if fee_value < 0:
        raise JournalError("费用不能为负数")

    stamp = str(ts).strip() if ts else ""
    if stamp:
        parsed = _parse_ts(stamp)
        if parsed is None:
            raise JournalError(f"成交时间无法解析：{stamp}（建议 ISO8601，如 2026-11-28T14:30:00+08:00）")
        stamp = parsed.astimezone().isoformat(timespec="seconds")
    else:
        stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    return {
        "event": "manual_order",
        "status": "manual",
        "source": source,
        "symbol": symbol_text,
        "side": side_text,
        "quantity": round(qty, 6),
        "price": round(px, 6),
        "fee": round(fee_value, 2),
        "submitted_at": stamp,
        "note": str(note).strip() if note else None,
        "order": {
            "symbol": symbol_text,
            "side": side_text,
            "quantity": round(qty, 6),
            "price": round(px, 6),
            "plan_id": plan_id,
        },
    }


def append_trade(path: str | Path, record: dict[str, Any]) -> dict[str, Any]:
    """把一条记录追加到本地台账（JSONL），不改动券商原始台账。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(record, ensure_ascii=False)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(payload + "\n")
    return record


def record_trade(path: str | Path | None = None, **kwargs: Any) -> dict[str, Any]:
    """校验 → 追加写入 → 返回落盘记录。``path`` 默认 ``.openalpha/manual_orders.jsonl``。"""
    target = Path(path) if path else default_manual_ledger()
    record = build_trade(**kwargs)
    return append_trade(target, record)


def undo_last_trade(path: str | Path | None = None, source: str = MANUAL_SOURCE) -> dict[str, Any] | None:
    """撤销最近一条本入口写入的补录记录；只动补录文件，找不到返回 ``None``。"""
    target = Path(path) if path else default_manual_ledger()
    if not target.is_file():
        return None
    lines = target.read_text(encoding="utf-8").splitlines()
    for index in range(len(lines) - 1, -1, -1):
        raw = lines[index].strip()
        if not raw:
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("source") != source:
            continue
        remaining = [line for pos, line in enumerate(lines) if pos != index and line.strip()]
        target.write_text("\n".join(remaining) + ("\n" if remaining else ""), encoding="utf-8")
        return record
    return None


def render_summary(payload: dict[str, Any]) -> str:
    """CLI 用的人读摘要。"""
    stats = payload.get("stats") or {}
    lines = [
        f"交易账本 · 成交 {payload.get('fills_count', 0)} 笔 · "
        f"持仓 {len(payload.get('positions') or [])} 只 · "
        f"已平仓 {stats.get('count', 0)} 笔"
    ]
    if stats.get("count"):
        lines.append(
            f"已实现盈亏 {stats.get('total_pnl')} · 胜率 {stats.get('win_rate_pct')}% · "
            f"盈亏比 {stats.get('payoff')} · 单笔期望 {stats.get('expectation')} · "
            f"最大连续亏损 {stats.get('worst_streak')} 笔"
        )
        if stats.get("max_drawdown"):
            lines.append(f"已实现权益最大回撤 {stats['max_drawdown']}")
    for position in payload.get("positions") or []:
        lines.append(
            f"  持仓 {position['symbol']} {position['quantity']:g} 股 · 成本 {position['avg_cost']} · "
            f"成本额 {position['cost_value']}"
        )
    marks = payload.get("marks")
    if marks:
        lines.append(
            f"浮动盈亏 {marks.get('unrealized_pnl')} · 市值 {marks.get('total_value')}"
        )
    for gap in (payload.get("gaps") or [])[:5]:
        lines.append(f"  缺口：{gap}")
    return "\n".join(lines)


__all__ = [
    "SCHEMA",
    "JOURNAL_DISCLAIMER",
    "MANUAL_LEDGER_NAME",
    "MANUAL_SOURCE",
    "JournalError",
    "append_trade",
    "build_trade",
    "default_manual_ledger",
    "equity_curve",
    "load_fills",
    "mark_to_market",
    "normalize_record",
    "rebuild",
    "record_trade",
    "render_summary",
    "review",
    "rules_from_positions",
    "summarize",
    "undo_last_trade",
]
