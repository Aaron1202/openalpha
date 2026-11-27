## 改了什么

<!-- 一句话说明 -->

## 动机与关联

<!-- 关联 issue / 反馈 ID，例如 fixes #12，[feedback:abc123def456] -->

## 验证方式

- [ ] `python3 -m pytest -q` 通过
- [ ] `PYTHONPATH=src python3 examples/demo.py` 可运行
- [ ] 新增行为有测试覆盖

## 数据与合规检查

- [ ] 新数字均带来源与时点
- [ ] 未编造数据；数据缺失时报告缺口
- [ ] 来源等级已标注，非一手来源写明"需核实原文"
- [ ] 新增 provider 声明了 `quality` 契约（仅 primary / secondary），且 `python3 scripts/check_quality_contract.py` 通过
- [ ] 结构化数值写入 Evidence.value；同一指标多来源不一致时未静默取值
- [ ] 未修改免责声明
- [ ] 已同步更新 `docs/DATA_POLICY.md`（如涉及数据口径）

## 截图 / 输出示例

<!-- 粘贴关键输出，删掉无数据时的段落会掩盖问题，请保留完整输出 -->
