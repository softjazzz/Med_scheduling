# S31（2C）周审批、发布、工作台双胶囊交互与 30 人 × 7 天验收 — 技术方案

本方案仅写 S31 增量设计；全局架构引用 `docs/design/` 与 `docs/specs/S26`、`S27`、`S29`、`S30`。

---

## 1. 数据库迁移 `0016_s31_weekly_approval_publish.py`

### 1.1 新增与变更对象（`revises = "0015"`）

1. **补充同租户复合唯一键**（支撑跨表同租户/同病区复合外键）：
   ```sql
   ALTER TABLE schedule_period
       ADD CONSTRAINT schedule_period_tenant_ward_id_key UNIQUE (tenant_id, ward_id, id);
   ALTER TABLE roster_version
       ADD CONSTRAINT roster_version_tenant_period_ver_key UNIQUE (tenant_id, period_id, version);
   ```
2. **扩展 `schedule_period`**：
   ```sql
   ALTER TABLE schedule_period
       ADD COLUMN approval_required boolean NOT NULL DEFAULT false;
   ```
3. **新增 `roster_approval` 表**：
   ```sql
   CREATE TABLE roster_approval (
       id uuid PRIMARY KEY,
       tenant_id uuid NOT NULL REFERENCES tenant (id),
       ward_id uuid NOT NULL,
       period_id uuid NOT NULL,
       roster_version integer NOT NULL CHECK (roster_version >= 1),
       rule_set_version integer NOT NULL,
       config_version integer NOT NULL,
       requests_version integer NOT NULL,
       status text NOT NULL CHECK (
           status IN ('pending_approval', 'approved', 'rejected', 'withdrawn', 'invalidated')
       ),
       submitted_by uuid NOT NULL,
       submitted_at timestamptz NOT NULL DEFAULT now(),
       submit_note text,
       decided_by uuid,
       decided_at timestamptz,
       decision_note text,
       invalidated_reason text,
       invalidated_at timestamptz,
       version integer NOT NULL DEFAULT 1,
       UNIQUE (tenant_id, id),
       FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
       FOREIGN KEY (tenant_id, ward_id, period_id) REFERENCES schedule_period (tenant_id, ward_id, id),
       FOREIGN KEY (tenant_id, period_id, roster_version) REFERENCES roster_version (tenant_id, period_id, version),
       FOREIGN KEY (tenant_id, submitted_by) REFERENCES app_user (tenant_id, id),
       FOREIGN KEY (tenant_id, decided_by) REFERENCES app_user (tenant_id, id)
   );

   -- 每个排班周期同时至多允许 1 条活跃（待审批或已审批）记录
   CREATE UNIQUE INDEX roster_approval_one_active_per_period
       ON roster_approval (period_id)
       WHERE status IN ('pending_approval', 'approved');

   CREATE INDEX roster_approval_filter_idx
       ON roster_approval (tenant_id, ward_id, status, submitted_at DESC);

   CREATE INDEX roster_approval_period_idx
       ON roster_approval (tenant_id, period_id, submitted_at DESC);

   CREATE INDEX roster_approval_decided_by_idx
       ON roster_approval (tenant_id, decided_by, status)
       WHERE decided_by IS NOT NULL;
   ```
4. **扩展 `roster_publication`**：
   ```sql
   ALTER TABLE roster_publication
       ADD COLUMN approval_id uuid,
       ADD CONSTRAINT roster_publication_tenant_approval_fkey
           FOREIGN KEY (tenant_id, approval_id) REFERENCES roster_approval (tenant_id, id);
   ```

### 1.2 双层 Fail-Closed RLS 策略与 Worker 上下文

在 `api/src/nsched_api/db.py::tx_for_worker` 中显式注入 `SET LOCAL app.actor_role = 'worker'`（未注入上下文时仍为空串 `''`，保持严格 fail-closed）。`roster_approval` 策略如下：

