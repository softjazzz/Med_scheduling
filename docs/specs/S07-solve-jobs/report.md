# S07 求解作业与结果 — 完成报告

> **2026-10-24 AC-21 测法修订：** 质量报告及单格解释各预热 1 次后测 5 次中位数，门槛仍为 2/1 秒；每次检查状态和业务内容。三轮专项均通过，AC-20 原生成代码和门槛不变；辅助函数红绿、完整精度样本和完整门禁凭据见[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。以下原报告及历史数值不改，不把测法变化称为生产性能提升。

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-08 |
| 结论 | **S07 完成**：21 条验收标准都有对应测试；api 共 66 个测试全部通过 |
| 需求来源 | 桌面调研（PRD Q10）；产品决策 S07-Q1–Q10 均标注为假设 |

## 1. 交付物

| 交付物 | 位置 |
|---|---|
| 迁移 0002：周期、请求、输入快照、作业、结果、班表版本、作业领取函数 | `api/src/nsched_api/migrations/versions/0002_s07_solve.py` |
| 周期、请假和意愿 API | `routes/periods.py` |
| 输入快照（请求 → T04/T11、院区 → T03、选择器修剪、节假日、上一周期末尾） | `domain/snapshot.py` |
| 作业创建与结果写入；worker（线程求解、续租、取消） | `jobs.py`、`worker.py`、`routes/jobs.py` |
| 班表版本、采用、过期标记 | `domain/rosters.py`、`routes/rosters.py` |
| 诊断的业务语言和建议 | `domain/diagnosis.py` |
| 质量报告、解释依据 | `domain/quality.py`、`domain/explain.py` |

## 2. 验收标准对照

| AC | 内容 | 证据（`api/tests/`） |
|---|---|---|
| AC-01 | 周期 | `test_periods.py::test_period_crud_and_validation` |
| AC-02 | 请假和意愿 | `test_leave_and_wishes` |
| AC-03 | 快照内容与指纹 | `test_solve_jobs.py::test_snapshot_contents`、`test_history_tail_comes_from_the_previous_period` |
| AC-04 | 快照不含姓名和工号 | `test_snapshot_contents` |
| AC-05 | 快照无效不建作业 | `test_invalid_snapshot_creates_no_job` |
| AC-06 | 选择器修剪 | `test_snapshot_contents`、`test_invalid_snapshot_creates_no_job` |
| AC-07 | 202、同周期互斥 | `test_one_active_job_per_period` |
| AC-08 | 并发领取不重复、不需要绕过行级安全的角色 | `test_claims_are_exclusive`（8 个线程、3 个作业，以应用角色调用） |
| AC-09 | 状态、已用时间 | `test_worker_writes_an_adopted_roster`、`test_heartbeat_keeps_the_lease` |
| AC-10 | 租约过期重试、超过上限失败 | `test_expired_leases_are_retried_then_failed`、`test_heartbeat_keeps_the_lease` |
| AC-11 | 取消 | `test_cancel_queued_and_running` |
| AC-12 | 可行结果写版本、硬违规 0 | `test_worker_writes_an_adopted_roster` |
| AC-13 | 排不出：诊断和建议 | `test_infeasible_gives_diagnosis_and_no_roster`、`test_infeasible_gaps_name_the_unavailable_people` |
| AC-14 | 出错、无解不写班表 | `test_unknown_error_and_crash_write_no_roster[unknown / error / raise]` |
| AC-15 | 自动采用与候选 | `test_worker_writes_an_adopted_roster`、`test_result_is_a_candidate_when_the_roster_moved` |
| AC-16 | 版本不可变、过期标记 | `test_worker_writes_an_adopted_roster`；版本表只有 `SELECT, INSERT` 权限 |
| AC-17 | 质量报告 | `test_quality_explain.py::test_quality_report`：测试用格子独立重算，并与报告比对 |
| AC-18 | 报告不含姓名 | `test_quality_report` |
| AC-19 | 解释依据 | `test_explanations`：覆盖规则、请假、"没有规则要求"、公平背景 |
| AC-20 | 端到端时间 | `test_perf_e2e.py`：**50 人 14.6 秒**（门槛 30 秒），**100 人 38.3 秒**（门槛 60 秒），均为 `time_limit` |
| AC-21 | 报告和解释的时间 | 100 人 31 天：**质量报告 0.15 秒**（门槛 2 秒），**解释 0.16 秒**（门槛 1 秒） |

## 3. 验证证据

- **完整检查**：`tools/check.ps1`，结果见提交说明。
- **测试先行**：
  - 周期、作业、质量、解释的测试都先于实现写出，运行时确认失败（路由或模块不存在）。
  - 其中 `test_solve_jobs.py` 的 15 个测试在实现完成后第一次运行就全部通过。为确认它们不是空过，补做了变异检查。

**变异检查：**

| 改动 | 结果 |
|---|---|
| 生成结果总是成为当前班表（忽略 CAS） | 被抓到 |
| 不修剪选择器 | 14 个测试失败 |
| worker 忽略取消请求 | 被抓到 |

## 4. 与计划的偏差（已回写文档）

1. **请求版本**：除了规则集和配置，请假、意愿变化后，班表也标记为"需重新生成"。周期和班表版本都增加了 `requests_version`（spec AC-16、plan 第 1 节）。
2. **领取函数**：用 `SECURITY DEFINER` 函数跨租户领取，只返回作业和租户编号。worker 不需要绕过行级安全的数据库角色。
3. **快照查看接口**：`GET /solve-jobs/{id}/input` 返回引擎的完整输入，便于核对和追溯（项目原则 2.8）。其中只有代号。

## 5. 风险与未完成项

| 项 | 说明 | 建议 |
|---|---|---|
| 解释依据是"单格改动"的反事实 | 只能说明某条规则是否直接要求这个格子，不能解释多格联动的整体权衡 | S09 的 AI 解释在此基础上组织语言，依然只引用这些依据 |
| 进度只有已用时间 | 引擎没有暴露求解过程中的回调 | 需要时在引擎中加入阶段回调 |
| 台账（F9）未接入 | 跨月公平暂时只看本周期 | 统计切片中加入台账的初始化和累计 |
| 200 人规模 | S02 已知质量不足，本切片未改善 | 维持 S02 报告中的建议 |

## 6. 环境清理

测试用临时 PostgreSQL 实例自动停止并删除；测试中启动的 worker 线程都在测试内结束；没有启动常驻进程或监听端口。
