# S18 — 任务清单

## 2026-10-24 本地整合

- [x] T9.1 用户批准后从 `51adb2e` 快进至 `b9f5fef`，六个提交不重写，生产路径无差异，原冻结结果保持字节绑定（AC-01、15、26、29；[整合记录](integration-2026-10-24.md)）。
- [x] T9.2 收录 Claude 三份交回/后续任务文档，补充当前状态及后续排期，不追认旧失败为误报或通过；本记录仅通过完整门禁成功的 `commit-checked.sh` 提交入库，不以前序门禁替代（AC-15；同上）。

## 2026-10-24 交接复核修补

- [x] T8.1 目录实际项/登记/必需产物闭合，含完整和 incomplete 前缀（AC-26、29；8 个篡改先失败后通过，真实 incomplete 前缀保护通过）。
- [x] T8.2 次数计划及下界的全部参数绑定预注册（AC-26、27；7 失败/2 通过 → 9 通过，含既有 workers 拒绝保护）。
- [x] T8.3 E3 成功/失败 trial 绑定实现提交，旧冻结结果重新校验（AC-26；来源 2 失败→2 通过，含原冻结 UNKNOWN；相关完整聚焦 69 passed / 225.51s）。
- [x] T8.4 44 个旧 JSON 的 Git 字节保真及新检出保护，独立提交（AC-01、15；真实 Git filter/隔离索引检出 2 失败→2 通过，含原冻结校验聚焦 5 passed / 23.87s；完整门禁以本记录所在受控成功提交为凭据）。

本轮按[修补计划](../../plans/2026-10-24-s18-evidence-review-fixes.md)串行执行。
历史 T6.1 的非严格 TDD 记录保留，不因本轮补测而追认。

每项实现先写会失败的测试并观察红灯，再写最小实现；完成后勾选并标注验收标准。200 人矩阵为非 CI 流程，不能用单次最好结果代替分布。

**2026-10-24：范围调整后阶段结题。** 本次只完成阶段 5 的证据收口；T4.1–T4.5 和 T4.7d 的未勾选状态保留，表示原要求未全部完成而非相关实验从未执行。剩余部分暂不继续，详见[逐项 AC 与重启条件](closure-2026-10-24.md)。

## 阶段 1：输入身份与供需下界

- [x] T1.1 固化原 200 人压力 payload、数据 seed、fingerprint 和生成元数据（AC-01、AC-02；`test_pressure_input_is_deterministic_and_identified_by_data_seed`、`test_frozen_pressure_input_matches_the_generator_exactly`）
- [x] T1.2 seed 0 供需算术失败测试 → 按 T09 人员范围与安全去重的独立审计器复现 `21,321` 分钟（AC-03；`test_seed_zero_supply_audit_reproduces_the_workload_lower_bound`）
- [x] T1.3 重叠总覆盖/资质子集、班次集合、固定班次、长期缺勤、中途入职和有效容差边界失败测试 → 审计器实现；不支持结构返回原因（AC-04；`engine/tests/bench/test_s18_supply_audit.py`）

## 阶段 2：合法 witness 与 CI 基线

- [x] T2.1 设计平衡合成输入和构造 witness，先写 fingerprint/规则集绑定与独立校验失败测试（AC-05；`test_constructed_witness_is_bound_to_the_balanced_input`、`test_witness_rejects_wrong_ruleset_version_and_cross_input_borrowing`）
- [x] T2.2 固化同一班表的完整 witness 质量向量及 solver/checker soft 一致性；拒绝跨输入借用或多 witness 拼接（AC-05、AC-13；`test_witness_rejects_hard_violations_and_spliced_quality`、`test_fully_fixed_witness_has_identical_solver_and_checker_soft_measures`）
- [x] T2.3 缩小为中等规模同结构 CI 案例，建立质量防退化门槛（AC-14；`test_medium_pressure_case_cannot_regress_past_its_verified_witness_upper_bound`）

## 阶段 3：可观测求解生命周期

- [x] T3.1 结果 schema 区分 data/search seed、输入身份、原始模型阶段/boolean/integer/模板增量、主求解/诊断耗时及历史字段版本（AC-01、AC-08；`test_stats_v3_names_search_seed_and_keeps_v2_aliases`、`test_run_bundle_separates_input_identity_from_search_options`、`test_trace_reports_reconcilable_template_model_deltas`）
- [x] T3.2 首个可行、阶段快照、最终班表保存与独立重算；状态/outcome/source、沿用 roster 和每层词典序上界严格绑定（AC-06、AC-07；`test_trace_captures_callback_first_solution_tier_ends_and_final_roster`、`test_validator_recomputes_snapshot_and_stage_quality`、`test_validator_checks_fixed_lexicographic_bounds_at_every_tier`）
- [x] T3.3 逐人工时、实际公平极差、下界差距和 soft 一致性报告，并固化提交绑定的 30 人观测产物（AC-09、AC-13；`test_workload_report_expands_every_staff_penalty_from_the_roster`、`test_fairness_report_distinguishes_actual_spread_from_penalty`、`test_frozen_ci_observability_artifact_is_bound_and_meets_quality_gate`）

