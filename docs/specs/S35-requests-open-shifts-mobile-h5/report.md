# S35（4B）申请审批、请假防撞、开放班认领、BCC 私发通知与门户 H5 脱敏视图 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-26
- **提交链**：
  - `8ffcae4`（`--mode docs`）：S35 规格三件套定稿与索引登记（独立审计 `0 P1 / 0 P2`）
  - `29f4c3f`（`--mode focused`）：T1–T5 全量后端（迁移 `0019` + `trg_open_shift_nurse_transition` 触发器 + S23 `0019` 同步、实名绑定与周四 5/6 条意愿锁、请假防撞与底线拦截、5 类申请与四态开放班防双抢、BCC 私发通知与门户 H5 脱敏接口），独立审计 `0 P1 / 0 P2`，98/98 测试通过
  - 本次提交（`--mode focused`）：T6 前端融合页面（请假防撞日历、5 类申请、开放班、BCC 通知铃铛、`#/mobile` 390px 门户 H5）、真实 Chrome 桌面+390px 验收（全量 `run.mjs` 645/645 通过）及完成报告（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-08）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01**（护士实名绑定、5/6 条意愿上限与周四 `Asia/Shanghai` 截止锁） | `domain/preferences.py`、`routes/me.py`（`POST /me/bind-staff` + `WardScope` 审计）与 `routes/periods.py`（护士分支 `load_period(lock=False)` + `pg_advisory_xact_lock` + `bump_period_requests_version`）；第 5 条通过/第 6 条 `422 PREFERENCE_LIMIT_EXCEEDED`、周四截止后 `409 PREFERENCE_DEADLINE_PASSED`、并发与幂等防超限 | `api/tests/test_s35_preferences_leave_guard.py`（3/3） |
| **AC-02**（5 类班表变更申请与按版本重校验审批） | `domain/change_requests.py` 与 `routes/change_requests.py` 支持 `roster_change`/`overtime_comp`/`shift_swap`/`oncall_swap`/`standalone_oncall`；`ensure_planned`、`roster_version >= 1`、版本漂移 `409 ROSTER_VERSION_DRIFT`、`overtime_comp` 免漂移/免 PC 通道限制、已发布周期审批强制 `require_pc_channel`（`403 PUBLISH_PC_ONLY`）与 `can_publish_ward`、`payload.service_scope` 结构与 UUID 校验防 500 | `api/tests/test_s35_change_requests_open_shifts.py`（2/2） |
| **AC-03**（请假同日防撞与禁休期/最小在岗底线拦截） | `domain/leave_coverage.py` 与 `routes/leave_coverage.py` 复用 `NON_COVERAGE_LABELS`，按人去重，`is_nurse=True` 仅读 `published_version` 杜绝未发布草稿在岗数侧信道且零孕哺泄露；命中禁休期返 `422 LEAVE_EMBARGO_BLOCKED`、跌破总人数/N3+/带教底线返 `422 LEAVE_MIN_ON_DUTY_BREACHED` | `api/tests/test_s35_preferences_leave_guard.py` |
| **AC-04**（四态开放班认领与并发防双抢） | `domain/open_shifts.py` 与 `routes/open_shifts.py` 实现 `open -> claimed -> approved -> closed`；`open_shift_active_slot_uniq` 映射 `409 OPEN_SHIFT_DUPLICATE`；并发认领原子唯一（`409 OPEN_SHIFT_ALREADY_CLAIMED`）；孕哺认领夜班审批拦截（`422 OPEN_SHIFT_RULE_VIOLATION`）；审批落盘自动关闭 | `api/tests/test_s35_change_requests_open_shifts.py` |
| **AC-05**（BCC 逐人私发通知） | `domain/notifications.py` 与 `routes/notifications.py` 在班表发布、审批结果、开放班确认及手动定向发送时逐人生成独立私发通知；`app_user` 查询显式带 `tenant_id` 过滤；收件人单人双层 fail-closed RLS 隔离，严禁泄露他人姓名/班次/敏感原因 | `api/tests/test_s35_bcc_mobile_h5.py`（2/2） |
| **AC-06**（迁移 `0019`、双层 RLS 与 S23 同步） | `0019_s35_requests_open_shifts_notifications.py` 新增 4 表与 `preference_deadline_at`、复合 FK、双层 fail-closed RLS（`open_shift` 护士双 `UPDATE` 策略 + `trg_open_shift_nurse_transition` 触发器）、`0019 -> 0018` 有状态降级守卫；`upgrade_preflight.py` 升至 `HEAD_REVISION="0019"`、`upgrade_rehearsal.py` 新增 `rehearsal_down_0019` | `api/tests/test_s35_migration_rls.py`（4/4）、`test_upgrade_preflight.py`（38/38）、`test_upgrade_rehearsal.py`（6/6） |
| **AC-07 / AC-08**（前端融合页面、门户 H5 `#/mobile` 与真实 Chrome 验收） | `client.ts` 在 `#/mobile` 自动注入 `X-Client-Channel: h5`；新增 `NotificationBell`、`LeaveConflictPanel`、`ChangeRequestsTab`、`OpenShiftsTab`、`MobilePortal`；`App.tsx` 严保 `head_nurse` PC 侧边栏 8 项兼容 S25；`#/mobile` 护士脱敏白名单、护士长隐藏发布按钮且移动通道直调发布强返 `403 PUBLISH_PC_ONLY`；全量 `web/e2e/run.mjs` **645/645 checks PASSED**（200 人 `p95 = 18.30ms <= 33ms`） | `vitest`（46/46）、`web/e2e/s35-requests-mobile-h5.mjs`（26/26）、`web/e2e/run.mjs`（645/645） |

## 2. 验证范围与未跑项说明

- **已执行并通过**：
  - `engine`：`ruff` + `pyright` 0 errors。
  - `api`：`ruff` + `pyright` 0 errors；11 套联跑测试 98/98 通过（含 S35 全部 4 套件、S23 `0019` 预检/演练、`org_rls`、`ai`）。
  - `web`：`tsc -b && vite build` 通过；`vitest` 7 files / 46/46 通过；真实 Chrome `s35-requests-mobile-h5.mjs`（26/26）与全量 `run.mjs`（645/645，含 200 人滚动 `p95 = 18.30ms` 与 S22 63/63）通过。
- **未执行项（诚实声明）**：
  - 本切片采用 `--mode focused` 受控提交，未在本地重跑 `tools/check.ps1` 全量门禁（推送后由 GitHub Actions `.github/workflows/ci.yml` 4 路并行全量覆盖）。
  - 未推送 S35 新提交、未合入 `main`、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
