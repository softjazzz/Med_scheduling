# S10 发布与变更 — 实施计划

## 1. 数据库（迁移 0004）

- `schedule_period.published_version`（可空）。
- `roster_version.source` 增加 `repair`、`swap`。
- `solve_job.kind`（`generate` / `repair`），`solve_job.repair`（JSONB：人员、缺岗起止、基线版本）。
- `roster_publication`：只追加；字段为周期、版本、类型（publish / repair / swap / change）、上一次发布的版本、变化的格子（JSONB）、需要通知的人员（text[]）、发布人、时间、备注。

## 2. 代码

```text
api/src/nsched_api/
  domain/publishing.py   发布校验、发布记录、差异、通知名单
  domain/changes.py      顶班候选、换班候选（基于引擎 evaluate 的反事实检查）
  domain/snapshot.py     增加 baseline / 额外规则 / 固定格子参数
  jobs.py                修复作业的创建；write_result 对修复作业只写候选版本
  routes/publishing.py   publish、publications、repairs、cover-candidates、swap-candidates、swaps
```

- **修复作业的快照**：
  - `fixed` = 已发布版本中、缺岗开始日之前的全部格子（原因"published"），加上当前版本的锁定格子；
  - `baseline` = 已发布版本的全部格子；
  - 额外规则 `T12`：`priority: high`、`weight: 100`、`cell_weight: 10`、`person_weight: 30`，让改动量在最高层占主导。
- **"不产生新硬违规"的判定**：对比修改前后的违规集合，按（规则、人员、日期）比较，只看新增。修改前已经存在的违规（例如缺岗本身造成的缺口）不算。
- **候选计算**：以已发布版本（没有则用当前版本）为底，用当前规则组装快照，逐人修改后调用 `evaluate`。

## 3. 测试

- `api/tests/test_publishing.py`：AC-01 至 AC-06。
- `api/tests/test_changes.py`：AC-07 至 AC-14。
- 性能：`test_perf_e2e.py` 增加 50 人修复（AC-10）、100 人顶班候选（AC-12）。
- 浏览器：发布流程。
