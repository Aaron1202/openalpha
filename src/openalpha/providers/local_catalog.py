"""本地行情库 catalog：一次性把本机 parquet 日 K 归并成按标的切片的查询缓存。

为什么需要：选股 / 监控要按代码逐只取数，如果每次都在 provider 里把 10+ 个
parquet 全表读进 pandas，单只 5 秒起步、50 只候选就要几分钟。catalog 用
pyarrow 只读必要列，过滤后再合并去重，生成一个瘦身后的 parquet，之后按代码
切片读取是毫秒级。

约束（与项目红线一致）：
- catalog 只是本机数据的**索引镜像**，不新增、不推测任何价格；
- 原始 parquet 只读，绝不修改；
- catalog 自身记录每个代码的复权来源文件，取数时据此标注出处；
- catalog 不能覆盖原始数据更新的日期，过期就重建（或 ``--refresh``）。
"""

from __future__ import annotations

import os
from datetime import date as _date
from pathlib import Path
from typing import Any, Iterable

DEFAULT_CATALOG = ".openalpha/local_catalog.parquet"

#: 与 providers/local.py 的 _FILE_PRIORITY 保持一致（数字大者优先）
_FILE_PRIORITY = (
    ("full_kline_live", 120),
    ("full_kline_2025_2026", 90),
    ("full_kline_2026", 95),
    ("full_kline_2025", 80),
    ("full_kline", 60),
    ("tech_ext_kline", 50),
    ("tech_boards_kline", 50),
    ("tech_largecap", 55),
    ("traded_stocks_kline", 40),
    ("boards_kline_cache", 40),
    ("full_kline_no688", 30),
    ("full_kline_2022_2024h1", 20),
)

_COLUMNS = ("date", "open", "high", "low", "close", "volume")


def _priority(name: str) -> int:
    for prefix, value in _FILE_PRIORITY:
        if name.startswith(prefix):
            return value
    return 10


def _clean_code(raw: Any) -> str | None:
    text = str(raw or "").strip().lower()
    if not text:
        return None
    for sep in (".", "_", "-"):
        if sep in text:
            head, tail = text.split(sep, 1)
            text = (head + tail) if head[:2] in {"sh", "sz", "bj"} else (tail + head)
    if len(text) == 8 and text[:2] in {"sh", "sz", "bj"} and text[2:].isdigit():
        return text
    if len(text) == 6 and text.isdigit():
        prefix = "sh" if text.startswith(("60", "68", "9")) else "sz"
        return prefix + text
    return None


def catalog_path(project_root: str | os.PathLike[str] | None = None) -> Path:
    root = Path(project_root or os.environ.get("OPENALPHA_ROOT") or Path.cwd())
    return root / DEFAULT_CATALOG


def _source_files(data_root: Path) -> list[Path]:
    files = [p for p in data_root.glob("*.parquet") if p.is_file()]
    return sorted(files, key=lambda p: (-_priority(p.name), p.name))


