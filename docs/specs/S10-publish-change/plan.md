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

2026-10-24 按[计时测试整改任务书](../../plans/2026-10-24-perf-test-hardening.md)只修订 AC-12 的只读顶班候选测法；辅助函数先红后绿，每次真实 HTTP 调用（含预热）均校验候选内容。AC-10 修复路径的单次测量不变，不改生产代码。见[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。

- `api/tests/test_publishing.py`：AC-01 至 AC-06。
- `api/tests/test_changes.py`：AC-07 至 AC-14。
- 性能：`test_perf_e2e.py` 增加 50 人修复（AC-10）、100 人顶班候选（AC-12）。
- 浏览器：发布流程。

### 2026-10-13：AC-09 构造前提稳定化

S18字节补修的完整门禁在修复作业启动前失败：随机已发布班表找不到第7天的单格替班。独立串行20次未复现，保留该失败，不宣称已定位具体阻断规则；规则本身并未保证这个存在性前提。

仅替换该用例的初始班表，不改生产代码和其他生成测试。按8人两周构造每日2A+1名N3夜班、无N→A、每人每周至少2休；第7日第二人A缺岗、第八人休转A可合法补齐。先新增公开API构造见证测试并观察失败，再实现fixture。公开校验原班表0违规、仅缺岗出现cov-A、两格替班0违规，通过手工v1保存/发布；原测试继续真实repairs→Worker→候选→确认发布和全部原业务断言。
