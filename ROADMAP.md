# 路线图

状态标记：`[x]` 已完成，`[ ]` 待社区共建。

## v0.1 · MVP（已完成）

- [x] Evidence / Finding / Report 数据模型与来源校验
- [x] 计算器、本地笔记检索、可插拔行情工具
- [x] 确定性综合器、发布前审计、Markdown 报告
- [x] 结构化反馈台账与 GitHub issue 导出
- [x] 单元测试、CI、贡献与数据规范

## v0.2 · 数据源与分析方法（P0 已完成）

- [x] 公告/财报类一手数据 provider：巨潮资讯网，支持年报/半年报/季报筛选
- [x] 报告机器可读 provenance：`openalpha.report/v1` JSON，Evidence 带 id
- [x] LLM 综合器插件：仅引用有效 Evidence ID，最终仍经 `audit()` 审计
- [x] 行情 provider，带时点标注与失败数据缺口（东方财富公开接口，A 股；属本地工作台）
- [x] 估值框架技能：DCF 折现计算、PE/PB/PEG/CAGR 可复核输入模板
- [x] 财报解读技能：同比/环比计算、报告期与财年对齐核对

## v0.3 · 社区工作流

- [x] GitHub Action：把反馈 issue 自动同步为 JSONL（见下方交付记录）
- [ ] PR 模板自动校验"来源+时点"字段
- [ ] 数据集：社区标注的"错误结论 → 正确证据"对
- [ ] 多语言文档

## v1.0 · 可信投研基础设施

- [ ] 报告可机器读的 provenance 格式
- [ ] 回测与过拟合审计框架
- [x] 数据源健康度看板（本地工作台内，记录最近调用状态/耗时/失败原因）
- [ ] 版本化规则集与兼容性测试

## 检核补充（2026-11-27）

本轮检核结果：14 项单元测试通过；demo、CLI、反馈导出闭环、插件接口和 CI 均可用。已修复计算器缺失输入时静默产出 `0.00` / 抛 `KeyError` 的问题，并补了回归测试。

按优先级排序的下一步：

**P0 · 让报告真正有数据**
- 一手数据 provider（交易所公告、定期报告）落地，覆盖成功 / 无数据 / 字段缺失三种路径
- 报告输出机器可读 provenance（JSON），把 Evidence 链导出而不只是 Markdown
- LLM 综合器插件：在保留 `audit()` 链的前提下做跨证据归纳

**P1 · 让证据更可信（全部完成）**
- [x] `as_of` 结构化：解析日期/月/季度/半年/年/区间，拦截非法日期；交易日历（周末 + 可注入节假日）与财年边界对齐检查；JSON 输出 `as_of_structured`
- [x] 证据冲突检测：同一指标、同一时点的不同数值显式列出，写入报告章节、结论 caveat、JSON `conflicts` 与审计标记
- [x] 来源等级校验：provider 声明 `quality` 契约，运行时校验 + AST 静态检查 + CI/PR 强制

### P1 时点结构化交付记录（2026-11-27）

- 新增 `asof.py` / `calendar.py` / `fiscal.py`； Evidence 自动派生结构化时点与解析错误。
- `audit()` 对无法结构化、价格类非交易日、财年边界/口径不一致分别打标；`--strict-as-of` 可在入口直接拒绝非法时点。
- 法定节假日不内置，需通过 `--holidays` 注入权威数据；默认只做确定的周末校验，避免编造日历数据。
- 测试由 24 项增至 47 项；真实巨潮公告接入后，披露日期同样带结构化时点。

### P1 分歧检测与来源等级交付记录（2026-11-27）

- `Evidence` 增加可选 `value` / `unit`，计算器写入结构化数值；`analysis/conflicts.py` 按指标 + 时点区间分组，超出容差时输出 `Conflict`，绝不静默取一个值。
- `Report.conflicts` 进入 JSON 与 Markdown「证据分歧」章节；相关结论自动追加 caveat；审计增加「证据分歧」标记。
- `MarketDataProvider` 协议声明 `quality`；`providers/contract.py` 在运行时校验声明与证据一致，禁止 provider 产出 `unverified`；`scripts/check_quality_contract.py` 做 AST 静态检查并接入 CI 与 PR 模板。
- 测试由 47 项增至 60 项；真实 provider 运行时未产生误报，静态检查通过。