## 阶段 4：受控实验

- [x] T4.0b 新筛选前结果可信性补修：非发布状态/控制/telemetry、来源提交、跨arm一致性、T13差分、重复唯一性、原始response目标、hint准备成本（AC-01、07、11、13、15；2026-10-13质量恢复计划；真实公开入口逐项先红后绿，bench+solve170通过；完整门禁以包含本记录的成功受控提交为凭证，未等同实验完成）

- [x] T4.0c 在实现提交 `6c30817` 上完成30人8-arm机制及200人8×3重新筛选，冻结全部成功/失败、哈希清单、原始目标与独立质量；新增两项冻结保护测试通过（AC-01、07、08、09、13、15；[重新筛选报告](rescreen-2026-10-13.md)；15个time_limit、9个unknown，无策略晋级，不等同多seed验收）。

- [x] T4.0d 修复Git换行转换对冻结字节哈希的破坏：保留本批原始字节，新产物显式LF；公开writer与Git filter先2失败再2通过，相关19项通过，精确目录索引已恢复原始字节；补修的完整门禁和最终Git blob以受控提交核对为凭证（AC-01、15；不改评分和原始来源，见重新筛选报告§7）。

2026-10-13当前状态：下列T4.1–T4.4的单seed三次筛选部分已执行；预算/high-first、assignment/none提示都有真实搜索结果，T13三组保留unknown，partial-objective仅诊断。200人认证witness仍unavailable。T4.5的24次筛选部分完成，5×5未执行；父任务继续保留未完成。用户已批准[完整解hint计划](../../plans/2026-10-13-s18-full-solution-hint.md)，本轮新增以下独立验收项。

- [x] T4.6a 完整向量提示、实际变量数和摘要沿用链，真实求解TDD及UNKNOWN保护；默认值不变（AC-11、17；`test_full_solution_hint.py`真实入口与严格bundle，相关159 passed/59.88s）。
- [x] T4.6b 新版本成功/失败证据校验、旧格式兼容、六次严格单因素注册，受控实现提交`5de78aa`；含常量层变量稳定真实红绿回归（AC-01、07、13、15、17；完整engine483/API434/Web6+134/harness8通过）。
- [x] T4.6c 同提交30人两臂、200人各三次，完整冻结/严格复算/原门槛结论（AC-17；[报告](full-hint-2026-10-13.md)，6/6可发布，加权目标入选但公平退化；冻结保护2项通过，结果受控提交以本记录所在成功提交为凭证；不等同5×5）。

2026-10-12 运行记录：30 人 8 个机制 arm 已全部通过；旧提交上的 200 人 8 个 arm × 3 次已完整串行执行并冻结，24 次均因建模时间 `231.08–541.31` 秒先耗尽预算。阶段 4A 已把冻结 baseline 建模降至 `1.703` 秒并取得正 solver 预算，但旧筛选不能冒充新实现的策略结果；5×5 继续等待新提交三次单变量筛选，不得覆盖旧结果。

- [x] T4.0 优化 trace 建模统计：逐规则只统计新增 proto 项，开启/关闭 trace 的最终 proto 相同；质量层 objective/上界使用返回解的精确整数 measures；冻结 200 人 baseline 建模 `1.703` 秒、feasibility 预算 `28.625` 秒，严格 validator 通过（AC-08、AC-16；`test_trace_model_stats_scan_full_proto_only_once`、`test_trace_model_stats_match_full_proto_without_changing_model`、`test_tier_objective_uses_returned_solution_when_response_metadata_disagrees`、`test_frozen_200_person_build_recovery_has_positive_solver_budget`）

