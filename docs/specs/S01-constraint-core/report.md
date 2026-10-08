# S01 约束核心 — 完成报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-08 |
| 结论 | **S01 完成**：29 条验收标准全部有对应测试并通过；满足项目原则第 5 节"完成的定义"中适用的各项（本切片不涉及界面和 AI，第 3、4 项不适用） |
| 提交 | `0c39b13`（仓库初始化）至本报告所在提交，共 8 个提交 |

## 1. 交付物

| 交付物 | 位置 |
|---|---|
| 规则引擎 `nsched_engine` | `engine/src/nsched_engine/`：`problem/`（模型、两阶段校验、指纹）、`selectors.py`、`index.py`、`templates/params.py`、`check/`（独立校验器）、`compile/`（CP-SAT 编译）、`solve.py`、`diagnose.py` |
| 测试（93 个） | `engine/tests/`：单元、基于性质的交叉验证、规则卡、性能 |
| 规则卡夹具 | `engine/tests/cards/fixtures/R1、R2、R3、R5、R6、R11.yaml` |
| 合成数据生成器 | `tools/synth/ward.py` |
| 基准测试 | `tools/bench/bench.py`，结果 `docs/results/s01-benchmark.json` |
| 一键检查 | `tools/check.ps1`（ruff、格式、pyright、pytest） |

## 2. 验收标准对照

| AC | 内容 | 测试 |
|---|---|---|
| AC-01 | 结构与语义错误分两阶段一次性返回 | `tests/problem/test_models.py::test_structural_errors_are_all_reported_at_once`；`tests/problem/test_validate.py`（10 个测试，含 `test_semantic_errors_are_all_reported_at_once`） |
| AC-02 | 空选择报错，可用 `allow_empty` 放行 | `test_validate.py::test_empty_selection_is_rejected_unless_allowed` |
| AC-03 | 不接受姓名字段 | `test_models.py::test_staff_rejects_personal_name_fields`、`test_staff_model_has_no_name_like_fields` |
| AC-04 | 指纹稳定 | `tests/problem/test_fingerprint.py`（4 个） |
| AC-05 | T01 | `tests/check/test_check_structure.py::test_missing_and_unknown_cells_violate_daily_state`；`tests/solve/test_solve.py::test_feasible_roster_is_complete_and_valid` |
| AC-06 | T02（含按院区计数） | `test_check_templates.py::test_coverage_*`；规则卡 R5、R11 |
| AC-07 | T03 deny / only | `test_check_templates.py::test_eligibility_deny_and_only`；规则卡 R5、R11 |
| AC-08 | T04、在册窗口、长期不可用 | `test_check_templates.py::test_leave_range_partially_outside_horizon`；`test_check_structure.py::test_work_outside_employment_or_during_long_absence`；`test_solve.py::test_employment_window_and_long_absence_are_always_enforced`；规则卡 R6 |
| AC-09 | T05 禁止衔接 | `test_check_templates.py::test_forbid_transition`；规则卡 R1、R11 |
| AC-10 | T05 最小休息（按实际时间） | `test_min_rest_hours_uses_actual_times`、`test_min_rest_with_cross_midnight_segments` |
| AC-11 | T05 序列（含末尾截断） | `test_sequence_is_enforced_and_truncated_at_horizon_end`；规则卡 R1、R2、R3 |
| AC-12 | T06 窗口计数 | `test_rolling_window_*`、`test_rest_days_basis_*`、`test_week_and_month_windows_partial_rules`、`test_min_counts_only_when_employed_for_whole_window` |
| AC-13 | T07 连续段 | `test_max_run`、`test_min_run_with_boundary_and_must_rest_exemptions`；`test_solve.py::test_min_run_*`；规则卡 R2 |
| AC-14 | 锁定格不变 | `test_check_structure.py::test_fixed_cells_must_match`；`test_solve.py::test_fixed_cells_are_kept` |
| AC-15 | 可行时返回完整班表 | `test_solve.py::test_feasible_roster_is_complete_and_valid`、`test_all_templates_together_on_a_two_week_ward` |
| AC-16 | 无解时不返回班表 | `test_solve.py::test_proven_infeasible_returns_no_roster`；`tests/diagnose/*` |
| AC-17 | 超时未决返回 `unknown` | `test_solve.py::test_time_limit_without_solution_is_unknown` |
| AC-18 | 单线程固定种子可复现 | `test_solve.py::test_same_seed_single_worker_is_reproducible` |
| AC-19 | 返回前自检，失败即 `error` | `test_solve.py::test_post_solve_check_failure_is_an_error` |
| AC-20 | 违规结构 | `test_check_structure.py::test_violation_shape`、`test_violations_are_sorted_deterministically` |
| AC-21 | 校验器不依赖编译代码 | `tests/test_imports.py` |
| AC-22 | 交叉验证 | `tests/property/test_cross_validation.py`（两条性质，各 300 个样例） |
| AC-23 | 静态人手缺口 | `tests/diagnose/test_diagnose.py::test_coverage_gap_lists_shortfall_and_who_was_excluded`；规则卡 R5、R6、R11 |
| AC-24 | 冲突规则组（经验证） | `test_rule_conflict_found_when_no_static_gap_exists`、`test_conflict_set_is_really_infeasible_on_its_own`、`test_exhausted_budget_is_reported_honestly`；规则卡 R1、R2、R3 |
| AC-25 | 诊断不暴露内部变量 | `test_diagnosis_exposes_no_solver_internals` |
| AC-26 | 规则卡 | `tests/cards/test_cards.py`（6 张卡 × 可行、不可行，各带核心语义断言） |
| AC-27 | 50 人 ≤ 10 秒 | `tests/perf/test_perf.py`；基准测试最慢 1.59 秒 |
| AC-28 | 100 人 ≤ 20 秒 | 基准测试最慢 3.89 秒 |
| AC-29 | 基准结果机器可读 | `docs/results/s01-benchmark.json` |

