# S18 第 1 步：目标记录与质量测量

执行日期：2026-10-14。设计/审核：Claude；实现/集成：Codex；三个编码子代理按用户指定使用 gpt-5.6-sol / medium。

依据：[修订 2 任务书](../../plans/2026-10-13-s18-step1-measurement.md)。实现及正式测量交付记录；完整逐次数据、七份取舍表和子求解器统计见[数据附表](step1-measurement-data-2026-10-14.md)。生产默认值未改变；200 人质量问题尚未解决。本轮不启动原 5×5，不推送。

## 1. 状态与验收对照

| 项目 | 验收 | 当前状态 |
|---|---|---|
| A：目标观测 v2 | AC-18 | 实现提交 e92615b 的完整门禁通过；正式数据保留三次报告偏高 |
| B：缩放输入与供需审计 | AC-19 | 15 份审计及 30 次观测已冻结，严格目录校验通过 |
| C：独立次数松弛与投影交叉验证 | AC-20 | 七份正式结果已冻结；预算硬墙钟偏差待 Claude 审核，不能宣称无偏差验收 |
| M2→M1→M0→C 正式实验 | AC-19、20 | 第一批中断保留；另行预注册第二批完整采集且 validator 通过；完整门禁见本报告末节 |

## 2. 实际红绿记录

- 主代理实验注册入口：`uv run --project engine pytest engine/tests/bench/test_s18_measurement.py -q`，首次 collection error：`ModuleNotFoundError: s18_measurement`（0.82 秒）；之后新增最小注册实现，绿灯待输入接口就绪后执行。测试文件补入与现有 bench 测试一致的导入路径。
- `uv run --project engine pytest engine/tests/solve/test_objectives_v2.py::test_default_hint_records_the_returned_solution_objective_and_solver_info -q`：红灯 AttributeError 缺 `solution_objective`，1 failed / 3.03 秒；同命令绿灯 1 passed / 1.79 秒。
- `uv run --project engine pytest engine/tests/bench/test_s18_objectives_v2.py::test_v2_run_bundle_classifies_the_objective_from_the_returned_solution -q`：红灯 schema 实际仍 v1，1 failed / 2.37 秒；绿灯 1 passed / 3.41 秒。
- A 两个新测试文件聚焦阶段回归：13 passed / 5.94 秒；随后 v1 混入 v2 字段的单项先因未拒绝而失败（1 failed / 1.44 秒），最小排他校验后连同常量目标、失败无解字段和成功 required 防降级共 5 passed / 1.82 秒。该阶段数量不等于最终完整门禁数量。
- 注册要求 v2 的红灯为 identity 缺键（1 failed、1 passed / 2.02 秒）；目录防重启的红灯为缺少初始化入口（1 failed、2 passed / 3.22 秒）；补齐后前三项 3 passed / 4.73 秒。
- 注册/完成状态校验入口先 ImportError（1 failed / 1.85 秒），实现后四项 4 passed / 5.61 秒；哈希篡改单项先因 DID NOT RAISE 失败（1 failed / 2.04 秒），后续绿灯待记录。

### 集成补充（先前阶段结果不覆盖）

下列命令均在仓库根目录执行；Windows 先执行 `$env:PATH = "$env:APPDATA\Python\Python311\Scripts;$env:PATH"`。表中的测试选择器接在 `uv run --project engine pytest` 后，末尾均为 `-q`。数字为当时实际输出，不代表最终全量门禁数量。

