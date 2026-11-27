import json
import re
import unittest

from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.analysis import LLMSynthesizer


class LLMSynthesizerTests(unittest.TestCase):
    def setUp(self):
        self.registry = create_default_registry(notes_root="tests/no_notes")
        self.numbers = {"pe": {"price": 10, "eps": 0.5}}

    def test_only_claims_with_valid_evidence_ids_survive(self):
        def fake_llm(prompt):
            evidence_id = re.search(r"id=([0-9a-f]{12})", prompt).group(1)
            return json.dumps(
                [
                    {
                        "statement": "按输入计算 PE 为 20.00×",
                        "evidence_ids": [evidence_id],
                    },
                    {
                        "statement": "这条结论没有有效证据",
                        "evidence_ids": ["does-not-exist"],
                    },
                ]
            )

        agent = ResearchAgent(self.registry, synthesizer=LLMSynthesizer(fake_llm))
        report = agent.run("估值", numbers=self.numbers, as_of="2026Q2")
        self.assertEqual(len(report.findings), 1)
        self.assertIn("20.00×", report.findings[0].statement)
        self.assertTrue(any("缺少有效证据被丢弃" in gap for gap in report.gaps))
        self.assertFalse(any("结论含数字但无证据" in flag for flag in report.flags))

    def test_malformed_output_adds_gap_without_findings(self):
        agent = ResearchAgent(
            self.registry, synthesizer=LLMSynthesizer(lambda _: "不是 JSON")
        )
        report = agent.run("估值", numbers=self.numbers, as_of="2026Q2")
        self.assertEqual(report.findings, [])
        self.assertTrue(any("LLM 输出解析失败" in gap for gap in report.gaps))

    def test_no_evidence_short_circuits(self):
        called = []

        def fake_llm(prompt):
            called.append(prompt)
            return "[]"

        agent = ResearchAgent(
            self.registry, synthesizer=LLMSynthesizer(fake_llm)
        )
        report = agent.run("没有任何数据的问题")
        self.assertEqual(called, [])
        self.assertTrue(any("未收到证据" in gap for gap in report.gaps))


if __name__ == "__main__":
    unittest.main()
