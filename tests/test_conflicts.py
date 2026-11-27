import json
import unittest

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.analysis import detect_conflicts, render_json
from openalpha.models import Evidence


def observation(value: float, source: str, as_of: str = "2026Q2") -> Evidence:
    return Evidence(
        statement=f"{source} 的 PE = {value}",
        source=source,
        as_of=as_of,
        metric="pe",
        value=value,
        unit="×",
        quality="secondary",
    )


class AlternativeProvider:
    name = "alternative-test"
    quality = "secondary"

    def fetch(self, ticker):
        return [observation(25, "另一来源")]


class ConflictTests(unittest.TestCase):
    def test_detects_different_values_in_same_period(self):
        conflicts = detect_conflicts([observation(20, "来源A"), observation(25, "来源B")])
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].metric, "pe")
        self.assertEqual(conflicts[0].as_of, "2026Q2")
        self.assertIn("25×", conflicts[0].note)

    def test_same_value_is_not_a_conflict(self):
        conflicts = detect_conflicts([observation(20, "来源A"), observation(20, "来源B")])
        self.assertEqual(conflicts, [])

    def test_different_period_is_not_a_conflict(self):
        conflicts = detect_conflicts(
            [observation(20, "来源A"), observation(25, "来源B", as_of="2026Q3")]
        )
        self.assertEqual(conflicts, [])

    def test_evidence_without_value_is_ignored(self):
        plain = Evidence(
            statement="PE 未提供结构化数值",
            source="来源A",
            as_of="2026Q2",
            metric="pe",
        )
        self.assertEqual(detect_conflicts([plain]), [])

    def test_agent_exposes_conflicts_in_report_flags_and_json(self):
        registry = create_default_registry(
            provider=AlternativeProvider(), notes_root="tests/no_notes"
        )
        report = ResearchAgent(registry).run(
            "估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
            as_of="2026Q2",
            ticker="TEST",
        )
        self.assertEqual(len(report.conflicts), 1)
        self.assertTrue(any("证据分歧" in flag for flag in report.flags))
        self.assertTrue(
            any("多值分歧" in (finding.caveat or "") for finding in report.findings)
        )
        data = json.loads(render_json(report))
        self.assertEqual(len(data["conflicts"]), 1)
        self.assertEqual(len(data["conflicts"][0]["observations"]), 2)

    def test_evidence_rejects_non_finite_value(self):
        with self.assertRaises(ValueError):
            Evidence(statement="x", source="s", as_of="2026Q2", value=float("nan"))


if __name__ == "__main__":
    unittest.main()
