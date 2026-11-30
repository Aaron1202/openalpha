# OpenAlpha · 开源协作投研 Agent

一个由社区共同完善的投资研究 Agent。它的目标不是"给出一个股票代码"，而是**把每一条结论都变成可追溯、可反驳、可改进的证据链**。

## 为什么是开源协作

投研能力分散在无数人的笔记、数据源和分析框架里。OpenAlpha 把三件事做成公共接口：

- **工具（Tool）**：计算、检索、行情、公告等能力；
- **数据源（Provider）**：由社区接入真实数据，代码库中不内置任何行情数字；
- **技能（Skill）**：分析方法论，例如估值框架、财报解读、产业链映射。

任何人都可以用 issue 指出错误、用 PR 贡献技能，反馈会被记录成结构化条目并导出为 GitHub issue，形成闭环。

## 三条不可妥协的红线

1. **不编造数据**：数据源未覆盖时输出数据缺口，绝不生成"看起来合理"的数字。
2. **可追溯**：每个进入报告的数字都必须带来源、时点和来源等级（一手/非一手/未核实）。
3. **时点有口径**：`as_of` 会被结构化为区间与精度，校验日期合法性、交易日状态与财年边界；无法结构化的时点会被显式标记。
4. **分歧不隐藏**：同一指标、同一时点出现不同数值时列出全部取值与来源，不静默挑选其一。
5. **强制免责声明**：报告始终附加免责声明；含买卖、仓位类表述时额外审计标记。

这些不是文档建议，而是写在 `models.py` / `asof.py` / `audit.py` 里的运行时约束。

## 快速开始

> 完整使用手册见 **[docs/USAGE.md](docs/USAGE.md)**：安装与环境、16 个 CLI 命令详解、Web 工作台 API、数据体系、选股回测、监控交易、工作流配方与排错。

```bash
python3 -m pip install -e .            # 安装（无第三方运行时依赖）
PYTHONPATH=src python3 examples/demo.py  # 离线演示
python3 -m pytest -q                   # 运行测试

# 启动金融一体化工作台（默认只监听本机）
python3 -m openalpha.web.server --port 8765
# 或安装后：openalpha-web --port 8765
# 浏览器打开 http://127.0.0.1:8765
# 如需在网页端显式确认后提交纸面订单，追加 --allow-paper-submit（默认仅预演）
# 让监控与下单默认接入东方财富真实行情（第三方，secondary，需核实原文）：追加 --live-price
# 本地 SQLite 数据库默认启用（<root>/.openalpha/openalpha.db，已 gitignore）；加 --no-db 可关闭
python3 -m openalpha.web.server --port 8765 --live-price --allow-paper-submit
```

命令行示例：

