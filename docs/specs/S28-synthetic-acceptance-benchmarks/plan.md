# S28（1C）合成验收基准与双线演示种子包 — 实施计划

| 项目 | 内容 |
|---|---|
| 上游规格 | [spec.md](spec.md) |
| 引用全局设计 | [系统架构](../../design/architecture.md) §1、§3.2、§4.1、§5.1、§6、§8、§10；[约束模型](../../design/constraint-model.md) §3、§4、§8；[SaaS 融合蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) §四、§六 |

本文仅写本切片相对既有实现的增量，不重复全局设计。

---

## 1. 模块划分与文件增量

| 层 | 新增 / 修改文件 | 职责 |
|---|---|---|
| `engine` | 新增 `engine/src/nsched_engine/benchmarks/__init__.py`<br>新增 `engine/src/nsched_engine/benchmarks/procurement.py` | 定义强类型来源标注模型（`SourceKind`、`SourceTag`、`ScenarioProvenance`）、多病区采购基准模型（`ProcurementMultiWardScenario`）、30 人跨月可行/冲突基准与确定性见证班表构造器、52 人 ICU（`26+26`）/ 80 人四病区合成夹具及单病区引擎投影、以及统一 7 点计时观测函数 `observe_benchmark_case()` |
| `tools` | 新增 `tools/bench/s28_procurement_baseline.py`<br>修改 `engine/pyproject.toml`（仅将新脚本加入 `[tool.pyright].include`，不改任何依赖版本） | CLI 入口：串行运行 `ward30_cross_month_feasible`、`ward30_cross_month_conflict`、`icu52_14d_dev_projection`（及可选 `--include-probe-80`），输出含依赖版本、指纹、7 个计时位置、模型规模与独立校验结果的 JSON 报告，产物固化至 `docs/results/s28-stage1-procurement-baseline.json` |
| `api` | 修改 `api/src/nsched_api/domain/config.py`<br>修改 `api/src/nsched_api/domain/workbench.py`<br>修改 `api/src/nsched_api/routes/rosters.py`<br>新增 `api/src/nsched_api/domain/demo_seeds.py`<br>修改 `api/src/nsched_api/routes/templates.py` | ① `engine_shift` 映射听班标签为 `ShiftType.slot`；② `workbench.validation` 扩展支持 `assignments`（注入内部 `__ONCALL_ONLY__` 占位并将非 `primary` 安排转为 `OncallAssignment` 传入 `evaluate_schedule()`），供 `/rosters/validate` 与 `/rosters` 共享；③ 实现 3 套护理演示科室种子包（`ward_general_30`、`icu_dual_ward_26`、`clinic_outpatient_12`）与 `code_only` 纯代号模式，挂载 `GET /demo-seeds` 与 `POST /wards/{ward_id}/apply-demo-seed`，保持 `/ward-templates` 零变动 |
| 测试 | 新增 `engine/tests/test_s28_procurement_benchmarks.py`<br>新增 `api/tests/test_s28_stage1_and_demo_seeds.py` | 分别覆盖 AC-01..AC-04（引擎与基准 CLI 层）和 AC-05..AC-06（阶段一 1A+1B+1C 端到端公开 API 贯通、路线 A 公开校验桥接与双线演示种子包） |

---

## 2. 关键实现细节

1. **零数据库迁移**：全部能力完全复用 `0013` 既有表结构（`shift_type`、`staff`、`rule_set_version`、`ledger_opening`、`schedule_period`、`solve_input`、`roster_version`、`roster_publication`、`audit_event`），Alembic head 保持 `0013` 不变，不影响 S23 升级/回滚演练。
2. **30 人跨月可行见证班表（确定性 7 相位轮转）**：
   - 30 名人员由 2 名行政白班池（`fixed_admin`，工作日 `办`、周末 `休`）+ 28 名轮转池（`rotating`，7 个相位组 × 每组 4 人，每组精确含 1 名 `N3/N4` 共 7 名高年资）组成；
   - 轮转池沿用严格 7 日循环相位 **`[休, N, 夜下, 休, A, A, P]`**：
     - 每日覆盖恒为 `A=8`（≥8）、`P=4`、`N=4` 且 `N` 恒含 `1` 名 `N3/N4`（匹配 `cov-N-senior(min=1)`）；
     - `N`（`00:00–08:00`）前一日恒为 `休`、后接 `夜下` 再接 `休`，天然满足 `min-rest-11h`（`A 08:00-16:00` / `P 16:00-00:00` / `N 00:00-08:00` 相邻间隔均 ≥16h）与 `n-seq`；
     - 任意连续 7 天工作 4 天、休息 2 天（`夜下` `counts_as_rest_day=False` 不计入周休），严格满足 `max-5-work` 与 `min-2-off`；
     - 同一相位贯穿 `2026-10-14..2026-10-27`（14 天 `history.tail`）与 `2026-10-28..2026-11-03`（7 天当期），并在外层元数据固定记录 `2026-10-01..2026-10-13` 的 `prior_month_effective_nights` 供 2B 跨自然月去重复用。
