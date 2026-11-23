# S26（1B）同日多班兼容性 — 完成报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-11-23 |
| 状态 | **已实现并通过专项受控门禁**（非全量门禁；本地分支 `codex/s25-aurora-workbench`，未推送） |
| 规格基线 | `990fd96`（[spec.md](spec.md)、[plan.md](plan.md)、[tasks.md](tasks.md)） |
| 提交序列 | `990fd96`（规格定稿，docs）→ `3e5041d`（T1 持久化/往返/无损守卫/S23 升至 0012，focused）→ 本次提交（T2–T5 发布守卫、引擎路线 A、锁定与 7 条旧路径护栏、前端防误写，focused） |

## 1. 交付物与改动范围

| 模块 | 文件 | 内容 |
|---|---|---|
| 数据库迁移 | `api/src/nsched_api/migrations/versions/0012_s26_multi_assignment.py` | `roster_version` 新增 `assignments jsonb` 与 `has_multi_assignments boolean`，有状态降级拒绝 |
| API 班表领域与路由 | `api/src/nsched_api/domain/rosters.py`、`routes/rosters.py` | `assignments` 持久化与往返、服务端解析 `shift_version`/`segments`/`paid_minutes`、`service_scope` 授权核验（`403 FORBIDDEN_SERVICE_SCOPE`）、无损写回判据（`409 LEGACY_CELLS_WRITE_LOSSY`）、锁定粒度扩展、多班 `diff` 与 Excel 导出不丢第二条安排 |
| API 发布守卫 | `api/src/nsched_api/domain/publishing.py` | `changes_between_assignments`、`unlocked_assignments`、按 `(staff, date, slot)` 核对变更授权、1B 阶段多班发布拦截（`422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`，`unlock_reason` 不可绕过） |
| S23 预检与演练联动 | `api/src/nsched_api/upgrade_preflight.py`、`tools/dev/upgrade_rehearsal.py` | schema head 推进至 `0012`（`before-resume` 阻断 `0011`，演练新增 `0012->0011` 降级拒绝）；`test_ai_send_migration.py` 显式钉至 `0011` |
| 引擎路线 A 与独立校验 | `engine/src/nsched_engine/problem/{models,fingerprint,validate}.py`、`index.py`、`compile/model_builder.py`、`check/checker.py` | 主班保留 `T01`，听班独立槽位（`standby`/`oncall_tier2`/`oncall_tier3`），`ONCALL_ONLY` 独立状态与双向充要约束、白名单与应急开关、跨午夜时段重叠（`07:59/08:00`）、组合班 `segments` 与 `paid_minutes` 分离、历史 `nsched-problem/v1` 指纹不变、`evaluate_schedule` 独立校验 |
| 前端类型与只读守卫 | `web/src/api/types.ts`、`web/src/state/draft.ts`、`web/src/pages/Workbench.tsx` | 新增 `Assignment` / `has_multi_assignments` 类型、`canLegacySave` 守卫，多班版本在 4A 网格落地前只读并禁止旧 `cells` 写回 |

## 2. 验收标准与红→绿证据对照

| AC | 覆盖内容 | 红灯证据 | 绿灯测试文件 |
|---|---|---|---|
| AC-01 | 多班保存回读、主班＋备班跨日 `07:59/08:00` 边界 | T1.1 `422` 拒绝 `assignments`；T3.1 `ImportError: evaluate_schedule` | `api/tests/test_multi_assignment_roundtrip.py`、`engine/tests/test_multi_assignment_route_a.py` |
| AC-02 | 两段组合班（480m 时段 / 420m `paid_minutes`）往返与计薪/时段分离 | 同上 | `api/tests/test_multi_assignment_roundtrip.py`、`engine/tests/test_multi_assignment_route_a.py` |
| AC-03 | 旧单班兼容、历史 `v1` 指纹不变、同码模板 `v1→v2` 升级防有损写回、前端防误写 | T1.1 `test_legacy_cells_write_preserves_published_shift_template_version` 放行 `201` 且缺 `assignments` | `api/tests/test_multi_assignment_roundtrip.py`、`engine/tests/test_multi_assignment_route_a.py`、`web/src/state/draft.test.ts` |
| AC-04 | 1B 多班发布拦截（`unlock_reason` 不可绕过）、只改二值与越权改二值拦截 | T2.1 `ImportError: changes_between_assignments` | `api/tests/test_multi_assignment_publishing_guard.py`、`api/tests/test_publishing.py` |
| AC-05 | `ONCALL_ONLY` 双向充要与 T13 完整周末三固定班表、含听班随机固定班表交叉验证 | T3.1 `ImportError: evaluate_schedule` | `engine/tests/test_multi_assignment_route_a.py`、`engine/tests/property/test_cross_validation.py` |
| AC-06 | 服务端解析字段、病区账号提交无权大科/院区返回 `403 FORBIDDEN_SERVICE_SCOPE` | T1.1 `422` 而非 `403` | `api/tests/test_multi_assignment_roundtrip.py` |
| AC-07 | 主班/听班独立锁定粒度，以及节假日、锁定、差异、修复、换班、导出、台账 7 条旧路径兼容 | T4 补齐多班 `diff` 检出与 Excel 导出不丢第二条安排 | `api/tests/test_multi_assignment_legacy_paths.py` |

## 3. 实际运行范围与未运行项

- **已运行并验证**：
  - `engine` 与 `api` 的 `ruff check`、`ruff format --check`、`pyright`（0 错误）；
  - `engine` 专项测试：`tests/test_multi_assignment_route_a.py`、`tests/property/test_cross_validation.py`、`tests/test_fingerprint.py`（如存在，以受控提交 `Check-Run:` 为准）；
  - `api` 专项测试：`tests/test_multi_assignment_roundtrip.py`、`tests/test_multi_assignment_publishing_guard.py`、`tests/test_multi_assignment_legacy_paths.py`、`tests/test_workbench_api.py`、`tests/test_publishing.py`、`tests/test_ai_send_migration.py`、`tests/test_upgrade_preflight.py`、`tests/test_upgrade_rehearsal.py`；
  - `web` 类型检查（`tsc -b`）、单元测试（`vitest run`，13 passed）与生产构建（`vite build`），由专项门禁在检测到 `web/` 改动时自动复跑。
- **未运行项（不冒充全量通过）**：
  - 未运行默认全量门禁（`tools/check.ps1`）、完整浏览器 E2E（`web/e2e/run.mjs`）、`perf_200` 及 WSL `harness/check.sh`；待阶段一（1A/1B/1C）集成收口时串行补跑一次全量门禁。
- **环境清理与边界**：
  - 全程仅使用合成数据与测试自建临时 PostgreSQL 实例，未连接或修改本机 5432，未调用真实模型，未推送或合并。

## 4. 已知边界与后续依赖

- **多班发布放开时机**：1B 仅允许保存多班草稿并拦截发布（`PUBLISH_MULTI_ASSIGNMENT_NOT_READY`）；待 2B（带教、48h 跨日夜班间隔、自然月跨周夜班上限）与 2C（周审批流）落地后再放开。
- **跨层级授权**：1A 就绪前，公开 API 仅接受调用方本病区 `service_scope`；大科/院区跨级归属将在 1A 组织与 RLS 切片中接通。
- **路线 A 反例边界**：已冻结岗位白名单全部可无损表达；若 §17.9 补充要求“同日两条独立在岗主班”或“同日同听班槽位多条独立记录”，需另行评审模型。