```bash
# 用调用方提供的数字计算指标；未提供数据源时自动报告缺口
python3 -m openalpha.cli research "按给定输入计算 PE" \
  --numbers '{"pe":{"price":10,"eps":0.5}}' --as-of 2026-11-27 --ticker 600519

# 接入巨潮资讯网一手公告，输出机器可读证据链
python3 -m openalpha.cli research "公告梳理" --provider cninfo --ticker 600519 --json

# 时点校验：支持 2026Q2 / 2026H1 / 2026-06 / YYYY-MM-DD / A~B 区间
python3 -m openalpha.cli research "估值" \
  --numbers '{"pe":{"price":10,"eps":0.5}}' --as-of 2026Q2 \
  --fiscal-year-end 12-31 --holidays 2026-10-01,2026-10-02 --strict-as-of --json

# 启用内置技能（默认不启用，避免改变既有报告结构）
python3 -m openalpha.cli research "技能分析" --skills all \
  --numbers '{"dcf":{"cashflows":[100,120],"discount_rate":0.1},"financials":{"revenue":{"current":120,"previous":100}},"backtest":{"in_sample":{"sharpe":2},"out_of_sample":{"sharpe":0.8}}}' \
  --as-of 2026Q2 --json

# 量化分析：只使用调用方提供的价格或收益序列，不访问外部行情
python3 -m openalpha.cli research "量化分析" --skills quantitative \
  --numbers '{"quant":{"prices":[100,110,99,108.9,120,132],"indicators":["cumulative_return","volatility","max_drawdown","sharpe","sma"],"params":{"sma":{"period":5}}}}' \
  --as-of 2026-11-27 --json

# 三周期选股：候选池必须显式给出，日 K / 快照来自真实行情 provider
python3 -m openalpha.cli screen --symbols 600519,000858,601318 \
  --horizon short --limit 3 --kline-limit 150
# 周期：ultra_short 超短线 / short 短线 / medium_long 中长线
# --json 输出完整排序、逐因子证据链与数据缺口；--no-quote 仅用日 K
# --fundamentals 传入以代码为键、逐项带 value/source/as_of/quality 的 JSON 文件

# 离线技能路径：把候选日 K 与出处放进 numbers.screener（结构见下节），
# 用 --skills stock_screener 产出带出处的 Evidence；引擎不内置任何默认股票池

# 资深交易员规则：仓位由风险预算反推，缺失的集中度输入会写入数据缺口
python3 -m openalpha.cli research "仓位检查" --skills trader_playbook \
  --numbers '{"trader":{"capability":"position_size","config":{"account_equity":100000,"entry":10,"stop":9.2,"risk_pct":1,"existing_exposure_pct":30,"max_exposure_pct":60}}}' \
  --as-of 2026-11-27 --json

# 常驻监控：单次扫描或用 --loop --interval 300 常驻；告警写入 JSONL 台账
python3 -m openalpha.cli monitor --rules '{"rules":[{"id":"chg","symbol":"600519","kind":"day_change","threshold":4}],"scan_interval_seconds":300}' --once
python3 -m openalpha.cli alert-list

# 下单风控预演：不关联计划 / 超风险预算 / 追价都会被拒绝；默认只预演
python3 -m openalpha.cli broker \
  --order '{"symbol":"600519","side":"buy","quantity":100,"price":10,"stop_price":9.2,"plan_id":"p1"}' \
  --plan '{"symbol":"600519","entry":10,"stop":9.2,"target":12,"catalyst":true,"trend":true,"volume":true,"market_support":"支持","sector_support":"主线","stop_confirm":"收盘破位","on_invalidation":"减半观察"}' \
  --config '{"account_equity":100000,"risk_pct":1,"dry_run":true}'
# 纸面提交（不会连接真实券商）：追加 --submit --no-dry-run --confirm CONFIRM-PAPER --fill-price 10.02
python3 -m openalpha.cli broker-log

# 本地交易账本与复盘：成交 → 持仓 → 已平仓盈亏 → 复盘统计
python3 -m openalpha.cli journal                 # 当前持仓与已实现盈亏
python3 -m openalpha.cli journal-add --symbol 600519 --side buy --quantity 100 --price 1460 --fee 5  # 更新持仓：补录成交
python3 -m openalpha.cli review --json           # 胜率 / 盈亏比 / 期望 / 连续亏损
# 从持仓生成止盈止损规则，直接喂给监控
python3 -m openalpha.cli watch --out monitor.json
python3 -m openalpha.cli monitor --config monitor.json --once

# 真实行情联动：monitor 默认取东方财富实时快照 + 日 K，扫描结果带 data_sources 证据
python3 -m openalpha.cli monitor --rules '{"rules":[{"id":"chg","symbol":"600519","kind":"day_change","threshold":0.2},{"id":"review","symbol":"600519","kind":"daily_review"}],"scan_interval_seconds":300}' --once

# --live-price 取真实最新价校验限价偏离；订单不填 price 时按最新价自动定价，证据写入审计链
python3 -m openalpha.cli broker \
  --order '{"symbol":"600519","side":"buy","quantity":100,"stop_price":1399,"plan_id":"p1"}' \
  --plan '{"symbol":"600519","entry":1472.36,"stop":1400,"target":1600,"catalyst":true,"trend":true,"volume":true,"market_support":"支持","sector_support":"主线","stop_confirm":"收盘破位","on_invalidation":"减半观察"}' \
  --config '{"account_equity":2000000,"risk_pct":1,"dry_run":false}' \
  --live-price --submit --no-dry-run --confirm CONFIRM-PAPER
# 完整真实数据演练记录（含告警、风控检查、成交与审计链）见 reports/live-trade-2026-11-27.md

# 记录一条社区反馈，并导出为 GitHub issue 正文
python3 -m openalpha.cli feedback-add --kind correction \
  --content "PE 时点应标注为 2026Q2" --target "投研报告：按给定输入计算 PE"
python3 -m openalpha.cli issue-body <反馈ID>

# 本地验证一次 issue 同步（GitHub 侧由工作流自动触发）
python3 -m openalpha.cli feedback-sync --issue-json issue.json --store data/feedback.jsonl

# 本地数据库：初始化、导入既有台账、只读查询、导出与完整性检查
python3 -m openalpha.cli db init
python3 -m openalpha.cli db import --root .
python3 -m openalpha.cli db status
python3 -m openalpha.cli db query "SELECT kind, COUNT(*) AS n FROM alerts GROUP BY kind"
```

GitHub 侧提交带 `feedback` 标签的 issue 后，`feedback-sync` 工作流会把正文解析成结构化条目，写入 `data/feedback.jsonl` 并作为提交回写仓库。同步按 issue 编号幂等，不会重复入账；维护者打上 `status:triaged` / `status:accepted` / `status:rejected` / `status:fixed` 标签即可更新台账状态，`edited` 事件会同步正文修订。