**P2 · 让社区协作自动化**
- [x] GitHub Action 把反馈 issue 同步进 `data/feedback.jsonl`，状态标签驱动台账状态（`status:triaged` / `accepted` / `rejected` / `fixed`）
- [ ] 数据集：社区标注的「错误结论 → 正确证据」对，用于回归与评测
- [x] 多角色辩论技能（看多/看空）与回测过拟合审计（四项内置技能已全部落地）
- [x] 量化分析技能 `quantitative`：收益/风险/风险调整/技术指标，基于调用方序列输入，不内置行情

### P2 反馈 issue 自动同步交付记录（2026-11-27）

- 新增 `feedback/sync.py`：同时解析 issue forms（`### 标题`）与 CLI `issue-body`（`## 标题` + `- 键：值`）两种正文；`feedback` 标签为入口条件，类型非法或内容为空则跳过并说明原因。
- 按 issue 编号幂等入账：首次创建并记录 `github_issue` 元数据，`labeled` 事件更新状态，`edited` / `reopened` 事件同步正文修订；`FeedbackStore.update()` 统一处理字段更新与校验。
- CLI 新增 `feedback-sync --issue-json <file> --event <name> --store <path>`；工作流 `feedback-sync.yml` 在 issues 事件触发后将台账变更提交回仓库，使用最小 `contents: write` 权限与并发串行控制。
- 台账路径采用可提交的 `data/feedback.jsonl`（`OPENALPHA_FEEDBACK_FILE` 可覆盖），避开被忽略的 `.openalpha/`。
- 测试由 86 项增至 98 项；解析、幂等、状态标签、正文更新与 CLI 端到端均通过。

### 量化分析交付记录（2026-11-27）

- 新增 `quant.py` 计算核心：累计/年化收益、年化波动率、最大回撤、历史模拟 VaR/CVaR、夏普/索提诺/卡玛比率，以及 SMA/EMA/RSI（Wilder）/MACD/布林带；只用标准库，严格校验序列、周期、置信度与参数。
- 新增 `tools/quant.py` 与 `skills/quant.py`：结果封装成 `unverified` 证据，写来源和时点，进入既有审计/分歧/JSON 链；单指标失败写入缺口，不生成占位值。
- 支持 `prices` 或 `returns` 二选一；仅 `returns` 时明确跳过依赖价格区间的回撤/卡玛/技术指标。calculator 忽略 `quant` 输入段，技能默认不启用。
- 测试由 98 项增至 118 项；CLI 冒烟、JSON 证据链、非法输入零结论与免责声明均验证。注意：这些指标基于调用方输入，未经外部核实，接入真实行情 provider 前仅适合口径校验与方法演示。

### 内置技能交付记录（2026-11-27）

- `skills/` 新增四个内置技能：`valuation`（DCF 折现 + PE/PB/PEG/CAGR 输入模板）、`financial_statement`（同比/环比 + 财年口径）、`debate`（看多/看空，论点必须引用 Evidence ID）、`backtest_overfit`（样本外衰减、多重检验、样本长度、参数敏感性）。
- 技能默认不启用：通过 `register_builtin_skills(registry, names)` 或 CLI `--skills` 显式选择；计算器忽略 `dcf` / `financials` / `backtest` / `debate` 输入段，不改变既有报告结构。
- 所有技能只产出带来源、时点与显式等级的 Evidence；输入缺失写入数据缺口，不生成占位数字。
- 测试由 60 项增至 86 项；静态契约检查与全技能 CLI 路径通过。

### 本地金融一体化工作台交付记录（2026-11-27）

