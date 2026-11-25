# S29（2A）护理部锁定模板、冬夏基准、规则开关授权与护理规则芯片 — 任务清单

| 编号 | 任务 | 对应 AC | 对应测试 / 证据 |
|---|---|---|---|
| **T1** | 编写迁移 `0014_s29_templates_rules_governance.py`（`hospital_shift_template` 与 `rule_governance_switch` 同租户复合外键、`shift_type` 10 列扩展、双层 RLS 含 `UPDATE` 的 `USING`+`WITH CHECK`、受控 `SECURITY DEFINER` 函数 `sync_hospital_shift_template_to_wards` 与有状态 `0014 -> 0013` 降级守卫） | AC-01, AC-02, AC-04, AC-05 | `api/tests/test_s29_templates_and_governance.py`（RLS + 同步函数 + 降级拒绝用例） |
| **T2** | 更新 `api/src/nsched_api/upgrade_preflight.py`（`HEAD_REVISION="0014"`）与 `tools/dev/upgrade_rehearsal.py`（同步 `upgraded_to_0014` 与备份还原断言、新增 `rehearsal_down_0014`、修正 `rehearsal_down_0013` 先 `downgrade(db, "0013")` 再验拒绝） | AC-05 | `api/tests/test_upgrade_preflight.py` + `upgrade_rehearsal.py` 实跑报告 |
| **T3** | 扩展 `domain/config.py`、`domain/snapshot.py`、`domain/rosters.py` 与 `routes/rosters.py`（`SHIFT_COLUMNS`、`validate_winter_summer_schedule`、`effective_shift_segments` 统一贯通快照与班表冻结、`validate_perf_eligibility`） | AC-01, AC-03 | `api/tests/test_s29_templates_and_governance.py`（冬夏快照/手工冻结一致 + 已发布历史与统计冻结用例） |
| **T4** | 实现 `routes/shift_templates.py` 与扩展 `routes/shift_types.py`（护理部模板 CRUD + 受控同步 + `ensure_rules_still_valid` 409 回滚、病区 `403 TEMPLATE_FIELD_LOCKED` 锁定守卫、私有班种自由度与 `nurse` 4 字段脱敏/模板接口 403），挂载路由至 `app.py` | AC-01, AC-02, AC-03 | `api/tests/test_s29_templates_and_governance.py` + 既有 `api/tests/test_shift_types.py` 全通 |
| **T5** | 实现 `domain/rule_governance.py` 与 `routes/rule_governance.py`（4 硬开关 + 5 核心参数确定性继承含多院区主院区优先、角色/范围/白名单授权守卫、`nurse` 脱敏与 scope 403、审计留痕、只读固定软目标顺序），挂载路由至 `app.py` | AC-04 | `api/tests/test_s29_templates_and_governance.py`（分级授权、多院区继承、白名单、`nurse` 脱敏与固定顺序用例） |
| **T6** | 扩展 `web/src/api/types.ts` 与升级 `web/src/pages/ShiftTypes.tsx`（模板锁徽标与锁定字段只读禁用、私有班种全字段与休假绩效自动锁定、夏季时段独立标签避开 E2E 冲突、`nurse` 视图脱敏与冬夏时段展示） | AC-06 | `web/tests/` 浏览器 E2E（桌面 + 390px 零溢出）+ 既有 `web/e2e/run.mjs` S15 回归 |
| **T7** | 实现 `web/src/components/rule-editor/rulePresets.ts`（含芯片 #6 不传 `shifts`、芯片 #10 必填 `meta.reason`）、`RulePresetChips.tsx`、`ShiftTransitionBuilder.tsx` 并升级 `web/src/pages/Rules.tsx` 与 `RuleEditor.tsx`（12 护理规则芯片、4 元组班序衔接禁令器、只读固定软目标顺序提示条、独立权限控制的硬规则治理开关面板） | AC-07 | 前端单测（12 芯片 + 4 元组编译器）+ 真实浏览器 E2E（桌面 + 390px 零溢出）+ 既有 `web/e2e/run.mjs` S13/S24/S25 回归 |
| **T8** | 全量回归验证与 S29 完成报告（`docs/specs/S29-templates-rules-governance/report.md`） | AC-01..AC-07 | API 全量、S23 演练、Web 构建与浏览器 E2E 全通证据 |