演示输出不会包含任何虚构行情数据：行情工具在没有配置 provider 时会明确报告"当前数据源未覆盖"。接入 `--provider cninfo` 后，公告标题、披露日期和 PDF 原文链接全部来自巨潮资讯网；`--json` 输出 `openalpha.report/v1` 证据链，包含每条 Evidence 的 id、来源、结构化时点、数值、来源等级，以及 `conflicts`（证据分歧）字段。

Provider 必须声明 `quality` 契约（仅 `primary` / `secondary`），提交时由 `python3 scripts/check_quality_contract.py` 静态检查，CI 与 PR 模板均强制。

### 量化分析

`quantitative` 技能（默认不启用）用调用方显式提供的 `prices` 或 `returns` 序列计算指标，结果和计算器一样是不可核实来源的证据：

- **收益**：累计收益率、年化收益率（可配 `periods_per_year`，默认 252）
- **风险**：年化波动率、最大回撤、历史模拟 VaR / CVaR（可配 `confidence`，默认 0.95）
- **风险调整**：夏普、索提诺（可配 `risk_free_rate`）、卡玛比率
- **技术指标**：SMA、EMA、RSI（Wilder 平滑）、MACD（快线/信号线/柱）、布林带（上/中/下轨）

用 `indicators` 选择需要的指标，`params` 传各指标参数；不传则计算全部可算指标。序列为空、含非数/非正数、周期超过序列长度时会写入数据缺口，**不会生成任何占位数字**；只有 `returns` 而没有 `prices` 时，依赖价格区间的最大回撤、卡玛与技术指标会被明确跳过。这些数据未经外部核实，不能等同于真实行情——接入真实行情 provider 前，它们只适合做方法论演示与口径校验。

### 三周期选股

`stock_screener` 技能与 `screen` 命令按持仓周期分层筛选，输出 `openalpha.screener/v1`：排序表、逐因子得分与观测值证据、命中理由、数据缺口与免责声明。**它不内置股票池、不预测涨跌、不构成荐股**，候选代码、日 K 与出处必须显式提供；因子阈值是方法论默认值，不是任何市场的历史最优参数。

| 周期 | 持仓区间 | 最少日 K | 主要因子 |
| --- | --- | --- | --- |
| `ultra_short` 超短线 | 1–3 个交易日（T+1 为主） | 25 | 3 日动量、量比、收盘位置、20 日突破、振幅、RSI；当日涨幅 ≥9.5% 由强度因子降分以抑制追高 |
| `short` 短线 | 1–4 周 | 65 | 均线多头结构、20 日动量、MACD 柱、RSI、量能趋势、60 日回撤、MA20 斜率 |
| `medium_long` 中长线 | 3–12 个月及以上 | 130 | 站上 MA120、120 日动量、波动率、最大回撤、Calmar、MA60 斜率，以及可选基本面（ROE / PE / PB / 营收增速 / 利润增速） |

- **真实数据**：CLI `screen` 与 Web 页签逐只拉取东方财富公开日 K（可选实时快照），来源固定标记 `secondary`、需核实原文；取数失败只写缺口，绝不编造价格。
- **证据链**：每个观测值都带 `source` / `as_of` / `quality`；评分结论标记 `unverified`（本地规则计算）。
- **缺因子不补 0**：日 K 不足、均量为零、基本面未给或缺少出处时跳过该因子，对剩余权重重新归一化，并把标的标为 `partial` 置信度；全缺数据时 `insufficient_data`，不输出评分。
- **入选观察**：得分 ≥ 60 且排进前 N 名才标 ★；未达标者仍展示在排序表中，仅作规则排序参考。中长线若没有带出处的基本面数据，评分仅基于价格序列。
- **离线用法**：`--skills stock_screener` 时把 `numbers.screener` 设为 `{horizon, top_n, candidates}`，每个候选含 `symbol`、`bars`（`date/open/close/high/low/volume/amount` 升序数组）、`source`、`as_of`、`quality`，可选 `quote` 与 `fundamentals`（每项也必须自带 `value/source/as_of/quality`）。

Web 工作台提供「三周期选股」页签，可切换周期查看因子口径、粘贴候选代码与可选基本面 JSON，并展开每个因子的观测值与出处。候选代码留空时，CLI `screen` 与 Web 选股页默认读取 `out/pool/pool_<周期>_*.json` 股票池（由 `scripts/build_pool.py` 生成），池的路径、周期与数据时点随结果返回；找不到对应周期会明确报错，不静默换成全市场。

### 资深交易员规则

`trader_playbook` 技能（默认不启用）把资深交易员的能力拆成七项可复核规则，全部通过 `--numbers.trader` 提供显式输入：

