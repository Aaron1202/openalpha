"""命令行入口：研究、反馈记录、issue 导出、监控告警与受控下单。"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any, Sequence

from . import broker, database, journal, monitor, pool, screener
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
    LocalKlineProvider,
    local_data_dir,
    normalize_local_code,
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
        choices=["eastmoney", "local"],
        default="eastmoney",
        help="日 K 源：eastmoney 东方财富公开日 K / local 本机 parquet 行情库（secondary）",
    )
    watch.add_argument("--data-root", help="本地行情库根目录（--kline-provider local 时生效）")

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

    ledger_help = "成交台账 JSONL，可重复；默认 .openalpha/broker_audit.jsonl"
    jr = sub.add_parser("journal", help="本地交易账本：持仓、已平仓交易与已实现盈亏")
    jr.add_argument("--ledger", action="append", help=ledger_help)
    jr.add_argument("--db", help="从 SQLite order_events 补充成交")
    jr.add_argument("--live-price", action="store_true", help="接东方财富最新价计算浮动盈亏")
    jr.add_argument("--json", action="store_true", help="输出完整 JSON")

    rv = sub.add_parser("review", help="交易复盘：胜率、盈亏比、期望、连续亏损与处置效应")
    rv.add_argument("--ledger", action="append", help=ledger_help)
    rv.add_argument("--db", help="从 SQLite order_events 补充成交")
    rv.add_argument("--live-price", action="store_true", help="附带浮动盈亏")
    rv.add_argument("--json", action="store_true", help="输出完整 JSON")

    ja = sub.add_parser("journal-add", help="补录一笔成交并更新持仓（写入本地补录台账，不动券商原台账）")
    ja.add_argument("--symbol", help="证券代码，如 600519 或 sh600519")
    ja.add_argument("--side", choices=["buy", "sell"], help="方向：buy 买入 / sell 卖出")
    ja.add_argument("--quantity", type=float, help="成交数量（股）")
    ja.add_argument("--price", type=float, help="成交价")
    ja.add_argument("--fee", type=float, default=0.0, help="费用合计（佣金+印花税+过户费等），默认 0")
    ja.add_argument("--time", help="成交时间 ISO8601，默认当前时间")
    ja.add_argument("--note", help="备注")
    ja.add_argument(
        "--ledger",
        help=f"补录台账路径，默认 .openalpha/{journal.MANUAL_LEDGER_NAME}",
    )
    ja.add_argument("--undo", action="store_true", help="撤销最近一笔本入口补录，不新增")
    ja.add_argument("--json", action="store_true", help="输出完整 JSON")

    wt = sub.add_parser("watch", help="从当前持仓生成止盈/止损/追踪止盈监控规则草案")
    wt.add_argument("--ledger", action="append", help=ledger_help)
    wt.add_argument("--db", help="从 SQLite order_events 补充成交")
    wt.add_argument("--take-profit", type=float, default=8.0, help="止盈阈值 %%，0 表示不生成，默认 8")
    wt.add_argument("--stop-loss", type=float, default=5.0, help="止损阈值 %%，0 表示不生成，默认 5")
    wt.add_argument("--trailing", type=float, help="追踪止盈回撤 %%，默认不生成")
    wt.add_argument("--cooldown", type=int, default=30, help="同规则冷却分钟，默认 30")
    wt.add_argument("--out", help="规则配置写到该 JSON（可直接给 monitor --config）")
    wt.add_argument("--json", action="store_true", help="输出完整 JSON")

    screen = sub.add_parser(
        "screen",
        help="三周期选股：接真实日 K / 快照做规则化排序（不内置股票池）",
    )
    screen.add_argument(
        "--symbols",
        help="候选 A 股代码，逗号分隔字符串或 JSON 数组；缺省时从 out/pool 股票池读取",
    )
    screen.add_argument("--pool", help="显式指定股票池 JSON 路径（默认按 --horizon 选最新池）")
    screen.add_argument("--no-pool", action="store_true", help="禁用股票池默认，必须提供 --symbols")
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
        "--source", choices=["eastmoney", "local"], default="eastmoney",
        help="日 K 数据源：eastmoney 东方财富公开接口 / local 本机 parquet 行情库（离线）",
    )
    screen.add_argument(
        "--data-root", help="本地行情库根目录，默认 $OPENALPHA_LOCAL_DATA 或 ~/.openclaw/workspace/quant/data",
    )
    screen.add_argument(
        "--as-of", help="时点截断：只用该日期及之前的日 K（YYYY-MM-DD），避免未来函数",
    )
    screen.add_argument(
        "--fundamentals",
        help="基本面 JSON 文件：以代码为键，每项需带 value/source/as_of/quality",
    )
    screen.add_argument(
        "--json", action="store_true", help="输出完整结果与证据链 JSON（默认输出摘要）",
    )

    data = sub.add_parser("data", help="本地行情库：体检 / 建 catalog 索引")
    data.add_argument("--data-root", help="本地行情库根目录，默认 $OPENALPHA_LOCAL_DATA 或 ~/.openclaw/workspace/quant/data")
    data.add_argument("--build", action="store_true", help="重建 catalog 索引（合并去重，供选股/监控快速取数）")
    data.add_argument("--catalog", help="catalog 路径，默认 .openalpha/local_catalog.parquet")
    data.add_argument("--probe", help="试读指定代码，如 600519")
    data.add_argument("--json", action="store_true", help="输出 JSON")

    # 行情更新：腾讯前复权日 K -> 本机 parquet -> catalog -> SQLite
    update = sub.add_parser(
        "market-update",
        help="更新行情数据：拉最新日 K、重建 catalog 并增量入库",
    )
    update.add_argument("--data-root", help="本地行情库根目录，默认 OPENALPHA_LOCAL_DATA 或 ~/.openclaw/workspace/quant/data")
    update.add_argument("--root", default=str(Path.cwd()), help="项目根目录（catalog 位置），默认当前目录")
    update.add_argument("--db", help="数据库路径，默认 .openalpha/openalpha.db")
    update.add_argument("--days", type=int, default=500, help="每只标的抓取的交易日数，默认 500")
    update.add_argument("--workers", type=int, default=8, help="并发抓取线程数，默认 8")
    update.add_argument(
        "--source",
        choices=["eastmoney", "tencent"],
        default="eastmoney",
        help="行情源：eastmoney（默认，含真实成交额）/ tencent（备用，无成交额）",
    )
    update.add_argument("--refresh", action="store_true", help="忽略现有 live 文件，按 --days 整段重写")
    update.add_argument(
        "--estimate-amount",
        action="store_true",
        help="用 量(手)×100×均价 估算成交额；默认留空并写入缺口（不编造）",
    )
    update.add_argument("--no-db", action="store_true", help="只更新 parquet 与 catalog，不写数据库")
    update.add_argument("--full", action="store_true", help="全量重导数据库（默认只覆盖近端窗口）")
    update.add_argument("--window-days", type=int, default=30, help="增量入库时回退覆盖的自然日窗口，默认 30")
    update.add_argument("--dry-run", action="store_true", help="只报告待更新标的与本地最新日期，不联网")
    update.add_argument("--json", action="store_true", help="输出 JSON")

    # 本地数据库：标准库 SQLite，统一归档与只读查询
    db_parent = argparse.ArgumentParser(add_help=False)
    db_parent.add_argument(
        "--db",
        help="数据库路径，默认 .openalpha/openalpha.db 或 OPENALPHA_DB_FILE 环境变量",
    )
    db = sub.add_parser("db", help="本地 SQLite 数据库：建库、导入、只读查询、导出")
    db_sub = db.add_subparsers(dest="db_command", required=True)
    db_sub.add_parser("init", parents=[db_parent], help="初始化 / 幂等升级表结构")
    db_status = db_sub.add_parser("status", parents=[db_parent], help="查看库路径、表行数与完整性")
    db_status.add_argument("--json", action="store_true", help="输出 JSON")
    db_sub.add_parser("tables", parents=[db_parent], help="列出表结构与只读视图")
    db_query = db_sub.add_parser("query", parents=[db_parent], help="执行单条只读 SQL")
    db_query.add_argument("sql", help="只读 SQL：SELECT / WITH / EXPLAIN / VALUES")
    db_query.add_argument("--params", help="绑定参数，JSON 数组或对象")
    db_query.add_argument("--limit", type=int, default=100, help="最多返回行数，默认 100")
    db_query.add_argument("--json", action="store_true", help="输出 JSON（默认输出表格）")
    db_import = db_sub.add_parser(
        "import", parents=[db_parent],
        help="导入既有 .openalpha JSON / JSONL 台账（源文件只读、不删除）",
    )
    db_import.add_argument("--root", default=str(Path.cwd()), help="项目根目录，默认当前目录")
    db_import.add_argument("--json", action="store_true", help="输出 JSON")
    db_export = db_sub.add_parser("export", parents=[db_parent], help="导出全库为 JSON 文件")
    db_export.add_argument("--out", required=True, help="导出路径（不能与数据库文件相同）")
    db_check = db_sub.add_parser("check", parents=[db_parent], help="运行 PRAGMA integrity_check")
    db_check.add_argument("--json", action="store_true", help="输出 JSON")
    db_sub.add_parser("vacuum", parents=[db_parent], help="整理数据库空间")
    db_events = db_sub.add_parser("events", parents=[db_parent], help="查看最近的统一事件流")
    db_events.add_argument("--limit", type=int, default=30)
    db_events.add_argument("--json", action="store_true", help="输出 JSON")
    db_kline = db_sub.add_parser(
        "import-kline", parents=[db_parent],
        help="把本机 parquet 日 K 导入数据库（需 pyarrow；默认读去重 catalog）",
    )
    db_kline.add_argument("--catalog", help="catalog parquet 路径，默认 <root>/.openalpha/local_catalog.parquet")
    db_kline.add_argument(
        "--data-root",
        help="本地行情根目录，默认 OPENALPHA_LOCAL_DATA 或 ~/.openclaw/workspace/quant/data",
    )
    db_kline.add_argument("--file", help="直接导入指定 parquet，跳过 catalog")
    db_kline.add_argument("--build", action="store_true", help="先重建 catalog（多文件合并 + 按优先级去重）")
    db_kline.add_argument("--root", default=str(Path.cwd()), help="项目根目录，默认当前目录")
    db_kline.add_argument("--symbols", help="只导入这些代码，逗号分隔（如 sh600519,sz000001）")
    db_kline.add_argument("--since", help="只导入 >= 该日期 YYYY-MM-DD")
    db_kline.add_argument("--until", help="只导入 <= 该日期 YYYY-MM-DD")
    db_kline.add_argument("--max-rows", type=int, help="最多导入行数，便于试跑")
    db_kline.add_argument("--dry-run", action="store_true", help="只扫描来源并报告，不写入数据库")
    db_kline.add_argument("--json", action="store_true", help="输出 JSON")
    db_norm = db_sub.add_parser(
        "normalize-kline", parents=[db_parent],
        help="把日 K 里的裸 6 位代码统一成 sh/sz/bj 前缀（合并重复行）",
    )
    db_norm.add_argument("--dry-run", action="store_true", help="只统计将迁移的行数，不改写")
    db_norm.add_argument("--json", action="store_true", help="输出 JSON")

    # 回测：事件驱动，T+1 / 整手 / 成本 / 样本外
    bt = sub.add_parser("backtest", help="事件驱动回测：T+1、整手、交易成本与样本外验证")
    bt.add_argument("--symbols", help="代码列表（逗号分隔）；缺省时从 out/pool 股票池读取")
    bt.add_argument("--pool", help="显式指定股票池 JSON 路径（默认按 --horizon 选最新池）")
    bt.add_argument("--no-pool", action="store_true", help="禁用股票池默认，必须提供 --symbols 或 --bars")
    bt.add_argument("--bars", help="日 K JSON 文件：{代码: [bar, ...]}")
    bt.add_argument("--signals", help="外部策略信号 JSON 文件：{代码: [bool, ...]}")
    bt.add_argument("--data-root", help="本地行情根目录")
    bt.add_argument("--strategy", choices=["screener", "external"], default="screener", help="信号来源")
    bt.add_argument("--horizon", choices=list(screener.HORIZONS), default="short")
    bt.add_argument("--threshold", type=float, default=screener.PASS_SCORE, help="选股评分阈值，默认 60")
    bt.add_argument("--limit", type=int, default=300, help="每只标的取多少根日 K，默认 300")
    bt.add_argument("--initial-cash", type=float, default=100000.0)
    bt.add_argument("--max-position-pct", type=float, default=20.0)
    bt.add_argument("--train-test", action="store_true", help="按 70/30 切分样本内外并输出审计结构")
    bt.add_argument("--train-ratio", type=float, default=0.7)
    bt.add_argument("--trials", type=int, default=1, help="显式声明的策略试验次数")
    bt.add_argument("--json", action="store_true", help="输出完整 JSON")

    # 组合风险
    rk = sub.add_parser("risk", help="组合风险：相关性、VaR/CVaR、Beta 与风险贡献")
    rk.add_argument("--positions", required=True, help="JSON 文件或字符串：{代码: {weight_pct, returns: [...]}}")
    rk.add_argument("--benchmark", help="基准收益序列 JSON 文件或字符串")
    rk.add_argument("--confidence", type=float, default=0.95, choices=[0.90, 0.95, 0.99])
    rk.add_argument("--json", action="store_true", help="输出完整 JSON")

    # 告警到计划编排
    ap = sub.add_parser("alert-plan", help="告警到交易计划草案与风控预演（默认不自动下单）")
    ap.add_argument("--alerts", required=True, help="告警数组 JSON 文件或字符串")
    ap.add_argument("--plans", help="按告警 ID 索引的人工计划要素 JSON 文件")
    ap.add_argument("--orders", help="按告警 ID 索引的订单参数 JSON 文件")
    ap.add_argument("--auto-submit", action="store_true", help="显式允许提交（仍需双闸门与风控）")
    ap.add_argument("--acknowledge", action="store_true", help="确认理解自动提交风险")
    ap.add_argument("--confirm", default=broker.CONFIRM_PHRASE, help="券商闸门确认短语")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")

    return parser


def _db_import_kline(db: database.LocalDatabase, args: argparse.Namespace) -> int:
    """把本机 parquet 日 K 导入 SQLite；默认使用去重后的 catalog。"""
    from .providers import local_catalog
    from .providers.local import local_data_dir

    root = Path(args.root).resolve()
    catalog_path = (
        Path(args.catalog).expanduser()
        if args.catalog
        else root / local_catalog.DEFAULT_CATALOG
    )
    try:
        if args.file:
            target = Path(args.file).expanduser()
        else:
            data_root = local_data_dir(args.data_root)
            if args.build or not catalog_path.is_file():
                if not data_root.is_dir():
                    print(f"本地行情库根目录不存在：{data_root}")
                    return 2
                built = local_catalog.build_catalog(data_root, catalog_path)
                print(
                    f"已构建 catalog：{built['catalog']}（{built['rows']} 行 / "
                    f"{built['symbols']} 个代码 / {built['first_date']} ~ {built['last_date']}）"
                )
            target = catalog_path
        if args.dry_run:
            info = database.scan_kline_parquet(target)
            if args.json:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            else:
                print(f"数据文件：{info['path']}")
                print(
                    f"行数 {info['rows']} · 代码 {info['symbols']} · "
                    f"日期 {info['first_date']} ~ {info['last_date']}"
                )
                print(
                    f"大小 {info['size_bytes']} 字节 · 列：{', '.join(info['columns'])}"
                )
                print("dry-run：未写入数据库")
            return 0
        result = db.import_kline_parquet(
            target,
            symbols=args.symbols,
            since=args.since,
            until=args.until,
            max_rows=args.max_rows,
        )
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        print(f"输入错误：{exc}")
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"导入源：{result.get('path') or target}")
    print(
        f"读取 {result['rows_read']} 行 · 新增 {result['rows_inserted']} 行 · "
        f"重复 {result['rows_duplicate']} 行 · 跳过 {result['rows_skipped']} 行"
    )
    print(
        f"代码 {result['symbols']} 个 · 日期 {result['first_date']} ~ {result['last_date']} · "
        f"来源等级 {result['quality']}"
    )
    stats = db.stats(check_integrity="quick")
    print(
        f"数据库 kline_bars 现有 {stats['tables']['kline_bars']} 行 · "
        f"完整性 {stats['integrity']['detail']}"
    )
    if result["gaps"]:
        print(f"数据缺口（{len(result['gaps'])} 项，前 5 条）：")
        for gap in result["gaps"][:5]:
            print("  - " + gap)
    print(f"来源标注：{result['source']}")
    return 0


def _run_market_update(args: argparse.Namespace) -> int:
    """更新行情数据：抓最新日 K -> 重建 catalog -> 增量入库。"""
    from . import market_data

    try:
        root = Path(args.root).resolve()
        data_root = market_data.local_data_root(args.data_root)
        if args.dry_run:
            symbols = market_data.existing_symbols(data_root)
            report: dict[str, Any] = {
                "schema_version": "openalpha.market-update/v1",
                "dry_run": True,
                "data_root": str(data_root),
                "symbols": len(symbols),
                "catalog_latest": market_data.latest_local_date(root),
                "db_kline_rows": None,
                "db_latest": None,
            }
            if not args.no_db:
                db = database.LocalDatabase(args.db)
                try:
                    row = db.query(
                        "SELECT COUNT(*) AS n, MAX(trade_date) AS d FROM kline_bars"
                    )["rows"][0]
                    report["db_kline_rows"] = row["n"]
                    report["db_latest"] = row["d"]
                finally:
                    db.close()
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(f"本机行情库：{data_root}")
                print(f"待更新标的 {report['symbols']} 只（只覆盖已有标的，不扩池）")
                print(f"catalog 最新交易日：{report['catalog_latest'] or '缺失'}")
                if not args.no_db:
                    print(
                        f"数据库日 K：{report['db_kline_rows']} 行 · "
                        f"最新 {report['db_latest'] or '缺失'}"
                    )
                print("dry-run：未联网、未写入任何文件")
            return 0

        db = None
        if not args.no_db:
            db = database.LocalDatabase(args.db)

        def progress(done: int, total: int, ok: int, failed: int) -> None:
            print(f"  进度 {done}/{total} · 成功 {ok} · 失败 {failed}", flush=True)

        try:
            report = market_data.sync_database(
                db,
                data_root,
                project_root=root,
                days=args.days,
                workers=args.workers,
                refresh=args.refresh,
                source=args.source,
                progress=progress,
                estimate_amount=args.estimate_amount,
                full=args.full,
                window_days=args.window_days,
                import_to_db=not args.no_db,
            )
        finally:
            if db is not None:
                db.close()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"更新失败：{exc}")
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"行情源：{report['source']}（{report['quality']}）")
    print(f"本机行情库：{report['live_file']}")
    print(
        f"抓取 {report['symbols_requested']} 只 · 成功 {report['symbols_ok']} · "
        f"失败/空 {report['symbols_failed']} · 用时 {report['elapsed_seconds']}s"
    )
    print(
        f"live 文件：{report['rows_written']:,} 行 · {report['symbols_in_file']} 只 · "
        f"{report['first_date']} ~ {report['last_date']}"
    )
    catalog = report.get("catalog") or {}
    if catalog:
        print(
            f"catalog 已重建：{catalog.get('rows', 0):,} 行 · {catalog.get('symbols', 0)} 只 · "
            f"{catalog.get('first_date')} ~ {catalog.get('last_date')}"
        )
    imported = report.get("import")
    if imported:
        print(
            f"入库读取 {imported['rows_read']:,} 行 · 写入/覆盖 {imported.get('rows_written', 0):,} 行 · "
            f"跳过 {imported['rows_skipped']}"
        )
    auto = report.get("database")
    if auto:
        window = "全量" if auto["full"] else f"回退 {auto['window_days']} 天"
        print(
            f"数据库日 K：{auto['kline_rows_before']:,} → {auto['kline_rows_after']:,} 行"
            f"（新增 {auto['new_rows']:,}）· 最新 {auto['latest_before'] or '缺失'} → "
            f"{auto['latest_after'] or '缺失'} · {window}"
        )
    if report.get("failed"):
        print(f"取数失败（前 10 条，共 {report['symbols_failed']} 只）：")
        for item in report["failed"][:10]:
            print("  - " + item)
    if report.get("gaps"):
        print("数据缺口：")
        for gap in report["gaps"][:6]:
            print("  - " + gap)
    print("提示：第三方前复权行情固定标注 secondary，用于交易前请核实交易所原文。")
    return 0


def _run_db(args: argparse.Namespace) -> int:
    try:
        db = database.LocalDatabase(args.db)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"数据库错误：{exc}")
        return 2
    try:
        command = args.db_command
        if command == "init":
            info = db.initialize()
            print(f"本地数据库已就绪：{info['path']}")
            print(
                f"结构版本 {info['db_schema_version']} · {info['tables']} 张表 · "
                f"{info['views']} 个只读视图"
            )
            return 0
        if command == "status":
            stats = db.stats(check_integrity="quick")
            if args.json:
                print(json.dumps(stats, ensure_ascii=False, indent=2))
            else:
                print(f"路径：{stats['path']}")
                print(
                    f"大小：{stats['size_bytes']} 字节 · SQLite {stats['sqlite_version']} · "
                    f"结构版本 {stats['db_schema_version']}"
                )
                print(
                    f"完整性：{stats['integrity']['detail']} · 共 {stats['total_rows']} 行 / "
                    f"{stats['table_count']} 张表"
                )
                for name, count in stats["tables"].items():
                    print(f"  {name:<20} {count:>6}  · {database.TABLE_LABELS.get(name, '')}")
            return 0
        if command == "tables":
            for item in db.tables():
                print(f"[{item['kind']}] {item['name']} · {item['label']}")
                columns = ", ".join(
                    col["name"] + ("*" if col["pk"] else "") + ":" + str(col["type"])
                    for col in item["columns"]
                )
                if columns:
                    print("    " + columns)
            return 0
        if command == "query":
            params = json.loads(args.params) if args.params else None
            result = db.query(args.sql, params, limit=args.limit)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                columns = result["columns"]
                print("\t".join(columns))
                for row in result["rows"]:
                    print(
                        "\t".join(
                            "" if row.get(column) is None else str(row.get(column))
                            for column in columns
                        )
                    )
                footer = f"{result['row_count']} 行"
                if result["truncated"]:
                    footer += f"（已截断，上限 {result['max_rows']} 行）"
                print(footer + " · 只读查询")
            return 0
        if command == "import":
            result = db.import_legacy(args.root)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"导入根目录：{result['root']}")
                for name, counts in result["imported"].items():
                    print(
                        f"  {name:<16} 读取 {counts['rows']} 条 · 新增 {counts['inserted']} 条"
                    )
                if result["skipped"]:
                    print("跳过的源：" + ", ".join(result["skipped"]))
                if result["gaps"]:
                    print(f"数据缺口（{len(result['gaps'])} 项）：")
                    for gap in result["gaps"][:8]:
                        print("  - " + gap)
                print("源台账未被修改；内容哈希主键保证重复导入幂等。")
            return 0
        if command == "export":
            result = db.export_json(args.out)
            print(f"已导出 {result['path']}（{result['bytes']} 字节）")
            print("表行数：" + ", ".join(f"{key}={value}" for key, value in result["tables"].items()))
            return 0
        if command == "check":
            result = db.integrity_check()
            print(
                json.dumps(result, ensure_ascii=False)
                if args.json
                else f"完整性：{result['detail']}"
            )
            return 0 if result["ok"] else 1
        if command == "vacuum":
            result = db.vacuum()
            label = "完成" if result["vacuumed"] else result["detail"]
            print(f"VACUUM：{label} · {result['size_bytes']} 字节")
            return 0
        if command == "events":
            items = db.recent_events(args.limit)
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=2))
            else:
                for item in items:
                    print(f"{item['created_at']}\t{item['event_type']}\t{item['source']}")
            return 0
        if command == "import-kline":
            return _db_import_kline(db, args)
        if command == "normalize-kline":
            result = db.normalize_kline_symbols(dry_run=args.dry_run)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                suffix = "（dry-run，未写入）" if result["dry_run"] else ""
                print(
                    f"待规范代码 {result['legacy_symbols']} 个 · 可改写 {result['normalized_symbols']} 个 · "
                    f"涉及 {result['rows_migrated']} 行{suffix}"
                )
                for item in result["mapping"][:10]:
                    print("  " + item)
                if result["gaps"]:
                    print("无法推断（保留原样）：" + "；".join(result["gaps"][:5]))
            return 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError, sqlite3.Error) as exc:
        print(f"输入错误：{exc}")
        return 2
    finally:
        db.close()
    return 2


def _load_json_arg(raw: str | None, name: str) -> Any:
    if raw is None:
        return None
    text = str(raw)
    try:
        return json.loads(text)  # 先按内联 JSON 解析，避免长字符串触发路径检查
    except json.JSONDecodeError:
        pass
    try:
        path = Path(text).expanduser()
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{name} 不是合法 JSON，也不是可读文件：{exc}") from exc
    raise ValueError(f"{name} 不是合法 JSON，也不是可读文件")


def _run_backtest(args: argparse.Namespace) -> int:
    from . import backtest

    try:
        bars = _load_json_arg(args.bars, "--bars")
        pool_meta: dict[str, Any] | None = None
        if bars is None:
            symbols = [part for part in str(args.symbols or "").replace("，", ",").split(",") if part.strip()]
            if not symbols and not args.no_pool:
                try:
                    symbols, pool_meta = pool.default_symbols(
                        args.horizon, path=args.pool
                    )
                except (pool.PoolUnavailable, ValueError) as exc:
                    print(f"股票池读取失败：{exc}")
                    return 2
            if not symbols:
                print("请提供 --symbols 或 --bars（或使用默认股票池）")
                return 2
            provider = LocalKlineProvider(args.data_root)
            bars = {}
            for symbol in symbols:
                series = provider.fetch_series(symbol, limit=args.limit)
                if not series:
                    print(f"本地行情库没有 {symbol} 的日 K")
                    return 2
                bars[str(symbol)] = series
        if not isinstance(bars, dict) or not bars:
            raise ValueError("--bars 必须是以代码为键的对象")

        signals = _load_json_arg(args.signals, "--signals")
        if args.strategy == "external":
            if not isinstance(signals, dict):
                print("外部策略必须提供 --signals JSON 文件")
                return 2
        else:
            signals = {
                code: backtest.screener_signals(series, args.horizon, args.threshold)
                for code, series in bars.items()
            }
        cfg = {
            "initial_cash": args.initial_cash,
            "max_position_pct": args.max_position_pct,
        }
        if args.train_test:
            result = backtest.run_train_test(
                bars, signals, config=cfg, train_ratio=args.train_ratio, trials=args.trials
            )
        else:
            result = backtest.run_backtest(bars, signals, cfg).to_dict()
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"回测失败：{exc}")
        return 2

    if args.json:
        if pool_meta:
            result["pool"] = pool_meta
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if pool_meta:
        print(pool.describe_pool(pool_meta))
    if args.train_test:
        print(
            f"样本内/外切分：{args.train_ratio:.0%} · 试验次数 {result['trials']}（由调用方声明）"
        )
        for label, key in (("样本内", "in_sample"), ("样本外", "out_of_sample")):
            m = result[key]
            print(
                f"  {label}：总收益 {m.get('total_return_pct')}% · 夏普 {m.get('sharpe')} · "
                f"最大回撤 {m.get('max_drawdown_pct')}% · 平仓 {m.get('trade_count')} 次"
            )
        print("可直接把上述两项交给 backtest_overfit 技能做审计（--json 获取完整结构）。")
    else:
        m = result["metrics"]
        print(
            f"回测 {m.get('trading_days')} 个交易日 · 成交 {len(result['trades'])} 笔 · "
            f"平仓 {m.get('trade_count')} 次"
        )
        print(
            f"总收益 {m.get('total_return_pct')}% · 年化 {m.get('annual_return_pct')}% · "
            f"夏普 {m.get('sharpe')} · 最大回撤 {m.get('max_drawdown_pct')}%"
        )
        if m.get("win_rate_pct") is not None:
            print(
                f"胜率 {m['win_rate_pct']}% · 盈亏比 {m.get('payoff')} · "
                f"总成本 ¥{m.get('cost_total')}"
            )
    if result.get("gaps"):
        print("数据缺口（前 5 条）：")
        for gap in result["gaps"][:5]:
            print("  - " + gap)
    print("提示：历史表现不代表未来收益；T+1 / 整手 / 佣金 / 印花税 / 滑点为方法论假设。")
    return 0


def _run_risk(args: argparse.Namespace) -> int:
    from . import portfolio_risk

    try:
        positions = _load_json_arg(args.positions, "--positions")
        benchmark = _load_json_arg(args.benchmark, "--benchmark")
    except ValueError as exc:
        print(f"输入错误：{exc}")
        return 2
    try:
        result = portfolio_risk.portfolio_risk(
            positions, benchmark=benchmark, confidence=args.confidence
        )
    except (ValueError, TypeError) as exc:
        print(f"输入错误：{exc}")
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(
        f"组合风险：{len(positions)} 只 · {result['observations']} 个观测 · "
        f"权重合计 {result['total_weight_pct']}% · 置信度 {result['confidence']:.0%}"
    )
    print(
        f"年化波动 {result['annual_volatility_pct']}% · "
        f"历史 VaR {result['var_historical_pct']}% · CVaR {result['cvar_historical_pct']}% · "
        f"参数法 VaR {result['var_parametric_pct']}%"
    )
    print(
        f"Beta {result['beta'] if result['beta'] is not None else '缺失'} · "
        f"HHI {result['hhi_concentration']} · 分散化比率 {result['diversification_ratio']}"
    )
    codes = list(result["correlation_matrix"])
    if codes:
        print("相关系数矩阵：")
        print("  " + " ".join(f"{code:>10}" for code in codes))
        for left in codes:
            cells = []
            for right in codes:
                value = result["correlation_matrix"][left][right]
                cells.append("     —" if value is None else f"{value:>10.2f}")
            print(f"{left:>10} " + " ".join(cells))
    if result["gaps"]:
        print("数据缺口：")
        for gap in result["gaps"][:5]:
            print("  - " + gap)
    print("提示：VaR 不是最大损失，极端行情下相关性上升会削弱分散化。")
    return 0


def _default_journal_ledgers() -> list[str]:
    """默认账本：按序合并实际存在的台账文件（含补录台账）。"""
    base = Path(".openalpha")
    candidates = (
        "broker_audit.jsonl",
        "paper_orders.jsonl",
        "manual_orders.jsonl",
        "live_orders.jsonl",
        "trades_export.jsonl",
    )
    existing = [str(base / name) for name in candidates if (base / name).is_file()]
    return existing or [str(base / "broker_audit.jsonl")]


def _journal_ledgers(args: argparse.Namespace) -> list[str]:
    paths = [str(item) for item in (getattr(args, "ledger", None) or [])]
    if paths:
        return paths
    return _default_journal_ledgers()


def _journal_db(args: argparse.Namespace) -> database.LocalDatabase | None:
    path = getattr(args, "db", None)
    if not path:
        return None
    try:
        return database.LocalDatabase(path)
    except Exception:
        return None


def _journal_quote_fn(args: argparse.Namespace):
    if not getattr(args, "live_price", False):
        return None
    provider = EastmoneyQuoteProvider()

    def quote_fn(symbol: str) -> dict[str, Any] | None:
        try:
            evidences = provider.fetch(symbol)
        except Exception:
            return None
        for evidence in evidences:
            if getattr(evidence, "metric", "") == "last_price" and evidence.value not in (None, ""):
                return {"price": evidence.value}
        return None

    return quote_fn


def _run_journal(args: argparse.Namespace) -> int:
    payload = journal.review(
        ledgers=_journal_ledgers(args),
        db=_journal_db(args),
        quote_fn=_journal_quote_fn(args),
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(journal.render_summary(payload))
    if payload["closed"]:
        print("最近已平仓：")
        for trade in payload["closed"][-10:]:
            days = f"{trade['holding_days']:.1f} 天" if trade.get("holding_days") is not None else "—"
            print(
                f"  {trade['symbol']} {trade['quantity']:g} 股 "
                f"{trade['entry_price']}→{trade['exit_price']} "
                f"盈亏 {trade['pnl']:+.2f} ({trade['pnl_pct']:+.2f}%) 持有 {days}"
            )
    print(journal.JOURNAL_DISCLAIMER)
    return 0


def _run_review(args: argparse.Namespace) -> int:
    payload = journal.review(
        ledgers=_journal_ledgers(args),
        db=_journal_db(args),
        quote_fn=_journal_quote_fn(args),
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    stats = payload["stats"]
    print(f"交易复盘 · 已平仓 {stats['count']} 笔 · 成交 {payload['fills_count']} 笔")
    if not stats["count"]:
        print("  暂无可复盘的已平仓交易。")
        for gap in payload["gaps"][:3]:
            print(f"  - {gap}")
        print(journal.JOURNAL_DISCLAIMER)
        return 0

    def show(value: Any, suffix: str = "") -> str:
        return "—" if value is None else f"{value}{suffix}"

    rows = [
        ("胜率", show(stats["win_rate_pct"], "%")),
        ("盈亏比", show(stats["payoff"])),
        ("单笔期望", show(stats["expectation"])),
        ("已实现盈亏", show(stats["total_pnl"])),
        ("最大连续亏损", f"{stats['worst_streak']} 笔"),
        ("平均持有", show(stats["avg_holding_days"], " 天")),
        ("计划覆盖率", show(stats["plan_coverage_pct"], "%")),
        ("已实现回撤", show(stats["max_drawdown"])),
    ]
    for label, value in rows:
        print(f"  {label}：{value}")
    if stats["disposal_effect"]:
        print(f"  处置效应：{stats['disposal_effect']['detail']}")
    if stats["by_symbol"]:
        print("  按标的：")
        for item in stats["by_symbol"][:8]:
            print(
                f"    {item['symbol']} {item['trades']} 笔 · 盈亏 {item['pnl']:+.2f} · "
                f"胜率 {item['win_rate_pct']}%"
            )
    for gap in payload["gaps"][:5]:
        print(f"  缺口：{gap}")
    print(journal.JOURNAL_DISCLAIMER)
    return 0


def _run_journal_add(args: argparse.Namespace) -> int:
    ledger = Path(args.ledger) if args.ledger else journal.default_manual_ledger()
    if args.undo:
        try:
            removed = journal.undo_last_trade(ledger)
        except OSError as exc:
            print(f"撤销失败：{exc}")
            return 2
        if removed is None:
            print(f"补录台账中没有可撤销的记录：{ledger}")
            return 1
        print(
            f"已撤销补录：{removed.get('symbol')} {removed.get('side')} "
            f"{removed.get('quantity')} 股 @ {removed.get('price')}"
        )
    else:
        missing = [
            flag
            for flag, value in (
                ("--symbol", args.symbol),
                ("--side", args.side),
                ("--quantity", args.quantity),
                ("--price", args.price),
            )
            if value in (None, "")
        ]
        if missing:
            print(f"缺少参数：{' '.join(missing)}（或用 --undo 撤销最近一笔补录）")
            return 2
        try:
            record = journal.record_trade(
                ledger,
                symbol=args.symbol,
                side=args.side,
                quantity=args.quantity,
                price=args.price,
                fee=args.fee,
                ts=args.time,
                note=args.note,
            )
        except (journal.JournalError, OSError) as exc:
            print(f"补录失败：{exc}")
            return 2
        print(
            f"已补录：{record['symbol']} {record['side']} {record['quantity']:g} 股 @ {record['price']} · "
            f"费用 {record['fee']:.2f} · {record['submitted_at']}"
        )
        print(f"  台账：{ledger}")

    ledgers = [str(ledger)] if args.ledger else _default_journal_ledgers()
    payload = journal.review(ledgers=ledgers)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print("")
    print(journal.render_summary(payload))
    print(journal.JOURNAL_DISCLAIMER)
    return 0


def _run_watch(args: argparse.Namespace) -> int:
    payload = journal.review(ledgers=_journal_ledgers(args), db=_journal_db(args))
    positions = payload["positions"]
    if not positions:
        print("当前账本没有持仓，无法生成监控规则。")
        for gap in payload["gaps"][:3]:
            print(f"  - {gap}")
        return 0
    rules = journal.rules_from_positions(
        positions,
        take_profit_pct=args.take_profit if args.take_profit and args.take_profit > 0 else None,
        stop_loss_pct=args.stop_loss if args.stop_loss and args.stop_loss > 0 else None,
        trailing_pct=args.trailing,
        cooldown_minutes=args.cooldown,
    )
    config = {"rules": rules, "scan_interval_seconds": 300}
    if args.out:
        target = Path(args.out).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {target}（可直接 monitor --config {target}）")
    if args.json:
        print(json.dumps(config, ensure_ascii=False, indent=2))
        return 0
    print(f"从 {len(positions)} 只持仓生成 {len(rules)} 条监控规则：")
    for rule in rules:
        print(f"  {rule['kind']:<18} {rule['symbol']:<10} 阈值 {rule['threshold']}")
    print("提示：阈值为纪律模板，不是最优参数；成本价取自账本平均成本。")
    return 0


def _run_alert_plan(args: argparse.Namespace) -> int:
    from . import orchestration

    try:
        alerts = _load_json_arg(args.alerts, "--alerts")
        plans = _load_json_arg(args.plans, "--plans")
        orders = _load_json_arg(args.orders, "--orders")
        guard = broker.TradeGuard(
            broker.PaperBroker(),
            {"account_equity": 1_000_000.0, "dry_run": True},
        )
        result = orchestration.run_workflow(
            alerts,
            guard=guard,
            plans=plans,
            preview_orders=orders,
            auto_submit=args.auto_submit,
            confirm=args.confirm,
            config={"acknowledge_auto_submit": bool(args.acknowledge)},
        )
    except (OSError, ValueError, TypeError) as exc:
        print(f"输入错误：{exc}")
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"编排 {len(result['drafts'])} 条告警 · auto_submit={'是' if result['auto_submit'] else '否'}")
    for draft in result["drafts"]:
        print(
            f"  {draft['alert_id'] or '—'} {draft['symbol']} {draft['intent_label']} · "
            f"{draft['decision']} · 缺字段 {len(draft['missing_fields'])}"
        )
    for preview in result["previews"]:
        print(
            f"  预演 {preview['symbol']}：{'通过' if preview['approved'] else '拒绝'} "
            f"{'；'.join(preview['blocks'][:2])}"
        )
    for item in result["submissions"]:
        print(f"  提交 {item['status']}：{item['message']}")
    if result["gaps"]:
        print("数据缺口：")
        for gap in result["gaps"][:6]:
            print("  - " + gap)
    print("提示：告警不是买入信号；CLI 只走纸面 broker，不会发送真实资金委托。")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "backtest":
        return _run_backtest(args)
    if args.command == "risk":
        return _run_risk(args)
    if args.command == "alert-plan":
        return _run_alert_plan(args)

    if args.command == "market-update":
        return _run_market_update(args)

    if args.command == "db":
        return _run_db(args)

    if args.command == "data":
        if args.build:
            from .providers.local_catalog import build_catalog, catalog_path

            target = args.catalog or catalog_path()
            try:
                info = build_catalog(LocalKlineProvider(args.data_root).data_root, target)
            except RuntimeError as exc:
                print(f"构建失败：{exc}")
                return 1
            if args.json:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            else:
                print(f"catalog 已生成：{info['catalog']}")
                print(
                    f"标的 {info['symbols']} 只 · 行数 {info['rows']} · "
                    f"{info['first_date']} ~ {info['last_date']}"
                )
                if info["skipped"]:
                    print(f"跳过文件：{', '.join(info['skipped'])}")
            return 0
        provider = LocalKlineProvider(args.data_root, catalog=args.catalog)
        info: dict[str, Any] = provider.coverage()
        info["available"] = provider.available()
        if args.probe:
            try:
                series = provider.fetch_series(args.probe, limit=500)
                info["probe"] = {
                    "symbol": args.probe,
                    "code": normalize_local_code(args.probe),
                    "bars": len(series),
                    "first": series[0]["date"],
                    "last": series[-1]["date"],
                    "last_close": series[-1]["close"],
                }
            except Exception as exc:  # 缺口原样报告，不补造
                info["probe"] = {"symbol": args.probe, "error": str(exc)}
        if args.json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            print(f"本地行情库：{info['data_root']}")
            print(f"可用：{'是' if info['available'] else '否'} · 收录标的 {info['symbols']} 只 · 最新交易日 {info.get('latest_date') or '缺失'}")
            print(f"数据文件：{', '.join(info.get('files') or ['无'])}")
            probe = info.get("probe")
            if probe:
                if "error" in probe:
                    print(f"试读 {probe['symbol']}：数据缺口 — {probe['error']}")
                else:
                    print(
                        f"试读 {probe['symbol']}：{probe['bars']} 根日 K，"
                        f"{probe['first']} ~ {probe['last']}，末日收盘 {probe['last_close']:g}"
                    )
        return 0 if info["available"] else 1

    if args.command == "screen":
        try:
            raw_symbols: Any = args.symbols
            pool_meta: dict[str, Any] | None = None
            if (
                raw_symbols is None or not str(raw_symbols).strip()
            ) and not args.no_pool:
                try:
                    default_symbols, pool_meta = pool.default_symbols(
                        args.horizon, path=args.pool
                    )
                    raw_symbols = ",".join(default_symbols)
                    if not args.json:
                        print(pool.describe_pool(pool_meta))
                except (pool.PoolUnavailable, ValueError) as exc:
                    print(f"股票池读取失败：{exc}")
                    return 2
            if str(raw_symbols).strip().startswith("["):
                raw_symbols = json.loads(raw_symbols)
            fundamentals = None
            if args.fundamentals:
                fundamentals = json.loads(
                    Path(args.fundamentals).read_text(encoding="utf-8")
                )
                if not isinstance(fundamentals, dict):
                    raise ValueError("--fundamentals 文件内容必须是以代码为键的对象")
            if args.source == "local":
                kline_provider: Any = LocalKlineProvider(args.data_root)
                quote_provider: Any = None  # 离线库只有日 K，实时快照必须联网取，避免混口径
            else:
                kline_provider = EastmoneyKlineProvider()
                quote_provider = None if args.no_quote else EastmoneyQuoteProvider()
            candidates, gaps, sources = screener.collect(
                raw_symbols,
                kline_provider=kline_provider,
                quote_provider=quote_provider,
                kline_limit=args.kline_limit,
                fundamentals=fundamentals,
                as_of=args.as_of,
            )
            outcome = screener.run_screen(
                args.horizon, candidates, top_n=args.limit, data_sources=sources
            )
            outcome.gaps = gaps + outcome.gaps
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            print(f"输入错误：{exc}")
            return 2
        if args.json:
            payload = outcome.to_dict()
            if pool_meta:
                payload["pool"] = pool_meta
            print(json.dumps(payload, ensure_ascii=False, indent=2))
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
        if args.kline_provider == "local":
            kline_source: Any = LocalKlineProvider(args.data_root)
        else:
            kline_source = EastmoneyKlineProvider()
        engine = monitor.MonitorEngine(
            rules,
            quote_provider=EastmoneyQuoteProvider(),
            kline_provider=kline_source,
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

    if args.command == "journal":
        return _run_journal(args)
    if args.command == "journal-add":
        return _run_journal_add(args)
    if args.command == "review":
        return _run_review(args)
    if args.command == "watch":
        return _run_watch(args)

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