- 新增 `web/server.py`：仅用标准库 `http.server` 提供本地控制台与 JSON API，默认绑定 `127.0.0.1`；前端浅底深字、红涨绿跌，底部固定免责声明。
- 统一入口覆盖研究（Evidence 链 / gaps / flags / conflicts）、五个技能、量化指标、A 股实时行情、本地组合估值、数据源健康与反馈 issue 闭环。
- 新增 `providers/quote.py`：东方财富公开行情接口 provider，声明 `secondary` 契约，证据带结构化日期与完整抓取时间；无数据/非 A 股/网络失败统一输出数据缺口。
- 新增 `portfolio.py` 与 `health.py`：组合持仓与现金只保存在本地 JSON，估值时才取价且外部价格不落盘；健康看板记录最后一次真实调用的状态、耗时与失败原因。
- 测试由 118 项增至 134 项；新增行情解析、组合缺口、API 端到端、静态路径穿越防护等回归测试。剩余待共建项：社区评测数据集、更多市场/交易所行情 provider 与交易时段校验。

### 资深交易员能力交付记录（2026-11-27）

- 新增 `trading.py`：七项可复核规则——`trade_plan`（交易计划）、`position_size`（仓位反推）、`stop_plan`（三维止损）、`portfolio_checkup`（持仓体检）、`stress_test`（压力测试）、`monitor_rules`（14 类监控阈值）、`journal_review`（交易复盘）。纯标准库，严格输入校验，缺失输入写入 gaps。
- 设计决定：规则引擎不预测行情、不代替方向判断。价位/权重/评分/冲击均由调用方提供；分仓比例与预警阈值只作为方法论默认值。环境不支持时明确输出“不执行或降仓”，触发后禁止重新评估持有理由，成本价脱锚提示来自止损纪律方法论。
- 新增 `tools/trading.py` 与 `skills/trading.py`（`trader_playbook`，默认不启用），CLI `--skills trader_playbook` 与 `numbers.trader` 段接入既有 Evidence / 审计 / provenance 链；calculator 忽略 `trader` 输入段。
- Web 工作台新增“交易员工作台”页签与 `/api/trading/capabilities`、`/api/trading/run`；内置示例配置，输出检查项、级别、数据缺口与交易场景专属风险提示（固定文案，不改写）。
- 测试 134 → 149 项全通过；契约检查、JS 语法检查、CLI 与 HTTP 冒烟通过。

### 常驻监控与受控下单交付记录（2026-11-27）

- 新增 `monitor.py`：14 类规则（日内异动 / 成本止盈止损 / 追踪止盈 / 放量 / 主力资金流 / 均线 / RSI / MACD / KDJ / 布林 / 跳空 / 公告 / 每日复盘），阈值与输入全部显式配置；同一规则按冷却分钟数去重，告警写入 JSONL 台账，公告首次扫描只建立基线。
- 新增 `providers/quote.py` 中的日 K provider 与 OHLCV 快照字段；指标口径直接复用 `quant.py`，不在监控层另写一套算法。CLI `monitor`（`--once` / `--loop` / `--max-scans`）与 `alert-list` 可离线运行。
- 新增 `broker.py`：`BrokerAdapter` 协议 + `PaperBroker` / `ManualBroker` / `LiveAdapter`；`TradeGuard` 强制关联交易计划、附带止损、风险预算仓位上限、整手与追价检查，默认 `dry_run=True`，关闭后仍需显式确认短语。真实券商仅接受调用方注入的官方客户端，本仓库不内置任何券商协议或密钥。网页端默认禁止提交，需 `--allow-paper-submit` 显式开启。
- Web 工作台新增“监控告警”与“券商下单”页签，以及 `/api/monitor/*`、`/api/broker/*` 接口；审计链记录预演、拒绝原因与提交结果。
- 测试 149 → 171 项全通过；契约检查、JS 语法检查、CLI 与 HTTP 冒烟通过。仍未做：历史危机情景内置数据（需社区提供权威数据源）、真实券商适配器的具体实现（需持牌 API 与合规授权）。

### 真实行情联动交付记录（2026-11-27，v0.10）

