# S27（1A）组织、人员与授权 — 实施计划

引用：[系统架构](../../design/architecture.md) 3 / 4 / 7、[隐私边界](../../design/privacy-boundary.md)、[S26 实施计划](../S26-multi-assignment-compatibility/plan.md)、[院方采购场景开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 1A 与开工前技术评审决定第 4 条。本文只写本切片增量。

---

## 1. 数据库与迁移增量（`api/src/nsched_api/migrations/versions/0013_s27_org_staff_auth.py`）

新增 Alembic 迁移 `0013`（`down_revision = "0012"`；不修改旧迁移、不改写既有历史业务行，遵守原则 3.3）。

### 1.1 表结构变更

1. **同租户/同病区复合唯一约束（防跨租户与跨病区挂载）**：
   - `site`：`ADD CONSTRAINT site_tenant_id_id_key UNIQUE (tenant_id, id)`
   - `ward`：`ADD CONSTRAINT ward_tenant_id_id_key UNIQUE (tenant_id, id)`
   - `app_user`：`ADD CONSTRAINT app_user_tenant_id_id_key UNIQUE (tenant_id, id)`
   - `staff`：`ADD CONSTRAINT staff_tenant_id_id_key UNIQUE (tenant_id, id)`、`ADD CONSTRAINT staff_tenant_ward_id_key UNIQUE (tenant_id, ward_id, id)`
2. **新增 `department`（大科）表**：
   - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant(id)`、`campus_id uuid`、`code text NOT NULL`、`name text NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`；
   - 约束：`UNIQUE (tenant_id, code)`、`UNIQUE (tenant_id, id)`、`FOREIGN KEY (tenant_id, campus_id) REFERENCES site(tenant_id, id)`。
3. **扩展 `ward` 表**：
   - `ADD COLUMN department_id uuid`（**可空**，保障既有夹具与 `0007->0013->0012` 干净库降级演练零干扰）；
   - `FOREIGN KEY (tenant_id, department_id) REFERENCES department(tenant_id, id)`；
   - 索引：`CREATE INDEX ward_department_idx ON ward (tenant_id, department_id) WHERE department_id IS NOT NULL`。
4. **扩展 `app_user` 表**：
   - 替换 `role` 检查约束为 `CHECK (role IN ('nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist', 'nurse'))`；
   - 新增可空列：`staff_id uuid`、`employee_no text`、`job_title text`；
   - 约束：`FOREIGN KEY (tenant_id, staff_id) REFERENCES staff(tenant_id, id)`、`CREATE UNIQUE INDEX app_user_staff_unique ON app_user (tenant_id, staff_id) WHERE staff_id IS NOT NULL`。
5. **新增 `user_org_scope`（多级组织授权）表**：
   - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant(id)`、`user_id uuid NOT NULL`、`scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward'))`、`scope_id uuid NOT NULL`、`access_mode text NOT NULL CHECK (access_mode IN ('read', 'write'))`、`allow_cross_ward_copy boolean NOT NULL DEFAULT false`、`granted_by uuid`、`granted_at timestamptz NOT NULL DEFAULT now()`、`revoked_at timestamptz`；
   - 同租户复合外键：`FOREIGN KEY (tenant_id, user_id) REFERENCES app_user(tenant_id, id)`、`FOREIGN KEY (tenant_id, granted_by) REFERENCES app_user(tenant_id, id)`（杜绝跨租户授权挂载）；
   - 索引：`CREATE UNIQUE INDEX user_org_scope_active_uniq ON user_org_scope (user_id, scope_level, scope_id) WHERE revoked_at IS NULL`、`CREATE INDEX user_org_scope_tenant_user_idx ON user_org_scope (tenant_id, user_id) WHERE revoked_at IS NULL`。
6. **扩展 `staff` 表**：
   - 新增列：`phone text`、`job_title text`、`mentor_qualified boolean NOT NULL DEFAULT false`（均为安全默认，不破坏历史行）。
7. **新增 `staff_pregnancy_lactation`（孕哺限制）表**：
   - 列：`id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant(id)`、`ward_id uuid NOT NULL`、`staff_id uuid NOT NULL`、`status_type text NOT NULL CHECK (status_type IN ('pregnancy', 'lactation'))`、`start_date date NOT NULL`、`end_date date NOT NULL CHECK (end_date >= start_date)`、`terminated_at timestamptz`、`terminated_by uuid REFERENCES app_user(id)`、`termination_note text`、`recorded_by uuid NOT NULL REFERENCES app_user(id)`、`version integer NOT NULL DEFAULT 1`、`created_at timestamptz NOT NULL DEFAULT now()`；
   - 约束：`FOREIGN KEY (tenant_id, ward_id) REFERENCES ward(tenant_id, id)`、`FOREIGN KEY (tenant_id, ward_id, staff_id) REFERENCES staff(tenant_id, ward_id, id)`（DB 层强保同租户且同病区）；
   - 索引：`CREATE INDEX staff_pregnancy_active_idx ON staff_pregnancy_lactation (ward_id, staff_id, end_date) WHERE terminated_at IS NULL`。

### 1.2 PostgreSQL GUC 辅助函数与双层 RLS 策略

1. **只读 GUC 解析函数（`STABLE`，无 `SECURITY DEFINER`，空值一律 fail-closed）**：
   - `app_current_tenant() RETURNS uuid`：`nullif(current_setting('app.tenant_id', true), '')::uuid`
   - `app_actor_role() RETURNS text`：`coalesce(nullif(current_setting('app.actor_role', true), ''), '')`
   - `app_actor_user_id() RETURNS uuid`：`nullif(current_setting('app.actor_user_id', true), '')::uuid`
   - `app_actor_staff_id() RETURNS uuid`：`nullif(current_setting('app.actor_staff_id', true), '')::uuid`
   - `app_uuid_list(setting_name text) RETURNS uuid[]`：解析逗号分隔 UUID 串，未设置或空串返回 `'{}'::uuid[]`；
   - `app_read_ward_ids()` / `app_write_ward_ids()` / `app_read_department_ids()` / `app_read_campus_ids()` 分别调用 `app_uuid_list(...)`。
2. **受控 `SECURITY DEFINER` 辅助函数（`SET search_path = public`，`REVOKE ALL FROM PUBLIC`，仅授权 `nsched_app`）**：
   - `resolve_user_org_scopes(p_user_id uuid)`：认证阶段统一解析该用户的 `user_ward` 与有效 `user_org_scope`，在 DB 内按同租户拓扑展开返回可读/可写的 `ward_id`、`department_id`、`campus_id` 及 `cross_ward_copy_ward_ids`（`scheduler_specialist` **仅**展开有效 `user_org_scope`，不合并 `user_ward`；`write` 范围向下展开至下属 `department`/`ward`）；
   - `promote_specialist_role(p_target_user_id uuid)` 与 `demote_specialist_if_no_grants(p_target_user_id uuid)`：**绝不接受调用方传入 `tenant_id` 或 `actor_user_id` 参数**，函数内直接读取事务 GUC `app_current_tenant()` 与 `app_actor_user_id()`，校验该 actor 在 `app_user` 中为 `active = true AND role = 'nursing_dept' AND tenant_id = app_current_tenant()`，并核验目标用户同属 `app_current_tenant()`：
     - `promote_specialist_role`：仅在 `target.role = 'nurse'` 时将其升为 `'scheduler_specialist'`；
     - `demote_specialist_if_no_grants`：仅在 `target.role = 'scheduler_specialist'`、不存在任何未撤销的 `user_org_scope` 且存在 `user_ward` 记录时将其自动降回 `'nurse'`；
     - 保持 `nsched_app` 对 `app_user` 无直接 `UPDATE` 权限，彻底堵死 DB 层任意改角色风险；
   - **升级 `claim_solve_job(text, integer)` 与 `claim_ai_events(integer, integer)`**：因 PostgreSQL 不允许 `CREATE OR REPLACE FUNCTION` 修改 `RETURNS TABLE` 列结构，迁移 `0013` 须显式执行 `DROP FUNCTION` → `CREATE FUNCTION` → `REVOKE ALL FROM PUBLIC` → `GRANT EXECUTE ... TO nsched_app`，返回列均增补 `ward_id uuid`（`claim_ai_events` 联表 `ai_session.ward_id`，并**严格保留 `0010_ai_event_suppression.py:29` 的 `AND c.suppressed_at IS NULL`**）。
3. **RLS 策略升级与新增**：
   - 为新表 `department`、`user_org_scope`、`staff_pregnancy_lactation` 启用 `ENABLE ROW LEVEL SECURITY` 并配置最小 `GRANT`（`department`: `SELECT, INSERT, UPDATE`；`user_org_scope`: `SELECT, INSERT, UPDATE`；`staff_pregnancy_lactation`: `SELECT, INSERT, UPDATE`；均无 `DELETE`）；
   - 将既有 17 张业务表的单条 `tenant_isolation` 策略替换为按表类别精确拆分的 `SELECT` / `INSERT` / `UPDATE` / `DELETE` 策略（见 `spec.md` §3.3）：
     - 病区级 15 张表：`SELECT` 校验 `tenant_id = app_current_tenant() AND ward_id = ANY(app_read_ward_ids())`；`INSERT`/`UPDATE`/`DELETE` 校验 `tenant_id = app_current_tenant() AND ward_id = ANY(app_write_ward_ids())`；
     - **`ai_event` 表（无 `ward_id` 列）**：`SELECT` 校验 `tenant_id = app_current_tenant() AND EXISTS (SELECT 1 FROM ai_session s WHERE s.id = ai_event.ai_session_id AND s.tenant_id = ai_event.tenant_id AND s.ward_id = ANY(app_read_ward_ids()))`；`INSERT`/`UPDATE` 同理改检 `app_write_ward_ids()`；
     - `ward`/`ward_site`/`department`/`site`、`audit_event`、`idempotency_record`、`user_org_scope`、`staff_pregnancy_lactation`（本人可见不限 `role='nurse'`）按 `spec.md` §3.3 严格落实。
   - **降级守卫（`0013 -> 0012`）**：
     - 在同一事务内按固定顺序 `LOCK TABLE staff_pregnancy_lactation, user_org_scope, app_user, staff, ward, department IN ACCESS EXCLUSIVE MODE`；
     - 仅当存在任一真实 1A 业务数据时 `RAISE EXCEPTION` 阻断降级：任意 `department` 行、`ward.department_id IS NOT NULL`、任意 `user_org_scope` 行、`app_user` 含新角色或非空 `staff_id`/`employee_no`/`job_title`、`staff` 含非空 `phone`/`job_title` 或 `mentor_qualified = true`、任意 `staff_pregnancy_lactation` 行；
     - 无上述 1A 数据时（如 `0007 -> 0013` 干净演练库），安全恢复旧 `tenant_isolation` 策略、通过 `DROP FUNCTION` + `CREATE FUNCTION` 还原 `claim_solve_job`（`0002` 版）与 **`claim_ai_events`（`0010` 版，保留 `AND c.suppressed_at IS NULL`，严禁退回 `0006` 版）** 并删新表新列，保障 S23 既有 `0012 -> 0011 -> ... -> 0008` 级联演练完全畅通。

---

## 2. 事务作用域、认证与权限层增量（`api/src/nsched_api/`）

### 2.1 `db.py`

- 扩展 `Database.tx(...)`：
  ```python
  def tx(
      self,
      tenant_id: uuid.UUID | None = None,
      *,
      read_ward_ids: Collection[uuid.UUID] = (),
      write_ward_ids: Collection[uuid.UUID] = (),
      read_department_ids: Collection[uuid.UUID] = (),
      read_campus_ids: Collection[uuid.UUID] = (),
      actor_role: str | None = None,
      actor_user_id: uuid.UUID | None = None,
      actor_staff_id: uuid.UUID | None = None,
  ) -> Iterator[Conn]:
  ```
- 新增便捷方法 `Database.tx_for_principal(principal: Principal)`、`Database.tx_for_scope(scope: WardScope | TenantScope)` 与 `Database.tx_for_worker(tenant_id, ward_id)`：统一在同一入口注入全部事务级 `set_config(..., true)` GUC，杜绝路由漏设 GUC 或传错集合。
- **全仓 53 处 `db.tx(...)` 清单迁移（严禁漏改导致 fail-closed 返 0 行）**：
  - 除 `auth.py` 认证前置与 `worker.claim()` / `ai/gateway.py::session_scope()` / `deliver_events()` 领取跨租户 `SECURITY DEFINER` 函数外，**全部业务路由与领域调用点必须迁移至 `tx_for_scope` / `tx_for_principal` / `tx_for_worker`**；
  - 特别核对易遗漏的高危点：`domain/message_previews.py:175,186`、`routes/ai_previews.py:90`、`routes/shift_types.py:201`、`routes/wards.py`、`routes/staff.py`、`routes/staff_import.py`、`routes/rule_sets.py`、`routes/periods.py`、`routes/rosters.py`、`routes/jobs.py`、`routes/ledgers.py`、`routes/publishing.py`、`routes/history.py`、`routes/ai.py`、`routes/me.py`、`idempotency.py`、`worker.py`；
  - `ai/gateway.py:137-156` 的 `deliver_for_proposal(db, bridge, tenant_id, ward_id, proposal_id)` 增补 `ward_id` 入参（由 `routes/ai.py::_notify` 传入 `scope.ward_id`），`_send(db, bridge, tenant_id, ward_id, event_id)` 与 `deliver_events` 均以 `tx_for_worker(tenant_id, ward_id)` 进入受 RLS 保护事务。

### 2.2 `auth.py`、`ai/gateway.py`、`cli.py`、`ai/tools.py`

- **`Principal` 结构体扩展**：
  - 字段：`user_id`、`tenant_id`、`role`、`display_name`、`staff_id: uuid.UUID | None`、`read_ward_ids`、`write_ward_ids`、`read_department_ids`、`write_department_ids`、`read_campus_ids`、`write_campus_ids`、`cross_ward_copy_ward_ids`；
  - 向下兼容属性：`ward_ids` 返回 `read_ward_ids`；`can_write` 仅保留作过渡兼容或显式替换，各路由全部迁移到细粒度能力方法：
    - `can_write_ward(ward_id)`
    - `can_view_private_rules(ward_id)`
    - `can_view_pregnancy(ward_id, target_staff_id)`
    - `can_manage_pregnancy(ward_id)`
    - `can_manage_specialists`
    - `is_nurse` / `is_manager`
- **新增 FastAPI 依赖注入**：
  - `ReadScope`（沿用，检查 `ward_id in principal.read_ward_ids`）
  - `WriteScope`（沿用，检查 `principal.can_write_ward(ward_id)`）
  - `ManagerReadScope`（禁止 `nurse`，用于 `solve-jobs/{id}/input`、`quality`、`cover/swap-candidates`、`patterns`、`audit-events`、导入预览等管理只读接口）
  - `NursingDeptPrincipal`（仅 `role == "nursing_dept"`，用于排班专员候选查询与授权管理）
  - `TenantScope`（用于 `/org/tree`、`/admin/specialist-*`、`/me/restrictions`，配合 `idempotency.run_write` 支持租户级写操作的幂等键与审计 `ward_id = NULL`）
- **统一解析**：提取 `load_principal(conn, user_id) -> Principal | None`，`authenticate()` 与 `ai/gateway.py::session_scope()` 均调用该函数。
- **周边角色枚举同步**：
  - `cli.py:120`：`add-user --role` 扩展至全部 5 个角色，新增可选 `--staff-id`/`--department`/`--job-title`/`--employee-no`；
  - `ai/tools.py:34`：`ROLE_TEXT` 补全 5 角色中文名（`护理部`、`科护士长`、`护士长`、`排班专员`、`护士`）；
  - `admin.py`：新增 `create_department`、`grant_org_scope`、`revoke_org_scope`；`create_ward` 增可选 `department_id: uuid.UUID | None = None`；`create_user` 增可选 `staff_id`、`employee_no`、`job_title`（默认 `None`，保持全部既有调用零改动）。
- **`idempotency.py` 与 `audit.py` 适配**：
  - `run_write` 与 `audit.record` 支持 `WardScope` 或 `TenantScope`（`ward_id` 可空），事务开启调用 `db.tx_for_scope(scope)` 注入完整 RLS GUC。

---

## 3. S26 `service_scope` 真实鉴权接线（`domain/rosters.py` & `routes/rosters.py`）

1. 新增病区拓扑查询 `domain/org.py::ward_topology(conn, ward_id) -> WardTopology(ward_id, department_id, campus_ids)`；
2. 扩展 `domain/rosters.py::resolve_assignments(...)` 入参新增 `principal: Principal`、`topology: WardTopology`、`ward_departments: Mapping[uuid.UUID, uuid.UUID | None]`（用于核验跨同大科 `ward` 归属）；
3. 严格执行 `spec.md` §4.3 四步校验：
   - 省略 `service_scope` → 默认 `{"level": "ward", "id": str(ward_id)}`；
   - 显式 `service_scope` → 格式 UUID 校验（`422`）→ 租户+拓扑+写权校验（统一 `403 FORBIDDEN_SERVICE_SCOPE`）→ `slot` 与 `level` 搭配校验（`422 ASSIGNMENT_INVALID`）→ 保留 `{"level": level, "id": str(scope_uuid)}`（删除第 227 行硬编码覆写）；
4. `routes/rosters.py`：
   - `POST .../rosters/validate` 改用 `WriteScope`（禁止 `nurse` 调用且校验 `service_scope` 权限），与 `POST .../rosters` 共享同一 `resolve_assignments` 校验；
   - `GET .../rosters` 与 `GET .../rosters/{version}` 与 `GET .../rosters/{version}/export.xlsx` 对 `nurse` 施加已发布限制（草稿返 `403 ROSTER_NOT_PUBLISHED`）及响应脱敏（剥离 `paid_minutes`、`note`、`locks`，增补基于 `segments` 的 `scheduled_minutes`）；
   - `GET .../rosters/{a}/diff/{b}` 与 `GET .../rosters/{version}/quality` 改用 `ManagerReadScope`（彻底堵住通过 `diff(published, draft)` 还原草稿及全员计薪/目标偏差侧信道）；
   - `GET .../rosters/{version}/explain` 对 `nurse` 校验仅允许查本人已发布格并脱敏。

---

## 4. 组织树、排班专员、人员编辑与孕哺隐私增量

1. **新增路由 `routes/org.py`**（挂载至 `app.py`）：
   - `GET /org/tree`
   - `GET /me/restrictions`
   - `GET /admin/specialist-candidates`
   - `GET /admin/specialist-grants`
   - `POST /admin/specialist-grants`
   - `POST /admin/specialist-grants/{grant_id}/revoke`
2. **更新 `routes/me.py` & `domain/wards.py`**：
   - `ward_summaries` 联查 `department` 增补可空 `department_id`、`department_code`、`department_name`、`campus_id`；
   - `GET /me` 增补 `staff_id` 与 `scopes`（保持原 `user`、`role`、`wards` 键与结构不变）。
3. **更新 `routes/staff.py`、`domain/config.py`、`domain/staff_import.py`**：
   - `STAFF_COLUMNS` 增加 `phone, job_title, mentor_qualified`；
   - `StaffFields` / `StaffPatch` 增加可选 `phone`、`job_title`、`mentor_qualified`；新增手机号规范化与正则校验；
   - `staff_out(row, *, viewer: Principal, ward_id: uuid.UUID, pregnancy_summary: dict | None = None)` 按角色分三档投影（管理者完整 / 排班专员去 `phone` 与孕哺 / 护士他人白名单 `{id, code, name, archived}`、本人附加本人 `phone` 与孕哺）；
   - `staff.update` 审计详情严禁包含 `phone` 值；
   - `domain/staff_import.py` 可选兼容“手机号”“职称”“带教资格”列，既有列与 `COMPARED` 行为对旧模板零破坏。
4. **新增 `domain/pregnancy.py` 与路由（挂于 `routes/staff.py` 或独立 `routes/pregnancy.py`）**：
   - `POST /wards/{ward_id}/staff/{staff_id}/pregnancy-lactation`
   - `POST /wards/{ward_id}/staff/{staff_id}/pregnancy-lactation/{record_id}/terminate`
   - `GET /wards/{ward_id}/staff/{staff_id}/pregnancy-lactation`
   - 统一封装 `effective_state(row, ward_today)` 与固定 `PREGNANCY_RESTRICTIONS` 投影；在 `lock_config` + `staff` 行锁下防止重叠活动区间。
5. **既有路由隐私收口与只读不触写 RLS（响应审计 #3 与评审 #5）**：
   - `routes/jobs.py`：`GET /periods/{p}/solve-jobs`、`GET /solve-jobs/{job_id}`、`GET /solve-jobs/{job_id}/input` 全部改用 `ManagerReadScope`（堵住 repair diff / 求解诊断 / `solve_input.problem` 侧信道）；
   - `routes/periods.py`：`GET /periods/{period_id}/requests` 对 `nurse` 仅过滤 `r.staff_id = principal.staff_id`；
   - `routes/publishing.py`：`GET /cover-candidates` & `GET /swap-candidates` 改用 `ManagerReadScope`；`GET /periods/{period_id}/publications` 对 `nurse` 剥离内部备注 `note`（置 `null`）；
   - `routes/rule_sets.py`：`get_head` / `list_versions` / `get_version` 改用 `principal.can_view_private_rules(ward_id)`；`get_attention` 与 `get_rule_notes` 补齐 `rule_for_person` 脱敏投影；
   - `routes/ai.py`：`proposal_views` 改用 `principal.can_view_private_rules(ward_id)`；**`GET /wards/{ward_id}/ai/proposals` 仅在 `scope.principal.can_write_ward(scope.ward_id)` 时调用 `_expire()` 落库更新，无写权角色改为读投影中按 `status == 'pending' and expires_at <= now()` 实时呈现 `'expired'`**（既不触发 `proposal UPDATE` RLS 报错，又保读写视角一致，兼容 `test_privacy_boundaries.py:49`、`test_proposal_privacy_storage.py:69`、`upgrade_rehearsal.py:324`）；
   - `routes/wards.py`：`GET /audit-events` 改用 `ManagerReadScope`；
   - `routes/history.py`：`GET /patterns` & `POST /history-import/preview` 改用 `ManagerReadScope`；
   - `routes/staff_import.py`：`POST /staff-import/preview` 改用 `ManagerReadScope`；
   - `routes/ledgers.py` & `domain/statistics.py`：`GET /statistics` & `GET /statistics.xlsx` 保持 `nurse` `200` 与导出审计（兼容 S21G），但对 `nurse` 仅统计已发布周期，剥离 `paid_minutes` 改出按班次时段计算的 `scheduled_minutes`（Excel 对应排班工时），且不含任何敏感字段。

---

## 5. S23 升级预检、恢复演练与既有测试适配

1. `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0013"`，`REVISIONS` 加入 `"0013"`；
2. `tools/dev/upgrade_rehearsal.py`：
   - 升级/恢复校验推进至 `"0013"`；
   - `refuse_downgrades()` 增加 `0013->0012` 有状态降级拒绝用例（向恢复副本写入合成 `department` + `staff_pregnancy_lactation` 后验证降级失败且行保留）；
   - **`rehearsal_down_0012` 级联步骤**：因 `after-maintenance.dump` 已位于 head `0013`，`rehearsal_down_0012` 恢复副本后须先执行 `self.downgrade(db, "0012")`，再插入多班记录并验证 `0012->0011` 降级拒绝（同步验证干净库 `0013->0012` 可无损回溯）；其余 `0010`/`0009`/`0008` 同理顺畅级联。
3. 受影响既有测试同步调整（绝不放宽断言）：
   - `api/tests/conftest.py`：`ALL_TABLES` 新增 `staff_pregnancy_lactation, user_org_scope, department`；
   - `api/tests/test_database.py`：传入新 RLS GUC 并扩展同租户跨大科/跨院区/孕哺/授权表真库 RLS 用例；
   - `api/tests/test_upgrade_preflight.py`、`api/tests/test_upgrade_rehearsal.py`：更新 head 至 `0013` 并验证 `0013->0012` 降级拒绝；
   - 回归验证：`test_auth_errors.py`、`test_staff_and_writes.py`、`test_import_templates.py`、`test_ai.py`、`test_export_audit.py`、`test_privacy_boundaries.py`、`test_rule_privacy_storage.py`、`test_proposal_privacy_storage.py`、`test_cli.py`、`test_multi_assignment_roundtrip.py`。

---

## 6. 实施顺序与分层门禁

1. **T0（规格定稿）**：完成三件套评审修订 + 更新 `docs/specs/README.md` 与 `docs/design/architecture.md` 增量，走 `--mode docs` 提交。
2. **T1（迁移 `0013` + 真库双层 RLS + S23 预检演练）**：先建 `api/tests/test_org_rls.py` 红灯，再写迁移 `0013`、`db.py`、`worker.py`、S23 适配，转绿。
3. **T2（五角色 `Principal` + 组织树 + 排班专员选取授权 + S26 `service_scope` 真实鉴权）**：先建 `api/tests/test_org_authorization.py` 红灯，再改 `auth.py`、`ai/gateway.py`、`routes/org.py`、`domain/rosters.py`、`routes/rosters.py`，转绿。
4. **T3（人员单条编辑 + 孕哺限制生命周期 + 护士全接口敏感字段剥离）**：先建 `api/tests/test_staff_pregnancy_privacy.py` 红灯，再实现人员扩展、孕哺接口与 10 类接口隐私收口，转绿。
5. **T4（全量 API 回归、S23 演练验证与收口报告）**：串行跑受影响测试集、静态检查与 `upgrade_rehearsal.py`，写 `report.md`，受控提交不推送。
