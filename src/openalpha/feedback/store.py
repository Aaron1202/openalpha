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

    def _write(self, items: list[Feedback]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            "\n".join(json.dumps(x.to_dict(), ensure_ascii=False) for x in items) + "\n",
            encoding="utf-8",
        )

    def set_status(self, feedback_id: str, status: str) -> bool:
        return self.update(feedback_id, status=status)

    def update(self, feedback_id: str, **changes: object) -> bool:
        """更新一条反馈；未知字段被忽略，值仍经过 Feedback 校验。"""
        items = self.list()
        for index, item in enumerate(items):
            if item.id != feedback_id:
                continue
            data = item.to_dict()
            for key, value in changes.items():
                if key in Feedback.__dataclass_fields__:
                    data[key] = value
            items[index] = Feedback.from_dict(data)
            self._write(items)
            return True
        return False
