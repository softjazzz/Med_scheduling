# S27（1A）组织、人员与授权 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已定稿（待开工）**：基于本地提交 `08e9d84`、开发计划 1A 与开工前技术评审决定第 4 条，结合只读安全审计清单（#3）与首轮评审 5 项 P1 / 4 项 P2（#5）修订定稿 |
| PRD 覆盖 | [PRD V1.3 §17.1、§17.5、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.9、3.1、3.3–3.6、4.2–4.3；[系统架构](../../design/architecture.md) 3、4、7；[隐私边界](../../design/privacy-boundary.md)；[S03](../S03-business-service/spec.md)、[S19](../S19-audit-safety-repairs/spec.md)、[S23](../S23-upgrade-preflight-recovery/spec.md)、[S26](../S26-multi-assignment-compatibility/spec.md) |
| 前置 | S03、S10、S19、S23、S26 已完成；S26-Q2 预留的 `service_scope` 接口在本切片接通真实多级组织鉴权 |

## 1. 目标与边界

在不破坏既有单病区配置、S03/S10/S19/S21G/S23/S26 回归契约的前提下，建立“院区 → 大科 → 病区”三层组织模型、五角色分层授权与数据库双层 RLS 纵深防御、排班专员选取与授权、人员单条编辑与孕哺隐私生命周期，以及护士公开视图的服务端敏感字段剥离：

1. **三层组织树与真库 RLS**：复用既有 `site` 作为院区（`campus`），新增 `department`（大科）并扩展 `ward.department_id`；PostgreSQL RLS 从仅 `tenant_id` 升级为 **“租户隔离 + 组织范围读写隔离 + 孕哺独立隐私隔离 + 授权表防自提权”**，默认空集 fail-closed；
2. **五角色授权与 `Principal` 统一解析**：支持 `nursing_dept`（护理部）、`dept_head_nurse`（科护士长）、`head_nurse`（病区护士长）、`scheduler_specialist`（排班专员）、`nurse`（护士）；服务端基于 token 统一解析读范围、写范围、孕哺/私密读权与本人 `staff_id`（`ai/gateway.py` 必须复用，杜绝旁路）；
3. **接通 S26 `service_scope` 真实鉴权**：移除 `domain/rosters.py::resolve_assignments` 的单病区硬编码与静默覆盖，按“租户 → 组织树拓扑 → 写权 → 岗位与级别合法搭配”真实校验 `ward`/`department`/`campus` 归属；
4. **排班专员选取与授权**：护理部按职称、工号检索本租户候选人员并授予/撤销指定组织范围写权与跨病区复制开关（默认关闭），撤销即刻生效；
5. **人员档案扩展与孕哺限制生命周期**：完善单条编辑，新增手机号（`phone`）、职称（`job_title`）、带教资格（`mentor_qualified`）；新增孕哺限制（`staff_pregnancy_lactation`）的登记、截止日自动到期失效（服务端按病区时区实时判定）与人工提前终止；
6. **护士视图隐私收口**：孕哺状态仅本人、本病区护士长、本大科科护士长、护理部可见（排班专员与同科其他护士均不可见）；服务端对 `nurse` 角色的全部公开接口实行白名单字段投影或管理接口收口，杜绝能级、手机号、孕哺、计薪与侧信道泄露。

**不在本切片范围**：2A 模板锁定与病区私有班种、2B 孕哺/带教/48h 夜班引擎约束编译与校验、2C 周审批状态机、3A/3B 大科联合求解作业并发占用表与 14 天拆两周发布、4A 批量跨区复制工作台 UI 与护理部进度看板、4B 护士移动端意愿提交与调换审批。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S27-Q1 | **院区复用 `site`，新增 `department`，`ward.department_id` 保持可空**。对外契约与 `service_scope.level="campus"` 中的 `id` 均指向 `site.id`；`department` 含 `campus_id`（复合外键 `(tenant_id, campus_id) -> site(tenant_id, id)`）；`ward.department_id` 允许 `NULL`（复合外键 `(tenant_id, department_id) -> department(tenant_id, id)`），保留 `ward_site` 以兼容 R11 一科室覆盖多院区场景。 | 避免与现有 `ward_site`/`staff.sites`/`shift_type.site` 产生两套院区实体分裂；`ward.department_id` 可空保证 10+ 既有测试与 S23 `0007->0013->0012` 降级演练不被强插虚拟大科破坏。 |
| S27-Q2 | **新增 `user_org_scope` 承载多级读写授权，并向下兼容 `user_ward`（防撤销残余权限）**。`user_org_scope` 记录 `(user_id, scope_level ∈ {tenant, campus, department, ward}, scope_id, access_mode ∈ {read, write}, allow_cross_ward_copy, granted_by, granted_at, revoked_at)`，撤销采用 `revoked_at` 软撤留痕。`head_nurse`/`nurse` 默认读 `user_ward`（`head_nurse` 获本病区写权、`nurse` 获本病区只读）；**`scheduler_specialist` 的读写范围严格仅由有效 `user_org_scope` 展开（绝不合并 `user_ward`）**，撤销其最后一条有效授权时若原由 `nurse` 晋升则自动降回 `nurse`，杜绝撤销后残余专员视角。 | 清晰分离读权与写权、支持护理部动态授予/撤销排班专员与跨病区复制权限，同时消除撤销专员后继续保留高敏字段读取能力的提权漏洞（P1-3），且既有 `admin.create_user(..., ward_ids=...)` 零破坏。 |
| S27-Q3 | **PostgreSQL RLS 升级为 fail-closed 组织范围 + 隐私双层防线**。`Database.tx(...)` 注入事务级 GUC：`app.tenant_id`、`app.read_ward_ids`、`app.write_ward_ids`、`app.actor_role`、`app.actor_user_id`、`app.actor_staff_id`。未设置或为空一律解析为空集，绝不因省略 GUC 而放通全租户。Worker（`claim_solve_job`）与 AI 投递（`claim_ai_events`）升级返回 `ward_id`，以精确单病区作用域进入受 RLS 保护事务。 | 堵住现有 17 张表仅按 `tenant_id` 隔离、同院异大科查询/更新按主键越权的隐患（审计 #3 第 1 节）。 |
| S27-Q4 | **解耦“排班写权”与“敏感/私密数据读权”**。`Principal` 将原单一 `can_write` 拆分为显式能力：`can_write_ward(ward_id)`、`can_view_private_rules(ward_id)`、`can_view_pregnancy(ward_id, staff_id)`、`can_manage_pregnancy(ward_id)`、`can_manage_specialists`、`can_use_service_scope(ward_id, slot, level, scope_id)`。 | 科护士长对同大科默认只读但可看孕哺与私密规则；排班专员可写获授病区班表但**不可看**孕哺与私密规则理由；护士不可写但可看本人孕哺。单一 `can_write` 无法表达这些正交边界。 |
| S27-Q5 | **S26 `service_scope` 真实鉴权顺序：先鉴权与拓扑（403），再检岗位搭配（422），并修复静默覆盖**。`resolve_assignments` 校验通过后保留 `(level, canonical_uuid)`，仅 `service_scope is None` 时回落 `(ward, ward_id)`。`POST .../rosters/validate` 与 `POST .../rosters` 复用同一授权守卫，且 `validate` 禁止 `nurse` 调用（`403 ROLE_FORBIDDEN`）。 | 消除 `domain/rosters.py:227` 静默覆写为本病区的缺陷及 `validate` 探测其他大科/院区 ID 的侧信道，同时保持 S26 `head_nurse` 跨级必返 `403 FORBIDDEN_SERVICE_SCOPE` 的既有红线。 |
| S27-Q6 | **孕哺独立建表 `staff_pregnancy_lactation`，按病区时区实时推导有效态**。状态由 `(terminated_at, start_date, end_date, ward_today)` 实时计算：`terminated` / `expired`（`ward_today > end_date`）/ `active`（`start_date <= ward_today <= end_date`）/ `scheduled`（`ward_today < start_date`）。不依赖后台 cron 改状态，且仅通过 RLS 与服务端投影向授权角色暴露。 | 保证过截止日次日零点立即自动失效、人工提前终止立即生效、历史可追溯，且在 DB 层彻底隔离普通护士与排班专员对孕哺表的访问。 |
| S27-Q7 | **保留 S21G 护士统计导出回归，同步实施全接口服务端敏感字段剥离与草稿阻断**。`GET /wards/{ward_id}/statistics` 与 `/statistics.xlsx` 维持 `nurse` 返回 `200` 并记入导出审计（兼容 `test_export_audit.py:65-72`），但对 `nurse` 仅统计已发布周期，剥离 `paid_minutes` 改出按班次时段计算的 `scheduled_minutes`，且不含能级、夜班费、薪酬、目标偏差或孕哺字段；`GET /periods/{p}/publications` 对 `nurse` 剥离 `note`；其余高危侧信道（`solve-jobs`、`solve-jobs/{id}`、`solve-jobs/{id}/input`、`rosters/{a}/diff/{b}`、`quality`、他人 `explain`、`cover/swap-candidates`、`audit-events`、`patterns`、`validate`、`*-import/preview`）对 `nurse` 一律 `403 ROLE_FORBIDDEN`。 | 兼顾 PRD §17.5 隐私隔离要求与既有受控回归契约，杜绝一切能级/孕哺/计薪/未发布草稿侧信道（含 P1-4 与 P2-4）；若院方在 §17.9 确认护士不可看全科统计，4E/4B 可按矩阵再收紧为仅本人。 |
| S27-Q8 | **S23 升级预检与演练 schema head 推进至 `0013`，降级守卫仅阻断真实 1A 业务数据**。`0013` 升级不为旧 `ward` 自动塞入默认大科；`0013 -> 0012` 降级在固定锁序下仅于存在真实 `department`、非空 `ward.department_id`、`user_org_scope`、新角色/绑定用户、`staff` 扩展字段非空或 `staff_pregnancy_lactation` 行时拒绝降级。 | 避免阻断 `upgrade_rehearsal.py` 从 head（`0013`）经 `0012` 回溯至 `0010`/`0009`/`0008` 的有状态降级演练，同时确保已有 1A 数据的库不会被静默丢列回滚。 |

---

## 3. 组织树与数据模型合同（迁移 `0013`）

### 3.1 组织层级拓扑

```text
tenant（医院）
 └─ site（院区，对外称 campus）
     └─ department（大科，campus_id -> site.id）
         └─ ward（病区，department_id -> department.id，可空向后兼容；同时保留 ward_site 兼容 R11 多院区病区）
             ├─ staff（人员：+ phone, job_title, mentor_qualified）
             └─ staff_pregnancy_lactation（孕哺限制：独立 RLS 与审计表）
```

- **同租户一致性约束**：为 `site`、`department`、`ward`、`app_user`、`staff` 补充 `UNIQUE (tenant_id, id)`，并为 `staff` 额外补充 `UNIQUE (tenant_id, ward_id, id)`，使 `department(tenant_id, campus_id) -> site(tenant_id, id)`、`ward(tenant_id, department_id) -> department(tenant_id, id)`、`app_user(tenant_id, staff_id) -> staff(tenant_id, id)`、`user_org_scope(tenant_id, user_id) -> app_user(tenant_id, id)`、`user_org_scope(tenant_id, granted_by) -> app_user(tenant_id, id)`、`staff_pregnancy_lactation(tenant_id, ward_id, staff_id) -> staff(tenant_id, ward_id, id)` 在数据库层杜绝跨租户与跨病区挂载。
- **拓扑一致性规则**：若病区绑定了 `department_id` 且该大科绑定了 `campus_id`，则该病区归属院区包含 `department.campus_id`（并集 `ward_site`）。

### 3.2 身份与多级授权模型

- `app_user`：
  - `role` 约束更新为 `CHECK (role IN ('nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist', 'nurse'))`；
  - 新增可空列：`staff_id uuid`（同租户部分唯一索引 `UNIQUE (tenant_id, staff_id) WHERE staff_id IS NOT NULL`，保证实名 1:1 绑定）、`employee_no text`、`job_title text`；
  - 新增 `UNIQUE (tenant_id, id)` 供同租户授权外键引用。
- `user_org_scope`：
  - `id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL`、`user_id uuid NOT NULL`；
  - `scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward'))`；
  - `scope_id uuid NOT NULL`；
  - `access_mode text NOT NULL CHECK (access_mode IN ('read', 'write'))`；
  - `allow_cross_ward_copy boolean NOT NULL DEFAULT false`；
  - `granted_by uuid`、`granted_at timestamptz NOT NULL DEFAULT now()`、`revoked_at timestamptz`；
  - 同租户复合外键：`FOREIGN KEY (tenant_id, user_id) REFERENCES app_user(tenant_id, id)`、`FOREIGN KEY (tenant_id, granted_by) REFERENCES app_user(tenant_id, id)`；
  - 部分唯一索引：`UNIQUE (user_id, scope_level, scope_id) WHERE revoked_at IS NULL`。

### 3.3 PostgreSQL RLS 策略矩阵（`nsched_app` 角色）

| 表类别 | 涉及表 | `SELECT` RLS 条件 | `INSERT` / `UPDATE` / `DELETE` `WITH CHECK` / `USING` |
|---|---|---|---|
| 身份表（仅认证前置） | `tenant`, `app_user`, `user_ward`, `api_token` | 维持 `SELECT` 供认证与关联解析；业务路由不得绕过 `Principal` 暴露跨租户数据 | `nsched_app` 无直接写权限；`app_user` 的专员晋升/撤销自动回退仅通过受控 `SECURITY DEFINER` 函数执行（函数内直接核验事务 GUC `app_current_tenant()` 与 `app_actor_user_id()` 且为活跃 `nursing_dept`，绝不信任调用参数） |
| 授权范围表 | `user_org_scope` | `tenant_id = app_current_tenant() AND (user_id = app_actor_user_id() OR app_actor_role() = 'nursing_dept')` | `tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept'`（杜绝非护理部在 DB 层自提权） |
| 组织树表 | `site`, `department`, `ward`, `ward_site` | `ward`/`ward_site`：`tenant_id = app_current_tenant() AND ward_id = ANY(app_read_ward_ids())`；`department`/`site`：`tenant_id = app_current_tenant()` 且（`app_actor_role() = 'nursing_dept'` 或挂靠在 `app_read_ward_ids()` / `app_read_department_ids()` / `app_read_campus_ids()` 之下） | `ward` `UPDATE`：`tenant_id = app_current_tenant() AND id = ANY(app_write_ward_ids())`；`department` 写仅 `nursing_dept` |
| 病区核心业务表 | `staff`, `shift_type`, `rule_set_version`, `schedule_period`, `period_request`, `solve_input`, `solve_job`, `solve_result`, `roster_version`, `roster_publication`, `ledger_opening`, `pattern_decision`, `ai_session`, `proposal`, `ai_message_preview` | `tenant_id = app_current_tenant() AND ward_id = ANY(app_read_ward_ids())` | `tenant_id = app_current_tenant() AND ward_id = ANY(app_write_ward_ids())`（append-only 表继续保持无 `UPDATE`/`DELETE` `GRANT`；无写权角色读 `GET /ai/proposals` 时在内存投影过期态，不落库 `UPDATE proposal`） |
| AI 唤醒发件箱表（无 `ward_id` 列） | `ai_event` | `tenant_id = app_current_tenant() AND EXISTS (SELECT 1 FROM ai_session s WHERE s.id = ai_event.ai_session_id AND s.tenant_id = ai_event.tenant_id AND s.ward_id = ANY(app_read_ward_ids()))` | `tenant_id = app_current_tenant() AND EXISTS (SELECT 1 FROM ai_session s WHERE s.id = ai_event.ai_session_id AND s.tenant_id = ai_event.tenant_id AND s.ward_id = ANY(app_write_ward_ids()))`（worker/投递使用单病区 `tx_for_worker(tenant_id, ward_id)`） |
| 孕哺隐私表 | `staff_pregnancy_lactation` | `tenant_id = app_current_tenant() AND ((app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id()) OR (app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept') AND ward_id = ANY(app_read_ward_ids())))`（任意角色本人可经 `/me/restrictions` 查本人限制，不写死 `role='nurse'`；路径带 `ward_id` 的接口另经 `ReadScope` 校验） | `tenant_id = app_current_tenant() AND app_actor_role() = 'head_nurse' AND ward_id = ANY(app_write_ward_ids())` |
| 审计与幂等表 | `audit_event`, `idempotency_record` | `audit_event`：`tenant_id = app_current_tenant()` 且（`ward_id = ANY(app_read_ward_ids())` 或 `ward_id IS NULL AND app_actor_role() = 'nursing_dept'`）；`idempotency_record`：`tenant_id = app_current_tenant() AND user_id = app_actor_user_id()` | `audit_event` `INSERT` 同左（append-only，无 `UPDATE`/`DELETE`）；`idempotency_record` 同左 |

> **Fail-Closed 铁律**：当 `app.tenant_id` 或 `app.read_ward_ids` 未设置或为空时，上述全部业务表 `SELECT` 返回 **0 行**，`INSERT/UPDATE/DELETE` 全部被 `WITH CHECK` 拒绝（`InsufficientPrivilege`）。

---

## 4. 角色、授权范围与 S26 `service_scope` 鉴权合同

### 4.1 角色权限矩阵（1A 基线——`WriteScope`、RLS 与 `service_scope` 完全统一）

> **统一写权展开法则**：凡某账号持有有效 `user_org_scope(..., access_mode='write')` 时，服务端同时向下展开其下属组织进 `write_campus_ids` / `write_department_ids` / `write_ward_ids`（例如授予 `(department, DEPT_ICU, 'write')` 即同时获 `DEPT_ICU` 归属写权与下属 `A1`/`A2` 病区写权；授予 `(campus, CAMPUS_A, 'write')` 即同时获 `CAMPUS_A` 归属写权与下属大科/病区写权），确保 `WriteScope`、病区写 RLS 与 S26 `service_scope` 校验严格自洽；反之，仅持 `access_mode='read'` 时 `write_*` 全为空，任何写入口一律返回 `403 ROLE_FORBIDDEN`。

| 角色 | 默认/配置范围 | 同大科其他病区读 | 异大科 / 异院区 / 异租户 | 病区排班与人员写 | S26 `service_scope` 写归属 | 孕哺限制读 | 孕哺登记/终止 | 私密规则理由读 | 排班专员选取与授权 |
|---|---|---|---|---|---|---|---|---|---|
| `nursing_dept`（护理部） | 默认全租户只读 + 组织/专员管理；排班写权按显式 `user_org_scope(..., 'write')` 授予（是否默认拥有全院病区写权见 §7 `OQ-2`） | ✅（全院可读） | 异租户 ❌ 403；本租户全院 ✅ | 默认 ❌ 403 `ROLE_FORBIDDEN`；显式获授 `write` 范围时 ✅ | 仅限显式获授 `write` 范围（如 `campus`/`department`/`ward`） | ✅ 全院 | ❌ 只读（是否代登记见 §7） | ✅ | ✅ **唯一可操作角色** |
| `dept_head_nurse`（科护士长） | 默认 `user_org_scope(department, D, 'read')` | ✅ **同大科全部病区可读** | ❌ 403 `WARD_FORBIDDEN` | 默认 ❌ 403 `ROLE_FORBIDDEN`（显式获授 `department`/`ward` `write` 时 ✅，见 §7 `OQ-1`） | 默认 ❌；显式获授 `department` `write` 时可写本大科 `department` 与下属 `ward` | ✅ **本大科全部病区** | ❌ 只读（是否代登记见 §7） | ✅ 本大科 | ❌ 403 |
| `head_nurse`（病区护士长） | 仅本病区（`user_ward` → 本病区 `write`） | ❌ 403 `WARD_FORBIDDEN` | ❌ 403 `WARD_FORBIDDEN` | ✅ 仅本病区 | **仅本病区 `ward`**（提 `department`/`campus`/兄弟病区一律 `403 FORBIDDEN_SERVICE_SCOPE`，保持 S26 红线） | ✅ 仅本病区 | ✅ **仅本病区** | ✅ 仅本病区 | ❌ 403 |
| `scheduler_specialist`（排班专员） | **严格仅来自**护理部授予的有效 `user_org_scope`（绝不合并 `user_ward`） | 仅获授范围 ✅；未授 ❌ 403 | ❌ 403 `WARD_FORBIDDEN` | 仅获授 `write` 范围 ✅；只读范围 ❌ 403 | 仅获授 `write` 范围对应的 `ward`/`department`/`campus` | **仅本人 ✅（经 `/me/restrictions`）；他人 ❌ 403** | ❌ 403 | ❌ 脱敏投影 | ❌ 403 |
| `nurse`（护士） | 仅本病区（`user_ward` → 本病区 `read`）+ 本人 `staff_id` | ❌ 403 `WARD_FORBIDDEN` | ❌ 403 `WARD_FORBIDDEN` | ❌ 403 `ROLE_FORBIDDEN` | ❌ 403 | **仅本人 ✅；他人 ❌ 403** | ❌ 403 | ❌ 脱敏投影 | ❌ 403 |

### 4.2 服务端 `Principal` 解析流程（单一真相）

1. `authenticate()`（HTTP Bearer token）与 `ai/gateway.py::session_scope()`（DSH 会话回调）均调用同一函数 `auth.py::load_principal(conn, user_id)`；
2. 服务端根据 `app_user.id` 读取 `tenant_id`、`role`、`display_name`、`staff_id`、`active`（非 active 一律 `401 UNAUTHENTICATED`）；
3. 通过只读 `SECURITY DEFINER` 函数 `resolve_user_org_scopes(p_user_id)` 在数据库内按 `tenant_id` 展开权限：
   - `nursing_dept`：租户内全部 `campus`/`department`/`ward` 入 `read_*`；若存在有效 `user_org_scope(..., 'write')` 则按节点向下展开入 `write_*`；
   - `dept_head_nurse`：按有效 `user_org_scope` 展开 `read_*` 与（若有 `write`）`write_*`；
   - `head_nurse`：`user_ward` 展开为本病区 `read_ward_ids` + `write_ward_ids`；若另获护理部授予的 `user_org_scope` 则叠加；绝不隐式上推至上级 `department`/`campus`；
   - `scheduler_specialist`：**仅展开**有效 `user_org_scope`（`revoked_at IS NULL`）入 `read_*` / `write_*` 与 `cross_ward_copy_ward_ids`，**绝不合并 `user_ward`**；
   - `nurse`：仅将 `user_ward` 写入 `read_ward_ids`，所有 `write_*` 恒为空；
4. 请求体/查询参数中若夹带 `tenant_id`/`user_id`/`role` 等身份字段继续由 Pydantic `extra="forbid"` 返回 `422 VALIDATION_FAILED`。

### 4.3 接通 S26 `service_scope` 真实鉴权

在 `domain/rosters.py::resolve_assignments`（同时被 `POST /wards/{ward_id}/periods/{period_id}/rosters` 与 `POST .../rosters/validate` 调用）：

1. **默认归属**：客户端省略 `service_scope` 时，默认解析为 `{"level": "ward", "id": str(ward_id)}`（调用方须拥有该病区写权）。
2. **显式归属校验顺序**：
   - **Step 1（格式）**：`service_scope.id` 须为合法 UUID 字符串，否则返回 `422 ASSIGNMENT_INVALID`；
   - **Step 2（鉴权与组织树拓扑——防枚举统一 403）**：服务端反查当前路径 `ward_id` 的组织归属 `(ward_id, ward.department_id, ward_campus_ids)`，核验目标 `(level, scope_uuid)`：
     - `level == "ward"`：目标 `scope_uuid` 须在 `principal.write_ward_ids` 中，且（等于 `ward_id` 或与 `ward_id` 同大科）；
     - `level == "department"`：目标 `scope_uuid` 须等于当前病区的 `department_id` 且在 `principal.write_department_ids` 中；
     - `level == "campus"`：目标 `scope_uuid` 须属于当前病区的院区集合（`department.campus_id` ∪ `ward_site`）且在 `principal.write_campus_ids` 中；
     - 任一不满足（含跨租户、异大科、异院区、不存在 UUID、仅有读权无写权）统一返回 **`403 FORBIDDEN_SERVICE_SCOPE`**，不泄露目标是否存在、不新增班表版本；
   - **Step 3（`slot` 与 `level` 合法搭配）**：
     - `primary` → 仅 `ward`；
     - `standby` → 仅 `ward`；
     - `oncall_tier2` → `department`（PRD §17.3 大科二值）或 `ward`（兼容 S26 单病区草稿）；
     - `oncall_tier3` → `campus`（PRD §17.3 院区三值）或 `ward`（仅无大科/院区绑定时的兼容回落）；
     - 不合法搭配（如 `primary` 指定 `department`，或 `oncall_tier3` 指定 `department`）返回 `422 ASSIGNMENT_INVALID`；
   - **Step 4（保真写回）**：输出 `service_scope = {"level": level, "id": str(scope_uuid)}`，彻底修复原 `domain/rosters.py:227` 静默覆写为 `ward_scope` 的缺陷。
3. **`assignment_id` 与发布守卫一致性**：同一 `(staff, date, slot, shift_code)` 仅修改 `service_scope` 时复用原 `assignment_id`，且 `domain/publishing.py::_assignment_signature` 仍将 `service_scope` 纳入签名，发布守卫可准确检测归属变更。
4. **并发与多区求解边界（呼应开发计划技术评审决定第 4 条）**：本切片固化组织树外键与写权边界；2C/3A 联合求解将在重叠 `(ward_id, week_start)` 上共用事务性占用，并按相同 `Principal` 组织范围核验提交与发布权限。

---

## 5. 人员管理、排班专员与孕哺隐私合同

### 5.1 组织与排班专员接口

| 方法与路径 | 授权角色 | 行为与合同 |
|---|---|---|
| `GET /api/v1/me` | 任意已登录用户 | 保留既有 `user`/`role`/`wards`（`wards[]` 增补可空 `department_id`/`department_code`/`department_name`/`campus_id`），新增 `staff_id` 与 `scopes` 摘要 |
| `GET /api/v1/me/restrictions` | 任意已登录用户（重点为 `nurse`） | 不接受任何组织/人员入参；服务端按 `principal.staff_id` 返回本人孕哺限制列表（含实时 `effective_state` 与 `restrictions`）；未绑定 `staff_id` 返回 `{"bound": false, "pregnancy_lactation": []}` |
| `GET /api/v1/org/tree` | 任意已登录用户 | 仅返回调用方可读子树（`campuses[] -> departments[] -> wards[]`），异大科/异院区/异租户不可见 |
| `GET /api/v1/admin/specialist-candidates` | 仅 `nursing_dept` | 支持 `job_title`（精确或子串）、`employee_no`、`campus_id`、`department_id`、`ward_id` 筛选本租户候选人员；返回 `user_id, staff_id, employee_no, name, job_title, ward_id, department_id, current_scopes`（**绝不含孕哺、手机号等隐私字段**） |
| `GET /api/v1/admin/specialist-grants` | 仅 `nursing_dept` | 列出本租户排班专员有效授权记录 |
| `POST /api/v1/admin/specialist-grants` | 仅 `nursing_dept`（须 `Idempotency-Key`） | 授予目标用户（同租户 active、非 `nursing_dept`）一组 `scopes[{scope_level, scope_id, access_mode, allow_cross_ward_copy}]`；若目标原为 `nurse`，通过受控 `SECURITY DEFINER` 函数 `promote_specialist_role(target_user_id)` 将其 `role` 升为 `scheduler_specialist`（保留原 `staff_id` 与 `user_ward` 以便撤销时还原，但专员期间仅按有效 `user_org_scope` 展开范围）；目标为 `head_nurse` 时保留主角色并叠加授权范围；跨租户/不存在 `scope_id` 返回 `403 ORG_SCOPE_FORBIDDEN`；写审计 `specialist.grant` |
| `POST /api/v1/admin/specialist-grants/{grant_id}/revoke` | 仅 `nursing_dept`（须 `Idempotency-Key`） | 软撤销授权（`revoked_at = now()`），立即可见失效；若被撤用户为 `scheduler_specialist` 且已无任何剩余有效 `user_org_scope`，同事务调用受控 `SECURITY DEFINER` 函数 `demote_specialist_if_no_grants(target_user_id)`：若存在原 `user_ward`（由 `nurse` 晋升而来）则自动降回 `'nurse'`（恢复普通护士最小只读视图，彻底收回专员视角）；若无原 `user_ward` 则全部范围置空（访问任意病区返回 `403`）；写审计 `specialist.revoke` |

### 5.2 人员单条编辑与扩展字段

- `POST /api/v1/wards/{ward_id}/staff` & `PATCH /api/v1/wards/{ward_id}/staff/{staff_id}`：
  - 新增**可选**字段（保留 `extra="forbid"`）：
    - `phone: str | None`（选填；去首尾空白后空串视作 `None`；非空匹配 `^1[3-9]\d{9}$`，非法返 `422 VALIDATION_FAILED`；`PATCH` 传 `null` 可清空；**审计详情 `audit_event.detail` 仅记字段名 `"phone"`，严禁落手机号明文**）；
    - `job_title: str | None`（选填，最大 32 字符，`PATCH` 传 `null` 可清空）；
    - `mentor_qualified: bool`（创建默认 `false`；`PATCH` 可改 `true`/`false`，不可传 `null`）。
  - 维持 `expected_version` 乐观锁（冲突 `409 VERSION_CONFLICT`）、`Idempotency-Key` 幂等重放、`config_version` 递增与规则有效性复检。
  - `engine_staff`（求解快照）与 AI `staff_lookup` 工具**严禁**纳入 `phone` 或孕哺状态（遵守原则 4.3 与 `test_ai.py:329` 精确键集合约束）。

### 5.3 孕哺限制生命周期接口

- `POST /api/v1/wards/{ward_id}/staff/{staff_id}/pregnancy-lactation`（须 `Idempotency-Key`）：
  - **仅本病区 `head_nurse`** 可调用（其余角色 `403 ROLE_FORBIDDEN` 或 `403 WARD_FORBIDDEN`）；
  - 入参 `{status_type: "pregnancy" | "lactation", start_date: date, end_date: date}`（`extra="forbid"`，不收集医疗诊断与病历文本）；
  - 校验 `end_date >= start_date`（否则 `422 VALIDATION_FAILED`）；在病区配置锁内校验同人不存在日期区间重叠的未终止记录（否则 `409 PREGNANCY_LACTATION_OVERLAP`）；
  - 返回 `201`，含 `id, staff_id, status_type, start_date, end_date, effective_state, active, restrictions, version, created_at`。
- `POST /api/v1/wards/{ward_id}/staff/{staff_id}/pregnancy-lactation/{record_id}/terminate`（须 `Idempotency-Key`）：
  - **仅本病区 `head_nurse`** 可调用；入参 `{expected_version: int, note?: str (<=200)}`；
  - `expected_version` 不匹配返 `409 VERSION_CONFLICT`；已终止返 `409 ALREADY_TERMINATED`；成功后 `terminated_at = now()` 立即失效（`effective_state = "terminated", active = false`）。
- `GET /api/v1/wards/{ward_id}/staff/{staff_id}/pregnancy-lactation`：
  - **允许**：本病区 `head_nurse`、本大科 `dept_head_nurse`、`nursing_dept`、以及任意角色**本人**（`principal.staff_id == staff_id`，且具备该 `ward_id` 读权；跨区专员查本人可经无需 `ward_id` 的 `GET /api/v1/me/restrictions`）；
  - **拒绝**：`nurse` 查他人、`scheduler_specialist` 查他人、异病区 `head_nurse`、异大科 `dept_head_nurse`、异租户用户，统一 `403 PREGNANCY_PRIVACY_FORBIDDEN`（或跨区 `403 WARD_FORBIDDEN`）；
  - 按病区时区当前日期 `ward_today` 实时判定：`ward_today <= end_date` 且未终止且 `ward_today >= start_date` 为 `active = true`；`ward_today > end_date` 自动判定为 `effective_state = "expired", active = false`。

### 5.4 护士公开视图脱敏与管理接口收口表（覆盖审计 #3 第 2 节与评审 #5 全部侧信道）

| 接口 | `nurse` 角色行为（服务端强制执行） | `scheduler_specialist` 行为 | `head_nurse` / `dept_head_nurse` / `nursing_dept` |
|---|---|---|---|
| `GET /wards/{w}/staff` & `/staff/{s}` | `200`；**对他人仅返回 `{id, code, name, archived}`**，强制剥离 `labels`（能级）、`phone`、`job_title`、`employee_no`、`target_minutes`、`long_absences`、`pools`、`sites`、`employment_start/end`、`mentor_qualified`、`pregnancy_lactation`；**对本人**额外附带本人 `phone` 与本人 `pregnancy_lactation` 摘要 | `200`；返回排班必需字段（含 `mentor_qualified`/`labels`），**剥离他人 `phone` 与 `pregnancy_lactation`**（本人可经 `/me/restrictions` 查自己） | `200`；完整档案 + 有孕哺读权时附当前孕哺摘要 |
| `GET /wards/{w}/periods/{p}/rosters/{v}` | 仅允许读已发布版本（草稿返 `403 ROSTER_NOT_PUBLISHED`）；返回姓名/代号、日期、班次、`scheduled_minutes`（由时段计算的排班时长），**强制剥离 `paid_minutes`（计薪）、`note`、`locks`** | 获授范围 `200` 完整班表 | 获授范围 `200` 完整班表 |
| `GET /wards/{w}/periods/{p}/rosters` | `200`；仅列已发布版本摘要，剥离草稿与 `note` | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/periods/{p}/rosters/{a}/diff/{b}` | **`403 ROLE_FORBIDDEN`**（防止通过 `diff(published, draft)` 侧信道还原未发布草稿） | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/periods/{p}/rosters/{v}/export.xlsx` | 仅允许导出已发布版本（草稿返 `403 ROSTER_NOT_PUBLISHED`），记审计 | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/periods/{p}/publications` | `200`；剥离内部备注 `note`（置 `null`） | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/periods/{p}/solve-jobs`、`GET /wards/{w}/solve-jobs/{id}`、`GET /wards/{w}/solve-jobs/{id}/input` | **`403 ROLE_FORBIDDEN`**（堵死全员能级/孕哺/请假、未发布 repair diff 及诊断侧信道） | 获授范围 `200`（输入快照仅含代号） | 获授范围 `200` |
| `GET /wards/{w}/periods/{p}/rosters/{v}/quality` | **`403 ROLE_FORBIDDEN`**（含全员计薪/目标偏差/个人规则） | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/periods/{p}/rosters/{v}/explain` | 仅允许查**本人**（`staff == 本人 code`）已发布班表格子，查他人或草稿返 `403 ROLE_FORBIDDEN` | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/periods/{p}/requests` | `200`；**仅返回本人记录**（`staff_id == principal.staff_id`，未绑定返 `[]`） | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/rule-set` / `versions` / `attention` / `rule-notes` | `200`；全部走 `rule_for_person(..., can_view_private=False)` 脱敏（修复 `attention`/`rule-notes` 未脱敏缺口） | `200`；同样走 `can_view_private=False` 脱敏 | `200`；`can_view_private=True` |
| `GET /wards/{w}/ai/proposals` | `200`（兼容 S19 隐私边界回归）；走脱敏投影，且**无写权角色不落库执行 `_expire()`**，按 `expires_at <= now()` 在内存实时投影为 `expired` | `200`；脱敏投影（无写权时不落库 `_expire()`） | `200`；有写权执行 `_expire()`，无写权实时投影 |
| `GET /wards/{w}/periods/{p}/cover-candidates` & `swap-candidates` | **`403 ROLE_FORBIDDEN`**（4B 再按本人安全投影开放） | 获授范围 `200` | 获授范围 `200` |
| `GET /wards/{w}/audit-events`、`GET /patterns`、`POST /rosters/validate`、`POST /staff-import/preview`、`POST /history-import/preview` | **`403 ROLE_FORBIDDEN`** | 获授写范围可用 `validate`/导入预览（`audit-events` 仅管理者可见） | 获授范围 `200` |
| `GET /wards/{w}/statistics` & `statistics.xlsx` | **`200`（兼容 S21G AC-G2 审计回归）**；服务端过滤仅含已发布周期，剥离 `paid_minutes` 改出按时段计算的 `scheduled_minutes`（Excel 对应排班工时），**不含能级、夜班费、薪酬、目标偏差或孕哺信息** | 获授范围 `200` | 获授范围 `200` |

---

## 6. 合成验收主用例与验收标准（AC）

### 6.1 合成拓扑主夹具（“两院区、同大科两病区、异大科一病区” + 异租户对照）

全量使用合成标识与虚拟号段（如 `1380000xxxx`），严禁任何真实个人信息：

- **租户 A（`合成医院甲`）**：
  - **院区 1（`CAMPUS_A` 本部院区）**：
    - **大科 1（`DEPT_ICU` 重症医学大科）** → **病区 A1（`WARD_ICU1`）**、**病区 A2（`WARD_ICU2`）**；
    - **大科 2（`DEPT_SURG` 外科大科）** → **病区 B1（`WARD_SURG1`）**；
  - **院区 2（`CAMPUS_B` 东院区）**：
    - **大科 3（`DEPT_EAST` 东院综合大科）** → **病区 C1（`WARD_EAST1`）**；
- **租户 B（`合成医院乙`）**：**院区 X（`CAMPUS_X`）** → **大科 X（`DEPT_X`）** → **病区 X1（`WARD_X1`）**。

### 6.2 验收标准与必备可观察失败用例

- **AC-01（组织树迁移 `0013` 与 S23 预检/演练推进）**：
  - 全新空库可从 `0001` 升至 `0013`；`0007 -> 0013` 升级保留所有旧业务行不变；
  - `upgrade_preflight.py` 与 `upgrade_rehearsal.py` 的 `HEAD_REVISION` 推进至 `0013`：`before-resume` 阻断 `0012`（`PREFLIGHT_SCHEMA_UPGRADE_REQUIRED`）；
  - **必备失败用例（有状态降级拒绝 + 干净库可回溯）**：存在任意 1A 业务数据（`department` / `user_org_scope` / `staff_pregnancy_lactation` / 新角色等）时执行 `0013 -> 0012` 降级必须原子失败且数据不丢；而 `0007 -> 0013` 干净维护库可顺利经 `0013 -> 0012` 继续完成旧版降级演练。
- **AC-02（真库 PostgreSQL RLS 跨租户与同租户组织范围隔离 — P1 必备红灯）**：
  - 以 `nsched_app` 角色直连隔离临时 PostgreSQL（不经 FastAPI）验证：
    1. **Fail-Closed**：未设置 `app.tenant_id` 或未设置 `app.read_ward_ids` 时，`SELECT` `ward`/`department`/`staff`/`ai_event`/`staff_pregnancy_lactation` 均返回 `0` 行；
    2. **同大科读取 & 异范围不可见**：注入租户 A 与 `read_ward_ids={A1, A2}` 时，直查 `ward`/`staff`/`ai_event` 仅见 `A1`/`A2`，**不可见同租户异大科 `B1`、异院区 `C1` 与异租户 `X1`**；
    3. **越权写入阻断**：`write_ward_ids={A1}` 时，向 `A2`/`B1`/`C1`/`X1` 执行 `INSERT`/`UPDATE` `staff` 被 PostgreSQL RLS `WITH CHECK` 抛 `InsufficientPrivilege` 阻断；
    4. **孕哺 RLS（含本人为排班专员场景）与授权表防自提权**：`nurse`（`actor_staff_id=S002`）与 `scheduler_specialist`（`actor_staff_id=S002`）直查 `staff_pregnancy_lactation` 均看不到同病区 `S001` 行；而 `actor_staff_id=S001`（不论 `nurse` 或 `scheduler_specialist`）直查可见本人行；非 `nursing_dept` 直连 `INSERT/UPDATE user_org_scope` 被 RLS `WITH CHECK` 抛 `InsufficientPrivilege` 阻断。
- **AC-03（公开 API 多级组织读取与越权写入阻断 — 主拓扑用例）**：
  - 默认只读 `dept_head_nurse`（仅持 `user_org_scope(department, DEPT_ICU, 'read')`）可 `GET` 同大科 `A1`、`A2` 病区详情、人员、班表及 `/org/tree` 对应子树；`GET` 异大科 `B1`、异院区 `C1`、异租户 `X1` 与随机不存在 UUID 均统一返回 `403 WARD_FORBIDDEN`（不泄露存在性）；
  - **必备失败用例（越权写入）**：默认只读 `dept_head_nurse` 与默认未获病区写权的 `nursing_dept_a` 尝试 `POST/PATCH` 病区 `A1` 人员或保存班表返回 `403 ROLE_FORBIDDEN`；`head_nurse`（`A1`）读/写 `A2`/`B1`/`C1` 返回 `403 WARD_FORBIDDEN`；`nursing_dept_a` 访问异租户 `X1` 返回 `403 WARD_FORBIDDEN`。
- **AC-04（接通 S26 `service_scope` 真实多级鉴权 — P1 必备红灯）**：
  - 显式获授 `user_org_scope(department, DEPT_ICU, 'write')` 的 `scheduler_specialist`（以及同样获显式 `write` 范围的管理者）在 `A1` 周期提交 `oncall_tier2`（`service_scope={"level":"department","id":DEPT_ICU}`）成功保存且回读原样保留 `department` 归属（不再被静默覆写为 `ward`）；
  - 显式获授 `user_org_scope(campus, CAMPUS_A, 'write')` 的 `scheduler_specialist`（或获显式 `CAMPUS_A` 写权的 `nursing_dept_a`）在 `A1` 周期提交 `oncall_tier3`（`service_scope={"level":"campus","id":CAMPUS_A}`）成功保存并原样回读；
  - **必备失败用例**：① `head_nurse`（`A1`）提交 `department`/`campus`/`A2` 仍返回 `403 FORBIDDEN_SERVICE_SCOPE`（保持 S26 红线）；② 获 `DEPT_ICU` 写权的专员在 `A1` 提交 `DEPT_SURG`（异大科）、`CAMPUS_B`（异院区）、`DEPT_X`（异租户）或仅具读权的 `CAMPUS_A` 均返回 `403 FORBIDDEN_SERVICE_SCOPE` 且不新增班表版本；③ `primary` 指定 `department` 返回 `422 ASSIGNMENT_INVALID`；④ `POST .../rosters/validate` 对上述越权归属同样返回 `403 FORBIDDEN_SERVICE_SCOPE`，`nurse` 调用 `validate` 返回 `403 ROLE_FORBIDDEN`。
- **AC-05（排班专员按职称/工号选取、授权与即时撤销无残余权限）**：
  - 护理部调用 `GET /admin/specialist-candidates?job_title=主管护师&employee_no=E0102` 精准筛出目标人员（不含孕哺与手机号）；
  - 授予一名同病区 `nurse`（原绑 `user_ward=A1`）`DEPT_ICU` 写权（`allow_cross_ward_copy=false`）后，其升为 `scheduler_specialist`，可读写 `A1`/`A2` 排班但访问 `B1` 返回 `403`；护理部撤销其最后一条有效授权后，服务端自动将其降回 `nurse`，**再次访问 `A2` 立即返回 `403`，访问 `A1` `/staff` 立即恢复普通护士脱敏视图（不再能看能级、草稿或 `solve-jobs/input`），杜绝残余专员权限**；独立专员（无 `user_ward`）撤销后访问 `A1`/`A2` 均返回 `403`；
  - **必备失败用例**：非护理部（`head_nurse`/`dept_head_nurse`/`nurse`/`scheduler_specialist`）调用候选查询、授权或撤销接口返回 `403 ROLE_FORBIDDEN`；护理部传入异租户 `scope_id` 返回 `403 ORG_SCOPE_FORBIDDEN`；尝试对 `nursing_dept` 授权返回 `422 INVALID_GRANT_TARGET`。
- **AC-06（人员单条编辑、手机号、职称与带教资格）**：
  - 通过 `PATCH /wards/{w}/staff/{id}` 单条编辑 `phone`、`job_title`、`mentor_qualified`，正确校验 CAS `expected_version`（冲突 `409`）、幂等键重放、手机号格式（非法返 `422`）及清空可空字段；
  - **必备失败用例（隐私与审计）**：`audit_event.detail` 仅记录变更字段名不含手机号明文；`engine_staff` 与 AI `staff_lookup` 不包含 `phone` 与孕哺信息。
- **AC-07（孕哺限制登记、自动到期失效与人工提前终止）**：
  - 本病区 `head_nurse` 登记孕哺记录（`pregnancy`/`lactation`），返回限制语义；
  - 边界日验证：`end_date == ward_today` 时 `active=true, effective_state="active"`；`end_date < ward_today`（如昨日截止）时**自动到期失效**（`active=false, effective_state="expired"`）；
  - 人工提前终止（带 `expected_version`）后立即返回 `active=false, effective_state="terminated"`；
  - **必备失败用例**：重叠区间登记返回 `409 PREGNANCY_LACTATION_OVERLAP`；过期版本终止返回 `409 VERSION_CONFLICT`；重复终止返回 `409 ALREADY_TERMINATED`；非本病区 `head_nurse`（含 `dept_head_nurse`/`nursing_dept`/`scheduler_specialist`/`nurse`/异病区护士长）登记或终止返回 `403`。
- **AC-08（孕哺隐私与护士公开视图全量敏感字段剥离 — P1 必备红灯）**：
  - **孕哺可见性矩阵**：对病区 `A1` 的孕哺人员 `S001`，本病区 `head_icu1`、本大科 `dept_head_icu`、`nursing_dept_a` 及本人（无论 `nurse` 或获授 `scheduler_specialist`，经 `/me/restrictions` 均可见自己）返回 `200`；同病区他人 `nurse_icu1_peer`、获 `DEPT_ICU` 写权的其他 `scheduler_specialist`、异病区 `head_icu2`、异大科 `dept_head`、异租户用户均返回 `403`；
  - **护士敏感字段剥离**：`nurse_icu1_peer` 调用 `GET /wards/A1/staff`、`GET /wards/A1/staff/{S001}` 返回 `200`，响应 JSON **不含** `labels`（能级）、`phone`、`job_title`、`target_minutes`、`long_absences`、`pregnancy_lactation`、夜班费/薪酬字段；调用 `GET /wards/A1/periods/{p}/rosters/{published}` 返回 `200` 且剥离 `paid_minutes`/`note`/`locks`、返回 `scheduled_minutes`；调用 `GET /periods/{p}/publications` 剥离 `note`；调用 `GET /statistics` 剥离 `paid_minutes` 改出 `scheduled_minutes`；
  - **必备失败用例（全侧信道堵死）**：`nurse_icu1_peer` 访问未发布班表草稿返 `403 ROSTER_NOT_PUBLISHED`；访问 `rosters/{a}/diff/{b}`、`solve-jobs`、`solve-jobs/{id}`、`solve-jobs/{id}/input`、`/quality`、他人 `/explain`、`/cover-candidates`、`/swap-candidates`、`/audit-events`、`/patterns`、`POST /rosters/validate`、导入预览均返 `403 ROLE_FORBIDDEN`；`GET /requests` 仅返回本人记录；`GET /rule-set/attention` 与 `/rule-notes` 走脱敏投影绝不泄露私密规则原话/敏感理由；`GET /ai/proposals` 读投影正常返回 `200`（不触发写 RLS 报错）且不泄露私密文本；`GET /statistics.xlsx` 保持 `200` 且记审计但不含敏感字段。
- **AC-09（`Principal` 统一入口与既有全量回归兼容）**：
  - `ai/gateway.py` 复用 `auth.py::load_principal`，`cli.py` 与 `ai/tools.py` 同步支持五角色；
  - 既有 `test_database.py`、`test_auth_errors.py`、`test_staff_and_writes.py`、`test_import_templates.py`、`test_ai.py`、`test_export_audit.py`、`test_privacy_boundaries.py`、`test_multi_assignment_roundtrip.py`、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py` 全部通过无退化。

---

## 7. 未定授权与待验边界（PRD §17.9）

以下事项属院方尚未冻结的口径，1A 以最小权限原则落地可配置基线，明确标注待验，待院方确认后再在对应切片调整策略：

| 编号 | 待验事项（PRD §17.9） | 1A 暂定基线 | 后续承接切片 |
|---|---|---|---|
| OQ-1 | 科护士长是否可直接编辑下属病区班表草稿、是否可代登记孕哺状态 | 默认持 `user_org_scope(department, D, 'read')` 对同大科下属病区只读，仅本病区护士长可登记/终止孕哺；若院方放开，可通过 `user_org_scope(..., 'write')` 授予写权或调整角色矩阵，无需改表 | 1A 后续确认 / 2C |
| OQ-2 | 护理部是否默认可直接编辑单病区班表草稿、是否可代登记孕哺 | 默认全院只读监督 + 组织/专员授权管理；排班写权按显式 `user_org_scope(..., 'write')` 授予（避免与只读监督默认冲突），孕哺默认只读 | 1A 后续确认 / 2C / 4A |
| OQ-3 | 首次发布是否须上级审批、批准后是否另行发布、审批冲突退回节点、看板“完成”口径 | 1A 不改发布状态机，沿用 S10/S26 现有发布入口 | 2C / 4A |
| OQ-4 | 硬规则开关（孕哺禁排、独立值班资质、大科均衡）的操作角色与适用范围 | 1A 仅提供组织树与角色底座，不实现规则开关配置 | 2A / 2B |
| OQ-5 | 排班专员跨病区复制的具体业务流程与冲突策略 | 1A 落库 `user_org_scope.allow_cross_ward_copy`（默认 `false`）及护理部开关接口 | 4A |
| OQ-6 | 护士端是否允许查看全科汇总统计（`statistics` / `statistics.xlsx`）或仅允许看本人汇总 | 1A 保持 S21G AC-G2 兼容（脱敏后 200 并记审计），剥离能级/薪酬/孕哺/未发布草稿 | 4B / 4E |

---

## 8. 错误码合同

| 场景 | HTTP 状态 | 错误码 | 数据保证 |
|---|---|---|---|
| 跨租户、异大科、异院区或不存在的 `ward_id` | `403 Forbidden` | `WARD_FORBIDDEN` | 不泄露存在性，不写入 |
| 当前角色无该操作权限（或 `nurse` 访问管理/侧信道接口） | `403 Forbidden` | `ROLE_FORBIDDEN` | 不写入，不返回敏感数据 |
| 排班 `assignments[].service_scope` 越权、无写权、拓扑不符或跨租户 | `403 Forbidden` | `FORBIDDEN_SERVICE_SCOPE` | 不新增班表版本，不泄露 ID 存在性 |
| 排班专员授权时 `scope_id` 越权/跨租户/不存在 | `403 Forbidden` | `ORG_SCOPE_FORBIDDEN` | 不写入授权记录 |
| 无权查看/操作他人孕哺限制（含专员与同科他人护士） | `403 Forbidden` | `PREGNANCY_PRIVACY_FORBIDDEN` | 不返回任何孕哺字段 |
| `nurse` 读取或导出未发布班表草稿 | `403 Forbidden` | `ROSTER_NOT_PUBLISHED` | 不返回草稿内容 |
| 孕哺登记与未终止记录日期重叠 | `409 Conflict` | `PREGNANCY_LACTATION_OVERLAP` | 不写入 |
| 孕哺记录已终止后再次终止（非幂等重放） | `409 Conflict` | `ALREADY_TERMINATED` | 状态不变 |
| 人员单条编辑或孕哺终止 `expected_version` 冲突 | `409 Conflict` | `VERSION_CONFLICT` | 带 `current_version`，不覆写 |
| 手机号格式非法、`end_date < start_date`、请求体含身份字段 | `422 Unprocessable Entity` | `VALIDATION_FAILED` | 返回字段路径 `errors[]` |
| `slot` 与 `service_scope.level` 不搭配或非 UUID | `422 Unprocessable Entity` | `ASSIGNMENT_INVALID` | 返回字段路径，不写入 |
| 对 `nursing_dept` 账号调用排班专员授权 | `422 Unprocessable Entity` | `INVALID_GRANT_TARGET` | 不改目标角色 |
