# S33（3B）14 天联合求解、拆两周独立审批发布与 52 人 × 14 天端到端验收 — 技术方案

本文只写 S33 切片增量，全局架构见 [系统设计](../../design/) 与 [S33 规格](spec.md)。

---

## 1. 数据库迁移 `0018_s33_fortnight_split_weekly_publish.py`、RLS 与 S23 同步

### 1.1 表结构扩展、复合 FK 与索引
1. **`joint_solve_job`**：
   - 新增列：`split_mode text NOT NULL DEFAULT 'single_period' CHECK (split_mode IN ('single_period', 'fortnight_split'))`。
2. **`joint_solve_job_ward`**：
   - 新增列：`week_index integer NOT NULL DEFAULT 1 CHECK (week_index IN (1, 2))`；
   - 替换唯一约束：删除旧 `joint_solve_job_ward_joint_job_id_ward_id_key`，新增 `CONSTRAINT joint_solve_job_ward_job_ward_week_key UNIQUE (joint_job_id, ward_id, week_index)`；保留既有 `UNIQUE (joint_job_id, period_id)` 与全部同租户/同大科复合 FK。
3. **`roster_version`（第 1 周显式依赖追踪）**：
   - 新增可空列：
     - `depends_on_period_id uuid`
     - `depends_on_version integer CHECK (depends_on_version IS NULL OR depends_on_version >= 1)`
     - `depends_on_published_version integer CHECK (depends_on_published_version IS NULL OR depends_on_published_version >= 1)`
     - `depends_on_fingerprint text`
   - 约束与索引：
     - `CHECK ((depends_on_period_id IS NULL) = (depends_on_version IS NULL))`
     - `CHECK (depends_on_published_version IS NULL OR depends_on_period_id IS NOT NULL)`
     - `CONSTRAINT roster_version_depends_on_period_fkey FOREIGN KEY (tenant_id, ward_id, depends_on_period_id) REFERENCES schedule_period (tenant_id, ward_id, id)`
     - `CREATE INDEX roster_version_depends_on_period_idx ON roster_version (tenant_id, ward_id, depends_on_period_id) WHERE depends_on_period_id IS NOT NULL`
4. **`roster_approval`（审批单固化第 1 周依赖基线）**：
   - 新增可空列：
     - `depends_on_period_id uuid`
     - `depends_on_version integer CHECK (depends_on_version IS NULL OR depends_on_version >= 1)`
     - `depends_on_published_version integer CHECK (depends_on_published_version IS NULL OR depends_on_published_version >= 1)`
   - 约束与索引：
     - `CHECK ((depends_on_period_id IS NULL) = (depends_on_version IS NULL))`
     - `CHECK (depends_on_published_version IS NULL OR depends_on_period_id IS NOT NULL)`
     - `CONSTRAINT roster_approval_depends_on_period_fkey FOREIGN KEY (tenant_id, ward_id, depends_on_period_id) REFERENCES schedule_period (tenant_id, ward_id, id)`
     - `CREATE INDEX roster_approval_depends_on_period_active_idx ON roster_approval (tenant_id, ward_id, depends_on_period_id) WHERE status IN ('pending_approval', 'approved') AND depends_on_period_id IS NOT NULL`

### 1.2 SECURITY DEFINER 函数更新与双层 RLS
1. **更新 `claim_joint_solve_job(p_worker text, p_lease_seconds integer)`**：
   - 将返回值中 `ward_ids` 聚合改为 `SELECT array_agg(DISTINCT w.ward_id ORDER BY w.ward_id) FROM joint_solve_job_ward w WHERE w.joint_job_id = j.id`，消除 `fortnight_split` 每病区 2 行导致的重复 `ward_id`；保留租约过期回收与 `solve_period_lock` 同事务删除、`REVOKE ALL FROM PUBLIC`、`GRANT EXECUTE TO nsched_app`。
2. **更新 `published_external_night_assignments(p_ward_id uuid, p_range_start date, p_range_end date)`**：
   - 在 `raw_items` 的 `pr.assignments IS NOT NULL` 分支追加过滤条件 `AND coalesce((a->>'is_external_support')::boolean, false) = false`，确保跨区支援护士的已发布夜班仅按其所属病区（`home_ward`）计入自然月夜班一次，绝不因主/受援两区同时发布而被重复计数；保留 `0015` 签名、`SECURITY DEFINER` 与权限。
