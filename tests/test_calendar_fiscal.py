import unittest
from datetime import date

from openalpha.asof import parse_as_of
from openalpha.calendar import CNTradingCalendar
from openalpha.fiscal import CN_FISCAL, FiscalCalendar


class TradingCalendarTests(unittest.TestCase):
    def test_weekend_is_not_trading_day(self):
        calendar = CNTradingCalendar()
        self.assertFalse(calendar.is_trading_day(date(2026, 11, 28)))  # 周六
        self.assertFalse(calendar.is_trading_day(date(2026, 11, 29)))  # 周日
        self.assertTrue(calendar.is_trading_day(date(2026, 11, 27)))  # 周五

    def test_injected_holiday(self):
        calendar = CNTradingCalendar(holidays=frozenset({date(2026, 11, 27)}))
        self.assertFalse(calendar.is_trading_day(date(2026, 11, 27)))

    def test_previous_trading_day(self):
        calendar = CNTradingCalendar()
        self.assertEqual(
            calendar.previous_trading_day(date(2026, 11, 28)), date(2026, 11, 27)
        )


class FiscalCalendarTests(unittest.TestCase):
    def test_natural_fiscal_year_aligned(self):
        item = parse_as_of("2026Q2")
        self.assertTrue(CN_FISCAL.is_aligned(item))
        self.assertTrue(CN_FISCAL.label_matches(item))

    def test_march_fiscal_year_label_mismatch(self):
        fiscal = FiscalCalendar(year_end_month=3, year_end_day=31, name="3月财年")
        item = parse_as_of("2026Q2")
        self.assertTrue(fiscal.is_aligned(item))  # 06-30 是财年季度末
        self.assertFalse(fiscal.label_matches(item))  # 但属于财年 2027Q1

    def test_non_boundary_rejected(self):
        fiscal = FiscalCalendar(year_end_month=3, year_end_day=31)
        self.assertFalse(fiscal.is_aligned(parse_as_of("2026H1")))
        self.assertFalse(fiscal.is_aligned(parse_as_of("2026")))

    def test_day_precision_has_no_boundary_constraint(self):
        fiscal = FiscalCalendar(year_end_month=3, year_end_day=31)
        item = parse_as_of("2026-11-27")
        self.assertTrue(fiscal.is_aligned(item))
        self.assertTrue(fiscal.label_matches(item))

    def test_invalid_year_end_rejected(self):
        with self.assertRaises(ValueError):
            FiscalCalendar(year_end_month=13)
        with self.assertRaises(ValueError):
            FiscalCalendar(year_end_month=2, year_end_day=30)


if __name__ == "__main__":
    unittest.main()
