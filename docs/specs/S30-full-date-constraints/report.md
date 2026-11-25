# S30（2B）完整日期约束 — 完成报告

- **分支**：`codex/s25-aurora-workbench`
- **日期**：2026-11-25
- **提交链**：
  - `a368918`（`--mode docs`）：S30 规格三件套定稿与索引登记（独立审计 `0 P1 / 0 P2`）
  - `4e4f2a4`（`--mode focused`）：T1–T4 引擎完整日期/夜班/带教/重叠/资格硬约束、多班提取与双向随机交叉验证（独立审计 `0 P1 / 0 P2`，全量引擎 `650 passed, 0 failed`）
  - `9d88cc3`（`--mode focused`）：T5 API 纯函数迁移 `0015`、S29 规则治理快照贯通、隐私防绕过与 S23 预检演练同步（独立审计 `0 P1 / 0 P2`，8 个 API 测试套件 `98 passed`）
  - 本次提交（`--mode focused`）：T6 52 人 × 14 天开发夹具规模观测、验收测试与收口报告（独立审计 `0 P1 / 0 P2`）

## 1. 交付与验收对照（AC-01 ~ AC-08）

| 验收项 | 实现要点 | 验证证据 |
|---|---|---|
| **AC-01**（同日岗位白名单、全时段重叠、应急开关） | `model_builder.py` `_timeline_overlap_constraints` 独立于 `_route_a_constraints`，覆盖 `day_delta ∈ {0, 1, 2}` 跨午夜重叠与历史尾部 2 天，支持 `emergency_mode` 开关，与 `checker.py` 100% 等价 | `engine/tests/s30/test_s30_overlap_mentor_eligibility.py` |
| **AC-02**（带教容量 1:2 与实习生不计覆盖） | `T08` 1 师带 `<=2` 人（含 0 名合格带教硬拦截、`allow_empty=True` 无合成标签污染）；实习生 `counts_for_coverage=False`，`T02` 覆盖与 `diagnose._coverage_gaps` 统一排除 | `engine/tests/s30/test_s30_overlap_mentor_eligibility.py`、`api/tests/test_s30_full_date_constraints.py` |
| **AC-03**（有效期内资格与孕哺禁忌） | `T03` 支持按日期区间 `ranges` 精确拦截主班与听班（`oncall_by_cell`）；`validate.py` 安全处理 `ranges=None`；`0015` `effective_ward_restriction_windows` 保护专员不绕过孕哺禁忌，快照/响应统一脱敏为 `受限班次禁排`，且函数层拦截 `nurse` 角色 | `engine/tests/s30/test_s30_overlap_mentor_eligibility.py`、`api/tests/test_s30_full_date_constraints.py` |
| **AC-04**（单日工时上限与连续休息） | `T06(window="day")` 约束单日工时上限（如 720m/780m）；`ONCALL_ONLY` 听班不充当休息，`checker._counter`/`_pairing` 同步覆盖 `ctx.oncall_by_cell` | `engine/tests/s30/test_s30_overlap_mentor_eligibility.py` |
| **AC-05**（48h 夜班完整时段轴间隔） | `T05.min_shift_interval` 在完整时段轴上约束所有相距不足 48h 的夜班对（含 `delta == 0` 防同主班对、组合班末段、窗前/窗后/同窗异病区异代码已发布夜班），精准区分 `47h59m`（违规）与 `48h00m`（合法） | `engine/tests/s30/test_s30_night_interval_and_monthly_cap.py`、`api/tests/test_s30_full_date_constraints.py` |
| **AC-06**（自然月跨病区有效夜班上限与替换扣重） | `T06(include_external_published_nights=True)` 合并按人+自然月的外部有效夜班，`source_period_id == period["id"]` 写入 `replaced_assignment_ids` 去重；迁移 `0015` `published_external_night_assignments` 支持跨月 `margin_days`、`is_night OR 'night' = ANY(tags)` 与 `<=64` 字符合规 `Ident` 回落 ID；固定例覆盖 `7->8` 合法 / 第 9 个拦截与 `10-28..11-03` 跨月独立余额 | `engine/tests/s30/test_s30_night_interval_and_monthly_cap.py`、`api/tests/test_s30_full_date_constraints.py` |
| **AC-07**（编译/校验一致、S29 治理贯通与 S23 `0015` 同步） | `test_cross_validation.py` 扩展 S30 路线 A + 全规则双向随机交叉验证（2×120 例）且既有单班零回归、旧指纹字节不变；`snapshot.py` 完整注入 S29 4 硬开关 + 5 核心参数；`upgrade_preflight.py` 升至 `HEAD_REVISION="0015"`，`upgrade_rehearsal.py` 演练无损 `0015 -> 0014` 降级 | `engine/tests/property/test_cross_validation.py`、`api/tests/test_upgrade_preflight.py`（33/33）、`test_upgrade_rehearsal.py`（6/6） |
| **AC-08**（52 人 × 14 天开发夹具规模观测） | 串行实测 52 人（44 正式 + 8 实习生）× 14 天全 2B 规则合成开发夹具，落盘 [s30-icu52-scale-observation.json](../../results/s30-icu52-scale-observation.json) | `engine/tests/s30/test_s30_icu52_scale_observation.py`（3/3）+ `test_s28_procurement_benchmarks.py`（4/4） |

## 2. 52 人 × 14 天开发夹具规模观测摘要（合成数据，非院方验收输入）

- **配置**：`workers=8, seed=0, time_limit_s=30.0`，`ortools 9.15.6755` / `pydantic 2.13.5` / `python 3.12.15`
- **指纹**：`scenario_sha256=sha256:951c491b8f7ba16240812b7d2739a3d41a30779438756360c577536332cdd204`；`problem_fingerprint=sha256:f5f05be6fe68aa3f5955586b48d5cd6804cbaf3b613c7e364b58c8d254f44102`
- **规模**：`assignment_variables=4966`、`oncall_variables=1064`、`model_variables_total=6803`、`model_constraints_total=15585`
- **计时**：建模 `0.25s`、首解 `1.52s`、最优解 `2.07s`、独立校验 `0.02s`、端到端总耗时 `2.63s`
- **结论**：`status="optimal"`、`publishable=true`、`independent_hard_violations=0`

## 3. 验证范围与未跑项说明

- **已执行并通过**：
  - `engine`：`ruff check`、`ruff format --check`、`pyright`（0 errors）；全量引擎 `pytest`（T1–T4 650/650 + T6 新增 3 项，含 S28 基准零回归）。
  - `api`：`ruff check`、`ruff format --check`、`pyright`（0 errors）；专项测试覆盖 `test_s30_full_date_constraints.py`、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py`、`test_s29_templates_and_governance.py`、`test_org_rls.py`、`test_staff_pregnancy_privacy.py`、`test_multi_assignment_roundtrip.py`、`test_ai.py`（98/98）。
- **未执行项（诚实声明）**：
  - 本切片采用 `--mode focused` 受控提交，未执行 `tools/check.ps1` 全量门禁（API 全量 600+、Web 浏览器 E2E 与 WSL `DSH-Ubuntu-D` harness）；全量门禁留待阶段二 2C 完成后统一收口执行。
  - 未推送远程仓库、未合入主分支、未调用外部真实 LLM API、未触碰本地 PostgreSQL `5432`。
