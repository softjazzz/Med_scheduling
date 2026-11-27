# S38（4E）多维组织报表与 HR/门禁/绩效院内接口契约 — 实施计划

本计划仅写 S38 增量设计；组织树与双层 RLS 基线见 [S27 plan](../S27-org-staff-authorization/plan.md)，周发布与 PC 通道守卫见 [S31 plan](../S31-weekly-approval-publish-workbench/plan.md)，分级听班实到分钟数见 [S36 plan](../S36-tiered-oncall-event-ledger/plan.md)，三口径工时、夜班费冻结触发器与防重差额表见 [S37 plan](../S37-hours-comp-leave-night-allowance/plan.md)，升级预检与演练见 [S23 plan](../S23-upgrade-preflight-recovery/plan.md)。

---

## 1. 数据库迁移 `0022`、双层 RLS 与 S23 同步（AC-07）

### 1.1 迁移文件：`api/src/nsched_api/migrations/versions/0022_s38_org_reports_hospital_interfaces.py`
- `revision = "0022"`，`down_revision = "0021"`。
- **既有表约束增量**：
  - `settlement_delta_record`：更新 `settlement_delta_record_original_record_kind_check`，将允许集合从 `('work_hour_entry', 'night_allowance_item', 'oncall_event', 'change_request')` 扩展为纳入 `'attendance_punch'`（供门禁考勤与 Excel 考勤补录命中已冻结月时安全顺延写差额）。
