"""资深交易员能力引擎、工具、技能与 Web 接口的测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.feedback import FeedbackStore
from openalpha.portfolio import PortfolioStore
from openalpha.skills import register_builtin_skills
from openalpha.tools import TradingTool
from openalpha.trading import TRADER_DISCLAIMER, run
from openalpha.web import WebApp


class TradingEngineTests(unittest.TestCase):
    def test_trade_plan_happy_path(self):
        result = run(
            "trade_plan",
            {
                "symbol": "示例",
                "entry": 10,
                "stop": 9.2,
                "target": 12,
                "catalyst": True,
                "trend": True,
                "volume": True,
                "market_support": "支持",
                "sector_support": "主线",
                "stop_confirm": "收盘破位",
                "on_invalidation": "减半观察",
            },
        )
        items = {item.key: item for item in result.items}
        self.assertAlmostEqual(items["risk_reward"].value, 2.5)
        self.assertEqual(items["decision"].value, "按分仓路径执行")
        self.assertEqual(result.disclaimer, TRADER_DISCLAIMER)

    def test_trade_plan_refuses_when_environment_unsupported(self):
        result = run(
            "trade_plan",
            {
                "symbol": "示例",
                "entry": 10,
                "stop": 9.2,
                "target": 12,
                "market_support": "不支持",
                "sector_support": "退潮",
            },
        )
        decision = next(item for item in result.items if item.key == "decision")
        self.assertEqual(decision.value, "不执行或降仓")
        self.assertEqual(decision.level, "block")
        self.assertTrue(result.gaps)

    def test_position_size_from_risk_budget(self):
        result = run(
            "position_size",
            {
                "account_equity": 100000,
                "entry": 10,
                "stop": 9.2,
                "risk_pct": 1,
                "existing_exposure_pct": 30,
                "max_exposure_pct": 60,
                "sector_exposure_pct": 10,
                "max_sector_pct": 30,
            },
        )
        items = {item.key: item for item in result.items}
        self.assertEqual(items["risk_budget"].value, 1000.0)
        self.assertEqual(items["max_shares"].value, 1249)
        self.assertEqual(items["position_pct"].value, "12.49%")
        self.assertEqual(items["trial"].value, "2.50%")
        self.assertEqual(result.gaps, [])

    def test_position_size_blocks_exposure_breach(self):
        result = run(
            "position_size",
            {
                "account_equity": 100000,
                "entry": 10,
                "stop": 9.2,
                "existing_exposure_pct": 50,
                "max_exposure_pct": 55,
            },
        )
        breach = next(item for item in result.items if item.key == "exposure_breach")
        self.assertEqual(breach.level, "block")

    def test_stop_plan_three_dimensions(self):
        result = run(
            "stop_plan",
            {
                "symbol": "示例",
                "entry": 10,
                "stop_price": 9.2,
                "stop_confirm": "收盘破位",
                "logic_breaks": ["催化落空"],
                "time_stop_days": 10,
                "action_on_trigger": "一次性退出",
                "atr": 0.8,
                "cost_basis": 10.5,
            },
        )
        items = {item.key: item for item in result.items}
        self.assertEqual(items["atr_multiple"].value, 1.0)
        self.assertEqual(items["trigger_action"].value, "一次性退出")
        self.assertIn("成本价不是市场变量", items["anchoring"].detail)
        self.assertEqual(result.gaps, [])

    def test_stop_plan_without_action_is_gap(self):
        result = run("stop_plan", {"symbol": "示例", "stop_price": 9.2})
        self.assertTrue(any("触发后动作" in gap for gap in result.gaps))

    def test_portfolio_checkup_layers(self):
        result = run(
            "portfolio_checkup",
            {
                "positions": [
                    {"ticker": "A", "weight_pct": 35, "sector": "科技", "style": "成长", "logic_score": 4, "trend_score": 4},
                    {"ticker": "B", "weight_pct": 25, "sector": "科技", "style": "成长", "logic_score": 2, "trend_score": 2},
                    {"ticker": "C", "weight_pct": 20, "sector": "消费", "style": "价值", "logic_score": 4, "trend_score": 3, "volatility_pct": 12},
                ]
            },
        )
        items = {item.key: item for item in result.items}
        self.assertEqual(items["sector_concentration"].value, "科技 60.00%")
        self.assertEqual(items["sector_concentration"].level, "warn")
        self.assertEqual(items["layer_进攻核心仓"].value, "A")
        self.assertEqual(items["layer_问题仓"].value, "B")
        self.assertIn("B", "；".join(result.gaps))

    def test_stress_test_computes_weighted_shock(self):
        result = run(
            "stress_test",
            {
                "positions": [
                    {"ticker": "A", "weight_pct": 35, "stop_pct": 8},
                    {"ticker": "B", "weight_pct": 25, "stop_pct": 8},
                ],
                "scenarios": [
                    {"name": "指数下跌", "shocks": {"A": -12, "B": -9}},
                    {"name": "缺值情景", "shocks": {"A": -5}},
                ],
            },
        )
        items = {item.key: item for item in result.items}
        self.assertEqual(items["scenario_0"].value, "-6.45%")
        self.assertIn("触发止损", items["scenario_0"].detail)
        self.assertTrue(any("缺少冲击值" in gap for gap in result.gaps))

    def test_monitor_rules_have_14_defaults(self):
        result = run("monitor_rules", {"symbol": "示例"})
        self.assertEqual(len(result.items), 18)  # 14 规则 + 标的/节奏/确认/目标价
        self.assertTrue(any("成本价" in gap for gap in result.gaps))

    def test_journal_review_metrics(self):
        result = run(
            "journal_review",
            {
                "trades": [
                    {"symbol": "A", "pnl": 1200, "holding_days": 3, "followed_plan": True},
                    {"symbol": "B", "pnl": -800, "holding_days": 12, "followed_plan": False},
                    {"symbol": "C", "pnl": 600, "holding_days": 4, "followed_plan": True},
                ]
            },
        )
        items = {item.key: item for item in result.items}
        self.assertEqual(items["win_rate"].value, "66.67%")
        self.assertAlmostEqual(items["payoff"].value, 1.125)
        self.assertAlmostEqual(items["expectation"].value, 333.33, places=2)
        self.assertEqual(items["discipline"].value, "66.67%")
        self.assertEqual(items["disposal_effect"].level, "warn")

    def test_invalid_capability_rejected(self):
        with self.assertRaises(ValueError):
            run("oracle", {})

    def test_invalid_price_rejected(self):
        with self.assertRaises(ValueError):
            run("trade_plan", {"symbol": "示例", "entry": 10, "stop": 10.5, "target": 12})


class TradingIntegrationTests(unittest.TestCase):
    def test_tool_emits_auditable_evidence(self):
        gaps: list[str] = []
        evidence = TradingTool().run(
            {
                "capability": "position_size",
                "config": {"account_equity": 100000, "entry": 10, "stop": 9.2},
            },
            as_of="2026-11-27",
            gaps=gaps,
        )
        self.assertTrue(evidence)
        self.assertTrue(all(item.quality == "unverified" for item in evidence))
        self.assertTrue(all(item.as_of == "2026-11-27" for item in evidence))
        self.assertTrue(gaps)

    def test_skill_runs_through_agent(self):
        registry = create_default_registry()
        register_builtin_skills(registry, {"trader_playbook"})
        report = ResearchAgent(registry).run(
            "交易员检查",
            numbers={
                "trader": {
                    "capability": "position_size",
                    "config": {"account_equity": 100000, "entry": 10, "stop": 9.2},
                }
            },
            as_of="2026-11-27",
        )
        self.assertTrue(report.findings)
        self.assertIn("不" + "构成投资建议", report.disclaimer)
        self.assertEqual(report.to_dict()["schema_version"], "openalpha.report/v1")

    def test_web_api(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = WebApp(
                root=root,
                feedback_store=FeedbackStore(root / "feedback.jsonl"),
                portfolio_store=PortfolioStore(root / "portfolios.json"),
            )
            status, caps = app.api("GET", "/api/trading/capabilities")
            self.assertEqual(status, 200)
            self.assertEqual(len(caps["items"]), 7)
            status, result = app.api(
                "POST",
                "/api/trading/run",
                {
                    "capability": "trade_plan",
                    "config": {
                        "symbol": "示例",
                        "entry": 10,
                        "stop": 9.2,
                        "target": 12,
                        "market_support": "不支持",
                        "sector_support": "退潮",
                    },
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(result["schema_version"], "openalpha.trading/v1")
            health = {item["name"]: item for item in app.health.snapshot()}
            self.assertEqual(health["trading_engine"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
