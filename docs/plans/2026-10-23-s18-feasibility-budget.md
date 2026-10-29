# S18：可行性阶段用满剩余预算、UNKNOWN 文案改正、AC-20 偏差文档更正（交给 Codex 执行）

日期：2026-10-23。设计与验收：Claude；编码与运行：Codex；用户已同意按此执行。
所属切片：S18（`docs/specs/S18-solver-quality-baseline/`）。本任务修一个已定位的预算浪费问题和一处与事实不符的文案，并更正上一轮报告；**不做质量优化，不启动 5×5 或第二步分步求解**。

## 0. 必须遵守

- 先读 `AGENTS.md`、`docs/HANDOFF.md`、`docs/constitution.md`、S18 `spec.md/plan.md/tasks.md`，以及[第 1 步任务书](2026-10-13-s18-step1-measurement.md)和[测量报告](../specs/S18-solver-quality-baseline/step1-measurement-2026-10-13.md)。
- 规格先行、测试先行：先改 spec/tasks，再写会失败的真实入口测试并记录红灯，然后做最小实现。不模拟求解器，不删断言，不放宽容差。
- `docs/results/` 下已有文件一字节不改；冻结保护测试（含 `test_s18_measurement_results.py` 中"已知超时事实"的断言）不改。
- 实验、性能测试和完整门禁都串行执行，期间不编辑仓库、不跑其他占 CPU 的任务。失败运行完整保留，不选择性重跑。
- 只用合成数据；不连 5432；不读 `D:\LLM\密钥`；不推送。提交只用 `& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外消息文件>`。
- 报告只写实际发生的事。本任务书有歧义时停下来问 Claude，不自行选择业务优先级。

## 1. 背景（Claude 2026-10-23 只读审核）

证据来自第二批 `docs/results/s18-step1-measurement-20261014-batch2/`，绑定 `e92615b`。

1. **200 人 3 次 unknown 是预算分配造成的，不是搜索用满 60 秒仍失败。** 以 `m0-search-4` 为例：可行性调用 `budget_s=25.633`，返回 UNKNOWN，引擎在 `engine_wall_time_s=34.812` 时直接返回，剩余约 25 秒未用。另外两次（seed 7、9）的引擎耗时也在 34.6 秒左右。成功的七次，首个可行解出现在 8.9–20.6 秒。
2. 原因在 `engine/src/nsched_engine/solve.py`：`_budget_plan` 在 `current` 策略下按权重 `(层数, 1, …)` 分配预算，两层时可行性只得到剩余时间的 2/4；之后 `status == UNKNOWN` 分支立即返回。可行性模型此时**没有目标函数**（`minimize` 在层循环里才加上），CP-SAT 找到第一个可行解就会停止。所以给可行性调用更大的上限，不会占用成功运行中各质量层的预算；层预算本来就是在可行性结束后按剩余时间计算的。
3. UNKNOWN 分支返回的文案是 `f"time limit of {options.time_limit_s}s reached without a solution or proof"`。上面三次实际只用了约 34.8 秒，这句话与事实不符，违反 constitution 第 2.8 条（解释必须有依据）。该文案会经 `api/src/nsched_api/jobs.py` 持久化。
4. HANDOFF 早有同类记录："T13 首次 feasibility 未知后直接返回而未用剩余预算。"这次是同一问题在基线策略下的复现。
5. **AC-20 墙钟偏差比报告写的更大。** 本机第二批文件的修改时间显示（Git 不保存 mtime，这只是本机证据）：从 `m0-search-9.json` 写出到 `count-200-seed-4.json` 最终写出约 3,606.45 秒，与 `count_elapsed_s=3606.035` 吻合。相邻两份次数结果最终写出的间隔为：200/0 632.5 秒、100/0 283.5 秒、50/0 71.9 秒、200/1 644.3 秒、200/2 674.7 秒、200/3 671.2 秒、200/4 628.4 秒。五份 200 人输入的 `parameters.total_time_limit_s` 都是 600，即**每份都超出单输入 600 秒上限约 28–75 秒**（间隔里还含输入之间的准备工作，只能算近似值）；总计时只超 6 秒，是因为 50/100 人提前结束留出了余量。主要尾部开销：截止后剩余的 41–43 个格子每格都调用一次 `publish()`，即深拷贝、重写约 5 MB JSON，再由 `checkpoint_measurement_directory` 把 54 MB 目录全部重新哈希；之后还有 `_self_consistency`、`validate_count_relaxation_bundle`、写盘和 checkpoint。
6. **校验器缺口**：`s18_count_validation.py` 对 bundle 内格子级 `not_run` 不要求任何截止证据（bundle 里没有逐输入耗时），只有 manifest 中整份输入级的 `not_run` 才检查 `count_elapsed_s ≥ 3600`。
7. **Claude 第 1 步任务书的设计缺陷**：取舍表从 (9,6) 起按 a、b 降序遍历，200 人预算基本花在 a≥6 的约 30 个次数层代价为 0 的格子上，有信息量的 a≤5 区域几乎没跑到。

