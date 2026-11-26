# S34（4A）批量框选填班、按岗位泳道双视图、跨周复制三冲突策略与护理部三态进度看板 — 技术方案

本方案增量引用 [系统架构](../../design/architecture.md)、[数据模型](../../design/data-model.md)、[S27 组织与双层 RLS 方案](../S27-org-staff-authorization/plan.md)、[S31 周审批发布方案](../S31-weekly-approval-publish-workbench/plan.md) 及 [S33 14 天拆两周方案](../S33-fortnight-split-weekly-publish/plan.md)，仅描述 S34 增量。

---

## 1. 零迁移论证（不新增 `0019`）

经逐项核对现有 `0018` 表结构与 PostgreSQL RLS 策略，S34 全部 8 项验收标准均可**零迁移**实现：

| 业务能力 | 复用的既有表 / 机制 | 无需迁移的依据 |
|---|---|---|
| 批量区域编辑（AC-01） | `schedule_period`、`roster_version`、`roster_approval`、`solve_input`、`audit_event`、`idempotency_key` | 每次批量写入沿用不可变版本追加（`insert_version` + `move_head` + `invalidate_active_approvals` + `audit.record`），锁表复用 `parent.locks`。 |
| 跨周复制与跨病区授权（AC-01 / AC-06） | 同上 + `user_org_scope.allow_cross_ward_copy`、`resolve_user_org_scopes().cross_ward_copy_ward_ids` | S27 `0013` 已内置 `allow_cross_ward_copy` 列与 `Principal.cross_ward_copy_ward_ids` 字段，直接复用无需改表。 |
| 按月聚合与月度导出（AC-02） | `schedule_period`、`roster_version`、`solve_input`、`staff`、`shift_type`、`audit_event` | 纯只读聚合查询 + 内存生成 `.xlsx` + 既有 `audit_event` 记账。 |
| 护理部三态进度看板与今日概览（AC-03） | `site`、`department`、`ward`、`ward_site`、`schedule_period`、`roster_version`、`roster_approval`、`period_request`、`shift_type` | 纯只读批量查询，复用 `db.tx_for_principal(principal)` 既有 24 表双层 fail-closed RLS。 |
| 按组排序与卡片外观自定义器（AC-05） | `staff.labels`（已有文本数组） + 浏览器 `localStorage` | 护理分组直接从 `staff.labels` 解析（`group:*` 或 `*组`），外观偏好按 AC-05 存前端 `localStorage`。 |

**结论**：保持 Alembic `HEAD_REVISION = "0018"`，S23 升级预检与恢复演练零扰动。

---

## 2. 后端模块化设计与 API 契约

### 2.1 模块划分

- 新增 `api/src/nsched_api/domain/batch_ops.py`：批量区域编辑、跨周复制三冲突策略计算、锁定格过滤、跨月检测与 `assignments` 规范化合并（严守 S05 AC-09，绝不引入或调用 `save_rule_set(`）。
- 新增 `api/src/nsched_api/domain/monthly.py`：自然月周周期聚合、日期裁剪、权威版本选取（管理角色优先发布版回退草稿、`nurse` 仅发布版且脱敏）、服务端月度出勤/夜班/工时汇总及 `.xlsx` 导出（双工作表）。
- 新增 `api/src/nsched_api/domain/dashboard.py`：护理部按大科三态进度聚合（防 N+1 批量 SQL）与今日概览聚合。
- 新增 `api/src/nsched_api/routes/dashboard.py`：注册 `/dashboard/department-progress` 与 `/dashboard/today-overview` 并挂载至 `app.py`。
- 扩展 `api/src/nsched_api/routes/rosters.py`：新增 `POST .../rosters/batch-edit`、`POST .../rosters/copy-from-week`、`GET /wards/{ward_id}/rosters/monthly`、`GET /wards/{ward_id}/rosters/monthly/export.xlsx`。

### 2.2 批量区域编辑 API（AC-01）

