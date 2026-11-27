# S37（4D）工时、三种调休与夜班费冻结差额 — 实施计划

本计划仅写 S37 增量设计；组织权限与双层 RLS 基线见 [S27 plan](../S27-org-staff-authorization/plan.md)，班种模板与冬夏基准见 [S29 plan](../S29-templates-rules-governance/plan.md)，周发布与 PC 通道守卫见 [S31 plan](../S31-weekly-approval-publish-workbench/plan.md)，加减班申请 `overtime_comp` 见 [S35 plan](../S35-requests-open-shifts-mobile-h5/plan.md)，分级听班实到分钟数 `actual_on_duty_minutes` 见 [S36 plan](../S36-tiered-oncall-event-ledger/plan.md)，升级预检与演练见 [S23 plan](../S23-upgrade-preflight-recovery/plan.md)。

---

## 1. 数据库迁移 `0021`、双层 RLS 与 S23 同步（AC-07）

### 1.1 迁移文件：`api/src/nsched_api/migrations/versions/0021_s37_hours_comp_leave_night_allowance.py`
- `revision = "0021"`，`down_revision = "0020"`。
- **既有表约束增量**：
  - `bcc_notification`：更新 `bcc_notification_event_type_check`，纳入 `'night_claim_approved'`、`'night_claim_rejected'`、`'night_claim_settled'`（用于通知提交病区护长，绝不向 `nurse` 发送任何金额信息）。