| 能力 | 解决什么 | 关键口径 |
| --- | --- | --- |
| `trade_plan` | 交易计划 | 入场依据四要素、分仓路径、止盈止损、失效条件；环境不支持时明确“不执行” |
| `position_size` | 仓位决策 | 风险预算 ÷ 止损距离反推股数；检查总仓位与行业集中度；止损距离是分母 |
| `stop_plan` | 止损纪律 | 价格 / 逻辑 / 时间三维止损、触发动作顺序、噪音插针区分、成本价脱锚提示 |
| `portfolio_checkup` | 持仓体检 | 组合画像、行业/风格集中、核心/稳定器/观察/问题仓分层、调整优先级 |
| `stress_test` | 压力测试 | 按调用方情景与权重计算组合冲击和止损触发；不内置历史危机数据 |
| `monitor_rules` | 监控告警 | 14 类预警阈值与盘中/日级/事件级分级；缺成本价/均量时标注缺口 |
| `journal_review` | 交易复盘 | 胜率、盈亏比、单笔期望、最大连续亏损、计划执行率、处置效应 |

这些规则**不预测行情、不替使用者做方向判断**：价位、权重、评分、冲击幅度均由调用方显式提供；方法论默认值（如试错仓 10–20%）只作为纪律模板。交易计划类结果固定附加交易场景专属风险提示，报告层仍保留通用免责声明。Web 工作台提供“交易员工作台”页签和 `/api/trading/capabilities`、`/api/trading/run` 接口。

### 本地行情库（离线 parquet）

本机已经积累的全市场日 K parquet 可以直接接进来，选股 / 监控不用联网：

```bash
# 体检：目录、收录标的数、最新交易日；--probe 试读单只
python3 -m openalpha.cli data --probe 600519

# 建 catalog：把 data/ 下十几个长表合并去重成一份按代码切片的索引（一次约 30s，单只取数十毫秒）
python3 -m openalpha.cli data --build

# 用本地库跑三周期选股，并用 as_of 做时点截断（避免未来函数）
python3 -m openalpha.cli screen --symbols 600519,000858,601318 --horizon short \
  --source local --as-of 2026-06-30 --kline-limit 130

# 增量更新到最新交易日：抓日 K → 重建 catalog → 增量入库（默认东方财富前复权源）
python3 -m openalpha.cli market-update

# 只更新 parquet + catalog，不写数据库；或改用腾讯备用源
python3 -m openalpha.cli market-update --no-db
python3 -m openalpha.cli market-update --source tencent

# 工作台启用本地库：选股页签数据源切到「本机 parquet 行情库」
python3 -m openalpha.web.server --port 8765 --local-data
```

- **默认目录**：`$OPENALPHA_LOCAL_DATA`，未设置时为 `~/.openclaw/workspace/quant/data`；catalog 落在 `<root>/.openalpha/local_catalog.parquet`（已 gitignore）。
- **来源等级**：本地 parquet 统一标 `secondary`（第三方整理、需核实原文），provider 名 `local_quant_parquet`；每个观测值仍带 source / as_of / quality。
- **不造数**：未收录的代码、空序列、非法价格只写数据缺口；`--as-of` 之后的行不会进入因子计算。
- **catalog 过期检查**：源文件比 catalog 新时自动退回逐文件读取并提示 `stale_catalog`，重建即恢复。
- **依赖**：本地库路径需要 `pyarrow`（可选依赖，未安装时报明确缺口，不影响纯离线演示）。
- **增量更新**：`market-update` 只覆盖本机已收录标的、不擅自扩池；抓取失败或返回空只记缺口，不回退旧价；写盘先落临时文件再原子替换，中途失败不会破坏既有 parquet。`scripts/update_local_data.py` 保留为同一实现的兼容入口。

### 本地数据库

`openalpha.database` 用标准库 `sqlite3` 把散落的本地台账统一成一个可查询、可归档、可导出的单一文件，零第三方运行时依赖：

