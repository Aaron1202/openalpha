"""实时行情 provider：按调用请求从公开行情接口取数，不内置任何行情数字。

来源为第三方行情平台，按项目来源等级契约固定标记为 secondary（非一手来源，
需核实原文）。标的暂限 A 股；无数据、字段缺失或网络异常时统一抛 DataUnavailable，
由上层写入数据缺口，绝不回退成占位价格。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ..models import Evidence
from .base import DataUnavailable

Opener = Callable[..., Any]

_CST = timezone(timedelta(hours=8))


class EastmoneyQuoteProvider:
    """东方财富公开行情接口的轻量 provider。

    仅实现工作台需要的最新价字段；不缓存、不推测、不补零。测试可通过 opener
    注入伪造响应，生产默认使用 urllib。
    """

    name = "eastmoney_quote"
    quality = "secondary"
    source = "东方财富公开行情接口（第三方，需核实）"
    endpoint = "https://push2.eastmoney.com/api/qt/stock/get"

    def __init__(self, opener: Opener | None = None, timeout: float = 8.0) -> None:
        self._opener = opener or urllib.request.urlopen
        self.timeout = timeout

    @staticmethod
    def secid(ticker: str) -> str:
        """把 A 股代码映射到东方财富 secid；其他市场当前未覆盖。"""
        code = str(ticker or "").strip().upper()
        for suffix in (".SH", ".SS", ".SZ", ".BJ"):
            if code.endswith(suffix):
                code = code[: -len(suffix)]
                break
        code = code.strip()
        if len(code) != 6 or not code.isdigit():
            raise DataUnavailable(
                f"行情数据源当前仅覆盖 6 位 A 股代码，无法识别 {ticker!r}"
            )
        if code.startswith(("60", "68", "9")):
            return f"1.{code}"
        if code.startswith(("00", "30", "20")):
            return f"0.{code}"
        if code.startswith(("43", "83", "87", "88")):
            return f"0.{code}"
        raise DataUnavailable(f"行情数据源未覆盖代码 {code}")

    def _number(self, data: dict[str, Any], key: str) -> float | None:
        raw = data.get(key)
        if raw in (None, "", "-"):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise DataUnavailable(f"行情字段 {key} 非法：{raw!r}") from exc
        if value != value or value in (float("inf"), float("-inf")):
            raise DataUnavailable(f"行情字段 {key} 非有限数")
        return value

    def fetch(self, ticker: str) -> list[Evidence]:
        secid = self.secid(ticker)
        params = urllib.parse.urlencode(
            {
                "secid": secid,
                "fields": "f43,f44,f45,f46,f47,f48,f57,f58,f60,f169,f170",
            }
        )
        url = f"{self.endpoint}?{params}"
        try:
            with self._opener(url, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except DataUnavailable:
            raise
        except Exception as exc:  # 网络/解析异常统一收敛为数据不可用
            raise DataUnavailable(f"行情接口请求失败：{exc}") from exc

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not data:
            raise DataUnavailable(f"行情数据源未返回 {ticker} 的数据")

        price_scaled = self._number(data, "f43")
        if price_scaled is None or price_scaled <= 0:
            raise DataUnavailable(f"行情数据源未提供 {ticker} 的有效最新价")
        price = price_scaled / 100
        change = self._number(data, "f169")
        percent = self._number(data, "f170")
        name = str(data.get("f58") or ticker)

        observed = datetime.now(_CST)
        as_of = observed.date().isoformat()
        observed_at = observed.isoformat(timespec="seconds")

        parts = [f"{name}({ticker}) 最新价 {price:.2f}"]
        if change is not None:
            parts.append(f"涨跌 {change / 100:+.2f}")
        if percent is not None:
            parts.append(f"涨跌幅 {percent / 100:+.2f}%")
        parts.append(f"截至 {observed_at}")

        evidence = [
            Evidence(
                statement="，".join(parts),
                source=self.source,
                as_of=as_of,
                metric="last_price",
                quality="secondary",
                value=price,
                unit="CNY",
            )
        ]
        if percent is not None:
            evidence.append(
                Evidence(
                    statement=f"{name}({ticker}) 涨跌幅 {percent / 100:+.2f}%，截至 {observed_at}",
                    source=self.source,
                    as_of=as_of,
                    metric="change_percent",
                    quality="secondary",
                    value=percent / 100,
                    unit="%",
                )
            )
        return evidence


__all__ = ["EastmoneyQuoteProvider"]
