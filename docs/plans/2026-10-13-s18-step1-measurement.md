# S18 第 1 步：目标值记录修正与质量测量（交给 Codex 执行）

日期：2026-10-13（修订 2：采纳 Codex 两轮评估意见；T09 口径、取舍表自洽检查、不可计算分支、预算上限）。设计与验收：Claude；编码与运行：Codex；用户已同意按此执行。
所属切片：S18（`docs/specs/S18-solver-quality-baseline/`）。本步只增加观测字段和测量工具，**不改变生产求解行为**。它是测量与诊断，不做优化决策。

## 0. 必须遵守

- 先读 `AGENTS.md`、`docs/HANDOFF.md`、`docs/constitution.md`、S18 `spec.md/plan.md/tasks.md`。
- 生产默认值不变：`hint_mode="current_assignment"`、`capture_trace=False`、权重、硬规则、预算策略、OR-Tools 参数都不动。新字段只在 `capture_trace=True` 时计算。
- 测试先行：每项先写会失败的真实入口测试并记录红灯，再最小实现。不模拟求解器；不删断言、不放宽容差。
- 冻结产物（`docs/results/` 下所有已有文件）一字节都不改；旧 schema 只读兼容。
- 实验串行运行，期间不编辑仓库、不跑其他占 CPU 的任务；失败运行完整保留，不选择性重跑。
- 只用合成数据；不连 5432；不读 `D:\LLM\密钥`；不推送。提交只用 `tools/commit-checked.sh -F <仓库外消息文件>`。
- 报告只写实际发生的事。本任务书有歧义时停下来问 Claude，不自行选择业务优先级。

## 1. 背景：同类目标报告偏差已复现（Claude 2026-10-13 只读探针）

方法：包装 `CpSolver.solve`，每次质量层调用后用 `model.proto.objective`（coeffs、offset、scaling_factor）对 `response_proto.solution` 重算目标值，并记录 `solution_info`；第二轮再挂解回调记录每个改进解。冻结 200 人输入，`current_solution`，8 workers，60 秒，search seed 0–4，各两轮。

结果：

- 第一轮 3/5 次 high 层最终 `response.objective_value` 高于重算值：差 480、480、2880；第二轮 1/5 次差 139。normal 层全部一致。
- **重算值每次都等于我们按 measures 算的精确目标**，也等于独立 checker。目标表达式和 measures 无误，偏差在 CP-SAT 报告的数值上。
- 回调中看到 8 处"报告值 > 该解真实值"，只来自 `ls_restart_compo`（4 处报告值恰为"上一最好值 − 1"，如 54,091 → 报 54,090，实为 53,611）和 `graph_dec_lns`（如报 45,747，实为 45,608）。报告值从不低于真实值。
- 结论措辞：**"CP-SAT 9.15.6755 报告的 objective_value 有时高于它返回解的真实目标值，同类偏差已可复现"**。原 619 那次没有记录 `solution_info`，无法逐条定位，只能说现象一致；CP-SAT 内部原因未核实，不写成 OR-Tools 缺陷。现有系统使用精确 measures，班表和评分不受影响。

## 2. 任务 A：目标值观测 v2

**目的**：以后每次质量层调用都能自证"返回解的目标值是多少、由哪个子求解器找到"，使同类偏差可以被分类。

实现（`engine/src/nsched_engine/solve.py`、`tools/bench/s18_observe.py`、`tools/bench/s18_experiment.py` 的失败 telemetry 校验）：

1. `SolverCallSample` 新增两个字段。只在"质量层且本次调用返回了解"时非空；其他情况一律为 `None`，包括 feasibility 调用、UNKNOWN、INFEASIBLE、MODEL_INVALID 和沿用上一解的层：
   - `solution_objective: float | None`：`scaling_factor`（为 0 时按 1）×（Σ coeff × 返回解中对应变量值 + offset）。变量引用为负数时按 CP-SAT 约定取 `-solution[-ref-1]`。目标为常量时只有 offset。
   - `solution_info: str | None`：`response_proto.solution_info` 原文。
