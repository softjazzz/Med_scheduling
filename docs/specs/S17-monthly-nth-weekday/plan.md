# S17 每月第 N 个星期几 — 实施计划

引用：[S17 规格](spec.md)、[约束模型](../../design/constraint-model.md)第 3、4、6–8 节、[系统架构](../../design/architecture.md)第 5、8 节。本文只写本切片增量。

## 1. 实现结构

### 1.1 参数模型与解析

- `engine/src/nsched_engine/problem/models.py`
  - 新增不可变的 `MonthlyNthWeekday` 值对象，校验 `ordinal: 1..5`、`weekday: 0..6`。
  - `DateSelector.monthly_nth_weekdays` 使用去重、稳定排序的集合语义，保持指纹规范化。
  - 指纹规范化兼容既有 `nsched-problem/v1`：新字段未出现时不写入 canonical form，避免无语义变化的历史指纹漂移。
- `engine/src/nsched_engine/selectors.py`
  - 在 `date_matches` 中按自然月计算星期序号；既有条件继续逐项相交。

### 1.2 求解、独立校验与规则卡

- 先用选择器单元测试固定跨月、第五个不存在、组合条件和历史日期语义。
- 分别用 T02/T11 的求解测试和纯 Python 校验测试固定目标日期，避免只验证共享解析函数。
- `engine/tests/strategies.py` 的日期选择器生成加入 `monthly_nth_weekdays`；现有三类交叉性质继续验证编译器和校验器一致。
- 新增 `engine/tests/cards/fixtures/R14.yaml`，用配置表达每月第一个周一固定安排；在 `test_cards.py` 增加独立语义断言。
- T13 是唯一会在窗口内逐个测试历史/当前起始日的模板；编译器和独立校验器分别判断“当前周期没有月度目标日期时整条规则不生效”，不能简单跳过所有空匹配窗口。
- 上述不激活判断只解析 `monthly_nth_weekdays` 自身；不得用完整复合日期选择器的空交集替代。月度条件自身有日期但附加条件交集为空时，仍建立窗口下限/短缺。编译器与校验器各自完成分类，不能共享 T13 约束计算。
- 日期选择器语义校验先识别显式空集合；只有非空月度重复条件自身在本期自然无日期时豁免空选择错误。

### 1.3 API 与护理语言

- `api/src/nsched_api/domain/rule_catalog.py`：日期选择器键加入 `monthly_nth_weekdays`。
- `api/src/nsched_api/domain/rule_text.py`：把序号和星期转换为护理语言；多个条目用“或”连接，继续与范围/节假日条件组合。
- API 契约测试覆盖目录、说明、保存和结构化校验；规则存储沿用现有不可变规则集流程，无数据库迁移。
- API 的显式空集合检查纳入 `monthly_nth_weekdays: []`；验证接口和保存接口都必须拒绝，失败时规则集版本不变。

### 1.4 通用规则编辑器

- `web/src/components/rule-editor/SelectorEditors.tsx`：增加“每月第 N 个星期几”模式，用多选项覆盖 5 × 7 个组合，保存为对象数组。
- `web/e2e/run.mjs`：新增 T02 规则，选择“每月第一个周一”，核对服务端说明和保存后的 JSON；沿用既有窄屏、控制台和网络检查。
- 同一模式内编辑时合并当前字段，保留复合日期条件；只有用户显式切换主模式时才替换其他主条件。浏览器测试从 API 预置复合选择器并核对保存请求无损。
- 日期主模式判定优先识别 `monthly_nth_weekdays`，使同时含 `weekdays`、`range` 等字段的合法复合输入可达月度编辑控件；浏览器回归预置 `monthly_nth_weekdays + weekdays + range`，不切换模式修改、保存并从 API 回读全部字段。

### 1.5 求解观测

- `engine/src/nsched_engine/solve.py`：区分 assignment / total variables，记录完整约束数、首次可行阶段状态、累计 CP-SAT 时间和真实端到端时间。
- 新写统计使用 `nsched-solve-stats/v2`，并显式记录模型规模采样于“首次编译完成、分层边界尚未追加”，累计 solver 时间只含主排班 solve、不含诊断子求解；历史字段不按新口径重释。
- `tools/bench/bench.py`：输出对应的新字段；历史结果文件保留不改，并在报告中注明旧 `num_variables` 仅统计 assignment。

## 2. 文档与验收

- 更新 `docs/design/constraint-model.md` 的选择器和规则卡目录。
- 实现完成后把 `docs/design/rule-coverage.md` 的 G3 标为完成，更新 `tasks.md`、`README.md`、`HANDOFF.md` 并写 `report.md`。
- 先运行聚焦测试，再运行完整检查；检查期间不修改仓库文件、不并行运行重任务。
- 通过 `tools/commit-checked.sh -F <临时提交说明文件>` 提交；不推送。

## 3. TDD 顺序

1. 日期模型、规范化和精确解析失败测试 → 确认红灯 → 最小实现。
2. 独立校验与求解失败测试 → 确认红灯 → 让现有独立模板路径消费新日期集合。
3. 随机交叉验证与 R14 失败 → 扩展策略和规则卡 → 转绿。
4. API 目录、护理语言、保存失败测试 → 实现 → 转绿。
5. 浏览器流程失败 → 编辑器实现 → 转绿。
6. 全量回归、文档、报告、提交。
7. 二次复审整改按引擎激活语义 → API 空数组 → 浏览器复合编辑三个垂直切片分别执行红灯、最小实现和聚焦绿灯，再更新完成报告。

## 4. 风险与控制

| 风险 | 控制 |
|---|---|
| “第 N 个星期几”与“第 N 周”被误解为同一概念 | 字段、说明和示例均写明是当月第 N 次出现的星期几 |
| 多条件组合产生空集 | 沿用现有 `allow_empty` 校验，并为交集和第五个不存在写确定性测试 |
| 前端对象数组在切换模式时残留旧字段 | 日期主模式互斥；仅保留既有 `holidays` 条件，E2E 核对最终 JSON |
| 共用日期解析掩盖编译/校验偏差 | 除解析单测外，分别断言求解结果、校验违规日期和随机交叉性质 |
| 模型新增可选字段改变旧输入指纹 | 固定一个 S16 既有输入的历史指纹；新字段缺省时保持 canonical form 不变（AC-17） |
| 统计字段同名异义妨碍性能诊断 | 新字段明确 assignment/total、solver/end-to-end 与阶段状态；历史 JSON 不改写（AC-18） |
