# S36（4C）分级听班与事件台账 — 任务清单

每项任务均遵循 TDD（先写失败测试，再实现最小代码并复跑至全绿），严格绑定 AC 编号与测试文件。

## T1：迁移 `0020`、双层 RLS 防篡改触发器与 S23 同步（绑定 AC-06）（已完成）
- **测试文件**：`api/tests/test_s36_migration_rls.py`、`api/tests/test_upgrade_preflight.py`、`api/tests/test_upgrade_rehearsal.py`
- **实现文件**：
  - `api/src/nsched_api/migrations/versions/0020_s36_tiered_oncall_event_ledger.py`
  - `api/src/nsched_api/db.py`（注入 `app.write_campus_ids`）
  - `api/src/nsched_api/auth.py`（`Principal.can_read_oncall_scope`、`can_manage_oncall_scope`）
  - `api/src/nsched_api/upgrade_preflight.py`（`HEAD_REVISION = "0020"`）
  - `tools/dev/upgrade_rehearsal.py`（同步 `0020` 与 `rehearsal_down_0020`）
- **验证点**：
  - 4 张新表复合 FK（含 `source_ward_id`/`source_period_id` 与 `roster_version` 复合 FK）、`oncall_event_staff_active_arrived_uniq` 部分唯一索引、fail-closed RLS（三值写权严验 `app_write_campus_ids()`，`bcc_notification` 不放宽只读角色）；
  - 以 `nsched_app` 直连验证 `nurse` 仅可执行 `called -> arrived` / `arrived -> handed_over` 且须 `version = OLD.version + 1`，篡改 `duty_date`/`called_at`/`shift_code`/`scope_id`/`actual_on_duty_minutes` 被触发器与表级 `CHECK` 拦截；
  - `check_staff_oncall_duty_conflict` 覆盖跨级别听班冲突与跨病区支援已发布主班冲突；
  - `0020 -> 0019` 有状态降级原子拒绝、干净库可无损回溯；S23 `upgrade_rehearsal.py` 全绿；S05 AC-09 静态检查 0 违规。

## T2：分级听班配置、轮转顺序与分级发布后端（绑定 AC-01、AC-02）（已完成）
- **测试文件**：`api/tests/test_s36_oncall_definitions_publish.py`
- **实现文件**：
  - `api/src/nsched_api/domain/oncall.py`（定义、轮转、排班生成与发布、时段展开）
  - `api/src/nsched_api/routes/oncall.py`（定义/轮转/排班发布路由）
  - `api/src/nsched_api/domain/notifications.py`（`dispatch_oncall_bcc`）
  - `api/src/nsched_api/app.py`（注册 `oncall` 路由）
- **验证点**：
  - 备班（病区）、二值（大科）、三值（院区）定义与轮转顺序 CRUD；
  - 分级角色越权全返 `403`；
  - 二值按大科发布、三值按院区发布，移动通道返 `403 PUBLISH_PC_ONLY`，发布触发 BCC 通知；备班聚合病区已发布 `standby` 班次。

## T3：呼叫/签到/交接事件生命周期、跨日关联、幂等与在岗冲突拦截（绑定 AC-02、AC-03、AC-04）（已完成）
- **测试文件**：`api/tests/test_s36_oncall_events_conflicts.py`
- **实现文件**：
  - `api/src/nsched_api/domain/oncall.py`（状态机、跨日归属、`actual_on_duty_minutes` 计算、`check_oncall_duty_conflict`）
  - `api/src/nsched_api/routes/oncall.py`（`/events`、`/arrive`、`/handover`、`/cancel`）
- **验证点**：
  - 未发布草稿发起呼叫返 `409 ONCALL_SHIFT_NOT_PUBLISHED`；超窗返 `422 ONCALL_TIME_OUT_OF_SHIFT_WINDOW`；
  - `23:30` 呼叫 → 次日 `00:15` 签到 → 次日 `02:30` 交接精确归属前一日 `duty_date`，`actual_on_duty_minutes == 135`；
  - 护士本人与有权管理者均可签到/交接；相同 `Idempotency-Key` 幂等重放，不同 key 对已签到事件返 `409 ONCALL_ALREADY_ARRIVED`；
  - 另一进行中听班到岗事件或已发布主班在岗时段（含跨午夜夜班）内呼叫/签到返 `409 ONCALL_DUTY_CONFLICT` 附冲突来源；交接触发 BCC 通知。

## T4：跨区隔离、护士脱敏只读与 Excel 导出一致（绑定 AC-05）（已完成）
- **测试文件**：`api/tests/test_s36_oncall_isolation_export.py`
- **实现文件**：
  - `api/src/nsched_api/domain/oncall_export.py`（共享查询投影与 `openpyxl` `.xlsx` 生成）
  - `api/src/nsched_api/routes/oncall.py`（`GET /events`、`GET /events/{id}`、`GET /events/export.xlsx`）
- **验证点**：
  - 跨病区/跨大科/跨院区/跨租户指定 `scope_id` 返 `403 ORG_SCOPE_FORBIDDEN`，无筛选列表不泄露跨区行；
  - `nurse` 仅可读本人事件且响应不含 `phone`/`labels`/`paid_minutes`/薪酬/他人字段；
  - `.xlsx` 导出行数、归属日、时间轴、状态、实到分钟数与同条件 JSON 100% 一致，写 `audit_event(action='oncall.export_ledger')` 且不含明文姓名。

## T5：前端 `#/oncall` 分级听班页面与 `#/mobile` 护士签到入口（绑定 AC-07）（已完成）
- **测试文件**：`web` 单元测试 / TypeScript 类型检查与构建（`npm run build`）
- **实现文件**：
  - `web/src/api/types.ts`、`web/src/labels.ts`
  - `web/src/components/OncallDefinitionsTab.tsx`
  - `web/src/components/OncallSchedulesTab.tsx`
  - `web/src/components/OncallEventsTab.tsx`
  - `web/src/pages/OncallLedger.tsx`
  - `web/src/pages/MobilePortal.tsx`
  - `web/src/App.tsx`（保持 `PAGES` 严格 8 项，新增 `EXTRA_PAGES` `oncall` 与顶栏 `header-oncall-link`）
- **验证点**：
  - `head_nurse` PC 侧边栏严格 8 项，顶栏一键可达 `#/oncall`；
  - `#/oncall` 覆盖配置/轮转、分级排班发布、呼叫/签到/交接/取消、Excel 导出；
  - `#/mobile` 支持护士本人一键签到/交接，390px 零溢出；不改 `RosterGrid.tsx`。

## T6：真实 Chrome 桌面与移动端 E2E 验收与全量回归（绑定 AC-08）（已完成）
- **测试文件**：`web/e2e/s36-tiered-oncall-ledger.mjs`、`web/e2e/run.mjs`
- **验证点**：
  - 桌面 `1440×900` 跑通分级配置与轮转 → 二值/三值发布 → 发起呼叫 → 签到 → 重复签到冲突提示 → 交接 → Excel 导出；
  - 移动 `390×844` 跑通护士 `#/mobile` 听班签到/交接与 0px 水平溢出；
  - 0 console/pageerror、0 意外失败请求；`head_nurse` 侧边栏严格 8 项；200 人滚动 `p95 <= 33ms` 零退化；既有 645 项 + S36 新增项 100% 全绿。
