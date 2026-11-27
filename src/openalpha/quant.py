"""量化分析计算核心：只使用调用方显式提供的价格/收益序列。

设计约束（与项目金融红线一致）：
- 不内置任何行情数据，不联网，不推测缺失值；
- 所有输入必须显式提供且合法，否则抛 ValueError，绝不回退成 0 或占位数字；
- 只返回确定性计算结果，来源/时点/免责声明由上层 Evidence 与审计链负责。
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Sequence

# 指标名称 -> 中文标签。metrics 名带参数后缀，避免不同周期的同名指标被误判为分歧。
ReturnMetrics = (
    "cumulative_return",
    "annualized_return",
    "volatility",
    "max_drawdown",
    "var",
    "cvar",
    "sharpe",
    "sortino",
    "calmar",
)
TechnicalMetrics = ("sma", "ema", "rsi", "macd", "bollinger")
ALL_METRICS = ReturnMetrics + TechnicalMetrics

METRIC_LABEL = {
    "cumulative_return": "累计收益率",
    "annualized_return": "年化收益率",
    "volatility": "年化波动率",
    "max_drawdown": "最大回撤",
    "var": "历史模拟 VaR",
    "cvar": "历史模拟 CVaR",
    "sharpe": "夏普比率",
    "sortino": "索提诺比率",
    "calmar": "卡玛比率",
    "sma": "简单移动均线 SMA",
    "ema": "指数移动均线 EMA",
    "rsi": "相对强弱指标 RSI",
    "macd": "MACD 快线",
    "macd_signal": "MACD 信号线",
    "macd_hist": "MACD 柱状",
    "bollinger_upper": "布林带上轨",
    "bollinger_middle": "布林带中轨",
    "bollinger_lower": "布林带下轨",
}


@dataclass(frozen=True)
class QuantResult:
    """单个量化指标结果。value 已按 unit 归一：% 类指标 value 为百分数数值。"""

    metric: str
    label: str
    value: float
    unit: str
    detail: str = ""


@dataclass
class QuantOutcome:
    results: list[QuantResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _series(values: Any, name: str, *, min_len: int = 1) -> list[float]:
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{name} 必须是数值序列")
    if len(values) < min_len:
        raise ValueError(f"{name} 至少需要 {min_len} 个观测，当前 {len(values)} 个")
    result: list[float] = []
    for index, item in enumerate(values):
        if isinstance(item, bool):
            raise ValueError(f"{name}[{index}] 不接受布尔值")
        try:
            number = float(item)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name}[{index}] 必须是数字") from exc
        if not math.isfinite(number):
            raise ValueError(f"{name}[{index}] 必须是有限数")
        result.append(number)
    return result


def _positive_int(value: Any, name: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是正整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是正整数") from exc
    if number < 1 or number != float(value):
        raise ValueError(f"{name} 必须是正整数")
    return number


def _finite_float(value: Any, name: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是有限数")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是有限数") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数")
    return number


def prices_to_returns(prices: Sequence[float]) -> list[float]:
    """由价格序列计算简单收益率；价格必须为正，否则比值无意义。"""
    if len(prices) < 2:
        raise ValueError("价格序列至少需要 2 个点才能计算收益率")
    if any(price <= 0 for price in prices):
        raise ValueError("价格序列必须全部为正数")
    return [prices[i] / prices[i - 1] - 1 for i in range(1, len(prices))]


def _percentage(value: float, metric: str) -> QuantResult:
    if not math.isfinite(value):
        raise ValueError(f"{metric} 计算结果非有限数，请检查输入")
    return QuantResult(
        metric=metric,
        label=METRIC_LABEL[metric.split("__")[0]],
        value=value * 100,
        unit="%",
    )


def cumulative_return(returns: Sequence[float]) -> QuantResult:
    """累计收益：按简单收益连乘还原净值，避免直接相加产生偏差。"""
    growth = 1.0
    for ret in returns:
        growth *= 1 + ret
        if growth <= 0:
            raise ValueError("累计净值非正，收益率序列不合理")
    return _percentage(growth - 1, "cumulative_return")


def annualized_return(returns: Sequence[float], periods_per_year: int) -> QuantResult:
    growth = 1.0
    for ret in returns:
        growth *= 1 + ret
    if growth <= 0:
        raise ValueError("累计净值非正，无法计算年化收益")
    return _percentage(
        growth ** (periods_per_year / len(returns)) - 1, "annualized_return"
    )


def volatility(returns: Sequence[float], periods_per_year: int) -> QuantResult:
    if len(returns) < 2:
        raise ValueError("波动率至少需要 2 个收益率观测")
    return _percentage(
        statistics.stdev(returns) * math.sqrt(periods_per_year), "volatility"
    )


def max_drawdown(prices: Sequence[float]) -> QuantResult:
    """最大回撤：从历史峰值到谷底的最大跌幅，返回负值。"""
    if any(price <= 0 for price in prices):
        raise ValueError("价格序列必须全部为正数")
    peak = prices[0]
    worst = 0.0
    for price in prices:
        peak = max(peak, price)
        worst = min(worst, price / peak - 1)
    return _percentage(worst, "max_drawdown")


def _percentile(sorted_values: Sequence[float], quantile: float) -> float:
    position = (len(sorted_values) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def value_at_risk(returns: Sequence[float], confidence: float) -> QuantResult:
    """历史模拟 VaR：返回置信度内的损失幅度（正数，如 3.2 表示 3.2%）。"""
    ordered = sorted(returns)
    cutoff = _percentile(ordered, 1 - confidence)
    loss = max(0.0, -cutoff)
    return _percentage(loss, "var")


def conditional_var(returns: Sequence[float], confidence: float) -> QuantResult:
    """历史模拟 CVaR：超过 VaR 阈值的尾部平均损失（正数）。"""
    ordered = sorted(returns)
    cutoff = _percentile(ordered, 1 - confidence)
    tail = [ret for ret in ordered if ret <= cutoff]
    if not tail:
        tail = [ordered[0]]
    return _percentage(max(0.0, -sum(tail) / len(tail)), "cvar")


def sharpe_ratio(
    returns: Sequence[float], risk_free_rate: float, periods_per_year: int
) -> QuantResult:
    if len(returns) < 2:
        raise ValueError("夏普比率至少需要 2 个收益率观测")
    stdev = statistics.stdev(returns)
    if stdev == 0:
        raise ValueError("收益率标准差为零，无法计算夏普比率")
    excess = [ret - risk_free_rate / periods_per_year for ret in returns]
    result = (sum(excess) / len(excess)) / stdev * math.sqrt(periods_per_year)
    if not math.isfinite(result):
        raise ValueError("夏普比率计算结果非有限数")
    return QuantResult("sharpe", METRIC_LABEL["sharpe"], result, "")


def sortino_ratio(
    returns: Sequence[float], risk_free_rate: float, periods_per_year: int
) -> QuantResult:
    target = risk_free_rate / periods_per_year
    downside = [min(0.0, ret - target) for ret in returns]
    if not any(value < 0 for value in downside):
        raise ValueError("没有下行收益观测，无法计算索提诺比率")
    downside_dev = math.sqrt(sum(value**2 for value in downside) / len(downside))
    if downside_dev == 0:
        raise ValueError("下行标准差为零，无法计算索提诺比率")
    excess_mean = sum(ret - target for ret in returns) / len(returns)
    result = excess_mean / downside_dev * math.sqrt(periods_per_year)
    if not math.isfinite(result):
        raise ValueError("索提诺比率计算结果非有限数")
    return QuantResult("sortino", METRIC_LABEL["sortino"], result, "")


def calmar_ratio(annual_return: float, max_drawdown_value: float) -> QuantResult:
    drawdown = abs(max_drawdown_value)
    if drawdown == 0:
        raise ValueError("最大回撤为零，无法计算卡玛比率")
    result = annual_return / drawdown
    if not math.isfinite(result):
        raise ValueError("卡玛比率计算结果非有限数")
    return QuantResult("calmar", METRIC_LABEL["calmar"], result, "")


def simple_moving_average(prices: Sequence[float], period: int) -> QuantResult:
    if len(prices) < period:
        raise ValueError(f"SMA 周期 {period} 超过价格序列长度 {len(prices)}")
    window = prices[-period:]
    return QuantResult(
        f"sma__{period}",
        METRIC_LABEL["sma"],
        sum(window) / period,
        "",
        f"周期 {period}，取最近 {period} 个价格",
    )


def _ema_series(values: Sequence[float], period: int) -> list[float]:
    if len(values) < period:
        raise ValueError(f"EMA 周期 {period} 超过序列长度 {len(values)}")
    seed = sum(values[:period]) / period
    alpha = 2 / (period + 1)
    series = [seed]
    for value in values[period:]:
        series.append(alpha * value + (1 - alpha) * series[-1])
    return series


def exponential_moving_average(prices: Sequence[float], period: int) -> QuantResult:
    return QuantResult(
        f"ema__{period}",
        METRIC_LABEL["ema"],
        _ema_series(prices, period)[-1],
        "",
        f"周期 {period}，以首 {period} 期均值初始化",
    )


def relative_strength_index(prices: Sequence[float], period: int) -> QuantResult:
    """Wilder RSI：以首段均值初始化，再用 Wilder 平滑递推。"""
    if len(prices) < period + 1:
        raise ValueError(f"RSI 周期 {period} 需要至少 {period + 1} 个价格")
    deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains = [max(0.0, delta) for delta in deltas]
    losses = [max(0.0, -delta) for delta in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for index in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index]) / period
    if avg_loss == 0:
        value = 100.0
    else:
        value = 100 - 100 / (1 + avg_gain / avg_loss)
    if not math.isfinite(value):
        raise ValueError("RSI 计算结果非有限数")
    return QuantResult(
        f"rsi__{period}", METRIC_LABEL["rsi"], value, "", f"周期 {period}，Wilder 平滑"
    )


def macd(
    prices: Sequence[float], fast: int, slow: int, signal: int
) -> list[QuantResult]:
    if fast >= slow:
        raise ValueError("MACD 快线周期必须小于慢线周期")
    if len(prices) < slow:
        raise ValueError(f"MACD 慢线周期 {slow} 超过价格序列长度 {len(prices)}")
    fast_series = _ema_series(prices, fast)
    slow_series = _ema_series(prices, slow)
    offset = len(fast_series) - len(slow_series)
    line = [fast_series[offset + i] - slow_series[i] for i in range(len(slow_series))]
    if len(line) < signal:
        raise ValueError(f"MACD 信号周期 {signal} 超过可用差分序列长度 {len(line)}")
    signal_series = _ema_series(line, signal)
    sig_offset = len(line) - len(signal_series)
    histogram = line[sig_offset + len(signal_series) - 1] - signal_series[-1]
    detail = f"快线 {fast} / 慢线 {slow} / 信号 {signal}"
    return [
        QuantResult("macd", METRIC_LABEL["macd"], line[-1], "", detail),
        QuantResult(
            "macd_signal", METRIC_LABEL["macd_signal"], signal_series[-1], "", detail
        ),
        QuantResult("macd_hist", METRIC_LABEL["macd_hist"], histogram, "", detail),
    ]


def bollinger_bands(
    prices: Sequence[float], period: int, num_std: float
) -> list[QuantResult]:
    if len(prices) < period:
        raise ValueError(f"布林带周期 {period} 超过价格序列长度 {len(prices)}")
    if num_std <= 0:
        raise ValueError("布林带标准差倍数必须为正")
    window = prices[-period:]
    middle = sum(window) / period
    spread = math.sqrt(sum((value - middle) ** 2 for value in window) / period) * num_std
    detail = f"周期 {period}，{num_std:g} 倍总体标准差"
    return [
        QuantResult(
            "bollinger_upper",
            METRIC_LABEL["bollinger_upper"],
            middle + spread,
            "",
            detail,
        ),
        QuantResult(
            "bollinger_middle", METRIC_LABEL["bollinger_middle"], middle, "", detail
        ),
        QuantResult(
            "bollinger_lower",
            METRIC_LABEL["bollinger_lower"],
            middle - spread,
            "",
            detail,
        ),
    ]


def analyze(config: dict[str, Any]) -> QuantOutcome:
    """按配置计算所选指标；单个指标失败写入 errors，不影响其他指标。

    配置字段：prices / returns（二选一）、periods_per_year、risk_free_rate、
    confidence、indicators（名称列表）、params（各指标参数字典）。
    """
    if not isinstance(config, dict):
        raise ValueError("quant 配置必须是对象")
    outcome = QuantOutcome()

    prices: list[float] | None = None
    returns: list[float] | None = None
    if config.get("prices") is not None:
        prices = _series(config["prices"], "prices", min_len=2)
        returns = prices_to_returns(prices)
    elif config.get("returns") is not None:
        returns = _series(config["returns"], "returns", min_len=1)
    else:
        raise ValueError("quant 配置必须提供 prices 或 returns")

    periods_per_year = _positive_int(
        config.get("periods_per_year"), "periods_per_year", 252
    )
    risk_free_rate = _finite_float(config.get("risk_free_rate"), "risk_free_rate", 0.0)
    confidence = _finite_float(config.get("confidence"), "confidence", 0.95)
    if not 0 < confidence < 1:
        raise ValueError("confidence 必须介于 0 和 1 之间")

    requested = config.get("indicators")
    if requested is None:
        selected = set(ALL_METRICS)
    elif isinstance(requested, (list, tuple)):
        selected = {str(item) for item in requested}
        unknown = selected - set(ALL_METRICS)
        if unknown:
            raise ValueError(f"未知量化指标：{', '.join(sorted(unknown))}")
    else:
        raise ValueError("indicators 必须是指标名称列表")

    params = config.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("params 必须是对象")

    def param(name: str, key: str, default: int | float) -> int | float:
        block = params.get(name) or {}
        if not isinstance(block, dict):
            raise ValueError(f"params.{name} 必须是对象")
        return block.get(key, default)

    def run(name: str, operation):
        if name not in selected:
            return
        try:
            produced = operation()
        except ValueError as exc:
            outcome.errors.append(f"{name}：{exc}")
            return
        if isinstance(produced, QuantResult):
            outcome.results.append(produced)
        else:
            outcome.results.extend(produced)

    run("cumulative_return", lambda: cumulative_return(returns))
    run(
        "annualized_return",
        lambda: annualized_return(returns, periods_per_year),
    )
    run("volatility", lambda: volatility(returns, periods_per_year))
    if prices is not None:
        run("max_drawdown", lambda: max_drawdown(prices))
    else:
        outcome.errors.append("max_drawdown：需要 prices 输入，已跳过")
    run("var", lambda: value_at_risk(returns, confidence))
    run("cvar", lambda: conditional_var(returns, confidence))
    run(
        "sharpe",
        lambda: sharpe_ratio(returns, risk_free_rate, periods_per_year),
    )
    run(
        "sortino",
        lambda: sortino_ratio(returns, risk_free_rate, periods_per_year),
    )

    def calmar_operation() -> QuantResult:
        annual = annualized_return(returns, periods_per_year).value / 100
        drawdown = max_drawdown(prices).value / 100
        return calmar_ratio(annual, drawdown)

    if prices is not None:
        run("calmar", calmar_operation)
    else:
        outcome.errors.append("calmar：需要 prices 输入，已跳过")

    if prices is None:
        for name in TechnicalMetrics:
            if name in selected:
                outcome.errors.append(f"{name}：需要 prices 输入，已跳过")
    else:
        run(
            "sma",
            lambda: simple_moving_average(
                prices, _positive_int(param("sma", "period", 20), "sma.period", 20)
            ),
        )
        run(
            "ema",
            lambda: exponential_moving_average(
                prices, _positive_int(param("ema", "period", 12), "ema.period", 12)
            ),
        )
        run(
            "rsi",
            lambda: relative_strength_index(
                prices, _positive_int(param("rsi", "period", 14), "rsi.period", 14)
            ),
        )
        run(
            "macd",
            lambda: macd(
                prices,
                _positive_int(param("macd", "fast", 12), "macd.fast", 12),
                _positive_int(param("macd", "slow", 26), "macd.slow", 26),
                _positive_int(param("macd", "signal", 9), "macd.signal", 9),
            ),
        )
        run(
            "bollinger",
            lambda: bollinger_bands(
                prices,
                _positive_int(param("bollinger", "period", 20), "bollinger.period", 20),
                _finite_float(param("bollinger", "num_std", 2), "bollinger.num_std", 2),
            ),
        )
    return outcome


__all__ = [
    "ALL_METRICS",
    "METRIC_LABEL",
    "QuantOutcome",
    "QuantResult",
    "analyze",
    "annualized_return",
    "bollinger_bands",
    "calmar_ratio",
    "conditional_var",
    "cumulative_return",
    "exponential_moving_average",
    "macd",
    "max_drawdown",
    "prices_to_returns",
    "relative_strength_index",
    "sharpe_ratio",
    "simple_moving_average",
    "sortino_ratio",
    "value_at_risk",
    "volatility",
]
