# S28（1C）合成验收基准与双线演示种子包 — 完成报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-11-25 |
| 状态 | **已实现并通过三轮只读审计（0 P1 / 0 P2），进入阶段一默认全量门禁收口**（最终全量结果以本提交自动追加的 `Check-Scope: full` 与日志为准；本地分支 `codex/s25-aurora-workbench`，未推送） |
| 规格基线 | `f73ee19`（[spec.md](spec.md)、[plan.md](plan.md)、[tasks.md](tasks.md)） |
| 上游蓝图 | `36dccb1`（[SaaS 融合复刻蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md)） |
| 基准产物 | [s28-stage1-procurement-baseline.json](../../results/s28-stage1-procurement-baseline.json) |

---

## 1. 交付物与改动范围

| 模块 | 文件 | 内容 |
|---|---|---|
| 引擎采购基准与观测器 | `engine/src/nsched_engine/benchmarks/__init__.py`、`engine/src/nsched_engine/benchmarks/procurement.py`、`tools/bench/s28_procurement_baseline.py`、`engine/pyproject.toml` | 强类型来源标注（`SourceKind` / `ScenarioProvenance`）、30 人跨月周可行基准（含非求解 7 相位见证班表与 `prior_month_effective_nights`）、30 人跨月可解释硬冲突基准、52 人 ICU（`ICU-A` 26 + `ICU-B` 26）与 80 人外科四病区研发摸底结构契约（`evaluation_only=True`、`timing_boundary=pending_hospital_input`）、统一 7 点计时观测器 `observe_benchmark_case()` 与 CLI |
| API 路线 A 公开校验桥接 | `api/src/nsched_api/domain/config.py`、`api/src/nsched_api/domain/workbench.py`、`api/src/nsched_api/routes/rosters.py` | 零 DB 迁移打通公开 API ↔ 引擎路线 A 独立校验：`engine_shift` 映射听班标签为 `ShiftType.slot`（单班历史指纹 100% 不变）；`workbench.validation(..., assignments=...)` 注入内部 `__ONCALL_ONLY__` 占位并传递 `OncallAssignment` 至 `evaluate_schedule()`，`/rosters/validate` 与 `/rosters` 统一拦截跨日 `07:59` 重叠且不误报“仅备班” `T01` |
| SaaS 双线演示科室种子包 | `api/src/nsched_api/domain/demo_seeds.py`、`api/src/nsched_api/routes/templates.py` | 保持 `/ward-templates` 4 模板契约零改动；新增 `GET /api/v1/demo-seeds` 与 `POST /api/v1/wards/{ward_id}/apply-demo-seed`（`ward_general_30`、`icu_dual_ward_26`、`clinic_outpatient_12`），默认 `code_only=True`（纯代号免真名模式），单事务落库 `solve_input`/`ledger_opening`/`origin='planned'`/`source='manual'`/`kind='publish'`、4 表判空、禁写孕哺表与脱敏审计；`save_rule_set` 经 `routes/templates.py` 回调保持 S05 AC-09 写入入口守卫不变 |
| 阶段一全量集成前端适配 | `web/src/pages/Workbench.tsx`、`web/src/pages/StaffPage.tsx`、`web/src/pages/Statistics.tsx`、`web/src/components/rule-editor/SelectorEditors.tsx` | 适配 S27 后端对 `nurse` 收紧后的脱敏契约：护士默认打开已发布周期与已发布版本，不发起管理端 `solve-jobs`/`quality`/`validate` 请求（消除 403），并对服务端剥离的 `labels`/`pools`/`sites`/`locks`/`paid_minutes` 做空值保护与 `scheduled_minutes` 回退展示 |
| 测试与基准产物 | `engine/tests/test_s28_procurement_benchmarks.py`、`api/tests/test_s28_stage1_and_demo_seeds.py`、`docs/results/s28-stage1-procurement-baseline.json` | 覆盖 AC-01..AC-06 与阶段一 1A+1B+1C 公开 API 全链路贯通 |

---

## 2. 验收标准与红→绿证据对照

