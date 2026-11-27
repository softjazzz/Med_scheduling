# S38（4E）多维组织报表与 HR/门禁/绩效院内接口契约 — 任务清单

每项任务均遵循 TDD（先写失败测试，再实现最小代码并复跑至全绿），严格绑定 AC 编号与测试文件。

## T1：迁移 `0022`、5 表双层 fail-closed RLS、有状态降级守卫与 S23 同步（绑定 AC-06、AC-07）（已完成）
- **测试文件**：`api/tests/test_s38_migration_rls.py`、`api/tests/test_upgrade_preflight.py`、`api/tests/test_upgrade_rehearsal.py`
- **实现文件**：
  - `api/src/nsched_api/migrations/versions/0022_s38_org_reports_hospital_interfaces.py`
  - `api/src/nsched_api/upgrade_preflight.py`（`HEAD_REVISION = "0022"`）
  - `tools/dev/upgrade_rehearsal.py`（同步 `0022` 与 `rehearsal_down_0022`）
- **验证点**：
  - 5 张新表（`integration_delivery_batch`、`hr_sync_record`、`attendance_punch_record`、`performance_push_batch`、`performance_push_item`）复合 FK、幂等唯一键与 `settlement_delta_record` `original_record_kind` 纳入 `'attendance_punch'`；
  - 5 表双层 fail-closed RLS：未设 GUC 返 0 行、写被拒；`nurse` 直连查 5 表恒返 0 行；`nursing_dept` 亦严格受 `app_read_*_ids()`/`app_write_*_ids()` 约束（院区级或被撤销授权账号不得跨范围读写）；`performance_push_batch` / `performance_push_item` 仅持有效范围权限的 `nursing_dept` 可读写；
  - `0022 -> 0021` 有状态降级守卫在存在任意 S38 数据时原子拒绝且数据不丢，**并单独验证“5 张 S38 新表全空、仅 `settlement_delta_record` 含 `original_record_kind='attendance_punch'` 行”时亦拒绝降级**；干净库可无损回溯；S23 `upgrade_rehearsal.py` 全绿；S05 AC-09 静态检查 0 违规。

## T2：HR 主数据同步与门禁实际考勤接入（含防重与冻结月差额护栏）（绑定 AC-02、AC-03、AC-06）（已完成）
- **测试文件**：`api/tests/test_s38_hr_attendance_interfaces.py`
- **实现文件**：
  - `api/src/nsched_api/domain/hospital_interfaces.py`（统一投递幂等、`sync_hr_master`、`ingest_attendance_punches`、批次查询）
  - `api/src/nsched_api/routes/hospital_interfaces.py`（`/batches*`、`/hr/sync`、`/attendance/punches`）
  - `api/src/nsched_api/app.py`（注册 `hospital_interfaces` 路由）
- **验证点**：
  - HR 主数据同步支持 `external_emp_no`/`staff_code` 身份关联、增量变更留痕（脱敏快照）、同 `delivery_id` 同载荷 `200` 幂等 / 异载荷 `409`、未知病区/非法职级/身份冲突拒绝；
  - 门禁实际考勤支持跨午夜归属判定与未冻结月自动写入 S37 `work_hour_entry`（`caliber='actual', source_kind='actual_attendance'`）；
  - 门禁打卡命中已冻结月（`settled`）时安全降级写入 `settlement_delta_record`（`original_record_kind='attendance_punch'`, `correction_key='att_late:' || external_punch_id`），绝不触发 `42501` 崩溃；重复打卡幂等防重，异常打卡与未匹配人员明确拒绝；
  - 非 `nursing_dept` 返 `403 ROLE_FORBIDDEN`，移动通道返 `403 PUBLISH_PC_ONLY`。

## T3：绩效系统推送/增量差额重放与 Excel 临时异动补录（绑定 AC-04、AC-05、AC-06）（已完成）
- **测试文件**：`api/tests/test_s38_performance_excel_supplement.py`
- **实现文件**：
  - `api/src/nsched_api/domain/hospital_interfaces.py`（`push_performance_batch`、`replay_performance_batch`、`export_performance_batch_xlsx`）
  - `api/src/nsched_api/domain/excel_supplement.py`（模板生成、`preview_excel_supplement`、`commit_excel_supplement`）
  - `api/src/nsched_api/routes/hospital_interfaces.py`（`/performance/push`、`/performance/batches*`、`/excel-supplement/*`）