- **7 张新表与复合外键**：
  1. `hours_comp_rule_config`（工时与调休规则分级配置表）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward'))`、`scope_id uuid NOT NULL`、`campus_id uuid`、`department_id uuid`、`ward_id uuid`、`auto_generate_shift_hours boolean NOT NULL DEFAULT true`、`winter_summer_enabled boolean NOT NULL DEFAULT true`、`overtime_to_comp_enabled boolean NOT NULL DEFAULT true`、`roster_modify_lock_after_publish boolean NOT NULL DEFAULT true`、`roster_modify_requires_approval boolean NOT NULL DEFAULT true`、`night_claim_workflow_mode text NOT NULL DEFAULT 'ward_submit_nursing_approve' CHECK (night_claim_workflow_mode IN ('ward_submit_nursing_approve', 'dept_review_nursing_approve'))`、`standard_day_minutes integer NOT NULL DEFAULT 480 CHECK (standard_day_minutes BETWEEN 240 AND 720)`、`comp_mode text NOT NULL DEFAULT 'standard_hours' CHECK (comp_mode IN ('tiered_custom', 'standard_hours', 'monthly_fixed'))`、`comp_mode_params jsonb NOT NULL DEFAULT '{}'::jsonb`、`comp_rounding_unit_minutes integer NOT NULL DEFAULT 240 CHECK (comp_rounding_unit_minutes IN (30, 60, 240, 480))`、`comp_rounding_mode text NOT NULL DEFAULT 'floor' CHECK (comp_rounding_mode IN ('floor', 'half_up', 'ceil'))`、`comp_expiry_days integer CHECK (comp_expiry_days IS NULL OR comp_expiry_days >= 1)`、`cross_midnight_attribution text NOT NULL DEFAULT 'shift_start_date' CHECK (cross_midnight_attribution IN ('shift_start_date', 'shift_end_date'))`、`ward_overridable_keys text[] NOT NULL DEFAULT '{}'::text[]`、`version integer NOT NULL DEFAULT 1`、`updated_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, scope_level, scope_id)`
       - `scope_level` ↔ `campus_id`/`department_id`/`ward_id` 强绑定 `CHECK`（`tenant` 时 `scope_id = tenant_id` 且三列均为 `NULL`）
       - `FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)`
  2. `work_hour_entry`（三口径带来源工时台账）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`work_date date NOT NULL`、`settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`caliber text NOT NULL CHECK (caliber IN ('plan', 'adjusted', 'actual'))`、`source_kind text NOT NULL CHECK (source_kind IN ('published_plan', 'approved_adjustment', 'actual_attendance', 'oncall_actual', 'manual_supplement'))`、`source_entity_id text NOT NULL`、`source_version integer NOT NULL DEFAULT 1 CHECK (source_version >= 1)`、`idempotency_key text NOT NULL`、`shift_code text`、`shift_template_id uuid`、`shift_template_version integer CHECK (shift_template_version IS NULL OR shift_template_version >= 1)`、`workload_minutes integer NOT NULL`、`performance_minutes integer NOT NULL`、`is_night boolean NOT NULL DEFAULT false`、`night_allowance_eligible boolean NOT NULL DEFAULT false`、`overtime_eligible boolean NOT NULL DEFAULT false`、`perf_eligible boolean NOT NULL DEFAULT true`、`is_cross_midnight boolean NOT NULL DEFAULT false`、`is_superseded boolean NOT NULL DEFAULT false`、`superseded_by_entry_id uuid`、`note text NOT NULL DEFAULT ''`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, ward_id, id)`（供子表跨病区一致性引用）
       - `UNIQUE (tenant_id, ward_id, idempotency_key)`（防重复落账）
       - `caliber` ↔ `source_kind` 强绑定 `CHECK`：
         `CHECK ((caliber = 'plan' AND source_kind = 'published_plan') OR (caliber = 'adjusted' AND source_kind IN ('approved_adjustment', 'manual_supplement')) OR (caliber = 'actual' AND source_kind IN ('actual_attendance', 'oncall_actual', 'manual_supplement')))`
       - `CHECK (perf_eligible OR performance_minutes = 0)`（非绩效班种如休假/公休/外出培训强制 `performance_minutes = 0`）
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, shift_template_id) REFERENCES hospital_shift_template (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, superseded_by_entry_id) REFERENCES work_hour_entry (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：`work_hour_entry_ward_month_idx (tenant_id, ward_id, settlement_month, caliber, staff_id)`、`work_hour_entry_staff_month_idx (tenant_id, staff_id, settlement_month, work_date)`。
  3. `comp_leave_ledger`（调休余额变动流水，append-only）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`entry_type text NOT NULL CHECK (entry_type IN ('accrual', 'redeem', 'expire', 'reversal', 'manual_adjust'))`、`comp_mode text NOT NULL CHECK (comp_mode IN ('tiered_custom', 'standard_hours', 'monthly_fixed'))`、`delta_minutes integer NOT NULL CHECK (delta_minutes <> 0)`、`delta_days numeric(6,2) NOT NULL`、`standard_day_minutes_snapshot integer NOT NULL CHECK (standard_day_minutes_snapshot BETWEEN 240 AND 720)`、`source_work_hour_entry_id uuid`、`source_change_request_id uuid`、`expires_at date`、`calc_trace jsonb NOT NULL DEFAULT '{}'::jsonb`、`idempotency_key text NOT NULL`、`note text NOT NULL DEFAULT ''`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, ward_id, idempotency_key)`
       - `CHECK ((entry_type = 'accrual' AND delta_minutes > 0) OR (entry_type IN ('redeem', 'expire') AND delta_minutes < 0) OR (entry_type IN ('reversal', 'manual_adjust')))`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, source_work_hour_entry_id) REFERENCES work_hour_entry (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, source_change_request_id) REFERENCES schedule_change_request (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：`comp_leave_ledger_staff_idx (tenant_id, staff_id, created_at DESC)`、`comp_leave_ledger_expiry_idx (tenant_id, ward_id, expires_at) WHERE entry_type = 'accrual' AND expires_at IS NOT NULL`。
  4. `night_allowance_standard`（夜班费版本化标准配置）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department'))`、`scope_id uuid NOT NULL`、`campus_id uuid`、`department_id uuid`、`shift_code text NOT NULL`、`staff_level text NOT NULL DEFAULT '*'`、`unit_amount_cents integer NOT NULL CHECK (unit_amount_cents >= 0)`、`summer_multiplier numeric(5,2) NOT NULL DEFAULT 1.00 CHECK (summer_multiplier > 0)`、`holiday_multiplier numeric(5,2) NOT NULL DEFAULT 1.00 CHECK (holiday_multiplier > 0)`、`effective_from date NOT NULL`、`effective_to date CHECK (effective_to IS NULL OR effective_to >= effective_from)`、`active boolean NOT NULL DEFAULT true`、`version integer NOT NULL DEFAULT 1`、`created_by uuid NOT NULL`、`updated_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `scope_level` ↔ `campus_id`/`department_id` 强绑定 `CHECK`
       - `UNIQUE INDEX night_allowance_std_active_uniq ON night_allowance_standard (tenant_id, scope_level, scope_id, shift_code, staff_level, effective_from) WHERE active`
       - `FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)`
  5. `night_allowance_claim`（病区自然月夜班费申报与月结冻结单）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'submitted', 'approved', 'rejected', 'settled'))`、`total_night_count integer NOT NULL DEFAULT 0`、`total_base_amount_cents bigint NOT NULL DEFAULT 0`、`total_delta_amount_cents bigint NOT NULL DEFAULT 0`、`total_payable_amount_cents bigint NOT NULL DEFAULT 0`、`standard_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb`、`submitted_by uuid`、`submitted_at timestamptz`、`reviewed_by uuid`、`reviewed_at timestamptz`、`review_note text`、`settled_by uuid`、`settled_at timestamptz`、`version integer NOT NULL DEFAULT 1`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, ward_id, settlement_month)`
       - `UNIQUE (tenant_id, ward_id, settlement_month, id)`（供明细与差额表强绑定病区与月份）
       - `CHECK ((status = 'settled' AND settled_by IS NOT NULL AND settled_at IS NOT NULL) OR (status <> 'settled'))`
       - `CHECK (total_payable_amount_cents = total_base_amount_cents + total_delta_amount_cents)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, submitted_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, reviewed_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, settled_by) REFERENCES app_user (tenant_id, id)`
  6. `night_allowance_claim_item`（夜班费申报当月明细快照）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`claim_id uuid NOT NULL`、`settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`duty_date date NOT NULL`、`shift_code text NOT NULL`、`work_hour_entry_id uuid NOT NULL`、`standard_id uuid NOT NULL`、`standard_version integer NOT NULL`、`unit_amount_cents integer NOT NULL CHECK (unit_amount_cents >= 0)`、`applied_multiplier numeric(5,2) NOT NULL DEFAULT 1.00`、`amount_cents integer NOT NULL CHECK (amount_cents >= 0)`、`is_cross_midnight boolean NOT NULL DEFAULT false`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, claim_id, work_hour_entry_id)`
       - `FOREIGN KEY (tenant_id, ward_id, settlement_month, claim_id) REFERENCES night_allowance_claim (tenant_id, ward_id, settlement_month, id)`
       - `FOREIGN KEY (tenant_id, ward_id, work_hour_entry_id) REFERENCES work_hour_entry (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, standard_id) REFERENCES night_allowance_standard (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
  7. `settlement_delta_record`（已结算月份更正防重差额记录）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`original_month char(7) NOT NULL CHECK (original_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`target_month char(7) NOT NULL CHECK (target_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`target_claim_id uuid`、`original_record_id uuid NOT NULL`、`original_record_kind text NOT NULL CHECK (original_record_kind IN ('work_hour_entry', 'night_allowance_item', 'oncall_event', 'change_request'))`、`correction_key text NOT NULL`、`delta_kind text NOT NULL CHECK (delta_kind IN ('hours_and_allowance', 'night_allowance', 'work_hours', 'comp_leave'))`、`delta_workload_minutes integer NOT NULL DEFAULT 0`、`delta_performance_minutes integer NOT NULL DEFAULT 0`、`delta_night_count integer NOT NULL DEFAULT 0`、`delta_amount_cents integer NOT NULL DEFAULT 0`、`reason text NOT NULL`、`status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'included_in_claim', 'settled'))`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, ward_id, correction_key)`（**核心防重唯一索引**）
       - `CHECK (target_month > original_month)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, target_month, target_claim_id) REFERENCES night_allowance_claim (tenant_id, ward_id, settlement_month, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：`settlement_delta_target_idx (tenant_id, ward_id, target_month, status)`、`settlement_delta_original_idx (tenant_id, ward_id, original_month)`。

### 1.2 双层 Fail-Closed RLS、冻结月防篡改触发器与窄权限 `SECURITY DEFINER` 落账函数
- **全部 7 张新表 `ENABLE ROW LEVEL SECURITY`**：
  - `night_allowance_standard`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() <> 'nurse'` 且（`scope_level = 'tenant'` 或 `(scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))` 或 `(scope_level = 'department' AND department_id = ANY(app_read_department_ids()))`）；`nurse` 恒返 0 行；
    - `INSERT`/`UPDATE`：`tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept'` 且按 `scope_level` 校验写范围（`tenant` 需持有租户/院区写权，`campus` 校验 `campus_id = ANY(app_write_campus_ids())`，`department` 校验 `department_id = ANY(app_write_department_ids())`）；不授予 `DELETE`。
  - `night_allowance_claim` / `night_allowance_claim_item` / `settlement_delta_record`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() <> 'nurse' AND ward_id = ANY(app_read_ward_ids())`；`nurse` 恒返 0 行；
    - `INSERT`/`UPDATE`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept') AND ward_id = ANY(app_write_ward_ids())`（严格排除 `scheduler_specialist` 与 `nurse`）；`night_allowance_claim` 与 `settlement_delta_record` 不授予 `DELETE`（`night_allowance_claim_item` 仅在非 `settled` 草案重生成时允许 `DELETE`，由触发器封死 `settled` 状态）。
  - `work_hour_entry` 与 `comp_leave_ledger`：
    - `SELECT`：`tenant_id = app_current_tenant()` 且（管理者 `app_actor_role() <> 'nurse' AND ward_id = ANY(app_read_ward_ids())`，或 `app_actor_role() = 'nurse' AND app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id()` 本人可读）；
    - `INSERT`/`UPDATE`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept') AND ward_id = ANY(app_write_ward_ids())`；均不授予 `DELETE`。
  - `hours_comp_rule_config`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() <> 'nurse'` 且（`scope_level = 'tenant'` 或 `(scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))` 或 `(scope_level = 'department' AND department_id = ANY(app_read_department_ids()))` 或 `(scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))`）；
    - `INSERT`/`UPDATE`：`tenant_id = app_current_tenant()` 且按层级校验角色与写范围：
      - `tenant`：`app_actor_role() = 'nursing_dept'` 且持有效写权；
      - `campus`：`app_actor_role() = 'nursing_dept' AND campus_id = ANY(app_write_campus_ids())`；
      - `department`：`app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND department_id = ANY(app_write_department_ids())`；
      - `ward`：`app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept') AND ward_id = ANY(app_write_ward_ids())`（排除 `scheduler_specialist` 与 `nurse`）。
