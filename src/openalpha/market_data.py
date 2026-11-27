"""行情数据增量更新：腾讯前复权日 K -> 本机 parquet 行情库 -> catalog -> SQLite。

设计约束（与项目红线一致）：

- 只更新本机行情库里**已存在**的标的，不擅自扩池，也不臆造代码；
- 数据来自腾讯公开行情（第三方、前复权、``secondary``，需核实原文）；
- 抓取失败、返回为空、OHLC 非法一律跳过该标的并记录，**绝不回退成旧价或占位价**；
- 腾讯 ``qfqday`` 只给量（手），没有成交额：默认把 ``amount`` 留空并在 ``gaps`` 说明，
  需要粗筛流动性时显式打开 ``estimate_amount``，结果会标记 ``amount=estimated``；
- 原始 parquet 只读，写入临时文件后原子替换，中断不会破坏既有文件。

本模块只在函数内部导入 ``pandas`` / ``pyarrow``，因此未安装可选依赖时仍可
``import openalpha.market_data`` 并调用纯标准库的抓取函数。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .models import DISCLAIMER

SOURCE_EASTMONEY = "东方财富公开行情接口（前复权日 K，第三方，需核实原文）"
SOURCE_TENCENT = "腾讯 qfq 前复权日 K（第三方，需核实原文）"
SOURCE = SOURCE_EASTMONEY
SOURCES = {"eastmoney": SOURCE_EASTMONEY, "tencent": SOURCE_TENCENT}
LIVE_FILE = "full_kline_live.parquet"
DEFAULT_DAYS = 500
DEFAULT_WORKERS = 8
DEFAULT_SOURCE = "eastmoney"
ENDPOINT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
USER_AGENT = "openalpha-market-update/1.0"
DEFAULT_WINDOW_DAYS = 30
MAX_FAILED_REPORTED = 200

MARKET_DISCLAIMER = (
    "行情更新只追加/覆盖第三方公开行情，不推断缺失标的、不补造停牌日或成交额；"
    "前复权数据在除权除息后会被重算，窗口内历史行可能被覆盖。" + DISCLAIMER
)


# ---------- 代码与解析 ----------


def normalize_symbol(code: Any) -> str | None:
    """把 ``600519`` / ``600519.SH`` / ``SH600519`` 统一成 ``sh600519``。"""
    text = str(code or "").strip().lower()
    if not text:
        return None
    if "." in text:
        body, _, suffix = text.partition(".")
        text = (suffix + body) if suffix in ("sh", "sz", "bj") else body
    text = text.replace("-", "").replace("_", "")
    if text.startswith(("sh", "sz", "bj")):
        body = text[2:]
        return text if len(body) == 6 and body.isdigit() else None
    if len(text) == 6 and text.isdigit():
        if text.startswith(("60", "68", "90")):
            return "sh" + text
        if text.startswith(("4", "8")):
            return "bj" + text
        return "sz" + text
    return None


def parse_qfq_rows(rows: Any, symbol: str) -> tuple[list[dict[str, Any]], list[str]]:
    """把腾讯 ``qfqday`` 数组解析成日 K 字典；非法行只记缺口，不补值。"""
    parsed: list[dict[str, Any]] = []
    gaps: list[str] = []
    seq = rows if isinstance(rows, (list, tuple)) else []
    for index, row in enumerate(seq):
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            if len(gaps) < 5:
                gaps.append(f"{symbol} 第 {index + 1} 行字段不足 6 列，已跳过")
            continue
        try:
            # 腾讯顺序：date, open, close, high, low, volume(手)
            trade_date = str(row[0])[:10]
            open_ = float(row[1])
            close = float(row[2])
            high = float(row[3])
            low = float(row[4])
            volume = float(row[5])
        except (TypeError, ValueError):
            if len(gaps) < 5:
                gaps.append(f"{symbol} 第 {index + 1} 行数值无法解析，已跳过")
            continue
        if min(open_, close, high, low) <= 0 or high < low or volume < 0:
            if len(gaps) < 5:
                gaps.append(f"{symbol} {trade_date} OHLC/量非法，已跳过（不补零）")
            continue
        try:
            datetime.strptime(trade_date, "%Y-%m-%d")
        except ValueError:
            if len(gaps) < 5:
                gaps.append(f"{symbol} 日期 {trade_date!r} 不可识别，已跳过")
            continue
        parsed.append(
            {
                "code": symbol,
                "date": trade_date,
                "open": open_,
                "close": close,
                "high": high,
                "low": low,
                "volume": volume,
                "amount": None,
            }
        )
    return parsed, gaps


def fetch_day_kline(
    symbol: str,
    days: int = DEFAULT_DAYS,
    *,
    source: str = DEFAULT_SOURCE,
    timeout: float = 20.0,
    opener: Callable[[str, float], bytes] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """抓取单只标的的前复权日 K；失败抛 :class:`MarketDataError`，由调用方决定跳过。

    ``source`` 可选 ``eastmoney``（默认，含真实成交额）或 ``tencent``（备用源）。
    """
    code = normalize_symbol(symbol)
    if code is None:
        raise MarketDataError(f"无法识别的代码：{symbol!r}")
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        raise ValueError("days 必须是正整数")
    key = str(source or DEFAULT_SOURCE).strip().lower()
    if key not in SOURCES:
        raise ValueError(f"未知行情源 {source!r}；可选：{', '.join(sorted(SOURCES))}")
    if key == "tencent":
        return _fetch_tencent(code, days, timeout=timeout, opener=opener)
    return _fetch_eastmoney(code, days, timeout=timeout)


def _fetch_eastmoney(
    code: str,
    days: int,
    *,
    timeout: float = 20.0,
) -> tuple[list[dict[str, Any]], list[str]]:
    """东方财富前复权日 K：字段自带成交额，无需估算。"""
    from .providers.quote import DataUnavailable, EastmoneyKlineProvider

    limit = max(10, min(int(days), 500))
    try:
        series = EastmoneyKlineProvider(timeout=timeout).fetch_series(
            code[2:], limit=limit, market=code[:2]
        )
    except (DataUnavailable, ValueError, OSError) as exc:
        raise MarketDataError(f"{code} 取数失败：{exc}") from exc
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []
    for index, bar in enumerate(series):
        try:
            trade_date = str(bar["date"])[:10]
            open_ = float(bar["open"])
            close = float(bar["close"])
            high = float(bar["high"])
            low = float(bar["low"])
            volume = float(bar["volume"])
        except (KeyError, TypeError, ValueError):
            if len(gaps) < 5:
                gaps.append(f"{code} 第 {index + 1} 根日 K 字段异常，已跳过")
            continue
        if min(open_, close, high, low) <= 0 or high < low or volume < 0:
            if len(gaps) < 5:
                gaps.append(f"{code} {trade_date} OHLC/量非法，已跳过（不补零）")
            continue
        amount = bar.get("amount")
        try:
            amount_value = float(amount) if amount is not None else None
        except (TypeError, ValueError):
            amount_value = None
        rows.append(
            {
                "code": code,
                "date": trade_date,
                "open": open_,
                "close": close,
                "high": high,
                "low": low,
                "volume": volume,
                "amount": amount_value,
            }
        )
    if not rows:
        raise MarketDataError(f"{code} 未返回任何有效日 K（可能停牌或代码已失效）")
    return rows, gaps


def _fetch_tencent(
    code: str,
    days: int,
    *,
    timeout: float = 20.0,
    opener: Callable[[str, float], bytes] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    url = f"{ENDPOINT}?param={code},day,,,{days},qfq"
    raw = (opener or _http_get)(url, timeout)
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MarketDataError(f"{code} 返回内容不是合法 JSON（可能被限流）") from exc
    node = (payload.get("data") or {}).get(code) or {}
    rows = node.get("qfqday") or node.get("day") or []
    if not rows:
        raise MarketDataError(f"{code} 未返回任何日 K（可能停牌、代码失效或被限流）")
    return parse_qfq_rows(rows, code)


class MarketDataError(RuntimeError):
    """行情抓取失败（网络、解析或空数据），调用方应跳过该标的。"""


def _http_get(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.URLError as exc:
        raise MarketDataError(f"行情接口不可达：{exc}") from exc
    except TimeoutError as exc:  # pragma: no cover - 取决于网络
        raise MarketDataError("行情接口超时") from exc


# ---------- 本机行情库 ----------


def local_data_root(data_root: str | os.PathLike[str] | None = None) -> Path:
    if data_root:
        return Path(data_root).expanduser()
    env = os.getenv("OPENALPHA_LOCAL_DATA")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".openclaw" / "workspace" / "quant" / "data"


def _require_pandas() -> Any:
    try:
        import pandas as pd
    except Exception as exc:  # pragma: no cover - 环境缺依赖
        raise RuntimeError(
            "更新本机 parquet 行情库需要 pandas/pyarrow："
            "pip install -e '.[local-data]'，或改用项目内 .venv/bin/python 运行"
        ) from exc
    return pd


def _require_pyarrow() -> Any:
    try:
        import pyarrow.parquet as pq
    except Exception as exc:  # pragma: no cover - 环境缺依赖
        raise RuntimeError(
            "读取/写入 parquet 需要 pyarrow："
            "pip install -e '.[local-data]'，或改用项目内 .venv/bin/python 运行"
        ) from exc
    return pq


def existing_symbols(data_root: str | os.PathLike[str]) -> list[str]:
    """列出本机行情库 ``full_kline*.parquet`` 里已有的全部标的（规范化代码）。"""
    pq = _require_pyarrow()
    root = local_data_root(data_root)
    if not root.is_dir():
        raise RuntimeError(f"本地行情库根目录不存在：{root}")
    codes: set[str] = set()
    for path in sorted(root.glob("full_kline*.parquet")):
        try:
            column = pq.read_table(path, columns=["code"]).column("code").to_pylist()
        except Exception:
            continue
        for item in column:
            normalized = normalize_symbol(item)
            if normalized:
                codes.add(normalized)
    return sorted(codes)


def latest_local_date(project_root: str | os.PathLike[str] | None = None) -> str | None:
    """本机 catalog 里的最新交易日（用于判断是否已有最新数据）。"""
    from .providers import local_catalog

    catalog = local_catalog.catalog_path(project_root or Path.cwd())
    if not catalog.is_file():
        return None
    try:
        pq = _require_pyarrow()
        import pyarrow.compute as pc

        table = pq.read_table(catalog, columns=["date"])
        return str(pc.max(table["date"]))[:10] if table.num_rows else None
    except Exception:
        return None


def update_parquet(
    data_root: str | os.PathLike[str] | None = None,
    *,
    days: int = DEFAULT_DAYS,
    workers: int = DEFAULT_WORKERS,
    refresh: bool = False,
    source: str = DEFAULT_SOURCE,
    fetcher: Callable[[str, int], tuple[list[dict[str, Any]], list[str]]] | None = None,
    progress: Callable[[int, int, int, int], None] | None = None,
    estimate_amount: bool = False,
) -> dict[str, Any]:
    """抓取最新日 K 并合并进 ``full_kline_live.parquet``（原子替换）。

    ``fetcher`` 可注入（签名 ``(symbol, days) -> (rows, gaps)``）以便离线测试。
    """
    started = time.time()
    key = str(source or DEFAULT_SOURCE).strip().lower()
    if key not in SOURCES:
        raise ValueError(f"未知行情源 {source!r}；可选：{', '.join(sorted(SOURCES))}")
    root = local_data_root(data_root)
    if not root.is_dir():
        raise RuntimeError(f"本地行情库根目录不存在：{root}")
    if not isinstance(workers, int) or isinstance(workers, bool) or workers < 1:
        raise ValueError("workers 必须是正整数")

    symbols = existing_symbols(root)
    if not symbols:
        raise RuntimeError("没有找到任何 full_kline*.parquet，无法确定要更新哪些标的")

    fetch = fetcher or (lambda symbol, count: fetch_day_kline(symbol, count, source=key))
    frames: list[list[dict[str, Any]]] = []
    failures: dict[str, str] = {}
    gaps: list[str] = []
    ok = 0
    done = 0

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 16))) as pool:
        futures = {pool.submit(fetch, symbol, days): symbol for symbol in symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            done += 1
            try:
                rows, row_gaps = future.result()
            except MarketDataError as exc:
                failures[symbol] = str(exc)
                rows, row_gaps = [], []
            except Exception as exc:  # 网络/解析以外的异常也不能中断整轮更新
                failures[symbol] = f"{type(exc).__name__} {exc}"
                rows, row_gaps = [], []
            gaps.extend(row_gaps)
            if rows:
                frames.append(rows)
                ok += 1
            else:
                failures.setdefault(symbol, "返回空数据")
            if progress and (done % 100 == 0 or done == len(symbols)):
                progress(done, len(symbols), ok, len(failures))

    if not frames:
        raise MarketDataError("全部标的取数失败，未写入任何文件（不会回退旧价）")

    pd = _require_pandas()
    fresh = pd.DataFrame([row for frame in frames for row in frame])
    fresh["date"] = pd.to_datetime(fresh["date"]).astype("datetime64[us]")
    if estimate_amount and key == "tencent":
        # 仅作流动性粗筛：量(手) x 100 x 当日均价，非真实成交额
        fresh["amount"] = (
            fresh["volume"].astype("float64")
            * 100.0
            * (fresh["open"] + fresh["close"] + fresh["high"] + fresh["low"])
            / 4.0
        )

    out_path = root / LIVE_FILE
    if out_path.is_file() and not refresh:
        old = pd.read_parquet(out_path)
        old["date"] = pd.to_datetime(old["date"]).astype("datetime64[us]")
        merged = pd.concat([old, fresh], ignore_index=True)
        merged = merged.drop_duplicates(["code", "date"], keep="last")
    else:
        merged = fresh
    merged = merged.sort_values(["code", "date"]).reset_index(drop=True)

    tmp = out_path.with_suffix(".parquet.tmp")
    merged.to_parquet(tmp, index=False)
    tmp.replace(out_path)

    latest = str(merged["date"].max())[:10]
    today = date.today().isoformat()
    failed_items = [f"{symbol}: {reason}" for symbol, reason in failures.items()]
    if key == "tencent" and not estimate_amount:
        gaps.insert(0, "腾讯 qfq 日 K 不含成交额，本次 amount 未写入（不估算）")
    elif key == "tencent":
        gaps.insert(0, "腾讯 qfq 日 K 不含成交额，amount 为估算值（量 x 100 x 均价）")
    elif estimate_amount:
        gaps.insert(0, "东方财富日 K 自带成交额，已忽略 --estimate-amount 的估算值")
    if latest < today:
        gaps.append(
            f"文件最新交易日 {latest} 早于今天 {today}（非交易日或数据源尚未更新），未做任何填充"
        )
    return {
        "schema_version": "openalpha.market-update/v1",
        "source": SOURCES[key],
        "source_key": key,
        "quality": "secondary",
        "data_root": str(root),
        "live_file": str(out_path),
        "symbols_requested": len(symbols),
        "symbols_ok": ok,
        "symbols_failed": len(failed_items),
        "failed": failed_items[:MAX_FAILED_REPORTED],
        "failed_truncated": max(len(failed_items) - MAX_FAILED_REPORTED, 0),
        "rows_fetched": int(len(fresh)),
        "rows_written": int(len(merged)),
        "symbols_in_file": int(merged["code"].nunique()),
        "first_date": str(merged["date"].min())[:10],
        "last_date": latest,
        "amount": (
            "source"
            if key == "eastmoney"
            else ("estimated" if estimate_amount else "omitted")
        ),
        "refresh": bool(refresh),
        "elapsed_seconds": round(time.time() - started, 2),
        "gaps": gaps[:50],
        "disclaimer": MARKET_DISCLAIMER,
    }


def rebuild_catalog(
    data_root: str | os.PathLike[str] | None = None,
    project_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """重建去重 catalog；返回与 ``build_catalog`` 一致的统计。"""
    from .providers import local_catalog

    root = local_data_root(data_root)
    target = local_catalog.catalog_path(project_root or Path.cwd())
    return local_catalog.build_catalog(root, target)


def sync_database(
    db: Any,
    data_root: str | os.PathLike[str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    days: int = DEFAULT_DAYS,
    workers: int = DEFAULT_WORKERS,
    refresh: bool = False,
    source: str = DEFAULT_SOURCE,
    fetcher: Callable[[str, int], tuple[list[dict[str, Any]], list[str]]] | None = None,
    progress: Callable[[int, int, int, int], None] | None = None,
    estimate_amount: bool = False,
    full: bool = False,
    window_days: int = DEFAULT_WINDOW_DAYS,
    import_to_db: bool = True,
) -> dict[str, Any]:
    """端到端更新：抓最新日 K -> 重建 catalog -> 增量入库（窗口内覆盖重算价）。"""
    report = update_parquet(
        data_root,
        days=days,
        workers=workers,
        refresh=refresh,
        source=source,
        fetcher=fetcher,
        progress=progress,
        estimate_amount=estimate_amount,
    )
    catalog = rebuild_catalog(data_root, project_root)
    report["catalog"] = catalog
    report["import"] = None
    report["database"] = None
    if not import_to_db:
        return report

    before = db.query("SELECT COUNT(*) AS n FROM kline_bars")["rows"][0]["n"]
    latest_before = db.query("SELECT MAX(trade_date) AS d FROM kline_bars")["rows"][0]["d"]
    since = None
    if not full:
        anchor = latest_before or report["last_date"]
        since = (date.fromisoformat(str(anchor)[:10]) - timedelta(days=max(1, window_days))).isoformat()
    result = db.import_kline_parquet(
        Path(catalog["catalog"]),
        source=report["source"],
        since=since,
        replace=True,
    )
    after = db.query("SELECT COUNT(*) AS n FROM kline_bars")["rows"][0]["n"]
    latest_after = db.query("SELECT MAX(trade_date) AS d FROM kline_bars")["rows"][0]["d"]
    report["import"] = result
    report["database"] = {
        "since": since,
        "full": bool(full),
        "window_days": None if full else window_days,
        "kline_rows_before": int(before),
        "kline_rows_after": int(after),
        "new_rows": int(after) - int(before),
        "rows_written": result.get("rows_written"),
        "latest_before": latest_before,
        "latest_after": latest_after,
    }
    return report


__all__ = [
    "DEFAULT_DAYS",
    "DEFAULT_SOURCE",
    "DEFAULT_WINDOW_DAYS",
    "DEFAULT_WORKERS",
    "LIVE_FILE",
    "MARKET_DISCLAIMER",
    "SOURCE",
    "SOURCE_EASTMONEY",
    "SOURCE_TENCENT",
    "SOURCES",
    "MarketDataError",
    "existing_symbols",
    "fetch_day_kline",
    "latest_local_date",
    "local_data_root",
    "normalize_symbol",
    "parse_qfq_rows",
    "rebuild_catalog",
    "sync_database",
    "update_parquet",
]