- **默认位置**：`<项目根>/.openalpha/openalpha.db`（已被 `.gitignore` 忽略）；可用 `OPENALPHA_DB_FILE` 环境变量、CLI `--db` 或 `WebApp(db_path=...)` 覆盖，传 `:memory:` 使用进程内数据库。
- **15 张表 + 4 个只读视图**：研究报告、证据链、行情快照、日 K、选股批次与结果、告警、订单/审计事件、反馈、组合与持仓、已保存配置、健康快照、统一事件流与元信息；`v_quote_coverage` / `v_alert_by_symbol` / `v_screener_latest` / `v_kline_coverage` 供 SQL 聚合。
- **本机行情入库**：`db import-kline` 把本地 parquet 日 K 导入 `kline_bars`（默认读上节的去重 catalog），先用 `--dry-run` 报告行数 / 代码数 / 日期范围，再全量或按 `--symbols` / `--since` / `--until` / `--max-rows` 限定导入。A 股代码统一成 `sh600519` / `sz000001`，`(symbol, trade_date, source)` 主键保证重复导入幂等；来源固定 `secondary`，非法价格与成交量只跳过、不补零。历史裸 6 位代码可用 `db normalize-kline` 合并为带前缀形式。
- **证据链不丢**：每张行情表都保留 `source` / `as_of` / `quality`，行内 `payload_json` 保留原始结构；缺文件、坏行、缺出处写入 `gaps`，不补造占位值。
- **非破坏性迁移**：`db import` 只读取既有 `.openalpha/*.json` / `*.jsonl`，不修改、不删除源文件；内容哈希做主键，重复导入幂等。既有 JSON/JSONL 仍是各引擎的直接写入目标，SQLite 是统一镜像与查询层。
- **只读 SQL 闸门**：`query()` 叠加语句白名单、`PRAGMA query_only` 与 SQLite authorizer，`INSERT` / `UPDATE` / `DELETE` / DDL / `ATTACH` / 多语句 / `load_extension` 一律拒绝，并限制返回行数。
- **Web 联动**：工作台默认启用数据库（启动加 `--no-db` 关闭），研究报告、行情快照、选股（含日 K）、监控告警、下单、反馈、组合与健康快照会镜像入库；「本地数据库」页签提供状态、表结构、维护操作、只读 SQL 查询与事件流。
- **行情更新**：`market-update` 一条命令串起「抓最新日 K → 重建 catalog → 增量入库」，默认用东方财富前复权日 K（自带成交额），腾讯 qfq 作备用源。入库默认回退 30 天窗口并以 `REPLACE` 覆盖同源同日行，用于前复权在除权除息后的价格重算；`--full` 全量重导。Web「本地数据库」页签的「更新行情」按钮走同一实现，后台线程执行并轮询进度，不阻塞其他请求。

```bash
python3 -m openalpha.cli db init                        # 建表 / 幂等升级结构
python3 -m openalpha.cli db status --json              # 路径、表行数、完整性
python3 -m openalpha.cli db tables                     # 表结构与只读视图
python3 -m openalpha.cli db import --root .            # 导入既有台账（源文件只读、幂等）
python3 -m openalpha.cli db import-kline --dry-run     # 查看本地 parquet 日 K 规模与日期范围
python3 -m openalpha.cli db import-kline               # 全量导入日 K（需 pyarrow，约 1 分钟 / 500 万行）
python3 -m openalpha.cli db normalize-kline            # 历史裸 6 位代码统一为 sh/sz/bj 前缀
python3 -m openalpha.cli market-update                 # 更新最新日 K 并增量入库
python3 -m openalpha.cli market-update --full          # 全量重导（约 1 分钟 / 500 万行）
python3 -m openalpha.cli db query "SELECT * FROM v_kline_coverage ORDER BY bars DESC LIMIT 20"
python3 -m openalpha.cli db query "SELECT symbol, COUNT(*) AS n FROM alerts GROUP BY symbol"
python3 -m openalpha.cli db query "SELECT * FROM quotes WHERE symbol = ?" --params '["600519"]'
python3 -m openalpha.cli db events --limit 20
python3 -m openalpha.cli db export --out .openalpha/openalpha-export.json
python3 -m openalpha.cli db check && python3 -m openalpha.cli db vacuum
```

### 进阶分析：数据、回测、组合风险与编排

补齐资深交易员链路中原本缺失的四块，全部遵循「不编造数据、缺口如实记录」：

- **基本面 / 资金流 provider**：`EastmoneyFundamentalProvider` 取 F10 主要指标（ROE / EPS / 营收 / 归母净利润），用同期报告期算同比；`EastmoneyFlowProvider` 取个股资金流日线（主力 / 小单 / 中单 / 大单 / 超大单，原始单位元）。每条结果都是带 `source/as_of/quality` 的 Evidence；缺同期只写缺口、不补零。`to_screener_fundamentals()` 输出的每个因子都带 `value/source/as_of/quality`，可直接作为 `screen --horizon medium_long` 的基本面输入；PE/PB 由调用方提供并标为 `unverified`，未传时写缺口。
- **事件驱动回测**：`backtest.py` 支持 T+1、整手、双边佣金、卖出印花税与滑点；信号可外接，也可用 `screener_signals()` 逐日截断计算（避免未来函数）。成交按 **T 日收盘产生信号、T+1 日收盘执行**，不用信号当日价格成交；`run_train_test()` 按标的自身日期切样本内外，输出含 `return` 与 `observations`，可直接交给 `backtest_overfit` 技能审计收益与夏普衰减。**回测只验证规则，不做参数寻优**；高价股资金不足时只写缺口、不借钱。
- **组合风险**：`portfolio_risk.py` 计算相关矩阵、年化波动、历史模拟与参数法 VaR/CVaR、Beta、HHI 集中度、分散化比率与边际风险贡献；序列必须等长，不补零对齐。
- **告警到计划编排**：`orchestration.py` 把告警转成待人工确认的复核草案。退出类告警只做退出复核，不生成入场计划；方向、价位、逻辑仍由人填写。默认只预演、不提交；自动提交需同时打开 `auto_submit` 与 `acknowledge_auto_submit`，并满足券商闸门自身的确认短语。

