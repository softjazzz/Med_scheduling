# S36（4C）分级听班与事件台账 — 实施计划

本计划仅写 S36 增量设计；既有组织权限与双层 RLS 基线见 [S27 plan](../S27-org-staff-authorization/plan.md)，路线 A 听班槽位见 [S26 plan](../S26-multi-assignment-compatibility/plan.md)，周审批发布与 PC 通道守卫见 [S31 plan](../S31-weekly-approval-publish-workbench/plan.md)，大科写范围 GUC 见 [S32 plan](../S32-dept-joint-solve-smart-drawer/plan.md)，BCC 通知与 `#/mobile` 见 [S35 plan](../S35-requests-open-shifts-mobile-h5/plan.md)，升级预检与演练见 [S23 plan](../S23-upgrade-preflight-recovery/plan.md)。

---

## 1. 数据库迁移 `0020` 与 S23 同步（AC-06）

### 1.1 迁移文件：`api/src/nsched_api/migrations/versions/0020_s36_tiered_oncall_event_ledger.py`
- `revision = "0020"`，`down_revision = "0019"`。
- **GUC 辅助函数增量**：
  - 新增 `app_write_campus_ids() RETURNS uuid[]`（读取 `app.write_campus_ids`，复用 `app_uuid_list`）；同步在 `api/src/nsched_api/db.py` 的 `Database.tx(...)` 与 `tx_for_principal(...)` 注入 `set_config('app.write_campus_ids', ..., true)`。
- **既有表约束与策略增量**：
  - `bcc_notification`：更新 `bcc_notification_event_type_check` 纳入 `'oncall_published'`、`'oncall_called'`、`'oncall_arrived'`、`'oncall_handed_over'`。
