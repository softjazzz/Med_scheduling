# S31（2C）周审批、发布、工作台双胶囊交互与 30 人 × 7 天验收 — 任务清单

严格按 TDD（先写红灯测试，再写最小实现，最后绿灯回归）分 T1–T6 推进。

---

## T1：数据库迁移 `0016`、双层 RLS 与 S23 升级/降级演练同步（已完成）

- **绑定验收标准**：AC-01、AC-04、AC-08
- **交付内容**：
  - 新增 `api/src/nsched_api/migrations/versions/0016_s31_weekly_approval_publish.py`：`schedule_period.approval_required`、`roster_approval` 表（同租户/同病区复合 FK + `roster_approval_one_active_per_period` 部分唯一索引 + 筛选索引）、`roster_publication.approval_id`、双层 fail-closed RLS 策略（`SELECT` 严格角色白名单、`worker` 仅允许 `UPDATE` 置废）、`0016 -> 0015` 有状态降级守卫；
  - 更新 `api/src/nsched_api/db.py::tx_for_worker` 注入 `app.actor_role = 'worker'`；
  - 更新 `api/src/nsched_api/upgrade_preflight.py`（`HEAD_REVISION = "0016"`）与 `tools/dev/upgrade_rehearsal.py`（新增 `rehearsal_down_0016`）。
- **对应测试**：
  - `api/tests/test_s31_approval_rls_migration.py`（新建）：验证 `0016` 升级、跨租户/跨病区 FK 拒绝、`nsched_app` 直连 RLS（`nurse` 不可读、跨大科不可读写、同租户隔离）、`0016 -> 0015` 有数据时降级拒绝与无数据时无损降级；
  - 运行 `tools/dev/upgrade_rehearsal.py` 验证全链升级/恢复/降级通过。

## T2：按周审批状态机、版本并发防覆盖与发布幂等（后端核心，已完成）

- **绑定验收标准**：AC-01、AC-02、AC-03
- **交付内容**：
  - 新增 `api/src/nsched_api/domain/approvals.py` 实现 `derive_workflow_status`、`invalidate_active_approvals`、`submit_approval`、`withdraw_approval`、`decide_approval`；
  - 更新 `api/src/nsched_api/domain/publishing.py`：`check_publishable` 传入 `assignments` 贯通 S30 路线 A 校验；`publish` 实现三合一向后兼容门禁（`approval_required` / 活跃审批 / 多班需审批放行且未审批维持 `PUBLISH_MULTI_ASSIGNMENT_NOT_READY`）；
  - 更新 `api/src/nsched_api/routes/rosters.py` 与 `api/src/nsched_api/jobs.py::write_result`：班表保存、采纳或 worker 自动采纳新版本时同事务调用 `invalidate_active_approvals`（worker 侧 `actor_user_id=None`, `trace_id=f"job:{job['id']}"`）；
  - 更新 `api/src/nsched_api/routes/periods.py`：`PeriodCreate`/`PeriodPatch`/`period_out` 扩展 `approval_required`、`workflow_status`、`active_approval`（`nurse` 隔离防侧信道；`list_periods` 批量查活跃审批无 N+1）。
- **对应测试**：
  - `api/tests/test_s31_weekly_approval_publish.py`（新建）：覆盖 `draft -> pending_approval -> withdrawn -> draft -> pending_approval -> rejected -> draft -> pending_approval -> approved -> published` 全流转、违规阻断送审、审批期间编辑自动失效与旧版本拒绝覆盖、规则/请假漂移重校验、多班版本审批后成功发布、同键幂等重放（`Idempotent-Replayed: true`）、同键异体 `422`、异键重复发布 `409 ALREADY_PUBLISHED` 及多线程并发发布串行化仅 1 条 `roster_publication`；
  - 回归运行 `api/tests/test_publishing.py` 与 `api/tests/test_multi_assignment_publishing_guard.py` 确认 100% 零破坏。

## T3：五角色授权矩阵、PC 发布守卫、审批记录筛选与审计留痕（已完成）

- **绑定验收标准**：AC-04
- **交付内容**：
  - 更新 `api/src/nsched_api/auth.py` 新增 `can_submit_approval`、`can_decide_approval`、`can_publish_ward`；
  - 新增审批路由（可置于 `api/src/nsched_api/routes/approvals.py` 并注册至 `app.py`，或扩展 `routes/publishing.py`）：
    - `POST /wards/{ward_id}/periods/{period_id}/approvals/{submit, {id}/withdraw, {id}/approve, {id}/reject}`
    - `GET /wards/{ward_id}/periods/{period_id}/approvals`
    - `GET /approvals`（支持 `status`、`ward_id`、`period_id`、`decided_by`、`submitted_by`、`limit` 筛选）
  - `POST .../publish` 增加 `scheduler_specialist` `403 ROLE_FORBIDDEN` 与 `X-Client-Channel: mobile|miniprogram` `403 PUBLISH_PC_ONLY` 守卫；
  - 全量写入 `audit_event`（`roster.approval.{submit,withdraw,approve,reject,invalidate}` 与 `roster.publish`）。