```sql
ALTER TABLE roster_approval ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON roster_approval TO nsched_app;
-- 严禁 GRANT DELETE：审批历史不可物理删除

CREATE POLICY org_roster_approval_select ON roster_approval FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (
                app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(app_read_ward_ids())
            )
            OR app_actor_role() = 'worker'
        )
    );

CREATE POLICY org_roster_approval_insert ON roster_approval FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_roster_approval_update ON roster_approval FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            (
                app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(app_write_ward_ids())
            )
            OR (
                app_actor_role() = 'worker'
                AND status IN ('pending_approval', 'approved')
            )
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (
                app_actor_role() IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(app_write_ward_ids())
            )
            OR (
                app_actor_role() = 'worker'
                AND status = 'invalidated'
            )
        )
    );
```

- `SELECT` 使用严格角色白名单，同时拦截 `'nurse'` 与空角色 `''`；
- `worker` 禁止 `INSERT`，且 `UPDATE` 仅能将活跃审批（`pending_approval`/`approved`）置为 `invalidated`，绝无审批通过或驳回权限。

### 1.3 S23 降级守卫与演练同步

- `0016 -> 0015` `downgrade()` 入口执行有状态保护检查：
  ```sql
  IF EXISTS (SELECT 1 FROM roster_approval)
     OR EXISTS (SELECT 1 FROM schedule_period WHERE approval_required)
     OR EXISTS (SELECT 1 FROM roster_publication WHERE approval_id IS NOT NULL)
  THEN
      RAISE EXCEPTION 'Cannot downgrade 0016->0015 while weekly approval data exists';
  END IF;
  ```
  仅在全部为空时删除 `roster_publication.approval_id`、`roster_approval` 表、`schedule_period.approval_required` 与新增复合唯一约束。
- 同步更新：
  - `api/src/nsched_api/upgrade_preflight.py`：`HEAD_REVISION = "0016"`，`REVISIONS` 纳入 `"0015"` 与 `HEAD_REVISION`；
  - `tools/dev/upgrade_rehearsal.py`：在 `refuse_downgrades()` 中新增 `rehearsal_down_0016`（写入合成 `schedule_period` + `roster_version` + `roster_approval` 后验证 `downgrade("0016" -> "0015")` 被拒且原行完好保留）。

---

## 2. 后端领域层与 API 契约

### 2.1 权限辅助（`api/src/nsched_api/auth.py`）

在 `Principal` 增加四个清晰方法（复用 `write_ward_ids` / `read_ward_ids`）：
- `can_submit_approval(ward_id) -> bool`: `self.role in {"head_nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept"} and ward_id in self.write_ward_ids`
- `can_decide_approval(ward_id) -> bool`: `self.role in {"dept_head_nurse", "nursing_dept"} and ward_id in self.write_ward_ids`
- `can_publish_ward(ward_id) -> bool`: `self.role in {"head_nurse", "dept_head_nurse", "nursing_dept"} and ward_id in self.write_ward_ids`
- PC 通道守卫：检查请求头 `X-Client-Channel`（忽略大小写）；若值属于 `{"mobile", "miniprogram", "h5", "wechat_miniprogram"}`，发布接口直接抛出 `403 PUBLISH_PC_ONLY`（`"排班发布仅支持 PC 端操作"`）。未传该请求头或值为 `pc`/`web` 时放行，保证既有 API/浏览器测试 100% 兼容。

### 2.2 审批状态机领域模块（新增 `api/src/nsched_api/domain/approvals.py`）

核心函数（均在调用方开启的 `db.tx_for_scope(scope)` 事务内执行，调用前已锁 `lock_config` 与 `load_period(..., lock=True)`）：

1. **`derive_workflow_status(period, active_approval, *, is_nurse=False)`**：
   - 若 `is_nurse=True`：不读取 `roster_approval`，固定返回 `"published"`（当 `period["published_version"] is not None`）或 `"draft"`（否则），彻底封堵管理层草稿侧信道；
   - 管理侧：若 `period["published_version"] is not None and period["published_version"] == period["roster_version"]` → `"published"`；
   - 否则若 `active_approval` 存在且 `active_approval["roster_version"] == period["roster_version"]`：
     - `status == "pending_approval"` → `"pending_approval"`；
     - `status == "approved"` → `"approved"`；
   - 否则 → `"draft"`。
   - `list_periods` 对管理侧采用单条批量查询 `SELECT ... FROM roster_approval WHERE period_id = ANY(%s) AND status IN ('pending_approval', 'approved')` 杜绝 N+1。
