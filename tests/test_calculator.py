import unittest

from openalpha.tools.calculator import CalculatorTool


class CalculatorTests(unittest.TestCase):
    def setUp(self):
        self.tool = CalculatorTool()

    def test_pe(self):
        evidence = self.tool.run(
            metrics={"pe": {"price": 10, "eps": 0.5}}, as_of="2026Q2"
        )
        self.assertIn("20.00×", evidence[0].statement)
        self.assertEqual(evidence[0].as_of, "2026Q2")

    def test_cagr(self):
        evidence = self.tool.run(
            metrics={"cagr": {"start": 100, "end": 121, "years": 2}}, as_of="2026-11-27"
        )
        self.assertIn("10.00%", evidence[0].statement)

    def test_bad_input_rejected(self):
        with self.assertRaises(ValueError):
            self.tool.run(metrics={"pe": {"price": 10, "eps": 0}})

    def test_peg_requires_pe_or_price_eps(self):
        with self.assertRaisesRegex(ValueError, "缺少必需输入"):
            self.tool.run(metrics={"peg": {"growth_pct": 20}})

    def test_missing_numerator_rejected(self):
        for metric, values in (
            ("pe", {"eps": 0.5}),
            ("cagr", {"start": 100, "years": 2}),
            ("margin", {"revenue": 100}),
            ("growth", {"previous": 100}),
            ("roe", {"equity": 100}),
        ):
            with self.subTest(metric=metric), self.assertRaisesRegex(
                ValueError, "缺少必需输入"
            ):
                self.tool.run(metrics={metric: values})

    def test_unsupported_metric_rejected(self):
        with self.assertRaises(ValueError):
            self.tool.run(metrics={"unknown": {"x": 1}})


if __name__ == "__main__":
    unittest.main()
