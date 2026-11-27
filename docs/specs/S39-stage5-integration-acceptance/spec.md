# S39（采购阶段五）：集成验收与最终交付 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已修订（待 `s39-auditor` 复审）**：基于分支 `codex/s25-aurora-workbench`（迁移头 `0022`，**本切片零数据库迁移**）、PRD V1.3 §17.8–§17.9、采购开发计划阶段五与技术评审决定 #5 编写，已吸收第 1 轮只读审计（#199）全部 2 P1 / 2 P3 |
| PRD 覆盖 | [PRD V1.3 §17.8、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#178-验收用例与截图) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.8、3.1–3.6、4.2、5；[采购开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 阶段五与决定 #5；[S19 报告](../S19-audit-safety-repairs/report.md)；[S23 报告](../S23-upgrade-preflight-recovery/report.md)；[S28 报告](../S28-synthetic-acceptance-benchmarks/report.md)；[S33 规格/报告](../S33-fortnight-split-weekly-publish/spec.md) |
| 前置 | 采购阶段一至阶段四全部 13 个切片（S26–S38，1A/1B/1C/2A/2B/2C/3A/3B/4A/4B/4C/4D/4E）均已实现，最新迁移头为 `0022`，既有全量 Chrome E2E 为 699/699 通过 |

## 1. 目标与范围边界

在**零数据库迁移（复用 `0022`）、零改动 `RosterGrid.tsx`、保持 `head_nurse` PC 侧边栏严格 8 项、严守隔离合成环境（绝不访问本机 PostgreSQL `5432`、不读 `.env`/`D:\LLM\密钥`、不调用真实 LLM API）**的前提下，完成采购阶段五收口交付 `S39 集成验收与最终交付`：

1. **80 人同一外科大科 4 个病区联合求解 ≤120 秒专项观测与回归验证（PRD §17.8）**：
   - 复用/扩展 S28 的 80 人四病区（`SURG-1..4`，每区 20 人）合成基准来源契约，明确标注 `source: "synthetic_dev_benchmark"`、`source_kind: "dev_synthetic_assumption"`、`synthetic_dev_fixture: true`，并与 PRD §17.9 院方追加正式输入及合同计时起止点严格区分；
   - 固定 7 点计时边界（`parse_and_validate_s`、`model_compile_s`、`first_feasible_wall_s`、`solver_wall_s`、`diagnose_wall_s`、`independent_check_s`、`end_to_end_wall_s`），串行运行真实引擎求解器（`workers=8, seed=0, time_limit_s=120.0`），并经同构公开联合求解 API 快照校验确保引擎与 API 口径零漂移；
   - 覆盖 PRD §17.8 全部共享约束：夜班间隔 ≥48 小时（`T05 min_shift_interval`）、自然月夜班 ≤8 次含外部已发布夜班扣重（`T06 window="month"`）、单日工时上限 ≤720 分钟（`T06 basis="minutes", window="day"`）、逐病区与大科内最低在岗底线（`T02`）及大科负荷均衡（`T14 dept_balance`）、1:2 带教配比与实习生不计覆盖（`T08` + `counts_for_coverage=False`）、孕哺区间禁忌（`T03` 禁排 `N`/`T2`）及 Route A 听班；
   - 要求独立校验硬规则 **0 违反**（`independent_hard_violations == 0`、`publishable == True`）、逐日逐病区覆盖之和等于大科汇总覆盖（`coverage_aggregate_consistent == True`）且端到端总墙钟 **≤ 120 秒**；
   - 固化结构化观测产物 `docs/results/s39-surgical80-4wards-observation.json` 及自动化回归测试 `api/tests/test_s39_surgical80_observation.py`。
2. **PRD §17.8 六类真实 Chrome 验收截图证据包与防脏树契约**：
   - 新增专用真实 Chrome 验收脚本 `web/e2e/s39-procurement-acceptance-evidence.mjs` 并接入 `web/e2e/run.mjs`，在隔离合成环境（`tools/dev/e2e_env.py` + 真实无头 Chrome）真实走通并采集 6 类规定截图（落盘至 `docs/specs/S39-stage5-integration-acceptance/screenshots/`）：
     1. `01-rules-config-priority.png`：规则配置、参数治理与固定优先顺序展示
     2. `02-manual-and-smart-solve.png`：手工排班与一键智能排班抽屉
     3. `03-violations-and-preference-explain.png`：排班结果、冲突告警与未满足偏好解释
     4. `04-mobile-nurse-preference-and-roster.png`：移动端 390px 护士意愿提交与生效班表（脱敏零泄露、0px 水平溢出）
     5. `05-head-nurse-draft-and-approval.png`：护士长草稿编辑与审批流转抽屉
     6. `06-procurement-end-to-end-summary.png`：护理部看板 / 分级听班 / 工时夜班费 / 五维组织报表全链贯通总览
   - **关键防脏树约定（沿用 S33 教训）**：常规运行（含 `node web/e2e/run.mjs`、`commit_gate.py verify` 与 CI）默认将截图写入 `os.tmpdir()` 并断言每张 PNG 非空且魔数合法；仅在显式设置 `NSCHED_UPDATE_SCREENSHOTS=1` 时覆写 `docs/specs/S39-stage5-integration-acceptance/screenshots/*.png`，绝不污染 Git 工作树。
3. **S19 安全部署前置 + S23 升级恢复演练（`0022`）+ 原性能/单班回归复核**：
   - 新增自动化复核测试 `api/tests/test_s39_deployment_readiness_audit.py`，验证：
     - `0022` 为唯一 Alembic head（零新增迁移）；`public` schema 中无 RLS 表集合严格等于精确 5 表白名单 `{"alembic_version", "tenant", "app_user", "user_ward", "api_token"}`（且 `nsched_app` 对 4 张预认证身份表无写权限），其余全部 51 张业务表均启用 `ENABLE ROW LEVEL SECURITY`（`relrowsecurity = true`）且至少存在 1 条策略，`nsched_app` 满足 `rolbypassrls = false`、`rolsuper = false`、非任何 `public` 表属主（`tableowner != 'nsched_app'`），空 GUC 下逐表 fail-closed 恒返 0 行；
     - S19 隐私加密无密钥 fail-closed 拒绝；
     - S23 `upgrade_preflight`（`HEAD_REVISION == "0022"`）与 `upgrade_rehearsal`（`0007 -> 0022` 升级/备份恢复密文保真/全量有状态降级拒绝含 `0022 -> 0021`/发送恢复/临时实例销毁）全绿；
     - S05 AC-09 静态检查（`save_rule_set` 调用入口白名单）0 违规；
     - `head_nurse` PC 侧边栏严格 8 项、`RosterGrid.tsx` 零改动；
   - 复核 200 人虚拟滚动 `p95 <= 33ms`（`grid-200.mjs` 随全量 `run.mjs` 执行）、原 50/100 人引擎基线（`engine/tests/perf/test_perf.py`）与历史单班/路线 A 交叉验证回归（`engine/tests/property/test_cross_validation.py`、`engine/tests/test_multi_assignment_route_a.py`）无退化。
4. **阶段五总验收交付报告与外部依赖诚实边界**：
   - 产出 `docs/specs/S39-stage5-integration-acceptance/report.md`，汇总采购 14 切片（S26–S39）总台账、6 类 Chrome 截图索引、80 人专项观测指标、S19/S23（`0022`）与全量回归数据，并严格区分「已通过合成全链验收项」与「PRD §17.9 / S06 / S09 / S11 / S12 外部依赖与真实试点前置边界」。

### 明确非目标（Out of Scope）

- **不新增或修改任何数据库迁移文件**（Alembic head 严格保持 `0022`）；
- **不修改 `web/src/components/RosterGrid.tsx`**，不新增 `head_nurse` PC 侧边栏一级菜单项（严格保持 8 项）；
- **不执行真实院方现场联调、真实微信小程序主体认证、真实 HR/门禁/绩效实网对接或真实生产环境部署**（均按 PRD §17.9 与 S06/S09/S11/S12 外部依赖边界诚实留白，不声明 `production_ready: true`）；
- **不调用真实 LLM API，不访问本机 PostgreSQL `5432`，不读取 `.env` 或 `D:\LLM\密钥`，不执行 `git push`**。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S39-Q1 | **保留 S28 `build_surgery80_multi_ward_scenario()` / `build_surgery80_probe_case()` 零破坏兼容，在其旁新增 `build_surgical80_s39_joint_problem()` 与 `observe_surgical80_4wards()`**。新构造器复用 4 个外科病区（`SURG-1..4`，每区 20 人、共 80 人）与跨午夜班种拓扑，显式开启孕哺受限护士（每区 1 名 N2，共 4 名在窗内禁排 `N`/`T2`）、大科总量下限（`department_total_floor`）、逐病区 `T02` + `T14 dept_balance`、同病区 `T08` 1:2 带教容量、实习生 `counts_for_coverage=False`、48h 夜班间隔、自然月 ≤8 夜班（含外部已发布夜班与 `replaced_assignment_ids` 去重）及单日 720 分钟上限。 | 不破坏 S28 既有基准快照与单测指纹，同时在 S39 完整覆盖 PRD §17.8 规定的全部 6 类共享约束。 |
| S39-Q2 | **80 人观测产物强制携带双层来源标识与显式计时边界说明**。`docs/results/s39-surgical80-4wards-observation.json` 同时记录 `source: "synthetic_dev_benchmark"`、`source_kind: "dev_synthetic_assumption"`、`synthetic_dev_fixture: true`、`hospital_formal_acceptance: false`，并逐项定义 7 个计时起止点（从 `parse_problem` 开始至独立校验 `evaluate_schedule` 结束，总墙钟 `end_to_end_wall_s` 涵盖解析 + 编译 + 求解 + 诊断 + 独立校验，门槛 `<= 120.0s`）。 | 严格遵守技术评审决定 #5 与 PRD §17.9：研发期合成观测明确边界，绝不冒充院方追加正式输入或合同签字。 |
| S39-Q3 | **引擎 80 人全量求解观测 + API 公开联合求解同构快照双轨验证**。独立 CLI `tools/dev/observe_s39_surgical80_4wards.py` 串行跑完整 80 人 × 14 天真实 CP-SAT 求解并落盘 JSON；`api/tests/test_s39_surgical80_observation.py` 既校验固化 JSON 契约与执行引擎快验，又在隔离临时 PostgreSQL 上通过公开 `POST /api/v1/departments/{department_id}/joint-solve-jobs`（4 病区同构配置：含跨区支援、孕哺、带教、48h/月度夜班治理配置）验证公开 API 快照与引擎模型口径一致、独立校验 0 硬违规。 | 既保证 80 人真实求解 ≤120s 有可复现证据，又证明生产 API 入口与引擎约束语义零漂移，同时避免 pytest 常态测试超时。 |
| S39-Q4 | **六类真实 Chrome 截图脚本遵循「默认 `tmpdir` + `NSCHED_UPDATE_SCREENSHOTS=1` 显式刷图」防脏树机制**。`web/e2e/s39-procurement-acceptance-evidence.mjs` 复用 `e2e_env.py` 既有合成夹具（含 `head_nurse`、`nurse`、`nursing_dept`、`s33`/`s35`/`s36`/`s37`/`s38`），常规运行把 6 张 PNG 写入 `path.join(os.tmpdir(), "nsched-s39-screenshots")` 并校验 PNG 8 字节魔数与文件体积 > 5000 字节；仅在设置 `NSCHED_UPDATE_SCREENSHOTS=1` 时更新仓库内 `docs/specs/S39-stage5-integration-acceptance/screenshots/01..06-*.png`。 | 吸取 S33 经验，确保 `commit_gate.py verify` 与 CI 重复执行 `run.mjs` 时工作树保持 100% 干净。 |
| S39-Q5 | **全库 RLS 审计采用元数据动态枚举（`pg_tables`/`pg_class`/`pg_policies`/`pg_roles`）与精确 5 表白名单双向校验**。在隔离 `0022` 库中双向断言：`public` schema 下 `relrowsecurity = false` 的表集合**严格等于** `{"alembic_version", "tenant", "app_user", "user_ward", "api_token"}`（`0001` 4 张预认证身份表仅允许 `nsched_app` 只读，无写权限）；其余全部 51 张业务表逐一断言 `relrowsecurity = true`、`policy_count >= 1`；同时断言 `nsched_app` 为非超级用户、`rolbypassrls = false`、非任何 `public` 表属主（`tableowner != 'nsched_app'`，与既有 `SECURITY DEFINER` 依赖 owner 绕过 RLS 的 `0001`–`0022` 架构一致），并以 `nsched_app` 空 GUC 实测 51 张业务表 `SELECT count(*) == 0`。 | 彻底杜绝手工维护表清单漏检任何 S03–S38 业务表，同时与零新迁移复用 `0022` 架构 100% 对齐。 |
| S39-Q6 | **总验收报告严格实行「合成全链已验 vs 外部依赖留白」双栏透明披露**。交付台账按 14 个采购切片逐项索引真实代码/测试/产物证据，对 PRD §17.9 未给定院方口径以及 S06（AI 访谈实测）、S09（工作台 AI）、S11（微信小程序国内主体资质）、S12（生产部署与真实试点）逐一单列前置依赖与现状，不越界承诺。 | 落实 `constitution.md` 诚实汇报原则与 S19/S23 既有边界。 |

---

## 3. 可测试验收标准（AC-01 ~ AC-07）

### AC-01：80 人四病区外科大科联合求解 ≤120 秒专项观测与产物固化
- **来源契约与共享约束全覆盖**：
  - `build_surgical80_s39_joint_problem()` 构造同一外科大科（`DEPT-SURGERY`）下 4 个病区（`SURG-1`、`SURG-2`、`SURG-3`、`SURG-4`，每区 20 人，共 80 人 × 14 天），显式包含：
    1. 跨病区支援白名单（`support_ward_ids`）；
    2. 逐病区最低在岗与大科内总在岗底线（`T02` per-ward + department aggregate floor）及大科负荷均衡优先层（`T14 priority="dept_balance"`）；
    3. 1:2 同病区带教容量（`T08 mode="mentor", max_mentees_per_mentor=2`）与实习生不计覆盖（`counts_for_coverage=False`）；
    4. 孕哺区间禁忌（至少 4 名孕哺护士在窗内通过 `T03 ranges` 禁排 `N`、`T2`）；
    5. 夜班间隔 ≥48 小时（`T05 kind="min_shift_interval", min_interval_hours=48`）；
    6. 自然月夜班 ≤8 次（`T06 window="month", max=8, include_external_published_nights=True` 含外部已发布夜班与 `replaced_assignment_ids` 去重）；
    7. 单日有效工时上限 ≤720 分钟（`T06 basis="minutes", window="day", max=720`）及 Route A 备班/二值听班；
  - 产物显式标注 `source: "synthetic_dev_benchmark"`、`source_kind: "dev_synthetic_assumption"`、`synthetic_dev_fixture: true`、`hospital_formal_acceptance: false`，并在 `timing_boundary_note` 中说明 7 点计时起止定义与 PRD §17.9 院方追加正式口径的区别。
- **串行实测门槛与独立校验**：
  - 通过 `tools/dev/observe_s39_surgical80_4wards.py` 串行执行真实引擎求解器并落盘 `docs/results/s39-surgical80-4wards-observation.json`，必须满足：
    - `status in ("optimal", "feasible", "time_limit")` 且 `publishable is True`；
    - 独立校验 `evaluate_schedule(..., oncall_assignments=..., ward_assignments=...)` 硬违规数 `independent_hard_violations == 0`；
    - 逐日 4 病区在岗覆盖之和严格等于大科在岗覆盖总量（`coverage_aggregate_consistent is True`）；
    - 端到端总墙钟 `timing_points_s.end_to_end_wall_s <= 120.0`（且包含全部 7 个非负计时键）；
    - 孕哺护士在禁忌区间内 `N`/`T2` 排班次数严格为 `0`，实习生均满足同病区同班 `1:2` 带教覆盖且未计入在岗底线。

### AC-02：80 人观测契约与同构公开联合求解 API 回归测试
- 新增 `api/tests/test_s39_surgical80_observation.py`，验证：
  - `docs/results/s39-surgical80-4wards-observation.json` 存在、schema 合法、来源标注完整、`staff_count == 80`、`len(wards) == 4`、`independent_hard_violations == 0`、`publishable is True`、`coverage_aggregate_consistent is True`、`timing_points_s["end_to_end_wall_s"] <= 120.0`，且 6 类共享约束均在 `verified_shared_constraints` 中记录为通过；
  - 在隔离临时 PostgreSQL（`0022`）上构造同一外科大科 4 病区同构拓扑（含跨区支援授权、孕哺限制、实习生与带教资质、48h 夜班间隔/月度 ≤8 夜班/单日工时治理配置），经公开 `POST /api/v1/departments/{department_id}/joint-solve-jobs` 入队并由 `Worker` 真实求解落库，断言 4 病区产出版本均通过独立校验 `hard_violations == 0`、`publishable is True`，且公开快照正确注入 `T02`/`T03`/`T05(48h)`/`T06(month+day)`/`T08(1:2)`/`T14(dept_balance)`。

### AC-03：PRD §17.8 六类真实 Chrome 验收截图证据包与防脏树保障
- 新增 `web/e2e/s39-procurement-acceptance-evidence.mjs` 并接入 `web/e2e/run.mjs`，在真实无头 Chrome 中采集并验证 6 类规定截图：
  1. `01-rules-config-priority.png`：`#/rules` 展示规则分组、S29 治理参数/开关与固定优先顺序（无开放改序控件）；
  2. `02-manual-and-smart-solve.png`：`#/workbench` 展示手工排班网格与一键智能排班抽屉（`SmartSolveDrawer` 打开状态）；
  3. `03-violations-and-preference-explain.png`：`#/workbench` 展示排班结果、实时冲突告警标识及未满足偏好/排班依据解释面板；
  4. `04-mobile-nurse-preference-and-roster.png`：移动视口 `390×844` 下 `nurse` 登录 `#/mobile` 展示意愿提交入口与已发布生效班表，断言 `scrollWidth <= innerWidth + 1`（0px 水平溢出）且页面文本及响应零泄露 `paid_minutes`/夜班费/职级薪酬/他人敏感信息；
  5. `05-head-nurse-draft-and-approval.png`：`#/workbench` 下 `head_nurse` 展示草稿编辑态与审批流转抽屉（`ApprovalPanel` 打开状态，中文状态与记录完整）；
  6. `06-procurement-end-to-end-summary.png`：依次验证 `#/dept-dashboard`、`#/oncall`、`#/hours-payroll`、`#/org-reports` 四个阶段四模块均可正常加载且无错误，并采集全链贯通总览截图（`#/org-reports` 汇总视图或 `#/dept-dashboard`）。
- **防脏树与字节有效性断言**：
  - 未设置 `NSCHED_UPDATE_SCREENSHOTS=1` 时，6 张截图全部写入 `path.join(os.tmpdir(), "nsched-s39-screenshots")`，绝不写入或修改 `docs/specs/S39-stage5-integration-acceptance/screenshots/`；
  - 设置 `NSCHED_UPDATE_SCREENSHOTS=1` 时，6 张截图落盘至 `docs/specs/S39-stage5-integration-acceptance/screenshots/`；
  - 两种模式下均逐张断言文件存在、前 8 字节等于 PNG 魔数 `\x89PNG\r\n\x1a\n` 且文件体积 > 5000 字节；
  - 全程 `0 console.error`、`0 pageerror`、`0 unexpected 4xx/5xx`，桌面 `1440×900` 与移动 `390×844` 均 0px 水平溢出。

### AC-04：S19 安全前置、`0022` 零迁移守卫与全库双层 fail-closed RLS 审计
- 新增 `api/tests/test_s39_deployment_readiness_audit.py`，在隔离临时 PostgreSQL（升级至 `0022`）上断言：
  - Alembic 迁移目录唯一头为 `0022`（S39 零新增迁移）；
  - 动态查询 `pg_tables` + `pg_class` + `pg_policies` + `pg_roles`：
    - `public` schema 中 `relrowsecurity = false` 的表集合**严格等于**精确 5 表白名单 `{"alembic_version", "tenant", "app_user", "user_ward", "api_token"}`（且 `nsched_app` 对 4 张预认证身份表不具备 `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE` 写权限）；
    - 其余全部 51 张业务表逐一满足 `relrowsecurity = true` 且 `policy_count >= 1`；
    - 运行时应用角色 `nsched_app` 满足 `rolbypassrls = false`、`rolsuper = false` 且非任何 `public` 表属主（`tableowner != 'nsched_app'`）；
  - 以 `nsched_app` 角色直连且未设置任何 `app.*` GUC 时，对全部 51 张业务表逐一执行 `SELECT count(*)` 严格返回 `0`（fail-closed 零泄露）；
  - S19 隐私加密在缺少活跃密钥或密钥集为空时 `PrivacyCipher.assert_can_seal()` 抛出 `ApiError`（fail-closed，不静默退化为明文）。

### AC-05：S23 `0022` 升级预检与隔离合成恢复演练复核
- `upgrade_preflight.HEAD_REVISION == "0022"` 且 `upgrade_preflight.REVISIONS` 完整覆盖 `0007..0022`；
- `api/tests/test_upgrade_preflight.py` 与 `api/tests/test_upgrade_rehearsal.py` 全部通过（覆盖 `0007 -> 0022` 升级、维护、备份恢复密文保真、含 `0022 -> 0021` 在内的全量有状态降级拒绝、AI 发送恢复重试、`cleanup: removed`、`production_ready: false`）。

### AC-06：核心不变量、原性能基线与全量回归无退化
- **S05 AC-09 静态检查**：AST 扫描 `api/src/nsched_api/`，`save_rule_set` 仅在精确 3 个白名单模块（`domain/proposals.py`、`routes/templates.py`、`routes/rule_sets.py`）内调用，0 违规；
- **前端结构不变量**：
  - `web/src/App.tsx` 中 `PAGES`（`head_nurse` PC 侧边栏）严格 **8 项**（单元测试/静态断言 + Chrome E2E 实测）；
  - `web/src/components/RosterGrid.tsx` 在 S39 提交中零改动；
- **性能与历史回归**：
  - 全量 Chrome E2E `node web/e2e/run.mjs` 全绿通过（既有 699 项 + S39 验收项），其中 `grid-200.mjs` 200 人桌面虚拟滚动 `p95 <= 33ms`；
  - 原 50/100 人引擎性能基线（`engine/tests/perf/test_perf.py`）与历史单班/路线 A 随机交叉验证（`engine/tests/property/test_cross_validation.py`、`engine/tests/test_multi_assignment_route_a.py`）全部通过无退化。

### AC-07：阶段五总验收交付报告与 §17.9 外部依赖边界
- 产出 `docs/specs/S39-stage5-integration-acceptance/report.md`，必须包含：
  1. 采购阶段一至五全部 14 切片（S26–S39）交付总台账（切片号、阶段项、迁移版本、核心产物、验收状态）；
  2. PRD §17.8 六类真实 Chrome 截图证据索引表（文件名、对应要求、视口、断言摘要、复现命令）；
  3. 80 人四病区外科大科联合求解专项观测汇总表（引用 `docs/results/s39-surgical80-4wards-observation.json`，明确标注合成基准来源与计时起止点）；
  4. S19/S23（`0022`）安全恢复审计、S05 AC-09、200 人滚动 `p95`、50/100 人引擎基线与全量 E2E 汇总；
  5. 明确分离「已通过合成全链验收项」与「PRD §17.9 / S06 / S09 / S11 / S12 外部依赖与真实试点前置边界」（包含待院方确认口径、院内 HR/门禁/绩效实网联调环境、微信小程序国内主体资质、真实模型评估与生产密钥/备份托管前提）。
