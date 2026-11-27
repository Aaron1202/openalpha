"""财年日历与时点对齐检查。

默认财年与自然年一致（A 股上市公司口径）。可通过 ``year_end_month`` /
``year_end_day`` 配置非自然财年，检查时点的区间端点是否落在对应财年边界。
"""

from __future__ import annotations

import calendar as _calendar
from dataclasses import dataclass

from .asof import AsOf

_QUARTER_OFFSETS = (0, 3, 6, 9)
_HALF_OFFSETS = (0, 6)


@dataclass(frozen=True)
class FiscalCalendar:
    """以财年结束月日定义的日历；year_end_day 为 None 表示取该月最后一天。"""

    year_end_month: int = 12
    year_end_day: int | None = None
    name: str = "A股自然财年"

    def __post_init__(self) -> None:
        if not 1 <= self.year_end_month <= 12:
            raise ValueError(f"财年结束月份超出范围: {self.year_end_month}")
        if self.year_end_day is not None:
            last = _calendar.monthrange(2000, self.year_end_month)[1]
            if not 1 <= self.year_end_day <= last:
                raise ValueError(f"财年结束日超出范围: {self.year_end_day}")
        if self.name == "A股自然财年" and (
            self.year_end_month != 12 or self.year_end_day is not None
        ):
            day = self.year_end_day or _calendar.monthrange(
                2000, self.year_end_month
            )[1]
            object.__setattr__(
                self, "name", f"财年截至 {self.year_end_month:02d}-{day:02d}"
            )

    def _boundary_day(self, year: int, month: int) -> int:
        if self.year_end_day is None:
            return _calendar.monthrange(year, month)[1]
        return min(self.year_end_day, _calendar.monthrange(year, month)[1])

    def _boundary_months(self, offsets: tuple[int, ...]) -> tuple[int, ...]:
        return tuple((self.year_end_month - offset - 1) % 12 + 1 for offset in offsets)

    def fiscal_year_of(self, day) -> int:
        """返回该日期所属财年（以财年结束年份命名）。"""
        boundary = (self.year_end_month, self._boundary_day(day.year, self.year_end_month))
        return day.year + 1 if (day.month, day.day) > boundary else day.year

    def fiscal_quarter_of(self, day) -> tuple[int, int]:
        """返回 (财年, 财年季度号)。"""
        start_month = self.year_end_month % 12 + 1
        offset = (day.month - start_month) % 12
        return self.fiscal_year_of(day), offset // 3 + 1

    def is_aligned(self, as_of: AsOf) -> bool:
        """检查时点端点是否落在目标财年的对应边界上。"""
        precision = as_of.precision
        if precision in ("day", "range"):
            return True
        end = as_of.end
        if precision == "month":
            return end.day == _calendar.monthrange(end.year, end.month)[1]
        if precision == "quarter":
            return self._is_boundary(end, _QUARTER_OFFSETS)
        if precision == "half":
            return self._is_boundary(end, _HALF_OFFSETS)
        if precision == "year":
            return (
                end.month == self.year_end_month
                and end.day == self._boundary_day(end.year, end.month)
            )
        return True

    def label_matches(self, as_of: AsOf) -> bool:
        """检查时点标签的年份/季度号是否与目标财年口径一致。"""
        if as_of.precision == "quarter":
            label_quarter = (as_of.start.month - 1) // 3 + 1
            return self.fiscal_quarter_of(as_of.end) == (
                as_of.end.year,
                label_quarter,
            )
        if as_of.precision == "half":
            label_half = 1 if as_of.start.month <= 6 else 2
            fiscal_year, fiscal_quarter = self.fiscal_quarter_of(as_of.end)
            return fiscal_year == as_of.end.year and fiscal_quarter in (
                label_half * 2 - 1,
                label_half * 2,
            )
        if as_of.precision == "year":
            return self.fiscal_year_of(as_of.end) == as_of.end.year
        return True

    def _is_boundary(self, day, offsets: tuple[int, ...]) -> bool:
        return (
            day.month in self._boundary_months(offsets)
            and day.day == self._boundary_day(day.year, day.month)
        )


CN_FISCAL = FiscalCalendar()