2. 观测 schema 升到 `nsched-s18-objectives/v2`。v2 校验规则对**成功 run bundle 和失败 trial telemetry 都适用**：
   - 有解的质量层：`solution_objective == objective`（精确值）必须成立，否则拒绝。这是**我们自己的不变量**。
   - 派生字段 `response_objective_status` 只能取三个值：`"consistent"`（`delta == 0`）、`"response_above_solution"`（`delta > 0`）、`"response_below_solution"`（`delta < 0`）。校验器重算并比对。两种不一致都**允许**，只分类不拒绝，因为这是 CP-SAT 的行为，不是我们的合同。
   - 无解的调用：三个新字段必须全为 `None`，非空即拒绝。
   - v1 产物仍按原规则校验。v2 产物出现以下情况必须拒绝：缺字段、篡改 `solution_objective`、篡改状态、无解调用填了值。
3. 生产路径（`capture_trace=False`）不得计算这两个字段，也不得遍历完整解向量。

测试（先红后绿，放在 `engine/tests/solve/` 和 `engine/tests/bench/`）：

- 真实 solve：30 人 CI 压力案例，`capture_trace=True`，默认模式和 `current_solution` 模式各一次。每个有解的质量层 `solution_objective == objective`，`solution_info` 是非空字符串。
- 真实失败路径：复用已有的真实 UNKNOWN/INFEASIBLE 测试手段，比如现有的"预算时钟跳到 deadline"夹具和不可行输入，确认新字段为 `None` 并通过失败 telemetry 校验。
- 生产路径：`capture_trace=False` 时 trace 为空，不出现新字段。
- 校验器：上面列出的每种拒绝情况各一个用例；所有已冻结 v1 产物仍通过（已有冻结保护测试不改）。
- CI 中不要求复现 CP-SAT 报告偏高：它不确定，而且需要 200 人规模。

## 3. 任务 B：100 人与 50 人压力输入

**目的**：需求文档的验收规模是 50 人 30 秒、100 人 60 秒。S02（2026-10-08，旧代码）用同一生成器测过：50/100 人工时罚分为 0，只有 200 人出现 21,321 分钟的供需下界。要在当前代码上确认这个分界。

1. 在 `tools/bench/s18_input.py` 增加 `scaled_pressure_input_bundle(staff: int, data_seed: int)`。`case_id = f"s18-pressure-{staff}-seed-{data_seed}"`，生成参数与 200 人相同（31 天，2026-12-01，`soft=True`）。**原 `pressure_input_bundle` 和冻结 200 人文件的身份不变**，已有测试要继续通过。
2. 测试：同参数生成结果确定；`staff=200` 时与原函数 payload 和 fingerprint 完全相同；`case_id` 不与 200 人冲突。
3. 对 50/100/200 人、data seed 0–4，用现有 `s18_supply_audit` 算供需下界（只算术，不求解），结果冻结为 `docs/results/s18-step1-measurement-20261013/supply-audit.json`。

## 4. 任务 C：次数层松弛

### 4.1 目的与能说明什么

忽略"哪一天上什么班"，只看每人各类班次的次数，求 high 层各指标的下界，以及工时与两项公平极差之间的取舍表。

先写清楚它能说明什么、不能说明什么：

- 松弛模型的每个最优值，都是完整问题在**同一限制下**的有效下界。
- **能证明冲突**：如果在次数层面，把极差压到 (a,b) 就要求工时罚分很高，那么完整问题在同样极差下工时只会更高。
- **不能证明不冲突**：次数层面工时和极差能同时很好，不代表按天排班时也能做到，因为日序约束被放松了。报告必须写明这一点。
- 两个松弛值的差，不是完整问题的"公平代价"，只是次数层面的代价。

### 4.2 模型定义

新文件 `tools/bench/s18_count_relaxation.py`。建模独立于 `compile/model_builder.py`，可以复用 `problem` 解析、选择器解析和 T09 目标折算等**语义函数**。

