"""行情/财务数据源接口。社区可贡献真实 provider，禁止在 provider 中内置假数据。"""

from __future__ import annotations

from typing import Protocol

from ..models import Evidence


class DataUnavailable(RuntimeError):
    """数据源不可用或当前数据源未覆盖该标的。"""


class MarketDataProvider(Protocol):
    name: str
    #: 该 provider 产出的证据等级。unverified 专用于调用方输入/本地计算。
    quality: str

    def fetch(self, ticker: str) -> list[Evidence]:
        """返回带来源和时点的证据；无数据时应抛出 DataUnavailable。"""
        ...
