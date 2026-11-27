import unittest
from datetime import date

from openalpha.asof import AsOfFormatError, parse_as_of, try_parse_as_of


class AsOfTests(unittest.TestCase):
    def test_day_precision(self):
        item = parse_as_of("2026-11-27")
        self.assertEqual(item.precision, "day")
        self.assertEqual(item.start, date(2026, 11, 27))
        self.assertEqual(item.end, item.start)
        self.assertEqual(item.label, "2026-11-27")
        self.assertTrue(item.contains(date(2026, 11, 27)))

    def test_quarter_bounds(self):
        item = parse_as_of("2026Q2")
        self.assertEqual(item.precision, "quarter")
        self.assertEqual((item.start, item.end), (date(2026, 4, 1), date(2026, 6, 30)))
        self.assertEqual(item.label, "2026Q2")

    def test_chinese_quarter(self):
        item = parse_as_of("2026年第3季度")
        self.assertEqual((item.start, item.end), (date(2026, 7, 1), date(2026, 9, 30)))
        self.assertEqual(item.label, "2026Q3")

    def test_half_and_year(self):
        first = parse_as_of("2026H1")
        self.assertEqual(first.precision, "half")
        self.assertEqual(first.end, date(2026, 6, 30))
        chinese = parse_as_of("2026年下半年")
        self.assertEqual(chinese.end, date(2026, 12, 31))
        year = parse_as_of("2026 FY")
        self.assertEqual(year.precision, "year")
        self.assertEqual((year.start, year.end), (date(2026, 1, 1), date(2026, 12, 31)))

    def test_month_bounds(self):
        item = parse_as_of("2026-02")
        self.assertEqual(item.end, date(2026, 2, 28))
        self.assertEqual(item.label, "2026-02")

    def test_range(self):
        item = parse_as_of("2026-01-01 ~ 2026-06-30")
        self.assertEqual(item.precision, "range")
        self.assertEqual((item.start, item.end), (date(2026, 1, 1), date(2026, 6, 30)))
        self.assertTrue(item.contains(date(2026, 3, 15)))

    def test_rejects_invalid_calendar_date(self):
        with self.assertRaises(AsOfFormatError):
            parse_as_of("2026-02-30")

    def test_rejects_unknown_text(self):
        with self.assertRaises(AsOfFormatError):
            parse_as_of("昨天")
        with self.assertRaises(AsOfFormatError):
            parse_as_of("2026Q5")

    def test_try_parse_returns_error_instead_of_raising(self):
        item, error = try_parse_as_of("昨天")
        self.assertIsNone(item)
        self.assertIn("无法识别", error)
        item, error = try_parse_as_of(None)
        self.assertIsNone(item)
        self.assertEqual(error, "时点缺失")

    def test_to_dict(self):
        data = parse_as_of("2026Q4").to_dict()
        self.assertEqual(data["precision"], "quarter")
        self.assertEqual(data["label"], "2026Q4")
        self.assertEqual(data["end"], "2026-12-31")


if __name__ == "__main__":
    unittest.main()