- **冻结月防篡改触发器（4 处全面覆盖 `INSERT`/`UPDATE`/`DELETE`）**：
  1. `guard_settled_claim_immutability()`（`BEFORE UPDATE OR DELETE ON night_allowance_claim`）：若 `OLD.status = 'settled'`，直接 `RAISE EXCEPTION 'Settled night_allowance_claim is immutable' USING ERRCODE = '42501'`。
  2. `guard_settled_claim_item_immutability()`（`BEFORE INSERT OR UPDATE OR DELETE ON night_allowance_claim_item`）：查询 `OLD.claim_id`/`NEW.claim_id` 对应父 `night_allowance_claim.status`，若为 `'settled'`，直接 `RAISE EXCEPTION 'Cannot mutate items of a settled claim' USING ERRCODE = '42501'`。
  3. `guard_settled_work_hour_immutability()`（`BEFORE INSERT OR UPDATE OR DELETE ON work_hour_entry`）：对 `INSERT`/`UPDATE` 检查 `(NEW.tenant_id, NEW.ward_id, NEW.settlement_month)`，对 `UPDATE`/`DELETE` 检查 `(OLD.tenant_id, OLD.ward_id, OLD.settlement_month)`，若任一存在 `night_allowance_claim.status = 'settled'`，直接 `RAISE EXCEPTION 'Cannot mutate work_hour_entry in a settled month' USING ERRCODE = '42501'`。
  4. `guard_settled_delta_immutability()`（`BEFORE INSERT OR UPDATE OR DELETE ON settlement_delta_record`）：若 `TG_OP IN ('UPDATE', 'DELETE') AND OLD.status = 'settled'`，或 `TG_OP IN ('INSERT', 'UPDATE')` 且 `(NEW.tenant_id, NEW.ward_id, NEW.target_month)` 存在 `night_allowance_claim.status = 'settled'`（允许 `settle()` 事务中在申报单状态改为 `'settled'` 之前先将差额置为 `'settled'`），直接 `RAISE EXCEPTION 'Settled delta record or target month is immutable' USING ERRCODE = '42501'`。
