"""本地 Web 工作台：标准库 HTTP 服务 + JSON API + 静态前端。

启动：python3 -m openalpha.web.server --port 8765
所有接口复用 OpenAlpha 既有引擎，不在 Web 层重新实现任何金融计算。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .. import __version__, trading
from ..agent import ResearchAgent, create_default_registry
from ..feedback import Feedback, FeedbackStore, render_issue, sync_issue
from ..health import HealthTracker
from ..models import DISCLAIMER
from ..portfolio import PortfolioStore
from ..providers import CNInfoAnnouncementProvider, DataUnavailable, EastmoneyQuoteProvider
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
        feedback_store: FeedbackStore | None = None,
        portfolio_store: PortfolioStore | None = None,
    ) -> None:
        self.root = Path(root or Path.cwd()).resolve()
        self.health = HealthTracker()
        self.quote_provider = quote_provider or EastmoneyQuoteProvider()
        self.feedback_store = feedback_store or FeedbackStore()
        self.portfolio_store = portfolio_store or PortfolioStore()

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
            if route == "/api/trading/capabilities" and method == "GET":
                return 200, {
                    "items": [
                        {"name": name, "description": self._trading_label(name)}
                        for name in sorted(trading.CAPABILITIES)
                    ]
                }
            if route == "/api/trading/run" and method == "POST":
                return 200, self._trading(self._body(body))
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
                "五个内置分析技能",
                "量化指标与技术指标",
                "资深交易员规则（计划/仓位/止损/体检/压力/监控/复盘）",
                "实时行情与本地组合",
                "数据源健康看板",
                "反馈 issue 闭环",
            ],
            "counts": {
                "skills": len(self._skill_names()),
                "feedback": len(self.feedback_store.list()),
                "portfolios": len(self.portfolio_store.list()),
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
    args = parser.parse_args(argv)

    app = WebApp(root=args.root)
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