1. **日类划分**：把排班期内的日期按"签名"分组。签名是该日属于哪些相关日期选择器的成员关系，相关选择器包括所有 T02 的 `dates`、T10 的 `dates`，以及以星期几为条件的规则。T09 没有日期选择器，不参与划分。签名相同的日期归为一类 c。当前输入下预计只有"工作日 / 周末"两类，但实现必须通用。
2. **可排域**：对每个人 i、日期 d，求出可选班种集合 A(i,d)。依据是在册/缺勤/入职、`must_rest`、固定班次、硬 T03/T04 过滤，语义与完整模型一致。测试中用 `ModelBuilder.x` 的键集合逐格比对，必须相等。
3. **变量**：`n[i,s,c]` 为整数，表示人员 i 在日类 c 中上班种 s 的天数，包括休息类班种。
4. **必须加的约束**（每条附一句证明，说明合法班表投影后一定满足）：
   - **每日恰一个状态**：Σ_s n[i,s,c] = |{d∈c : A(i,d) 非空}|。若某人某日 A 为空，完整问题不可行，直接报告。
   - **单班种上下界**：n[i,s,c] ≤ |{d∈c : s∈A(i,d)}|，且 n[i,s,c] ≥ |{d∈c : A(i,d)={s}}|。固定班次只通过这条下界计入，不另外加约束，避免重复扣减。
   - **覆盖**：对每条硬 T02 规则 r（人员选择器 S_r、班种集合 Q_r、日期集合 D_r），以及每个 c ⊆ D_r：Σ_{d∈c} min_r(d) ≤ Σ_{i∈S_r} Σ_{s∈Q_r} n[i,s,c] ≤ Σ_{d∈c} max_r(d)。资质子集覆盖（如 N3/N4 夜班）通过 S_r 自然表达。仅工作日的办公班通过日类和 `max=0` 规则表达。
5. **可选加强**（每条要有书面证明和投影测试，否则不加）：夜班序列（N → 夜下 → 休）推出的次数关系、每周至少 2 天休息推出的休息总数下限、滚动 6 天最多 5 天工作推出的工作总数上限。注意排班期边界和历史尾巴。报告要列出实际加入了哪些。
6. **可以放松的约束**：任何硬规则都可以不加，因为放松只会让下界变弱，下界仍然有效；任何软规则都可以不进目标，因为罚分非负。但每一项都要列入输出的 `relaxed_rules`。只有被选中的计分规则，其口径必须与 checker 完全一致：
   - **T09**：现有 T09 只有人员选择器，没有班种和日期选择器。checker（`check/checker.py` 的 `_workload`）统计选中人员在整个排班期内所有班种的 `paid_minutes`。因此 m_i = Σ_{s,c} paid_minutes(s) × n[i,s,c]，对全部班种、全部日类求和。罚分 = max(0, |m_i − 折算目标_i| − 容差)，折算使用与 checker 相同的 `prorated_target`。不得因本工具扩展 T09 的生产语义。
   - **T10**：count_i = ledger 偏移 + Σ n[i,s,c]，只计选中的班种和日期。分组与 checker 相同，包括 `can_work_all_horizon` 过滤。极差 = max − min，超额 = max(0, 极差 − max_spread)。
   - **high 层目标** = Σ weight × measure，只含 high 优先级规则。没能精确建模的 high 软规则按 0 计，并列入 `relaxed_rules`。

### 4.3 输出量（取舍表，不需要选优先级）

对每份输入：

1. `lb_hours`：只最小化工时罚分。
2. `lb_high`：最小化 high 层组合目标。
3. **取舍表**：夜班实际极差上限 a ∈ {0..9}、周末实际极差上限 b ∈ {0..6}（覆盖已观察到的取值），在约束 极差 ≤ a、≤ b 下求最小工时罚分 `hours(a,b)`。每格记录状态：`OPTIMAL`、`INFEASIBLE`、`FEASIBLE` 但未证明最优（记 bound 和最好值）、`UNKNOWN`、`implied_infeasible`、`not_run`。
   - 这张表直接回答 Codex 提的联合可行性问题：两项单独最小值能否同时达到，看最小的 (a,b) 格是否可行即可，不需要谁来定先保哪项。
   - 推断规则：若 (a,b) 已证明 INFEASIBLE，则所有 a′≤a 且 b′≤b 的格都记为 `implied_infeasible`，不再求解。
