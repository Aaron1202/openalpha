"""股票池默认读取：把脚本构建的候选池作为回测 / 选股的默认标的。

约定：

- 池文件是 ``<root>/out/pool/pool_<horizon>_*.json``，由 ``scripts/build_pool.py`` 生成；
- 找不到对应周期的池时**明确报错**，不静默回退成全市场，也不臆造代码；
- 返回的元数据带 ``path / horizon / as_of / source / quality``，随结果与证据链输出，
  便于核验回测跑的是哪天、哪套规则筛出的池。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

POOL_DIR = Path("out") / "pool"
POOL_SCHEMA = "openalpha.pool/v1"


class PoolUnavailable(FileNotFoundError):
    """本地股票池不存在或不可读。"""


def pool_files(root: str | os.PathLike[str] | None = None, horizon: str | None = None) -> list[Path]:
    """列出池文件，按文件名倒序（日期越新越靠前）。"""
    base = Path(root or os.getenv("OPENALPHA_ROOT") or Path.cwd()).expanduser()
    directory = base / POOL_DIR
    if not directory.is_dir():
        return []
    pattern = f"pool_{horizon}_*.json" if horizon else "pool_*.json"
    return sorted(directory.glob(pattern), reverse=True)


def load_pool(path: str | os.PathLike[str]) -> dict[str, Any]:
    """读取并校验一个池文件；失败抛 :class:`PoolUnavailable`。"""
    import json

    target = Path(path).expanduser()
    if not target.is_file():
        raise PoolUnavailable(f"股票池文件不存在：{target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PoolUnavailable(f"股票池文件不可读：{target}（{exc}）") from exc
    if not isinstance(data, dict) or data.get("schema_version") != POOL_SCHEMA:
        raise PoolUnavailable(f"股票池结构不符合 {POOL_SCHEMA}：{target}")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise PoolUnavailable(f"股票池没有标的：{target}")
    return data


def pool_symbols(data: dict[str, Any], limit: int | None = None) -> list[str]:
    """从池内容提取去重后的代码，保持排名顺序。"""
    out: list[str] = []
    seen: set[str] = set()
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        out.append(symbol)
        if limit is not None and len(out) >= limit:
            break
    return out


def default_symbols(
    horizon: str = "short",
    *,
    root: str | os.PathLike[str] | None = None,
    path: str | os.PathLike[str] | None = None,
    limit: int | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """返回默认标的与池元数据。``path`` 显式指定时不做周期匹配。"""
    from .screener import HORIZONS

    if horizon not in HORIZONS:
        raise ValueError(f"未知周期 {horizon!r}；可选：{', '.join(HORIZONS)}")
    if path is not None:
        target = Path(path).expanduser()
    else:
        candidates = pool_files(root, horizon)
        if not candidates:
            found = sorted(
                {
                    match.group(1)
                    for item in pool_files(root)
                    if (match := re.match(r"pool_(.+)_\d{8}\.json$", item.name))
                }
            )
            raise PoolUnavailable(
                f"未找到 {horizon} 周期股票池（out/pool/pool_{horizon}_*.json）；"
                f"现有周期：{', '.join(found) if found else '无'}；"
                "请先运行 scripts/build_pool.py，或显式提供 --symbols / --pool"
            )
        target = candidates[0]

    data = load_pool(target)
    symbols = pool_symbols(data, limit=limit)
    if not symbols:
        raise PoolUnavailable(f"股票池没有可识别代码：{target}")
    source_info = data.get("data_source") or {}
    meta = {
        "path": str(target),
        "horizon": str(data.get("horizon") or horizon),
        "requested_horizon": horizon,
        "as_of": data.get("as_of"),
        "count": len(symbols),
        "universe": (data.get("stats") or {}).get("universe"),
        "source": source_info.get("source") or "本机 quant parquet 行情库（第三方整理，需核实原文）",
        "quality": source_info.get("quality") or "secondary",
        "generated_at": data.get("generated_at"),
        "fallback": str(data.get("horizon") or horizon) != horizon,
    }
    return symbols, meta


def describe_pool(meta: dict[str, Any] | None) -> str:
    """给 CLI 输出的一行摘要。"""
    if not meta:
        return "未使用股票池"
    text = (
        f"股票池 {meta['path']}（{meta['horizon']} · {meta['count']} 只 · "
        f"数据时点 {meta.get('as_of') or '缺失'}）"
    )
    if meta.get("fallback"):
        text += f"（注意：请求 {meta['requested_horizon']} 无对应池，已用 {meta['horizon']} 池）"
    return text


__all__ = [
    "POOL_DIR",
    "POOL_SCHEMA",
    "PoolUnavailable",
    "default_symbols",
    "describe_pool",
    "load_pool",
    "pool_files",
    "pool_symbols",
]
