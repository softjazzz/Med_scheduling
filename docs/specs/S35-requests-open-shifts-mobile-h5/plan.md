# S35（4B）申请审批、请假防撞、开放班认领、BCC 私发通知与门户 H5 脱敏视图 — 实施计划

本计划仅写 S35 增量设计；既有组织权限与双层 RLS 基线见 [S27 plan](../S27-org-staff-authorization/plan.md)，周审批发布与 PC 通道守卫见 [S31 plan](../S31-weekly-approval-publish-workbench/plan.md)，跨周依赖见 [S33 plan](../S33-fortnight-split-weekly-publish/plan.md)，升级预检与演练见 [S23 plan](../S23-upgrade-preflight-recovery/plan.md)。

---

## 1. 数据库迁移 `0019` 与 S23 同步（AC-06）

### 1.1 迁移文件：`api/src/nsched_api/migrations/versions/0019_s35_requests_open_shifts_notifications.py`
- `revision = "0019"`，`down_revision = "0018"`。
- **表结构增量与复合外键**：
  1. `schedule_period` 新增可选列：
     - `preference_deadline_at timestamptz`（默认 `NULL`，`NULL` 时按 `Asia/Shanghai` 默认周四 24:00 计算）。
  2. 新表 `schedule_change_request`（5 类班表变更申请）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`period_id uuid NOT NULL`、`request_type text NOT NULL CHECK (request_type IN ('roster_change', 'overtime_comp', 'shift_swap', 'oncall_swap', 'standalone_oncall'))`、`requester_staff_id uuid NOT NULL`、`target_staff_id uuid`、`target_date date NOT NULL`、`end_date date CHECK (end_date IS NULL OR end_date >= target_date)`、`base_roster_version integer NOT NULL CHECK (base_roster_version >= 1)`、`payload jsonb NOT NULL DEFAULT '{}'::jsonb`、`note text`、`status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'withdrawn'))`、`submitted_by uuid NOT NULL`、`submitted_at timestamptz NOT NULL DEFAULT now()`、`decided_by uuid`、`decided_at timestamptz`、`decision_note text`、`applied_roster_version integer CHECK (applied_roster_version IS NULL OR applied_roster_version >= 1)`、`version integer NOT NULL DEFAULT 1`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, period_id) REFERENCES schedule_period (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, requester_staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, target_staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, submitted_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, decided_by) REFERENCES app_user (tenant_id, id)`
     - 索引：
       - `schedule_change_request_filter_idx (tenant_id, ward_id, status, request_type, submitted_at DESC)`
       - `schedule_change_request_period_idx (tenant_id, period_id, submitted_at DESC)`
       - `schedule_change_request_requester_idx (tenant_id, requester_staff_id, submitted_at DESC)`
  3. 新表 `ward_leave_coverage_rule`（病区禁休期与最小在岗底线规则）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`rule_kind text NOT NULL CHECK (rule_kind IN ('embargo', 'min_on_duty'))`、`name text NOT NULL`、`start_date date NOT NULL`、`end_date date NOT NULL CHECK (end_date >= start_date)`、`min_total_on_duty integer CHECK (min_total_on_duty IS NULL OR min_total_on_duty >= 0)`、`min_senior_n3 integer CHECK (min_senior_n3 IS NULL OR min_senior_n3 >= 0)`、`min_mentor_count integer CHECK (min_mentor_count IS NULL OR min_mentor_count >= 0)`、`active boolean NOT NULL DEFAULT true`、`version integer NOT NULL DEFAULT 1`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`updated_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `CHECK ((rule_kind = 'embargo') OR (coalesce(min_total_on_duty, min_senior_n3, min_mentor_count) IS NOT NULL))`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：`ward_leave_coverage_rule_active_idx (tenant_id, ward_id, start_date, end_date) WHERE active`。
  4. 新表 `open_shift`（四态开放班认领）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`period_id uuid NOT NULL`、`work_date date NOT NULL`、`shift_code text NOT NULL`、`slot text NOT NULL DEFAULT 'primary' CHECK (slot IN ('primary', 'standby', 'oncall_tier2', 'oncall_tier3'))`、`source_staff_id uuid`、`base_roster_version integer NOT NULL CHECK (base_roster_version >= 1)`、`note text`、`status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'claimed', 'approved', 'closed'))`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`claimed_by_staff_id uuid`、`claimed_by_user_id uuid`、`claimed_at timestamptz`、`approved_by uuid`、`approved_at timestamptz`、`applied_roster_version integer CHECK (applied_roster_version IS NULL OR applied_roster_version >= 1)`、`closed_by uuid`、`closed_at timestamptz`、`close_reason text`、`version integer NOT NULL DEFAULT 1`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, period_id) REFERENCES schedule_period (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, source_staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, claimed_by_staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, claimed_by_user_id) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, approved_by) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, closed_by) REFERENCES app_user (tenant_id, id)`
     - 并发与唯一索引：
       - `CREATE UNIQUE INDEX open_shift_active_slot_uniq ON open_shift (period_id, work_date, shift_code, slot, coalesce(source_staff_id, '00000000-0000-0000-0000-000000000000'::uuid)) WHERE status IN ('open', 'claimed');`
       - `CREATE INDEX open_shift_period_status_idx ON open_shift (tenant_id, period_id, status, work_date);`
  5. 新表 `bcc_notification`（BCC 逐人私发站内通知）：
     - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant (id)`、`ward_id uuid NOT NULL`、`recipient_user_id uuid NOT NULL`、`recipient_staff_id uuid`、`event_type text NOT NULL CHECK (event_type IN ('roster_published', 'change_request_approved', 'change_request_rejected', 'open_shift_approved', 'open_shift_closed', 'manual_bcc'))`、`ref_type text NOT NULL`、`ref_id text NOT NULL`、`title text NOT NULL`、`body text NOT NULL`、`payload jsonb NOT NULL DEFAULT '{}'::jsonb`、`read_at timestamptz`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`。
     - 约束与复合外键：
       - `UNIQUE (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, recipient_user_id) REFERENCES app_user (tenant_id, id)`
       - `FOREIGN KEY (tenant_id, ward_id, recipient_staff_id) REFERENCES staff (tenant_id, ward_id, id)`
       - `FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)`
     - 索引：
       - `bcc_notification_recipient_idx (tenant_id, recipient_user_id, created_at DESC)`
       - `bcc_notification_unread_idx (tenant_id, recipient_user_id) WHERE read_at IS NULL`

### 1.2 双层 Fail-Closed RLS 与受控 `SECURITY DEFINER` 函数
- **4 张新表全部 `ENABLE ROW LEVEL SECURITY` 并仅授予 `nsched_app` `SELECT, INSERT, UPDATE`**（不授予 `DELETE`）：
  - `schedule_change_request`：
    - `SELECT`：同租户 +（管理/专员角色且 `ward_id = ANY(app_read_ward_ids())`，或 `nurse` 且 `ward_id = ANY(app_read_ward_ids())` 且 `app_actor_staff_id() IS NOT NULL` 且 `(requester_staff_id = app_actor_staff_id() OR target_staff_id = app_actor_staff_id())`）。
    - `INSERT`：同租户 +（管理/专员角色且 `ward_id = ANY(app_write_ward_ids())`，或 `nurse` 且 `ward_id = ANY(app_read_ward_ids())` 且 `requester_staff_id = app_actor_staff_id()` 且 `submitted_by = app_actor_user_id()` 且 `status = 'pending'`）。
    - `UPDATE`：管理/专员角色且 `ward_id = ANY(app_write_ward_ids())`；或 `nurse` 撤回本人 `pending` 申请（`USING (status = 'pending' AND requester_staff_id = app_actor_staff_id())` / `WITH CHECK (status = 'withdrawn' AND requester_staff_id = app_actor_staff_id())`）。
  - `ward_leave_coverage_rule`：
    - `SELECT`：同租户且 `ward_id = ANY(app_read_ward_ids())`。
    - `INSERT`/`UPDATE`：同租户且 `app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')` 且 `ward_id = ANY(app_write_ward_ids())`。
  - `open_shift`：
    - `SELECT`：同租户且 `ward_id = ANY(app_read_ward_ids())`。
    - `INSERT`：同租户且 `app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')` 且 `ward_id = ANY(app_write_ward_ids())`。
    - `UPDATE`（按角色/转换拆分为三条独立策略，严防 `nurse` 借合并策略执行 `open -> open` 或 `claimed -> claimed` 篡改班次列）：
      - `org_open_shift_manager_update`：管理/专员角色且 `ward_id = ANY(app_write_ward_ids())`。
      - `org_open_shift_nurse_claim`：`USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nurse' AND ward_id = ANY(app_read_ward_ids()) AND app_actor_staff_id() IS NOT NULL AND status = 'open' AND claimed_by_staff_id IS NULL)` / `WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nurse' AND ward_id = ANY(app_read_ward_ids()) AND app_actor_staff_id() IS NOT NULL AND status = 'claimed' AND claimed_by_staff_id = app_actor_staff_id() AND claimed_by_user_id = app_actor_user_id())`。
      - `org_open_shift_nurse_withdraw`：`USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nurse' AND ward_id = ANY(app_read_ward_ids()) AND app_actor_staff_id() IS NOT NULL AND status = 'claimed' AND claimed_by_staff_id = app_actor_staff_id())` / `WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nurse' AND ward_id = ANY(app_read_ward_ids()) AND app_actor_staff_id() IS NOT NULL AND status = 'open' AND claimed_by_staff_id IS NULL AND claimed_by_user_id IS NULL AND claimed_at IS NULL)`。
  - `bcc_notification`：
    - `SELECT`：`tenant_id = app_current_tenant() AND recipient_user_id = app_actor_user_id()`（严格仅收件人本人可见）。
    - `INSERT`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker') AND ward_id = ANY(app_write_ward_ids())`。
    - `UPDATE`：`tenant_id = app_current_tenant() AND recipient_user_id = app_actor_user_id()`（仅本人标记已读）。
