import json
import unittest

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.analysis import render_json


class ProvenanceTests(unittest.TestCase):
    def test_json_contains_full_evidence_chain(self):
        report = ResearchAgent(
            create_default_registry(notes_root="tests/no_notes")
        ).run(
            "按输入计算估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
            as_of="2026Q2",
        )
        data = json.loads(render_json(report))
        self.assertEqual(data["schema_version"], "openalpha.report/v1")
        self.assertEqual(data["question"], "按输入计算估值")
        self.assertEqual(len(data["findings"]), 1)
        evidence = data["findings"][0]["evidence"][0]
        self.assertTrue(evidence["id"])
        self.assertIn("调用方提供的输入", evidence["source"])
        self.assertEqual(evidence["as_of"], "2026Q2")
        self.assertEqual(evidence["quality"], "unverified")
        self.assertIn("不构成投资建议", data["disclaimer"])
        self.assertTrue(data["flags"])

    def test_as_of_structured_is_exported(self):
        report = ResearchAgent(
            create_default_registry(notes_root="tests/no_notes")
        ).run(
            "按输入计算估值",
            numbers={"pe": {"price": 10, "eps": 0.5}},
            as_of="2026Q2",
        )
        data = json.loads(render_json(report))
        evidence = data["findings"][0]["evidence"][0]
        structured = evidence["as_of_structured"]
        self.assertEqual(structured["precision"], "quarter")
        self.assertEqual(structured["start"], "2026-04-01")
        self.assertEqual(structured["end"], "2026-06-30")
        self.assertIsNone(evidence["as_of_error"])

    def test_evidence_ids_unique(self):
        report = ResearchAgent(
            create_default_registry(notes_root="tests/no_notes")
        ).run(
            "多指标",
            numbers={
                "pe": {"price": 10, "eps": 0.5},
                "pb": {"price": 10, "bvps": 5},
            },
            as_of="2026Q2",
        )
        ids = [e.id for f in report.findings for e in f.evidence]
        self.assertEqual(len(ids), 2)
        self.assertNotEqual(ids[0], ids[1])


if __name__ == "__main__":
    unittest.main()
