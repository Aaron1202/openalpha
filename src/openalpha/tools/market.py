"""行情工具：把数据源 provider 的返回转换为可追溯证据。"""

from __future__ import annotations

from typing import Any

from ..models import Evidence
from ..providers.base import DataUnavailable, MarketDataProvider


class MarketDataTool:
    name = "market_data"
    description = "通过已注册的 MarketDataProvider 获取标的数据；未配置数据源时不产出数据。"

    def __init__(self, provider: MarketDataProvider | None = None) -> None:
        self.provider = provider

    def run(self, *, ticker: str, **_: Any) -> list[Evidence]:
        if self.provider is None:
            raise DataUnavailable(
                "未配置行情数据源：当前数据源未覆盖该标的，请在社区贡献或接入 provider"
            )
        return self.provider.fetch(ticker)
