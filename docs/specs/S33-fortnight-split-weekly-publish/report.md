# S33（3B）14 天联合求解、拆两周独立审批发布与 52 人 × 14 天端到端验收 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-26
- **提交链**：
  - `015d0d8`（`--mode docs`）：S33 规格三件套定稿与索引登记（独立审计 `0 P1 / 0 P2`）
  - `6f7465a`（`--mode focused`）：T1–T4 迁移 `0018`、14 天拆两周联合求解与锁序、跨周引用与 T0/T2 TOCTOU 消除、`409 WEEK1_DEPENDENCY_STALE` 守卫、双周并发发布隔离、S23 `0018` 同步及 52 人 × 14 天全链验证产物（独立审计 `0 P1 / 0 P2`，99/99 API 联跑通过）
  - 本次提交（`--mode focused`）：T5–T6 前端 14 天拆两周抽屉与第 1 周依赖过期一键重验、真实 Chrome 桌面/390px 验收与 6 张截图、全量 `run.mjs` 591/591 回归及完成报告（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-08）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01 / AC-02**（14 天连续两周联合求解与按周拆表） | 扩展 `joint_solve.py`/`joint_snapshot.py`/`joint_jobs.py`/`worker.py` 支持 `split_mode="fortnight_split"` 与 7+7=14 天严格连续/对齐校验、`2 × N` 周期升序锁序与 5 条终态释锁、按各自周 `start_date` 计算 `effective_shift_segments` 拆出独立 `week1`/`week2` `roster_version`（含跨区支援按周精准拆分与 `week2` 写入 `depends_on_*`） | `api/tests/test_s33_fortnight_joint_solve.py`（2/2） |
| **AC-03**（第 1 周权威版本引用、跨周 48h/休息与自然月夜班去重） | 新增 `domain/week_dependency.py`；`jobs.py::create_job` 于 T0 冻结 `options["week1_dependency"]`、`write_result` 于 T2 原样落库消除 TOCTOU；`snapshot.py` 补齐外部夜班加载并过滤 `is_external_support=false` 与 `replaced_period_ids` 去重；第 2 周严格引用第 1 周 `published_version`（忽略未发布草稿） | `api/tests/test_s33_cross_week_context.py`（3/3） |
| **AC-04 / AC-05**（`409 WEEK1_DEPENDENCY_STALE`、并发发布隔离与 `nurse` 脱敏） | 统一 `submit`/`approve`/`publish` 顺序为：权限/通道/并发 → **全量硬校验 `422 PUBLISH_BLOCKED`** → **`409 WEEK1_DEPENDENCY_STALE`（高于 `APPROVAL_REQUIRED`/`APPROVAL_INVALIDATED`）** → 其余门禁/漂移；`publish(week1)` 同事务置废下游过期审批；`revalidate-dependency` 无损继承全部字段；双周并发发布零死锁严格隔离；`nurse` 零上游查询、仅见已发布第 1 周且拒访未发布第 2 周（403） | `api/tests/test_s33_dependency_stale_and_isolation.py`（2/2） |
| **AC-06**（迁移 `0018`、双层 RLS 与 S23 同步） | `0018_s33_fortnight_split_weekly_publish.py` 新增 `split_mode`/`week_index`/`depends_on_*`、双 `CHECK`、复合 FK/局部索引、`claim_joint_solve_job` `DISTINCT ward_id`、`published_external_night_assignments` 跨区去重、`0018 -> 0017` `ACCESS EXCLUSIVE` 有状态降级守卫；`upgrade_preflight.py` 升至 `HEAD_REVISION="0018"`、`upgrade_rehearsal.py` 新增 `rehearsal_down_0018` | `api/tests/test_s33_migration_rls.py`（3/3）、`test_upgrade_preflight.py`（37/37）、`test_upgrade_rehearsal.py`（6/6） |
| **AC-07**（前端拆两周、过期重验横幅与真实 Chrome 桌面/390px 验收） | `SmartSolveDrawer` 新增 14 天拆两周模式、连续 7+7 匹配与逐病区双周产物卡片；`Workbench` 仅对非 `nurse` 渲染「第 1 周依赖已变更，请重验」中文横幅与一键重验；`ApprovalPanel` 完整中文化 `week1_dependency_changed`；零破坏既有 `生成班表` 与 200 人滚动 | `vitest`（6 files, 40/40）、`web/e2e/s33-fortnight-split-publish.mjs`（17/17）、`web/e2e/run.mjs`（591/591，200 人 `p95=18.20ms`） |
| **AC-08**（52 人 × 14 天全链端到端产物与 6 张 Chrome 截图） | `verify_s33_icu52_fortnight_e2e.py` 实跑并落盘 [s33-icu52-fortnight-e2e.json](../../results/s33-icu52-fortnight-e2e.json)（合成开发夹具：`optimal` 1.79s、4 张周版本 0 硬违规、9/9 全链断言通过）；6 张桌面 `1440×900` 与移动 `390×844` 截图落盘于 `screenshots/` | `api/tests/test_s33_icu52_fortnight_e2e.py`（1/1）+ `screenshots/s33-01..06*.png` |

## 2. 验证范围与未跑项说明

- **已执行并通过**：
  - `engine`：`ruff` + `pyright` 0 errors。
  - `api`：`ruff` + `pyright` 0 errors；12 套联跑测试 99/99 通过（含 S33 全部 5 套件、S32、S31、S23 `0018` 预检/演练、`org_rls`、`ai`）。
  - `web`：`tsc -b && vite build` 通过；`vitest` 40/40；真实 Chrome `s33-fortnight-split-publish.mjs`（17/17 + 6 张截图）与全量 `run.mjs`（591/591，200 人滚动 `p95=18.20ms <= 33ms`）通过。
- **未执行项（诚实声明）**：
  - 本切片采用 `--mode focused` 受控提交，未在本地重跑 `tools/check.ps1` 全量门禁（推送后由 GitHub Actions `.github/workflows/ci.yml` 4 路并行全量覆盖）。
  - 未推送 S33 新提交、未合入 `main`、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
