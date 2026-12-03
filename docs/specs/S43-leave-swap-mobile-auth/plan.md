# S43 护士自助请假、换班闭环、H5 移动审批、工作台快调导出、正式账号密码登录与跨区支援二级审批 — 实施计划

引用全局架构设计与安全约束：[项目原则](../../constitution.md)、[S35 计划](../S35-requests-open-shifts-mobile-h5/plan.md)、[S42 计划](../S42-admin-management-ui/plan.md)。本计划仅描述 S43 增量设计、迁移 `0033` DDL/RLS/降级策略、API 契约、向后兼容守卫及三波次互不冲突的文件所有权划分。

---

## 1. 数据库迁移 `0033_s43_leave_swap_mobile_auth.py` 设计

- **Revision**：`revision = "0033"`，`down_revision = "0032"`。**严禁修改 `0001`–`0032` 任意历史文件。**
- **表计数变更**：新增 2 张业务表（`leave_request`、`support_ward_request`），均启用 `ENABLE ROW LEVEL SECURITY` 并配置最小权限策略与 `GRANT SELECT, INSERT, UPDATE TO nsched_app`；公共表总数 `57 -> 59`（非 RLS 白名单严格维持 5 张：`alembic_version, tenant, app_user, user_ward, api_token`，RLS 业务表 `52 -> 54`）。

### 1.1 新增业务表与既有表扩展