3. **双层 fail-closed RLS 保持零放宽**：
   - 复用 `0016`/`0017` 对 `joint_solve_job`（含 `app_write_department_ids()`）、`joint_solve_job_ward`、`solve_period_lock`、`roster_version`、`roster_approval` 的全部 RLS 策略；
   - `publish(week1)` 同事务置废同病区 `week2` 活跃审批时，调用方持有同病区 `WriteScope`（`ward_id = ANY(app_write_ward_ids())`），完全满足 `org_roster_approval_update` 策略，无需放宽任何策略。

### 1.3 有状态降级守卫（`0018 -> 0017`）与 S23 同步
- `downgrade()`：
  1. `LOCK TABLE joint_solve_job, joint_solve_job_ward, roster_version, roster_approval IN ACCESS EXCLUSIVE MODE;`
  2. 若存在 `joint_solve_job.split_mode = 'fortnight_split'`、`joint_solve_job_ward.week_index = 2`、`roster_version.depends_on_period_id IS NOT NULL` 或 `roster_approval.depends_on_period_id IS NOT NULL`，立即 `RAISE EXCEPTION 'Cannot downgrade 0018->0017 while fortnight split data exists'`；
  3. 校验通过后还原 `0017` 版 `claim_joint_solve_job`、`0015` 版 `published_external_night_assignments`，删除新增索引/约束/列，并还原 `joint_solve_job_ward` 的 `UNIQUE (joint_job_id, ward_id)`。
- **S23 同步**：
  - `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0018"`，`REVISIONS` 纳入 `"0017"` 与 `"0018"`；保留 `SELECT to_regclass('public.joint_solve_job') IS NOT NULL` 旧库兼容守卫；
  - `tools/dev/upgrade_rehearsal.py`：升级演练终点推进至 `0018`，新增 `0018 -> 0017` 有状态降级拒绝用例（写入 `fortnight_split` 或 `depends_on_period_id` 记录后断言降级被拒且数据指纹不变）。

---

## 2. 14 天合并快照与按周拆表算法

### 2.1 输入契约与严格连续性校验（`routes/joint_solve.py`、`domain/joint_snapshot.py`）
- `WardFortnightPeriodRef(BaseModel)`：`ward_id: uuid.UUID`、`week1_period_id: uuid.UUID`、`week2_period_id: uuid.UUID`。
- `JointSolveCreate` 与 `JointPreflightRequest`：
  - `split_mode: Literal["single_period", "fortnight_split"] = "single_period"`
  - `ward_periods: list[WardPeriodRef] | None = Field(default=None, min_length=2, max_length=20)`
  - `fortnight_wards: list[WardFortnightPeriodRef] | None = Field(default=None, min_length=2, max_length=20)`
  - Pydantic `model_validator` 强制互斥：`single_period` 仅接受 `ward_periods`，`fortnight_split` 仅接受 `fortnight_wards`。
- `build_fortnight_joint_snapshot(...)` 校验链：
  1. `len(fortnight_wards) >= 2`，`ward_id` 无重复，且所有 `week1_period_id` / `week2_period_id` 全局互异；
  2. 所有 `ward_id` 属于 `department_id` 且同租户（否则 `403 WARD_FORBIDDEN`）；
  3. 每个周期存在且归属对应 `ward_id`（`404 PERIOD_NOT_FOUND`）、`origin == 'planned'`（`409 PERIOD_NOT_PLANNED`）、`published_version IS NULL`（`409 PERIOD_PUBLISHED`）；
  4. 每周严格 7 天：`(w1.end_date - w1.start_date).days + 1 == 7` 且 `(w2.end_date - w2.start_date).days + 1 == 7`（否则 `422 FORTNIGHT_WEEK_LENGTH_INVALID`）；
  5. 两周严格无缝连续：`w2.start_date == w1.end_date + timedelta(days=1)`（否则 `422 FORTNIGHT_WEEKS_NOT_CONTIGUOUS`）；
  6. 跨病区日期对齐：所有病区的 `(w1.start_date, w1.end_date, w2.start_date, w2.end_date)` 完全一致（否则 `422 JOINT_PERIOD_MISMATCH`）。

