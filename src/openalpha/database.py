"""本地 SQLite 数据库：把散落的本地台账统一成可查询、可归档、可导出的单一文件。

设计约束
--------
- 仅用标准库 ``sqlite3``，零第三方运行时依赖。默认文件位于 ``.openalpha/openalpha.db``
  （已被 .gitignore 忽略），可用环境变量 ``OPENALPHA_DB_FILE`` 覆盖，或传 ``:memory:``
  使用进程内数据库。
- 不编造数据：所有落库的行情 / 证据都保留 ``source`` / ``as_of`` / ``quality``；
  缺文件、坏行、缺出处一律写入 ``gaps``，不用占位值补齐。
- 只读查询：``query()`` 叠加语句白名单、``PRAGMA query_only`` 与 SQLite authorizer，
  禁止任何写入、DDL、附加数据库或加载扩展。
- 兼容既有台账：``import_legacy()`` 只读取既有 JSON / JSONL，不修改、不删除源文件；
  以内容哈希做主键，重复导入幂等。
- 既有 JSON / JSONL 仍是各引擎的直接写入目标；SQLite 是统一镜像、归档与查询层，
  Web / CLI 在关键动作后把结构化结果镜像入库，避免改动既有引擎的写入语义。
- 本机行情入库：``import_kline_parquet`` 只读取 parquet 并写入 ``kline_bars``，来源固定
  ``secondary``；按 ``(symbol, trade_date, source)`` 幂等，非法行只跳过不补零。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .models import DISCLAIMER, SOURCE_QUALITY

SCHEMA_VERSION = 3
DB_ENV = "OPENALPHA_DB_FILE"
DEFAULT_DB_PATH = Path(".openalpha") / "openalpha.db"
MAX_QUERY_ROWS = 500

DB_DISCLAIMER = (
    "本地数据库仅归档本机已产生的数据，不新增、不推断、不补造任何行情或结论；"
    "第三方行情固定标注为 secondary（需核实原文）。" + DISCLAIMER
)

#: 本机 parquet 行情库的统一来源标注（写死在库里，便于按来源聚合与幂等重导）
LOCAL_KLINE_SOURCE = "本机 quant parquet 行情库（第三方整理，需核实原文）"

#: 全量行数超过该值时提示数据库体积（行数 × 每行索引后约 300B）
BULK_IMPORT_HINT_ROWS = 500_000

# ---------------------------------------------------------------------------
# 表结构：每张表都保留来源 / 时点 / 来源等级，行级 payload_json 保留原始结构
# ---------------------------------------------------------------------------
TABLE_DDL: dict[str, str] = {
    "meta": """CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    "reports": """CREATE TABLE IF NOT EXISTS reports (
        id TEXT PRIMARY KEY,
        question TEXT NOT NULL,
        generated_at TEXT,
        as_of TEXT,
        findings_count INTEGER NOT NULL DEFAULT 0,
        gaps_count INTEGER NOT NULL DEFAULT 0,
        flags_count INTEGER NOT NULL DEFAULT 0,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    "evidence": """CREATE TABLE IF NOT EXISTS evidence (
        id TEXT PRIMARY KEY,
        report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
        statement TEXT NOT NULL,
        source TEXT NOT NULL,
        as_of TEXT,
        quality TEXT NOT NULL,
        metric TEXT,
        value REAL,
        unit TEXT,
        citation TEXT,
        payload_json TEXT NOT NULL
    )""",
    "quotes": """CREATE TABLE IF NOT EXISTS quotes (
        id TEXT PRIMARY KEY,
        symbol TEXT NOT NULL,
        metric TEXT NOT NULL,
        value REAL,
        unit TEXT,
        source TEXT NOT NULL,
        as_of TEXT,
        quality TEXT NOT NULL,
        statement TEXT,
        recorded_at TEXT NOT NULL
    )""",
    "kline_bars": """CREATE TABLE IF NOT EXISTS kline_bars (
        symbol TEXT NOT NULL,
        trade_date TEXT NOT NULL,
        source TEXT NOT NULL,
        open REAL,
        high REAL,
        low REAL,
        close REAL,
        volume REAL,
        amount REAL,
        as_of TEXT,
        quality TEXT NOT NULL,
        PRIMARY KEY (symbol, trade_date, source)
    )""",
    "screener_runs": """CREATE TABLE IF NOT EXISTS screener_runs (
        id TEXT PRIMARY KEY,
        horizon TEXT NOT NULL,
        as_of TEXT,
        universe_size INTEGER,
        scored_count INTEGER,
        selected_count INTEGER,
        top_n INTEGER,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    "screener_results": """CREATE TABLE IF NOT EXISTS screener_results (
        run_id TEXT NOT NULL REFERENCES screener_runs(id) ON DELETE CASCADE,
        symbol TEXT NOT NULL,
        rank INTEGER,
        score REAL,
        status TEXT,
        confidence TEXT,
        selected INTEGER,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (run_id, symbol)
    )""",
    "alerts": """CREATE TABLE IF NOT EXISTS alerts (
        id TEXT PRIMARY KEY,
        rule_id TEXT,
        symbol TEXT,
        kind TEXT,
        level TEXT,
        message TEXT,
        value REAL,
        threshold REAL,
        triggered_at TEXT,
        source TEXT,
        as_of TEXT,
        quality TEXT
    )""",
    "order_events": """CREATE TABLE IF NOT EXISTS order_events (
        id TEXT PRIMARY KEY,
        event TEXT,
        order_id TEXT,
        client_order_id TEXT,
        status TEXT,
        symbol TEXT,
        side TEXT,
        quantity REAL,
        price REAL,
        broker TEXT,
        recorded_at TEXT,
        payload_json TEXT NOT NULL
    )""",
    "feedback": """CREATE TABLE IF NOT EXISTS feedback (
        id TEXT PRIMARY KEY,
        kind TEXT,
        status TEXT,
        reporter TEXT,
        target TEXT,
        content TEXT,
        created_at TEXT,
        payload_json TEXT NOT NULL
    )""",
    "portfolios": """CREATE TABLE IF NOT EXISTS portfolios (
        id TEXT PRIMARY KEY,
        name TEXT,
        cash REAL,
        created_at TEXT,
        payload_json TEXT NOT NULL
    )""",
    "holdings": """CREATE TABLE IF NOT EXISTS holdings (
        portfolio_id TEXT NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
        ticker TEXT NOT NULL,
        quantity REAL,
        cost REAL,
        PRIMARY KEY (portfolio_id, ticker)
    )""",
    "configs": """CREATE TABLE IF NOT EXISTS configs (
        name TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "health_events": """CREATE TABLE IF NOT EXISTS health_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT,
        kind TEXT,
        status TEXT,
        detail TEXT,
        latency_ms REAL,
        calls INTEGER,
        failures INTEGER,
        checked_at TEXT,
        recorded_at TEXT NOT NULL
    )""",
    "event_log": """CREATE TABLE IF NOT EXISTS event_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL,
        source TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
}