- **4 张新表与复合外键**：
  1. `oncall_definition`（分级听班定义）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`tier text NOT NULL CHECK (tier IN ('standby', 'oncall_tier2', 'oncall_tier3'))`、`scope_level text NOT NULL CHECK (scope_level IN ('ward', 'department', 'campus'))`、`scope_id uuid NOT NULL`、`ward_id uuid`、`department_id uuid`、`campus_id uuid`、`name text NOT NULL`、`description text NOT NULL DEFAULT ''`、`group_name text NOT NULL DEFAULT '默认分组'`、`shift_code text NOT NULL`、`default_segments jsonb NOT NULL DEFAULT '[]'::jsonb`、`rotation_enabled boolean NOT NULL DEFAULT true`、`active boolean NOT NULL DEFAULT true`、`version integer NOT NULL DEFAULT 1`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (tenant_id, tier, scope_level, scope_id, id)`
       - `CHECK ((tier = 'standby' AND scope_level = 'ward' AND ward_id = scope_id AND department_id IS NULL AND campus_id IS NULL) OR (tier = 'oncall_tier2' AND scope_level = 'department' AND department_id = scope_id AND ward_id IS NULL AND campus_id IS NULL) OR (tier = 'oncall_tier3' AND scope_level = 'campus' AND campus_id = scope_id AND ward_id IS NULL AND department_id IS NULL))`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：
       - `UNIQUE INDEX oncall_definition_active_name_uniq ON oncall_definition (tenant_id, tier, scope_level, scope_id, name) WHERE active`
       - `INDEX oncall_definition_scope_idx ON oncall_definition (tenant_id, scope_level, scope_id, tier)`
  2. `oncall_rotation_member`（轮转顺序与人员资格）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`definition_id uuid NOT NULL`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`group_name text NOT NULL DEFAULT '默认分组'`、`sort_order integer NOT NULL CHECK (sort_order >= 0)`、`qualified boolean NOT NULL DEFAULT true`、`active boolean NOT NULL DEFAULT true`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `UNIQUE (definition_id, staff_id)`
       - `FOREIGN KEY (tenant_id, definition_id) REFERENCES oncall_definition (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
     - 索引：`oncall_rotation_member_order_idx (tenant_id, definition_id, sort_order, id)`。
  3. `oncall_schedule_entry`（二值大科级 / 三值院区级独立听班排班与发布）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`definition_id uuid NOT NULL`、`tier text NOT NULL CHECK (tier IN ('oncall_tier2', 'oncall_tier3'))`、`scope_level text NOT NULL CHECK (scope_level IN ('department', 'campus'))`、`scope_id uuid NOT NULL`、`department_id uuid`、`campus_id uuid`、`duty_date date NOT NULL`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`shift_code text NOT NULL`、`segments jsonb NOT NULL DEFAULT '[]'::jsonb`、`shift_start_at timestamptz NOT NULL`、`shift_end_at timestamptz NOT NULL CHECK (shift_end_at > shift_start_at)`、`status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'superseded'))`、`published_version integer CHECK (published_version IS NULL OR published_version >= 1)`、`published_by uuid`、`published_at timestamptz`、`note text`、`version integer NOT NULL DEFAULT 1`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `CHECK ((tier = 'oncall_tier2' AND scope_level = 'department' AND department_id = scope_id AND campus_id IS NULL) OR (tier = 'oncall_tier3' AND scope_level = 'campus' AND campus_id = scope_id AND department_id IS NULL))`
       - `CHECK ((status = 'published' AND published_version IS NOT NULL AND published_at IS NOT NULL) OR (status <> 'published'))`
       - `FOREIGN KEY (tenant_id, tier, scope_level, scope_id, definition_id) REFERENCES oncall_definition (tenant_id, tier, scope_level, scope_id, id)`
       - `FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, published_by) REFERENCES app_user (tenant_id, id)`
     - 索引：
       - `UNIQUE INDEX oncall_schedule_active_entry_uniq ON oncall_schedule_entry (tenant_id, definition_id, duty_date, staff_id) WHERE status IN ('draft', 'published')`
       - `INDEX oncall_schedule_scope_date_idx ON oncall_schedule_entry (tenant_id, scope_level, scope_id, duty_date, status)`
  4. `oncall_event`（呼叫 → 签到到岗 → 交接事件台账）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`tier text NOT NULL CHECK (tier IN ('standby', 'oncall_tier2', 'oncall_tier3'))`、`scope_level text NOT NULL CHECK (scope_level IN ('ward', 'department', 'campus'))`、`scope_id uuid NOT NULL`、`ward_id uuid`、`department_id uuid`、`campus_id uuid`、`staff_id uuid NOT NULL`、`staff_ward_id uuid NOT NULL`、`duty_date date NOT NULL`、`source_kind text NOT NULL CHECK (source_kind IN ('ward_roster_assignment', 'tiered_oncall_schedule'))`、`source_ward_id uuid`、`source_period_id uuid`、`source_roster_version integer CHECK (source_roster_version IS NULL OR source_roster_version >= 1)`、`source_assignment_id text`、`source_schedule_entry_id uuid`、`shift_code text NOT NULL`、`shift_start_at timestamptz NOT NULL`、`shift_end_at timestamptz NOT NULL CHECK (shift_end_at > shift_start_at)`、`status text NOT NULL DEFAULT 'called' CHECK (status IN ('called', 'arrived', 'handed_over', 'cancelled'))`、`call_reason text NOT NULL DEFAULT ''`、`called_by uuid NOT NULL`、`called_at timestamptz NOT NULL`、`arrived_by uuid`、`arrived_at timestamptz`、`arrival_note text`、`handed_over_by uuid`、`handed_over_at timestamptz`、`handover_note text`、`actual_on_duty_minutes integer CHECK (actual_on_duty_minutes IS NULL OR actual_on_duty_minutes >= 0)`、`cancelled_by uuid`、`cancelled_at timestamptz`、`cancel_reason text`、`version integer NOT NULL DEFAULT 1`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - tier ↔ scope_level ↔ `ward_id`/`department_id`/`campus_id` 强绑定 `CHECK`
       - `source_kind` 对应引用列完整性 `CHECK`：
         `CHECK ((source_kind = 'ward_roster_assignment' AND source_ward_id IS NOT NULL AND source_period_id IS NOT NULL AND source_roster_version IS NOT NULL AND source_assignment_id IS NOT NULL AND source_schedule_entry_id IS NULL) OR (source_kind = 'tiered_oncall_schedule' AND source_schedule_entry_id IS NOT NULL AND source_ward_id IS NULL AND source_period_id IS NULL AND source_roster_version IS NULL AND source_assignment_id IS NULL))`
       - 备班来源病区一致性 `CHECK (tier <> 'standby' OR source_ward_id = ward_id)`（兼容跨病区支援的护士 `staff_ward_id <> source_ward_id`）
       - 时间轴单调与实到分钟 DB 级强校验 `CHECK`：
         - `CHECK (arrived_at IS NULL OR arrived_at >= called_at)`
         - `CHECK (handed_over_at IS NULL OR (arrived_at IS NOT NULL AND handed_over_at >= arrived_at))`
         - `CHECK ((status = 'handed_over' AND arrived_at IS NOT NULL AND handed_over_at IS NOT NULL AND actual_on_duty_minutes = floor(extract(epoch FROM (handed_over_at - arrived_at)) / 60)::integer) OR (status <> 'handed_over' AND actual_on_duty_minutes IS NULL))`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, source_ward_id, source_period_id) REFERENCES schedule_period (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, source_period_id, source_roster_version) REFERENCES roster_version (tenant_id, period_id, version)`（复用 `0016` 既有唯一约束）
       - `FOREIGN KEY (tenant_id, source_schedule_entry_id) REFERENCES oncall_schedule_entry (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, called_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, arrived_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, handed_over_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, cancelled_by) REFERENCES app_user (tenant_id, id)`
     - 并发防线与查询索引：
       - `CREATE UNIQUE INDEX oncall_event_staff_active_arrived_uniq ON oncall_event (tenant_id, staff_id) WHERE status = 'arrived';`
       - `CREATE INDEX oncall_event_scope_date_idx ON oncall_event (tenant_id, scope_level, scope_id, duty_date DESC, called_at DESC);`
       - `CREATE INDEX oncall_event_staff_date_idx ON oncall_event (tenant_id, staff_id, duty_date DESC);`

### 1.2 双层 Fail-Closed RLS 与防篡改触发器
- **4 张新表全部 `ENABLE ROW LEVEL SECURITY` 并仅授予 `nsched_app` `SELECT, INSERT, UPDATE`**（`oncall_rotation_member` 额外允许 `DELETE` 以便维护成员增删；`oncall_event` 与 `oncall_schedule_entry` 严禁 `DELETE`）。
- **`oncall_definition`**：
  - `SELECT`：`tenant_id = app_current_tenant()` 且按 `scope_level` 校验读范围：
    - `ward`：`ward_id = ANY(app_read_ward_ids())`；
    - `department`：`department_id = ANY(app_read_department_ids())`；
    - `campus`：`campus_id = ANY(app_read_campus_ids())`。
  - `INSERT` / `UPDATE`：`tenant_id = app_current_tenant()` 且按 `scope_level` 校验分级写权：
    - `ward`：`app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept') AND ward_id = ANY(app_write_ward_ids())`；
    - `department`：`app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND department_id = ANY(app_write_department_ids())`；
    - `campus`：`app_actor_role() = 'nursing_dept' AND campus_id = ANY(app_write_campus_ids())`。