### 2.2 14 天合并快照构建（`domain/joint_snapshot.py`）
- 对每个参与病区构建 14 天合并视图（不修改数据库中的两张 7 天 `schedule_period`）：
  - `horizon`：`start = w1_start`，`end = w2_end`（共 14 天），`holidays = union(所有病区 w1.holidays | w2.holidays)`；
  - 请假与意愿：`SELECT ... FROM period_request WHERE period_id = ANY(%s) AND withdrawn_at IS NULL` 合并两周全部 `period_request` 生成 `T04` / `T11`；
  - 锁定格：合并 `locked_cells(conn, w1_period)` + `locked_cells(conn, w2_period)`；
  - 历史上下文：
    - `history.tail`：调用 `history_tail(conn, wid, w1_start, codes, shift_codes)` 读取 `w1` 之前的紧邻周期尾部；
    - `history.external_published_nights`：按 `[w1_start, w2_end]` 所触及的全部自然月及 `±margin_days` 调用 `published_external_night_assignments`，并将 `source_period_id IN (w1_id, w2_id)` 的 `assignment_id` 纳入 `replaced_assignment_ids`；
  - 规则、孕哺受限区间（`effective_ward_restriction_windows(wid, w1_start, w2_end)`）、治理开关、跨区支援白名单（`staff_support_ward`）及 `T14(priority="dept_balance")` 与 S32 完全同口径组装。
- `preflight.py::run_fortnight_joint_preflight(...)`：按 14 天合并视角聚合每个病区的两周请假、孕哺、覆需求与跨区支援余量，返回 `scope = "joint_fortnight"` 与逐病区汇总（携带 `week1_period_id` / `week2_period_id`）。

### 2.3 全链路升序锁序、Worker 扩展与按周拆表（`domain/joint_jobs.py`、`worker.py`）
- **Worker 与查询列同步（`worker.py`、`domain/joint_jobs.py`）**：
  - `JOINT_JOB_COLUMNS` 补查 `split_mode`，`JOINT_WARD_COLUMNS` 补查 `week_index`，全部查询统一按 `ORDER BY ward_id, week_index` 排序；
  - `worker.py::_load_joint` 补查 `joint_solve_job.split_mode` 与 `joint_solve_job_ward.week_index`，确保 `write_joint_result` 精准分流 `single_period` 与 `fortnight_split`。
- **入队加锁（`create_fortnight_joint_job`）**：
  1. 按 `ward_id` 升序锁全部 `ward` 行；
  2. 按 `period_id` 升序锁全部 `2 × N` 个 `schedule_period` 行；
  3. 按 `period_id` 升序逐条 `INSERT INTO solve_period_lock (period_id, tenant_id, ward_id, owner_kind, owner_job_id) VALUES (..., 'joint', job_id) ON CONFLICT (period_id) DO NOTHING RETURNING period_id`，任一冲突即抛 `409 JOB_ALREADY_ACTIVE` 回滚事务；
  4. 写入 `joint_solve_job (split_mode='fortnight_split')` 与 `2 × N` 行 `joint_solve_job_ward`（`week_index = 1` 与 `week_index = 2`）。
