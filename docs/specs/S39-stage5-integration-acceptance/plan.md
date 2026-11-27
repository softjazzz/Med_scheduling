# S39（采购阶段五）：集成验收与最终交付 — 技术方案

本文只写 S39 切片增量，全局架构见 [系统设计](../../design/) 与 [S39 规格](spec.md)。本切片**零数据库迁移**（复用 `0022`），**零改动 `RosterGrid.tsx`**，**零新增 `head_nurse` PC 侧边栏一级菜单项**。

---

## 1. 80 人四病区外科大科联合求解观测器与 API 同构回归（T1，覆盖 AC-01、AC-02）

### 1.1 引擎基准扩展（`engine/src/nsched_engine/benchmarks/procurement.py`）
- 保持既有 `build_surgery80_multi_ward_scenario()` 与 `build_surgery80_probe_case()` 100% 兼容不变（保护 S28 单测与指纹）。
- 新增：
  1. `_S39_ENGINE_IMPLEMENTED_RULES`：在 `_S32_ENGINE_IMPLEMENTED_RULES` 基础上补齐 `T02_department_total_floor`、`T03_pregnancy_restriction_window`、`fortnight_split_weekly_publish`，`deferred_to_slices = {}`；
  2. `build_surgical80_s39_joint_problem() -> ProcurementBenchmarkCase`：
     - 复用 `build_surgery80_multi_ward_scenario()` 的 4 病区（`SURG-1..4`，每区 20 人，共 80 人 × 14 天，`2026-11-02..2026-11-15`）及跨午夜班种（`A`/`P`/`N`/`夜下`/`休`/`假`/`SB`/`T2`/`T3`/`ONCALL_ONLY`）；
     - 人员配置：
       - 每区 3 名 `N0` 实习生（共 12 人）：`counts_for_coverage=False`、`labels` 含 `intern`/`no_night`，不计入在岗覆盖且禁排 `N`/`T2`/`T3`；
       - 每区 5 名 `N3`/`N4` 高年资（共 20 人）：`mentor` + `senior` + `tier2_qualified` + 跨区支援白名单（`support_ward_ids` 指向相邻病区）；
       - 每区指定 1 名 `N2`（共 4 名：`SURG-1-06`、`SURG-2-06`、`SURG-3-06`、`SURG-4-06`）标记为孕哺受限（`pregnancy_restricted`），窗口 `2026-11-02..2026-11-15` 内通过 `T03 ranges` 禁排 `N`/`T2`；
       - 每区额外 3 名 `N2` 具备跨区支援白名单，构成大科内真实跨区调配池。
     - 规则配置（全量覆盖 PRD §17.8 共享约束）：
       - 逐病区 `T02`：`A >= 5`（含 `N3/N4 >= 1`）、`P >= 2`、`N >= 2`（含 `N3/N4 >= 1`）、`SB >= 1`；
       - 大科级 `T02` 最低在岗总量底线（`department_total_floor`）：每日全大科正式在岗主班（`A`/`P`/`N`）总量 `>= 38`（高于 4 区各自底线之和 `4 × (5+2+2) = 36`，触发真实跨区统筹）；
       - 大科二值 `T02`：每日全大科 `T2 >= 1`（`N3/N4`）；
       - 同病区带教 `T08`：`mode="mentor", max_mentees_per_mentor=2`（覆盖 `A`/`P`）；
       - 资格与禁忌 `T03`：实习生禁排 `N`/`T2`/`T3`、非二值/三值资质禁排、孕哺受限 4 人窗内禁排 `N`/`T2`；
       - 休息与夜班间隔 `T05`：`min_rest_hours=11`、`min_shift_interval(N, 48h)`、`N -> 夜下 -> 休`、`夜下` 仅接 `N` 后；
       - 工时与自然月夜班 `T06`：单日有效在岗工时 `<= 720` 分钟、自然月有效夜班 `<= 8` 次（`include_external_published_nights=True`，配置 11 月 1 日外部已发布夜班与 1 条 `replaced_assignment_ids` 去重样本）、任意连续 6 天最多工作 5 天、任意连续 7 天至少休息 2 天；
       - 软目标优先级：`T14(priority="dept_balance")`（大科跨病区负荷均衡）优先于 `T10(priority="normal")`（夜班公平）。
     - 来源标注：`overall_source="dev_synthetic_assumption"`，并在 `provenance.field_sources` 明确区分合成假设与 `pending_hospital_input`（院方正式数据与合同计时起止点）。
  3. `observe_surgical80_4wards(options: SolveOptions | None = None) -> dict[str, Any]`：
     - 参照 `observe_icu52_joint()` 结构，默认 `SolveOptions(workers=8, seed=0, time_limit_s=120.0, capture_trace=True)`；
     - 采样并输出 7 点计时（`parse_and_validate_s`、`model_compile_s`、`first_feasible_wall_s`、`solver_wall_s`、`diagnose_wall_s`、`independent_check_s`、`end_to_end_wall_s`）；
     - 独立调用 `evaluate_schedule(problem, result.roster, oncall_assignments=result.oncall_assignments, ward_assignments=result.ward_assignments)` 计算 `independent_hard_violations`；
     - 额外执行 6 项共享约束显式核验汇总写入 `verified_shared_constraints`（`night_interval_48h`、`monthly_night_cap_8_with_external_dedup`、`daily_work_minutes_cap_720`、`dept_min_headcount_floor`、`mentor_1_to_2_and_intern_excluded`、`pregnancy_restriction_window`），验证孕哺护士禁排数为 0、每日逐病区覆盖之和 == 大科覆盖总量且 `>= 38`；
     - 顶层显式写入 `"source": "synthetic_dev_benchmark"`、`"source_kind": "dev_synthetic_assumption"`、`"synthetic_dev_fixture": True`、`"hospital_formal_acceptance": False`、`"wall_clock_budget_s": 120.0`、`"within_120s_budget": end_to_end_wall_s <= 120.0`。

