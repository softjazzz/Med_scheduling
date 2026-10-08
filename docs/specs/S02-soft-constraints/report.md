# S02 约束扩展与质量优化 — 完成报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-08 |
| 结论 | **S02 完成**：20 条验收标准都有对应测试或基准测试证据；其中 AC-15 的门槛经过一次有记录的修改（见第 4 节） |
| 需求来源 | 桌面调研与小红书反馈（PRD Q10），产品决策 S02-Q1–Q4 均标注为"假设（来源）" |

## 1. 交付物

| 交付物 | 位置 |
|---|---|
| 输入模型：基线、历史（末尾班次、台账）、T08–T12 参数、所有优先级 | `engine/src/nsched_engine/problem/`、`templates/params.py` |
| 校验器：违反量、`evaluate()`、T08–T12、扩展日期轴 | `check/checker.py`、`index.py` |
| 编译：硬软统一（精确松弛变量）、T08–T12、历史 | `compile/model_builder.py` |
| 分层优化、状态、质量报告、`diff()` | `solve.py` |
| 诊断：缓存判定器、逐步加入法、多组冲突 | `diagnose.py` |
| 规则卡 R4、R7、R8、R9、R10、R12、R1S | `engine/tests/cards/fixtures/` |
| 合成数据的软规则组合、基准测试 | `tools/synth/ward.py`、`tools/bench/bench.py`、`docs/results/s02-benchmark*.json` |

## 2. 验收标准对照

| AC | 内容 | 证据 |
|---|---|---|
| AC-01 | 所有模板支持非 `hard` 优先级（T12 只能是非 `hard`） | `tests/problem/test_s02_models.py`；`tests/solve/test_soft.py`（软 T02、T03、T04、T05、T06、T07、T08） |
| AC-02 | 分层优化，高层不被低层收益置换 | `test_soft.py::test_higher_tier_is_never_traded_for_lower_tier_gains` |
| AC-03 | 状态如实区分 | `test_overall_status_mapping`、`test_no_soft_rules_means_feasible_without_stages`；基准测试全部如实报告 `time_limit` |
| AC-04 | 每层目标值与下界、每条规则的违反量与位置 | `SolveResult.stages / measures / breaches`；`test_soft_coverage_minimises_shortfall_instead_of_failing` |
| AC-05 | 求解器违反量 = 校验器违反量 | 每个软规则求解测试都断言；性质 3（250 个随机样例）；性质 4：锁定班表后最大化违反量也不变 |
| AC-06 | T08 三种模式，硬软都支持 | `test_check_s02.py::test_pairing_apart_together_mentor`；`test_soft.py::test_pairing_modes[hard/high]`；规则卡 R4、R9 |
| AC-07 | T09 工时与按比例折减 | `test_workload_deviation_beyond_tolerance_with_proration`、`test_workload_targets_are_met_within_tolerance` |
| AC-08 | T10 公平与台账 | `test_fairness_spread_with_ledger_and_exclusions`、`test_fairness_with_ledger_balances_running_totals`；规则卡 R8、R10 |
| AC-09 | T11 意愿 | `test_preferences_prefer_and_avoid`、`test_preferences_are_honoured_when_possible` |
| AC-10 | T12 稳定 | `test_stability_counts_cells_and_people`；`test_repair_finds_the_known_minimum_change` |
| AC-11 | 历史末尾班次参与 T05、T06、T07 | `test_history_tail_participates_in_transitions_and_runs`、`test_missing_history_counts_as_nothing_and_exempts_runs`、`test_history_constrains_the_first_days`；规则卡 R7；随机交叉验证 |
| AC-12 | 台账 | 同 AC-08 |
| AC-13 | 重排的已知最优案例 | `test_repair_finds_the_known_minimum_change`（2 格、2 人，违反量 8，证明最优） |
| AC-14 | `diff()` | `test_diff_lists_every_change` |
| AC-15 | 100 人诊断在 PRD F3 的 60 秒内 | `tests/perf/test_diagnose_perf.py`；实测约 15 秒（覆盖过高）、约 18 秒（休息过多） |
| AC-16 | 最多 3 组互不相交的冲突 | `test_multiple_disjoint_conflicts_are_reported` |
| AC-17 | 软规则不参与诊断 | `test_soft_rules_never_appear_in_conflicts` |
| AC-18 | 规则卡 R4、R7、R8、R9、R10、R12 | `tests/cards/test_cards.py` |
| AC-19 | R1 加入"尽量满足"后公平改善 | `test_soft_r1_improves_night_fairness`：夜班差距从 3 降到 0，所有软规则违反量为 0，两层都证明最优 |
| AC-20 | 50 人 ≤ 30 秒，100 人 ≤ 60 秒 | `docs/results/s02-benchmark.json`：50 人 20–21 秒，100 人 42–47 秒 |

