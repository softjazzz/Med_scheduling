# S32（3A）大科跨病区联合求解与三段式可控智能排班抽屉 — 技术方案

本文只写 S32 切片增量，全局架构见 [系统设计](../../design/) 与 [S32 规格](spec.md)。

## 1. 引擎增量（多病区表达、编译、独立校验与 `dept_balance` 分层）

### 1.1 问题模型与向后兼容指纹
- `engine/src/nsched_engine/problem/models.py`：
  - `Priority = Literal["hard", "dept_balance", "high", "normal", "low"]`；
  - 新增 `WardConfig(EngineModel)`：`id: Ident`、`display_name: str = Field(min_length=1, max_length=64)`；
  - `Staff` 新增可选字段：`home_ward_id: Ident | None = None`、`support_ward_ids: StrSet = frozenset()`；
  - `Fixed` 新增可选字段：`ward_id: Ident | None = None`；
  - `ScheduleProblem` 新增可选字段：`wards: tuple[WardConfig, ...] = ()`。
- `engine/src/nsched_engine/templates/params.py`：
  - `SUPPORTED_PRIORITIES` 加入 `"dept_balance"`；
  - `CoverageParams`（T02）新增可选字段 `ward_id: Ident | None = None`；
  - 新增 `DepartmentBalanceParams(EngineModel)`（模板 `T14`，加入 `SOFT_ONLY_TEMPLATES` 与 `PARAM_ADAPTERS["T14"]`）：
    - `template: Literal["T14"] = "T14"`
    - `ward_ids: tuple[Ident, ...] = ()`（若为空则取 `problem.wards` 全部病区，校验至少 2 个）
    - `shifts: ShiftSelector = ShiftSelector(states=frozenset({"work"}))`（仅匹配主班工作班次 `slot == "primary" and state == "work"`）
    - `dates: DateSelector = DateSelector()`
    - `ward_targets: dict[Ident, int] = Field(default_factory=dict)`（可选逐病区每日基准需求 $R_{w,d}$；未传时按 §1.2 精确聚合谓词计算）
    - `max_spread: int = Field(default=0, ge=0, le=500)`
- `engine/src/nsched_engine/problem/validate.py`：
  - 多病区语义校验：
    - `wards` 内 `id` 不可重复；
    - 当 `wards` 非空时，每个 `staff.home_ward_id` 必填且属于 `ward_ids`，每个 `support_ward_ids` 属于 `ward_ids`；
    - `T02.ward_id` 仅在 `wards` 非空且存在于 `ward_ids` 时合法；
    - `Fixed.ward_id` 仅在 `wards` 非空、存在于 `ward_ids`、对应班次 `state == "work"`（拒绝非 `work` 班次指定 `Fixed.ward_id`）且 `Fixed.ward_id in ({staff.home_ward_id} | staff.support_ward_ids)` 时合法；
    - `T14` 仅在 `len(wards) >= 2` 时合法，且 `ward_ids`（若指定）无重复、长度 `>= 2` 并均属于 `wards`，`ward_targets` 的键均属于参与病区且值 `>= 0`。
- `engine/src/nsched_engine/problem/fingerprint.py`：
  - `canonical()` 严格采用**缺省省略**策略：当 `problem.wards` 为空、`staff.home_ward_id is None`、`not staff.support_ward_ids`、`fixed.ward_id is None`、`T02.ward_id is None` 时均不输出对应键，保证全部历史单病区问题指纹字节 100% 不变。