2. **`invalidate_active_approvals(conn, *, tenant_id, ward_id, period_id, reason, actor_user_id=None, trace_id=None, request=None, scope=None)`**：
   - 不强依赖 HTTP `Request`/`WardScope`；
   - 在 `routes/rosters.py`（`save_manual_version`、`adopt_version`）中传 `request`/`scope` 复用 `audit.record`；
   - 在 `api/src/nsched_api/jobs.py::write_result`（`adopted = move_head(...)` 返回 `True` 后）调用，传 `actor_user_id=None`、`trace_id=f"job:{job['id']}"`，直接向 `audit_event` 写入 `"roster.approval.invalidate"` 记录；
   - 执行 `UPDATE roster_approval SET status = 'invalidated', invalidated_reason = %s, invalidated_at = now(), version = version + 1 WHERE period_id = %s AND status IN ('pending_approval', 'approved') RETURNING id, roster_version`。
3. **`submit_approval(conn, request, scope, period, expected_version, note)`**：
   - 校验权限 `can_submit_approval`（否则 `403 ROLE_FORBIDDEN`）；
   - 校验 `period["roster_version"] == expected_version`（否则 `409 VERSION_CONFLICT`）；
   - 校验 `expected_version >= 1`（否则 `409 NO_ROSTER`）且 `period["published_version"] != expected_version`（否则 `409 ALREADY_PUBLISHED`）；
   - 校验当前周期无 `pending_approval`/`approved` 记录（否则 `409 APPROVAL_ALREADY_ACTIVE`）；
   - 加载 `row = load_version(conn, period["id"], expected_version)`，执行全量 `check_publishable(conn, scope.ward_id, period, row)`（传入 `assignments=row.get("assignments")`，违规返 `422 PUBLISH_BLOCKED`）；
   - 读取当前 `ward.rule_set_version`、`ward.config_version` 与 `period["requests_version"]`，插入 `roster_approval(status='pending_approval')` 并写 `audit_event("roster.approval.submit")`。
4. **`withdraw_approval(conn, request, scope, period, approval_id, expected_version, note)`**：
   - 校验权限 `can_submit_approval`；
   - 锁定 `roster_approval` 行，校验 `status == 'pending_approval'`（否则 `409 APPROVAL_STATE_CONFLICT`）、`approval.roster_version == expected_version` 且 `period.roster_version == expected_version`（否则 `409 VERSION_CONFLICT`）；
   - 更新为 `status='withdrawn'`，写 `audit_event("roster.approval.withdraw")`。
5. **`decide_approval(conn, request, scope, period, approval_id, decision, expected_version, note)`**：
   - 校验权限 `can_decide_approval`（仅 `dept_head_nurse`/`nursing_dept`，其余返 `403 ROLE_FORBIDDEN`）；
   - 锁定 `roster_approval` 行：
     - 若 `status == 'invalidated'` → `409 APPROVAL_INVALIDATED`；
     - 若 `status != 'pending_approval'` → `409 APPROVAL_STATE_CONFLICT`；
     - 若 `period["roster_version"] != expected_version` 或 `approval["roster_version"] != expected_version` → `409 VERSION_CONFLICT`（附 `current_version=period["roster_version"]`）；
   - 若 `decision == "approve"`：
     - **先**重新执行全量 `check_publishable(conn, scope.ward_id, period, row)`（含完整 `assignments`、跨层级治理开关与孕哺窗口）；若有硬违规 → `422 PUBLISH_BLOCKED`；
     - **再**比对当前 `ward.rule_set_version`、`ward.config_version`、`period["requests_version"]` 与审批单快照；若任一变化 → `409 APPROVAL_STALE_REVALIDATE_REQUIRED`；
     - 更新为 `status='approved'`, `decided_by`, `decided_at=now()`, `decision_note=note`，写 `audit_event("roster.approval.approve")`。
   - 若 `decision == "reject"`：
     - 校验 `note` 非空去空白；更新为 `status='rejected'`, `decided_by`, `decided_at=now()`, `decision_note=note`，写 `audit_event("roster.approval.reject")`。