- **`period_request` 补充护士本人意愿 RLS**（保留既有 0013 策略不变，新增两条正向策略）：
  - `org_period_request_nurse_self_insert`：`FOR INSERT WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nurse' AND ward_id = ANY(app_read_ward_ids()) AND app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id() AND kind = 'wish')`。
  - `org_period_request_nurse_self_update`：`FOR UPDATE USING (...同上...) WITH CHECK (...同上...)`。
- **两项受控 `SECURITY DEFINER` 函数**（`SET search_path = public`，`REVOKE ALL FROM PUBLIC; GRANT EXECUTE TO nsched_app`）：
  1. `bump_period_requests_version(p_period_id uuid)`：验证 `v_tenant := app_current_tenant()` 非空且 `app_actor_role() IN ('nurse', 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')`，执行 `UPDATE schedule_period SET requests_version = requests_version + 1 WHERE id = p_period_id AND tenant_id = v_tenant AND ward_id = ANY(app_read_ward_ids())`，若 `NOT FOUND` 则 `RAISE EXCEPTION 'Period not accessible for requests_version bump' USING ERRCODE = '42501'`。
  2. `bind_self_staff(p_ward_id uuid, p_employee_no text, p_name text) RETURNS uuid`：验证 `app_actor_role() = 'nurse'`、`app_actor_user_id() IS NOT NULL`、`app_actor_staff_id() IS NULL`、`p_ward_id = ANY(app_read_ward_ids())`；按 `(tenant_id, ward_id, employee_no, name)` 锁定未归档 `staff` 行并校验未被其他 `app_user` 绑定，原子更新 `app_user.staff_id` 并返回 `staff_id`（不匹配/已绑定通过特定 `ERRCODE` 映射为 `422 STAFF_IDENTITY_MISMATCH` / `409 STAFF_ALREADY_BOUND`）。