## 3. 验证证据

- **完整检查**：ruff、格式、pyright 0 错误；pytest 147 个测试全部通过（约 75 秒）。
- **测试先行**：各阶段都先观察到测试失败（模块不存在或断言失败），再写实现。
- **交叉验证**：S02 新增 3 条随机性质，各 250 个样例。随机问题包含软规则、T08–T11、历史末尾班次、台账和基线。

**变异检查：**

| 改动 | 结果 |
|---|---|
| 编译时忽略历史与本周期相邻的日对 | 被抓到 |
| 软约束松弛变量改为不精确的 `≥` | **性质 1–3 抓不到**（优化会把松弛变量压到最小，掩盖了问题）。为此新增性质 4："锁定班表后最大化违反量必须不变"，之后能抓到 |

**基准测试**（31 天，规则组合 R1 + R5 + R6 + 软规则组合，8 线程）：

| 规模 | 时间预算 | 耗时 | 状态 | 夜班差距 / 周末差距 / 工时超出（分钟） |
|---|---|---|---|---|
| 50 人（2 个种子） | 30 秒 | 20–21 秒 | 到时限 | 1 / 0 / 0 |
| 100 人（2 个种子） | 60 秒 | 42–47 秒 | 到时限 | 1–3 / 0–1 / 0 |
| 200 人（1 个种子，只记录） | 120 秒 | 111 秒 | 到时限 | 5 / 4 / 25316 |

## 4. 与计划的偏差和规格修改（均已回写文档）

1. **T07 违反量定义**：过短段改为每段计 1，只在中断日位于本周期内时计入；超长段计"包含本周期日期的窗口数"。原定义无法精确编码。
2. **AC-15 门槛**：初稿的 15 秒没有依据。中途曾改为 25 秒，但它和实测值几乎重合，测试时过时不过——这等于照着测量值挑门槛，已撤销。最终以 PRD F3 的 60 秒为准，实测值如实记录。
3. **诊断方法**：分块删除改为逐步加入法（实测快约 40%）；并行试探各规则必要性的方案被证伪后撤回。
4. **同一层内的单位换算**：基准测试暴露了工时（分钟）压倒公平（次数）的问题。约束模型 4.2 新增换算规则，合成数据里公平类规则的权重设为 60。
5. **流程问题**：有一次提交说明声称检查通过，实际 pyright 报了错（提交 `741e1f1`）。随后用 `9c97c48` 修复，并加了 `tools/commit-checked.sh`，检查不通过就拒绝提交。之后它确实拦下过两次不合格的提交。

## 5. 风险与未完成项

| 项 | 说明 | 建议 |
|---|---|---|
| 200 人规模的质量 | 120 秒内工时偏差很大，公平差距 4–5 | 对大规模问题考虑大邻域搜索（LNS）或分解求解；或者给更长的时间预算 |
| 高层下界弱 | 公平、工时类目标的下界通常为 0，难以证明最优，状态多为 `time_limit` | 界面上展示"当前值 / 下界"，让质量差距可见；可研究更强的下界 |
| 权重需要人工换算单位 | 配置人员和 AI 生成的规则都可能忽略这一点 | S05 / S06 的配置校验加单位提示；考虑按小时计量 T09 |
| 产品假设未经验证 | S02-Q1–Q4 都是按调研推定的 | 有机会访谈时优先验证 |
| 诊断仍需 15–20 秒 | 100 人规模 | 产品层先展示即时的静态缺口分析，冲突分析随后返回 |

## 6. 环境清理

本切片没有启动容器、服务或监听端口；实验脚本只写过临时目录。