- **`oncall_rotation_member`**：通过 `EXISTS (SELECT 1 FROM oncall_definition d WHERE d.id = oncall_rotation_member.definition_id AND d.tenant_id = oncall_rotation_member.tenant_id AND ...)` 继承与 `oncall_definition` 相同的读写范围判定。
- **`oncall_schedule_entry`**：
  - `SELECT`：`tenant_id = app_current_tenant()` 且（管理读范围匹配 `department_id`/`campus_id`，或 `app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id() AND status = 'published'` 本人可读已发布班次）。
  - `INSERT` / `UPDATE`：`tenant_id = app_current_tenant()` 且 `department` 限 `dept_head_nurse`/`nursing_dept` + `department_id = ANY(app_write_department_ids())`，`campus` 限 `nursing_dept` + `campus_id = ANY(app_write_campus_ids())`。
- **`oncall_event`**（分角色、分状态策略 + 列级防篡改触发器）：
  - `org_oncall_event_select`：`tenant_id = app_current_tenant()` 且：
    - 管理读：`app_actor_role() <> 'nurse'` 且（`(scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))` 或 `(scope_level = 'department' AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND department_id = ANY(app_read_department_ids()))` 或 `(scope_level = 'campus' AND app_actor_role() = 'nursing_dept' AND campus_id = ANY(app_read_campus_ids()))`）；
    - 本人读：`app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id()`。
  - `org_oncall_event_manager_insert` / `org_oncall_event_manager_update`：同 `oncall_definition` 三级管理写权（`ward` 校验 `app_write_ward_ids()`、`department` 校验 `app_write_department_ids()`、`campus` 校验 `app_write_campus_ids()`）。
  - `org_oncall_event_nurse_arrive`：`FOR UPDATE USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nurse' AND app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id() AND status = 'called') WITH CHECK (... AND status = 'arrived' AND arrived_by = app_actor_user_id() AND arrived_at IS NOT NULL)`。
  - `org_oncall_event_nurse_handover`：`FOR UPDATE USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nurse' AND app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id() AND status = 'arrived') WITH CHECK (... AND status = 'handed_over' AND handed_over_by = app_actor_user_id() AND handed_over_at IS NOT NULL AND actual_on_duty_minutes IS NOT NULL)`。
  - **`BEFORE UPDATE` 触发器 `guard_oncall_event_nurse_columns()`**：当 `app_actor_role() = 'nurse'` 时：
    - 强制 `NEW.version = OLD.version + 1`；
    - 强制全部不可变列（`id`、`tenant_id`、`tier`、`scope_level`、`scope_id`、`ward_id`、`department_id`、`campus_id`、`staff_id`、`staff_ward_id`、`duty_date`、`source_kind`、`source_ward_id`、`source_period_id`、`source_roster_version`、`source_assignment_id`、`source_schedule_entry_id`、`shift_code`、`shift_start_at`、`shift_end_at`、`call_reason`、`called_by`、`called_at`、`cancelled_by`、`cancelled_at`、`cancel_reason`、`created_at`）均 `IS NOT DISTINCT FROM OLD.*`；
    - `OLD.status = 'called' AND NEW.status = 'arrived'`：允许变更列白名单仅限 `status`、`arrived_by`、`arrived_at`、`arrival_note`、`version`、`updated_at`（`handed_over_*` 与 `actual_on_duty_minutes` 须 `IS NOT DISTINCT FROM OLD.*`）；
    - `OLD.status = 'arrived' AND NEW.status = 'handed_over'`：允许变更列白名单仅限 `status`、`handed_over_by`、`handed_over_at`、`handover_note`、`actual_on_duty_minutes`、`version`、`updated_at`（`arrived_*` 与 `arrival_note` 须 `IS NOT DISTINCT FROM OLD.*`，且 `actual_on_duty_minutes` 由表级 `CHECK` 与触发器双重校验等于 `floor(extract(epoch FROM (NEW.handed_over_at - NEW.arrived_at)) / 60)::integer`）；
    - 任意越界列修改或非法转换直接 `RAISE EXCEPTION 'Nurse may not modify immutable oncall_event columns' USING ERRCODE = '42501'`。
