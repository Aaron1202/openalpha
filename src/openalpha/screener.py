"""三周期选股引擎：超短线 / 短线 / 中长线的规则化筛选与评分。

设计约束（与项目金融红线一致）：
- 不内置任何股票池、行情、财务或事件数据；候选标的与 OHLCV 必须由调用方显式提供；
- 不联网、不推测缺失值；缺因子就跳过并重新归一化权重，绝不回退成 0 分冒充"已评估"；
- 每个观测值都携带 source / as_of / quality；无来源或不合法的输入直接拒绝或写入数据缺口；
- 输出的是"规则化排序 + 命中理由 + 缺口"，不是买入建议；所有阈值均为方法论默认值，
  不是任何市场的真实观测；
- 结果确定性：相同输入必得相同输出，不依赖本机时间或随机数。
"""

from __future__ import annotations

import inspect
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from .models import DISCLAIMER, SOURCE_QUALITY

SCREEN_DISCLAIMER = (
    DISCLAIMER
    + " 选股结果仅为按公开规则计算的排序与研究参考，不构成推荐、邀约或买卖依据；"
    "超短线策略换手高、滑点与冲击成本显著，风险高于其他周期。第三方行情为非一手来源，"
    "需核实原文；未取得基本面数据时，中长线评分仅基于价格序列，不代表估值合理。"
)

PASS_SCORE = 60.0  # 方法论阈值：得分达到此线记为「入选观察」，不是买入信号

HORIZONS: dict[str, dict[str, Any]] = {
    "ultra_short": {
        "label": "超短线",
        "holding_period": "1–3 个交易日（T+1 为主）",
        "min_bars": 25,
        "focus": "动量、量能、日内强度与突破；强调不追高、快进快出",
        "risk_note": "隔夜跳空、涨停无法成交、T+1 无法当日纠错；只做次日观察名单",
    },
    "short": {
        "label": "短线",
        "holding_period": "1–4 周（约 5–20 个交易日）",
        "min_bars": 65,
        "focus": "均线多头结构、20 日动量、MACD、量价配合与回撤控制",
        "risk_note": "趋势转折与假突破是主要风险；需预设止损与失效条件",
    },
    "medium_long": {
        "label": "中长线",
        "holding_period": "3–12 个月及以上",
        "min_bars": 130,
        "focus": "长期趋势、区间动量、波动与回撤、Calmar，以及可选的基本面因子",
        "risk_note": "需要财报与估值核验；本引擎不提供基本面数据源，缺失时明确标注",
    },
}

HORIZON_ORDER = tuple(HORIZONS)


@dataclass(frozen=True)
class Observation:
    """一个带出处的观测值；进入 Evidence 与前端展示时保留完整溯源。"""

    metric: str
    label: str
    value: float
    unit: str
    source: str
    as_of: str
    quality: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "label": self.label,
            "value": self.value,
            "unit": self.unit,
            "source": self.source,
            "as_of": self.as_of,
            "quality": self.quality,
        }


@dataclass(frozen=True)
class FactorSpec:
    key: str
    label: str
    weight: float
    feature: str
    rule: str
    scorer: Callable[[float], float]


@dataclass
class FactorScore:
    key: str
    label: str
    weight: float
    rule: str
    score: float | None
    weighted: float | None
    passed: bool | None
    display: str
    observations: list[Observation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "weight": round(self.weight, 4),
            "rule": self.rule,
            "score": None if self.score is None else round(self.score, 2),
            "weighted": None if self.weighted is None else round(self.weighted, 2),
            "passed": self.passed,
            "display": self.display,
            "observations": [item.to_dict() for item in self.observations],
        }


@dataclass
class CandidateResult:
    symbol: str
    status: str = "insufficient_data"  # pass / watch / insufficient_data
    confidence: str = "partial"  # full / partial
    score: float | None = None
    rank: int | None = None
    selected: bool = False
    factors: list[FactorScore] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    observations: list[Observation] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "status": self.status,
            "confidence": self.confidence,
            "score": None if self.score is None else round(self.score, 2),
            "rank": self.rank,
            "selected": self.selected,
            "reasons": list(self.reasons),
            "gaps": list(self.gaps),
            "factors": [item.to_dict() for item in self.factors],
            "observations": [item.to_dict() for item in self.observations],
        }


