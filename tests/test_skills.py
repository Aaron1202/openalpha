"""内置技能测试：正常路径、无数据路径与边界路径。"""

from __future__ import annotations

import contextlib
import io
import unittest

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.cli import main
from openalpha.fiscal import FiscalCalendar
from openalpha.models import Evidence
from openalpha.skills import (
    BacktestOverfitSkill,
    DebateSkill,
    FinancialStatementSkill,
    ValuationSkill,
    register_builtin_skills,
)
from openalpha.tools import CalculatorTool


def context(**kwargs):
    base = {
        "question": "测试",
        "evidence": [],
        "numbers": {},
        "as_of": "2026Q2",
        "gaps": [],
    }
    base.update(kwargs)
    return base


class ValuationSkillTests(unittest.TestCase):
    def test_dcf_discounts_all_cashflows(self):
        out = ValuationSkill().run(
            context(numbers={"dcf": {"cashflows": [100, 120], "discount_rate": 0.1}})
        )
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0].value, 100 / 1.1 + 120 / 1.21, places=4)
        self.assertEqual(out[0].metric, "dcf_value")
        self.assertEqual(out[0].quality, "unverified")
        self.assertEqual(out[0].as_of, "2026Q2")

    def test_dcf_includes_terminal_value(self):
        out = ValuationSkill().run(
            context(
                numbers={
                    "dcf": {
                        "cashflows": [100],
                        "discount_rate": 0.1,
                        "terminal_value": 200,
                    }
                }
            )
        )
        self.assertAlmostEqual(out[0].value, 100 / 1.1 + 200 / 1.1, places=4)

    def test_dcf_missing_rate_is_gap(self):
        ctx = context(numbers={"dcf": {"cashflows": [100]}})
        out = ValuationSkill().run(ctx)
        self.assertEqual(out, [])
        self.assertTrue(any("discount_rate" in item for item in ctx["gaps"]))

    def test_pe_template_check(self):
        out = ValuationSkill().run(context(numbers={"pe": {"price": 10, "eps": 0.5}}))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].metric, "valuation_inputs")

    def test_pe_missing_input_is_gap(self):
        ctx = context(numbers={"pe": {"price": 10}})
        out = ValuationSkill().run(ctx)
        self.assertEqual(out, [])
        self.assertTrue(any("eps" in item for item in ctx["gaps"]))

    def test_no_numbers_returns_empty(self):
        out = ValuationSkill().run(context())
        self.assertEqual(out, [])

    def test_calculator_ignores_skill_sections(self):
        out = CalculatorTool().run(metrics={"dcf": {"cashflows": [100]}})
        self.assertEqual(out, [])


class FinancialStatementSkillTests(unittest.TestCase):
    def test_yoy_and_qoq(self):
        out = FinancialStatementSkill().run(
            context(
                as_of=None,
                numbers={
                    "financials": {
                        "revenue": {"current": 120, "previous": 100, "prior": 110}
                    }
                },
            )
        )
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].value, 20.0)
        self.assertAlmostEqual(out[1].value, 9.0909, places=3)
        self.assertTrue(all(item.quality == "unverified" for item in out))

    def test_zero_base_is_gap(self):
        ctx = context(
            as_of=None,
            numbers={"financials": {"revenue": {"current": 120, "previous": 0}}},
        )
        out = FinancialStatementSkill().run(ctx)
        self.assertEqual(out, [])
        self.assertTrue(any("基期为 0" in item for item in ctx["gaps"]))

    def test_fiscal_alignment_ok(self):
        out = FinancialStatementSkill().run(context(as_of="2026Q2"))
        self.assertEqual(len(out), 1)
        self.assertIn("口径一致", out[0].statement)

    def test_fiscal_mismatch_detected(self):
        fiscal = FiscalCalendar(year_end_month=3, year_end_day=31)
        out = FinancialStatementSkill().run(
            context(as_of="2026Q2", fiscal_calendar=fiscal)
        )
        self.assertEqual(len(out), 1)
        self.assertIn("口径不符", out[0].statement)

    def test_no_input_returns_empty(self):
        out = FinancialStatementSkill().run(context(as_of=None))
        self.assertEqual(out, [])


