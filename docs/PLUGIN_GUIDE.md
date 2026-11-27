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

## 测试要求

每个插件至少覆盖：

1. 正常路径：证据字段完整、来源与时点正确；
2. 无数据路径：返回空列表或抛 `DataUnavailable`，不产生假数字；
3. 审计路径：经过 `audit()` 后不出现"缺少时点"类告警（若设计上允许缺失，需在 PR 中说明理由）。
