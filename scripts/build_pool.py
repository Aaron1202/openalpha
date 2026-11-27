#!/usr/bin/env python3
"""全市场股票池构建器：用本机 parquet 行情库跑 OpenAlpha 三周期选股，输出前 N 名。

设计约束（与项目红线一致）：
- 全部评分来自 ``screener.evaluate_candidate``，本脚本只做取数、粗筛、汇总，**不自己发明因子**；
- 只使用已收盘日 K，``as_of`` = 行情库最新交易日，绝不引入未来数据；
- 取数失败 / 日 K 不足 / 价格非法的标的进缺口清单，不补价、不补分；
- universe 剔除 ST、退市整理、停牌（最后交易日落后最新交易日 5 个自然日以上）、上市不足 250 个自然日、价格 < 2 元。

用法：
    python3 scripts/build_pool.py                       # 短线 top20
    python3 scripts/build_pool.py --horizon ultra_short --top 20
    python3 scripts/build_pool.py --top 20 --json out.json --csv out.csv
    python3 scripts/build_pool.py --min-amount 1e8 --workers 8
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openalpha import screener  # noqa: E402
from openalpha.providers.local import LocalKlineProvider  # noqa: E402


def _as_date(text: str | None) -> date | None:
    if not text:
        return None
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def _avg_change_pct(bars: list[dict[str, Any]], window: int = 60) -> float:
    """近 window 根日 K 的日均绝对涨跌幅（%），用于剔除僵尸股与停牌补涨的假活跃。"""
    if len(bars) < 2:
        return 0.0
    tail = bars[-window:]
    moves = [
        abs(tail[i]["close"] / tail[i - 1]["close"] - 1) * 100
        for i in range(1, len(tail))
        if tail[i].get("close") and tail[i - 1].get("close")
    ]
    return sum(moves) / len(moves) if moves else 0.0


def _turnover(bars: dict[str, Any]) -> float:
    """单日成交额估算（元）：优先用 amount，缺失时 close × volume(手) × 100。"""
    amount = bars.get("amount") or 0
    if amount:
        return float(amount)
    close = bars.get("close") or 0
    volume = bars.get("volume") or 0
    return float(close) * float(volume) * 100.0


def _avg_amount(bars: list[dict[str, Any]], window: int = 20) -> float:
    if not bars:
        return 0.0
    tail = bars[-window:]
    return sum(_turnover(bar) for bar in tail) / len(tail)


def _build(args: argparse.Namespace) -> dict[str, Any]:
    provider = LocalKlineProvider(args.data_root)
    coverage = provider.coverage()
    latest = coverage.get("latest_date")
    if not latest:
        raise SystemExit("本地行情库没有可用数据，先跑 scripts/update_local_data.py")
    as_of = args.as_of or latest
    latest_date = _as_date(as_of) or date.today()

    all_codes = provider.symbols()
    horizon = args.horizon
    spec = screener.HORIZONS[horizon]
    need = max(spec["min_bars"], args.kline_limit)

    started = time.time()
    stats = {"universe": len(all_codes), "no_data": 0, "stale": 0, "young": 0,
             "cheap": 0, "illiquid": 0, "flat": 0, "hot": 0, "too_short": 0, "scored": 0}
    candidates: list[dict[str, Any]] = []
    gaps: list[str] = []
    scanned = 0

    def job(symbol: str) -> tuple[str, list[dict[str, Any]] | str]:
        try:
            return symbol, provider.fetch_series(symbol, limit=need, as_of=as_of)
        except Exception as exc:  # 取数失败只记缺口
            return symbol, str(exc)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for symbol, result in pool.map(job, all_codes):
            scanned += 1
            if scanned % 500 == 0:
                print(f"  取数 {scanned}/{len(all_codes)} · 粗筛通过 {len(candidates)}", flush=True)
            if isinstance(result, str):
                stats["no_data"] += 1
                gaps.append(f"{symbol}：取数失败（{result}）")
                continue
            bars = result
            if len(bars) < spec["min_bars"]:
                stats["too_short"] += 1
                continue
            last = _as_date(bars[-1]["date"])
            first = _as_date(bars[0]["date"])
            if last is None or (latest_date - last).days > args.max_stale_days:
                stats["stale"] += 1
                continue
            if args.min_listed_days and first and (latest_date - first).days < args.min_listed_days:
                stats["young"] += 1
                continue
            if bars[-1].get("close") is None or bars[-1]["close"] < args.min_price:
                stats["cheap"] += 1
                continue
            if args.min_amount and _avg_amount(bars[-need:]) < args.min_amount:
                stats["illiquid"] += 1
                continue
            if args.min_amt_change and _avg_change_pct(bars) < args.min_amt_change:
                stats["flat"] += 1
                continue
            if args.cooling and _pct(bars, args.cooling) is not None and _pct(bars, args.cooling) >= args.cool_max:
                stats["hot"] += 1
                continue
            candidates.append(
                {
                    "symbol": symbol,
                    "bars": bars,
                    "source": "本机 quant parquet 行情库（第三方整理，需核实原文）",
                    "quality": "secondary",
                    "as_of": bars[-1]["date"],
                }
            )
    print(f"取数完成 {time.time() - started:.0f}s · 可评分候选 {len(candidates)} 只", flush=True)

    results = []
    for raw in candidates:
        try:
            item = screener.evaluate_candidate(horizon, raw)
        except ValueError:
            continue
        if item.score is None:
            continue
        results.append(item)
    stats["scored"] = len(results)
    results.sort(key=lambda item: (-item.score, item.symbol))

    as_ofs = []
    for item in results:
        for observation in item.observations:
            if observation.metric == "kline_window":
                as_ofs.append(observation.as_of)

    top = results[: args.top]
    bar_map = {raw["symbol"]: raw["bars"] for raw in candidates}
    payload: dict[str, Any] = {
        "schema_version": "openalpha.pool/v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "horizon": horizon,
        "label": spec["label"],
        "holding_period": spec["holding_period"],
        "focus": spec["focus"],
        "risk_note": spec["risk_note"],
        "as_of": max(as_ofs) if as_ofs else as_of,
        "data_source": {
            "name": "local_quant_parquet",
            "source": "本机 quant parquet 行情库（腾讯 qfq 前复权日 K，第三方，需核实原文）",
            "quality": "secondary",
            "latest_trading_day": latest,
        },
        "filters": {
            "min_price": args.min_price,
            "min_amount_20d": args.min_amount,
            "min_avg_change_pct_60d": args.min_amt_change,
            "cooling_window": args.cooling,
            "cooling_max_pct": args.cool_max,
            "max_stale_days": args.max_stale_days,
            "min_listed_days": args.min_listed_days,
            "kline_limit": args.kline_limit,
        },
        "stats": stats,
        "pass_score": screener.PASS_SCORE,
        "methodology": screener.METHODOLOGY,
        "items": [],
        "gap_count": len(gaps),
        "gap_samples": gaps[:30],
        "disclaimer": screener.SCREEN_DISCLAIMER,
    }
    for rank, item in enumerate(top, start=1):
        bars = bar_map.get(item.symbol, [])
        payload["items"].append(
            {
                "rank": rank,
                "symbol": item.symbol,
                "score": round(item.score, 2),
                "status": item.status,
                "selected": item.selected,
                "confidence": item.confidence,
                "close": bars[-1]["close"] if bars else None,
                "last_date": bars[-1]["date"] if bars else None,
                "pct_20d": _pct(bars, 20),
                "pct_60d": _pct(bars, 60),
                "avg_amount_20d": round(_avg_amount(bars), 2),
                "reasons": list(item.reasons),
                "gaps": item.gaps,
            }
        )
    return payload


def _pct(bars: list[dict[str, Any]], days: int) -> float | None:
    if len(bars) <= days:
        return None
    try:
        return round((bars[-1]["close"] / bars[-1 - days]["close"] - 1) * 100, 2)
    except (KeyError, TypeError, ZeroDivisionError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用本地行情库构建股票池前 N 名")
    parser.add_argument("--horizon", default="short", choices=list(screener.HORIZONS))
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--data-root")
    parser.add_argument("--as-of", help="时点截断 YYYY-MM-DD，默认行情库最新交易日")
    parser.add_argument("--kline-limit", type=int, default=250)
    parser.add_argument("--min-price", type=float, default=2.0, help="剔除低价/仙股")
    parser.add_argument("--min-amount", type=float, default=100000000.0,
                        help="20 日均成交额下限（元），默认 1 亿；买不进卖不出的票直接排除")
    parser.add_argument("--min-amt-change", type=float, default=0.0,
                        help="近 60 日日均绝对涨跌幅下限（%），剔长期僵尸/停牌股，建议 0.5")
    parser.add_argument("--cooling", type=int, default=0,
                        help="追高过滤窗口（交易日，0 关闭）；配合 --cool-max")
    parser.add_argument("--cool-max", type=float, default=60.0,
                        help="该窗口涨幅 >= 此值(%) 则剔除")
    parser.add_argument("--max-stale-days", type=int, default=5, help="最后交易日落后最新日的自然日上限")
    parser.add_argument("--min-listed-days", type=int, default=250, help="上市天数下限，剔除次新")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--json", help="把完整结果写入该 JSON 路径")
    parser.add_argument("--csv", help="把前 N 名写成 CSV")
    args = parser.parse_args(argv)

    payload = _build(args)
    _print_table(payload)
    if args.json:
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON 已写入 {args.json}")
    if args.csv:
        import csv

        with open(args.csv, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(["rank", "symbol", "score", "status", "close", "pct_20d", "pct_60d", "avg_amount_20d", "reasons"])
            for item in payload["items"]:
                writer.writerow([item["rank"], item["symbol"], item["score"], item["status"],
                                 item["close"], item["pct_20d"], item["pct_60d"],
                                 item["avg_amount_20d"], " | ".join(item["reasons"])])
        print(f"CSV 已写入 {args.csv}")
    return 0


def _print_table(payload: dict[str, Any]) -> None:
    stats = payload["stats"]
    print(f"\n股票池 · {payload['label']} · 数据时点 {payload['as_of']}")
    print(f"全市场 {stats['universe']} 只 → 有效评分 {stats['scored']} 只 · 通过线 {payload['pass_score']}")
    print(f"剔除：无数据 {stats['no_data']}｜停牌/长期无更新 {stats['stale']}｜次新 {stats['young']}｜"
          f"低价 {stats['cheap']}｜无成交额 {stats['illiquid']}｜僵尸股 {stats['flat']}｜"
          f"过热 {stats['hot']}｜日K不足 {stats['too_short']}")
    print()
    header = f"{'#':>2}  {'代码':<9}{'分数':>7}  {'状态':<6}{'收盘':>8}{'20日':>8}{'60日':>8}{'20日均额':>10}"
    print(header)
    print("-" * len(header))
    for item in payload["items"]:
        p20 = f"{item['pct_20d']:+.1f}%" if item["pct_20d"] is not None else "-"
        p60 = f"{item['pct_60d']:+.1f}%" if item["pct_60d"] is not None else "-"
        amt = item["avg_amount_20d"] or 0
        amt_text = f"{amt / 1e8:.2f}亿" if amt else "-"
        close = f"{item['close']:.2f}" if item["close"] is not None else "-"
        print(f"{item['rank']:>2}  {item['symbol']:<9}{item['score']:>7.2f}  {item['status']:<6}{close:>8}{p20:>8}{p60:>8}{amt_text:>10}")
    print()
    for item in payload["items"][:10]:
        print(f"{item['rank']:>2}. {item['symbol']} · " + " ｜ ".join(item["reasons"][:2]))
    print("\n风险提示：仅为规则化排序，不构成投资建议。")


if __name__ == "__main__":
    raise SystemExit(main())