### 1.2 串行观测 CLI 与固化产物
- 新增 `tools/dev/observe_s39_surgical80_4wards.py`（参照 `tools/dev/observe_s32_icu52_joint.py`）：
  - 默认输出路径：`docs/results/s39-surgical80-4wards-observation.json`；
  - 退出码规则：仅当 `publishable is True`、`independent_hard_violations == 0`、`coverage_aggregate_consistent is True` 且 `end_to_end_wall_s <= 120.0` 时返回 `0`，否则返回 `1`。
- 串行运行该脚本（无并发求解/测试干扰），生成并固化 `docs/results/s39-surgical80-4wards-observation.json`。

### 1.3 自动化验收测试（`api/tests/test_s39_surgical80_observation.py`）
- **测试 1（固化产物与引擎基准契约校验）**：校验 `docs/results/s39-surgical80-4wards-observation.json` 存在、schema 合法、来源字段为 `synthetic_dev_benchmark`/`dev_synthetic_assumption`、`hospital_formal_acceptance is False`、`staff_count == 80`、`len(wards) == 4`、`independent_hard_violations == 0`、`publishable is True`、`coverage_aggregate_consistent is True`、`end_to_end_wall_s <= 120.0`、`verified_shared_constraints` 全为 `True`，并核对当前 `build_surgical80_s39_joint_problem()` 的 `problem_fingerprint` 与固化产物一致（防代码漂移）。
- **测试 2（公开联合求解 API 4 病区同构快照与求解校验）**：在隔离临时 PostgreSQL（`0022`）上创建同一外科大科 4 病区（每区 6 人同构微缩池，共 24 人，避免 pytest 超时同时 100% 覆盖 4 病区同大科拓扑、跨区支援白名单、孕哺区间、实习生 `counts_for_coverage=False` 与带教、48h 夜班间隔、自然月 ≤8 夜班、单日工时上限与 `T14` 均衡），调用公开 `POST /api/v1/departments/{department_id}/joint-solve-jobs` 入队并由 `Worker` 真实求解，断言：
  - 公开快照中全部共享约束规则模板齐全；
  - 4 病区落库版本均 `hard_violations == 0`、`publishable is True`、`adopted is True`；
  - 孕哺护士未排 `N`/`T2`。

---

## 2. S19 / S23（`0022`）部署前置、全库 RLS 与不变量自动化复核（T2，覆盖 AC-04、AC-05、AC-06）

### 2.1 新增自动化审计测试（`api/tests/test_s39_deployment_readiness_audit.py`）
1. **`test_s39_zero_new_migration_and_alembic_head_0022`**：
   - 验证 Alembic `ScriptDirectory` 仅存在唯一 head 且等于 `"0022"`；
   - 验证 `upgrade_preflight.HEAD_REVISION == "0022"` 且 `REVISIONS` 包含 `0007` 至 `0022` 全部 16 个版本。
