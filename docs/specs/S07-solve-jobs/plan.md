# S07 求解作业与结果 — 实施计划

引用：[系统架构](../../design/architecture.md) 第 3、5.1 节。本文只写本切片的增量。

## 1. 数据库（迁移 0002）

| 表 | 主要字段 | 说明 |
|---|---|---|
| `schedule_period` | id、ward_id、start_date、end_date、holidays date[]、roster_version（当前班表版本号，0 表示还没有）、requests_version（请求每变一次加 1）、version | 周期；不重叠由应用在锁住科室行后检查 |
| `period_request` | id、period_id、staff_id、kind（leave / wish）、start_date、end_date、wish_mode（prefer / avoid）、wish_target（shifts / work / rest）、shift_codes[]、withdrawn_at、version | 不记录原因 |
| `solve_input` | id、ward_id、period_id、fingerprint、problem（JSONB）、rule_set_version、config_version | 只追加 |
| `solve_job` | id、ward_id、period_id、input_id、status、options、base_roster_version、attempts、max_attempts、lease_until、worker_id、cancel_requested、started_at、finished_at、error | 部分唯一索引：每个周期最多一个 `queued` / `running` |
| `solve_result` | id、job_id、status、publishable、message、stages、measures、diagnosis、stats、roster_version、adopted | 只追加 |
| `roster_version` | id、ward_id、period_id、version、source（solve / manual）、cells（JSONB：代号 → 每天的班种代码）、input_id、job_id、rule_set_version、config_version、requests_version、hard_violations、publishable、note、created_by | 只追加；主键 `(period_id, version)` |

**领取作业：** `claim_solve_job(worker_id, lease_seconds)` 是 `SECURITY DEFINER` 函数，由表的所有者创建。它在函数内部绕过行级安全：
- 用 `FOR UPDATE SKIP LOCKED` 选出一个排队中、或者租约已过期的作业；
- 更新为运行中，尝试次数加 1；
- 只返回作业编号和租户编号。

worker 拿到租户编号后，用应用角色设置 `app.tenant_id`，之后的读写都受行级安全约束。超过尝试上限的过期作业，由同一个函数标记为失败。

## 2. 代码结构（新增）

```text
api/src/nsched_api/
  domain/
    periods.py        周期与请求的校验
    snapshot.py       组装 ScheduleProblem（请求 → T04/T11，院区 → T03，选择器修剪，历史末尾）
    quality.py        质量报告（基于 engine.check.evaluate）
    explain.py        解释依据
    diagnosis.py      诊断 → 业务语言和建议
    rosters.py        班表版本的读写、过期标记
  jobs.py             作业的创建、领取、续租、完成（数据库操作）
  worker.py           worker 进程：循环领取 → 线程中求解 → 主线程续租 → 写结果
  routes/periods.py、routes/jobs.py、routes/rosters.py
```

## 3. 求解流程

1. API：校验周期、组装快照、`parse_problem`；失败返回 422；成功后在同一事务中写 `solve_input` 和 `solve_job`，返回 202。
2. worker：
   - `claim_solve_job` 领取作业；
   - 读输入，在线程中运行 `engine.solve`，主线程每 5 秒续租并检查是否被取消；
   - 完成后在一个事务中写 `solve_result`；可行时同时写 `roster_version`，并按 S07-Q6 尝试移动当前班表指针。
3. 测试中直接调用 `worker.run_once()` 同步处理一个作业；另有测试启动真正的 worker 线程。

## 4. 质量报告

- 输入：快照中的问题 + 班表版本的格子。
- 用 `evaluate()` 得到每条规则的违反量和位置。
- 覆盖统计、人员统计、分布由报告模块自己按格子计算。同一套口径同时用于自动生成和手工版本（S08）。
- 夜班 = 带 `night` 标签的班种；周末 = 周六、周日；节假日 = 周期的节假日。统计范围是轮转人员池中、全周期在岗的人员（与公平规则的口径一致）。

## 5. 解释依据

- 上班格子：把该格改为一个休息班种（优先 `off` 标签），重新校验。新出现的硬规则违规，按规则去重，最多取 2 条。
- 休息格子：逐一尝试每个上班班种。如果所有尝试都会违反某些规则，取所有尝试都违反的规则（交集）；没有交集时，说明"改成上班会违反"的规则各举一例。
- 第 3 条：公平背景（本人夜班 / 周末次数，与统计范围内的平均值比较）。
- 校验只针对受影响的人员和规则重算，满足 AC-21 的时间要求。如果全量重算已经足够快，就保持全量，并在报告中记录实测耗时。

## 6. 测试策略

2026-10-24 按[计时测试整改任务书](../../plans/2026-10-24-perf-test-hardening.md)修订 AC-21 的质量报告/解释测法；公开计时辅助函数先红后绿，每次真实 HTTP 调用（含预热）仍校验响应内容。AC-20 端到端生成的原单次计时与门槛不变，不改生产代码。红绿、三轮复测和完整门禁见[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。

- 每条 AC 对应 `api/tests/` 中的测试，走完整 HTTP 路径和真实的 PostgreSQL。
- 并发领取：多个线程同时调用领取函数。
- 租约过期：直接把 `lease_until` 改到过去，模拟 worker 崩溃。
- 性能：通过 API 创建合成科室（复用 `tools/synth/ward.py`），端到端计时。