### 1.3 有状态降级守卫（`0019 -> 0018`）与 S23 同步
- `downgrade()` 首先对 `schedule_change_request, ward_leave_coverage_rule, open_shift, bcc_notification, schedule_period` 加 `ACCESS EXCLUSIVE` 锁，若任一新表存在行或 `schedule_period.preference_deadline_at IS NOT NULL`，显式 `RAISE EXCEPTION 'Cannot downgrade 0019->0018 while S35 request/open-shift/notification data exists'`；否则依次删除策略、函数、4 张新表及 `schedule_period.preference_deadline_at`。
- `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0019"`，`REVISIONS` 纳入 `"0018"` 与 `"0019"`。
- `tools/dev/upgrade_rehearsal.py`：
  - `upgraded_to_0019` 与 `backup_restored_to_new_database` 校验 `0019`；
  - 新增 `rehearsal_down_0019`（写入合成 `ward_leave_coverage_rule` / `bcc_notification` 数据后验证 `0019 -> 0018` 被拒且数据完整）；
  - `rehearsal_down_0018` 先无状态降级到 `0018` 后再执行原 `0018 -> 0017` 拒绝校验。

---

## 2. 后端领域层与路由增量（AC-01 ~ AC-05）

### 2.1 周四意愿锁与实名绑定（`domain/preferences.py` + `routes/periods.py` + `routes/me.py`）
- **周四截止时间计算**（`Asia/Shanghai`）：
  ```python
  SHANGHAI = ZoneInfo("Asia/Shanghai")

  def effective_preference_deadline(period: Mapping[str, Any]) -> datetime:
      override = period.get("preference_deadline_at")
      if override is not None:
          return override.astimezone(SHANGHAI)
      start: date = period["start_date"]
      monday = start - timedelta(days=start.weekday())
      # Previous week Thursday 24:00:00 == previous Friday 00:00:00 Asia/Shanghai
      return datetime.combine(monday - timedelta(days=3), time(0, 0), tzinfo=SHANGHAI)
  ```