2. **`test_s39_all_public_business_tables_enforce_fail_closed_rls`**：
   - 在全新迁移至 `0022` 的隔离测试库上，以 `OWNER_ROLE` 查询 `pg_tables` / `pg_class` / `pg_policies` / `pg_roles`：
     - 定义精确 5 表无 RLS 白名单 `NON_RLS_TABLES = {"alembic_version", "tenant", "app_user", "user_ward", "api_token"}`（`0001_s03_core.py` 认证前身份表 + Alembic 版本表），双向断言 `public` schema 下 `relrowsecurity = false` 的表集合**严格等于** `NON_RLS_TABLES`（防止任何业务表漏设 RLS）；
     - 断言 `nsched_app` 对 4 张预认证身份表（`tenant`、`app_user`、`user_ward`、`api_token`）不具备 `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE` 写权限；
     - 对其余全部 51 张业务表逐一断言 `relrowsecurity is True` 且 `policy_count >= 1`；
     - 断言 `nsched_app` 角色满足 `rolbypassrls is False`、`rolsuper is False` 且 `public` schema 下所有表均满足 `tableowner != 'nsched_app'`；
   - 切换至 `APP_ROLE`（`nsched_app`）且不设置任何 `app.*` GUC，逐表执行 `SELECT count(*) FROM public."<table>"`（全部 51 张业务表），断言全部严格返回 `0`（零 fail-open 泄漏）。
3. **`test_s39_s19_privacy_cipher_fail_closed`**：
   - 断言空密钥/缺失 `active_key_id` 时 `PrivacyCipher.assert_can_seal()` 抛出 `ApiError`，确认 S19 加密防线未退化。
4. **`test_s39_s05_ac09_save_rule_set_static_guard`**：
   - 全仓 AST 扫描 `api/src/nsched_api/**/*.py`，断言 `save_rule_set` 仅在精确 3 个白名单模块（`domain/proposals.py`、`routes/templates.py`、`routes/rule_sets.py`）调用，0 违规。
5. **`test_s39_frontend_sidebar_8_items_invariants`**：
   - 解析 `web/src/App.tsx` 中 `const PAGES = [ ... ] as const;`，断言 `head_nurse` PC 侧边栏一级菜单严格保持 **8 项**（`workbench`, `requests`, `staff`, `shifts`, `rules`, `statistics`, `history`, `assistant`）。

### 2.2 S23（`0022`）与原性能/单班回归命令清单
- S23 预检与恢复演练：`uv run --project api pytest api/tests/test_upgrade_preflight.py api/tests/test_upgrade_rehearsal.py -q`（并核验 `upgrade_rehearsal` 报告 `passed`、`cleanup: removed`、`production_ready: false`）；
- 原 50/100 人引擎性能基线与单班/路线 A 交叉验证：`uv run --project engine pytest engine/tests/perf/test_perf.py engine/tests/property/test_cross_validation.py engine/tests/test_multi_assignment_route_a.py -q`。

---

## 3. PRD §17.8 六类真实 Chrome 验收截图证据包（T3，覆盖 AC-03、AC-06）

### 3.1 新增 E2E 脚本 `web/e2e/s39-procurement-acceptance-evidence.mjs`
- **导出函数**：`export async function verifyS39ProcurementAcceptanceEvidence(args)`，同时支持独立运行（`node web/e2e/s39-procurement-acceptance-evidence.mjs`）与在 `web/e2e/run.mjs` 末尾作为 `step = "s39-procurement-acceptance-evidence"` 集成运行。
- **防脏树路径切换**：
  ```js
  const screenshotDir =
    process.env.NSCHED_UPDATE_SCREENSHOTS === "1"
      ? path.join(repo, "docs", "specs", "S39-stage5-integration-acceptance", "screenshots")
      : path.join(tmpdir(), "nsched-s39-screenshots");
  ```
- **PNG 合法性校验 helper**（`captureAndVerifyPng(page, filename, opts)`）：
  - 截图写入 `path.join(screenshotDir, filename)`；
  - 读取文件头 8 字节断言严格等于 `Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])`；
  - 断言 `statSync(filePath).size > 5000`。
