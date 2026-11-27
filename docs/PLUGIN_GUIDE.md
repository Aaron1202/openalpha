# 插件开发指南

所有插件遵守同一条铁律：**只输出带来源与时点的证据，不输出凭空数字**。

## 新增一个 Skill

```python
from openalpha.models import Evidence
from openalpha.skills.base import Skill


class MarginTrendSkill:
    name = "margin_trend"
    description = "基于已有证据整理利润率趋势，不引入新数字"

    def run(self, context):
        out = []
        for item in context["evidence"]:
            if item.metric == "margin":
                out.append(
                    Evidence(
                        statement=f"已记录一条利润率证据：{item.statement}",
                        source=f"由 {item.source} 派生",
                        as_of=item.as_of,
                        metric="margin_trend",
                        quality=item.quality,
                    )
                )
        return out
```

注册：

```python
from openalpha.agent import ResearchAgent, create_default_registry

registry = create_default_registry()
registry.register_skill(MarginTrendSkill())
report = ResearchAgent(registry).run("利润率趋势")
```

第三方发行包时，在自己的 `pyproject.toml` 声明 entry point，用户无需改主仓库：

```toml
[project.entry-points."openalpha.skills"]
margin_trend = "my_package.skills:MarginTrendSkill"
```

然后运行 `python3 -m openalpha.cli research "问题" --load-skills`。

## 新增一个 Provider

```python
from openalpha.models import Evidence
from openalpha.providers.base import DataUnavailable


class AnnouncementProvider:
    name = "announcement-api"
    quality = "primary"  # 必填契约：仅 primary / secondary

    def fetch(self, ticker):
        response = call_official_api(ticker)  # 真实数据源
        if response is None:
            raise DataUnavailable("当前数据源未覆盖该标的")
        return [
            Evidence(
                statement=f"{ticker} 公告：{response['title']}",
                source=f"交易所公告 / {response['url']}",
                as_of=response['published_at'][:10],
                metric="announcement",
                quality="primary",
            )
        ]
```

注意：

- 必须声明 `quality` 类属性，且返回证据的等级与声明一致；`unverified` 仅供调用方输入与本地计算，provider 不得使用。
- 提交前运行 `python3 scripts/check_quality_contract.py`，CI 与 PR 模板会强制该检查。
- 若提供结构化数值，写入 `Evidence(value=..., unit=...)` 而非只写进 `statement`；同指标同时点出现不同取值时，Agent 会输出「证据分歧」而不会静默取值。
- 不要写 `return [Evidence(statement="PE=20", source="估算")]` 这类占位实现。
- 不要在同一 provider 里混用不同口径的财年与自然年数据；如果必须混用，拆成两条 Evidence 并分别标注。
- 网络异常、限流、字段缺失统一抛 `DataUnavailable`，由 Agent 记入 `report.gaps`。

## 新增一个 Tool

实现 `Tool` 协议，并明确说明数字从哪来：

```python
class MyTool:
    name = "my_tool"
    description = "从调用方传入的结构化数据中提取证据"

    def run(self, *, rows, as_of):
        return [
            Evidence(statement=row["text"], source=row["url"], as_of=as_of,
                     quality="secondary")
            for row in rows
        ]
```

## 内置一手数据源：巨潮资讯公告

`CNInfoAnnouncementProvider` 已实现对巨潮资讯网（证监会指定披露平台）的公告检索，返回带 PDF 原文链接和披露日期的 `primary` 证据：

```python
from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.providers import CNInfoAnnouncementProvider

registry = create_default_registry(
    provider=CNInfoAnnouncementProvider(report_type="annual")
)
report = ResearchAgent(registry).run("公告梳理", ticker="600519")
```

CLI 用法：

```bash
python3 -m openalpha.cli research "公告梳理" --provider cninfo --ticker 600519
python3 -m openalpha.cli research "年报梳理" --provider cninfo --ticker 600519 \
  --report-type annual --json
```

`report_type` 支持 `annual` / `semiannual` / `quarterly`；非 A 股代码或接口无数据时统一报数据缺口，不会补占位数字。

## 七个内置技能

技能默认不注册，避免改变既有报告的结论结构。按需启用：

```python
from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.skills import register_builtin_skills

registry = create_default_registry()
register_builtin_skills(registry, {"valuation", "financial_statement"})
report = ResearchAgent(registry).run("估值", numbers={"dcf": {"cashflows": [100], "discount_rate": 0.1}}, as_of="2026Q2")
```

CLI 用 `--skills all` / `--skills valuation,debate` / `--skills none`（默认）选择。

| 技能名 | 输入段 | 产出 |
| --- | --- | --- |
| `valuation` | `numbers["dcf"]`、`numbers["pe" / "pb" / "peg" / "cagr"]` | DCF 折现数值与估值输入模板复核；缺字段写缺口 |
| `financial_statement` | `numbers["financials"]` 与 `as_of` | 同比/环比数值证据、财年边界与标签口径核对 |
| `debate` | 已有证据，或 `numbers["debate"]` 自定义论点 | 看多/看空论点，逐条引用 Evidence ID |
| `backtest_overfit` | `numbers["backtest"]` | 样本外衰减、多重检验、样本长度与参数敏感性提示 |
| `quantitative` | `numbers["quant"]` | 收益/风险/风险调整/技术指标，只用调用方序列 |
| `trader_playbook` | `numbers["trader"]` | 交易计划、仓位、止损、持仓体检、压力测试、监控规则与复盘；输出交易场景专属风险提示 |
| `stock_screener` | `numbers["screener"]` | 超短线 / 短线 / 中长线三周期规则评分、命中理由与逐因子观测值证据；候选日 K 与出处必须由调用方提供 |

自定义辩论论点格式：

