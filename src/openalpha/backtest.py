"""事件驱动回测引擎：只回放调用方提供的真实日 K 与信号，不生成行情、不优化参数。

口径约定：

- 信号是逐日的二值目标持仓（``True`` = 目标持有），由调用方提供，或由
  :func:`screener_signals` 逐日截断计算（避免未来函数）；
- 成交按当日收盘价加滑点，A 股 T+1（买入当日不可卖）、整手、双边佣金、
  卖出印花税；这些都是**方法论默认参数**，不是任何市场的真实费率；
- 缺口只写入 ``gaps``：缺某日行情、信号长度不符、现金不足都不补造成交。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from . import screener
from .models import DISCLAIMER

BACKTEST_DISCLAIMER = (
    "回测按调用方提供的历史日 K 与规则信号回放，含 T+1、整手、佣金、印花税与滑点假设；"
    "历史表现不代表未来收益，参数未做全局寻优。" + DISCLAIMER
)


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: float = 100000.0
    commission_rate: float = 0.0003  # 万三，双边
    stamp_tax_rate: float = 0.001  # 千一，仅卖出
    slippage_bps: float = 5.0  # 单边滑点，万分之五
    lot_size: int = 100
    max_position_pct: float = 20.0  # 单标的仓位上限
    t_plus_1: bool = True

    def __post_init__(self) -> None:
        for name, value, low, high in (
            ("initial_cash", self.initial_cash, 1.0, None),
            ("commission_rate", self.commission_rate, 0.0, 0.1),
            ("stamp_tax_rate", self.stamp_tax_rate, 0.0, 0.1),
            ("slippage_bps", self.slippage_bps, 0.0, 1000.0),
            ("max_position_pct", self.max_position_pct, 1.0, 100.0),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} 必须是有限数")
            if value < low or (high is not None and value > high):
                raise ValueError(f"{name} 超出允许范围")
        if not isinstance(self.lot_size, int) or isinstance(self.lot_size, bool) or self.lot_size < 1:
            raise ValueError("lot_size 必须是正整数")


@dataclass
class BacktestResult:
    trades: list[dict[str, Any]] = field(default_factory=list)
    equity_curve: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "openalpha.backtest/v1",
            "trades": self.trades,
            "equity_curve": self.equity_curve,
            "metrics": self.metrics,
            "gaps": self.gaps,
            "config": self.config,
            "disclaimer": BACKTEST_DISCLAIMER,
        }


def _validate_bars(raw: Any, symbol: str) -> list[dict[str, Any]]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError(f"{symbol} 的日 K 必须是非空数组")
    out: list[dict[str, Any]] = []
    previous = ""
    for index, bar in enumerate(raw):
        if not isinstance(bar, dict):
            raise ValueError(f"{symbol} 第 {index} 根 K 线必须是对象")
        day = str(bar.get("date") or bar.get("trade_date") or "")[:10]
        if not day:
            raise ValueError(f"{symbol} 第 {index} 根 K 线缺少日期")
        if day <= previous:
            raise ValueError(f"{symbol} 日期必须严格递增：{day} <= {previous}")
        previous = day
        close = bar.get("close")
        if isinstance(close, bool) or not isinstance(close, (int, float)) or not math.isfinite(close) or close <= 0:
            raise ValueError(f"{symbol} {day} 收盘价非法")
        out.append({"date": day, "close": float(close)})
    return out


def _validate_signals(raw: Any, symbol: str, size: int) -> list[bool]:
    if not isinstance(raw, (list, tuple)) or len(raw) != size:
        raise ValueError(f"{symbol} 信号长度必须等于日 K 根数 {size}")
    out: list[bool] = []
    for index, value in enumerate(raw):
        if not isinstance(value, bool):
            raise ValueError(f"{symbol} 第 {index} 个信号必须是 true/false")
        out.append(value)
    return out


def _max_drawdown(curve: list[dict[str, Any]]) -> float:
    peak = 0.0
    worst = 0.0
    for point in curve:
        equity = float(point["equity"])
        peak = max(peak, equity)
        if peak > 0:
            worst = min(worst, equity / peak - 1.0)
    return abs(worst) * 100.0


def _metrics(result: BacktestResult, config: BacktestConfig, days: int) -> None:
    curve = result.equity_curve
    if not curve:
        result.metrics = {"error": "无有效交易日"}
        return
    start_equity = float(curve[0]["equity"])
    end_equity = float(curve[-1]["equity"])
    total_return = (end_equity / start_equity - 1.0) * 100.0 if start_equity > 0 else 0.0
    annual = ((end_equity / start_equity) ** (252.0 / max(days, 1)) - 1.0) * 100.0 if start_equity > 0 else 0.0
    returns: list[float] = []
    for previous, current in zip(curve, curve[1:]):
        a, b = float(previous["equity"]), float(current["equity"])
        if a > 0:
            returns.append(b / a - 1.0)
    mean = sum(returns) / len(returns) if returns else 0.0
    variance = sum((value - mean) ** 2 for value in returns) / len(returns) if returns else 0.0
    vol = math.sqrt(variance) * math.sqrt(252) * 100 if variance > 0 else 0.0
    sharpe = (mean / math.sqrt(variance)) * math.sqrt(252) if variance > 0 else 0.0
    closed = [item for item in result.trades if item["side"] == "sell" and item.get("pnl") is not None]
    wins = [item["pnl"] for item in closed if item["pnl"] > 0]
    losses = [item["pnl"] for item in closed if item["pnl"] < 0]
    result.metrics = {
        "start_equity": round(start_equity, 2),
        "end_equity": round(end_equity, 2),
        "total_return_pct": round(total_return, 3),
        # 兼容 backtest_overfit 技能的字段名（与 total_return_pct 同口径）
        "return": round(total_return, 3),
        "annual_return_pct": round(annual, 3),
        "annual_volatility_pct": round(vol, 3),
        "sharpe": round(sharpe, 3),
        "max_drawdown_pct": round(_max_drawdown(curve), 3),
        "trade_count": len(closed),
        "win_rate_pct": round(len(wins) / len(closed) * 100, 2) if closed else None,
        "avg_win": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss": round(abs(sum(losses) / len(losses)), 2) if losses else None,
        "payoff": round((sum(wins) / len(wins)) / abs(sum(losses) / len(losses)), 3) if wins and losses else None,
        "trading_days": days,
        "execution_lag_days": 1,  # T 日信号 -> T+1 日收盘成交
        "cost_total": round(sum(float(item["cost"]) for item in result.trades), 2),
    }


def run_backtest(
    bars: dict[str, Any],
    signals: dict[str, Any],
    config: BacktestConfig | dict[str, Any] | None = None,
) -> BacktestResult:
    """按逐日目标持仓信号回放；返回成交、净值曲线与绩效指标。"""
    if not isinstance(bars, dict) or not bars:
        raise ValueError("bars 必须是以代码为键的对象")
    if not isinstance(signals, dict):
        raise ValueError("signals 必须是以代码为键的对象")
    cfg = config if isinstance(config, BacktestConfig) else BacktestConfig(**(config or {}))
    result = BacktestResult(config=cfg.__dict__.copy())

    clean: dict[str, list[dict[str, Any]]] = {}
    targets: dict[str, list[bool]] = {}
    for symbol, raw in bars.items():
        code = str(symbol).strip()
        series = _validate_bars(raw, code)
        if code not in signals:
            raise ValueError(f"{code} 缺少对应信号")
        clean[code] = series
        targets[code] = _validate_signals(signals[code], code, len(series))

    calendar = sorted({bar["date"] for series in clean.values() for bar in series})
    if not calendar:
        result.gaps.append("没有可回测的交易日")
        return result
    index: dict[str, dict[str, dict[str, Any]]] = {}
    pos_index: dict[str, dict[str, int]] = {}
    for code, series in clean.items():
        by_date = {bar["date"]: bar for bar in series}
        index[code] = by_date
        pos_index[code] = {bar["date"]: i for i, bar in enumerate(series)}
        missing = [day for day in calendar if day not in by_date and day >= series[0]["date"] and day <= series[-1]["date"]]
        if missing:
            result.gaps.append(f"{code} 在组合日历内缺 {len(missing)} 个交易日行情，该日不补价、不成交")

    result.gaps.append("执行时点：信号 T 日收盘后产生，T+1 日收盘成交，不用信号当日价格成交")
    cash = cfg.initial_cash
    holdings: dict[str, dict[str, Any]] = {}  # code -> {quantity, buy_date, cost_basis}
    slippage = 1.0 + cfg.slippage_bps / 10000.0
    lot = cfg.lot_size
    for day in calendar:
        prices = {code: index[code][day]["close"] for code in clean if day in index[code]}

        # 先卖后买：释放现金，避免同日重复占用
        for code in list(holdings):
            if code not in prices or day not in pos_index[code]:
                continue
            signal_pos = pos_index[code][day] - 1  # T 日信号，T+1 执行
            if signal_pos < 0 or targets[code][signal_pos]:
                continue
            holding = holdings[code]
            held_days = pos_index[code][day] - pos_index[code][holding["buy_date"]]
            if cfg.t_plus_1 and held_days < 1:
                result.gaps.append(f"{code} {day} 信号卖出但 T+1 限制，顺延至下一交易日")
                continue
            quantity = holding["quantity"]
            gross = quantity * prices[code] / slippage
            commission = gross * cfg.commission_rate
            tax = gross * cfg.stamp_tax_rate
            net = gross - commission - tax
            cash += net
            pnl = net - holding["cost_basis"]
            result.trades.append(
                {
                    "symbol": code, "side": "sell", "date": day,
                    "price": round(prices[code] / slippage, 4), "quantity": quantity,
                    "gross": round(gross, 2), "cost": round(commission + tax, 2),
                    "pnl": round(pnl, 2), "holding_days": held_days,
                }
            )
            del holdings[code]

        for code in clean:
            if code in holdings or code not in prices:
                continue
            pos = pos_index[code].get(day)
            signal_pos = None if pos is None else pos - 1
            if signal_pos is None or signal_pos < 0 or not targets[code][signal_pos]:
                continue
            price = prices[code] * slippage
            budget = min(cfg.initial_cash * cfg.max_position_pct / 100.0, cash)
            quantity = math.floor(budget / (price * lot)) * lot
            if quantity < lot:
                result.gaps.append(f"{code} {day} 现金不足以买入 1 手，跳过（不借钱、不补造）")
                continue
            gross = quantity * price
            commission = gross * cfg.commission_rate
            cash -= gross + commission
            holdings[code] = {
                "quantity": quantity,
                "buy_date": day,
                "cost_basis": gross + commission,
            }
            result.trades.append(
                {
                    "symbol": code, "side": "buy", "date": day,
                    "price": round(price, 4), "quantity": quantity,
                    "gross": round(gross, 2), "cost": round(commission, 2), "pnl": None,
                }
            )

        equity = cash + sum(item["quantity"] * prices[code] for code, item in holdings.items() if code in prices)
        result.equity_curve.append({"date": day, "cash": round(cash, 2), "equity": round(equity, 2)})

    _metrics(result, cfg, len(calendar))
    return result


def screener_signals(
    bars: Sequence[dict[str, Any]],
    horizon: str = "short",
    threshold: float = screener.PASS_SCORE,
) -> list[bool]:
    """逐日截断日 K 后计算评分，得分达到阈值才持有；避免用到未来数据。"""
    if horizon not in screener.HORIZONS:
        raise ValueError(f"未知周期 {horizon!r}；可选：{', '.join(screener.HORIZONS)}")
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not 0 <= threshold <= 100:
        raise ValueError("threshold 必须在 0 到 100 之间")
    signals: list[bool] = []
    for end in range(1, len(bars) + 1):
        outcome = screener.evaluate_candidate(
            horizon,
            {
                "symbol": "BACKTEST",
                "bars": list(bars[:end]),
                "source": "回测输入（调用方提供的日 K）",
                "as_of": bars[end - 1].get("date"),
                "quality": "unverified",
            },
        )
        signals.append(outcome.status != "insufficient_data" and outcome.score is not None and outcome.score >= threshold)
    return signals


def split_period(
    bars: dict[str, Any],
    signals: dict[str, Any] | None = None,
    train_ratio: float = 0.7,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    """按各标的自身日期切分样本内 / 样本外，比例按根数取整。"""
    if not isinstance(train_ratio, (int, float)) or isinstance(train_ratio, bool) or not 0.5 <= train_ratio <= 0.9:
        raise ValueError("train_ratio 必须在 0.5 到 0.9 之间")
    train_bars, test_bars = {}, {}
    train_signals, test_signals = ({}, {}) if signals is not None else (None, None)
    for code, series in bars.items():
        if not isinstance(series, (list, tuple)) or len(series) < 20:
            raise ValueError(f"{code} 至少需要 20 根日 K 才能切分")
        cut = max(10, min(len(series) - 10, int(len(series) * train_ratio)))
        train_bars[code] = list(series[:cut])
        test_bars[code] = list(series[cut:])
        if signals is not None and train_signals is not None and test_signals is not None:
            sig = signals.get(code)
            if not isinstance(sig, (list, tuple)) or len(sig) != len(series):
                raise ValueError(f"{code} 信号长度与日 K 不一致")
            train_signals[code] = list(sig[:cut])
            test_signals[code] = list(sig[cut:])
    return train_bars, test_bars, train_signals, test_signals


def run_train_test(
    bars: dict[str, Any],
    signals: dict[str, Any],
    *,
    config: BacktestConfig | dict[str, Any] | None = None,
    train_ratio: float = 0.7,
    trials: int = 1,
) -> dict[str, Any]:
    """跑样本内 / 样本外两段，输出可直接交给 ``backtest_overfit`` 审计的结构。"""
    if not isinstance(trials, int) or isinstance(trials, bool) or trials < 1:
        raise ValueError("trials 必须是正整数")
    train_bars, test_bars, train_signals, test_signals = split_period(bars, signals, train_ratio)
    assert train_signals is not None and test_signals is not None
    inside = run_backtest(train_bars, train_signals, config)
    outside = run_backtest(test_bars, test_signals, config)
    gaps = inside.gaps + outside.gaps
    gaps.insert(0, "样本外区间未参与任何参数选择；trials 由调用方显式声明，未自动搜索参数")
    return {
        "schema_version": "openalpha.backtest/train-test-v1",
        "in_sample": inside.metrics,
        "out_of_sample": outside.metrics,
        "trials": trials,
        "observations": inside.metrics.get("trading_days", 0) + outside.metrics.get("trading_days", 0),
        "train_test_split": train_ratio,
        "in_sample_result": inside.to_dict(),
        "out_of_sample_result": outside.to_dict(),
        "gaps": gaps,
        "disclaimer": BACKTEST_DISCLAIMER,
    }


__all__ = [
    "BACKTEST_DISCLAIMER",
    "BacktestConfig",
    "BacktestResult",
    "run_backtest",
    "run_train_test",
    "screener_signals",
    "split_period",
]
