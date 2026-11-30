#!/usr/bin/env python3
"""把 MySQL 对账单成交导出为本地 JSONL 台账，供 journal / 交易复盘页读取。

只写本地文件，不联网、不上传。导出后：

    python3 -m openalpha.cli journal
    python3 -m openalpha.cli review
    # 或 Web「交易复盘」页签

用法：

    python3 scripts/export_mysql_to_journal.py --ask-password
    MYSQL_PASSWORD='***' python3 scripts/export_mysql_to_journal.py
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

try:
    import pymysql
except ImportError:  # pragma: no cover
    print("缺少 pymysql：python3 -m pip install pymysql", file=sys.stderr)
    raise SystemExit(2)

FIELDS = (
    "id, trade_date, symbol, name, business, side, price, quantity, amount, "
    "commission, stamp_tax, transfer_fee, other_fee, source_file"
)


def env(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value in (None, "") else str(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出 MySQL 成交为 journal 可读的本地台账")
    parser.add_argument("--output", default=".openalpha/trades_export.jsonl")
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
        with conn.cursor() as cur:
            cur.execute(f"SELECT {FIELDS} FROM trades ORDER BY trade_date, id")
            rows = cur.fetchall()
    finally:
        conn.close()

    lines: list[str] = []
    skipped_other = 0
    skipped_bad = 0
    for (row_id, trade_date, symbol, name, business, side, price, quantity,
         amount, commission, stamp_tax, transfer_fee, other_fee, source_file) in rows:
        if side not in ("buy", "sell"):
            skipped_other += 1
            continue
        try:
            quantity_f = float(quantity or 0)
            price_f = float(price or 0)
        except (TypeError, ValueError):
            skipped_bad += 1
            continue
        if quantity_f <= 0 or price_f <= 0:
            skipped_bad += 1
            continue
        fee = sum(float(value or 0) for value in (commission, stamp_tax, transfer_fee, other_fee))
        record = {
            "event": "statement_trade",
            "symbol": str(symbol).strip().upper(),
            "side": side,
            "quantity": quantity_f,
            "price": price_f,
            "fee": round(fee, 2),
            "ts": f"{trade_date.isoformat()}T00:00:00+00:00",
            "order_id": f"stmt:{row_id}",
            "broker": "statement_import",
            "source_file": str(source_file or ""),
            "name": str(name or ""),
            "business": str(business or ""),
            "amount": float(amount or 0),
        }
        lines.append(json.dumps(record, ensure_ascii=False))

    target = Path(args.output).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    print(
        f"已导出 {len(lines)} 条成交 → {target}（跳过非交易 {skipped_other} 条、异常 {skipped_bad} 条）"
    )
    print("下一步：python3 -m openalpha.cli review  或打开工作台「交易复盘」页签")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