- **`bcc_notification` 与 `audit_event` 策略对齐**：
  - `bcc_notification`：管理者写入严格复用 `0019` 的 `org_bcc_insert`（`ward_id = ANY(app_write_ward_ids())`，因 `write_department_ids`/`write_campus_ids` 已按 `0013` 向下自动展开覆盖全部下属病区，**绝不**放宽至 `app_read_ward_ids()`）；仅新增 `org_bcc_insert_oncall_nurse_self` 允许 `nurse` 在自签到/自交接时向本人（`recipient_user_id = app_actor_user_id() AND recipient_staff_id = app_actor_staff_id() AND event_type IN ('oncall_arrived', 'oncall_handed_over')`）写入回执通知。
  - `audit_event`：凡关联具体护士的事件审计（呼叫/签到/交接/取消及护士本人导出）一律传 `ward_id = coalesce(event.ward_id, event.staff_ward_id)`（复用 `0013` `org_audit_insert`）；仅大科级定义/排班/台账导出写 `ward_id = NULL`，同步为 `dept_head_nurse` 新增 `org_audit_dept_insert` 与 `org_audit_dept_select`（限定 `ward_id IS NULL AND app_actor_role() = 'dept_head_nurse' AND actor_user_id = app_actor_user_id()`），既保障大科级审计可写可查，又避免跨大科泄露。

