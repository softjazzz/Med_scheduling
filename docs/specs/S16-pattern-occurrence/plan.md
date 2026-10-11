# S16 周期内排法至少出现若干次 — 实施计划

引用：[S16 规格](spec.md)、[约束模型](../../design/constraint-model.md)第 3、4、6–8 节、[系统架构](../../design/architecture.md)第 5、8 节。本文只写本切片增量。

## 1. 实现结构

### 1.1 引擎参数与日期匹配

- `engine/src/nsched_engine/templates/params.py`
  - 新增 `PatternOccurrenceParams`（T13）；注册到参数适配器、联合类型和原始选择器表。
  - 模型校验窗口参数一致性，以及滚动窗口不得短于排法。
- `engine/src/nsched_engine/selectors.py`
  - 抽出单日 `date_matches`，让 `resolve_dates` 和 T13 对当前/历史起始日使用同一日期选择语义；这不是 G3 的实现。

### 1.2 独立校验器（先实现，作为行为基准）

- `engine/src/nsched_engine/check/checker.py`
  - 独立按人员和窗口扫描不同起始日；逐步比较班次选择器；计算短缺。
  - 不引用编译器辅助函数。
- 先写确定性测试：月末跨界周末不计、滚动窗口逐窗检查、历史可计/未知则跳过、软违反量。

### 1.3 CP-SAT 编译器

- `engine/src/nsched_engine/compile/model_builder.py`
  - 每个候选起始日建立一个“全部步骤匹配”的精确布尔量；历史步骤作为常量。
  - 同一人员、同一规则的重叠窗口按起始位置复用匹配量；窗口计数和短缺量不共享。
  - 每名人员、每个需检查窗口添加 `sum(matches) >= min_occurrences`；沿用现有 `ge`，自然支持硬规则、软短缺和诊断假设。
  - 辅助布尔量的等价定义无条件成立；规则边界本身在诊断模式下由规则假设控制。

### 1.4 随机交叉验证与规则卡

- `engine/tests/strategies.py` 把 T13 加入随机规则生成，覆盖四种窗口、星期筛选、2–3 步排法和硬/软优先级。
- `engine/tests/property/test_cross_validation.py` 沿用三条既有性质；增加覆盖事件或针对 T13 的随机测试，确保测试实际生成 T13。
- 新增 `engine/tests/cards/fixtures/R13.yaml`；在 `engine/tests/cards/test_cards.py` 写独立语义断言。

## 2. API 与护理语言

- `api/src/nsched_api/domain/rule_catalog.py`：新增“周期内至少出现一次连续排法”，字段复用 `staff`、`shift_steps`、`dates`、`enum`、`int`。
- `api/src/nsched_api/domain/rule_text.py`：生成“每月……至少出现 1 次……”等护理语言。
- `api/src/nsched_api/domain/changes.py`：把 T13 归入只依赖单个人班次的规则，保持换班/顶班候选校验性能。
- `api/tests/test_rule_catalog.py`：目录与参数模型一致性、两种中文说明、保存与校验。

## 3. 通用规则编辑器

- 现有通用组件已经能渲染 T13 所需的全部字段种类；仅在 `RuleEditor.tsx` 增加 T13 的 `window_days` 联动清理，并把连续步骤首项显示为“第 1 天”。
- `web/e2e/run.mjs` 增加从目录选择 T13、配置周六开始的“休息 → 休息”、选择自然月、保存并从 API 核对参数的流程；纳入既有窄屏和控制台检查。

## 4. 文档与验收

- 更新 `docs/design/constraint-model.md` 的核心概念、时间语义、模板目录、编译方式和规则卡 R13。
- 实现完成后把 `docs/design/rule-coverage.md` 的 G2 标为完成，更新 `tasks.md`、`README.md` 并写 `report.md`。
- 先运行聚焦测试，再运行 `./tools/check.ps1`；检查期间不修改仓库文件、不并行运行重任务。
- 通过 `bash tools/commit-checked.sh -F <临时提交说明文件>` 提交；不推送。

## 5. TDD 顺序

1. 参数、校验器和说明的失败测试 → 确认红灯。
2. 最小参数模型与校验器 → 聚焦测试转绿。
3. 求解器和软违反量失败测试 → 确认红灯；实现编译器 → 转绿。
4. 随机交叉验证与 R13 失败 → 加生成策略和规则卡实现 → 转绿。
5. API 目录/中文说明失败 → 实现 → 转绿。
6. 浏览器流程失败 → 编辑器联动/文案调整 → 转绿。
7. 全量回归、报告、提交。

## 6. 风险与控制

| 风险 | 控制 |
|---|---|
| 滚动窗口 × 候选起点增加辅助变量 | 排法最多 7 步、周期最多 62 天；复用窗口和选择器预计算；完整检查保留现有性能门槛 |
| 重叠滚动窗口重复建立相同匹配量 | 以人员和起始位置为键惰性复用；模型规模回归 + 独立校验交叉验证（AC-16） |
| 历史边界与校验器不一致 | 明确“全窗口已知且在册”条件，确定性边界测试 + 随机交叉验证 |
| “夜下”是否算完整休息存在科室差异 | 由步骤的班次选择器配置，不把 `state=rest` 写死 |
| 多次出现的重叠计数可能不符合个别科室口径 | 本版明确按不同起始日计数；试点访谈后如需“不重叠”另立规格 |