- [ ] T4.1 当前预算与 high 优先预算对照，保持总时限不变（AC-10；计划测试 `test_budget_strategies_preserve_total_wall_clock_and_prioritize_high`）
- [ ] T4.2 无 hint / 当前 assignment / 同输入认证 witness 对照，200 人无 witness 时明确 unavailable（AC-11；计划测试 `test_hint_modes_apply_only_the_declared_source_without_fixing_cells`）
- [ ] T4.3 无 T13 / 月度 / rolling / 组合的声明变体：分别固化 fingerprint、规则集、witness 可用性、模型与质量（AC-12；计划测试 `test_t13_variants_change_only_the_declared_rules_and_identity`）
- [ ] T4.4 workload-only、fairness-only 只调整 soft 优化参与范围，保留全部硬规则并按完整规则重新评分；六类状态不混淆（AC-09、AC-13；计划测试 `test_partial_objective_keeps_full_independent_scoring`）
- [ ] T4.5 每个 200 人单变量 arm 固定三次，再只对基线和至多两个预注册门槛入选策略执行 data seed 0–4 × search seed 0–4 非 CI 分布（AC-10、AC-15；计划测试 `test_matrix_selection_uses_all_repeats_and_never_single_best_run`）

## 阶段 5：收尾

### 2026-10-14 第 1 步测量（修订 2）

- [x] T4.7a 目标观测 v2、成功和失败校验、真实入口红绿回归及旧格式兼容（AC-18；A 相关 145 项阶段回归通过，最终联调 182 项通过；旧冻结保护由受控完整门禁覆盖，见本批实现提交及[报告](step1-measurement-2026-10-13.md)）。
- [x] T4.7b 50/100 人输入扩展与原 200 人身份兼容、15 份独立供需审计（AC-19；实现 e92615b，正式第二批30次观测及15份审计冻结且严格目录校验通过，见测量报告）。
  - [x] T4.7b-实现 缩放入口、15 份审计构建/独立重算及拒绝覆盖写入、批次注册与严格目录验证（AC-19；最终联调包含 scaled 全文件，182 passed / 71.85s）。
  - [x] T4.7b-结果 实现提交之后冻结正式供需审计，运行 M2→M1→M0 并汇总分布（AC-19；第一批中断原样保留，第二批30次含3次unknown全部冻结，完整附表已交付）。
- [x] T4.7c 次数层松弛、独立计数验证、随机投影/评分交叉验证、取舍表与完整实验报告（AC-20正文独立建模/投影/状态/代价合同已满足；预注册单输入与总硬墙钟未达，见测量报告2026-10-23更正，不追认实验控制达标）。
  - [x] T4.7c-实现 独立模型/validator、全部 partial 快照、状态/代价分支、原始 bound、受控截止与随机/真实快照投影证明（AC-20；模型文件 10 项、投影文件 5 项，最终联调 182 项通过）。
  - [x] T4.7c-结果 运行七份输入，冻结次数下界/取舍表及完整结果报告，交 Claude 审查（AC-20数据交付部分；第二批全部采集并经独立validator，未证优与not_run保留；严格墙钟偏差见下一项）。
  - [x] T4.7c-预算评审 偏差已确认，单输入及总硬墙钟未达到；mtime核对的五份200人间隔约628–675秒，数据作为下界证据保留，见2026-10-23更正（AC-15、20；不重跑、不追认）。
- [ ] T4.7d 下次运行次数层前的前置修复：搜索截止后不启动新子求解；截止后剩余格一次性登记并落盘一次；checkpoint只哈希变化文件；记录逐输入开始/截止/最后一次子求解结束/收尾结束；格子级not_run带截止证据；取舍表改为边界搜索。本轮不实现（AC-15、20）。

预注册（实验前随实现提交冻结）：M2=50 人/data seed 0/30 秒，M1=100 人/data seed 0/60 秒，M0=原 200 人/data seed 0/60 秒；均 current_assignment、8 workers、search seed 0–9 各一次、capture_trace=True、diagnose=False、原权重/硬规则/预算策略不变，串行 M2→M1→M0。这是开启 trace 的生产默认策略观测，不等于 trace 关闭的生产性能验收。成功/失败均保留，不选择性重跑。

C 顺序：200/0→100/0→50/0→200/1→200/2→200/3→200/4（规模/data seed）。每次子求解最多 60 秒、8 workers、search seed 0；单输入最多 10 分钟、C 总计最多 60 分钟，临近总截止时子调用只能使用剩余预算。每输入 lb_hours→lb_high→a=9..0、b=6..0 降序取舍表，已证不可行仅向更严格格推断；达到截止剩余记 not_run，中断保留 incomplete，不重跑。M 求解预算合计约 25 分钟，C 最多 60 分钟，检查和整理另计。原 5×5 不在本轮范围。

结果使用新目录 docs/results/s18-step1-measurement-20261013/（保留任务书命名），UTF-8/LF；已有 results 文件一字节不改。报告如实记录源提交、全部状态、实际命令、红绿证据、未完成项与风险，由 Claude 审核后再决定优化方向。

