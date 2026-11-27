import unittest

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.providers.base import DataUnavailable, MarketDataProvider
from openalpha.models import Evidence


class StaticProvider:
    name = "static-test"

    def __init__(self, evidence):
        self.evidence = evidence

    def fetch(self, ticker):
        return self.evidence


class MissingProvider:
    name = "missing-test"

    def fetch(self, ticker):
        raise DataUnavailable("测试数据源未覆盖")


class AgentTests(unittest.TestCase):
    def test_no_data_produces_gap_not_fake_number(self):
        report = ResearchAgent(create_default_registry(notes_root="tests/no_notes")).run("某公司地址")
        self.assertEqual(report.findings, [])
        self.assertTrue(any("当前数据源未覆盖" in gap for gap in report.gaps))

    def test_calculator_requires_as_of_and_flags_missing(self):
        registry = create_default_registry(notes_root="tests/no_notes")
        report = ResearchAgent(registry).run(
            "估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
        )
        self.assertTrue(any("市盈率 PE = 20.00×" in f.statement for f in report.findings))
        self.assertTrue(any("缺少数据时点" in flag for flag in report.flags))

    def test_with_as_of_no_timestamp_flag(self):
        registry = create_default_registry(notes_root="tests/no_notes")
        report = ResearchAgent(registry).run(
            "估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
            as_of="2026Q2",
        )
        self.assertFalse(any("缺少数据时点" in flag for flag in report.flags))
        self.assertTrue(
            any("2026Q2" in f.evidence[0].citation for f in report.findings)
        )

    def test_market_provider_evidence(self):
        evidence = [
            Evidence(
                statement="测试标的收于 100 元（测试数据由调用方提供）",
                source="测试 provider（调用方注入）",
                as_of="2026-11-27",
                quality="primary",
            )
        ]
        registry = create_default_registry(
            provider=StaticProvider(evidence), notes_root="tests/no_notes"
        )
        report = ResearchAgent(registry).run("测试标的", ticker="TEST")
        self.assertTrue(any("测试标的收于" in f.statement for f in report.findings))

    def test_missing_provider_is_recorded_as_gap(self):
        registry = create_default_registry(
            provider=MissingProvider(), notes_root="tests/no_notes"
        )
        report = ResearchAgent(registry).run("测试标的", ticker="TEST")
        self.assertTrue(any("测试数据源未覆盖" in gap for gap in report.gaps))

    def test_disclaimer_always_present(self):
        report = ResearchAgent(create_default_registry(notes_root="tests/no_notes")).run("问题")
        self.assertIn("不构成投资建议", report.disclaimer)

    def test_unstructured_as_of_is_flagged_and_gapped(self):
        report = ResearchAgent(
            create_default_registry(notes_root="tests/no_notes")
        ).run(
            "估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
            as_of="昨天",
        )
        self.assertTrue(any("无法结构化" in gap for gap in report.gaps))
        self.assertTrue(any("无法结构化" in flag for flag in report.flags))

    def test_weekend_day_is_flagged(self):
        report = ResearchAgent(
            create_default_registry(notes_root="tests/no_notes")
        ).run(
            "估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
            as_of="2026-11-28",  # 周六
        )
        self.assertTrue(any("非交易日" in flag for flag in report.flags))

    def test_strict_as_of_rejects_invalid_input(self):
        with self.assertRaises(ValueError):
            ResearchAgent(
                create_default_registry(notes_root="tests/no_notes")
            ).run(
                "估值",
                numbers={"pe": {"price": 10, "eps": 0.5}},
                as_of="昨天",
                strict_as_of=True,
            )

    def test_fiscal_mismatch_is_flagged(self):
        from openalpha.fiscal import FiscalCalendar

        report = ResearchAgent(
            create_default_registry(notes_root="tests/no_notes")
        ).run(
            "估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
            as_of="2026Q2",
            fiscal_calendar=FiscalCalendar(year_end_month=3, year_end_day=31),
        )
        self.assertTrue(any("财年口径不一致" in flag for flag in report.flags))


if __name__ == "__main__":
    unittest.main()