def build_catalog(
    data_root: str | os.PathLike[str],
    out_path: str | os.PathLike[str],
    *,
    daily_dir: bool = True,
) -> dict[str, Any]:
    """合并全部长表/单只 parquet 成一份去重后的 catalog，返回统计信息。"""
    try:
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(f"构建 catalog 需要 pyarrow：{exc}") from exc

    root = Path(data_root).expanduser()
    if not root.is_dir():
        raise RuntimeError(f"本地行情库根目录不存在：{root}")

    parts: list[tuple[int, pa.Table]] = []
    skipped: list[str] = []
    for path in _source_files(root):
        try:
            schema = pq.read_schema(path)
        except Exception:
            skipped.append(path.name)
            continue
        names = set(schema.names)
        if not {"code", "date", "close"}.issubset(names):
            continue
        missing = [name for name in _COLUMNS if name not in names]
        if missing:
            skipped.append(f"{path.name}（缺列 {','.join(missing)}）")
            continue
        columns = list(_COLUMNS) + ["code"]
        partial = pq.read_table(path, columns=columns)
        # 写多个代码时以 append 方式落盘，读取会得到多个 row group：全量合并避免丢行
        table = partial.combine_chunks()
        table = table.set_column(
            table.column_names.index("code"),
            "code",
            pc.cast(table["code"], pa.large_string()).combine_chunks(),
        )
        # 代码清洗：主表统一成 sh600000 / sz000001
        cleaned = pa.array([_clean_code(v) for v in table["code"].to_pylist()], pa.large_string())
        table = table.set_column(table.column_names.index("code"), "code", cleaned)
        table = table.filter(pc.is_valid(table["code"]))
        if "amount" in names:
            amount = pq.read_table(path, columns=["amount"])["amount"].combine_chunks()
            table = table.append_column("amount", amount.cast(pa.float64(), safe=False))
        else:
            table = table.append_column("amount", pa.nulls(table.num_rows, pa.float64()))
        table = table.append_column(
            "src", pa.array([path.name] * table.num_rows, pa.large_string())
        )
        table = table.append_column(
            "prio", pa.array([_priority(path.name)] * table.num_rows, pa.int16())
        )
        # 统一列顺序与类型，便于 concat
        table = table.select(["date", "open", "high", "low", "close", "volume", "amount", "code", "src", "prio"])
        table = table.set_column(
            0, "date", table["date"].cast(pa.timestamp("us"), safe=False)
        )
        for name in ("open", "high", "low", "close", "volume", "amount"):
            table = table.set_column(
                table.column_names.index(name),
                name,
                table[name].cast(pa.float64(), safe=False),
            )
        parts.append((_priority(path.name), table))

    # 单只宽表目录
    daily = root / "daily"
    if daily_dir and daily.is_dir():
        for path in sorted(daily.glob("*.parquet")):
            stem = path.stem  # 000001_SZ
            code = _clean_code(stem.lower().replace("_", "."))
            if not code:
                continue
            try:
                daily_table = pq.read_table(path)
            except Exception:
                skipped.append(path.name)
                continue
            table = daily_table
            names = set(table.column_names)
            if not {"date", "close"}.issubset(names) or any(name not in names for name in _COLUMNS[:4] + ("volume",)):
                continue
            table = table.select(list(_COLUMNS) + (["amount"] if "amount" in names else []))
            if "amount" not in table.column_names:
                table = table.append_column("amount", pa.nulls(table.num_rows, pa.float64()))
            table = table.append_column("code", pa.array([code] * table.num_rows, pa.large_string()))
            table = table.append_column("src", pa.array([f"daily/{path.name}"] * table.num_rows, pa.large_string()))
            table = table.append_column("prio", pa.array([100] * table.num_rows, pa.int16()))
            table = table.select(["date", "open", "high", "low", "close", "volume", "amount", "code", "src", "prio"])
            table = table.set_column(0, "date", table["date"].cast(pa.timestamp("us"), safe=False))
            for name in ("open", "high", "low", "close", "volume", "amount"):
                table = table.set_column(
                    table.column_names.index(name), name, table[name].cast(pa.float64(), safe=False)
                )
            parts.append((100, table))

    if not parts:
        raise RuntimeError(f"{root} 下没有可用的长表行情 parquet（需要 code/date/OHLC/volume 列）")

    merged = pa.concat_tables([table for _, table in parts])
    # 同 (code,date) 多来源时保留优先级最高（src 次序）的那一行
    merged = merged.sort_by([("code", "ascending"), ("date", "ascending"), ("prio", "descending")])
    codes = merged["code"].to_pylist()
    dates = merged["date"].to_pylist()
    drop = bytearray(merged.num_rows)
    seen: set[tuple[str, Any]] = set()
    for index, (code, day) in enumerate(zip(codes, dates)):
        key = (code, day)
        if key in seen:
            drop[index] = 1  # 同一代码同一日已有更高优先级来源，丢弃后者
            continue
        seen.add(key)
    merged = merged.filter(pa.array([not flag for flag in drop], pa.bool_()))
    # 丢弃非法价格 / 量（不补零）
    prices = [merged[name] for name in ("open", "high", "low", "close")]
    valid = pc.and_(
        pc.and_(
            pc.and_(pc.greater(prices[0], 0), pc.greater(prices[1], 0)),
            pc.and_(pc.greater(prices[2], 0), pc.greater(prices[3], 0)),
        ),
        pc.and_(
            pc.greater_equal(merged["high"], merged["low"]),
            pc.greater_equal(merged["volume"], 0),
        ),
    )
    merged = merged.filter(pc.fill_null(valid, False))
    merged = merged.sort_by([("code", "ascending"), ("date", "ascending")])

    out = Path(out_path).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(merged, out, compression="zstd")
    unique_codes = sorted(set(merged["code"].to_pylist()))
    return {
        "catalog": str(out),
        "rows": merged.num_rows,
        "symbols": len(unique_codes),
        "first_date": str(min(merged["date"].to_pylist()))[:10] if merged.num_rows else None,
        "last_date": str(max(merged["date"].to_pylist()))[:10] if merged.num_rows else None,
        "sources": sorted({name for path in _source_files(root) for name in [path.name]}),
        "skipped": skipped,
    }