## 2. 任务 D：可行性预算模式

### 2.1 行为

1. `SolveOptions` 新增 `feasibility_budget: Literal["tier_share", "remaining"]`。
   - `"tier_share"`：现有行为，可行性预算 = `budget_plan.budget(0, clock.remaining())`。
   - `"remaining"`：可行性预算 = `clock.remaining()`，只调用一次 CP-SAT，不重试、不分段。
   - **实现提交中默认值保持 `"tier_share"`**；只有第 4 节门槛全部通过后，才在单独提交中切换默认值。
2. 质量层预算公式不变：仍在可行性调用结束后，用 `budget_plan.budget(position, clock.remaining())` 计算，`current` 和 `high_first` 的层权重都不动。
3. 可行性调用快到截止时才找到解时，后续层可能拿到 0 或极小预算。此时沿用现有零预算/UNKNOWN 层的处理（沿用上一解、`time_limit`），不新增特殊分支，也不预留层预算。
4. `stats` 增加标量 `feasibility_budget_mode`（字符串）和 `feasibility_remaining_before_s`（发起可行性调用前 `clock.remaining()` 的取值，与计算预算用的是同一次读数，不能另读一次）；`trace` 的可行性调用继续记录实际 `budget_s`。`"remaining"` 下必须严格满足 `budget_s == feasibility_remaining_before_s`。API 必须原样持久化该字段：用现有的 stats 往返测试覆盖，不改 API 合同的其他部分。
5. 选择"单次调用用满剩余"而不是"UNKNOWN 后再发起一次调用"，原因有三：第二次调用会重做 presolve、丢掉已学到的子句；现有 trace/validator 假定可行性调用只有一次；这一改动对成功运行的唯一影响是 CP-SAT 的时间上限变大。

### 2.2 测试（先红后绿，放在 `engine/tests/solve/`）

- **不变量**：在可行性调用发生时，模型 proto 没有目标函数。用 30 人 CI 输入，通过公开 `solve(capture_trace=True)` 入口和既有的模型采样核对。这是 2.1 的论证前提，必须有测试守住。
- **预算**：30 人 CI 输入，`feasibility_budget="remaining"` 时 `budget_s == feasibility_remaining_before_s`（精确相等）；`"tier_share"` 时 `budget_s` 等于原公式作用在同一读数上的值。不加新容差。
- **UNKNOWN 路径**：复用现有"预算时钟跳到 deadline"一类夹具，构造可行性返回 UNKNOWN 的真实求解。`"remaining"` 下断言 `budget_s == feasibility_remaining_before_s`，且可行性之后不再发起任何 CP-SAT 调用。断言基于夹具时钟，不依赖真实机器速度。
- **近截止找到解**：夹具让可行性在剩余预算几乎用尽时成功，后续层零预算，状态为 `time_limit`，返回班表通过独立校验，各层按现有沿用规则记录。
- **默认不变**：不传新参数时行为与现有完全一致；现有 solve/bench 测试全部照常通过。
- **bench 绑定**：`TrialSpec` 身份、run bundle 和失败 telemetry 记录 `feasibility_budget`。新注册要求该字段；旧产物缺该字段时只读兼容并视为 `"tier_share"`，所有已冻结产物照常通过校验。篡改该字段必须被拒绝。

