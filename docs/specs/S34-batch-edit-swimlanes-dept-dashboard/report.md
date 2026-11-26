# S34（4A）批量框选填班、按岗位泳道双视图、跨周复制三冲突策略与护理部三态进度看板 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-26
- **提交链**：
  - `8c59415`（`--mode docs`）：S34 规格三件套定稿与索引登记（独立审计 `0 P1 / 0 P2`，零数据库迁移复用 `0018`）
  - `4bfd966`（`--mode focused`）：T1–T3 零迁移后端（`batch-edit`、`copy-from-week`、`monthly` 与 `monthly/export.xlsx`、`department-progress` 与 `today-overview`），独立审计 `0 P1 / 0 P2`，54/54 回归通过
  - 本次提交（`--mode focused`）：T4–T6 前端批量框选/修饰键快捷、跨周复制弹窗、按组排序与按岗位泳道双视图、卡片外观自定义器、月视图与打印/导出、护理部三态进度看板与今日概览、真实 Chrome 桌面+390px 验收（全量 `run.mjs` 619/619 通过）及完成报告（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-08）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01**（批量区域编辑与跨周复制 API） | `domain/batch_ops.py` 与 `routes/rosters.py` 实现 `batch-edit`（仅操作 `slot="primary"` 无损保留非主班听班与合法跨区支援、3 冲突策略、`expected_version=0`、锁定格与已发布周期 `409 PERIOD_PUBLISHED` 强保护、置废活跃审批、记录 `depends_on_*`）与 `copy-from-week`（排除外部支援/主班外派、重绑/鉴权听班 `service_scope` 并重生成 `assignment_id`、跨月 `422 CROSS_MONTH_COPY_CONFIRM_REQUIRED`、`dry_run` 只读不写幂等表、`dry_run=false` 幂等与审计） | `api/tests/test_s34_batch_and_copy.py`（5/5） |
| **AC-02**（按月查看、月度汇总与月度 Excel 导出） | `domain/monthly.py` 实现自然月确定性周聚合与跨月裁剪、服务端出勤/夜班/工时汇总、`.xlsx` 双表与 JSON 100% 一致及草案水印、`nurse` `has_draft_weeks=false` 防侧信道与脱敏、零发布周导出 `403 ROSTER_NOT_PUBLISHED`、`roster.monthly_export` 审计 | `api/tests/test_s34_monthly_view.py`（3/3） |
| **AC-03**（护理部按大科三态进度看板与今日概览） | `domain/dashboard.py` 与 `routes/dashboard.py` 实现 `department-progress`（4 条批量 SQL、单周与按月木桶三态归并、可配置 `completion_rule`）与 `today-overview`（5 条批量 SQL、零 `solve_input` 查询），严格组织隔离、双层 RLS 与 `nurse` 403 | `api/tests/test_s34_dept_dashboard.py`（3/3） |
| **AC-04 / AC-06**（工作台批量框选、修饰键快捷与跨周复制弹窗） | `draft.ts` `applyBatchCells` 三策略单步撤销；`RosterGrid.tsx` 拖拽/`Shift+点击`框选、`Shift+拖拽`复制、`Alt+点击`清空、`L` 锁定、已发布周期前端双层拦截，严守 `ROW_HEIGHT = 41` 与单格单 `.shift-pill`；`CrossWeekCopyModal.tsx` 支持 `dry_run` 预览、跨月确认及 `previous_version > 0` `adopt` / `== 0` 写空 `cells`+`assignments: []` 分流撤销 | `web/src/state/draft.test.ts`（45/45 vitest）、`web/e2e/s34-batch-edit-dashboard.mjs`（28/28） |
| **AC-05 / AC-07**（按组排序、岗位泳道双视图、卡片自定义器、月视图与看板页） | 新增 `SwimlaneGrid.tsx`、`CardAppearancePopover.tsx`（`localStorage` 持久化）、`MonthlyRosterView.tsx`、`PrintMonthlyView.tsx`、`DeptDashboard.tsx`、`TodayOverview.tsx`；`App.tsx` 严保 `head_nurse` 侧边栏 8 项兼容 S25，`nursing_dept`/`dept_head_nurse` 展示 10 项，`nurse` 隐藏且 UI+API 双层 403 | `web/src/components/appearance.test.ts`、`web/e2e/s34-batch-edit-dashboard.mjs` |
| **AC-08**（真实 Chrome 桌面+390px 验收与 200 人滚动零退化） | `web/e2e/s34-batch-edit-dashboard.mjs`（28/28）已接入 `web/e2e/run.mjs`，全量 **619/619 checks PASSED**，其中 `grid-200.mjs` 桌面 `p95 = 16.8ms <= 33ms`，桌面 `1440×900` 与移动 `390×844` 均 0px 水平溢出、0 console/pageerror | `web/e2e/run.mjs`（619/619） |

## 2. 验证范围与未跑项说明

- **已执行并通过**：
  - `engine`：`ruff` + `pyright` 0 errors。
  - `api`：`ruff` + `pyright` 0 errors；零数据库迁移（`0018` head 不变）；`test_s34_*` + `test_s33_*` + `test_s32_*` + `test_s31_*` + `test_org_rls.py` + `test_ai.py`（54/54 通过）。
  - `web`：`tsc -b && vite build` 通过；`vitest` 7 files / 45/45 通过；真实 Chrome `s34-batch-edit-dashboard.mjs`（28/28）与全量 `run.mjs`（619/619，含 200 人滚动 `p95 = 16.8ms` 与 S22 63/63）通过。
- **未执行项（诚实声明）**：
  - 本切片采用 `--mode focused` 受控提交，未在本地重跑 `tools/check.ps1` 全量门禁（推送后由 GitHub Actions `.github/workflows/ci.yml` 4 路并行全量覆盖）。
  - 未推送 S34 新提交、未合入 `main`、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