| AC | 覆盖内容 | 红灯证据 | 绿灯验证 |
|---|---|---|---|
| AC-01 | 30 人跨月可行基准（`2026-10-28..11-03` + 14 天 `tail` + `ledgers` + `prior_month_effective_nights`）、见证班表与求解硬违规 `0`、确定性指纹 | T1.1 `1 error in 0.71s`（缺 `nsched_engine.benchmarks`） | `engine/tests/test_s28_procurement_benchmarks.py` 通过；基准实测 `status=optimal`，`independent_hard_violations=0`，`witness_hard_violations=0`，`end_to_end_wall_s=0.622s` |
| AC-02 | 30 人跨月可解释硬冲突基准（`infeasible`、`roster=None`、`publishable=False`、最小冲突验证且无隐私词） | T1.1 同上 | 基准实测 `status=infeasible`，`diagnosis_gap_count=1`，`diagnosis_conflict_verified=True`，`end_to_end_wall_s=0.319s` |
| AC-03 | 52 人 ICU（`26+26`）与 80 人四病区多病区契约、跨区白名单、跨午夜时段、来源强校验与 `ICU-A` 26 人单病区投影 | T1.1 同上 | `test_s28_procurement_benchmarks.py` 通过；`icu52_14d_dev_projection` 实测 `status=optimal`，`independent_hard_violations=0`，`end_to_end_wall_s=0.435s` |
| AC-04 | 观测器记录锁定依赖版本（`ortools 9.15.6755` / `pydantic 2.13.5` / `python 3.12.15`）、指纹、7 个计时位置、模型规模与已实现/待实现规则 | T1.1 同上 | 已生成并固化 [s28-stage1-procurement-baseline.json](../../results/s28-stage1-procurement-baseline.json) |
| AC-05 | 阶段一 1A+1B+1C 公开 API 贯通：两院区多病区拓扑、快照确定性与无 PII、路线 A 公开校验（“仅备班”硬违规 `0`、跨日 `07:59` 重叠报 `route_a.overlap`）、旧 `cells` 写回 `409 LEGACY_CELLS_WRITE_LOSSY`、跨范围 `403` 与护士全接口脱敏 | T1.2 `6 failed`（`/demo-seeds` 与 `/apply-demo-seed` 404 等） | `api/tests/test_s28_stage1_and_demo_seeds.py` + 9 组回归（10 文件 **49 passed**，87.29s） |
| AC-06 | 3 套双线演示种子、`code_only=True`/`False` 无真名与无手机号、审计脱敏、`statistics`/`statistics.xlsx`/求解零硬违规、`/ward-templates` 不退化及全量门禁收口 | T1.2 同上 | 专项测试与 `engine`/`api` `ruff` + `pyright` 全部 0 错误；全量收口由本次默认全量受控提交（`Check-Scope: full`）给出最终凭据 |

---

## 3. 合成基准观测摘要（`s28-stage1-procurement-baseline.json`）

> 以下均为研发期合成分布观测（`overall_source="dev_synthetic_assumption"`），不冒充院方最终现场验收输入。

| 场景 ID | 规模 | `problem_fingerprint`（前 16 位） | 模型变量 / 约束 | 状态 | 独立校验硬违规 | 端到端耗时 |
|---|---|---|---|---|---|---|
| `ward30_cross_month_feasible` | 30 人 × 7 天 | `sha256:73cfd90cb5c8e849` | `1,294 / 1,757` | `optimal` | `0`（见证班表 `0`） | `0.622s` |
| `ward30_cross_month_conflict` | 30 人 × 7 天 | `sha256:5d56e3153ffc08ce` | `1,273 / 1,701` | `infeasible` | `null`（`gap=1, verified=true`） | `0.319s` |
| `icu52_14d_dev_projection` | 26 人 × 14 天 | `sha256:4c7e9c92e8023a95` | `2,138 / 2,633` | `optimal` | `0` | `0.435s` |

---

## 4. 独立审计、未运行项与环境清理

- **Swarm 独立只读审计（`s28-auditor`，Gemini 4 Neon Medium）**：
  - 第 1 轮规格审计捕获 2 P1（路线 A 公开校验桥接、前序历史 `solve_input`/`ledger_opening` 契约）与 4 P2 / 2 P3，全部合入定稿并复核 `APPROVED (0 P1 / 0 P2)`；
  - 第 2 轮（T2.1 引擎基准）与第 3 轮（T2.2 API 桥接与演示种子）代码审计均 `APPROVED (0 P1 / 0 P2)`。
- **未运行项说明**：
  - `perf_200`（按 `api/pyproject.toml` 默认排除）与 80 人四病区 `--include-probe-80` 研发摸底未纳入默认门禁；真实院方数据联调与真实模型调用均未执行。
- **环境清理与安全边界**：
  - 全部测试仅使用合成数据与自动销毁的临时 PostgreSQL 实例，未连接或修改本机 5432，未推送或合并；全量门禁前已清空全部 Swarm worker 进程，保障串行环境干净。