- `monitor` 与 `broker` 统一接入东方财富真实行情：CLI `monitor` 显式注入实时快照与日 K provider，`scan_once()` 输出 `data_sources`（provider 名 / 来源 / 等级 / 接口）；Web 层 `kline_provider` 可注入，启动参数 `--live-price` 默认开启真实取价。
- `broker.py` 新增 `LivePrice` / `PriceProvider` / `resolve_live_price()` / `with_live_price()`：`TradeGuard` 用真实最新价替代写死的 `reference_price` 做限价偏离校验，订单未填 `price` 时按最新价自动定价；取价证据进入 `checks`、`computed` 与审计链，取价失败直接阻断而不回退旧价。
- CLI `broker --live-price`、Web `/api/broker/live-price` 与前端「使用真实行情价」开关；前端展示最新价、来源、时点、等级与免责声明。
- 修正 `change_percent` 口径：东方财富 `f170` 为放大 100 倍的百分点，统一转成比率（`0.0023` = +0.23%），避免 provider / monitor / 前端把 0.23% 显示成 23%。
- 真实数据演练：真实扫描触发 4 条告警（日内 +0.23%、成本止盈 +5.17%、放量 1.33 倍、日级复盘），真实最新价 1472.36 驱动的风控 10 项检查全部通过，纸面成交 `paper_filled` 100 股 @ 1472.36；完整记录见 `reports/live-trade-2026-11-27.md`。**未连接真实券商、未发送任何真实资金委托。**
- 测试 171 → 189 项全通过；契约检查、JS 语法检查、demo 与 HTTP 冒烟通过。仍未做：真实券商适配器实现（需持牌 API 与合规授权）、历史危机情景内置数据。

### 展示层重构交付记录（2026-11-27，v0.11）

- 前端改为「深色侧边导航 + 浅色内容区」：九个页签分三组，页头随页签切换并同步 URL hash；总览页新增 Hero、4 张 KPI 卡、能力标签、六步数据链路与 8 个快速入口。
- 统一组件质感：表格自动包裹可滚动容器并限高，JSON 输入框 `wrap="off"` 不软折行，加载态带 spinner，操作结果用 Toast 反馈；量化序列图升级为带网格、渐变面积、首末点标记与红涨绿跌着色的 SVG。
- 顺手修正 `/api/overview` 能力文案（五个 → 六个内置技能），补上「真实行情价与证据链」一项；研究报告页技能下拉补齐 `trader_playbook`。
- 验证：189 → 191 项单测全通过；无头浏览器 DOM 校验与交互自测（页签跳转、hash、量化 / 研究表单、图表、Toast、表格）全部通过，桌面与窄屏截图无错位。未做：暗色主题切换、可拖拽布局（依赖使用者偏好反馈）。

### 三周期选股交付记录（2026-11-27，v0.12）

- 新增 `screener.py` 计算核心：三套因子体系（`ultra_short` 7 项、`short` 7 项、`medium_long` 7 项），全部由显式给定的 OHLCV 确定性计算；缺因子跳过并对剩余权重重新归一化，绝不补 0 分冒充已评估。输出 `openalpha.screener/v1`，含排序、逐因子得分与观测值证据、命中理由、数据缺口与免责声明。
- 设计决定：不内置股票池、不预测涨跌、不构成荐股。候选池与日 K 必须显式提供；因子阈值是方法论默认值。得分 ≥ 60 且进入前 N 名才标「入选观察」，未达标者只作排序参考；中长线无带出处的基本面数据时标 `partial` 置信度，且明确说明仅按价格序列排序。
- 新增 `tools/screener.py` 与 `skills/screener.py`（`stock_screener`，默认不启用），注册进 `agent` / `tools` / `skills` / CLI `--skills`；calculator 忽略 `screener` 输入段。评分结论标记 `unverified`，观测值继承 provider 的 `source` / `as_of` / `quality`。
- 新增 CLI `screen`：`--symbols` / `--horizon` / `--limit` / `--kline-limit` / `--no-quote` / `--fundamentals` / `--json`，默认接东方财富真实日 K 与快照；`collect()` 逐只取数，失败只写缺口不中断。真实演练：3 只 A 股取到 2026-11-27 真实日 K，短线周期 600519 得 62.58 分且置信度 full。
- Web 工作台新增「三周期选股」页签与 `/api/screener/horizons`、`/api/screener/run`；前端展示周期口径、因子权重、排序表、可折叠的逐因子证据明细、数据源与缺口；总览能力数、技能下拉与快速入口同步更新为 7 个技能 / 10 个页签 / 9 个入口。
- 测试 191 → 221 项全通过；契约检查、JS 语法检查、真实行情 CLI 与 HTTP 冒烟通过。仍未做：真实基本面数据 provider（当前只接受调用方带出处输入）、社区评测数据集、更多市场行情源。