| 测试选择器 | 红灯/发现 | 绿灯 |
|---|---|---|
| `engine/tests/bench/test_s18_objectives_v2.py::test_v1_metadata_cannot_hide_v2_solution_fields` | 1 failed / 1.44s，未拒绝降级 | 连同常量目标、失败和 required 路径共 5 passed / 1.82s |
| `engine/tests/bench/test_s18_objectives_v2.py::test_new_failure_cannot_drop_v2_metadata_when_the_spec_is_legacy_compatible` | 1 failed / 0.97s，未拒绝失败 telemetry 删除 schema | 1 passed / 0.79s |
| `engine/tests/bench/test_s18_scaled_input.py` | 最初缺缩放入口，之后缺审计模块 | 分阶段 1 passed / 0.77s、3 passed / 17.24s；不是最终文件回归 |
| `engine/tests/bench/test_s18_scaled_input.py::test_scaled_supply_audit_validator_rejects_changed_input_identity` | ImportError，缺校验入口 | 1 passed / 19.70s |
| `engine/tests/bench/test_s18_scaled_input.py::test_scaled_supply_audit_validator_rejects_changed_audit_result` | 1 failed / 17.92s，未拒绝篡改 | 重算校验后通过；随后阶段全文件 5 passed / 73.08s |
| `engine/tests/bench/test_s18_scaled_input.py::test_scaled_supply_audit_build_rejects_invalid_source_commit` | 1 failed / 8.55s，未拒绝非法提交 | 1 passed / 0.34s |
| `engine/tests/bench/test_s18_scaled_input.py::test_scaled_supply_audit_writer_uses_lf_and_refuses_overwrite` | ImportError，缺 writer | 1 passed / 0.37s |
| `engine/tests/bench/test_s18_measurement.py::test_measurement_validator_rejects_a_rehashed_fabricated_trial` | 1 failed / 2.06s，重新哈希的假 trial 未拒绝 | 1 passed / 2.30s |
| `engine/tests/bench/test_s18_measurement.py::test_measurement_batch_rejects_unbound_source_before_creating_artifacts` | 1 failed / 0.88s，缺批次入口 | 1 passed / 0.76s |
| `engine/tests/bench/test_s18_measurement.py::test_measurement_validator_rejects_unregistered_hashed_files` | 1 failed / 4.92s，未拒绝未注册文件 | 1 passed / 3.21s |
| `engine/tests/bench/test_s18_measurement.py::test_checkpoint_cannot_resign_changed_registered_artifact` | 暴露公共写入入口后 1 failed / 1.99s，旧文件字节变化被重新签入 hash | 1 passed / 1.58s；已登记文件不可重新签名，只有当前 incomplete count 文件可更新 |

A 兼容回归完整命令：

```powershell
uv run --project engine pytest engine/tests/solve/test_objectives_v2.py engine/tests/bench/test_s18_objectives_v2.py engine/tests/bench/test_s18_raw_objective.py engine/tests/bench/test_s18_full_hint.py engine/tests/bench/test_s18_trial_integrity.py engine/tests/solve/test_observability.py engine/tests/solve/test_full_solution_hint.py -q
```

首次 144 passed、1 failed / 15.08s：旧测试期待错误消息包含 delta，新路径消息为 status；只对齐消息匹配，未放宽拒绝行为或目标容差。之后同命令 145 passed / 16.21s。其后另加失败 telemetry 防降级回归，故 145 不是最终总数。

主代理批次注册/保存/验证文件最终阶段命令 `uv run --project engine pytest engine/tests/bench/test_s18_measurement.py -q`：13 passed / 31.64s。deadline 单项首轮是错误诊断顺序不符（先报 count 顺序而不是缺截止证据），不是漏拒绝已证明；保留事实，不追认为生产缺陷。

投影测试命令：`uv run --project engine pytest engine/tests/bench/test_s18_count_projection.py -q --hypothesis-show-statistics`，补齐逐格域、真实 trace 首次可行/各层/最终快照、月度自然空和单人公平组后 5 passed / 1.94s；Hypothesis 实际 30 passing、0 failing、0 invalid，均完成投影及 checker 对照。原 worked 用例首次失败是测试夹具 `fixed.reason` 非法，改为既有枚举 `locked` 后通过，不算实现红灯。追加证明测试直接通过的事实也不追认为先红后绿。

B writer/fixture 修改后的全文件运行曾被用户消息在 15 秒中断，无最终结果；不得用早期 5 项结果替代，待集成回归补跑。

### C 模型与校验器逐项红绿

命令前缀为 `uv run --project engine pytest engine/tests/bench/test_s18_count_relaxation.py::`，接下表选择器后加 `-q`。

