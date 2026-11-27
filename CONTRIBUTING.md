# 贡献指南

欢迎任何形式的贡献：纠错、补数据口径、加数据源、写分析方法、改文档。这个项目的价值来自"可反驳的证据链"，所以你的首要任务是让结论更可追溯。

## 贡献流程

1. 先用 issue 说明问题或提案（用对应模板）；大问题先讨论再写代码。
2. Fork / 建分支：`fix/<短描述>`、`feat/<短描述>`、`docs/<短描述>`。
3. 本地验证：

```bash
python3 -m pip install -e '.[dev]'
python3 -m pytest -q
PYTHONPATH=src python3 examples/demo.py
```

4. 提 PR，说明：改了什么、为什么、如何验证、是否影响数字口径。
5. CI 通过 + 至少一位维护者评审后合并。

## 三类最常见的贡献

### 1. 修正错误（correction）

- 指出具体结论、错误数字、正确来源和时点。
- 如果涉及原始数据，优先引用一手来源（交易所公告、年报、监管机构）。
- 必须添加或更新一条测试，防止回归。

### 2. 新增数据源（Provider）

- 实现 `openalpha.providers.base.MarketDataProvider`。
- 每个数字返回 `Evidence(statement, source, as_of, metric, quality)`。
- 取不到数据时抛 `DataUnavailable`，**不要返回估算值或占位数字**。
- 在 `docs/DATA_POLICY.md` 登记来源等级、口径、更新频率、免责声明要求。
- 测试里用 mock 覆盖成功、无数据、字段缺失三种情况。

### 3. 新增分析技能（Skill）

- 实现 `openalpha.skills.base.Skill`：`name`、`description`、`run(context)`。
- 技能只能基于 `context["evidence"]` 加工，不得自行读取训练数据中的市场数字。
- 新增技能必须同时提交：单元测试 + `docs/PLUGIN_GUIDE.md` 中的用法示例。
- 第三方包可以通过 entry point 发布技能（见插件指南），不需要改主仓库。

## PR 检查清单

- [ ] 所有新数字都有来源与时点，且来源等级已标注
- [ ] 未编造数据；数据缺失时明确报告缺口
- [ ] 测试全部通过，新增行为有测试覆盖
- [ ] 文档与 ROADMAP 已同步更新
- [ ] 没有把非一手来源当作一手来源使用
- [ ] 没有删除或改写免责声明

## 反馈如何变成代码

`feedback-add` 写入 `.openalpha/feedback.jsonl`，`issue-body` 导出结构化 issue。维护者用 `triaged / accepted / fixed` 状态推进，合并 PR 时把反馈 ID 写进 commit message，例如：

```text
feat(provider): 增加公告数据源 [feedback:abc123def456]
```

## 行为准则

参与即表示同意 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。讨论请就事论事，尤其欢迎"这个结论的证据不足"式的反驳。