- **路径**：`POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/batch-edit`
- **鉴权与并发**：`WriteScope`；当 `dry_run == True` 时以只读事务 `db.tx_for_scope(scope)` 执行，**不要求也不写入 `idempotency_key` 与 `audit_event`**；当 `dry_run == False` 时强制 `Idempotency-Key` 走 `run_write` + `lock_config(conn, scope.ward_id)` + `load_period(..., lock=True)`。
- **请求体（`extra="forbid"`）**：
  ```json
  {
    "expected_version": 1,
    "action": "fill",
    "shift_code": "A",
    "strategy": "skip_filled",
    "cells": [{"staff": "N01", "date": "2026-11-02"}],
    "dry_run": false,
    "note": "批量排白班"
  }
  ```
- **核心校验与保护顺序**：
  1. `ensure_planned(period)` → 导入历史周期返回 `409 PERIOD_IMPORTED`。
  2. `if period["published_version"] is not None:` → 返回 `409 PERIOD_PUBLISHED`（已发布周期禁止批量覆写）。
  3. `if period["roster_version"] != body.expected_version:` → 返回 `409 VERSION_CONFLICT`（附 `current_version`）。
  4. 当 `expected_version == 0` 时，`parent = None`，`locked_set = set()`，基于本病区在册人员初始化空网格 `{code: [""] * len(dates)}` 并在 `applied_count > 0` 时创建第 1 版；当 `expected_version > 0` 时加载 `parent = load_version(conn, period_id, expected_version)`。
  5. 校验 `action == "fill"` 时 `shift_code` 必为本病区未归档班种（`422 SHIFT_INVALID`）；`action == "clear"` 时 `shift_code` 须为 `None`。
  6. 校验 `cells` 中全部 `staff` 属于病区在册/当前班表人员、`date` 在 `[period.start_date, period.end_date]` 内（`422 CELLS_INVALID`），按 `(staff, date)` 去重。
  7. 从服务端 `parent["locks"]` 构建锁定集合 `locked_set = {(l["staff"], l["date"])}`。`batch-edit` **仅操作 `slot == "primary"`**：无论 `action == "fill"` 还是 `action == "clear"`，均无损保留所有格（含目标格）的非主班听班记录（`standby` / `oncall_tier2` / `oncall_tier3`）与既有合法跨区支援记录。遍历目标格：
     - 若 `(staff, date) in locked_set` → 跳过，计入 `skipped_locked`；
     - 否则按 `strategy` 判定：
       - `override`：始终写入（`fill` 写入 `shift_code`，`clear` 置 `""`）；
       - `skip_filled`：若当前主班为工作班（`shift_by_code[cur].state == "work"`）或该格存在非主班听班，则跳过并计入 `skipped_filled`；
       - `empty_only`：仅当 `cur == ""` 且该格无任何非主班听班时才写入（若 `action == "clear"`，纯空白格无可清除，跳过计入 `skipped_filled`）；
     - 若目标值与当前值相同，计入 `unchanged_count`。
  8. 若 `body.dry_run` 为 `True`，直接返回 `200` 预览统计（不写库、不记审计、不写幂等表）。
  9. 若 `applied_count == 0`，返回 `200`（`no_op: true, version: null`），不创建新版本、不失效审批。
  10. 若 `applied_count > 0`：
      - 基于 `parent` 构造规范 `assignments`（仅更新目标格的 `primary` 槽位，原样保留全部非主班听班及目标周既有合法 `joint_solve` 跨区支援记录）与投影 `cells`；
      - 调用 `build` + `store_input` + `validation(...)` 获取最新 `hard_violations`；
      - 调用 `insert_version`（继承 `parent["locks"]`，计算 `cell_sources`，解析 `resolve_prev_week_dependency`）+ `move_head` + `invalidate_active_approvals` + `audit.record("roster.batch_edit", ...)`；
      - 返回 `201`：`{version, no_op: false, hard_violations, publishable, applied_count, skipped_locked_count, skipped_filled_count, unchanged_count, skipped_locked}`。

### 2.3 跨周复制 API（AC-01 / AC-06）