```sql
-- 1. app_user: 正式账号密码登录字段（严禁授予 nsched_app 表级写权限！）
ALTER TABLE app_user
    ADD COLUMN username text,
    ADD COLUMN password_hash text,
    ADD COLUMN password_updated_at timestamptz,
    ADD COLUMN failed_login_count integer NOT NULL DEFAULT 0
        CHECK (failed_login_count >= 0),
    ADD COLUMN locked_until timestamptz;

CREATE UNIQUE INDEX app_user_username_lower_uniq
    ON app_user (lower(username))
    WHERE username IS NOT NULL;

-- 2. ward: 病区级合规换班免审批开关（默认 false，100% 保持既有行为）
ALTER TABLE ward
    ADD COLUMN swap_auto_approve_enabled boolean NOT NULL DEFAULT false;

-- 3. schedule_change_request: 换班对方同意与自动审批字段
ALTER TABLE schedule_change_request
    DROP CONSTRAINT IF EXISTS schedule_change_request_status_check;
ALTER TABLE schedule_change_request
    ADD CONSTRAINT schedule_change_request_status_check CHECK (
        status IN (
            'pending_peer', 'peer_declined', 'pending', 'approved', 'rejected', 'withdrawn'
        )
    );
ALTER TABLE schedule_change_request
    ADD COLUMN peer_responded_by uuid,
    ADD COLUMN peer_responded_at timestamptz,
    ADD COLUMN peer_note text,
    ADD COLUMN auto_approved boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT schedule_change_request_peer_responder_fkey
        FOREIGN KEY (tenant_id, peer_responded_by) REFERENCES app_user (tenant_id, id);

-- 4. rule_governance_switch: 上层规则只能加严开关（不可下放给病区）
ALTER TABLE rule_governance_switch
    ADD COLUMN enforce_strict_monotonic boolean;

-- 5. staff_support_ward: 允许护理部审批通过的跨大科支援落表
ALTER TABLE staff_support_ward
    DROP CONSTRAINT IF EXISTS staff_support_ward_tenant_id_department_id_support_ward_id_fkey;
ALTER TABLE staff_support_ward
    ADD CONSTRAINT staff_support_ward_tenant_support_ward_fkey
        FOREIGN KEY (tenant_id, support_ward_id) REFERENCES ward (tenant_id, id);

-- 6. bcc_notification: 扩展 S43 私发通知事件类型
ALTER TABLE bcc_notification
    DROP CONSTRAINT IF EXISTS bcc_notification_event_type_check;
ALTER TABLE bcc_notification
    ADD CONSTRAINT bcc_notification_event_type_check CHECK (
        event_type IN (
            'roster_published', 'change_request_approved', 'change_request_rejected',
            'open_shift_approved', 'open_shift_closed', 'manual_bcc',
            'oncall_published', 'oncall_called', 'oncall_arrived', 'oncall_handed_over',
            'night_claim_approved', 'night_claim_rejected', 'night_claim_settled',
            'leave_request_approved', 'leave_request_rejected',
            'swap_peer_requested', 'swap_peer_accepted', 'swap_peer_declined',
            'swap_auto_approved',
            'support_request_approved', 'support_request_rejected'
        )
    );

-- 7. leave_request: 护士自助请假申请表（含 RLS 隔离的安全附件）
CREATE TABLE leave_request (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    period_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    leave_type text NOT NULL DEFAULT 'annual'
        CHECK (leave_type IN ('annual', 'sick', 'personal', 'maternity', 'other')),
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    note text,
    attachment_filename text,
    attachment_content_type text CHECK (
        attachment_content_type IS NULL
        OR attachment_content_type IN ('image/png', 'image/jpeg', 'application/pdf')
    ),
    attachment_size_bytes integer CHECK (
        attachment_size_bytes IS NULL
        OR (attachment_size_bytes > 0 AND attachment_size_bytes <= 2097152)
    ),
    attachment_sha256 text,
    attachment_bytes bytea,
    status text NOT NULL DEFAULT 'pending_approval'
        CHECK (status IN ('pending_approval', 'approved', 'rejected', 'withdrawn')),
    submitted_by uuid NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    decided_by uuid,
    decided_at timestamptz,
    decision_note text,
    period_request_id uuid REFERENCES period_request (id),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, id),
    CHECK (
        (attachment_bytes IS NULL AND attachment_filename IS NULL
         AND attachment_content_type IS NULL AND attachment_size_bytes IS NULL)
        OR (attachment_bytes IS NOT NULL AND attachment_filename IS NOT NULL
            AND attachment_content_type IS NOT NULL AND attachment_size_bytes IS NOT NULL)
    ),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id, period_id)
        REFERENCES schedule_period (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, submitted_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX leave_request_period_status_idx
    ON leave_request (tenant_id, ward_id, period_id, status, submitted_at DESC);
CREATE INDEX leave_request_staff_idx
    ON leave_request (tenant_id, staff_id, submitted_at DESC);

-- 8. support_ward_request: 跨病区支援二级申请审批表
CREATE TABLE support_ward_request (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    staff_id uuid NOT NULL,
    home_ward_id uuid NOT NULL,
    home_department_id uuid NOT NULL,
    support_ward_id uuid NOT NULL,
    support_department_id uuid NOT NULL,
    approval_level text NOT NULL CHECK (approval_level IN ('department', 'nursing_dept')),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'withdrawn')),
    note text,
    requested_by uuid NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    decided_by uuid,
    decided_at timestamptz,
    decision_note text,
    grant_id uuid REFERENCES staff_support_ward (id),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, id),
    CHECK (home_ward_id <> support_ward_id),
    CHECK (
        (approval_level = 'department' AND home_department_id = support_department_id)
        OR (approval_level = 'nursing_dept' AND home_department_id <> support_department_id)
    ),
    FOREIGN KEY (tenant_id, home_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, home_department_id, home_ward_id)
        REFERENCES ward (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, support_department_id, support_ward_id)
        REFERENCES ward (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, requested_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX support_ward_request_active_pending_uniq
    ON support_ward_request (tenant_id, staff_id, support_ward_id)
    WHERE status = 'pending';
CREATE INDEX support_ward_request_filter_idx
    ON support_ward_request (tenant_id, status, approval_level, requested_at DESC);
```

### 1.2 双层 Fail-Closed RLS 与防篡改触发器

1. **`leave_request` RLS**：
   - `SELECT`：`tenant_id = app_current_tenant()` 且：① 管理者/排班专员在 `ward_id = ANY(app_read_ward_ids())` 可读；或 ② `nurse` 且 `ward_id = ANY(app_read_ward_ids())` 且 `staff_id = app_actor_staff_id()` 可读。
   - `INSERT`：`tenant_id = app_current_tenant()` 且 `app_actor_role() = 'nurse'` 且 `ward_id = ANY(app_read_ward_ids())` 且 `staff_id = app_actor_staff_id()` 且 `submitted_by = app_actor_user_id()` 且 `status = 'pending_approval'` 且 `period_request_id IS NULL`。
   - `UPDATE`（分两条策略）：
     - 护士本人撤回：`app_actor_role() = 'nurse'` 且 `staff_id = app_actor_staff_id()`，`USING (status = 'pending_approval')` → `WITH CHECK (status = 'withdrawn')` + `BEFORE UPDATE` 触发器锁死非状态列不可变；
     - 管理者审批：`app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')` 且 `ward_id = ANY(app_write_ward_ids())`。