```bash
python3 -m openalpha.cli backtest --limit 280 --initial-cash 200000 --train-test  # 默认用 out/pool 股票池
python3 -m openalpha.cli backtest --symbols 000858 --limit 280 --initial-cash 200000 --train-test  # 显式指定
python3 -m openalpha.cli risk --positions positions.json
python3 -m openalpha.cli alert-plan --alerts alerts.json
# 从 provider 取真实基本面喂给中长线选股（PE/PB 需另行提供）
python3 -m openalpha.cli research "基本面复核" --skills stock_screener --numbers fundamentals.json
```

### 本地 Web 工作台（金融一体化）

`openalpha.web` 用标准库 HTTP 服务把现有能力接到一个本地控制台，无第三方运行时依赖，服务默认绑定 `127.0.0.1`：

- **研究报告**：填写问题、输入数字、时点、标的与技能，直接得到 `openalpha.report/v1` 证据链（结论 / 证据 / 缺口 / 审计标记 / 分歧 / 免责声明）。
- **量化分析**：粘贴价格或收益序列，勾选指标，结果按证据口径标注来源与时点，并附输入序列走势图。
- **三周期选股**：显式输入候选池，逐只接真实日 K（可选快照）做超短线 / 短线 / 中长线规则化排序；展示周期口径、因子权重、命中理由、逐因子观测值证据与数据缺口，中长线可粘贴带出处的基本面 JSON。
- **交易员工作台**：七项交易规则任选，内置示例配置，输出检查项、级别、数据缺口与交易场景专属风险提示。
- **监控告警**：配置 14 类可计算规则（日内异动、成本止盈止损、追踪止盈、放量、主力资金流、均线/RSI/MACD/KDJ/布林、跳空、公告、每日复盘），单次扫描或由 CLI 按间隔常驻；同规则冷却去重，告警写入本地 JSONL 台账，公告首次扫描只建立基线。默认接入东方财富实时快照与日 K；主力资金流规则在未手工提供 `net_flow` 时自动取最新主力净额（告警保留来源、时点与等级），取数失败只写缺口、不回退占位值。扫描结果带 `data_sources` 字段列明 provider、来源与等级。
- **券商下单**：默认纸面预演。订单必须关联已登记的交易计划，买入需附带不宽于计划的止损，数量不得超过风险预算法上限，整手、追价与集中度逐项检查；网页端默认禁止提交，CLI 关闭 dry-run 后仍需显式确认短语。勾选「使用真实行情价」或传 `use_live_price` 后，以真实最新价替代写死的 `reference_price` 做限价偏离校验，订单未填 `price` 时按最新价自动定价；取价证据（provider / 来源 / 时点 / 等级 / 原文）写入风控检查与审计链，取价失败直接阻断而非回退旧价。真实券商只提供适配器协议，须由调用方注入官方客户端，工具不内置任何券商协议或密钥。
- **交易复盘**：从券商台账（`paper_fill` / `manual_order`）按 FIFO 重建持仓与已平仓交易，按数量加权成本与持有天数，统计胜率、盈亏比、单笔期望、最大连续亏损、已实现回撤与处置效应；卖出超过持仓只配对可覆盖部分并记缺口，不臆造空头。v0.16.4 增加「更新持仓」入口：持仓由成交推导，故以补录成交实现更新——CLI `journal-add` 与 Web `POST /api/journal/trades` 校验后写入本地 `.openalpha/manual_orders.jsonl`（`source=journal_ui`），费用计入买入成本、卖出按净收入结算，提交后立即重算持仓与已实现盈亏；不改动券商原台账，`--undo` 只撤销本入口写入的记录，另支持按实时价刷新市值。一键按持仓平均成本生成止盈/止损/追踪止盈规则，可直接交给监控页签或 `monitor --config`。CLI 对应 `journal` / `review` / `watch` / `journal-add`，接口 `/api/journal`、`/api/journal/rules`、`/api/journal/trades`。工作台「交易复盘」页签提供「更新持仓」入口：补录一笔买/卖成交即重算持仓与已实现盈亏，写入本地 `.openalpha/manual_orders.jsonl`（`source=journal_ui`），不动券商原台账，支持撤销最近一笔补录与按实时价刷新市值。
- **行情与组合**：A 股实时行情来自东方财富公开接口（第三方，非一手来源，标注“需核实原文”）；日 K 序列仅供指标类监控规则使用；组合持仓与现金只保存在本地 JSON，估值时才请求行情，失败持仓写入缺口。
- **数据源健康**：展示每个 provider / 工具的最近调用状态、耗时、失败次数与原因；进程重启后重置为未调用。
- **反馈闭环**：录入反馈、生成 issue 正文、模拟 issue 同步与状态标签流转，和 GitHub Action 共用同一套台账解析逻辑。
- **本地数据库**：查看 SQLite 文件路径、结构版本、各表行数与完整性；导入既有 JSON/JSONL 台账、归档健康快照、导出全库 JSON、完整性检查与 VACUUM；执行只读 SQL 并查看表结构与统一事件流。默认启用，启动加 `--no-db` 关闭。

