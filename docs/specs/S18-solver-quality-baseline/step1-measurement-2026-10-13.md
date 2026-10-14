# S18 第 1 步：目标记录与质量测量

执行日期：2026-10-14。设计/审核：Claude；实现/集成：Codex；三个编码子代理按用户指定使用 gpt-5.6-sol / medium。

依据：[修订 2 任务书](../../plans/2026-10-13-s18-step1-measurement.md)。本报告为实现阶段交回记录，仅记录已发生的事实。生产默认值未改变；200 人质量问题尚未解决。本轮不启动原 5×5，不推送。

## 1. 状态与验收对照

| 项目 | 验收 | 当前状态 |
|---|---|---|
| A：目标观测 v2 | AC-18 | 实现及聚焦兼容回归通过，完整门禁待运行 |
| B：缩放输入与供需审计 | AC-19 | 实现及最终集成回归通过；15 份正式产物尚未冻结 |
| C：独立次数松弛与投影交叉验证 | AC-20 | 模型/独立校验/投影及状态分支验收通过；正式结果未运行 |
| M2→M1→M0→C 正式实验 | AC-19、20 | 未运行，等待实现门禁与提交 |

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

本批按 executing-plans 的批次复核要求，停在 A/B/C 实现阶段，交回 Claude 复核后再开展正式实验。M2/M1/M0 的跨种子分布、距松弛下界差距、正式取舍表、CP-SAT 报告偏差频率及结果提交均未完成；实现验收不能替代这些结果。

本报告按仓库要求在每次完整门禁启动前冻结，不预填最终门禁数量。完整门禁与实现提交由 `tools/commit-checked.sh -F <仓库外消息文件>` 绑定；只有该脚本成功生成的本批实现提交，才是该版本完整门禁通过的凭据。首轮失败日志保留在本机 `C:\Users\Coldplay\AppData\Local\Temp\nsched-step1-20261014-check.log`；第二轮使用同目录 `nsched-step1-20261014-check-2.log`，不覆盖首轮。最终提交号及门禁摘要由本轮交付消息补充，不以早期聚焦测试冒充。

已有 results 冻结文件无改动。没有为本轮手动启动服务或数据库；测试与求解统一串行排队。F 盘与 DSH-Ubuntu 可访问；不接触 5432、不读取密钥目录、不推送。完整门禁会自行使用临时 PostgreSQL 实例及浏览器验收服务，按原工具清理。

下一批可执行入口（这里只提供命令，**本批没有运行**）：

```powershell
$env:PATH = "$env:APPDATA\Python\Python311\Scripts;$env:PATH"
$measurementSource = git rev-parse HEAD
uv run --project engine python tools/bench/s18_measurement.py run --source-commit $measurementSource --out-dir docs/results/s18-step1-measurement-20261013
uv run --project engine python tools/bench/s18_measurement.py validate --out-dir docs/results/s18-step1-measurement-20261013
```

运行前确认 Claude 已复核、HEAD 是约定实现提交、工作区干净、输出目录不存在；之后停止其他 CPU 密集任务和仓库编辑。发生中断不得清空目录重跑，保留 incomplete，另行注册新批次。