- **落库拆表（`write_joint_result` 扩展 `fortnight_split` 分支）**：
  1. 按 `ward_id` 升序锁 `ward`，按 `period_id` 升序锁全部 `2 × N` 个 `schedule_period`；
  2. 将 14 天解 `result.roster` / `result.ward_assignments` 按 `week1_dates = dates[:7]` 与 `week2_dates = dates[7:]` 精准切分，生成每张周版本的 `assignments` 时分别按**各自周的 `start_date`**（`week1_dates[0]` / `week2_dates[0]`）调用 `effective_shift_segments(shift_meta, week_start_date)`（确保跨冬夏令时切换周的时段准确）：
     - 每人主班按周切片写入 `home_ward` 对应周的 `cells`（长度严格为 7）；
     - 若某日 `service_wid != home_wid`，仅在该日所属周（`week1` 或 `week2`）的 `home_ward` 写入 `cell_sources[staff][day] = "joint_float_out"` 与 `assignments.service_scope = target_ward`，并仅在该日所属周的 `target_ward` `assignments` 追加 `is_external_support = True, home_ward_id = home_wid`（绝不写入 `target_ward.cells`）；
  3. 对每个病区先落 `week1`：
     - 构建 `week1` 单周快照 `store_input` 并调用单周 `validation(...)` 校验 `hard_violations`；
     - `insert_version(..., source="joint_solve", joint_job_id=job_id)`；
     - 执行 5 项原子漂移核验，无漂移则 `move_head` 并 `invalidate_active_approvals(reason="joint_solve_adopted")`；
     - 计算 `w1_fp = roster_content_fingerprint(w1_cells, w1_assignments)`；
  4. 同病区紧接落 `week2`：
     - 构建 `week2` 单周快照（此时若 `week1` 已采纳，`history_tail` 自动读取 `week1` 刚落库的 `w1_version`），调用单周 `validation(...)` 校验 `hard_violations`；
     - `insert_version(..., source="joint_solve", joint_job_id=job_id, depends_on_period_id=w1_pid, depends_on_version=w1_ver, depends_on_published_version=None, depends_on_fingerprint=w1_fp)`；
     - 独立执行 `week2` 的 5 项原子漂移核验，无漂移则 `move_head` 并 `invalidate_active_approvals`；
  5. 更新 `joint_solve_job_ward`（全部 `2 × N` 行）与 `joint_solve_job`，同事务 `DELETE FROM solve_period_lock WHERE owner_kind = 'joint' AND owner_job_id = %s` 释放两周全部锁。

---

## 3. 第 1 周依赖版本追踪、`409 WEEK1_DEPENDENCY_STALE` 与快照增强

### 3.1 确定性内容指纹与依赖评估模块（`domain/week_dependency.py` 新模块）
- `roster_content_fingerprint(cells: Mapping[str, list[str]], assignments: Sequence[Mapping[str, Any]] | None) -> str`：
  - 基于排序后的 `cells` 与归一化 `assignments` 签名（剔除随机 `assignment_id`，保留 `staff, date, slot, shift_code, shift_version, service_scope, segments, paid_minutes, is_external_support, home_ward_id`）计算 SHA-256 十六进制摘要。
- `resolve_prev_week_dependency(conn, ward_id, period) -> WeekDependencySnapshot | None`：
  - 查找紧邻前置 7 天周期 `W1`（`ward_id = %s AND end_date = period.start_date - 1 AND (end_date - start_date) = 6`）；
  - 若不存在或 `W1` 既无 `published_version` 也无 `roster_version > 0`，返回 `None`；
  - 否则取权威版本 `auth_ver = w1["published_version"] or w1["roster_version"]`，加载 `W1` 的 `auth_ver` 计算指纹，返回 `(period_id=w1.id, version=auth_ver, published_version=w1.published_version, fingerprint=fp)`。
- `evaluate_week1_dependency(conn, ward_id, version_row, approval_row=None) -> WeekDependencyCheck`：
  - 若 `version_row["depends_on_period_id"] is None`：返回 `stale = False`；
  - 加载 `W1` 当前 `schedule_period`：
    - 若 `W1.published_version is not None`：
      - 期望版本 `expected_ver = version_row["depends_on_published_version"] or version_row["depends_on_version"]`；
      - 若 `W1.published_version != expected_ver` → 判定 `stale = True`；
      - 若 `approval_row` 存在且 `approval_row["depends_on_period_id"] == W1.id`，且 `W1.published_version != (approval_row["depends_on_published_version"] or approval_row["depends_on_version"])` → 判定 `stale = True`；
      - 否则若指纹存在则核对指纹一致 → `stale = False`（平滑发布场景零误报）。
    - 若 `W1.published_version is None`：
      - 若 `W1.roster_version != version_row["depends_on_version"]` → 对比指纹，指纹不同则判定 `stale = True`。
- **同步与异步落版本依赖冻结（杜绝 TOCTOU）**：
  - 同步写路径（`save_manual_version`、`routes/publishing.py::execute_swap`）：在锁 `ward` + `schedule_period` 的同一写事务内调用 `resolve_prev_week_dependency` 写入新版本的 `depends_on_*` 四列；
  - 异步单周求解路径（`jobs.py::create_job` → `jobs.py::write_result`）：在 **T0 入队构建快照时**（`create_job`）即调用 `resolve_prev_week_dependency(conn, ward_id, period)` 冻结快照所依据的第 1 周依赖四元组并存入 `solve_job.options["week1_dependency"]`（零迁移变更）；**T2 落库时**（`write_result`）严格读取并持久化 T0 冻结的 `options["week1_dependency"]`（绝不在 T2 重新查询 `week1`），确保若求解在途 `week1` 被发布或改版，新落库的 `week2` 立即暴露为过期依赖而非静默掩盖。

