"""东方财富 F10 财务主要指标 provider。

只返回接口实际给出的数字，逐条 Evidence 带 ``source / as_of / quality``；
同期缺失时写 ``gaps``，不回退成 0，也不从文本里猜数字。同比由同一接口的
历史报告期计算，换算规则随证据一起输出。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any, Callable

from ..models import Evidence
from .base import DataUnavailable

SOURCE = "东方财富 F10 财务主要指标（第三方，需核实原文）"
QUALITY = "secondary"
ENDPOINT = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
FIELDS = {
    "roe": ("ROEJQ", "%", "加权净资产收益率"),
    "eps": ("EPSJB", "CNY", "基本每股收益"),
    "revenue": ("TOTALOPERATEREVE", "CNY", "营业总收入"),
    "profit": ("PARENTNETPROFIT", "CNY", "归母净利润"),
}


def secucode(ticker: str) -> str:
    """把 ``600519`` / ``sh600519`` / ``600519.SH`` 转成 F10 的 ``600519.SH``。"""
    code = str(ticker or "").strip().lower()
    if "." in code:
        body, _, market = code.partition(".")
        return f"{body}.{market.upper()}"
    if code.startswith(("sh", "sz", "bj")):
        body = code[2:]
        return f"{body}.{code[:2].upper()}"
    if len(code) == 6 and code.isdigit():
        market = "SH" if code.startswith(("60", "68", "9")) else ("BJ" if code.startswith(("43", "83", "87", "88")) else "SZ")
        return f"{code}.{market}"
    raise DataUnavailable(f"无法识别的代码：{ticker!r}")


class EastmoneyFundamentalProvider:
    """F10 主要财务指标：ROE / EPS / 营业总收入 / 归母净利润及同比。"""

    name = "eastmoney_fundamentals"
    source = SOURCE
    quality = "secondary"

    def __init__(
        self,
        opener: Callable[[str], bytes] | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._opener = opener
        self.timeout = timeout

    def _load(self, url: str) -> dict[str, Any]:
        if self._opener is not None:
            raw = self._opener(url)
        else:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "openalpha-fundamentals/1.0",
                    "Referer": "https://emweb.securities.eastmoney.com/",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
            except Exception as exc:
                raise DataUnavailable(f"F10 财务接口不可达：{exc}") from exc
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DataUnavailable("F10 财务接口返回内容不是合法 JSON") from exc

    def fetch(self, ticker: str, periods: int = 8) -> list[Evidence]:
        """取最近若干报告期的主要指标；失败抛 :class:`DataUnavailable`。"""
        if not isinstance(periods, int) or isinstance(periods, bool) or not 4 <= periods <= 40:
            raise ValueError("periods 必须是 4 到 40 之间的整数")
        code = secucode(ticker)
        params = urllib.parse.urlencode(
            {
                "reportName": "RPT_F10_FINANCE_MAINFINADATA",
                "columns": "ALL",
                "filter": f'(SECUCODE="{code}")',
                "pageNumber": "1",
                "pageSize": str(periods),
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
                "source": "HSF10",
                "client": "PC",
            }
        )
        payload = self._load(f"{ENDPOINT}?{params}")
        result = payload.get("result") or {}
        rows = result.get("data") or []
        if not isinstance(rows, list) or not rows:
            raise DataUnavailable(f"F10 未返回 {code} 的财务数据（可能代码无效或接口限流）")

        out: list[Evidence] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            report_date = str(row.get("REPORT_DATE") or "")[:10]
            if not report_date:
                continue
            for metric, (column, unit, label) in FIELDS.items():
                raw = row.get(column)
                if raw is None or raw == "":
                    continue
                try:
                    value = float(raw)
                except (TypeError, ValueError):
                    continue  # 脏值不进入证据链，也不补零
                if value != value or value in (float("inf"), float("-inf")):
                    continue
                out.append(
                    Evidence(
                        statement=(
                            f"{code} {report_date} {label} {value:g}{unit}"
                            f"（报告期 {row.get('REPORT_TYPE') or '未标注'}）"
                        ),
                        source=SOURCE,
                        as_of=report_date,
                        metric=f"fundamental.{metric}",
                        quality=QUALITY,
                        value=value,
                        unit=unit,
                    )
                )
        if not out:
            raise DataUnavailable(f"F10 返回的 {code} 财务行全部缺少可识别指标")
        return out


def growth_rates(evidence: list[Evidence]) -> tuple[dict[str, float], list[str]]:
    """用同期报告期计算同比；缺同期只写缺口，不估算。"""
    values: dict[tuple[str, str], float] = {}
    for item in evidence:
        if item.metric.startswith("fundamental.") and item.as_of and item.value is not None:
            values[(item.metric.split(".", 1)[1], item.as_of)] = float(item.value)
    out: dict[str, float] = {}
    gaps: list[str] = []
    for metric in ("revenue", "profit"):
        dates = sorted((day for name, day in values if name == metric), reverse=True)
        if not dates:
            gaps.append(f"缺少 {metric} 报告期，无法计算同比")
            continue
        latest = dates[0]
        year, rest = latest.split("-", 1)
        try:
            prior = f"{int(year) - 1}-{rest}"
        except ValueError:
            gaps.append(f"{latest} 报告期不可解析，无法计算 {metric} 同比")
            continue
        current = values.get((metric, latest))
        previous = values.get((metric, prior))
        if current is None or previous is None:
            gaps.append(f"{metric} 缺少 {prior} 同期值，无法计算同比（不补零）")
            continue
        if previous == 0:
            gaps.append(f"{metric} 同期值为 0，同比不可计算（避免除零）")
            continue
        out[f"{metric}_growth"] = (current / previous - 1.0) * 100.0
    return out, gaps


def _observation(value: float, source: str, as_of: str | None, quality: str) -> dict[str, Any]:
    """``screener`` 要求每个基本面因子都是带出处的对象，而不是裸数字。"""
    return {
        "value": float(value),
        "source": source,
        "as_of": as_of,
        "quality": quality,
    }


def to_screener_fundamentals(
    evidence: list[Evidence],
    *,
    pe: float | None = None,
    pb: float | None = None,
    pe_source: str | None = None,
    pb_source: str | None = None,
    pe_as_of: str | None = None,
    pb_as_of: str | None = None,
    pe_quality: str = "unverified",
    pb_quality: str = "unverified",
) -> tuple[dict[str, Any], list[str]]:
    """转换成 ``screener`` 可直接消费的基本面输入（每个因子带出处）。

    F10 指标保留各自报告期与 ``secondary`` 等级；PE/PB 由调用方提供，
    默认标为 ``unverified``，不冒充 F10 给出的数字。
    """
    values: dict[str, float] = {}
    latest: dict[str, str] = {}
    for item in evidence:
        if not item.metric.startswith("fundamental.") or item.value is None or not item.as_of:
            continue
        name = item.metric.split(".", 1)[1]
        if name not in latest or item.as_of > latest[name]:
            latest[name] = item.as_of
            values[name] = float(item.value)
    as_of = max(latest.values()) if latest else None
    result: dict[str, Any] = {}
    for key in ("roe", "eps", "revenue", "profit"):
        if key in values:
            result[key] = _observation(values[key], SOURCE, latest[key], QUALITY)
    growth, gaps = growth_rates(evidence)
    for key, value in growth.items():
        result[key] = _observation(value, SOURCE, as_of, QUALITY)
    if pe is not None and pe > 0:
        result["pe"] = _observation(
            pe, pe_source or "调用方提供的估值输入（未核实）", pe_as_of or as_of, pe_quality
        )
    else:
        gaps.append("未提供 PE：中长线基本面因子缺少估值项")
    if pb is not None and pb > 0:
        result["pb"] = _observation(
            pb, pb_source or "调用方提供的估值输入（未核实）", pb_as_of or as_of, pb_quality
        )
    else:
        gaps.append("未提供 PB：中长线基本面因子缺少估值项")
    result["as_of"] = as_of
    result["source"] = SOURCE
    result["quality"] = QUALITY
    return result, gaps


__all__ = [
    "ENDPOINT",
    "FIELDS",
    "QUALITY",
    "SOURCE",
    "EastmoneyFundamentalProvider",
    "growth_rates",
    "secucode",
    "to_screener_fundamentals",
]