- **5 张新表与复合外键**：
  1. `integration_delivery_batch`（院内接口与 Excel 补录统一投递批次台账）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`interface_kind text NOT NULL CHECK (interface_kind IN ('hr_master_sync', 'attendance_punch_sync', 'performance_push', 'excel_temp_supplement'))`、`direction text NOT NULL CHECK (direction IN ('inbound', 'outbound', 'manual_excel'))`、`contract_mode text NOT NULL DEFAULT 'synthetic_contract' CHECK (contract_mode IN ('synthetic_contract', 'hospital_live'))`、`delivery_id text NOT NULL`、`payload_sha256 char(64) NOT NULL`、`scope_level text NOT NULL DEFAULT 'tenant' CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward'))`、`scope_id uuid NOT NULL`、`campus_id uuid`、`department_id uuid`、`ward_id uuid`、`status text NOT NULL CHECK (status IN ('dry_run', 'completed', 'partial_rejected', 'rejected', 'replayed'))`、`total_records integer NOT NULL DEFAULT 0 CHECK (total_records >= 0)`、`accepted_records integer NOT NULL DEFAULT 0 CHECK (accepted_records >= 0)`、`deduplicated_records integer NOT NULL DEFAULT 0 CHECK (deduplicated_records >= 0)`、`delta_routed_records integer NOT NULL DEFAULT 0 CHECK (delta_routed_records >= 0)`、`rejected_records integer NOT NULL DEFAULT 0 CHECK (rejected_records >= 0)`、`replayed_from_batch_id uuid`、`summary_json jsonb NOT NULL DEFAULT '{}'::jsonb`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, interface_kind, delivery_id)`（**批次级核心防重唯一键**）
       - `scope_level` ↔ `campus_id`/`department_id`/`ward_id` 强绑定 `CHECK`（`tenant` 时 `scope_id = tenant_id` 且三列均为 `NULL`）
       - `FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, replayed_from_batch_id) REFERENCES integration_delivery_batch (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：`integration_delivery_batch_kind_idx (tenant_id, interface_kind, created_at DESC)`。
  2. `hr_sync_record`（HR 主数据同步明细与增量变更留痕）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`batch_id uuid NOT NULL`、`row_no integer NOT NULL CHECK (row_no >= 1)`、`external_emp_no text NOT NULL`、`staff_code text`、`target_ward_id uuid`、`target_ward_code text NOT NULL`、`staff_id uuid`、`staff_ward_id uuid`、`action text NOT NULL CHECK (action IN ('create', 'update', 'transfer', 'unchanged', 'rejected'))`、`changed_fields text[] NOT NULL DEFAULT '{}'::text[]`、`before_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb`、`after_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb`、`reject_code text`、`reject_reason text`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, batch_id, row_no)`
       - `FOREIGN KEY (tenant_id, batch_id) REFERENCES integration_delivery_batch (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, target_ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
     - 索引：`hr_sync_record_batch_idx (tenant_id, batch_id, row_no)`、`hr_sync_record_emp_idx (tenant_id, external_emp_no, created_at DESC)`。
  3. `attendance_punch_record`（门禁实际考勤打卡原始记录与落账/差额路由映射）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`batch_id uuid NOT NULL`、`external_punch_id text NOT NULL`、`source_channel text NOT NULL DEFAULT 'gate_api' CHECK (source_channel IN ('gate_api', 'excel_supplement'))`、`external_emp_no text`、`staff_code text`、`staff_id uuid`、`staff_ward_id uuid`、`ward_id uuid`、`gate_device_id text NOT NULL DEFAULT ''`、`punch_type text NOT NULL DEFAULT 'work' CHECK (punch_type IN ('work', 'leave', 'overtime'))`、`shift_code text`、`clock_in_at timestamptz NOT NULL`、`clock_out_at timestamptz NOT NULL`、`worked_minutes integer NOT NULL CHECK (worked_minutes >= 0)`、`is_cross_midnight boolean NOT NULL DEFAULT false`、`attributed_work_date date NOT NULL`、`settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`payload_sha256 char(64) NOT NULL`、`routing_mode text NOT NULL CHECK (routing_mode IN ('work_hour_entry', 'settled_month_delta', 'leave_only', 'rejected'))`、`work_hour_entry_id uuid`、`settlement_delta_id uuid`、`reject_code text`、`reject_reason text`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, external_punch_id)`（**打卡记录级防重唯一键**）
       - `CHECK (clock_out_at > clock_in_at OR routing_mode = 'rejected')`
       - `FOREIGN KEY (tenant_id, batch_id) REFERENCES integration_delivery_batch (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, work_hour_entry_id) REFERENCES work_hour_entry (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, settlement_delta_id) REFERENCES settlement_delta_record (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：`attendance_punch_ward_month_idx (tenant_id, ward_id, settlement_month, staff_id)`、`attendance_punch_batch_idx (tenant_id, batch_id)`。
  4. `performance_push_batch`（绩效系统推送/拉取导出批次与重放台账）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`delivery_batch_id uuid NOT NULL`、`batch_key text NOT NULL`、`contract_mode text NOT NULL DEFAULT 'synthetic_contract' CHECK (contract_mode IN ('synthetic_contract', 'hospital_live'))`、`scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward'))`、`scope_id uuid NOT NULL`、`campus_id uuid`、`department_id uuid`、`ward_id uuid`、`settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`caliber text NOT NULL CHECK (caliber IN ('published_plan', 'approved_adjusted', 'actual_attendance'))`、`push_mode text NOT NULL DEFAULT 'incremental_delta' CHECK (push_mode IN ('full_snapshot', 'incremental_delta'))`、`status text NOT NULL DEFAULT 'pushed' CHECK (status IN ('pushed', 'replayed', 'empty_no_delta'))`、`item_count integer NOT NULL DEFAULT 0 CHECK (item_count >= 0)`、`skipped_already_pushed_count integer NOT NULL DEFAULT 0 CHECK (skipped_already_pushed_count >= 0)`、`total_workload_minutes bigint NOT NULL DEFAULT 0`、`total_performance_minutes bigint NOT NULL DEFAULT 0`、`total_allowance_cents bigint NOT NULL DEFAULT 0`、`total_delta_cents bigint NOT NULL DEFAULT 0`、`payload_sha256 char(64) NOT NULL`、`payload_json jsonb NOT NULL DEFAULT '{}'::jsonb`、`replay_count integer NOT NULL DEFAULT 0 CHECK (replay_count >= 0)`、`last_replayed_at timestamptz`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, batch_key)`（**绩效批次幂等唯一键**）
       - `scope_level` ↔ `campus_id`/`department_id`/`ward_id` 强绑定 `CHECK`
       - `FOREIGN KEY (tenant_id, delivery_batch_id) REFERENCES integration_delivery_batch (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：`performance_push_batch_month_idx (tenant_id, settlement_month, created_at DESC)`。
  5. `performance_push_item`（绩效推送记录级防重与增量差额指纹明细）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`push_batch_id uuid NOT NULL`、`ward_id uuid NOT NULL`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\d{4}-(0[1-9]|1[0-2])$')`、`item_kind text NOT NULL CHECK (item_kind IN ('roster_summary', 'work_hours', 'night_allowance_item', 'settlement_delta'))`、`source_record_id text NOT NULL`、`record_fingerprint char(64) NOT NULL`、`payload_json jsonb NOT NULL DEFAULT '{}'::jsonb`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, item_kind, source_record_id, record_fingerprint)`（**核心记录级增量防重唯一键**：相同源记录与指纹绝不跨批次重复推送；显式重放原批次不插入新行，仅更新 `performance_push_batch.replay_count` 并写投递日志）
       - `FOREIGN KEY (tenant_id, push_batch_id) REFERENCES performance_push_batch (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
     - 索引：`performance_push_item_batch_idx (tenant_id, push_batch_id, item_kind)`。

### 1.2 双层 Fail-Closed RLS 策略（全部 5 张新表）
- 全部 5 张新表启用 `ENABLE ROW LEVEL SECURITY`，未设 GUC 恒返 0 行、写被拒；`nurse` 与 `scheduler_specialist` 对 5 张院内接口表均不可写，其中 **`nurse` 在 `SELECT` 层亦恒返 0 行**（`app_actor_role() <> 'nurse'`）。
- **严格组织范围收口（含 `nursing_dept`）**：参照 `0021` L378–387，即使是 `nursing_dept` 亦必须校验组织范围 GUC——`scope_level = 'tenant'` 须满足 `cardinality(app_read_ward_ids()) > 0 OR cardinality(app_read_department_ids()) > 0 OR cardinality(app_read_campus_ids()) > 0`（写操作对应 `app_write_*_ids()`），`campus`/`department`/`ward` 须命中 `app_read_*_ids()`/`app_write_*_ids()`，彻底封堵院区级或被撤销授权的 `nursing_dept` 越权读写。
- **Excel 临时异动补录范围固定**：所有 `interface_kind = 'excel_temp_supplement'` 批次强制携带 `scope_level = 'ward'` 且 `ward_id = <target_ward_id>`（单次上传绑定单一授权病区），确保 `head_nurse`/`dept_head_nurse`/`nursing_dept` 统一走 `ward_id = ANY(app_write_ward_ids())`。
- **拒绝行（`target_ward_id IS NULL` / `ward_id IS NULL`）落库策略**：默认 `atomic = true` 时校验失败整批回滚，不写入 `NULL` 病区拒绝行；仅在 `nursing_dept` 显式启用 `atomic = false`（`partial_rejected` 容错模式）时允许落库 `target_ward_id IS NULL` / `ward_id IS NULL` 的拒绝明细，并由 RLS 限定仅持有效写/读权的 `nursing_dept` 可写/可读。
- 各表 RLS 策略如下：
  - `integration_delivery_batch`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')` 且（`(scope_level = 'tenant' AND app_actor_role() = 'nursing_dept' AND (cardinality(app_read_ward_ids()) > 0 OR cardinality(app_read_department_ids()) > 0 OR cardinality(app_read_campus_ids()) > 0))` 或 `(scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))` 或 `(scope_level = 'department' AND department_id = ANY(app_read_department_ids()))` 或 `(scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))`）；
    - `INSERT`/`UPDATE`：`tenant_id = app_current_tenant()` 且（`(app_actor_role() = 'nursing_dept' AND ((scope_level = 'tenant' AND (cardinality(app_write_ward_ids()) > 0 OR cardinality(app_write_department_ids()) > 0 OR cardinality(app_write_campus_ids()) > 0)) OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids())) OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids())) OR (scope_level = 'ward' AND ward_id = ANY(app_write_ward_ids()))))`，或 `(interface_kind = 'excel_temp_supplement' AND scope_level = 'ward' AND app_actor_role() IN ('head_nurse', 'dept_head_nurse') AND ward_id = ANY(app_write_ward_ids()))`）；不授予 `DELETE`。
  - `hr_sync_record`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')` 且（`(target_ward_id IS NOT NULL AND target_ward_id = ANY(app_read_ward_ids()))` 或 `(target_ward_id IS NULL AND app_actor_role() = 'nursing_dept' AND (cardinality(app_read_ward_ids()) > 0 OR cardinality(app_read_department_ids()) > 0 OR cardinality(app_read_campus_ids()) > 0))`）；
    - `INSERT`：`tenant_id = app_current_tenant()` 且（`(app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse') AND target_ward_id IS NOT NULL AND target_ward_id = ANY(app_write_ward_ids()))` 或 `(app_actor_role() = 'nursing_dept' AND target_ward_id IS NULL AND (cardinality(app_write_ward_ids()) > 0 OR cardinality(app_write_department_ids()) > 0 OR cardinality(app_write_campus_ids()) > 0))`）；不授予 `UPDATE`/`DELETE`。
  - `attendance_punch_record`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist')` 且（`(ward_id IS NOT NULL AND ward_id = ANY(app_read_ward_ids()))` 或 `(ward_id IS NULL AND app_actor_role() = 'nursing_dept' AND (cardinality(app_read_ward_ids()) > 0 OR cardinality(app_read_department_ids()) > 0 OR cardinality(app_read_campus_ids()) > 0))`）（允许 `scheduler_specialist` 在授权病区只读聚合考勤口径，接口直查由路由拦截 `403`）；
    - `INSERT`：`tenant_id = app_current_tenant()` 且（`(app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse') AND ward_id IS NOT NULL AND ward_id = ANY(app_write_ward_ids()))` 或 `(app_actor_role() = 'nursing_dept' AND ward_id IS NULL AND (cardinality(app_write_ward_ids()) > 0 OR cardinality(app_write_department_ids()) > 0 OR cardinality(app_write_campus_ids()) > 0))`）；不授予 `UPDATE`/`DELETE`。
  - `performance_push_batch`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept'` 且（`(scope_level = 'tenant' AND (cardinality(app_read_ward_ids()) > 0 OR cardinality(app_read_department_ids()) > 0 OR cardinality(app_read_campus_ids()) > 0))` 或 `(scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))` 或 `(scope_level = 'department' AND department_id = ANY(app_read_department_ids()))` 或 `(scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))`）；
    - `INSERT`/`UPDATE`：`tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept'` 且按 `scope_level` 校验对应 `app_write_*_ids()`；不授予 `DELETE`。
  - `performance_push_item`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept' AND ward_id = ANY(app_read_ward_ids())`；
    - `INSERT`：`tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept' AND ward_id = ANY(app_write_ward_ids())`；不授予 `UPDATE`/`DELETE`。

### 1.3 有状态降级守卫（`0022 -> 0021`）与 S23 同步
- `downgrade()` 对 5 张 S38 新表及 `settlement_delta_record` 加 `ACCESS EXCLUSIVE` 锁；若任一 S38 新表存在行或 `settlement_delta_record` 存在 `original_record_kind = 'attendance_punch'`，抛出 `Cannot downgrade 0022->0021 while S38 org reports / hospital interface data exists`；否则干净回滚策略、5 表与约束。
- `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0022"`，`REVISIONS` 纳入 `"0021"` 与 `"0022"`。
- `tools/dev/upgrade_rehearsal.py`：同步升级验证至 `"0022"`，新增 `rehearsal_down_0022`（插入合成 `integration_delivery_batch` 后验证 `0022 -> 0021` 被拒且数据完整），保留 `rehearsal_down_0021` 先无状态降至 `"0021"` 再测拒绝。

---

## 2. 后端领域层与 API 路由增量（AC-01 ~ AC-06）

### 2.1 领域模块划分（`api/src/nsched_api/domain/`）
1. `org_reports.py`（五维三口径组织报表与 `.xlsx` 导出）：
   - `query_org_report(conn, principal, *, group_by, month, caliber, duty_caliber, night_caliber, leave_caliber, hours_caliber, allowance_caliber, campus_id, department_id, ward_id, staff_level, staff_id)`：
     - 严格校验调用者组织读权限（越权过滤参数立即抛 `403 ORG_SCOPE_FORBIDDEN`；`nurse` 立即抛 `403 ROLE_FORBIDDEN`）；
     - 解析有效病区集合（`read_ward_ids` ∩ 组织树筛选结果），加载 `site`/`department`/`ward`/`staff` 映射与 `N0–N4` 职级提取；
     - 分别按五大指标独立指定的口径汇总：
       - **值班**：`published_plan` 取 `work_hour_entry(caliber='plan')` + `oncall_schedule_entry(status='published')`；`approved_adjusted` 叠加 `work_hour_entry(caliber='adjusted')`；`actual_attendance` 取 `attendance_punch_record(punch_type='work', routing_mode<>'rejected')` + `oncall_event(status='handed_over')`（实到次数与 `actual_on_duty_minutes`）；
       - **夜班人次**：按各口径过滤 `is_night = true` 统计净人次；
       - **休假**：`published_plan` 统计已发布班表快照 `state='leave'`；`approved_adjusted` 叠加审批通过的请假申请（`period_request` `kind='leave', status='approved'`）与调休核销（`comp_leave_ledger` `entry_type='redeem'`）；`actual_attendance` 统计 `attendance_punch_record(punch_type='leave', routing_mode<>'rejected')` 与有效休假；
       - **工时**：严格分列 `workload_minutes`（人力负荷）与 `performance_minutes`（绩效口径）；
       - **夜班费**：`published_plan` 基于 `work_hour_entry(caliber='plan', night_allowance_eligible=true)` 按生效 `night_allowance_standard` 计算（`delta_amount_cents = 0`）；`approved_adjusted` 汇总当月 `night_allowance_claim_item` + `settlement_delta_record(target_month=month)`；`actual_attendance` 汇总 `approved`/`settled` 状态 `night_allowance_claim_item` + `settlement_delta_record(target_month=month)`；
     - 按 `group_by` 聚合输出每行指标 + `trace`（口径 + 来源记录数）+ `totals` 总计行。
   - `query_nurse_my_report(conn, principal, *, month, caliber)`：仅允许已绑定 `staff_id` 的 `nurse` 读取本人三口径脱敏报表（返回 `duty_count`, `oncall_actual_minutes`, `night_shifts`, `leave_days`, `workload_minutes`, `trace`，**严格不含** `performance_minutes`、`*_cents`、`staff_level`、他人数据）。**严禁查询 5 张 S38 新表且不引入 `SECURITY DEFINER` 旁路**：仅查询 `nurse` 已有本人 RLS 读权的 `work_hour_entry`（含 `caliber='plan'/'adjusted'/'actual'`）、`oncall_event(status='handed_over')`、已发布班表快照与本人 `period_request(kind='leave', status='approved')`。
   - `export_org_report_xlsx(report)`：与 `query_org_report` 共用结果集，生成双 Sheet `.xlsx`（`组织报表汇总` + `口径与来源追溯`），写脱敏 `audit_event`（仅记维度、月份、口径与行数，不含明文姓名）。**`audit_event.ward_id` 兼容 S27/S36 RLS**：若请求指定 `ward_id` 则用 `WardScope(principal, ward_id)`；若未指定 `ward_id` 且调用者为 `head_nurse`/`scheduler_specialist`（`audit_event` RLS 要求 `ward_id IS NOT NULL`），则绑定 `audit_event.ward_id = sorted(effective_ward_ids)[0]`，`nursing_dept`/`dept_head_nurse` 可用 `TenantScope`。
2. `hospital_interfaces.py`（HR 同步、门禁实际考勤、绩效推送与差额重放）：
   - **通用并发防重助手**：计算规范 JSON 的 `payload_sha256`，对 `delivery_id`、`external_punch_id`、`batch_key` 均使用 `SAVEPOINT` 捕获 `UniqueViolation` 后回滚至保存点并回查已存行比对摘要：摘要一致返 `200 OK` + `deduplicated: true`，异摘要抛 `409 INTEGRATION_IDEMPOTENCY_CONFLICT`（并发绝不 500）。
   - **HR 主数据同步（`sync_hr_master`）**：
     - 校验 `require_pc_channel(request)` 与 `principal.role == 'nursing_dept'`；
     - 逐行校验 `ward_code` 存在且在 `principal.write_ward_ids`、`staff_level` 在 `N0–N4`（可空）、手机号格式、同批次无重复 `external_emp_no`；
     - 按 `external_emp_no`（优先）或 `staff_code` 查重匹配；若两者分别命中不同人员抛 `409 HR_IDENTITY_CONFLICT`；
     - **跨病区调动 FK 保护**：若已匹配人员的现有 `staff.ward_id != target_ward_id`，严禁就地 `UPDATE staff SET ward_id`（防止触发全库 17 处复合 FK `23503`）；当 `allow_cross_ward_transfer = false`（默认）时抛 `409 HR_IDENTITY_CONFLICT`；当 `allow_cross_ward_transfer = true` 时归档原病区档案（`archived_at = now()`）并在目标病区新建档案，记录 `hr_sync_record.action = 'transfer'`；
     - 支持 `dry_run=true` 零落库预检；`atomic=true` 时任意行出错整批 `422`/`409` 回滚；成功时更新/新建 `staff` 并写 `hr_sync_record`（脱敏快照）与 `audit_event`。
   - **门禁实际考勤接入（`ingest_attendance_punches`）**：
     - 校验 `require_pc_channel(request)` 与 `principal.role == 'nursing_dept'`；
     - 逐条校验 `external_punch_id`、`clock_out_at > clock_in_at`、时长 `(0, 1440]` 分钟、人员存在且目标病区在 `write_ward_ids`；
     - 按 `Asia/Shanghai` 判定 `is_cross_midnight` 与归属 `work_date`/`settlement_month`（读取该病区 S37 `hours_comp_rule_config.cross_midnight_attribution`）；
     - 幂等检查 `attendance_punch_record(tenant_id, external_punch_id)`（通过 `SAVEPOINT` 防并发，同摘要跳过 `deduplicated`，异摘要抛 `409 INTEGRATION_IDEMPOTENCY_CONFLICT`）；
     - 落账路由（严格遵守外键写入顺序）：
       - 若 `punch_type == 'leave'`：记录 `routing_mode = 'leave_only'`；
       - 否则调用 S37 `is_month_settled(conn, tenant_id, ward_id, settlement_month)`：
         - **未冻结**：先幂等插入 `work_hour_entry`（`caliber='actual', source_kind='actual_attendance', idempotency_key='att:' || external_punch_id`），再插入 `attendance_punch_record` 回填 `work_hour_entry_id` 并标记 `routing_mode='work_hour_entry'`；
         - **已冻结**：先预生成 `punch_id = uuid7()`，调用 S37 `find_next_unsettled_month(...)` 查找首个未结算月，先幂等插入 `settlement_delta_record`（`original_record_id = punch_id`, `original_record_kind='attendance_punch'`, `correction_key='att_late:' || external_punch_id`, `delta_kind='work_hours'`），再插入 `attendance_punch_record(id = punch_id, settlement_delta_id = delta_id, routing_mode='settled_month_delta')`，确保外键有效且绝不触发 `42501`。
   - **绩效推送与差额重放（`push_performance_batch` / `replay_performance_batch` / `export_performance_batch_xlsx`）**：
     - 校验 `require_pc_channel(request)` 与 `principal.role == 'nursing_dept'`；
     - 按 `batch_key` 在 `SAVEPOINT` 内检查幂等；采集目标范围与 `settlement_month` 的排班结果、双口径工时、夜班费明细与 `settlement_delta_record`；
     - 对每条候选记录计算 `record_fingerprint = sha256(canonical_item_json)`：
       - `incremental_delta` 模式：查询 `performance_push_item` 排除已推送的 `(item_kind, source_record_id, record_fingerprint)`，仅写入新增项/新增差额；
       - `full_snapshot` 模式：将完整快照写入 `performance_push_batch.payload_json`，写入 `performance_push_item` 时使用 `ON CONFLICT (tenant_id, item_kind, source_record_id, record_fingerprint) DO NOTHING` 避免重复快照触发唯一键报错；
     - 显式重放 `replay_performance_batch`：仅基于原 `performance_push_batch.payload_json` 追加 `integration_delivery_batch(status='replayed', replayed_from_batch_id=...)` 并递增 `replay_count`，不重复插入 `performance_push_item`。
3. `excel_supplement.py`（Excel 临时异动补录）：
   - 复用 `openpyxl`（参照 `domain/staff_import.py` 安全边界：`MAX_FILE_BYTES = 2MB`, `MAX_ROWS = 500`）；
   - 提供 `staff_change` 与 `attendance_supplement` 两类模板生成、dry-run 预检（返回行级错误与 `will_route_to_delta: bool` 冻结月提示）与确认提交（分别复用 `sync_hr_master` 与 `ingest_attendance_punches` 的核心校验、幂等防重与冻结月差额护栏，权限开放给持有目标病区 `write_ward_ids` 的 `head_nurse` / `dept_head_nurse` / `nursing_dept`）。

### 2.2 API 路由清单（注册于 `api/src/nsched_api/app.py`）
1. `routes/org_reports.py`（前缀 `/api/v1/org-reports`）：
   - `GET /api/v1/org-reports/summary`（五维三口径汇总，支持全表 `caliber` 及各指标独立 `*_caliber`；`nurse` 返 `403`）
   - `GET /api/v1/org-reports/export.xlsx`（五维三口径 `.xlsx` 导出，与 JSON 100% 一致，写脱敏审计；`nurse` 返 `403`）
   - `GET /api/v1/org-reports/my-report`（`nurse` 本人脱敏多口径报表，零金额/零绩效/零能级/零他人）
2. `routes/hospital_interfaces.py`（前缀 `/api/v1/integrations`）：
   - `GET /api/v1/integrations/batches`（投递批次台账，含 `contract_mode` 标识；`nurse`/`scheduler_specialist` 返 `403`）
   - `GET /api/v1/integrations/batches/{batch_id}`（批次详情与明细记录）
   - `POST /api/v1/integrations/hr/sync`（HR 主数据同步，限 `nursing_dept` + `require_pc_channel` + `Idempotency-Key`）
   - `POST /api/v1/integrations/attendance/punches`（门禁实际考勤接入，限 `nursing_dept` + `require_pc_channel` + `Idempotency-Key`）
   - `POST /api/v1/integrations/performance/push`（绩效推送生成/增量差额推送，限 `nursing_dept` + `require_pc_channel` + `Idempotency-Key`）
   - `GET /api/v1/integrations/performance/batches` / `GET /api/v1/integrations/performance/batches/{batch_id}`（限 `nursing_dept`）
   - `POST /api/v1/integrations/performance/batches/{batch_id}/replay`（显式批次重放，限 `nursing_dept` + `require_pc_channel` + `Idempotency-Key`）
   - `GET /api/v1/integrations/performance/batches/{batch_id}/export.xlsx`（绩效批次 `.xlsx` 拉取导出，限 `nursing_dept`）
   - `GET /api/v1/integrations/excel-supplement/template.xlsx`（下载补录模板：`?kind=staff_change|attendance_supplement`）
   - `POST /api/v1/integrations/excel-supplement/preview`（上传 `.xlsx` 预检 dry-run）
   - `POST /api/v1/integrations/excel-supplement/commit`（上传 `.xlsx` 确认提交，`require_pc_channel` + `Idempotency-Key`）

---

## 3. 前端路由、组件与性能边界（AC-08 ~ AC-09）

### 3.1 严格不变式
- `web/src/App.tsx` 中 `PAGES` 严格保持 **8 项**不变；将 `{ key: "org-reports", label: "组织报表与接口", icon: <FundProjectionScreenOutlined /> }` 加入 `EXTRA_PAGES` 并从 `siderDashboardPages` 排除，确保 `head_nurse` PC 侧边栏 `.app-sider .ant-menu-item` 恒为 **8 项**；
- 顶栏新增轻量入口 `data-testid="header-org-reports-link"`（390px 窄屏 `narrow` 模式下仅显图标并带 `aria-label="组织报表与接口"`，确保 0px 水平溢出）；在 `web/src/pages/Statistics.tsx` 顶部工具栏新增 `data-testid="statistics-org-reports-link"` 快捷跳转按钮；
- 绝不修改 `web/src/components/RosterGrid.tsx`，保障 200 人滚动 `p95 <= 33ms` 零退化。

### 3.2 页面与组件拆分
1. `web/src/api/types.ts` & `web/src/labels.ts`：新增五维枚举、三口径枚举、接口类型、投递状态、合约模式（`synthetic_contract` / `hospital_live`）中文标签。
2. `web/src/components/OrgReportsTab.tsx`：五维（院区/大科/病区/职级 N0–N4/个人）切换、月份与组织树筛选、主口径切换 + 五大指标独立口径覆盖器、汇总表格（附口径与来源记录数追溯 Tag）、`.xlsx` 导出按钮。
3. `web/src/components/HospitalInterfacesTab.tsx`：显式展示「合成契约测试环境 / PRD §17.9 院方真实环境联调待外部对接」Alert；提供 HR 主数据同步契约演练、门禁考勤接入契约演练（含冻结月差额路由展示）、绩效推送/增量差额重放/批次 `.xlsx` 下载与统一投递批次台账表格。
4. `web/src/components/ExcelSupplementTab.tsx`：选择补录类型（人员异动 / 考勤补录）、下载模板 `.xlsx`、上传文件执行 dry-run 预检（表格展示行级错误与冻结月转差额提示）、无错时确认提交并展示入账/差额结果。
5. `web/src/pages/OrgReports.tsx`（路由 `#/org-reports`）：对管理者展示上述 3 页签（非 `nursing_dept` 仅开放允许的 Tab 与按钮）；对 `nurse` 仅展示脱敏的「我的多口径报表」只读视图（支持切换三口径，零金额/零夜班费/零绩效工时/零接口元素）。

---

## 4. 验证与回归策略

- **后端 TDD 专项测试**：
  - `api/tests/test_s38_migration_rls.py`：迁移 `0022`、5 表复合 FK、唯一键、5 表双层 fail-closed RLS、`nurse` 查 5 表恒 0 行、`0022 -> 0021` 有状态降级守卫、S23 `upgrade_preflight` 与 S05 AC-09 静态守卫；
  - `api/tests/test_s38_hr_attendance_interfaces.py`：HR 主数据同步（身份关联、增量留痕、幂等 `200`/`409`、未知病区/冲突拒绝）、门禁实际考勤（跨午夜归属、未冻结月自动写 `work_hour_entry`、已冻结月安全降级写 `settlement_delta_record` 不触发 `42501`、重复投递防重与异常打卡拒绝）、PC-only `403 PUBLISH_PC_ONLY` 与权限隔离；
  - `api/tests/test_s38_performance_excel_supplement.py`：绩效推送幂等生成、增量差额推送不重复推旧记录、新增差额精准纳入、显式批次重放与 `.xlsx` 导出一致性；Excel 临时异动补录模板、dry-run 预检（含错误行与冻结月提示）与幂等提交；
  - `api/tests/test_s38_org_reports_export.py`：五维（院区/大科/病区/职级 N0–N4/个人）聚合、三口径切换与指标级独立口径追溯、`.xlsx` 与 JSON 100% 一致、脱敏审计（不含明文姓名）、跨范围 `403` 与 `nurse` 脱敏 `my-report`。
- **S23 演练验证**：运行 `tools/dev/upgrade_rehearsal.py` 验证全链 `0007 -> 0022` 升级、维护、备份恢复与 `0022 -> 0021` 有状态降级拒绝全绿。
- **真实 Chrome E2E**：新增 `web/e2e/s38-org-reports-hospital-interfaces.mjs` 接入 `web/e2e/run.mjs`，验收桌面 `1440×900` 与移动 `390×844` 全流程、0 console/pageerror、0px 溢出、200 人 `p95 <= 33ms` 与既有 677 项 + S38 新增项全绿。