| 选择器 | 实际红灯 | 随后绿灯 |
|---|---|---|
| `test_count_relaxation_allowed_domain_matches_full_model` | 缺模块，collection error / 0.80s | 1 passed / 1.71s |
| `test_legal_witness_projects_to_valid_counts_with_checker_identical_scores` | 缺投影接口，1 failed / 1.52s | 1 passed / 1.23s |
| `test_ci_count_relaxation_proves_workload_lower_bound_and_witness_upper_bound` | 缺求解接口 / 0.81s | 1 passed / 1.28s |
| `test_tradeoff_bundle_covers_registered_grid_and_reports_progress` | 缺 bundle 接口 / 1.80s | 1 passed / 2.53s |
| `test_subsolve_evidence_preserves_solver_bound_and_actual_parameters` | 缺 raw bound 字段，1 failed / 0.78s | 1 passed / 0.67s |
| `test_strict_bundle_validator_recomputes_count_constraints_and_scores` | 缺 validator / 0.74s；首次实现自身 tuple 使用错误 / 2.14s | 修正后 1 passed / 2.10s |
| `test_bundle_rejects_false_source_identity_before_any_subsolve` | 未拒绝假 source，1 failed / 0.79s | 1 passed / 0.68s |
| `test_strict_bundle_validator_recomputes_count_constraints_and_scores`（追加逐次篡改） | raw bound 改 1e-8 未拒 / 2.41s；workers 未绑定 / 2.81s；self_consistency 未校验 / 4.83s | 分别 1 passed / 2.30s、4.44s、4.44s |
| `test_tradeoff_bundle_covers_registered_grid_and_reports_progress`（追加快照验收） | 初始 None 快照被拒 / 3.15s；high 完成快照缺 applicability / 3.16s | 分别 1 passed / 2.70s、7.62s；最终逐个校验全部回调快照 |
| `test_validator_enforces_all_tradeoff_status_cost_and_walltime_contracts` | UNKNOWN 的 NaN wall_time 未拒，1 failed / 3.87s | 1 passed / 3.85s |

受控时钟通过公开 bundle 构建入口推进到截止，真实 CP-SAT 未替换：先发现未求解最优解对应格时，错误声称 high 等式适用（1 failed / 6.77s）；最小修正后 1 passed / 2.41s。现在只在对应实际极差格证优时检查 high 等式，不要求其他无关格完成，也不会把未执行格伪装成已证最优。该测试同时覆盖建模消耗预算及后续格记 not_run。

C 全文件命令 `uv run --project engine pytest engine/tests/bench/test_s18_count_relaxation.py -q`：10 passed / 13.10s。完整 engine 类型检查首次发现测试内 Optional 值未收窄；增加 `best_value is not None` 断言后 pyright 为 0 errors、0 warnings，未删断言。

### 最终集成回归

在 `engine/` 目录实际运行：

```powershell
uv run pyright
uv run ruff check . ../tools
uv run ruff format --check . ../tools
uv run pytest tests/solve/test_objectives_v2.py tests/bench/test_s18_objectives_v2.py tests/bench/test_s18_raw_objective.py tests/bench/test_s18_full_hint.py tests/bench/test_s18_trial_integrity.py tests/solve/test_observability.py tests/solve/test_full_solution_hint.py tests/bench/test_s18_measurement.py tests/bench/test_s18_scaled_input.py tests/bench/test_s18_count_relaxation.py tests/bench/test_s18_count_projection.py -q --hypothesis-show-statistics
```

结果：pyright 0 errors / 0 warnings；Ruff 全部通过；79 文件格式检查通过；**182 passed / 71.85s**。包含之前被用户消息中断的 scaled 最终全文件。随机投影 30 passing / 0 failing / 0 invalid。主代理新增 active incomplete count 允许推进、complete 后拒绝改写的保存回归也在其中。

集成还在每个真实 trial/count 调用返回后与最终完成前复核实现 HEAD/工作树，并在分配最后一份 count 预算前扣除 manifest 持久化耗时；这些为现有 source/预算合同的审查加固，没有新增求解策略。

### 完整门禁首轮失败（保留）