## 3. 任务 E：UNKNOWN 文案如实

1. UNKNOWN 文案改为由本次真实数据生成，必须包含：可行性调用实际获得的预算秒数、引擎已用秒数和总时限，并说明"未找到合规班表，也未证明无解"。只有引擎已用时间达到总时限时，才能说"已到时限"。示例：`f"no compliant roster found and infeasibility not proven: feasibility search had {budget:.1f}s; engine used {elapsed:.1f}s of the {limit:g}s limit"`，措辞可调，但信息不能少。
2. 测试：在 `"tier_share"` 的 UNKNOWN 夹具下，文案中的数值与 stats/trace 一致，并且不出现"time limit … reached"；在 `"remaining"` 下也按实际数值生成。
3. 用 `rg` 查清该文案流向：API 持久化、历史接口、Web 展示、AI 工具返回。若护士长界面直接显示这段英文，或有任何地方把它转述成"已用完时间"，一并改正并补测试；若界面只用 `web/src/labels.ts` 的固定中文提示，在报告里写明，不改 UI。
4. 历史冻结产物中的旧文案不改，报告中注明旧文案在 tier_share 下会失实。

## 4. 实验 F：同提交两臂对照（先提交 D/E 实现，再串行运行，绑定该实现提交）

运行前把本节作为预注册写入 S18 tasks，随实现一起提交，参数事后不得更改。

| 编号 | 输入 | 求解 | 重复 | 预计 |
|---|---|---|---|---|
| F0 | 冻结 200 人 data seed 0 | `current_assignment`，60 秒，8 workers，trace 开启，两臂 `tier_share` / `remaining` | search seed 0–9，每臂各一次 | 约 22 分钟 |
| F1 | 50 人 data seed 0 | 同上，30 秒，仅 `remaining` | search seed 0–4 | 约 3 分钟 |
| F2 | 100 人 data seed 0 | 同上，60 秒，仅 `remaining` | search seed 0–4 | 约 5 分钟 |

- 执行顺序：F0 按 ABBA 交替抵消时段漂移（s0: A,B；s1: B,A；s2: A,B；…，A=tier_share），然后 F1、F2。
- 复用 `run_trial` 和 `s18_measurement.py` 的注册/manifest/哈希/严格目录校验模式，新增注册常量，不改旧注册。目录为 `docs/results/s18-feasibility-budget-<实际运行日期>/`，UTF-8/LF，manifest 在首次求解前落盘。
- 中断时保留 incomplete，停下汇报，不自动重跑；如需重跑，必须另行注册新批次。

**默认值切换门槛（全部满足才切换）：**

- G1：所有返回班表经独立校验硬违规为 0，solver/checker soft measures 一致，严格目录校验通过。
- G2：F0 中 `remaining` 臂的 unknown+error 次数 ≤ `tier_share` 臂，且可发布次数 ≥ `tier_share` 臂。
- G3：不存在"同一 search seed 下 `tier_share` 可发布而 `remaining` 不可发布"。如出现，不切换，原样报告。
- G4：F1、F2 共 10/10 可发布，工时罚分全部为 0。
- G5：`remaining` 臂每一次运行（成功或 unknown）都满足 `budget_s == feasibility_remaining_before_s`，由严格目录校验器逐份检查。

**解释边界**：两臂成功运行的质量差异不作为门槛，也不能写成"质量改善"。这一改动只影响可行性能否找到解；8 workers 下运行本身不确定，单批分布差异不足以支撑因果结论。报告给出两臂的完整分布（状态、工时、夜班/周末实际极差、high/normal、首次可行时间、引擎时间、可行性 budget_s），unknown 不计成零。