### 1.2 CP-SAT 编译（`compile/model_builder.py`）
- `TIERS = ("dept_balance", "high", "normal", "low")`。
- `ModelBuilder` 新增：
  - `self.is_multi_ward = bool(problem.model.wards)`；
  - `self.allowed_wards: dict[str, tuple[str, ...]]`：每人 `tuple(sorted({s.home_ward_id} | set(s.support_ward_ids)))`；
  - `self.xw: dict[tuple[str, int, str, str], cp_model.IntVar] = {}`（键为 `(staff_id, day_idx, ward_id, shift_code)`）：
    - 在 `_create_variables()` 后执行 `_create_multi_ward_variables()`（仅当 `self.is_multi_ward`）：
      - 对每个 `(s, i)` 与主班工作班次 `c`（`x[s, i, c]` 存在）：
        - 若 `len(allowed_wards[s]) == 1`，直接令 `xw[s, i, home_ward, c] = x[s, i, c]`（零新增变量）；
        - 若 `len(allowed_wards[s]) >= 2`，为每个 `w in allowed_wards[s]` 创建布尔变量 `xw[s, i, w, c]`，并添加精确分拆约束 `sum(xw[s, i, w, c] for w in allowed_wards[s]) == x[s, i, c]`；
      - 对 `Fixed` 中 `shift.state == "work"` 的条目：目标病区 `target_w = f.ward_id or staff.home_ward_id`，强制 `xw[f.staff_id, i, target_w, f.shift_code] == 1`（若变量不存在则不可行）。
  - `T02`（`_coverage`）：
    - 若 `p.ward_id is None`：沿用现有逻辑（统计所有选中人员的 `x[s, i, c]` 与 `oncall_x[s, i, c]`，在多病区下即为大科汇总覆盖）；
    - 若 `p.ward_id is not None`：
      - 主班工作班次 `c in primary_work_codes`：累加 `xw[s, i, p.ward_id, c]`（遵守 `staff.counts_for_coverage`）；
      - 非主班听班 `c in oncall_codes`：仅累加 `staff.home_ward_id == p.ward_id` 的 `oncall_x[s, i, c]`（与校验侧完全同一谓词；跨区/全大科二三值覆盖用 `ward_id=None`）。
  - `T08`（`_pairing`）：
    - 多病区下 `mode in ("mentor", "together")` 对工作班次按病区 `w` 分别约束（例如带教容量：对每个 `(w, i, c)`，`sum(xw[mentee, i, w, c]) <= cap * sum(xw[mentor, i, w, c])`），确保带教关系发生在同一病区。
  - `T14`（`_department_balance`）：
    - 基准需求 $R_{w,d}$ 精确计算（与校验侧完全同一规则）：若 `w in p.ward_targets` 取 `p.ward_targets[w]`；否则累加 `problem.rules` 中同时满足 `r.template == "T02"`、`r.priority == "hard"`、`rp.ward_id == w`、`rp.min is not None`、`rp.staff == StaffSelector()`（排除带人员子集过滤的规则）、`day in resolve_dates(rp.dates)`、`resolve_shifts(rp.shifts)` 非空且 `<= C_sel` 的所有规则的 `rp.min`（无匹配则为 `0`）；
    - 对每个选中日期 `i`：
      - 对每个参与病区 `w`：`actual_w = sum(xw[s, i, w, c] for s in cov_staff if w in allowed_wards[s] for c in C_sel)`，`surplus_w = actual_w - R[w, i]`；
      - 引入整数变量 `hi_i`、`lo_i`，用 `add_max_equality(hi_i, surpluses)` 与 `add_min_equality(lo_i, surpluses)`；
      - `spread_i = hi_i - lo_i`；若 `p.max_spread == 0` 直接 `penalize(rule, spread_i)`，否则 `slack_i = max(0, spread_i - p.max_spread)` 并 `penalize(rule, slack_i)`。