首次运行 `tools/commit-checked.sh -F C:/Users/Coldplay/AppData/Local/Temp/nsched-step1-20261014-commit.txt`：engine **540 passed / 260.26s**；API **433 passed、1 failed / 389.22s**。失败为 `tests/test_workbench_api.py::test_validation_is_fast_at_100_staff`，p95 **374 ms** 超过既有 **300 ms**，中位数 114 ms。脚本因此停止，Web/harness 未执行、未提交。完整检查期间未编辑仓库、未并行跑测试或求解。

按 diagnosing-bugs 流程只用原公开 API 性能用例单独复测，在 `api/` 下执行（仍使用项目私有测试实例）：

```powershell
$env:PATH = "$env:APPDATA\Python\Python311\Scripts;$env:PATH"
$env:UV_PROJECT_ENVIRONMENT = "$env:LOCALAPPDATA\nsched\venv-api"
uv run pytest tests/test_workbench_api.py::test_validation_is_fast_at_100_staff -q -s --tb=short
```

结果：**1 passed / 15.82s**，p95 **233 ms**、中位数 83 ms。尚未确定首次超时原因，不能据此断言环境波动或性能缺陷已修复。没有改实现、阈值、样本数、断言或跳过用例；仅补本记录，然后完整重跑一次门禁。再次失败时停止交回，不通过反复挑选单项绿灯冒充完整通过。

## 3. 次数层约束证明与能力边界

模型与独立产物校验器分别实现，不导入生产 `ModelBuilder`，校验器也不导入次数建模实现；仅复用问题解析、选择器、在册判断及工时目标折算等语义函数。测试才使用 `ModelBuilder.x` 作逐格域对照。

- 每人每个日类总次数等于该日类天数：合法班表每日恰有一个允许状态，逐日求和即得。若任何日域为空，构成不可行约束，不将缺日忽略成可行。
- 单班种次数上限为允许该班种的日期数，下限为只允许该班种的日期数：合法投影不可能使用不允许日期，也不能漏掉单值域。固定班仅由单值域下限表达一次。
- 硬 T02 覆盖：日类按相关日期选择器划分，同类日期对该规则成员关系一致；逐日覆盖界求和，得到该人员子集/班种子集的计数界。资质子集不替换为全员覆盖。
- T09 汇总选中人员整个期间所有班种的 paid_minutes，再按 `prorated_target` 和容差计分；T10 独立处理班种/日期/台账/全期在册分组及月度天然空语义。只有 high T09/T10 进入所选 high 目标，工时下界对应 high T09 的非加权分钟罚分。
- **未加入任何可选加强**。未保留的硬日序约束、未计分的软规则逐条列于 `relaxed_rules`，不宣称完整问题可行。计数模型的解不能直接发布为班表。
- `lb_hours`、`lb_high` 和 70 格分别保留状态、原始 solver bound、精确计数评分和参数；OPTIMAL 必须精确 bound == best，不新增浮点容差。缺值时不输出虚假零代价；未证优只输出合同允许的区间。
- 松弛最优值只是同一限制下完整问题的下界。次数层不可行可以证明完整问题不可行；次数层可行不能证明按天可排。两个松弛最优值之差只称“次数层代价”。

200 人 seed 0 的纯次数工时下界验收已通过（20 秒上限、1 worker 的单元验收，1 passed / 3.51s）：状态 OPTIMAL、至少 21,321；此处未打印精确值，不编造数值，也不视为第 5 节正式实验。

## 4. 实验预注册与预算

以 tasks.md 本轮预注册和任务书第 5 节为准。M2、M1、M0 各 search seed 0–9；C 七份输入，单输入最多 600 秒，全批最多 3600 秒，单调用最多 60 秒且不得超过剩余截止预算。M 求解预算合计约 25 分钟，加 C 最多 60 分钟。检查/整理另计。正式运行前绑定实现提交，失败/中断/未运行全部保留，不挑选重跑。

## 5. 未完成项与清理

历史阶段点：实现提交前曾停止实验等待 Claude 复核；这不是原任务书规定的额外关卡。用户明确要求继续完成实验与结果交付后，本轮按下述记录完成采集；该历史暂停不再阻止执行。

