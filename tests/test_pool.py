"""股票池默认读取与回测/选股默认化的回归测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from openalpha import cli, pool
from openalpha.database import LocalDatabase
from openalpha.web import WebApp


def write_pool(root: Path, horizon: str, symbols: list[str], date_tag: str = "20261127") -> Path:
    directory = root / "out" / "pool"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"pool_{horizon}_{date_tag}.json"
    payload = {
        "schema_version": pool.POOL_SCHEMA,
        "horizon": horizon,
        "as_of": "2026-11-27",
        "generated_at": "2026-11-28 01:30:00",
        "data_source": {"source": "测试池源", "quality": "secondary"},
        "stats": {"universe": 100},
        "items": [
            {"rank": index + 1, "symbol": symbol, "score": 80 - index}
            for index, symbol in enumerate(symbols)
        ],
    }
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return target


class PoolReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="oa-pool-"))

    def test_reads_latest_pool_and_dedupes(self) -> None:
        write_pool(self.tmp, "short", ["sh600519", "sz000001"], "20261126")
        write_pool(self.tmp, "short", ["sh600519", "sh601318", "sh600519"], "20261127")
        symbols, meta = pool.default_symbols("short", root=self.tmp)
        self.assertEqual(symbols, ["sh600519", "sh601318"])
        self.assertEqual(meta["as_of"], "2026-11-27")
        self.assertEqual(meta["count"], 2)
        self.assertFalse(meta["fallback"])
        self.assertEqual(meta["source"], "测试池源")

    def test_missing_pool_reports_available_horizons(self) -> None:
        write_pool(self.tmp, "ultra_short", ["sh600519"])
        with self.assertRaises(pool.PoolUnavailable) as caught:
            pool.default_symbols("short", root=self.tmp)
        message = str(caught.exception)
        self.assertIn("ultra_short", message)
        self.assertIn("build_pool.py", message)

    def test_explicit_path_and_limit(self) -> None:
        target = write_pool(self.tmp, "short", ["sh600519", "sz000001", "sh601318"])
        symbols, meta = pool.default_symbols(
            "short", root=self.tmp, path=target, limit=2
        )
        self.assertEqual(symbols, ["sh600519", "sz000001"])
        self.assertEqual(meta["path"], str(target))

    def test_rejects_bad_schema(self) -> None:
        target = self.tmp / "bad.json"
        target.write_text(json.dumps({"schema_version": "wrong", "items": []}), encoding="utf-8")
        with self.assertRaises(pool.PoolUnavailable):
            pool.load_pool(target)


class CliDefaultPoolTests(unittest.TestCase):
    def test_backtest_without_symbols_uses_pool(self) -> None:
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["backtest", "--limit", "120", "--initial-cash", "200000"])
        self.assertEqual(code, 0)
        text = buffer.getvalue()
        self.assertIn("股票池", text)
        self.assertIn("20 只", text)
        self.assertIn("数据时点 2026-11-27", text)
        self.assertIn("总收益", text)

    def test_screen_without_symbols_uses_pool(self) -> None:
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = cli.main(
                ["screen", "--source", "local", "--limit", "3", "--kline-limit", "120", "--no-quote"]
            )
        self.assertEqual(code, 0)
        text = buffer.getvalue()
        self.assertIn("股票池", text)
        self.assertIn("候选 20 只", text)

    def test_no_pool_requires_symbols(self) -> None:
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["backtest", "--no-pool", "--limit", "120"])
        self.assertEqual(code, 2)
        self.assertIn("请提供 --symbols", buffer.getvalue())


class WebDefaultPoolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="oa-pool-web-"))
        write_pool(self.tmp, "short", ["sh600519", "sz000001"])
        db = LocalDatabase(self.tmp / "db.sqlite")
        self.app = WebApp(root=self.tmp, db=db)

    def test_backtest_defaults_to_pool(self) -> None:
        status, payload = self.app.api(
            "POST", "/api/backtest", json.dumps({"limit": 120, "initial_cash": 200000}).encode()
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["pool"]["count"], 2)
        self.assertIn("metrics", payload)

    def test_screener_defaults_to_pool(self) -> None:
        status, payload = self.app.api(
            "POST", "/api/screener/run", json.dumps({"source": "local", "limit": 2}).encode()
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["pool"]["count"], 2)
        self.assertLessEqual(payload["universe_size"], 2)

    def test_explicit_symbols_skip_pool(self) -> None:
        status, payload = self.app.api(
            "POST",
            "/api/backtest",
            json.dumps({"symbols": ["sh600519"], "limit": 120, "no_pool": True}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertIsNone(payload.get("pool"))


if __name__ == "__main__":
    unittest.main()
