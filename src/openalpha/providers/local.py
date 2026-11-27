"""本地行情库 provider：读本机 quant 数据目录里的 parquet 日 K，不联网、不内置任何数字。

用途：让选股 / 量化 / 监控在无网络或需要离线复算时使用本机已有行情。
来源等级固定为 secondary（第三方整理数据，需核实原文），符合项目来源等级契约；
数据缺口只返回空、由上层写缺口，绝不回退成占位价格。

目录约定（默认 ~/.openclaw/workspace/quant/data）：
- ``full_kline*.parquet`` / ``*_kline*.parquet``：长表，列含
  ``date, open, high, low, close, volume, code``，``code`` 形如 ``sh600000``；
- ``daily/<CODE>_<EX>.parquet``：单只宽表，列含 ``date, open, high, low, close, volume[, amount]``。

环境变量：``OPENALPHA_LOCAL_DATA`` 覆盖数据根目录。
同一 (code, date) 多文件出现时按文件优先级去重，日 K 升序返回。
"""

from __future__ import annotations

import os
from datetime import date as _date
from pathlib import Path
from typing import Any

from ..models import Evidence
from .base import DataUnavailable

DEFAULT_DATA_ROOT = Path.home() / ".openclaw" / "workspace" / "quant" / "data"

#: 单文件优先级（数字大者优先）；full_kline_2026 覆盖全市场且更新到最新
_FILE_PRIORITY = (
    ("full_kline_live", 120),
    ("full_kline_2025_2026", 90),
    ("full_kline_2026", 95),
    ("full_kline_2025", 80),
    ("full_kline", 60),
    ("tech_ext_kline", 50),
    ("tech_boards_kline", 50),
    ("tech_largecap", 45),
    ("traded_stocks_kline", 40),
    ("boards_kline_cache", 40),
    ("full_kline_no688", 30),
    ("full_kline_2022_2024h1", 20),
)

_REQUIRED = ("date", "open", "high", "low", "close", "volume")


def _clean_code(raw: Any) -> str | None:
    """把 sh.600000 / sh600000 / 600000.SH 统一成 sh600000。"""
    text = str(raw or "").strip().lower()
    if not text:
        return None
    for sep in (".", "_", "-"):
        if sep in text:
            head, tail = text.split(sep, 1)
            text = (head + tail) if head[:2] in {"sh", "sz", "bj"} else (tail + head)
    text = text.strip()
    if len(text) == 8 and text[:2] in {"sh", "sz", "bj"} and text[2:].isdigit():
        return text
    if len(text) == 6 and text.isdigit():
        try:
            return normalize_local_code(text)
        except DataUnavailable:
            return None
    return None


def _priority(path: Path) -> int:
    name = path.name
    for prefix, value in _FILE_PRIORITY:
        if name.startswith(prefix):
            return value
    return 10


def normalize_local_code(ticker: str) -> str:
    """把 600519 / 600519.SH / SH600519 统一成 sh600519。"""
    code = str(ticker or "").strip().lower()
    for sep in (".", "_"):
        if sep in code:
            head, tail = code.split(sep, 1)[0], code.split(sep, 1)[1]
            code = head if head.isdigit() else tail
    if len(code) == 8 and code[:2] in {"sh", "sz", "bj"}:
        code = code[2:]
    code = code.strip()
    if len(code) != 6 or not code.isdigit():
        raise DataUnavailable(f"本地行情库仅覆盖 6 位 A 股代码，无法识别 {ticker!r}")
    if code.startswith(("60", "68", "9")):
        return f"sh{code}"
    if code.startswith(("00", "30", "20")):
        return f"sz{code}"
    if code.startswith(("43", "83", "87", "88", "4", "8")):
        return f"bj{code}"
    raise DataUnavailable(f"本地行情库未覆盖代码 {code}")


def _to_date(raw: Any) -> str:
    text = str(raw)
    if "T" in text:
        text = text.split("T", 1)[0]
    if " " in text:
        text = text.split(" ", 1)[0]
    return text