### 1.3 独立校验与求解结果（`check/checker.py`、`solve.py`）
- `evaluate_schedule(problem, roster, oncall_assignments=(), ward_assignments=None)`：
  - 新增可选参数 `ward_assignments: Mapping[tuple[str, date], str] | None = None`；
  - 多病区模式下增加独立结构检查 `_multi_ward(ctx)`：
    - 每个工作班 `(s, d)` 必须在 `ward_assignments` 中存在唯一 `w`，否则报 `multi_ward.missing_ward`；
    - 任何 `(s, d) -> w` 若 `w` 不在 `{s.home_ward_id} | s.support_ward_ids` 则报 `multi_ward.unauthorized_ward`；
  - `_fixed(ctx)` 补齐多病区固定工作班服务病区校验：若 `f` 为工作班且 `ctx.service_ward(f.staff_id, f.date) != (f.ward_id or staff.home_ward_id)`，报 `fixed` 结构硬违规；
  - `_coverage`（T02）在 `p.ward_id` 非空时：主班工作班次仅统计 `ctx.service_ward(s, d) == p.ward_id` 的人员，非主班听班仅统计 `staff.home_ward_id == p.ward_id` 的人员（与编译侧 100% 同口径，对 `ONCALL_ONLY` 零分叉）；
  - `_pairing`（T08）多病区下按同服务病区校验；
  - `_department_balance`（T14）纯 Python 独立按与编译侧完全一致的 6 条件谓词计算 $R_{w,d}$，再逐日计算 $A_{w,d}, \Delta_{w,d}, S_d, v_d$，对每个 $v_d > 0$ 生成带逐病区详情文案的 `Violation`（`amount = v_d`）。
- `SolveResult` 新增：`ward_assignments: dict[tuple[str, date], str] = field(default_factory=dict)`、`ward_summaries: dict[str, dict[str, Any]] = field(default_factory=dict)`（含逐病区覆盖、跨区支援明细与大科汇总核对）。
- `solve.py` 在多病区求解提取解时同时提取 `ward_assignments`，并传入 `evaluate_schedule(..., ward_assignments=ward_assignments)` 验证 `hard_violations == 0` 且 `solver_measures == checker.measures`。

---

## 2. 数据库迁移 `0017_s32_dept_joint_solve.py` 与双层 RLS

### 2.1 表结构、GUC 函数与同大科复合 FK
1. **GUC 辅助函数与 `ward` 同大科唯一键**：
   - 新增 `app_write_department_ids() RETURNS uuid[]`（解析 `current_setting('app.write_department_ids', true)`，缺省返回 `'{}'::uuid[]`）；
   - `ALTER TABLE ward ADD CONSTRAINT ward_tenant_dept_id_key UNIQUE (tenant_id, department_id, id);`（PG 允许 `department_id IS NULL` 多行兼容旧单病区，非空时强制同租户同大科约束）。
2. **`staff_support_ward`**：
   - 列：`id uuid PK`、`tenant_id uuid NOT NULL REFERENCES tenant(id)`、`department_id uuid NOT NULL`、`staff_id uuid NOT NULL`、`home_ward_id uuid NOT NULL`、`support_ward_id uuid NOT NULL`、`created_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`revoked_at timestamptz`；
   - 约束：`CHECK (home_ward_id <> support_ward_id)`，复合 FK：
     - `(tenant_id, department_id) -> department(tenant_id, id)`
     - `(tenant_id, home_ward_id, staff_id) -> staff(tenant_id, ward_id, id)`
     - `(tenant_id, department_id, home_ward_id) -> ward(tenant_id, department_id, id)`
     - `(tenant_id, department_id, support_ward_id) -> ward(tenant_id, department_id, id)`
     - `(tenant_id, created_by) -> app_user(tenant_id, id)`
   - 索引：`CREATE UNIQUE INDEX staff_support_ward_active_uniq ON staff_support_ward (tenant_id, staff_id, support_ward_id) WHERE revoked_at IS NULL`。
3. **`joint_solve_job`**：
   - 列：`id uuid PK`、`tenant_id uuid NOT NULL REFERENCES tenant(id)`、`department_id uuid NOT NULL`、`start_date date NOT NULL`、`end_date date NOT NULL CHECK (end_date >= start_date)`、`status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled'))`、`fingerprint text NOT NULL`、`problem jsonb NOT NULL`、`options jsonb NOT NULL DEFAULT '{}'`、`attempts integer NOT NULL DEFAULT 0`、`max_attempts integer NOT NULL DEFAULT 2`、`lease_until timestamptz`、`worker_id text`、`cancel_requested boolean NOT NULL DEFAULT false`、`error text`、`result_status text`、`publishable boolean`、`result_message text`、`stages jsonb NOT NULL DEFAULT '[]'`、`measures jsonb NOT NULL DEFAULT '{}'`、`diagnosis jsonb`、`stats jsonb NOT NULL DEFAULT '{}'`、`summary jsonb NOT NULL DEFAULT '{}'`、`requested_by uuid NOT NULL`、`created_at timestamptz NOT NULL DEFAULT now()`、`started_at timestamptz`、`finished_at timestamptz`；
   - 约束：`UNIQUE (tenant_id, id)`、`UNIQUE (tenant_id, department_id, id)`，复合 FK `(tenant_id, department_id) -> department(tenant_id, id)`、`(tenant_id, requested_by) -> app_user(tenant_id, id)`；
   - 索引：`CREATE INDEX joint_solve_job_queue ON joint_solve_job (created_at) WHERE status IN ('queued', 'running')`。