### 3.2 触发时机与错误契约（`domain/approvals.py`、`domain/publishing.py`、`routes/rosters.py`）
1. **发布第 1 周时同事务主动置废依赖旧版本的第 2 周活跃审批（`domain/publishing.py::publish`）**：
   - 在 `UPDATE schedule_period SET published_version = %s WHERE id = %s` 之后、事务提交之前，调用 `invalidate_dependent_week_approvals(conn, tenant_id, ward_id, week1_period_id=period["id"], new_published_version=version, ...)`：
   - 查找同病区 `roster_approval` 中 `depends_on_period_id = period["id"] AND status IN ('pending_approval', 'approved') AND coalesce(depends_on_published_version, depends_on_version) <> %s` 的记录；
   - 原子更新为 `status = 'invalidated', invalidated_reason = 'week1_dependency_changed', invalidated_at = now(), version = version + 1`，逐条写入 `audit_event`（`action = 'roster.approval.invalidate'`）。
2. **审批与发布统一检查顺序与 `409 WEEK1_DEPENDENCY_STALE` 优先级**：
   - `submit_approval`、`decide_approval(approve)` 与 `publish` 严格遵守以下统一顺序（对齐 `constitution.md` 2.2 与既有 `approvals.py:425-433`、`publishing.py:294-303`）：
     1. **权限 / PC 通道 / 乐观并发与终态检查**（`403`、`409 VERSION_CONFLICT`、`409 ALREADY_PUBLISHED`、`409 NO_ROSTER`、`409 APPROVAL_ALREADY_ACTIVE`；在 `publish` 中已发布周期变更仍校验 `check_change_authorization`）；
     2. **全量硬规则校验 `check_publishable`**（存在硬违规必先返 `422 PUBLISH_BLOCKED`，绝不因依赖过期短路掩盖硬违规）；
     3. **第 1 周依赖过期检查**（若 `evaluate_week1_dependency(conn, scope.ward_id, row, approval_row).stale` 为真，或审批记录的 `invalidated_reason == 'week1_dependency_changed'`，立即返回 **`409 WEEK1_DEPENDENCY_STALE`**，可读标题 `"第 1 周已发布版本已变更，当前第 2 周班表依赖已过期"`，提示 `"请先基于第 1 周最新已发布版本重新校验第 2 周班表，再重新送审"`，附 `details: {week1_period_id, expected_week1_version, current_week1_version}`；其优先级**严格高于** `409 APPROVAL_REQUIRED`、`409 APPROVAL_INVALIDATED` 与 `409 APPROVAL_STALE_REVALIDATE_REQUIRED`）；
     4. **其余审批门禁与规则/配置/请假输入漂移检查**（`422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`、`409 APPROVAL_REQUIRED`、`409 APPROVAL_INVALIDATED`、`409 APPROVAL_STALE_REVALIDATE_REQUIRED`）。
   - `submit_approval` 通过全部检查后，将当前 `W1` 权威版本写入 `roster_approval.depends_on_*`。
3. **一键重验端点（`routes/rosters.py`）**：
   - 新增 `POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/revalidate-dependency`（`WriteScope` + `IdempotencyKey` + `expected_version: int = Field(ge=1)`）：
   - 锁 `ward` → 锁 `schedule_period` → 执行 `ensure_planned(period)`（历史导入周期返 `409 PERIOD_IMPORTED`）→ 校验 `period["roster_version"] >= 1`（否则 `409 NO_ROSTER`）与 `expected_version == period["roster_version"]`（否则 `409 VERSION_CONFLICT`）；
   - 加载当前 head 版本 `head = load_version(conn, period_id, expected_version)`，以最新 `W1` 权威版本调用 `snapshot.build(...)` + `validation(...)`；
   - 创建不可变新版本（`source='manual'`, `parent_version=head["version"]`, `note='基于第1周最新已发布版本重新校验'`），**无损继承** head 版本的 `cells`、`assignments`、`locks`、`cell_sources`（完整保留 `joint_float_out` 等来源标记）、`has_multi_assignments` 与 `change_authorization`，同时写入最新 `depends_on_*` 四列与实时 `hard_violations`；
   - `move_head` → `invalidate_active_approvals(reason="roster_version_changed")` → 写 `audit_event`（`roster.revalidate_dependency`）→ 返回 `{version, hard_violations, publishable, week1_dependency_stale: false, depends_on_version, depends_on_published_version}`。

