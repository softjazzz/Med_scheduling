# S32（3A）大科跨病区联合求解与三段式可控智能排班抽屉 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-26
- **提交链**：
  - `70cbf39`（`--mode docs`）：S32 规格三件套定稿与索引登记（独立审计 `0 P1 / 0 P2`）
  - `11d923e`（`--mode focused`）：T1+T6 引擎多病区联合表达（`xw[s,i,w,c]` 跨区唯一服务不重复计覆盖、`T14` 大科负荷均衡优先层高于个人意愿、双向随机交叉验证）与 ICU 52 人（26+26 × 14 天）合成开发夹具实测观测产物（独立审计 `0 P1 / 0 P2`）
  - `b6c38d1`（`--mode focused`）：T2–T4 迁移 `0017`（`app_write_department_ids()` 双层 fail-closed RLS、同大科复合 FK、`solve_period_lock` 升序锁序与五终态路径释锁、S23 `0017` 同步）、跨区支援落表与服务端父版本防伪造守卫、入队前供需快检 API 与 `rule_catalog.py` 同步（独立审计 `0 P1 / 0 P2`，265/265 API 联跑通过）
  - 本次提交（`--mode focused`）：T5 前端三段式可控智能排班抽屉、中文标签、真实 Chrome 桌面+390px 验收（575/575 全量 E2E 通过）与 S32 完成报告（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-08）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01**（多病区联合表达与跨区不重复计覆盖） | 引擎 `xw[s,i,w,c]` 线性分拆确保同一人同日仅服务一个主班病区，绝不重复计入两区覆盖；固定两病区单人支援验真例证明无跨区授权无解、授权 1 人后可行且逐病区/汇总 0 硬违规 | `engine/tests/unit/test_multi_ward_joint.py`（7/7 passed） |
| **AC-02**（大科负荷均衡优先层高于个人意愿） | 新增 `T14`（`DepartmentBalanceParams`，含 6 条件缺省基准需求聚合谓词）与 `TIERS=("dept_balance", "high", "normal", "low")`，构造性单测证明宁可牺牲高优先级 `T11` 个人意愿也要满足大科负荷均衡，解释来自实际评分 | `engine/tests/unit/test_dept_balance_priority.py`（3/3 passed） |
| **AC-03**（编译与独立校验一致、旧指纹不变） | `checker.py` 与 `model_builder.py` 在 `T02(ward_id)`、`T08`、`_fixed`、`T14` 两侧 100% 数学等价；老单病区指纹字节 100% 不变；多病区双向随机交叉验证零分叉 | `engine/tests/property/test_cross_validation.py`（8/8）、`engine/tests/problem/test_fingerprint.py`（9/9） |
| **AC-04**（迁移 `0017`、双层 RLS、防死锁事务占用锁与 S23 同步） | 迁移 `0017_s32_dept_joint_solve.py` 新增 `app_write_department_ids()`、4 张联合/支援/互斥锁表与同大科复合 FK、双层 fail-closed RLS（含 `worker`）、全链路升序锁序与 5 条终态路径同事务释锁、5 项版本漂移复核与同事务置废活跃审批、S23 `HEAD_REVISION="0017"`（含 `to_regclass` 守卫）与 `0017 -> 0016` 还原 `0013` 三列版 `claim_solve_job` | `api/tests/test_s32_migration_rls.py`（4/4）、`test_s32_joint_solve_jobs.py`（5/5）、`test_upgrade_preflight.py`（36/36）、`test_upgrade_rehearsal.py`（6/6） |
| **AC-05**（五角色授权边界、防伪造与审计） | `dept_head_nurse`/`nursing_dept`/`admin` 仅限权限内同大科病区；`head_nurse`/`scheduler_specialist`/`nurse`/只读大科护长/跨大科/跨租户一律 403；`resolve_assignments` 仅信服务端 `parent_assignments` 中 `source="joint_solve"` 记录，拦截伪造跨区 `service_scope` 与幽灵外援返 `403`；锚点 `ward_id` 全量 `audit_event` 留痕；零违反 S05 AC-09 | `api/tests/test_s32_joint_solve_auth_audit.py`（2/2）、`test_s32_joint_solve_jobs.py`、`test_org_rls.py`（14/14）、`test_ai.py`（18/18） |
| **AC-06**（入队前供需快检 API） | `domain/preflight.py` 提供只读 `POST .../solve-preflight` 与 `POST .../joint-solve-preflight`，输出总可用、实习生/请假/受限扣减、跨区支援余量、红/黄/绿分级与只读 `soft_objective_order` | `api/tests/test_s32_solve_preflight.py`（4/4） |
| **AC-07**（三段式可控智能排班抽屉与真实 Chrome 验收） | `SmartSolveDrawer.tsx` 独立 `Drawer`（`destroyOnHidden`，零影响 200 人滚动），保留既有 `生成班表` 按钮不变，补齐 `大科负荷均衡`/`大科联合生成`/`跨区支援` 中文标签，跑通 ① 模式与轮班矩阵/大科勾选 → ② 入队前供需快检 → ③ 只读软目标顺序 + 发起大科联合求解与逐病区结果查看 | `vitest`（6 files, 35/35）、`web/e2e/s32-joint-solve-drawer.mjs`（13/13，1440px+390px 0px 溢出）、`web/e2e/run.mjs`（575/575） |
| **AC-08**（ICU 52 人 26+26 联合求解观测） | 串行实测 52 人（26+26 × 14 天）合成开发夹具并落盘 [s32-icu52-joint-observation.json](../../results/s32-icu52-joint-observation.json)：`optimal`（18.39s / 端到端 19.87s）、8,539 变量 / 16,481 约束、跨区支援 73 班次、`T14 dept_balance_measure=0`、独立硬违规 0 | `engine/tests/unit/test_s32_icu52_joint_observation.py`（3/3） |

## 2. 验证范围与未跑项说明

- **已执行并通过**：
  - `engine`：`ruff` + `pyright` 0 errors；S32 多病区、均衡层、ICU 52 观测、双向交叉验证、S28 基准与指纹回归（34/34）。
  - `api`：`ruff` + `pyright` 0 errors；12 套联跑测试 265/265 通过（含 `test_rule_catalog.py` 153/153、`test_upgrade_preflight.py` 36/36、`test_upgrade_rehearsal.py` 6/6、`test_ai.py` 18/18）。
  - `web`：`tsc -b && vite build` 通过；`vitest` 35/35；真实 Chrome `s32-joint-solve-drawer.mjs`（13/13）与全量 `run.mjs`（575/575，含 200 人滚动与 S22 63 项）通过。
- **未执行项（诚实声明）**：
  - 本切片采用 `--mode focused` 受控提交，未在本地重跑 `tools/check.ps1` 全量门禁（后续 `git push` 后由 GitHub Actions `.github/workflows/ci.yml` 4 路并行全量覆盖）。
  - 未推送本次新提交、未合入 `main`、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