- **4C 听班自主交接窄权限 `SECURITY DEFINER` 落账函数**：
  - 新增 `sync_oncall_handover_work_hours(p_event_id uuid) RETURNS jsonb`（`SECURITY DEFINER SET search_path = public`，`REVOKE ALL FROM PUBLIC; GRANT EXECUTE TO nsched_app`）：
    1. 核验 `v_tenant := app_current_tenant()` 非空、`oncall_event` 属该租户且 `status = 'handed_over'`；
    2. 核验调用者为本人（`app_actor_role() = 'nurse' AND app_actor_staff_id() = e.staff_id`）或对该事件/护士病区有写权的管理者（`app_actor_role() <> 'nurse'` 且 `e.staff_ward_id = ANY(app_write_ward_ids())` 或对应 `ward_id`/`department_id`/`campus_id` 在写范围）；否则抛 `42501`；
    3. 直接读取 `e.actual_on_duty_minutes`（防客户端伪造），计算归属 `work_date = e.duty_date` 与 `settlement_month = to_char(e.duty_date, 'YYYY-MM')`；
    4. 若 `(v_tenant, e.staff_ward_id, settlement_month)` 未冻结：幂等插入 `work_hour_entry`（`caliber='actual', source_kind='oncall_actual', idempotency_key='oncall:' || e.id`）；
    5. 若该月已 `settled`：自动查找首个未冻结 `target_month > settlement_month`，以 `correction_key = 'oncall_late:' || e.id` 幂等写入 `settlement_delta_record`（绝不因 `42501` 破坏 S36 护士自主交接闭环）。