2. **`support_ward_request` RLS**：
   - `SELECT`：`tenant_id = app_current_tenant()` 且 `app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')` 且 `(home_ward_id = ANY(app_read_ward_ids()) OR support_ward_id = ANY(app_read_ward_ids()))`。
   - `INSERT`：`tenant_id = app_current_tenant()` 且 `app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')` 且 `(home_ward_id = ANY(app_write_ward_ids()) OR support_ward_id = ANY(app_write_ward_ids()))` 且 `requested_by = app_actor_user_id()` 且 `status = 'pending'`。
   - `UPDATE`：① 申请人撤回（`requested_by = app_actor_user_id() AND status = 'pending'` → `status = 'withdrawn'`）；② 同大科审批（`approval_level = 'department' AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND home_department_id = ANY(app_write_department_ids())`）；③ 跨大科审批（`approval_level = 'nursing_dept' AND app_actor_role() = 'nursing_dept' AND home_ward_id = ANY(app_write_ward_ids()) AND support_ward_id = ANY(app_write_ward_ids())`）。
3. **`schedule_change_request` RLS 增量**：
   - 重建 `org_change_request_insert` 与 `org_change_request_nurse_withdraw`：护士插入与撤回均允许 `status IN ('pending', 'pending_peer')`；
   - 新增 `org_change_request_nurse_peer_respond`：允许目标同事（`target_staff_id = app_actor_staff_id()`）将 `pending_peer` 更新为 `pending` 或 `peer_declined`；
   - 新增 `org_change_request_worker_update`：仅允许 `app_actor_role() = 'worker' AND ward_id = ANY(app_write_ward_ids())` 在受控免审批自动生效事务内将已获对方同意的申请置为 `approved` (`auto_approved = true`)；
   - 新增 `BEFORE UPDATE` 触发器 `trg_change_request_nurse_guard`：当 `app_actor_role() = 'nurse'` 时禁止篡改 `requester_staff_id`、`target_staff_id`、`payload`、`decided_by`、`applied_roster_version` 或伪造 `status = 'approved'`。
4. **`bcc_notification` RLS 增量**：
   - 新增 `org_bcc_insert_s43_nurse_swap`：允许 `nurse` 仅在 `event_type IN ('swap_peer_requested', 'swap_peer_accepted', 'swap_peer_declined', 'swap_auto_approved')` 且 `created_by = app_actor_user_id()` 时为本病区同事写入脱敏私发通知。
5. **预认证表受控 `SECURITY DEFINER` 函数**（全部 `SET search_path = pg_catalog, public`，`REVOKE ALL FROM PUBLIC`，`GRANT EXECUTE TO nsched_app`）：
   - `auth_record_login_failure(p_user_id uuid, p_max_attempts integer, p_lock_minutes integer) RETURNS TABLE(failed_login_count integer, locked_until timestamptz)`
   - `auth_complete_login(p_user_id uuid, p_token_hash text, p_expires_at timestamptz) RETURNS void`
   - `auth_revoke_token(p_token_hash text) RETURNS boolean`
   - `auth_set_own_password(p_password_hash text) RETURNS void`（强制校验 `app_current_tenant()` 与 `app_actor_user_id()`）
   - `auth_admin_set_credentials(p_target_user_id uuid, p_username text, p_password_hash text) RETURNS void`（校验租户、角色层级、写病区范围与用户名唯一性，冲突抛 `23505` / `P0010` 映射为 `409 USERNAME_TAKEN`）

### 1.3 `0033 -> 0032` 降级守卫与 S23 同步

- `0033.downgrade()`：对 `leave_request, support_ward_request, app_user, ward, schedule_change_request, rule_governance_switch, staff_support_ward, bcc_notification` 加 `ACCESS EXCLUSIVE` 锁；若存在任意 S43 数据则显式 `RAISE EXCEPTION 'Cannot downgrade 0033->0032 while S43 data exists'`；空态下完整删除新增表、触发器、函数、策略、列并恢复 `0032` 原始约束。
- **`upgrade_preflight.py`**：
  - `HEAD_REVISION = "0033"`，`REVISIONS` 纳入 `"0033"`；
  - `check_downgrade_preflight` 新增 `0033 -> 0032` 阻断检查（`DOWNGRADE_0033_S43_DATA_EXISTS`）。
