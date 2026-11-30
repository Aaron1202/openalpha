#!/usr/bin/env python3
"""从 MySQL trades 表构建持仓成本、逐笔平仓盈亏与按年收益汇总。

口径（写死在视图注释与输出里，避免误读）：

- **成本**：买入成本 = 成交金额 + 手续费 + 过户费 + 其他费；卖出收入 = 成交金额 - 全部费用。
- **配对**：FIFO（先买先卖），部分卖出按批次消耗；成本按数量加权。
- **已实现盈亏**：仅统计已平仓批次，不含浮动盈亏。
- **其他收益**：分红派息、股息个税扣款按「发生金额」计入，单列 `other_income`，不混入交易盈亏。
- **平均占用资金**：每个持仓成本段按实际持有天数加权，再除以当年天数；用于给已实现收益率做分母。
- **收益率** = (交易已实现盈亏 + 其他收益) / 平均占用资金，**已实现口径，不含浮盈**。
- **参考浮盈**：用最后一次成交价估算，仅作参考，不是行情价。

用法：

    python3 scripts/build_trade_summary.py --ask-password
    MYSQL_PASSWORD='***' python3 scripts/build_trade_summary.py
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

try:
    import pymysql
except ImportError:  # pragma: no cover
    print("缺少 pymysql：python3 -m pip install pymysql", file=sys.stderr)
    raise SystemExit(2)

DDL = [
    """CREATE TABLE IF NOT EXISTS position_cost (
        symbol VARCHAR(8) NOT NULL,
        name VARCHAR(32) NOT NULL DEFAULT '',
        quantity DECIMAL(18,2) NOT NULL DEFAULT 0,
        avg_cost DECIMAL(14,4) NOT NULL DEFAULT 0,
        cost_value DECIMAL(18,2) NOT NULL DEFAULT 0,
        first_buy_date DATE NULL,
        last_trade_date DATE NULL,
        last_price DECIMAL(14,4) NULL,
        market_value_ref DECIMAL(18,2) NULL,
        unrealized_pnl_ref DECIMAL(18,2) NULL,
        realized_pnl DECIMAL(18,2) NOT NULL DEFAULT 0,
        closed_quantity DECIMAL(18,2) NOT NULL DEFAULT 0,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (symbol)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS trade_pnl (
        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        symbol VARCHAR(8) NOT NULL,
        name VARCHAR(32) NOT NULL DEFAULT '',
        open_date DATE NOT NULL,
        close_date DATE NOT NULL,
        quantity DECIMAL(18,2) NOT NULL,
        entry_price DECIMAL(14,4) NOT NULL,
        exit_price DECIMAL(14,4) NOT NULL,
        entry_cost DECIMAL(18,2) NOT NULL,
        exit_income DECIMAL(18,2) NOT NULL,
        pnl DECIMAL(18,2) NOT NULL,
        pnl_pct DECIMAL(10,4) NULL,
        holding_days INT NULL,
        PRIMARY KEY (id),
        KEY idx_close (close_date),
        KEY idx_symbol (symbol)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS yearly_summary (
        trade_year INT NOT NULL,
        trades_count INT NOT NULL DEFAULT 0,
        buy_count INT NOT NULL DEFAULT 0,
        sell_count INT NOT NULL DEFAULT 0,
        other_count INT NOT NULL DEFAULT 0,
        buy_amount DECIMAL(18,2) NOT NULL DEFAULT 0,
        sell_amount DECIMAL(18,2) NOT NULL DEFAULT 0,
        fees DECIMAL(18,2) NOT NULL DEFAULT 0,
        trade_pnl DECIMAL(18,2) NOT NULL DEFAULT 0,
        other_income DECIMAL(18,2) NOT NULL DEFAULT 0,
        total_pnl DECIMAL(18,2) NOT NULL DEFAULT 0,
        avg_position DECIMAL(18,2) NOT NULL DEFAULT 0,
        avg_cash DECIMAL(18,2) NOT NULL DEFAULT 0,
        avg_capital DECIMAL(18,2) NOT NULL DEFAULT 0,
        return_pct DECIMAL(10,4) NULL,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (trade_year)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
]

VIEWS = [
    """CREATE OR REPLACE VIEW v_position_cost AS
       SELECT symbol, name, quantity, avg_cost, cost_value,
              first_buy_date, last_trade_date, last_price,
              market_value_ref, unrealized_pnl_ref,
              CASE WHEN cost_value > 0
                   THEN ROUND(unrealized_pnl_ref / cost_value * 100, 2) END AS unrealized_pct,
              realized_pnl, closed_quantity,
              ROUND(cost_value / NULLIF(quantity, 0), 4) AS avg_cost_check
       FROM position_cost""",
    """CREATE OR REPLACE VIEW v_trade_pnl AS
       SELECT symbol, name, open_date, close_date, quantity,
              entry_price, exit_price, pnl, pnl_pct, holding_days,
              DATEDIFF(close_date, open_date) AS calendar_days
       FROM trade_pnl""",
    """CREATE OR REPLACE VIEW v_yearly_summary AS
       SELECT trade_year, trades_count, buy_count, sell_count, other_count,
              buy_amount, sell_amount, fees, trade_pnl, other_income,
              total_pnl, avg_position, avg_cash, avg_capital, return_pct
       FROM yearly_summary""",
]


def env(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value in (None, "") else str(value)


def to_decimal(value) -> Decimal:
    return Decimal(str(value or 0))


def as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def load_trades(conn) -> list[dict]:
    with conn.cursor(pymysql.cursors.DictCursor) as cur:
        cur.execute(
            "SELECT id, trade_date, symbol, name, business, side, price, quantity, amount, "
            "commission, stamp_tax, transfer_fee, other_fee, cash_change, cash_balance FROM trades "
            "ORDER BY trade_date, id"
        )
        return list(cur.fetchall())


def fees_of(record: dict) -> Decimal:
    return sum(
        (to_decimal(record.get(key)) for key in ("commission", "stamp_tax", "transfer_fee", "other_fee")),
        Decimal("0"),
    )


def build(records: list[dict]) -> dict:
    lots: dict[str, list[dict]] = defaultdict(list)
    closed: list[dict] = []
    other_by_year: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    segments: list[dict] = []  # 成本段：用于平均占用资金
    last_date = max((as_date(r["trade_date"]) for r in records), default=None)
    last_price: dict[str, tuple[date, Decimal, str]] = {}
    realized_by_symbol: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    closed_qty_by_symbol: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    name_by_symbol: dict[str, str] = {}

    for record in records:
        symbol = str(record["symbol"]).strip()
        name = str(record.get("name") or "").strip()
        if name:
            name_by_symbol[symbol] = name
        traded = as_date(record["trade_date"])
        side = record["side"]
        quantity = to_decimal(record.get("quantity"))
        price = to_decimal(record.get("price"))
        amount = to_decimal(record.get("amount"))
        fee = fees_of(record)

        if side == "buy" and quantity > 0:
            unit_cost = (amount + fee) / quantity
            lots[symbol].append({"qty": quantity, "unit_cost": unit_cost, "start": traded, "price": price})
            if price > 0:
                last_price[symbol] = (traded, price, name)
        elif side == "sell" and quantity > 0:
            proceeds = amount - fee
            remaining = quantity
            while remaining > 0 and lots[symbol]:
                lot = lots[symbol][0]
                take = min(remaining, lot["qty"])
                cost_part = lot["unit_cost"] * take
                income_part = proceeds * (take / quantity)
                pnl = income_part - cost_part
                days = (traded - lot["start"]).days if lot["start"] and traded else None
                closed.append(
                    {
                        "symbol": symbol,
                        "name": name or name_by_symbol.get(symbol, ""),
                        "open_date": lot["start"],
                        "close_date": traded,
                        "quantity": take,
                        "entry_price": lot["unit_cost"].quantize(Decimal("0.0001")),
                        "exit_price": (proceeds / quantity).quantize(Decimal("0.0001")),
                        "entry_cost": cost_part.quantize(Decimal("0.01")),
                        "exit_income": income_part.quantize(Decimal("0.01")),
                        "pnl": pnl.quantize(Decimal("0.01")),
                        "pnl_pct": (pnl / cost_part * 100).quantize(Decimal("0.0001")) if cost_part else None,
                        "holding_days": days,
                    }
                )
                realized_by_symbol[symbol] += pnl
                closed_qty_by_symbol[symbol] += take
                segments.append({"cost": cost_part, "start": lot["start"], "end": traded})
                lot["qty"] -= take
                remaining -= take
                if lot["qty"] <= 0:
                    lots[symbol].pop(0)
            if price > 0:
                last_price[symbol] = (traded, price, name)
        else:
            cash = to_decimal(record.get("cash_change"))
            if traded:
                other_by_year[traded.year] += cash

    positions: list[dict] = []
    for symbol, items in lots.items():
        quantity = sum((lot["qty"] for lot in items), Decimal("0"))
        if quantity <= 0:
            continue
        cost = sum((lot["unit_cost"] * lot["qty"] for lot in items), Decimal("0"))
        for lot in items:
            segments.append({"cost": lot["unit_cost"] * lot["qty"], "start": lot["start"], "end": last_date})
        entry = last_price.get(symbol)
        ref_price = entry[1] if entry else None
        positions.append(
            {
                "symbol": symbol,
                "name": name_by_symbol.get(symbol, ""),
                "quantity": quantity.quantize(Decimal("0.01")),
                "avg_cost": (cost / quantity).quantize(Decimal("0.0001")),
                "cost_value": cost.quantize(Decimal("0.01")),
                "first_buy_date": min((lot["start"] for lot in items if lot["start"]), default=None),
                "last_trade_date": entry[0] if entry else None,
                "last_price": ref_price,
                "market_value_ref": (ref_price * quantity).quantize(Decimal("0.01")) if ref_price else None,
                "unrealized_pnl_ref": ((ref_price - cost / quantity) * quantity).quantize(Decimal("0.01"))
                if ref_price
                else None,
                "realized_pnl": realized_by_symbol.get(symbol, Decimal("0")).quantize(Decimal("0.01")),
                "closed_quantity": closed_qty_by_symbol.get(symbol, Decimal("0")).quantize(Decimal("0.01")),
            }
        )
    positions.sort(key=lambda item: item["cost_value"], reverse=True)

    # 按年：交易盈亏、其他收益、平均占用资金
    years = sorted({as_date(r["trade_date"]).year for r in records if as_date(r["trade_date"])})
    trade_pnl_by_year: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    for trade in closed:
        if trade["close_date"]:
            trade_pnl_by_year[trade["close_date"].year] += trade["pnl"]

    capital_days: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
    for segment in segments:
        if not segment["start"] or not segment["end"] or segment["cost"] <= 0:
            continue
        start, end = segment["start"], segment["end"]
        if end < start:
            continue
        cursor = start
        while cursor.year < end.year:
            boundary = date(cursor.year, 12, 31)
            capital_days[cursor.year] += segment["cost"] * ((boundary - cursor).days + 1)
            cursor = date(cursor.year + 1, 1, 1)
        capital_days[cursor.year] += segment["cost"] * ((end - cursor).days + 1)

    # 现金余额：按成交日取当日最后一条，按到下一成交日的天数加权（跨年截断到年末）
    cash_by_date: dict[date, Decimal] = {}
    for record in records:
        traded = as_date(record["trade_date"])
        if traded is not None:
            cash_by_date[traded] = to_decimal(record.get("cash_balance"))
    cash_dates = sorted(cash_by_date)
    avg_cash_by_year: dict[int, Decimal] = {}
    for year in years:
        weighted = Decimal("0")
        span_total = 0
        year_end = date(year, 12, 31) + timedelta(days=1)
        for index, current in enumerate(cash_dates):
            if current.year != year:
                continue
            nxt = cash_dates[index + 1] if index + 1 < len(cash_dates) else current + timedelta(days=1)
            boundary = min(nxt, year_end)
            span = max((boundary - current).days, 1)
            weighted += cash_by_date[current] * span
            span_total += span
        if span_total:
            avg_cash_by_year[year] = (weighted / span_total).quantize(Decimal("0.01"))

    rows: list[dict] = []
    for year in years:
        window = [r for r in records if as_date(r["trade_date"]) and as_date(r["trade_date"]).year == year]
        buy = [r for r in window if r["side"] == "buy"]
        sell = [r for r in window if r["side"] == "sell"]
        other = [r for r in window if r["side"] == "other"]
        days_in_year = 366 if (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)) else 365
        avg_position = (capital_days[year] / days_in_year).quantize(Decimal("0.01"))
        avg_cash = avg_cash_by_year.get(year, Decimal("0"))
        avg_capital = (avg_position + avg_cash).quantize(Decimal("0.01"))
        trade_pnl = trade_pnl_by_year[year]
        other_income = other_by_year[year]
        total = trade_pnl + other_income
        rows.append(
            {
                "trade_year": year,
                "trades_count": len(window),
                "buy_count": len(buy),
                "sell_count": len(sell),
                "other_count": len(other),
                "buy_amount": sum((to_decimal(r.get("amount")) for r in buy), Decimal("0")).quantize(Decimal("0.01")),
                "sell_amount": sum((to_decimal(r.get("amount")) for r in sell), Decimal("0")).quantize(Decimal("0.01")),
                "fees": sum((fees_of(r) for r in window), Decimal("0")).quantize(Decimal("0.01")),
                "trade_pnl": trade_pnl.quantize(Decimal("0.01")),
                "other_income": other_income.quantize(Decimal("0.01")),
                "total_pnl": total.quantize(Decimal("0.01")),
                "avg_position": avg_position,
                "avg_cash": avg_cash,
                "avg_capital": avg_capital,
                "return_pct": (total / avg_capital * 100).quantize(Decimal("0.0001")) if avg_capital else None,
            }
        )
    return {"positions": positions, "closed": closed, "yearly": rows, "other": other_by_year}


def write(conn, result: dict) -> None:
    with conn.cursor() as cur:
        for statement in DDL:
            cur.execute(statement)
        cur.execute("TRUNCATE TABLE position_cost")
        cur.execute("TRUNCATE TABLE trade_pnl")
        cur.execute("TRUNCATE TABLE yearly_summary")

        if result["positions"]:
            cur.executemany(
                "INSERT INTO position_cost (symbol, name, quantity, avg_cost, cost_value, first_buy_date, "
                "last_trade_date, last_price, market_value_ref, unrealized_pnl_ref, realized_pnl, closed_quantity) "
                "VALUES (%(symbol)s, %(name)s, %(quantity)s, %(avg_cost)s, %(cost_value)s, %(first_buy_date)s, "
                "%(last_trade_date)s, %(last_price)s, %(market_value_ref)s, %(unrealized_pnl_ref)s, "
                "%(realized_pnl)s, %(closed_quantity)s)",
                result["positions"],
            )
        if result["closed"]:
            cur.executemany(
                "INSERT INTO trade_pnl (symbol, name, open_date, close_date, quantity, entry_price, exit_price, "
                "entry_cost, exit_income, pnl, pnl_pct, holding_days) VALUES (%(symbol)s, %(name)s, %(open_date)s, "
                "%(close_date)s, %(quantity)s, %(entry_price)s, %(exit_price)s, %(entry_cost)s, %(exit_income)s, "
                "%(pnl)s, %(pnl_pct)s, %(holding_days)s)",
                result["closed"],
            )
        if result["yearly"]:
            cur.executemany(
                "INSERT INTO yearly_summary (trade_year, trades_count, buy_count, sell_count, other_count, "
                "buy_amount, sell_amount, fees, trade_pnl, other_income, total_pnl, avg_position, avg_cash, "
                "avg_capital, return_pct) "
                "VALUES (%(trade_year)s, %(trades_count)s, %(buy_count)s, %(sell_count)s, %(other_count)s, "
                "%(buy_amount)s, %(sell_amount)s, %(fees)s, %(trade_pnl)s, %(other_income)s, %(total_pnl)s, "
                "%(avg_position)s, %(avg_cash)s, %(avg_capital)s, %(return_pct)s)",
                result["yearly"],
            )
        for statement in VIEWS:
            cur.execute(statement)
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建持仓成本 / 平仓盈亏 / 年度收益汇总")
    parser.add_argument("--ask-password", action="store_true")
    parser.add_argument("--user")
    parser.add_argument("--database")
    args = parser.parse_args(argv)

    if args.ask_password:
        os.environ["MYSQL_PASSWORD"] = getpass.getpass("MySQL 密码（无密码直接回车）：")
    if args.user:
        os.environ["MYSQL_USER"] = args.user
    if args.database:
        os.environ["MYSQL_DB"] = args.database

    database = env("MYSQL_DB", "openalpha_trades")
    try:
        conn = pymysql.connect(
            host=env("MYSQL_HOST", "127.0.0.1"),
            port=int(env("MYSQL_PORT", "3306")),
            user=env("MYSQL_USER", "root"),
            password=os.getenv("MYSQL_PASSWORD", ""),
            database=database,
            charset="utf8mb4",
            connect_timeout=8,
        )
    except pymysql.MySQLError as exc:
        print(f"连接失败：{exc}", file=sys.stderr)
        return 2

    try:
        records = load_trades(conn)
        if not records:
            print("trades 表为空，先导入对账单")
            return 2
        result = build(records)
        write(conn, result)
    finally:
        conn.close()

    print(f"已刷新汇总：持仓 {len(result['positions'])} 只 · 平仓 {len(result['closed'])} 笔 · 年度 {len(result['yearly'])} 行")
    for row in result["yearly"]:
        pct = f"{row['return_pct']}%" if row["return_pct"] is not None else "—"
        print(
            f"  {row['trade_year']}: 交易盈亏 {row['trade_pnl']:>12,.2f} · 其他收益 {row['other_income']:>9,.2f} · "
            f"平均占用 {row['avg_capital']:>12,.2f}（持仓 {row['avg_position']:>11,.2f} + 现金 {row['avg_cash']:>11,.2f}）"
            f" · 已实现收益率 {pct}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