### 1.3 有状态降级守卫（`0021 -> 0020`）与 S23 同步
- `downgrade()` 对 7 张 S37 新表及 `bcc_notification` 加 `ACCESS EXCLUSIVE` 锁；若任一 S37 新表存在行或 `bcc_notification` 存在 S37 事件类型，抛出 `Cannot downgrade 0021->0020 while S37 hours/payroll data exists`；否则干净回滚触发器、策略、7 张新表与约束。
- `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0021"`，`REVISIONS` 纳入 `"0020"` 与 `"0021"`。
- `tools/dev/upgrade_rehearsal.py`：同步升级验证至 `"0021"`，新增 `rehearsal_down_0021`（插入合成 `hours_comp_rule_config` 后验证 `0021 -> 0020` 被拒且数据完整），保留 `rehearsal_down_0020` 先无状态降至 `"0020"` 再测拒绝。

---

## 2. 后端领域层与 API 路由增量（AC-01 ~ AC-06）

### 2.1 领域模块划分（`api/src/nsched_api/domain/`）
1. `hours_rules.py`：
   - 分级规则继承解析（`tenant -> campus -> department -> ward`，校验 `ward_overridable_keys`）；
   - 三种调休模式纯函数计算引擎 `compute_comp_leave(mode, params, excess_minutes, standard_day_minutes, rounding_unit, rounding_mode) -> CompCalcResult(granted_minutes, granted_days, calc_trace)`；
   - 参数 schema 强校验（如 `tiered_custom` 阶梯区间递增不重叠）。