- **路径**：`POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/copy-from-week`
- **鉴权与幂等**：
  - 当 `dry_run == True` 时以只读事务执行，不要求/不写 `idempotency_key` 与 `audit_event`；当 `dry_run == False` 时强制 `Idempotency-Key` 走 `run_write`。
  - 目标病区：`WriteScope`（`ward_id in principal.write_ward_ids`，`nurse` 403）。
  - 源病区：`src_ward_id = body.source_ward_id or scope.ward_id`：
    - 若 `src_ward_id != scope.ward_id`（跨病区复制）：
      - 先校验 `src_ward_id in scope.principal.read_ward_ids`（跨租户或无读权 → `403 WARD_FORBIDDEN`）；
      - `scheduler_specialist`：必须同时满足 `scope.ward_id in scope.principal.cross_ward_copy_ward_ids` 且 `src_ward_id in scope.principal.cross_ward_copy_ward_ids`（否则 `403 CROSS_WARD_COPY_FORBIDDEN`）；
      - `head_nurse`：必须同时拥有源病区读权与目标病区写权，且同大科或具备 `cross_ward_copy_ward_ids`（否则 `403 CROSS_WARD_COPY_FORBIDDEN`）；
      - `dept_head_nurse` / `nursing_dept`：校验 `src_ward_id in scope.principal.read_ward_ids` 且 `scope.ward_id in scope.principal.write_ward_ids`（跨租户或越出其组织范围已由上步 `403 WARD_FORBIDDEN` / `WriteScope` 拦截）。
- **请求体（`extra="forbid"`）**：
  ```json
  {
    "expected_version": 0,
    "source_period_id": "...",
    "source_ward_id": null,
    "source_version": null,
    "strategy": "empty_only",
    "allow_cross_month": false,
    "include_oncall": false,
    "dry_run": false,
    "note": "复制上周模板"
  }
  ```
- **周对齐、跨月边界、跨区支援排除与听班 `service_scope` 重绑**：
  - `source_period_id == period_id` → `422 COPY_SAME_PERIOD`；
  - 目标周期 `ensure_planned` + `published_version IS NULL`（`409 PERIOD_PUBLISHED`）+ `expected_version` 校验（`expected_version == 0` 视作空网格）；
  - 源周期须有有效版本（默认 `coalesce(published_version, roster_version)`；若无 → `409 SOURCE_NO_ROSTER`）；
  - 源周与目标周天数必须相等且 `<= 14`（常规为 7 天周周期，不等 → `422 COPY_PERIOD_LENGTH_MISMATCH`）；
  - **跨区支援排除**：从源版本提取记录时，显式排除 `is_external_support == True` 以及主班外派记录（`slot == "primary"` 且 `service_scope.level == "ward"` 且 `service_scope.id != str(src_ward_id)`），防止将历史联合求解支援关系带入新周或触发 `FORBIDDEN_EXTERNAL_SUPPORT`。
  - **听班 `include_oncall == True` 的 `service_scope` 重绑与鉴权**：
    - `standby`：统一重绑 `service_scope = {"level": "ward", "id": str(scope.ward_id)}`；
    - `oncall_tier2` / `oncall_tier3`：按目标病区拓扑（`ward_topology(conn, scope.ward_id)`）映射并经 `scope.principal.can_use_service_scope(scope.ward_id, level, scope_uuid, ...)` 校验；若无权限或源范围不属于目标病区组织树，则跳过并计入 `skipped_forbidden_scope_count`；
    - 所有复制出的安排记录（主班与听班）均重生成全新 `assignment_id = str(uuid7())`，绝不复用源周 `assignment_id`。
  - **跨月判定**：`source_months = sorted({d.strftime("%Y-%m") for d in source_dates})`，`target_months = sorted({d.strftime("%Y-%m") for d in target_dates})`；若 `source_months != target_months` 记 `cross_month = True`；
    - 当 `dry_run=False` 且 `cross_month=True` 且 `allow_cross_month=False` 时，返回 `422 CROSS_MONTH_COPY_CONFIRM_REQUIRED`（`errors` 附源/目标月份）；
    - `dry_run=True` 时总是返回 `200` 预览，含 `cross_month`, `source_months`, `target_months`, `affected_count`, `skipped_locked_count`, `skipped_filled_count`, `skipped_unmatched_staff_count`, `skipped_unknown_shift_count`, `skipped_forbidden_scope_count`, `skipped_locked`。
  - **执行与撤销分流**：`dry_run=False` 且 `applied_count > 0` 时落不可变新版本、跑全量 `validation(...)`、失效原活跃审批、记录 `audit.record("roster.copy_from_week", ...)`，返回 `201`（含 `previous_version: body.expected_version`）。前端「撤销本次复制」按 `previous_version` 分流：
    - `previous_version > 0`：调用 `POST .../rosters/{previous_version}/adopt` 回切原版本；
    - `previous_version == 0`：通过 `POST .../rosters` 写入新的空白版本清空还原（遵循宪法 §3.3 历史不可变，绝不调用不存在的 `adopt(0)`）。