class LocalCatalog:
    """按代码切片读取 catalog；进程内缓存已读标的。"""

    quality = "secondary"
    source = "本机 quant parquet 行情库（catalog 镜像，第三方整理，需核实原文）"

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path).expanduser()
        if not self.path.is_file():
            raise FileNotFoundError(f"catalog 不存在：{self.path}（先运行 openalpha data --build）")
        self._frame = None
        self._series: dict[str, list[dict[str, Any]]] = {}

    # ---------- 数据帧 ----------
    def _load(self):
        if self._frame is None:
            import pyarrow.parquet as pq

            table = pq.read_table(self.path)
            if "src" in table.column_names:
                table = table.drop(["src", "prio"])
            self._frame = table.to_pandas()
        return self._frame

    def symbols(self) -> list[str]:
        frame = self._load()
        return sorted(frame["code"].unique())

    def latest_date(self) -> str | None:
        frame = self._load()
        if frame.empty:
            return None
        return str(frame["date"].max())[:10]

    def _slice(self, code: str) -> list[dict[str, Any]]:
        if code in self._series:
            return self._series[code]
        frame = self._load()
        rows = frame[frame["code"] == code]
        if rows.empty:
            raise KeyError(code)
        series = []
        for row in rows.sort_values("date").itertuples(index=False):
            amount = getattr(row, "amount", 0.0)
            try:
                amount = float(amount) if amount == amount else 0.0
            except (TypeError, ValueError):
                amount = 0.0
            series.append(
                {
                    "date": str(row.date)[:10],
                    "open": float(row.open),
                    "close": float(row.close),
                    "high": float(row.high),
                    "low": float(row.low),
                    "volume": float(row.volume),
                    "amount": amount,
                }
            )
        self._series[code] = series
        return series

    def fetch_series(self, ticker: str, limit: int = 120, as_of: str | None = None) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 10 <= limit <= 500:
            raise ValueError("limit 必须是 10 到 500 之间的整数")
        code = _clean_code(ticker) or ""
        if not code:
            raise KeyError(f"无法识别代码 {ticker!r}")
        series = self._slice(code)
        if as_of:
            cutoff = str(as_of)[:10]
            series = [bar for bar in series if bar["date"] <= cutoff]
            if not series:
                raise KeyError(f"{code} 在 {cutoff} 及之前没有日 K")
        return series[-limit:]

    def probe(self, ticker: str) -> dict[str, Any]:
        series = self.fetch_series(ticker, limit=500)
        return {
            "bars": len(series),
            "first": series[0]["date"],
            "last": series[-1]["date"],
            "last_close": series[-1]["close"],
        }


def catalog_is_fresh(path: Path, data_root: Path) -> bool:
    """catalog 比所有源文件都新才算新鲜。"""
    if not path.is_file():
        return False
    built = path.stat().st_mtime
    for candidate in _source_files(data_root):
        if candidate.stat().st_mtime > built:
            return False
    return True


def iter_known_codes(catalog_file: str | os.PathLike[str]) -> Iterable[str]:
    try:
        import pyarrow.parquet as pq

        column = pq.read_table(catalog_file, columns=["code"]).column("code").to_pylist()
    except Exception:
        return []
    return sorted(set(column))


__all__ = [
    "DEFAULT_CATALOG",
    "LocalCatalog",
    "build_catalog",
    "catalog_is_fresh",
    "catalog_path",
    "iter_known_codes",
]
