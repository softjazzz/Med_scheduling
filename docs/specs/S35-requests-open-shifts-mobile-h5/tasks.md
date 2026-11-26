# S35（4B）申请审批、请假防撞、开放班认领、BCC 私发通知与门户 H5 脱敏视图 — 任务清单

每项任务严格遵循「先写失败测试（红）→ 最小实现（绿）→ 回归验证」的 TDD 流程，且严守 S05 AC-09 不越界调用 `save_rule_set(`。

---

## T1：迁移 `0019`、双层 RLS、有状态降级守卫与 S23 同步（已完成）
- **绑定 AC**：AC-06
- **目标文件**：
  - `api/src/nsched_api/migrations/versions/0019_s35_requests_open_shifts_notifications.py`
  - `api/src/nsched_api/upgrade_preflight.py`
  - `tools/dev/upgrade_rehearsal.py`
  - `api/tests/test_s35_migration_rls.py`（新增）
  - 既有 `api/tests/test_upgrade_preflight.py` 等断言 `HEAD_REVISION` 的测试同步至 `"0019"`
- **TDD 要点**：
  1. 先写失败测试验证 4 张新表（`schedule_change_request`、`ward_leave_coverage_rule`、`open_shift`、`bcc_notification`）与 `schedule_period.preference_deadline_at`、复合 FK、部分唯一索引、双层 fail-closed RLS（含 `bcc_notification` 收件人单人隔离与 `period_request` 护士本人意愿策略）、`bump_period_requests_version` / `bind_self_staff` 函数及 `0019 -> 0018` 有状态降级拒绝；
  2. 实现迁移 `0019` 并同步 `upgrade_preflight.py`（`HEAD_REVISION = "0019"`）与 `upgrade_rehearsal.py`（新增 `rehearsal_down_0019` 并调整 `rehearsal_down_0018` 先无状态降级）；
  3. 运行 `pytest api/tests/test_s35_migration_rls.py` 与 `tools/dev/upgrade_rehearsal.py` 验证全绿。

## T2：护士实名绑定、本人意愿 5 条上限与周四 `Asia/Shanghai` 截止锁（已完成）
- **绑定 AC**：AC-01
- **目标文件**：
  - `api/src/nsched_api/domain/preferences.py`（新增）
  - `api/src/nsched_api/routes/me.py`
  - `api/src/nsched_api/routes/periods.py`
  - `api/tests/test_s35_preferences_leave_guard.py`（新增，意愿与实名绑定部分）
- **TDD 要点**：
  1. 先写红灯用例覆盖：未绑定护士被拒 `403 STAFF_BINDING_REQUIRED`、实名绑定成功/身份不匹配 `422`/重复绑定 `409`、护士越权代他人提意愿或提请假 `403`、第 5 条通过/第 6 条 `422 PREFERENCE_LIMIT_EXCEEDED`/撤回释放、周四 `24:00 Asia/Shanghai` 截止前允许与截止后 `409 PREFERENCE_DEADLINE_PASSED`、多路并发提交与 `Idempotency-Key` 幂等防超限；
  2. 实现 `effective_preference_deadline`、`pg_advisory_xact_lock` 串行计数、`bump_period_requests_version` 调用与 `POST /me/bind-staff`；
  3. 复跑 `pytest api/tests/test_s35_preferences_leave_guard.py` 验证全绿。

## T3：请假同日防撞查询与禁休期/最小在岗底线拦截（已完成）
- **绑定 AC**：AC-03
- **目标文件**：
  - `api/src/nsched_api/domain/leave_coverage.py`（新增）
  - `api/src/nsched_api/routes/leave_coverage.py`（新增）
  - `api/src/nsched_api/routes/periods.py`（请假提交接入底线拦截）
  - `api/src/nsched_api/app.py`（注册路由）
  - `api/tests/test_s35_preferences_leave_guard.py`（同日防撞与拦截部分）
- **TDD 要点**：
  1. 先写红灯用例覆盖：禁休期与最小在岗底线规则 CRUD 及 `nurse` 写 `403`；只读同日防撞接口对管理角色返回明细、对 `nurse` 仅返脱敏计数；提交请假命中禁休期返 `422 LEAVE_EMBARGO_BLOCKED`、跌破总人数/N3+/带教底线返 `422 LEAVE_MIN_ON_DUTY_BREACHED` 且附冲突日期与中文原因；
  2. 实现 `evaluate_leave_conflicts` 与 `enforce_leave_coverage_rules` 并接入 `create_request`；
  3. 复跑 `pytest api/tests/test_s35_preferences_leave_guard.py` 验证全绿。

## T4：5 类班表变更申请审批与四态开放班认领（已完成）
- **绑定 AC**：AC-02、AC-04
- **目标文件**：
  - `api/src/nsched_api/domain/change_requests.py`（新增）
  - `api/src/nsched_api/routes/change_requests.py`（新增）
  - `api/src/nsched_api/domain/open_shifts.py`（新增）
  - `api/src/nsched_api/routes/open_shifts.py`（新增）
  - `api/src/nsched_api/app.py`（注册路由）
  - `api/tests/test_s35_change_requests_open_shifts.py`（新增）
