"""基于 JSONL 的本地反馈台账，可直接由 CI 导出为 GitHub issue。"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .schema import Feedback


class FeedbackStore:
    def __init__(self, path: str | Path | None = None) -> None:
        default = Path(".openalpha/feedback.jsonl")
        self.path = Path(path or os.getenv("OPENALPHA_FEEDBACK_FILE", str(default)))

    def add(self, feedback: Feedback) -> Feedback:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(feedback.to_dict(), ensure_ascii=False) + "\n")
        return feedback

    def list(self) -> list[Feedback]:
        if not self.path.exists():
            return []
        result: list[Feedback] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                result.append(Feedback.from_dict(json.loads(line)))
            except (json.JSONDecodeError, ValueError):
                continue  # 跳过损坏行，避免整个台账不可用
        return result

    def get(self, feedback_id: str) -> Feedback | None:
        for item in self.list():
            if item.id == feedback_id:
                return item
        return None

    def set_status(self, feedback_id: str, status: str) -> bool:
        items = self.list()
        for item in items:
            if item.id == feedback_id:
                item.status = status
                break
        else:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            "\n".join(json.dumps(x.to_dict(), ensure_ascii=False) for x in items) + "\n",
            encoding="utf-8",
        )
        return True