### 2.4 按月查看、汇总与导出 API（AC-02）

- **聚合口径（`domain/monthly.py::build_monthly_roster`）**：
  1. 解析 `month`（`YYYY-MM`）得到 `month_start`、`month_end` 及 `dates = [month_start .. month_end]`。
  2. 单条 SQL 批量查出该病区所有 `start_date <= month_end AND end_date >= month_start` 的 `schedule_period`、对应权威 `roster_version`（`nurse`：`v.version = p.published_version`；非 `nurse`：`v.version = coalesce(p.published_version, p.roster_version)`）、`solve_input.problem` 及活跃 `roster_approval`，按 `(p.origin = 'planned') DESC, (p.published_version IS NOT NULL) DESC, p.start_date ASC, p.id ASC` 确定性排序。
  3. 逐周期将 `cells`、`assignments`（非主班听班）与 `holidays` 严格裁剪到 `d ∈ [month_start, month_end]`；若存在日期落入已发布周则该日标记来源为发布版，否则草案版。
  4. **服务端月度汇总**：对每名人员逐日依据该日所属周版本的 `solve_input.problem.shift_types`（含冻结版班种 `state`、`counts_as_work_day`、`counts_as_rest_day`、`is_night`、`paid_minutes` / `segments` 排班时长）累加 `work_days`、`rest_days`、`nights`、`weekends`、`holidays`、`paid_minutes`（`nurse` 视图替换为 `scheduled_minutes`）及 `shift_counts`，同时统计每日工作班人数 `day_counts[iso][shift_code]`。
  5. **`nurse` 防侧信道与脱敏**：
     - 顶层 `has_draft_weeks` 恒为 `False`（绝不泄露未发布草稿周存在）；
     - `periods[]` 仅含已发布周，且剥离 `hard_violations`、`note`、`active_approval`、`week1_dependency_stale`、`workflow_status`（仅保留 `id`, `start_date`, `end_date`, `version`, `published: true`）；
     - 人员响应不含 `paid_minutes`、手机号、孕哺、工号等敏感字段。
  6. **Excel 导出（`export_monthly_workbook`）**：
     - 直接接收 `build_monthly_roster(...)` 的返回结构；
     - 若 `scope.principal.is_nurse` 且 `len(monthly["periods"]) == 0`（该月无任何已发布周）→ 返回 `403 ROSTER_NOT_PUBLISHED`（"该月份暂无已发布班表可导出"）；
     - Sheet 1「月度排班表」：与周导出同风格，含草案水印（当 `has_draft_weeks=True` 或任一周期 `hard_violations > 0`）；
     - Sheet 2「月度汇总」：列 `姓名 / 代号 / 工时（或排班工时）/ 上班天数 / 休息天数 / 夜班 / 周末上班 / 节假日上班 / 各班种次数`，数值 100% 取自 `staff_summary`；
     - 同事务写入 `audit.record("roster.monthly_export", "ward", str(ward_id), {"month": month, "draft": draft})`。

### 2.5 护理部三态进度看板与今日概览 API（AC-03）

- **路由**：
  - `GET /api/v1/dashboard/department-progress`
  - `GET /api/v1/dashboard/today-overview`
