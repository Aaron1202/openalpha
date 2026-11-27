"""数据源/能力健康度台账：记录最近一次调用结果，不做后台探针。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class HealthEntry:
    name: str
    kind: str
    status: str = "unknown"
    detail: str = ""
    last_checked: str | None = None
    latency_ms: float | None = None
    calls: int = 0
    failures: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "status": self.status,
            "detail": self.detail,
            "last_checked": self.last_checked,
            "latency_ms": self.latency_ms,
            "calls": self.calls,
            "failures": self.failures,
        }


class HealthTracker:
    """线程安全的内存态健康看板；进程重启后重置为 unknown。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, HealthEntry] = {}
        for name, kind in (
            ("local_notes", "tool"),
            ("calculator", "tool"),
            ("quant_engine", "tool"),
            ("trading_engine", "tool"),
            ("monitor_engine", "tool"),
            ("broker_guard", "tool"),
            ("screener_engine", "tool"),
            ("local_database", "tool"),
            ("cninfo_announcement", "provider"),
            ("eastmoney_quote", "provider"),
            ("eastmoney_kline", "provider"),
        ):
            self._entries[name] = HealthEntry(name=name, kind=kind)

    def record(
        self,
        name: str,
        *,
        ok: bool,
        detail: str = "",
        latency_ms: float | None = None,
        kind: str | None = None,
    ) -> None:
        with self._lock:
            entry = self._entries.get(name)
            if entry is None:
                entry = HealthEntry(name=name, kind=kind or "provider")
                self._entries[name] = entry
            elif kind:
                entry.kind = kind
            entry.status = "ok" if ok else "error"
            entry.detail = detail[:300]
            entry.last_checked = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if latency_ms is not None:
                entry.latency_ms = round(latency_ms, 2)
            entry.calls += 1
            if not ok:
                entry.failures += 1

    def mark_used(self, name: str, *, detail: str = "") -> None:
        with self._lock:
            entry = self._entries.get(name)
            if entry is None:
                return
            entry.status = "ok" if entry.status == "unknown" else entry.status
            entry.detail = detail or entry.detail
            entry.last_checked = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [entry.to_dict() for entry in self._entries.values()]


__all__ = ["HealthEntry", "HealthTracker"]