### 本地数据库交付记录（2026-11-28，v0.13）

- 新增 `database.py`：标准库 `sqlite3` 单一文件数据库，默认 `<root>/.openalpha/openalpha.db`（已 gitignore），`OPENALPHA_DB_FILE` / `--db` / `WebApp(db_path=...)` 可覆盖，`:memory:` 用于测试。15 张表 + 3 个只读视图，覆盖研究报告、证据链、行情快照、日 K、选股、告警、订单审计、反馈、组合、配置、健康快照与统一事件流。
- 设计决定：**既有 JSON/JSONL 台账仍是各引擎的直接写入目标**，SQLite 只做统一镜像、归档与查询，不改动既有写入语义；`import_legacy()` 只读源文件、不删除不修改，内容哈希主键保证重复导入幂等；缺文件、坏行、缺出处一律写 `gaps`，不补造占位数据。每张行情表保留 `source` / `as_of` / `quality`，行内 `payload_json` 保留原始结构。
- 只读 SQL 闸门：语句白名单 + `PRAGMA query_only` + SQLite authorizer 三层防护，拒绝写入、DDL、`ATTACH`、多语句与 `load_extension`，并限制返回行数；查询错误统一收敛为输入错误，不泄露内部细节。
- CLI `db` 子命令组：`init` / `status` / `tables` / `query` / `import` / `export` / `check` / `vacuum` / `events`；Web 新增 `/api/db/*` 接口与「本地数据库」页签（状态、表结构、维护操作、只读 SQL、事件流）。工作台默认启用数据库（`--no-db` 可关闭），研究 / 行情 / 选股（含日 K）/ 告警 / 下单 / 反馈 / 组合 / 健康快照自动镜像入库。
- 真实台账迁移演练：既有 `alerts.jsonl` 5 条、`broker_audit.jsonl` 66 条、`paper_orders.jsonl` 1 条、`monitor_rules.json` 1 份导入后共 150 行，完整性检查 `ok`；源文件字节未变化，重复导入新增 0 条。
- 测试 221 → 252 项全通过；契约检查、JS 语法检查、CLI / HTTP 冒烟与无头浏览器页面自测通过。仍未做：真实券商适配器实现（需持牌 API 与合规授权）、真实基本面数据 provider、社区评测数据集、暗色主题与可拖拽布局。

### 本机行情入库交付记录（2026-11-28，v0.14）