2026-10-14执行补充：上述原目录发生会话中断，20份结果保持incomplete；另行运行前注册`docs/plans/2026-10-14-s18-measurement-batch2.md`，完整第二批在`docs/results/s18-step1-measurement-20261014-batch2/`，来源仍e92615b、参数不变。第二批完整目录校验通过不等于严格墙钟达标，详见报告§6。生产策略及5×5不变。

- [x] T4.0a 修复Windows低精度阶段计时造成的严格validator间歇失败（AC-07、AC-08；公开solve计时包含性先红后绿、相关48项及完整engine289通过；不放宽容差、不改变预算，见report的2026-10-13补修）。

- [x] T5.1 范围调整后结题：汇总四类证据、AC-01 至 AC-22 的逐项处置和重启门槛（AC-15；closure-2026-10-24.md；保留未执行矩阵与未验收缺口）。
- [x] T5.2 范围调整后结题：更新 spec/plan、PRD 口径、设计、索引、交接和结题报告；完整检查以包含本记录的受控成功提交及门禁日志为凭据，不预填新通过数字（AC-01 至 AC-22 见结题报告）。
- [x] T5.3 范围调整后结题：仅由 `tools/commit-checked.sh` 在完整门禁通过后将本记录提交；最终 Git/进程复核随交付报告，不推送。该项不表示历史未完成实验已完成。

### 2026-10-23 可行性预算（运行前预注册）

- [x] T4.8a D/E：可行性单次remaining模式、同读数stats、无目标不变量及真实UNKNOWN/近截止回归；默认tier_share、质量层公式不变（AC-21、22；solve+bench集成156通过，红绿见本轮报告，完整门禁以受控实现提交为凭据）。
- [x] T4.8b 新trial/run/失败证据强绑模式，旧格式只读tier_share兼容；API stats往返，文案流向核对（AC-21、22；篡改测试、API单项7.19s通过；旧冻结保护由完整门禁覆盖）。
- [x] T4.8c G：重新核对mtime，追加次数层单输入/总墙钟、not_run证据和遍历设计缺口更正，登记T4.7d（AC-15、20；与Claude数字仅0.1秒取整差异）。
- [x] T4.8d 实现提交d7058ae后F0→F1→F2串行，冻结30份及完整分布，公开目录校验及G1–G5逐项判定（AC-21；G1/2/3/5通过、G4失败，见本轮报告）。
- [x] T4.8e 条件已判定：G4失败，100人seed1/2/3工时77/759/1517，生产默认明确保留tier_share，不执行切换提交，不重跑或改门槛（AC-21；不是remaining默认已切换）。

F预注册：F0为原200人data seed 0，每search seed 0–9各tier_share(A)/remaining(B)一次；偶数seed A,B，奇数seed B,A。60秒、8workers、current_assignment、current预算、trace=True、diagnose=False，原规则/权重/输入不变。接着F1=50人30秒remaining seed0–4，F2=100人60秒remaining seed0–4，其他控制同上。新目录docs/results/s18-feasibility-budget-<实际日期>/，首次求解前manifest落盘，强绑实现提交与SHA256。中断保留incomplete，停下报告，不自动重跑。

门槛：G1所有班表独立硬违规0、soft一致、目录校验通过；G2 F0 remaining unknown+error不增且可发布数不降；G3没有同seed A可发布而B不可发布；G4 F1/F2共10/10可发布且工时0；G5 remaining每次budget_s精确等于feasibility_remaining_before_s。质量差异不作门槛，不宣称质量改善。每阶段提交均走commit-checked.sh，不推送，不启动5×5或分步求解。

### 2026-10-24 判定性小实验（重启条件"用户另行授权"，运行前预注册）

依据[判定性小实验任务书](../../plans/2026-10-24-s18-decisive-spike.md)修订 1。执行方为 Claude，在仓库外独立工作区实施；跑测试前确认没有其他本项目测试或门禁在运行，正式实验和门禁等用户确认空档。