常用接口：`/api/overview`、`/api/research`、`/api/quant`、`/api/screener/horizons`、`/api/screener/run`、`/api/trading/capabilities`、`/api/trading/run`、`/api/monitor/rules`、`/api/monitor/config`、`/api/monitor/scan`、`/api/monitor/alerts`、`/api/broker/config`、`/api/broker/live-price`、`/api/broker/plans`、`/api/broker/preview`、`/api/broker/submit`、`/api/broker/orders`、`/api/broker/audit`、`/api/quote`、`/api/portfolios`、`/api/health`、`/api/feedback`、`/api/db/status`、`/api/db/tables`、`/api/db/query`、`/api/db/events`、`/api/db/import`、`/api/db/export`、`/api/db/check`、`/api/db/snapshot-health`、`/api/db/vacuum`、`/api/backtest`、`/api/portfolio-risk`、`/api/alert-plan`、`/api/journal`、`/api/journal/rules`、`/api/journal/trades`。行情当前只覆盖 6 位 A 股代码；接口无数据或网络失败时返回数据缺口，不返回缓存价或占位价。展示层采用「深色侧边导航 + 浅色内容区」：十三个页签按研究与数据 / 交易与执行 / 系统与协作分组，页头随页签切换并记忆 URL hash；总览页含 Hero、KPI 指标卡、能力标签、六步数据链路与十一个快速入口。表格统一放进可滚动容器，JSON 输入框不软折行，加载态带 spinner，操作结果用 Toast 反馈；量化序列图带网格、渐变面积与首末点标记，按红涨绿跌着色。所有页面固定显示免责声明，页脚常驻风险提示条。

## 项目结构

```text
src/openalpha/
  agent.py           # 主循环：收集证据 -> 综合 -> 审计 -> 报告
  registry.py        # 工具/技能注册中心，支持 entry point 插件
  models.py          # Evidence / Finding / Report 与免责声明
  asof.py            # 时点结构化解析（日期/月/季度/半年/年/区间）
  quant.py           # 量化计算核心：收益/风险/技术指标，严格输入校验
  screener.py        # 三周期选股：因子体系、确定性评分、证据链与真实行情采集
  trading.py         # 资深交易员规则：计划/仓位/止损/体检/压力/监控/复盘
  monitor.py         # 常驻监控告警：规则判定、冷却去重、JSONL 台账、data_sources 证据
  broker.py          # 券商适配协议、真实行情取价（LivePrice）、纸面撮合、风控闸门与审计
  journal.py         # 本地交易账本：成交 FIFO 重建持仓、已平仓盈亏、复盘统计与持仓监控规则
  calendar.py        # 交易日历协议与周末校验实现
  fiscal.py          # 可配置财年与对齐检查
  portfolio.py       # 本地组合台账与按需估值（不落盘外部价格）
  database.py        # 标准库 SQLite 本地数据库：统一归档、只读 SQL、幂等导入、本机行情入库、导出
  health.py          # provider / 工具健康度内存台账
  analysis/          # 综合器、冲突检测、发布前审计、Markdown/JSON 渲染
  tools/             # 计算器、量化、三周期选股、交易员规则、本地笔记检索、行情工具
  providers/         # 数据源协议、巨潮公告、东方财富行情与日 K、来源等级契约
  skills/            # 七个内置技能：估值、财报、辩论、回测审计、量化、交易员、三周期选股
  feedback/          # 结构化反馈台账、issue 导出与同步
  web/               # 本地工作台：标准库 HTTP 服务、JSON API、静态前端
    static/          # 侧边导航、总览展示、SVG 图表与交互（原生 HTML/CSS/JS，无依赖）
scripts/             # 来源等级静态契约检查
data/feedback.jsonl  # 由 issue 自动同步的反馈台账（可提交）
.github/             # issue 模板、PR 模板、CI、反馈同步工作流
docs/                # 架构、插件指南、数据规范、使用手册（USAGE.md）
```

## 如何参与

1. 发现报告有问题 → 用 `feedback.yml` 模板提 issue；维护者会结构化记录。
2. 想加一个数据源或分析方法 → 读 [插件指南](docs/PLUGIN_GUIDE.md)，按 [贡献指南](CONTRIBUTING.md) 提 PR。
3. 一直在纠结的口径问题 → 写进 [数据规范](docs/DATA_POLICY.md) 的提案里讨论。

## 路线图