### 1.3 有状态降级守卫（`0020 -> 0019`）与 S23 同步
- `downgrade()` 首先对 `oncall_event, oncall_schedule_entry, oncall_rotation_member, oncall_definition, bcc_notification` 加 `ACCESS EXCLUSIVE` 锁；若任一 S36 新表存在行或 `bcc_notification` 存在 `event_type IN ('oncall_published', 'oncall_called', 'oncall_arrived', 'oncall_handed_over')`，显式 `RAISE EXCEPTION 'Cannot downgrade 0020->0019 while S36 tiered oncall data exists'`；否则依次回滚策略、触发器、4 张新表、`app_write_campus_ids()` 与 `bcc_notification` 约束。
- `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0020"`，`REVISIONS` 纳入 `"0019"` 与 `"0020"`。
- `tools/dev/upgrade_rehearsal.py`：
  - `upgraded_to_0020` 与 `backup_restored_to_new_database` 校验 `"0020"`；
  - 新增 `rehearsal_down_0020`（插入合成 `oncall_definition` 数据后验证 `0020 -> 0019` 被拒且数据完整）；
  - `rehearsal_down_0019` 先无状态降级至 `"0019"` 后执行原 `0019 -> 0018` 拒绝校验。

---

## 2. 后端领域层、算法与路由增量（AC-01 ~ AC-05）

### 2.1 权限辅助扩展（`auth.py` + `db.py`）
- `Principal` 新增：
  - `can_read_oncall_scope(scope_level: str, scope_id: uuid.UUID) -> bool`：
    - `ward`：`scope_id in self.read_ward_ids`（`nurse` 仅限读本人事件，不读全病区配置管理视图或由路由过滤）；
    - `department`：`self.role in ("dept_head_nurse", "nursing_dept") and scope_id in self.read_department_ids`；
    - `campus`：`self.role == "nursing_dept" and scope_id in self.read_campus_ids`。
  - `can_manage_oncall_scope(scope_level: str, scope_id: uuid.UUID) -> bool`：
    - `ward`：`self.role in ("head_nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept") and scope_id in self.write_ward_ids`；
    - `department`：`self.role in ("dept_head_nurse", "nursing_dept") and scope_id in self.write_department_ids`；
    - `campus`：`self.role == "nursing_dept" and scope_id in self.write_campus_ids`。

### 2.2 跨日归属与在岗冲突算法（`domain/oncall.py`）
- **时段展开**（`expand_shift_window(duty_date, segments)`，固定 `Asia/Shanghai`）：
  - 对 `segments[]` 中每段 `{start: "HH:MM", end: "HH:MM", day_offset: 0|1}`：
    - `seg_start = datetime.combine(duty_date + timedelta(days=day_offset), parse_time(start), tzinfo=SHANGHAI)`
    - `end_date = seg_start.date() + (timedelta(days=1) if parse_time(end) <= parse_time(start) else timedelta(0))`
    - `seg_end = datetime.combine(end_date, parse_time(end), tzinfo=SHANGHAI)`
  - 听班有效呼叫窗口取半开区间 `[shift_start_at, shift_end_at)`（其中 `shift_start_at = min(seg_start)`、`shift_end_at = max(seg_end)`），要求 `shift_start_at <= called_at < shift_end_at`（否则 `422 ONCALL_TIME_OUT_OF_SHIFT_WINDOW`）；临床延时到岗/延时交接（`arrived_at >= called_at`、`handed_over_at >= arrived_at`，允许晚于 `shift_end_at`）仍精确归属原 `duty_date`。
