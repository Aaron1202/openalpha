"""东方财富个股资金流日线 provider。

接口给出的是**元**，每条 Evidence 保留 source / as_of / quality；监控规则用的
"万元"换算只在显式调用 :func:`latest_net_flow_wan` 时发生，并标注换算口径。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any, Callable

from ..models import Evidence
from .base import DataUnavailable
from .quote import secid_for

SOURCE = "东方财富个股资金流日线（第三方，需核实原文）"
QUALITY = "secondary"
ENDPOINT = "https://push2his.eastmoney.com/api/qt/stock/fflow/kline/get"
# 东财 fields2 顺序：日期, 主力净额, 小单净额, 中单净额, 大单净额, 超大单净额（单位：元）
FLOW_FIELDS = (
    ("main_net", "主力净流入"),
    ("small_net", "小单净流入"),
    ("mid_net", "中单净流入"),
    ("large_net", "大单净流入"),
    ("huge_net", "超大单净流入"),
)


class EastmoneyFlowProvider:
    """个股资金流：主力 / 小单 / 中单 / 大单 / 超大单净额。"""

    name = "eastmoney_fund_flow"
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
                url, headers={"User-Agent": "openalpha-capital-flow/1.0"}
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
            except Exception as exc:
                raise DataUnavailable(f"资金流接口不可达：{exc}") from exc
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DataUnavailable("资金流接口返回内容不是合法 JSON") from exc

    def fetch(self, ticker: str, limit: int = 10) -> list[Evidence]:
        """取最近若干交易日的资金流；失败抛 :class:`DataUnavailable`。"""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
            raise ValueError("limit 必须是 1 到 500 之间的整数")
        secid = secid_for(ticker)
        params = urllib.parse.urlencode(
            {
                "secid": secid,
                "fields1": "f1,f2,f3,f7",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63",
                "klt": "101",
                "lmt": str(limit),
            }
        )
        payload = self._load(f"{ENDPOINT}?{params}")
        data = payload.get("data") or {}
        rows = data.get("klines") or []
        if not isinstance(rows, list) or not rows:
            raise DataUnavailable(f"资金流接口未返回 {ticker} 的数据（可能限流或代码无效）")

        out: list[Evidence] = []
        for row in rows:
            if not isinstance(row, str):
                continue
            cells = row.split(",")
            trade_date = cells[0][:10]
            if not trade_date:
                continue
            for index, (name, label) in enumerate(FLOW_FIELDS, start=1):
                if index >= len(cells) or cells[index] in ("", "-"):
                    continue
                try:
                    value = float(cells[index])
                except ValueError:
                    continue
                if value != value or value in (float("inf"), float("-inf")):
                    continue
                out.append(
                    Evidence(
                        statement=f"{secid} {trade_date} {label} {value / 10000:.2f} 万元",
                        source=SOURCE,
                        as_of=trade_date,
                        metric=f"capital_flow.{name}",
                        quality=QUALITY,
                        value=value,
                        unit="CNY",
                    )
                )
        if not out:
            raise DataUnavailable("资金流接口返回的行全部缺少可识别字段")
        return out


def latest_net_flow_wan(evidence: list[Evidence], metric: str = "main_net") -> tuple[float | None, str | None]:
    """取最新一期净额并换算成万元，返回 ``(值, 交易日)``；无数据返回 ``(None, None)``。"""
    key = f"capital_flow.{metric}"
    best: Evidence | None = None
    for item in evidence:
        if item.metric != key or item.value is None or not item.as_of:
            continue
        if best is None or item.as_of > (best.as_of or ""):
            best = item
    if best is None or best.value is None:
        return None, None
    return round(float(best.value) / 10000.0, 2), best.as_of


__all__ = [
    "ENDPOINT",
    "FLOW_FIELDS",
    "QUALITY",
    "SOURCE",
    "EastmoneyFlowProvider",
    "latest_net_flow_wan",
]
