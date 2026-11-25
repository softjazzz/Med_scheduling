# S28（1C）合成验收基准与双线演示种子包 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已审阅修订（待开工）**：基于本地提交 `36dccb1`、[采购开发计划 1C](../../plans/2026-11-23-hospital-procurement-development.md)（含开工前技术评审决定第 2、5 条）、已批准的 [SaaS 融合蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) 及独立只读审计（#19：2 P1 / 4 P2 / 2 P3 全部合入修订） |
| PRD 覆盖 | [PRD V1.3 §17.8、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.8、3.1–3.7、4.2；[系统架构](../../design/architecture.md) 5.1、6、8、10；[约束模型](../../design/constraint-model.md) 3、4、8；[S26](../S26-multi-assignment-compatibility/spec.md)、[S27](../S27-org-staff-authorization/spec.md) |
| 前置 | S26（1B 同日多班路线 A）与 S27（1A 组织、人员与授权）已完成专项门禁提交 |

---

## 1. 目标与边界

本切片完成采购开发计划 **阶段一最后一项 `1C 合成验收基准`**，兑现阶段一退出条件（“同一组数据贯通 API、引擎输入与独立校验，旧客户端不能误写多班数据，跨范围访问受控”），并按已批准的 SaaS 融合蓝图同步交付**双线演示科室种子包（原生支持纯代号免真名模式）**：

1. **固化 30 人常规病区跨月周基准**：以跨月周 `2026-10-28..2026-11-03`（含前序 14 天已定班次 `history.tail`、跨周期台账 `history.ledgers` 与外层 10 月上旬前序有效夜班余额元数据）为统一基准，固化 1 份**确定性可行基准（含非求解构造的可行见证班表）**与 1 份**确定性可解释硬冲突基准**；
2. **建立 52 人 × 14 天 ICU 多病区结构基准与 80 人四病区研发摸底契约**：显式留出并严格校验病区拓扑（`ICU-A` 26 人 + `ICU-B` 26 人 = 52 人）、逐病区覆盖、大科总量底线（待定占位）、可跨区支援人员白名单、岗位槽位（`primary / standby / oncall_tier2 / oncall_tier3`）与跨午夜时段字段；
3. **强制区分研发合成假设与院方验收口径（Provenance）**：每个基准场景与字段块必须携带结构化来源标注，严禁把开发合成分布伪装成院方最终验收输入；
4. **打通公开 API ↔ 引擎路线 A 独立校验桥接（补齐阶段一闭环）**：在保持零 DB 迁移的前提下，使 `domain/config.py::engine_shift`、`domain/workbench.py` 与 `routes/rosters.py`（`/rosters/validate` 与 `/rosters`）对含听班/多班草稿完整调用 `evaluate_schedule(..., oncall_assignments=...)` 并映射 `ONCALL_ONLY` 占位语义，确保“仅备班”不误报 `T01` 且跨日 `07:59` 重叠与非法槽位组合在公开入口真实拦截；
5. **标准化观测记录器**：统一记录依赖版本、场景与引擎问题指纹、各阶段标准计时位置、模型变量/约束规模、求解状态、独立校验结果以及已实现/待定规则清单，产物固化至 `docs/results/s28-stage1-procurement-baseline.json`；
6. **交付 SaaS 双线演示科室种子包与纯代号模式**：在不改动既有 `/ward-templates` 4 模板契约的前提下，新增公开只读种子目录与空病区一键灌入 API，覆盖公立病房（30 人）、重症护理（`ICU-A` 26 人单病区投影）与民营门诊护理（12 人），默认开启 `code_only=true`（纯代号免真名模式）；
7. **阶段一端到端贯通与全量门禁收口**：用同一组 1C 合成基准贯通 S27 组织/RLS/隐私 + S26 多班往返/旧写回拦截 + 路线 A 公开校验 + 快照，并在切片收口时串行执行默认全量门禁。

**不在本切片范围**：2A 护理部锁定模板与冬夏参数、2B 引擎新约束编译（带教 1:2 容量、48h 跨日精确起止夜班间隔、跨月有效发布夜班去重）、2C 周三态审批发布、3A/3B 大科联合求解与 14 天拆两周发布、以及前端新增页面开发。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S28-Q1 | **基准核心定义置于 `nsched_engine.benchmarks.procurement`，CLI 置于 `tools/bench/s28_procurement_baseline.py`**。引擎包内只承载纯去标识化结构、确定性构造器、指纹与计时观测函数（零姓名、零租户、零数据库依赖）；`nsched-api` 的演示种子服务直接复用该确定性构造器。 | 遵守架构第 1 节职责分离，让引擎测试、API 贯通测试与独立基准 CLI 共享同一份精确类型定义与指纹，消除双份拷贝漂移。 |
| S28-Q2 | **30 人周基准固定采用跨月窗口 `2026-10-28`（周三）至 `2026-11-03`（周二）**，附带 `2026-10-14..2026-10-27` 共 14 天 `history.tail`、`history.ledgers` 期初计数及外层 `prior_month_effective_nights`（`2026-10-01..2026-10-13` 承接 2B 两个月不同余额）。可行与冲突两份基准共享同一套班种与规则口径（`cov-N-senior` 统一 `min=1`）。 | 对齐采购开发计划评审决定第 2 条指定的跨月周窗口，使同一基准既能验证 1C 单周闭环，又能原样复用于 2B 跨自然月夜班去重测试。 |
| S28-Q3 | **来源标注（`ScenarioProvenance`）为必填强校验模型**。每份多病区/采购场景必须显式声明顶层 `provenance` 与字段级 `field_sources`，枚举严格限定为 `hospital_frozen_baseline`、`dev_synthetic_assumption`、`pending_hospital_input`；缺失或非法枚举一律校验失败。`surgery80_4ward_probe` 固定标记 `evaluation_only=True`、在 `field_sources` 显式登记 `"timing_boundary": pending_hospital_input`，不设 120 秒硬门禁断言。 | 落实项目原则 2.6/3.1 与开发计划第 5 条，从结构上杜绝把研发合成数据冒充院方验收通过。 |
| S28-Q4 | **零迁移打通 API ↔ 引擎路线 A 公开校验桥接**。`domain/config.py::engine_shift` 将班种约定槽位标签（`standby` → `standby`、`oncall_tier2`/`tier2` → `oncall_tier2`、`oncall_tier3`/`tier3` → `oncall_tier3`）映射为 `ShiftType.slot`（普通单班仍为默认 `primary`，历史 `nsched-problem/v1` 指纹 100% 不变）；`domain/workbench.py` 新增支持 `assignments` 的校验入口并由 `/rosters/validate` 与 `/rosters` 共同调用：含非 `primary` 安排时向校验问题副本注入内部占位 `ShiftType(code="__ONCALL_ONLY__", state="oncall_only", counts_as_work_day=False, counts_as_rest_day=False)`，将“有听班无主班”日映射为 `"__ONCALL_ONLY__"`，并把全部非 `primary` 安排转为 `OncallAssignment` 传入 `evaluate_schedule()`。 | 修复 S26 仅在引擎单测验证路线 A、公开 API 校验仍丢弃非 `primary` 安排导致“仅备班”误报 `T01` 且跨日 `07:59` 重叠漏检的缺口，严格兑现阶段一退出条件与原则 §2.2/§2.5/§3.1。 |
| S28-Q5 | **7 个标准计时位置由观测器外层 `time.perf_counter()` 与求解器回调口径明确区分**。`parse_and_validate_s`、`independent_check_s`（`solve()` 外独立调用 `evaluate()` 复核）、`end_to_end_wall_s` 由外层 `time.perf_counter()` 实测；`model_compile_s`、`first_feasible_wall_s`、`solver_wall_s`、`diagnose_wall_s` 来自 `solve(..., SolveOptions(capture_trace=True))` 实测统计（无解时 `first_feasible_wall_s=None`，可行时 `diagnose_wall_s=0.0`），绝不双倍编译或伪造计时。 | 落实 1C“记录依赖版本、指纹、求解状态、独立校验和计时位置”，避免 Windows `time.monotonic()` 15.6ms 量化误判或双倍编译误差。 |
| S28-Q6 | **新增 `/api/v1/demo-seeds` 与 `/api/v1/wards/{ward_id}/apply-demo-seed`，保持 `/ward-templates` 零改动**。空病区判空覆盖 `staff(含归档)`、`shift_type(含归档)`、`schedule_period`、`ledger_opening`；前序跨月历史按单事务规范落库（`solve_input` + `ledger_opening` + `origin='planned'` + `source='manual'` + `kind='publish'`），绝不写 `staff_pregnancy_lactation`；默认 `code_only=True` 写岗位代号，`code_only=False` 亦只写显式合成称呼（如 `演示护士01`），绝不写手机号或真名，审计 `detail` 不落姓名/工号。 | 保护 `/ward-templates` 与 S21G 统计/台账/S04 规律挖掘契约，同时以零数据库迁移成本落地 SaaS 双线演示科室与公立医院「纯代号免真名模式」。 |

---

## 3. 核心数据结构与接口合同

### 3.1 基准场景清单

| 场景 ID | 规模与窗口 | 用途与定位 | 确定性保证 |
|---|---|---|---|
| `ward30_cross_month_feasible` | 30 人 × 7 天（`2026-10-28..11-03`）+ 14 天跨月 `tail` + `ledgers` + `prior_month_effective_nights` | PRD §17.8 常规病区可行基准 + 非求解构造的可行见证班表（`witness_roster`） | 固定输入指纹；`witness_roster` 与 `solve()` 产物经独立 `check()` 硬违规均为 `0` |
| `ward30_cross_month_conflict` | 30 人 × 7 天（同上人员、班种与跨月历史） | PRD §17.8 可解释硬冲突基准（全部 7 名 `N3/N4` 在 `2026-11-01` 施加硬请假 `T04`，与 `cov-N-senior(min=1)` 矛盾） | `solve(..., diagnose=True)` 必返 `status="infeasible"`、`roster=None`、`publishable=False`，且附非空 `gaps` 与 `conflict.verified=True` |
| `icu52_14d_multi_ward` | 52 人 × 14 天（`2026-11-02..11-15`，同大科 `ICU-A` 26 人 + `ICU-B` 26 人） | PRD §17.8/17.9 复杂 ICU 场景完整多病区结构基准 + 现行引擎可运行的 `ICU-A` 26 人单病区开发投影 | 覆盖病区、逐班覆盖、可跨区支援白名单、带教/实习生/二三值/独立夜班资质标记、一值/备班/大科二值槽位、跨午夜时段（`22:00–08:00`）与字段级来源标注 |
| `surgery80_4ward_probe` | 80 人 × 14 天（同外科大科 4 病区 × 20 人） | 开发计划评审决定第 5 条研发规模摸底夹具（`evaluation_only=True`） | 串行可运行并输出模型规模、计时与已实现/待实现规则清单，不作 `≤120s` 门禁判定 |

### 3.2 多病区与来源标注模型（`ProcurementMultiWardScenario`）

- `scenario_id: Ident`、`title: str`、`evaluation_only: bool`
- `horizon`: `start: date`、`end: date`、`approval_unit_days: int`（默认 `7`，对应 14 天拆两周审批）
- `organization`: `campus_code: Ident`、`department_code: Ident`、`wards: tuple[WardSpec, ...]`
- `shift_defs: tuple[ProcurementShiftSpec, ...]`：含 `code`、`display_name`、`slot ∈ {primary, standby, oncall_tier2, oncall_tier3}`、`service_level ∈ {ward, department, campus}`、`segments`（显式支持跨零点如 `22:00–08:00` 及 `day_offset`）、`paid_minutes`、`is_night`
- `staff_pool: tuple[ProcurementStaffSpec, ...]`：含 `code`、`level ∈ {N0, N1, N2, N3, N4}`、`home_ward: Ident`、`floatable_wards: tuple[Ident, ...]`、`mentor_qualified: bool`、`is_intern: bool`、`pregnancy_restricted: bool`、`independent_night_qualified: bool`、`tier2_qualified: bool`、`tier3_qualified: bool`
- `ward_coverage: tuple[WardCoverageSpec, ...]`、`department_total_floor: int | None`（未定项留 `None` 并标注 `pending_hospital_input`）
- `provenance: ScenarioProvenance`：
  - `overall_source: Literal["hospital_frozen_baseline", "dev_synthetic_assumption", "pending_hospital_input"]`
  - `prd_refs: tuple[str, ...]`
  - `field_sources: dict[str, SourceTag]`（逐字段标注 `source_kind` 与说明）
  - `implemented_in_engine: tuple[str, ...]`、`deferred_to_slices: dict[str, str]`（如 `"mentor_1_to_2_capacity": "2B"`, `"joint_cross_ward_solve": "3A"`）

### 3.3 SaaS 双线演示科室种子包 API 合同

| 方法与路径 | 授权 | 请求 / 响应合同 |
|---|---|---|
| `GET /api/v1/demo-seeds` | `CurrentPrincipal`（任意已登录用户） | 返回按固定顺序排列的 3 套护理演示种子元数据：`ward_general_30`（公立常规病房 30 人 × 7 天跨月）、`icu_dual_ward_26`（52 人双病区 ICU 中 `ICU-A` 26 人 × 14 天同源切片）、`clinic_outpatient_12`（民营门诊护理 12 人 × 7 天，含两段早高峰组合班）；每项含 `id, name, track, staff_count, horizon_days, supports_code_only, synthetic_notice` |
| `POST /api/v1/wards/{ward_id}/apply-demo-seed` | `WriteScope` + `Idempotency-Key` | 请求体：`{seed_id, code_only: bool = True, expected_config_version: int = 0, expected_rule_set_version: int = 0}`（`extra="forbid"`）。校验乐观版本（不符返 `409 VERSION_CONFLICT`）；检查 `staff(含归档)`、`shift_type(含归档)`、`schedule_period`、`ledger_opening` 均为空（否则 `409 WARD_NOT_EMPTY`）；`code_only=True` 时 `name="{level}-{idx:02d}"`，`code_only=False` 时 `name="演示护士{idx:02d}"`，两者 `employee_no="DEMO-{idx:03d}"`、`phone=None`；绝不写 `staff_pregnancy_lactation`；含前序历史时写入 `ledger_opening`、`solve_input`、`roster_version(source='manual', hard_violations=0)`、`roster_publication(kind='publish')` 与 `origin='planned'` 周期；审计 `ward.apply_demo_seed` 的 `detail` 仅记 `seed_id`/`code_only`/计数（不含姓名/工号）；返回 `201` 及 `{seed_id, code_only, is_synthetic_demo: True, staff_created, shift_types_created, config_version, rule_set_version, period_id, history_period_id}` |

---

## 4. 验收标准

- **AC-01（30 人跨月周可行基准与见证班表）**：`ward30_cross_month_feasible` 覆盖 `2026-10-28..2026-11-03` 及前序 14 天 `history.tail`、`history.ledgers` 与外层 `prior_month_effective_nights`；其确定性 `witness_roster` 经独立 `check()` 硬违规为 `0`；调用 `solve()` 在 15 秒内返回可行状态（`optimal` / `feasible` / `time_limit`）且独立 `check()` 硬违规为 `0`；重复构造的 `fingerprint()` 完全一致。
- **AC-02（30 人跨月周可解释硬冲突基准）**：`ward30_cross_month_conflict` 调用 `solve(..., diagnose=True)` 返回 `status == "infeasible"`、`roster is None`、`publishable is False`；`diagnosis` 含非空 `gaps` 且 `conflict.verified is True`，精确指出 `2026-11-01` 冲突日期/班种/规则标识，且序列化文本不含任何中文人名、手机号或敏感疾病/孕期原因。
- **AC-03（52 人 ICU 多病区结构、80 人摸底夹具与来源强校验）**：`icu52_14d_multi_ward`（`ICU-A` 26 人 + `ICU-B` 26 人 = 52 人 × 14 天）与 `surgery80_4ward_probe`（80 人 × 14 天，含 `"timing_boundary": pending_hospital_input`）完整表达病区、逐班覆盖、跨区支援白名单、带教/实习生/二三值/独立夜班资质、一值/备班/二值槽位与跨午夜时段；缺失或篡改 `provenance` 来源枚举时 Pydantic 校验立即拒绝；`ICU-A` 26 人单病区开发投影可通过 `parse_problem()` 与独立 `check()`。
- **AC-04（标准观测器记录依赖版本、指纹、状态、独立校验与 7 个计时位置）**：运行 `s28_procurement_baseline` 对标准基准集生成 JSON 报告（并固化至 `docs/results/s28-stage1-procurement-baseline.json`），断言包含锁定的 `ortools` / `pydantic` / `python` 版本、`scenario_sha256`、`problem_fingerprint`、全部 7 个 `timing_points_s` 键、模型变量/约束计数、`status`、`independent_hard_violations` 及已实现/待实现规则清单。
- **AC-05（阶段一 1A + 1B + 1C 公开 API 端到端贯通与路线 A 校验桥接）**：在隔离临时 PostgreSQL 上用 1C 基准建立“两院区、同大科两病区、异大科一病区”，经公开 API 灌入 30 人跨月基准并写入含同日“主班＋本大科二值”与“仅备班”的班表草稿，验证：① `snapshot.build()` 指纹确定、含 `history.tail` 与 `history.ledgers` 且无敏感字段泄露；② 公开 `/rosters/validate` 与 `/rosters` 校验合法多班/仅备班草稿硬违规为 `0`、跨日 `07:59` 重叠报硬违规且 `publishable=False`；③ 旧客户端仅交 `cells` 写回返回 `409 LEGACY_CELLS_WRITE_LOSSY`；④ 同大科 `dept_head_nurse` 可读双病区、异大科与普通 `nurse` 越权/隐私边界严密受控。
- **AC-06（SaaS 双线演示科室种子包与纯代号模式 + 全量门禁收口）**：
  - `GET /api/v1/demo-seeds` 返回 3 套双线护理种子包，且既有 `GET /api/v1/ward-templates` 仍精确返回原 4 个模板；
  - `POST /api/v1/wards/{ward_id}/apply-demo-seed` 同时验证 `code_only=True`（纯代号如 `N3-01`）与 `code_only=False`（显式合成称呼如 `演示护士01`，无真名/手机号），审计详情不含姓名/工号；灌入后 `GET /statistics`、`GET /statistics.xlsx`、公开校验与求解均正常且硬违规为 `0`；非空病区返回 `409 WARD_NOT_EMPTY`；`nurse` 调用返回 `403 ROLE_FORBIDDEN`；
  - 完成切片报告后，对冻结工作树串行通过默认全量门禁（`engine`、`api`、`web`、`harness`）。