- **权限与组织隔离**：
  - `if scope.principal.is_nurse: raise ApiError(403, "ROLE_FORBIDDEN", ...)`；
  - 若请求显式携带 `campus_id` 且不在 `scope.principal.read_campus_ids`（或对应院区无任何可读病区）→ `403 ORG_SCOPE_FORBIDDEN`；
  - 若请求显式携带 `department_id` 且不在 `scope.principal.read_department_ids` → `403 ORG_SCOPE_FORBIDDEN`；
  - 所有 SQL 在 `db.tx_for_scope(scope)` 内执行，叠加 PostgreSQL 双层 fail-closed RLS。
- **防 N+1 批量查询（恒定 `<= 6` 条 SQL）**：
  - **进度看板**（4 条 SQL）：
    1. `SELECT id, code, name FROM site ORDER BY code`
    2. `SELECT id, campus_id, code, name FROM department ORDER BY code`
    3. `SELECT w.id, w.department_id, w.code, w.name, array_agg(ws.site_id) FROM ward w LEFT JOIN ward_site ws ... WHERE w.id = ANY(%s) GROUP BY w.id`
    4. 一次性查出全部目标病区与 `[range_start, range_end]` 重叠的 `planned` `schedule_period`、`LEFT JOIN roster_approval`（仅 `status IN ('pending_approval', 'approved')`）与最新 head `roster_version`（`hard_violations`, `depends_on_*`）。
  - **三态归并规则（单周 & 按月多周木桶口径）**：
    - 单周期三态映射：
      - `published`：`raw_status == "published"`；
      - `pending_approval`：`raw_status == "pending_approval"`，或在默认 `completion_rule == "published_only"` 下的 `raw_status == "approved"`（单列 `approved_pending_publish_count` 透明披露）；
      - `draft`：无周期 / 无班表 / `raw_status == "draft"`；
    - **`granularity == "month"` 单病区多周归并（木桶口径）**：
      - 收集该病区所有与 `[month_start, month_end]` 重叠的 `planned` 周期，按 `start_date ASC` 排列并在病区节点附 `periods[]` 明细；
      - 若无重叠周期或任一周三态为 `draft` → 该病区月度三态为 `draft`；
      - 否则若任一周三态为 `pending_approval` → 该病区月度三态为 `pending_approval`；
      - 否则（全部重叠周均为 `published`）→ 该病区月度三态为 `published`；
    - `completed_count`：`published_count`（当 `completion_rule == "published_only"`）或 `published_count + approved_pending_publish_count`（当 `completion_rule == "approved_or_published"`）。
  - **今日概览**（5 条批量 SQL，严防 N+1，不查询或解析 `solve_input`）：
    1. 组织树（院区/大科/可读病区，复用组织批量查询）；
    2. 覆盖 `target_date` 的 `schedule_period` + 权威 `roster_version`（`v.version = coalesce(p.published_version, p.roster_version)`，取 `cells`, `assignments`, `hard_violations`，同时返回 `has_roster`, `published`, `is_draft`, `workflow_status`）；
    3. 目标病区全部在用 `shift_type`（`ward_id, code, state, is_night, tags`）；
    4. 目标病区活跃 `pending_approval` 审批计数（`GROUP BY ward_id`）；
    5. 覆盖 `target_date` 的有效请假 `period_request` 计数（`kind = 'leave' AND withdrawn_at IS NULL AND start_date <= target_date AND end_date >= target_date`，`GROUP BY ward_id`）。
    - **内存精确指标公式**：
      - `on_duty_count`：当日主班 `state == "work"` 的本病区人数；
      - `night_count`：当日主班 `is_night == True` 的本病区人数；
      - `oncall_count`：当日 `assignments` 中 `slot != "primary"` 的听班记录数；
      - `rest_count`：当日主班 `state == "rest"` 的本病区人数；
      - `leave_count`：SQL #5 聚合的当日有效请假数；
      - `shortage_count`：直接取权威 `roster_version.hard_violations`（预计算整数，零 `solve_input` 查询；若 `has_roster == False` 则为 `0`）；
      - `pending_approvals_count`：SQL #4 聚合的待审批数；
      - `action_needed_count`：`pending_approvals_count + (1 if not published else 0) + (1 if shortage_count > 0 else 0)`。

