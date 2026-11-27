"""命令行入口：研究、反馈记录、issue 导出、监控告警与受控下单。"""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Sequence

from . import broker, monitor, screener
from .agent import ResearchAgent, create_default_registry
from .analysis import render_json, render_markdown
from .calendar import CNTradingCalendar
from .feedback import Feedback, FeedbackStore, render_issue, sync_issue
from .feedback.schema import KINDS
from .fiscal import FiscalCalendar
from .providers import (
    CNInfoAnnouncementProvider,
    EastmoneyKlineProvider,
    EastmoneyQuoteProvider,
)
from .skills import builtin_skills, register_builtin_skills


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="openalpha", description="开源协作投研 Agent")
    sub = parser.add_subparsers(dest="command", required=True)

    research = sub.add_parser("research", help="生成一份带来源和缺口的投研报告")
    research.add_argument("question", help="研究问题")
    research.add_argument(
        "--numbers",
        help="JSON 字典，如 '{\"pe\":{\"price\":10,\"eps\":0.5}}'；量化用 quant 段并配合 --skills quantitative",
    )
    research.add_argument(
        "--as-of",
        help="数据时点：YYYY-MM-DD / YYYY-MM / YYYYQn / YYYYHn / YYYY 或 A~B 区间",
    )
    research.add_argument(
        "--fiscal-year-end", help="财年结束日 MM-DD，默认 12-31（自然财年）"
    )
    research.add_argument(
        "--holidays", help="逗号分隔的休市日 YYYY-MM-DD，用于交易日校验"
    )
    research.add_argument(
        "--strict-as-of", action="store_true", help="时点格式非法时直接报错退出"
    )
    research.add_argument("--ticker", help="标的代码，如 600519 / 00700.HK / AAPL")
    research.add_argument(
        "--note-keywords", nargs="*", help="检索本地笔记的关键词"
    )
    research.add_argument("--notes-root", default="data/notes")
    research.add_argument("--provider", choices=["cninfo"], help="接入真实数据源")
    research.add_argument(
        "--report-type",
        choices=["annual", "semiannual", "quarterly"],
        help="仅取指定类型的定期报告（需配合 --provider cninfo）",
    )
    research.add_argument("--page-size", type=int, default=10, help="公告返回条数")
    research.add_argument("--json", action="store_true", help="输出机器可读 provenance JSON")
    research.add_argument("--load-skills", action="store_true", help="加载 entry point 技能")
    research.add_argument(
        "--skills",
        default="none",
        help="内置技能（默认 none）：all / none / 逗号分隔的技能名（valuation,financial_statement,debate,backtest_overfit,quantitative,trader_playbook,stock_screener）",
    )

    add = sub.add_parser("feedback-add", help="记录一条社区反馈")
    add.add_argument("--kind", choices=KINDS, required=True)
    add.add_argument("--content", required=True)
    add.add_argument("--target", default="")
    add.add_argument("--reporter", default="anonymous")
    add.add_argument("--store", help="反馈台账路径（JSONL）")

    listing = sub.add_parser("feedback-list", help="列出社区反馈")
    listing.add_argument("--store", help="反馈台账路径（JSONL）")

    issue = sub.add_parser("issue-body", help="将反馈导出为 GitHub issue 正文")
    issue.add_argument("feedback_id")
    issue.add_argument("--store", help="反馈台账路径（JSONL）")

    sync = sub.add_parser("feedback-sync", help="把 GitHub issue 同步进反馈台账")
    sync.add_argument("--issue-json", required=True, help="GitHub issue 对象 JSON 文件")
    sync.add_argument(
        "--event", default="opened", help="触发事件：opened / edited / labeled / ..."
    )
    sync.add_argument("--store", help="反馈台账路径（JSONL）")

    watch = sub.add_parser("monitor", help="按规则扫描行情/公告并写入告警台账")
    source = watch.add_mutually_exclusive_group(required=True)
    source.add_argument("--config", help="监控规则配置文件（JSON）")
    source.add_argument("--rules", help="监控规则配置 JSON 字符串")
    watch.add_argument("--once", action="store_true", help="只扫描一次（默认）")
    watch.add_argument("--loop", action="store_true", help="常驻循环扫描")
    watch.add_argument("--interval", type=int, help="循环间隔秒数，默认取配置中的 scan_interval_seconds")
    watch.add_argument("--max-scans", type=int, help="循环最多扫描次数（便于测试）")
    watch.add_argument("--alert-store", help="告警台账路径（JSONL）")
    watch.add_argument("--seen-store", help="公告基线路径（JSON）")
    watch.add_argument(
        "--quote-provider",
        choices=["eastmoney"],
        default="eastmoney",
        help="实时行情源，默认接入东方财富公开行情（真实数据，secondary）",
    )
    watch.add_argument(
        "--kline-provider",
        choices=["eastmoney"],
        default="eastmoney",
        help="日 K 源，默认接入东方财富公开日 K（真实数据，secondary）",
    )

    alerts = sub.add_parser("alert-list", help="查看告警台账")
    alerts.add_argument("--limit", type=int, default=50)
    alerts.add_argument("--alert-store", help="告警台账路径（JSONL）")

    order = sub.add_parser("broker", help="下单风控预演与受控提交（默认纸面）")
    order.add_argument("--order", required=True, help="订单 JSON：symbol/side/quantity/price/...")
    order.add_argument("--plan-id", help="交易计划 ID")
    order.add_argument("--plan", help="交易计划配置 JSON，未登记时自动登记")
    order.add_argument("--config", help="风控配置 JSON：account_equity/risk_pct/...")
    order.add_argument("--broker", choices=["paper", "manual"], default="paper")
    order.add_argument("--submit", action="store_true", help="真正提交；默认只预演")
    order.add_argument("--confirm", help=f"提交确认短语，默认 {broker.CONFIRM_PHRASE}")
    order.add_argument("--fill-price", type=float, help="纸面成交价；不提供则用限价")
    order.add_argument("--no-dry-run", action="store_true", help="关闭预演（仍需显式确认）")
    order.add_argument("--ledger", help="订单台账路径（JSONL）")
    order.add_argument("--audit", help="风控审计路径（JSONL）")
    order.add_argument(
        "--live-price",
        action="store_true",
        help="接入真实行情源：用最新价校验限价偏离，订单未给价时按真实最新价自动定价",
    )

    log = sub.add_parser("broker-log", help="查看订单与风控审计")
    log.add_argument("--audit", help="风控审计路径（JSONL）")

    screen = sub.add_parser(
        "screen",
        help="三周期选股：接真实日 K / 快照做规则化排序（不内置股票池）",
    )
    screen.add_argument(
        "--symbols", required=True,
        help="候选 A 股代码，逗号分隔字符串或 JSON 数组，如 600519,000858",
    )
    screen.add_argument(
        "--horizon", choices=list(screener.HORIZON_ORDER), default="short",
        help="持仓周期：ultra_short 超短线 / short 短线 / medium_long 中长线",
    )
    screen.add_argument("--limit", type=int, default=5, help="输出前 N 名，默认 5")
    screen.add_argument(
        "--kline-limit", type=int, default=250,
        help="每只标的取多少根日 K（10–500），默认 250",
    )
    screen.add_argument(
        "--no-quote", action="store_true", help="不取实时快照，仅用日 K 计算因子",
    )
    screen.add_argument(
        "--fundamentals",
        help="基本面 JSON 文件：以代码为键，每项需带 value/source/as_of/quality",
    )
    screen.add_argument(
        "--json", action="store_true", help="输出完整结果与证据链 JSON（默认输出摘要）",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "screen":
        try:
            raw_symbols: Any = args.symbols
            if str(raw_symbols).strip().startswith("["):
                raw_symbols = json.loads(raw_symbols)
            fundamentals = None
            if args.fundamentals:
                fundamentals = json.loads(
                    Path(args.fundamentals).read_text(encoding="utf-8")
                )
                if not isinstance(fundamentals, dict):
                    raise ValueError("--fundamentals 文件内容必须是以代码为键的对象")
            candidates, gaps, sources = screener.collect(
                raw_symbols,
                kline_provider=EastmoneyKlineProvider(),
                quote_provider=None if args.no_quote else EastmoneyQuoteProvider(),
                kline_limit=args.kline_limit,
                fundamentals=fundamentals,
            )
            outcome = screener.run_screen(
                args.horizon, candidates, top_n=args.limit, data_sources=sources
            )
            outcome.gaps = gaps + outcome.gaps
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            print(f"输入错误：{exc}")
            return 2
        if args.json:
            print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
            return 0
        spec = screener.HORIZONS[args.horizon]
        print(f"OpenAlpha 三周期选股 · {spec['label']}（{spec['holding_period']}）")
        print(
            f"候选 {outcome.universe_size} 只 / 有效评分 {outcome.scored_count} 只 / "
            f"入选观察 {outcome.selected_count} 只（前 {outcome.top_n} 名且 ≥ {screener.PASS_SCORE:g} 分）"
            f" · 数据时点 {outcome.as_of or '缺失'}"
        )
        print("下表展示全部有效评分标的，★ 为入选观察；未标星者仅为规则排序参考。")
        for item in outcome.data_sources:
            print(
                f"数据源：{item['name']}（{item['quality']}）· {item['source']} · {item['used_for']}"
            )
        status_label = {"pass": "入选观察", "watch": "观察", "insufficient_data": "数据不足"}
        for item in outcome.candidates:
            if item.score is None:
                detail = item.gaps[0] if item.gaps else "无有效因子"
                print(f"  --  {item.symbol}  数据不足：{detail}")
                continue
            print(
                f"  {item.rank:>2}. {item.symbol}  {item.score:.2f} 分  "
                f"{status_label[item.status]}  置信度 {item.confidence}"
                + ("  ★" if item.selected else "")
            )
            for reason in item.reasons[:2]:
                print(f"      · {reason}")
        if outcome.gaps:
            print(f"数据缺口（{len(outcome.gaps)} 项，前 5 条）：")
            for gap in outcome.gaps[:5]:
                print(f"  - {gap}")
        print("风险提示：仅为规则化排序，不构成投资建议；完整免责声明见 --json 输出。")
        return 0

    if args.command == "research":
        try:
            provider = (
                CNInfoAnnouncementProvider(
                    report_type=args.report_type, page_size=args.page_size
                )
                if args.provider == "cninfo"
                else None
            )
            if args.provider == "cninfo" and not args.ticker:
                print("输入错误：--provider cninfo 需要同时指定 --ticker")
                return 2
        except ValueError as exc:
            print(f"输入错误：{exc}")
            return 2
        try:
            fiscal_calendar = None
            if args.fiscal_year_end:
                match = re.fullmatch(r"(\d{1,2})-(\d{1,2})", args.fiscal_year_end)
                if not match:
                    raise ValueError("--fiscal-year-end 格式应为 MM-DD，如 03-31")
                fiscal_calendar = FiscalCalendar(
                    year_end_month=int(match.group(1)),
                    year_end_day=int(match.group(2)),
                )
            trading_calendar = None
            if args.holidays:
                holidays = frozenset(
                    date.fromisoformat(token.strip())
                    for token in args.holidays.split(",")
                    if token.strip()
                )
                trading_calendar = CNTradingCalendar(holidays=holidays)
        except ValueError as exc:
            print(f"输入错误：{exc}")
            return 2

        registry = create_default_registry(provider=provider, notes_root=args.notes_root)
        selection = args.skills.strip()
        if selection == "all":
            wanted: set[str] | None = None
        elif selection == "none":
            wanted = set()
        else:
            wanted = {name.strip() for name in selection.split(",") if name.strip()}
            available = {skill.name for skill in builtin_skills()}
            unknown = wanted - available
            if unknown:
                print(
                    f"输入错误：未知技能 {', '.join(sorted(unknown))}；"
                    f"可选：{', '.join(sorted(available))}"
                )
                return 2
        register_builtin_skills(registry, wanted)
        if args.load_skills:
            failures = registry.load_entry_point_skills()
            for failure in failures:
                print(f"技能加载失败：{failure}")
        try:
            numbers = json.loads(args.numbers) if args.numbers else None
            report = ResearchAgent(registry).run(
                args.question,
                numbers=numbers,
                as_of=args.as_of,
                ticker=args.ticker,
                note_keywords=args.note_keywords,
                trading_calendar=trading_calendar,
                fiscal_calendar=fiscal_calendar,
                strict_as_of=args.strict_as_of,
            )
        except (json.JSONDecodeError, ValueError) as exc:
            print(f"输入错误：{exc}")
            return 2
        print(render_json(report) if args.json else render_markdown(report))
        return 0

    if args.command == "monitor":
        try:
            payload = (
                json.loads(Path(args.config).read_text(encoding="utf-8"))
                if args.config
                else json.loads(args.rules)
            )
            rules, interval = monitor.rules_from_dict(payload)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(f"输入错误：{exc}")
            return 2
        engine = monitor.MonitorEngine(
            rules,
            quote_provider=EastmoneyQuoteProvider(),
            kline_provider=EastmoneyKlineProvider(),
            store=monitor.AlertStore(args.alert_store),
            seen_store=monitor.SeenStore(args.seen_store),
        )
        if args.loop:
            if args.max_scans is not None and args.max_scans < 1:
                print("输入错误：--max-scans 必须大于 0")
                return 2
            results = monitor.run_forever(
                engine, args.interval or interval, max_scans=args.max_scans
            )
        else:
            results = [engine.scan_once()]
        for result in results:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "alert-list":
        items = monitor.AlertStore(args.alert_store).list(args.limit)
        if not items:
            print("暂无告警")
        for item in items:
            print(
                f"{item['triggered_at']}\t{item['level']}\t{item['symbol']}\t"
                f"{item['kind']}\t{item.get('message', '')[:80]}"
            )
        return 0

    if args.command == "broker":
        try:
            payload = json.loads(args.order)
            if not isinstance(payload, dict):
                raise ValueError("--order 必须是 JSON 对象")
            if args.plan_id:
                payload["plan_id"] = args.plan_id
            config = json.loads(args.config) if args.config else {}
            if not isinstance(config, dict):
                raise ValueError("--config 必须是 JSON 对象")
            quote_provider = EastmoneyQuoteProvider() if args.live_price else None
            live = None
            if quote_provider is not None:
                live = broker.resolve_live_price(
                    quote_provider, str(payload.get("symbol") or "")
                )
                if (
                    payload.get("order_type", "limit") == "limit"
                    and payload.get("price") is None
                ):
                    payload["price"] = live.price
            order = broker.OrderRequest(**payload)
            impl = (
                broker.PaperBroker(args.ledger)
                if args.broker == "paper"
                else broker.ManualBroker(args.ledger)
            )
            guard = broker.TradeGuard(
                impl,
                {**config, "use_live_price": live is not None},
                audit=args.audit,
                price_provider=quote_provider,
            )
            guard.dry_run = not args.no_dry_run
            if args.plan:
                guard.register_plan(str(payload.get("plan_id") or ""), json.loads(args.plan))
            if args.submit:
                result = guard.submit(
                    order,
                    confirm=args.confirm or broker.CONFIRM_PHRASE,
                    fill_price=args.fill_price,
                    live_price=live,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(json.dumps(guard.preview(order, live_price=live).to_dict(), ensure_ascii=False, indent=2))
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            print(f"输入错误：{exc}")
            return 2
        return 0

    if args.command == "broker-log":
        items = broker.TradeGuard(broker.PaperBroker(), audit=args.audit).audit_log()
        if not items:
            print("暂无下单审计记录")
        for item in items:
            status = (item.get("result") or {}).get("status", "")
            print(
                f"{item.get('event')}\tapproved={item.get('approved')}\t"
                f"{status}\t{';'.join(item.get('blocks') or [])[:80]}"
            )
        return 0

    store = FeedbackStore(args.store)
    if args.command == "feedback-add":
        item = Feedback.create(
            kind=args.kind,
            content=args.content,
            target=args.target,
            reporter=args.reporter,
        )
        store.add(item)
        print(f"已记录反馈 {item.id}")
        return 0

    if args.command == "feedback-list":
        items = store.list()
        if not items:
            print("暂无反馈")
        for item in items:
            print(f"{item.id}\t{item.status}\t{item.kind}\t{item.content[:60]}")
        return 0

    if args.command == "issue-body":
        item = store.get(args.feedback_id)
        if item is None:
            print(f"未找到反馈 {args.feedback_id}")
            return 1
        print(render_issue(item))
        return 0

    if args.command == "feedback-sync":
        try:
            payload = json.loads(Path(args.issue_json).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"输入错误：无法读取 issue JSON：{exc}")
            return 2
        result = sync_issue(store, payload, args.event)
        print(f"{result.action}: {result.detail}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