- **`tools/dev/upgrade_rehearsal.py`**：
  - 升级断言更新至 `"0033"`（`upgraded_to_0033`、`backup_restored_to_new_database`）；
  - 新增 `downgrade_0033_to_0032_lossless` 与有状态拒绝 `"0033->0032": "refused_and_kept"`。

---

## 2. 后端 API 增量契约

| 能力 | 方法与路径 | 权限与通道 | 核心请求/响应与错误码 |
|---|---|---|---|
| Cap 1 | `GET /api/v1/wards/{wid}/periods/{pid}/leave-requests` | `ReadScope`（护士仅本人；管理看全病区） | 可选 `status`；返回脱敏元数据（含 `has_attachment`、`attachment_filename`、`attachment_content_type`、`attachment_size_bytes`，不回传字节流） |
| Cap 1 | `POST /api/v1/wards/{wid}/periods/{pid}/leave-requests` | 已绑定 `nurse` + `Idempotency-Key` | 支持 JSON 或 `multipart/form-data`（`leave_type`, `start_date`, `end_date`, `note`, 可选 `attachment` ≤2MiB PNG/JPEG/PDF）；返 `201`（`status='pending_approval'`）；`403 STAFF_BINDING_REQUIRED` / `409 PERIOD_IMPORTED` / `413 ATTACHMENT_TOO_LARGE` / `422 INVALID_ATTACHMENT_TYPE` |
| Cap 1 | `GET /api/v1/wards/{wid}/periods/{pid}/leave-requests/{id}/attachment` | 仅申请人本人或 `MANAGER_ROLES`（`scheduler_specialist` 返 `403`） | 返回二进制流 + `Content-Disposition: attachment` + `X-Content-Type-Options: nosniff` |
| Cap 1 | `POST /api/v1/wards/{wid}/periods/{pid}/leave-requests/{id}/withdraw` | 申请人本人 + `Idempotency-Key` | `{"expected_version": int}` → `withdrawn`；`409 REQUEST_STATE_CONFLICT` / `409 VERSION_CONFLICT` |
| Cap 1 | `POST /api/v1/wards/{wid}/periods/{pid}/leave-requests/{id}/approve` | `MANAGER_ROLES` 写权 + `Idempotency-Key`（**H5 允许**） | `{"expected_version": int, "note": str \| null}` → 跑 `enforce_leave_coverage_rules` → 写 `period_request(kind='leave')` + `bump_period_requests_version` + BCC；`422 LEAVE_EMBARGO_BLOCKED` / `422 LEAVE_MIN_ON_DUTY_BREACHED` |
| Cap 1 | `POST /api/v1/wards/{wid}/periods/{pid}/leave-requests/{id}/reject` | `MANAGER_ROLES` 写权 + `Idempotency-Key`（**H5 允许**） | `{"expected_version": int, "note": str}`（必填）→ `rejected` + BCC |
| Cap 2 | `GET /api/v1/wards/{wid}/periods/{pid}/swap-candidates` | `ReadScope`（兼容既有 `ManagerReadScope` + 开放已绑定 `nurse` 查本人已发布班表） | `?date=YYYY-MM-DD[&staff=CODE]`；返回 `candidates[{staff, staff_id, staff_name, their_shift, my_shift}]`（排除外派/入援槽位） |
| Cap 2 | `PATCH /api/v1/wards/{wid}/swap-settings` | `MANAGER_ROLES` 写权 + `Idempotency-Key` | `{"swap_auto_approve_enabled": bool, "expected_version": int}` → 返回最新 `ward_summary` |
| Cap 2 | `POST /api/v1/wards/{wid}/periods/{pid}/change-requests` | 既有接口增量 | 新增可选 `require_peer_consent: bool = False`；`shift_swap` + `true` 进入 `pending_peer` 并 BCC 通知对方 |
| Cap 2 | `POST /api/v1/wards/{wid}/periods/{pid}/change-requests/{id}/peer-accept` | 目标同事本人 + `Idempotency-Key` | `{"expected_version": int, "note": str \| null}` → 关免审则转 `pending`；开免审且 0 硬违规/无漂移/无跨区变更则通过受控 `worker` 事务自动生效为 `approved(auto_approved=true)` 并 BCC 通知双方；否则回退 `pending` 附 `auto_approve_fallback_reason` |
| Cap 2 | `POST /api/v1/wards/{wid}/periods/{pid}/change-requests/{id}/peer-decline` | 目标同事本人 + `Idempotency-Key` | `{"expected_version": int, "note": str \| null}` → `peer_declined` + BCC |
| Cap 5 | `POST /api/v1/auth/login` | 公开（无 Bearer） | `{"username": str, "password": str}` → `200 {token, expires_at, user, role}`；`401 INVALID_CREDENTIALS` / `429 ACCOUNT_LOCKED` |
| Cap 5 | `POST /api/v1/auth/logout` | `CurrentPrincipal` | 撤销当前 Bearer 令牌，返 `200 {"revoked": true}` |
| Cap 5 | `POST /api/v1/auth/change-password` | `CurrentPrincipal` + `Idempotency-Key` | `{"current_password": str, "new_password": str}`（≥8 位字母+数字）→ `200 {"changed": true}` |
| Cap 5 | `GET /api/v1/admin/users` | `MANAGER_ROLES` | 列出权限写范围内账号 `{id, username, display_name, role, staff_id, has_password, locked_until, active}` |
| Cap 5 | `POST /api/v1/admin/users/{user_id}/credentials` | `MANAGER_ROLES`（按角色层级）+ `Idempotency-Key` | `{"username": str \| null, "password": str}` → `200`；`409 USERNAME_TAKEN` / `403 ROLE_FORBIDDEN` |
| Cap 6 | `GET /api/v1/support-ward-requests` | `MANAGER_ROLES` | 支持 `status`, `approval_level`, `department_id`, `ward_id` 筛选 |
| Cap 6 | `POST /api/v1/support-ward-requests` | `MANAGER_ROLES` 写权 + `Idempotency-Key` | `{"staff_id", "home_ward_id", "support_ward_id", "note"}` → 自动推导 `approval_level`；`409 SUPPORT_ALREADY_GRANTED` / `409 SUPPORT_REQUEST_DUPLICATE` |
| Cap 6 | `POST /api/v1/support-ward-requests/{id}/withdraw` | 申请人 + `Idempotency-Key` | `{"expected_version": int}` → `withdrawn` |
| Cap 6 | `POST /api/v1/support-ward-requests/{id}/approve` | 同大科：`dept_head_nurse`/`nursing_dept`；跨大科：**仅 `nursing_dept`** | `{"expected_version": int, "note": str \| null}` → 原子插入 `staff_support_ward` + 递增双病区 `config_version` + BCC；跨科越权返 `403 NURSING_DEPT_APPROVAL_REQUIRED` |
| Cap 6 | `POST /api/v1/support-ward-requests/{id}/reject` | 同上两级审批权限 + `Idempotency-Key` | `{"expected_version": int, "note": str}`（必填）→ `rejected` + BCC |
| Cap 6 | `PUT /api/v1/rule-governance/scopes/{level}/{id}` | 既有接口增量 | 新增 `enforce_strict_monotonic: bool \| null`（仅 `nursing_dept`，不可下放）；生效时下层放宽返 `422 GOVERNANCE_CANNOT_LOOSEN`；`GET` 响应增量返回 `strict_monotonic_enforced` 与 `strict_bounds` |
| Cap 6 | `PUT /api/v1/wards/{wid}/rule-set` | 既有接口增量 | 当 `strict_monotonic_enforced == true` 且非 `nursing_dept` 时，删改既有 `national`/`hospital` 规则返 `403 UPPER_RULE_LOCKED` |