@dataclass
class ScreenOutcome:
    horizon: str
    label: str
    holding_period: str
    focus: str
    risk_note: str
    methodology: str
    as_of: str | None
    universe_size: int
    scored_count: int = 0
    selected_count: int = 0
    top_n: int = 5
    candidates: list[CandidateResult] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    data_sources: list[dict[str, Any]] = field(default_factory=list)
    disclaimer: str = SCREEN_DISCLAIMER

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "openalpha.screener/v1",
            "horizon": self.horizon,
            "label": self.label,
            "holding_period": self.holding_period,
            "focus": self.focus,
            "risk_note": self.risk_note,
            "methodology": self.methodology,
            "as_of": self.as_of,
            "universe_size": self.universe_size,
            "scored_count": self.scored_count,
            "selected_count": self.selected_count,
            "top_n": self.top_n,
            "candidates": [item.to_dict() for item in self.candidates],
            "gaps": list(self.gaps),
            "data_sources": [dict(item) for item in self.data_sources],
            "disclaimer": self.disclaimer,
        }


# ---------- 评分基元（全部为方法论映射，不含任何市场观测参数） ----------
def _clamp(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    return max(0.0, min(100.0, value))


def _linear(value: float, low: float, high: float) -> float:
    """value<=low 记 0 分，>=high 记 100 分，区间线性。"""
    if high <= low:
        raise ValueError("线性评分上界必须大于下界")
    return _clamp((value - low) / (high - low) * 100.0)


def _inverse_linear(value: float, low: float, high: float) -> float:
    """value<=low 记 100 分，>=high 记 0 分（越小越好）。"""
    return _clamp((high - value) / (high - low) * 100.0)


def _band(value: float, inner_lo: float, inner_hi: float, outer_lo: float, outer_hi: float) -> float:
    """理想区间内 100 分，区间外线性衰减，超出外沿记 0 分。"""
    if not (outer_lo < inner_lo <= inner_hi < outer_hi):
        raise ValueError("区间评分参数必须满足 outer_lo < inner_lo <= inner_hi < outer_hi")
    if inner_lo <= value <= inner_hi:
        return 100.0
    if value < inner_lo:
        return _linear(value, outer_lo, inner_lo)
    return _inverse_linear(value, inner_hi, outer_hi)


def _clamp_score(value: float) -> float:
    return _clamp(value)


FACTORS: dict[str, tuple[FactorSpec, ...]] = {
    "ultra_short": (
        FactorSpec("momentum_3d", "3 日动量", 0.20, "return_3d", "-2% → +8% 线性", lambda v: _linear(v, -0.02, 0.08)),
        FactorSpec("momentum_1d", "当日强度（不追高）", 0.12, "return_1d", "0%~6% 最佳，≥9.5% 视作追高衰减", lambda v: _band(v, 0.0, 0.06, -0.03, 0.095)),
        FactorSpec("volume_ratio", "量比（量能放大）", 0.20, "volume_ratio_1_20", "近 1 日量 / 20 日均量，0.8→2.5 线性", lambda v: _linear(v, 0.8, 2.5)),
        FactorSpec("close_position", "收盘位置（日内强度）", 0.12, "close_position", "(收-低)/(高-低)，0.2→0.95 线性", lambda v: _linear(v, 0.2, 0.95)),
        FactorSpec("breakout_20d", "突破 20 日高点", 0.16, "breakout_20d", "收盘价 ≥ 前 20 日最高价记 100 分", lambda v: 100.0 if v >= 1.0 else 0.0),
        FactorSpec("amplitude", "振幅可控", 0.10, "amplitude_1d", "≤6% 最佳，≥12% 记 0 分", lambda v: _inverse_linear(v, 0.06, 0.12)),
        FactorSpec("rsi14", "RSI 不过热", 0.10, "rsi14", "50~75 最佳，<30 或 >90 记 0 分", lambda v: _band(v, 50, 75, 30, 90)),
    ),
    "short": (
        FactorSpec("trend_alignment", "均线多头结构", 0.20, "ma_bull_alignment", "MA5>MA10>MA20 且收盘>MA5 记 100 分", lambda v: 100.0 if v >= 1.0 else 0.0),
        FactorSpec("momentum_20d", "20 日动量", 0.18, "return_20d", "-5% → +20% 线性", lambda v: _linear(v, -0.05, 0.20)),
        FactorSpec("macd_hist", "MACD 柱动能", 0.14, "macd_hist_norm", "-0.5% → +0.5% 线性（按价格归一）", lambda v: _linear(v, -0.005, 0.005)),
        FactorSpec("rsi14", "RSI 强势区", 0.10, "rsi14", "50~70 最佳，<35 或 >80 记 0 分", lambda v: _band(v, 50, 70, 35, 80)),
        FactorSpec("volume_trend", "量能趋势", 0.12, "volume_ratio_5_20", "5 日均量 / 20 日均量，0.8→1.8 线性", lambda v: _linear(v, 0.8, 1.8)),
        FactorSpec("drawdown_60d", "60 日回撤控制", 0.14, "max_drawdown_60d", "-25% → -3% 线性（回撤越小越好）", lambda v: _linear(v, -0.25, -0.03)),
        FactorSpec("ma20_slope", "MA20 斜率", 0.12, "ma20_slope_5d", "-2% → +5% 线性（5 日变化）", lambda v: _linear(v, -0.02, 0.05)),
    ),
    "medium_long": (
        FactorSpec("long_trend", "长期趋势（站上 MA120）", 0.20, "close_vs_ma120", "收盘相对 MA120，-5% → +15% 线性", lambda v: _linear(v, -0.05, 0.15)),
        FactorSpec("momentum_120d", "120 日动量", 0.16, "return_120d", "-10% → +35% 线性", lambda v: _linear(v, -0.10, 0.35)),
        FactorSpec("volatility", "波动率适中", 0.12, "volatility_annual", "15%~35% 最佳，<5% 或 >70% 记 0 分", lambda v: _band(v, 0.15, 0.35, 0.05, 0.70)),
        FactorSpec("max_drawdown", "最大回撤控制", 0.14, "max_drawdown_full", "-45% → -8% 线性", lambda v: _linear(v, -0.45, -0.08)),
        FactorSpec("calmar", "收益回撤比", 0.12, "calmar", "0 → 2.0 线性，无回撤时不计算", lambda v: _linear(v, 0.0, 2.0)),
        FactorSpec("ma60_slope", "MA60 斜率", 0.10, "ma60_slope_20d", "-3% → +10% 线性（20 日变化）", lambda v: _linear(v, -0.03, 0.10)),
        FactorSpec("fundamentals", "基本面（可选）", 0.16, "fundamentals", "ROE / PE / PB / 营收增速 / 利润增速，需逐项带来源", _clamp_score),
    ),
}

METHODOLOGY = (
    "每个因子由调用方提供的日 K（及可选快照/基本面）确定性计算，映射到 0–100 分后按权重加权；"
    "缺失因子跳过并对剩余权重重新归一化，绝不补 0 分冒充已评估。所有阈值是方法论默认值，"
    "不是任何市场的历史最优参数；得分 ≥ 60 记为「入选观察」，仅代表规则命中，不代表收益承诺。"
)


# ---------- 严格输入校验 ----------
def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数")
    return number


def _text(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} 不能为空")
    return text


def _quality(value: Any, name: str) -> str:
    text = _text(value, name)
    if text not in SOURCE_QUALITY:
        raise ValueError(f"{name} 必须是 {', '.join(SOURCE_QUALITY)} 之一")
    return text


def parse_bars(raw: Any, symbol: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{symbol} 的 bars 必须是非空数组")
    bars: list[dict[str, Any]] = []
    previous_date = ""
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{symbol}.bars[{index}] 必须是对象")
        date = _text(item.get("date"), f"{symbol}.bars[{index}].date")
        if date < previous_date:
            raise ValueError(f"{symbol}.bars 日期必须按升序排列")
        previous_date = date
        bar = {
            "date": date,
            "open": _finite(item.get("open"), f"{symbol}.bars[{index}].open"),
            "close": _finite(item.get("close"), f"{symbol}.bars[{index}].close"),
            "high": _finite(item.get("high"), f"{symbol}.bars[{index}].high"),
            "low": _finite(item.get("low"), f"{symbol}.bars[{index}].low"),
            "volume": _finite(item.get("volume"), f"{symbol}.bars[{index}].volume"),
            "amount": _finite(item.get("amount"), f"{symbol}.bars[{index}].amount"),
        }
        if bar["close"] <= 0 or bar["open"] <= 0 or bar["high"] <= 0 or bar["low"] <= 0:
            raise ValueError(f"{symbol}.bars[{index}] 价格必须为正数")
        if bar["high"] < bar["low"] or bar["volume"] < 0 or bar["amount"] < 0:
            raise ValueError(f"{symbol}.bars[{index}] 高低价或量额不合法")
        if not (bar["low"] <= bar["close"] <= bar["high"] and bar["low"] <= bar["open"] <= bar["high"]):
            raise ValueError(f"{symbol}.bars[{index}] 开收盘价必须落在高低价区间内")
        bars.append(bar)
    return bars


# ---------- 技术指标（确定性，只使用给定序列） ----------
def _sma(values: Sequence[float], period: int) -> float | None:
    if len(values) < period or period < 1:
        return None
    return sum(values[-period:]) / period


def _ema_series(values: Sequence[float], period: int) -> list[float]:
    seed = sum(values[:period]) / period
    alpha = 2 / (period + 1)
    series = [seed]
    for value in values[period:]:
        series.append(alpha * value + (1 - alpha) * series[-1])
    return series


def _rsi(closes: Sequence[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(0.0, delta) for delta in deltas]
    losses = [max(0.0, -delta) for delta in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for index in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[index]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index]) / period
    if avg_loss == 0:
        return 100.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def _macd_hist_norm(closes: Sequence[float]) -> float | None:
    if len(closes) < 35:
        return None
    fast = _ema_series(closes, 12)
    slow = _ema_series(closes, 26)
    offset = len(fast) - len(slow)
    line = [fast[offset + i] - slow[i] for i in range(len(slow))]
    signal = _ema_series(line, 9)
    sig_offset = len(line) - len(signal)
    hist = line[sig_offset + len(signal) - 1] - signal[-1]
    return hist / closes[-1]


def _max_drawdown(closes: Sequence[float]) -> float | None:
    if len(closes) < 2:
        return None
    peak = closes[0]
    worst = 0.0
    for price in closes:
        peak = max(peak, price)
        worst = min(worst, price / peak - 1)
    return worst


def _annualized_volatility(closes: Sequence[float]) -> float | None:
    if len(closes) < 20:
        return None
    returns = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    mean = sum(returns) / len(returns)
    variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
    return math.sqrt(variance) * math.sqrt(252)


def _return_over(closes: Sequence[float], days: int) -> float | None:
    if len(closes) < days + 1:
        return None
    base = closes[-days - 1]
    if base <= 0:
        return None
    return closes[-1] / base - 1


def _slope(closes: Sequence[float], period: int, lookback: int) -> float | None:
    """MA(period) 相对 lookback 日前的变动率；需要两条均线值。"""
    if len(closes) < period + lookback:
        return None
    current = _sma(closes, period)
    previous = sum(closes[-period - lookback : -lookback]) / period
    if current is None or previous <= 0:
        return None
    return current / previous - 1


# ---------- 基本面（可选，逐项必须自带出处） ----------
FUNDAMENTAL_RULES: dict[str, tuple[str, str, Callable[[float], float]]] = {
    "roe": ("ROE", "%", lambda v: _linear(v, 0, 20)),
    "pe": ("PE", "×", lambda v: _inverse_linear(v, 10, 60)),
    "pb": ("PB", "×", lambda v: _inverse_linear(v, 0.8, 8)),
    "revenue_growth": ("营收增速", "%", lambda v: _linear(v, 0, 30)),
    "profit_growth": ("利润增速", "%", lambda v: _linear(v, 0, 30)),
}


def _fundamental_features(
    raw: Any, symbol: str, gap_sink: list[str]
) -> tuple[float | None, list[Observation]]:
    if raw is None:
        return None, []
    if not isinstance(raw, dict):
        gap_sink.append(f"{symbol}：fundamentals 必须是对象，已忽略")
        return None, []
    scores: list[float] = []
    observations: list[Observation] = []
    for key, (label, unit, scorer) in FUNDAMENTAL_RULES.items():
        if key not in raw:
            continue
        item = raw[key]
        if not isinstance(item, dict):
            gap_sink.append(f"{symbol}：基本面 {key} 必须是对象，已跳过")
            continue
        try:
            value = _finite(item.get("value"), f"{symbol}.fundamentals.{key}.value")
            source = _text(item.get("source"), f"{symbol}.fundamentals.{key}.source")
            as_of = _text(item.get("as_of"), f"{symbol}.fundamentals.{key}.as_of")
            quality = _quality(item.get("quality"), f"{symbol}.fundamentals.{key}.quality")
        except ValueError as exc:
            gap_sink.append(f"{symbol}：基本面 {key} 缺少合法出处，已跳过（{exc}）")
            continue
        scores.append(_clamp(scorer(value)))
        observations.append(
            Observation(key, label, value, unit, source, as_of, quality)
        )
    if not scores:
        return None, observations
    return sum(scores) / len(scores), observations


def compute_features(
    bars: list[dict[str, Any]],
    quote: dict[str, Any] | None,
    fundamentals: Any,
    provenance: tuple[str, str, str],
    gap_sink: list[str],
    symbol: str,
) -> tuple[dict[str, float], dict[str, Observation], list[Observation]]:
    """返回 (features, 每因子观测, 额外观测)。features 只含成功计算的项。"""
    source, as_of, quality = provenance
    closes = [bar["close"] for bar in bars]
    highs = [bar["high"] for bar in bars]
    lows = [bar["low"] for bar in bars]
    volumes = [bar["volume"] for bar in bars]
    features: dict[str, float] = {}
    observations: dict[str, Observation] = {}
    extra: list[Observation] = []

    def put(key: str, label: str, value: float, unit: str, scale: float = 1.0) -> None:
        features[key] = value
        observations[key] = Observation(
            key, label, round(value * scale, 6), unit, source, as_of, quality
        )

    for days, key in ((1, "return_1d"), (3, "return_3d"), (5, "return_5d"), (20, "return_20d"), (60, "return_60d"), (120, "return_120d")):
        value = _return_over(closes, days)
        if value is not None:
            put(key, f"{days} 日涨跌幅", value, "%", 100.0)

    last = bars[-1]
    span = last["high"] - last["low"]
    if span > 0:
        put("close_position", "收盘位置", (last["close"] - last["low"]) / span, "")
        put("amplitude_1d", "当日振幅", span / last["close"], "%", 100.0)
    if len(bars) >= 21:
        put("breakout_20d", "突破 20 日高点", 1.0 if last["close"] >= max(highs[-21:-1]) else 0.0, "bool")

    rsi = _rsi(closes)
    if rsi is not None:
        put("rsi14", "RSI(14)", rsi, "")
    hist = _macd_hist_norm(closes)
    if hist is not None:
        put("macd_hist_norm", "MACD 柱（归一）", hist, "%", 100.0)

    avg20 = _sma(volumes, 20)
    if avg20 and avg20 > 0:
        put("volume_ratio_1_20", "量比（1 日 / 20 日均量）", volumes[-1] / avg20, "×")
        avg5 = _sma(volumes, 5)
        if avg5 is not None:
            put("volume_ratio_5_20", "5 日 / 20 日均量", avg5 / avg20, "×")
    else:
        gap_sink.append(f"{symbol}：20 日均量为 0 或不可用，量能类因子已跳过")

    ma5 = _sma(closes, 5)
    ma10 = _sma(closes, 10)
    ma20 = _sma(closes, 20)
    ma60 = _sma(closes, 60)
    ma120 = _sma(closes, 120)
    aligned = (
        1.0
        if None not in (ma5, ma10, ma20) and ma5 > ma10 > ma20 and closes[-1] > ma5
        else 0.0
    )
    if None not in (ma5, ma10, ma20):
        put("ma_bull_alignment", "均线多头排列", aligned, "bool")
    if ma120:
        put("close_vs_ma120", "收盘相对 MA120", closes[-1] / ma120 - 1, "%", 100.0)
    slope20 = _slope(closes, 20, 5)
    if slope20 is not None:
        put("ma20_slope_5d", "MA20 五日斜率", slope20, "%", 100.0)
    slope60 = _slope(closes, 60, 20)
    if slope60 is not None:
        put("ma60_slope_20d", "MA60 二十日斜率", slope60, "%", 100.0)

    dd60 = _max_drawdown(closes[-60:]) if len(closes) >= 60 else None
    if dd60 is not None:
        put("max_drawdown_60d", "60 日最大回撤", dd60, "%", 100.0)
    ddfull = _max_drawdown(closes)
    if ddfull is not None:
        put("max_drawdown_full", "区间最大回撤", ddfull, "%", 100.0)
    vol = _annualized_volatility(closes)
    if vol is not None:
        put("volatility_annual", "年化波动率", vol, "%", 100.0)
    annual = _return_over(closes, min(len(closes) - 1, 252))
    if annual is not None and ddfull is not None and ddfull < -0.001:
        put("calmar", "收益回撤比 Calmar", annual / abs(ddfull), "×")

    fund_score, fund_obs = _fundamental_features(fundamentals, symbol, gap_sink)
    if fund_score is not None:
        put("fundamentals", "基本面综合评分", fund_score, "分")
        extra.extend(fund_obs)

    if quote is not None and isinstance(quote, dict):
        try:
            price = _finite(quote.get("price"), f"{symbol}.quote.price")
            q_source = _text(quote.get("source"), f"{symbol}.quote.source")
            q_as_of = _text(quote.get("as_of"), f"{symbol}.quote.as_of")
            q_quality = _quality(quote.get("quality"), f"{symbol}.quote.quality")
            extra.append(
                Observation("snapshot_price", "实时最新价", price, "CNY", q_source, q_as_of, q_quality)
            )
            change = quote.get("change_percent")
            if change is not None:
                extra.append(
                    Observation(
                        "snapshot_change_percent", "实时涨跌幅",
                        _finite(change, f"{symbol}.quote.change_percent") * 100, "%",
                        q_source, q_as_of, q_quality,
                    )
                )
        except ValueError as exc:
            gap_sink.append(f"{symbol}：实时快照字段不合法，已忽略（{exc}）")

    extra.append(
        Observation(
            "kline_window", "日 K 样本", float(len(bars)), "条", source, as_of, quality
        )
    )
    return features, observations, extra


# ---------- 单标的评估 ----------
def evaluate_candidate(horizon: str, raw: Any) -> CandidateResult:
    if not isinstance(raw, dict):
        raise ValueError("候选标的必须是对象")
    symbol = _text(raw.get("symbol"), "candidate.symbol")
    bars = parse_bars(raw.get("bars"), symbol)
    source = _text(raw.get("source"), f"{symbol}.source")
    as_of = _text(raw.get("as_of"), f"{symbol}.as_of")
    quality = _quality(raw.get("quality"), f"{symbol}.quality")
    result = CandidateResult(symbol=symbol)
    result.observations.append(
        Observation("last_close", "末日收盘价", bars[-1]["close"], "CNY", source, as_of, quality)
    )

    spec = HORIZONS[horizon]
    if len(bars) < spec["min_bars"]:
        result.gaps.append(
            f"{symbol}：日 K 仅 {len(bars)} 条，{spec['label']}周期至少需要 {spec['min_bars']} 条，无法评分"
        )
        return result

    features, obs_map, extra = compute_features(
        bars, raw.get("quote"), raw.get("fundamentals"), (source, as_of, quality),
        result.gaps, symbol,
    )
    result.observations.extend(extra)

    available: list[tuple[FactorSpec, float]] = []
    for factor in FACTORS[horizon]:
        if factor.feature not in features:
            result.gaps.append(
                f"{symbol}：因子「{factor.label}」所需数据不可用，已跳过并重新归一化权重"
            )
            result.factors.append(
                FactorScore(factor.key, factor.label, factor.weight, factor.rule, None, None, None, "数据缺口")
            )
            continue
        value = features[factor.feature]
        score = _clamp(factor.scorer(value))
        display_obs = obs_map[factor.feature]
        display = f"{display_obs.value:.2f}{display_obs.unit}"
        if display_obs.unit == "bool":
            display = "是" if value >= 1.0 else "否"
        result.factors.append(
            FactorScore(
                factor.key, factor.label, factor.weight, factor.rule,
                score, None, score >= PASS_SCORE, display,
                [display_obs] + ([o for o in extra if o.metric in FUNDAMENTAL_RULES] if factor.feature == "fundamentals" else []),
            )
        )
        available.append((factor, score))

    if not available:
        result.gaps.append(f"{symbol}：所有因子均缺数据，本周期不输出评分")
        return result

    total_weight = sum(factor.weight for factor, _ in available)
    if total_weight <= 0:
        raise ValueError(f"{horizon} 因子权重之和必须为正")
    scored: list[tuple[FactorSpec, float, float]] = []
    for factor, score in available:
        normalized = factor.weight / total_weight
        weighted = score * normalized
        for item in result.factors:
            if item.key == factor.key:
                item.weight = round(normalized, 4)
                item.weighted = round(weighted, 2)
                break
        scored.append((factor, score, weighted))
    result.score = sum(item[2] for item in scored)
    result.status = "pass" if result.score >= PASS_SCORE else "watch"
    missing = [item for item in result.factors if item.score is None]
    result.confidence = "full" if not missing else "partial"

    ranked = sorted(scored, key=lambda item: item[1], reverse=True)
    result.reasons = [
        f"{factor.label} {score:.0f} 分（{rule_text(factor)}）"
        for factor, score, _ in ranked[:3]
    ]
    if horizon == "ultra_short" and features.get("return_1d", 0) >= 0.095:
        result.reasons.append("当日涨幅接近涨停，存在追高风险，已由强度因子降分")
    if horizon == "medium_long" and features.get("fundamentals") is None:
        result.reasons.append("未提供带出处的基本面数据，中长线仅按价格序列排序")
    result.reasons.append(f"置信度 {result.confidence}；数据缺口 {len(result.gaps)} 项")
    return result


def rule_text(factor: FactorSpec) -> str:
    return factor.rule


# ---------- 主入口 ----------
def run_screen(
    horizon: str,
    candidates: Any,
    *,
    top_n: int = 5,
    data_sources: list[dict[str, Any]] | None = None,
) -> ScreenOutcome:
    if not isinstance(horizon, str) or horizon not in HORIZONS:
        raise ValueError(f"未知选股周期 {horizon!r}；可选：{', '.join(HORIZON_ORDER)}")
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n < 1 or top_n > 50:
        raise ValueError("top_n 必须是 1 到 50 之间的整数")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("candidates 必须是非空候选数组（不内置任何默认股票池）")
    if len(candidates) > 50:
        raise ValueError("单次候选池最多 50 只，避免高频请求压垮公开接口")

    spec = HORIZONS[horizon]
    results: list[CandidateResult] = []
    gaps: list[str] = []
    dates: list[str] = []
    for index, raw in enumerate(candidates):
        try:
            item = evaluate_candidate(horizon, raw)
        except ValueError as exc:
            label = raw.get("symbol", f"#{index}") if isinstance(raw, dict) else f"#{index}"
            gaps.append(f"候选 {label} 输入不合法，已跳过：{exc}")
            continue
        results.append(item)
        gaps.extend(f"{item.symbol}：{gap}" if not gap.startswith(item.symbol) else gap for gap in item.gaps)
        for observation in item.observations:
            if observation.metric == "kline_window":
                dates.append(observation.as_of)

    scored = [item for item in results if item.score is not None]
    unscored = [item for item in results if item.score is None]
    scored.sort(key=lambda item: (-item.score, item.symbol))  # type: ignore[arg-type,operator]
    ordered = scored + unscored
    for rank, item in enumerate(scored, start=1):
        item.rank = rank
        # 「入选观察」只给达到通过线且排进前 N 的标的；未达标者仍展示在排序表中但不标记
        item.selected = rank <= top_n and item.status == "pass"

    outcome = ScreenOutcome(
        horizon=horizon,
        label=spec["label"],
        holding_period=spec["holding_period"],
        focus=spec["focus"],
        risk_note=spec["risk_note"],
        methodology=METHODOLOGY,
        as_of=max(dates) if dates else None,
        universe_size=len(candidates),
        scored_count=len(scored),
        selected_count=sum(1 for item in scored if item.selected),
        top_n=top_n,
        candidates=ordered,
        gaps=gaps,
        data_sources=list(data_sources or []),
    )
    if not scored:
        outcome.gaps.append("候选池中没有任何标的取得有效评分，不输出选股名单")
    return outcome


# ---------- 真实行情采集（唯一允许接触 provider 的编排层） ----------
def normalize_symbols(raw: Any) -> list[str]:
    if isinstance(raw, str):
        tokens = raw.replace("，", ",").replace("\n", ",").split(",")
    elif isinstance(raw, (list, tuple)):
        tokens = [str(item) for item in raw]
    else:
        raise ValueError("symbols 必须是代码数组或逗号分隔字符串")
    symbols: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        code = token.strip().upper()
        if not code:
            continue
        if code in seen:
            continue
        seen.add(code)
        symbols.append(code)
    if not symbols:
        raise ValueError("symbols 不能为空：本引擎不内置默认股票池")
    if len(symbols) > 50:
        raise ValueError("单次候选池最多 50 只")
    return symbols


def collect(
    symbols: Any,
    *,
    kline_provider: Any = None,
    quote_provider: Any = None,
    kline_limit: int = 250,
    fundamentals: dict[str, Any] | None = None,
    as_of: str | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """逐只从 provider 取真实日 K（可选快照），失败只写缺口，绝不编造价格。

    as_of 给定时，支持时点截断的 provider（如本地行情库）只回放到该日，避免未来函数。
    """
    if kline_provider is None:
        raise ValueError("collect 需要显式注入 kline_provider")
    if isinstance(kline_limit, bool) or not isinstance(kline_limit, int) or not 10 <= kline_limit <= 500:
        raise ValueError("kline_limit 必须是 10 到 500 之间的整数")
    codes = normalize_symbols(symbols)
    fund_map = fundamentals or {}
    if not isinstance(fund_map, dict):
        raise ValueError("fundamentals 必须以标的代码为键的对象")

    source = str(getattr(kline_provider, "source", "") or "").strip()
    quality = str(getattr(kline_provider, "quality", "") or "").strip()
    if not source or quality not in SOURCE_QUALITY:
        raise ValueError("kline_provider 必须提供 source 与合法的 quality 契约")

    candidates: list[dict[str, Any]] = []
    gaps: list[str] = []
    quote_used = False
    fetch = kline_provider.fetch_series
    wants_as_of = as_of is not None
    if wants_as_of:
        try:
            inspect.signature(fetch).parameters["as_of"]
        except (TypeError, ValueError, KeyError):
            wants_as_of = False  # provider 不支持时点截断，就按原样取最新序列
    for code in codes:
        try:
            bars = fetch(code, limit=kline_limit, as_of=as_of) if wants_as_of else fetch(code, limit=kline_limit)
        except Exception as exc:  # 网络/字段异常收敛为数据缺口，不中断其他标的
            gaps.append(f"{code}：日 K 取数失败，已跳过（{exc}）")
            continue
        if not isinstance(bars, list) or not bars:
            gaps.append(f"{code}：日 K 数据源未返回有效序列，已跳过")
            continue
        try:
            parsed = parse_bars(bars, code)
        except ValueError as exc:
            gaps.append(f"{code}：日 K 数据不合法，已跳过（{exc}）")
            continue
        candidate: dict[str, Any] = {
            "symbol": code,
            "bars": parsed,
            "source": source,
            "as_of": str(parsed[-1]["date"]),
            "quality": quality,
        }
        if code in fund_map:
            candidate["fundamentals"] = fund_map[code]
        if quote_provider is not None:
            try:
                items = quote_provider.fetch(code)
                price = next(
                    (item.value for item in items if item.metric == "last_price" and item.value is not None),
                    None,
                )
                change = next(
                    (item.value for item in items if item.metric == "change_percent" and item.value is not None),
                    None,
                )
                if price is None:
                    raise ValueError("快照未提供有效最新价")
                primary = next((item for item in items if item.metric == "last_price"), None)
                candidate["quote"] = {
                    "price": price,
                    "change_percent": change,
                    "source": getattr(primary, "source", getattr(quote_provider, "source", source)),
                    "as_of": getattr(primary, "as_of", None) or str(parsed[-1]["date"]),
                    "quality": getattr(primary, "quality", getattr(quote_provider, "quality", "unverified")),
                }
                quote_used = True
            except Exception as exc:
                gaps.append(f"{code}：实时快照不可用，仅用日 K 评分（{exc}）")
        candidates.append(candidate)

    data_sources: list[dict[str, Any]] = [
        {
            "name": getattr(kline_provider, "name", type(kline_provider).__name__),
            "source": source,
            "quality": quality,
            "used_for": "日 K 因子计算",
            "bars_per_symbol": kline_limit,
        }
    ]
    if quote_provider is not None and quote_used:
        data_sources.append(
            {
                "name": getattr(quote_provider, "name", type(quote_provider).__name__),
                "source": getattr(quote_provider, "source", "未标注来源"),
                "quality": getattr(quote_provider, "quality", "unverified"),
                "used_for": "实时快照补充（不参与核心因子）",
            }
        )
    return candidates, gaps, data_sources


__all__ = [
    "FACTORS",
    "HORIZONS",
    "HORIZON_ORDER",
    "METHODOLOGY",
    "PASS_SCORE",
    "SCREEN_DISCLAIMER",
    "CandidateResult",
    "FactorScore",
    "FactorSpec",
    "Observation",
    "ScreenOutcome",
    "collect",
    "compute_features",
    "evaluate_candidate",
    "normalize_symbols",
    "parse_bars",
    "run_screen",
]
