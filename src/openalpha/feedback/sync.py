"""把 GitHub 反馈 issue 同步为结构化台账条目。

支持两种正文：issue forms 模板生成的 ``### 标题`` 段落，以及 CLI
``issue-body`` 生成的 ``## 标题`` + ``- 键：值`` 元数据段落。同步按 issue
编号幂等：首次创建条目，后续事件更新内容或状态，不重复入账。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .schema import KINDS, STATUSES, Feedback
from .store import FeedbackStore

FEEDBACK_LABEL = "feedback"
STATUS_LABEL_PREFIX = "status:"
_EMPTY_MARKERS = {"", "_未指定_", "n/a", "none"}
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_META_LINE = re.compile(r"^-\s+([^：:]+)[：:]\s*(.*)$")
_TITLE_KIND = re.compile(r"\[([A-Za-z-]+)\]\s*社区反馈")


@dataclass(frozen=True)
class SyncResult:
    action: str
    detail: str


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text.lower() in _EMPTY_MARKERS else text


def _issue_labels(issue: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for item in issue.get("labels") or []:
        if isinstance(item, dict):
            labels.append(_clean(item.get("name")))
        else:
            labels.append(_clean(item))
    return [label for label in labels if label]


def _parse_body(body: str) -> dict[str, str]:
    """按 Markdown 标题切段；CLI 导出格式的元数据行单独提取。"""
    fields: dict[str, str] = {}
    heading: str | None = None
    buffer: list[str] = []
    for line in body.splitlines():
        match = _HEADING.match(line)
        if match:
            if heading:
                fields[heading] = "\n".join(buffer).strip()
            heading = match.group(1).strip()
            buffer = []
            continue
        if heading:
            meta = _META_LINE.match(line)
            if meta:
                fields[meta.group(1).strip()] = meta.group(2).strip()
                continue
            buffer.append(line)
    if heading:
        fields[heading] = "\n".join(buffer).strip()
    return fields


def status_from_labels(labels: list[str]) -> str:
    """从 ``status:*`` 标签读取状态；无有效标签时为 open。"""
    for label in labels:
        if not label.lower().startswith(STATUS_LABEL_PREFIX):
            continue
        candidate = label.split(":", 1)[1].strip().lower()
        if candidate in STATUSES:
            return candidate
    return "open"


def _find_by_issue(store: FeedbackStore, number: Any) -> Feedback | None:
    if number is None:
        return None
    for item in store.list():
        if item.metadata.get("github_issue") == number:
            return item
    return None


def sync_issue(
    store: FeedbackStore,
    issue: dict[str, Any],
    event_action: str = "opened",
) -> SyncResult:
    """把一条 issue 同步进台账；返回动作与说明。"""
    if not isinstance(issue, dict):
        return SyncResult("skipped", "issue payload 不是对象")

    labels = _issue_labels(issue)
    if FEEDBACK_LABEL not in labels:
        return SyncResult("skipped", f"issue 缺少 {FEEDBACK_LABEL} 标签")

    number = issue.get("number")
    if number is None:
        return SyncResult("skipped", "issue 缺少编号")

    body = str(issue.get("body") or "")
    fields = _parse_body(body)
    title_match = _TITLE_KIND.search(str(issue.get("title") or ""))
    body_match = _TITLE_KIND.search(body)
    kind = _clean(
        fields.get("反馈类型")
        or fields.get("kind")
        or (title_match.group(1) if title_match else "")
        or (body_match.group(1) if body_match else "")
    ).lower()
    if kind not in KINDS:
        return SyncResult("skipped", f"无法识别反馈类型 {kind!r}，请修正 issue 正文")

    content = _clean(fields.get("反馈内容") or fields.get("content"))
    if not content:
        return SyncResult("skipped", "issue 缺少反馈内容")

    target = _clean(fields.get("关联对象") or fields.get("target"))
    user = issue.get("user") or {}
    reporter = _clean(
        fields.get("提交者")
        or fields.get("reporter")
        or (user.get("login") if isinstance(user, dict) else "")
    ) or "anonymous"
    feedback_id = _clean(fields.get("反馈 ID") or fields.get("feedback_id"))
    status = status_from_labels(labels)
    existing = _find_by_issue(store, number)

    if existing is not None:
        changes: dict[str, Any] = {}
        if existing.status != status:
            changes["status"] = status
        if event_action in ("edited", "reopened"):
            for key, value in (
                ("content", content),
                ("target", target),
                ("reporter", reporter),
            ):
                if value and getattr(existing, key) != value:
                    changes[key] = value
        if not changes:
            return SyncResult("skipped", f"issue #{number} 无需更新")
        store.update(existing.id, **changes)
        return SyncResult("updated", f"issue #{number} 更新 {', '.join(changes)}")

    feedback = Feedback.create(
        kind=kind,
        content=content,
        target=target,
        reporter=reporter,
        metadata={
            "github_issue": number,
            "github_issue_url": _clean(issue.get("html_url")),
            "issue_title": _clean(issue.get("title")),
        },
    )
    if feedback_id:
        feedback.id = feedback_id
    feedback.status = status
    store.add(feedback)
    return SyncResult("created", f"issue #{number} 已入账，反馈 ID {feedback.id}")


__all__ = ["SyncResult", "status_from_labels", "sync_issue"]