---

## 3. 既有测试与脚本同步清单（Head `0032 -> 0033`）

Wave 2（后端）必须同步更新以下精确受 `HEAD_REVISION` / 公共表数量影响的既有文件（不放宽任何业务断言）：

1. `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0033"`、`REVISIONS` 增 `"0033"`、`check_downgrade_preflight` 增 `0033 -> 0032` 守卫。
2. `tools/dev/upgrade_rehearsal.py`：升级目标断言更新至 `"0033"`，增加 `downgrade_0033_to_0032_lossless` 与 `"0033->0032": "refused_and_kept"`。
3. `api/tests/conftest.py`：`ALL_TABLES` 前部加入 `support_ward_request, leave_request` 确保测试间 `TRUNCATE CASCADE` 完整清空。
4. `api/tests/test_s39_deployment_readiness_audit.py`：
   - Alembic head / `HEAD_REVISION` 断言 `"0032" -> "0033"`，`range(7, 33) -> range(7, 34)`；
   - 全库公共表计数 `57 -> 59`，RLS 业务表计数 `52 -> 54`（5 张非 RLS 白名单与 4 张预认证表 0 写权限断言严格不变！）；
   - 将 `leave_request` 与 `support_ward_request` 加入 4 维真实数据行为隔离校验。
5. `api/tests/test_upgrade_preflight.py`：将引用当前 head `"0032"` 的用例更新至 `"0033"`，保留 `0032` 作为旧版回归项。
6. `api/tests/test_upgrade_rehearsal.py`：更新 `upgraded_to_0033`、追加 `downgrade_0033_to_0032_lossless` 与 `"0033->0032": "refused_and_kept"`。
7. `api/tests/test_codex_r7b_closure.py`（line 500）与 `api/tests/test_codex_r8b_closure.py`（lines 678, 950, 1529）：
   - `test_codex_r7b_closure.py:498` 与 `test_codex_r8b_closure.py:676, 946` 的 `migrate.upgrade(owner_url, "head")` 后断言改用 `"0033"`（或固定升级目标为 `"0032"`）；
   - `test_codex_r8b_closure.py:1527`（`test_r8b_downgrade_0032_guards_and_clean_roundtrip` 专项测试 `0032 <-> 0031`）：改为 `migrate.upgrade(owner_url, "0032")` 与第 1589 行同步升回 `"0032"`，使该测试继续纯粹验证 `0032 <-> 0031` 往返！