2. `work_hours.py`：
   - **周发布自动落账**：`sync_published_period_hours(conn, ward_id, period_id, actor_user_id)`，在 `publishing.py` 发布成功事务末尾自动调用（也暴露显式幂等同步接口），严格读取发布时 `solve_input.problem` 与 `shift_type` 快照（`template_id`、`template_version`、`perf_eligible`、`paid_minutes`、`segments`/`summer_segments`），并按 `cross_midnight_attribution` 确定归属 `work_date` 与 `settlement_month`；**跨月周发布若触及已 `settled` 月份的日期，自动跳过已冻结日（绝不因 `42501` 破坏发布）**；
   - **加减班审批自动落账**：在 `change_requests.py` `overtime_comp` 审批通过事务末尾调用 `record_overtime_comp_hours(...)`；**若目标自然月已 `settled`，自动按确定性 `correction_key = 'overtime_comp_late:' + str(request_id)` 写入 `settlement_delta_record` 至首个未结算月**；
   - **4C 听班实到取数**：在 `domain/oncall.py` 交接完成事务末尾调用 DB 窄权限 `SECURITY DEFINER` 函数 `sync_oncall_handover_work_hours(event_id)`（兼容 `nurse` 自主交接 RLS，且命中已冻结月时自动路由至 `settlement_delta_record`），同时保留管理者显式同步接口；
   - **受控补录与考勤实绩**：`create_supplement_or_actual_entry(...)`（若目标月已冻结，拦截并引导走已结算更正差额接口，返回 `409 MONTH_ALREADY_SETTLED`）；
   - **双口径分开核对**：`reconcile_work_hours(conn, ward_id, month)` 输出按人/按三口径的 `workload_minutes` vs `performance_minutes` 核对矩阵；
   - **调休计提、核销与过期**：`accrue_comp_leave(...)`、`redeem_comp_leave(...)`（持人员咨询锁防并发超额核销）、`expire_comp_leave(...)`（FIFO 幂等过期扣减）。
3. `night_allowance.py`：
   - 夜班费标准解析（按 `department -> campus -> tenant` 优先级 + `staff_level` 精确匹配优先于 `*` + 生效日期区间 + 冬夏/节假日系数，`Decimal` `ROUND_HALF_UP` 至分）；
   - 病区月度申报单生成/重算（聚合该自然月未作废且 `night_allowance_eligible = true` 的有效工时记录 + `target_month == month` 的 `pending`/`included_in_claim` 差额记录）；
   - 申报提交（`draft/rejected -> submitted`）、护理部审核（`submitted -> approved/rejected`，`require_pc_channel`）、月结冻结（`approved -> settled`，`require_pc_channel`；**事务内严格先将关联 `settlement_delta_record` 更新为 `status = 'settled'`，再将 `night_allowance_claim` 更新为 `status = 'settled'`**，确保触发器不自阻断）；
   - **已结算更正防重差额**：`create_settled_month_correction(conn, ...)`：
     1. 校验 `original_month` 确已 `settled`；
     2. 查找 `original_month` 之后首个不存在 `settled` 申报单的自然月作为 `target_month`；
     3. 构造确定性 `correction_key`，在 `SAVEPOINT` 内尝试插入 `settlement_delta_record`；若已存在或并发触发 `UniqueViolation`，回滚至 `SAVEPOINT` 并回查已存行，比对全身份+差额 9 字段（`staff_id`, `original_month`, `original_record_id`, `original_record_kind`, `delta_kind`, `delta_workload_minutes`, `delta_performance_minutes`, `delta_night_count`, `delta_amount_cents`）：全一致返回 `200 OK` + `{delta, deduplicated: true}`，任一不一致抛 `409 DELTA_CORRECTION_CONFLICT`；
     4. 首次创建成功返回 `201 Created` + `{delta, deduplicated: false}`，若 `target_month` 已有未冻结申报单草案则自动挂接并重算 `total_delta_amount_cents` 与 `total_payable_amount_cents`；
     5. 全程写 `audit_event`（不含明文姓名）。
4. `hours_payroll_export.py`：
   - `export_deltas_xlsx(deltas, ward_name, filters)`：与 `GET /api/v1/hours-payroll/deltas` 共用查询投影，输出 `.xlsx`（列：差额 ID、病区、护士代号/姓名、原结算月、入账目标月、原记录类型、原记录 ID、幂等键、差额类型、人力工时差额(分)、绩效工时差额(分)、夜班次数差额、金额差额(元)、更正原因、状态、创建时间）；
   - `export_night_claim_xlsx(claim, items, deltas)`：导出月度夜班费申报与差额汇总表；**导出写 `audit_event` 仅记录脱敏过滤条件与导出条数，严禁记录护士明文姓名**。

### 2.2 API 路由清单（`routes/hours_payroll.py`，注册于 `/api/v1/hours-payroll`）
所有写接口强制 `Idempotency-Key`（`run_write`）并写 `audit_event`：
- **规则配置（AC-03）**：
  - `GET /api/v1/hours-payroll/rules`（`scope_level`, `scope_id`, `ward_id` 返回分级配置与有效合并视图）
  - `PUT /api/v1/hours-payroll/rules`（分级写鉴权 + `expected_version`）
