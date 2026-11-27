"""本地 Web 工作台：标准库 HTTP 服务 + JSON API + 静态前端。

启动：python3 -m openalpha.web.server --port 8765
所有接口复用 OpenAlpha 既有引擎，不在 Web 层重新实现任何金融计算。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .. import __version__, broker, monitor, screener, trading
from ..agent import ResearchAgent, create_default_registry
from ..feedback import Feedback, FeedbackStore, render_issue, sync_issue
from ..health import HealthTracker
from ..models import DISCLAIMER
from ..portfolio import PortfolioStore
from ..providers import (
    CNInfoAnnouncementProvider,
    DataUnavailable,
    EastmoneyKlineProvider,
    EastmoneyQuoteProvider,
)
from ..quant import analyze as quant_analyze
from ..skills import builtin_skills, register_builtin_skills

STATIC_DIR = Path(__file__).resolve().parent / "static"


class WebApp:
    """可独立测试的 API 路由层。"""

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        quote_provider: Any | None = None,
        kline_provider: Any | None = None,
        feedback_store: FeedbackStore | None = None,
        portfolio_store: PortfolioStore | None = None,
        alert_store: monitor.AlertStore | None = None,
        seen_store: monitor.SeenStore | None = None,
        broker_config: dict[str, Any] | None = None,
        broker_adapter: Any | None = None,
        allow_paper_submit: bool = False,
        use_live_price: bool = False,
    ) -> None:
        self.root = Path(root or Path.cwd()).resolve()
        self.health = HealthTracker()
        self.quote_provider = quote_provider or EastmoneyQuoteProvider()
        self.kline_provider = kline_provider or EastmoneyKlineProvider()
        self.feedback_store = feedback_store or FeedbackStore()
        self.portfolio_store = portfolio_store or PortfolioStore()
        self.alert_store = alert_store or monitor.AlertStore()
        self.seen_store = seen_store or monitor.SeenStore()
        self.allow_paper_submit = bool(allow_paper_submit)
        self.use_live_price = bool(use_live_price)
        resolved_config = dict(broker_config or {})
        resolved_config["use_live_price"] = self.use_live_price
        self.broker_guard = broker.TradeGuard(
            broker_adapter or broker.PaperBroker(),
            resolved_config,
            price_provider=self.quote_provider,
        )
        self.rules_path = Path(
            os.getenv("OPENALPHA_MONITOR_RULES", str(self.root / ".openalpha" / "monitor_rules.json"))
        )

    # ---------- 通用工具 ----------
    @staticmethod
    def _body(body: Any) -> dict[str, Any]:
        if isinstance(body, dict):
            return dict(body)
        if isinstance(body, (bytes, bytearray)):
            body = body.decode("utf-8", errors="replace")
        if isinstance(body, str) and body.strip():
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError as exc:
                raise ValueError(f"请求体不是合法 JSON：{exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return parsed
        return {}

    @staticmethod
    def _query(query: dict[str, list[str]] | None, name: str, default: str = "") -> str:
        values = (query or {}).get(name) or []
        return values[0] if values else default

    @staticmethod
    def _skill_names() -> set[str]:
        return {skill.name for skill in builtin_skills()}

    def _select_skills(self, raw: Any) -> set[str] | None:
        selection = str(raw or "none").strip()
        if selection in ("", "none"):
            return set()
        if selection == "all":
            return None
        wanted = {item.strip() for item in selection.split(",") if item.strip()}
        unknown = wanted - self._skill_names()
        if unknown:
            raise ValueError(
                f"未知技能 {', '.join(sorted(unknown))}；可选：{', '.join(sorted(self._skill_names()))}"
            )
        return wanted

    # ---------- API ----------
    def api(
        self,
        method: str,
        path: str,
        body: Any = None,
        query: dict[str, list[str]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        parsed = urlparse(path)
        route = parsed.path.rstrip("/") or "/"
        merged_query = parse_qs(parsed.query)
        for key, values in (query or {}).items():
            merged_query.setdefault(key, values)

        try:
            if route == "/api/overview" and method == "GET":
                return 200, self._overview()
            if route == "/api/health" and method == "GET":
                return 200, {"items": self.health.snapshot()}
            if route == "/api/skills" and method == "GET":
                return 200, {"items": sorted(self._skill_names())}
            if route == "/api/research" and method == "POST":
                return 200, self._research(self._body(body))
            if route == "/api/quant" and method == "POST":
                return 200, self._quant(self._body(body))
            if route == "/api/screener/horizons" and method == "GET":
                return 200, self._screener_horizons()
            if route == "/api/screener/run" and method == "POST":
                return 200, self._screener_run(self._body(body))
            if route == "/api/trading/capabilities" and method == "GET":
                return 200, {
                    "items": [
                        {"name": name, "description": self._trading_label(name)}
                        for name in sorted(trading.CAPABILITIES)
                    ]
                }
            if route == "/api/trading/run" and method == "POST":
                return 200, self._trading(self._body(body))
            if route == "/api/monitor/rules" and method == "GET":
                return 200, self._monitor_rules()
            if route == "/api/monitor/config" and method == "GET":
                return 200, self._monitor_config_get()
            if route == "/api/monitor/config" and method == "POST":
                return 200, self._monitor_config_set(self._body(body))
            if route == "/api/monitor/scan" and method == "POST":
                return 200, self._monitor_scan(self._body(body))
            if route == "/api/monitor/alerts" and method == "GET":
                limit = int(self._query(merged_query, "limit", "50"))
                return 200, {
                    "items": self.alert_store.list(limit),
                    "disclaimer": DISCLAIMER,
                }
            if route == "/api/broker/config" and method == "GET":
                return 200, self._broker_config()
            if route == "/api/broker/live-price" and method == "GET":
                return 200, self._broker_live_price(self._query(merged_query, "symbol"))
            if route == "/api/broker/plans" and method == "POST":
                return 201, self._broker_plan(self._body(body))
            if route == "/api/broker/preview" and method == "POST":
                return 200, self._broker_preview(self._body(body))
            if route == "/api/broker/submit" and method == "POST":
                return 200, self._broker_submit(self._body(body))
            if route == "/api/broker/orders" and method == "GET":
                return 200, {
                    "items": self.broker_guard.orders(),
                    "disclaimer": broker.BROKER_DISCLAIMER,
                }
            if route == "/api/broker/audit" and method == "GET":
                return 200, {
                    "items": self.broker_guard.audit_log(),
                    "disclaimer": broker.BROKER_DISCLAIMER,
                }
            if route == "/api/quote" and method == "GET":
                return 200, self._quote(self._query(merged_query, "ticker"))
            if route == "/api/portfolios" and method == "GET":
                return 200, {"items": self.portfolio_store.list()}
            if route == "/api/portfolios" and method == "POST":
                payload = self._body(body)
                portfolio = self.portfolio_store.create(
                    name=str(payload.get("name") or ""),
                    cash=float(payload.get("cash") or 0),
                )
                return 201, {"item": portfolio.to_dict()}
            if route.startswith("/api/portfolios/"):
                return self._portfolio_routes(method, route, self._body(body))
            if route == "/api/feedback" and method == "GET":
                return 200, {"items": [item.to_dict() for item in self.feedback_store.list()]}
            if route == "/api/feedback" and method == "POST":
                return 201, self._feedback_add(self._body(body))
            if route == "/api/feedback/sync" and method == "POST":
                return 200, self._feedback_sync(self._body(body))
            if route.startswith("/api/feedback/"):
                return self._feedback_routes(method, route, self._body(body))
            return 404, {"error": "未知接口"}
        except (ValueError, TypeError) as exc:
            return 400, {"error": str(exc)}
        except KeyError as exc:
            return 404, {"error": f"未找到资源 {exc.args[0]}"}
        except Exception as exc:  # 不把内部异常细节泄露给前端
            return 500, {"error": f"服务内部错误：{type(exc).__name__}: {exc}"}

    def _overview(self) -> dict[str, Any]:
        health = self.health.snapshot()
        return {
            "schema_version": "openalpha.workbench/v1",
            "version": __version__,
            "capabilities": [
                "带证据链的研究报告",
                "七个内置分析技能（含三周期选股）",
                "超短线 / 短线 / 中长线三周期选股引擎",
                "量化指标与技术指标",
                "资深交易员规则（计划/仓位/止损/体检/压力/监控/复盘）",
                "常驻监控告警（14 类规则 + 冷却去重 + 台账）",
                "真实行情价与证据链（第三方 · secondary）",
                "券商下单适配与风控闸门（默认纸面预演）",
                "实时行情与本地组合",
                "数据源健康看板",
                "反馈 issue 闭环",
            ],
            "counts": {
                "skills": len(self._skill_names()),
                "horizons": len(screener.HORIZONS),
                "feedback": len(self.feedback_store.list()),
                "portfolios": len(self.portfolio_store.list()),
                "alerts": len(self.alert_store.list()),
            },
            "health_summary": {
                "ok": sum(1 for item in health if item["status"] == "ok"),
                "error": sum(1 for item in health if item["status"] == "error"),
                "unknown": sum(1 for item in health if item["status"] == "unknown"),
            },
            "disclaimer": DISCLAIMER,
        }

    def _research(self, payload: dict[str, Any]) -> dict[str, Any]:
        question = str(payload.get("question") or "").strip()
        if not question:
            raise ValueError("question 不能为空")
        numbers = payload.get("numbers")
        if isinstance(numbers, str) and numbers.strip():
            numbers = json.loads(numbers)
        if numbers is not None and not isinstance(numbers, dict):
            raise ValueError("numbers 必须是 JSON 对象")
        ticker = str(payload.get("ticker") or "").strip() or None
        provider_name = str(payload.get("provider") or "none").strip()
        if provider_name not in ("none", "cninfo"):
            raise ValueError("provider 仅支持 none / cninfo")
        if provider_name == "cninfo" and not ticker:
            raise ValueError("使用 cninfo 时必须提供 ticker")

        provider = None
        if provider_name == "cninfo":
            provider = CNInfoAnnouncementProvider(
                report_type=payload.get("report_type") or None,
                page_size=int(payload.get("page_size") or 10),
            )

        registry = create_default_registry(
            provider=provider, notes_root=str(self.root / "data" / "notes")
        )
        wanted = self._select_skills(payload.get("skills"))
        register_builtin_skills(registry, wanted)
        keywords = payload.get("note_keywords") or None
        if isinstance(keywords, str):
            keywords = [item.strip() for item in keywords.split(",") if item.strip()]

        started = time.perf_counter()
        report = ResearchAgent(registry).run(
            question,
            numbers=numbers,
            as_of=payload.get("as_of") or None,
            ticker=ticker,
            note_keywords=keywords,
            strict_as_of=bool(payload.get("strict_as_of")),
        )
        elapsed = (time.perf_counter() - started) * 1000
        self.health.mark_used("local_notes")
        if numbers:
            self.health.mark_used("calculator")
        if wanted is None or "quantitative" in wanted:
            self.health.mark_used("quant_engine")
        if provider is not None:
            evidence_count = sum(
                len(finding.evidence) for finding in report.findings
            )
            self.health.record(
                "cninfo_announcement",
                ok=True,
                detail=f"{ticker} 取数完成，报告引用 {evidence_count} 条证据",
                latency_ms=elapsed,
            )
        return report.to_dict()

    def _quant(self, payload: dict[str, Any]) -> dict[str, Any]:
        allowed = (
            "prices",
            "returns",
            "periods_per_year",
            "risk_free_rate",
            "confidence",
            "indicators",
            "params",
        )
        config = {key: payload[key] for key in allowed if key in payload}
        outcome = quant_analyze(config)
        self.health.mark_used("quant_engine", detail="量化分析请求")
        return {
            "schema_version": "openalpha.quant/v1",
            "results": [asdict(item) for item in outcome.results],
            "gaps": list(outcome.errors),
            "source": str(payload.get("source") or "调用方输入（未核实）"),
            "as_of": payload.get("as_of"),
            "quality": "unverified",
            "disclaimer": DISCLAIMER,
        }

    # ---------- 三周期选股 ----------
    def _screener_horizons(self) -> dict[str, Any]:
        horizons = []
        for key, spec in screener.HORIZONS.items():
            horizons.append(
                {
                    "key": key,
                    "label": spec["label"],
                    "holding_period": spec["holding_period"],
                    "min_bars": spec["min_bars"],
                    "focus": spec["focus"],
                    "risk_note": spec["risk_note"],
                    "factors": [
                        {
                            "key": factor.key,
                            "label": factor.label,
                            "weight": factor.weight,
                            "rule": factor.rule,
                        }
                        for factor in screener.FACTORS[key]
                    ],
                }
            )
        return {
            "schema_version": "openalpha.screener/horizons-v1",
            "horizons": horizons,
            "methodology": screener.METHODOLOGY,
            "pass_score": screener.PASS_SCORE,
            "disclaimer": screener.SCREEN_DISCLAIMER,
        }

    def _screener_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        horizon = str(payload.get("horizon") or "short").strip()
        if horizon not in screener.HORIZONS:
            raise ValueError(
                f"未知选股周期 {horizon!r}；可选：{', '.join(screener.HORIZON_ORDER)}"
            )
        use_quote = payload.get("use_quote", True)
        if not isinstance(use_quote, bool):
            raise ValueError("use_quote 必须是 true/false")
        limit_raw = payload.get("limit", 5)
        kline_raw = payload.get("kline_limit", 250)
        limit = 5 if limit_raw is None else int(limit_raw)
        kline_limit = 250 if kline_raw is None else int(kline_raw)
        fundamentals = payload.get("fundamentals")
        if isinstance(fundamentals, str) and fundamentals.strip():
            fundamentals = json.loads(fundamentals)
        if fundamentals is not None and not isinstance(fundamentals, dict):
            raise ValueError("fundamentals 必须是以代码为键的 JSON 对象")

        started = time.perf_counter()
        candidates, gaps, sources = screener.collect(
            payload.get("symbols"),
            kline_provider=self.kline_provider,
            quote_provider=self.quote_provider if use_quote else None,
            kline_limit=kline_limit,
            fundamentals=fundamentals,
        )
        outcome = screener.run_screen(
            horizon, candidates, top_n=limit, data_sources=sources
        )
        outcome.gaps = gaps + outcome.gaps
        elapsed = (time.perf_counter() - started) * 1000
        self.health.record(
            "screener_engine",
            ok=True,
            kind="tool",
            detail=f"{horizon} 周期评分 {outcome.scored_count}/{outcome.universe_size} 只",
            latency_ms=elapsed,
        )
        if candidates:
            self.health.record(
                "eastmoney_kline",
                ok=True,
                detail=f"选股取数成功 {len(candidates)} 只",
                latency_ms=elapsed,
            )
        elif gaps:
            self.health.record(
                "eastmoney_kline", ok=False, detail=gaps[0], latency_ms=elapsed
            )
        return outcome.to_dict()

    @staticmethod
    def _trading_label(capability: str) -> str:
        labels = {
            "trade_plan": "交易计划：入场依据、分仓、止盈止损、失效条件",
            "position_size": "仓位反推：风险预算 ÷ 止损距离，含集中度检查",
            "stop_plan": "三维止损：价格 / 逻辑 / 时间，含触发动作",
            "portfolio_checkup": "持仓体检：组合画像、分层与调整优先级",
            "stress_test": "压力测试：按调用方情景计算组合冲击与止损触发",
            "monitor_rules": "监控规则：14 类预警阈值与分级",
            "journal_review": "交易复盘：胜率、盈亏比、纪律执行率",
        }
        return labels.get(capability, capability)

    def _trading(self, payload: dict[str, Any]) -> dict[str, Any]:
        capability = str(payload.get("capability") or "").strip()
        config = payload.get("config")
        if config is None:
            config = {key: value for key, value in payload.items() if key != "capability"}
        if not isinstance(config, dict):
            raise ValueError("config 必须是 JSON 对象")
        outcome = trading.run(capability, config)
        self.health.mark_used("trading_engine", detail=f"{capability} 规则检查")
        return outcome.to_dict()

    # ---------- 监控告警 ----------
    def _monitor_rules(self) -> dict[str, Any]:
        return {
            "schema_version": "openalpha.monitor/rules-v1",
            "kinds": sorted(monitor.RULE_KINDS),
            "defaults": [
                {"name": name, "threshold": threshold, "level": level, "note": note}
                for name, threshold, level, note in trading.MONITOR_DEFAULTS
            ],
            "disclaimer": DISCLAIMER,
        }

    def _monitor_config_get(self) -> dict[str, Any]:
        config = {"rules": [], "scan_interval_seconds": 300}
        if self.rules_path.exists():
            try:
                loaded = json.loads(self.rules_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"已保存的监控配置读取失败：{exc}") from exc
            if not isinstance(loaded, dict):
                raise ValueError("已保存的监控配置格式非法")
            config = loaded
        return {
            "schema_version": "openalpha.monitor/config-v1",
            "exists": self.rules_path.exists(),
            "config": config,
            "disclaimer": DISCLAIMER,
        }

    def _monitor_config_set(self, payload: dict[str, Any]) -> dict[str, Any]:
        rules, interval = monitor.rules_from_dict(payload)
        data = {
            "schema_version": "openalpha.monitor/v1",
            "scan_interval_seconds": interval,
            "rules": [rule.to_dict() for rule in rules],
        }
        self.rules_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.rules_path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, self.rules_path)
        return {"saved": True, "count": len(rules), "interval": interval, "path": str(self.rules_path)}

    def _monitor_scan(self, payload: dict[str, Any]) -> dict[str, Any]:
        config = payload.get("config")
        if config is None:
            config = payload
        if not isinstance(config, dict):
            raise ValueError("监控配置必须是对象")
        if not config.get("rules") and self.rules_path.exists():
            try:
                config = json.loads(self.rules_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"已保存的监控配置读取失败：{exc}") from exc
        rules, _ = monitor.rules_from_dict(config)
        engine = monitor.MonitorEngine(
            rules,
            quote_provider=self.quote_provider,
            kline_provider=self.kline_provider,
            store=self.alert_store,
            seen_store=self.seen_store,
        )
        started = time.perf_counter()
        result = engine.scan_once()
        elapsed = (time.perf_counter() - started) * 1000
        self.health.record(
            "monitor_engine",
            ok=True,
            detail=f"扫描 {result['rules_checked']} 条规则，触发 {len(result['alerts'])} 条告警",
            latency_ms=elapsed,
        )
        return result

    # ---------- 券商下单（默认预演） ----------
    def _broker_config(self) -> dict[str, Any]:
        return {
            "schema_version": "openalpha.broker/config-v1",
            "config": dict(self.broker_guard.config),
            "dry_run": self.broker_guard.dry_run,
            "allow_paper_submit": self.allow_paper_submit,
            "use_live_price": self.use_live_price,
            "price_provider": {
                "name": getattr(self.quote_provider, "name", type(self.quote_provider).__name__),
                "source": getattr(self.quote_provider, "source", "未标注来源"),
                "quality": getattr(self.quote_provider, "quality", "unverified"),
            },
            "confirm_phrase": broker.CONFIRM_PHRASE,
            "plans": sorted(self.broker_guard.plans),
            "disclaimer": broker.BROKER_DISCLAIMER,
        }

    def _broker_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        plan_id = str(payload.get("plan_id") or "").strip()
        config = payload.get("config")
        if config is None:
            config = payload.get("plan")
        if not plan_id:
            raise ValueError("plan_id 不能为空")
        if not isinstance(config, dict):
            raise ValueError("交易计划配置必须是对象")
        result = self.broker_guard.register_plan(plan_id, config)
        self.health.mark_used("broker_guard", detail=f"登记计划 {plan_id}")
        return {"plan_id": plan_id, "plan": result}

    def _prepare_order(
        self, payload: dict[str, Any]
    ) -> tuple[broker.OrderRequest, broker.LivePrice | None, bool]:
        raw = payload.get("order")
        if raw is None:
            raw = {
                key: value
                for key, value in payload.items()
                if key
                not in (
                    "plan_id", "confirm", "dry_run", "fill_price",
                    "use_live_price", "live_price",
                )
            }
        if not isinstance(raw, dict):
            raise ValueError("order 必须是 JSON 对象")
        if payload.get("plan_id") and not raw.get("plan_id"):
            raw = {**raw, "plan_id": payload["plan_id"]}
        use_live = bool(payload.get("use_live_price", self.use_live_price))
        live = None
        if use_live:
            symbol = str(raw.get("symbol") or "").strip().upper()
            started = time.perf_counter()
            try:
                live = broker.resolve_live_price(self.quote_provider, symbol)
            except ValueError as exc:
                self.health.record(
                    "eastmoney_quote", ok=False, detail=str(exc),
                    latency_ms=(time.perf_counter() - started) * 1000,
                )
                raise
            self.health.record(
                "eastmoney_quote", ok=True, detail=f"真实取价 {symbol}",
                latency_ms=(time.perf_counter() - started) * 1000,
            )
            if raw.get("order_type", "limit") == "limit" and raw.get("price") is None:
                raw = {**raw, "price": live.price}
        return broker.OrderRequest(**raw), live, use_live

    def _broker_live_price(self, symbol: str) -> dict[str, Any]:
        symbol = str(symbol or "").strip().upper()
        if not symbol:
            raise ValueError("symbol 不能为空")
        live = broker.resolve_live_price(self.quote_provider, symbol)
        return {
            "schema_version": "openalpha.broker/live-price-v1",
            "live_price": live.to_dict(),
            "disclaimer": broker.BROKER_DISCLAIMER,
        }

    def _broker_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        order, live, use_live = self._prepare_order(payload)
        decision = self.broker_guard.preview(
            order, use_live_price=use_live, live_price=live
        )
        self.health.mark_used("broker_guard", detail=f"风控预演 {order.symbol}")
        result = decision.to_dict()
        result["live_price"] = live.to_dict() if live else None
        return result

    def _broker_submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        order, live, use_live = self._prepare_order(payload)
        dry_run = True
        if payload.get("dry_run") is False and self.allow_paper_submit:
            dry_run = False
        fill_price = payload.get("fill_price")
        if fill_price is not None:
            fill_price = float(fill_price)
        previous = self.broker_guard.dry_run
        self.broker_guard.dry_run = dry_run
        try:
            result = self.broker_guard.submit(
                order,
                confirm=str(payload.get("confirm") or ""),
                fill_price=fill_price,
                use_live_price=use_live,
                live_price=live,
            )
        finally:
            self.broker_guard.dry_run = previous
        self.health.mark_used("broker_guard", detail=f"提交请求 {order.symbol}")
        return result

    def _quote(self, ticker: str) -> dict[str, Any]:
        ticker = ticker.strip()
        if not ticker:
            raise ValueError("ticker 不能为空")
        started = time.perf_counter()
        try:
            evidence = self.quote_provider.fetch(ticker)
        except DataUnavailable as exc:
            self.health.record(
                "eastmoney_quote", ok=False, detail=str(exc), latency_ms=(time.perf_counter() - started) * 1000
            )
            return {
                "ticker": ticker,
                "quote": None,
                "gaps": [str(exc)],
                "disclaimer": DISCLAIMER,
            }
        elapsed = (time.perf_counter() - started) * 1000
        items = [item.to_dict() for item in evidence]
        primary = items[0]
        change = next(
            (item["value"] for item in items if item["metric"] == "change_percent"), None
        )
        statement = str(primary["statement"])
        observed_at = (
            statement.split("截至 ", 1)[1]
            if "截至 " in statement
            else str(primary["as_of"])
        )
        self.health.record(
            "eastmoney_quote",
            ok=True,
            detail=f"{ticker} 最新价 {primary['value']}",
            latency_ms=elapsed,
        )
        return {
            "ticker": ticker,
            "quote": {
                "price": primary["value"],
                "change_percent": change,
                "source": primary["source"],
                "as_of": primary["as_of"],
                "observed_at": observed_at,
                "quality": primary["quality"],
                "citation": primary["citation"],
            },
            "evidence": items,
            "gaps": [],
            "disclaimer": DISCLAIMER,
        }

    def _quote_for_valuation(self, ticker: str) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            evidence = self.quote_provider.fetch(ticker)
        except DataUnavailable as exc:
            self.health.record(
                "eastmoney_quote", ok=False, detail=str(exc), latency_ms=(time.perf_counter() - started) * 1000
            )
            raise RuntimeError(str(exc)) from exc
        primary = evidence[0]
        self.health.record(
            "eastmoney_quote",
            ok=True,
            detail=f"{ticker} 估值取价",
            latency_ms=(time.perf_counter() - started) * 1000,
        )
        return {
            "price": primary.value,
            "source": primary.source,
            "as_of": primary.as_of,
            "quality": primary.quality,
        }

    def _portfolio_routes(
        self, method: str, route: str, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        parts = route.split("/")
        # /api/portfolios/<id>[/holdings/<ticker>|/valuation]
        if len(parts) < 4 or not parts[3]:
            return 404, {"error": "缺少组合 ID"}
        portfolio_id = parts[3]
        tail = parts[4:]
        if method == "GET" and tail == ["valuation"]:
            return 200, {
                **self.portfolio_store.valuation(portfolio_id, self._quote_for_valuation),
                "disclaimer": DISCLAIMER,
            }
        if method == "POST" and tail == ["holdings"]:
            portfolio = self.portfolio_store.add_holding(
                portfolio_id,
                ticker=str(payload.get("ticker") or ""),
                quantity=float(payload.get("quantity") or 0),
                cost=float(payload.get("cost") or 0),
            )
            return 200, {"item": portfolio.to_dict()}
        if method == "DELETE" and len(tail) == 2 and tail[0] == "holdings":
            portfolio = self.portfolio_store.remove_holding(portfolio_id, tail[1])
            return 200, {"item": portfolio.to_dict()}
        if method == "DELETE" and not tail:
            return 200, {"deleted": self.portfolio_store.delete(portfolio_id)}
        if method == "GET" and not tail:
            portfolio = self.portfolio_store.get(portfolio_id)
            if portfolio is None:
                return 404, {"error": f"未找到组合 {portfolio_id}"}
            return 200, {"item": portfolio.to_dict()}
        return 404, {"error": "未知组合接口"}

    def _feedback_add(self, payload: dict[str, Any]) -> dict[str, Any]:
        item = Feedback.create(
            kind=str(payload.get("kind") or ""),
            content=str(payload.get("content") or ""),
            target=str(payload.get("target") or ""),
            reporter=str(payload.get("reporter") or "anonymous"),
        )
        self.feedback_store.add(item)
        return {"item": item.to_dict()}

    def _feedback_sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        issue = payload.get("issue")
        if not isinstance(issue, dict):
            raise ValueError("issue 必须是 GitHub issue JSON 对象")
        result = sync_issue(
            self.feedback_store, issue, str(payload.get("event") or "opened")
        )
        return {"action": result.action, "detail": result.detail}

    def _feedback_routes(
        self, method: str, route: str, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        parts = route.split("/")
        if len(parts) < 4 or not parts[3]:
            return 404, {"error": "缺少反馈 ID"}
        feedback_id = parts[3]
        if method == "POST" and parts[4:] == ["status"]:
            status = str(payload.get("status") or "")
            if not self.feedback_store.update(feedback_id, status=status):
                return 404, {"error": f"未找到反馈 {feedback_id}"}
            return 200, {"updated": True}
        if method == "GET" and parts[4:] == ["issue-body"]:
            item = self.feedback_store.get(feedback_id)
            if item is None:
                return 404, {"error": f"未找到反馈 {feedback_id}"}
            return 200, {"body": render_issue(item)}
        return 404, {"error": "未知反馈接口"}

    # ---------- 静态资源 ----------
    def static(self, path: str) -> tuple[int, bytes, str]:
        parsed = urlparse(path)
        route = parsed.path
        if route in ("/", "/index.html"):
            target = STATIC_DIR / "index.html"
        elif route.startswith("/static/"):
            relative = unquote(route[len("/static/") :])
            target = STATIC_DIR / relative
        elif route == "/favicon.ico":
            return 204, b"", "image/x-icon"
        else:
            return 404, b"Not Found", "text/plain; charset=utf-8"
        resolved = target.resolve()
        base = STATIC_DIR.resolve()
        if resolved != base and base not in resolved.parents:
            return 403, b"Forbidden", "text/plain; charset=utf-8"
        if not resolved.is_file():
            return 404, b"Not Found", "text/plain; charset=utf-8"
        mime = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
            mime += "; charset=utf-8"
        return 200, resolved.read_bytes(), mime


class WorkbenchHandler(BaseHTTPRequestHandler):
    app: WebApp

    def _send(self, status: int, payload: Any, content_type: str) -> None:
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        elif isinstance(payload, bytes):
            body = payload
        else:
            body = str(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle(self, method: str) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            raw = b""
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                raw = self.rfile.read(length)
            status, payload = self.app.api(method, self.path, raw)
            self._send(status, payload, "application/json; charset=utf-8")
            return
        status, body, content_type = self.app.static(self.path)
        self._send(status, body, content_type)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[openalpha-web] {fmt % args}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="openalpha-web", description="OpenAlpha 本地金融一体化工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    parser.add_argument("--root", default=str(Path.cwd()), help="项目根目录，用于本地笔记路径")
    parser.add_argument(
        "--allow-paper-submit",
        action="store_true",
        help="允许网页端在显式确认后提交纸面订单（默认只允许预演）",
    )
    parser.add_argument(
        "--live-price",
        action="store_true",
        help="监控与下单默认接入东方财富真实行情（secondary，需核实原文）",
    )
    args = parser.parse_args(argv)

    app = WebApp(
        root=args.root,
        allow_paper_submit=args.allow_paper_submit,
        use_live_price=args.live_price,
    )
    handler = type("BoundWorkbenchHandler", (WorkbenchHandler,), {"app": app})
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"OpenAlpha 工作台已启动：http://{args.host}:{args.port}")
    print("按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