4. **`joint_solve_job_ward`**：
   - 列：`id uuid PK`、`tenant_id uuid NOT NULL REFERENCES tenant(id)`、`department_id uuid NOT NULL`、`joint_job_id uuid NOT NULL`、`ward_id uuid NOT NULL`、`period_id uuid NOT NULL`、`base_roster_version integer NOT NULL`、`rule_set_version integer NOT NULL`、`config_version integer NOT NULL`、`requests_version integer NOT NULL`、`result_roster_version integer`、`adopted boolean NOT NULL DEFAULT false`、`stale_rejected boolean NOT NULL DEFAULT false`；
   - 约束：`UNIQUE (joint_job_id, ward_id)`、`UNIQUE (joint_job_id, period_id)`，复合 FK：
     - `(tenant_id, department_id, joint_job_id) -> joint_solve_job(tenant_id, department_id, id)`
     - `(tenant_id, department_id, ward_id) -> ward(tenant_id, department_id, id)`
     - `(tenant_id, ward_id, period_id) -> schedule_period(tenant_id, ward_id, id)`。
5. **`solve_period_lock`（事务性互斥占用锁表）**：
   - 列：`period_id uuid PRIMARY KEY`、`tenant_id uuid NOT NULL REFERENCES tenant(id)`、`ward_id uuid NOT NULL`、`owner_kind text NOT NULL CHECK (owner_kind IN ('single', 'joint'))`、`owner_job_id uuid NOT NULL`、`acquired_at timestamptz NOT NULL DEFAULT now()`；
   - 约束：复合 FK `(tenant_id, ward_id, period_id) -> schedule_period(tenant_id, ward_id, id)`；
   - 索引：`CREATE INDEX solve_period_lock_owner_idx ON solve_period_lock (owner_kind, owner_job_id)`；
   - 迁移时回填：将所有当前处于 `queued`/`running` 的既有 `solve_job` 回填至 `solve_period_lock`（`owner_kind='single'`）。
6. **`roster_version` 扩展**：
   - 新增可空列 `joint_job_id uuid`，添加复合 FK `(tenant_id, joint_job_id) -> joint_solve_job(tenant_id, id)`；
   - 扩展 `roster_version_source_check` 为 `CHECK (source IN ('solve', 'manual', 'repair', 'swap', 'import', 'joint_solve'))`。