class DebateSkillTests(unittest.TestCase):
    def test_default_sides_reference_evidence(self):
        primary = Evidence(
            statement="公告：营收增长",
            source="巨潮资讯网",
            as_of="2026Q2",
            metric="announcement",
            quality="primary",
        )
        weak = Evidence(
            statement="输入估算",
            source="调用方输入",
            as_of="2026Q2",
            quality="unverified",
        )
        out = DebateSkill().run(context(evidence=[primary, weak]))
        self.assertEqual(len(out), 2)
        self.assertTrue(any("看多论点" in item.statement for item in out))
        self.assertTrue(any("风险论点" in item.statement for item in out))
        self.assertTrue(all("依据证据" in item.statement for item in out))

    def test_custom_point_ok(self):
        item = Evidence(
            statement="一手公告",
            source="巨潮资讯网",
            as_of="2026Q2",
            quality="primary",
        )
        out = DebateSkill().run(
            context(
                evidence=[item],
                numbers={
                    "debate": {
                        "bear": [
                            {"statement": "需核实原文", "evidence_ids": [item.id]}
                        ]
                    }
                },
            )
        )
        self.assertEqual(len(out), 1)
        self.assertIn(item.id, out[0].statement)

    def test_custom_point_with_unknown_id_is_gap(self):
        ctx = context(
            numbers={
                "debate": {"bull": [{"statement": "增长快", "evidence_ids": ["missing"]}]}
            }
        )
        out = DebateSkill().run(ctx)
        self.assertEqual(out, [])
        self.assertTrue(any("未登记证据" in item for item in ctx["gaps"]))

    def test_custom_point_without_ids_is_gap(self):
        ctx = context(numbers={"debate": {"bull": [{"statement": "增长快"}]}})
        out = DebateSkill().run(ctx)
        self.assertEqual(out, [])
        self.assertTrue(any("未引用证据" in item for item in ctx["gaps"]))

    def test_no_evidence_returns_empty(self):
        out = DebateSkill().run(context())
        self.assertEqual(out, [])


class BacktestOverfitSkillTests(unittest.TestCase):
    def test_detects_decay_and_short_history(self):
        out = BacktestOverfitSkill().run(
            context(
                numbers={
                    "backtest": {
                        "in_sample": {"sharpe": 2.0},
                        "out_of_sample": {"sharpe": 0.8},
                        "observations": 40,
                    }
                }
            )
        )
        self.assertEqual(len(out), 2)
        self.assertTrue(all(item.metric == "overfit_risk" for item in out))

    def test_detects_multiple_testing(self):
        out = BacktestOverfitSkill().run(
            context(numbers={"backtest": {"trials": 50}})
        )
        self.assertEqual(len(out), 1)
        self.assertIn("多重检验", out[0].statement)

    def test_detects_parameter_sensitivity(self):
        out = BacktestOverfitSkill().run(
            context(numbers={"backtest": {"param_results": [1.0, 2.0]}})
        )
        self.assertEqual(len(out), 1)
        self.assertIn("参数选择敏感", out[0].statement)

    def test_invalid_input_is_gap(self):
        ctx = context(numbers={"backtest": {"trials": "abc"}})
        out = BacktestOverfitSkill().run(ctx)
        self.assertEqual(out, [])
        self.assertTrue(any("trials" in item for item in ctx["gaps"]))

    def test_no_backtest_returns_empty(self):
        out = BacktestOverfitSkill().run(context())
        self.assertEqual(out, [])


class BuiltinSkillIntegrationTests(unittest.TestCase):
    def test_default_registry_has_no_skills(self):
        self.assertEqual(create_default_registry().skills, {})

    def test_register_all_builtin_skills(self):
        registry = create_default_registry()
        register_builtin_skills(registry)
        self.assertEqual(
            set(registry.skills),
            {
                "valuation",
                "financial_statement",
                "debate",
                "backtest_overfit",
                "quantitative",
                "trader_playbook",
                "stock_screener",
            },
        )

    def test_registered_skill_runs_in_agent(self):
        registry = create_default_registry()
        register_builtin_skills(registry, {"valuation"})
        report = ResearchAgent(registry).run(
            "估值",
            numbers={"dcf": {"cashflows": [100], "discount_rate": 0.1}},
            as_of="2026Q2",
        )
        self.assertTrue(any("DCF" in item.statement for item in report.findings))

    def test_cli_rejects_unknown_skill(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["research", "测试", "--skills", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("未知技能", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
