"""新增能力回归：基本面 / 资金流 provider、回测、组合风险、告警编排与复盘修复。"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from openalpha import backtest, broker, monitor, orchestration, portfolio_risk, trading
from openalpha.models import Evidence
from openalpha.providers.flows import EastmoneyFlowProvider, latest_net_flow_wan
from openalpha.providers.fundamentals import (
    EastmoneyFundamentalProvider,
    growth_rates,
    secucode,
    to_screener_fundamentals,
)
from openalpha.web import WebApp


def synth_bars(count: int = 120, start: float = 100.0) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    day = date(2025, 1, 1)
    price = start
    for index in range(count):
        price *= 1 + 0.001 * ((index % 17) - 8) / 8
        close = round(price, 4)
        out.append(
            {
                "date": (day + timedelta(days=index)).isoformat(),
                "open": round(close * 0.999, 4),
                "close": close,
                "high": round(close * 1.005, 4),
                "low": round(close * 0.995, 4),
                "volume": 1000.0 + index,
                "amount": close * 1000.0,
            }
        )
    return out


def trend_signals(bars: list[dict[str, object]]) -> list[bool]:
    return [
        bars[i]["close"] > sum(x["close"] for x in bars[max(0, i - 10) : i + 1]) / min(11, i + 1)
        for i in range(len(bars))
    ]


class FundamentalProviderTests(unittest.TestCase):
    def test_secucode_formats(self) -> None:
        self.assertEqual(secucode("600519"), "600519.SH")
        self.assertEqual(secucode("sh600519"), "600519.SH")
        self.assertEqual(secucode("600519.SH"), "600519.SH")
        self.assertEqual(secucode("000858"), "000858.SZ")
        with self.assertRaises(Exception):
            secucode("AAPL")

    def test_fetch_with_injected_opener(self) -> None:
        payload = {
            "result": {
                "data": [
                    {
                        "REPORT_DATE": "2026-09-30 00:00:00",
                        "REPORT_TYPE": "三季报",
                        "ROEJQ": 24.47,
                        "EPSJB": 51.53,
                        "TOTALOPERATEREVE": 100.0,
                        "PARENTNETPROFIT": 50.0,
                    },
                    {
                        "REPORT_DATE": "2025-09-30 00:00:00",
                        "REPORT_TYPE": "三季报",
                        "ROEJQ": 22.0,
                        "EPSJB": 48.0,
                        "TOTALOPERATEREVE": 80.0,
                        "PARENTNETPROFIT": 45.0,
                    },
                ]
            }
        }
        provider = EastmoneyFundamentalProvider(opener=lambda url: json.dumps(payload).encode())
        evidence = provider.fetch("600519")
        self.assertEqual(len(evidence), 8)
        self.assertTrue(all(item.quality == "secondary" for item in evidence))
        self.assertTrue(all(item.source == provider.source for item in evidence))
        self.assertTrue(all(item.as_of for item in evidence))

        values, gaps = growth_rates(evidence)
        self.assertAlmostEqual(values["revenue_growth"], 25.0)
        self.assertAlmostEqual(values["profit_growth"], 100.0 / 9.0)

        screener_input, gaps = to_screener_fundamentals(evidence, pe=21.5)
        self.assertAlmostEqual(screener_input["roe"]["value"], 24.47)
        self.assertEqual(screener_input["roe"]["quality"], "secondary")
        self.assertEqual(screener_input["roe"]["as_of"], "2026-09-30")
        self.assertAlmostEqual(screener_input["pe"]["value"], 21.5)
        self.assertEqual(screener_input["pe"]["quality"], "unverified")
        self.assertTrue(any("PB" in gap for gap in gaps))

    def test_output_feeds_screener_directly(self) -> None:
        from openalpha import screener as screener_module

        evidence = [
            Evidence(
                statement="x", source="F10", as_of="2026-09-30",
                metric=f"fundamental.{name}", quality="secondary", value=value,
            )
            for name, value in (("roe", 24.47), ("revenue_growth", 1.82), ("profit_growth", -0.25))
        ]
        fundamentals, _ = to_screener_fundamentals(
            evidence, pe=21.5, pb=3.0, pe_source="调用方估值", pe_as_of="2026-11-27"
        )
        result = screener_module.evaluate_candidate(
            "medium_long",
            {
                "symbol": "600519",
                "bars": synth_bars(150),
                "fundamentals": fundamentals,
                "source": "test",
                "as_of": "2026-11-27",
                "quality": "unverified",
            },
        )
        self.assertFalse(any("必须是对象" in gap or "缺少合法出处" in gap for gap in result.gaps))
        factor_names = {factor.key for factor in result.factors}
        self.assertIn("fundamentals", factor_names)

    def test_dirty_values_are_skipped(self) -> None:
        payload = {
            "result": {
                "data": [
                    {
                        "REPORT_DATE": "2026-09-30 00:00:00",
                        "ROEJQ": "not-a-number",
                        "EPSJB": float("nan"),
                        "TOTALOPERATEREVE": None,
                        "PARENTNETPROFIT": 50.0,
                    }
                ]
            }
        }
        provider = EastmoneyFundamentalProvider(opener=lambda url: json.dumps(payload).encode())
        evidence = provider.fetch("600519")
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].metric, "fundamental.profit")


class FlowProviderTests(unittest.TestCase):
    def test_parse_and_wan_conversion(self) -> None:
        payload = {
            "data": {
                "name": "贵州茅台",
                "klines": [
                    "2026-11-26,1000000.0,-10000.0,-200000.0,300000.0,700000.0",
                    "2026-11-27,-99238900.0,10000.0,200000.0,-300000.0,-9890000.0",
                    "bad-row",
                ],
            }
        }
        provider = EastmoneyFlowProvider(opener=lambda url: json.dumps(payload).encode())
        evidence = provider.fetch("sh600519", limit=5)
        self.assertEqual(len(evidence), 10)
        self.assertTrue(all(item.quality == "secondary" for item in evidence))
        value, day = latest_net_flow_wan(evidence)
        self.assertEqual(day, "2026-11-27")
        self.assertAlmostEqual(value, -9923.89)

    def test_empty_payload_raises(self) -> None:
        provider = EastmoneyFlowProvider(opener=lambda url: json.dumps({"data": {}}).encode())
        with self.assertRaises(Exception):
            provider.fetch("600519")


class BacktestEngineTests(unittest.TestCase):
    def test_trades_costs_and_t_plus_1(self) -> None:
        bars = synth_bars()
        result = backtest.run_backtest({"AAA": bars}, {"AAA": trend_signals(bars)})
        self.assertGreater(len(result.trades), 0)
        self.assertTrue(any(item["side"] == "buy" for item in result.trades))
        self.assertTrue(any(item["side"] == "sell" for item in result.trades))
        self.assertTrue(all(item["holding_days"] >= 1 for item in result.trades if item["side"] == "sell"))
        self.assertGreater(result.metrics["cost_total"], 0)
        self.assertEqual(len(result.equity_curve), len(bars))
        self.assertIsNotNone(result.metrics["win_rate_pct"])

    def test_signal_executes_next_day_not_same_day(self) -> None:
        bars = synth_bars(20)
        signals = [False] * 5 + [True] * 15
        result = backtest.run_backtest(
            {"AAA": bars},
            {"AAA": signals},
            backtest.BacktestConfig(initial_cash=100000.0, max_position_pct=100.0),
        )
        buys = [item for item in result.trades if item["side"] == "buy"]
        self.assertTrue(buys)
        self.assertEqual(buys[0]["date"], bars[6]["date"])  # 第 5 根出信号，第 6 根成交
        self.assertNotEqual(buys[0]["date"], bars[5]["date"])
        self.assertEqual(result.metrics["execution_lag_days"], 1)
        self.assertTrue(any("T+1 日收盘成交" in gap for gap in result.gaps))

    def test_signal_length_guard(self) -> None:
        bars = synth_bars()
        with self.assertRaises(ValueError):
            backtest.run_backtest({"AAA": bars}, {"AAA": trend_signals(bars)[:-1]})

    def test_train_test_split(self) -> None:
        bars = synth_bars()
        signals = trend_signals(bars)
        result = backtest.run_train_test({"AAA": bars}, {"AAA": signals}, trials=3)
        self.assertEqual(result["trials"], 3)
        self.assertIn("in_sample", result)
        self.assertIn("out_of_sample", result)
        self.assertTrue(any("样本外区间未参与" in gap for gap in result["gaps"]))

    def test_train_test_output_can_be_audited(self) -> None:
        from openalpha.skills.backtest import BacktestOverfitSkill

        bars = [
            {"date": (date(2025, 1, 1) + timedelta(days=i)).isoformat(), "close": 100.0 * (1.02 ** i)}
            for i in range(60)
        ]
        signals = [True] * 42 + [False] * 18  # 样本内持有、样本外空仓
        result = backtest.run_train_test({"AAA": bars}, {"AAA": signals})
        self.assertIn("return", result["in_sample"])
        self.assertEqual(result["observations"], 60)
        context = {
            "numbers": {
                "backtest": {
                    "in_sample": result["in_sample"],
                    "out_of_sample": result["out_of_sample"],
                    "trials": result["trials"],
                    "observations": result["observations"],
                }
            },
            "gaps": [],
        }
        statements = [item.statement for item in BacktestOverfitSkill().run(context)]
        self.assertTrue(any("收益率" in statement for statement in statements), statements)

    def test_screener_signals_are_bounded(self) -> None:
        bars = synth_bars(150)
        signals = backtest.screener_signals(bars, "short", threshold=60)
        self.assertEqual(len(signals), len(bars))
        self.assertTrue(all(isinstance(value, bool) for value in signals))
        # 前 64 根不足以计算短线因子，必须保持 False，不能偷看未来
        self.assertFalse(any(signals[:64]))


class PortfolioRiskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rets = [0.01 * math.sin(index / 6) + 0.0005 * index / 200 for index in range(200)]
        self.positions = {
            "A": {"weight_pct": 40, "returns": self.rets},
            "B": {"weight_pct": 35, "returns": [value * 0.8 + 0.0002 for value in self.rets]},
            "C": {"weight_pct": 25, "returns": [-value * 0.3 for value in self.rets]},
        }

    def test_risk_outputs(self) -> None:
        result = portfolio_risk.portfolio_risk(self.positions, benchmark=self.rets, confidence=0.95)
        self.assertEqual(result["observations"], 200)
        self.assertGreater(result["annual_volatility_pct"], 0)
        self.assertGreaterEqual(result["var_historical_pct"], 0)
        self.assertGreaterEqual(result["cvar_historical_pct"], result["var_historical_pct"] - 0.01)
        self.assertIsNotNone(result["beta"])
        self.assertGreater(result["hhi_concentration"], 0)
        self.assertIsNotNone(result["diversification_ratio"])
        self.assertEqual(result["correlation_matrix"]["A"]["A"], 1.0)

    def test_weight_gap_and_length_guard(self) -> None:
        result = portfolio_risk.portfolio_risk({"A": {"weight_pct": 60, "returns": self.rets}})
        self.assertTrue(any("权重合计" in gap for gap in result["gaps"]))
        with self.assertRaises(ValueError):
            portfolio_risk.correlation_matrix({"A": self.rets, "B": self.rets[:50]})


class AlertWorkflowTests(unittest.TestCase):
    def test_kind_mapping_and_missing_fields(self) -> None:
        draft = orchestration.alert_to_plan({"id": "a1", "symbol": "600519", "kind": "cost_stop_loss"})
        self.assertEqual(draft.intent, "exit_review")
        self.assertEqual(len(draft.missing_fields), len(orchestration.REQUIRED_PLAN_FIELDS))
        observe = orchestration.alert_to_plan({"id": "a2", "symbol": "000858", "kind": "day_change"})
        self.assertEqual(observe.intent, "observe")

    def test_double_gate_prevents_auto_submit(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="oa-orch-"))
        guard = broker.TradeGuard(
            broker.PaperBroker(), {"account_equity": 100000.0, "dry_run": True}, audit=tmp / "a.jsonl"
        )
        alerts = [{"id": "a1", "symbol": "600519", "kind": "day_change"}]
        plan = {
            "entry": 100, "stop": 94, "target": 120, "catalyst": True, "trend": True,
            "volume": True, "market_support": "支持", "sector_support": "主线",
            "stop_confirm": "收盘", "on_invalidation": "退出",
        }
        orders = {"a1": {"quantity": 100, "price": 100, "stop_price": 94}}
        result = orchestration.run_workflow(
            alerts, guard=guard, plans={"a1": plan}, preview_orders=orders,
            auto_submit=True, confirm=broker.CONFIRM_PHRASE,
        )
        self.assertEqual(result["submissions"], [])
        self.assertEqual(len(result["previews"]), 1)
        self.assertTrue(any("acknowledge_auto_submit" in gap for gap in result["gaps"]))

        approved = orchestration.run_workflow(
            alerts,
            guard=guard,
            plans={"a1": plan},
            preview_orders=orders,
            auto_submit=True,
            confirm=broker.CONFIRM_PHRASE,
            config={"acknowledge_auto_submit": True},
        )
        self.assertEqual(approved["submissions"][0]["status"], "dry_run")


class MonitorFlowIntegrationTests(unittest.TestCase):
    class FakeFlow:
        name = "fake_flow"
        source = "测试资金流源"
        quality = "secondary"

        def __init__(self, value: float | None = -60_000_000.0, fail: bool = False) -> None:
            self.value = value
            self.fail = fail
            self.calls = 0

        def fetch(self, symbol: str, limit: int = 1) -> list[Evidence]:
            self.calls += 1
            if self.fail:
                raise Exception("接口不可达")
            if self.value is None:
                return []
            return [
                Evidence(
                    statement="x", source=self.source, as_of="2026-11-27",
                    metric="capital_flow.main_net", quality="secondary",
                    value=self.value, unit="CNY",
                )
            ]

    def _engine(self, flow: object, params: dict | None = None) -> tuple[object, object]:
        tmp = Path(tempfile.mkdtemp(prefix="oa-flow-"))
        rule = monitor.rule_from_dict(
            {
                "id": "f1",
                "symbol": "600519",
                "kind": "capital_flow",
                "threshold": 5000,
                "params": params or {},
            }
        )
        engine = monitor.MonitorEngine(
            [rule],
            flow_provider=flow,
            store=monitor.AlertStore(tmp / "alerts.jsonl"),
            seen_store=monitor.SeenStore(tmp / "seen.json"),
        )
        return engine, tmp

    def test_flow_provider_feeds_rule(self) -> None:
        from openalpha import monitor

        flow = self.FakeFlow()
        engine, _ = self._engine(flow)
        result = engine.scan_once()
        self.assertEqual(flow.calls, 1)
        self.assertEqual(len(result["alerts"]), 1)
        alert = result["alerts"][0]
        self.assertEqual(alert["value"], -6000.0)
        self.assertEqual(alert["source"], "测试资金流源")
        self.assertEqual(alert["as_of"], "2026-11-27")
        self.assertEqual(alert["quality"], "secondary")
        self.assertEqual(result["data_sources"]["flow"]["name"], "fake_flow")

    def test_manual_net_flow_takes_priority(self) -> None:
        from openalpha import monitor

        flow = self.FakeFlow()
        engine, _ = self._engine(flow, {"net_flow": 8000.0})
        result = engine.scan_once()
        self.assertEqual(flow.calls, 0)
        self.assertEqual(len(result["alerts"]), 1)
        self.assertEqual(result["alerts"][0]["source"], "调用方输入（未核实）")

    def test_fetch_failure_writes_gap(self) -> None:
        from openalpha import monitor

        flow = self.FakeFlow(fail=True)
        engine, _ = self._engine(flow)
        result = engine.scan_once()
        self.assertEqual(result["alerts"], [])
        self.assertTrue(any("资金流取数失败" in gap for gap in result["gaps"]))


class JournalReviewBugTests(unittest.TestCase):
    def test_missing_holding_days_do_not_shift_pairs(self) -> None:
        trades = [
            {"pnl": 500},
            {"pnl": 200, "holding_days": 2, "followed_plan": True},
            {"pnl": -300, "holding_days": 10, "followed_plan": False},
        ]
        result = trading.journal_review({"trades": trades}).to_dict()
        values = {item["key"]: item["value"] for item in result["items"]}
        self.assertEqual(values["disposal_effect"], "亏损单平均持有 10.0 天，盈利单 2.0 天")


class WebAdvancedApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="oa-web-advanced-")
        self.app = WebApp(root=self.tmp)

    def test_backtest_api(self) -> None:
        status, payload = self.app.api(
            "POST",
            "/api/backtest",
            json.dumps({"bars": {"AAA": synth_bars()}, "signals": {"AAA": trend_signals(synth_bars())}}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertIn("metrics", payload)

    def test_risk_and_alert_api(self) -> None:
        rets = [0.01 * math.sin(i / 7) for i in range(60)]
        status, payload = self.app.api(
            "POST",
            "/api/portfolio-risk",
            json.dumps({"positions": {"A": {"weight_pct": 100, "returns": rets}}}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["observations"], 60)

        status, payload = self.app.api(
            "POST",
            "/api/alert-plan",
            json.dumps({"alerts": [{"id": "x", "symbol": "600519", "kind": "day_change"}]}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["submissions"], [])
        self.assertEqual(payload["drafts"][0]["intent"], "observe")

    def test_bad_input_is_400(self) -> None:
        for path, body in (
            ("/api/backtest", b"{}"),
            ("/api/portfolio-risk", b"{}"),
            ("/api/alert-plan", b"{}"),
        ):
            status, payload = self.app.api("POST", path, body)
            self.assertEqual(status, 400, path)
            self.assertIn("error", payload)


if __name__ == "__main__":
    unittest.main()