---

## 3. 前端架构与性能零退化设计

### 3.1 `RosterGrid.tsx` 虚拟滚动零退化守卫（AC-04 / AC-05 / AC-08）

为确保 `grid-200.mjs`（200 人 × 31 天，桌面 `p95 <= 33ms`）与 `aurora-workbench.mjs`（S25 UI4 像素/字体/单格单 `.shift-pill`）100% 零退化：

1. **行高守卫**：默认 `density = "comfortable"` 时严格保持 `ROW_HEIGHT = 41`；仅当用户在卡片外观自定义器主动切换为 `compact` 时变为 `34`。
2. **单格单 `.shift-pill` 守卫**：禁止在 `.grid-cell` 内增加第二个 `.shift-pill`；同组同班/错开标识采用单元格 `data-group-sync` 属性与轻量伪元素/边框色表达，不增加额外 DOM 节点或玻璃模糊效果。
3. **拖拽框选零抖动**：
   - 使用 `useRef` 保存 `dragOrigin: { rowIndex, colIndex }` 与 `lastHoverKey`；
   - `onMouseEnter` 仅在处于拖拽态且 `cellKey !== lastHoverKey` 时更新矩形范围状态 `batchRange: { r0, r1, c0, c1 }`；普通鼠标移动（非拖拽）**零状态更新、零重渲染**；
   - `VirtualRow` 保持 `memo` 包裹，传入轻量的 `batchRange`（或 `rowBatchRange: [c0, c1] | null`，只对位于选区内的行变化！），确保未选中行在拖拽和滚动时零额外开销。
4. **单击、修饰键与已发布周期双层保护共存**：
   - `mousedown` 记录起点，若 `mouseup` 与起点相同且未发生跨格拖拽：
     - `Shift + Click`：扩展矩形选区，不打开 `CellPopover`；
     - `Alt + Click`：若 `period.published_version !== null` 则拦截并提示“已发布周期禁止批量快捷修改，请单击格子填写解锁理由”；否则若可编辑且未锁定，直接清除该格主班，不打开 `CellPopover`；
     - 普通单击：沿用既有 `onCellClick` 打开 `CellPopover`（与 S25/S31 100% 一致）。
   - `Shift + 拖拽`：若 `period.published_version !== null` 则拦截并提示需单格解锁；否则若起点格有主班代码，释放时将起点班次复制到矩形内全部未锁定格（单步可撤销）。
   - `BatchActionBar` 与 `CrossWeekCopyModal` 入口在 `period.published_version !== null` 时均为禁用态并提示“已发布周期受强保护，禁止批量覆写或跨周复制”，与服务端 `409 PERIOD_PUBLISHED` 双层对齐。

### 3.2 `draft.ts` 批量原子变更

新增纯函数 `applyBatchCells(d: Draft, targets: readonly { staff: string; index: number }[], action: "fill" | "clear", shiftCode: string, strategy: ConflictStrategy, shifts: ReadonlyMap<string, ShiftType>): { draft: Draft; applied: number; skippedLocked: number; skippedFilled: number }`：
- 一次性生成新 `Snapshot` 并压入 `d.past`（单个 Undo/Redo 步骤即可撤销或重做整批框选填班！）；
- 本地锁定校验与三冲突策略与服务端 `batch_ops.py` 100% 同口径；随后自动触发既有 150ms 防抖服务端 `POST .../rosters/validate`。

### 3.3 新增组件与页面拆分