### 2.2 双层 Fail-Closed RLS、审计策略与 Worker 领任务函数
- 四张新表全部 `ENABLE ROW LEVEL SECURITY` 并授予 `nsched_app` 最小权限（仅 `solve_period_lock` 授 `DELETE`，其余三表无 `DELETE`）：
  - `joint_solve_job`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker') AND department_id = ANY(app_read_department_ids())`；
    - `INSERT`：`WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND department_id = ANY(app_write_department_ids()))`；
    - `UPDATE`：`USING (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker') AND department_id = ANY(app_write_department_ids())) WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker') AND department_id = ANY(app_write_department_ids()))`。
  - `joint_solve_job_ward`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker') AND ward_id = ANY(app_read_ward_ids())`；
    - `INSERT`：`WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker') AND ward_id = ANY(app_write_ward_ids()))`；
    - `UPDATE`：`USING (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker') AND ward_id = ANY(app_write_ward_ids())) WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker') AND ward_id = ANY(app_write_ward_ids()))`。
  - `staff_support_ward`：
    - `SELECT`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker') AND (home_ward_id = ANY(app_read_ward_ids()) OR support_ward_id = ANY(app_read_ward_ids()))`；
    - `INSERT`：`WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND department_id = ANY(app_write_department_ids()) AND home_ward_id = ANY(app_write_ward_ids()) AND support_ward_id = ANY(app_write_ward_ids()))`；
    - `UPDATE`：`USING (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND department_id = ANY(app_write_department_ids()) AND home_ward_id = ANY(app_write_ward_ids()) AND support_ward_id = ANY(app_write_ward_ids())) WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept') AND department_id = ANY(app_write_department_ids()) AND home_ward_id = ANY(app_write_ward_ids()) AND support_ward_id = ANY(app_write_ward_ids()))`。
  - `solve_period_lock`：
    - `SELECT`/`INSERT`/`DELETE`：`tenant_id = app_current_tenant() AND app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker') AND ward_id = ANY(app_write_ward_ids())`。
- **审计留痕与既有 `audit_event` RLS 零放宽**：
  - 不修改/不放宽 `0013` 的 `org_audit_insert`/`org_audit_select`；
  - 大科级写操作（`support-wards` 传 `home_ward_id`、`joint-solve-jobs` 创建/取消传升序首个参与 `ward_id`、worker 落候选按逐病区传各自 `ward_id`）均使用调用方具备写权/读权的锚点 `ward_id`，并在 `detail` JSON 中记录 `department_id` 与全部参与 `ward_ids`，既兼容现有 RLS 又确保异大科审计零串读。
- **更新 `claim_solve_job`（SECURITY DEFINER，保持 `0013` 三列返回签名）**：
  - 先回收租约过期且 `cancel_requested = true` 的 `running` 任务（置 `status = 'cancelled', finished_at = now(), lease_until = NULL`）及租约过期且 `attempts >= max_attempts` 的任务（置 `status = 'failed', finished_at = now(), lease_until = NULL`），并同事务 `DELETE FROM solve_period_lock WHERE owner_kind = 'single' AND owner_job_id = ANY(reaped_ids)`；
  - 领取条件中租约过期重试分支显式要求 `AND NOT c.cancel_requested`。
- **新增 `claim_joint_solve_job(p_worker text, p_lease_seconds integer)`（SECURITY DEFINER）**：
  - 同样先回收租约过期且 `cancel_requested = true`（置 `cancelled`）或 `attempts >= max_attempts`（置 `failed`）的 `joint_solve_job`，并同事务删除其 `solve_period_lock`（`owner_kind = 'joint'`）；
  - 以 `FOR UPDATE SKIP LOCKED` 领取最早的 `queued`（`NOT cancel_requested`）或租约过期可重试（`NOT cancel_requested AND attempts < max_attempts`）的 `joint_solve_job`，返回 `(job_id uuid, tenant_id uuid, department_id uuid, ward_ids uuid[])`。
- **有状态降级守卫与还原（`0017 -> 0016`）**：
  - `ACCESS EXCLUSIVE` 锁表后，若 `staff_support_ward`、`joint_solve_job`、`joint_solve_job_ward`、`solve_period_lock` 任一非空，或 `roster_version` 含 `joint_job_id IS NOT NULL` / `source = 'joint_solve'`，立即 `RAISE EXCEPTION` 拒绝降级；
  - 通过后删除四表与 `claim_joint_solve_job`、`app_write_department_ids()`、`ward_tenant_dept_id_key`，**还原 `0013` 三列版 `claim_solve_job(text, integer)`（含 `REVOKE ALL FROM PUBLIC` 与 `GRANT EXECUTE TO nsched_app`）**，还原 `roster_version_source_check` 为 `('solve', 'manual', 'repair', 'swap', 'import')`。