8. `tools/dev/e2e_env.py`：为合成演示账号补充可选 `username` / `password` 字段并在输出的 JSON 增加 `s43` 字段块（含演示账号名/密码及跨大科演示病区/大科信息），零破坏既有 JSON 键。

---

## 4. 关键兼容性策略：`Login.tsx`、S40 工具栏与 S42A 页签

1. **`Login.tsx` 100% 兼容 7 个既有令牌 E2E 脚本**（`run.mjs`、`browser-fixture.mjs`、`absence-browser-fixture.mjs`、`absence-workbench.mjs`、`grid-200.mjs`、`print-export.mjs`、`unsaved-navigation.mjs`）：
   - 页面默认呈现正式**「账号密码」**表单（账号输入 `data-testid="login-username"` + 密码输入 `data-testid="login-password"`），顶部使用 `Segmented`（`role="radiogroup"`，非 `<button>`）在「账号密码」与「访问令牌」间一键切换；
   - 整张卡片**始终仅渲染唯一一个提交按钮**，文案严格为 **`登录`**（匹配 `run.mjs` 的 `/登\s*录/` 与其余 6 个脚本的 `/^登\s*录$/`，绝不出现第二个含「登录」字样的 `<button>`）；
   - 在「账号密码」默认视图的分隔线「或使用访问令牌」下方，始终保持可见的紧凑令牌输入框 `<Input.Password placeholder="nst_..." data-testid="login-token-input" />`（切换至「访问令牌」视图时复用同一受控状态不卸载）；
   - 提交逻辑：当处于「访问令牌」模式，或令牌框非空且账号框为空时，直接执行既有令牌登录流程（`onLogin(token.trim())` → `GET /api/v1/me`，401 时精确展示 `"令牌无效或已过期"`）；否则使用原生 `fetch("/api/v1/auth/login", ...)` 执行账号密码登录（避免触发全局 401「登录已失效」提示），成功后调用 `onLogin(res.token)`。
   - **效果**：上述 7 个既有 E2E 脚本 **0 行修改、100% 通过**。
2. **S40 工作台工具栏兼容**：
   - `.period-toolbar` 严禁增减 `[role="group"]` 分组，维持 `["周期与版本", "排班生成", "审批与发布", "输出"]`；
   - 「导出图片」按钮置于「输出」分组内，保持 ≥ 40px 高度且在 1440px 下单行不换行；
   - 「快捷对调」按钮置于 `.workbench-view-bar` 内，不占用 `.period-toolbar` 空间；`RosterGrid.tsx` 零改动。
3. **S42A `#/staff` 布局兼容**：
   - `head_nurse` 严禁渲染 `data-testid="staff-admin-tabs"`，通过工具栏「申请跨区支援」按钮打开抽屉；
   - `SupportWardAuthTab.tsx` 保留 `data-testid="support-ward-s43-notice"`（文案包含 `S43`）及既有直接授权表格/弹窗契约。

---

