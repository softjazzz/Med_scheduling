# S29（2A）护理部锁定模板、冬夏基准、规则开关授权与护理规则芯片 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-25
- **提交链**：
  - `d146a62`（`--mode docs`）：S29 规格三件套定稿（独立审计 `0 P1 / 0 P2`）
  - `af8b597`（`--mode focused`）：T1–T4 迁移 `0014`、S23 演练同步、冬夏基准、护理部锁定模板 CRUD/同步与病区锁守卫（独立审计 `0 P1 / 0 P2 / 1 P3`）
  - `2630952`（`--mode focused`）：T5 规则开关分级授权、多院区确定性继承与只读软目标顺序（独立审计 `0 P1 / 0 P2`）
  - 本次提交（`--mode focused`）：T6–T8 前端模板锁与冬夏基准、规则开关授权面板、12 项护理规则芯片、4 元组转班构建器、真实 Chrome 桌面+390px 验收与收口报告（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-07）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01 / AC-02**（模板锁定与受控同步） | 迁移 `0014_s29_templates_rules_governance.py` 新增 `hospital_shift_template`（同租户复合 FK + 双层 fail-closed RLS）与受控 `SECURITY DEFINER` 函数 `sync_hospital_shift_template_to_wards`（不放宽 `nursing_dept` 对 `shift_type`/`ward` 写 RLS）；病区改锁定字段返 `403 TEMPLATE_FIELD_LOCKED`；私有班种可自由维护；同步破坏规则返 `409 RULES_WOULD_BREAK` 原子回滚 | `api/tests/test_s29_templates_and_governance.py`（14/14 passed） |
| **AC-03**（冬夏基准与休假绩效锁） | `shift_type` 扩展 10 列，`domain/{config,snapshot,rosters}.py` 与 `routes/rosters.py` 统一贯通 `validate_winter_summer_schedule`、`effective_shift_segments`（含跨年区间）、`validate_perf_eligibility`（休假类 `perf_eligible` 锁 `false`）与按日解析 `engine_shift(..., on_date=...)`；`nurse` 读取剥离 4 个薪酬/绩效字段 | `api/tests/test_s29_templates_and_governance.py` + `test_config.py` + `test_staff_pregnancy_privacy.py` |
| **AC-04**（规则开关分级授权与多院区继承） | `rule_governance_switch` 表与 `domain/rule_governance.py` / `routes/rule_governance.py` 实现 4 硬开关 + 5 可调参数、`NEVER_DELEGATABLE_KEYS`、`tenant -> sorted(other campuses) -> primary campus -> department -> ward` 确定性继承、五角色/白名单鉴权、`Idempotency-Key` + OCC 冲突、`before`/`after` 审计留痕、只读 `soft_objective_order` 与 `nurse` 脱敏 | `api/tests/test_s29_templates_and_governance.py` + `test_org_rls.py` + `test_ai.py`（46/46 passed） |
| **AC-05**（S23 预检与降级守卫） | `upgrade_preflight.py` 升至 `HEAD_REVISION="0014"`；`upgrade_rehearsal.py` 同步 `upgraded_to_0014`、新增 `rehearsal_down_0014` 并修正 `rehearsal_down_0013` 链式降级；存在模板/开关/夏令数据时阻断 `0014 -> 0013` 回滚 | `api/tests/test_upgrade_preflight.py`（32/32）+ `test_upgrade_rehearsal.py`（6/6） |
| **AC-06**（T6 班种与模板锁前端） | `ShiftTypes.tsx` 展示护理部锁定徽标、锁定字段只读与 4 字段 PATCH、禁用停用、独立夏季时段标签（`夏季时段1开始`/`夏季时段1结束`/`再加一个夏季时段`，零破坏既有 `.shift-editor` 选择器）、休假绩效自动锁定 `false`、`nurse` 脱敏视图 | `web/e2e/s29-templates-governance.mjs`（30/30 passed）+ `web/e2e/run.mjs`（536/536 passed） |
| **AC-07**（T7 规则开关、软目标与 12 芯片前端） | `rulePresets.ts` / `RulePresetChips.tsx` 实现 12 项护理规则芯片（芯片 #6 无 `shifts`，芯片 #10 必填 `meta.reason`）；`ShiftTransitionBuilder.tsx` 实现 4 元组 `T05.forbid`/`T05.sequence` 构建器；`Rules.tsx` 顶部只读 3 级软目标提示条无改序控件，治理开关编辑权严格由后端 `can_edit_ward_governance` 驱动 | `npm run build` + `vitest`（5 files, 24/24 passed）+ `s29-templates-governance.mjs`（1440px + 390px 0px 溢出）+ `run.mjs`（536/536 passed） |

## 2. 验证范围与未跑项说明

- **已执行并通过**：
  - `engine`：`ruff check`、`ruff format --check`、`pyright`（0 errors）
  - `api`：`ruff check`、`ruff format --check`、`pyright`（0 errors）；专项测试覆盖 `test_s29_templates_and_governance.py`、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py`、`test_ai_send_migration.py`、`test_org_rls.py`、`test_config.py`、`test_multi_assignment_roundtrip.py`、`test_multi_assignment_publishing_guard.py`、`test_staff_pregnancy_privacy.py`、`test_s28_stage1_and_demo_seeds.py`、`test_ai.py`
  - `web`：`tsc -b`、`vitest run`（24/24）、`vite build`、真实 Chrome `s29-templates-governance.mjs`（桌面 1440px + 移动 390px，30/30）与全量 `run.mjs` 回归（536/536）
- **未执行项（诚实声明）**：
  - 本切片采用 `--mode focused` 受控提交，未执行 `tools/check.ps1` 全量门禁（engine 全量 632、API 全量 593+ 与 WSL `DSH-Ubuntu-D` harness）；全量门禁留待阶段二（2A+2B+2C）统一收口执行。
  - 未推送远程仓库、未合入主分支、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
