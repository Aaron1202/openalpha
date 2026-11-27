"""本地行情库导入（parquet → SQLite）的回归测试。

测试分两层：
- 纯标准库部分（批量行导入、代码规范化、覆盖率视图）始终运行；
- parquet 读取部分依赖 pyarrow，缺依赖时自动跳过（CI 与精简环境友好）。
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

from openalpha import cli
from openalpha.database import (
    LOCAL_KLINE_SOURCE,
    LocalDatabase,
    scan_kline_parquet,
)


def has_pyarrow() -> bool:
    try:
        import pyarrow.parquet  # noqa: F401
    except Exception:
        return False
    return True


def sample_rows() -> list[dict[str, object]]:
    return [
        {
            "symbol": "sh600519", "date": "2026-11-27",
            "open": 1460.0, "high": 1480.0, "low": 1455.0,
            "close": 1472.36, "volume": 30000, "amount": 4.4e9,
        },
        {
            "code": "600519.SH", "date": "2026-11-26",
            "open": 1450.0, "high": 1465.0, "low": 1448.0,
            "close": 1460.0, "volume": 28000,
        },
        {
            "symbol": "sz000001", "trade_date": "20261125",
            "open": 10.0, "high": 10.5, "low": 9.9,
            "close": 10.2, "volume": 1000,
        },
    ]


class KlineRowsImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-kline-")
        self.root = Path(self.tmp.name)
        self.db = LocalDatabase(self.root / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_import_normalizes_symbols_and_dates(self) -> None:
        result = self.db.import_kline_rows(sample_rows(), batch_size=2)
        self.assertEqual(result["schema_version"], "openalpha.database/kline-import-v1")
        self.assertEqual(result["rows_read"], 3)
        self.assertEqual(result["rows_inserted"], 3)
        self.assertEqual(result["rows_skipped"], 0)
        self.assertEqual(result["symbols"], 2)
        self.assertEqual(result["first_date"], "2026-11-25")
        self.assertEqual(result["last_date"], "2026-11-27")
        self.assertEqual(result["source"], LOCAL_KLINE_SOURCE)
        self.assertEqual(result["quality"], "secondary")
        symbols = {
            row["symbol"]
            for row in self.db.query("SELECT DISTINCT symbol FROM kline_bars")["rows"]
        }
        self.assertEqual(symbols, {"sh600519", "sz000001"})

    def test_import_is_idempotent(self) -> None:
        self.db.import_kline_rows(sample_rows())
        again = self.db.import_kline_rows(sample_rows())
        self.assertEqual(again["rows_inserted"], 0)
        self.assertEqual(again["rows_duplicate"], 3)
        self.assertEqual(self.db.stats()["tables"]["kline_bars"], 3)

    def test_invalid_rows_are_skipped_with_gaps(self) -> None:
        rows = [
            {"symbol": "bad", "date": "2026-11-24", "open": 1, "high": 1,
             "low": 1, "close": 1, "volume": 1},
            {"symbol": "sh600000", "date": "2026-11-24", "open": 1, "high": 0.5,
             "low": 1, "close": 1, "volume": 1},
            {"symbol": "sh600001", "date": "2026-11-24", "open": 1, "high": 2,
             "low": 1, "close": 1.5, "volume": -1},
            {"symbol": "sh600002", "date": "2026-11-24", "open": None, "high": 2,
             "low": 1, "close": 1.5, "volume": 10},
            {"symbol": "sh600003", "date": "not-a-date", "open": 1, "high": 2,
             "low": 1, "close": 1.5, "volume": 10},
            "not-a-dict",
        ]
        result = self.db.import_kline_rows(rows)
        self.assertEqual(result["rows_read"], 6)
        self.assertEqual(result["rows_inserted"], 0)
        self.assertEqual(result["rows_skipped"], 6)
        self.assertTrue(result["gaps"])
        self.assertEqual(self.db.stats()["tables"]["kline_bars"], 0)

    def test_rejects_unknown_quality(self) -> None:
        with self.assertRaises(ValueError):
            self.db.import_kline_rows(sample_rows(), quality="made-up")
        with self.assertRaises(ValueError):
            self.db.import_kline_rows(sample_rows(), batch_size=0)

    def test_coverage_view(self) -> None:
        self.db.import_kline_rows(sample_rows())
        rows = self.db.query(
            "SELECT * FROM v_kline_coverage ORDER BY symbol"
        )["rows"]
        self.assertEqual([row["symbol"] for row in rows], ["sh600519", "sz000001"])
        by_symbol = {row["symbol"]: row for row in rows}
        self.assertEqual(by_symbol["sh600519"]["bars"], 2)
        self.assertEqual(by_symbol["sh600519"]["first_date"], "2026-11-26")
        self.assertEqual(by_symbol["sh600519"]["last_date"], "2026-11-27")
        self.assertEqual(by_symbol["sh600519"]["sources"], 1)

    def test_save_kline_normalizes_symbol(self) -> None:
        bars = [{"date": "2026-11-27", "open": 1, "high": 2, "low": 0.5,
                 "close": 1.5, "volume": 100}]
        self.assertEqual(self.db.save_kline("600519", bars, source="测试源"), 1)
        row = self.db.query("SELECT symbol FROM kline_bars")["rows"][0]
        self.assertEqual(row["symbol"], "sh600519")

    def test_normalize_kline_symbols_merges_legacy_rows(self) -> None:
        bars = [{"date": "2026-11-27", "open": 1, "high": 2, "low": 0.5,
                 "close": 1.5, "volume": 100}]
        # 直接写入裸代码，模拟历史数据
        with self.db._transaction() as conn:  # noqa: SLF001 - 测试需要构造历史状态
            conn.execute(
                """INSERT INTO kline_bars
                (symbol, trade_date, source, open, high, low, close, volume, amount, as_of, quality)
                VALUES ('600519', '2026-11-27', '旧来源', 1, 2, 0.5, 1.5, 100, 0, '2026-11-27', 'secondary')"""
            )
        dry = self.db.normalize_kline_symbols(dry_run=True)
        self.assertEqual(dry["legacy_symbols"], 1)
        self.assertEqual(dry["rows_migrated"], 1)
        self.assertEqual(self.db.query("SELECT COUNT(*) AS n FROM kline_bars")["rows"][0]["n"], 1)

        result = self.db.normalize_kline_symbols()
        self.assertEqual(result["normalized_symbols"], 1)
        self.assertEqual(result["mapping"], ["600519->sh600519"])
        rows = self.db.query("SELECT symbol, source FROM kline_bars")["rows"]
        self.assertEqual(rows, [{"symbol": "sh600519", "source": "旧来源"}])
        self.assertIn("kline_symbols_normalized", [item["event_type"] for item in self.db.recent_events(5)])

    def test_normalize_keeps_unrecognized_symbols(self) -> None:
        with self.db._transaction() as conn:  # noqa: SLF001
            conn.execute(
                """INSERT INTO kline_bars
                (symbol, trade_date, source, open, high, low, close, volume, amount, as_of, quality)
                VALUES ('00700.HK', '2026-11-27', '旧来源', 1, 2, 0.5, 1.5, 100, 0, '2026-11-27', 'secondary')"""
            )
        result = self.db.normalize_kline_symbols()
        self.assertEqual(result["normalized_symbols"], 0)
        self.assertTrue(result["gaps"])
        self.assertEqual(self.db.query("SELECT symbol FROM kline_bars")["rows"][0]["symbol"], "00700.HK")


@unittest.skipUnless(has_pyarrow(), "需要 pyarrow 才能读写 parquet")
class KlineParquetImportTests(unittest.TestCase):
    def setUp(self) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        self.tmp = tempfile.TemporaryDirectory(prefix="oa-parquet-")
        self.root = Path(self.tmp.name)
        self.parquet = self.root / "sample.parquet"
        table = pa.table(
            {
                "date": pa.array(
                    [date(2026, 11, 25), date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 28)],
                    type=pa.date32(),
                ),
                "open": [10.0, 10.2, 10.4, 10.6],
                "high": [10.6, 10.8, 11.0, 11.2],
                "low": [9.8, 10.0, 10.2, 10.4],
                "close": [10.4, 10.6, 10.8, 11.0],
                "volume": [1000, 1100, 1200, 1300],
                "amount": [1.0e4, 1.1e4, 1.2e4, 1.3e4],
                "code": ["sh600519"] * 4,
            }
        )
        pq.write_table(table, self.parquet)
        self.db = LocalDatabase(self.root / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_scan_reports_shape(self) -> None:
        info = scan_kline_parquet(self.parquet)
        self.assertEqual(info["rows"], 4)
        self.assertEqual(info["symbols"], 1)
        self.assertEqual(info["first_date"], "2026-11-25")
        self.assertEqual(info["last_date"], "2026-11-28")
        self.assertIn("code", info["columns"])

    def test_import_with_filters(self) -> None:
        result = self.db.import_kline_parquet(
            self.parquet, since="2026-11-26", until="2026-11-27"
        )
        self.assertEqual(result["rows_read"], 2)
        self.assertEqual(result["rows_inserted"], 2)
        dates = [
            row["trade_date"]
            for row in self.db.query("SELECT trade_date FROM kline_bars ORDER BY trade_date")["rows"]
        ]
        self.assertEqual(dates, ["2026-11-26", "2026-11-27"])

    def test_import_symbol_filter_and_max_rows(self) -> None:
        skipped = self.db.import_kline_parquet(self.parquet, symbols=["sz000001"])
        self.assertEqual(skipped["rows_inserted"], 0)
        limited = self.db.import_kline_parquet(self.parquet, max_rows=2)
        self.assertEqual(limited["rows_inserted"], 2)

    def test_import_is_idempotent(self) -> None:
        first = self.db.import_kline_parquet(self.parquet)
        second = self.db.import_kline_parquet(self.parquet)
        self.assertEqual(first["rows_inserted"], 4)
        self.assertEqual(second["rows_inserted"], 0)
        self.assertEqual(second["rows_duplicate"], 4)

    def test_missing_columns_are_rejected(self) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        broken = self.root / "broken.parquet"
        pq.write_table(pa.table({"date": [date(2026, 11, 27)], "close": [1.0]}), broken)
        with self.assertRaises(ValueError):
            self.db.import_kline_parquet(broken)


class KlineCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-kline-cli-")
        self.root = Path(self.tmp.name)
        self.db_path = str(self.root / "test.db")
        db = LocalDatabase(self.db_path)
        with db._transaction() as conn:  # noqa: SLF001 - 构造历史裸代码
            conn.execute(
                """INSERT INTO kline_bars
                (symbol, trade_date, source, open, high, low, close, volume, amount, as_of, quality)
                VALUES ('600519', '2026-11-27', '旧来源', 1, 2, 0.5, 1.5, 100, 0, '2026-11-27', 'secondary')"""
            )
        db.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, *argv: str) -> tuple[int, str]:
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["db", *argv, "--db", self.db_path])
        return code, output.getvalue()

    def test_normalize_kline_cli(self) -> None:
        code, text = self._run("normalize-kline", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("待规范代码 1 个", text)
        self.assertIn("dry-run", text)
        code, text = self._run("normalize-kline")
        self.assertEqual(code, 0)
        self.assertIn("600519->sh600519", text)
        code, text = self._run("normalize-kline")
        self.assertEqual(code, 0)
        self.assertIn("待规范代码 0 个", text)

    def test_normalize_kline_cli_json(self) -> None:
        code, text = self._run("normalize-kline", "--json")
        self.assertEqual(code, 0)
        payload = json.loads(text)
        self.assertEqual(payload["schema_version"], "openalpha.database/normalize-kline-v1")
        self.assertEqual(payload["normalized_symbols"], 1)


if __name__ == "__main__":
    unittest.main()
