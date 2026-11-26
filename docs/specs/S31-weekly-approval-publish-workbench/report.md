# S31（2C）周审批、发布、工作台双胶囊交互与 30 人 × 7 天验收 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-25
- **提交链**：
  - `ce83374`（`--mode docs`）：S31 规格三件套定稿与索引登记（独立审计 `0 P1 / 0 P2`）
  - `bb4ba03`（`--mode focused`）：T1–T4 迁移 `0016`、周审批/发布状态机、版本并发防覆盖、发布幂等、五角色权限与 PC 守卫、150ms `cell-candidates` 合规评估与 S23 `0016` 同步（独立审计 `0 P1 / 0 P2`，90/90 目标测试全绿）
  - 本次提交（**`--mode full`，阶段二 2A+2B+2C 全量门禁收口**）：T5–T6 前端双胶囊 Popover、150ms 纯 CSS 合规绿点、草稿虚线框、周审批抽屉、30 人 × 7 天真实 Chrome 全流程验收与阶段二全量门禁收口（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-08）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01**（按周审批与发布状态机） | 迁移 `0016_s31_weekly_approval_publish.py` 新增 `schedule_period.approval_required`、`roster_approval`（同租户/同病区复合 FK + `roster_approval_one_active_per_period` 部分唯一索引）与 `roster_publication.approval_id`；实现 `draft -> pending_approval -> withdrawn/rejected/approved -> published` 全流转，并保持无审批直接发布向后兼容 | `api/tests/test_s31_weekly_approval_publish.py`、`test_publishing.py`、`test_multi_assignment_publishing_guard.py` |
| **AC-02**（审批期间变更重校验与版本并发守卫） | 审批通过与发布统一先执行全量 `check_publishable`（硬违规返 `422 PUBLISH_BLOCKED`），再校验 `rule_set_version`/`config_version`/`requests_version` 漂移（返 `409 APPROVAL_STALE_REVALIDATE_REQUIRED`）；手工保存、版本采纳与 `jobs.py::write_result` worker 自动采纳均同事务原子置废活跃审批并写 `audit_event` | `api/tests/test_s31_weekly_approval_publish.py`、`web/e2e/s31-weekly-approval.mjs` |
| **AC-03**（发布幂等与防重复生效） | 同 `Idempotency-Key` 重放返回 `Idempotent-Replayed: true` 且不产生双发布；同键异体返 `422`；异键重复发布返 `409 ALREADY_PUBLISHED`；并发发布串行化仅落 1 条 `roster_publication` | `api/tests/test_s31_weekly_approval_publish.py` |
| **AC-04**（五角色授权、PC 守卫、审批筛选与 RLS） | `auth.py`/`routes/approvals.py`/`domain/publishing.py` 落实五角色矩阵（`scheduler_specialist` 发布返 `403 ROLE_FORBIDDEN`，`X-Client-Channel: mobile|miniprogram` 返 `403 PUBLISH_PC_ONLY`）；`0016` 双层 fail-closed RLS（`SELECT` 严格角色白名单、`worker` 仅放行同病区活跃记录置废）；`is_nurse` 周期查询不碰 `roster_approval` 防侧信道；`GET /approvals` 多维筛选与全量 `audit_event` 留痕；S23 `HEAD_REVISION="0016"` 与 `0016 -> 0015` 降级守卫 | `api/tests/test_s31_approval_rls_migration.py`、`test_s31_approval_auth_filter.py`、`test_upgrade_preflight.py`（34/34）、`test_upgrade_rehearsal.py`（6/6） |
| **AC-05**（工作台双胶囊与内联 Popover） | `draft.ts` 扩展听班状态/Undo/Redo/`buildRosterPayload`；`RosterGrid.tsx` 支持 `.shift-pill.dual-pill`、`.oncall-only-pill`，保持单班零多余 DOM 与 `ROW_HEIGHT = 41`；`CellPopover.tsx` 保留 `.cell-editor`/`.shift-option` 选择器与独立 `.oncall-option`；`PrintView.tsx` 支持双胶囊清晰打印 | `web/src/state/draft.test.ts`（28/28 vitest）、`web/e2e/s31-weekly-approval.mjs`、`web/e2e/run.mjs`（561/561） |
| **AC-06**（150ms 合规绿点与草稿虚线框） | `POST /wards/{ward_id}/periods/{period_id}/rosters/cell-candidates` 单次构建问题只读评估，孕哺原因脱敏；前端在班次文本后渲染无文本纯 CSS `.compliance-dot.ok|violated`；草稿态渲染 `.roster-surface[data-workflow-status="draft"]` 虚线框；`/rosters/validate` 同步监听 `draft.oncall` | `api/tests/test_s31_cell_candidates.py`（30×7 `<= 150ms`）、`web/e2e/s31-weekly-approval.mjs`（实测 `21.28ms` / `28.24ms`） |
| **AC-07**（30 人 × 7 天真实 Chrome 全流程验收） | `web/e2e/s31-weekly-approval.mjs` 完整跑通配置 → 生成求解 → 双胶囊与合规绿点编辑 → 即时校验 → 送审 → 审批中改稿 409 防覆盖 → 重新送审 → 审批 → PC 发布 → 审批记录筛选 → 统计/打印视图，覆盖 `1440×900` 与 `390×844` 零溢出、0 console/pageerror | `web/e2e/s31-weekly-approval.mjs`（25/25 passed） |
| **AC-08**（阶段二 2A+2B+2C 全量门禁收口） | 本次提交通过 `tools/commit-checked.sh --mode full`（`tools/check.ps1`），涵盖全量 `engine`、`api`、`web`（`tsc -b`、`vitest`、`vite build`、`run.mjs` 561 项含 `grid-200.mjs` `p95 <= 33ms`）与 WSL `DSH-Ubuntu-D` harness 全量通过 | 见本次提交 `Check-Scope: full` 门禁实跑记录 |

## 2. 边界声明

- 所有自动排班与审批流均由人工确认后生效，硬约束零妥协，仅覆盖护理排班。
- 未推送远程仓库、未合入主分支、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