TABLE_ORDER = tuple(TABLE_DDL)

TABLE_LABELS: dict[str, str] = {
    "meta": "数据库元信息（结构版本、创建时间）",
    "reports": "研究报告",
    "evidence": "证据链（逐条来源 / 时点 / 等级）",
    "quotes": "行情快照观测",
    "kline_bars": "日 K 线",
    "screener_runs": "选股批次",
    "screener_results": "选股结果明细",
    "alerts": "监控告警",
    "order_events": "订单与风控审计事件",
    "feedback": "社区反馈",
    "portfolios": "本地组合",
    "holdings": "组合持仓",
    "configs": "已保存配置",
    "health_events": "健康快照",
    "event_log": "统一事件流",
}

VIEW_DDL: dict[str, str] = {
    "v_quote_coverage": """CREATE VIEW IF NOT EXISTS v_quote_coverage AS
        SELECT symbol, metric, COUNT(*) AS observations, MAX(recorded_at) AS last_recorded_at
        FROM quotes GROUP BY symbol, metric""",
    "v_alert_by_symbol": """CREATE VIEW IF NOT EXISTS v_alert_by_symbol AS
        SELECT symbol, kind, COUNT(*) AS total, MAX(triggered_at) AS last_triggered_at
        FROM alerts GROUP BY symbol, kind""",
    "v_screener_latest": """CREATE VIEW IF NOT EXISTS v_screener_latest AS
        SELECT horizon, MAX(created_at) AS last_run, COUNT(*) AS runs
        FROM screener_runs GROUP BY horizon""",
    "v_kline_coverage": """CREATE VIEW IF NOT EXISTS v_kline_coverage AS
        SELECT symbol,
               COUNT(DISTINCT trade_date) AS bars,
               COUNT(*) AS rows_total,
               MIN(trade_date) AS first_date,
               MAX(trade_date) AS last_date,
               COUNT(DISTINCT source) AS sources
        FROM kline_bars GROUP BY symbol""",
}

VIEW_ORDER = tuple(VIEW_DDL)

INDEX_DDL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_evidence_report ON evidence(report_id)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_metric ON evidence(metric, source, as_of)",
    "CREATE INDEX IF NOT EXISTS idx_quotes_symbol_metric ON quotes(symbol, metric, as_of)",
    "CREATE INDEX IF NOT EXISTS idx_kline_symbol_date ON kline_bars(symbol, trade_date)",
    "CREATE INDEX IF NOT EXISTS idx_alerts_triggered ON alerts(triggered_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_order_events_time ON order_events(recorded_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_event_log_type ON event_log(event_type, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_screener_runs_time ON screener_runs(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_health_events_name ON health_events(name, recorded_at DESC)",
)

SCHEMA_SQL = "\n".join(
    [sql.strip() + ";" for sql in TABLE_DDL.values()]
    + [sql.strip() + ";" for sql in VIEW_DDL.values()]
    + [sql.strip() + ";" for sql in INDEX_DDL]
)

# 既有本地台账：导入时只读取，不改动源文件
LEGACY_FILES: dict[str, str] = {
    "portfolios": "portfolios.json",
    "feedback": "feedback.jsonl",
    "alerts": "alerts.jsonl",
    "broker_audit": "broker_audit.jsonl",
    "paper_orders": "paper_orders.jsonl",
    "manual_orders": "manual_orders.jsonl",
    "live_orders": "live_orders.jsonl",
    "configs": "monitor_rules.json",
    "monitor_seen": "monitor_seen.json",
}

