"""结构化数据时点。

把自由文本的 ``as_of`` 解析为带区间和精度的 :class:`AsOf`，供审计、交易日历
和财年对齐使用。解析只做口径规范化，不引入任何行情或财务数据。
"""

from __future__ import annotations

import calendar as _calendar
import re
from dataclasses import dataclass
from datetime import date

PRECISIONS = ("day", "month", "quarter", "half", "year", "range")
MIN_YEAR, MAX_YEAR = 1900, 2100

_DAY = re.compile(r"^\s*(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s*$")
_MONTH = re.compile(r"^\s*(\d{4})[-/](\d{1,2})\s*$")
_QUARTER = re.compile(r"^\s*(\d{4})\s*(?:年\s*)?[Qq]\s*([1-4])\s*(?:季度)?\s*$")
_QUARTER_CN = re.compile(r"^\s*(\d{4})\s*年第\s*([1-4])\s*季度\s*$")
_HALF = re.compile(r"^\s*(\d{4})\s*(?:年\s*)?[Hh]\s*([12])\s*(?:半年)?\s*$")
_HALF_CN = re.compile(r"^\s*(\d{4})\s*年\s*(上|下)半年\s*$")
_YEAR = re.compile(r"^\s*(\d{4})\s*(?:年|FY|财年)?\s*$", re.IGNORECASE)
_RANGE = re.compile(
    r"^\s*(\d{4}-\d{1,2}-\d{1,2})\s*(?:~|～|\.\.|至|到)\s*"
    r"(\d{4}-\d{1,2}-\d{1,2})\s*$"
)


class AsOfFormatError(ValueError):
    """数据时点格式无法识别或日期非法。"""


@dataclass(frozen=True)
class AsOf:
    """一个结构化时点，start/end 均为闭区间。"""

    raw: str
    precision: str
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.precision not in PRECISIONS:
            raise AsOfFormatError(f"未知时点精度: {self.precision}")
        if self.start > self.end:
            raise AsOfFormatError(f"时点区间颠倒: {self.start} > {self.end}")

    @property
    def label(self) -> str:
        if self.precision == "day":
            return self.end.isoformat()
        if self.precision == "month":
            return f"{self.end.year:04d}-{self.end.month:02d}"
        if self.precision == "quarter":
            return f"{self.end.year:04d}Q{(self.start.month - 1) // 3 + 1}"
        if self.precision == "half":
            return f"{self.end.year:04d}H{1 if self.start.month <= 6 else 2}"
        if self.precision == "year":
            return str(self.end.year)
        return f"{self.start.isoformat()}~{self.end.isoformat()}"

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def to_dict(self) -> dict[str, object]:
        return {
            "raw": self.raw,
            "precision": self.precision,
            "label": self.label,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
        }


def _check_year(year: int) -> None:
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise AsOfFormatError(f"年份超出支持范围 {MIN_YEAR}-{MAX_YEAR}: {year}")


def _make_date(year: int, month: int, day: int) -> date:
    _check_year(year)
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise AsOfFormatError(f"非法日期: {year:04d}-{month:02d}-{day:02d}") from exc


def _month_end(year: int, month: int) -> int:
    return _calendar.monthrange(year, month)[1]


def _bounds_for_quarter(year: int, quarter: int) -> tuple[date, date]:
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    return (
        _make_date(year, start_month, 1),
        _make_date(year, end_month, _month_end(year, end_month)),
    )


def _bounds_for_half(year: int, half: int) -> tuple[date, date]:
    if half == 1:
        return _make_date(year, 1, 1), _make_date(year, 6, 30)
    return _make_date(year, 7, 1), _make_date(year, 12, 31)


def parse_as_of(raw: str) -> AsOf:
    """把时点文本解析为 :class:`AsOf`；格式或日期非法时抛 :class:`AsOfFormatError`。"""
    if not isinstance(raw, str) or not raw.strip():
        raise AsOfFormatError("数据时点为空")

    text = raw.strip()

    match = _RANGE.match(text)
    if match:
        start = _day_from_parts(match.group(1))
        end = _day_from_parts(match.group(2))
        return AsOf(raw=text, precision="range", start=start, end=end)

    match = _DAY.match(text)
    if match:
        day = _day_from_parts(match.group(0))
        return AsOf(raw=text, precision="day", start=day, end=day)

    match = _MONTH.match(text)
    if match:
        year, month = int(match.group(1)), int(match.group(2))
        if not 1 <= month <= 12:
            raise AsOfFormatError(f"月份超出范围: {month}")
        return AsOf(
            raw=text,
            precision="month",
            start=_make_date(year, month, 1),
            end=_make_date(year, month, _month_end(year, month)),
        )

    for pattern in (_QUARTER, _QUARTER_CN):
        match = pattern.match(text)
        if match:
            year, quarter = int(match.group(1)), int(match.group(2))
            start, end = _bounds_for_quarter(year, quarter)
            return AsOf(raw=text, precision="quarter", start=start, end=end)

    for pattern in (_HALF, _HALF_CN):
        match = pattern.match(text)
        if match:
            year = int(match.group(1))
            token = match.group(2)
            half = int(token) if token.isdigit() else (1 if token == "上" else 2)
            start, end = _bounds_for_half(year, half)
            return AsOf(raw=text, precision="half", start=start, end=end)

    match = _YEAR.match(text)
    if match:
        year = int(match.group(1))
        return AsOf(
            raw=text,
            precision="year",
            start=_make_date(year, 1, 1),
            end=_make_date(year, 12, 31),
        )

    raise AsOfFormatError(
        f"无法识别的数据时点: {raw!r}；"
        "支持 YYYY-MM-DD / YYYY-MM / YYYYQn / YYYYHn / YYYY"
    )


def _day_from_parts(text: str) -> date:
    match = _DAY.match(text)
    if not match:
        raise AsOfFormatError(f"非法日期文本: {text!r}")
    return _make_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def try_parse_as_of(raw: str | None) -> tuple[AsOf | None, str | None]:
    """宽容解析：返回 ``(时点, 错误说明)``，任一时刻只有一个字段非空。"""
    if raw is None:
        return None, "时点缺失"
    try:
        return parse_as_of(raw), None
    except (AsOfFormatError, TypeError) as exc:
        return None, str(exc)