- **三口径工时与双口径核对（AC-01、AC-02）**：
  - `GET /api/v1/hours-payroll/entries`（按 `ward_id`, `month`, `caliber`, `source_kind`, `staff_id` 筛选；`nurse` 返 `403`）
  - `POST /api/v1/hours-payroll/entries/sync-published`（按 `ward_id`, `period_id` 幂等同步周发布计划工时）
  - `POST /api/v1/hours-payroll/entries/sync-oncall`（按 `ward_id`, `month` 幂等同步 4C 已交接听班实到分钟）
  - `POST /api/v1/hours-payroll/entries/supplement`（受控补录 / 实际考勤落账；已冻结月返 `409 MONTH_ALREADY_SETTLED`）
  - `GET /api/v1/hours-payroll/reconcile`（按 `ward_id`, `month` 返回三口径 × 双口径 `workload_minutes` / `performance_minutes` 核对汇总；`nurse` 返 `403`）
- **三种调休模式与余额台账（AC-03）**：
  - `POST /api/v1/hours-payroll/comp-leave/preview`（无副作用试算预览三种模式结果与 `calc_trace`）
  - `POST /api/v1/hours-payroll/comp-leave/accrue`（按生效模式执行计提并关联 `source_work_hour_entry_id`）
  - `POST /api/v1/hours-payroll/comp-leave/redeem`（核销调休余额，余额不足返 `409 COMP_BALANCE_INSUFFICIENT`）
  - `POST /api/v1/hours-payroll/comp-leave/expire`（执行过期扣减批处理，幂等防重）
  - `GET /api/v1/hours-payroll/comp-leave/balances`（病区/人员余额与流水追溯；`nurse` 返 `403`）
- **夜班费标准、申报审核、月结冻结与防重差额（AC-04、AC-05）**：
  - `GET /api/v1/hours-payroll/night-standards` / `POST /api/v1/hours-payroll/night-standards`（`require_pc_channel`） / `PATCH /api/v1/hours-payroll/night-standards/{standard_id}`（`require_pc_channel`）（`nurse` 全 `403`；写限 `nursing_dept`）
  - `GET /api/v1/hours-payroll/night-claims` / `GET /api/v1/hours-payroll/night-claims/{claim_id}`（`nurse` `403`）
  - `POST /api/v1/hours-payroll/night-claims/generate`（按 `ward_id`, `settlement_month` 生成/刷新未冻结草案；已冻结月返 `409 MONTH_ALREADY_SETTLED`）
  - `POST /api/v1/hours-payroll/night-claims/{claim_id}/submit`（病区提交）
  - `POST /api/v1/hours-payroll/night-claims/{claim_id}/approve`（护理部审核通过，`require_pc_channel`）
  - `POST /api/v1/hours-payroll/night-claims/{claim_id}/reject`（护理部退回，`require_pc_channel`）
  - `POST /api/v1/hours-payroll/night-claims/{claim_id}/settle`（护理部月结冻结，`require_pc_channel`）
  - `POST /api/v1/hours-payroll/deltas/correction`（对已冻结月发起更正并生成防重差额入账至后续首个未结算月）
  - `GET /api/v1/hours-payroll/deltas`（独立筛选差额记录；`nurse` `403`）
  - `GET /api/v1/hours-payroll/deltas/export.xlsx`（差额独立 `.xlsx` 导出，与 JSON 100% 一致；`nurse` `403`）
- **护士本人脱敏汇总（AC-06）**：
  - `GET /api/v1/hours-payroll/my-summary`（仅返回已绑定 `nurse` 本人的脱敏 `workload_minutes` 与调休余额/流水；严格排除绩效工时、单价、夜班费、金额与任何他人信息）。

---

## 3. 前端路由、组件与性能边界（AC-08 ~ AC-09）

