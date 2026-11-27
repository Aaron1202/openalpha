"""交易日历：默认只做周末校验，节假日由调用方注入权威数据。

项目不内置未经核实的法定节假日表。需要精确校验时，请从交易所或监管机构
公布的休市安排构造 ``holidays`` 并注入，避免把猜测的日期写进报告。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Protocol


class TradingCalendar(Protocol):
    name: str

    def is_trading_day(self, day: date) -> bool: ...

    def previous_trading_day(self, day: date) -> date: ...


@dataclass(frozen=True)
class CNTradingCalendar:
    """A 股交易日历的最小可信实现：周一至周五，排除注入的休市日。"""

    holidays: frozenset[date] = field(default_factory=frozenset)
    name: str = "CN_TRADING_CALENDAR"

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays

    def previous_trading_day(self, day: date) -> date:
        cursor = day
        for _ in range(14):  # 连休不超过两周，超出视为配置异常
            if self.is_trading_day(cursor):
                return cursor
            cursor -= timedelta(days=1)
        raise ValueError(f"无法在两周内找到前一个交易日：{day.isoformat()}")


CN_CALENDAR = CNTradingCalendar()
