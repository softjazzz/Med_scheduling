# S02 约束扩展与质量优化 — 实现计划

只写增量。S01 的结构见 [S01 plan](../S01-constraint-core/plan.md)，模型语义见 [约束模型](../../design/constraint-model.md)。

## 1. 输入模型

`ScheduleProblem` 新增两个可选字段：

```text
baseline: [{staff_id, date, shift_code}]       重排基线（T12 使用）
history:
  tail:    [{staff_id, date, shift_code}]       上个周期末尾的已定班次，日期须在周期开始前 14 天以内
  ledgers: {ledger_key: {staff_id: int}}        跨周期台账（T10 使用）
```

- 校验：引用的人员和班种必须存在；`baseline` 的日期在周期内；`tail` 的日期在周期开始前 1–14 天；同一格不能重复。
- 允许所有优先级。T12 不允许 `hard`，并且要求 `baseline` 非空。
- 新增参数模型 T08–T12（见规格第 3 节）。

## 2. 日期轴扩展（跨周期上下文）

`ProblemIndex` 增加"扩展日期轴" `ext_dates = 历史天 + 周期内的天`，下标从 `-offset` 开始：

- 历史格子在编译时是"已固定"的变量；历史中缺失的格子视为"不属于任何被选班种"。
- T05、T06（`rolling` / `week` / `month`）、T07 在扩展轴上循环，但**只添加至少涉及一个周期内日期的约束**。
- T07 `min_run` 的"周期第一天"豁免，改为"扩展轴第一天"。
- 校验器使用同一套规则：把历史班次并入班表后再检查，并且只报告涉及周期内日期的违规。

## 3. 校验器：违反量

- 每个模板的校验函数改为产出"违规记录 + 违反量"（`Violation.amount`，默认 1）。
- 新增 `evaluate(problem, roster) -> Evaluation`：
  - `violations`：硬规则和结构性规则的违规（即 S01 的 `check()` 结果）；
  - `measures`：每条规则的违反量；
  - `breaches`：每条软规则的违规记录。
- `check()` 保持原有行为，内部改为调用 `evaluate()`。
- T05 序列改为"逐步计数"：去掉在第一个失败步骤处停止的逻辑，与规格第 3 节一致。

## 4. 编译：硬软统一

`ModelBuilder` 新增两个辅助方法，所有模板都通过它们添加约束：

```text
le(terms_pos, terms_neg, rhs, rule)   Σpos − Σneg ≤ rhs
ge(terms_pos, terms_neg, rhs, rule)   Σpos − Σneg ≥ rhs
```

- `hard`：直接添加约束；诊断模式下由该规则的假设变量控制是否生效。
- 非 `hard`：新建松弛变量 `s = max(0, 超出量)`，用 `add_max_equality` 精确定义，并登记为该规则的违反量项。由于是**精确**定义，任何时刻求解器内部的违反量都等于真实违反量（AC-05 的前提）。
- T03、T04、T11 的软版本：违反量直接等于违规格子变量之和；软版本不做定义域过滤。
- T08 `together` 用 `add_abs_equality`；T10 用 `add_max_equality` / `add_min_equality`；T12 的格子改动 = 1 − 基线班次变量，人员改动用 `add_max_equality` 汇总。
- 诊断模式只编译硬规则。

## 5. 分层优化（`solve.py`）

```text
可行性求解（只含硬规则）
for 层 in high, normal, low（跳过没有软规则的层）:
    目标 = Σ 权重 × 本层各规则违反量
    以上一轮的解作为提示，minimize
    记录目标值、下界、是否证明最优
    加约束：本层目标 ≤ 已达到的值
最后用校验器计算全部违反量，作为质量报告
```

- 时间预算：可行性求解最多用总预算的一半；剩余时间平均分给待优化的各层，前面的层没用完的时间留给后面。
- 状态：各层都证明最优时为 `optimal`；有一层未证明时为 `time_limit`；没有软规则时为 `feasible`。
- 结果新增 `stages`（每层的目标值、下界、是否最优、耗时）、`measures`（来自校验器）、`solver_measures`（来自求解器，供 AC-05 交叉验证）。
- 新增 `diff(baseline, roster)`，返回改动列表和统计。

## 6. 诊断

- 只考虑硬规则。
- 假设变量法的短时尝试从 2 秒缩短为 1 秒。
- 逐条删除改为**分块删除**：块大小从候选规则数的一半开始；去掉整块后仍然无解，就整块丢弃；否则块大小减半；块大小为 1 且去掉后变为有解时，保留这条规则并前进。
- 多组冲突：找到第一组后，把这组规则从问题中移除；如果仍然无解，在剩余规则中继续找，最多 3 组，所有子求解共用同一个总预算。

## 7. 测试

| 内容 | 位置 |
|---|---|
| 新模板的校验与求解单元测试 | `tests/check/test_check_s02.py`、`tests/solve/test_soft.py` |
| 跨周期上下文 | `tests/solve/test_history.py` |
| 重排与 diff | `tests/solve/test_repair.py` |
| 交叉验证：在 S01 的两条性质之外，加"软规则违反量：求解器 = 校验器" | `tests/property/test_cross_validation.py`，`strategies.py` 增加软规则、历史和基线 |
| 规则卡 R4、R7、R8、R9、R10、R12、R1-soft | `tests/cards/fixtures/` |
| 诊断提速与多组冲突 | `tests/diagnose/` 和基准脚本 |
| 性能 | `tools/bench/bench.py --soft` |

## 8. 风险

| 风险 | 应对 |
|---|---|
| 精确定义违反量会增加辅助变量，拖慢求解 | 基准测试量化；必要时只对报告用途做精确定义，目标中用松弛形式 |
| 公平（max − min）类目标收敛慢，经常到时限 | 状态如实标为 `time_limit`；报告下界，让质量差距可见 |
| 扩展日期轴让下标容易出错 | 交叉验证覆盖历史；专门的边界测试 |
