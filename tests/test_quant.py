"""量化分析核心、工具与技能的测试。"""

from __future__ import annotations

import math
import unittest

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.quant import (
    analyze,
    cumulative_return,
    max_drawdown,
    prices_to_returns,
    relative_strength_index,
    simple_moving_average,
    value_at_risk,
)
from openalpha.skills import register_builtin_skills
from openalpha.tools import QuantTool

PRICES = [100, 110, 99, 108.9, 120, 132, 118.8, 130.68, 143.75]


class QuantCoreTests(unittest.TestCase):
    def test_returns_and_cumulative(self):
        returns = prices_to_returns(PRICES)
        self.assertEqual(len(returns), len(PRICES) - 1)
        self.assertAlmostEqual(cumulative_return(returns).value, 43.75, places=6)

    def test_max_drawdown_from_peak(self):
        self.assertAlmostEqual(max_drawdown(PRICES).value, -10.0, places=6)

    def test_var_is_positive_loss(self):
        result = value_at_risk([-0.05, -0.03, -0.01, 0.02, 0.04], 0.95)
        self.assertGreater(result.value, 0)
        self.assertEqual(result.unit, "%")

    def test_sma_last_window(self):
        result = simple_moving_average(PRICES, 5)
        self.assertAlmostEqual(result.value, sum(PRICES[-5:]) / 5, places=6)

    def test_rsi_all_gains_is_100(self):
        result = relative_strength_index([100, 101, 102, 103, 104], 4)
        self.assertEqual(result.value, 100.0)

    def test_empty_sequence_rejected(self):
        with self.assertRaises(ValueError):
            prices_to_returns([])

    def test_nonpositive_price_rejected(self):
        with self.assertRaises(ValueError):
            prices_to_returns([100, 0, 110])

    def test_bool_and_nan_rejected(self):
        with self.assertRaises(ValueError):
            analyze({"returns": [True, 0.01]})
        with self.assertRaises(ValueError):
            analyze({"returns": [0.01, float("nan")]})

    def test_missing_series_rejected(self):
        with self.assertRaises(ValueError):
            analyze({"indicators": ["sharpe"]})

    def test_invalid_confidence_rejected(self):
        with self.assertRaises(ValueError):
            analyze({"returns": [0.01, 0.02], "confidence": 1.2})

    def test_unknown_indicator_rejected(self):
        with self.assertRaises(ValueError):
            analyze({"returns": [0.01], "indicators": ["not_a_metric"]})

    def test_period_longer_than_series_is_error_not_fabrication(self):
        outcome = analyze({"prices": PRICES, "indicators": ["sma"]})
        self.assertEqual(outcome.results, [])
        self.assertTrue(any("sma" in item for item in outcome.errors))

    def test_returns_only_skips_price_dependent_metrics(self):
        outcome = analyze(
            {"returns": [0.1, -0.1, 0.05], "indicators": ["max_drawdown", "sharpe"]}
        )
        self.assertTrue(any(item.metric == "sharpe" for item in outcome.results))
        self.assertTrue(any("max_drawdown" in item for item in outcome.errors))

    def test_all_results_finite(self):
        outcome = analyze({"prices": PRICES})
        self.assertTrue(outcome.results)
        for item in outcome.results:
            self.assertTrue(math.isfinite(item.value))


class QuantToolTests(unittest.TestCase):
    def test_tool_outputs_evidence(self):
        tool = QuantTool()
        evidence = tool.run(
            config={"prices": PRICES, "indicators": ["cumulative_return"]},
            as_of="2026-11-27",
        )
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].metric, "cumulative_return")
        self.assertEqual(evidence[0].quality, "unverified")
        self.assertEqual(evidence[0].as_of, "2026-11-27")
        self.assertIn("调用方提供", evidence[0].source)

    def test_no_config_returns_empty(self):
        self.assertEqual(QuantTool().run(config=None), [])

    def test_config_errors_are_reported_not_raised(self):
        gaps: list[str] = []
        evidence = QuantTool().run(
            config={"prices": PRICES, "indicators": ["sma"]}, gaps=gaps
        )
        self.assertEqual(evidence, [])
        self.assertTrue(gaps)


class QuantSkillIntegrationTests(unittest.TestCase):
    def test_agent_runs_quant_skill(self):
        registry = create_default_registry(notes_root="tests/no_notes")
        register_builtin_skills(registry, {"quantitative"})
        report = ResearchAgent(registry).run(
            "量化",
            numbers={
                "quant": {
                    "prices": PRICES,
                    "indicators": ["cumulative_return", "max_drawdown"],
                }
            },
            as_of="2026-11-27",
        )
        metrics = {
            finding.evidence[0].metric
            for finding in report.findings
            if finding.evidence
        }
        self.assertIn("cumulative_return", metrics)
        self.assertIn("max_drawdown", metrics)
        self.assertTrue(any("免责声明" in report.disclaimer for _ in [0]))

    def test_bad_quant_input_writes_gap(self):
        registry = create_default_registry(notes_root="tests/no_notes")
        register_builtin_skills(registry, {"quantitative"})
        report = ResearchAgent(registry).run(
            "量化",
            numbers={"quant": {"prices": [100, 0, 110]}},
            as_of="2026-11-27",
        )
        self.assertTrue(any("量化技能" in gap for gap in report.gaps))
        self.assertEqual(report.findings, [])

    def test_quant_section_ignored_by_calculator(self):
        registry = create_default_registry(notes_root="tests/no_notes")
        report = ResearchAgent(registry).run(
            "量化", numbers={"quant": {"prices": PRICES}}, as_of="2026-11-27"
        )
        self.assertEqual(report.findings, [])


if __name__ == "__main__":
    unittest.main()