本报告按仓库要求在每次完整门禁启动前冻结，不预填最终门禁数量。完整门禁与实现提交由 `tools/commit-checked.sh -F <仓库外消息文件>` 绑定；只有该脚本成功生成的本批实现提交，才是该版本完整门禁通过的凭据。首轮失败日志保留在本机 `C:\Users\Coldplay\AppData\Local\Temp\nsched-step1-20261014-check.log`；第二轮使用同目录 `nsched-step1-20261014-check-2.log`，不覆盖首轮。最终提交号及门禁摘要由本轮交付消息补充，不以早期聚焦测试冒充。

已有 results 冻结文件无改动。没有为本轮手动启动服务或数据库；测试与求解统一串行排队。F 盘与 DSH-Ubuntu 可访问；不接触 5432、不读取密钥目录、不推送。完整门禁会自行使用临时 PostgreSQL 实例及浏览器验收服务，按原工具清理。

原批次执行入口（本轮已运行，禁止在已存在目录重跑）：

```powershell
$env:PATH = "$env:APPDATA\Python\Python311\Scripts;$env:PATH"
$measurementSource = git rev-parse HEAD
uv run --project engine python tools/bench/s18_measurement.py run --source-commit $measurementSource --out-dir docs/results/s18-step1-measurement-20261013
uv run --project engine python tools/bench/s18_measurement.py validate --out-dir docs/results/s18-step1-measurement-20261013
```

运行时绑定实现提交 e92615b，停止本项目其他 CPU 密集任务和仓库编辑。发生中断不清空目录，保留 incomplete；第二批采用独立预注册，见下。

## 6. 正式实验结果（2026-10-14）

实现提交：`e92615b4b97cf48f54109c5f14841ca9e2b927d6`。该提交第二轮完整门禁实际为 engine 540 passed / 682.68s、API 434 passed / 265.25s、Web 6 单测及 134 浏览器检查、harness 8 项，类型/格式/构建通过；前述首轮 API 性能失败记录保留，不推断根因。

第一批目录 `docs/results/s18-step1-measurement-20261013/` 在 M2/M1 各十份结果落盘后执行会话退出，退出码 1073807364，无 Python traceback；实际原因未知。manifest 保持 incomplete，M0/C 无落盘结果（不能断言 M0 从未开始）。只读 validate 返回 incomplete、退出码 0，全部原始字节未改。

随后按任务书的中断处理要求，在执行前新增[第二批注册](../../plans/2026-10-14-s18-measurement-batch2.md)，完整重做 M2→M1→M0→C，不选择性只重跑失败种子。来源实现与所有控制不变，仅改新输出目录和执行承载方式。第二批目录 `docs/results/s18-step1-measurement-20261014-batch2/`，最终 CLI 输出 `completion_status: complete`，完整目录 validator 前后两次通过，进程退出且 stderr 为空。第一批与第二批不混合统计。

### 6.1 已确认事实

- 50 人：10/10 可发布，1 optimal、9 time_limit；100 人：10/10 可发布，均 time_limit。两组工时罚分全部为 0。
- 200 人：7/10 可发布且均 time_limit；search seed 4、7、9 为 unknown。三次失败同样冻结，不能从质量分布里消失，也不能记成零罚分。
- 200 人成功七份的工时罚分最小/中位/最大为 **53,682 / 73,966 / 141,584 分钟**；次数层工时下界已证为 **21,321**，差距 **32,361 / 52,645 / 120,263**。high 为 **54,342 / 74,686 / 142,424**，距已证明的 high 下界 **21,381** 差 **32,961 / 53,305 / 121,043**。
- 夜班实际极差中位数 7、周末极差中位数 7；normal 加权目标中位数 202。只统计成功七份，不能冒充全部十次的质量表现。
- 200 人建模时间 1.922–7.516 秒，不是旧版几百秒统计开销重现。三次 unknown 的引擎总耗时 34.594–34.812 秒，不能描述成“搜索完整 60 秒仍无解”；实际预算分配与调用状态见原始 telemetry。成功结果 engine 总耗时最高 63.453 秒，60 秒不是硬进程终止保证。
- 七份次数模型均证明工时下界；200 人 seed 2/3/4 的 high 未证明最优，分别保留 [20,452,21,431]、[11,859,12,215]、[17,665,17,725] 的 bound/最好值范围。
- 54 次质量调用中，49 次有可比较的返回解目标：46 一致、3 报告偏高（3/49≈6.12%），0 报告偏低；5 次 UNKNOWN 无可比较目标。偏高全在 200 人 high 层：种子 2 差 8,531（graph_cst_lns）、种子 3 差 5,280（rnd_var_lns）、种子 5 差 7,866（graph_cst_lns）。该层有返回解的 5 次中 3 次偏高。完整 solution_info 在附表，按首项归类不是对子求解器因果归责。
- 独立班表校验通过；返回解重算目标与 solver measures/checker 一致。上面的 response 偏差没有被用来覆盖实际质量。旧批差 619 缺少这些观测，仍不能倒推成同一原因。

