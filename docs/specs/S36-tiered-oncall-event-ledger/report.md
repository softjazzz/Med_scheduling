# S36（4C）分级听班与事件台账 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-26
- **提交链**：
  - `a0ecd96`（`--mode docs`）：S36 规格三件套定稿与索引登记（独立审计 `0 P1 / 0 P2`）
  - `dbd3b5f`（`--mode focused`）：T1–T4 全量后端（迁移 `0020` + `app_write_campus_ids()` + 护士列白名单触发器 + `check_staff_oncall_duty_conflict` + S23 `0020` 同步、备班/二值/三值轮转与分级发布、跨午夜呼叫/签到/交接幂等与在岗冲突拦截、台账 `.xlsx` 导出），独立审计 `0 P1 / 0 P2`，89/89 测试通过
  - 本次提交（`--mode focused`）：T5–T6 前端（`#/oncall` 分级听班台账与 `#/mobile` 护士签到交接入口）、真实 Chrome 桌面+390px 验收（全量 `run.mjs` 660/660 通过）及完成报告（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-08）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01 / AC-02**（分级听班轮转维护、分级发布与跨日关联） | `domain/oncall.py` 与 `routes/oncall.py` 实现备班（病区 `write_ward_ids`）/二值（大科 `write_department_ids`）/三值（院区 `write_campus_ids`）定义与轮转顺序 CRUD、越权 `403`、二值/三值发布强检 `PUBLISH_PC_ONLY` 并触发 `dispatch_oncall_bcc`；呼叫窗口严格半开区间 `[shift_start_at, shift_end_at)`，跨午夜 `23:30 -> 00:15 -> 02:30` 精确归属前一日 `duty_date` 与实到 `135 分钟`，绝不把整段听班计为出勤 | `api/tests/test_s36_oncall_definitions_publish.py`（2/2）、`test_s36_oncall_events_conflicts.py`（2/2） |
| **AC-03 / AC-04**（呼叫/签到/交接幂等与在岗冲突拦截） | `/arrive` 持 `pg_advisory_xact_lock` 后先检 `arrived`/`handed_over` 返 `409 ONCALL_ALREADY_ARRIVED`（优先于 `VERSION_CONFLICT`），同 `Idempotency-Key` 幂等重放；`SECURITY DEFINER` `check_staff_oncall_duty_conflict` 消除跨级别听班与跨病区支援已发布主班的 RLS 盲区，拦截返 `409 ONCALL_DUTY_CONFLICT` 附脱敏冲突来源 | `api/tests/test_s36_oncall_events_conflicts.py`（2/2） |
| **AC-05**（跨区隔离、护士脱敏只读与 Excel 导出一致） | 跨病区/跨大科/跨院区/跨租户指定 `scope_id` 返 `403 ORG_SCOPE_FORBIDDEN`；`nurse` 仅可读本人事件且剥离敏感字段；`domain/oncall_export.py` 复用 `list_oncall_events` 保证 `.xlsx` 与 JSON 100% 一致并记 `audit_event(action='oncall.export_ledger')`（不含明文姓名） | `api/tests/test_s36_oncall_isolation_export.py`（2/2） |
| **AC-06**（迁移 `0020`、双层 RLS 防篡改触发器与 S23 同步） | `0020_s36_tiered_oncall_event_ledger.py` 新增 `app_write_campus_ids()`、4 表同租户复合 FK（含 `source_ward_id`/`source_period_id` 与 `roster_version`）、`oncall_event_staff_active_arrived_uniq`、`actual_on_duty_minutes` 强校验 `CHECK`、`guard_oncall_event_nurse_columns()` 触发器与 `0020 -> 0019` 有状态降级守卫；`upgrade_preflight.py` 升至 `HEAD_REVISION="0020"`、`upgrade_rehearsal.py` 新增 `rehearsal_down_0020`；S05 AC-09 零违规 | `api/tests/test_s36_migration_rls.py`（4/4）、`test_upgrade_preflight.py`（39/39）、`test_upgrade_rehearsal.py`（6/6） |
| **AC-07 / AC-08**（前端 `#/oncall` 与 `#/mobile` 签到及真实 Chrome 验收） | 新增 `OncallLedger`（3 页签 + `.xlsx` 导出 + 实到分钟口径提示）与 `MobilePortal` `mobile-oncall-card`；`App.tsx` 保持 `head_nurse` PC 侧边栏严格 8 项兼容 S25、`RosterGrid.tsx` 零改动；真实 Chrome `s36-tiered-oncall-ledger.mjs`（15/15）与全量 `run.mjs`（**660/660 checks PASSED**，200 人滚动 `p95 = 16.70ms <= 33ms`，390px 0px 溢出） | `vitest`（47/47）、`web/e2e/s36-tiered-oncall-ledger.mjs`（15/15）、`web/e2e/run.mjs`（660/660） |

## 2. 验证范围与未跑项说明

- **已执行并通过**：
  - `engine`：`ruff` + `pyright` 0 errors。
  - `api`：`ruff` + `pyright` 0 errors；9 套联跑测试 89/89 通过（含 S36 全部 4 套件、S23 `0020` 预检/演练、`org_rls`、`ai`）。
  - `web`：`tsc -b && vite build` 通过；`vitest` 7 files / 47/47 通过；真实 Chrome `s36-tiered-oncall-ledger.mjs`（15/15）与全量 `run.mjs`（660/660，含 200 人滚动 `p95 = 16.70ms` 与 S22 63/63）通过。
- **未执行项（诚实声明）**：
  - 本切片采用 `--mode focused` 受控提交，未在本地重跑 `tools/check.ps1` 全量门禁（推送后由 GitHub Actions `.github/workflows/ci.yml` 4 路并行全量覆盖）。
  - 未推送 S36 新提交、未合入 `main`、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
