"""组合风险模型：相关性、组合波动、VaR/CVaR、Beta 与风险贡献。

只使用调用方提供的逐日收益序列，不读取行情接口、不推断缺失交易日。
任何缺口写入 ``gaps``：序列长度不一致不补零对齐，权重不合计 100% 只按给定权重计算并提示。
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from .models import DISCLAIMER

RISK_DISCLAIMER = (
    "历史模拟 VaR/CVaR 与参数法 VaR 都基于调用方提供的收益序列，"
    "极端行情下相关性会上升、分散化收益需打折；风险指标不是最大损失。" + DISCLAIMER
)

Z_SCORES = {0.90: 1.282, 0.95: 1.645, 0.99: 2.326}
MIN_PERIODS = 20


def _series(raw: Any, name: str) -> list[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) < MIN_PERIODS:
        raise ValueError(f"{name} 至少需要 {MIN_PERIODS} 个收益观测")
    out: list[float] = []
    for index, value in enumerate(raw):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name}[{index}] 必须是有限数")
        out.append(float(value))
    return out


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _stdev(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = _mean(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def _covariance(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or len(a) < 2:
        return 0.0
    ma, mb = _mean(a), _mean(b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (len(a) - 1)


def _correlation(a: Sequence[float], b: Sequence[float]) -> float | None:
    va, vb = _stdev(a), _stdev(b)
    if va <= 0 or vb <= 0:
        return None
    value = _covariance(a, b) / (va * vb)
    return max(-1.0, min(1.0, value))


def _percentile(sorted_values: Sequence[float], quantile: float) -> float:
    if not sorted_values:
        return 0.0
    position = (len(sorted_values) - 1) * quantile
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return sorted_values[low]
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (position - low)


def correlation_matrix(returns: dict[str, Any]) -> dict[str, dict[str, float | None]]:
    """逐对计算相关系数；方差为 0 的序列返回 ``None`` 而不是 0。"""
    if not isinstance(returns, dict) or not returns:
        raise ValueError("returns 必须是以代码为键的非空对象")
    clean = {str(code): _series(raw, str(code)) for code, raw in returns.items()}
    lengths = {len(value) for value in clean.values()}
    if len(lengths) > 1:
        raise ValueError("相关性矩阵要求所有收益序列等长；请把缺口显式补齐或分开计算")
    return {
        left: {right: (1.0 if left == right else _correlation(clean[left], clean[right])) for right in clean}
        for left in clean
    }


def portfolio_risk(
    positions: dict[str, Any],
    *,
    benchmark: Any = None,
    confidence: float = 0.95,
    periods_per_year: int = 252,
) -> dict[str, Any]:
    """按权重合成组合收益序列并计算风险指标。

    ``positions`` 形如 ``{"600519": {"weight_pct": 30, "returns": [...]}}``。
    """
    if not isinstance(positions, dict) or not positions:
        raise ValueError("positions 必须是以代码为键的非空对象")
    if confidence not in Z_SCORES:
        raise ValueError(f"confidence 必须是 {', '.join(str(k) for k in Z_SCORES)} 之一")
    if not isinstance(periods_per_year, int) or isinstance(periods_per_year, bool) or periods_per_year < 1:
        raise ValueError("periods_per_year 必须是正整数")

    gaps: list[str] = []
    clean: dict[str, tuple[float, list[float]]] = {}
    for code, raw in positions.items():
        name = str(code)
        if not isinstance(raw, dict):
            raise ValueError(f"{name} 必须是包含 weight_pct 与 returns 的对象")
        weight = raw.get("weight_pct")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight < 0 or weight > 100:
            raise ValueError(f"{name}.weight_pct 必须是 0 到 100 之间的数")
        clean[name] = (float(weight), _series(raw.get("returns"), f"{name}.returns"))

    lengths = {len(series) for _, series in clean.values()}
    if len(lengths) > 1:
        raise ValueError("所有标的的收益序列必须等长；不为缺失日补零或复制")
    size = lengths.pop()
    total_weight = sum(weight for weight, _ in clean.values())
    if abs(total_weight - 100.0) > 0.01:
        gaps.append(f"权重合计 {total_weight:.2f}%，未合计 100%；现金部分按零收益处理")
    weights = [weight / 100.0 for weight, _ in clean.values()]
    series_by_code = [series for _, series in clean.values()]
    portfolio = [
        sum(weight * series[index] for weight, series in zip(weights, series_by_code))
        for index in range(size)
    ]

    annual_factor = math.sqrt(periods_per_year)
    vol = _stdev(portfolio) * annual_factor * 100.0
    mean_daily = _mean(portfolio)
    ordered = sorted(portfolio)
    var_hist = max(0.0, -_percentile(ordered, 1.0 - confidence)) * 100.0
    tail = [value for value in ordered if value <= _percentile(ordered, 1.0 - confidence)]
    if not tail:
        tail = ordered[:1]
    cvar_hist = max(0.0, -_mean(tail)) * 100.0
    var_param = max(0.0, -(mean_daily - Z_SCORES[confidence] * _stdev(portfolio))) * 100.0

    # 协方差矩阵 → 组合波动与边际风险贡献
    cov = [[_covariance(a, b) for b in series_by_code] for a in series_by_code]
    variance = sum(w_i * w_j * cov[i][j] for i, w_i in enumerate(weights) for j, w_j in enumerate(weights))
    portfolio_vol_math = math.sqrt(max(variance, 0.0)) * annual_factor
    marginal: dict[str, dict[str, float]] = {}
    if portfolio_vol_math > 0:
        for index, code in enumerate(clean):
            mctr = sum(weights[j] * cov[index][j] for j in range(len(weights))) / portfolio_vol_math
            marginal[code] = {
                "weight_pct": round(weights[index] * 100.0, 3),
                "marginal_contribution_pct": round(mctr * 100.0, 3),
                "component_contribution_pct": round(weights[index] * mctr * 100.0, 3),
            }

    beta: float | None = None
    if benchmark is not None:
        bench = _series(benchmark, "benchmark")
        if len(bench) != size:
            gaps.append("基准收益序列长度与组合不一致，未计算 Beta")
        else:
            bench_var = _stdev(bench)
            if bench_var > 0:
                beta = _covariance(portfolio, bench) / (bench_var ** 2)
            else:
                gaps.append("基准收益序列波动为 0，未计算 Beta")

    # 分子分母都用年化口径，否则比值会被 sqrt(252) 缩小
    single_vol_annual = (
        sum(weight * _stdev(series) for weight, series in zip(weights, series_by_code))
        * annual_factor
    )
    diversification = (
        round(single_vol_annual / portfolio_vol_math, 3) if portfolio_vol_math > 0 else None
    )
    hhi = sum((weight * 100.0) ** 2 for weight in weights)

    return {
        "schema_version": "openalpha.portfolio-risk/v1",
        "observations": size,
        "confidence": confidence,
        "periods_per_year": periods_per_year,
        "total_weight_pct": round(total_weight, 3),
        "annual_return_pct": round(mean_daily * periods_per_year * 100.0, 3),
        "annual_volatility_pct": round(vol, 3),
        "var_historical_pct": round(var_hist, 3),
        "cvar_historical_pct": round(cvar_hist, 3),
        "var_parametric_pct": round(var_param, 3),
        "beta": round(beta, 3) if beta is not None else None,
        "hhi_concentration": round(hhi, 2),
        "diversification_ratio": diversification,
        "correlation_matrix": correlation_matrix({code: series for code, (_, series) in clean.items()}),
        "risk_contributions": marginal,
        "gaps": gaps,
        "disclaimer": RISK_DISCLAIMER,
    }


__all__ = [
    "MIN_PERIODS",
    "RISK_DISCLAIMER",
    "Z_SCORES",
    "correlation_matrix",
    "portfolio_risk",
]
