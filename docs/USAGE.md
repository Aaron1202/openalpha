# OpenAlpha 使用指导手册

> 适用版本：**v0.16.3** · 语言：中文 · 定位：把「可追溯的证据链」落到日常投研与交易纪律里的本地工具
>
> **本手册只讲怎么用，不构成任何投资建议。** 工具输出的是规则计算结果与数据缺口，不是买卖推荐；所有价位、权重、评分均由使用者显式提供。

---

## 目录

- [0. 这份文档怎么读](#0-这份文档怎么读)
- [1. 安装与环境](#1-安装与环境)
- [2. 五分钟跑通](#2-五分钟跑通)
- [3. 先懂六个概念](#3-先懂六个概念)
- [4. CLI 命令参考（19 个）](#4-cli-命令参考20-个)
- [5. Web 工作台](#5-web-工作台)
- [6. 数据体系：行情库、数据库与股票池](#6-数据体系行情库数据库与股票池)
- [7. 三周期选股](#7-三周期选股)
- [8. 回测与验证](#8-回测与验证)
- [9. 监控告警](#9-监控告警)
- [10. 交易执行与风控](#10-交易执行与风控)
- [11. 组合风险](#11-组合风险)
- [12. 反馈闭环](#12-反馈闭环)
- [13. 典型工作流配方](#13-典型工作流配方)
- [14. 排错手册](#14-排错手册)
- [15. 安全与合规边界](#15-安全与合规边界)
- [附录 A：目录与产物](#附录-a目录与产物)
- [附录 B：数据契约](#附录-b数据契约)

---

## 0. 这份文档怎么读

按你的目的选入口，不必从头读：

| 你的目的        | 读这几节                                   | 大约耗时  |
| ----------- | -------------------------------------- | ----- |
| 只想看看它长什么样   | §2 五分钟跑通                               | 5 分钟  |
| 日常用它做研究与复盘  | §3 概念 → §4 CLI → §13 工作流               | 40 分钟 |
| 想用它做选股 + 回测 | §7 选股 → §8 回测 → §6 数据                  | 30 分钟 |
| 想跑监控与下单预演   | §9 监控 → §10 交易                         | 25 分钟 |
| 出错了要排查      | §14 排错手册                               | 按需    |
| 想给它加数据源或技能  | 先读 [PLUGIN\_GUIDE.md](PLUGIN_GUIDE.md) | —     |

**一条贯穿全书的约定**：任何命令都可以加 `--json` 拿到机器可读结构；不加时输出给人看的摘要。本文示例默认在工作台根目录（含 `pyproject.toml` 的那一层）执行。

---

## 1. 安装与环境

### 1.1 系统要求

- Python **≥ 3.10**（开发与验证环境为 3.13）
- 无第三方运行时依赖：核心能力全部基于标准库
- 可选依赖 `pyarrow` + `pandas`：只有「读本机 parquet 行情库」时才需要

### 1.2 三种安装方式

**方式 A：零安装（推荐先试）**

不装包，直接把 `src` 加进 `PYTHONPATH`：

```bash
cd /path/to/openalpha
PYTHONPATH=src python3 -m openalpha.cli --help
PYTHONPATH=src python3 -m openalpha.web.server --port 8765
```

**方式 B：可编辑安装（长期使用）**

```bash
python3 -m pip install -e .
openalpha --help          # 之后可省去 PYTHONPATH
openalpha-web --port 8765
```

**方式 C：加装本地行情库依赖**

```bash
python3 -m pip install -e ".[local-data]"     # pyarrow + pandas
```

> **为什么要单独装**：`pyarrow` 体积较大，且只有 `--source local`、`db import-kline`、`market-update` 这几条链路需要它。没装时这些命令会明确报「依赖缺失」，不会静默返回空数据；纯离线演示、`research`、`screen --source eastmoney` 都不受影响。
>
> **跑测试也要装它**：`tests/test_local_data.py` 无条件导入 `pyarrow`，未安装时整个模块导入失败。完整全量测试（331 项）请在装好 `.[local-data]` 后执行：
>
> ```bash
> PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"
> ```

### 1.3 环境变量

以下变量均为**可选**；不设置时走各命令的默认路径。设置后可让多条命令共享同一份台账。

| 变量                                                                             | 作用                                  | 对应的 CLI 默认                                           |
| ------------------------------------------------------------------------------ | ----------------------------------- | ---------------------------------------------------- |
| `OPENALPHA_ROOT`                                                               | 项目根目录，影响股票池 `out/pool` 与 catalog 定位 | `--root`（多数命令默认为当前目录）                                |
| `OPENALPHA_LOCAL_DATA`                                                         | 本机 parquet 行情库根目录                   | `--data-root`（默认 `~/.openclaw/workspace/quant/data`） |
| `OPENALPHA_DB_FILE`                                                            | SQLite 数据库文件                        | `--db`（默认 `<root>/.openalpha/openalpha.db`）          |
| `OPENALPHA_ALERT_FILE`                                                         | 告警台账 JSONL                          | `monitor/alert-list --alert-store`                   |
| `OPENALPHA_SEEN_FILE`                                                          | 公告去重基线 JSON                         | `monitor --seen-store`                               |
| `OPENALPHA_MONITOR_RULES`                                                      | 监控规则配置 JSON                         | `monitor --config`                                   |
| `OPENALPHA_FEEDBACK_FILE`                                                      | 反馈台账 JSONL                          | `feedback-* --store`                                 |
| `OPENALPHA_PORTFOLIO_FILE`                                                     | 本地组合台账 JSON                         | Web 组合存储                                             |
| `OPENALPHA_PAPER_LEDGER` / `OPENALPHA_MANUAL_LEDGER` / `OPENALPHA_LIVE_LEDGER` | 纸面 / 人工 / 实盘订单台账                    | `broker --ledger`                                    |
| `OPENALPHA_BROKER_AUDIT`                                                       | 风控审计链 JSONL                         | `broker --audit`、`broker-log --audit`                |

查看当前是否生效：

```bash
PYTHONPATH=src python3 -c "import os;print({k:v for k,v in os.environ.items() if k.startswith('OPENALPHA_')})"
```

---

## 2. 五分钟跑通

### 第 1 分钟：确认装好

```bash
PYTHONPATH=src python3 -m openalpha.cli --help
PYTHONPATH=src python3 -c "import openalpha; print(openalpha.__version__)"
# 期望输出 0.16.2
```

### 第 2 分钟：跑一次最小研究

用你手算的数字，看它如何变成证据链：

```bash
PYTHONPATH=src python3 -m openalpha.cli research "按给定输入计算 PE" \
  --numbers '{"pe":{"price":10,"eps":0.5}}' \
  --as-of 2026-11-27 --ticker 600519
```

你会看到：结论、每条证据的来源/时点/来源等级、数据缺口、免责声明。**没有行情数据时它不会编一个价格**，而是在 `gaps` 里写清楚缺什么。

### 第 3 分钟：接一手公告

```bash
PYTHONPATH=src python3 -m openalpha.cli research "公告梳理" \
  --provider cninfo --ticker 600519 --json
```

`--provider cninfo` 走巨潮资讯网，公告标题、披露日期、PDF 链接均来自原文，来源等级 `primary`。

### 第 4 分钟：启动工作台

```bash
PYTHONPATH=src python3 -m openalpha.web.server --port 8765
# 浏览器打开 http://127.0.0.1:8765
```

默认只监听 `127.0.0.1`，默认启用本地 SQLite，默认**只允许预演不允许提交订单**。

### 第 5 分钟：跑一次真实选股

```bash
PYTHONPATH=src python3 -m openalpha.cli screen \
  --symbols 600519,000858,601318 --horizon short --limit 3 --kline-limit 150
```

若本地已有股票池（`out/pool/`），连 `--symbols` 都可以省：

```bash
PYTHONPATH=src python3 -m openalpha.cli screen --horizon short --limit 3
```



---

## 3. 先懂六个概念

这六个词决定了你**怎么给输入**、**怎么看输出**。不理解它们，后面每个命令都会觉得「为什么让我填这么多东西」。

| 概念                  | 是什么                                                                           | 对你的影响                                    |
| ------------------- | ----------------------------------------------------------------------------- | ---------------------------------------- |
| **证据 Evidence**     | 一条可核验的观测：`statement` + `value` + `source` + `as_of` + `quality`               | 你提供的每个数字都要能说清「哪来的、什么时候的、几手来源」            |
| **来源等级 quality**    | 仅 `primary`（一手，如公告原文）/ `secondary`（第三方整理，需核实原文）                               | 不确定就标 `secondary`；标 `primary` 必须真有原文依据   |
| **时点 as_of**        | 数据对应的时点，支持 `YYYY-MM-DD` / `YYYY-MM` / `YYYYQn` / `YYYYHn` / `YYYY` / `A~B` 区间 | 不填时点，结论无法校验；格式非法可用 `--strict-as-of` 直接拦下 |
| **数据缺口 gaps**       | 拿不到的数据显式列出来，**绝不补零、不占位**                                                      | 看到 `gaps` 不是 bug，是它守住了「不编造」              |
| **分歧 conflicts**    | 同一指标同一时点的多个取值全部列出，不静默挑一个                                                      | 多来源数据时主动暴露矛盾                             |
| **免责声明 disclaimer** | 每份报告固定附加；含买卖/仓位表述时额外审计标记                                                      | 不可关闭，属设计约束                               |

**一句话记住**：这个工具的价值不在于「算得快」，而在于**它拒绝替你编数字**。你给多少证据，它就只能推多远。

---

## 4. CLI 命令参考（20 个）

命令总览：

```text
research  feedback-add  feedback-list  issue-body  feedback-sync
monitor   alert-list    broker         broker-log
journal   journal-add   review        watch
screen    data          market-update  db
backtest  risk          alert-plan
```

统一约定：

- 所有命令 `--help` 可查参数
- 大多数计算类命令支持 `--json` 输出完整结构
- 退出码：`0` 成功；`2` 输入错误（参数、格式、缺数据）

---

### 4.1 `research` —— 生成带证据链的投研报告

**用途**：把问题 + 你提供的数字 +（可选）真实数据源，综合成 `openalpha.report/v1` 报告。

**关键参数**

| 参数                                 | 说明                                    |
| ---------------------------------- | ------------------------------------- |
| `question`（必填）                     | 研究问题                                  |
| `--numbers`                        | JSON 字典，见下方分段说明                       |
| `--as-of`                          | 数据时点，支持日期/月/季/半年/年/区间                 |
| `--fiscal-year-end`                | 财年结束日 `MM-DD`，默认 `12-31`              |
| `--holidays`                       | 逗号分隔休市日，用于交易日校验                       |
| `--strict-as-of`                   | 时点格式非法直接报错退出                          |
| `--ticker`                         | 标的代码，如 `600519`                       |
| `--provider`                       | 接入真实数据源，目前支持 `cninfo`（巨潮公告）           |
| `--report-type`                    | 仅取指定类型定期报告（配合 `--provider cninfo`）    |
| `--page-size`                      | 公告返回条数，默认 10                          |
| `--note-keywords` / `--notes-root` | 检索本地笔记，默认根 `data/notes`               |
| `--skills`                         | 内置技能：`all` / `none` / 逗号分隔（默认 `none`） |
| `--json`                           | 输出机器可读 JSON                           |

**`--numbers` 的分段**（按需给，缺的进 `gaps`）：

| 段            | 用途                                                                |
| ------------ | ----------------------------------------------------------------- |
| `pe`         | 估值：`{"price":10,"eps":0.5}`                                       |
| `dcf`        | 现金流折现：`{"cashflows":[100,120],"discount_rate":0.1}`               |
| `financials` | 同比：`{"revenue":{"current":120,"previous":100}}`                   |
| `backtest`   | 过拟合审计：`{"in_sample":{"sharpe":2},"out_of_sample":{"sharpe":0.8}}` |
| `quant`      | 量化序列：`{"prices":[...]}` 或 `{"returns":[...]}`                     |
| `trader`     | 交易员规则：`{"capability":"position_size","config":{...}}`             |
| `screener`   | 离线选股：`{"horizon":"short","top_n":5,"candidates":[...]}`           |

**示例**

```bash
# 基础估值
PYTHONPATH=src python3 -m openalpha.cli research "估值" \
  --numbers '{"pe":{"price":10,"eps":0.5}}' --as-of 2026Q2 --json

# 一次启用全部技能
PYTHONPATH=src python3 -m openalpha.cli research "技能分析" --skills all \
  --numbers '{"dcf":{"cashflows":[100,120],"discount_rate":0.1},"financials":{"revenue":{"current":120,"previous":100}},"backtest":{"in_sample":{"sharpe":2},"out_of_sample":{"sharpe":0.8}}}' \
  --as-of 2026Q2 --json

# 时点严格校验 + 交易日规则
PYTHONPATH=src python3 -m openalpha.cli research "估值" \
  --numbers '{"pe":{"price":10,"eps":0.5}}' --as-of 2026-10-01 \
  --holidays 2026-10-01,2026-10-02 --strict-as-of
```

**输出结构**（`--json` 顶层键）

`schema_version` `question` `generated_at` `findings` `conflicts` `gaps` `flags` `disclaimer`

每条 finding：`statement` `evidence` `caveat`；每条 evidence：`id` `statement` `metric` `value` `unit` `source` `quality` `as_of` `as_of_structured` `as_of_error` `citation`。

> **注意**：`--skills` 默认 `none`。这不是忘了开，而是避免技能默认改变报告结构、破坏既有口径。要用哪个就显式点名。

---

### 4.2 `screen` —— 三周期选股

**用途**：按超短线 / 短线 / 中长线三套因子体系，对候选池做规则化排序并输出逐因子证据。

**关键参数**

| 参数               | 说明                                                 |
| ---------------- | -------------------------------------------------- |
| `--symbols`      | 候选代码，逗号分隔或 JSON 数组；**留空则读股票池**                     |
| `--pool`         | 显式指定池 JSON 路径                                      |
| `--no-pool`      | 禁用池默认，必须给 `--symbols`                              |
| `--horizon`      | `ultra_short` / `short` / `medium_long`，默认 `short` |
| `--limit`        | 输出前 N 名，默认 5                                       |
| `--kline-limit`  | 每只取多少根日 K（10–500），默认 250                           |
| `--source`       | `eastmoney`（联网）/ `local`（本机 parquet，离线）            |
| `--as-of`        | 时点截断，只用该日及之前的日 K                                   |
| `--no-quote`     | 不取实时快照，仅用日 K                                       |
| `--fundamentals` | 基本面 JSON 文件（每项带 `value/source/as_of/quality`）      |
| `--json`         | 完整排序、证据链与缺口                                        |

**示例**

```bash
# 联网，显式候选
PYTHONPATH=src python3 -m openalpha.cli screen \
  --symbols 600519,000858,601318 --horizon short --limit 3 --kline-limit 150

# 离线 + 时点截断（避免未来函数）
PYTHONPATH=src python3 -m openalpha.cli screen \
  --symbols 600519,000858 --horizon short --source local \
  --as-of 2026-06-30 --kline-limit 130 --no-quote

# 用默认股票池，只要前 3 名
PYTHONPATH=src python3 -m openalpha.cli screen --horizon short --limit 3

# 显式指定某个池文件
PYTHONPATH=src python3 -m openalpha.cli screen --pool out/pool/pool_short_20261127.json --limit 5
```

详细周期与因子见 [§7](#7-三周期选股)。

---

### 4.3 `backtest` —— 事件驱动回测

**用途**：验证一套规则在真实日 K 上的表现，含 T+1、整手、佣金、印花税、滑点，以及样本内外切分。

**关键参数**

| 参数                     | 说明                                     |
| ---------------------- | -------------------------------------- |
| `--symbols`            | 代码列表；**留空则读股票池**                       |
| `--pool` / `--no-pool` | 同上                                     |
| `--bars`               | 日 K JSON 文件 `{代码: [bar,...]}`，给了就不读行情库 |
| `--signals`            | 外部信号文件 `{代码: [bool,...]}`              |
| `--strategy`           | 信号来源，默认 `screener`                     |
| `--horizon`            | 默认 `short`                             |
| `--threshold`          | 选股评分阈值，默认 60                           |
| `--limit`              | 每只取多少根日 K，默认 300                       |
| `--initial-cash`       | 初始资金，默认 100000                         |
| `--max-position-pct`   | 单标的上限百分比，默认 20                         |
| `--train-test`         | 按比例切样本内外并输出审计结构                        |
| `--train-ratio`        | 样本内比例，默认 0.7                           |
| `--trials`             | 显式声明的策略试验次数，默认 1                       |
| `--data-root`          | 本地行情根目录                                |

**示例**

```bash
# 默认股票池 + 样本内外审计
PYTHONPATH=src python3 -m openalpha.cli backtest --limit 280 --initial-cash 200000 --train-test

# 显式标的
PYTHONPATH=src python3 -m openalpha.cli backtest --symbols 000858 --limit 280 --initial-cash 200000

# 用外部信号
PYTHONPATH=src python3 -m openalpha.cli backtest --bars bars.json --signals signals.json
```

**输出结构**：`schema_version` `config` `metrics` `equity_curve` `trades` `gaps` `pool` `disclaimer`。

`metrics` 字段含义见 [§8.3](#83-怎么读回测结果)。

---

### 4.4 `risk` —— 组合风险

**用途**：从各标的收益序列计算相关矩阵、VaR/CVaR、Beta、集中度与风险贡献。

**关键参数**

| 参数                | 说明                                                     |
| ----------------- | ------------------------------------------------------ |
| `--positions`（必填） | JSON 文件或字符串：`{"代码":{"weight_pct":30,"returns":[...]}}` |
| `--benchmark`     | 基准收益序列（等长）                                             |
| `--confidence`    | VaR 置信度，默认 0.95                                        |
| `--json`          | 完整 JSON                                                |

**示例**

```bash
PYTHONPATH=src python3 -m openalpha.cli risk --positions positions.json --json
PYTHONPATH=src python3 -m openalpha.cli risk \
  --positions '{"sh600519":{"weight_pct":60,"returns":[...至少20个...]}}' --confidence 0.99
```


> **硬性约束（很容易踩）**：每个标的的 `returns` **至少 20 个观测**，否则直接报错 `至少需要 20 个收益观测`；多标的序列必须**等长**，工具不会补零对齐。权重 `weight_pct` 在 0–100 之间。
>
> 详见 [§11](#11-组合风险)。

---

### 4.5 `monitor` —— 常驻监控告警

**用途**：按 14 类规则扫描行情/日 K/资金流/公告，命中的告警写入 JSONL 台账，同规则冷却去重。

**关键参数**

| 参数 | 说明 |
| --- | --- |
| `--config` / `--rules` | 规则配置（文件 / JSON 字符串） |
| `--once` | 只扫一次（默认） |
| `--loop` | 常驻循环 |
| `--interval` | 循环间隔秒，默认取配置里的 `scan_interval_seconds` |
| `--max-scans` | 循环最多扫描次数（便于测试） |
| `--alert-store` | 告警台账 JSONL |
| `--seen-store` | 公告去重基线 JSON |
| `--quote-provider` | 实时行情源，默认 `eastmoney` |
| `--kline-provider` | 日 K 源：`eastmoney` / `local` |
| `--data-root` | 本地行情库根（`--kline-provider local` 时生效） |

**示例**

```bash
# 单次扫描
PYTHONPATH=src python3 -m openalpha.cli monitor \
  --rules '{"rules":[{"id":"chg","symbol":"600519","kind":"day_change","threshold":4}],"scan_interval_seconds":300}' \
  --once

# 常驻，每 5 分钟一次
PYTHONPATH=src python3 -m openalpha.cli monitor --config monitor.json --loop --interval 300

# 查看告警
PYTHONPATH=src python3 -m openalpha.cli alert-list --limit 20
```

---

### 4.6 `alert-list` —— 查看告警台账

```bash
PYTHONPATH=src python3 -m openalpha.cli alert-list --limit 50
PYTHONPATH=src python3 -m openalpha.cli alert-list --alert-store data/alerts.jsonl
```

---

### 4.7 `broker` —— 下单风控预演 / 纸面提交

**用途**：订单先过风控闸门，默认**只预演不提交**；确认后才在纸面账户撮合。

**关键参数**

| 参数 | 说明 |
| --- | --- |
| `--order`（必填） | 订单 JSON：`symbol/side/quantity/price/stop_price/plan_id` |
| `--plan` / `--plan-id` | 交易计划；未登记时自动登记 |
| `--config` | 风控配置，见 [§10.2](#102-风控检查项) |
| `--broker` | `paper`（默认）/ `manual` / `live` 适配器 |
| `--submit` | 真正提交；默认只预演 |
| `--confirm` | 提交确认短语，默认 `CONFIRM-PAPER` |
| `--fill-price` | 纸面成交价；不给则用限价 |
| `--no-dry-run` | 关闭预演（仍需显式确认） |
| `--live-price` | 用真实最新价校验限价偏离；未给价时按最新价定价 |
| `--ledger` / `--audit` | 订单台账 / 风控审计链 |

**示例**

```bash
# 预演（默认，不会成交）
PYTHONPATH=src python3 -m openalpha.cli broker \
  --order '{"symbol":"600519","side":"buy","quantity":100,"price":10,"stop_price":9.2,"plan_id":"p1"}' \
  --plan '{"symbol":"600519","entry":10,"stop":9.2,"target":12,"catalyst":true,"trend":true,"volume":true,"market_support":"支持","sector_support":"主线","stop_confirm":"收盘破位","on_invalidation":"减半观察"}' \
  --config '{"account_equity":100000,"risk_pct":1,"dry_run":true}'

# 纸面提交（仍不连真实券商）
PYTHONPATH=src python3 -m openalpha.cli broker \
  --order '{"symbol":"600519","side":"buy","quantity":100,"stop_price":9.2,"plan_id":"p1"}' \
  --plan '{"symbol":"600519","entry":10,"stop":9.2,"target":12,"catalyst":true,"trend":true,"volume":true,"market_support":"支持","sector_support":"主线","stop_confirm":"收盘破位","on_invalidation":"减半观察"}' \
  --config '{"account_equity":100000,"risk_pct":1}' \
  --submit --no-dry-run --confirm CONFIRM-PAPER --fill-price 10.02
```

---

### 4.8 `broker-log` —— 查看订单与风控审计

```bash
PYTHONPATH=src python3 -m openalpha.cli broker-log
PYTHONPATH=src python3 -m openalpha.cli broker-log --audit data/broker_audit.jsonl
```

---

### 4.9 `data` —— 本地行情库体检与 catalog

| 参数 | 说明 |
| --- | --- |
| `--data-root` | 行情库根目录 |
| `--build` | 重建 catalog 索引（合并去重） |
| `--catalog` | catalog 路径，默认 `.openalpha/local_catalog.parquet` |
| `--probe` | 试读指定代码 |
| `--json` | JSON 输出 |

```bash
PYTHONPATH=src python3 -m openalpha.cli data --probe 600519     # 体检 + 试读
PYTHONPATH=src python3 -m openalpha.cli data --build            # 建索引（一次约 30s）
```

---

### 4.10 `market-update` —— 一条命令更新行情

| 参数 | 说明 |
| --- | --- |
| `--data-root` | 行情库根目录 |
| `--root` | 项目根（catalog 位置），默认当前目录 |
| `--db` | 数据库路径 |
| `--days` | 每只抓取交易日数，默认 500 |
| `--workers` | 并发线程数，默认 8 |
| `--source` | `eastmoney`（含真实成交额）/ `tencent`（备用，无成交额） |
| `--refresh` | 忽略现有 live 文件，整段重写 |
| `--estimate-amount` | 用 量×100×均价 估算成交额（默认留空写缺口，不编造） |
| `--no-db` | 只更新 parquet 与 catalog |
| `--full` | 全量重导数据库 |
| `--window-days` | 增量入库回退覆盖窗口，默认 30 |
| `--dry-run` | 只报告待更新标的与本地最新日期，不联网 |

```bash
PYTHONPATH=src python3 -m openalpha.cli market-update --dry-run   # 先看会更新什么
PYTHONPATH=src python3 -m openalpha.cli market-update             # 抓取 → catalog → 入库
PYTHONPATH=src python3 -m openalpha.cli market-update --full      # 全量重导
```

---

### 4.11 `db` —— 本地 SQLite 数据库

**子命令一览**

| 子命令 | 用途 | 常用参数 |
| --- | --- | --- |
| `init` | 建表 / 幂等升级结构 | `--db` |
| `status` | 路径、表行数、完整性 | `--json` |
| `tables` | 表结构与只读视图 | — |
| `query` | 只读 SQL | `sql`（必填）、`--params`、`--limit`、`--json` |
| `import` | 导入既有 JSON/JSONL 台账 | `--root`、`--json` |
| `import-kline` | 导入本机 parquet 日 K | `--dry-run`、`--symbols`、`--since`、`--until`、`--max-rows`、`--build`、`--file` |
| `normalize-kline` | 裸 6 位代码补 `sh/sz/bj` 前缀 | `--dry-run` |
| `export` | 全库导出 JSON | `--out`（必填） |
| `check` | 完整性检查 | `--json` |
| `vacuum` | 压缩整理 | — |
| `events` | 统一事件流 | `--limit`（默认 30） |

```bash
PYTHONPATH=src python3 -m openalpha.cli db init
PYTHONPATH=src python3 -m openalpha.cli db status --json
PYTHONPATH=src python3 -m openalpha.cli db import --root .
PYTHONPATH=src python3 -m openalpha.cli db import-kline --dry-run
PYTHONPATH=src python3 -m openalpha.cli db import-kline
PYTHONPATH=src python3 -m openalpha.cli db normalize-kline
PYTHONPATH=src python3 -m openalpha.cli db query "SELECT * FROM v_kline_coverage ORDER BY bars DESC LIMIT 20"
PYTHONPATH=src python3 -m openalpha.cli db query "SELECT * FROM quotes WHERE symbol = ?" --params '["600519"]'
PYTHONPATH=src python3 -m openalpha.cli db export --out .openalpha/openalpha-export.json
PYTHONPATH=src python3 -m openalpha.cli db check
PYTHONPATH=src python3 -m openalpha.cli db vacuum
```

> **只读闸门**：`db query` 只接受 `SELECT` / `WITH` / `EXPLAIN` / `VALUES`。`INSERT` / `UPDATE` / `DELETE` / DDL / `ATTACH` / 多语句 / `load_extension` 一律拒绝，并限制返回行数。想改数据只能走各业务命令（它们会同时写 JSONL 与 SQLite）。

---

### 4.12 `feedback-add` / `feedback-list` / `issue-body` / `feedback-sync`

**用途**：把使用中发现的问题记录成结构化反馈，导出为 GitHub issue，或把 issue 状态同步回台账。

| 命令 | 关键参数 |
| --- | --- |
| `feedback-add` | `--kind`（必填）、`--content`（必填）、`--target`、`--reporter`（默认 anonymous）、`--store` |
| `feedback-list` | `--store` |
| `issue-body` | `feedback_id`（必填）、`--store` |
| `feedback-sync` | `--issue-json`（必填）、`--event`（默认 opened）、`--store` |

```bash
PYTHONPATH=src python3 -m openalpha.cli feedback-add --kind correction \
  --content "PE 时点应标注为 2026Q2" --target "投研报告：按给定输入计算 PE"
PYTHONPATH=src python3 -m openalpha.cli feedback-list
PYTHONPATH=src python3 -m openalpha.cli issue-body <反馈ID>
PYTHONPATH=src python3 -m openalpha.cli feedback-sync --issue-json issue.json --store data/feedback.jsonl
```

---

### 4.13 `alert-plan` —— 告警到计划草案

| 参数 | 说明 |
| --- | --- |
| `--alerts`（必填） | 告警数组（文件或 JSON 字符串） |
| `--plans` | 按告警 ID 索引的人工计划要素 |
| `--orders` | 按告警 ID 索引的订单参数 |
| `--auto-submit` | 显式允许提交（仍需双闸门与风控） |
| `--acknowledge` | 确认理解自动提交风险 |
| `--confirm` | 券商闸门确认短语 |
| `--json` | 完整 JSON |

```bash
PYTHONPATH=src python3 -m openalpha.cli alert-plan --alerts alerts.json
PYTHONPATH=src python3 -m openalpha.cli alert-plan --alerts alerts.json --plans plans.json --orders orders.json --json
```

> **默认不提交**。自动提交必须**同时**打开 `--auto-submit` 与 `--acknowledge`，还要满足券商闸门自身的确认短语；缺一即拦。退出类告警只做退出复核，不生成入场计划。

---

### 4.14 `journal` / `review` / `watch` —— 本地交易账本与复盘

**用途**：把券商台账里的成交重建成「持仓 → 已平仓盈亏 → 复盘统计 → 持仓监控规则」，补上「交易、监控、复盘」之间的断点。

| 命令 | 用途 | 关键参数 |
| --- | --- | --- |
| `journal` | 查看当前持仓、已平仓交易与已实现盈亏 | `--ledger`（可重复）、`--db`、`--live-price`、`--json` |
| `review` | 复盘统计：胜率、盈亏比、期望、连续亏损、处置效应 | 同上 |
| `watch` | 从当前持仓生成止盈/止损/追踪止盈监控规则 | `--take-profit`（默认 8）、`--stop-loss`（默认 5）、`--trailing`、`--cooldown`（默认 30）、`--out` |
| `journal-add` | **更新持仓**：补录一笔真实成交（写入本地补录台账） | `--symbol`、`--side`、`--quantity`、`--price`、`--fee`、`--time`、`--note`、`--ledger`、`--undo` |

**数据来源**：默认读 `.openalpha/broker_audit.jsonl`；`--ledger` 可叠加多个台账；`--db` 会额外合并 SQLite `order_events`。

**配对规则**：FIFO（先买先卖），部分卖出按批次消耗，成本按数量加权；卖出超过持仓只配对可覆盖部分，超出部分写入 `gaps`，**不臆造空头**。`dry_run` / `rejected` / `submitted` 不计入账本。

```bash
# 查看账本（含持仓与最近平仓）
PYTHONPATH=src python3 -m openalpha.cli journal

# 接真实最新价算浮动盈亏
PYTHONPATH=src python3 -m openalpha.cli journal --live-price

# 复盘统计
PYTHONPATH=src python3 -m openalpha.cli review --json

# 从持仓生成监控规则，并写成 monitor 可直接吃的配置
PYTHONPATH=src python3 -m openalpha.cli watch --take-profit 8 --stop-loss 5 --trailing 4 --out monitor.json
PYTHONPATH=src python3 -m openalpha.cli monitor --config monitor.json --once
```

> **只统计已平仓**：`review` 的盈亏、胜率、盈亏比都基于已平仓交易；浮动盈亏必须显式 `--live-price` 或用 Web 勾选，取价失败只写缺口，不猜价。
>
> **阈值是纪律模板**：`watch` 生成的 8% / 5% 只是默认值，不是最优参数；成本价取自账本平均成本。

**更新持仓（`journal-add`）**：持仓由成交推导，所以「更新持仓」= 补录成交，而不是直接改持仓数字。

```bash
# 买入 1000 股 @10，费用 5 元（费用计入成本）
PYTHONPATH=src python3 -m openalpha.cli journal-add \
  --symbol 600519 --side buy --quantity 1000 --price 10 --fee 5 \
  --time 2026-11-20T10:00:00+08:00 --note "券商 App 手工下单"

# 卖出 400 股 @12（FIFO 平仓，自动算已实现盈亏）
PYTHONPATH=src python3 -m openalpha.cli journal-add --symbol 600519 --side sell --quantity 400 --price 12 --fee 6

# 填错了：撤销最近一笔补录
PYTHONPATH=src python3 -m openalpha.cli journal-add --undo
```

| 约定 | 说明 |
| --- | --- |
| 写入位置 | `.openalpha/manual_orders.jsonl`，`source=journal_ui`，**不改动券商原台账**（`broker_audit` / `paper_orders` / `trades_export`） |
| 成本口径 | 买入成本 = 数量 × 价格 + 费用；卖出按净收入（金额 − 费用）算已实现 |
| 撤销范围 | 只删本入口写入的记录；对账单导入的成交不会被撤销 |
| 幂等 | 同一笔不要重复补录；账本不按金额去重，重复补录会重复计持仓 |
| 默认账本 | 工作台/CLI 默认已包含 `manual_orders.jsonl`，补录后无需改路径 |

---

## 5. Web 工作台

### 5.1 启动参数

| 参数 | 作用 | 默认 |
| --- | --- | --- |
| `--host` | 监听地址 | `127.0.0.1`（只本机） |
| `--port` | 端口 | `8765` |
| `--root` | 项目根，用于笔记与库路径 | 当前目录 |
| `--allow-paper-submit` | 允许网页端确认后提交**纸面**订单 | 关闭（仅预演） |
| `--live-price` | 监控与下单接入东财真实行情 | 关闭 |
| `--local-data [路径]` | 启用本机 parquet 行情库 | 关闭 |
| `--no-db` | 关闭本地 SQLite | 关闭（即默认启用） |

常用组合：

```bash
# 日常研究
PYTHONPATH=src python3 -m openalpha.web.server --port 8765 --local-data

# 需要网页端纸面提交 + 真实行情取价
PYTHONPATH=src python3 -m openalpha.web.server --port 8765 --live-price --allow-paper-submit
```

### 5.2 十三个页签

| 分组 | 页签 | 干什么 |
| --- | --- | --- |
| 研究与数据 | 总览 | KPI、能力矩阵、数据链路、快速入口 |
| | 研究报告 | 问题 + 数字 + 时点 + 技能 → 证据链报告 |
| | 量化分析 | 粘贴价格/收益序列，勾选指标，出图与证据 |
| | 三周期选股 | 周期切换、因子口径、逐因子观测值、基本面 JSON |
| | 行情与组合 | 实时快照、本地组合持仓与估值 |
| 交易与执行 | 交易员工作台 | 七项交易规则任选，输出检查项与缺口 |
| | 监控告警 | 配置规则、单次扫描、查看告警 |
| | 券商下单 | 计划登记、风控预演、纸面提交、审计链 |
| | 交易复盘 | 更新持仓（补录成交）、持仓、已平仓盈亏、复盘指标、一键生成监控规则 |
| | 进阶分析 | 回测、组合风险、告警编排 |
| 系统与协作 | 数据源健康 | provider 最近调用状态、耗时、失败原因 |
| | 反馈闭环 | 录反馈、生成 issue 正文、模拟同步 |
| | 本地数据库 | 状态、表结构、只读 SQL、事件流、更新行情 |

页面会记忆 URL hash（如 `#screener`），刷新后停在原页签。

### 5.3 API 参考

所有接口返回 JSON；无数据或网络失败时返回 `gaps`，**不返回缓存价或占位价**。

**概览与健康**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/overview` | 总览聚合 |
| GET | `/api/health` | 数据源健康 |

**研究与量化**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/research` | 生成报告 |
| POST | `/api/quant` | 量化指标 |
| GET | `/api/skills` | 内置技能列表 |

**选股与进阶**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/screener/horizons` | 三周期口径与因子 |
| POST | `/api/screener/run` | 运行选股（`symbols` 可省，默认池） |
| POST | `/api/backtest` | 回测（`symbols` 可省，默认池） |
| GET/POST | `/api/journal` | 交易账本：持仓、已平仓、复盘统计（GET 加 `?mark=1` 算浮盈） |
| POST | `/api/journal/rules` | 从当前持仓生成止盈/止损/追踪止盈规则 |
| POST | `/api/portfolio-risk` | 组合风险 |
| POST | `/api/alert-plan` | 告警到计划 |

**交易员与监控**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/trading/capabilities` | 七项交易规则 |
| POST | `/api/trading/run` | 运行某项规则 |
| GET | `/api/monitor/rules` | 14 类规则说明 |
| GET/POST | `/api/monitor/config` | 读/存监控配置 |
| POST | `/api/monitor/scan` | 单次扫描 |
| GET | `/api/monitor/alerts` | 告警列表 |

**下单**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/broker/config` | 风控配置与闸门状态 |
| GET | `/api/broker/live-price` | 真实最新价 |
| POST | `/api/broker/plans` | 登记交易计划 |
| POST | `/api/broker/preview` | 风控预演 |
| POST | `/api/broker/submit` | 提交（需启动时开启纸面提交） |
| GET | `/api/broker/orders` | 订单台账 |
| GET | `/api/broker/audit` | 审计链 |

**行情与组合**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/quote?symbol=600519` | 实时快照 |
| GET/POST | `/api/portfolios` | 组合列表 / 新建 |
| GET | `/api/portfolios/<id>` | 组合详情 |
| GET | `/api/portfolios/<id>/valuation` | 估值 |
| POST | `/api/portfolios/<id>/holdings` | 增删持仓 |

**反馈**

| 方法 | 路径 |
| --- | --- |
| GET/POST | `/api/feedback` |
| POST | `/api/feedback/sync` |
| GET | `/api/feedback/<id>` |
| POST | `/api/feedback/<id>/status` |
| GET | `/api/feedback/<id>/issue-body` |

**数据库**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/db/status` | 状态与完整性 |
| GET | `/api/db/tables` | 表结构 |
| GET | `/api/db/events` | 事件流 |
| POST | `/api/db/query` | 只读 SQL |
| POST | `/api/db/import` | 导入台账 |
| POST | `/api/db/export` | 导出 |
| GET/POST | `/api/db/check` | 完整性检查 |
| POST | `/api/db/vacuum` | 压缩 |
| POST | `/api/db/snapshot-health` | 归档健康快照 |
| POST/GET | `/api/db/update-kline` | 更新行情（后台线程 + 进度轮询） |


**curl 示例**

```bash
# 选股：不传 symbols，默认用股票池
curl -s -X POST http://127.0.0.1:8765/api/screener/run \
  -H 'Content-Type: application/json' \
  -d '{"source":"local","limit":3}' | python3 -m json.tool | head -40

# 只读 SQL
curl -s -X POST http://127.0.0.1:8765/api/db/query \
  -H 'Content-Type: application/json' \
  -d '{"sql":"SELECT kind, COUNT(*) AS n FROM alerts GROUP BY kind"}'

# 实时行情
curl -s "http://127.0.0.1:8765/api/quote?symbol=600519"
```

---

## 6. 数据体系：行情库、数据库与股票池

这三者是「数据从哪来、存到哪、怎么复用」的三层。

### 6.1 本机 parquet 行情库

| 项 | 说明 |
| --- | --- |
| 默认目录 | `$OPENALPHA_LOCAL_DATA`，未设为 `~/.openclaw/workspace/quant/data` |
| 索引 catalog | `<root>/.openalpha/local_catalog.parquet`（已 gitignore） |
| 来源等级 | 统一 `secondary`（第三方整理，需核实原文），provider 名 `local_quant_parquet` |
| 依赖 | `pyarrow`（未装时明确报缺口，不影响纯离线演示） |

工作流：

```bash
# 1) 体检，确认能读到数据
PYTHONPATH=src python3 -m openalpha.cli data --probe 600519

# 2) 建 catalog（把多个长表合并去重，单只取数从秒级降到毫秒级）
PYTHONPATH=src python3 -m openalpha.cli data --build

# 3) 用本地库选股（带时点截断）
PYTHONPATH=src python3 -m openalpha.cli screen \
  --symbols 600519,000858 --horizon short --source local --as-of 2026-06-30

# 4) 增量更新到最新交易日
PYTHONPATH=src python3 -m openalpha.cli market-update
```

几条硬规则：

- **不造数**：未收录代码、空序列、非法价格只写 `gaps`；`--as-of` 之后的行不进入因子计算。
- **不擅自扩池**：`market-update` 只更新本机已收录标的。
- **不回退旧价**：抓取失败或返回空只记缺口。
- **原子写盘**：先写临时文件再替换，中途失败不破坏既有 parquet。
- **catalog 过期自动降级**：源文件比 catalog 新时退回逐文件读取并提示 `stale_catalog`，重建即恢复。

### 6.2 SQLite 本地数据库

| 项 | 说明 |
| --- | --- |
| 默认位置 | `<root>/.openalpha/openalpha.db`（已 gitignore） |
| 覆盖方式 | `OPENALPHA_DB_FILE`、`--db`、`WebApp(db_path=...)`；`:` 用 `:memory:` |
| 结构 | **15 张表 + 4 个只读视图** |

表与视图：

| 类别 | 表 |
| --- | --- |
| 元信息 | `meta` `configs` |
| 研究 | `reports` `evidence` |
| 行情 | `quotes` `kline_bars` |
| 选股 | `screener_runs` `screener_results` |
| 交易 | `alerts` `order_events` |
| 协作 | `feedback` `health_events` `event_log` |
| 组合 | `portfolios` `holdings` |

视图：`v_quote_coverage` `v_alert_by_symbol` `v_screener_latest` `v_kline_coverage`

三条设计原则：

1. **非破坏性迁移**：`db import` 只读既有 JSON/JSONL，不改不删；内容哈希做主键，重复导入幂等。
2. **证据不丢**：每张行情表保留 `source/as_of/quality`，行内 `payload_json` 保留原始结构。
3. **只读闸门**：见 [§4.11](#411-db--本地-sqlite-数据库)。

### 6.3 股票池（`out/pool`）

**为什么要池**：每次手输候选代码既慢又容易漏。池把「全市场按三周期规则筛出的前 N 名」固化成一个带时点的 JSON，之后回测、选股都可以直接复用。

**池文件格式**：`out/pool/pool_<horizon>_<YYYYMMDD>.json`，schema `openalpha.pool/v1`。

**生成池**（`scripts/build_pool.py`）：

| 参数 | 说明 | 默认 |
| --- | --- | --- |
| `--horizon` | `ultra_short` / `short` / `medium_long` | `short` |
| `--top` | 取前 N 名 | 20 |
| `--data-root` | 行情库根目录 | 环境变量/默认路径 |
| `--as-of` | 时点截断，默认行情库最新交易日 | — |
| `--kline-limit` | 每只取多少根日 K | 250 |
| `--min-price` | 剔除低价/仙股 | 2.0 |
| `--min-amount` | 最小成交额 | 1e8 |
| `--min-amt-change` | 最小成交额变化 | 0 |
| `--cooling` / `--cool-max` | 冷却与冷却期最大涨幅约束 | 0 / 60 |
| `--max-stale-days` | 最后交易日落后上限（自然日） | 5 |
| `--min-listed-days` | 上市天数下限，剔除次新 | 250 |
| `--workers` | 并发数 | 8 |
| `--json` / `--csv` | 同时写出完整 JSON / 前 N 名 CSV | — |

```bash
PYTHONPATH=src python3 -m openalpha.cli data --build        # 先确保 catalog 新鲜
python3 scripts/build_pool.py --horizon short --top 20 --json out/pool/pool_short_20261127.json
python3 scripts/build_pool.py --horizon ultra_short --top 20
```

**池怎么被默认使用**

| 入口 | 不给代码时 | 关闭方式 |
| --- | --- | --- |
| `cli screen` | 读 `out/pool/pool_<horizon>_*.json` 最新一个 | `--no-pool`（则必须给 `--symbols`） |
| `cli backtest` | 同上 | `--no-pool`（则必须给 `--symbols` 或 `--bars`） |
| `POST /api/screener/run` | 同上 | 传 `"no_pool": true` |
| `POST /api/backtest` | 同上 | 传 `"no_pool": true` |

- 显式指定池：`--pool out/pool/pool_short_20261127.json`（Web 传 `"pool": "..."`）
- 结果里会带 `pool` 元数据：`path` `horizon` `as_of` `count` `universe` `source` `quality` `fallback`
- **找不到对应周期会明确报错**，列出已有周期，并提示先跑 `scripts/build_pool.py`；**不会静默换成全市场**

> 这是有意为之：静默回退全市场会让你以为在跑一个 20 只的池，实际跑了几千只，回测含义完全不同。

---

## 7. 三周期选股

### 7.1 三套周期与因子

| 周期 | 持仓区间 | 最少日 K | 主要因子 |
| --- | --- | --- | --- |
| `ultra_short` 超短线 | 1–3 个交易日（T+1 为主） | 25 | 3 日动量、量比、收盘位置、20 日突破、振幅、RSI；当日涨幅 ≥9.5% 由强度因子降分以抑制追高 |
| `short` 短线 | 1–4 周 | 65 | 均线多头结构、20 日动量、MACD 柱、RSI、量能趋势、60 日回撤、MA20 斜率 |
| `medium_long` 中长线 | 3–12 个月及以上 | 130 | 站上 MA120、120 日动量、波动率、最大回撤、Calmar、MA60 斜率，以及可选基本面（ROE / PE / PB / 营收增速 / 利润增速） |

### 7.2 输出怎么读

`--json` 顶层：

`schema_version` `horizon` `label` `holding_period` `as_of` `universe_size` `scored_count` `selected_count` `top_n` `candidates` `gaps` `data_sources` `methodology` `focus` `risk_note` `disclaimer`（默认池时还有 `pool`）

每个 candidate：

| 字段 | 含义 |
| --- | --- |
| `symbol` `rank` `score` | 代码、名次、得分 |
| `selected` | 是否入选观察（得分 ≥ 阈值 **且** 在前 N 名） |
| `status` | `ok` / `partial` / `insufficient_data` |
| `confidence` | `full` / `partial` |
| `factors` / `observations` | 逐因子得分与观测值（含 source/as_of/quality） |
| `reasons` | 命中理由 |
| `gaps` | 该标的的数据缺口 |

### 7.3 三条容易误解的行为

1. **缺因子不补 0**：日 K 不足、均量为零、基本面缺出处时**跳过该因子**，对剩余权重重新归一化，并把标的标为 `partial`。所以「partial 的高分」不等于「全面优秀」。
2. **★ 是观察不是推荐**：得分 ≥ 60 且进前 N 名才标 ★；未达标者仍展示在排序表里，只是排序参考。
3. **中长线缺基本面就只按价格排**：没给带出处的 ROE/PE/PB 时，中长线评分仅基于价格序列，置信度降级。

### 7.4 给中长线补基本面

`--fundamentals` 指向一个以代码为键的 JSON，**每项必须自带 `value/source/as_of/quality`**：

```json
{
  "600519": {
    "roe":        {"value": 25.0, "source": "公司年报", "as_of": "2025-12-31", "quality": "primary"},
    "pe":         {"value": 28.5, "source": "自算",     "as_of": "2026-11-27", "quality": "secondary"},
    "revenue_growth": {"value": 12.3, "source": "公司年报", "as_of": "2025-12-31", "quality": "primary"}
  }
}
```

也可以让 provider 直接产出这个结构：`to_screener_fundamentals()` 的输出即可直接喂入；PE/PB 需另行提供，未传时写缺口。

---

## 8. 回测与验证

### 8.1 成交与成本假设

- **T+1**：信号在 T 日收盘产生，**T+1 日收盘成交**。不用信号当日价格成交，避免执行时点前视。
- **整手**：按 100 股整数倍买入；现金不足一手时**跳过并写缺口**，不借钱。
- **成本**：双边佣金 + 卖出印花税 + 单边滑点。
- **不做参数寻优**：回测只验证规则，不替你找最优参数。

### 8.2 样本内外与过拟合审计

```bash
PYTHONPATH=src python3 -m openalpha.cli backtest --train-test --train-ratio 0.7 --trials 20
```

- 按**标的自身日期**切分样本内外，样本外不参与任何参数选择。
- `--trials` 是你**显式声明**的策略试验次数——试了 20 次挑最好的，和试 1 次，过拟合风险不同。
- 输出含 `return` 与 `observations`，可直接交给 `backtest_overfit` 技能审计收益与夏普衰减。

### 8.3 怎么读回测结果

`metrics` 字段：

| 字段 | 含义 | 怎么用 |
| --- | --- | --- |
| `total_return_pct` | 区间总收益（%） | 看方向，不看绝对值 |
| `annual_return_pct` | 年化收益（%） | 跨不同长度回测比较 |
| `annual_volatility_pct` | 年化波动（%） | 收益/波动的分母 |
| `sharpe` | 夏普 | 风险调整后收益 |
| `max_drawdown_pct` | 最大回撤（%） | **最该先看的一列** |
| `win_rate_pct` | 胜率（%） | 单独看会误导，配合 `payoff` |
| `payoff` | 盈亏比 | 低胜率 + 高盈亏比也可能成立 |
| `avg_win` / `avg_loss` | 平均盈利/亏损 | 检查是否被少数大赢单撑起 |
| `trade_count` | 成交笔数 | 太少则统计不显著 |
| `trading_days` | 交易日数 | 与 `observations` 一起看样本量 |
| `cost_total` | 总成本 | 高频策略里常被低估 |
| `start_equity` / `end_equity` | 期初/期末权益 | 对账 |
| `execution_lag_days` | 执行滞后天数 | 应为 1（T+1） |
| `return` | 区间收益（小数） | 供审计技能读取 |

**正确姿势**：先看 `max_drawdown_pct` 和 `trade_count`，再看 `sharpe`，最后才看 `total_return_pct`。一个 12% 收益配 29% 回撤、64 笔交易的策略，和一个 12% 收益配 8% 回撤的策略，风险完全不同。

---

## 9. 监控告警

### 9.1 14 类规则

| `kind` | 含义 | 需要的数据 | 关键参数 |
| --- | --- | --- | --- |
| `day_change` | 日内涨跌幅 | 实时快照 | `threshold`（%） |
| `gap` | 跳空 | 快照 + 前收 | `threshold`（%） |
| `cost_take_profit` | 相对成本止盈 | 快照 + 成本价 | `threshold`、`params.cost` |
| `cost_stop_loss` | 相对成本止损 | 快照 + 成本价 | `threshold`、`params.cost` |
| `trailing_stop` | 追踪止盈 | 快照 + 最高价 | `threshold`、`params.high` |
| `volume_spike` | 放量 | 快照 + 均量 | `threshold`（倍） |
| `capital_flow` | 主力资金流 | 资金流 provider 或手工 `net_flow` | `threshold` |
| `ma_cross` | 均线交叉 | 日 K | `params.fast/slow` |
| `rsi` | RSI 超买超卖 | 日 K | `threshold` |
| `macd` | MACD 信号 | 日 K | `params` |
| `kdj` | KDJ 信号 | 日 K | `params` |
| `bollinger` | 布林带突破 | 日 K | `params.period/k` |
| `announcement` | 公告 | 公告 provider | `params` |
| `daily_review` | 每日复盘 | 快照 | — |

数据分层：快照类（`day_change` `gap` `cost_*` `trailing_stop` `volume_spike` `daily_review`）、日 K 类（`ma_cross` `rsi` `macd` `kdj` `bollinger`）、资金流类（`capital_flow`）、事件类（`announcement`）。

### 9.2 规则 JSON

```json
{
  "scan_interval_seconds": 300,
  "rules": [
    {
      "id": "chg_600519",
      "symbol": "600519",
      "kind": "day_change",
      "level": "intraday",
      "threshold": 4,
      "enabled": true,
      "cooldown_minutes": 30,
      "note": "日内异动"
    }
  ]
}
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 规则唯一标识 |
| `symbol` | 是 | 标的代码 |
| `kind` | 是 | 上表 14 类之一 |
| `level` | 否 | `intraday` / `daily` / `event`，未填按 kind 推断 |
| `threshold` | 视规则 | 阈值 |
| `params` | 否 | 规则专属参数 |
| `enabled` | 否 | 默认 `true` |
| `cooldown_minutes` | 否 | 默认 30，同规则冷却去重 |

### 9.3 运行行为

- **单次 vs 常驻**：`--once` 扫一次；`--loop --interval 300` 常驻。
- **冷却去重**：同规则在 `cooldown_minutes` 内不重复告警。
- **公告基线**：首次扫描只建立基线，不把历史公告全报一遍。
- **资金流自动取数**：`capital_flow` 未手工给 `net_flow` 时自动取最新主力净额；取数失败只写缺口，不回退占位值。
- **证据随行**：扫描结果带 `data_sources`，列出 provider、来源与等级。

---

## 10. 交易执行与风控

### 10.1 三种 broker

| 类型 | 行为 | 用途 |
| --- | --- | --- |
| `paper`（默认） | 本地纸面撮合，记台账 | 演练、验证规则 |
| `manual` | 只登记人工成交 | 记录线下真实操作 |
| `live` | 适配器协议，**须调用方注入持牌券商官方客户端** | 接真实券商 |

**仓库不内置任何券商协议或密钥**，`live` 只提供接口形状。

### 10.2 风控检查项

`--config` 支持的字段：

| 字段 | 作用 |
| --- | --- |
| `account_equity` | 账户权益，风险预算基数 |
| `risk_pct` | 单笔风险预算（%），与止损距离一起决定上限 |
| `max_order_value` | 单笔最大金额 |
| `max_exposure_pct` | 总仓位上限 |
| `existing_exposure_pct` | 现有仓位（用于校验加仓后是否超限） |
| `max_sector_pct` | 单行业上限 |
| `sector_exposure_pct` | 现有行业敞口 |
| `lot_size` | 每手股数（默认 100） |
| `max_price_deviation_pct` | 限价相对参考价的最大偏离 |
| `reference_price` | 参考价（`--live-price` 时用真实最新价替代） |
| `dry_run` | 是否只预演 |
| `use_live_price` | 是否用真实行情取价 |
| `confirm_phrase` | 提交确认短语 |

会被拒的典型情形：

- 订单不关联已登记计划
- 买入没有止损，或止损宽于计划止损
- 数量超过风险预算反推的上限
- 非整手
- 追价（限价偏离参考价过大）
- 加仓后超总仓位或行业集中度

### 10.3 三层闸门

要真正提交一单纸面成交，需同时满足：

1. **关闭预演**：`--no-dry-run`（或 config `dry_run: false`）
2. **显式提交**：`--submit`
3. **确认短语**：`--confirm CONFIRM-PAPER`（可由 `confirm_phrase` 改）

网页端还多一层：服务启动时必须带 `--allow-paper-submit`，否则页面只能预演。

### 10.4 真实行情取价

加 `--live-price`（Web 勾选「使用真实行情价」）：

- 用东财真实最新价替代 `reference_price` 做偏离校验
- 订单不填 `price` 时按最新价自动定价
- 取价证据（provider / 来源 / 时点 / 等级 / 原文）写入风控检查与审计链
- **取价失败直接阻断**，不回退旧价

### 10.5 交易账本：把交易、监控、复盘连成闭环

三块能力原本是分开的：`broker` 记成交、`monitor` 盯行情、`trading.journal_review` 算复盘。`journal` 模块把中间缺失的「持仓与盈亏账本」补上：

```text
broker 成交 → order_events / broker_audit.jsonl
                    ↓  FIFO 重建
        journal：持仓 · 已平仓盈亏 · 复盘统计
                    ↓  watch 生成规则
        monitor：按持仓成本做止盈/止损/追踪止盈告警
```

| 环节 | 命令 / 接口 | 产出 |
| --- | --- | --- |
| 记录成交 | `broker --submit ...` | 台账 JSONL + 审计链 |
| 重建账本 | `journal` / `GET /api/journal` | 持仓、已平仓、已实现盈亏 |
| 复盘 | `review` / `GET /api/journal` | 胜率、盈亏比、期望、连续亏损、处置效应 |
| 转监控 | `watch` / `POST /api/journal/rules` | 可直接 `monitor --config` 的规则 |

**与「行情与组合」页签的区别**：

- **组合（portfolio）**：手工维护持仓与现金，按需估值，适合「我实际持有什么」。
- **账本（journal）**：从成交自动重建，适合「我这段时间交易做得怎么样」。两者不互相覆盖。

**每日盘后建议顺序**：

```bash
PYTHONPATH=src python3 -m openalpha.cli journal              # 今天有没有新成交、持仓对不对
PYTHONPATH=src python3 -m openalpha.cli review               # 纪律指标有没有恶化
PYTHONPATH=src python3 -m openalpha.cli watch --out monitor.json   # 持仓变了就重生成监控规则
```

> 账本只认台账里真实记录过的成交。手工在券商 App 下的单，用 `broker --broker manual` 补录，才能进复盘；不补录就不会被统计，也不会被「假设」出来。

### 10.6 接入历史对账单（本地）

券商导出的对账单可以先清洗成 JSON、导入 MySQL 做汇总，再导出成本地台账；`journal` / `review` / 工作台「交易复盘」页会自动读取，不需要每次启动都连数据库。

```bash
# 1) 对账单 xls → out/import/trades.json（清洗、去重、保留原始 22 字段）
# 2) 可选：导入 MySQL 并生成汇总表/视图
python3 scripts/import_trades_mysql.py --ask-password
python3 scripts/build_trade_summary.py --ask-password
# 3) 导出为 journal 台账（只写本地 .openalpha/trades_export.jsonl）
python3 scripts/export_mysql_to_journal.py --ask-password
# 4) 复盘（自动合并 broker 台账 + 历史对账单）
python3 -m openalpha.cli journal
python3 -m openalpha.cli review
```

- 导出记录 `event=statement_trade`，带 `fee`（手续费+印花税+过户费+其他费），所以盈亏与 MySQL 汇总**同口径（含费用）**。
- **平仓笔数口径**：`journal` 按卖出委托聚合（一次卖出=一笔），MySQL `trade_pnl` 按批次配对计数（一次卖出可能拆成多批），后者更大；两者**已实现金额一致**，差异仅来自分组舍入。
- **账本边界**：对账单覆盖不到更早的建仓时，卖出会出现「无对应持仓」缺口。这些交易不计入已实现盈亏，也不臆造成本，缺口会在 `gaps` 里列出。
- 导出的 `trades_export.jsonl` 属于本地账本，默认被 `.gitignore` 忽略，不会随仓库分发。

---

## 11. 组合风险

### 11.1 输入格式

```json
{
  "sh600519": {"weight_pct": 40, "returns": [0.01, -0.02, "...至少 20 个..."]},
  "sz000001": {"weight_pct": 30, "returns": [0.00, 0.01, "...与上一只等长..."]},
  "sh601318": {"weight_pct": 30, "returns": [-0.01, 0.02, "...等长..."]}
}
```


### 11.2 硬性约束

| 约束 | 违反后果 |
| --- | --- |
| 每个标的 ≥ 20 个收益观测 | 报错 `至少需要 20 个收益观测` |
| 多标的序列等长 | 报错，不补零对齐 |
| `weight_pct` ∈ [0, 100] | 报错 |
| 基准序列与收益等长 | 报错 |

### 11.3 输出指标

| 指标 | 含义 | 读法 |
| --- | --- | --- |
| 相关矩阵 | 两两相关系数 | 找「以为分散实际同涨同跌」的仓位 |
| 年化波动 | 组合波动率 | 与收益比较 |
| VaR / CVaR（历史模拟 + 参数法） | 给定置信度的最大/尾部损失 | 两种方法差异大说明分布厚尾 |
| Beta | 对基准的敏感度 | 需给 `--benchmark` |
| HHI | 集中度 | 越高越集中 |
| 分散化比率 | 加权波动 / 组合波动 | >1 表示有分散效果 |
| 边际风险贡献 | 各标的对组合风险的贡献 | 权重小但贡献大的要警惕 |

---

## 12. 反馈闭环

三条路径，共用同一套台账解析：

```bash
# 1) 本地记录
PYTHONPATH=src python3 -m openalpha.cli feedback-add --kind correction \
  --content "PE 时点应标注为 2026Q2" --target "研究报告"

# 2) 导出为 issue 正文
PYTHONPATH=src python3 -m openalpha.cli issue-body <反馈ID>

# 3) GitHub 侧：给 issue 打 feedback 标签后，工作流自动 sync
#    status:triaged / status:accepted / status:rejected / status:fixed 会更新台账状态
#    本地模拟：
PYTHONPATH=src python3 -m openalpha.cli feedback-sync --issue-json issue.json --event opened
```

同步按 issue 编号幂等，不会重复入账；`edited` 事件会同步正文修订。

---

## 13. 典型工作流配方

### 13.1 每日盘后 15 分钟

```bash
# 1) 更新行情（先 dry-run 看范围）
PYTHONPATH=src python3 -m openalpha.cli market-update --dry-run
PYTHONPATH=src python3 -m openalpha.cli market-update

# 2) 扫一次监控
PYTHONPATH=src python3 -m openalpha.cli monitor --config monitor.json --once
PYTHONPATH=src python3 -m openalpha.cli alert-list --limit 20

# 3) 复盘当日事件流
PYTHONPATH=src python3 -m openalpha.cli db events --limit 30
```

### 13.2 周末选股 → 回测 → 风控预演

```bash
# 1) 建三套池
python3 scripts/build_pool.py --horizon ultra_short --top 20
python3 scripts/build_pool.py --horizon short --top 20
python3 scripts/build_pool.py --horizon medium_long --top 20

# 2) 看短线池排序
PYTHONPATH=src python3 -m openalpha.cli screen --horizon short --limit 10

# 3) 用同一个池回测，带样本内外
PYTHONPATH=src python3 -m openalpha.cli backtest --horizon short --limit 280 --train-test --trials 20

# 4) 假设已持仓，算组合风险
PYTHONPATH=src python3 -m openalpha.cli risk --positions positions.json --json

# 5) 对入选标的写计划、做风控预演（不提交）
PYTHONPATH=src python3 -m openalpha.cli broker --order order.json --plan plan.json \
  --config '{"account_equity":200000,"risk_pct":1,"dry_run":true}'
```

### 13.3 公告事件复核

```bash
PYTHONPATH=src python3 -m openalpha.cli research "重大事项梳理" \
  --provider cninfo --ticker 600519 --report-type 年报 --page-size 20 --json
```

### 13.4 告警到计划草案（全人工确认）

```bash
PYTHONPATH=src python3 -m openalpha.cli alert-list --limit 10
# 人工按告警 ID 填 plans.json / orders.json
PYTHONPATH=src python3 -m openalpha.cli alert-plan \
  --alerts alerts.json --plans plans.json --orders orders.json --json
# 仍不提交；要提交需 --auto-submit --acknowledge --confirm ...
```

### 13.5 用 SQL 做复盘统计

```bash
# 各标的告警数
PYTHONPATH=src python3 -m openalpha.cli db query \
  "SELECT symbol, COUNT(*) AS n FROM alerts GROUP BY symbol ORDER BY n DESC LIMIT 10"

# 最近选股批次
PYTHONPATH=src python3 -m openalpha.cli db query \
  "SELECT * FROM v_screener_latest LIMIT 20"

# 行情覆盖
PYTHONPATH=src python3 -m openalpha.cli db query \
  "SELECT * FROM v_kline_coverage ORDER BY bars DESC LIMIT 20"
```

### 13.6 盘后交易复盘

```bash
# 1) 看账本：持仓是否与券商一致
PYTHONPATH=src python3 -m openalpha.cli journal

# 2) 复盘纪律：胜率 / 盈亏比 / 期望 / 连续亏损 / 处置效应
PYTHONPATH=src python3 -m openalpha.cli review

# 3) 持仓变了，重生成监控规则并跑一次
PYTHONPATH=src python3 -m openalpha.cli watch --out monitor.json
PYTHONPATH=src python3 -m openalpha.cli monitor --config monitor.json --once

# 4) 把复盘结论存档（JSON）
PYTHONPATH=src python3 -m openalpha.cli review --json > reports/review-$(date +%F).json
```

---

## 14. 排错手册

| 症状 | 原因 | 处理 |
| --- | --- | --- |
| `ModuleNotFoundError: No module named 'openalpha'` | 没设 `PYTHONPATH` 也没安装 | `PYTHONPATH=src python3 -m ...`，或 `pip install -e .` |
| `ModuleNotFoundError: No module named 'pyarrow'` | 未装可选依赖 | `pip install -e ".[local-data]"`；或改用 `--source eastmoney` 跳过本地库 |
| `未找到 short 周期股票池` | `out/pool` 没有对应周期文件 | 先跑 `python3 scripts/build_pool.py --horizon short`；或给 `--symbols`；或 `--no-pool` |
| `股票池结构不符合 openalpha.pool/v1` | 池文件来自旧版本或被手改 | 用 `scripts/build_pool.py` 重新生成 |
| 选股结果全是 `insufficient_data` | 日 K 根数不足周期门槛 | 提高 `--kline-limit`；或确认本地库已收录该代码 |
| `sh600519.returns 至少需要 20 个收益观测` | `risk` 样本不足 | 补足至少 20 个收益观测 |
| `positions 序列必须等长` | 多标的收益长度不一致 | 对齐日期后重算，不做补零 |
| `只读查询被拒绝` | SQL 含写操作或多语句 | 只发单条 `SELECT/WITH/EXPLAIN/VALUES` |
| 时点报错 | 格式不在支持范围 | 用 `YYYY-MM-DD`/`YYYY-MM`/`YYYYQn`/`YYYYHn`/`YYYY`/`A~B`；或去掉 `--strict-as-of` 看宽松解析 |
| `端口 8765 已被占用` | 旧进程未退 | `lsof -nP -iTCP:8765 -sTCP:LISTEN` 找到 PID 后停止，或换 `--port 8766` |
| 行情接口返回空/缺口 | 网络、限流或代码不在覆盖范围 | 看 `gaps`；确认 6 位 A 股代码；稍后重试；或切 `--kline-provider local` |
| 网页端点提交被拒 | 启动未带 `--allow-paper-submit`，或未过风控 | 重启加该参数；并检查计划、止损、整手、偏离度 |
| `journal` 显示 0 笔成交 | 台账路径不对，或只用过 `dry_run` | 确认 `--ledger` 指向实际台账；先用 `broker --submit` 记录一笔纸面成交 |
| `journal` 里卖出「无对应持仓」 | 台账缺买入记录，或买入走了另一个台账文件 | 用多个 `--ledger` 合并，或用 `--db` 读 `order_events` |
| `watch` 生成 0 条规则 | 当前没有持仓，或阈值都传了 0 | 先确认 `journal` 有持仓；阈值留默认值 |
| `catalog stale` 提示 | 源 parquet 比 catalog 新 | `data --build` 重建 |
| 推送/拉取 Git 报 `Empty reply` / `502` | 代理到 GitHub 隧道不稳（开发场景） | `git -c http.version=HTTP/1.1 -c http.postBuffer=524288000 push` 重试 |

---

## 15. 安全与合规边界

**它做什么**

- 把显式输入的计算结果、真实数据源的观测值，整理成带来源/时点/等级的**证据链**
- 用确定性规则做选股排序、回测、风控检查、监控告警
- 在**纸面**账户里演练下单，并把每一步写入审计链

**它不做什么**

- ❌ 不预测涨跌、不推荐买卖、不替你决定仓位
- ❌ 不编造任何行情、财务或公告数据；拿不到就写缺口
- ❌ 不内置券商协议、密钥，也不发送真实资金委托
- ❌ 不做参数寻优；回测里的阈值是方法论默认值，不是历史最优

**你需要自己承担的**

- 输入数据的真实性与时效（工具只负责标注来源与等级，不替你核实）
- `primary` 等级的声明（标错等级是使用者的责任）
- 真实交易决策与后果

**固定免责声明**：所有报告、回测、选股、风控输出都附加免责声明，不可关闭。含买卖、仓位类表述时额外加审计标记。

---

## 附录 A：目录与产物

| 路径 | 内容 | 是否入库 |
| --- | --- | --- |
| `src/openalpha/` | 全部代码 | 是 |
| `out/pool/` | 股票池 JSON / CSV | 视需要 |
| `.openalpha/openalpha.db` | SQLite 数据库 | 否（gitignore） |
| `.openalpha/local_catalog.parquet` | 行情索引 | 否 |
| `data/feedback.jsonl` | 反馈台账 | 是（由工作流回写） |
| `data/notes/` | 本地笔记检索源 | 是 |
| `reports/` | 演练与复盘记录 | 是 |
| `docs/` | 架构、数据规范、插件指南、本手册 | 是 |

---

## 附录 B：数据契约

**报告 `openalpha.report/v1`**

```json
{
  "schema_version": "openalpha.report/v1",
  "question": "...",
  "generated_at": "...",
  "findings": [
    {"statement": "...", "caveat": "...", "evidence": [
      {"id": "...", "statement": "...", "metric": "...", "value": 10.0, "unit": "...",
       "source": "...", "quality": "primary|secondary", "as_of": "...",
       "as_of_structured": {...}, "as_of_error": null, "citation": "..."}
    ]}
  ],
  "conflicts": [],
  "gaps": [],
  "flags": [],
  "disclaimer": "..."
}
```

**选股 `openalpha.screener/v1`**：见 [§7.2](#72-输出怎么读)

**股票池 `openalpha.pool/v1`**

```json
{
  "schema_version": "openalpha.pool/v1",
  "horizon": "short",
  "as_of": "2026-11-27",
  "generated_at": "2026-11-28 01:30:00",
  "data_source": {"source": "...", "quality": "secondary"},
  "stats": {"universe": 5478},
  "items": [{"rank": 1, "symbol": "sh600519", "score": 89.8}]
}
```

**Provider 来源等级契约**：只允许 `primary` / `secondary`，由 `python3 scripts/check_quality_contract.py` 静态检查，CI 与 PR 模板强制。

---

## 文档维护

- 本手册随功能演进更新；发现与代码不一致，请按 [CONTRIBUTING.md](../CONTRIBUTING.md) 提 issue 或 PR。
- 命令与参数以 `--help` 为准；本手册与 `--help` 冲突时，以代码为准并欢迎修正文档。
- 相关阅读：[ARCHITECTURE.md](ARCHITECTURE.md) · [DATA_POLICY.md](DATA_POLICY.md) · [PLUGIN_GUIDE.md](PLUGIN_GUIDE.md) · [ROADMAP.md](../ROADMAP.md)