- **锁序与幂等**：
  - 所有写接口使用 `run_write(request, scope, key, payload, operation)` 强制 `Idempotency-Key`；
  - 呼叫与签到锁序：`SELECT pg_advisory_xact_lock(hashtextextended('oncall_staff:' || staff_id::text, 0))` →（若为签到/交接/取消）`SELECT ... FROM oncall_event WHERE id = %s FOR UPDATE`；
  - `/arrive` 冲突优先级：
    1. `run_write` 先查 `idempotency_record`：相同 `Idempotency-Key` + 相同请求体直接重放首次 `200`（不递增 `version`、不重发审计）；相同 key 不同请求体返 `422 IDEMPOTENCY_KEY_REUSED`；
    2. 不同 key 进入 `operation` 锁行后，**优先检查 `row["status"] in ("arrived", "handed_over")`** → 立即抛 `409 ONCALL_ALREADY_ARRIVED`（优先于 `expected_version` 校验，避免已签到重试被误报为 `409 VERSION_CONFLICT`）；
    3. 再检查 `row["status"] != "called"` → `409 ONCALL_INVALID_STATE_TRANSITION`；
    4. 最后校验 `expected_version`（若传入且 `!= row["version"]`）→ `409 VERSION_CONFLICT`；
    5. 数据库层另有 `oncall_event_staff_active_arrived_uniq` 兜底映射为 `409 ONCALL_DUTY_CONFLICT`。
- **全级别/全病区在岗冲突检测（消除跨级 RLS 盲区）**：
  - 迁移 `0020` 新增只读 `SECURITY DEFINER` 函数 `check_staff_oncall_duty_conflict(p_staff_id uuid, p_check_at timestamptz, p_exclude_event_id uuid DEFAULT NULL) RETURNS jsonb`（`SET search_path = public`，`REVOKE ALL FROM PUBLIC; GRANT EXECUTE TO nsched_app`）：
    1. **入口鉴权**：核验 `v_tenant := app_current_tenant()` 非空且 `p_staff_id` 属该租户；核验调用方为本人（`app_actor_role() = 'nurse' AND app_actor_staff_id() = p_staff_id`）或对该护士所属病区有读写权的管理者（`app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept') AND (staff.ward_id = ANY(app_write_ward_ids()) OR staff.ward_id = ANY(app_read_ward_ids()))`），否则 `RAISE EXCEPTION 'Unauthorized conflict check' USING ERRCODE = '42501'`；
    2. **全级别 `oncall_event` 冲突检查**：跨 `standby`/`oncall_tier2`/`oncall_tier3` 统一查询同租户 `p_staff_id` 下 `id IS DISTINCT FROM p_exclude_event_id` 且 `(status = 'arrived' OR (status = 'handed_over' AND arrived_at <= p_check_at AND p_check_at < handed_over_at))` 的记录（解决 `head_nurse` 看不到二/三值、`dept_head_nurse` 看不到三值的 RLS 盲区）；命中返回 `{conflict_kind: "active_oncall_event", conflict_event_id, tier, duty_date, arrived_at}`；
    3. **全病区已发布主班冲突检查**：查询同租户覆盖 `[check_local_date - 1d, check_local_date + 1d]` 的全部已发布 `schedule_period`（含该护士本病区及跨病区支援已发布班表）对应 `roster_version` 中 `slot = 'primary'` 且班种 `state = 'work'`（排除 `rest`/`leave`/`oncall_only`）的记录，展开 `Asia/Shanghai` 半开区间 `[seg_start, seg_end)`；若 `seg_start <= p_check_at < seg_end`，返回 `{conflict_kind: "published_primary_shift", date, shift_code, segment_start, segment_end}`（仅当 `ward_id = ANY(app_read_ward_ids())` 时附带 `ward_id`/`period_id`/`roster_version`，对越权病区自动脱敏不泄露名称与 ID）；
    4. 无冲突返回 `NULL`；Python 层 `check_oncall_duty_conflict(...)` 调用该函数，非 `NULL` 时统一抛 `409 ONCALL_DUTY_CONFLICT` 附 `detail.conflict`。