- **TDD 要点**：
  1. 先写红灯用例覆盖：5 类申请（`roster_change`、`overtime_comp`、`shift_swap`、`oncall_swap`、`standalone_oncall`）提交/筛选/撤回/驳回/审批通过、`ensure_planned` 拒绝导入周期、`roster_version=0` 返 `409 NO_ROSTER`、版本漂移 `409 ROSTER_VERSION_DRIFT`、`overtime_comp` 免漂移校验、已发布周期审批强制 `require_pc_channel`（`403 PUBLISH_PC_ONLY`）与 `can_publish_ward`（专员 `403 ROLE_FORBIDDEN`）、硬规则违规 `422 CHANGE_RULE_VIOLATION`、听班 `service_scope` 鉴权与 `audit_event` 留痕；四态开放班（`open/claimed/approved/closed`）重复槽位映射 `409 OPEN_SHIFT_DUPLICATE`、认领与撤回、并发认领原子唯一不双抢（`409 OPEN_SHIFT_ALREADY_CLAIMED`）、孕哺人员认领夜班审批强拦截（`422 OPEN_SHIFT_RULE_VIOLATION`）、审批通过按版本重校验落盘并自动关闭；
  2. 实现两套领域服务与路由（严格保持固定锁序、复用 `check_publishable` 与 `raise_if_week1_dependency_stale`）；
  3. 复跑 `pytest api/tests/test_s35_change_requests_open_shifts.py` 验证全绿。

## T5：BCC 逐人私发通知与门户 H5 脱敏后端接口（已完成）
- **绑定 AC**：AC-05、AC-07（后端契约部分）
- **目标文件**：
  - `api/src/nsched_api/domain/notifications.py`（新增）
  - `api/src/nsched_api/routes/notifications.py`（新增）
  - `api/src/nsched_api/routes/mobile.py`（新增）
  - `api/src/nsched_api/domain/publishing.py`（发布触发 BCC 通知）
  - `api/src/nsched_api/domain/change_requests.py` & `domain/open_shifts.py`（审批触发 BCC 通知）
  - `api/src/nsched_api/app.py`（注册路由）
  - `api/tests/test_s35_bcc_mobile_h5.py`（新增）
- **TDD 要点**：
  1. 先写红灯用例覆盖：班表发布/申请审批/开放班确认及手动定向发送（含越界 `recipient_staff_ids` 返 `422` 与未绑定跳过统计 `sent_count`/`skipped_unbound_count`）生成逐人独立 BCC 通知，断言护士 A 通知不含护士 B 姓名/班次/敏感原因，验证双层 RLS 阻断跨人/跨租户读取与标已读；验证 `GET /api/v1/mobile/.../roster` 所有角色均不含薪酬/`paid_minutes` 且护士严格执行脱敏白名单（排除能级/职称/工号/手机号/`locks`/`note`），验证 `X-Client-Channel: h5` / `mobile` / `miniprogram` 直调发布 API（及已发布周期的变更/开放班审批 API）强返 `403 PUBLISH_PC_ONLY`；
  2. 实现 BCC 分发与收件箱接口、门户 H5 脱敏视图接口并接入发布与审批链路；
  3. 复跑 `pytest api/tests/test_s35_bcc_mobile_h5.py` 及全量后端 `pytest` 回归验证无破坏。

## T6：前端融合页面（防撞日历 / 5 类申请 / 开放班 / BCC 铃铛 / `#/mobile`）与真实 Chrome E2E（已完成）
- **绑定 AC**：AC-07、AC-08
- **目标文件**：
  - `web/src/api/client.ts`（`#/mobile` 自动附 `X-Client-Channel: h5`）
  - `web/src/api/types.ts`（新增 S35 类型）
  - `web/src/components/NotificationBell.tsx`（新增）
  - `web/src/components/LeaveConflictPanel.tsx`（新增）
  - `web/src/components/ChangeRequestsTab.tsx`（新增）
  - `web/src/components/OpenShiftsTab.tsx`（新增）
  - `web/src/pages/Requests.tsx`（升级 3 页签 + 右栏防撞日历 + 护士意愿卡）
  - `web/src/pages/MobilePortal.tsx`（新增 `#/mobile` 390px 专属门户 H5）
  - `web/src/App.tsx`（挂载通知铃铛、`#/mobile` 路由与顶栏快捷入口，严保 `head_nurse` 侧边栏 8 项不变）
  - `web/e2e/s35-requests-mobile-h5.mjs`（新增）与 `web/e2e/run.mjs`（接入）
- **TDD 要点**：
  1. 先完成 TypeScript 构建检查（`npm run build`）与组件单测/静态检查；
  2. 编写 `web/e2e/s35-requests-mobile-h5.mjs` 并在真实 Chrome 运行桌面 `1440×900` 与移动 `390×844` 全流程（含 0 console/pageerror、0px 水平溢出、8 项侧边栏、移动通道直调发布 `403 PUBLISH_PC_ONLY`、脱敏断言）；
  3. 运行完整 `npm run build && npm run e2e` 验证既有 619 项 E2E + S35 新增项全绿，且 200 人网格滚动 `p95 <= 33ms` 零退化。
