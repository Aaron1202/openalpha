"""行情增量更新（market_data）的回归测试：抓取解析、parquet 合并、入库与 Web 任务。"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from openalpha import market_data as md
from openalpha.database import LocalDatabase


def _has_parquet_stack() -> bool:
    try:
        import pandas  # noqa: F401
        import pyarrow  # noqa: F401
    except Exception:
        return False
    return True


HAS_PARQUET = _has_parquet_stack()


def _rows(symbol: str, dates_closes: list[tuple[str, float]]) -> list[dict[str, object]]:
    return [
        {
            "code": symbol,
            "date": day,
            "open": close - 0.5,
            "close": close,
            "high": close + 1.0,
            "low": close - 1.0,
            "volume": 1000.0,
            "amount": None,
        }
        for day, close in dates_closes
    ]


class NormalizeSymbolTests(unittest.TestCase):
    def test_accepts_common_formats(self) -> None:
        self.assertEqual(md.normalize_symbol("600519"), "sh600519")
        self.assertEqual(md.normalize_symbol("600519.SH"), "sh600519")
        self.assertEqual(md.normalize_symbol("sh600519"), "sh600519")
        self.assertEqual(md.normalize_symbol("SZ000001"), "sz000001")
        self.assertEqual(md.normalize_symbol("000001"), "sz000001")
        self.assertEqual(md.normalize_symbol("830799"), "bj830799")
        self.assertEqual(md.normalize_symbol(" 688981 "), "sh688981")

    def test_rejects_unusable_input(self) -> None:
        for raw in ("", None, "abc", "60051", "sh60051x", "6005190"):
            self.assertIsNone(md.normalize_symbol(raw), raw)


class SecidMarketTests(unittest.TestCase):
    def test_explicit_market_disambiguates_bare_code(self) -> None:
        from openalpha.providers.quote import secid_for

        self.assertEqual(secid_for("000001", "sh"), "1.000001")  # 上证指数
        self.assertEqual(secid_for("000001", "sz"), "0.000001")  # 平安银行
        self.assertEqual(secid_for("600519", "sh"), "1.600519")
        self.assertEqual(secid_for("399001"), "0.399001")  # 深证成指
        self.assertEqual(secid_for("399006"), "0.399006")  # 创业板指


class ParseQfqRowsTests(unittest.TestCase):
    def test_tencent_column_order_is_date_open_close_high_low_volume(self) -> None:
        rows = [["2026-11-27", "1469.99", "1472.36", "1481.41", "1452.99", "39808"]]
        parsed, gaps = md.parse_qfq_rows(rows, "sh600519")
        self.assertEqual(gaps, [])
        bar = parsed[0]
        self.assertEqual(bar["date"], "2026-11-27")
        self.assertAlmostEqual(bar["open"], 1469.99)
        self.assertAlmostEqual(bar["close"], 1472.36)
        self.assertAlmostEqual(bar["high"], 1481.41)
        self.assertAlmostEqual(bar["low"], 1452.99)
        self.assertAlmostEqual(bar["volume"], 39808.0)
        # 源接口不含成交额：留空而不是估算或补零
        self.assertIsNone(bar["amount"])

    def test_invalid_rows_are_skipped_with_gaps(self) -> None:
        rows = [
            ["2026-11-27", "10", "10.5", "11", "9.5", "100"],
            ["short-row", "1", "1"],
            ["2026-11-28", "0", "0", "0", "0", "0"],
            ["2026-11-29", "10", "11", "9", "9.5", "100"],  # high < low
            ["not-a-date", "10", "10.5", "11", "9.5", "100"],
            "not-a-row",
        ]
        parsed, gaps = md.parse_qfq_rows(rows, "sz000001")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["date"], "2026-11-27")
        self.assertGreaterEqual(len(gaps), 4)


class FetchDayKlineTests(unittest.TestCase):
    @staticmethod
    def _opener(payload: dict[str, object]):
        def opener(url: str, timeout: float) -> bytes:
            assert "param=sh600519,day" in url
            return json.dumps(payload).encode("utf-8")

        return opener

    def test_parses_payload_through_injected_opener(self) -> None:
        payload = {
            "data": {
                "sh600519": {
                    "qfqday": [
                        ["2026-11-26", "1470", "1469", "1473", "1456", "32408"],
                        ["2026-11-27", "1469.99", "1472.36", "1481.41", "1452.99", "39808"],
                    ]
                }
            }
        }
        rows, gaps = md.fetch_day_kline(
            "600519", 5, source="tencent", opener=self._opener(payload)
        )
        self.assertEqual([row["date"] for row in rows], ["2026-11-26", "2026-11-27"])
        self.assertEqual(rows[-1]["code"], "sh600519")
        self.assertEqual(gaps, [])

    def test_empty_payload_raises_instead_of_filling(self) -> None:
        with self.assertRaises(md.MarketDataError):
            md.fetch_day_kline(
                "600519", 5, source="tencent", opener=self._opener({"data": {}})
            )

    def test_invalid_json_raises(self) -> None:
        with self.assertRaises(md.MarketDataError):
            md.fetch_day_kline(
                "600519", 5, source="tencent", opener=lambda url, timeout: b"<html>502</html>"
            )

    def test_unknown_source_rejected(self) -> None:
        with self.assertRaises(ValueError):
            md.fetch_day_kline("600519", 5, source="yahoo")

    def test_rejects_unknown_symbol_and_bad_days(self) -> None:
        with self.assertRaises(md.MarketDataError):
            md.fetch_day_kline("not-a-code", 5)
        with self.assertRaises(ValueError):
            md.fetch_day_kline("600519", 0)


@unittest.skipUnless(HAS_PARQUET, "需要 pandas + pyarrow")
class ParquetUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="oa-md-"))
        self.data_root = self.tmp / "data"
        self.data_root.mkdir()
        self.project = self.tmp / "project"
        (self.project / ".openalpha").mkdir(parents=True)
        self.live = self.data_root / md.LIVE_FILE
        self._seed_live()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _seed_live(self) -> None:
        import pandas as pd

        frame = pd.DataFrame(
            _rows("sh600519", [("2026-11-25", 1450.0), ("2026-11-26", 1460.0)])
            + _rows("sz000001", [("2026-11-26", 10.0)])
        )
        frame["date"] = pd.to_datetime(frame["date"]).astype("datetime64[us]")
        frame.to_parquet(self.live, index=False)

    def test_updates_only_existing_symbols(self) -> None:
        seen: list[str] = []

        def fetcher(symbol: str, days: int):
            seen.append(symbol)
            return _rows(symbol, [("2026-11-27", 1472.36)]), []

        report = md.update_parquet(self.data_root, fetcher=fetcher, workers=2)
        self.assertEqual(sorted(seen), ["sh600519", "sz000001"])
        self.assertEqual(report["symbols_requested"], 2)
        self.assertEqual(report["symbols_ok"], 2)
        self.assertEqual(report["last_date"], "2026-11-27")
        self.assertEqual(report["amount"], "source")
        self.assertEqual(report["source"], md.SOURCE_EASTMONEY)

        import pandas as pd

        merged = pd.read_parquet(self.live)
        # 旧 3 行（sh600519 两天 + sz000001 一天）+ 两只各新增 1 天
        self.assertEqual(len(merged), 5)
        dates = merged[merged["code"] == "sh600519"]["date"].astype(str).str[:10].tolist()
        self.assertIn("2026-11-27", dates)
        self.assertEqual(len(dates), 3)

    def test_failed_symbol_keeps_old_rows_and_reports(self) -> None:
        def fetcher(symbol: str, days: int):
            if symbol == "sz000001":
                raise md.MarketDataError("接口不可达")
            return _rows(symbol, [("2026-11-27", 1472.36)]), []

        report = md.update_parquet(self.data_root, fetcher=fetcher, workers=2)
        self.assertEqual(report["symbols_ok"], 1)
        self.assertEqual(report["symbols_failed"], 1)
        self.assertTrue(any("sz000001" in item for item in report["failed"]))

        import pandas as pd

        merged = pd.read_parquet(self.live)
        # 失败标的的历史行原样保留，没有被删除也没有被填充
        self.assertEqual(len(merged[merged["code"] == "sz000001"]), 1)
        self.assertEqual(len(merged[merged["code"] == "sh600519"]), 3)

    def test_all_failed_does_not_touch_file(self) -> None:
        before = self.live.read_bytes()

        def fetcher(symbol: str, days: int):
            raise md.MarketDataError("全部失败")

        with self.assertRaises(md.MarketDataError):
            md.update_parquet(self.data_root, fetcher=fetcher, workers=2)
        self.assertEqual(self.live.read_bytes(), before)
        self.assertFalse(self.live.with_suffix(".parquet.tmp").exists())

    def test_refresh_replaces_live_file(self) -> None:
        def fetcher(symbol: str, days: int):
            return _rows(symbol, [("2026-11-27", 1500.0)]), []

        report = md.update_parquet(self.data_root, fetcher=fetcher, workers=2, refresh=True)
        self.assertEqual(report["rows_written"], 2)
        self.assertEqual(report["first_date"], "2026-11-27")

    def test_estimate_amount_is_opt_in(self) -> None:
        def fetcher(symbol: str, days: int):
            return _rows(symbol, [("2026-11-27", 100.0)]), []

        # 腾讯源没有成交额，需要显式开启估算
        report = md.update_parquet(
            self.data_root,
            fetcher=fetcher,
            workers=1,
            refresh=True,
            source="tencent",
            estimate_amount=True,
        )
        self.assertEqual(report["amount"], "estimated")
        import pandas as pd

        merged = pd.read_parquet(self.live)
        self.assertTrue((merged["amount"] > 0).all())

    def test_eastmoney_source_ignores_estimate_amount(self) -> None:
        def fetcher(symbol: str, days: int):
            return _rows(symbol, [("2026-11-27", 100.0)]), []

        report = md.update_parquet(
            self.data_root, fetcher=fetcher, workers=1, refresh=True, estimate_amount=True
        )
        self.assertEqual(report["amount"], "source")
        self.assertTrue(any("已忽略" in gap for gap in report["gaps"]))

    def test_sync_database_adds_rows_and_reports_window(self) -> None:
        db_path = self.tmp / "db.sqlite"
        db = LocalDatabase(db_path)
        try:
            db.import_kline_rows(
                [
                    {
                        "symbol": "sh600519",
                        "date": "2026-11-26",
                        "open": 1458,
                        "high": 1475,
                        "low": 1456,
                        "close": 1460,
                        "volume": 30000,
                    }
                ],
                source=md.SOURCE,
            )

            def fetcher(symbol: str, days: int):
                return _rows(symbol, [("2026-11-27", 1472.36)]), []

            report = md.sync_database(
                db,
                self.data_root,
                project_root=self.project,
                fetcher=fetcher,
                workers=2,
                window_days=30,
            )
            self.assertIsNotNone(report["catalog"])
            self.assertEqual(report["database"]["kline_rows_before"], 1)
            self.assertGreaterEqual(report["database"]["kline_rows_after"], 3)
            self.assertEqual(report["database"]["latest_after"], "2026-11-27")
            self.assertEqual(report["import"]["replace"], True)
            # 重复更新不应继续膨胀
            again = md.sync_database(
                db, self.data_root, project_root=self.project, fetcher=fetcher, workers=2
            )
            self.assertEqual(again["database"]["new_rows"], 0)
        finally:
            db.close()


class KlineCoverageViewTests(unittest.TestCase):
    def test_multi_source_rows_do_not_inflate_bars(self) -> None:
        db = LocalDatabase(":memory:")
        try:
            bar = {
                "symbol": "sh600519",
                "date": "2026-11-27",
                "open": 1469.99,
                "high": 1481.41,
                "low": 1452.99,
                "close": 1472.36,
                "volume": 39808,
            }
            db.import_kline_rows([bar], source="源A")
            db.import_kline_rows([bar], source="源B")
            row = db.query("SELECT * FROM v_kline_coverage")["rows"][0]
            # 同一天两个来源：交易日数仍为 1，行数与来源数各为 2
            self.assertEqual(row["bars"], 1)
            self.assertEqual(row["rows_total"], 2)
            self.assertEqual(row["sources"], 2)
        finally:
            db.close()


class WebUpdateJobTests(unittest.TestCase):
    def test_memory_database_is_rejected(self) -> None:
        from openalpha.web import WebApp

        app = WebApp(root=Path(tempfile.mkdtemp(prefix="oa-web-")), db=LocalDatabase(":memory:"))
        status, payload = app.api("GET", "/api/db/update-kline")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "idle")
        status, payload = app.api("POST", "/api/db/update-kline", b"{}")
        self.assertEqual(status, 400)
        self.assertIn("内存", payload["error"])

    def test_background_job_reports_progress_and_done(self) -> None:
        from openalpha.web import WebApp

        tmp = Path(tempfile.mkdtemp(prefix="oa-web-job-"))
        db = LocalDatabase(tmp / "db.sqlite")
        app = WebApp(root=tmp, db=db)
        fake_report = {
            "source": md.SOURCE,
            "quality": "secondary",
            "live_file": str(tmp / md.LIVE_FILE),
            "symbols_requested": 3,
            "symbols_ok": 3,
            "symbols_failed": 0,
            "rows_written": 12,
            "symbols_in_file": 3,
            "first_date": "2026-01-01",
            "last_date": "2026-11-27",
            "amount": "omitted",
            "elapsed_seconds": 0.1,
            "failed": [],
            "gaps": ["gap"],
            "disclaimer": md.MARKET_DISCLAIMER,
            "database": {
                "since": "2026-10-28",
                "full": False,
                "window_days": 30,
                "kline_rows_before": 0,
                "kline_rows_after": 12,
                "new_rows": 12,
                "latest_before": None,
                "latest_after": "2026-11-27",
            },
            "import": {"rows_written": 12, "rows_skipped": 0},
        }
        try:
            with patch.object(md, "sync_database", return_value=fake_report):
                status, payload = app.api("POST", "/api/db/update-kline", b"{}")
                self.assertEqual(status, 202)
                self.assertTrue(payload["started"])
                deadline = time.time() + 5
                seen = payload["job"]
                while time.time() < deadline:
                    _, seen = app.api("GET", "/api/db/update-kline")
                    if seen["status"] != "running":
                        break
                    time.sleep(0.02)
                self.assertEqual(seen["status"], "done")
                self.assertEqual(seen["report"]["database"]["new_rows"], 12)
                # 完成后允许再次启动
                status, again = app.api("POST", "/api/db/update-kline", b"{}")
                self.assertEqual(status, 202)
                self.assertTrue(again["started"])
        finally:
            db.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_failed_job_records_error(self) -> None:
        from openalpha.web import WebApp

        tmp = Path(tempfile.mkdtemp(prefix="oa-web-fail-"))
        db = LocalDatabase(tmp / "db.sqlite")
        app = WebApp(root=tmp, db=db)
        try:
            with patch.object(md, "sync_database", side_effect=RuntimeError("网络不可用")):
                app.api("POST", "/api/db/update-kline", b"{}")
                deadline = time.time() + 5
                job = {"status": "running"}
                while time.time() < deadline:
                    _, job = app.api("GET", "/api/db/update-kline")
                    if job["status"] != "running":
                        break
                    time.sleep(0.02)
                self.assertEqual(job["status"], "failed")
                self.assertIn("网络不可用", job["error"])
        finally:
            db.close()
            shutil.rmtree(tmp, ignore_errors=True)


class CliMarketUpdateTests(unittest.TestCase):
    def test_dry_run_reports_without_network(self) -> None:
        from contextlib import redirect_stdout
        from io import StringIO

        from openalpha import cli

        if not HAS_PARQUET:
            self.skipTest("需要 pandas + pyarrow")
        tmp = Path(tempfile.mkdtemp(prefix="oa-cli-md-"))
        data = tmp / "data"
        data.mkdir()
        import pandas as pd

        frame = pd.DataFrame(_rows("sh600519", [("2026-11-26", 1460.0)]))
        frame["date"] = pd.to_datetime(frame["date"]).astype("datetime64[us]")
        frame.to_parquet(data / md.LIVE_FILE, index=False)
        db_path = tmp / "db.sqlite"
        LocalDatabase(db_path).close()
        buffer = StringIO()
        try:
            with redirect_stdout(buffer):
                code = cli.main(
                    [
                        "market-update",
                        "--dry-run",
                        "--data-root",
                        str(data),
                        "--root",
                        str(tmp),
                        "--db",
                        str(db_path),
                    ]
                )
            self.assertEqual(code, 0)
            text = buffer.getvalue()
            self.assertIn("待更新标的 1 只", text)
            self.assertIn("dry-run", text)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
