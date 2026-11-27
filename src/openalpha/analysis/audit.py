"""发布前质量审计：拦截无来源、无时点、未核实和操作类表述。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..calendar import CN_CALENDAR, TradingCalendar
from ..fiscal import CN_FISCAL, FiscalCalendar
from ..models import Report

if TYPE_CHECKING:
    from ..asof import AsOf

ADVICE_PATTERN = re.compile(r"买入|卖出|加仓|减仓|目标价|仓位|建议持有|逢低|止盈|止损")
NUMBER_PATTERN = re.compile(r"\d")


def _check_as_of(
    item,
    flags: list[str],
    trading_calendar: TradingCalendar,
    fiscal_calendar: FiscalCalendar,
) -> None:
    if not item.as_of:
        flags.append(f"证据缺少数据时点：{item.source}")
        return
    if item.as_of_error:
        flags.append(f"数据时点无法结构化：{item.as_of}（{item.as_of_error}）")
        return

    detail: AsOf | None = item.as_of_detail
    if detail is None:
        return
    # 报告期末日与公告披露日本身可以落在非交易日，只对价格/计算类具体日期校验
    if (
        detail.precision == "day"
        and item.metric != "announcement"
        and not trading_calendar.is_trading_day(detail.end)
    ):
        flags.append(f"数据时点 {item.as_of} 落在非交易日，请确认是否为收盘数据")
    if not fiscal_calendar.is_aligned(detail):
        flags.append(
            f"数据时点 {item.as_of} 与财年边界不对齐（{fiscal_calendar.name}）"
        )
    elif not fiscal_calendar.label_matches(detail):
        flags.append(
            f"数据时点 {item.as_of} 与财年口径不一致（{fiscal_calendar.name}）"
        )


def audit(
    report: Report,
    *,
    trading_calendar: TradingCalendar | None = None,
    fiscal_calendar: FiscalCalendar | None = None,
) -> list[str]:
    flags: list[str] = []
    calendar_obj = trading_calendar if trading_calendar is not None else CN_CALENDAR
    fiscal_obj = fiscal_calendar if fiscal_calendar is not None else CN_FISCAL
    for finding in report.findings:
        if NUMBER_PATTERN.search(finding.statement) and not finding.evidence:
            flags.append(f"结论含数字但无证据：{finding.statement[:60]}")
        for item in finding.evidence:
            _check_as_of(item, flags, calendar_obj, fiscal_obj)
            if item.quality == "unverified":
                flags.append(f"证据来自未核实输入：{item.source}")
    for conflict in report.conflicts:
        flags.append(f"证据分歧：{conflict.get('note', '')}")
    if any(ADVICE_PATTERN.search(f.statement) for f in report.findings):
        flags.append("报告包含操作类表述，已强制附加免责声明")
    # 保序去重
    return list(dict.fromkeys(flags))