- **S23 同步**：
  - `api/src/nsched_api/upgrade_preflight.py` 更新至 `HEAD_REVISION = "0017"`，查询活跃联合任务前必须先检查 `SELECT to_regclass('public.joint_solve_job') IS NOT NULL`（避免 `0007..0016` 旧库 `before-upgrade` 报 `UndefinedTable`），表存在时将活跃 `joint_solve_job` 计入 `active_jobs` / `PREFLIGHT_JOBS_ACTIVE`；
  - `tools/dev/upgrade_rehearsal.py` 同步演练至 `0017` 并验证 `0017 -> 0016` 有状态降级拒绝。

---

## 3. 后端服务、API 契约与 Worker 扩展

### 3.1 新增/扩展模块与并发/落表契约
- `api/src/nsched_api/db.py`：
  - `tx(...)` 新增参数 `write_department_ids: Collection[uuid.UUID] = ()` 并写入 `set_config('app.write_department_ids', ..., true)`；
  - `tx_for_principal` 传递 `principal.write_department_ids`；
  - 新增 `tx_for_worker_multi(tenant_id, ward_ids, department_ids=())`（同时设置 `read_ward_ids`/`write_ward_ids` 与 `read_department_ids`/`write_department_ids`），保持 `tx_for_worker(tenant_id, ward_id)` 100% 兼容。
- `api/src/nsched_api/auth.py`：
  - 新增 `JOINT_SOLVE_ROLES = frozenset({"dept_head_nurse", "nursing_dept"})` 与 `Principal.can_joint_solve_department(department_id: uuid.UUID) -> bool`（要求 `role in JOINT_SOLVE_ROLES and department_id in write_department_ids`）；
  - 新增依赖 `department_joint_reader`（要求 `role in JOINT_SOLVE_ROLES and department_id in read_department_ids`）与 `department_joint_writer`（要求 `can_joint_solve_department`），越权返 `403 ROLE_FORBIDDEN` / `403 WARD_FORBIDDEN`。
- **全链路固定升序锁序与 5 条终态释锁路径**：
  - `create_job`（单病区）：锁 `ward` → 锁 `schedule_period` → `INSERT INTO solve_period_lock`（捕唯一冲突返 `409 JOB_ALREADY_ACTIVE`）→ `INSERT INTO solve_job`；
  - `create_joint_job`（联合）：按 `(ward_id, period_id)` 升序排序 → 升序锁全部 `ward` → 升序锁全部 `schedule_period` → 升序插入 `solve_period_lock`（捕唯一冲突返 `409 JOB_ALREADY_ACTIVE`）→ 插入 `joint_solve_job` 与 `joint_solve_job_ward`；
  - `write_result` / `write_joint_result`：锁 job 行 → 升序锁 `ward` → 升序锁 `schedule_period` → 校验漂移并写版本 → 同事务删除 `solve_period_lock`；
  - 5 条终态释锁全覆盖：① `cancel_job`/`cancel_joint_job`（`queued` 立即取消）；② `worker::_finish`/`_finish_joint`（`cancel_requested=true` 置 `cancelled`）；③ `write_result`/`write_joint_result`（正常完成）；④ `worker::_fail`/`_fail_joint`（异常失败）；⑤ `claim_solve_job`/`claim_joint_solve_job`（租约过期且 `cancel_requested` 或耗尽重试）。
- `api/src/nsched_api/domain/joint_snapshot.py`（新模块）：
  - 组装同大科多病区联合 `ScheduleProblem`：校验全部 `ward_period_ids` 均属于该 `department_id` 且同租户、起止日期一致、均未发布、无重复病区；合并班种、人员（`home_ward_id = ward.code`、`support_ward_ids` 来自有效 `staff_support_ward`）、逐病区 `T02(ward_id=ward.code)`、规则/治理开关/孕哺窗口/跨月外部夜班与请假意愿；`department_load_balance_enabled=True` 时注入 `T14(priority="dept_balance")`。
- `api/src/nsched_api/domain/preflight.py`（新模块）：
  - 只读供需快检（单病区与大科联合共用）：计算总在册、合格可计覆盖人数、逐日请假扣减、孕哺夜班扣减、跨区支援余量、硬 `T02` 日需求与总人班需求，返回 `green`/`yellow`/`red` 风险级别、结构化 `risks` 与只读 `soft_objective_order`。