- **并发防超限（上限 5 条）与 RLS 锁规避**：
  - `RequestCreate.staff_id` 改为 `uuid.UUID | None = None`：管理/专员未传 `staff_id` 返回 `422 VALIDATION_FAILED`；`nurse` 省略时由服务端自动注入 `principal.staff_id`，若传入非本人 ID 则返 `403 FORBIDDEN`；
  - `POST /wards/{ward_id}/periods/{period_id}/requests` 与 `.../withdraw` 改为接受 `ReadScope` 并按角色分流：
    - 管理/专员（`can_write_ward`）：继续使用 `load_period(..., lock=True)`，保持既有代录请假/意愿能力，请假时额外执行 AC-03 禁休期与底线拦截；
    - 护士（`is_nurse`）：**必须使用 `load_period(..., lock=False)`**（PostgreSQL 下 `SELECT ... FOR UPDATE` 需通过 `schedule_period` 的 `UPDATE` RLS，而 `nurse` 无写权限会被过滤误报 `404`）；强制 `principal.staff_id IS NOT NULL`（否则 `403 STAFF_BINDING_REQUIRED`），仅允许 `kind = 'wish'` 且 `staff_id == principal.staff_id`（否则 `403 FORBIDDEN`），校验 `datetime.now(SHANGHAI) < effective_preference_deadline(period)`（否则 `409 PREFERENCE_DEADLINE_PASSED`）；
    - 获取 `SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))`（key 为 `f"wish:{period_id}:{staff_id}"`）串行化并发提交，统计当前 `kind = 'wish' AND withdrawn_at IS NULL` 数量 `>= 5` 则抛 `422 PREFERENCE_LIMIT_EXCEEDED`；
    - 递增 `requests_version` 统一改为 `SELECT bump_period_requests_version(%s)`。
- `PeriodCreate` / `PeriodPatch` / `period_out` 扩展 `preference_deadline_at` 与服务端计算的只读字段 `effective_preference_deadline_at`、`preference_locked: bool`。
- `routes/me.py` 新增 `POST /me/bind-staff`：先校验 `body.ward_id in principal.read_ward_ids`（否则 `403 WARD_FORBIDDEN`），调用 `bind_self_staff` 绑定 `app_user.staff_id`，再以 `WardScope(principal, body.ward_id)` 调用 `audit.record(..., "user.bind_staff", ...)`（确保 `audit_event.ward_id` 通过 `org_audit_insert` RLS）。