### 2.3 发布门禁与向后兼容（`api/src/nsched_api/domain/publishing.py`）

改造 `check_publishable` 与 `publish`：
1. **`check_publishable(conn, ward_id, period, row)`**：
   - 改为接受版本行 `row`（或同时兼容传 `cells` + 可选 `assignments`），调用 `validation(problem, cells_to_roster(row["cells"], period["start_date"]), assignments=row.get("assignments"))`，完整覆盖 S30 路线 A 约束。
2. **`publish(...)` 门禁顺序**：
   - 检查 PC 通道与角色 `scope.principal.can_publish_ward(scope.ward_id)`（`scheduler_specialist` 返 `403 ROLE_FORBIDDEN`）；
   - 检查 `period["roster_version"] == expected_head`（`409 VERSION_CONFLICT`）与 `period["published_version"] == version`（`409 ALREADY_PUBLISHED`）；
   - 加载 `row`、`prev_row` 与当前周期的 `latest_approval`（按 `submitted_at DESC` 取最新针对 `version` 的记录，以及当前活跃审批记录 `active_approval`）；
   - 判断是否已获有效审批 `approved_record`（`status == 'approved'` 且 `roster_version == version`）；
   - **三分支门禁（100% 兼容 S08/S10/S22/S25/S26 及发布后换班/修复）**：
     1. 若 `_row_is_multi(row) or (prev_row is not None and _row_is_multi(prev_row))`：
        - 若无有效 `approved_record` → 保持返回 `422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`；
        - 若有有效 `approved_record` → **放行进入后续校验**；
     2. 否则（纯单班）：若属于发布后换班或缺岗修复（`prev_row is not None and row["source"] in ("swap", "repair")`）→ 沿用 S10/S22 变更授权 + 全量校验直接发布（不因 `approval_required=true` 阻塞 `POST .../swaps` 与缺岗修复发布）；
     3. 否则（纯单班首次发布或手工解锁改稿）：若 `period["approval_required"]` 为真，或存在 `active_approval` 且其 `status == 'pending_approval'`，或针对该 `version` 的最新审批记录为 `rejected`：
        - 若无有效 `approved_record` → 返回 `409 APPROVAL_REQUIRED`（`"该排班周期需审批通过后方可发布"`）；
     4. 否则（纯单班 + `approval_required=false` + 未送审）：沿用既有直接发布行为；
   - 执行 `check_change_authorization`；
   - **先**执行全量 `check_publishable(conn, scope.ward_id, period, row)`（硬违规必返 `422 PUBLISH_BLOCKED`）；
   - **再**在存在 `approved_record` 时核对当前 `ward.rule_set_version`/`config_version`/`period.requests_version` 与 `approved_record` 一致，若漂移 → `409 APPROVAL_STALE_REVALIDATE_REQUIRED`；
   - 写入 `roster_publication`（写入 `approval_id = approved_record["id"] if approved_record else None`），更新 `schedule_period.published_version = version`，写 `audit_event("roster.publish")`。

### 2.4 API 路由汇总

