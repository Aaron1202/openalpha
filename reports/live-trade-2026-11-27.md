# 真实行情联动演练记录（2026-11-27）

> **边界声明**：本次演练使用**真实行情数据**，但成交为**纸面撮合（paper_filled）**。
> 全程未连接任何真实券商、未发送任何真实资金委托、未使用账户凭据。
> 行情来源为第三方公开接口，标注 `secondary`，需核实原文，不等同一手披露。

## 一、数据源与证据链

| 用途 | Provider | 来源等级 | 接口 |
| --- | --- | --- | --- |
| 实时快照 | `eastmoney_quote` | `secondary` | `push2.eastmoney.com/api/qt/stock/get` |
| 日 K 序列 | `eastmoney_kline` | `secondary` | `push2his.eastmoney.com/api/qt/stock/kline/get` |

抓取时刻（北京时间）：`2026-11-27T21:37:54+08:00`；时点 `as_of=2026-11-27`。

取价证据原文：

> 贵州茅台(600519) 最新价 1472.36，涨跌 +3.36，涨跌幅 +0.23%，截至 2026-11-27T21:37:54+08:00

本次同时修正了 `change_percent` 口径：东方财富 `f170` 为放大 100 倍的百分点，
统一转换为比率（`0.0023` 表示 `+0.23%`），使 provider、监控规则、量化模块与工作台前端一致，
避免把 0.23% 误显示成 23%。

## 二、真实监控扫描

扫描时刻 `2026-11-27T13:37:29+00:00`（北京时间 21:37:29），检查 7 条规则，触发 4 条告警，无数据缺口。

| 级别 | 规则 | 触发内容 | 来源 / 时点 |
| --- | --- | --- | --- |
| intraday | `day_change` | 600519 日内涨跌幅 +0.23% 越过 ±0.2% | 东方财富 · 2026-11-27 · secondary |
| intraday | `cost_take_profit` | 相对成本价 +5.17% 达到止盈阈值 5% | 东方财富 · 2026-11-27 · secondary |
| intraday | `volume_spike` | 成交量 39808 为均量 30000 的 1.33 倍 | 东方财富 · 2026-11-27 · secondary |
| daily | `daily_review` | 本轮扫描 7 条规则，触发 3 条告警；涨跌幅前列：600519 +0.23% | 本地告警台账 · unverified |

`rsi` / `ma_cross` / `macd` 三条日 K 规则本轮未产生交叉或超买超卖信号，属正常结果，
不以占位数据补告警。告警写入 `.openalpha/alerts.jsonl`（本地台账，已 gitignore）。

## 三、真实行情价驱动的纸面下单

订单不填 `price`，由 `--live-price` 按真实最新价自动定价。

| 项目 | 值 |
| --- | --- |
| 标的 / 方向 | 600519 / buy |
| 数量 | 100 股（整手） |
| 限价 | **1472.36 CNY**（真实最新价，偏离 0%） |
| 保护止损 | 1399.00 |
| 关联计划 | `live-plan-1`（入场 1472.36 / 止损 1400 / 目标 1600） |
| 账户权益 / 风险预算 | 2,000,000 CNY / 1% |
| 风险预算最大股数 | 276 股 |
| 订单金额 | 147,236 CNY |

风控闸门 10 项检查全部通过：`live_price`、`plan`、`symbol_match`、`plan_decision`、
`price_discipline`、`stop_order`、`order_cap`、`risk_size`、`lot_size`、`price_deviation`。
`price_deviation_basis = live_price`，`price_deviation_pct = 0.0`，无 blocks、无 gaps。

成交结果：

| 字段 | 值 |
| --- | --- |
| status | **paper_filled** |
| broker | `paper_broker` |
| filled_price / quantity | 1472.36 / 100 |
| order_id | `4b2742a730a0` |
| message | 纸面成交已记录；未连接任何真实券商 |

## 四、审计链与留痕

- 风控审计：`.openalpha/broker_audit.jsonl`，末两条事件为 `preview(approved=True)` →
  `submit(approved=True, paper_filled)`；`submit` 事件内嵌完整 `live_price` 证据。
- 纸面订单：`.openalpha/paper_orders.jsonl`，末条为 `paper_fill`，含成交价、数量与订单快照。
- 以上台账均位于 `.openalpha/`（已 gitignore），不进入仓库。

## 五、复现命令

```bash
# 1) 真实行情监控扫描
PYTHONPATH=src python3 -m openalpha.cli monitor \
  --rules '{"rules":[{"id":"day-change","symbol":"600519","kind":"day_change","threshold":0.2},{"id":"cost-tp","symbol":"600519","kind":"cost_take_profit","threshold":5,"params":{"cost_basis":1400}},{"id":"volume","symbol":"600519","kind":"volume_spike","threshold":1,"params":{"avg_volume":30000}},{"id":"review","symbol":"600519","kind":"daily_review"}],"scan_interval_seconds":300}' \
  --alert-store .openalpha/alerts.jsonl --seen-store .openalpha/monitor_seen.json

# 2) 真实行情价驱动的纸面下单
PYTHONPATH=src python3 -m openalpha.cli broker \
  --order '{"symbol":"600519","side":"buy","quantity":100,"stop_price":1399,"plan_id":"live-plan-1"}' \
  --plan '{"symbol":"600519","entry":1472.36,"stop":1400,"target":1600,"catalyst":true,"trend":true,"volume":true,"market_support":"支持","sector_support":"主线","stop_confirm":"收盘破位","on_invalidation":"减半观察"}' \
  --config '{"account_equity":2000000,"risk_pct":1,"dry_run":false}' \
  --live-price --submit --no-dry-run --confirm CONFIRM-PAPER \
  --ledger .openalpha/paper_orders.jsonl --audit .openalpha/broker_audit.jsonl

# 3) 启动带真实行情开关的工作台
PYTHONPATH=src python3 -m openalpha.web.server --port 8765 --live-price --allow-paper-submit
```

真实资金委托需要调用方自行注入持牌券商官方客户端（实现 `BrokerAdapter`）并逐笔显式授权；
本项目不内置任何券商协议、地址或密钥。

---

> **免责声明**：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
