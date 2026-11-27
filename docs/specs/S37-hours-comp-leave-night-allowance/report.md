# S37（采购阶段四 4D）：工时、三种调休与夜班费冻结差额 — 完成报告

- **日期**：2026-11-26
- **分支**：`codex/s25-aurora-workbench`
- **提交范围**：`--mode focused`（本地专项门禁通过；全量 `engine`/`api` pytest 与 WSL `harness` 回归待推送后由 GitHub Actions 4 路并行 CI 覆盖）
- **独立审计结论**：规格、后端 T1–T4、前端 T5 与 E2E T6 三轮审计均 **`APPROVED (0 P1 / 0 P2)`**

## 1. 交付摘要

1. **迁移 `0021`、双层 fail-closed RLS、冻结月触发器与 S23 同步（T1，提交 `3fb1ca1`）**
   - 新增 `api/src/nsched_api/migrations/versions/0021_s37_hours_comp_leave_night_allowance.py`：新增 7 张表（`hours_comp_rule_config`、`work_hour_entry`、`comp_leave_ledger`、`night_allowance_standard`、`night_allowance_claim`、`night_allowance_claim_item`、`settlement_delta_record`），配备跨病区/跨月复合外键、`UNIQUE (tenant_id, ward_id, correction_key)` 防重索引、双层 fail-closed RLS、`4` 处 `BEFORE INSERT OR UPDATE OR DELETE` 冻结月防篡改触发器（`42501`）、窄权限 `SECURITY DEFINER` 函数 `sync_oncall_handover_work_hours`（兼容 S36 护士自主交接 RLS 且防伪造）、有状态 `0021 -> 0020` 降级守卫。
   - 同步 `api/src/nsched_api/upgrade_preflight.py`（`HEAD_REVISION = "0021"`）及 `tools/dev/upgrade_rehearsal.py`（`rehearsal_down_0021`）。
2. **三口径带来源工时台账与双口径分开核对（T2，提交 `3fb1ca1`）**
   - 实现 `api/src/nsched_api/domain/work_hours.py`，支持 `plan`/`adjusted`/`actual` 三口径与 `published_plan`/`approved_adjustment`/`actual_attendance`/`oncall_actual`/`manual_supplement` 来源追踪，固化班种模板发布时版本（修改模板零漂移），分开核对人力负荷（`workload_minutes`）与绩效口径（`performance_minutes`，`perf_eligible=false` 恒 0）。
   - 在 `domain/publishing.py`、`domain/change_requests.py`、`domain/oncall.py` 接入自动落账钩子；4C 听班交接仅计 `actual_on_duty_minutes`；命中已冻结月时自动跳过或顺延写差额。
3. **工时/调休规则配置、三种调休模式与余额台账（T3，提交 `3fb1ca1`）**
   - 实现 `api/src/nsched_api/domain/hours_rules.py` 与余额核销/FIFO 过期：完整交付 `tiered_custom`（阶梯式自定义）、`standard_hours`（按标准工时）与 `monthly_fixed`（按月固定天数）三种确定性调休引擎及 `calc_trace` 追溯。
4. **夜班费标准/申报/护理部审核、月结冻结、跨夜/更正防重差额与 `.xlsx` 导出（T4，提交 `3fb1ca1`）**
   - 实现 `api/src/nsched_api/domain/night_allowance.py` 与 `hours_payroll_export.py`：版本化夜班费标准、病区月度申报、护理部 PC 专属审核/退回/月结冻结（移动通道返 `403 PUBLISH_PC_ONLY`，`settle()` 事务内先置差额 `settled` 再置申报单 `settled`）；月末跨午夜班次按归属日唯一计入当月；已结算更正顺延首个未结算月，9 字段签名比对区分 `201`/`200`（`deduplicated: true`）/`409 DELTA_CORRECTION_CONFLICT` + `SAVEPOINT` 并发防重；差额独立筛选与 `.xlsx` 导出 100% 一致并写脱敏审计；`nurse` 严密脱敏隔离（夜班费/差额 4 表 RLS 恒返 0 行，仅 `GET /my-summary` 返回本人脱敏 `workload_minutes` 与调休余额）。
5. **前端 `#/hours-payroll` 工作台、`#/mobile` 脱敏卡片与真实 Chrome E2E（T5–T6，本次提交）**
   - 新增 `web/src/pages/HoursPayroll.tsx` 及 `WorkHoursLedgerTab.tsx`、`CompLeaveTab.tsx`、`NightAllowanceTab.tsx`，挂入 `App.tsx` `EXTRA_PAGES` 与顶栏 `header-hours-payroll-link`（390px 窄屏仅显图标防溢出），保持 `head_nurse` PC 侧边栏严格 **8 项**，零改动 `RosterGrid.tsx`。
   - `MobilePortal.tsx` 新增 `mobile-hours-comp-card` 护士本人脱敏工时与调休余额卡片（零夜班费/薪酬/单价/绩效工时渲染）。
   - 新增 `web/e2e/s37-hours-comp-night-allowance.mjs`（17 项真实 Chrome 桌面+390px 验收）并接入 `web/e2e/run.mjs`。

## 2. 验收标准与验证证据

| 检查项 | 覆盖 AC | 结果 |
|---|---|---|
| `engine` + `api` `ruff check` / `ruff format --check` / `pyright` | 全量静态检查 | **0 errors, 0 warnings** |
| S37 后端定向 pytest（5 个新测试文件 + S23 + S35/S36 回归） | AC-01 ~ AC-07 | **62 passed** |
| `web` `tsc -b && vite build` + `vitest` | AC-08 | **0 errors；7 files / 48 tests passed** |
| 真实 Chrome S37 专项 E2E（`s37-hours-comp-night-allowance.mjs`） | AC-08、AC-09 | **17/17 checks PASSED**（0 console/pageerror，390px 0px 溢出） |
| 真实 Chrome 全量浏览器回归（`web/e2e/run.mjs`） | 既有 660 + S37 17 | **677/677 checks PASSED**（200 人 `p95 = 16.80ms <= 33ms`，instant validation `83ms <= 300ms`） |

## 3. §17.9 待院方最终确认口径（已可配置化预留）

- 阶梯自定义阈值区间、标准工时舍入/半天粒度、月固定天数基准及过期月数、跨午夜归属日与各职级/冬夏/节假日夜班费单价均已数据驱动配置化，待院方正式核算样例落定后直接通过配置入口生效，无需改代码。
