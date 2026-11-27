# 架构说明

## 数据流

```text
问题 + 可选参数（数字/标的/关键词）
        │
        ▼
Registry ──► Tool: local_notes    （社区笔记，标注为二次来源）
        ──► Tool: calculator      （只用调用方给的数字，标注未核实）
        ──► Tool: market_data     （Provider；无数据则抛 DataUnavailable）
        ──► Skill: 社区分析技能    （对已有证据加工，可插拔）
        ──► Skill: trader_playbook （交易员规则：计划/仓位/止损/体检/压力/监控/复盘）
        │
        ▼
Evidence[] ──► Synthesizer ──► Finding[] + gaps[]
        │
        ▼
Report ──► audit() ──► render_markdown() / render_json() ──► 报告
                    └─► Web API (/api/research) ──► 本地工作台
```

本地工作台的数据流不另起一套计算链：

```text
浏览器 ──► WebApp API ──► ResearchAgent / quant.analyze / EastmoneyQuoteProvider
       ◄── JSON（证据链 / 缺口 / 来源时点 / 免责声明）
组合估值 ──► PortfolioStore（本地持仓） + 行情 provider（仅取价，不落盘）
健康看板 ──► HealthTracker（记录本进程最近一次真实调用）

监控告警 ──► MonitorEngine（规则 + EastmoneyQuoteProvider / EastmoneyKlineProvider）
        └──► AlertStore（JSONL + 冷却去重）；scan_once() 输出 data_sources 证明数据真实来源
        └─ 指标口径复用 quant.py；公告基线由 SeenStore 记录，首次不告警

下单请求 ──► resolve_live_price()（真实最新价 + 来源/时点/等级/原文证据）
        └──► TradeGuard（关联计划 / 止损 / 仓位 / 整手 / 追价 / 限价偏离）
        └──► BrokerAdapter（默认 PaperBroker 纸面撮合）
        └─ 默认 dry_run；关闭后仍需显式确认短语；真实券商由调用方注入客户端
        └─ preview / submit / 拒绝原因 / live_price 证据全部写审计链
        └─ 取价失败直接阻断，不回退到写死的 reference_price 或缓存价
```

## 关键约束

- `Evidence` 是唯一允许携带数字的载体，构造时强制要求 `source` 非空。
- `as_of` 缺失不会让报告崩溃，但会被 `audit()` 标记为质量问题。
- `quality` 分三级：`primary`（交易所/公告/年报）、`secondary`（媒体/研报/社区笔记，需核实原文）、`unverified`（调用方输入）。
- `synthesize()` 是默认确定性实现，不推断证据之外的事实。社区可以注入 LLM 实现，但必须保持上述审计链。

## 扩展点

| 扩展点 | 接口 | 注册方式 |
| --- | --- | --- |
| 工具 | `openalpha.tools.base.Tool` | `registry.register_tool()` |
| 数据源 | `openalpha.providers.base.MarketDataProvider` | 传入 `MarketDataTool(provider)` |
| 技能 | `openalpha.skills.base.Skill` | `registry.register_skill()` 或 entry point `openalpha.skills` |
| 交易规则 | `openalpha.trading.run()` / `TradingTool` | `numbers.trader` 段，或 Web `/api/trading/run` |
| 监控规则 | `openalpha.monitor.MonitorEngine` | `monitor` CLI 配置或 Web `/api/monitor/scan` |
| 券商适配 | `openalpha.broker.BrokerAdapter` | 构造 `TradeGuard(broker, config)` 时注入；`LiveAdapter` 还需官方客户端与 `allow_live` |
| 综合器 | `Synthesizer` 可调用对象 | `ResearchAgent(registry, synthesizer=...)` |
| 反馈导出 | `FeedbackStore` / `render_issue()` | CLI、自定义 CI 或 Web 工作台 |
| 行情数据源 | `openalpha.providers.base.MarketDataProvider` | 传入 `MarketDataTool` 或工作台 quote provider |
| Web API | `openalpha.web.server.WebApp` | `/api/*` 路由，静态前端在 `web/static/` |

### 展示层

`web/static/` 为原生 HTML/CSS/JS，无构建步骤与第三方依赖：

- `index.html`：分组侧边导航（研究与数据 / 交易与执行 / 系统与协作）、随页签切换的页头、总览 Hero / KPI / 能力矩阵 / 数据链路 / 快速入口、页脚风险提示条。
- `style.css`：设计令牌集中在 `:root`（含红涨 `--up` 与绿跌 `--down`），卡片、表格、标签、加载态和响应式规则统一定义。
- `app.js`：API 结果统一经 `setHTML()` 渲染并自动包裹表格滚动容器；`activateTab()` 同步页头与 URL hash；`loadingHTML()` / `toast()` 提供操作反馈；`drawLine()` 生成带网格与渐变面积的 SVG 序列图。

## 反馈闭环

```text
使用者发现错误
  └─> feedback-add 写入 JSONL（结构化：类型、对象、内容、提交人）
        └─> issue-body 生成 GitHub issue
              └─> 社区讨论 -> PR -> 测试 -> 合并
                    └─> feedback set_status(fixed) [feedback:<id>]
```

这条链路刻意保持简单：JSONL 可直接被 CI 读取，不需要数据库或额外服务。