**门槛通过后**：单独提交，把 `feasibility_budget` 默认值切换为 `"remaining"`，同步 spec、`docs/design/constraint-model.md` 中的预算/性能口径和 HANDOFF，走完整门禁。门槛未通过：不切换，报告原因。两种情况都交回 Claude 审核；推送仍需用户授权。

## 5. 任务 G：AC-20 偏差文档更正（只改文档，随实现提交）

1. 先在本机重新核对第 1 节第 5 条的时间戳和尾部开销，不直接照抄 Claude 的数字。如果文件已不在、mtime 已变，或数值与本任务书不一致，就以实际核对结果为准并写明差异。
2. 在 `step1-measurement-2026-10-13.md` 末尾追加"2026-10-23 更正"一节，不删改原文。内容包括：
   - 单输入 600 秒上限在五份 200 人输入上均被超出（附逐输入间隔表、方法说明，并注明 mtime 只是本机证据、Git 不保存）；
   - 总计时超 6.035 秒的构成，以及尾部开销来源；
   - 格子级 `not_run` 缺少截止证据这一校验器缺口；
   - 取舍表遍历顺序的设计缺陷（来自 Claude 任务书）；
   - 结论："次数层下界及取舍表中已求解格子的证据仍有效，因为下界成立与否和耗时无关；原注册的单输入和总硬墙钟均未达到，不追认达标，不重跑。"
3. 在 `step1-measurement-data-2026-10-14.md` §4 后追加同样简短的更正和链接。
4. `tasks.md`：
   - 勾选 T4.7c-预算评审，注明"偏差已确认，未达原硬墙钟，数据作为下界证据保留"；
   - 父项 T4.7c 勾选，并注明"AC-20 正文（独立建模/投影/状态/代价合同）已满足；预注册墙钟控制未达标，见更正节"。AC-20 正文本身不含墙钟要求，墙钟属于任务书第 5 节的实验控制，所以两者分开记录；
   - 新增未完成项 T4.7d"下次运行次数层前的前置修复：搜索截止后不启动新子求解，截止后剩余格子一次性登记并落盘一次，checkpoint 只哈希变化文件，记录逐输入分段计时（开始/截止/最后一次子求解结束/收尾结束），校验器要求格子级 not_run 带截止证据，取舍表改为边界搜索"。本任务不实现 T4.7d。
5. `spec.md` 新增 AC-21（可行性预算模式及其不变量、默认值切换门槛）和 AC-22（UNKNOWN 文案由真实数据生成，不夸大已用时间），更新状态行；`plan.md` 增加本轮一段；更新 HANDOFF 顶部状态。

## 6. 提交顺序

1. **实现提交**：spec/plan/tasks/本任务书预注册 + 任务 G 文档更正 + D/E 代码与测试，走受控完整门禁。
2. **结果提交**：F0–F2 冻结结果、报告 `docs/specs/S18-solver-quality-baseline/feasibility-budget-<日期>.md`、tasks/HANDOFF 同步，以及一项新增的冻结保护测试（逐字节和公开目录校验，沿用 `test_s18_measurement_results.py` 的写法），走完整门禁。
3. **（仅门槛全过时）默认值切换提交**，走完整门禁。

每个提交都不推送。门禁首轮若有与本任务无关的性能用例失败，按上一轮做法：保留日志，单项复测，不改阈值，再完整重跑一次；第二次仍失败就停下交回。

## 7. 交回给 Claude 审查的内容

- 各提交 hash 和完整门禁输出摘要；
- 每项测试的红灯/绿灯命令及输出；
- 文案流向排查结果（第 3 节第 3 条）；
- F0–F2 的原始表格、manifest 路径、G1–G5 逐条判定；
- 任务 G 中重新核对的时间戳与本任务书数字的差异；
- 偏离本任务书的任何地方，以及原因。
