"""本地交易账本与复盘的回归测试：FIFO、超卖缺口、统计、规则生成与 CLI/Web 入口。"""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from openalpha import cli, journal
from openalpha.database import LocalDatabase
from openalpha.web import WebApp


def fill(symbol: str, side: str, qty: float, price: float, ts: str, plan_id: str | None = "p1") -> dict:
    order = {"symbol": symbol, "side": side, "quantity": qty, "price": price}
    if plan_id:
        order["plan_id"] = plan_id
    return {
        "event": "paper_fill",
        "status": "paper_filled",
        "filled_price": price,
        "filled_quantity": qty,
        "submitted_at": ts,
        "order": order,
    }


def write_ledger(root: Path, rows: list[dict]) -> Path:
    target = root / ".openalpha" / "broker_audit.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")
    return target


class RebuildTests(unittest.TestCase):
    def test_fifo_partial_sell_weighted_cost(self) -> None:
        fills, gaps = journal.load_fills(
            records=[
                fill("600519", "buy", 1000, 10.0, "2026-11-01T09:30:00+00:00"),
                fill("600519", "buy", 500, 12.0, "2026-11-05T09:30:00+00:00"),
                fill("600519", "sell", 1200, 11.0, "2026-11-10T09:30:00+00:00"),
            ]
        )
        self.assertEqual(gaps, [])
        book = journal.rebuild(fills)
        self.assertEqual(len(book["closed"]), 1)
        trade = book["closed"][0]
        self.assertAlmostEqual(trade["entry_price"], 10.3333, places=3)
        self.assertAlmostEqual(trade["pnl"], 800.0, places=2)
        self.assertAlmostEqual(trade["pnl_pct"], 6.4516, places=2)
        self.assertAlmostEqual(trade["holding_days"], 8.33, places=2)
        self.assertEqual(len(book["positions"]), 1)
        self.assertAlmostEqual(book["positions"][0]["quantity"], 300.0)
        self.assertAlmostEqual(book["positions"][0]["avg_cost"], 12.0)

    def test_oversell_reports_gap_without_shorting(self) -> None:
        fills, _ = journal.load_fills(records=[fill("999999", "sell", 500, 15.0, "2026-11-12T09:30:00+00:00")])
        book = journal.rebuild(fills)
        self.assertEqual(book["closed"], [])
        self.assertTrue(any("无对应持仓" in gap for gap in book["gaps"]))

    def test_partial_oversell_only_matches_available(self) -> None:
        fills, _ = journal.load_fills(
            records=[
                fill("600036", "buy", 100, 40.0, "2026-11-01T09:30:00+00:00"),
                fill("600036", "sell", 300, 42.0, "2026-11-05T09:30:00+00:00"),
            ]
        )
        book = journal.rebuild(fills)
        self.assertEqual(len(book["closed"]), 1)
        self.assertAlmostEqual(book["closed"][0]["quantity"], 100.0)
        self.assertTrue(any("超过持仓" in gap for gap in book["gaps"]))

    def test_dry_run_and_rejected_excluded(self) -> None:
        rows = [
            fill("600519", "buy", 100, 10.0, "2026-11-01T09:30:00+00:00"),
            {"event": "dry_run", "status": "dry_run", "order": {"symbol": "600519", "side": "buy", "quantity": 100, "price": 10}},
            {"event": "rejected", "status": "rejected", "order": {"symbol": "600519", "side": "buy", "quantity": 100, "price": 10}},
        ]
        fills, _ = journal.load_fills(records=rows)
        self.assertEqual(len(fills), 1)