| 方法与路径 | 鉴权 | 说明 |
|---|---|---|
| `POST /api/v1/wards/{ward_id}/periods` | `WriteScope` + `Idempotency-Key` | `PeriodCreate` 新增可选字段 `approval_required: bool = False`；`period_out` 新增 `approval_required`、`workflow_status`、`active_approval`（`nurse` 视图隐藏 `active_approval` 详情仅返 `workflow_status`） |
| `PATCH /api/v1/wards/{ward_id}/periods/{period_id}` | `WriteScope` + `Idempotency-Key` | `PeriodPatch` 支持可选更新 `approval_required`（保持既有 `holidays` 必填向后兼容，或允许单独传 `holidays` / `approval_required`） |
| `POST /api/v1/wards/{ward_id}/periods/{period_id}/approvals/submit` | `WriteScope` + `Idempotency-Key` | 送审 `{ expected_version, note? }` → `201` |
| `POST /api/v1/wards/{ward_id}/periods/{period_id}/approvals/{approval_id}/withdraw` | `WriteScope` + `Idempotency-Key` | 撤回送审 `{ expected_version, note? }` → `200` |
| `POST /api/v1/wards/{ward_id}/periods/{period_id}/approvals/{approval_id}/approve` | `WriteScope`（内部校验 `dept_head_nurse`/`nursing_dept`）+ `Idempotency-Key` | 审批通过 `{ expected_version, note? }` → `200` |
| `POST /api/v1/wards/{ward_id}/periods/{period_id}/approvals/{approval_id}/reject` | `WriteScope`（内部校验 `dept_head_nurse`/`nursing_dept`）+ `Idempotency-Key` | 审批驳回 `{ expected_version, note }` → `200` |
| `GET /api/v1/wards/{ward_id}/periods/{period_id}/approvals` | `ManagerReadScope` | 查询单周期审批流水 |
| `GET /api/v1/approvals` | `CurrentTenantScope`（`nurse` 返 `403`） | 跨病区审批记录筛选，支持 `status`、`ward_id`、`period_id`、`decided_by`、`submitted_by`、`limit` |
| `POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/cell-candidates` | `WriteScope` | 单格候选班次实时合规评估 `{ base_version, staff, date, cells?, assignments? }` → `200 { staff, date, elapsed_ms, options: [...] }` |

### 2.5 单格候选班次实时合规评估设计（`cell-candidates`）

- 仅针对单个 `(staff, date)` 评估病区活跃班种（主班选项 + 听班槽位选项 `standby` / `oncall_tier2` / `oncall_tier3`）；
- 单次事务仅 `build(conn, ward_id, period)` 构建一次 `ValidatedProblem`，复用同一 `problem` 与基线 `roster`/`assignments`：
  - 对每个候选主班代码，仅浅拷贝变更 `(staff, date)` 单键调用 `evaluate` / `evaluate_schedule`，收集涉及该 `(staff, date)` 或新增的硬违规，归并可读原因（≤3 条，且严禁泄露孕哺敏感词）；
  - 对每个候选听班班种，按 S26/S30 路线 A 校验当前主班 + 该听班组合是否合法（同日白名单 + 跨午夜时段不重叠 + 资格/受限区间）；
- 记录服务端耗时 `elapsed_ms`；30 人 × 7 天单次请求目标 `< 50ms`，端到端含防抖满足 `<= 150ms`。

---

## 3. 前端架构与性能优化

### 3.1 状态模型升级（`web/src/state/draft.ts`）与即时校验贯通

- 扩展 `Snapshot` 为 `{ cells: Cells; oncall: Record<string, OncallEntry[]>; locks: ReadonlySet<string> }`（键 `staff|date` 存同日非主班听班列表），`Draft` 同步暴露 `oncall` 与 `hasMultiAssignments`；
- 新增纯函数：`setCellOncall(draft, staff, date, slot, shiftCode | null, serviceScope)`、`buildRosterPayload(draft, roster, wardId)`：
  - 若 `draft` 含非主班听班或 `roster.has_multi_assignments` 为真，构建完整 `assignments` 数组（同时保留 `cells` 一致投影），否则仅发 `cells`（保障既有单班请求体 100% 不变）；
- **`Workbench.tsx` 即时校验贯通**：即时校验 `useEffect` 同时依赖 `draft.cells` 与 `draft.oncall`，与保存共用 `buildRosterPayload(draft, roster, session.ward.id)` 发送至 `POST .../rosters/validate`，确保附加/变更听班后网格实时高亮听班与跨午夜违规；
- 撤销/重做（`undo`/`redo`）与 `changedCells` 同时跟踪主班与听班变更；
- 保留 `canLegacySave` 导出以确保既有单元测试零破坏。

### 3.2 组件拆分与渲染性能

