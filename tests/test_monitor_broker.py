"""监控告警与券商下单适配层测试：全部使用注入数据，不访问真实券商或网络。"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openalpha.broker import (
    CONFIRM_PHRASE,
    LiveAdapter,
    ManualBroker,
    OrderRequest,
    PaperBroker,
    TradeGuard,
)
from openalpha.models import Evidence
from openalpha.monitor import (
    AlertStore,
    MonitorEngine,
    SeenStore,
    load_rules,
    rule_from_dict,
    rules_from_dict,
    run_forever,
)
from openalpha.providers import EastmoneyKlineProvider, EastmoneyQuoteProvider
from openalpha.web import WebApp
from openalpha.monitor import AlertStore as WebAlertStore
from openalpha.monitor import SeenStore as WebSeenStore


class FakeQuote:
    source = "测试行情源"
    quality = "secondary"

    def __init__(self, price: float = 100.0, percent: float = -0.05) -> None:
        self.price = price
        self.percent = percent

    def fetch(self, ticker: str) -> list[Evidence]:
        return [
            Evidence(
                statement=f"{ticker} 最新价 {self.price:.2f}",
                source=self.source,
                as_of="2026-11-27",
                metric="last_price",
                quality="secondary",
                value=self.price,
            ),
            Evidence(
                statement=f"{ticker} 涨跌幅 {self.percent * 100:+.2f}%",
                source=self.source,
                as_of="2026-11-27",
                metric="change_percent",
                quality="secondary",
                value=self.percent,
            ),
            Evidence(
                statement=f"{ticker} 成交量 1000",
                source=self.source,
                as_of="2026-11-27",
                metric="volume",
                quality="secondary",
                value=1000.0,
            ),
        ]


class FakeKline:
    source = "测试 K 线源"
    quality = "secondary"

    def __init__(self, closes: list[float] | None = None) -> None:
        self.closes = closes or [10.0 + index for index in range(30)]

    def fetch_series(self, ticker: str) -> list[dict]:
        return [
            {
                "date": f"2026-11-{index + 1:02d}",
                "open": close,
                "close": close,
                "high": close + 0.5,
                "low": close - 0.5,
                "volume": 100.0,
                "amount": 1000.0,
            }
            for index, close in enumerate(self.closes)
        ]


class FakeAnnouncement:
    def __init__(self, links: list[str]) -> None:
        self.links = links

    def fetch(self, ticker: str) -> list[Evidence]:
        return [
            Evidence(
                statement=f"{ticker} 公告：测试公告 {link}",
                source=link,
                as_of="2026-11-27",
                metric="announcement",
                quality="primary",
            )
            for link in self.links
        ]


def _engine(
    root: Path,
    rules: list,
    *,
    quote: FakeQuote | None = None,
    kline: FakeKline | None = None,
    announcement: FakeAnnouncement | None = None,
) -> MonitorEngine:
    return MonitorEngine(
        rules,
        quote_provider=quote or FakeQuote(),
        kline_provider=kline or FakeKline(),
        announcement_provider=announcement,
        store=AlertStore(root / "alerts.jsonl"),
        seen_store=SeenStore(root / "seen.json"),
    )


PLAN = {
    "symbol": "600519",
    "entry": 10.0,
    "stop": 9.2,
    "target": 12.0,
    "catalyst": True,
    "trend": True,
    "volume": True,
    "market_support": "支持",
    "sector_support": "主线",
    "stop_confirm": "收盘破位",
    "on_invalidation": "减半观察",
}


def _guard(root: Path, *, dry_run: bool = True) -> TradeGuard:
    guard = TradeGuard(
        PaperBroker(root / "paper.jsonl"),
        {
            "account_equity": 100000,
            "risk_pct": 1,
            "existing_exposure_pct": 30,
            "max_exposure_pct": 60,
            "sector_exposure_pct": 10,
            "max_sector_pct": 30,
            "dry_run": dry_run,
        },
        audit=root / "audit.jsonl",
    )
    guard.register_plan("p1", PLAN)
    return guard


def _order(quantity: float = 100, price: float = 10.0) -> OrderRequest:
    return OrderRequest(
        symbol="600519",
        side="buy",
        quantity=quantity,
        price=price,
        stop_price=9.2,
        plan_id="p1",
    )


class QuoteProviderTests(unittest.TestCase):
    def test_quote_exposes_ohlcv_evidence(self) -> None:
        payload = {
            "data": {
                "f43": 10050,
                "f44": 10100,
                "f45": 9900,
                "f46": 10000,
                "f47": 12345,
                "f48": 987654,
                "f58": "测试股份",
                "f60": 10000,
                "f169": -50,
                "f170": -50,
            }
        }

        class Opener:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        provider = EastmoneyQuoteProvider(opener=lambda *a, **k: Opener())
        metrics = {item.metric: item.value for item in provider.fetch("600519")}
        self.assertEqual(metrics["last_price"], 100.5)
        self.assertEqual(metrics["open"], 100.0)
        self.assertEqual(metrics["high"], 101.0)
        self.assertEqual(metrics["prev_close"], 100.0)
        self.assertEqual(metrics["volume"], 12345.0)
        self.assertEqual(metrics["change_percent"], -0.005)

    def test_kline_provider_parses_series(self) -> None:
        row = "2026-11-27,10.0,11.0,11.5,9.5,1000,11000"

        class Opener:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"data": {"klines": [row]}}).encode("utf-8")

        provider = EastmoneyKlineProvider(opener=lambda *a, **k: Opener())
        series = provider.fetch_series("600519")
        self.assertEqual(series[0]["close"], 11.0)
        self.assertEqual(series[0]["volume"], 1000.0)


class MonitorRuleTests(unittest.TestCase):
    def test_rule_validation(self) -> None:
        with self.assertRaises(ValueError):
            rule_from_dict({"id": "x", "symbol": "600519", "kind": "unknown"})
        with self.assertRaises(ValueError):
            rules_from_dict({"rules": [{"id": "a"}, {"id": "a"}]})

    def test_day_change_alert_and_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rule = rule_from_dict(
                {"id": "r1", "symbol": "600519", "kind": "day_change", "threshold": 4}
            )
            engine = _engine(root, [rule])
            first = engine.scan_once()
            self.assertEqual(len(first["alerts"]), 1)
            self.assertIn("-5.00%", first["alerts"][0]["message"])
            second = engine.scan_once()
            self.assertEqual(len(second["alerts"]), 0)  # 冷却期内不重复

    def test_cost_stop_loss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rule = rule_from_dict(
                {
                    "id": "stop",
                    "symbol": "600519",
                    "kind": "cost_stop_loss",
                    "threshold": 8,
                    "params": {"cost_basis": 110},
                }
            )
            result = _engine(Path(tmp), [rule]).scan_once()
            self.assertEqual(len(result["alerts"]), 1)
            self.assertIn("成本价", result["alerts"][0]["message"])

    def test_missing_cost_is_gap_not_fake_alert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rule = rule_from_dict(
                {"id": "stop", "symbol": "600519", "kind": "cost_stop_loss", "threshold": 8}
            )
            result = _engine(Path(tmp), [rule]).scan_once()
            self.assertEqual(result["alerts"], [])
            self.assertTrue(any("cost_basis" in gap for gap in result["gaps"]))

    def test_ma_golden_cross(self) -> None:
        closes = [20.0] * 5 + [10.0] * 25 + [30.0]
        with tempfile.TemporaryDirectory() as tmp:
            rule = rule_from_dict(
                {"id": "ma", "symbol": "600519", "kind": "ma_cross", "level": "daily"}
            )
            result = _engine(Path(tmp), [rule], kline=FakeKline(closes)).scan_once()
            self.assertEqual(len(result["alerts"]), 1)
            self.assertIn("金叉", result["alerts"][0]["message"])

    def test_rsi_and_bollinger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rsi = rule_from_dict(
                {
                    "id": "rsi",
                    "symbol": "600519",
                    "kind": "rsi",
                    "threshold": 70,
                    "params": {"period": 14},
                }
            )
            result = _engine(Path(tmp), [rsi]).scan_once()
            self.assertEqual(len(result["alerts"]), 1)
            self.assertIn("RSI", result["alerts"][0]["message"])
        with tempfile.TemporaryDirectory() as tmp:
            band = rule_from_dict(
                {"id": "band", "symbol": "600519", "kind": "bollinger"}
            )
            closes = [10.0] * 25 + [30.0]
            result = _engine(Path(tmp), [band], kline=FakeKline(closes)).scan_once()
            self.assertEqual(len(result["alerts"]), 1)
            self.assertIn("布林上轨", result["alerts"][0]["message"])

    def test_capital_flow_uses_explicit_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rule = rule_from_dict(
                {
                    "id": "flow",
                    "symbol": "600519",
                    "kind": "capital_flow",
                    "threshold": 5000,
                    "params": {"net_flow": 8000},
                }
            )
            result = _engine(Path(tmp), [rule]).scan_once()
            self.assertEqual(len(result["alerts"]), 1)
            self.assertIn("净流入", result["alerts"][0]["message"])
            self.assertEqual(result["alerts"][0]["quality"], "unverified")

    def test_announcement_baseline_then_new(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rule = rule_from_dict(
                {"id": "ann", "symbol": "600519", "kind": "announcement", "level": "event"}
            )
            provider = FakeAnnouncement(["url-1"])
            engine = _engine(root, [rule], announcement=provider)
            first = engine.scan_once()
            self.assertEqual(first["alerts"], [])
            self.assertTrue(any("首次建立公告基线" in gap for gap in first["gaps"]))
            provider.links = ["url-1", "url-2"]
            second = engine.scan_once()
            self.assertEqual(len(second["alerts"]), 1)
            self.assertEqual(second["alerts"][0]["quality"], "primary")

    def test_daily_review_summaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules = [
                rule_from_dict(
                    {"id": "chg", "symbol": "600519", "kind": "day_change", "threshold": 4}
                ),
                rule_from_dict(
                    {"id": "review", "symbol": "600519", "kind": "daily_review"}
                ),
            ]
            result = _engine(Path(tmp), rules).scan_once()
            self.assertEqual(len(result["alerts"]), 2)
            self.assertIn("-5.00%", result["alerts"][-1]["message"])

    def test_run_forever_respects_max_scans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rule = rule_from_dict(
                {"id": "r1", "symbol": "600519", "kind": "day_change", "threshold": 4}
            )
            engine = _engine(Path(tmp), [rule])
            sleeps: list[int] = []
            results = run_forever(
                engine, 30, max_scans=2, sleep_fn=lambda seconds: sleeps.append(seconds)
            )
            self.assertEqual(len(results), 2)
            self.assertEqual(sleeps, [30])

    def test_rules_file_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            path.write_text(
                json.dumps(
                    {
                        "rules": [
                            {
                                "id": "r1",
                                "symbol": "600519",
                                "kind": "day_change",
                                "threshold": 4,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            rules, interval = load_rules(path)
            self.assertEqual(len(rules), 1)
            self.assertEqual(interval, 300)


class BrokerTests(unittest.TestCase):
    def test_order_validation(self) -> None:
        with self.assertRaises(ValueError):
            OrderRequest(symbol="600519", side="hold", quantity=100, price=10)
        with self.assertRaises(ValueError):
            OrderRequest(symbol="600519", side="buy", quantity=100)
        with self.assertRaises(ValueError):
            OrderRequest(symbol="600519", side="buy", quantity=-1, price=10)

    def test_preview_pass_and_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            guard = _guard(Path(tmp))
            self.assertTrue(guard.preview(_order()).approved)
            self.assertFalse(guard.preview(_order(quantity=10000)).approved)
            self.assertFalse(guard.preview(_order(price=11.0)).approved)
            self.assertFalse(guard.preview(_order(quantity=150)).approved)

    def test_unregistered_plan_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            guard = _guard(Path(tmp))
            order = OrderRequest(
                symbol="600519", side="buy", quantity=100, price=10, plan_id="missing"
            )
            self.assertFalse(guard.preview(order).approved)

    def test_dry_run_and_explicit_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            guard = _guard(Path(tmp))
            self.assertEqual(guard.submit(_order())["result"]["status"], "dry_run")
            guard.dry_run = False
            self.assertEqual(guard.submit(_order())["result"]["status"], "rejected")
            result = guard.submit(_order(), confirm=CONFIRM_PHRASE, fill_price=10.02)
            self.assertEqual(result["result"]["status"], "paper_filled")
            self.assertEqual(result["result"]["filled_price"], 10.02)

    def test_manual_broker_never_submits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            guard = TradeGuard(
                ManualBroker(root / "manual.jsonl"),
                {"account_equity": 100000, "dry_run": False},
                audit=root / "audit.jsonl",
            )
            guard.register_plan("p1", PLAN)
            result = guard.submit(_order(), confirm=CONFIRM_PHRASE)
            self.assertEqual(result["result"]["status"], "manual")

    def test_live_adapter_requires_injected_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adapter = LiveAdapter(ledger=Path(tmp) / "live.jsonl")
            result = adapter.place(_order())
            self.assertEqual(result.status, "rejected")
            self.assertIn("未注入", result.message)

    def test_audit_records_all_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            guard = _guard(Path(tmp))
            guard.submit(_order())
            events = [item["event"] for item in guard.audit_log()]
            self.assertIn("preview", events)
            self.assertIn("submit", events)


class WebIntegrationTests(unittest.TestCase):
    def test_monitor_and_broker_apis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = {
                "rules": [
                    {
                        "id": "r1",
                        "symbol": "600519",
                        "kind": "day_change",
                        "threshold": 4,
                    }
                ],
                "scan_interval_seconds": 300,
            }
            app = WebApp(
                root=root,
                quote_provider=FakeQuote(),
                alert_store=WebAlertStore(root / "alerts.jsonl"),
                seen_store=WebSeenStore(root / "seen.json"),
                broker_config={"account_equity": 100000, "risk_pct": 1, "dry_run": True},
            )
            self.assertEqual(app.api("GET", "/api/monitor/rules")[1]["kinds"], sorted(
                app.api("GET", "/api/monitor/rules")[1]["kinds"]
            ))
            self.assertEqual(app.api("POST", "/api/monitor/config", config)[0], 200)
            status, scan = app.api("POST", "/api/monitor/scan", {})
            self.assertEqual(status, 200)
            self.assertEqual(len(scan["alerts"]), 1)
            self.assertEqual(len(app.api("GET", "/api/monitor/alerts")[1]["items"]), 1)
            self.assertEqual(app.api("POST", "/api/broker/plans", {"plan_id": "p1", "config": PLAN})[0], 201)
            order = {
                "symbol": "600519",
                "side": "buy",
                "quantity": 100,
                "price": 10,
                "stop_price": 9.2,
                "plan_id": "p1",
            }
            status, preview = app.api("POST", "/api/broker/preview", {"order": order})
            self.assertEqual(status, 200)
            self.assertTrue(preview["approved"])
            status, submitted = app.api(
                "POST",
                "/api/broker/submit",
                {"order": order, "dry_run": False, "confirm": CONFIRM_PHRASE},
            )
            self.assertEqual(status, 200)
            self.assertEqual(submitted["result"]["status"], "dry_run")  # 默认禁止网页纸面提交
            self.assertGreaterEqual(len(app.api("GET", "/api/broker/audit")[1]["items"]), 2)

    def test_web_page_contains_new_tabs(self) -> None:
        status, body, _ = WebApp().static("/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn('data-tab="monitor"', text)
        self.assertIn('data-tab="broker"', text)


if __name__ == "__main__":
    unittest.main()
