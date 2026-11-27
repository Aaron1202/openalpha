#!/usr/bin/env python3
"""把本机 quant 行情库（腾讯 qfq 前复权日 K）增量更新到最新交易日，并重建 catalog。

用法：
    python3 scripts/update_local_data.py                # 增量更新 + 重建 catalog
    python3 scripts/update_local_data.py --refresh      # 忽略缓存，拉满 N 天重写
    python3 scripts/update_local_data.py --build-only   # 只重建 catalog

行为约定（与项目红线一致）：
- 只覆盖 ``full_kline_*.parquet`` 里**已存在**的标的，不擅自扩池；
- 全部数据来自腾讯公开行情（第三方、qfq 前复权、需核实原文），quality=secondary；
- 拉取失败、返回空、字段异常一律跳过该标的并记录，不回退成旧价或占位价；
- 原始 parquet 只读，写入临时文件后原子替换。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

DATA_DIR = Path(os.environ.get("OPENALPHA_LOCAL_DATA", Path.home() / ".openclaw/workspace/quant/data"))
OUT = "full_kline_live.parquet"  # 最高优先级：catalog 合并时覆盖旧数据
DAYS = 500
STATE = ".openalpha/local_update_state.json"


def _symbol(code: str) -> str:
    code = code.strip().lower().replace(".", "")
    if len(code) == 6:
        code = ("sh" if code[:1] in "69" else "sz") + code
    return code


def _fetch(symbol: str, days: int) -> list[dict]:
    url = (
        "http://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
        f"?param={symbol},day,,,{days},qfq"
    )
    proc = subprocess.run(
        ["curl", "-sL", "-m", "20", url],
        capture_output=True,
    )
    text = proc.stdout.decode("utf-8", errors="replace")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return []
    node = (payload.get("data") or {}).get(symbol) or {}
    rows = node.get("qfqday") or node.get("day") or []
    result = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        try:
            day = str(row[0])[:10]
            open_, close, high, low = (float(x) for x in row[1:5])
            volume = float(row[5])
            amount = float(row[6]) if len(row) > 6 and str(row[6]).replace(".", "").isdigit() else 0.0
        except (TypeError, ValueError):
            continue
        if min(open_, close, high, low) <= 0 or high < low:
            continue
        result.append(
            {
                "date": day,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "amount": amount,
                "code": symbol,
            }
        )
    return result


def existing_symbols(data_dir: Path) -> list[str]:
    codes: set[str] = set()
    for path in sorted(data_dir.glob("full_kline*.parquet")):
        try:
            column = pq.read_table(path, columns=["code"]).column("code").to_pylist()
        except Exception:
            continue
        for item in column:
            if isinstance(item, str) and item.strip():
                codes.add(_symbol(item))
    return sorted(codes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="增量更新本机 quant 行情库并重建 catalog")
    parser.add_argument("--data-root", default=str(DATA_DIR))
    parser.add_argument("--days", type=int, default=DAYS)
    parser.add_argument("--refresh", action="store_true", help="忽略已有数据，按 --days 全量重写")
    parser.add_argument("--build-only", action="store_true", help="不拉行情，仅重建 catalog")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args(argv)

    data_dir = Path(args.data_root).expanduser()
    if not data_dir.is_dir():
        print(f"数据目录不存在：{data_dir}")
        return 2
    out_path = data_dir / OUT

    if not args.build_only:
        symbols = existing_symbols(data_dir)
        if not symbols:
            print("没有找到任何 full_kline*.parquet，无法确定更新哪些标的")
            return 2
        print(f"待更新 {len(symbols)} 只 · 最近 {args.days} 个交易日 · 目标 {out_path.name}")

        from concurrent.futures import ThreadPoolExecutor, as_completed

        frames: list[pd.DataFrame] = []
        failed: list[str] = []
        started = time.time()
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {pool.submit(_fetch, symbol, args.days): symbol for symbol in symbols}
            done = 0
            for future in as_completed(futures):
                symbol = futures[future]
                done += 1
                try:
                    rows = future.result()
                except Exception as exc:  # 网络异常：记录并跳过
                    failed.append(f"{symbol}: {exc}")
                    rows = []
                if not rows:
                    failed.append(symbol)
                    continue
                frames.append(pd.DataFrame(rows))
                if done % 100 == 0:
                    print(f"  进度 {done}/{len(symbols)} · 成功 {len(frames)} · 失败 {len(failed)}", flush=True)
        print(f"拉取完成：成功 {len(frames)} · 失败/空 {len(failed)} · 耗时 {time.time() - started:.0f}s")
        if not frames:
            print("全部标的取数失败，未写入任何文件（不会回退旧价）")
            return 1
        fresh = pd.concat(frames, ignore_index=True)
        fresh["date"] = pd.to_datetime(fresh["date"]).astype("datetime64[us]")
        fresh["pctChg"] = (
            fresh.sort_values(["code", "date"]).groupby("code")["close"].pct_change() * 100
        )
        if out_path.is_file():
            old = pd.read_parquet(out_path)
            old["date"] = pd.to_datetime(old["date"]).astype("datetime64[us]")
            fresh = pd.concat([old, fresh], ignore_index=True)
            fresh = fresh.drop_duplicates(["code", "date"], keep="last")
        fresh = fresh.sort_values(["code", "date"]).reset_index(drop=True)
        tmp = out_path.with_suffix(".parquet.tmp")
        fresh.to_parquet(tmp, index=False)
        tmp.replace(out_path)
        last = fresh["date"].max()
        print(f"已写入 {out_path}：{len(fresh):,} 行 · {len(fresh['code'].unique())} 只 · 最新 {str(last)[:10]}")
        state = Path(args.data_root).parent / Path(STATE)
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(
            json.dumps(
                {
                    "updated_at": date.today().isoformat(),
                    "symbols": len(fresh["code"].unique()),
                    "rows": int(len(fresh)),
                    "latest_date": str(last)[:10],
                    "failed": failed[:200],
                    "source": "腾讯 qfq 前复权日 K（第三方，需核实原文）",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    # 重建 catalog
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from openalpha.providers.local_catalog import build_catalog, catalog_path

    target = catalog_path(Path.cwd())
    info = build_catalog(data_dir, target)
    print(
        f"catalog 已重建：{info['catalog']} · 标的 {info['symbols']} · 行 {info['rows']:,} · "
        f"{info['first_date']} ~ {info['last_date']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
