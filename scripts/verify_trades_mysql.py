#!/usr/bin/env python3
"""校验 MySQL 中的对账单导入结果，并与 out/import/trades.json 逐项对比。

用法：

    python3 scripts/verify_trades_mysql.py --ask-password
    MYSQL_PASSWORD='***' python3 scripts/verify_trades_mysql.py

只读查询，不写任何数据。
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


def env(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value in (None, "") else str(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 MySQL 对账单导入结果")
    parser.add_argument("--input", default="out/import/trades.json")
    parser.add_argument("--ask-password", action="store_true", help="交互输入密码（不回显）")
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
    source_path = Path(args.input)
    if not source_path.is_file():
        print(f"找不到源文件 {source_path}，只能做库内自检", file=sys.stderr)
        records: list[dict] = []
    else:
        records = json.loads(source_path.read_text(encoding="utf-8"))

    def source_stats() -> dict:
        buy = [r for r in records if r.get("side") == "buy"]
        sell = [r for r in records if r.get("side") == "sell"]
        other = [r for r in records if r.get("side") == "other"]
        fee = sum(
            (r.get("commission") or 0) + (r.get("stamp_tax") or 0)
            + (r.get("transfer_fee") or 0) + (r.get("other_fee") or 0)
            for r in records
        )
        return {
            "count": len(records),
            "buy": len(buy),
            "sell": len(sell),
            "other": len(other),
            "buy_amount": round(sum(r.get("amount") or 0 for r in buy), 2),
            "sell_amount": round(sum(r.get("amount") or 0 for r in sell), 2),
            "fee": round(fee, 2),
            "symbols": len({r.get("symbol") for r in records if r.get("symbol")}),
            "min_date": min((r["trade_date"] for r in records), default=None),
            "max_date": max((r["trade_date"] for r in records), default=None),
        }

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

    results: list[tuple[bool, str]] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*), MIN(trade_date), MAX(trade_date), "
                "COUNT(DISTINCT symbol), SUM(amount) FROM trades"
            )
            total, min_date, max_date, symbols, amount = cur.fetchone()
            cur.execute("SELECT side, COUNT(*), COALESCE(SUM(amount),0) FROM trades GROUP BY side")
            by_side = {row[0]: (int(row[1]), float(row[2])) for row in cur.fetchall()}
            cur.execute(
                "SELECT COALESCE(SUM(commission),0)+COALESCE(SUM(stamp_tax),0)"
                "+COALESCE(SUM(transfer_fee),0)+COALESCE(SUM(other_fee),0) FROM trades"
            )
            fee = float(cur.fetchone()[0])
            cur.execute("SELECT fingerprint, COUNT(*) c FROM trades GROUP BY fingerprint HAVING c > 1 LIMIT 5")
            dup = cur.fetchall()
            cur.execute("SELECT COUNT(*) FROM trades WHERE symbol IS NULL OR symbol='' OR trade_date IS NULL")
            empty_key = int(cur.fetchone()[0])
            cur.execute(
                "SELECT LEFT(trade_date,4) y, COUNT(*) FROM trades GROUP BY y ORDER BY y"
            )
            by_year = [(str(row[0]), int(row[1])) for row in cur.fetchall()]
    finally:
        conn.close()

    src = source_stats()
    total = int(total or 0)

    def check(ok: bool, label: str, detail: str) -> None:
        results.append((ok, f"[{'PASS' if ok else 'FAIL'}] {label}：{detail}"))

    check(total == src["count"], "总条数", f"库 {total} / 源 {src['count']}")
    check(
        str(min_date) == str(src["min_date"]) and str(max_date) == str(src["max_date"]),
        "日期范围",
        f"库 {min_date} ~ {max_date} / 源 {src['min_date']} ~ {src['max_date']}",
    )
    for side, label in (("buy", "买入"), ("sell", "卖出"), ("other", "其他")):
        db_count, db_amount = by_side.get(side, (0, 0.0))
        src_count = src[side]
        check(db_count == src_count, f"{label}笔数", f"库 {db_count} / 源 {src_count}")
        if side in ("buy", "sell"):
            src_amount = src[f"{side}_amount"]
            check(
                abs(db_amount - src_amount) < 0.01,
                f"{label}成交额",
                f"库 {db_amount:,.2f} / 源 {src_amount:,.2f}",
            )
    check(abs(fee - src["fee"]) < 0.01, "费用合计", f"库 {fee:,.2f} / 源 {src['fee']:,.2f}")
    check(int(symbols or 0) == src["symbols"], "标的数", f"库 {symbols} / 源 {src['symbols']}")
    check(not dup, "重复指纹", "无" if not dup else f"{len(dup)} 组重复")
    check(empty_key == 0, "空代码/空日期", f"{empty_key} 条")

    print(f"=== 导入校验 · {database}.trades ===")
    for _, line in results:
        print(line)
    print("\n年度分布：" + " · ".join(f"{year}:{count}" for year, count in by_year))
    failed = [line for ok, line in results if not ok]
    print("\n结论：" + ("全部通过" if not failed else f"{len(failed)} 项不一致，见上方 FAIL"))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