- **验证点**：
  - 绩效推送按 `batch_key` 幂等生成，输出排班结果、双口径工时与夜班费（含差额）；增量推送绝不重复推送旧记录，仅推送新增差额；显式批次重放递增 `replay_count` 且载荷指纹不变；`.xlsx` 导出与 JSON 100% 一致；均标注 `contract_mode='synthetic_contract'`；
  - Excel 临时异动补录（`staff_change` / `attendance_supplement`）提供模板下载、dry-run 预检（行级错误 + 冻结月转差额提示）与幂等提交（命中冻结月自动写差额）；
  - 权限校验（`head_nurse`/`dept_head_nurse`/`nursing_dept` 仅可补录授权病区；`scheduler_specialist`/`nurse` `403`；提交强制 PC 通道 `403 PUBLISH_PC_ONLY`）。

## T4：五维三口径组织报表聚合、`.xlsx` 导出与权限脱敏（绑定 AC-01、AC-06）（已完成）
- **测试文件**：`api/tests/test_s38_org_reports_export.py`
- **实现文件**：
  - `api/src/nsched_api/domain/org_reports.py`（`query_org_report`、`query_nurse_my_report`、`export_org_report_xlsx`）
  - `api/src/nsched_api/routes/org_reports.py`（`/summary`、`/export.xlsx`、`/my-report`）
  - `api/src/nsched_api/app.py`（注册 `org_reports` 路由）
- **验证点**：
  - 支持院区/大科/病区/职级（`N0–N4`）/个人五维分组钻取，汇总值班（含 4C 听班实到）、夜班人次、休假、双口径工时（人力负荷 + 绩效口径）、夜班费（含差额）；
  - 支持三口径（`published_plan` / `approved_adjusted` / `actual_attendance`）全局及指标级独立切换，每行携带 `trace.calibers` 与 `trace.source_record_counts`；
  - `.xlsx` 导出与 JSON 100% 一致并写脱敏 `audit_event`（不含明文姓名）；跨组织范围 `403 ORG_SCOPE_FORBIDDEN`；`nurse` 查组织报表/导出返 `403`，`GET /my-report` 严格脱敏（零金额/零绩效/零能级/零他人）。

## T5：前端 `#/org-reports` 工作台与单测（绑定 AC-08）（已完成）
- **测试文件**：`web` 单元测试、TypeScript 类型检查与构建（`npm run build`）
- **实现文件**：
  - `web/src/api/types.ts`、`web/src/labels.ts`
  - `web/src/components/OrgReportsTab.tsx`
  - `web/src/components/HospitalInterfacesTab.tsx`
  - `web/src/components/ExcelSupplementTab.tsx`
  - `web/src/pages/OrgReports.tsx`
  - `web/src/pages/Statistics.tsx`（顶部新增 `statistics-org-reports-link` 快捷入口）
  - `web/src/App.tsx`（保持 `PAGES` 严格 8 项，将 `org-reports` 挂入 `EXTRA_PAGES` 并排除出侧边栏，顶栏新增 `header-org-reports-link` 且 390px 窄屏仅显图标防溢出）
- **验证点**：
  - `head_nurse` PC 侧边栏严格 **8 项**，顶栏与统计页均可直达 `#/org-reports`；
  - 三页签完整覆盖五维三口径报表与 `.xlsx` 导出、院内接口契约演练与投递台账（明确标注合成契约测试 vs §17.9 院方真实联调待外部对接）、Excel 临时异动补录预检与提交；
  - `nurse` 仅可见脱敏个人多口径报表，零金额/零夜班费/零接口元素渲染；零改动 `RosterGrid.tsx`。

## T6：真实 Chrome 桌面与 390px 移动端 E2E 验收及全量回归（绑定 AC-09）（已完成）
- **测试文件**：`web/e2e/s38-org-reports-hospital-interfaces.mjs`、`web/e2e/run.mjs`
- **验证点**：
  - 桌面 `1440×900` 跑通五维钻取与三口径独立切换 → `.xlsx` 导出 → HR 同步与门禁考勤接入（含冻结月转差额）→ 绩效推送与增量差额重放 → Excel 临时异动补录预检与提交；
  - 移动 `390×844` 跑通护士脱敏个人多口径报表查看（验证无金额/夜班费/接口泄漏），并分别在 `390×844` 下验证 `head_nurse`（含 `header-today-link`）与 `nurse` 两种角色的顶栏与页面均为 0px 水平溢出；
  - 0 console/pageerror、0 意外失败请求；`head_nurse` 侧边栏严格 8 项；200 人滚动 `p95 <= 33ms` 零退化；既有 677 项 + S38 新增项 100% 全绿。