- **对应测试**：
  - `api/tests/test_s31_approval_auth_filter.py`（新建）：五角色（`nurse`/`scheduler_specialist`/`head_nurse`/`dept_head_nurse`/`nursing_dept`）全矩阵权限与跨大科/跨租户隔离测试、移动端请求头发布拦截、`GET /approvals` 多维筛选与 `audit_event` 全量留痕断言。

## T4：单格候选班次 150ms 服务端合规评估接口（已完成）

- **绑定验收标准**：AC-06
- **交付内容**：
  - 在 `api/src/nsched_api/domain/workbench.py` 新增 `evaluate_cell_candidates(...)`，在 `api/src/nsched_api/routes/rosters.py` 新增 `POST /wards/{ward_id}/periods/{period_id}/rosters/cell-candidates`；
  - 支持单班与路线 A 多班/听班候选评估，返回每项 `{ shift_code, slot, compliant, hard_violations, reasons }` 与 `elapsed_ms`，严禁泄露孕哺敏感词。
- **对应测试**：
  - `api/tests/test_s31_cell_candidates.py`（新建）：验证 30 人 × 7 天单格评估返回准确 🟢/🔴 状态（含 48h 夜班间隔、月夜班上限、孕哺受限区间脱敏、同日听班白名单与跨午夜重叠），断言单次服务端耗时 `<= 150ms`、只读零误写。

## T5：前端工作台双胶囊、内联 Popover 合规绿点、草稿虚线框与审批面板（已完成）

- **绑定验收标准**：AC-05、AC-06、AC-08
- **交付内容**：
  - 更新 `web/src/api/types.ts`、`web/src/state/draft.ts`（扩展听班状态、Undo/Redo 与 `buildRosterPayload`）；
  - 更新 `web/src/components/RosterGrid.tsx` 与样式表：支持双胶囊 `.shift-pill.dual-pill`、仅听班 `.oncall-only-pill`、草稿虚线框 `.roster-surface[data-workflow-status="draft"]`，保持单班零多余 DOM 与 `ROW_HEIGHT = 41`；
  - 新建 `web/src/components/CellPopover.tsx`（保留 `.cell-editor` / `.shift-option` 选择器，无文本纯 CSS 合规圆点置于班次文本之后，独立 `.oncall-option` 听班按钮），并使 `Workbench.tsx` 即时校验 `/rosters/validate` 与保存共用 `buildRosterPayload`（监听 `draft.oncall`）；
  - 新建 `web/src/components/ApprovalPanel.tsx`（审批记录多维筛选抽屉）、扩展 `PeriodModal.tsx`（默认关闭的 `approval_required` 开关）并接入 `web/src/pages/Workbench.tsx`（四态徽标、按角色展示送审/撤回/审批/驳回/发布按钮、解除 `multiReadOnly` 锁）；
  - 更新 `web/src/pages/PrintView.tsx` 支持多班双胶囊清晰打印。
- **对应测试**：
  - `web/src/state/draft.test.ts`（扩展/新建 Vitest 单测）：验证主班 + 听班状态切换、Undo/Redo、多班载荷构建与 `canLegacySave` 兼容；
  - `web/src/components/RosterGrid.test.tsx` / `npm run build` / `npm test`：验证类型检查、双胶囊渲染与单班零回归。

## T6：30 人 × 7 天真实 Chrome 全流程验收与阶段二全量回归门禁（已完成）

- **绑定验收标准**：AC-07、AC-08
- **交付内容**：
  - 扩展 `tools/dev/e2e_env.py` 输出 `dept_head_nurse_token` 与 `specialist_token`（零改动既有字段）；
  - 新建 `web/e2e/s31-weekly-approval.mjs` 并接入 `web/e2e/run.mjs`，跑通 30 人 × 7 天全流程（配置 → 生成 → 双胶囊与 150ms 合规绿点编辑 → 即时校验 → 送审 → 审批中改稿失效防覆盖 → 重新送审 → 审批 → PC 发布 → 审批记录筛选 → 统计/打印视图），覆盖 `1440×900` 与 `390×844` 零溢出、0 console/pageerror；
  - 执行阶段二全量回归门禁（`engine` pytest + `api` pytest + `web` unit/build + `web/e2e/run.mjs` 含 `grid-200.mjs` `p95 <= 33ms` + S23 `upgrade_rehearsal.py`），产出 `docs/specs/S31-weekly-approval-publish-workbench/report.md`。
- **对应测试**：
  - `web/e2e/s31-weekly-approval.mjs` 与完整 `npm run e2e`；
  - 阶段二全量门禁报告归档。