### 3.3 `snapshot.py` 跨周与同月外部夜班加载增强
- `snapshot.py::build`：
  - 新增辅助判定 `_needs_external_published_nights(has_gov_config, rules)`：当 `has_gov_config` 为真，**或** `rules` 中存在任意 `T06(params.include_external_published_nights=True)`、**或** `T05(params.kind="min_shift_interval")` 时，均执行 `_external_published_nights(conn, ward_id, period, codes, effective_night_interval_hours)`；
  - 保持 `history_tail` 优先取 `W1.published_version`（`coalesce(published_version, roster_version)`），并在 `replaced_assignment_ids` 中自动排除 `source_period_id == str(period["id"])` 的本周期旧发布夜班。

### 3.4 `domain/rosters.py`、`routes/periods.py` 与 `routes/rosters.py` 响应扩展（零侧信道）
- `domain/rosters.py::VERSION_COLUMNS` 与 `routes/rosters.py::list_versions` 查询列同步补充 `depends_on_period_id, depends_on_version, depends_on_published_version, depends_on_fingerprint`；
- `routes/rosters.py::version_summary(row, ward, period, *, dependency=None)` 与 `routes/periods.py::period_out(row, *, active_approval=None, dependency=None, is_nurse=False)`：
  - 仅在 `not scope.principal.is_nurse` 时查询/评估第 1 周依赖（批量加载或单条评估），返回 `week1_dependency_stale: bool`、`depends_on_period_id: str | None`、`depends_on_week1_version: int | None`、`current_week1_version: int | None`；
  - `scope.principal.is_nurse=True` 路径**零上游依赖查询**，恒返回 `week1_dependency_stale: false` 与 `null` 依赖字段，且 `GET .../rosters` / `GET .../rosters/{v}` 严守仅返回已发布脱敏版本（`403 ROSTER_NOT_PUBLISHED` 拒绝未发布周）。

---

## 4. 前端增量设计（`SmartSolveDrawer`、`Workbench`、`types.ts`、`labels.ts`）

### 4.1 类型与中文文案
- `web/src/api/types.ts`：
  - 扩展 `Period`、`VersionSummary` 增加 `week1_dependency_stale`、`depends_on_period_id`、`depends_on_week1_version`、`current_week1_version`；
  - 扩展 `JointSolveJob` 增加 `split_mode?: "single_period" | "fortnight_split"`，扩展 `JointSolveWardResult` 增加 `week_index?: 1 | 2`、`period_start_date?: string`、`period_end_date?: string`；
  - 扩展 `SolvePreflightResponse.scope` 为 `"single" | "joint" | "joint_fortnight"`。
- `web/src/labels.ts`：
  - `APPROVAL_INVALIDATED_REASON_TEXT` 增加 `week1_dependency_changed: "第 1 周已发布版本已变更，需重新校验第 2 周"`，在 `ApprovalPanel` 中替代原始英文 `invalidated_reason` 展示。

### 4.2 `SmartSolveDrawer.tsx` & `smartSolveHelpers.ts`
- `smartSolveHelpers.ts` 新增纯函数 `matchFortnightWardPeriods(selectedWardIds, periodsByWard, anchorPeriod)`：
  - 要求 `anchorPeriod` 为 7 天未发布周期（第 1 周），在各选中病区中查找同起止日期的 `week1` 与紧邻连续 7 天（`w2.start_date == w1.end_date + 1 day` 且 `days === 7`）的未发布 `week2`，返回 `{ entries, missingWeek1WardIds, missingWeek2WardIds, publishedWardIds }`。