### 2.2 5 类班表变更申请与版本重校验（`domain/change_requests.py` + `routes/change_requests.py`）
- **请求模型与校验**：
  - `roster_change`：`payload` 含 `shift_code`（及可选 `slot = "primary"`），将 `requester` 在 `target_date` 的班次调整为目标班种；
  - `overtime_comp`：`payload` 含 `delta_minutes`（非 0 整数，`-720..720`）与 `comp_mode`（`overtime | undertime | comp_off`），不修改班表格子，审批通过后记入审核记录与审计；
  - `shift_swap`：`target_staff_id` 必填且 `!= requester_staff_id`，在 `target_date` 对调两人主班（支持可选 `target_date_b` 跨日对调）；
  - `oncall_swap`：`target_staff_id` 必填且 `!= requester_staff_id`，`payload.slot ∈ {"standby", "oncall_tier2", "oncall_tier3"}`，在 `target_date` 对调两人该听班槽位安排；
  - `standalone_oncall`：`payload` 含 `shift_code` 与 `slot ∈ {"primary", "standby", "oncall_tier2", "oncall_tier3"}`，为申请人安排单次独立值班并经独立校验确认资质与硬规则。
- **创建前置校验**：所有 5 类申请创建入口均强制调用 `ensure_planned(period)`（导入周期返 `409 PERIOD_IMPORTED`）并要求 `period["roster_version"] >= 1`（否则 `409 NO_ROSTER`），以权威版本 `published_version or roster_version` 作为 `base_roster_version` 满足 `CHECK (base_roster_version >= 1)`。
- **审批通过事务流（`approve_change_request`）**：
  1. 按固定顺序加锁：`lock_config(conn, ward_id)` → `load_period(..., lock=True)` → `ensure_planned(period)` → `SELECT ... FROM schedule_change_request WHERE id = %s FOR UPDATE`；
  2. 校验 `status == 'pending'`（否则 `409 REQUEST_STATE_CONFLICT`）、`expected_version == req.version`（否则 `409 VERSION_CONFLICT`）；
  3. 若 `request_type == 'overtime_comp'`：不修改班表格子，免除 `ROSTER_VERSION_DRIFT`/`UNPUBLISHED_CHANGES`/`PUBLISH_PC_ONLY` 校验，直接更新为 `approved`、记录 `audit_event` 并触发 BCC 通知；
  4. 对 4 类班表变动型申请（`roster_change`/`shift_swap`/`oncall_swap`/`standalone_oncall`）：
     - 若周期已发布（`period["published_version"] is not None`），**必须**执行 `require_pc_channel(request)`（移动通道返 `403 PUBLISH_PC_ONLY`）与 `if not scope.principal.can_publish_ward(scope.ward_id): raise ApiError(403, "ROLE_FORBIDDEN", ...)`，且校验 `period["roster_version"] == period["published_version"]`（否则 `409 UNPUBLISHED_CHANGES`）；
     - 确定权威版本 `auth_version = period["published_version"] or period["roster_version"]`：若 `auth_version != req["base_roster_version"]` → `409 ROSTER_VERSION_DRIFT`（附 `base_roster_version`, `current_version`）；
     - 基于 `load_version(conn, period_id, auth_version)` 构造候选 `cells` 与 `assignments`（无损保留其余主班与听班记录；`oncall_swap`/`standalone_oncall` 经 `resolve_assignments` 与 `Principal.can_use_service_scope` 校验权限并严禁伪造 `is_external_support=true`），调用 `check_publishable`（独立全量硬规则校验，违规转抛 `422 CHANGE_RULE_VIOLATION`）与 `raise_if_week1_dependency_stale`；
     - 落不可变 `roster_version`（`source = 'swap'` 或 `'manual'`，携带 `change_authorization` 与 `depends_on_*`），`move_head`；若周期原已发布，同事务写入 `roster_publication`、更新 `schedule_period.published_version` 并调用 `invalidate_dependent_week_approvals`；
     - 更新 `schedule_change_request` 为 `approved` + `applied_roster_version`，记录 `audit_event`，触发 BCC 私发通知。

