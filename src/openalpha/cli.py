"""命令行入口：研究、反馈记录、issue 导出。"""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path
from typing import Sequence

from .agent import ResearchAgent, create_default_registry
from .analysis import render_json, render_markdown
from .calendar import CNTradingCalendar
from .feedback import Feedback, FeedbackStore, render_issue, sync_issue
from .feedback.schema import KINDS
from .fiscal import FiscalCalendar
from .providers import CNInfoAnnouncementProvider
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
        help="内置技能（默认 none）：all / none / 逗号分隔的技能名（valuation,financial_statement,debate,backtest_overfit,quantitative,trader_playbook）",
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

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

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
