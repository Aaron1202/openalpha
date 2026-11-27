import tempfile
import unittest
from pathlib import Path

from openalpha.feedback import Feedback, FeedbackStore, render_issue


class FeedbackTests(unittest.TestCase):
    def test_roundtrip_and_issue_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = FeedbackStore(Path(tmp) / "feedback.jsonl")
            item = Feedback.create(
                kind="correction",
                content="某结论的数据时点应为 2026Q2",
                target="投研报告：估值",
                reporter="contributor-1",
            )
            store.add(item)
            loaded = store.get(item.id)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.content, item.content)
            body = render_issue(loaded)
            self.assertIn(item.id, body)
            self.assertIn("维护者检查清单", body)
            self.assertTrue(store.set_status(item.id, "triaged"))
            self.assertEqual(store.get(item.id).status, "triaged")

    def test_invalid_kind_rejected(self):
        with self.assertRaises(ValueError):
            Feedback.create(kind="unknown", content="x")


if __name__ == "__main__":
    unittest.main()