### 2.3 请假同日防撞与禁休期/最小在岗底线（`domain/leave_coverage.py` + `routes/leave_coverage.py`）
- `evaluate_leave_conflicts(conn, ward_id, period, start_date, end_date, *, staff_id=None, is_nurse=False)`：
  - 批量查询本病区在册非归档人员，复用 `domain/config.py` 的 `NON_COVERAGE_LABELS = {"intern", "trainee", "实习生", "进修生"}` 排除非覆盖人员，按日排除不在 `[employment_start, employment_end]` 或落入 `long_absences` 窗口的人员；N3+ 按 `labels` 含 `"N3"` 或 `"N4"` 判定，合格带教按 `mentor_qualified = true` 判定；
  - 批量查询区间内未撤回 `period_request(kind='leave')`、当前权威班表在岗数、及活跃 `ward_leave_coverage_rule`；当候选 `staff_id` 在某日已有请假记录时按 `staff_id` 去重，绝不重复扣减；
  - 逐日计算：`total_active_staff`、`existing_leave_count`、`existing_leaves`（`is_nurse=True` 时恒为 `[]`）、`scheduled_work_count`、`embargo_hits`、`min_on_duty_rules`、`projected_remaining_on_duty`、`projected_remaining_n3`、`projected_remaining_mentors`、`would_breach_baseline`；
  - 隐私边界：`leave-conflicts` 与底线拦截报错绝不查询或透出 `staff_pregnancy_lactation` 任何状态与原因（对 `nurse` 与 `scheduler_specialist` 均不暴露）；
- `enforce_leave_coverage_rules(...)`：在 `POST /wards/{ward_id}/periods/{period_id}/requests`（`kind == 'leave'`）事务内（持有 `period` 行锁）调用；任一日命中禁休期抛 `422 LEAVE_EMBARGO_BLOCKED`，任一日跌破底线抛 `422 LEAVE_MIN_ON_DUTY_BREACHED`，`errors` 数组逐日列出冲突日期与中文说明。

### 2.4 四态开放班认领（`domain/open_shifts.py` + `routes/open_shifts.py`）
- **创建与唯一冲突映射**：
  - `create_open_shift`：强制调用 `ensure_planned(period)` 并要求 `period["roster_version"] >= 1`（否则 `409 NO_ROSTER`）；若插入命中 `open_shift_active_slot_uniq`（`psycopg.errors.UniqueViolation`），映射为结构化 `409 OPEN_SHIFT_DUPLICATE`（绝不暴露 500）。
- **并发防双抢**：
  - `claim_open_shift`：校验已绑定 `nurse` 且属于本病区在册人员 → 执行 `SELECT ... FROM open_shift WHERE id = %s AND period_id = %s FOR UPDATE` → 若 `status != 'open'` 立即抛 `409 OPEN_SHIFT_ALREADY_CLAIMED` → 若 `expected_version != row.version` 抛 `409 VERSION_CONFLICT` → 更新为 `claimed`，记 `audit_event(action='open_shift.claim')`。
