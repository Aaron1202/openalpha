"""本地行情库 provider / catalog 的单元测试：只用临时目录造 parquet，不依赖本机大文件。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from openalpha import screener
from openalpha.providers import DataUnavailable
from openalpha.providers.local import LocalKlineProvider, normalize_local_code
from openalpha.providers.local_catalog import LocalCatalog, build_catalog, catalog_is_fresh


def _bars(days: int, start: float = 10.0, end_date: str = "2026-09-16") -> list[tuple]:
    rows = []
    cursor = date.fromisoformat(end_date) - timedelta(days=days - 1)
    price = start
    for index in range(days):
        close = round(price + index * 0.05, 4)
        rows.append(
            (
                datetime.combine(
                    date.fromisoformat(end_date) - timedelta(days=days - 1 - index),
                    time(),
                ),
                round(close - 0.1, 4),
                round(close + 0.2, 4),
                round(close - 0.3, 4),
                close,
                float(10000 + index),
            )
        )
    return rows


def _write_long(path: Path, code: str, rows: list[tuple]) -> None:
    table = pa.table(
        {
            "date": pa.array([r[0] for r in rows], pa.timestamp("us")),
            "open": pa.array([r[1] for r in rows], pa.float64()),
            "high": pa.array([r[2] for r in rows], pa.float64()),
            "low": pa.array([r[3] for r in rows], pa.float64()),
            "close": pa.array([r[4] for r in rows], pa.float64()),
            "volume": pa.array([r[5] for r in rows], pa.float64()),
            "code": pa.array([code] * len(rows), pa.string()),
        }
    )
    table = table.append_column("pctChg", pa.array([0.0] * len(rows), pa.float64()))
    # 追加写入：模拟一个文件里多个代码（真实行情库就是这样落盘的）
    previous = pq.read_table(path) if path.exists() else None
    if previous is not None:
        table = pa.concat_tables([previous, table])
    pq.write_table(table, path)


class CodeNormalizationTest(unittest.TestCase):
    def test_formats(self) -> None:
        for raw, expected in (
            ("600519", "sh600519"),
            ("600519.SH", "sh600519"),
            ("sh.600519", "sh600519"),
            ("SH600519", "sh600519"),
            ("000001", "sz000001"),
            ("300750.SZ", "sz300750"),
            ("830799", "bj830799"),
        ):
            self.assertEqual(normalize_local_code(raw), expected, raw)

    def test_rejects_unknown(self) -> None:
        with self.assertRaises(DataUnavailable):
            normalize_local_code("00700.HK")


class LocalProviderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "data"
        self.root.mkdir()
        _write_long(self.root / "full_kline_2026.parquet", "sh600000", _bars(40))
        _write_long(self.root / "full_kline_2026.parquet", "000001", _bars(30, start=8.0))
        # 低优先级文件里的同一代码同一日不应覆盖高优先级
        _write_long(self.root / "full_kline_no688.parquet", "sh.600000", _bars(40, start=99.0))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_reads_series_sorted(self) -> None:
        provider = LocalKlineProvider(self.root)
        series = provider.fetch_series("600000", limit=50)
        self.assertEqual(len(series), 40)
        dates = [bar["date"] for bar in series]
        self.assertEqual(dates, sorted(dates))
        self.assertLess(series[-1]["close"], 99)  # 高优先级来源生效

    def test_limit_validation(self) -> None:
        provider = LocalKlineProvider(self.root)
        with self.assertRaises(ValueError):
            provider.fetch_series("600000", limit=5)
        with self.assertRaises(ValueError):
            provider.fetch_series("600000", limit=501)

    def test_as_of_truncation(self) -> None:
        provider = LocalKlineProvider(self.root)
        series = provider.fetch_series("600000", limit=40, as_of="2026-09-01")
        self.assertTrue(series)
        self.assertTrue(all(bar["date"] <= "2026-09-01" for bar in series))

    def test_missing_symbol_is_gap(self) -> None:
        provider = LocalKlineProvider(self.root)
        with self.assertRaises(DataUnavailable):
            provider.fetch_series("601318", limit=20)

    def test_catalog_roundtrip(self) -> None:
        catalog = Path(self.tmp.name) / ".openalpha" / "local_catalog.parquet"
        info = build_catalog(self.root, catalog)
        self.assertEqual(info["symbols"], 2)
        self.assertEqual(info["last_date"], "2026-09-16")
        self.assertTrue(catalog_is_fresh(catalog, self.root))

        reader = LocalCatalog(catalog)
        self.assertEqual(reader.latest_date(), "2026-09-16")
        rows = reader.fetch_series("sh600000", limit=40)
        self.assertEqual(len(rows), 40)
        self.assertAlmostEqual(rows[0]["close"], _bars(40)[0][4], places=4)

    def test_provider_prefers_catalog(self) -> None:
        catalog = Path(self.tmp.name) / ".openalpha" / "local_catalog.parquet"
        build_catalog(self.root, catalog)
        provider = LocalKlineProvider(self.root, catalog=catalog)
        self.assertEqual(provider.coverage()["symbols"], 2)
        self.assertEqual(provider.fetch_series("000001", limit=20)[-1]["date"], "2026-09-16")


class ScreenerIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "data"
        self.root.mkdir()
        for code, start in (("sh600519", 10.0), ("sz000858", 8.0)):
            _write_long(self.root / "full_kline_2026.parquet", code, _bars(140, start=start))
        self.catalog = Path(self.tmp.name) / ".openalpha" / "local_catalog.parquet"
        build_catalog(self.root, self.catalog)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_collect_with_as_of(self) -> None:
        provider = LocalKlineProvider(self.root, catalog=self.catalog)
        candidates, gaps, sources = screener.collect(
            ["600519", "000858", "601318"],
            kline_provider=provider,
            kline_limit=130,
            as_of="2026-09-10",
        )
        self.assertEqual(len(candidates), 2)
        self.assertEqual(len(gaps), 1)
        self.assertIn("601318", gaps[0])
        self.assertEqual(candidates[0]["as_of"], "2026-09-10")
        self.assertEqual(sources[0]["quality"], "secondary")
        outcome = screener.run_screen("short", candidates, top_n=2, data_sources=sources)
        self.assertEqual(outcome.as_of, "2026-09-10")
        self.assertEqual(outcome.scored_count, 2)


if __name__ == "__main__":
    unittest.main()