- 新增 `LocalDatabase.import_kline_rows()`（纯标准库）：批量写入 `kline_bars`，逐行校验 OHLC 有限为正、`high >= low`、成交量非负；非法行只计入 `skipped` 并写 `gaps`，绝不补零。按 2 万行一批、单批事务提交，`(symbol, trade_date, source)` 主键 + `INSERT OR IGNORE` 保证重复导入幂等。
- 新增 `LocalDatabase.import_kline_parquet()`：用 pyarrow 流式读取 parquet（长表或单只宽表），支持 `symbols` / `since` / `until` / `max_rows` 过滤；缺 pyarrow 时给出明确安装提示，核心库仍保持零第三方运行时依赖。另提供 `scan_kline_parquet()` 只读扫描行数、代码数、日期范围与列。
- 新增 CLI `db import-kline`（`--dry-run` / `--file` / `--catalog` / `--data-root` / `--build` / `--symbols` / `--since` / `--until` / `--max-rows` / `--json`）与 `db normalize-kline`（`--dry-run` / `--json`）。
- 代码口径统一：`kline_bars.symbol` 一律使用 `sh600519` / `sz000001` / `bj430047`，避免 `000001`（上证指数 vs 平安银行）歧义；`save_kline()` 同步规范化，`normalize_kline_symbols()` 用 `INSERT OR IGNORE` 合并历史裸 6 位代码后再删除旧行。
- 新增只读视图 `v_kline_coverage`（每个标的的根数、首末日期、来源数），数据库结构版本 1 → 2。
- 真实数据演练：扫描 `~/.openclaw/workspace/quant/data`（87 个 parquet，长表约 730 万行）并读取去重 catalog（488.7 万行 / 5478 个代码 / 2022-01-04 ~ 2026-11-27），全量导入 55 秒、新增 488.7 万行、跳过 0 行；重复导入新增 0 行；VACUUM 后库 1.43 GB，完整性 `ok`。同时把 1510 行历史裸 6 位代码合并为带前缀形式（5 个代码，去重 260 行）。
- 测试新增 `tests/test_kline_import.py` 15 项（5 项 parquet 用例在缺 pyarrow 时自动跳过）：覆盖规范化、幂等、非法行缺口、覆盖视图、代码迁移、parquet 过滤与 CLI。系统 python 267 项通过（5 skip），`.venv` 全量 276 项通过。

### 行情增量更新交付记录（2026-11-28，v0.15）

- 新增 `src/openalpha/market_data.py`：把原先只在 `scripts/update_local_data.py` 里的更新逻辑收进包内，成为 CLI / Web / 脚本共用的单一实现。链路为「抓最新日 K → 合并进 `full_kline_live.parquet` → 重建去重 catalog → 增量写入 SQLite」。
- 双行情源：默认东方财富前复权日 K（`fqt=1`，自带真实成交额），腾讯 `qfqday` 作备用源。实盘发现腾讯在连续抓取约 4000 只后对 IP 返回 `HTTP 501`，因此默认主源切到东方财富；两源同一交易日收盘价一致（`sh600519` 2026-11-27 均为 1472.36），可交叉校验。
- 红线落到代码：只更新本机行情库里**已存在**的标的，不扩池；抓取失败 / 返回空 / OHLC 非法只记 `gaps`，不回退旧价、不补零；写盘先落 `.parquet.tmp` 再原子替换，整轮全失败时原文件字节不变。腾讯源没有成交额，默认留空并在缺口里说明，需要粗筛时显式 `--estimate-amount`（结果标 `amount=estimated`）；东财源自带成交额，会忽略估算开关。
- 覆盖写入：`import_kline_rows()` / `import_kline_parquet()` 新增 `replace` 参数（`INSERT OR REPLACE`），用于前复权在除权除息后重算历史价；默认仍为 `INSERT OR IGNORE` 保持幂等。`sync_database()` 默认回退 30 天窗口覆盖，`--full` 全量重导，并报告「库内行数 before → after、新增行数、最新交易日 before → after」。
- 入口：CLI `openalpha market-update`（`--source` / `--days` / `--workers` / `--refresh` / `--estimate-amount` / `--window-days` / `--full` / `--no-db` / `--dry-run` / `--json`）；Web `POST|GET /api/db/update-kline` 走后台线程 + 进度轮询，数据库页签新增「更新行情」按钮；`scripts/update_local_data.py` 改为兼容入口。
- 性能修复：`stats()` 的完整性检查改为读缓存 / `quick_check`，1.43 GB 库上状态接口从 8.4s 降到 0.04s（完整 `db check` 仍做全表扫描）。
- 真实演练：全市场 5473 只标的更新，东财源成功率高；失败集中在被限流的源上并原样记入 `failed`。新增 20 项 `tests/test_market_data.py`（解析、代码规范化、注入 fetcher 的合并/失败/原子写、覆盖写入、Web 后台任务与 CLI dry-run）。

### 进阶分析与验证闭环交付记录（2026-11-29，v0.16）