class StatsTests(unittest.TestCase):
    def test_review_statistics(self) -> None:
        rows = [
            fill("600519", "buy", 1000, 10.0, "2026-11-01T09:30:00+00:00"),
            fill("600519", "sell", 1000, 11.0, "2026-11-10T09:30:00+00:00"),
            fill("000858", "buy", 400, 20.0, "2026-11-01T09:30:00+00:00"),
            fill("000858", "sell", 400, 18.0, "2026-11-08T09:30:00+00:00"),
        ]
        payload = journal.review(records=rows)
        stats = payload["stats"]
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 1)
        self.assertAlmostEqual(stats["win_rate_pct"], 50.0)
        self.assertAlmostEqual(stats["payoff"], 1.25)
        self.assertAlmostEqual(stats["expectation"], 100.0)
        self.assertEqual(stats["worst_streak"], 1)
        self.assertAlmostEqual(stats["total_pnl"], 200.0)
        self.assertEqual(len(stats["by_symbol"]), 2)
        self.assertAlmostEqual(stats["plan_coverage_pct"], 100.0)

    def test_empty_ledger_explains_gap(self) -> None:
        payload = journal.review(records=[])
        self.assertEqual(payload["stats"]["count"], 0)
        self.assertTrue(any("没有成交记录" in gap for gap in payload["gaps"]))


class RulesTests(unittest.TestCase):
    def test_rules_from_positions(self) -> None:
        positions = [{"symbol": "600519", "quantity": 300, "avg_cost": 12.0, "cost_value": 3600.0, "lots": 1}]
        rules = journal.rules_from_positions(
            positions, take_profit_pct=8, stop_loss_pct=5, trailing_pct=4
        )
        kinds = sorted(rule["kind"] for rule in rules)
        self.assertEqual(kinds, ["cost_stop_loss", "cost_take_profit", "trailing_stop"])
        for rule in rules:
            self.assertEqual(rule["symbol"], "600519")
            self.assertEqual(rule["params"].get("cost", 12.0), 12.0)

    def test_rules_can_skip_thresholds(self) -> None:
        positions = [{"symbol": "600519", "quantity": 300, "avg_cost": 12.0}]
        rules = journal.rules_from_positions(positions, take_profit_pct=None, stop_loss_pct=None, trailing_pct=None)
        self.assertEqual(rules, [])


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="oa-journal-cli-"))
        self.ledger = write_ledger(
            self.tmp,
            [
                fill("600519", "buy", 1000, 10.0, "2026-11-01T09:30:00+00:00"),
                fill("600519", "sell", 600, 11.5, "2026-11-09T09:30:00+00:00"),
            ],
        )

    def run_cli(self, argv: list[str]) -> tuple[int, str]:
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = cli.main(argv)
        return code, buffer.getvalue()

    def test_journal_json(self) -> None:
        code, out = self.run_cli(["journal", "--ledger", str(self.ledger), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["fills_count"], 2)
        self.assertEqual(payload["stats"]["count"], 1)
        self.assertEqual(payload["positions"][0]["quantity"], 400.0)

    def test_review_human_output(self) -> None:
        code, out = self.run_cli(["review", "--ledger", str(self.ledger)])
        self.assertEqual(code, 0)
        self.assertIn("交易复盘", out)
        self.assertIn("胜率", out)

    def test_watch_writes_monitor_config(self) -> None:
        out_path = self.tmp / "watch.json"
        code, out = self.run_cli(
            ["watch", "--ledger", str(self.ledger), "--out", str(out_path), "--trailing", "4"]
        )
        self.assertEqual(code, 0)
        self.assertTrue(out_path.is_file())
        config = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(len(config["rules"]), 3)
        self.assertEqual(config["scan_interval_seconds"], 300)


class WebTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="oa-journal-web-"))
        write_ledger(
            self.tmp,
            [
                fill("600519", "buy", 1000, 10.0, "2026-11-01T09:30:00+00:00"),
                fill("600519", "sell", 600, 11.5, "2026-11-09T09:30:00+00:00"),
            ],
        )
        self.app = WebApp(root=self.tmp, db=LocalDatabase(self.tmp / "db.sqlite"))

    def test_journal_api(self) -> None:
        status, payload = self.app.api("GET", "/api/journal")
        self.assertEqual(status, 200)
        self.assertEqual(payload["fills_count"], 2)
        self.assertEqual(payload["stats"]["count"], 1)
        self.assertAlmostEqual(payload["stats"]["total_pnl"], 900.0)

    def test_rules_api(self) -> None:
        status, payload = self.app.api(
            "POST",
            "/api/journal/rules",
            json.dumps({"take_profit_pct": 10, "stop_loss_pct": 6, "trailing_pct": 4}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["rules"]), 3)
        self.assertEqual(payload["positions"][0]["symbol"], "600519")


if __name__ == "__main__":
    unittest.main()