4. **代价表述规则**（逐格计算，分三种情况）：
   - **精确值**：`lb_hours` 和该格都证明 OPTIMAL 时，输出次数层代价 `hours(a,b) − lb_hours`。
   - **区间**：两边都有可行解和有效 bound，但至少一边未证明最优时，只输出区间 [max(0, bound(a,b) − best(lb_hours)), best(a,b) − bound(lb_hours)]，并标注"未证明"。
   - **不可计算**：缺少上述任一必要数值时，记 `not_computable` 并写明原因。原因取值：`cell_infeasible`、`cell_implied_infeasible`、`cell_unknown_no_solution`、`cell_not_run`、`reference_missing`（`lb_hours` 本身缺值）。其中 `cell_infeasible` 和 `cell_implied_infeasible` 表示该极差组合在次数层就做不到。**不得填 0，也不得输出有限区间。**
   - 被约束的极差下界也必须是已证明可达的，才可以作为固定值使用。
5. **自洽检查**（只对涉及的格都证明 OPTIMAL 的情况校验）：
   - `hours(a,b)` 随 a、b 增大不增；
   - 默认检查 `lb_hours ≤ hours(9,6)`。只有当 `lb_hours` 的最优计数解的实际极差落在 a≤9、b≤6 以内时，才检查两者相等。工时最优解可能需要更大的极差，所以不能默认相等；
   - `lb_high ≤ min over (a,b) [hours(a,b) + Σ_{T10 规则} weight × max(0, 上限 − max_spread)]`，用各规则的实际 weight。这个公式只适用于 high 层恰由一条 T09 和两条 T10（夜班、周末）组成的输入，即当前压力输入。high 层组成不同时，记为"不适用"。只有当 `lb_high` 最优计数解的实际极差落在表格范围内时，才检查两者相等。

### 4.4 验证（核心证明义务）

**每份合法班表投影到计数后，必须满足松弛模型的全部约束；被计分规则的松弛评分必须等于 checker 评分。**

- **投影测试**：取合法班表，计算 n[i,s,c]，代入松弛模型的约束检查函数，必须全部满足；松弛评分逐规则与 `evaluate()` 相等。班表来源：
  - 用 `tests/strategies.py` 随机生成的小问题（含资质子集覆盖、工作日限定规则、T10 分组排除、固定班次、缺勤和入职）。在完整模型上用 CP-SAT 枚举全部可行解，或随机抽取多个可行解。
  - 30 人 CI witness。
  - 若干真实求解快照，包括首次可行解和各层结束解。
- **可排域测试**：在上述输入上，A(i,d) 与 `ModelBuilder.x` 的键逐格相等。
- **下界测试**：
  - 冻结 200 人 seed 0：`lb_hours ≥ 21,321`。
  - 极小问题：完整模型求到 OPTIMAL，`lb_high` 不超过完整最优值。
  - 30 人 CI：`lb_high` 不超过 witness 的 high 目标。
- **可选加强**：每条都要有投影测试覆盖排班期边界。

### 4.5 结果格式

新 schema `nsched-s18-count-relaxation/v1`，自带校验器。内容包括：

- 输入身份（case_id、fingerprint）、来源提交；
- 日类划分、`relaxed_rules`、已加入的可选加强；
- 每次子求解的参数（workers、seed、时限）、状态、最好值、bound、是否证明；
- 取得最好值的计数解。

校验器要求：

- 重算每个计数解满足约束，且评分等于记录值；
- 满足 bound ≤ 最好值；
- 标为 OPTIMAL 的要求 bound == 最好值；
- `implied_infeasible` 必须能由已证明的 INFEASIBLE 格推出；
- 代价字段符合 4.3 的表述规则。

## 5. 实验（先提交 A/B/C 实现，再串行运行，绑定该实现提交）

运行前把本节作为预注册写入 S18 tasks，并与实现一起提交，参数不得事后更改。M0–M2 的准确名称是 **"生产默认求解策略下的观测实验（开启 trace）"**，trace 有额外开销，不等同于关闭 trace 的生产性能验收。

| 编号 | 输入 | 求解 | 重复 | 预计时长 |
|---|---|---|---|---|
| M2 | 50 人 data seed 0 | `current_assignment`，30 秒，8 workers | search seed 0–9 | 约 5 分钟 |
| M1 | 100 人 data seed 0 | `current_assignment`，60 秒，8 workers | search seed 0–9 | 约 10 分钟 |
| M0 | 冻结 200 人 data seed 0 | `current_assignment`，60 秒，8 workers | search seed 0–9 | 约 10 分钟 |
| C | 200 人 seed 0 → 100 人 seed 0 → 50 人 seed 0 → 200 人 seed 1–4 | 次数层松弛 | 1 | 最坏 60 分钟，见下 |