| 文件 | 职责 |
|---|---|
| `web/src/components/BatchActionBar.tsx` | 浮动批量操作条（仅当 `selectedCount >= 2` 时渲染）：选中格数、班种选择、三策略选择、批量填班/清除、撤销/重做、清除选区。 |
| `web/src/components/CrossWeekCopyModal.tsx` | 跨周复制弹窗：源病区/源周期选择、三冲突策略、`dry_run` 实时预览、跨月显式确认、执行与触发一键撤销横幅。 |
| `web/src/components/SwimlaneGrid.tsx` | 按岗位/班次泳道视图：按工作班种 + 休息 + 听班岗位分行，每日格内展示在岗人员紧凑胶囊与人数徽章，点击成员打开编辑。 |
| `web/src/components/CardAppearancePopover.tsx` | 卡片外观自定义器 Popover：密度（舒适/紧凑）、工时列显隐、分组标签显隐，持久化至 `localStorage("nsched.workbench.appearance.v1")`。 |
| `web/src/components/MonthlyRosterView.tsx` | 工作台月度只读聚合视图：月份选择器、包含周次（已发布/草案）状态标签、月度排班矩阵、服务端月度汇总、导出月度 Excel 与打开月度打印。 |
| `web/src/pages/PrintMonthlyView.tsx` | 月度打印页（`#/print-monthly/<wardId>/<month>`），复用 `GET .../rosters/monthly` 与草案水印规则。 |
| `web/src/pages/DeptDashboard.tsx` | 护理部按大科三态进度看板页（`#/dept-dashboard`）：周/月粒度、院区/大科/状态筛选、三态进度条、点击病区直达工作台。 |
| `web/src/pages/TodayOverview.tsx` | 今日概览页（`#/today`）：日期/院区/大科筛选、当日在岗/听班/休假/缺口/待审批/待处理 KPI 与病区跳转表。 |

### 3.4 角色导航与 S25 兼容性

- `App.tsx` 中 `PAGES` 保持既有 8 项不变；
- 为 `nursing_dept` 与 `dept_head_nurse` 动态追加侧边栏菜单项：`今日概览`（`today`）与 `护理部看板`（`dept-dashboard`）；
- `head_nurse` 与 `scheduler_specialist` 的 `.app-sider .ant-menu-item` 严格保持 **8 项**（100% 通过 `aurora-workbench.mjs` line 35 断言），并在 `.app-header`（`.ward-select` 右侧）提供轻量按钮「今日概览」跳转 `#/today`；
- `nurse` 隐藏上述入口，直接访问 `#/dept-dashboard` 或 `#/today` 时显示 403 `Result`。

---

## 4. 验证与门禁计划

1. **后端自动化测试（pytest + 隔离 PostgreSQL 18）**：
   - `api/tests/test_s34_batch_and_copy.py`：AC-01 全部正反例（3 策略正交、锁定格不可覆盖、已发布周期 409、跨月拦截与确认放行、专员 `write_ward_ids`/`cross_ward_copy_ward_ids` 越权 403、`nurse` 403、多班不丢班、幂等与乐观锁、审计记录、静态断言无新增 `save_rule_set(`）。
   - `api/tests/test_s34_monthly_view.py`：AC-02 全部正反例（跨月周裁剪、发布优先与草案标识、服务端月汇总与 `.xlsx` 单元格 100% 一致、`nurse` 仅可见发布周与 `scheduled_minutes` 脱敏、审计记录）。
   - `api/tests/test_s34_dept_dashboard.py`：AC-03 全部正反例（三态进度与可配置 `completion_rule`、院区/大科/状态筛选、组织范围与 RLS 隔离、越权筛选 403、`nurse` 403、防 N+1 SQL 计数断言、今日概览各指标校验）。
2. **前端单元测试（Vitest）**：
   - `web/src/state/draft.test.ts` 扩展批量 `applyBatchCells` 三策略 + 锁定跳过 + 单步 Undo/Redo 测试；
   - `web/src/components/appearance.test.ts` 覆盖分组提取、同组同班/错开判定与 `localStorage` 外观配置读写。
3. **真实 Chrome E2E（`1440×900` + `390×844`）**：
   - 新增 `web/e2e/s34-batch-edit-dashboard.mjs` 接入 `web/e2e/run.mjs`；
   - 串行跑通 `npm run build && npm run e2e`（含 `grid-200.mjs` `p95 <= 33ms`、`aurora-workbench.mjs` 与全部既有 591 项检查）。
