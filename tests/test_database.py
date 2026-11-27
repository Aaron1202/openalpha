"""本地 SQLite 数据库、CLI 与 Web 接口的回归测试。"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from openalpha import cli, monitor
from openalpha.database import (
    DB_ENV,
    LEGACY_FILES,
    SCHEMA_VERSION,
    LocalDatabase,
    resolve_db_path,
)
from openalpha.feedback import FeedbackStore
from openalpha.models import Evidence
from openalpha.portfolio import PortfolioStore
from openalpha.web import WebApp


def make_bars(count: int = 150) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    price = 100.0
    day = date(2025, 1, 1)
    for index in range(count):
        price *= 1.002
        out.append(
            {
                "date": day.isoformat(),
                "open": round(price * 0.999, 4),
                "close": round(price, 4),
                "high": round(price * 1.005, 4),
                "low": round(price * 0.995, 4),
                "volume": 1000 + index,
                "amount": round(price * 1000, 2),
            }
        )
        day += timedelta(days=1)
    return out


class FakeQuoteProvider:
    name = "fake_quote"
    source = "测试快照源"
    quality = "secondary"

    def fetch(self, ticker: str) -> list[Evidence]:
        return [
            Evidence(
                statement=f"{ticker} 最新价 1500.00",
                source=self.source,
                as_of="2026-11-28",
                metric="last_price",
                quality=self.quality,
                value=1500.0,
                unit="CNY",
            )
        ]


class FakeKlineProvider:
    name = "fake_kline"
    source = "测试日K源"
    quality = "secondary"

    def fetch_series(self, ticker: str, limit: int = 250) -> list[dict[str, object]]:
        return make_bars(limit)


class DatabaseSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-db-schema-")
        self.root = Path(self.tmp.name)
        self.db = LocalDatabase(self.root / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_initialize_creates_tables_views_and_meta(self) -> None:
        tables = {item["name"]: item for item in self.db.tables()}
        self.assertEqual(len(tables), 19)
        self.assertEqual(sum(1 for item in tables.values() if item["kind"] == "view"), 4)
        for name in ("reports", "evidence", "quotes", "kline_bars", "alerts", "event_log"):
            self.assertIn(name, tables)
            self.assertTrue(tables[name]["columns"])
        meta = self.db.query("SELECT key, value FROM meta ORDER BY key")["rows"]
        self.assertIn("schema_version", [row["key"] for row in meta])
        self.assertEqual(self.db.stats()["db_schema_version"], SCHEMA_VERSION)

    def test_initialize_is_idempotent(self) -> None:
        first = self.db.initialize()
        second = self.db.initialize()
        self.assertEqual(first["db_schema_version"], second["db_schema_version"])
        self.assertEqual(self.db.stats()["table_count"], 15)

    def test_schema_version_guard(self) -> None:
        path = self.root / "future.db"
        conn = sqlite3.connect(path)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            LocalDatabase(path)

    def test_resolve_db_path_env_override(self) -> None:
        with patch.dict(os.environ, {DB_ENV: "/tmp/env-openalpha.db"}):
            self.assertEqual(resolve_db_path(), "/tmp/env-openalpha.db")
        self.assertEqual(resolve_db_path("explicit.db"), "explicit.db")
        self.assertEqual(resolve_db_path(":memory:"), ":memory:")


class DatabaseWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-db-write-")
        self.root = Path(self.tmp.name)
        self.db = LocalDatabase(self.root / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_save_report_keeps_evidence_provenance(self) -> None:
        report = {
            "schema_version": "openalpha.report/v1",
            "question": "贵州茅台估值",
            "generated_at": "2026-11-28T00:00:00+00:00",
            "findings": [
                {
                    "statement": "PE 可计算",
                    "evidence": [
                        {
                            "id": "ev-1",
                            "statement": "价格 1472.36",
                            "source": "东方财富公开行情",
                            "as_of": "2026-11-27",
                            "quality": "secondary",
                            "metric": "last_price",
                            "value": 1472.36,
                            "unit": "CNY",
                            "citation": "东方财富公开行情（2026-11-27，非一手来源）",
                        }
                    ],
                }
            ],
            "gaps": ["缺少财报原文"],
            "flags": [],
            "conflicts": [],
        }
        rid = self.db.save_report(report)
        self.assertEqual(len(rid), 24)
        rows = self.db.query("SELECT * FROM reports")["rows"]
        self.assertEqual(rows[0]["question"], "贵州茅台估值")
        self.assertEqual(rows[0]["gaps_count"], 1)
        evidence = self.db.query("SELECT * FROM evidence")["rows"][0]
        self.assertEqual(evidence["source"], "东方财富公开行情")
        self.assertEqual(evidence["as_of"], "2026-11-27")
        self.assertEqual(evidence["quality"], "secondary")
        self.assertEqual(evidence["value"], 1472.36)
        self.assertEqual(evidence["report_id"], rid)

    def test_save_quote_from_evidence_objects_is_idempotent(self) -> None:
        items = [
            Evidence(
                statement="600519 最新价 1472.36",
                source="东方财富",
                as_of="2026-11-27",
                metric="last_price",
                quality="secondary",
                value=1472.36,
                unit="CNY",
            ),
            Evidence(
                statement="600519 涨跌幅 +0.23%",
                source="东方财富",
                as_of="2026-11-27",
                metric="change_percent",
                quality="secondary",
                value=0.0023,
            ),
        ]
        self.assertEqual(self.db.save_quote("600519", items), 2)
        self.assertEqual(self.db.save_quote("600519", items), 0)
        rows = self.db.query("SELECT * FROM quotes ORDER BY metric")["rows"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["source"] == "东方财富" for row in rows))
        self.assertTrue(all(row["as_of"] == "2026-11-27" for row in rows))

    def test_save_quote_rejects_empty_symbol(self) -> None:
        with self.assertRaises(ValueError):
            self.db.save_quote("", [])
        self.assertEqual(self.db.save_quote("600519", []), 0)

    def test_save_kline_dedup_and_validation(self) -> None:
        bars = make_bars(3)
        self.assertEqual(self.db.save_kline("600519", bars, source="测试日K源"), 3)
        self.assertEqual(self.db.save_kline("600519", bars, source="测试日K源"), 0)
        row = self.db.query("SELECT * FROM kline_bars ORDER BY trade_date LIMIT 1")["rows"][0]
        self.assertEqual(row["source"], "测试日K源")
        self.assertEqual(row["quality"], "secondary")
        self.assertIsNotNone(row["close"])
        with self.assertRaises(ValueError):
            self.db.save_kline("600519", [{"close": 1}], source="测试日K源")
        with self.assertRaises(ValueError):
            self.db.save_kline("600519", bars, source="测试日K源", quality="made-up")

    def test_save_screener_run(self) -> None:
        outcome = {
            "horizon": "short",
            "as_of": "2026-11-27",
            "universe_size": 3,
            "scored_count": 3,
            "selected_count": 1,
            "top_n": 3,
            "candidates": [
                {"symbol": "600519", "rank": 1, "score": 62.58, "status": "pass",
                 "confidence": "full", "selected": True}
            ],
        }
        rid = self.db.save_screener_run(outcome)
        runs = self.db.query("SELECT * FROM screener_runs")["rows"]
        self.assertEqual(runs[0]["id"], rid)
        results = self.db.query("SELECT * FROM screener_results")["rows"]
        self.assertEqual(results[0]["symbol"], "600519")
        self.assertEqual(results[0]["selected"], 1)

    def test_ledger_writes_and_idempotency(self) -> None:
        alert = {
            "id": "alert-1", "rule_id": "r1", "symbol": "600519", "kind": "day_change",
            "level": "intraday", "message": "涨幅越过 4%", "value": 4.2, "threshold": 4,
            "triggered_at": "2026-11-27T10:00:00+00:00", "source": "东方财富",
            "as_of": "2026-11-27", "quality": "secondary",
        }
        self.assertTrue(self.db.save_alert(alert))
        self.assertFalse(self.db.save_alert(alert))
        self.assertEqual(self.db.save_alerts([alert, {**alert, "id": "alert-2"}]), 1)
        order = {"event": "submit", "order": {"symbol": "600519", "side": "buy",
                 "quantity": 100, "price": 1472.36}, "result": {"status": "paper_filled"}}
        self.assertTrue(self.db.save_order_event(order))
        self.assertFalse(self.db.save_order_event(order))
        self.assertTrue(self.db.save_feedback({"id": "f1", "kind": "bug", "status": "open", "content": "x"}))
        self.assertFalse(self.db.save_feedback({"id": "f1", "kind": "bug", "status": "fixed", "content": "x"}))
        self.assertEqual(
            self.db.query("SELECT status FROM feedback WHERE id='f1'")["rows"][0]["status"], "fixed"
        )
        self.assertEqual(self.db.query("SELECT COUNT(*) AS n FROM alerts")["rows"][0]["n"], 2)

    def test_portfolio_and_config_and_health(self) -> None:
        self.assertTrue(self.db.save_portfolio({"id": "p1", "name": "核心仓", "cash": 10000,
                                               "holdings": [{"ticker": "600519", "quantity": 100, "cost": 1400}]}))
        self.assertFalse(self.db.save_portfolio({"id": "p1", "name": "核心仓", "cash": 10000,
                                                "holdings": []}))
        self.assertEqual(self.db.query("SELECT COUNT(*) AS n FROM holdings")["rows"][0]["n"], 0)
        self.assertTrue(self.db.delete_portfolio("p1"))
        self.assertFalse(self.db.delete_portfolio("p1"))
        self.assertTrue(self.db.save_config("monitor_rules", {"rules": []}))
        self.assertFalse(self.db.save_config("monitor_rules", {"rules": [1]}))
        self.assertEqual(self.db.record_health([{"name": "eastmoney_quote", "status": "ok", "calls": 3}]), 1)
        self.assertEqual(self.db.stats()["tables"]["health_events"], 1)

    def test_record_event_and_recent_events(self) -> None:
        self.db.record_event("manual_probe", {"note": "测试"}, source="unit_test")
        events = self.db.recent_events(5)
        self.assertEqual(events[0]["event_type"], "manual_probe")
        self.assertEqual(events[0]["source"], "unit_test")
        self.assertEqual(events[0]["payload"]["note"], "测试")


class DatabaseImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-db-import-")
        self.root = Path(self.tmp.name)
        self.local = self.root / ".openalpha"
        self.local.mkdir()
        self.db = LocalDatabase(self.root / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _seed(self) -> None:
        (self.local / "portfolios.json").write_text(
            json.dumps({"p1": {"id": "p1", "name": "核心仓", "cash": 10000,
                               "holdings": [{"ticker": "600519", "quantity": 100, "cost": 1400}]}}),
            encoding="utf-8",
        )
        (self.local / "alerts.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"id": "a1", "symbol": "600519", "kind": "day_change",
                                "triggered_at": "2026-11-27T10:00:00+00:00",
                                "source": "东方财富", "as_of": "2026-11-27", "quality": "secondary"}),
                    "BROKEN LINE",
                    json.dumps({"id": "a2", "symbol": "000858", "kind": "gap"}),
                ]
            ) + "\n",
            encoding="utf-8",
        )
        (self.local / "broker_audit.jsonl").write_text(
            json.dumps({"event": "preview", "approved": True,
                        "order": {"symbol": "600519", "side": "buy", "quantity": 100}}) + "\n",
            encoding="utf-8",
        )
        (self.local / "monitor_rules.json").write_text(
            json.dumps({"rules": [{"id": "r1", "symbol": "600519", "kind": "day_change", "threshold": 4}]}),
            encoding="utf-8",
        )

    def test_import_legacy_reads_files_without_modifying_them(self) -> None:
        self._seed()
        before = {name: (self.local / name).read_bytes() for name in LEGACY_FILES.values()
                  if (self.local / name).exists()}
        result = self.db.import_legacy(self.root)
        self.assertEqual(result["schema_version"], "openalpha.database/import-v1")
        self.assertEqual(result["imported"]["alerts"]["rows"], 2)
        self.assertEqual(result["imported"]["alerts"]["inserted"], 2)
        self.assertEqual(result["imported"]["broker_audit"]["inserted"], 1)
        self.assertTrue(result["source_files_untouched"])
        self.assertTrue(any("损坏" in gap for gap in result["gaps"]))
        self.assertIn("feedback", result["skipped"])
        for name, content in before.items():
            self.assertEqual((self.local / name).read_bytes(), content)
        row = self.db.query("SELECT source, as_of, quality FROM alerts WHERE id='a1'")["rows"][0]
        self.assertEqual(row["source"], "东方财富")
        self.assertEqual(row["quality"], "secondary")

    def test_import_legacy_is_idempotent(self) -> None:
        self._seed()
        first = self.db.import_legacy(self.root)
        second = self.db.import_legacy(self.root)
        self.assertEqual(first["imported"]["alerts"]["inserted"], 2)
        self.assertEqual(second["imported"]["alerts"]["inserted"], 0)
        self.assertEqual(second["imported"]["broker_audit"]["inserted"], 0)
        self.assertEqual(self.db.stats()["tables"]["alerts"], 2)
        self.assertEqual(self.db.stats()["tables"]["portfolios"], 1)

    def test_import_legacy_missing_root_reports_gaps(self) -> None:
        result = self.db.import_legacy(self.root / "does-not-exist")
        self.assertEqual(len(result["skipped"]), len(LEGACY_FILES))
        self.assertEqual(len(result["gaps"]), len(LEGACY_FILES))
        self.assertEqual(result["imported"], {})


class DatabaseQueryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-db-query-")
        self.db = LocalDatabase(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_readonly_queries_with_params_and_views(self) -> None:
        self.db.save_config("probe", {"n": 3})
        result = self.db.query("SELECT name FROM configs WHERE name = ?", ["probe"])
        self.assertEqual(result["rows"], [{"name": "probe"}])
        self.assertTrue(result["readonly"])
        self.assertEqual(self.db.query("VALUES (1, 2)")["rows"][0]["column1"], 1)
        with_cte = self.db.query("WITH c AS (SELECT COUNT(*) AS n FROM configs) SELECT n FROM c")
        self.assertEqual(with_cte["rows"][0]["n"], 1)
        view = self.db.query("SELECT * FROM v_alert_by_symbol")
        self.assertIn("total", view["columns"])

    def test_write_statements_are_rejected(self) -> None:
        statements = [
            "INSERT INTO meta VALUES ('x','y')",
            "UPDATE meta SET value='y'",
            "DELETE FROM meta",
            "DROP TABLE meta",
            "ALTER TABLE meta ADD COLUMN extra TEXT",
            "CREATE TABLE evil (x INTEGER)",
            "REPLACE INTO meta VALUES ('x','y')",
            "ATTACH DATABASE '/tmp/x.db' AS other",
            "VACUUM",
            "PRAGMA user_version = 9",
            "SELECT 1; SELECT 2",
            "SELECT load_extension('x')",
        ]
        for statement in statements:
            with self.subTest(statement=statement):
                with self.assertRaises(ValueError):
                    self.db.query(statement)
        self.assertEqual(self.db.query("SELECT COUNT(*) AS n FROM meta")["rows"][0]["n"], 3)

    def test_query_error_does_not_break_later_writes(self) -> None:
        with self.assertRaises(ValueError):
            self.db.query("SELECT * FROM no_such_table")
        self.assertTrue(self.db.save_config("after_error", {"ok": True}))

    def test_limit_truncation(self) -> None:
        for index in range(6):
            self.db.record_event("bulk", {"i": index})
        result = self.db.query("SELECT * FROM event_log ORDER BY id", limit=3)
        self.assertEqual(result["row_count"], 3)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["max_rows"], 3)


class DatabaseMaintenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-db-maint-")
        self.root = Path(self.tmp.name)
        self.db = LocalDatabase(self.root / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_stats_tables_and_integrity(self) -> None:
        stats = self.db.stats(check_integrity="quick")
        self.assertEqual(stats["schema_version"], "openalpha.database/v1")
        self.assertEqual(stats["table_count"], 15)
        self.assertEqual(stats["view_count"], 4)
        self.assertTrue(stats["integrity"]["ok"])
        self.assertGreater(stats["size_bytes"], 0)
        self.assertEqual(len(self.db.tables()), 19)

    def test_export_json(self) -> None:
        self.db.save_feedback({"id": "f1", "kind": "bug", "content": "x"})
        target = self.root / "export.json"
        result = self.db.export_json(target)
        self.assertEqual(result["tables"]["feedback"], 1)
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], "openalpha.database/export-v1")
        self.assertEqual(payload["tables"]["feedback"][0]["id"], "f1")
        with self.assertRaises(ValueError):
            self.db.export_json(self.root / "test.db")

    def test_vacuum_file_and_memory(self) -> None:
        result = self.db.vacuum()
        self.assertTrue(result["vacuumed"])
        memory = LocalDatabase(":memory:")
        try:
            self.assertFalse(memory.vacuum()["vacuumed"])
        finally:
            memory.close()


class WebDatabaseApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-web-db-")
        self.root = Path(self.tmp.name)
        self.local = self.root / ".openalpha"
        self.local.mkdir()
        self.db = LocalDatabase(self.local / "test.db")
        self.app = WebApp(
            root=self.root,
            db=self.db,
            quote_provider=FakeQuoteProvider(),
            kline_provider=FakeKlineProvider(),
            feedback_store=FeedbackStore(self.local / "feedback.jsonl"),
            portfolio_store=PortfolioStore(self.local / "portfolios.json"),
            alert_store=monitor.AlertStore(self.local / "alerts.jsonl"),
            seen_store=monitor.SeenStore(self.local / "seen.json"),
        )

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_status_tables_events_and_check(self) -> None:
        status, payload = self.app.api("GET", "/api/db/status")
        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["table_count"], 15)
        self.assertIn("event_log", payload["table_labels"])
        status, tables = self.app.api("GET", "/api/db/tables")
        self.assertEqual(len(tables["items"]), 19)
        status, events = self.app.api("GET", "/api/db/events?limit=5")
        self.assertTrue(events["enabled"])
        status, check = self.app.api("GET", "/api/db/check")
        self.assertTrue(check["ok"])

    def test_query_endpoint_and_error_mapping(self) -> None:
        status, payload = self.app.api(
            "POST", "/api/db/query", json.dumps({"sql": "SELECT 7 AS answer"}).encode()
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["rows"], [{"answer": 7}])
        self.assertTrue(payload["readonly"])
        status, payload = self.app.api(
            "POST", "/api/db/query", json.dumps({"sql": "DELETE FROM meta"}).encode()
        )
        self.assertEqual(status, 400)
        self.assertIn("只读查询", payload["error"])
        status, payload = self.app.api(
            "POST", "/api/db/query", json.dumps({"sql": "SELECT * FROM nope"}).encode()
        )
        self.assertEqual(status, 400)

    def test_import_export_check_snapshot_and_vacuum(self) -> None:
        (self.local / "alerts.jsonl").write_text(
            json.dumps({"id": "a1", "symbol": "600519", "kind": "gap",
                        "triggered_at": "2026-11-27T00:00:00+00:00"}) + "\n",
            encoding="utf-8",
        )
        status, payload = self.app.api("POST", "/api/db/import", b"{}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["imported"]["alerts"]["inserted"], 1)
        status, payload = self.app.api("POST", "/api/db/export", b"{}")
        self.assertEqual(status, 200)
        self.assertTrue((self.root / ".openalpha" / "openalpha-export.json").is_file())
        status, payload = self.app.api(
            "POST", "/api/db/export", json.dumps({"out": "../../evil.json"}).encode()
        )
        self.assertEqual(status, 400)
        self.assertIn("目录穿越", payload["error"])
        status, payload = self.app.api("POST", "/api/db/snapshot-health", b"{}")
        self.assertEqual(status, 200)
        self.assertGreater(payload["recorded"], 0)
        status, payload = self.app.api("POST", "/api/db/check", b"{}")
        self.assertTrue(payload["ok"])
        status, payload = self.app.api("POST", "/api/db/vacuum", b"{}")
        self.assertTrue(payload["vacuumed"])

    def test_disabled_database_is_reported_cleanly(self) -> None:
        app = WebApp(root=self.root, quote_provider=FakeQuoteProvider())
        status, payload = app.api("GET", "/api/db/status")
        self.assertEqual(status, 200)
        self.assertFalse(payload["enabled"])
        self.assertIn("--no-db", payload["hint"])
        status, payload = app.api("POST", "/api/db/query", b"{}")
        self.assertEqual(status, 400)
        status, payload = app.api("GET", "/api/overview")
        self.assertFalse(payload["database"]["enabled"])

    def test_key_actions_mirror_into_database(self) -> None:
        self.app.api(
            "POST", "/api/research",
            json.dumps({"question": "测试报告", "numbers": {"pe": {"price": 10, "eps": 0.5}}}).encode(),
        )
        self.app.api("GET", "/api/quote?ticker=600519")
        self.app.api(
            "POST", "/api/screener/run",
            json.dumps({"symbols": "600519", "horizon": "short", "limit": 3,
                        "kline_limit": 150, "use_quote": True}).encode(),
        )
        self.app.api("POST", "/api/portfolios", json.dumps({"name": "核心仓", "cash": 10000}).encode())
        self.app.api("POST", "/api/feedback", json.dumps({"kind": "bug", "content": "x"}).encode())
        counts = self.db.stats()["tables"]
        self.assertEqual(counts["reports"], 1)
        self.assertGreaterEqual(counts["evidence"], 1)
        self.assertGreaterEqual(counts["quotes"], 2)
        self.assertEqual(counts["kline_bars"], 150)
        self.assertEqual(counts["screener_runs"], 1)
        self.assertEqual(counts["portfolios"], 1)
        self.assertEqual(counts["feedback"], 1)
        status, overview = self.app.api("GET", "/api/overview")
        self.assertTrue(overview["database"]["enabled"])
        self.assertEqual(overview["counts"]["db_tables"], 15)
        self.assertIn("本地 SQLite 数据库", "".join(overview["capabilities"]))

    def test_static_assets_expose_database_tab(self) -> None:
        status, html, _ = self.app.static("/")
        self.assertEqual(status, 200)
        for marker in (b'data-tab="database"', b'id="tab-database"', b'id="db-query-form"'):
            self.assertIn(marker, html)
        status, script, _ = self.app.static("/static/app.js")
        for marker in (b"renderDbStatus", b"loadDbTables", b"'database'"):
            self.assertIn(marker, script)
        status, css, _ = self.app.static("/static/style.css")
        self.assertIn(b".db-actions", css)


class CliDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="oa-cli-db-")
        self.root = Path(self.tmp.name)
        self.db_path = str(self.root / "test.db")
        self.local = self.root / ".openalpha"
        self.local.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, *argv: str) -> tuple[int, str]:
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["db", *argv, "--db", self.db_path])
        return code, output.getvalue()

    def test_cli_init_status_tables_and_query(self) -> None:
        code, text = self._run("init")
        self.assertEqual(code, 0)
        self.assertIn("已就绪", text)
        code, text = self._run("status")
        self.assertEqual(code, 0)
        self.assertIn(f"结构版本 {SCHEMA_VERSION}", text)
        code, text = self._run("tables")
        self.assertIn("event_log", text)
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["db", "query", "SELECT 9 AS answer", "--db", self.db_path])
        self.assertEqual(code, 0)
        self.assertIn("9", output.getvalue())

    def test_cli_import_export_check_and_events(self) -> None:
        (self.local / "alerts.jsonl").write_text(
            json.dumps({"id": "a1", "symbol": "600519", "kind": "gap",
                        "triggered_at": "2026-11-27T00:00:00+00:00"}) + "\n",
            encoding="utf-8",
        )
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["db", "import", "--root", str(self.root), "--db", self.db_path])
        self.assertEqual(code, 0)
        self.assertIn("alerts", output.getvalue())
        code, text = self._run("check")
        self.assertEqual(code, 0)
        self.assertIn("完整性：ok", text)
        out = str(self.root / "export.json")
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["db", "export", "--out", out, "--db", self.db_path])
        self.assertEqual(code, 0)
        self.assertTrue(Path(out).is_file())
        code, text = self._run("events", "--limit", "5")
        self.assertEqual(code, 0)
        self.assertIn("legacy_import", text)

    def test_cli_rejects_write_query(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli.main(["db", "query", "INSERT INTO meta VALUES ('x','y')", "--db", self.db_path])
        self.assertEqual(code, 2)
        self.assertIn("只读查询", output.getvalue())


if __name__ == "__main__":
    unittest.main()