**总预算上限：M0–M2 约 25 分钟，加上 C 最坏 60 分钟，合计约 85 分钟**，另有检查和整理时间。不得为了"跑完"扩大任何上限。

- **执行顺序**：M2 → M1 → M0 → C。
- **M0–M2 的记录方式**：用现有 `run_trial` 和新的注册常量，形式参照 `full_hint_specs`，绑定输入和全部控制参数。可发布结果走 run bundle；不可发布或无解的结果走现有失败 telemetry 路径，同样用 v2 观测校验。产物写入 `docs/results/s18-step1-measurement-20261013/`（UTF-8/LF），附 manifest 和 SHA256。
- **C 的参数**：
  - 每个子求解单独限时 60 秒，8 workers，seed 0。
  - 每份输入总上限 10 分钟，C 全部输入合计上限 60 分钟，按表中顺序执行。合计上限用完时，未开始的输入整份记为 `not_run`。
  - 每份输入内的求解顺序：`lb_hours` → `lb_high` → 取舍表。取舍表从最宽松格（9,6）开始，按 a 降序、b 降序遍历，利用推断规则跳过已知不可行的格。
  - 达到总上限后，剩余格记为 `not_run`。
  - 子求解未证明最优时，照记 bound 和最好值，然后继续下一格，不重跑。
  - 进程异常中断时，保留已写出的部分结果并标为 `incomplete`。不得删除重来；如需重跑，必须作为新的注册批次。
- **M0 的意义**：这是第一次在生产默认策略下测 200 人跨 search seed 的分布。之前只有 seed 0 × 3 次，不与旧批做因果比较。
- **每次运行的报告内容**：状态、工时罚分、夜班和周末实际极差、normal 罚分、首次可行时间、engine 总时间、各质量层的 `response_objective_status` 和 `solution_info`。

## 6. 结果报告与提交

写 `docs/specs/S18-solver-quality-baseline/step1-measurement-2026-10-13.md`，内容包括：

- 每个规模的分布：最小、中位、最大，以及距 `lb_high` 和 `lb_hours` 的差距；
- 供需下界；
- 取舍表，按 4.1 和 4.3 的表述规则写；
- CP-SAT 报告偏高的发生频率，按子求解器统计；
- 实际命令、红绿记录、未完成项。

同时：

- 更新 S18 `tasks.md`，新增 T4.7a–c 并勾选；
- 在 `full-hint-2026-10-13.md` 中"差异原因尚未解释"一段之后，只追加"2026-10-13 补充"并链接新报告，不删改原文；
- 更新 `docs/HANDOFF.md` 的 S18 状态。

**不做结论性决策**：报告只陈述数据。是否降级 200 人问题、是否进入第 2 步分步求解，由 Claude 审查后与用户决定。

## 7. 交回给 Claude 审查的内容

- 实现提交和结果提交的 hash，完整门禁输出摘要；
- 每项测试的红灯和绿灯命令及输出；
- 次数层模型每条约束的证明说明；
- 第 5 节实验的原始表格和 manifest 路径；
- 偏离本任务书的任何地方，以及原因。

## 附：Claude 探针原始输出（冻结 200 人，`current_solution`，8w，60s）

第一轮 high 层（response / 重算 / 差 / 子求解器）：

- s0：42,732 / 42,252 / 480 / `graph_dec_lns`
- s1：43,686 / 43,686 / 0 / `rnd_var_lns`
- s2：47,684 / 47,204 / 480 / `graph_dec_lns`
- s3：59,762 / 59,762 / 0 / `rnd_cst_lns`
- s4：67,452 / 64,572 / 2,880 / `graph_dec_lns`

第二轮 high 层：s0 为 45,747 / 45,608 / 139（`graph_dec_lns`），s1–s4 一致（30,140、34,198、37,496、41,580）。
回调中"报告值 / 真实值"不一致的样例：54,090/53,611、30,619/30,140、39,415/38,936、42,059/41,580（均为 `ls_restart_compo`），45,747/45,608（`graph_dec_lns`）。
注意：同输入、同 60 秒下，high 层结果在 30,140 到 64,572 之间，跨 search seed 波动约一倍。