### 6.2 解释边界及偏离任务书

1. 输入本身使工时罚分至少为 21,321，不可能要求归零；除此之外的松弛 gap 包含被松弛掉的按天约束与搜索未优化部分，**不能全部归为可消除的搜索损失**。本轮不证明 OR-Tools 缺陷，不决定分解方案或生产策略。
2. 所有 200 人取舍表均有预算截止后的 not_run；50/100 人完整表各为 63 OPTIMAL、1 INFEASIBLE、6 implied_infeasible。未证优格只报告界，未运行不补零；次数层可行不保证完整班表可行。
3. **C 总墙钟 3,606.035 秒，超过任务书 3,600 秒约 6.035 秒。** 参数始终为单输入 600/单调用 60/总控 3600，没有增加限时。实现截止后仍逐格 publish 未运行状态、计算摘要及写盘，调用方还做验证和哈希；计时包含这些尾部操作。缺少完整尾部时间轨迹，不能精确归因每一秒，也不能据 validator 通过就称硬墙钟达标。AC-20 的严格预算口径保留待审核，不改容差、不篡改结果、不追加补跑。
4. 发生一次执行会话中断，原始批次永久保留；第二批独立注册后重做全部序列，增加了总执行工作量，但没有扩大单批控制。原任务书指定目录保留第一批，第二批使用新目录。第二批注册是运行前的文档变更，实验仍绑定已提交实现；实验期间没有人工修改仓库。
5. 本机不是专用隔离性能环境，未控制其他项目/系统负载，不能将本轮与历史批次的数值变化当作策略因果效果。未并行启动本项目测试或其他求解。

### 6.3 实际运行命令与交付验证

```powershell
# 第一批：上述 uv run ... run，目录为 s18-step1-measurement-20261013
uv run --project engine python tools/bench/s18_measurement.py validate --out-dir docs/results/s18-step1-measurement-20261013
# 返回 incomplete，已有文件有效；不是完整实验通过

# 第二批：由 Start-Process -WindowStyle Hidden 承载此同一已提交 CLI
engine/.venv/Scripts/python.exe -u tools/bench/s18_measurement.py run --source-commit e92615b4b97cf48f54109c5f14841ca9e2b927d6 --out-dir docs/results/s18-step1-measurement-20261014-batch2
# 最终输出 completion_status: complete；内部调用严格目录 validator 两次
```

第二批原始 stdout/stderr 在本机 `C:\Users\Coldplay\AppData\Local\Temp\nsched-step1-batch2-20261014.stdout.log` / `.stderr.log`（stderr 为空）。新冻结保护沿用已批准的公开 `validate_measurement_directory()` 和文件字节合同；针对已经产生的真实数据新增保护，不声称新的生产行为红绿修复。本次不改引擎或 bench 实现。完整结果提交门禁启动前冻结文档，不预写未执行的通过记录；最终提交和门禁摘要由受控脚本输出及交付消息确认。

冻结保护实际记录：`uv run --project engine pytest engine/tests/bench/test_s18_measurement_results.py -q` 首次 **1 failed、1 passed / 159.25s**；失败是新增测试把无前缀摘要与 manifest 的 `sha256:` 字符串直接比较，完整第二批公开目录验证测试已通过。仅修正测试摘要表示，原样逐字节比较未放宽；同文件的 `::test_interrupted_measurement_preserves_twenty_results_and_original_bytes -q` **1 passed / 1.05s**。Ruff check 通过；format check 提示一处排版后由 Ruff format 修正，完整门禁再次覆盖。没有修改任何原始 JSON，也没有为测试制造生产缺陷红灯。

