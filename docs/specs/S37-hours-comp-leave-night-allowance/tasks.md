# S37（4D）工时、三种调休与夜班费冻结差额 — 任务清单

每项任务均遵循 TDD（先写失败测试，再实现最小代码并复跑至全绿），严格绑定 AC 编号与测试文件。

## T1：迁移 `0021`、双层 RLS、冻结月防篡改触发器与 S23 同步（绑定 AC-06、AC-07）（已完成）
- **测试文件**：`api/tests/test_s37_migration_rls.py`、`api/tests/test_upgrade_preflight.py`、`api/tests/test_upgrade_rehearsal.py`
- **实现文件**：
  - `api/src/nsched_api/migrations/versions/0021_s37_hours_comp_leave_night_allowance.py`
  - `api/src/nsched_api/upgrade_preflight.py`（`HEAD_REVISION = "0021"`）
  - `tools/dev/upgrade_rehearsal.py`（同步 `0021` 与 `rehearsal_down_0021`）
- **验证点**：
  - 7 张新表复合 FK（含跨病区/跨月复合外键 `night_allowance_claim(tenant_id, ward_id, settlement_month, id)`、`work_hour_entry(tenant_id, ward_id, id)` 及 `source_change_request_id`/`superseded_by_entry_id` FK）、`correction_key` 唯一约束、`caliber <-> source_kind` 与 `perf_eligible` DB `CHECK` 约束；
  - 7 张新表双层 fail-closed RLS：未设 GUC 返 0 行、写被拒；`scope_level='tenant'` 对非 `nurse` 可读；`scheduler_specialist` 不可写夜班费申报与差额；`nurse` 直连查夜班费/差额 4 表恒返 0 行；
  - 冻结月 4 处触发器（`BEFORE INSERT OR UPDATE OR DELETE`）直连 `nsched_app` 拦截已冻结月直接补录/修改/删除及写入已冻结 `target_month`（`42501`）；`sync_oncall_handover_work_hours` 窄权限 `SECURITY DEFINER` 函数兼容 `nurse` 自主交接且命中冻结月自动写差额；
  - `0021 -> 0020` 有状态降级守卫在存在任意 S37 数据时原子拒绝且数据不丢，干净库可无损回溯；S23 `upgrade_rehearsal.py` 全绿；S05 AC-09 静态检查 0 违规。

## T2：三口径带来源工时台账与双口径分开核对（绑定 AC-01、AC-02）（已完成）
- **测试文件**：`api/tests/test_s37_work_hours_reconcile.py`
- **实现文件**：
  - `api/src/nsched_api/domain/work_hours.py`
  - `api/src/nsched_api/domain/publishing.py`（周发布成功事务末尾触发 `sync_published_period_hours`）
  - `api/src/nsched_api/domain/change_requests.py`（`overtime_comp` 审批通过末尾触发 `record_overtime_comp_hours`）
  - `api/src/nsched_api/domain/oncall.py`（交接完成末尾触发 `sync_oncall_handover_hours`）
  - `api/src/nsched_api/routes/hours_payroll.py`（`/entries`、`/entries/sync-published`、`/entries/sync-oncall`、`/entries/supplement`、`/reconcile`）
  - `api/src/nsched_api/app.py`（注册 `hours_payroll` 路由）
- **验证点**：
  - 周发布计划工时自动落账并固化 `shift_template_id`/`shift_template_version`，后续改模板零漂移；
  - 加减班审批自动落账；4C 听班交接仅取 `actual_on_duty_minutes`（10 小时听班实到 135 分钟仅记 135 分钟，未交接记 0）；
  - 重复同步严格幂等；冬夏时段展开正确；双口径 `workload_minutes` vs `performance_minutes` 分开核对，`perf_eligible=false` 绩效工时恒为 `0`。

## T3：工时与调休规则配置、三种调休模式与余额台账（绑定 AC-03、AC-06）（已完成）
- **测试文件**：`api/tests/test_s37_comp_leave_modes.py`
- **实现文件**：
  - `api/src/nsched_api/domain/hours_rules.py`
  - `api/src/nsched_api/domain/work_hours.py`（`accrue_comp_leave`、`redeem_comp_leave`、`expire_comp_leave`、`my_hours_comp_summary`）
  - `api/src/nsched_api/routes/hours_payroll.py`（`/rules`、`/comp-leave/preview`、`/comp-leave/accrue`、`/comp-leave/redeem`、`/comp-leave/expire`、`/comp-leave/balances`、`/my-summary`）