- **审批落盘与自动关闭**：
  - `approve_open_shift`：加锁顺序 `lock_config` → `load_period(lock=True)` → `ensure_planned(period)` → `open_shift FOR UPDATE` → 校验 `status == 'claimed'` 与 `expected_version` → 若周期原已发布（`published_version IS NOT NULL`）强制执行 `require_pc_channel(request)`（`403 PUBLISH_PC_ONLY`）与 `can_publish_ward(ward_id)`（`403 ROLE_FORBIDDEN`）→ 校验权威班表版本无漂移（`409 ROSTER_VERSION_DRIFT`） → 将认领班次写入候选 `cells`/`assignments`（听班槽位经 `resolve_assignments` 与 `Principal.can_use_service_scope` 鉴权、禁伪造 `is_external_support=true` 并无损保留其余槽位）→ 调用 `check_publishable`（涵盖孕哺禁排夜班/二值/高危班、48h 夜班间隔、自然月夜班上限、时段重叠等全部硬规则；违规抛 `422 OPEN_SHIFT_RULE_VIOLATION`）与 `raise_if_week1_dependency_stale` → 写新 `roster_version`（已发布周期同步更新 `roster_publication` 与 `published_version` 并失效受影响第 2 周审批）→ 默认 `auto_close=True` 直接置为 `status = 'closed'`（同时记录 `approved_by`, `approved_at`, `closed_by`, `closed_at`, `close_reason = 'approved_applied'`, `applied_roster_version`），或 `auto_close=False` 置为 `approved` 留待 `POST .../close` → 记 `audit_event` 并发送 BCC 通知给认领护士。

### 2.5 BCC 逐人私发通知（`domain/notifications.py` + `routes/notifications.py`）
- `dispatch_bcc_notifications(conn, *, tenant_id, ward_id, recipients, event_type, ref_type, ref_id, created_by)`：
  - 接收逐人独立的 `(recipient_staff_id, title, body, payload)` 列表；由于 `app_user` 无 RLS，解析 `recipient_user_id` **必须**显式带租户过滤：`SELECT id, staff_id FROM app_user WHERE tenant_id = %s AND active AND staff_id = ANY(%s)`；
  - 逐条写入 `bcc_notification`，单条内容严格仅含该收件人自身班次/结论，严禁拼入其他员工姓名、代号或请假/孕哺敏感原因；未绑定活跃账号者跳过并统计 `skipped_unbound_count`；
- 接入点：
  1. `domain/publishing.py` `publish()` 末尾：为 `notify` 中每位受影响在册人员生成脱敏发布通知（仅含本人变更日期与班次代码）；
  2. `domain/change_requests.py` 审批通过/驳回：通知申请人（换班通过时分别向双方各发 1 条仅含本人新班次的私发通知）；
  3. `domain/open_shifts.py` 审批通过：通知认领人；
  4. `POST /api/v1/wards/{ward_id}/notifications/bcc`：管理员定向私发通知，先校验全部 `recipient_staff_ids` 均属本病区未归档 `staff`（越界或无效 ID 返回 `422 VALIDATION_FAILED`），再按人拆分落库并返回 `{sent_count, skipped_unbound_count}`。

### 2.6 门户 H5 移动脱敏接口与通道守卫（`routes/mobile.py` + `auth.py`）
- `GET /api/v1/mobile/wards/{ward_id}/periods/{period_id}/roster`：
  - 对**所有角色**均不输出薪酬、夜班费与 `paid_minutes` 字段（统一返回按时段计算的 `scheduled_minutes`）；
  - `nurse`：仅读取 `published_version`；未发布返回 `{published: false, period: ..., my_shifts: [], ward_roster: []}`；已发布时执行严格脱敏白名单：`staff_code`, `staff_name`, `date`, `shift_code`, `shift_name`, `slot`, `scheduled_minutes`（显式排除 `labels`/`job_title`/`employee_no`/`phone`/`paid_minutes`/薪酬字段/`locks`/`note`/`hard_violations`/`active_approval`）；
  - `head_nurse`/`scheduler_specialist`/`dept_head_nurse`/`nursing_dept`：返回当前草稿或已发布版本摘要（同样不含薪酬与 `paid_minutes`），供移动 H5 编辑草稿与送审；
- `auth.py` `require_pc_channel` 已覆盖 `NON_PC_CHANNELS = {"mobile", "miniprogram", "h5", "wechat_miniprogram"}`，在 `domain/publishing.py` `publish()` 及已发布周期的 `approve_change_request`/`approve_open_shift` 入口强制执行，移动会话直调发布或已发布周期审批 API 一律 `403 PUBLISH_PC_ONLY`。

---