验收对照：`test_interrupted_measurement_preserves_twenty_results_and_original_bytes` 保护第一批20份及原manifest/全部文件哈希；`test_complete_measurement_validates_all_results_without_hiding_failures_or_overrun` 经公开独立校验验证第二批全部45份载荷，保护30次顺序/3次失败、7份次数结果、工时和high中位数、3次目标偏差及墙钟偏差原始事实。后者是证据冻结测试，不是把超预算改成可接受性能阈值。

本批结果门禁使用 `tools/commit-checked.sh -F C:/Users/Coldplay/AppData/Local/Temp/nsched-step1-results-20261014-commit.txt`，日志保留在同目录 `nsched-step1-results-20261014-check.stdout.log` / `.stderr.log`；该处仅登记计划执行入口，是否通过以脚本实际成功提交为准。完整检查期间不再编辑任何仓库文件。

未完成：AC-20 严格墙钟偏差评审、200 人质量改善、原 5×5、S18 总体收尾及暂挂 UI/业务整改。所有实验进程已退出；未手动启动服务、未访问秘密或 5432、未推送。完整门禁使用项目临时数据库和既有清理流程。

## 2026-10-23 更正

按新任务书重新核对本机第二批原文件的 LastWriteTimeUtc，相邻最终写出间隔如下。起点是 m0-search-9.json 最终写出；之后每行以前一行文件的最终写出为起点。Git不保存mtime，这只是当前本机时间证据，间隔含输入之间准备/校验，不能当成精确逐输入运行轨迹。

| 输入 | 最终写出UTC（2026-10-14） | 间隔秒（约） | Claude任务书秒 | 差异秒（约） |
|---|---|---|---|---|
| 200/0 | 13:46:26.1411750 | 632.46 | 632.5 | -0.04 |
| 100/0 | 13:51:09.6528456 | 283.51 | 283.5 | +0.01 |
| 50/0 | 13:52:21.5157655 | 71.86 | 71.9 | -0.04 |
| 200/1 | 14:03:05.8184223 | 644.30 | 644.3 | +0.00 |
| 200/2 | 14:14:20.5510271 | 674.73 | 674.7 | +0.03 |
| 200/3 | 14:25:31.7122376 | 671.16 | 671.2 | -0.04 |
| 200/4 | 14:36:00.1293200 | 628.42 | 628.4 | +0.02 |

当前核对与Claude数字只存在0.1秒取整差异。五份200人输入均声明600秒，以上单输入间隔代理值均超出约28–75秒，因此原报告只强调总超6.035秒不足以呈现偏差。整段mtime差约3606.45秒，与manifest计时3606.035秒口径起止略不同。50/100人提前结束留出余量，掩盖了五份200人输入的较大单输入超限；不能由总计时接近上限反推每输入合规。

代码核对：s18_count_relaxation.py 截止后仍对每个剩余格调用publish，进行deepcopy和整份JSON重写；回调checkpoint又对整个已落盘目录重新哈希。之后仍有_self_consistency、独立validate、最终写盘和checkpoint。原始数据不足以精确拆分每项开销，不能把差值全归到某一项。格子级not_run没有逐输入截止证据的强制校验，只有整份输入not_run时有全局截止检查，这是校验缺口。

遍历设计来自Claude原任务书：从(9,6)按a/b降序，预算主要消耗在a≥6、次数层代价为0的格子，a≤5信息覆盖不足。下次次数层运行前必须先做T4.7d（批量收尾、增量哈希、逐输入分段计时、格子级截止证据及边界搜索）；本轮不实现或重跑。

结论：次数层下界及取舍表中已求解格子的证据仍有效，因为下界成立与否和耗时无关；原注册的单输入和总硬墙钟均未达到，不追认达标，不重跑。AC-20正文的独立建模/投影/状态/代价合同与实验控制分开记账；原文保留供审计。