- **六类场景采集流程（复用 `e2e_env.py` 已有夹具，零额外 DB 迁移）**：
  1. **`01-rules-config-priority.png`**（`1440×900`，`head_nurse`）：
     - 导航至 `#/rules`，验证 `head_nurse` PC 侧边栏菜单项数严格等于 `8`；
     - 校验规则分组（安全覆盖 / 休息与工时 / 公平与意愿）、S29 治理参数/固定优先顺序展示区可见，桌面 0px 溢出，采集 `01-rules-config-priority.png`。
  2. **`02-manual-and-smart-solve.png`**（`1440×900`，`head_nurse`）：
     - 导航至 `#/workbench`，确认班表网格渲染完成；
     - 点击 `[data-testid="smart-solve-trigger"]` 打开 `SmartSolveDrawer`，验证单病区/大科联合排班模式入口与网格同屏展示，采集 `02-manual-and-smart-solve.png`，随后关闭抽屉。
  3. **`03-violations-and-preference-explain.png`**（`1440×900`，`head_nurse`）：
     - 在工作台通过一次可逆的单元格切换触发服务端实时冲突告警（`.grid-cell.violated`）并展开右侧依据/偏好解释面板（`.insights`），验证违规告警与排班/偏好依据同时可见，采集 `03-violations-and-preference-explain.png`，随后点击「撤销」恢复干净状态（不污染后续用例）。
  4. **`04-mobile-nurse-preference-and-roster.png`**（`390×844`，`nurse`）：
     - 切换至 `nurse` 会话（复用 `nurseToken` 或 `s35.nurse_b_token`）并设置视口 `390×844`，导航至 `#/mobile`；
     - 验证护士意愿提交卡片与已发布生效班表可见、`scrollWidth <= innerWidth + 1`（0px 水平溢出）、页面文本不含 `夜班费`/`薪酬`/`paid_minutes` 等敏感信息，采集 `04-mobile-nurse-preference-and-roster.png`。
  5. **`05-head-nurse-draft-and-approval.png`**（`1440×900`，`head_nurse`）：
     - 切回 `1440×900` 与 `head_nurse` 会话，进入 `#/workbench`，打开审批记录/流转抽屉（点击「审批记录」按钮，等待 `dialog` 渲染），验证草稿状态与中文审批记录抽屉同屏可见，采集 `05-head-nurse-draft-and-approval.png`，随后关闭抽屉。
  6. **`06-procurement-end-to-end-summary.png`**（`1440×900`，`nursing_dept` / `head_nurse`）：
     - 依次导航并核验 `#/dept-dashboard`（护理部三态进度看板）、`#/oncall`（分级听班台账）、`#/hours-payroll`（工时调休与夜班费）、`#/org-reports`（五维三口径组织报表与院内接口）四个阶段四模块均可正常渲染且无报错、0px 溢出；
     - 停留在 `#/org-reports`（使用 `s38.nursing_dept_writer_token` 或 `head_nurse_token` 展示多维汇总表格与三口径切换），采集 `06-procurement-end-to-end-summary.png`；
     - 恢复 `1440×900` 视口与调用方原始 `head_nurse` 会话。

### 3.2 接入 `web/e2e/run.mjs`
- 在 `web/e2e/run.mjs` 导入 `verifyS39ProcurementAcceptanceEvidence`，于 `s38-org-reports-hospital-interfaces` 之后、`global` 断言之前执行，并将 `nursingDeptToken`、`s35`、`s38` 等已有上下文传入；
- 生成正式截图时显式执行一次 `NSCHED_UPDATE_SCREENSHOTS=1 node web/e2e/s39-procurement-acceptance-evidence.mjs` 落盘 6 张 PNG 至 `docs/specs/S39-stage5-integration-acceptance/screenshots/`；随后常规执行全量 `node web/e2e/run.mjs` 验证全量 700+ 项通过（含 `grid-200.mjs` `p95 <= 33ms`）且 `git status` 确认截图目录无额外脏改动。

---

## 4. 阶段五总验收交付报告与门禁收口（T4，覆盖 AC-07）

- 编写 `docs/specs/S39-stage5-integration-acceptance/report.md`，汇总：
  - 采购 14 切片（S26–S39）总台账表；
  - 80 人四病区外科大科联合求解观测摘要表（引用 `docs/results/s39-surgical80-4wards-observation.json`）；
  - 6 类 Chrome 截图证据包索引表（链接至 `screenshots/01..06-*.png`）；
  - S19/S23（`0022`）部署前置、全库 RLS、S05 AC-09、200 人滚动 `p95`、50/100 人引擎基线、单班交叉验证与全量 Chrome E2E 结果；
  - 诚实边界说明：清晰划分「已完成合成全链验收项」与「PRD §17.9 / S06 / S09 / S11 / S12 外部依赖与真实试点前置条件」。
- 更新 `docs/specs/README.md` S39 状态，执行最终静态检查（`engine`/`api` `ruff` + `pyright`、`web` `tsc -b && vite build` + `vitest`）、定向/全量验收测试与 `commit_gate.py verify`。
