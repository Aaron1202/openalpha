"""实时行情与日 K provider：按调用请求从公开接口取数，不内置任何行情数字。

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

# 东方财富字段：价格类放大 100 倍；f47 成交量（手）；f48 成交额（元）
_PRICE_FIELDS = {
    "f43": "last_price",
    "f44": "high",
    "f45": "low",
    "f46": "open",
    "f60": "prev_close",
}
_EXTRA_FIELDS = {
    "f47": "volume",
    "f48": "amount",
    "f169": "change",
    "f170": "change_percent",
}


def secid_for(ticker: str, market: str | None = None) -> str:
    """把 A 股 / 指数代码映射到东方财富 secid；其他市场当前未覆盖。

    ``market`` 显式给出 ``sh`` / ``sz`` / ``bj`` 时以它为准，用于消解裸代码歧义
    （``000001`` 在沪市是上证指数、在深市是平安银行）。
    """
    code = str(ticker or "").strip().upper()
    # sh600519 / sz000001 这类前缀写法直接决定市场，避免 000001 指数/个股歧义
    if market is None and code.startswith(("SH", "SZ", "BJ")) and len(code) == 8:
        market = code[:2].lower()
        code = code[2:]
    for suffix in (".SH", ".SS", ".SZ", ".BJ"):
        if code.endswith(suffix):
            code = code[: -len(suffix)]
            break
    code = code.strip()
    if len(code) != 6 or not code.isdigit():
        raise DataUnavailable(f"行情数据源当前仅覆盖 6 位 A 股代码，无法识别 {ticker!r}")
    key = str(market or "").strip().lower()
    if key in ("sh", "sz", "bj"):
        return f"1.{code}" if key == "sh" else f"0.{code}"
    if code.startswith(("60", "68", "9")):
        return f"1.{code}"
    if code.startswith(("00", "30", "20", "39")):
        return f"0.{code}"
    if code.startswith(("43", "83", "87", "88")):
        return f"0.{code}"
    raise DataUnavailable(f"行情数据源未覆盖代码 {code}")


class _EastmoneyBase:
    quality = "secondary"
    source = "东方财富公开行情接口（第三方，需核实）"

    def __init__(self, opener: Opener | None = None, timeout: float = 8.0) -> None:
        self._opener = opener or urllib.request.urlopen
        self.timeout = timeout

    @staticmethod
    def secid(ticker: str, market: str | None = None) -> str:
        return secid_for(ticker, market)

    @staticmethod
    def _number(data: dict[str, Any], key: str) -> float | None:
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

    def _load(self, url: str) -> dict[str, Any]:
        try:
            with self._opener(url, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except DataUnavailable:
            raise
        except Exception as exc:  # 网络/解析异常统一收敛为数据不可用
            raise DataUnavailable(f"行情接口请求失败：{exc}") from exc
        if not isinstance(payload, dict):
            raise DataUnavailable("行情接口返回格式非法")
        return payload


class EastmoneyQuoteProvider(_EastmoneyBase):
    """实时快照 provider：最新价、涨跌幅、开高低收与量额。

    不缓存、不推测、不补零。测试可通过 opener 注入伪造响应。
    """

    name = "eastmoney_quote"
    quality = "secondary"
    endpoint = "https://push2.eastmoney.com/api/qt/stock/get"

    def fetch(self, ticker: str) -> list[Evidence]:
        secid = self.secid(ticker)
        params = urllib.parse.urlencode(
            {
                "secid": secid,
                "fields": "f43,f44,f45,f46,f47,f48,f57,f58,f60,f169,f170",
            }
        )
        payload = self._load(f"{self.endpoint}?{params}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not data:
            raise DataUnavailable(f"行情数据源未返回 {ticker} 的数据")

        price_scaled = self._number(data, "f43")
        if price_scaled is None or price_scaled <= 0:
            raise DataUnavailable(f"行情数据源未提供 {ticker} 的有效最新价")

        observed = datetime.now(_CST)
        as_of = observed.date().isoformat()
        observed_at = observed.isoformat(timespec="seconds")
        name = str(data.get("f58") or ticker)
        values = dict[str, float]()

        for field, metric in _PRICE_FIELDS.items():
            raw = self._number(data, field)
            if raw is not None:
                values[metric] = raw / 100
        for field, metric in _EXTRA_FIELDS.items():
            raw = self._number(data, field)
            if raw is not None:
                if metric == "change":
                    values[metric] = raw / 100
                elif metric == "change_percent":
                    # f170 是放大 100 倍的「百分点」；统一转成比率
                    # （0.0023 表示 +0.23%），与 monitor 规则、工作台前端
                    # 和量化模块的收益口径一致，避免把 0.23% 显示成 23%。
                    values[metric] = raw / 10000
                else:
                    values[metric] = raw

        price = values["last_price"]
        parts = [f"{name}({ticker}) 最新价 {price:.2f}"]
        if "change" in values:
            parts.append(f"涨跌 {values['change']:+.2f}")
        if "change_percent" in values:
            parts.append(f"涨跌幅 {values['change_percent'] * 100:+.2f}%")
        parts.append(f"截至 {observed_at}")

        evidence = [
            Evidence(
                statement="，".join(parts),
                source=self.source,
                as_of=as_of,
                metric="last_price",
                quality=self.quality,
                value=price,
                unit="CNY",
            )
        ]

        labels = {
            "change_percent": ("涨跌幅", "%"),
            "change": ("涨跌额", "CNY"),
            "open": ("今开", "CNY"),
            "high": ("最高", "CNY"),
            "low": ("最低", "CNY"),
            "prev_close": ("昨收", "CNY"),
            "volume": ("成交量", "手"),
            "amount": ("成交额", "CNY"),
        }
        for metric, (label, unit) in labels.items():
            if metric not in values:
                continue
            is_percent = metric == "change_percent"
            shown = values[metric] * 100 if is_percent else values[metric]
            suffix = "%" if is_percent else ""
            evidence.append(
                Evidence(
                    statement=f"{name}({ticker}) {label} {shown:.4f}{suffix}，截至 {observed_at}",
                    source=self.source,
                    as_of=as_of,
                    metric=metric,
                    quality=self.quality,
                    value=values[metric],
                    unit="ratio" if is_percent else unit,
                )
            )
        return evidence


class EastmoneyKlineProvider(_EastmoneyBase):
    """日 K 序列 provider：只返回接口给出的 OHLCV，不补缺失交易日。"""

    name = "eastmoney_kline"
    quality = "secondary"
    endpoint = "https://push2his.eastmoney.com/api/qt/stock/kline/get"

    def fetch_series(
        self, ticker: str, limit: int = 120, market: str | None = None
    ) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 10 <= limit <= 500:
            raise ValueError("limit 必须是 10 到 500 之间的整数")
        params = urllib.parse.urlencode(
            {
                "secid": self.secid(ticker, market),
                "klt": "101",
                "fqt": "1",
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57",
                "end": "20500101",
                "lmt": str(limit),
            }
        )
        payload = self._load(f"{self.endpoint}?{params}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise DataUnavailable(f"K 线数据源未返回 {ticker} 的数据")
        rows = data.get("klines")
        if not isinstance(rows, list) or not rows:
            raise DataUnavailable(f"K 线数据源未提供 {ticker} 的历史序列")

        result: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, str):
                raise DataUnavailable(f"K 线数据行格式非法：{row!r}")
            cells = row.split(",")
            if len(cells) < 7:
                raise DataUnavailable(f"K 线数据行字段不足：{row!r}")
            try:
                values = [float(cell) for cell in cells[1:7]]
            except ValueError as exc:
                raise DataUnavailable(f"K 线数据行含非数字：{row!r}") from exc
            if any(value != value for value in values) or values[1] <= 0:
                raise DataUnavailable(f"K 线数据行含非法价格：{row!r}")
            result.append(
                {
                    "date": cells[0],
                    "open": values[0],
                    "close": values[1],
                    "high": values[2],
                    "low": values[3],
                    "volume": values[4],
                    "amount": values[5],
                }
            )
        return result

    def fetch(self, ticker: str, limit: int = 120) -> list[Evidence]:
        series = self.fetch_series(ticker, limit=limit)
        observed = datetime.now(_CST)
        last = series[-1]
        return [
            Evidence(
                statement=(
                    f"{ticker} 日 K 序列 {len(series)} 条，"
                    f"末日 {last['date']} 收盘 {last['close']:.2f}，截至 {observed.isoformat(timespec='seconds')}"
                ),
                source=self.source,
                as_of=observed.date().isoformat(),
                metric="kline_series",
                quality=self.quality,
                value=None,
                unit="CNY",
            )
        ]


__all__ = [
    "EastmoneyKlineProvider",
    "EastmoneyQuoteProvider",
    "secid_for",
]