- **验证点**：
  - 分级配置读写与 `ward_overridable_keys` 约束、参数合法性校验（阶梯重叠返 `422`）；
  - `tiered_custom`、`standard_hours`、`monthly_fixed` 三种模式算例与 `spec.md` §3.2 100% 精确一致并记录 `calc_trace`；
  - 核销扣减余额并关联原工时记录，余额不足返 `409 COMP_BALANCE_INSUFFICIENT`；过期批处理 FIFO 扣减且幂等防重；
  - `GET /my-summary` 仅返回 `nurse` 本人脱敏工时与调休余额，零薪酬/零绩效/零他人信息泄露。

## T4：夜班费标准/申报/护理部审核、月结冻结、跨夜/更正防重差额与 Excel 导出（绑定 AC-04、AC-05、AC-06）（已完成）
- **测试文件**：`api/tests/test_s37_night_allowance_freeze_delta.py`
- **实现文件**：
  - `api/src/nsched_api/domain/night_allowance.py`
  - `api/src/nsched_api/domain/hours_payroll_export.py`
  - `api/src/nsched_api/routes/hours_payroll.py`（`/night-standards*`、`/night-claims*`、`/deltas/correction`、`/deltas`、`/deltas/export.xlsx`）
- **验证点**：
  - 护理部配置版本化夜班费标准（按班种/职级/冬夏与节假日系数，整型分存储），非护理部写返 `403`；
  - 病区提交申报 → 护理部审核/退回/月结冻结状态机全覆盖，移动通道审核/冻结返 `403 PUBLISH_PC_ONLY`；
  - 月末跨午夜班次（`2026-11-30 22:00 – 2026-12-01 08:00`）按归属日唯一计入 `2026-11`，`2026-12` 不重复也不漏算；
  - 月结冻结后原月不可篡改（`409 MONTH_ALREADY_SETTLED`；`settle()` 事务内先置关联差额为 `settled` 再置申报单为 `settled`）；已结算更正（含延迟听班交接与补审 `overtime_comp`）生成差额进入后续首个未结算月，原月金额零变化；首次创建 `201`（`deduplicated: false`），同笔更正重试防重（9 字段全一致 `200` + `deduplicated: true`，异载荷 `409 DELTA_CORRECTION_CONFLICT`，并发 `SAVEPOINT` 防 500）；
  - 差额独立筛选与 `.xlsx` 导出与 JSON 100% 一致并写脱敏审计（不含明文姓名）；跨病区/跨大科/跨院区/跨租户 `403`，`scheduler_specialist` 提交申报/发起更正 `403`，`nurse` 访问夜班费/差额全部 `403`。

## T5：前端 `#/hours-payroll` 工作台、`#/mobile` 脱敏卡片与单测（绑定 AC-08）（已完成）
- **测试文件**：`web` 单元测试、TypeScript 类型检查与构建（`npm run build`）
- **实现文件**：
  - `web/src/api/types.ts`、`web/src/labels.ts`
  - `web/src/components/WorkHoursLedgerTab.tsx`
  - `web/src/components/CompLeaveTab.tsx`
  - `web/src/components/NightAllowanceTab.tsx`
  - `web/src/pages/HoursPayroll.tsx`
  - `web/src/pages/MobilePortal.tsx`（新增脱敏 `mobile-hours-comp-card`）
  - `web/src/pages/Statistics.tsx`（顶部增加跳转 `#/hours-payroll` 快捷按钮）
  - `web/src/App.tsx`（保持 `PAGES` 严格 8 项，将 `hours-payroll` 挂入 `EXTRA_PAGES` 并排除出侧边栏，顶栏新增 `header-hours-payroll-link` 且在 `390px` 窄屏仅显图标防溢出）
- **验证点**：
  - `head_nurse` PC 侧边栏严格 **8 项**，顶栏与统计页均可一键直达 `#/hours-payroll`；
  - 三页签完整覆盖三口径工时与双口径核对、三种调休配置试算与余额核销、夜班费标准/申报/护理部审核/月结冻结/已结算更正差额筛选与 `.xlsx` 导出；
  - `nurse` 仅可见脱敏个人工时与调休余额，零夜班费/金额字段渲染；零改动 `RosterGrid.tsx`。

## T6：真实 Chrome 桌面与 390px 移动端 E2E 验收及全量回归（绑定 AC-09）（已完成）
- **测试文件**：`web/e2e/s37-hours-comp-night-allowance.mjs`、`web/e2e/run.mjs`
- **验证点**：
  - 桌面 `1440×900` 跑通调休模式配置与计提 → 三口径工时与双口径核对 → 病区夜班费申报 → 护理部审核并月结冻结 → 已结算月发起更正并重试防重 → 差额独立筛选与 `.xlsx` 导出；
  - 移动 `390×844` 跑通护士脱敏个人工时与调休余额查看（验证无金额/夜班费字段且 0px 水平溢出）；
  - 0 console/pageerror、0 意外失败请求；`head_nurse` 侧边栏严格 8 项；200 人滚动 `p95 <= 33ms` 零退化；既有 660 项 + S37 新增项 100% 全绿。