### 2.3 API 路由与 Excel 导出（`routes/oncall.py` + `domain/oncall_export.py`）
全部挂载于 `/api/v1/oncall/...`（在 `app.py` 注册 `oncall` 路由）；所有写接口均强制 `Idempotency-Key` 并写 `audit_event`（事件级审计固定传 `ward_id = coalesce(event.ward_id, event.staff_ward_id)`，大科/院区定义、排班及台账导出传 `ward_id = NULL`）：
- **定义与轮转（AC-01）**：
  - `GET /api/v1/oncall/definitions`（支持 `tier`, `scope_level`, `scope_id`, `include_inactive`）
  - `POST /api/v1/oncall/definitions`（需 `Idempotency-Key`，分级写鉴权）
  - `PATCH /api/v1/oncall/definitions/{definition_id}`（需 `Idempotency-Key` + `expected_version`）
  - `PUT /api/v1/oncall/definitions/{definition_id}/rotation`（需 `Idempotency-Key` + `expected_version`，整体更新轮转顺序与成员资格列表并递增定义 `version`，校验全部成员均属目标组织树下未归档在册人员）
- **分级排班与发布（AC-02）**：
  - `GET /api/v1/oncall/schedules`（支持 `tier`, `scope_level`, `scope_id`, `date_from`, `date_to`, `status`；当 `tier == 'standby'` 时聚合返回病区已发布班表中的 `slot = 'standby'` 权威班次；`oncall_tier2`/`oncall_tier3` 返回 `oncall_schedule_entry` 并可合并病区已发布同级听班）
  - `POST /api/v1/oncall/schedules/generate`（需 `Idempotency-Key`；按轮转顺序为二值/三值生成指定日期区间草案）
  - `POST /api/v1/oncall/schedules`（需 `Idempotency-Key`；手工新增/调整二值/三值草案条目，修改既有条目校验 `expected_version`）
  - `POST /api/v1/oncall/schedules/publish`（需 `Idempotency-Key` + `require_pc_channel(request)`；按大科/院区批量发布选定区间二值/三值草案并触发 `oncall_published` BCC 通知）
- **呼叫、签到、交接、取消与导出（AC-02 ~ AC-05）**：
  - `GET /api/v1/oncall/events`（支持 `tier`, `scope_level`, `scope_id`, `date_from`, `date_to`, `status`, `mine_only`；`nurse` 强制仅返回本人脱敏投影）
  - `GET /api/v1/oncall/events/{event_id}`
  - `POST /api/v1/oncall/events`（需 `Idempotency-Key`；发起呼叫：校验已发布班次、半开窗口与 `check_staff_oncall_duty_conflict`；触发 `oncall_called` BCC 通知）
  - `POST /api/v1/oncall/events/{event_id}/arrive`（需 `Idempotency-Key` + 可选 `expected_version`；签到到岗：本人或有权管理者；相同 key 幂等重放，不同 key 对已签到事件优先返 `409 ONCALL_ALREADY_ARRIVED`，并执行 `check_staff_oncall_duty_conflict`）
  - `POST /api/v1/oncall/events/{event_id}/handover`（需 `Idempotency-Key` + `expected_version`；完成交接：本人或有权管理者；计算 `actual_on_duty_minutes`；触发 `oncall_handed_over` BCC 通知）
  - `POST /api/v1/oncall/events/{event_id}/cancel`（需 `Idempotency-Key` + `expected_version`；取消呼叫：有权管理者；仅允许 `called -> cancelled`）
  - `GET /api/v1/oncall/events/export.xlsx`（复用 `list_oncall_events` 同一查询与投影函数，使用 `openpyxl` 生成 `.xlsx`，列包含：级别、组织范围、归属日、值班护士、班次代码、听班时段、呼叫时间、到岗时间、交接时间、实到分钟数、状态、呼叫/交接备注；写 `audit_event(action='oncall.export_ledger')`）。

---

## 3. 前端路由、组件与性能边界（AC-07 ~ AC-08）