- `api/src/nsched_api/domain/joint_jobs.py`（新模块）与 `api/src/nsched_api/jobs.py`（扩展）：
  - `jobs.py::create_job` 支持可选 `rotation_matrix`（`pattern: list[str]`, `group_mode: "together" | "stagger" | "none"`），仅作为本次求解临时软规则（`extra_rules`）传入快照，**绝不调用 `save_rule_set(`**；
  - `joint_jobs.py::write_joint_result` 实现 S32-Q4 跨区支援落表与原子漂移核验：
    - 每人主班记入其 `home_ward` 的 `cells`，跨区支援时在 `assignments` 标注 `service_scope={"level":"ward","id":target_ward_id}`、`cell_sources[staff][d]="joint_float_out"`；
    - 受援病区 `cells` 仅含本区在册人员（绝不写入外来人员），其 `assignments` 追加 `is_external_support=true, home_ward_id=source_ward_id, service_scope={"level":"ward","id":target_ward_id}` 记录，同时更新 `rosters.py` / `publishing.py` 单病区重校验逻辑以排除本区 `joint_float_out` 覆盖贡献并计入合法 `is_external_support` 覆盖贡献；
    - 锁 `ward` 与 `schedule_period` 后，逐病区原子核验 **5 项条件**：`published_version IS NULL`、`roster_version == base_roster_version`、`ward.rule_set_version == jw.rule_set_version`、`ward.config_version == jw.config_version`、`schedule_period.requests_version == jw.requests_version`；全部满足才调用 `move_head` 并在同事务调用 `invalidate_active_approvals(reason="joint_solve_adopted")`，任一项不符则置 `adopted=false, stale_rejected=true` 绝不覆盖现行 head。
- `api/src/nsched_api/worker.py`：
  - `run_once()` 轮询 `claim_solve_job` 与 `claim_joint_solve_job`，联合任务通过 `tx_for_worker_multi` 续租、落候选、取消或失败释锁。

### 3.2 公开 API 路由（新模块 `api/src/nsched_api/routes/joint_solve.py` + `routes/jobs.py` 增量）
1. `GET/POST/DELETE /api/v1/departments/{department_id}/support-wards`：查询/授予/撤销同大科跨区支援白名单（`dept_head_nurse`/`nursing_dept`，写操作带 `Idempotency-Key` 与锚点 `ward_id=home_ward_id` 的 `audit_event`）。
2. `POST /api/v1/wards/{ward_id}/periods/{period_id}/solve-preflight`：单病区入队前供需快检（只读，`ManagerReadScope`）。
3. `POST /api/v1/departments/{department_id}/joint-solve-preflight`：大科联合入队前供需快检（只读，`department_joint_reader`）。
4. `POST /api/v1/departments/{department_id}/joint-solve-jobs`（`202`，带 `Idempotency-Key`，`department_joint_writer`）：发起大科联合求解。
5. `GET /api/v1/departments/{department_id}/joint-solve-jobs` 与 `GET /api/v1/departments/{department_id}/joint-solve-jobs/{job_id}`（`department_joint_reader`）：查询联合任务列表与逐病区结果详情。
6. `POST /api/v1/departments/{department_id}/joint-solve-jobs/{job_id}/cancel`（带 `Idempotency-Key`，`department_joint_writer`）：取消联合任务并释放锁。
7. `POST /api/v1/wards/{ward_id}/periods/{period_id}/solve-jobs`：向后兼容扩展可选 `rotation_matrix` 字段（不传时行为与现有一致）。

---

## 4. 前端三段式可控智能排班抽屉与 E2E 设计

