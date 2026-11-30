#!/usr/bin/env python3
"""把 out/import/trades.json 的对账单成交记录导入本地 MySQL。

用法：

    export MYSQL_PASSWORD='***'          # 不写入任何文件
    python3 scripts/import_trades_mysql.py
    python3 scripts/import_trades_mysql.py --dry-run

连接参数全部来自环境变量，默认本机 root：

    MYSQL_HOST=127.0.0.1  MYSQL_PORT=3306  MYSQL_USER=root  MYSQL_PASSWORD=...
    MYSQL_DB=openalpha_trades

幂等：按 fingerprint（成交唯一键的 SHA1）去重，重复执行只补新增。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path

try:
    import pymysql
except ImportError:  # pragma: no cover
    print("缺少 pymysql：python3 -m pip install pymysql", file=sys.stderr)
    raise SystemExit(2)

DDL_TRADES = """
CREATE TABLE IF NOT EXISTS trades (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  fingerprint CHAR(40) NOT NULL,
  trade_date DATE NOT NULL,
  symbol VARCHAR(8) NOT NULL,
  name VARCHAR(32) NOT NULL DEFAULT '',
  business VARCHAR(64) NOT NULL DEFAULT '',
  side ENUM('buy','sell','other') NOT NULL,
  price DECIMAL(14,4) NULL,
  quantity DECIMAL(18,2) NULL,
  amount DECIMAL(18,2) NULL,
  share_balance DECIMAL(18,2) NULL,
  commission DECIMAL(14,2) NULL,
  stamp_tax DECIMAL(14,2) NULL,
  transfer_fee DECIMAL(14,2) NULL,
  other_fee DECIMAL(14,2) NULL,
  cash_change DECIMAL(18,2) NULL,
  cash_balance DECIMAL(18,2) NULL,
  order_no VARCHAR(32) NOT NULL DEFAULT '',
  trade_no VARCHAR(32) NOT NULL DEFAULT '',
  order_price DECIMAL(14,4) NULL,
  order_quantity DECIMAL(18,2) NULL,
  shareholder_code VARCHAR(32) NOT NULL DEFAULT '',
  fund_account VARCHAR(32) NOT NULL DEFAULT '',
  currency VARCHAR(8) NOT NULL DEFAULT '',
  note VARCHAR(255) NOT NULL DEFAULT '',
  source_file VARCHAR(128) NOT NULL DEFAULT '',
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_fingerprint (fingerprint),
  KEY idx_trade_date (trade_date),
  KEY idx_symbol (symbol),
  KEY idx_side_date (side, trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

DDL_BATCHES = """
CREATE TABLE IF NOT EXISTS import_batches (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  batch_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  source VARCHAR(128) NOT NULL DEFAULT '',
  total_rows INT NOT NULL DEFAULT 0,
  inserted INT NOT NULL DEFAULT 0,
  skipped INT NOT NULL DEFAULT 0,
  min_date DATE NULL,
  max_date DATE NULL,
  note VARCHAR(255) NOT NULL DEFAULT '',
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

COLUMNS = [
    "fingerprint", "trade_date", "symbol", "name", "business", "side",
    "price", "quantity", "amount", "share_balance", "commission", "stamp_tax",
    "transfer_fee", "other_fee", "cash_change", "cash_balance", "order_no",
    "trade_no", "order_price", "order_quantity", "shareholder_code",
    "fund_account", "currency", "note", "source_file",
]
PLACEHOLDER = "(" + ", ".join(["%s"] * len(COLUMNS)) + ")"
INSERT_SQL = (
    f"INSERT INTO trades ({', '.join(COLUMNS)}) VALUES {PLACEHOLDER} "
    "ON DUPLICATE KEY UPDATE name=VALUES(name), business=VALUES(business), "
    "share_balance=VALUES(share_balance), cash_balance=VALUES(cash_balance)"
)


def fingerprint(record: dict) -> str:
    key = "|".join(
        str(record.get(name)) for name in
        ("trade_date", "symbol", "side", "trade_no", "quantity", "price", "cash_change")
    )
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def env(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value in (None, "") else str(value)


def connect(*, db: str | None):
    return pymysql.connect(
        host=env("MYSQL_HOST", "127.0.0.1"),
        port=int(env("MYSQL_PORT", "3306")),
        user=env("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        database=db,
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=8,
    )


def load_records(path: Path) -> list[dict]:
    if not path.is_file():
        raise SystemExit(f"找不到 {path}；先运行对账单清洗步骤")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise SystemExit(f"{path} 不是非空数组")
    return [item for item in data if isinstance(item, dict)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对账单成交记录导入本地 MySQL")
    parser.add_argument("--input", default="out/import/trades.json")
    parser.add_argument("--dry-run", action="store_true", help="只建表并统计，不写入")
    parser.add_argument("--ask-password", action="store_true", help="运行时交互输入密码（不回显、不进 shell 历史）")
    parser.add_argument("--user", help="MySQL 用户，默认取 MYSQL_USER 或 root")
    parser.add_argument("--database", help="目标库名，默认取 MYSQL_DB 或 openalpha_trades")
    args = parser.parse_args(argv)

    if args.ask_password:
        import getpass

        os.environ["MYSQL_PASSWORD"] = getpass.getpass("MySQL 密码（无密码直接回车）：")
    if args.user:
        os.environ["MYSQL_USER"] = args.user
    if args.database:
        os.environ["MYSQL_DB"] = args.database

    records = load_records(Path(args.input))
    database = env("MYSQL_DB", "openalpha_trades")
    print(f"读取 {len(records)} 条 · 目标 MySQL {env('MYSQL_HOST','127.0.0.1')}:{env('MYSQL_PORT','3306')} / {database}")

    try:
        server = connect(db=None)
    except pymysql.MySQLError as exc:
        print(f"连接失败：{exc}", file=sys.stderr)
        return 2
    with server.cursor() as cur:
        cur.execute(
            f"CREATE DATABASE IF NOT EXISTS `{database}` "
            "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
    server.commit()
    server.close()

    conn = connect(db=database)
    try:
        with conn.cursor() as cur:
            cur.execute(DDL_TRADES)
            cur.execute(DDL_BATCHES)
        conn.commit()

        before = 0
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM trades")
            before = int(cur.fetchone()[0])

        payload = [
            tuple(
                fingerprint(record) if column == "fingerprint"
                else (record.get(column) if record.get(column) not in ("",) else None)
                if column not in ("name", "business", "order_no", "trade_no", "shareholder_code", "fund_account", "currency", "note", "source_file")
                else (record.get(column) or "")
                for column in COLUMNS
            )
            for record in records
        ]

        if args.dry_run:
            print(f"dry-run：表已就绪，现有 {before} 行，待写入 {len(payload)} 条（未写入）")
            return 0

        inserted = 0
        chunk = 500
        with conn.cursor() as cur:
            for start in range(0, len(payload), chunk):
                batch = payload[start:start + chunk]
                cur.executemany(INSERT_SQL, batch)
                inserted += cur.rowcount if cur.rowcount > 0 else 0
            dates = sorted(record["trade_date"] for record in records)
            cur.execute(
                "INSERT INTO import_batches (source, total_rows, inserted, skipped, min_date, max_date, note) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    Path(args.input).name, len(records), inserted,
                    len(records) - inserted, dates[0], dates[-1],
                    "对账单 xls 清洗后导入",
                ),
            )
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM trades")
            after = int(cur.fetchone()[0])
            cur.execute("SELECT side, COUNT(*), SUM(amount) FROM trades GROUP BY side")
            summary = cur.fetchall()
    finally:
        conn.close()

    print(f"完成：导入前 {before} 行 → 导入后 {after} 行（本次写入 {after - before} 行）")
    for side, count, amount in summary:
        print(f"  {side}: {count} 条 · 成交额 {float(amount or 0):,.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