## 3. 验证证据

**完整检查**（`./tools/check.ps1`）：ruff 无问题、格式检查通过、pyright 0 错误、pytest 93 个全部通过（约 25 秒）。

**测试先行：** 阶段 2、3、5 都先观察到测试因模块不存在而失败，再写实现。阶段 1 的测试先于实现写好，但没有单独运行观察失败。

**变异检查**（故意改坏代码，确认测试能抓到）：

| 改动 | 被抓到 |
|---|---|
| 校验器：去掉连续段的必须休息日豁免 / 不完整窗口也检查下限 / 休息间隔 `<` 改 `<=` | 是 |
| 编译：去掉序列 / 最短连续段 / 最小休息约束 | 是（求解结果过不了独立校验） |
| 编译：不完整的周或月也加下限（比校验器更严） | 是（交叉验证性质 2） |
| 编译：去掉 `max_run`（比校验器更松） | 是（交叉验证性质 1） |
| 编译：去掉连续段的两种豁免 | **起初没抓到**：随机测试里这种组合太少见。补了确定性测试，并提高随机生成中在册变化的概率，之后能抓到 |

**基准测试**（31 天，规则组合 R1 + R5 + R6，8 线程，每种规模 3 个种子；Windows，18 核）：

| 规模 | 变量 / 约束 | 中位数 | 最慢 | 门槛 |
|---|---|---|---|---|
| 50 人 | 约 7.3k / 11.3k | 1.58 秒 | 1.59 秒 | 10 秒，达标 |
| 100 人 | 约 14.7k / 22.6k | 3.80 秒 | 3.89 秒 | 20 秒，达标 |
| 200 人 | — | 10.86 秒 | 11.28 秒 | 只记录 |

**诊断耗时**（100 人，实测）：覆盖人数过高时 30.0 秒，休息天数过多时 15.3 秒。两次都找到了经过验证的最小冲突组。

## 4. 与计划的偏差（均已回写文档）

1. **多日序列**改用线性蕴含约束，不再用自动机。更简单，也更便于诊断（约束模型 4.1）。
2. **冲突分析**：带假设变量的方法在 R1 的计数类冲突上超过 60 秒（8 或 16 线程都一样），而普通模型 0.25 秒就能证明无解。改为先短时尝试假设变量法，失败后逐条删除，所有子求解共用一个总预算（plan 3.2）。
3. **hypothesis 生成器**放在 `engine/tests/strategies.py`，属于测试代码；合成科室生成器放在 `tools/synth/`。
4. 补充了三处语义定义：时段与跨零点、窗口计数在周期首尾的处理、连续段豁免和最小休息的计算方式（约束模型 3.4）。

## 5. 风险与未完成项

| 项 | 说明 | 建议 |
|---|---|---|
| 诊断较慢 | 100 人规模要 15–30 秒；逐条删除需要的求解次数与规则数成正比，真实科室可能有 30–50 条规则 | S02 评估 QuickXplain 等分治算法，按规则组分批删除，或并行执行 |
| 一次只报一组冲突 | 同一问题里可能同时存在多组冲突（实测：休息天数过多时，先报的是"行政人员 + 办公班"那一组） | 产品层面引导"修一处、再诊断"；S02 可以考虑找出多组互不相交的冲突 |
| 只有硬约束 | 软约束（T09–T12）、分阶段优化、跨周期台账（R4、R7–R10）都在 S02 | 按切片清单推进 |
| 规则卡样本有限 | 都是根据公开资料构造的，不是真实科室 | M0 拿到真实规则后补充 R12 及以后的卡片 |
| YAML 的布尔值陷阱 | `off`、`on`、`yes`、`no` 不加引号会被解析成布尔值（本切片已经踩到一次） | 引擎正式输入是 JSON，不受影响；YAML 夹具和以后 AI 生成的配置都要注意加引号 |
| 测试中的 DeprecationWarning | 来自测试框架加载阶段的第三方代码；把警告当错误处理时测试仍全部通过 | 跟踪依赖升级 |
| 环境 | uv 不在 PATH；`tools/check.sh` 没在 Bash 里实际运行过 | 见 `AGENTS.md` 和开发环境说明 |

## 6. 环境清理

本切片没有启动容器、服务或监听端口。基准测试和实验脚本只写过临时文件（`/tmp/*.py`、`/tmp/*.bak`），不在仓库内。