- `SmartSolveDrawer.tsx`：
  - Step 1 `dept_joint` 卡片内新增 `Radio.Group`（`data-testid="joint-split-mode"`）：
    - `single_period`（默认）：单周期大科联合求解（保持 S32 E2E 零变动）；
    - `fortnight_split`：`14 天联合求解 · 拆两周独立审批发布`（`data-testid="joint-split-fortnight"`）；
  - Step 2 `fortnight_split` 传 `{ split_mode: "fortnight_split", fortnight_wards, department_load_balance_enabled }` 至 `joint-solve-preflight`；
  - Step 3 完成后若 `jointJob.split_mode === "fortnight_split"`，按 `ward_id` 分组渲染**逐病区双周产物卡片**（`data-testid="joint-fortnight-ward-card-${wardId}"`），每张卡片并排/堆叠展示第 1 周与第 2 周的版本号、硬违规 `0`、采纳标签与独立跳转按钮（`data-testid="joint-switch-ward-${wardId}-w1"` / `-w2`）。

### 4.3 `Workbench.tsx`
- 在工作台状态条下方，当 `!isNurse && period?.week1_dependency_stale` 时渲染 `Alert`（`type="warning"`, `showIcon`, `data-testid="week1-dependency-stale-banner"`）：
  - 标题：`第 1 周依赖已变更，请重验`；
  - 说明：`第 1 周已发布版本已更新为第 ${period.current_week1_version} 版，当前第 2 周班表仍基于旧版本。请先重新校验后再送审或发布。`；
  - 操作按钮（`canWrite` 可见，`data-testid="revalidate-week1-dependency"`）：`基于第 1 周重新校验`，点击调用 `POST ${pbase}/rosters/revalidate-dependency`（传 `expected_version: period.roster_version`），成功后刷新 `reloadPeriods()` 与 `loadVersions()` 并弹出中文结果提示；
- 送审/审批/发布捕获 `409 WEEK1_DEPENDENCY_STALE` 时自动刷新 `reloadPeriods()` 与 `loadVersions()`；
- 不修改既有 `生成班表`/`重新生成` 按钮与 `RosterGrid.tsx` 虚拟滚动结构（200 人 `p95 <= 33ms` 零影响）。

---

## 5. 52 人（26+26）× 14 天全链端到端验证与截图设计

1. **后端全链验收脚本与 pytest**：
   - `tools/dev/verify_s33_icu52_fortnight_e2e.py`：启动隔离本地 PostgreSQL 集群（非 5432）、升级至 `0018`，构造合成 ICU 52 人（`ICU-A` 26 人 + `ICU-B` 26 人，标注 `source_kind="dev_synthetic_assumption"`, `synthetic_dev_fixture=true`）连续两周 7+7=14 天周期、跨区支援白名单、同自然月已有外部夜班基线与 48h 夜班间隔规则，经真实 FastAPI `TestClient` + 真实 `Worker.run_once()` 跑通全链：
     - `joint-solve-preflight` → `joint-solve-jobs (fortnight_split)` → Worker 拆出 4 张周版本（均 `hard_violations == 0`）→ 第 1 周审批与 PC 发布 → 护士端脱敏验证（仅见第 1 周、拒访第 2 周）→ 第 2 周引用第 1 周有效版本与自然月夜班审批发布 → 第 1 周解锁重发布触发第 2 周 `409 WEEK1_DEPENDENCY_STALE` → `revalidate-dependency` 恢复；
   - 落盘独立校验 JSON 产物至 `docs/results/s33-icu52-fortnight-e2e.json`。
2. **真实 Chrome 浏览器验收与截图**：
   - `web/e2e/s33-fortnight-split-publish.mjs` 接入 `web/e2e/run.mjs`（并支持独立运行），在 `1440×900` 桌面与 `390×844` 移动视口验证：
     - `SmartSolveDrawer` 选择 14 天拆两周模式 → 供需快检 → 发起联合求解 → 验证逐病区双周产物卡片；
     - 分别跳转第 1 周送审、审批、发布 → 切换护士账号验证仅见第 1 周脱敏班表且无未发布第 2 周泄露；
     - 第 1 周解锁改稿重发布 → 跳转第 2 周验证“第 1 周依赖已变更，请重验”中文横幅 → 点击重验后送审、审批、发布；
     - 落盘桌面与 390px 验收截图至 `docs/specs/S33-fortnight-split-weekly-publish/screenshots/`，断言零水平溢出、`0 console.error`、`0 pageerror`、`0 unexpected 4xx/5xx`。