- [x] T6.1 E1 平衡变体、`effective_fte` 手算例子、篡改拒绝（AC-23；`test_s18_spike_inputs.py` 8 项。测试与实现在等待 Codex 门禁期间一起写成，红灯通过暂时移走实现文件观察到：3 个测试文件收集失败；放回后通过）。
- [x] T6.2 次数上限参数、第一阶段计划及其独立校验、第二阶段变体、工时与上班天数的前提、30 人 witness 往返（AC-24、25；`test_s18_two_phase.py` 7 项。上限参数单独红灯：`TypeError: unexpected keyword argument 'work_day_caps'`）。
- [x] T6.3 注册、30 人协议端到端真实运行与复核、5 类重哈希篡改拒绝、目录重启拒绝（AC-26；`test_s18_spike.py` 7 项）。
- [x] T6.4 实现提交之后，在用户确认的空档内串行运行精简版 E1→E2→E3，冻结结果、写报告、补冻结保护，并走受控结果提交（AC-23 至 AC-26；绑定 `ce6772f`，`docs/results/s18-spike-2026-10-24/`，[报告](spike-2026-10-24.md)，`test_s18_spike_results.py`。E2 时间受限信号成立、平台期与"缺口是主要难点"信号不成立；E3 8 次全部 UNKNOWN，记为不确定）。

预注册（精简版）：P=冻结 200 人 data seed 0，B=平衡变体。E2：先按 search seed 0–2，再按输入 P、B，再按时限 60/300 秒，最后加 P seed 0 的 1200 秒，共 13 次。E3：第一阶段对 B、P 各做 3 次次数调用（不带上限的 hours、high，带上限的 high；每次 60 秒、8 workers、seed 0）；第二阶段 L-a 为 seed 0–2 × P、B，L-b 为 seed 0 × P、B，每次 120 秒，共 8 次。全部为 current_assignment、tier_share、current 预算、8 workers、trace 开启、diagnose 关闭。结果目录 `docs/results/s18-spike-<实际运行日期>/`。解读口径见任务书第 3 节和 4.4 节，只作诊断信号。

### 2026-10-24 200 人联合排班后台档：正式验证（第 2 步，运行前预注册）

依据[后台档任务书](../../plans/2026-10-24-s18-large-team-tier.md)。执行方为 Claude，在仓库外工作区实施；正式运行和门禁等用户确认空档。

- [x] T7.1 注册协议、独立评分、下界、Q1–Q5 判定、30 人协议端到端真实运行与复核、5 类重哈希篡改拒绝、目录重启拒绝（AC-27 至 AC-29；`test_s18_large_team.py` 23 项。红灯：模块缺失时收集失败 `ModuleNotFoundError: No module named 's18_large_team'`；加入实现后通过）。
- [x] T7.3（第 3 步）生产预算：101 人及以上改为 300 秒后台作业，已在 S07 AC-22 实现并提交（`01d5d2d`，见 S07 tasks T7.1–T7.3）；200 人 API 端到端专项验收（S07 T7.4）于 2026-10-25 单独运行并通过：从建作业到结果可查 186.0 秒（门槛 330 秒），可发布、硬违规 0，high 阶段在时限内未证明最优（目标 60、下界 0），见 [S07 报告](../S07-solve-jobs/report.md)。
  - 2026-10-27 在 `3626708` 补齐最终代码完整检查并同步 spec 第三步状态；名义预算与硬截止的区别已更正，参见 [S07 T7.5](../S07-solve-jobs/tasks.md)及[收口记录](../../stage-reports/2026-10-27-budget-closeout.md)。不重跑已冻结实验或 200 人专项，不改变原 S18 未完成项。
- [x] T7.2 实现提交之后，在用户确认的空档内串行运行正式验证，冻结结果、写报告、补冻结保护，并走受控结果提交（AC-27 至 AC-29；绑定 `7b1dc65`，`docs/results/s18-large-team-2026-10-24/`，[报告](large-team-2026-10-24.md)，`test_s18_large_team_results.py`。Q1–Q5 全部通过：主验证集 15 次工时 gap 与 high gap 均为 0；缺人对照 3 次可发布）。

预注册：主验证集 B1–B5（平衡变体，data seed 1–5）× search seed 0–2，共 15 次；缺人对照 P1–P3（data seed 1–3）× search seed 0，共 3 次。先对 B1–B5 各算一次无上限 high 次数下界（60 秒、8 workers、seed 0），再按 B1→B5、每个输入 seed 0→2，最后 P1→P3 依次求解。每次 300 秒，current_assignment、tier_share、current 预算、8 workers、trace 开启、diagnose 关闭。门槛：Q1 18 次可发布、硬违规 0、无 UNKNOWN/error；Q2 工时 gap 每次 ≤ 2,880、中位数 ≤ 960；Q3 high gap 每次 ≤ 600、中位数 ≤ 240；Q4 大夜极差 ≤ 3、周末极差 ≤ 2；Q5 引擎用时 ≤ 310 秒、首个合规解 ≤ 60 秒。data seed 0 只引用小实验已冻结结果作对照。结果目录 `docs/results/s18-large-team-<实际运行日期>/`。