### 4.1 类型、中文标签与组件拆分
- `web/src/api/types.ts`：新增 `SolvePreflightResponse`、`PreflightWardSummary`、`PreflightRiskItem`、`RotationMatrixConfig`、`JointSolveJob`、`JointSolveWardResult`、`SupportWardGrant`，扩展 `RuleEntry.rule.priority` 联合类型加入 `"dept_balance"`。
- `web/src/labels.ts`：补齐 `PRIORITY_TEXT["dept_balance"] = "大科负荷均衡"` 与 `VERSION_SOURCE_TEXT["joint_solve"] = "大科联合生成"`（零英文原始枚举外露）。
- `web/src/components/SmartSolveDrawer.tsx`（新组件）：
  - Ant Design `Drawer`（`width="min(680px, 100vw)"`，`destroyOnHidden`）+ 顶部 3 步 `Steps`；
  - **Step 1（模式与约束）**：
    - 模式切换：`single_auto` / `rotation_matrix` / `dept_joint`（依据 `session.me.role` 与 `scopes.write_department_ids` 控制可用性）；
    - `rotation_matrix` 展开护理轮班矩阵预设（如 `A-P-N-夜下-休`）与同组策略（`不限 / 同组尽量同班 / 同组尽量错开`）；
    - `dept_joint` 加载同大科病区列表与匹配周期，支持勾选 ≥2 个病区；
  - **Step 2（供需快检）**：
    - 自动请求 `solve-preflight` 或 `joint-solve-preflight`，渲染红/黄/绿状态卡（`data-preflight-risk`）、供应/需求/扣减/支援余量摘要及逐条风险列表；
  - **Step 3（软目标顺序与发起）**：
    - 只读卡片展示服务端返回的 `soft_objective_order`（`1. 大科内各病区负荷均衡 > 2. 跨周期公平 > 3. 个人意愿满足`）；
    - 确认发起后内联轮询任务状态，完成后展示逐病区结果表（病区名、状态、硬违规 `0`、已采纳/版本漂移未覆盖标签、大科均衡分、跳转查看按钮）。
- `web/src/pages/Workbench.tsx`：
  - 工具栏在既有 `生成班表`/`重新生成` 按钮旁新增 `智能排班` 按钮（`data-testid="smart-solve-trigger"`），打开 `SmartSolveDrawer`，任务完成后回调 `reloadPeriods()` 与 `loadVersions()`；
  - 绝不修改既有按钮文案、位置或行为，确保既有 561 项 E2E 与 200 人网格性能零破坏。

### 4.2 真实 Chrome 验收（`web/e2e/s32-joint-solve-drawer.mjs`）
- 挂接至 `web/e2e/run.mjs`，使用独立合成两病区大科数据（同大科 `DEPT-S32` 下 `W-A`、`W-B` 及 `dept_head_nurse` 账号）：
  1. 桌面 `1440×900` 打开 `智能排班` 抽屉：验证单病区轮班矩阵模式 → 供需快检红黄绿诊断 → 只读软目标顺序展示；
  2. 切换至大科联合求解模式勾选两病区 → 供需快检（验证跨区支援余量提示）→ 确认发起联合求解 → 轮询至成功并断言两病区均落候选且硬违规 `0`；
  3. 移动 `390×844` 打开抽屉遍历三步：断言 `document.documentElement.scrollWidth <= window.innerWidth`、`0 console.error`、`0 pageerror`、`0 unexpected 4xx/5xx`。

---

## 5. ICU 52 人（26+26）联合求解实测观测脚本

- 在 `engine/src/nsched_engine/benchmarks/procurement.py` 新增 `build_icu52_joint_problem()` 与 `observe_icu52_joint()`（以及独立入口脚本 `tools/dev/observe_s32_icu52_joint.py`）；
- 基于 S28 `build_icu52_multi_ward_scenario()` 构造包含 `wards=[ICU-A, ICU-B]`、52 人 `home_ward_id`/`support_ward_ids`、逐病区 `T02`、`T14(priority="dept_balance")`、`T08` 带教容量、`T05` 48h 夜班间隔与 Route A 听班的真实联合问题；
- 串行求解后执行独立校验与逐病区覆盖/汇总一致性核对，将实测 JSON 落盘至 `docs/results/s32-icu52-joint-observation.json`（显式标注合成开发夹具来源）。
