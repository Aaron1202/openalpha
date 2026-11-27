"""反馈 issue 自动同步测试。"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from openalpha.cli import main
from openalpha.feedback import Feedback, FeedbackStore, render_issue
from openalpha.feedback.sync import status_from_labels, sync_issue

ISSUE_FORM_BODY = """### 反馈类型

correction

### 反馈内容

PE 时点应标注为 2026Q2

### 关联对象

投研报告：按给定输入计算 PE

### 提交者

alice
"""


def make_issue(
    number: int = 42,
    *,
    body: str | None = None,
    labels: list[str] | None = None,
    title: str = "[反馈] 数据时点问题",
    user: str = "alice",
) -> dict:
    return {
        "number": number,
        "title": title,
        "body": body if body is not None else ISSUE_FORM_BODY,
        "labels": [{"name": name} for name in (labels if labels is not None else ["feedback"])],
        "user": {"login": user},
        "html_url": f"https://github.com/Aaron1202/openalpha/issues/{number}",
    }


class IssueParsingTests(unittest.TestCase):
    def test_issue_form_is_synced(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            result = sync_issue(store, make_issue())
            self.assertEqual(result.action, "created")
            item = store.list()[0]
            self.assertEqual(item.kind, "correction")
            self.assertEqual(item.content, "PE 时点应标注为 2026Q2")
            self.assertEqual(item.target, "投研报告：按给定输入计算 PE")
            self.assertEqual(item.reporter, "alice")
            self.assertEqual(item.metadata["github_issue"], 42)

    def test_cli_exported_body_keeps_feedback_id(self):
        feedback = Feedback.create(
            kind="addition", content="补充一条来源", target="估值", reporter="bob"
        )
        issue = make_issue(
            body=render_issue(feedback), title="[反馈] 补充来源", user="unknown"
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            result = sync_issue(store, issue)
            self.assertEqual(result.action, "created")
            self.assertEqual(store.list()[0].id, feedback.id)
            self.assertEqual(store.list()[0].reporter, "bob")

    def test_non_feedback_issue_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            result = sync_issue(store, make_issue(labels=["bug"]))
            self.assertEqual(result.action, "skipped")
            self.assertEqual(store.list(), [])

    def test_unknown_kind_is_skipped(self):
        body = ISSUE_FORM_BODY.replace("correction", "unknown-kind")
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            result = sync_issue(store, make_issue(body=body))
            self.assertEqual(result.action, "skipped")
            self.assertIn("反馈类型", result.detail)

    def test_missing_content_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            result = sync_issue(store, make_issue(body="### 反馈类型\n\nbug\n"))
            self.assertEqual(result.action, "skipped")


class SyncLifecycleTests(unittest.TestCase):
    def test_repeated_event_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            self.assertEqual(sync_issue(store, make_issue()).action, "created")
            result = sync_issue(store, make_issue())
            self.assertEqual(result.action, "skipped")
            self.assertEqual(len(store.list()), 1)

    def test_status_label_updates_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            sync_issue(store, make_issue())
            result = sync_issue(
                store, make_issue(labels=["feedback", "status:fixed"]), "labeled"
            )
            self.assertEqual(result.action, "updated")
            self.assertEqual(store.list()[0].status, "fixed")

    def test_edited_event_updates_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            sync_issue(store, make_issue())
            body = ISSUE_FORM_BODY.replace("2026Q2", "2026Q3")
            result = sync_issue(store, make_issue(body=body), "edited")
            self.assertEqual(result.action, "updated")
            self.assertIn("2026Q3", store.list()[0].content)

    def test_opened_event_does_not_overwrite_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            sync_issue(store, make_issue())
            body = ISSUE_FORM_BODY.replace("2026Q2", "2026Q3")
            result = sync_issue(store, make_issue(body=body), "opened")
            self.assertEqual(result.action, "skipped")
            self.assertIn("2026Q2", store.list()[0].content)

    def test_status_from_labels(self):
        self.assertEqual(status_from_labels(["feedback"]), "open")
        self.assertEqual(
            status_from_labels(["feedback", "status:triaged"]), "triaged"
        )
        self.assertEqual(status_from_labels(["status:unknown"]), "open")


class CliSyncTests(unittest.TestCase):
    def test_cli_sync_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "feedback.jsonl"
            payload = Path(tmp) / "issue.json"
            payload.write_text(json.dumps(make_issue()), encoding="utf-8")
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(
                    [
                        "feedback-sync",
                        "--issue-json",
                        str(payload),
                        "--store",
                        str(store_path),
                    ]
                )
            self.assertEqual(code, 0)
            self.assertIn("created", buffer.getvalue())
            self.assertEqual(len(FeedbackStore(store_path).list()), 1)

    def test_cli_rejects_bad_json_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp) / "issue.json"
            payload.write_text("not-json", encoding="utf-8")
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(["feedback-sync", "--issue-json", str(payload)])
            self.assertEqual(code, 2)
            self.assertIn("无法读取", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