见 [ROADMAP.md](ROADMAP.md)。当前版本 **v0.16.4（P0 + P1 + 七项内置技能 + 反馈自动同步 + 本地一体化工作台 + 资深交易员规则 + 常驻监控与受控下单 + 真实行情联动 + 展示层重构 + 三周期选股 + 本地数据库 + 本机行情入库 + 行情增量更新 + 进阶分析与验证闭环）**：一手公告 provider、机器可读证据链、LLM 综合器插件、时点结构化校验、证据分歧检测、来源等级契约、七个内置技能、反馈 issue 自动同步、A 股行情与日 K provider、本地组合、数据源健康看板、14 类常驻监控告警与默认纸面的券商下单适配层均可用；监控与下单已接入东方财富真实行情，取价证据进入风控检查与审计链，真实数据演练记录见 [reports/live-trade-2026-11-27.md](reports/live-trade-2026-11-27.md)。新增超短线 / 短线 / 中长线三周期选股：候选池显式输入、真实日 K 驱动、逐因子证据链、缺因子重新归一化权重，CLI `screen` 与 Web 页签均可运行；未取得带出处的基本面数据时中长线只按价格序列排序并标为部分置信度。社区评测数据集与更丰富市场的数据源仍在共建。技能默认不启用，用 `--skills all` 或注册接口开启。真实券商下单接口需调用方自行注入持牌券商官方客户端，本仓库不内置任何券商协议或密钥，也从未发送真实资金委托。展示层已重构为分组侧边导航、Hero 总览、KPI 与能力矩阵、数据链路图、快速入口、可滚动表格、加载态与 Toast 反馈，并保留红涨绿跌与固定免责声明。新增标准库 SQLite 本地数据库：15 张表 + 4 个只读视图统一归档报告、证据链、行情、日 K、选股、告警、订单审计、反馈、组合与健康快照，`db` CLI 与 Web「本地数据库」页签支持幂等导入既有台账、只读 SQL 查询、全库导出与完整性检查；既有 JSON/JSONL 台账保持原样，导入只读不改动源文件，行情证据始终保留来源、时点与等级。新增本机行情入库：`db import-kline` 把 `~/.openclaw/workspace/quant/data` 的 parquet 日 K 经去重 catalog 批量写入 `kline_bars`，实测导入 488.7 万行 / 5478 个代码（2022-01-04 ~ 2026-11-27）约 55 秒，重复导入新增 0 行；代码统一为 `sh/sz/bj` 前缀，`db normalize-kline` 可把历史裸 6 位代码合并为带前缀形式，`v_kline_coverage` 直接查看每个标的的覆盖区间与根数。新增行情增量更新：`openalpha market-update` 一条命令完成「抓最新日 K → 合并 `full_kline_live.parquet` → 重建 catalog → 增量入库」，默认用东方财富前复权日 K（自带真实成交额）、腾讯 qfq 作备用源；只覆盖本机已收录标的，抓取失败或返回空只记缺口、不回退旧价，写盘原子替换；入库默认回退 30 天窗口以 `REPLACE` 修正前复权重算的历史价，`--full` 全量重导；Web「本地数据库」页签的「更新行情」按钮走同一实现，后台线程执行并轮询进度。补齐进阶分析闭环：东方财富 F10 基本面与个股资金流 provider（逐条证据链、同期缺失写缺口）、事件驱动回测（T+1 / 整手 / 佣金 / 印花税 / 滑点，逐日截断信号避免未来函数，样本内外切分直接对接过拟合审计）、组合风险模型（相关矩阵 / 历史与参数法 VaR/CVaR / Beta / HHI / 风险贡献）、告警到计划编排（告警不构成买入信号，默认只预演，自动提交需双闸门），并修复复盘统计中持有天数与盈亏配错的缺陷。v0.16.1 打通四处衔接：基本面输出改为带出处的对象以匹配选股契约、回测补 `return`/`observations` 以启用过拟合审计的收益衰减检查、资金流 provider 自动喂给 `capital_flow` 监控规则、回测成交从信号当日收盘推迟到 T+1 收盘以消除执行时点前视。v0.16.2 新增股票池默认化：`pool.py` 读取 `out/pool/pool_<周期>_*.json`，CLI `backtest` / `screen` 与 Web `/api/backtest` / `/api/screener/run` 在未给代码时默认使用池中标的（含路径、周期、时点元数据）；`--pool` 可显式指定、`--no-pool` 禁用，找不到对应周期明确报错。v0.16.3 补齐本地交易复盘闭环：新增 `journal.py` 从券商台账按 FIFO 重建持仓与已平仓盈亏，计算胜率 / 盈亏比 / 单笔期望 / 最大连续亏损 / 已实现回撤 / 处置效应；新增 `journal` / `review` / `watch` 三个 CLI 命令与 `/api/journal`、`/api/journal/rules` 接口，工作台新增「交易复盘」页签，可按持仓平均成本一键生成止盈 / 止损 / 追踪止盈监控规则，并直接交给 `monitor --config` 执行；卖出超过持仓只配对可覆盖部分并记缺口，不臆造空头。

## 许可

MIT © OpenAlpha Contributors。详见 [LICENSE](LICENSE)。
