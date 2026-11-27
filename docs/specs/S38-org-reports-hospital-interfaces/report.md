# S38（采购阶段四 4E）：多维组织报表与 HR/门禁/绩效院内接口契约 — 完成报告

- **日期**：2026-11-27
- **分支**：`codex/s25-aurora-workbench`
- **提交范围**：`--mode focused`（本地专项门禁通过；全量 `engine`/`api` pytest 与 WSL `harness` 回归待推送后由 GitHub Actions 4 路并行 CI 覆盖）
- **独立审计结论**：规格、后端 T1–T4、前端 T5 与 E2E T6 三轮审计均 **`APPROVED (0 P1 / 0 P2)`**

## 1. 交付摘要

1. **迁移 `0022`、5 表双层 fail-closed RLS、降级守卫与 S23 同步（T1，提交 `00b61a4`）**
   - 新增 `api/src/nsched_api/migrations/versions/0022_s38_org_reports_hospital_interfaces.py`：扩展 `settlement_delta_record_original_record_kind_check` 纳入 `'attendance_punch'`，新增 5 张表（`integration_delivery_batch`、`hr_sync_record`、`attendance_punch_record`、`performance_push_batch`、`performance_push_item`），配备复合外键、幂等唯一键、双层 fail-closed RLS（`nursing_dept` 亦严验 `app_read/write_*_ids()` 与 `tenant` `cardinality > 0`，`nurse` 5 表恒返 0 行）及 `0022 -> 0021` 有状态降级守卫（含“5 表全空仅含 `'attendance_punch'` 差额”拒绝回滚）。
   - 同步 `api/src/nsched_api/upgrade_preflight.py`（`HEAD_REVISION = "0022"`）与 `tools/dev/upgrade_rehearsal.py`（`rehearsal_down_0022`）。
2. **HR 主数据同步与门禁实际考勤接入（T2，提交 `00b61a4`）**
   - 实现 `api/src/nsched_api/domain/hospital_interfaces.py`：HR 主数据按 `external_emp_no`/`staff_code` 关联、增量留痕与幂等防重，禁止就地 `UPDATE staff.ward_id`（跨病区调动默认 `409 HR_IDENTITY_CONFLICT`，显式 `allow_cross_ward_transfer=true` 执行归档原档 + 目标病区建档）；门禁实际考勤支持跨午夜归属、未冻结月写 S37 `work_hour_entry`，命中已冻结月自动顺延先写 `settlement_delta_record` 再写 `attendance_punch_record`，并以 `SAVEPOINT` 防并发与 `atomic=False` 冲突流水号 500。
3. **绩效增量差额推送/显式重放与 Excel 临时异动补录（T3，提交 `00b61a4`）**
   - 绩效推送按 `batch_key` 幂等生成，记录级指纹防重（增量推送绝不重复推送旧记录），`full_snapshot` `ON CONFLICT DO NOTHING`，显式批次重放仅增 `replay_count` 且指纹不变，支持 `.xlsx` 导出；移动通道返 `403 PUBLISH_PC_ONLY`。
   - 实现 `api/src/nsched_api/domain/excel_supplement.py`：`staff_change`/`attendance_supplement` 模板下载、dry-run 预检与冻结月差额提示、固定 `scope_level='ward'` 幂等提交。
4. **五维三口径组织报表与严格脱敏（T4，提交 `00b61a4`）**
   - 实现 `api/src/nsched_api/domain/org_reports.py`：支持院区/大科/病区/职级（`N0–N4`）/个人五维钻取与 `published_plan`/`approved_adjusted`/`actual_attendance` 三口径及指标级独立覆盖，汇总值班（含 4C 听班实到）、夜班人次、休假、双口径工时、夜班费（含差额），`.xlsx` 导出 100% 一致并写脱敏审计（含 `head_nurse`/`scheduler_specialist` `audit_event.ward_id` 兼容）。
   - `nurse` 严格脱敏 `GET /my-report` 不查 5 张 S38 表且无 `SECURITY DEFINER` 旁路，零夜班费/绩效/能级/他人信息。
5. **前端 `#/org-reports` 工作台与真实 Chrome E2E（T5–T6，本次提交）**
   - 新增 `web/src/pages/OrgReports.tsx` 及 `OrgReportsSummaryTab.tsx`、`HospitalInterfacesTab.tsx`、`ExcelSupplementTab.tsx`，挂入 `App.tsx` `EXTRA_PAGES` 与顶栏 `header-org-reports-link`（390px 仅显图标）并在 `Statistics.tsx` 新增快捷入口，保持 `head_nurse` PC 侧边栏严格 **8 项**，零改动 `RosterGrid.tsx`。
   - 新增 `web/e2e/s38-org-reports-hospital-interfaces.mjs`（22 项真实 Chrome 桌面+390px 验收）并接入 `web/e2e/run.mjs`。

## 2. 验收标准与验证证据

| 检查项 | 覆盖 AC | 结果 |
|---|---|---|
| `engine` + `api` `ruff check` / `ruff format --check` / `pyright` | 全量静态检查 | **0 errors, 0 warnings** |
| S38 后端定向 pytest（4 个新测试文件 + S23 + S37 回归） | AC-01 ~ AC-07 | **59 passed** |
| `web` `tsc -b && vite build` + `vitest` | AC-08 | **0 errors；7 files / 49 tests passed** |
| 真实 Chrome S38 专项 E2E（`s38-org-reports-hospital-interfaces.mjs`） | AC-08、AC-09 | **22/22 checks PASSED**（0 console/pageerror，`head_nurse` 与 `nurse` 390px 均 0px 溢出） |
| 真实 Chrome 全量浏览器回归（`web/e2e/run.mjs`） | 既有 677 + S38 22 | **699/699 checks PASSED**（200 人 `p95 = 16.8ms <= 33ms`） |

## 3. 合成契约测试 vs 院方实际联调边界（PRD §17.9）

- **已完成（`contract_mode = "synthetic_contract"`）**：HR 主数据同步、门禁实际考勤接入、绩效增量推送与差额重放、Excel 临时异动补录及五维三口径报表的公开 API 契约、幂等防重、冻结月差额护栏、权限脱敏与真实 Chrome E2E 全部验证通过。
- **待院方外部对接（`contract_mode = "hospital_live"`，PRD §17.9）**：院内 HR、门禁、绩效三套系统的生产/测试环境地址、认证网关、最终字段映射与责任方签字联调，将在院方提供测试环境后直接对接现有契约入口。