3. **30 人可解释硬冲突构造**：
   - 在与可行基准完全相同的 30 人跨月输入、班种与 `cov-N-senior(min=1)` 上，对全部 7 名 `N3/N4` 人员在 `2026-11-01` 施加已批准休假（`T04` 硬请假），使求解器与诊断器确定性产出 `2026-11-01` 大夜高年资覆盖缺口（`CoverageGap`，`required=1, available=0`）及经验证的最小冲突规则集（`conflict.verified=True`）。
4. **公开 API ↔ 引擎路线 A 校验桥接**：
   - `domain/config.py::engine_shift`：当班种 `tags` 包含 `"standby"` → `slot="standby"`，包含 `"oncall_tier2"` / `"tier2"` → `slot="oncall_tier2"`，包含 `"oncall_tier3"` / `"tier3"` → `slot="oncall_tier3"`；其余维持默认 `primary`（旧单班序列化指纹零变化）；
   - `domain/workbench.py::validation`：新增可选参数 `assignments: list[dict[str, Any]] | None = None`。当存在非 `primary` 安排时，向问题字典副本的 `shift_types` 追加内部占位 `{"code": "__ONCALL_ONLY__", "display_name": "仅听班无主班", "state": "oncall_only", "counts_as_work_day": False, "counts_as_rest_day": False, "paid_minutes": 0}`，将“当日无主班但有听班”的 `(staff, date)` 写入 `roster[(staff, d)] = "__ONCALL_ONLY__"`，并将所有非 `primary` 安排转为 `OncallAssignment` 传入 `evaluate_schedule(parsed.problem, roster, oncall_assignments=tuple(oncall))`；`routes/rosters.py` 的 `/validate` 与 `/rosters` 统一传入解析后的 `assignments`。
5. **7 个标准计时边界与产物落盘**：
   - 外层 `time.perf_counter()` 测量 `parse_and_validate_s`、`independent_check_s`（在 `solve()` 之外独立执行 `evaluate()` 复核）、`end_to_end_wall_s`；
   - `model_compile_s`、`first_feasible_wall_s`、`solver_wall_s`、`diagnose_wall_s` 取自 `solve(..., SolveOptions(capture_trace=True))` 统计，避免双倍编译或短耗时误判；
   - T3.1 串行运行 CLI 落盘至 `docs/results/s28-stage1-procurement-baseline.json`。
6. **`apply-demo-seed` 单事务落库与防污染守卫**：
   - 单事务执行 `lock_config(conn, scope.ward_id)`，核验 `config_version == body.expected_config_version` 与 `rule_set_version == body.expected_rule_set_version`（否则 `409 VERSION_CONFLICT`）；
   - 检查 `staff`（含归档）、`shift_type`（含归档）、`schedule_period`、`ledger_opening` 均为空（任一非空返 `409 WARD_NOT_EMPTY`）；
   - 落库顺序：插 `shift_type` 与 `staff`（绝不写 `staff_pregnancy_lactation`）→ 写 `ledger_opening`（如 `as_of=2026-10-13`）→ `bump_config_version`（`1`）→ `save_rule_set`（`1`，`T10` 带 `ledger_key`）→ 若含跨月历史则建前序周期（`origin='planned'`）→ `store_input` 落 `solve_input` → `assignments_from_cells` + `insert_version(source='manual', hard_violations=0)` → 置 `roster_version=1, published_version=1` + 写 `roster_publication(kind='publish')` → 建当期待排周期（`origin='planned'`）→ 写 `audit_event("ward.apply_demo_seed")`（`detail` 不含姓名/工号）。