```python
numbers = {
    "debate": {
        "bull": [{"statement": "毛利率改善", "evidence_ids": ["<证据id>"]}],
        "bear": [{"statement": "时点为估算", "evidence_ids": ["<证据id>"]}],
    }
}
```

要点：

- 技能只产出 `unverified` 等级的新证据，不把观点伪装成一手数据；
- 输入缺失时通过 `context["gaps"]` 写入 `report.gaps`，不生成占位数字；
- 自定义论点若引用不存在的 Evidence ID，整条论点被丢弃；
- 计算器会忽略 `dcf` / `financials` / `backtest` / `debate` 输入段，不会把它们误当成估值指标。

## 使用 LLM 综合器

`LLMSynthesizer` 接收任意「prompt 字符串 → 字符串」的 LLM callable，只允许引用已存在的 Evidence ID；无有效证据的结论会被丢弃，最终仍由 `audit()` 做发布前审计：

```python
from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.analysis import LLMSynthesizer

def my_llm(prompt: str) -> str:
    return call_your_model(prompt)  # 返回 JSON 数组字符串

agent = ResearchAgent(
    create_default_registry(),
    synthesizer=LLMSynthesizer(my_llm),
)
report = agent.run("估值", numbers={"pe": {"price": 10, "eps": 0.5}}, as_of="2026Q2")
```

模型必须返回 `[{"statement": "...", "evidence_ids": ["证据id"]}]`。解析失败或无有效 ID 时，Agent 会把原因写进 `report.gaps`，不会编造结论。

## 自定义时点口径

交易日历与财年日历都是可注入的。provider 或技能若面向非 A 股市场，应显式传入对应日历，而不是假设自然年：

```python
from datetime import date
from openalpha.agent import ResearchAgent, create_default_registry
from openalpha.calendar import CNTradingCalendar
from openalpha.fiscal import FiscalCalendar

calendar = CNTradingCalendar(
    holidays=frozenset({date(2026, 10, 1), date(2026, 10, 2)})
)
fiscal = FiscalCalendar(year_end_month=3, year_end_day=31, name="3月截止财年")

report = ResearchAgent(create_default_registry()).run(
    "估值",
    numbers={"pe": {"price": 10, "eps": 0.5}},
    as_of="2026Q2",
    trading_calendar=calendar,
    fiscal_calendar=fiscal,
)
```

交易日校验只针对价格/计算类的具体日期；公告披露日与报告期边界不校验交易状态。若你的数据源自带权威时点，请在 provider 中把 `as_of` 写成结构化的 `YYYY-MM-DD` 或 `YYYYQn`，不要把"最新""当前"这类相对表述直接写入证据。

## 量化分析

内置 `quantitative` 技能用 `QuantTool` 调用 `openalpha.quant`，社区可扩展指标或替换计算实现：

```python
from openalpha.quant import QuantResult, analyze

# 直接在代码里调用核心：只用调用方提供的序列
outcome = analyze({
    "prices": [100, 110, 99, 108.9, 120],
    "indicators": ["cumulative_return", "max_drawdown", "sma"],
    "params": {"sma": {"period": 3}},
})
for result in outcome.results:
    print(result.metric, result.value, result.unit)
for error in outcome.errors:
    print("跳过", error)
```

新增指标的约定：

1. 计算函数只接收显式数值，缺输入或非法输入抛 `ValueError`，禁止回退成 0 或编造值；
2. 返回 `QuantResult`（`metric` 名带参数后缀，如 `sma__20`，避免不同周期的同名指标被分歧检测误判）；
3. 百分比类指标把 `value` 存为百分数数值并设 `unit="%"`（如 5.2 表示 5.2%），其余设 `unit=""`；
4. 在 `quant.analyze()` 中用 `run(name, operation)` 注册，单个指标失败会写入 `errors`，不影响其他指标；
5. 接入工具/技能时由上层封装 `Evidence`，来源与 `unverified` 等级不可省略，时点来自上下文。

## 本地数据库（基础设施，非插件）

`openalpha.database.LocalDatabase` 是标准库 `sqlite3` 的单一文件归档层，供工作台与 CLI 把已有结果镜像入库。它**不是**数据源插件，不允许通过它凭空生成数字：

```python
from openalpha.database import LocalDatabase

db = LocalDatabase()             # 默认 .openalpha/openalpha.db
db.save_report(report)           # 报告 + 逐条证据，保留 source / as_of / quality
db.save_quote("600519", evidence, source="东方财富公开行情")
db.save_kline("600519", bars, source="东方财富日K", quality="secondary")
rows = db.query("SELECT symbol, metric, source, as_of, quality FROM quotes")
db.close()
```

约定：

1. 所有落库的行情观测必须自带 `source` / `as_of` / `quality`；第三方行情固定 `secondary`，缺出处写 `gaps`，不要用占位值补齐；
2. `query()` 只允许 `SELECT` / `WITH` / `EXPLAIN` / `VALUES`，写入与 DDL 由 `PRAGMA query_only` 与 authorizer 双重拒绝；
3. `import_legacy()` 只读既有 JSON / JSONL，不修改、不删除源文件；新增插件不应直接改写数据库文件，应通过 `save_*` 方法写入；
4. 新增表时提升 `SCHEMA_VERSION`，并保证 `initialize()` 对旧库幂等（`CREATE TABLE IF NOT EXISTS`）。

## 测试要求

每个插件至少覆盖：

1. 正常路径：证据字段完整、来源与时点正确；
2. 无数据路径：返回空列表或抛 `DataUnavailable`，不产生假数字；
3. 审计路径：经过 `audit()` 后不出现"缺少时点"类告警（若设计上允许缺失，需在 PR 中说明理由）。