- 新增 `providers/fundamentals.py`：东方财富 F10 主要指标（ROE / EPS / 营业总收入 / 归母净利润），同期报告期计算同比；`to_screener_fundamentals()` 输出可直接喂给中长线选股的基本面输入。新增 `providers/flows.py`：东方财富个股资金流日线（主力 / 小单 / 中单 / 大单 / 超大单，原始单位元）。两者都逐条输出带 `source/as_of/quality` 的 Evidence，脏值与缺同期只写缺口。
- 修复 `secid_for()` 不接受 `sh600519` 前缀写法且会把 `sh000001` 错映射为平安银行的问题：前缀显式决定市场。
- 新增 `backtest.py`：事件驱动回测，T+1、整手、双边佣金、卖出印花税与单边滑点；`screener_signals()` 逐日截断评分避免未来函数；`run_train_test()` 输出可直接交给 `backtest_overfit` 审计的样本内外结构。回测只验证规则，不搜索参数。
- 新增 `portfolio_risk.py`：相关矩阵、组合年化波动、历史模拟与参数法 VaR/CVaR、Beta、HHI、分散化比率与边际风险贡献；序列长度不一致直接拒绝，不补零对齐。
- 新增 `orchestration.py`：告警 → 计划草案 → 风控预演。告警不构成买入理由；退出类告警只做退出复核；自动提交需 `auto_submit` + `acknowledge_auto_submit` 双闸门，且仍受 broker 自身确认短语约束，工作台强制纸面。
- 修复 `trading.journal_review()` 中 `holding_days` 与 `pnls` 分开收集导致的 zip 错位（部分交易缺持有天数时把盈利单天数算到亏损单上）。
- CLI 新增 `backtest` / `risk` / `alert-plan`；Web 新增 `/api/backtest` / `/api/portfolio-risk` / `/api/alert-plan` 与「进阶分析」页签。
- 测试新增 `tests/test_advanced_capabilities.py` 17 项（注入 opener 的 provider 解析、回测成本与 T+1、样本外、组合风险口径、编排双闸门、复盘 bug、Web API 错误输入）。全量 315 项通过。

### 衔接修复交付记录（2026-11-29，v0.16.1）

- 复核发现 v0.16 的四个能力模块本身可用，但与既有工作流的衔接存在缺口，本版逐项修复。
- `to_screener_fundamentals()` 改为输出 `{"value","source","as_of","quality"}` 对象，匹配 `screener.FUNDAMENTAL_RULES` 的契约；F10 指标保留 `secondary` 与报告期，PE/PB 默认标 `unverified`。实测此前会被选股跳过全部基本面因子，现在可直接消费。
- 回测 metrics 增加 `return` 别名与顶层 `observations`，`backtest_overfit` 技能原本只检查到夏普衰减、静默跳过收益率衰减，现在两项都生效。
- `MonitorEngine` 新增可注入 `flow_provider`，默认东方财富资金流；`capital_flow` 规则未手工提供 `net_flow` 时自动取最新主力净额（万元），告警带 provider 来源、时点与 `secondary` 等级；取数失败写缺口不回退。手工 `net_flow` 优先，不发起网络请求。真实演练：600519 主力净流出 9923.89 万元触发阈值 5000 万元的告警。
- 回测成交从「信号当日收盘」改为「T+1 日收盘」，消除执行时点前视；metrics 标 `execution_lag_days=1`，并保留 T+1 不可当日卖出的约束。
- 测试新增 6 项（基本面直连选股、回测审计字段、资金流自动取数/手工优先/失败缺口、T+1 成交时点），全量 321 项通过。

### 股票池默认化交付记录（2026-11-29，v0.16.2）