### 3.1 严格不变式
- `web/src/App.tsx` 中 `PAGES` 保持严格 8 项不变，确保 `head_nurse` PC `.app-sider .ant-menu-item` 恒为 8 项；
- 将 `{ key: "oncall", label: "分级听班", icon: <PhoneOutlined /> }` 加入 `EXTRA_PAGES`，并在顶栏新增轻量入口按钮 `data-testid="header-oncall-link"` 跳转 `#/oncall`；
- 绝不修改 `web/src/components/RosterGrid.tsx` 虚拟滚动逻辑与 `ROW_HEIGHT = 41`，确保 200 人滚动 `p95 <= 33ms` 零退化。

### 3.2 页面与组件拆分
1. `web/src/api/types.ts` & `web/src/labels.ts`：新增分级听班定义、轮转成员、分级排班、事件台账类型定义与中文标签（`ONCALL_TIER_TEXT`、`ONCALL_EVENT_STATUS_TEXT`、新增 BCC 通知事件文案）。
2. `web/src/components/OncallDefinitionsTab.tsx`：备班/二值/三值定义列表、新增/编辑弹窗（名称、描述、分组、班次代码、默认起止时段）与轮转顺序维护抽屉（上移/下移/添加/移除成员）。
3. `web/src/components/OncallSchedulesTab.tsx`：二值（大科级）/三值（院区级）按轮转生成草案、手工新增与 PC 端发布；备班只读展示病区已发布备班班次。
4. `web/src/components/OncallEventsTab.tsx`：事件台账筛选条、发起呼叫弹窗（选已发布班次 + 呼叫时刻 + 原因）、事件表格（归属日、状态标签、时间轴、实到分钟数、签到/交接/取消操作按钮）、重复签到与在岗冲突结构化提示、Excel 导出按钮。
5. `web/src/pages/OncallLedger.tsx`（路由 `#/oncall`）：整合上述 3 页签，顶部展示组织范围切换与「仅记录实到分钟，整段听班不计出勤」业务口径说明。
6. `web/src/pages/MobilePortal.tsx`（路由 `#/mobile`）：在「意愿与开放班」页签（`actions`）顶部增量挂载「我的听班与签到」卡片（`data-testid="mobile-oncall-card"`），列出护士本人待签到/在岗中/已交接事件，提供一键「签到到岗」与「完成交接」按钮（`390×844` 零水平溢出）。

---

## 4. 验证与回归策略

- **后端 TDD 专项测试**：
  - `api/tests/test_s36_migration_rls.py`：迁移 `0020`、复合 FK、部分唯一索引、双层 fail-closed RLS、护士列防篡改触发器直连验证、`0020 -> 0019` 有状态降级守卫、S23 `upgrade_preflight` 与 S05 AC-09 静态检查；
  - `api/tests/test_s36_oncall_definitions_publish.py`：备班/二值/三值配置与轮转顺序维护、分级角色鉴权（越权 `403`）、二值大科/三值院区发布、移动通道 `403 PUBLISH_PC_ONLY`、未发布草稿呼叫拦截；
  - `api/tests/test_s36_oncall_events_conflicts.py`：跨午夜归属日与实到分钟计算、`called -> arrived -> handed_over` / `cancelled` 状态机、相同 key 幂等重放与不同 key `409 ONCALL_ALREADY_ARRIVED`、双听班到岗冲突与已发布主班（含跨午夜夜班）在岗冲突拦截 `409 ONCALL_DUTY_CONFLICT`、BCC 私发通知；
  - `api/tests/test_s36_oncall_isolation_export.py`：跨病区/跨大科/跨院区/跨租户读取 `403`/空集、护士本人只读与脱敏白名单、Excel 导出与 JSON 100% 一致及 `audit_event` 留痕。
- **S23 演练验证**：运行 `tools/dev/upgrade_rehearsal.py` 验证全链 `0007 -> 0020` 升级、维护、备份恢复与 `0020 -> 0019` 有状态降级拒绝全绿。
- **真实 Chrome E2E**：新增 `web/e2e/s36-tiered-oncall-ledger.mjs` 接入 `web/e2e/run.mjs`，验收桌面 `1440×900` 与移动 `390×844` 全流程、0 console/pageerror、0px 溢出、200 人 `p95 <= 33ms` 与既有 645 项 E2E 全绿。