class LocalKlineProvider:
    """本机 parquet 日 K provider；懒加载索引，进程内缓存已扫描文件。"""

    name = "local_quant_parquet"
    quality = "secondary"
    source = "本机 quant parquet 行情库（第三方整理，需核实原文）"

    def __init__(
        self,
        data_root: str | os.PathLike[str] | None = None,
        catalog: str | os.PathLike[str] | None = None,
    ) -> None:
        self.data_root = local_data_dir(data_root)
        self._series: dict[str, list[dict[str, Any]]] = {}
        self._index: dict[str, list[Path]] | None = None
        # catalog 存在时走切片查询（毫秒级）；没有就退回逐文件 pandas 扫描
        self._catalog = None
        self._stale_catalog: str | None = None
        # 默认 catalog：$OPENALPHA_ROOT/.openalpha 或当前工作目录的 .openalpha
        catalog_path = Path(catalog).expanduser() if catalog else self._default_catalog()
        if catalog_path.is_file():
            try:
                from .local_catalog import LocalCatalog, catalog_is_fresh

                if catalog_is_fresh(catalog_path, self.data_root):
                    self._catalog = LocalCatalog(catalog_path)
                else:
                    self._stale_catalog = str(catalog_path)
            except Exception:
                self._catalog = None

    @staticmethod
    def _default_catalog() -> Path:
        root = os.environ.get("OPENALPHA_ROOT")
        base = Path(root).expanduser() if root else Path.cwd()
        return base / ".openalpha" / "local_catalog.parquet"

    # ---------- 索引 ----------
    def _candidate_files(self) -> list[Path]:
        if not self.data_root.is_dir():
            return []
        files = [p for p in self.data_root.glob("*.parquet") if p.is_file()]
        return sorted(files, key=lambda p: (-_priority(p), p.name))

    def _build_index(self) -> dict[str, list[Path]]:
        """扫描每个长表文件的 code 集合；避免把全部行情读进内存。"""
        index: dict[str, list[Path]] = {}
        try:
            import pyarrow.parquet as pq
        except Exception as exc:  # pragma: no cover - 环境缺依赖时给出明确缺口
            raise DataUnavailable(f"本地行情库需要 pyarrow 读取 parquet：{exc}") from exc
        for path in self._candidate_files():
            try:
                names = set(pq.read_schema(path).names)
            except Exception:
                continue
            if not {"code", "date", "close"}.issubset(names):
                continue
            try:
                column = pq.read_table(path, columns=["code"]).column("code").to_pylist()
            except Exception:
                continue
            for code in {_clean_code(item) for item in column} - {None}:
                index.setdefault(code, []).append(path)  # type: ignore[arg-type]
        return index

    def _daily_file(self, code: str) -> Path | None:
        folder = self.data_root / "daily"
        if not folder.is_dir():
            return None
        ex = code[:2].upper()
        for name in (f"{code[2:]}_{ex}.parquet", f"{code}_{ex}.parquet"):
            candidate = folder / name
            if candidate.is_file():
                return candidate
        return None

    def _files_for(self, code: str) -> list[Path]:
        if self._index is None:
            self._index = self._build_index()
        files = list(self._index.get(code, []))
        daily = self._daily_file(code)
        if daily is not None:
            files.insert(0, daily)
        return files

    # ---------- 取数 ----------
    def _load(self, code: str) -> list[dict[str, Any]]:
        if code in self._series:
            return self._series[code]
        files = self._files_for(code)
        if not files:
            raise DataUnavailable(f"本地行情库未收录 {code}（未在 {self.data_root} 找到日 K）")
        import pandas as pd

        merged: dict[str, dict[str, Any]] = {}
        for path in files:
            try:
                frame = pd.read_parquet(path)
            except Exception:
                continue
            if "code" in frame.columns:
                # 兼容 sh.600000 / sh600000 两种写法
                codes = frame["code"].map(_clean_code)
                frame = frame[codes == code]
            elif not path.parent.name == "daily":
                continue
            if frame.empty:
                continue
            missing = [name for name in _REQUIRED if name not in frame.columns]
            if missing:
                continue
            for row in frame.itertuples(index=False):
                item = row._asdict()
                day = _to_date(item["date"])
                if day in merged:
                    continue  # 先读到的文件优先级更高
                try:
                    open_ = float(item["open"])
                    high = float(item["high"])
                    low = float(item["low"])
                    close = float(item["close"])
                    volume = float(item["volume"])
                except (TypeError, ValueError):
                    continue
                amount = item.get("amount")
                try:
                    amount = float(amount) if amount is not None else 0.0
                except (TypeError, ValueError):
                    amount = 0.0
                if amount != amount:
                    amount = 0.0
                # 与 K 线数据源口径一致：非法/停牌行直接丢弃，不补零
                if any(value != value for value in (open_, high, low, close, volume)):
                    continue
                if min(open_, high, low, close) <= 0 or volume < 0:
                    continue
                if high < low or not (low <= close <= high and low <= open_ <= high):
                    continue
                merged[day] = {
                    "date": day,
                    "open": open_,
                    "close": close,
                    "high": high,
                    "low": low,
                    "volume": volume,
                    "amount": amount,
                }
        if not merged:
            raise DataUnavailable(f"本地行情库 {code} 无有效日 K 行（字段缺失或全部非法）")
        series = [merged[key] for key in sorted(merged)]
        self._series[code] = series
        return series

    def fetch_series(
        self, ticker: str, limit: int = 120, as_of: str | None = None
    ) -> list[dict[str, Any]]:
        """返回最近 limit 根日 K；as_of 给定时只返回该日及之前的数据（防未来函数）。"""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 10 <= limit <= 500:
            raise ValueError("limit 必须是 10 到 500 之间的整数")
        code = normalize_local_code(ticker)
        if self._catalog is not None:
            try:
                return self._catalog.fetch_series(code, limit=limit, as_of=as_of)
            except KeyError:
                raise DataUnavailable(f"本地 catalog 未收录 {code}")
        series = self._load(code)
        if as_of:
            cutoff = _to_date(as_of)
            series = [bar for bar in series if bar["date"] <= cutoff]
            if not series:
                raise DataUnavailable(f"本地行情库 {ticker} 在 {cutoff} 及之前没有日 K")
        return series[-limit:]

    def fetch(self, ticker: str) -> list[Evidence]:
        series = self.fetch_series(ticker, limit=500)
        last = series[-1]
        return [
            Evidence(
                statement=(
                    f"{ticker} 本地日 K 序列 {len(series)} 条，末日 {last['date']} "
                    f"收盘 {last['close']:.2f}（{self.source}）"
                ),
                source=self.source,
                as_of=str(last["date"]),
                metric="kline_series",
                quality=self.quality,
                value=None,
                unit="CNY",
            )
        ]

    # ---------- 辅助 ----------
    def symbols(self) -> list[str]:
        """已收录的标准化代码列表（sh600519 形式），用于全市场扫描。"""
        if self._catalog is not None:
            return self._catalog.symbols()
        if self._index is None:
            self._index = self._build_index()
        return sorted(self._index)

    def available(self) -> bool:
        return self.data_root.is_dir() and bool(self._candidate_files() or (self.data_root / "daily").is_dir())

    def coverage(self) -> dict[str, Any]:
        """返回数据日期范围、标的数量与最新交易日，供体检/报告使用。"""
        if self._catalog is not None:
            return {
                "data_root": str(self.data_root),
                "symbols": len(self._catalog.symbols()),
                "latest_date": self._catalog.latest_date(),
                "files": [str(p.name) for p in self._candidate_files()],
                "catalog": str(self._catalog.path),
            }
        if self._index is None:
            self._index = self._build_index()
        latest: str | None = None
        for path in self._candidate_files()[:5]:
            try:
                import pyarrow.parquet as pq

                table = pq.read_table(path, columns=["date"]).column("date")
                if len(table):
                    value = _to_date(max(table.to_pylist()))
                    latest = value if latest is None or value > latest else latest
            except Exception:
                continue
        return {
            "data_root": str(self.data_root),
            "stale_catalog": getattr(self, "_stale_catalog", None),
            "symbols": len(self._index),
            "latest_date": latest,
            "files": [str(p.name) for p in self._candidate_files()],
        }


def local_data_dir(data_root: str | os.PathLike[str] | None = None) -> Path:
    """本地行情库根目录：显式参数 > 环境变量 > 默认路径。"""
    root = data_root or os.environ.get("OPENALPHA_LOCAL_DATA") or DEFAULT_DATA_ROOT
    return Path(root).expanduser()


def latest_trading_day(provider: LocalKlineProvider | None = None) -> str | None:
    """本地库最新交易日（用于缺省 as_of / 监控口径提示）。"""
    try:
        return (provider or LocalKlineProvider()).coverage().get("latest_date")
    except DataUnavailable:
        return None


__all__ = [
    "DEFAULT_DATA_ROOT",
    "LocalKlineProvider",
    "local_data_dir",
    "latest_trading_day",
    "normalize_local_code",
]