1. **`web/src/components/RosterGrid.tsx`**：
   - 新增可选 props：`oncallByCell?: Record<string, OncallEntry[]>`、`workflowStatus?: WorkflowStatus`；
   - **纯单班零开销**：当某格无 `oncallByCell[key]` 时，DOM 结构与当前 100% 一致（单个 `<span className="shift-pill">`），不增加节点数，保持 `ROW_HEIGHT = 41` 与 `VirtualRow` `memo`，确保 `grid-200.mjs` `p95 <= 33ms` 零退化；
   - **双胶囊渲染**：当某格同时有主班与听班时，渲染 `<span className="shift-pill dual-pill" data-primary-code={value} data-oncall-code={oc.shift_code} data-oncall-slot={oc.slot}><span className="pill-primary">{value}</span><span className="pill-divider">|</span><span className="pill-oncall">{oc.shift_code}</span></span>`；仅听班时渲染 `.shift-pill.oncall-only-pill`；
   - **草稿虚线框**：在 `.roster-surface` 上挂载 `data-workflow-status={workflowStatus}`，通过纯 CSS 规则 `.roster-surface[data-workflow-status="draft"] .grid-scroll` 与 `.grid-cell.changed` 呈现清晰虚线框样式。
2. **`web/src/components/CellPopover.tsx`（新建）**：
   - 保留 `className="cell-editor"`、`role="dialog"`、`aria-label="选择班次"` 与 `.shift-option` 按钮结构，保证既有 E2E 选择器 100% 兼容；
   - 挂载时异步调用 `POST .../rosters/cell-candidates`（带 `AbortController` + 序号守卫），在每个 `.shift-option` 的 `{s.code} {s.display_name}` **之后**渲染无文本纯 CSS 圆点 `<span className="compliance-dot ok|violated" aria-hidden="true" />`（悬停 `title` 显示违规原因），严格保证 `.shift-option` 文本前缀与 `^${code} ` 正则 100% 兼容（零 Emoji 前缀）；
   - 下方「同日附加听班」区域使用独立按钮类名 `.oncall-option`（绝不混入 `.shift-option`），列示病区可用的听班/备班班种及清除按钮，点击即时更新草稿并保留 Popover 以便连续微调或按 `Escape`/点外部关闭。
3. **`web/src/components/ApprovalPanel.tsx`（新建）** 与 **`web/src/components/PeriodModal.tsx`**：
   - `ApprovalPanel.tsx` 提供「审批记录」抽屉/面板（从工作台工具栏按钮打开），对接 `GET /api/v1/approvals`，支持按状态（`全部/待审批/已审批/已驳回/已撤回/已失效`）、病区、周期、审批人筛选；
   - `PeriodModal.tsx` 增加默认关闭的可选开关「需要审批后发布」（`approval_required`，默认 `false`），便于纯 UI 创建审批门禁周期而不影响既有 `PeriodModal` 测试；
   - 在工作台工具栏按角色与 `workflow_status` 条件展示：「送审」、「撤回送审」、「审批通过」、「驳回（带原因输入弹窗）」与「发布」按钮；
   - 保留既有 `.status-line`、`.version-stamp`、`发布` 按钮文案与确认框逻辑（非审批门禁下既有单班 E2E 零变化）。
4. **`web/src/pages/PrintView.tsx`**：
   - 支持渲染含双胶囊的班表单元格（`assignments` 存在非主班时以 `主班 / 听班` 清晰排版），确保已发布打印视图无草案水印且数据与服务端完全一致。

---

## 4. 30 人 × 7 天端到端验收设计

- **`tools/dev/e2e_env.py`**：在不修改任何既有输出字段的前提下，新增 `dept_head_nurse_token`（所属大科含演示病区）与 `specialist_token`（演示病区写权），并保留 30 人演示病区。
- **`web/e2e/s31-weekly-approval.mjs`（新建并接入 `web/e2e/run.mjs`）**：
  - 使用 30 人演示病区 + 备班班种 `SB` 创建 `approval_required=true` 的 7 天周期；
  - 全程通过真实 Chrome + 公开 UI 操作完成：生成求解 → 打开格内 Popover 验证 🟢/🔴 合规点 → 附加备班形成双胶囊 → 校验草稿虚线框与即时校验 → 保存并送审 → 模拟审批期间改稿验证原审批失效 → 重新送审 → 切换 `dept_head_nurse` 审批通过 → PC 发布 → 打开审批记录面板验证状态/审批人筛选 → 验证统计页签与打印视图（无草案水印）→ 在 `1440×900` 与 `390×844` 双视口断言零水平溢出、0 console error、0 pageerror。