- 新增 `src/openalpha/pool.py`：读取 `scripts/build_pool.py` 生成的 `out/pool/pool_<horizon>_*.json`，校验 `openalpha.pool/v1` 契约，按文件名取最新池，代码去重保序；返回元数据含 path / horizon / as_of / source / quality / fallback。
- 不改池生成逻辑，也不自造候选：池找不到对应周期时明确报错并列出已有周期，指向 `scripts/build_pool.py`；不静默回退全市场、不臆造代码。
- CLI `backtest` / `screen` 的 `--symbols` 改为可选，缺省从股票池读取；新增 `--pool`（显式池路径）与 `--no-pool`（禁用默认池）；摘要与 JSON 中标注池来源。
- Web `/api/backtest` / `/api/screener/run` 同样在未提供 `symbols` 时默认用池，结果增加 `pool` 字段；工作台回测上限从 10 只放宽到默认池的 20 只。
- 前端回测与选股的代码输入框改为留空即用池，结果显示池周期与数据时点。
- 真实演练：短线池 20 只（数据时点 2026-11-27）跑 120 根日 K 回测约 1.2 秒，成交 64 笔 / 平仓 28 次；选股 20 只全部有效评分，3 只入选观察。
- 测试新增 `tests/test_pool.py` 10 项（最新池选择、去重、缺口报错、显式路径与上限、坏结构、CLI/Web 默认化），全量 331 项通过。

### 本地交易复盘闭环交付记录（2026-11-29，v0.16.3）

- 新增 `src/openalpha/journal.py`：从 JSONL 台账与 SQLite `order_events` 归一成交，按 FIFO 重建持仓与已平仓交易，成本与持有天数按数量加权。
- 超卖不臆造空头：卖出超过持仓时只配对可覆盖部分，超出写入 `gaps`；`dry_run` / `rejected` / `submitted` 不计入账本。
- 复盘统计：胜率、盈亏比、单笔期望、最大连续亏损、平均持有、计划覆盖率、已实现回撤、按标的分布与处置效应；只统计已平仓，浮盈需显式接行情。
- 持仓转监控：`rules_from_positions()` 按平均成本生成 `cost_take_profit` / `cost_stop_loss` / `trailing_stop` 规则，输出可直接给 `monitor --config`。
- CLI 新增 `journal` / `review` / `watch`：`--ledger` 可重复、`--db` 合并 `order_events`、`--live-price` 算浮盈、`watch --out` 落配置。
- Web 新增「交易复盘」页签与 `GET|POST /api/journal`、`POST /api/journal/rules`；页面展示持仓、已平仓表、复盘 KPI 与规则生成，支持复制规则 JSON。
- 真实演练：合成台账验证 FIFO 加权成本（10.3333）、部分卖出、超卖缺口、`dry_run` 排除；`watch` 生成 4 条规则后被 `monitor --config` 直接接受。
- 测试新增 `tests/test_journal.py` 13 项，全量 344 项通过。

### 更新持仓入口交付记录（2026-11-29，v0.16.4）

- 定位：持仓由成交 FIFO 推导，因此「更新持仓」实现为**补录成交**，而不是直接改写持仓数字，避免账本与持仓脱节。
- `journal.py` 新增 `build_trade` / `append_trade` / `record_trade` / `undo_last_trade`：校验代码、方向、数量、价格、费用与时间；写入 `.openalpha/manual_orders.jsonl`，标记 `source=journal_ui`。
- 费用口径对齐 MySQL 汇总：买入成本 = 数量 × 价格 + 费用；卖出按净收入（金额 − 费用）算已实现盈亏。
- CLI 新增 `journal-add`：`--symbol/--side/--quantity/--price/--fee/--time/--note/--ledger/--undo/--json`，补录后直接打印该标的持仓与账本概览。
- Web 新增 `POST /api/journal/trades`（补录/撤销并返回重算后的账本）；「交易复盘」页签新增「更新持仓」卡片与「撤销最近一笔补录」「刷新市值（实时价）」按钮。
- 边界：只撤销本入口写入的记录，对账单导入的成交不受影响；重复补录会重复计持仓（账本不按金额去重）。
- 测试新增 9 项（构建校验、费用入成本、平仓盈亏、撤销选择性、CLI 补录/撤销/缺参、Web 补录/撤销/400），全量 353 项通过。

> 想认领其中一项？直接在对应 issue 评论"认领"，或开一个 PR 草案。
