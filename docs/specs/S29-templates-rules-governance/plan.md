# S29（2A）护理部锁定模板、冬夏基准、规则开关授权与护理规则芯片 — 实施计划

引用：[系统架构](../../design/architecture.md) 3 / 4 / 7、[SaaS 融合蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) 四.4 / 六、[S27 实施计划](../S27-org-staff-authorization/plan.md)、[院方采购场景开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 2A。本文只写本切片增量（已吸收第 1 轮审计 3 P1 / 5 P2 / 2 P3）。

---

## 1. 数据库迁移与 S23 同步（`0014_s29_templates_rules_governance.py`）

### 1.1 迁移 `0014`（`down_revision = "0013"`）
1. **新增 `hospital_shift_template` 表**：按 `spec.md` §3.1 建表，设 `UNIQUE (tenant_id, id)`、`UNIQUE (tenant_id, code)` 与同租户复合外键 `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`、`FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)`；启用 RLS 并授予 `nsched_app` `SELECT, INSERT, UPDATE`（无 `DELETE`）：
   - `org_hospital_shift_template_select`：`FOR SELECT USING (tenant_id = app_current_tenant())`
   - `org_hospital_shift_template_insert`：`FOR INSERT WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept')`
   - `org_hospital_shift_template_update`：`FOR UPDATE USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept') WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept')`
2. **扩展 `shift_type` 表**：
   - 追加列：`template_id uuid`、`template_version integer`、`note text`、`summer_segments jsonb`、`winter_summer_schedule jsonb`、`is_night boolean NOT NULL DEFAULT false`、`night_allowance_eligible boolean NOT NULL DEFAULT false`、`overtime_eligible boolean NOT NULL DEFAULT false`、`perf_eligible boolean NOT NULL DEFAULT true`、`perf_group text`；
   - 新增同租户复合外键：`FOREIGN KEY (tenant_id, template_id) REFERENCES hospital_shift_template (tenant_id, id)`；
   - 新增部分索引：`CREATE INDEX shift_type_template_idx ON shift_type (tenant_id, template_id) WHERE template_id IS NOT NULL`。
3. **新增 `rule_governance_switch` 表**：按 `spec.md` §3.3 建表，设 `UNIQUE (tenant_id, scope_level, scope_id)` 与同租户复合外键 `FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)`；启用 RLS 并授予 `nsched_app` `SELECT, INSERT, UPDATE`（无 `DELETE`）：
   - `org_rule_governance_select`：`FOR SELECT USING (...)`（按 `tenant_id = app_current_tenant()` 且 `nursing_dept` / `tenant` / 各层级 `ANY(app_read_*_ids())`）；
   - `org_rule_governance_insert`：`FOR INSERT WITH CHECK (tenant_id = app_current_tenant() AND (app_actor_role() = 'nursing_dept' OR (app_actor_role() = 'head_nurse' AND scope_level = 'ward' AND scope_id = ANY(app_write_ward_ids()))))`；
   - `org_rule_governance_update`：同时声明 `USING (...)` 与 `WITH CHECK (...)`，条件同上。
4. **新增受控 `SECURITY DEFINER` 同步函数（P1-1）**：
   - `sync_hospital_shift_template_to_wards(p_template_id uuid, p_ward_ids uuid[] DEFAULT NULL) RETURNS TABLE (ward_id uuid, action text)`
   - 属性：`LANGUAGE plpgsql SECURITY DEFINER SET search_path = public`，执行 `REVOKE ALL FROM PUBLIC; GRANT EXECUTE ON FUNCTION sync_hospital_shift_template_to_wards(uuid, uuid[]) TO nsched_app;`；
   - 安全守卫：直接读取 `app_current_tenant()` 与 `app_actor_user_id()`，在 `app_user` 中核验 `id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'`（否则 `RAISE EXCEPTION ... USING ERRCODE = '42501'`）；核验 `p_template_id` 属于 `v_tenant`；
   - 执行逻辑：若 `p_ward_ids` 非空则先校验全部 `ward_id` 均属于 `v_tenant`（否则报错），否则取本租户中已关联该 `template_id` 且未归档的病区列表；按 `ORDER BY w.id FOR UPDATE` 固定锁序锁住目标 `ward` 行；对每病区：
     - 若存在 `template_id = p_template_id AND archived_at IS NULL` 的行：仅覆写全部锁定字段与 `template_version = tmpl.version`，递增 `shift_type.version = version + 1`，保留病区自定义 `display_name`/`color`/`note`/`sort_order`，返回 `(wid, 'updated')`；
     - 否则若存在同 `code` 且 `template_id IS NULL` 的私有班种（无论归档与否或未归档冲突）：`RAISE EXCEPTION 'SHIFT_CODE_CONFLICT:%', wid USING ERRCODE = '23505'`（API 层映射为 `409 SHIFT_CODE_CONFLICT`）；
     - 否则按模板插入新 `shift_type`（`id = gen_random_uuid()` 或由传入/生成 UUID），返回 `(wid, 'created')`；
     - 对所有实际发生 `created`/`updated` 的病区执行 `UPDATE ward SET config_version = config_version + 1 WHERE id = wid AND tenant_id = v_tenant`。
5. **有状态降级守卫（`0014 -> 0013`）**：
   - 在事务内按固定锁序执行 `LOCK TABLE rule_governance_switch, shift_type, hospital_shift_template IN ACCESS EXCLUSIVE MODE`；
   - 若存在任意 `hospital_shift_template` 行、任意 `rule_governance_switch` 行，或 `shift_type` 存在任一 2A 扩展列非默认值（`template_id IS NOT NULL OR template_version IS NOT NULL OR note IS NOT NULL OR summer_segments IS NOT NULL OR winter_summer_schedule IS NOT NULL OR is_night OR night_allowance_eligible OR overtime_eligible OR NOT perf_eligible OR perf_group IS NOT NULL`），`RAISE EXCEPTION` 拒绝降级；
   - 否则安全删除函数、策略、索引、新列与两张新表，恢复至 `0013`。

### 1.2 S23 预检与演练同步（P1-3）
- `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0014"`，`REVISIONS` 加入 `"0013"` 与 `"0014"`。
- `tools/dev/upgrade_rehearsal.py`：
  - 将 `upgraded_to_0013` 断言同步为 `upgraded_to_0014`（校验 `alembic_version == "0014"`），同步 `backup_restored_to_new_database` 版本断言为 `"0014"`；
  - 在 `refuse_downgrades()` 首位新增 `rehearsal_down_0014`：从 `maintained`（`0014`）还原后插入一条 `hospital_shift_template` 与一条 `rule_governance_switch`，断言 `0014 -> 0013` 被拒绝且原数据完整无损；
  - 修正 `rehearsal_down_0013`：从 `maintained`（`0014`）还原后**先执行 `if self.downgrade(db, "0013"):`**，再插入 1A 数据并断言 `0013 -> 0012` 拒绝；确保 `0012 -> 0011 -> ... -> 0008` 级联演练全通。

---

## 2. 后端领域层与路由增量（`api/src/nsched_api/`）

### 2.1 `domain/config.py`、`domain/snapshot.py`、`domain/rosters.py` 与 `routes/rosters.py`（P2-1 / P3-1）
1. 扩展 `SHIFT_COLUMNS` 覆盖 10 个新列。
2. 新增冬夏时段校验与解析纯函数：
   - `validate_winter_summer_schedule(schedule: Mapping[str, Any] | None, summer_segments: Sequence[Any] | None)`：校验 `MM-DD` 为合法公历月日（通过 `date(2001, m, d)` 拒绝 `"13-45"`、`"02-30"`、`"02-29"` 等无效日期），且 `enabled=True` 时强制 `summer_segments` 非空，否则抛 `422 VALIDATION_FAILED`；
   - `effective_shift_segments(row: Mapping[str, Any], on_date: date | None) -> list[dict[str, Any]]`：当 `enabled=True` 且 `summer_segments` 非空且 `on_date` 落入夏季区间时返回 `summer_segments`，否则返回 `segments`。
3. 统一贯通冬夏时段：
   - `engine_shift(row, *, on_date: date | None = None)` 使用 `effective_shift_segments(row, on_date)`，`domain/snapshot.py::build` 传入 `on_date=period["start_date"]`；
   - `domain/rosters.py` 的 `assignments_from_cells`、`resolve_assignments`、`check_legacy_cells_write_lossless` 以及 `routes/rosters.py` 的 `validate_cells` / `save_manual_version` 均统一通过 `effective_shift_segments(shift, period_start)` 获取生效时段并冻结到 `roster_version.assignments`，消除夏季周期快照与班表冻结分段不一致（P2-1）；
   - 已发布班表统计（`domain/statistics.py`）与历史回读继续读取冻结的 `solve_input.problem` 与 `roster_version.assignments`，确保历史零漂移。
4. 统一绩效底线校验 `validate_perf_eligibility(state: str, tags: Sequence[str], perf_eligible: bool)`：当 `state in ("rest", "leave")` 或 `set(tags) & {"off", "leave", "training", "public_holiday"}` 非空且 `perf_eligible is True` 时抛出 `422 VALIDATION_FAILED`（`path: "perf_eligible"`）。

### 2.2 `routes/shift_types.py` 与新增 `routes/shift_templates.py`（P1-1 / P1-2 / P2-4）
1. `routes/shift_types.py`：
   - `LOCKED_TEMPLATE_FIELDS` 与 `WARD_EDITABLE_TEMPLATE_FIELDS` 常量化；
   - `ShiftFields` / `ShiftPatch` 新增可选扩展字段（`note`, `summer_segments`, `winter_summer_schedule`, `is_night`, `night_allowance_eligible`, `overtime_eligible`, `perf_eligible`, `perf_group`），老请求不传时使用安全默认（休假/休息状态 `perf_eligible` 自动默认 `false`）；
   - `shift_out(row, *, nurse_view: bool = False)`：保留全部既有字段并追加新字段与 `locked_fields`；当 `nurse_view=True`（即 `scope.principal.is_nurse`）时，剥离 `night_allowance_eligible`、`overtime_eligible`、`perf_eligible`、`perf_group`（保留 `paid_minutes` 兼容 `ShiftTypes.tsx`）；
   - `patch_shift_type` 在更新前读取当前行 `template_id`：若非空且 `set(values) & LOCKED_TEMPLATE_FIELDS` 非空，立即抛 `ApiError(403, "TEMPLATE_FIELD_LOCKED", ...)`；
   - `archive_shift_type` 在归档前读取当前行 `template_id`：若非空，抛 `ApiError(403, "TEMPLATE_FIELD_LOCKED", ...)`；
   - `check_with_engine` 在 `summer_segments` 非空时额外以 `summer_segments` 复跑一次引擎结构校验。
2. 新增 `routes/shift_templates.py`（挂载至 `app.py`）：
   - `GET /hospital-shift-templates`（`TenantScope`，显式校验 `if scope.principal.is_nurse: raise ApiError(403, "ROLE_FORBIDDEN", ...)`）；
   - `POST /hospital-shift-templates`（`NursingDeptPrincipal` + `IdempotencyKey`）；
   - `PATCH /hospital-shift-templates/{template_id}`（`NursingDeptPrincipal` + `IdempotencyKey` + `expected_version` + `sync_wards: bool = True`）：更新模板后，若 `sync_wards=True` 则在同一事务内调用 `SELECT ward_id, action FROM sync_hospital_shift_template_to_wards(%s, NULL)`，并对每个受影响病区调用 `ensure_rules_still_valid(conn, wid)`（冲突抛 `409 RULES_WOULD_BREAK` 回滚整个事务）；
   - `POST /hospital-shift-templates/{template_id}/sync`（`NursingDeptPrincipal` + `IdempotencyKey`）：调用 `sync_hospital_shift_template_to_wards(template_id, ward_ids)`，捕获 `SHIFT_CODE_CONFLICT` 映射为 `409 SHIFT_CODE_CONFLICT`，并对受影响病区复跑 `ensure_rules_still_valid`；
   - `POST /hospital-shift-templates/{template_id}/archive`（`NursingDeptPrincipal` + `IdempotencyKey` + `expected_version`）。

### 2.3 新增 `domain/rule_governance.py` 与 `routes/rule_governance.py`（P1-2 / P2-3）
1. `domain/rule_governance.py`：
   - 固化 `SOFT_OBJECTIVE_ORDER`（只读 3 元组）、`DEFAULT_GOVERNANCE`（9 项平台默认值）、`NEVER_DELEGATABLE_KEYS`（3 项硬安全开关）与 `DELEGATABLE_KEYS`（6 项可下放键）；
   - 实现 `resolve_effective_governance(conn, tenant_id, ward_id)`：查询病区拓扑 `(ward_id, department_id, campus_ids)` 与 `department.campus_id`（若有），按确定性顺序合并：`默认 → tenant → sorted(campus_ids - {dept_campus_id}) → dept_campus_id（若非空）→ department → ward`，输出每项的 `value`、`source_level`、`locked_for_ward`、`ward_overridable_keys` 与 `ward_record_version`；
   - 实现 `upsert_scope_governance(...)`：按 `spec.md` §4.3 校验角色、组织归属、乐观版本并发与下放白名单，写入/更新 `rule_governance_switch` 并记录 `audit_event`（`rule_governance.upsert`）。
2. `routes/rule_governance.py`（挂载至 `app.py`）：
   - `GET /rule-governance/soft-objective-order`（任意已认证用户）
   - `GET /wards/{ward_id}/rule-governance`（`ReadScope`：`nurse` 仅返 `{effective: {<k>: <v>}, soft_objective_order}`；非 `nurse` 返回完整视图及 `can_edit_ward_governance`）
   - `GET /rule-governance/scopes/{scope_level}/{scope_id}`（显式拒 `nurse` 返 `403 ROLE_FORBIDDEN`；越范围返 `403 ORG_SCOPE_FORBIDDEN`）
   - `PUT /rule-governance/scopes/{scope_level}/{scope_id}`（严格分级授权 + `IdempotencyKey` + `expected_version`）

---

## 3. 前端工作台增量（`web/src/`，含 P2-5 / P3-2）

1. **`web/src/api/types.ts`**：
   - 扩展 `Me.role` 支持 5 角色；
   - 扩展 `ShiftType` 追加 `template_id`、`template_version`、`locked_fields`、`note`、`summer_segments`、`winter_summer_schedule`、`is_night` 及可选（`nurse` 脱敏时缺省）`night_allowance_eligible?`、`overtime_eligible?`、`perf_eligible?`、`perf_group?`；
   - 新增 `HospitalShiftTemplate`、`RuleGovernanceResponse`、`SoftObjectiveItem` 类型。
2. **`web/src/pages/ShiftTypes.tsx`**：
   - 表格增加来源徽标（`护理部锁定` 带 `LockOutlined` / `病区私有`）、冬夏时段，以及非 `nurse` 视角下的绩效与夜班/夜班费/加班列；
   - 弹窗根据 `draft.template_id !== null` 启用锁定模式（锁定字段只读禁用，`PATCH` 仅提交 4 个可改字段）；
   - 私有班种弹窗新增备注、夏季时段基准（严格使用独立 `aria-label`：`夏季时段${i+1}开始`、`夏季时段${i+1}结束`、`夏季时段${i+1}开始日期`、按钮文本 `再加一个夏季时段`，绝不触发 `web/e2e/run.mjs` 冲突）、夜班/夜班费/加班开关、绩效开关（休假/公休/培训自动置 `false` 且禁用）与绩效分组。
3. **新增 `web/src/components/rule-editor/rulePresets.ts` + `RulePresetChips.tsx` + `ShiftTransitionBuilder.tsx`**：
   - `rulePresets.ts`：定义 12 个护理规则预设芯片元数据与纯函数 `buildPresetEntry(presetId, values, shifts) -> RuleEntry`，全部产出既有严格类型 `RuleEntry`（芯片 #6 `basis="rest_days"` 不传 `shifts`；芯片 #10 `T08` 必填 `meta.reason`）；
   - `RulePresetChips.tsx`：顶部 12 枚芯片流 + 简明填空 Modal，确认后回调 `onPick(entry)` 打开 `RuleEditor`（`initial={entry}`）；
   - `ShiftTransitionBuilder.tsx`：4 元组班序衔接禁令器（`当排了 [班种A] 之后，次日 [禁止排 / 必须排] [班种B]`），分别编译为严格 `T05.forbid` 与 `T05.sequence` 并传入 `RuleEditor`。
4. **`web/src/pages/Rules.tsx` & `web/src/components/rule-editor/RuleEditor.tsx`**：
   - `Rules.tsx` 加载 `GET ${base}/rule-governance`；
   - 顶部渲染只读「固定软目标优先顺序」提示条（无任何改序控件）与「硬规则治理开关」可折叠面板；
   - 治理开关面板编辑权严格依据服务端返回的 `can_edit_ward_governance`（不复用 `session.canWrite`，支持 `nursing_dept` 即使 `canWrite=false` 也可按权编辑）；
   - `canEdit` 时渲染 `RulePresetChips` 与 `ShiftTransitionBuilder`，接入 `editor.initial` 传给 `RuleEditor`；
   - 样式保证芯片流、4 元组禁令器、开关面板与班种表在 `390px` 宽度下 0 水平溢出。

---

## 4. 验证与回归策略

1. **红→绿测试驱动**：先在 `api/tests/` 落地覆盖 AC-01..AC-05 的失败测试，再实现迁移与后端代码并转绿；前端新增单元测试（`rulePresets` 与 4 元组编译器严格类型校验，含芯片 #6 与 #10 边界）及真实无界面 Chrome 浏览器 E2E（覆盖 AC-06..AC-07，含桌面与 390px）。
2. **串行验证与隔离库原则**：仅使用隔离临时 PostgreSQL 实例，绝不触碰本机 `5432`；验证通过后跑受控回归（API、S23 `upgrade_rehearsal.py`、Web 构建/单测/浏览器 E2E `web/e2e/run.mjs`）。
