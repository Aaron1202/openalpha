"""社区反馈的数据结构与 GitHub issue 渲染。"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

KINDS = ("correction", "addition", "data-source", "bug", "question")
STATUSES = ("open", "triaged", "accepted", "rejected", "fixed")


@dataclass
class Feedback:
    id: str
    created_at: str
    kind: str
    content: str
    target: str = ""
    reporter: str = "anonymous"
    status: str = "open"
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"未知反馈类型: {self.kind}；支持: {', '.join(KINDS)}")
        if self.status not in STATUSES:
            raise ValueError(f"未知状态: {self.status}")
        if not self.content.strip():
            raise ValueError("反馈内容不能为空")

    @classmethod
    def create(
        cls,
        *,
        kind: str,
        content: str,
        target: str = "",
        reporter: str = "anonymous",
        metadata: dict[str, Any] | None = None,
    ) -> "Feedback":
        return cls(
            id=uuid.uuid4().hex[:12],
            created_at=datetime.now(timezone.utc).isoformat(),
            kind=kind,
            content=content,
            target=target,
            reporter=reporter,
            metadata=metadata or {},
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Feedback":
        allowed = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in allowed})


def render_issue(feedback: Feedback) -> str:
    """生成可直接粘贴到 GitHub issue 的内容。"""
    labels = ", ".join(f"`{x}`" for x in (feedback.kind, feedback.status))
    lines = [
        f"# [{feedback.kind}] 社区反馈 {feedback.id}",
        "",
        "## 反馈内容",
        "",
        feedback.content,
        "",
        "## 关联对象",
        "",
        feedback.target or "_未指定_",
        "",
        "## 元数据",
        "",
        f"- 反馈 ID：{feedback.id}",
        f"- 提交时间（UTC）：{feedback.created_at}",
        f"- 提交者：{feedback.reporter}",
        f"- 标签建议：{labels}",
    ]
    if feedback.metadata:
        lines.append("- 附加信息：")
        lines.extend(f"  - `{k}`: {v}" for k, v in feedback.metadata.items())
    lines.extend(
        [
            "",
            "## 维护者检查清单",
            "",
            "- [ ] 该反馈是否涉及具体数字？若是，是否已核对来源与时点？",
            "- [ ] 是否可复现？请附上最小复现步骤。",
            "- [ ] 是否需要新增测试？",
            "- [ ] 是否更新文档/ROADMAP？",
            "",
        ]
    )
    return "\n".join(lines)