_READ_ACTIONS = frozenset(
    action
    for action in (
        getattr(sqlite3, "SQLITE_SELECT", None),
        getattr(sqlite3, "SQLITE_READ", None),
        getattr(sqlite3, "SQLITE_FUNCTION", None),
        getattr(sqlite3, "SQLITE_RECURSIVE", None),
    )
    if action is not None
)
_DENIED_FUNCTIONS = frozenset({"load_extension", "writefile", "edit", "fts3_tokenizer"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _hash(*parts: Any) -> str:
    raw = "\x1f".join(str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:24]


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def _as_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "to_dict"):
        result = value.to_dict()
    elif isinstance(value, dict):
        result = dict(value)
    else:
        raise ValueError("记录必须是对象或实现 to_dict()")
    if not isinstance(result, dict):
        raise ValueError("记录必须是对象")
    return result


_SYMBOL_PATTERN = re.compile(
    r"^(?:(sh|sz|bj)[.\-_]?(\d{6})|(\d{6})[.\-_]?(sh|sz|bj)?)$", re.IGNORECASE
)


def _norm_date(value: Any) -> str | None:
    """把 date / datetime / '2026-11-27' / '20261127' 统一成 YYYY-MM-DD；不认识返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    if " " in text:
        text = text.split(" ", 1)[0]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return None


def _norm_kline_symbol(value: Any) -> str | None:
    """统一成 sh600519 / sz000001 / bj430047；无法判断交易所时返回 None。

    裸 6 位按板块前缀推断（60/68/9→sh，00/30/20→sz，43/83/87/88/4/8→bj）；
    000001 这类「上证指数 / 平安银行」重名必须由上游给出交易所前缀，否则会被推断成 sz。
    """
    text = str(value or "").strip().lower().replace(" ", "")
    if not text:
        return None
    match = _SYMBOL_PATTERN.match(text)
    if not match:
        return None
    prefix = match.group(1) or match.group(4)
    digits = match.group(2) or match.group(3)
    if prefix:
        return prefix.lower() + digits
    if digits.startswith(("60", "68", "9")):
        return "sh" + digits
    if digits.startswith(("00", "30", "20")):
        return "sz" + digits
    if digits.startswith(("43", "83", "87", "88", "4", "8")):
        return "bj" + digits
    return None


def resolve_db_path(path: str | Path | None = None) -> str:
    """返回数据库路径字符串；未指定时读环境变量，再回退到默认路径。"""
    return str(path if path is not None else os.getenv(DB_ENV, str(DEFAULT_DB_PATH)))


class LocalDatabase:
    """单一 SQLite 文件数据库；线程安全、可重复初始化、查询只读。"""

    def __init__(self, path: str | Path | None = None, *, auto_init: bool = True) -> None:
        raw = resolve_db_path(path)
        self.path: Path | None = None if raw == ":memory:" else Path(raw).expanduser()
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        if auto_init:
            try:
                self.initialize()
            except Exception:
                self.close()
                raise

    # ---------- 连接与结构 ----------
    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            if self.path is None:
                conn = sqlite3.connect(":memory:", check_same_thread=False, timeout=30)
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError:
                pass  # 内存库不支持 WAL，忽略即可
            self._conn = conn
        return self._conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def wal_size(self) -> int:
        """WAL 文件体积（字节）；不存在时为 0。"""
        if self.path is None:
            return 0
        wal = self.path.with_name(self.path.name + "-wal")
        try:
            return wal.stat().st_size
        except OSError:
            return 0

    def _checkpoint_wal(self) -> None:
        """尽量把 WAL 回并主库并截断；失败只忽略（只读库 / 并发读者）。"""
        try:
            with self._lock:
                conn = self._connect()
                if conn.in_transaction:
                    conn.commit()
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass

    def initialize(self) -> dict[str, Any]:
        """建表 / 幂等升级；返回结构版本与表数量。"""
        with self._lock:
            conn = self._connect()
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise ValueError(
                    f"数据库结构版本 {current} 高于当前程序支持的 {SCHEMA_VERSION}，请升级 OpenAlpha"
                )
            if current < SCHEMA_VERSION:
                # 视图是纯派生结构，重建无数据损失；用于修正聚合口径（如多源同日去重）
                for view in VIEW_ORDER:
                    conn.execute(f"DROP VIEW IF EXISTS {view}")
            conn.executescript(SCHEMA_SQL)
            if current < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('created_at', ?)",
                (_now(),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('disclaimer', ?)",
                (DB_DISCLAIMER,),
            )
            conn.commit()
        return {
            "schema_version": "openalpha.database/init-v1",
            "db_schema_version": SCHEMA_VERSION,
            "tables": len(TABLE_ORDER),
            "views": len(VIEW_ORDER),
            "path": self.display_path(),
        }

    def display_path(self) -> str:
        return ":memory:" if self.path is None else str(self.path)

    def _append_event(
        self, conn: sqlite3.Connection, event_type: str, payload: Any, source: str
    ) -> None:
        conn.execute(
            "INSERT INTO event_log (event_type, source, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (str(event_type), str(source), _json(payload), _now()),
        )

    def record_event(self, event_type: str, payload: Any, *, source: str = "openalpha") -> None:
        with self._transaction() as conn:
            self._append_event(conn, event_type, payload, source)

    # ---------- 写入：研究报告与证据链 ----------
    def save_report(self, report: Any, *, source: str = "openalpha.research") -> str:
        data = _as_dict(report)
        if not str(data.get("question") or "").strip():
            raise ValueError("报告必须带 question")
        payload = _json(data)
        rid = _hash("report", payload)
        findings = data.get("findings") or []
        evidence_rows: list[tuple[Any, ...]] = []
        for index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            for evidence in finding.get("evidence") or []:
                if not isinstance(evidence, dict):
                    continue
                ev_payload = _json(evidence)
                evidence_rows.append(
                    (
                        _hash("evidence", rid, index, ev_payload),
                        rid,
                        str(evidence.get("statement") or ""),
                        str(evidence.get("source") or "未标注来源"),
                        evidence.get("as_of"),
                        str(evidence.get("quality") or "unverified"),
                        evidence.get("metric"),
                        _float(evidence.get("value")),
                        evidence.get("unit"),
                        evidence.get("citation"),
                        ev_payload,
                    )
                )
        with self._transaction() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO reports
                (id, question, generated_at, as_of, findings_count, gaps_count, flags_count, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rid,
                    str(data.get("question") or ""),
                    data.get("generated_at"),
                    data.get("as_of"),
                    len(findings),
                    len(data.get("gaps") or []),
                    len(data.get("flags") or []),
                    payload,
                    _now(),
                ),
            )
            conn.executemany(
                """INSERT OR REPLACE INTO evidence
                (id, report_id, statement, source, as_of, quality, metric, value, unit, citation, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                evidence_rows,
            )
            self._append_event(
                conn,
                "report_saved",
                {"report_id": rid, "question": data.get("question"), "evidence": len(evidence_rows)},
                source,
            )
        return rid

    # ---------- 写入：行情证据 ----------
    def save_quote(self, symbol: str, evidence: Any, *, source: str | None = None) -> int:
        symbol = str(symbol or "").strip().upper()
        if not symbol:
            raise ValueError("symbol 不能为空")
        items = list(evidence or [])
        inserted = 0
        with self._transaction() as conn:
            for item in items:
                if not (hasattr(item, "to_dict") or isinstance(item, dict)):
                    continue
                data = _as_dict(item)
                metric = str(data.get("metric") or "").strip()
                if not metric:
                    continue  # 无指标的证据不进入行情表
                obs_source = str(data.get("source") or source or "未标注来源")
                value = _float(data.get("value"))
                as_of = data.get("as_of")
                quality = str(data.get("quality") or "unverified")
                statement = str(data.get("statement") or "")
                qid = _hash("quote", symbol, metric, str(value), obs_source, str(as_of), statement)
                cur = conn.execute(
                    """INSERT OR IGNORE INTO quotes
                    (id, symbol, metric, value, unit, source, as_of, quality, statement, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        qid, symbol, metric, value, data.get("unit"), obs_source,
                        as_of, quality, statement, _now(),
                    ),
                )
                inserted += cur.rowcount
            if inserted:
                self._append_event(
                    conn, "quote_saved",
                    {"symbol": symbol, "observations": inserted},
                    source or "quote_provider",
                )
        return inserted

    def save_kline(
        self,
        symbol: str,
        bars: Any,
        *,
        source: str,
        quality: str = "secondary",
        as_of: str | None = None,
    ) -> int:
        raw_symbol = str(symbol or "").strip()
        # A 股统一成 sh600519 / sz000001，避免裸 6 位与带前缀代码并存
        symbol = _norm_kline_symbol(raw_symbol) or raw_symbol.upper()
        if not symbol:
            raise ValueError("symbol 不能为空")
        src = str(source or "").strip() or "未标注来源"
        if quality not in SOURCE_QUALITY:
            raise ValueError(f"未知来源等级 {quality!r}")
        rows: list[tuple[Any, ...]] = []
        for bar in bars or []:
            if not isinstance(bar, dict):
                raise ValueError("每根 K 线必须是对象")
            trade_date = str(bar.get("date") or "").strip()
            if not trade_date:
                raise ValueError("每根 K 线必须带 date")
            rows.append(
                (
                    symbol, trade_date, src,
                    _float(bar.get("open")), _float(bar.get("high")),
                    _float(bar.get("low")), _float(bar.get("close")),
                    _float(bar.get("volume")), _float(bar.get("amount")),
                    as_of or trade_date, quality,
                )
            )
        if not rows:
            return 0
        inserted = 0
        with self._transaction() as conn:
            for row in rows:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO kline_bars
                    (symbol, trade_date, source, open, high, low, close, volume, amount, as_of, quality)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    row,
                )
                inserted += cur.rowcount
            if inserted:
                self._append_event(
                    conn, "kline_saved",
                    {"symbol": symbol, "bars": inserted, "source": src, "quality": quality},
                    src,
                )
        return inserted

    # ---------- 写入：批量导入本机行情库 ----------
    def import_kline_rows(
        self,
        rows: Any,
        *,
        source: str = LOCAL_KLINE_SOURCE,
        quality: str = "secondary",
        batch_size: int = 20000,
        replace: bool = False,
    ) -> dict[str, Any]:
        """把任意可迭代的日 K 字典批量写入 ``kline_bars``；幂等、可验证、不补造。

        每行接受 ``symbol``/``code`` 与 ``date``/``trade_date``；价格与成交量必须是
        有限数、OHLC 为正且 ``high >= low``，非法行只计入 ``skipped``，绝不用占位值
        补齐。同一 ``(symbol, trade_date, source)`` 重复写入默认被忽略，因此重复导入
        不会产生重复行；``replace=True`` 时改为覆盖同主键行，用于前复权价格重算后
        修正窗口内的历史值（此时 ``rows_written`` 含被覆盖的行）。
        """
        src = str(source or "").strip() or LOCAL_KLINE_SOURCE
        if quality not in SOURCE_QUALITY:
            raise ValueError(f"未知来源等级 {quality!r}")
        if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
            raise ValueError("batch_size 必须是正整数")

        read = skipped = written = 0
        symbols: set[str] = set()
        first_date: str | None = None
        last_date: str | None = None
        gaps: list[str] = []
        buffer: list[tuple[Any, ...]] = []
        verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"

        def flush(conn: sqlite3.Connection) -> int:
            if not buffer:
                return 0
            before = conn.total_changes
            conn.executemany(
                f"""{verb} INTO kline_bars
                (symbol, trade_date, source, open, high, low, close, volume, amount, as_of, quality)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                buffer,
            )
            changed = conn.total_changes - before
            buffer.clear()
            return changed

        with self._lock:
            conn = self._connect()
            previous_sync = int(conn.execute("PRAGMA synchronous").fetchone()[0])
            conn.execute("PRAGMA synchronous = OFF")  # 单次批量导入，减少 fsync 开销
            try:
                for item in rows:
                    read += 1
                    if not isinstance(item, dict):
                        skipped += 1
                        continue
                    symbol = _norm_kline_symbol(item.get("symbol") or item.get("code"))
                    trade_date = _norm_date(item.get("trade_date") or item.get("date"))
                    open_ = _float(item.get("open"))
                    high = _float(item.get("high"))
                    low = _float(item.get("low"))
                    close = _float(item.get("close"))
                    volume = _float(item.get("volume"))
                    amount = _float(item.get("amount"))
                    if symbol is None or trade_date is None:
                        skipped += 1
                        if len(gaps) < 20:
                            gaps.append(f"第 {read} 行缺少可识别代码或日期，已跳过")
                        continue
                    if (
                        None in (open_, high, low, close, volume)
                        or min(open_, high, low, close) <= 0
                        or high < low
                        or volume < 0
                    ):
                        skipped += 1
                        if len(gaps) < 20:
                            gaps.append(f"{symbol} {trade_date} 价格/成交量非法，已跳过（不补零）")
                        continue
                    buffer.append(
                        (
                            symbol, trade_date, src, open_, high, low, close,
                            volume, amount, trade_date, quality,
                        )
                    )
                    symbols.add(symbol)
                    if first_date is None or trade_date < first_date:
                        first_date = trade_date
                    if last_date is None or trade_date > last_date:
                        last_date = trade_date
                    if len(buffer) >= batch_size:
                        with self._transaction() as batch_conn:
                            written += flush(batch_conn)
                with self._transaction() as batch_conn:
                    written += flush(batch_conn)
                # 大表批量导入时把 WAL 回并主库，避免 WAL 涨到 GB 级拖慢查询；
                # 必须放在事务外执行，事务内的 checkpoint 会因表锁失败。
                self._checkpoint_wal()
            finally:
                conn.execute(f"PRAGMA synchronous = {previous_sync}")
        if written:
            self.record_event(
                "kline_import",
                {
                    "source": src,
                    "inserted": written,
                    "replace": bool(replace),
                    "symbols": len(symbols),
                    "first": first_date,
                    "last": last_date,
                },
                source=src,
            )
        return {
            "schema_version": "openalpha.database/kline-import-v1",
            "source": src,
            "quality": quality,
            "replace": bool(replace),
            "rows_read": read,
            "rows_inserted": written,
            "rows_written": written,
            "rows_skipped": skipped,
            "rows_duplicate": max(read - written - skipped, 0),
            "symbols": len(symbols),
            "first_date": first_date,
            "last_date": last_date,
            "gaps": gaps,
            "disclaimer": DB_DISCLAIMER,
        }

    def import_kline_parquet(
        self,
        path: Any,
        *,
        source: str = LOCAL_KLINE_SOURCE,
        quality: str = "secondary",
        symbols: Any = None,
        since: str | None = None,
        until: str | None = None,
        max_rows: int | None = None,
        batch_size: int = 20000,
        default_symbol: str | None = None,
        replace: bool = False,
    ) -> dict[str, Any]:
        """从 parquet 日 K（长表或单只宽表）流式导入；需要 pyarrow。

        只做「读取 + 校验 + 入库」，不修改源文件；``symbols`` / ``since`` /
        ``until`` / ``max_rows`` 用于限定范围，过滤掉的观测不会进入数据库。
        ``replace=True`` 覆盖同源同日行，用于前复权价格重算后的修正。
        """
        try:
            import pyarrow.parquet as pq
        except Exception as exc:  # pragma: no cover - 环境缺依赖
            raise RuntimeError(
                "读取本地 parquet 日 K 需要 pyarrow："
                "pip install 'openalpha[local-data]'，或改用项目内 .venv/bin/python 运行"
            ) from exc

        target = Path(str(path)).expanduser()
        if not target.is_file():
            raise ValueError(f"parquet 文件不存在：{target}")
        names = set(pq.read_schema(target).names)
        missing = {"date", "open", "high", "low", "close", "volume"} - names
        if missing:
            raise ValueError(f"{target.name} 缺少必要列：{', '.join(sorted(missing))}")
        if "code" not in names and not default_symbol:
            raise ValueError(f"{target.name} 无 code 列，需要显式提供 default_symbol")

        columns = [
            name
            for name in ("date", "open", "high", "low", "close", "volume", "amount", "code")
            if name in names
        ]
        if isinstance(symbols, str):
            symbols = [part for part in symbols.replace("，", ",").split(",") if part.strip()]
        wanted = {
            code for code in (_norm_kline_symbol(item) for item in (symbols or [])) if code
        } or None
        since_date = _norm_date(since) if since else None
        until_date = _norm_date(until) if until else None
        if since and since_date is None:
            raise ValueError("since 必须是 YYYY-MM-DD")
        if until and until_date is None:
            raise ValueError("until 必须是 YYYY-MM-DD")
        limit = None if max_rows is None else int(max_rows)
        if limit is not None and limit < 0:
            raise ValueError("max_rows 不能为负数")
        fallback = _norm_kline_symbol(default_symbol) if default_symbol else None

        def stream() -> Iterator[dict[str, Any]]:
            produced = 0
            parquet = pq.ParquetFile(target)
            for batch in parquet.iter_batches(batch_size=batch_size, columns=columns):
                for record in batch.to_pylist():
                    symbol = _norm_kline_symbol(record.get("code")) or fallback
                    trade_date = _norm_date(record.get("date"))
                    if wanted and symbol not in wanted:
                        continue
                    if since_date and (trade_date is None or trade_date < since_date):
                        continue
                    if until_date and (trade_date is None or trade_date > until_date):
                        continue
                    if limit is not None and produced >= limit:
                        return
                    produced += 1
                    yield {
                        "symbol": symbol,
                        "date": trade_date,
                        "open": record.get("open"),
                        "high": record.get("high"),
                        "low": record.get("low"),
                        "close": record.get("close"),
                        "volume": record.get("volume"),
                        "amount": record.get("amount"),
                    }

        result = self.import_kline_rows(
            stream(),
            source=source,
            quality=quality,
            batch_size=batch_size,
            replace=replace,
        )
        result["path"] = str(target)
        result["since"] = since_date
        result["until"] = until_date
        if result.get("inserted", 0) >= BULK_IMPORT_HINT_ROWS:
            try:
                result["db_bytes"] = Path(self.path).stat().st_size
            except OSError:
                result["db_bytes"] = None
            result["bulk"] = True
        return result

    def normalize_kline_symbols(self, *, dry_run: bool = False) -> dict[str, Any]:
        """把 ``kline_bars`` 中的裸 6 位代码改写成 sh/sz/bj 前缀形式。

        只改写能可靠推断交易所的代码；改写时用 ``INSERT OR IGNORE`` 合并到目标
        symbol，再删除旧行，因此同源同日的重复观测会被去重而不会覆盖已有数据。
        无法推断的代码原样保留并写入 ``gaps``。
        """
        legacy: list[str] = []
        plan: list[tuple[str, str]] = []
        gaps: list[str] = []
        migrated = 0
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                "SELECT DISTINCT symbol FROM kline_bars "
                "WHERE symbol NOT LIKE 'sh%' AND symbol NOT LIKE 'sz%' AND symbol NOT LIKE 'bj%' "
                "ORDER BY symbol"
            ).fetchall()
            legacy = [str(row[0]) for row in rows]
            for old in legacy:
                new = _norm_kline_symbol(old)
                if not new or new == old:
                    gaps.append(f"{old}：无法推断交易所前缀，保留原样")
                    continue
                plan.append((old, new))
            if dry_run:
                for old, _ in plan:
                    migrated += int(
                        conn.execute(
                            "SELECT COUNT(*) FROM kline_bars WHERE symbol = ?", (old,)
                        ).fetchone()[0]
                    )
            else:
                with self._transaction() as tx:
                    for old, new in plan:
                        count = int(
                            tx.execute(
                                "SELECT COUNT(*) FROM kline_bars WHERE symbol = ?", (old,)
                            ).fetchone()[0]
                        )
                        tx.execute(
                            """INSERT OR IGNORE INTO kline_bars
                            (symbol, trade_date, source, open, high, low, close, volume, amount, as_of, quality)
                            SELECT ?, trade_date, source, open, high, low, close, volume, amount, as_of, quality
                            FROM kline_bars WHERE symbol = ?""",
                            (new, old),
                        )
                        tx.execute("DELETE FROM kline_bars WHERE symbol = ?", (old,))
                        migrated += count
                    if plan:
                        self._append_event(
                            tx,
                            "kline_symbols_normalized",
                            {"migrated": migrated, "symbols": len(plan)},
                            "openalpha.database",
                        )
        return {
            "schema_version": "openalpha.database/normalize-kline-v1",
            "dry_run": dry_run,
            "legacy_symbols": len(legacy),
            "normalized_symbols": len(plan),
            "rows_migrated": migrated,
            "mapping": [f"{old}->{new}" for old, new in plan],
            "gaps": gaps,
            "disclaimer": DB_DISCLAIMER,
        }

    # ---------- 写入：选股 ----------
    def save_screener_run(self, outcome: Any, *, source: str = "openalpha.screener") -> str:
        data = _as_dict(outcome)
        payload = _json(data)
        rid = _hash("screener_run", payload)
        candidates = data.get("candidates") or []
        with self._transaction() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO screener_runs
                (id, horizon, as_of, universe_size, scored_count, selected_count, top_n, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rid, str(data.get("horizon") or "unknown"), data.get("as_of"),
                    data.get("universe_size"), data.get("scored_count"),
                    data.get("selected_count"), data.get("top_n"), payload, _now(),
                ),
            )
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                conn.execute(
                    """INSERT OR REPLACE INTO screener_results
                    (run_id, symbol, rank, score, status, confidence, selected, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rid, str(item.get("symbol") or ""), item.get("rank"),
                        _float(item.get("score")), item.get("status"), item.get("confidence"),
                        1 if item.get("selected") else 0, _json(item),
                    ),
                )
            self._append_event(
                conn, "screener_saved",
                {"run_id": rid, "horizon": data.get("horizon"), "candidates": len(candidates)},
                source,
            )
        return rid

    # ---------- 写入：台账类 ----------
    def save_alert(self, alert: Any, *, source: str = "openalpha.monitor") -> bool:
        data = _as_dict(alert)
        aid = str(data.get("id") or "").strip() or _hash("alert", _json(data))
        with self._transaction() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO alerts
                (id, rule_id, symbol, kind, level, message, value, threshold, triggered_at, source, as_of, quality)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    aid, data.get("rule_id"), data.get("symbol"), data.get("kind"),
                    data.get("level"), data.get("message"), _float(data.get("value")),
                    _float(data.get("threshold")), data.get("triggered_at"),
                    data.get("source"), data.get("as_of"), data.get("quality"),
                ),
            )
            inserted = cur.rowcount > 0
            if inserted:
                self._append_event(
                    conn, "alert_saved",
                    {"alert_id": aid, "symbol": data.get("symbol"), "kind": data.get("kind")},
                    source,
                )
        return inserted

    def save_alerts(self, alerts: Any, *, source: str = "openalpha.monitor") -> int:
        return sum(1 for item in (alerts or []) if self.save_alert(item, source=source))

    def save_order_event(self, payload: Any, *, source: str = "openalpha.broker") -> bool:
        data = _as_dict(payload)
        order = data.get("order") if isinstance(data.get("order"), dict) else {}
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        line = _json(data)
        oid = _hash("order_event", line)
        with self._transaction() as conn:
            cur = conn.execute(
                """INSERT OR IGNORE INTO order_events
                (id, event, order_id, client_order_id, status, symbol, side, quantity, price, broker, recorded_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    oid,
                    str(data.get("event") or "order_event"),
                    data.get("order_id") or result.get("order_id"),
                    data.get("client_order_id") or order.get("client_order_id") or result.get("client_order_id"),
                    data.get("status") or result.get("status"),
                    order.get("symbol"),
                    order.get("side"),
                    _float(order.get("quantity")),
                    _float(order.get("price")),
                    data.get("broker") or result.get("broker"),
                    data.get("submitted_at") or result.get("submitted_at") or _now(),
                    line,
                ),
            )
            inserted = cur.rowcount > 0
            if inserted:
                self._append_event(
                    conn, "order_event_saved",
                    {"event": data.get("event"), "status": data.get("status") or result.get("status")},
                    source,
                )
        return inserted

    def save_feedback(self, item: Any, *, source: str = "openalpha.feedback") -> bool:
        data = _as_dict(item)
        fid = str(data.get("id") or "").strip() or _hash("feedback", _json(data))
        with self._transaction() as conn:
            existed = conn.execute("SELECT 1 FROM feedback WHERE id = ?", (fid,)).fetchone() is not None
            conn.execute(
                """INSERT OR REPLACE INTO feedback
                (id, kind, status, reporter, target, content, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    fid, data.get("kind"), data.get("status"), data.get("reporter"),
                    data.get("target"), data.get("content"), data.get("created_at"), _json(data),
                ),
            )
            inserted = not existed
            if inserted:
                self._append_event(conn, "feedback_saved", {"feedback_id": fid}, source)
        return inserted

    def save_portfolio(self, item: Any, *, source: str = "openalpha.portfolio") -> bool:
        data = _as_dict(item)
        pid = str(data.get("id") or "").strip()
        if not pid:
            raise ValueError("组合必须带 id")
        holdings = data.get("holdings") or []
        with self._transaction() as conn:
            existed = conn.execute("SELECT 1 FROM portfolios WHERE id = ?", (pid,)).fetchone() is not None
            conn.execute(
                """INSERT OR REPLACE INTO portfolios (id, name, cash, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?)""",
                (pid, data.get("name"), _float(data.get("cash")), data.get("created_at"), _json(data)),
            )
            conn.execute("DELETE FROM holdings WHERE portfolio_id = ?", (pid,))
            for holding in holdings:
                if not isinstance(holding, dict):
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO holdings (portfolio_id, ticker, quantity, cost) VALUES (?, ?, ?, ?)",
                    (pid, str(holding.get("ticker") or ""), _float(holding.get("quantity")), _float(holding.get("cost"))),
                )
            inserted = not existed
            if inserted:
                self._append_event(conn, "portfolio_saved", {"portfolio_id": pid}, source)
        return inserted

    def delete_portfolio(self, portfolio_id: str) -> bool:
        with self._transaction() as conn:
            cur = conn.execute("DELETE FROM portfolios WHERE id = ?", (str(portfolio_id),))
            if cur.rowcount:
                self._append_event(conn, "portfolio_deleted", {"portfolio_id": str(portfolio_id)}, "openalpha.portfolio")
        return cur.rowcount > 0

    def save_config(self, name: str, payload: Any, *, source: str = "openalpha.config") -> bool:
        key = str(name or "").strip()
        if not key:
            raise ValueError("配置名不能为空")
        with self._transaction() as conn:
            existed = conn.execute("SELECT 1 FROM configs WHERE name = ?", (key,)).fetchone() is not None
            conn.execute(
                "INSERT OR REPLACE INTO configs (name, payload_json, updated_at) VALUES (?, ?, ?)",
                (key, _json(payload), _now()),
            )
            if not existed:
                self._append_event(conn, "config_saved", {"config": key}, source)
        return not existed

    def record_health(self, snapshot: Any, *, source: str = "openalpha.health") -> int:
        rows = [
            (
                str(item.get("name") or ""), item.get("kind"), item.get("status"),
                item.get("detail"), _float(item.get("latency_ms")), item.get("calls"),
                item.get("failures"), item.get("last_checked"), _now(),
            )
            for item in (snapshot or [])
            if isinstance(item, dict)
        ]
        if not rows:
            return 0
        with self._transaction() as conn:
            conn.executemany(
                """INSERT INTO health_events
                (name, kind, status, detail, latency_ms, calls, failures, checked_at, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
            self._append_event(conn, "health_snapshot", {"entries": len(rows)}, source)
        return len(rows)

    # ---------- 既有台账导入（非破坏性、幂等） ----------
    def import_legacy(
        self,
        root: str | Path | None = None,
        *,
        paths: dict[str, str | Path] | None = None,
    ) -> dict[str, Any]:
        """把既有 .openalpha JSON / JSONL 台账导入数据库；源文件只读、不删、不改。"""
        base = Path(root or Path.cwd()).resolve()
        overrides = {str(key): Path(value) for key, value in (paths or {}).items()}
        sources: dict[str, Path] = {
            name: overrides.get(name, base / ".openalpha" / filename)
            for name, filename in LEGACY_FILES.items()
        }
        imported: dict[str, dict[str, int]] = {}
        skipped: list[str] = []
        gaps: list[str] = []

        for name, path in sources.items():
            if not path.is_file():
                skipped.append(name)
                gaps.append(f"{name}：{path.name} 不存在，跳过（不创建占位数据）")
                continue
            rows = 0
            inserted = 0
            try:
                if path.suffix == ".jsonl":
                    records: list[Any] = []
                    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                        if not line.strip():
                            continue
                        try:
                            records.append(json.loads(line))
                        except json.JSONDecodeError as exc:
                            gaps.append(f"{name} 第 {number} 行损坏，已跳过：{exc}")
                    for record in records:
                        rows += 1
                        try:
                            if name == "alerts":
                                inserted += int(self.save_alert(record, source=f"legacy:{path.name}"))
                            elif name == "feedback":
                                inserted += int(self.save_feedback(record, source=f"legacy:{path.name}"))
                            else:
                                inserted += int(self.save_order_event(record, source=f"legacy:{path.name}"))
                        except (ValueError, TypeError) as exc:
                            gaps.append(f"{name} 第 {rows} 条记录格式非法：{exc}")
                else:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    if name == "portfolios" and isinstance(payload, dict):
                        for key, value in payload.items():
                            rows += 1
                            try:
                                record = dict(value) if isinstance(value, dict) else {}
                                record.setdefault("id", str(key))
                                inserted += int(self.save_portfolio(record, source=f"legacy:{path.name}"))
                            except (ValueError, TypeError) as exc:
                                gaps.append(f"{name} 记录 {key} 格式非法：{exc}")
                    else:
                        rows = 1
                        inserted += int(self.save_config(name, payload, source=f"legacy:{path.name}"))
            except (OSError, json.JSONDecodeError) as exc:
                gaps.append(f"{name} 读取失败：{exc}")
                skipped.append(name)
                continue
            imported[name] = {"rows": rows, "inserted": inserted}

        self.record_event("legacy_import", {"imported": imported, "skipped": skipped, "gaps": gaps}, source="openalpha.database")
        return {
            "schema_version": "openalpha.database/import-v1",
            "root": str(base),
            "sources": {name: str(path) for name, path in sources.items()},
            "imported": imported,
            "skipped": skipped,
            "gaps": gaps,
            "idempotent": True,
            "source_files_untouched": True,
            "disclaimer": DB_DISCLAIMER,
        }

    # ---------- 查询与元数据 ----------
    def query(
        self,
        sql: str,
        params: Any = None,
        *,
        limit: int = 200,
    ) -> dict[str, Any]:
        """执行单条只读 SQL；写入、DDL、附加库、多语句一律拒绝。"""
        statement = str(sql or "").strip().rstrip(";").strip()
        if not statement:
            raise ValueError("SQL 不能为空")
        if ";" in statement:
            raise ValueError("只允许执行单条只读语句")
        head = re.match(r"^([A-Za-z]+)", statement)
        keyword = head.group(1).upper() if head else ""
        if keyword not in ("SELECT", "WITH", "EXPLAIN", "VALUES"):
            raise ValueError(
                f"只读查询仅允许 SELECT / WITH / EXPLAIN / VALUES，收到 {keyword!r}"
            )
        forbidden = re.search(
            r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX|PRAGMA|TRIGGER)\b",
            statement,
            re.IGNORECASE,
        )
        if forbidden:
            raise ValueError(f"只读查询禁止出现 {forbidden.group(1).upper()} 语句")
        if params is None:
            bind: Any = ()
        elif isinstance(params, dict):
            bind = params
        elif isinstance(params, (list, tuple)):
            bind = tuple(params)
        else:
            raise ValueError("params 必须是数组或对象")
        cap = max(1, min(int(limit), MAX_QUERY_ROWS))

        with self._lock:
            conn = self._connect()
            conn.execute("PRAGMA query_only = ON")

            def authorizer(action: int, arg1: Any, arg2: Any, dbname: Any, trigger: Any) -> int:
                if action in _READ_ACTIONS:
                    if action == getattr(sqlite3, "SQLITE_FUNCTION", -1) and str(arg1 or "").lower() in _DENIED_FUNCTIONS:
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            conn.set_authorizer(authorizer)
            try:
                cursor = conn.execute(statement, bind)
                columns = [col[0] for col in cursor.description] if cursor.description else []
                raw = cursor.fetchmany(cap + 1)
            except sqlite3.Error as exc:
                # authorizer 拒绝与 SQL 执行错误统一收敛为输入错误，不泄露内部细节
                raise ValueError(f"只读查询被拒绝或执行失败：{exc}") from exc
            finally:
                conn.set_authorizer(None)
                conn.execute("PRAGMA query_only = OFF")

        def cell(value: Any) -> Any:
            if isinstance(value, (bytes, bytearray)):
                return value.decode("utf-8", errors="replace")
            return value

        truncated = len(raw) > cap
        rows = [
            {column: cell(value) for column, value in zip(columns, row)}
            for row in raw[:cap]
        ]
        return {
            "schema_version": "openalpha.database/query-v1",
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "max_rows": cap,
            "readonly": True,
            "disclaimer": DB_DISCLAIMER,
        }

    def tables(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            items: list[dict[str, Any]] = []
            for name in TABLE_ORDER:
                columns = [
                    {"name": row[1], "type": row[2], "pk": bool(row[5])}
                    for row in conn.execute(f"PRAGMA table_info({name})")
                ]
                found = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)
                ).fetchone()
                items.append(
                    {
                        "name": name,
                        "label": TABLE_LABELS.get(name, name),
                        "kind": "table",
                        "columns": columns,
                        "sql": found[0] if found else "",
                    }
                )
            for name in VIEW_ORDER:
                found = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='view' AND name=?", (name,)
                ).fetchone()
                items.append(
                    {
                        "name": name,
                        "label": "只读视图：" + name,
                        "kind": "view",
                        "columns": [],
                        "sql": found[0] if found else "",
                    }
                )
        return items

    def integrity_check(self, *, full: bool = True) -> dict[str, Any]:
        """运行完整性检查并把结果缓存到 ``meta``，供状态接口快速读取。

        大库（数百万行）上 ``integrity_check`` 需要数秒到十几秒，因此默认的
        ``stats()`` 只读缓存；只有显式调用本方法（或 ``db check``）才全库扫描。
        """
        pragma = "integrity_check" if full else "quick_check"
        with self._lock:
            rows = self._connect().execute(f"PRAGMA {pragma}").fetchall()
        detail = "; ".join(str(row[0]) for row in rows) or "无返回"
        result = {
            "ok": detail == "ok",
            "detail": detail,
            "pragma": pragma,
            "checked_at": _now(),
        }
        with self._transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('integrity', ?)",
                (_json(result),),
            )
        return result

    def cached_integrity(self) -> dict[str, Any]:
        """读取上一次完整性检查结果；从未检查时返回 ``ok=None``。"""
        with self._lock:
            row = self._connect().execute(
                "SELECT value FROM meta WHERE key = 'integrity'"
            ).fetchone()
        if row is not None:
            try:
                data = json.loads(str(row[0]))
            except (json.JSONDecodeError, TypeError):
                data = None
            if isinstance(data, dict) and "ok" in data:
                return data
        return {"ok": None, "detail": "尚未检查（运行 db check）", "checked_at": None}

    def stats(self, *, check_integrity: bool | str = False) -> dict[str, Any]:
        """库概览；``check_integrity`` 为 False 时只读缓存，避免热路径全库扫描。"""
        with self._lock:
            conn = self._connect()
            counts = {
                name: int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                for name in TABLE_ORDER
            }
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if check_integrity is True or check_integrity == "full":
            integrity = self.integrity_check(full=True)
        elif check_integrity == "quick":
            integrity = self.integrity_check(full=False)
        else:
            integrity = self.cached_integrity()
        size = self.path.stat().st_size if self.path is not None and self.path.exists() else 0
        return {
            "schema_version": "openalpha.database/v1",
            "path": self.display_path(),
            "size_bytes": size,
            "db_schema_version": version,
            "sqlite_version": sqlite3.sqlite_version,
            "tables": counts,
            "total_rows": sum(counts.values()),
            "table_count": len(TABLE_ORDER),
            "view_count": len(VIEW_ORDER),
            "integrity": integrity,
            "disclaimer": DB_DISCLAIMER,
        }

    def recent_events(self, limit: int = 30) -> list[dict[str, Any]]:
        cap = max(1, min(int(limit), MAX_QUERY_ROWS))
        with self._lock:
            rows = self._connect().execute(
                "SELECT * FROM event_log ORDER BY id DESC LIMIT ?", (cap,)
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["payload"] = json.loads(item.get("payload_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                item["payload"] = {}
            result.append(item)
        return result

    def export_json(self, path: str | Path) -> dict[str, Any]:
        target = Path(path).expanduser()
        if self.path is not None and target.resolve() == self.path.resolve():
            raise ValueError("导出路径不能与数据库文件相同")
        with self._lock:
            conn = self._connect()
            tables = {
                name: [dict(row) for row in conn.execute(f"SELECT * FROM {name}")]
                for name in TABLE_ORDER
            }
            views = {
                name: [dict(row) for row in conn.execute(f"SELECT * FROM {name}")]
                for name in VIEW_ORDER
            }
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        payload = {
            "schema_version": "openalpha.database/export-v1",
            "exported_at": _now(),
            "db_schema_version": version,
            "tables": tables,
            "views": views,
            "disclaimer": DB_DISCLAIMER,
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        os.replace(tmp, target)
        return {
            "schema_version": "openalpha.database/export-v1",
            "path": str(target),
            "bytes": target.stat().st_size,
            "tables": {name: len(rows) for name, rows in tables.items()},
            "disclaimer": DB_DISCLAIMER,
        }

    def vacuum(self) -> dict[str, Any]:
        with self._lock:
            if self.path is None:
                return {"vacuumed": False, "detail": "内存数据库无需 VACUUM", "size_bytes": 0}
            conn = self._connect()
            if conn.in_transaction:
                conn.commit()
            conn.execute("VACUUM")
        return {
            "vacuumed": True,
            "size_bytes": self.path.stat().st_size if self.path.exists() else 0,
        }

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> "LocalDatabase":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def open_database(path: str | Path | None = None) -> LocalDatabase:
    return LocalDatabase(path)


def scan_kline_parquet(path: Any) -> dict[str, Any]:
    """只读扫描 parquet 日 K：行数、列、代码数与日期范围；不写入任何数据。"""
    try:
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
    except Exception as exc:  # pragma: no cover - 环境缺依赖
        raise RuntimeError(
            "扫描 parquet 日 K 需要 pyarrow：pip install 'openalpha[local-data]'"
        ) from exc
    target = Path(str(path)).expanduser()
    if not target.is_file():
        raise ValueError(f"parquet 文件不存在：{target}")
    metadata = pq.ParquetFile(target).metadata
    schema = pq.read_schema(target)
    info: dict[str, Any] = {
        "schema_version": "openalpha.database/kline-scan-v1",
        "path": str(target),
        "rows": int(metadata.num_rows),
        "row_groups": int(metadata.num_row_groups),
        "size_bytes": target.stat().st_size,
        "columns": list(schema.names),
        "symbols": None,
        "first_date": None,
        "last_date": None,
        "disclaimer": DB_DISCLAIMER,
    }
    columns = [name for name in ("date", "code") if name in schema.names]
    if columns:
        table = pq.read_table(target, columns=columns)
        if "code" in table.column_names and table.num_rows:
            info["symbols"] = len(set(table["code"].to_pylist()))
        if "date" in table.column_names and table.num_rows:
            info["first_date"] = str(pc.min(table["date"]))[:10]
            info["last_date"] = str(pc.max(table["date"]))[:10]
    return info


__all__ = [
    "DB_ENV",
    "DEFAULT_DB_PATH",
    "LEGACY_FILES",
    "LOCAL_KLINE_SOURCE",
    "SCHEMA_VERSION",
    "LocalDatabase",
    "open_database",
    "resolve_db_path",
    "scan_kline_parquet",
]
