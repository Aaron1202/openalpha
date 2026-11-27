"""本地研究笔记检索：社区贡献的笔记可作为证据进入报告。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..models import Evidence

_AS_OF = re.compile(r"^\s*as_of\s*:\s*(\S+)", re.MULTILINE)


class LocalNotesTool:
    name = "local_notes"
    description = "在 data/notes 下的 Markdown 笔记中按关键词检索，返回带文件路径的证据。"

    def __init__(self, root: str | Path = "data/notes") -> None:
        self.root = Path(root)

    def run(self, *, keywords: list[str], limit: int = 10, **_: Any) -> list[Evidence]:
        if not self.root.exists() or not keywords:
            return []
        needles = [k.strip().lower() for k in keywords if k.strip()]
        evidence: list[Evidence] = []
        for path in sorted(self.root.rglob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            match = _AS_OF.search(text)
            as_of = match.group(1) if match else datetime.fromtimestamp(
                path.stat().st_mtime, timezone.utc
            ).date().isoformat()
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if any(n in stripped.lower() for n in needles):
                    evidence.append(
                        Evidence(
                            statement=stripped[:500],
                            source=f"本地笔记 {path.as_posix()}",
                            as_of=as_of,
                            quality="secondary",
                        )
                    )
                    if len(evidence) >= limit:
                        return evidence
        return evidence
