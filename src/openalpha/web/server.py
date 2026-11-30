"""本地 Web 工作台：标准库 HTTP 服务 + JSON API + 静态前端。

启动：python3 -m openalpha.web.server --port 8765
所有接口复用 OpenAlpha 既有引擎，不在 Web 层重新实现任何金融计算。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .. import (
    __version__,
    backtest,
    broker,
    database,
    journal,
    market_data,
    monitor,
    orchestration,
    pool,
    portfolio_risk,
    screener,
    trading,
)
from ..agent import ResearchAgent, create_default_registry
from ..database import LocalDatabase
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
        db: LocalDatabase | None = None,
        db_path: str | Path | None = None,
        local_data_root: str | Path | None = None,
    ) -> None:
        self.root = Path(root or Path.cwd()).resolve()
        if db is not None:
            self.db = db
        elif db_path is not None:
            self.db = LocalDatabase(db_path)
        else:
            self.db: LocalDatabase | None = None
        self.health = HealthTracker()
        self.quote_provider = quote_provider or EastmoneyQuoteProvider()
        self.kline_provider = kline_provider or EastmoneyKlineProvider()
        # 本地行情库（parquet catalog）：offline 模式或显式开启时用于选股/监控的日 K
        self.local_data_root = local_data_root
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
        # 行情更新是长任务（抓数千只标的），放到后台线程并轮询进度
        self.market_job: dict[str, Any] = {"status": "idle"}
        self.market_lock = threading.Lock()

    # ---------- 行情更新任务 ----------
    def _market_job_snapshot(self) -> dict[str, Any]:
        with self.market_lock:
            return json.loads(json.dumps(self.market_job, ensure_ascii=False, default=str))

    def _market_update_status(self) -> dict[str, Any]:
        job = self._market_job_snapshot()
        job["enabled"] = self.db is not None
        return job

    def _market_update_start(self, payload: dict[str, Any]) -> dict[str, Any]:
        db = self._require_db()
        db_file = getattr(db, "path", None)
        if db_file is None:
            raise ValueError("数据库使用内存模式，无法在后台更新；请先落盘到 .openalpha/openalpha.db")
        with self.market_lock:
            if self.market_job.get("status") == "running":
                return {
                    "started": False,
                    "job": json.loads(json.dumps(self.market_job, ensure_ascii=False, default=str)),
                    "hint": "上一次行情更新仍在运行",
                }
            days = int(payload.get("days") or market_data.DEFAULT_DAYS)
            workers = int(payload.get("workers") or market_data.DEFAULT_WORKERS)
            window_days = int(payload.get("window_days") or market_data.DEFAULT_WINDOW_DAYS)
            source = str(payload.get("source") or market_data.DEFAULT_SOURCE).strip().lower()
            if source not in market_data.SOURCES:
                raise ValueError(
                    f"未知行情源 {source!r}；可选：{', '.join(sorted(market_data.SOURCES))}"
                )
            self.market_job = {
                "status": "running",
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "progress": {"done": 0, "total": 0, "ok": 0, "failed": 0},
                "params": {
                    "days": days,
                    "workers": workers,
                    "window_days": window_days,
                    "source": source,
                    "refresh": bool(payload.get("refresh")),
                    "full": bool(payload.get("full")),
                    "estimate_amount": bool(payload.get("estimate_amount")),
                },
                "report": None,
                "error": None,
            }

        def progress(done: int, total: int, ok: int, failed: int) -> None:
            with self.market_lock:
                self.market_job["progress"] = {
                    "done": done, "total": total, "ok": ok, "failed": failed,
                }

        def run() -> None:
            worker: LocalDatabase | None = None
            try:
                worker = LocalDatabase(str(db_file))
                report = market_data.sync_database(
                    worker,
                    self.local_data_root,
                    project_root=self.root,
                    days=days,
                    workers=workers,
                    refresh=bool(payload.get("refresh")),
                    source=source,
                    progress=progress,
                    estimate_amount=bool(payload.get("estimate_amount")),
                    full=bool(payload.get("full")),
                    window_days=window_days,
                )
                with self.market_lock:
                    self.market_job.update(
                        status="done",
                        finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        report=report,
                    )
                self.health.mark_used(
                    "local_database", detail=f"行情更新：新增 {report['database']['new_rows']} 行"
                )
            except Exception as exc:
                with self.market_lock:
                    self.market_job.update(
                        status="failed",
                        finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                self.health.record(
                    "local_database", ok=False, detail=f"行情更新失败：{exc}", kind="tool"
                )
            finally:
                if worker is not None:
                    worker.close()

        threading.Thread(target=run, name="openalpha-market-update", daemon=True).start()
        return {"started": True, "job": self._market_job_snapshot()}

    # ---------- 进阶分析 ----------
    def _journal(self, payload: dict[str, Any]) -> dict[str, Any]:
        ledgers = payload.get("ledgers") or payload.get("ledger")
        if isinstance(ledgers, str):
            ledgers = [ledgers]
        if not ledgers:
            base = Path(self.root) / ".openalpha"
            candidates = (
                "broker_audit.jsonl",
                "paper_orders.jsonl",
                "manual_orders.jsonl",
                "live_orders.jsonl",
                "trades_export.jsonl",
            )
            existing = [str(base / name) for name in candidates if (base / name).is_file()]
            ledgers = existing or [str(base / "broker_audit.jsonl")]
        quote_fn = None
        if payload.get("mark"):
            provider = self.quote_provider

            def quote_fn(symbol: str) -> dict[str, Any] | None:
                try:
                    items = provider.fetch(symbol)
                except Exception:  # noqa: BLE001 - 取价失败只记缺口
                    return None
                for item in items:
                    if getattr(item, "metric", "") == "last_price" and item.value not in (None, ""):
                        return {"price": item.value}
                return None

        return journal.review(
            ledgers=[str(item) for item in ledgers],
            records=payload.get("records"),
            db=self.db,
            quote_fn=quote_fn,
        )

    def _journal_rules(self, payload: dict[str, Any]) -> dict[str, Any]:
        book = self._journal({"mark": False})
        positions = book.get("positions") or []

        def threshold(key: str, default: float | None) -> float | None:
            value = payload.get(key, default)
            if value in (None, ""):
                return None
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} 必须是数字") from exc
            return number if number > 0 else None

        return {
            "schema_version": "openalpha.journal/v1",
            "rules": journal.rules_from_positions(
                positions,
                take_profit_pct=threshold("take_profit_pct", 8.0),
                stop_loss_pct=threshold("stop_loss_pct", 5.0),
                trailing_pct=threshold("trailing_pct", None),
                cooldown_minutes=int(payload.get("cooldown_minutes") or 30),
            ),
            "positions": positions,
            "gaps": book.get("gaps") or [],
            "disclaimer": journal.JOURNAL_DISCLAIMER,
        }

    def _journal_trade(self, payload: dict[str, Any]) -> dict[str, Any]:
        """补录/撤销一笔成交，然后重建账本返回给前端。"""
        base = Path(self.root) / ".openalpha"
        target = Path(str(payload["ledger"])) if payload.get("ledger") else base / journal.MANUAL_LEDGER_NAME
        result: dict[str, Any] = {"ledger": str(target)}
        if payload.get("undo"):
            removed = journal.undo_last_trade(target)
            if removed is None:
                raise ValueError(f"补录台账中没有可撤销的记录：{target}")
            result["removed"] = removed
        else:
            result["recorded"] = journal.record_trade(
                target,
                symbol=payload.get("symbol"),
                side=payload.get("side"),
                quantity=payload.get("quantity"),
                price=payload.get("price"),
                fee=payload.get("fee", 0),
                ts=payload.get("time") or None,
                note=payload.get("note") or None,
            )

        ledgers = payload.get("ledgers")
        if not ledgers and payload.get("ledger"):
            ledgers = [str(target)]
        book = self._journal({"mark": bool(payload.get("mark")), **({"ledgers": ledgers} if ledgers else {})})
        book.update(result)
        # 把刚补录/撤销的标的持仓顶到前面，便于前端高亮
        focus = (result.get("recorded") or result.get("removed") or {}).get("symbol")
        if focus:
            positions = book.get("positions") or []
            book["positions"] = sorted(positions, key=lambda item: item.get("symbol") != focus)
        return book

    def _backtest(self, payload: dict[str, Any]) -> dict[str, Any]:
        bars = payload.get("bars")
        pool_meta: dict[str, Any] | None = None
        if not isinstance(bars, dict) or not bars:
            raw = payload.get("symbols") or []
            if isinstance(raw, str):
                symbols = [part for part in raw.replace("，", ",").split(",") if part.strip()]
            elif isinstance(raw, list):
                symbols = [str(part).strip() for part in raw if str(part).strip()]
            else:
                raise ValueError("symbols 必须是字符串或数组")
            if not symbols and not payload.get("no_pool"):
                try:
                    default_symbols, pool_meta = pool.default_symbols(
                        str(payload.get("horizon") or "short"),
                        root=self.root,
                        path=payload.get("pool"),
                    )
                    symbols = default_symbols
                except (pool.PoolUnavailable, ValueError) as exc:
                    raise ValueError(f"股票池读取失败：{exc}") from exc
            if not symbols:
                raise ValueError("请提供 symbols、bars，或使用默认股票池")
            if len(symbols) > 20:
                raise ValueError("工作台回测最多 20 只标的，CLI 无此限制")
            bars = {}
            for symbol in symbols:
                series = self.kline_provider.fetch_series(symbol, limit=int(payload.get("limit") or 300))
                if not series:
                    raise ValueError(f"行情源没有 {symbol} 的日 K")
                bars[symbol] = series

        signals = payload.get("signals")
        if not isinstance(signals, dict):
            if str(payload.get("strategy") or "screener") != "screener":
                raise ValueError("外部策略必须提供 signals")
            horizon = str(payload.get("horizon") or "short")
            threshold = float(payload.get("threshold") or screener.PASS_SCORE)
            signals = {
                code: backtest.screener_signals(series, horizon, threshold)
                for code, series in bars.items()
            }
        config = {
            "initial_cash": float(payload.get("initial_cash") or 100000.0),
            "max_position_pct": float(payload.get("max_position_pct") or 20.0),
        }
        if payload.get("train_test"):
            result = backtest.run_train_test(
                bars,
                signals,
                config=config,
                train_ratio=float(payload.get("train_ratio") or 0.7),
                trials=int(payload.get("trials") or 1),
            )
        else:
            result = backtest.run_backtest(bars, signals, config).to_dict()
        if pool_meta:
            result["pool"] = pool_meta
        return result

    def _portfolio_risk(self, payload: dict[str, Any]) -> dict[str, Any]:
        positions = payload.get("positions")
        if not isinstance(positions, dict) or not positions:
            raise ValueError("positions 必须是以代码为键的对象")
        return portfolio_risk.portfolio_risk(
            positions,
            benchmark=payload.get("benchmark"),
            confidence=float(payload.get("confidence") or 0.95),
        )

    def _alert_plan(self, payload: dict[str, Any]) -> dict[str, Any]:
        alerts = payload.get("alerts")
        if not isinstance(alerts, list) or not alerts:
            raise ValueError("alerts 必须是非空数组")
        # 工作台强制纸面：即使调用方传 auto_submit，也不会触达真实券商
        guard = broker.TradeGuard(
            broker.PaperBroker(),
            {
                "account_equity": float(payload.get("account_equity") or 1_000_000.0),
                "dry_run": True,
            },
        )
        return orchestration.run_workflow(
            alerts,
            guard=guard,
            plans=payload.get("plans"),
            preview_orders=payload.get("orders"),
            auto_submit=bool(payload.get("auto_submit")),
            confirm=str(payload.get("confirm") or broker.CONFIRM_PHRASE),
            config={"acknowledge_auto_submit": bool(payload.get("acknowledge"))},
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

    # ---------- 本地数据库 ----------
    def _require_db(self) -> LocalDatabase:
        if self.db is None:
            raise ValueError(
                "本地数据库未启用：启动时去掉 --no-db，或在 WebApp 注入 db / db_path"
            )
        return self.db

    def _db_call(self, label: str, method: str, *args: Any, **kwargs: Any) -> Any:
        """把结构化结果镜像入库；失败只记健康看板，不阻断主流程。"""
        if self.db is None:
            return None
        try:
            result = getattr(self.db, method)(*args, **kwargs)
        except Exception as exc:
            self.health.record(
                "local_database",
                ok=False,
                detail=f"{label}：{type(exc).__name__}: {exc}",
                kind="tool",
            )
            return None
        self.health.mark_used("local_database", detail=label)
        return result

    def _db_status(self) -> dict[str, Any]:
        if self.db is None:
            return {
                "enabled": False,
                "hint": "本地数据库未启用：启动时去掉 --no-db，或注入 db / db_path",
                "disclaimer": database.DB_DISCLAIMER,
            }
        return {
            **self.db.stats(),
            "enabled": True,
            "table_labels": database.TABLE_LABELS,
        }

    def _db_tables(self) -> dict[str, Any]:
        return {
            "enabled": self.db is not None,
            "items": self.db.tables() if self.db else [],
            "disclaimer": database.DB_DISCLAIMER,
        }

    def _db_events(self, limit: int) -> dict[str, Any]:
        return {
            "enabled": self.db is not None,
            "items": self.db.recent_events(limit) if self.db else [],
            "disclaimer": database.DB_DISCLAIMER,
        }

    def _db_query(self, payload: dict[str, Any]) -> dict[str, Any]:
        db = self._require_db()
        result = db.query(
            str(payload.get("sql") or ""),
            payload.get("params"),
            limit=int(payload.get("limit") or 100),
        )
        self.health.mark_used("local_database", detail="只读 SQL 查询")
        return {**result, "enabled": True}

    def _db_import(self, payload: dict[str, Any]) -> dict[str, Any]:
        db = self._require_db()
        result = db.import_legacy(str(payload.get("root") or self.root))
        self.health.mark_used("local_database", detail="导入既有本地台账")
        return result

    def _db_export(self, payload: dict[str, Any]) -> dict[str, Any]:
        db = self._require_db()
        base = (self.root / ".openalpha").resolve()
        raw = payload.get("out")
        if raw is None or not str(raw).strip():
            target = base / "openalpha-export.json"
        else:
            candidate = Path(str(raw))
            resolved = (
                candidate.resolve()
                if candidate.is_absolute()
                else (base / candidate).resolve()
            )
            if resolved != base and base not in resolved.parents:
                raise ValueError("导出路径必须位于项目 .openalpha 目录内，禁止目录穿越")
            target = resolved
        result = db.export_json(target)
        self.health.mark_used("local_database", detail="导出全库 JSON")
        return result

    def _db_check(self) -> dict[str, Any]:
        db = self._require_db()
        return {**db.integrity_check(), "enabled": True, "disclaimer": database.DB_DISCLAIMER}

    def _db_snapshot_health(self) -> dict[str, Any]:
        db = self._require_db()
        count = db.record_health(self.health.snapshot())
        self.health.mark_used("local_database", detail="归档健康快照")
        return {
            "schema_version": "openalpha.database/health-snapshot-v1",
            "recorded": count,
            "disclaimer": database.DB_DISCLAIMER,
        }

    def _db_vacuum(self) -> dict[str, Any]:
        db = self._require_db()
        result = db.vacuum()
        self.health.mark_used("local_database", detail="整理数据库空间")
        return {**result, "enabled": True}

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
            if route == "/api/db/status" and method == "GET":
                return 200, self._db_status()
            if route == "/api/db/tables" and method == "GET":
                return 200, self._db_tables()
            if route == "/api/db/events" and method == "GET":
                return 200, self._db_events(int(self._query(merged_query, "limit", "30")))
            if route == "/api/db/query" and method == "POST":
                return 200, self._db_query(self._body(body))
            if route == "/api/db/import" and method == "POST":
                return 200, self._db_import(self._body(body))
            if route == "/api/db/export" and method == "POST":
                return 200, self._db_export(self._body(body))
            if route == "/api/db/check" and method in ("GET", "POST"):
                return 200, self._db_check()
            if route == "/api/db/snapshot-health" and method == "POST":
                return 200, self._db_snapshot_health()
            if route == "/api/db/vacuum" and method == "POST":
                return 200, self._db_vacuum()
            if route == "/api/db/update-kline" and method == "POST":
                return 202, self._market_update_start(self._body(body))
            if route == "/api/db/update-kline" and method == "GET":
                return 200, self._market_update_status()
            if route == "/api/backtest" and method == "POST":
                return 200, self._backtest(self._body(body))
            if route == "/api/journal" and method in ("GET", "POST"):
                payload = self._body(body) if method == "POST" else {}
                if method == "GET" and self._query(merged_query, "mark", "") == "1":
                    payload["mark"] = True
                return 200, self._journal(payload)
            if route == "/api/journal/rules" and method == "POST":
                return 200, self._journal_rules(self._body(body))
            if route == "/api/journal/trades" and method == "POST":
                return 200, self._journal_trade(self._body(body))
            if route == "/api/portfolio-risk" and method == "POST":
                return 200, self._portfolio_risk(self._body(body))
            if route == "/api/alert-plan" and method == "POST":
                return 200, self._alert_plan(self._body(body))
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
                self._db_call("归档组合", "save_portfolio", portfolio)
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
        capabilities = [
            "带证据链的研究报告",
            "七个内置分析技能（含三周期选股）",
            "超短线 / 短线 / 中长线三周期选股引擎",
            "量化指标与技术指标",
            "资深交易员规则（计划/仓位/止损/体检/压力/监控/复盘）",
            "常驻监控告警（14 类规则 + 冷却去重 + 台账）",
            "真实行情价与证据链（第三方 · secondary）",
            "券商下单适配与风控闸门（默认纸面预演）",
            "实时行情与本地组合",
            "基本面与资金流 provider（东方财富 F10 / 个股资金流）",
            "事件驱动回测（T+1 / 整手 / 成本 / 样本外验证）",
            "组合风险模型（相关性 / VaR / CVaR / Beta / 风险贡献）",
            "告警到计划编排（草案 + 预演，默认不自动下单）",
            "数据源健康看板",
            "反馈 issue 闭环",
        ]
        db_summary: dict[str, Any] = {"enabled": False}
        if self.db is not None:
            capabilities.append("本地 SQLite 数据库（统一归档 / 只读 SQL 查询 / 导出）")
            try:
                stats = self.db.stats()
                db_summary = {
                    "enabled": True,
                    "path": stats["path"],
                    "total_rows": stats["total_rows"],
                    "table_count": stats["table_count"],
                    "db_schema_version": stats["db_schema_version"],
                    "integrity": stats["integrity"]["ok"],
                }
            except Exception as exc:  # 数据库异常不影响总览可用性
                db_summary = {"enabled": True, "error": f"{type(exc).__name__}: {exc}"}
        return {
            "schema_version": "openalpha.workbench/v1",
            "version": __version__,
            "capabilities": capabilities,
            "counts": {
                "skills": len(self._skill_names()),
                "horizons": len(screener.HORIZONS),
                "feedback": len(self.feedback_store.list()),
                "portfolios": len(self.portfolio_store.list()),
                "alerts": len(self.alert_store.list()),
                "db_rows": db_summary.get("total_rows"),
                "db_tables": db_summary.get("table_count"),
            },
            "database": db_summary,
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
        self._db_call("归档研究报告", "save_report", report)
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
        symbols_payload = payload.get("symbols")
        pool_meta: dict[str, Any] | None = None
        if not symbols_payload and not payload.get("no_pool"):
            try:
                default_symbols, pool_meta = pool.default_symbols(
                    horizon, root=self.root, path=payload.get("pool")
                )
                symbols_payload = default_symbols
            except (pool.PoolUnavailable, ValueError) as exc:
                raise ValueError(f"股票池读取失败：{exc}") from exc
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

        source = str(payload.get("source") or "eastmoney").strip().lower()
        if source not in {"eastmoney", "local"}:
            raise ValueError("source 只能是 eastmoney 或 local")
        as_of = payload.get("as_of")
        if as_of is not None and not str(as_of).strip():
            as_of = None

        started = time.perf_counter()
        if source == "local":
            from ..providers.local import LocalKlineProvider

            provider = LocalKlineProvider(self.local_data_root)
            candidates, gaps, sources = screener.collect(
                symbols_payload,
                kline_provider=provider,
                quote_provider=None,  # 离线库只有日 K，不混实时快照
                kline_limit=kline_limit,
                fundamentals=fundamentals,
                as_of=str(as_of) if as_of else None,
            )
        else:
            candidates, gaps, sources = screener.collect(
                symbols_payload,
                kline_provider=self.kline_provider,
                quote_provider=self.quote_provider if use_quote else None,
                kline_limit=kline_limit,
                fundamentals=fundamentals,
                as_of=str(as_of) if as_of else None,
            )
        outcome = screener.run_screen(
            horizon, candidates, top_n=limit, data_sources=sources
        )
        outcome.gaps = gaps + outcome.gaps
        self._db_call("归档选股结果", "save_screener_run", outcome)
        for candidate in candidates:
            self._db_call(
                "归档选股日 K", "save_kline",
                candidate["symbol"], candidate["bars"],
                source=candidate["source"], quality=candidate["quality"],
                as_of=candidate["as_of"],
            )
            quote = candidate.get("quote")
            if isinstance(quote, dict):
                observations = [
                    {
                        "metric": "last_price",
                        "value": quote.get("price"),
                        "unit": "CNY",
                        "source": quote.get("source"),
                        "as_of": quote.get("as_of"),
                        "quality": quote.get("quality"),
                        "statement": f"{candidate['symbol']} 最新价（选股快照）",
                    }
                ]
                if quote.get("change_percent") is not None:
                    observations.append(
                        {
                            "metric": "change_percent",
                            "value": quote.get("change_percent"),
                            "source": quote.get("source"),
                            "as_of": quote.get("as_of"),
                            "quality": quote.get("quality"),
                            "statement": f"{candidate['symbol']} 涨跌幅（选股快照）",
                        }
                    )
                self._db_call(
                    "归档选股快照", "save_quote", candidate["symbol"], observations,
                    source=quote.get("source"),
                )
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
        result = outcome.to_dict()
        if pool_meta:
            result["pool"] = pool_meta
        return result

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
        self._db_call("归档监控配置", "save_config", "monitor_rules", data)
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
        self._db_call("归档监控告警", "save_alerts", result["alerts"])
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
        self._db_call("归档风控预演", "record_event", "broker_preview", result, source="openalpha.web")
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
        self._db_call(
            "归档下单结果", "save_order_event",
            {
                "event": "submit",
                "approved": result["decision"]["approved"],
                "order": result["decision"]["order"],
                "result": result["result"],
                "live_price": result.get("live_price"),
            },
            source="openalpha.web",
        )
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
        self._db_call("归档行情快照", "save_quote", ticker, items)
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
            self._db_call("归档组合持仓", "save_portfolio", portfolio)
            return 200, {"item": portfolio.to_dict()}
        if method == "DELETE" and len(tail) == 2 and tail[0] == "holdings":
            portfolio = self.portfolio_store.remove_holding(portfolio_id, tail[1])
            self._db_call("同步组合持仓", "save_portfolio", portfolio)
            return 200, {"item": portfolio.to_dict()}
        if method == "DELETE" and not tail:
            deleted = self.portfolio_store.delete(portfolio_id)
            if deleted:
                self._db_call("删除组合归档", "delete_portfolio", portfolio_id)
            return 200, {"deleted": deleted}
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
        self._db_call("归档反馈", "save_feedback", item)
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
            updated = self.feedback_store.get(feedback_id)
            if updated is not None:
                self._db_call("同步反馈状态", "save_feedback", updated)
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
    parser.add_argument(
        "--no-db",
        action="store_true",
        help="禁用本地 SQLite 数据库（默认在 <root>/.openalpha/openalpha.db 启用）",
    )
    parser.add_argument(
        "--local-data",
        nargs="?",
        const="__default__",
        help="启用本机 quant parquet 行情库（可省略路径，默认自动探测），供选股/监控离线取日 K",
    )
    args = parser.parse_args(argv)

    db_path = None
    if not args.no_db:
        db_path = str(Path(args.root).resolve() / ".openalpha" / "openalpha.db")
    app = WebApp(
        root=args.root,
        allow_paper_submit=args.allow_paper_submit,
        use_live_price=args.live_price,
        db_path=db_path,
        local_data_root=None if args.local_data in (None, "__default__") else args.local_data,
    )
    handler = type("BoundWorkbenchHandler", (WorkbenchHandler,), {"app": app})
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"OpenAlpha 工作台已启动：http://{args.host}:{args.port}")
    print(f"本地数据库：{db_path or '已禁用（--no-db）'}")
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
