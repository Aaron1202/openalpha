#!/usr/bin/env python3
"""兼容入口：把本机 quant 行情库（腾讯前复权日 K）增量更新到最新交易日。

实现已收敛到 :mod:`openalpha.market_data`（与 ``openalpha market-update`` 共用），
这里只保留原有的脚本调用方式：

    python3 scripts/update_local_data.py                # 增量更新 + 重建 catalog
    python3 scripts/update_local_data.py --refresh      # 忽略已有 live 数据，按 --days 重写
    python3 scripts/update_local_data.py --build-only   # 只重建 catalog
    python3 scripts/update_local_data.py --estimate-amount  # 估算成交额（默认留空）

行为约定（与项目红线一致）：

- 只覆盖 ``full_kline_*.parquet`` 里**已存在**的标的，不擅自扩池；
- 全部数据来自腾讯公开行情（第三方、qfq 前复权、需核实原文），quality=secondary；
- 拉取失败、返回空、字段异常一律跳过该标的并记录，不回退成旧价或占位价；
- 原始 parquet 只读，写入临时文件后原子替换；
- 腾讯接口不含成交额，默认留空并写入缺口，需要粗筛时才用 ``--estimate-amount``。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from openalpha import market_data  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="增量更新本机 quant 行情库并重建 catalog")
    parser.add_argument("--data-root", default=str(market_data.local_data_root()))
    parser.add_argument("--days", type=int, default=market_data.DEFAULT_DAYS)
    parser.add_argument("--refresh", action="store_true", help="忽略已有数据，按 --days 全量重写")
    parser.add_argument("--build-only", action="store_true", help="不拉行情，仅重建 catalog")
    parser.add_argument("--workers", type=int, default=market_data.DEFAULT_WORKERS)
    parser.add_argument(
        "--source",
        choices=["eastmoney", "tencent"],
        default=market_data.DEFAULT_SOURCE,
        help="行情源：eastmoney（默认，含真实成交额）/ tencent（备用，无成交额）",
    )
    parser.add_argument(
        "--estimate-amount",
        action="store_true",
        help="用 量(手)×100×均价 估算成交额（默认留空，不编造）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_root).expanduser()
    if not data_dir.is_dir():
        print(f"数据目录不存在：{data_dir}")
        return 2

    try:
        if args.build_only:
            info = market_data.rebuild_catalog(data_dir)
        else:
            report = market_data.update_parquet(
                data_dir,
                days=args.days,
                workers=args.workers,
                refresh=args.refresh,
                source=args.source,
                estimate_amount=args.estimate_amount,
                progress=lambda done, total, ok, failed: print(
                    f"  进度 {done}/{total} · 成功 {ok} · 失败 {failed}", flush=True
                ),
            )
            info = market_data.rebuild_catalog(data_dir)
            if args.json:
                print(json.dumps({**report, "catalog": info}, ensure_ascii=False, indent=2))
                return 0
            print(
                f"拉取完成：成功 {report['symbols_ok']} · 失败/空 {report['symbols_failed']} · "
                f"用时 {report['elapsed_seconds']}s"
            )
            print(
                f"已写入 {report['live_file']}：{report['rows_written']:,} 行 · "
                f"{report['symbols_in_file']} 只 · 最新 {report['last_date']}"
            )
            for gap in report["gaps"][:4]:
                print("  - " + gap)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"更新失败：{exc}")
        return 2

    if args.build_only and args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(
        f"catalog 已重建：{info['catalog']} · 标的 {info['symbols']} · 行 {info['rows']:,} · "
        f"{info['first_date']} ~ {info['last_date']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
