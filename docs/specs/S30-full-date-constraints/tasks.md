# S30（2B）完整日期约束 — 任务清单（TDD 先红后绿）

所有任务遵循 [项目原则](../../constitution.md) 3.6（先写失败测试，再写最小实现，再复跑全绿）。

| 编号 | 状态 | 任务名称 | 并行/依赖 | 绑定 AC | 目标实现文件 | 先红后绿测试文件 |
|---|---|---|---|---|---|---|
| **T1** | 已完成 | 引擎模型、参数、语义校验、索引与零破坏指纹扩展 | 起始任务（无前置） | AC-01, AC-02, AC-03, AC-04, AC-05, AC-06, AC-07 | `engine/src/nsched_engine/problem/{models.py,validate.py,fingerprint.py}`、`templates/params.py`、`index.py` | `engine/tests/s30/test_s30_problem_validation.py`（新参数合法/越界、外部夜班去重/未知人员拒收、旧单班指纹字节不变） |
| **T2** | 已完成 | 全时段轴重叠、带教容量、实习生覆盖排除、区间资格与单日工时（编译 + 独立校验） | 依赖 T1 | AC-01, AC-02, AC-03, AC-04 | `engine/src/nsched_engine/compile/model_builder.py`、`check/checker.py`、`diagnose.py` | `engine/tests/s30/test_s30_overlap_mentor_eligibility.py`（跨午夜重叠、应急开关、1 师带 2/3 人、实习生不计覆盖、区间内外边界、单日 720/780 分与听班不充当休息） |
| **T3** | 已完成 | 48h 夜班间隔与自然月有效夜班上限（编译 + 独立校验） | 依赖 T1 | AC-05, AC-06 | `engine/src/nsched_engine/compile/model_builder.py`、`check/checker.py` | `engine/tests/s30/test_s30_night_interval_and_monthly_cap.py`（47h59m/48h00m、周日跨周、窗后已发布、组合班末段；7→8/第 9 个、10-28~11-03 跨月、替换扣重、跨病区归集、窗后已发布） |
| **T4** | 已完成 | `solve.py` 多班提取闭环与编译/校验随机交叉验证 | 依赖 T2, T3 | AC-07 | `engine/src/nsched_engine/solve.py`、`diagnose.py` | `engine/tests/property/test_cross_validation.py`（扩展 S30 路线 A + 全规则双向交叉验证，并验证既有单班属性测试 100% 零回归） |
| **T5** | 已完成 | API 纯函数迁移 `0015`、S29 治理快照贯通、隐私防绕过与 S23 预检演练同步 | 依赖 T4 | AC-03, AC-06, AC-07 | `api/src/nsched_api/migrations/versions/0015_s30_constraint_snapshot_helpers.py`、`domain/{config.py,rule_governance.py,snapshot.py,diagnosis.py}`、`api/src/nsched_api/upgrade_preflight.py`、`tools/dev/upgrade_rehearsal.py` | `api/tests/test_s30_full_date_constraints.py`、`api/tests/test_upgrade_preflight.py` + `tools/dev/upgrade_rehearsal.py` 实跑（4 开关 + 5 参数继承生效、0 带教拦截、专员不绕过孕哺且快照脱敏、单病区护士长跨病区异代码夜班归集与替换扣重、`nurse` 函数层拦截、0015 升降级） |
| **T6** | 已完成 | 52 人 × 14 天开发夹具规模观测与切片收口 | 依赖 T4, T5 | AC-08 | `engine/src/nsched_engine/benchmarks/procurement.py`、`tools/bench/s30_icu52_scale_observation.py`、`docs/results/s30-icu52-scale-observation.json`、`docs/specs/S30-full-date-constraints/report.md`、`docs/specs/README.md` | `engine/tests/s30/test_s30_icu52_scale_observation.py`（校验指纹、建模耗时、变量/约束数、依赖版本与 0 独立硬违规）+ S28 基准零回归 |

## 推荐执行顺序与验证门禁

1. **引擎线（T1 → T2 & T3 → T4）**：每步先运行新增 pytest 记录红灯，实现后复跑绿灯，T4 完成后运行 `pytest engine/tests/` 验证全量引擎 + 属性交叉验证 100% 通过。
2. **API 线（T5）**：在隔离临时 PostgreSQL 上运行 `pytest api/tests/test_s30_full_date_constraints.py api/tests/test_upgrade_preflight.py api/tests/test_s29_*.py api/tests/test_s27_*.py api/tests/test_multi_assignment_roundtrip.py` 及 `upgrade_rehearsal.py`。
3. **观测与收口（T6）**：串行运行 52×14 规模观测脚本落盘 `docs/results/s30-icu52-scale-observation.json`，撰写 `report.md` 并更新 `docs/specs/README.md` 状态。