## 5. 三波次并行实施与互不重叠文件所有权矩阵

严格保证同一波次内的并行执行者 **0 共享文件冲突**：

| 波次 / 角色 | 负责能力 | 独占可写文件清单 | 禁止触碰 |
|---|---|---|---|
| **Wave 2：`s43-backend`** | 全部 6 项能力后端 + `0033` 迁移 + S23 + `e2e_env.py` + API 测试 | `api/src/nsched_api/migrations/versions/0033_s43_leave_swap_mobile_auth.py`<br>`api/src/nsched_api/passwords.py`（新，`hashlib.scrypt`）<br>`api/src/nsched_api/admin.py`、`api/src/nsched_api/app.py`<br>`api/src/nsched_api/routes/{auth,leave_requests,support_requests}.py`（新）<br>`api/src/nsched_api/routes/{me,wards,publishing,change_requests,rule_governance,rule_sets}.py`<br>`api/src/nsched_api/domain/{leave_requests,support_requests}.py`（新）<br>`api/src/nsched_api/domain/{wards,change_requests,changes,notifications,rule_governance,rules}.py`<br>`api/src/nsched_api/upgrade_preflight.py`<br>`tools/dev/{upgrade_rehearsal,e2e_env}.py`<br>`api/tests/conftest.py`、`api/tests/test_s39_deployment_readiness_audit.py`、`api/tests/test_upgrade_{preflight,rehearsal}.py`、`api/tests/test_codex_r{7b,8b}_closure.py`<br>`api/tests/test_s43_{leave_requests,shift_swap_loop,auth_password,support_requests_governance,migration_rls}.py`（新） | `0001`–`0032`、`engine/`、`web/`、`docs/specs/S43-*` |
| **Wave 3A：`s43-fe-portal-auth`** | Caps 1、2、3、5（登录与改密、护士自助请假、换班闭环、H5 移动审批与换班） | `web/src/api/s43aTypes.ts`（新）<br>`web/src/components/s43aHelpers.ts`（新）<br>`web/src/components/s43a.css`（新）<br>`web/src/components/ChangePasswordModal.tsx`（新）<br>`web/src/components/LeaveRequestsTab.tsx`（新）<br>`web/src/pages/Login.tsx`<br>`web/src/pages/Requests.tsx`<br>`web/src/components/ChangeRequestsTab.tsx`<br>`web/src/pages/MobilePortal.tsx`<br>`web/src/App.tsx`<br>`web/src/mobile.css`<br>`web/src/components/__tests__/s43aHelpers.test.ts`（新）<br>`web/e2e/s43a-leave-swap-mobile-auth.mjs`（新） | `api/`、`engine/`、Wave 3B 独占文件、`RosterGrid.tsx`、`web/src/api/{client,types}.ts`、`web/src/labels.ts` |
| **Wave 3B：`s43-fe-workbench-gov`** | Caps 4、6 + 管理员账号设密（工作台快捷对调、Canvas PNG 导出、跨区支援二级审批、上层规则只能加严） | `web/src/api/s43bTypes.ts`（新）<br>`web/src/components/s43bHelpers.ts`（新）<br>`web/src/components/s43b.css`（新）<br>`web/src/state/draft.ts`<br>`web/src/components/QuickSwapModal.tsx`（新）<br>`web/src/components/rosterPngExport.ts`（新）<br>`web/src/pages/Workbench.tsx`<br>`web/src/components/SupportWardRequestPanel.tsx`（新）<br>`web/src/components/SupportWardAuthTab.tsx`<br>`web/src/components/UserCredentialsModal.tsx`（新）<br>`web/src/pages/StaffPage.tsx`<br>`web/src/components/RuleGovernancePanel.tsx`<br>`web/src/components/govOpsHelpers.ts`<br>`web/src/pages/Rules.tsx`<br>`web/src/components/__tests__/s43bHelpers.test.ts`（新）<br>`web/e2e/s43b-workbench-support-gov.mjs`（新） | `api/`、`engine/`、Wave 3A 独占文件、`RosterGrid.tsx`、`web/src/api/{client,types}.ts`、`web/src/labels.ts` |

> **关键集成保障**：Wave 3A 与 Wave 3B **完全不共享任何源码、类型、样式或测试文件**，可在 Wave 2 完成并验证后完全并行实施，最后统一执行 `npm run typecheck && npm run test && npm run build` 与全量 Chrome E2E 回归验收。
