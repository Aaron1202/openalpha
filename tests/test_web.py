"""本地 Web 工作台、行情 provider 与组合台账的测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openalpha.feedback import FeedbackStore
from openalpha.health import HealthTracker
from openalpha.models import DISCLAIMER, Evidence
from openalpha.portfolio import PortfolioStore
from openalpha.providers import DataUnavailable, EastmoneyQuoteProvider
from openalpha.web import WebApp

PRICES = [100, 110, 99, 108.9, 120, 132]


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def fake_opener(payload: dict):
    def open_url(url: str, timeout: float | None = None) -> FakeResponse:
        return FakeResponse(payload)

    return open_url


class FakeQuoteProvider:
    quality = "secondary"
    name = "fake_quote"

    def fetch(self, ticker: str) -> list[Evidence]:
        return [
            Evidence(
                statement=f"{ticker} 最新价 1500.00",
                source="测试行情源",
                as_of="2026-11-27T10:00:00+08:00",
                metric="last_price",
                quality="secondary",
                value=1500.0,
                unit="CNY",
            )
        ]


class QuoteProviderTests(unittest.TestCase):
    def test_parse_eastmoney_payload(self):
        provider = EastmoneyQuoteProvider(
            opener=fake_opener(
                {
                    "data": {
                        "f43": 147236,
                        "f169": 336,
                        "f170": 23,
                        "f57": "600519",
                        "f58": "贵州茅台",
                    }
                }
            )
        )
        items = provider.fetch("600519")
        self.assertEqual(items[0].value, 1472.36)
        self.assertEqual(items[0].quality, "secondary")
        self.assertIsNone(items[0].as_of_error)
        self.assertIn("截至", items[0].statement)
        self.assertIn("贵州茅台", items[0].statement)
        change = next(item for item in items if item.metric == "change_percent")
        self.assertAlmostEqual(change.value, 0.0023)

    def test_secid_mapping(self):
        self.assertEqual(EastmoneyQuoteProvider.secid("600519"), "1.600519")
        self.assertEqual(EastmoneyQuoteProvider.secid("000001.SZ"), "0.000001")
        with self.assertRaises(DataUnavailable):
            EastmoneyQuoteProvider.secid("AAPL")

    def test_missing_payload_reports_gap(self):
        provider = EastmoneyQuoteProvider(opener=fake_opener({"data": {}}))
        with self.assertRaises(DataUnavailable):
            provider.fetch("600519")


class PortfolioTests(unittest.TestCase):
    def test_valuation_uses_explicit_quotes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioStore(Path(directory) / "portfolios.json")
            portfolio = store.create("核心仓", cash=1000)
            store.add_holding(portfolio.id, ticker="600519", quantity=10, cost=1400)
            result = store.valuation(
                portfolio.id,
                lambda ticker: {
                    "price": 1500,
                    "source": "测试行情源",
                    "as_of": "2026-11-27",
                    "quality": "secondary",
                },
            )
            self.assertEqual(result["market_value"], 15000.0)
            self.assertEqual(result["total_asset"], 16000.0)
            self.assertEqual(result["unrealized_pnl"], 1000.0)
            self.assertEqual(result["holdings"][0]["source"], "测试行情源")

    def test_valuation_without_quote_is_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioStore(Path(directory) / "portfolios.json")
            portfolio = store.create("缺口组合")
            store.add_holding(portfolio.id, ticker="600519", quantity=10, cost=1400)

            def no_quote(ticker: str) -> dict:
                raise RuntimeError("当前数据源未覆盖")

            result = store.valuation(portfolio.id, no_quote)
            self.assertEqual(result["gaps"], ["600519：当前数据源未覆盖"])
            self.assertIsNone(result["holdings"][0]["price"])
            self.assertEqual(result["market_value"], 0.0)


class HealthTests(unittest.TestCase):
    def test_record_and_snapshot(self):
        tracker = HealthTracker()
        tracker.record("eastmoney_quote", ok=False, detail="超时", latency_ms=12.3)
        snapshot = {item["name"]: item for item in tracker.snapshot()}
        self.assertEqual(snapshot["eastmoney_quote"]["status"], "error")
        self.assertEqual(snapshot["eastmoney_quote"]["failures"], 1)
        self.assertEqual(snapshot["eastmoney_quote"]["latency_ms"], 12.3)
        self.assertEqual(snapshot["cninfo_announcement"]["status"], "unknown")


class WebAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app = WebApp(
            root=self.root,
            quote_provider=FakeQuoteProvider(),
            feedback_store=FeedbackStore(self.root / "feedback.jsonl"),
            portfolio_store=PortfolioStore(self.root / "portfolios.json"),
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_overview_includes_disclaimer(self):
        status, payload = self.app.api("GET", "/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(payload["schema_version"], "openalpha.workbench/v1")
        self.assertEqual(payload["disclaimer"], DISCLAIMER)

    def test_research_api(self):
        status, payload = self.app.api(
            "POST",
            "/api/research",
            {
                "question": "按给定输入计算 PE",
                "numbers": {"pe": {"price": 10, "eps": 0.5}},
                "as_of": "2026-11-27",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["schema_version"], "openalpha.report/v1")
        self.assertTrue(payload["findings"])
        self.assertEqual(payload["disclaimer"], DISCLAIMER)

    def test_quant_api(self):
        status, payload = self.app.api(
            "POST",
            "/api/quant",
            {
                "prices": PRICES,
                "indicators": ["cumulative_return", "sma"],
                "params": {"sma": {"period": 5}},
                "as_of": "2026-11-27",
            },
        )
        self.assertEqual(status, 200)
        metrics = {item["metric"] for item in payload["results"]}
        self.assertIn("cumulative_return", metrics)
        self.assertIn("sma__5", metrics)
        self.assertEqual(payload["quality"], "unverified")

    def test_quote_api_updates_health(self):
        status, payload = self.app.api("GET", "/api/quote?ticker=600519")
        self.assertEqual(status, 200)
        self.assertEqual(payload["quote"]["price"], 1500.0)
        self.assertEqual(payload["quote"]["source"], "测试行情源")
        self.assertEqual(payload["quote"]["observed_at"], "2026-11-27T10:00:00+08:00")
        health = {item["name"]: item for item in self.app.health.snapshot()}
        self.assertEqual(health["eastmoney_quote"]["status"], "ok")

    def test_quote_api_reports_gap(self):
        class Broken:
            def fetch(self, ticker: str) -> list[Evidence]:
                raise DataUnavailable("当前数据源未覆盖")

        self.app.quote_provider = Broken()
        status, payload = self.app.api("GET", "/api/quote?ticker=999999")
        self.assertEqual(status, 200)
        self.assertIsNone(payload["quote"])
        self.assertEqual(payload["gaps"], ["当前数据源未覆盖"])

    def test_portfolio_end_to_end(self):
        status, created = self.app.api(
            "POST", "/api/portfolios", {"name": "测试组合", "cash": 500}
        )
        self.assertEqual(status, 201)
        portfolio_id = created["item"]["id"]
        status, _ = self.app.api(
            "POST",
            f"/api/portfolios/{portfolio_id}/holdings",
            {"ticker": "600519", "quantity": 2, "cost": 1400},
        )
        self.assertEqual(status, 200)
        status, result = self.app.api(
            "GET", f"/api/portfolios/{portfolio_id}/valuation"
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["total_asset"], 3500.0)
        self.assertEqual(result["gaps"], [])

    def test_feedback_end_to_end(self):
        status, created = self.app.api(
            "POST",
            "/api/feedback",
            {"kind": "correction", "content": "时点应标注为 2026Q2"},
        )
        self.assertEqual(status, 201)
        feedback_id = created["item"]["id"]
        status, listing = self.app.api("GET", "/api/feedback")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["items"]), 1)
        status, issue = self.app.api(
            "GET", f"/api/feedback/{feedback_id}/issue-body"
        )
        self.assertEqual(status, 200)
        self.assertIn("时点应标注", issue["body"])

        sync_payload = {
            "number": 7,
            "labels": [{"name": "feedback"}, {"name": "status:triaged"}],
            "title": "[correction] 社区反馈",
            "body": "## 反馈内容\nPE 时点应标注为 2026Q2\n\n## 关联对象\n估值报告",
            "user": {"login": "tester"},
        }
        status, sync = self.app.api(
            "POST", "/api/feedback/sync", {"issue": sync_payload, "event": "opened"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(sync["action"], "created")
        status, listing = self.app.api("GET", "/api/feedback")
        self.assertEqual(len(listing["items"]), 2)

    def test_invalid_json_returns_400(self):
        status, payload = self.app.api("POST", "/api/research", "{bad json")
        self.assertEqual(status, 400)
        self.assertIn("请求体", payload["error"])

    def test_static_path_traversal_blocked(self):
        status, _, _ = self.app.static("/static/../server.py")
        self.assertEqual(status, 403)

    def test_static_index_served(self):
        status, body, content_type = self.app.static("/")
        self.assertEqual(status, 200)
        self.assertIn(b"OpenAlpha", body)
        self.assertIn("text/html", content_type)

    def test_static_assets_include_optimized_shell(self):
        status, body, _ = self.app.static("/")
        self.assertEqual(status, 200)
        for marker in (b"app-shell", b"hero-title", b"quick-grid", b"toast-host", b'wrap="off"'):
            self.assertIn(marker, body)

        status, script, content_type = self.app.static("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", content_type)
        for marker in (b"activateTab", b"loadingHTML", b"function toast", b"drawLine"):
            self.assertIn(marker, script)

        status, css, _ = self.app.static("/static/style.css")
        self.assertEqual(status, 200)
        for marker in (b"--up:", b"--down:", b".sidebar", b".table-wrap"):
            self.assertIn(marker, css)

    def test_overview_capabilities_are_current(self):
        status, payload = self.app.api("GET", "/api/overview")
        self.assertEqual(status, 200)
        labels = payload["capabilities"]
        self.assertIn("七个内置分析技能（含三周期选股）", labels)
        self.assertTrue(any("真实行情价" in item for item in labels))
        self.assertEqual(payload["counts"]["skills"], 7)
        self.assertEqual(payload["counts"]["horizons"], 3)
        self.assertIn("不构成投资建议", payload["disclaimer"])


if __name__ == "__main__":
    unittest.main()
