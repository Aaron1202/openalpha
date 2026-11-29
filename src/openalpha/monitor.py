"""常驻监控告警引擎：规则化扫描、去重冷却、告警台账。

设计约束：
- 规则、阈值、成本价、均量、K 线序列都由调用方显式提供或由已注入 provider 取得；
- 不预测行情、不自动下单；告警只写台账并返回结构化结果；
- 数据缺失写 gaps，不用占位数字补造；同一规则在冷却期内不重复推送；
- 告警证据保留来源、时点、来源等级，第三方行情固定为 secondary。
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import quant
from .models import DISCLAIMER
from .providers import (
    CNInfoAnnouncementProvider,
    DataUnavailable,
    EastmoneyFlowProvider,
    EastmoneyKlineProvider,
    EastmoneyQuoteProvider,
    latest_net_flow_wan,
)

RULE_KINDS = frozenset(
    {
        "day_change",
        "cost_take_profit",
        "cost_stop_loss",
        "trailing_stop",
        "volume_spike",
        "capital_flow",
        "ma_cross",
        "rsi",
        "macd",
        "kdj",
        "bollinger",
        "gap",
        "announcement",
        "daily_review",
    }
)
QUOTE_KINDS = frozenset(
    {
        "day_change",
        "cost_take_profit",
        "cost_stop_loss",
        "trailing_stop",
        "volume_spike",
        "gap",
        "daily_review",
    }
)
KLINE_KINDS = frozenset({"ma_cross", "rsi", "macd", "kdj", "bollinger"})
FLOW_KINDS = frozenset({"capital_flow"})


@dataclass(frozen=True)
class AlertRule:
    id: str
    symbol: str
    kind: str
    level: str = "intraday"  # intraday / daily / event
    threshold: float | None = None
    params: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    cooldown_minutes: int = 30
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol,
            "kind": self.kind,
            "level": self.level,
            "threshold": self.threshold,
            "params": dict(self.params),
            "enabled": self.enabled,
            "cooldown_minutes": self.cooldown_minutes,
            "note": self.note,
        }


@dataclass(frozen=True)
class Alert:
    id: str
    rule_id: str
    symbol: str
    kind: str
    level: str
    message: str
    value: float | None
    threshold: float | None
    triggered_at: str
    source: str
    as_of: str | None
    quality: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "rule_id": self.rule_id,
            "symbol": self.symbol,
            "kind": self.kind,
            "level": self.level,
            "message": self.message,
            "value": self.value,
            "threshold": self.threshold,
            "triggered_at": self.triggered_at,
            "source": self.source,
            "as_of": self.as_of,
            "quality": self.quality,
        }


def _num(value: Any, name: str, *, required: bool = False) -> float | None:
    if value is None:
        if required:
            raise ValueError(f"{name} 不能为空")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数")
    return number


def _positive_int(value: Any, name: str, default: int, *, low: int, high: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} 必须是 {low} 到 {high} 之间的整数")
    return value


def rule_from_dict(data: Any) -> AlertRule:
    if not isinstance(data, dict):
        raise ValueError("规则必须是对象")
    rule_id = str(data.get("id") or "").strip()
    symbol = str(data.get("symbol") or "").strip().upper()
    kind = str(data.get("kind") or "").strip()
    if not rule_id:
        raise ValueError("规则 id 不能为空")
    if not symbol:
        raise ValueError(f"规则 {rule_id} 的 symbol 不能为空")
    if kind not in RULE_KINDS:
        raise ValueError(f"规则 {rule_id} 的 kind 非法：{kind!r}；可选 {', '.join(sorted(RULE_KINDS))}")
    level = str(data.get("level") or "").strip() or {
        "announcement": "event",
        "daily_review": "daily",
        "ma_cross": "daily",
        "rsi": "daily",
        "macd": "daily",
        "kdj": "daily",
        "bollinger": "daily",
    }.get(kind, "intraday")
    if level not in ("intraday", "daily", "event"):
        raise ValueError(f"规则 {rule_id} 的 level 非法：{level}")
    params = data.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError(f"规则 {rule_id} 的 params 必须是对象")
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError(f"规则 {rule_id} 的 enabled 必须是布尔值")
    return AlertRule(
        id=rule_id,
        symbol=symbol,
        kind=kind,
        level=level,
        threshold=_num(data.get("threshold"), "threshold"),
        params=dict(params),
        enabled=enabled,
        cooldown_minutes=_positive_int(
            data.get("cooldown_minutes"), "cooldown_minutes", 30, low=0, high=10080
        ),
        note=str(data.get("note") or ""),
    )


def rules_from_dict(payload: dict[str, Any]) -> tuple[list[AlertRule], int]:
    if not isinstance(payload, dict):
        raise ValueError("监控配置必须是对象")
    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list):
        raise ValueError("rules 必须是数组")
    rules = [rule_from_dict(item) for item in raw_rules]
    ids = [rule.id for rule in rules]
    if len(ids) != len(set(ids)):
        raise ValueError("规则 id 不能重复")
    interval = _positive_int(
        payload.get("scan_interval_seconds"),
        "scan_interval_seconds",
        300,
        low=30,
        high=86400,
    )
    return rules, interval


def load_rules(path: str | Path) -> tuple[list[AlertRule], int]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取监控规则：{exc}") from exc
    return rules_from_dict(payload)


class AlertStore:
    """追加式告警台账；写入原子追加，读取按时间倒序。"""

    def __init__(self, path: str | Path | None = None) -> None:
        default = Path(".openalpha/alerts.jsonl")
        self.path = Path(path or os.getenv("OPENALPHA_ALERT_FILE", str(default)))
        self._lock = threading.Lock()

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        result: list[dict[str, Any]] = []
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                item = json.loads(line)
                if isinstance(item, dict):
                    result.append(item)
        except (OSError, json.JSONDecodeError):
            return result
        return result

    def append(self, alert: Alert) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(alert.to_dict(), ensure_ascii=False) + "\n")

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        return list(reversed(self._read()[: max(limit, 1)]))

    def last_triggered(self, rule_id: str, symbol: str) -> datetime | None:
        latest: datetime | None = None
        for item in self._read():
            if item.get("rule_id") != rule_id or item.get("symbol") != symbol:
                continue
            try:
                moment = datetime.fromisoformat(str(item["triggered_at"]))
            except (KeyError, ValueError):
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            if latest is None or moment > latest:
                latest = moment
        return latest


class SeenStore:
    """公告基线：首次扫描只记录不告警，避免把历史公告当新事件。"""

    def __init__(self, path: str | Path | None = None) -> None:
        default = Path(".openalpha/monitor_seen.json")
        self.path = Path(path or os.getenv("OPENALPHA_SEEN_FILE", str(default)))

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)


class MonitorEngine:
    """单次扫描与常驻循环共用的引擎；所有外部数据通过构造函数注入。"""

    def __init__(
        self,
        rules: list[AlertRule],
        *,
        quote_provider: Any | None = None,
        kline_provider: Any | None = None,
        announcement_provider: Any | None = None,
        flow_provider: Any | None = None,
        store: AlertStore | None = None,
        seen_store: SeenStore | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.rules = list(rules)
        self.quote_provider = quote_provider or EastmoneyQuoteProvider()
        self.kline_provider = kline_provider or EastmoneyKlineProvider()
        self.announcement_provider = announcement_provider
        self.flow_provider = (
            EastmoneyFlowProvider() if flow_provider is None else flow_provider
        )
        self.store = store or AlertStore()
        self.seen_store = seen_store or SeenStore()
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    def scan_once(self) -> dict[str, Any]:
        now = self._now()
        quotes: dict[str, dict[str, float | None]] = {}
        sources: dict[str, tuple[str, str | None, str]] = {}
        series_cache: dict[str, list[dict[str, Any]]] = {}
        gaps: list[str] = []
        alerts: list[Alert] = []
        scanned = 0

        for rule in self.rules:
            if not rule.enabled:
                continue
            scanned += 1
            effective_rule = rule
            if rule.kind in QUOTE_KINDS:
                if rule.symbol not in quotes:
                    quote, meta, gap = self._quote(rule.symbol)
                    quotes[rule.symbol] = quote
                    sources[rule.symbol] = meta
                    if gap:
                        gaps.append(f"规则 {rule.id}：{gap}")
                quote = quotes[rule.symbol]
                if not quote:
                    continue
                source, as_of, quality = sources[rule.symbol]
            elif rule.kind in KLINE_KINDS:
                if rule.symbol not in series_cache:
                    series, gap = self._kline(rule.symbol)
                    series_cache[rule.symbol] = series
                    if gap:
                        gaps.append(f"规则 {rule.id}：{gap}")
                series = series_cache[rule.symbol]
                if not series:
                    continue
                source = getattr(self.kline_provider, "source", "调用方 K 线源")
                as_of = series[-1]["date"]
                quality = getattr(self.kline_provider, "quality", "secondary")
                quote = {}
            elif rule.kind == "announcement":
                source, as_of, quality = (
                    "巨潮资讯网公告（需核实原文）",
                    None,
                    "primary",
                )
                quote = {}
            elif rule.kind in FLOW_KINDS:
                source, as_of, quality = "调用方输入（未核实）", None, "unverified"
                quote = {}
                flow_params = dict(rule.params or {})
                if flow_params.get("net_flow") is None and self.flow_provider is not None:
                    try:
                        evidence = self.flow_provider.fetch(rule.symbol, limit=1)
                        net, flow_day = latest_net_flow_wan(evidence)
                        if net is None:
                            gaps.append(
                                f"规则 {rule.id}：资金流数据源未返回主力净额，未回退成占位值"
                            )
                        else:
                            flow_params["net_flow"] = net
                            source = getattr(self.flow_provider, "source", "第三方资金流源（需核实原文）")
                            as_of = flow_day
                            quality = getattr(self.flow_provider, "quality", "secondary")
                    except Exception as exc:
                        # 第三方 provider 可能抛任意异常：只记缺口，不让一条规则中断整轮扫描
                        gaps.append(f"规则 {rule.id}：资金流取数失败（{exc}），未使用占位值")
                if flow_params != rule.params:
                    effective_rule = replace(rule, params=flow_params)
            else:  # daily_review
                quote = {}
                source, as_of, quality = "本地告警台账", now.date().isoformat(), "unverified"

            try:
                result = self._evaluate(
                    effective_rule, quote, series_cache.get(rule.symbol, []), now
                )
            except ValueError as exc:
                gaps.append(f"规则 {rule.id}：{exc}")
                continue
            if result is None:
                continue
            message, value = result
            if not self._allowed(rule, now):
                continue
            alert = Alert(
                id=uuid.uuid4().hex[:12],
                rule_id=rule.id,
                symbol=rule.symbol,
                kind=rule.kind,
                level=rule.level,
                message=message,
                value=value,
                threshold=rule.threshold,
                triggered_at=now.isoformat(timespec="seconds"),
                source=source,
                as_of=as_of,
                quality=quality,
            )
            alerts.append(alert)
            self.store.append(alert)

        # 公告基线单独处理：首次扫描只记录，后续仅对新链接告警
        announcement_rules = [
            rule
            for rule in self.rules
            if rule.enabled and rule.kind == "announcement"
        ]
        if announcement_rules:
            gaps.extend(self._scan_announcements(announcement_rules, now, alerts))

        # 日级复盘：汇总当轮告警与已取到的涨跌幅
        review_rules = [
            rule for rule in self.rules if rule.enabled and rule.kind == "daily_review"
        ]
        for rule in review_rules:
            if not self._allowed(rule, now):
                continue
            ranked = sorted(
                (
                    (symbol, values.get("change_percent"))
                    for symbol, values in quotes.items()
                    if values.get("change_percent") is not None
                ),
                key=lambda item: item[1] or 0.0,
                reverse=True,
            )
            top = "；".join(
                f"{symbol} {percent * 100:+.2f}%" for symbol, percent in ranked[:5]
            ) or "无有效涨跌幅数据"
            summary = f"本轮扫描 {scanned} 条规则，触发 {len(alerts)} 条告警；涨跌幅前列：{top}"
            alert = Alert(
                id=uuid.uuid4().hex[:12],
                rule_id=rule.id,
                symbol=rule.symbol,
                kind=rule.kind,
                level="daily",
                message=summary,
                value=float(len(alerts)),
                threshold=rule.threshold,
                triggered_at=now.isoformat(timespec="seconds"),
                source="本地告警台账",
                as_of=now.date().isoformat(),
                quality="unverified",
            )
            alerts.append(alert)
            self.store.append(alert)

        return {
            "schema_version": "openalpha.monitor/v1",
            "scanned_at": now.isoformat(timespec="seconds"),
            "rules_checked": scanned,
            "alerts": [alert.to_dict() for alert in alerts],
            "gaps": gaps,
            "data_sources": self.data_sources(),
            "disclaimer": DISCLAIMER,
        }

    # ---------- 数据获取 ----------
    def data_sources(self) -> dict[str, Any]:
        """列出本引擎实际使用的行情源，便于核验扫描是否跑在真实数据上。"""

        def describe(provider: Any) -> dict[str, Any]:
            return {
                "name": getattr(provider, "name", type(provider).__name__),
                "source": getattr(provider, "source", "未标注来源"),
                "quality": getattr(provider, "quality", "unverified"),
                "endpoint": getattr(provider, "endpoint", None),
            }

        return {
            "quote": describe(self.quote_provider),
            "kline": describe(self.kline_provider),
            "flow": describe(self.flow_provider),
            "announcement": (
                describe(self.announcement_provider)
                if self.announcement_provider is not None
                else None
            ),
        }

    def _quote(
        self, symbol: str
    ) -> tuple[dict[str, float | None], tuple[str, str | None, str], str | None]:
        try:
            evidence = self.quote_provider.fetch(symbol)
        except DataUnavailable as exc:
            return {}, ("", None, "unverified"), str(exc)
        values = {
            str(item.metric): item.value
            for item in evidence
            if getattr(item, "metric", None) is not None
        }
        primary = evidence[0] if evidence else None
        meta = (
            getattr(primary, "source", "未知行情源") if primary else "未知行情源",
            getattr(primary, "as_of", None) if primary else None,
            getattr(primary, "quality", "unverified") if primary else "unverified",
        )
        return values, meta, None

    def _kline(self, symbol: str) -> tuple[list[dict[str, Any]], str | None]:
        try:
            return self.kline_provider.fetch_series(symbol), None
        except (DataUnavailable, ValueError) as exc:
            return [], str(exc)

    def _scan_announcements(
        self, rules: list[AlertRule], now: datetime, alerts: list[Alert]
    ) -> list[str]:
        gaps: list[str] = []
        provider = self.announcement_provider or CNInfoAnnouncementProvider()
        seen = self.seen_store.read()
        for rule in rules:
            try:
                evidence = provider.fetch(rule.symbol)
            except DataUnavailable as exc:
                gaps.append(f"规则 {rule.id}：{exc}")
                continue
            links = {str(item.source): item for item in evidence}
            previous = set(seen.get(rule.symbol) or [])
            fresh = [link for link in links if link not in previous]
            seen[rule.symbol] = sorted(links)
            if previous and fresh and self._allowed(rule, now):
                titles = "；".join(links[link].statement for link in fresh[:5])
                alert = Alert(
                    id=uuid.uuid4().hex[:12],
                    rule_id=rule.id,
                    symbol=rule.symbol,
                    kind=rule.kind,
                    level=rule.level,
                    message=f"检测到 {len(fresh)} 条新公告：{titles}",
                    value=float(len(fresh)),
                    threshold=rule.threshold,
                    triggered_at=now.isoformat(timespec="seconds"),
                    source="巨潮资讯网公告原文（需核实）",
                    as_of=max((links[link].as_of or "" for link in fresh), default=None) or None,
                    quality="primary",
                )
                alerts.append(alert)
                self.store.append(alert)
            elif not previous:
                gaps.append(f"规则 {rule.id}：首次建立公告基线，未把历史公告当作新事件")
        self.seen_store.write(seen)
        return gaps

    def _allowed(self, rule: AlertRule, now: datetime) -> bool:
        last = self.store.last_triggered(rule.id, rule.symbol)
        if last is None:
            return True
        return (now - last).total_seconds() >= rule.cooldown_minutes * 60

    # ---------- 规则判定 ----------
    def _evaluate(
        self,
        rule: AlertRule,
        quote: dict[str, float | None],
        series: list[dict[str, Any]],
        now: datetime,
    ) -> tuple[str, float] | None:
        kind = rule.kind
        threshold = rule.threshold
        price = quote.get("last_price")

        if kind == "day_change":
            if threshold is None:
                raise ValueError("day_change 需要 threshold（百分数）")
            percent = quote.get("change_percent")
            if percent is None:
                raise ValueError("行情源未提供涨跌幅")
            if abs(percent * 100) >= abs(threshold):
                return f"{rule.symbol} 日内涨跌幅 {percent * 100:+.2f}% 越过 ±{abs(threshold):g}%", percent * 100
            return None

        if kind == "gap":
            if threshold is None:
                raise ValueError("gap 需要 threshold（百分数）")
            opening, previous = quote.get("open"), quote.get("prev_close")
            if opening is None or previous is None or previous <= 0:
                raise ValueError("行情源未提供今开或昨收")
            if series:
                opening = series[-1]["open"]
                if len(series) >= 2:
                    previous = series[-2]["close"]
            percent = (opening - previous) / previous * 100
            if abs(percent) >= abs(threshold):
                return f"{rule.symbol} 跳空 {percent:+.2f}% 超过 ±{abs(threshold):g}%", percent
            return None

        if kind in ("cost_take_profit", "cost_stop_loss", "trailing_stop"):
            cost = _num(rule.params.get("cost_basis"), "cost_basis")
        else:
            cost = None
        if kind in ("cost_take_profit", "cost_stop_loss"):
            if threshold is None or cost is None or cost <= 0 or price is None:
                raise ValueError("成本类规则需要 threshold、cost_basis 与行情最新价")
            change = (price - cost) / cost * 100
            if kind == "cost_take_profit" and change >= abs(threshold):
                return f"{rule.symbol} 相对成本价 {change:+.2f}% 达到止盈阈值 {abs(threshold):g}%", change
            if kind == "cost_stop_loss" and change <= -abs(threshold):
                return f"{rule.symbol} 相对成本价 {change:+.2f}% 触及止损阈值 -{abs(threshold):g}%", change
            return None

        if kind == "trailing_stop":
            activate = _num(rule.params.get("activate_pct"), "activate_pct") or 5.0
            trail = _num(rule.params.get("trail_pct"), "trail_pct") or 10.0
            peak = _num(rule.params.get("peak_price"), "peak_price")
            if cost is None or cost <= 0 or peak is None or price is None:
                raise ValueError("动态止盈需要 cost_basis、peak_price 与行情最新价")
            gain = (peak - cost) / cost * 100
            drawdown = (peak - price) / peak * 100
            if gain >= activate and drawdown >= trail:
                return (
                    f"{rule.symbol} 盈利曾达 {gain:+.2f}%，自峰值 {peak:.2f} 回撤 {drawdown:.2f}% 触发追踪止盈",
                    drawdown,
                )
            return None

        if kind == "volume_spike":
            average = _num(rule.params.get("avg_volume"), "avg_volume")
            volume = quote.get("volume") or (series[-1]["volume"] if series else None)
            if threshold is None or average is None or average <= 0 or volume is None:
                raise ValueError("放量规则需要 threshold、avg_volume 与成交量")
            multiple = volume / average
            if multiple >= threshold:
                return f"{rule.symbol} 成交量 {volume:.0f} 为均量 {average:.0f} 的 {multiple:.2f} 倍", multiple
            return None

        if kind == "capital_flow":
            if threshold is None:
                raise ValueError("主力资金流规则需要 threshold（万元）")
            net = _num(rule.params.get("net_flow"), "net_flow", required=True)
            if abs(net) >= abs(threshold):
                direction = "净流入" if net > 0 else "净流出"
                return (
                    f"{rule.symbol} 主力资金{direction} {abs(net):.0f} 万元越过阈值 {abs(threshold):g} 万元",
                    net,
                )
            return None

        closes = [item["close"] for item in series]
        if kind == "ma_cross":
            fast = _positive_int(rule.params.get("fast"), "fast", 5, low=2, high=60)
            slow = _positive_int(rule.params.get("slow"), "slow", 10, low=3, high=250)
            if fast >= slow:
                raise ValueError("fast 必须小于 slow")
            if len(closes) < slow + 1:
                raise ValueError(f"MA 交叉需要至少 {slow + 1} 根 K 线")
            before_fast = quant.simple_moving_average(closes[:-1], fast).value
            before_slow = quant.simple_moving_average(closes[:-1], slow).value
            now_fast = quant.simple_moving_average(closes, fast).value
            now_slow = quant.simple_moving_average(closes, slow).value
            if before_fast <= before_slow and now_fast > now_slow:
                return f"{rule.symbol} MA{fast} 上穿 MA{slow}（金叉）", now_fast - now_slow
            if before_fast >= before_slow and now_fast < now_slow:
                return f"{rule.symbol} MA{fast} 下穿 MA{slow}（死叉）", now_fast - now_slow
            return None

        if kind == "rsi":
            period = _positive_int(rule.params.get("period"), "period", 14, low=2, high=60)
            if threshold is None:
                raise ValueError("RSI 规则需要 threshold（超买上轨）")
            lower = _num(rule.params.get("lower"), "lower") or 30.0
            if len(closes) < period + 1:
                raise ValueError(f"RSI 需要至少 {period + 1} 根 K 线")
            value = quant.relative_strength_index(closes, period).value
            if value >= threshold:
                return f"{rule.symbol} RSI({period}) {value:.1f} 达到超买阈值 {threshold:g}", value
            if value <= lower:
                return f"{rule.symbol} RSI({period}) {value:.1f} 触及超卖阈值 {lower:g}", value
            return None

        if kind == "macd":
            fast = _positive_int(rule.params.get("fast"), "fast", 12, low=2, high=50)
            slow = _positive_int(rule.params.get("slow"), "slow", 26, low=3, high=100)
            signal = _positive_int(rule.params.get("signal"), "signal", 9, low=2, high=30)
            if fast >= slow:
                raise ValueError("MACD fast 必须小于 slow")
            if len(closes) < slow + 1:
                raise ValueError(f"MACD 需要至少 {slow + 1} 根 K 线")
            previous = quant.macd(closes[:-1], fast, slow, signal)
            current = quant.macd(closes, fast, slow, signal)
            before = previous[0].value - previous[1].value
            diff_now = current[0].value - current[1].value
            if before <= 0 < diff_now:
                return f"{rule.symbol} MACD DIF 上穿 DEA（金叉）", diff_now
            if before >= 0 > diff_now:
                return f"{rule.symbol} MACD DIF 下穿 DEA（死叉）", diff_now
            return None

        if kind == "kdj":
            period = _positive_int(rule.params.get("period"), "period", 9, low=3, high=40)
            if threshold is None:
                raise ValueError("KDJ 规则需要 threshold（超买上轨）")
            lower = _num(rule.params.get("lower"), "lower") or 20.0
            if len(series) < period:
                raise ValueError(f"KDJ 需要至少 {period} 根 K 线")
            k, d = 50.0, 50.0
            for index in range(period - 1, len(series)):
                window = series[index - period + 1 : index + 1]
                low = min(item["low"] for item in window)
                high = max(item["high"] for item in window)
                if high <= low:
                    raise ValueError("KDJ 窗口最高价与最低价相同，无法计算")
                rsv = (window[-1]["close"] - low) / (high - low) * 100
                k = 2 / 3 * k + 1 / 3 * rsv
                d = 2 / 3 * d + 1 / 3 * k
            if threshold is not None and k >= threshold:
                return f"{rule.symbol} KDJ K={k:.1f} 达到超买阈值 {threshold:g}", k
            if k <= lower:
                return f"{rule.symbol} KDJ K={k:.1f} 触及超卖阈值 {lower:g}", k
            return None

        if kind == "bollinger":
            period = _positive_int(rule.params.get("period"), "period", 20, low=5, high=120)
            spread = _num(rule.params.get("num_std"), "num_std") or 2.0
            if len(closes) < period:
                raise ValueError(f"布林带需要至少 {period} 根 K 线")
            bands = quant.bollinger_bands(closes, period, spread)
            upper, lower = bands[0].value, bands[2].value
            price = closes[-1]
            if price > upper:
                return f"{rule.symbol} 收盘 {price:.2f} 突破布林上轨 {upper:.2f}", price
            if price < lower:
                return f"{rule.symbol} 收盘 {price:.2f} 跌破布林下轨 {lower:.2f}", price
            return None

        return None


def run_forever(
    engine: MonitorEngine,
    interval_seconds: int,
    *,
    stop_fn: Callable[[], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    max_scans: int | None = None,
) -> list[dict[str, Any]]:
    """常驻扫描循环；注入 sleep_fn/stop_fn 便于测试，不依赖信号或后台线程。"""
    if not isinstance(interval_seconds, int) or interval_seconds < 30:
        raise ValueError("interval_seconds 必须是大于等于 30 的整数")
    sleep = sleep_fn or time.sleep
    results: list[dict[str, Any]] = []
    count = 0
    while max_scans is None or count < max_scans:
        results.append(engine.scan_once())
        count += 1
        if stop_fn and stop_fn():
            break
        if max_scans is not None and count >= max_scans:
            break
        sleep(interval_seconds)
    return results


__all__ = [
    "Alert",
    "AlertRule",
    "AlertStore",
    "MonitorEngine",
    "RULE_KINDS",
    "SeenStore",
    "load_rules",
    "rule_from_dict",
    "rules_from_dict",
    "run_forever",
]
