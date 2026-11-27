"""真实行情取价接入的单元测试：全部使用注入的 mock provider，不联网。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openalpha import broker, monitor
from openalpha.models import Evidence
from openalpha.web import WebApp


class FakeQuote:
    name = "fake_quote"
    source = "测试行情源"
    quality = "secondary"

    def __init__(self, price: float = 1472.36, percent: float = 0.0023) -> None:
        self.price = price
        self.percent = percent
        self.calls = 0

    def fetch(self, ticker: str) -> list[Evidence]:
        self.calls += 1
        return [
            Evidence(
                statement=f"{ticker} 最新价 {self.price}",
                source=self.source,
                as_of="2026-11-27",
                metric="last_price",
                quality=self.quality,
                value=self.price,
            ),
            Evidence(
                statement=f"{ticker} 涨跌幅 {self.percent * 100:+.2f}%",
                source=self.source,
                as_of="2026-11-27",
                metric="change_percent",
                quality=self.quality,
                value=self.percent,
            ),
        ]


class BrokenQuote:
    name = "broken_quote"

    def fetch(self, ticker: str) -> list[Evidence]:
        raise RuntimeError("网络断开")


class NoLastPriceQuote:
    name = "no_last_price"

    def fetch(self, ticker: str) -> list[Evidence]:
        return [
            Evidence(
                statement="只有成交量",
                source="测试行情源",
                as_of="2026-11-27",
                metric="volume",
                quality="secondary",
                value=100.0,
            )
        ]


class ResolveLivePriceTests(unittest.TestCase):
    def test_extracts_last_price_with_evidence(self) -> None:
        live = broker.resolve_live_price(FakeQuote(), "600519")
        self.assertEqual(live.symbol, "600519")
        self.assertEqual(live.price, 1472.36)
        self.assertEqual(live.provider, "fake_quote")
        self.assertEqual(live.as_of, "2026-11-27")
        self.assertEqual(live.quality, "secondary")
        self.assertEqual(live.source, "测试行情源")
        self.assertEqual(live.to_dict()["price"], 1472.36)

    def test_rejects_missing_last_price(self) -> None:
        with self.assertRaisesRegex(ValueError, "last_price"):
            broker.resolve_live_price(NoLastPriceQuote(), "600519")

    def test_rejects_provider_failure(self) -> None:
        with self.assertRaisesRegex(ValueError, "取价失败"):
            broker.resolve_live_price(BrokenQuote(), "600519")

    def test_rejects_missing_provider(self) -> None:
        with self.assertRaisesRegex(ValueError, "未注入行情 provider"):
            broker.resolve_live_price(None, "600519")


class WithLivePriceTests(unittest.TestCase):
    def test_fills_order_without_price(self) -> None:
        live = broker.resolve_live_price(FakeQuote(), "600519")
        market = broker.OrderRequest(
            symbol="600519", side="buy", quantity=100, order_type="market", plan_id="p1"
        )
        filled = broker.with_live_price(market, live)
        self.assertEqual(filled.price, 1472.36)
        self.assertEqual(filled.client_order_id, market.client_order_id)

    def test_keeps_existing_price(self) -> None:
        live = broker.resolve_live_price(FakeQuote(), "600519")
        order = broker.OrderRequest(
            symbol="600519", side="buy", quantity=100, price=1450.0, plan_id="p1"
        )
        self.assertIs(broker.with_live_price(order, live), order)

    def test_limit_order_requires_price_before_fill(self) -> None:
        with self.assertRaisesRegex(ValueError, "限价单必须提供 price"):
            broker.OrderRequest(symbol="600519", side="buy", quantity=100, plan_id="p1")


class GuardLivePriceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def _guard(self, provider, **config):
        return broker.TradeGuard(
            broker.PaperBroker(self.tmp / "paper.jsonl"),
            {"account_equity": 2000000, "risk_pct": 1, **config},
            audit=self.tmp / "audit.jsonl",
            price_provider=provider,
        )

    def _plan(self, guard: broker.TradeGuard) -> None:
        guard.register_plan(
            "p1",
            {
                "symbol": "600519",
                "entry": 1472.36,
                "stop": 1400,
                "target": 1600,
                "catalyst": True,
                "trend": True,
                "volume": True,
                "market_support": "支持",
                "sector_support": "主线",
                "stop_confirm": "收盘破位",
                "on_invalidation": "减半观察",
            },
        )

    def _order(self) -> broker.OrderRequest:
        return broker.OrderRequest(
            symbol="600519", side="buy", quantity=100, price=1472.36,
            stop_price=1399, plan_id="p1",
        )

    def test_live_price_becomes_reference_and_is_audited(self) -> None:
        guard = self._guard(FakeQuote(), use_live_price=True)
        self._plan(guard)
        decision = guard.preview(self._order())
        self.assertTrue(decision.approved)
        self.assertEqual(decision.computed["price_deviation_basis"], "live_price")
        self.assertEqual(decision.computed["price_deviation_pct"], 0.0)
        self.assertEqual(decision.computed["live_price"]["price"], 1472.36)
        keys = [check.key for check in decision.checks]
        self.assertIn("live_price", keys)
        events = guard.audit_log()
        self.assertEqual(events[-1]["live_price"]["provider"], "fake_quote")

    def test_reuse_live_price_avoids_second_fetch(self) -> None:
        provider = FakeQuote()
        guard = self._guard(provider, use_live_price=True)
        self._plan(guard)
        live = guard.live_price("600519")
        calls = provider.calls
        decision = guard.preview(self._order(), live_price=live)
        self.assertEqual(provider.calls, calls)
        self.assertEqual(decision.computed["live_price"]["price"], 1472.36)

    def test_price_failure_blocks_order(self) -> None:
        guard = self._guard(BrokenQuote(), use_live_price=True)
        decision = guard.preview(self._order())
        self.assertFalse(decision.approved)
        self.assertTrue(any("真实行情取价" in block for block in decision.blocks))
        self.assertTrue(any("取价失败" in gap for gap in decision.gaps))

    def test_live_price_off_keeps_config_reference(self) -> None:
        provider = FakeQuote()
        guard = self._guard(provider, use_live_price=False, reference_price=1472.36)
        self._plan(guard)
        decision = guard.preview(self._order())
        self.assertEqual(provider.calls, 0)
        self.assertEqual(decision.computed["price_deviation_basis"], "config")
        self.assertNotIn("live_price", decision.computed)

    def test_submit_writes_live_price_to_audit(self) -> None:
        guard = self._guard(FakeQuote(), use_live_price=True)
        self._plan(guard)
        guard.dry_run = False
        result = guard.submit(self._order(), confirm=broker.CONFIRM_PHRASE)
        self.assertEqual(result["result"]["status"], "paper_filled")
        self.assertEqual(result["live_price"]["price"], 1472.36)
        submit_events = [e for e in guard.audit_log() if e["event"] == "submit"]
        self.assertEqual(submit_events[-1]["live_price"]["quality"], "secondary")


class MonitorDataSourcesTests(unittest.TestCase):
    def test_scan_reports_actual_providers(self) -> None:
        quote = FakeQuote()
        kline = FakeQuote()
        engine = monitor.MonitorEngine(
            [monitor.rule_from_dict({"id": "r1", "symbol": "600519", "kind": "daily_review"})],
            quote_provider=quote,
            kline_provider=kline,
            store=monitor.AlertStore(Path(tempfile.mkdtemp()) / "a.jsonl"),
            seen_store=monitor.SeenStore(Path(tempfile.mkdtemp()) / "s.json"),
        )
        result = engine.scan_once()
        self.assertEqual(result["data_sources"]["quote"]["name"], "fake_quote")
        self.assertEqual(result["data_sources"]["kline"]["quality"], "secondary")
        self.assertIsNone(result["data_sources"]["announcement"])


class WebLivePriceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.quote = FakeQuote()
        self.app = WebApp(
            root=self.tmp,
            quote_provider=self.quote,
            kline_provider=FakeQuote(),
            alert_store=monitor.AlertStore(self.tmp / "a.jsonl"),
            seen_store=monitor.SeenStore(self.tmp / "s.json"),
            broker_adapter=broker.PaperBroker(self.tmp / "p.jsonl"),
            broker_config={"account_equity": 2000000, "risk_pct": 1, "dry_run": True},
            use_live_price=True,
        )
        self.app.api(
            "POST",
            "/api/broker/plans",
            {
                "plan_id": "p1",
                "config": {
                    "symbol": "600519", "entry": 1472.36, "stop": 1400, "target": 1600,
                    "catalyst": True, "trend": True, "volume": True,
                    "market_support": "支持", "sector_support": "主线",
                    "stop_confirm": "收盘破位", "on_invalidation": "减半观察",
                },
            },
        )

    def test_live_price_endpoint(self) -> None:
        status, payload = self.app.api("GET", "/api/broker/live-price?symbol=600519")
        self.assertEqual(status, 200)
        self.assertEqual(payload["live_price"]["price"], 1472.36)
        self.assertTrue(payload["disclaimer"])

    def test_config_exposes_provider_and_switch(self) -> None:
        status, payload = self.app.api("GET", "/api/broker/config")
        self.assertEqual(status, 200)
        self.assertTrue(payload["use_live_price"])
        self.assertEqual(payload["price_provider"]["name"], "fake_quote")

    def test_preview_auto_prices_from_live_quote(self) -> None:
        status, payload = self.app.api(
            "POST",
            "/api/broker/preview",
            {
                "order": {"symbol": "600519", "side": "buy", "quantity": 100,
                          "stop_price": 1399, "plan_id": "p1"},
                "use_live_price": True,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["order"]["price"], 1472.36)
        self.assertEqual(payload["computed"]["price_deviation_basis"], "live_price")
        self.assertEqual(payload["live_price"]["provider"], "fake_quote")

    def test_switch_off_does_not_fetch(self) -> None:
        before = self.quote.calls
        status, payload = self.app.api(
            "POST",
            "/api/broker/preview",
            {
                "order": {"symbol": "600519", "side": "buy", "quantity": 100,
                          "price": 1472.36, "stop_price": 1399, "plan_id": "p1"},
                "use_live_price": False,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.quote.calls, before)
        self.assertIsNone(payload["live_price"])

    def test_symbol_required(self) -> None:
        status, payload = self.app.api("GET", "/api/broker/live-price?symbol=")
        self.assertEqual(status, 400)
        self.assertIn("symbol", payload["error"])


if __name__ == "__main__":
    unittest.main()