## 3. 前端路由、组件与性能边界（AC-07 ~ AC-08）

### 3.1 严格不变式
- `App.tsx` 中 `PAGES` 保持 8 项不变，确保 `head_nurse` PC `.app-sider .ant-menu-item` 严格为 8 项；
- 不修改 `RosterGrid.tsx` 虚拟滚动逻辑与 `ROW_HEIGHT = 41`，确保 200 人网格滚动 `p95 <= 33ms` 零退化；
- `web/src/api/client.ts`：当 `window.location.hash` 以 `#/mobile` 开头时，自动注入请求头 `X-Client-Channel: h5`。

### 3.2 页面与组件拆分
1. `web/src/components/NotificationBell.tsx`：顶栏通知铃铛与未读数角标，点击展开右侧 BCC 私发通知抽屉（列表、单条标为已读、全部已读）。
2. `web/src/components/LeaveConflictPanel.tsx`：`#/requests` 默认页签右栏实时联动的「同日防撞日历」面板（按选定日期区间拉取 `leave-conflicts`，高亮禁休期与底线告警，管理角色可开「禁休期与底线规则」配置抽屉）。
3. `web/src/components/ChangeRequestsTab.tsx`：5 类班表变更申请页签（发起 5 类申请弹窗、状态/类型筛选、撤回、管理员审批通过/驳回并展示版本漂移或硬规则冲突提示）。
4. `web/src/components/OpenShiftsTab.tsx`：四态开放班认领页签（状态胶囊筛选、管理员发布/审批/关闭、护士一键认领/撤回）。
5. `web/src/pages/Requests.tsx`：升级为 3 页签中心（默认「请假与意愿」保留全部既有控件与 DOM 选择器 + 右栏防撞日历 + 护士自助意愿/实名绑定卡片；新增「班表变更申请」与「开放班认领」页签）。
6. `web/src/pages/MobilePortal.tsx`（路由 `#/mobile`，在 `App.tsx` 独立渲染无桌面侧边栏，并在顶栏增加轻量快捷按钮 `data-testid="header-mobile-link"`）：
   - `390×844` 移动优先布局（0px 水平溢出、底部 Tab 切换：`班表` / `意愿与开放班` / `通知`）；
   - 护士端：本人班次卡 + 病区已发布脱敏班表 + 周四截止意愿提交 + 开放班认领 + BCC 私发通知；
   - 护士长端：移动端草稿单格编辑 + 送审按钮，**不渲染发布按钮**并展示「发布仅支持 PC 端」提示条。

---

## 4. 验证与回归策略

- **后端 TDD 专项测试**：
  - `api/tests/test_s35_migration_rls.py`（迁移 `0019`、复合 FK、双层 fail-closed RLS、有状态降级拒绝、S23 `upgrade_preflight` & S05 AC-09 静态检查）；
  - `api/tests/test_s35_preferences_leave_guard.py`（实名绑定、本人意愿 5 条上限、周四 `Asia/Shanghai` 截止锁两侧、并发提交防超限与幂等、同日防撞与禁休期/底线拦截）；
  - `api/tests/test_s35_change_requests_open_shifts.py`（5 类申请生命周期与版本漂移/硬规则重校验、四态开放班并发防双抢、孕哺/硬规则审批拦截、自动关闭）；
  - `api/tests/test_s35_bcc_mobile_h5.py`（发布/审批/开放班 BCC 逐人私发隔离与脱敏断言、门户 H5 脱敏白名单、移动通道直调发布 API `403 PUBLISH_PC_ONLY`）。
- **S23 演练验证**：运行 `tools/dev/upgrade_rehearsal.py` 验证全链 `0007 -> 0019` 升级、维护、恢复及 `0019 -> 0018` 有状态降级拒绝全绿。
- **真实 Chrome E2E**：新增 `web/e2e/s35-requests-mobile-h5.mjs` 接入 `web/e2e/run.mjs`，完成 `1440×900` 与 `390×844` 全量回归并校验 200 人 `p95 <= 33ms` 与既有 619 项 E2E 全绿。
