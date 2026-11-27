"""Provider 来源等级契约的运行时校验。

unverified 专用于调用方输入与本地计算；外部数据源只能声明 primary 或 secondary。
问题写入 report.gaps 而不是抛异常，避免一条不合规证据毁掉整份报告。
"""

from __future__ import annotations

from ..models import Evidence
from .base import MarketDataProvider

PROVIDER_QUALITIES = ("primary", "secondary")


def validate_provider_quality(
    provider: MarketDataProvider | object | None,
    items: list[Evidence],
) -> list[str]:
    """检查 provider 声明的等级与返回结果是否一致。"""
    if provider is None:
        return []
    name = getattr(provider, "name", "unknown")
    declared = getattr(provider, "quality", None)
    issues: list[str] = []
    if declared is None:
        issues.append(f"数据源 {name} 未声明 quality 契约，无法校验来源等级")
    elif declared not in PROVIDER_QUALITIES:
        issues.append(f"数据源 {name} 声明了非法来源等级：{declared}")
    for item in items:
        if item.quality not in PROVIDER_QUALITIES:
            issues.append(
                f"数据源 {name} 返回 {item.quality} 证据 {item.id}，"
                "provider 不得产出未核实数据"
            )
        elif declared is not None and item.quality != declared:
            issues.append(
                f"数据源 {name} 声明 {declared}，证据 {item.id} 却为 {item.quality}"
            )
    return list(dict.fromkeys(issues))