### 3.1 严格不变式
- `web/src/App.tsx` 中 `PAGES` 保持严格 8 项不变，将 `{ key: "hours-payroll", label: "工时与夜班费", icon: <AccountBookOutlined /> }` 加入 `EXTRA_PAGES` 且从 `siderDashboardPages` 排除，确保 `head_nurse` PC 侧边栏 `.app-sider .ant-menu-item` 恒为 8 项；
- 顶栏新增轻量入口 `data-testid="header-hours-payroll-link"`（参照 `header-oncall-link`，在 `390px` 窄屏 `narrow` 模式下隐藏文字仅保留图标并附 `aria-label="工时与夜班费"`，防止顶栏水平溢出），并在 `#/statistics` 页面顶部补充快捷跳转按钮；
- 绝不修改 `web/src/components/RosterGrid.tsx`，确保 200 人虚拟滚动 `p95 <= 33ms` 零退化。

### 3.2 页面与组件拆分
1. `web/src/api/types.ts` & `web/src/labels.ts`：新增工时口径、调休模式、夜班费申报状态与差额类型及中文标签。
2. `web/src/components/WorkHoursLedgerTab.tsx`：月份与三口径筛选、双口径（人力负荷 vs 绩效口径）对比汇总表、周发布同步/听班实到同步/受控补录弹窗。
3. `web/src/components/CompLeaveTab.tsx`：工时与调休规则配置表单、三种调休模式（阶梯/标准工时/月固定）切换与实时试算预览、人员调休余额与计提/核销/过期追溯抽屉。
4. `web/src/components/NightAllowanceTab.tsx`：夜班费标准版本维护、病区月度申报生成与提交、护理部审核（通过/退回）与月结冻结操作、冻结状态锁徽章、已结算更正发起弹窗、差额记录独立筛选表与 `.xlsx` 单独导出按钮。
5. `web/src/pages/HoursPayroll.tsx`（路由 `#/hours-payroll`）：对管理者展示上述 3 页签；对 `nurse` 仅展示脱敏的「我的工时与调休余额」只读视图（零金额/零夜班费元素）。
6. `web/src/pages/MobilePortal.tsx`（路由 `#/mobile`）：增量挂载脱敏的「本月工时与调休余额」紧凑卡片（`data-testid="mobile-hours-comp-card"`，`390×844` 零水平溢出，严禁任何金额字段）。

---

## 4. 验证与回归策略

- **后端 TDD 专项测试**：
  - `api/tests/test_s37_migration_rls.py`：迁移 `0021`、7 表复合 FK、双层 fail-closed RLS、`nurse` 查夜班费/薪酬表 0 行、冻结月 4 处 DB 触发器直连拦截（`42501`）、`0021 -> 0020` 有状态降级守卫、S23 `upgrade_preflight` 与 S05 AC-09 静态检查；
  - `api/tests/test_s37_work_hours_reconcile.py`：周发布自动落账与模板修改零漂移、S35 `overtime_comp` 自动落账、S36 `oncall_event` 实到分钟取数（非整段听班）、受控补录、冬夏时段与双口径（人力负荷 vs 绩效口径，`perf_eligible=false` 恒 0）核对；
  - `api/tests/test_s37_comp_leave_modes.py`：工时与调休规则分级配置、`tiered_custom` / `standard_hours` / `monthly_fixed` 三种模式精确算例验证、余额核销不足 `409`、过期批处理幂等与原工时追溯；
  - `api/tests/test_s37_night_allowance_freeze_delta.py`：夜班费标准版本配置、病区申报/护理部审核/退回/月结冻结、PC-only `403 PUBLISH_PC_ONLY`、月末跨午夜唯一归属（`11/30 22:00–12/01 08:00`）、已冻结月篡改拦截、已结算更正自动顺延首个未结算月、同笔更正重试防重（同载荷幂等 / 异载荷 `409`）、差额独立筛选与 `.xlsx` 导出 100% 一致、跨区/跨租户 `403` 与 `nurse` 严格脱敏。
- **S23 演练验证**：运行 `tools/dev/upgrade_rehearsal.py` 验证全链 `0007 -> 0021` 升级、维护、备份恢复与 `0021 -> 0020` 有状态降级拒绝全绿。
- **真实 Chrome E2E**：新增 `web/e2e/s37-hours-comp-night-allowance.mjs` 接入 `web/e2e/run.mjs`，验收桌面 `1440×900` 与移动 `390×844` 全流程、0 console/pageerror、0px 溢出、200 人 `p95 <= 33ms` 与既有 660 项 E2E 全绿。
