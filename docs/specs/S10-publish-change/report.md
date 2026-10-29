# S10 发布与变更 — 完成报告

> **2026-10-24 AC-12 测法修订：** 顶班候选预热 1 次后测 5 次中位数（≤ 2 秒），每次检查状态及非空候选；三轮专项为 0.8391 / 0.8396 / 0.8279 秒。AC-10 修复的原单次计时及门槛不变；辅助函数红绿、完整样本和完整门禁凭据见[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。以下历史数值不改。

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-08 |
| 结论 | **S10 完成**（后端与最小界面）：15 条验收标准都有测试或浏览器验证证据 |
| 需求来源 | 桌面调研（PRD Q10）；决策 S10-Q1–Q8 均标注为假设 |
| 留给 S11 | 护士在小程序中发起换班、同意和审批；通知推送；缺岗修复和换班的界面 |

## 1. 交付物

### 2026-10-13：AC-09 构造前提补修

S18结果字节补修的完整门禁中，引擎425项通过，API为432通过/1失败（203.74s）。失败发生在`test_repair_produces_a_minimal_candidate`选择缺岗人员时：任意求解生成的合法班表没有第7天的单格可替班人员，尚未发起repair作业。此前两次完整门禁该用例通过，随后公开API用例单独串行20次也通过；没有保留到该次具体班表，不能声称已确认哪条规则阻断了所有候选，也不能据单跑通过宣称故障消失。

AC-09本来要求“小科室构造案例”。本次仅把这一个用例的初始班表改成确定的8人/14天轮转：每天2A、1名N3的N，无N→A，每人每周至少2休，完整BASE_RULES和软公平规则不变。通过真实校验/保存/发布API创建v1，指定第7天第二人A缺岗、第八人由休转A。新增测试明确证明原表0违规、单独缺岗仅产生cov-A缺口、上述两人两格修复0违规。原repairs→真实Worker→候选→确认发布链路，以及固定过去班次、T04/T12、最多改3人、候选不自动采用和通知名单断言全部保留。其他随机生成测试不改；没有生产代码、规则或预算变更。

实际验收：`uv run pytest tests/test_repair_fixture.py -q --tb=short`先1 failed/5.50s（新构造入口尚未实现）；实现后`uv run pytest tests/test_repair_fixture.py tests/test_changes.py -q --tb=short`为7 passed/8.96s。Ruff发现新增文件导入顺序问题，修正后Ruff/格式/Pyright均通过。最终受控脚本重跑完整门禁，成功提交才证明该次门禁完成。测试只使用项目临时PostgreSQL，未连接本机5432；环境随fixture退出。

这是验收前提修复，不是200人质量改善，也不是对生产修复算法正确性的额外结论。

| 交付物 | 位置 |
|---|---|
| 迁移 0004：发布记录（只追加）、修复作业、新的版本来源 | `api/src/nsched_api/migrations/versions/0004_s10_publishing.py` |
| 发布：按当前规则校验、差异、通知名单 | `domain/publishing.py` |
| 顶班候选、换班候选（按人员拆分检查） | `domain/changes.py` |
| 接口：发布、发布记录、缺岗修复、顶班候选、换班候选、执行换班 | `routes/publishing.py` |
| 已发布周期：禁止生成、手动解锁需要理由；修复作业结果为候选版本 | `jobs.py`、`routes/rosters.py` |
| 台账、统计、上一周期衔接以已发布版本为准 | `domain/ledgers.py`、`domain/statistics.py`、`domain/snapshot.py` |
| 工作台：发布按钮、已发布状态、解锁理由 | `web/src/pages/Workbench.tsx` |

## 2. 验收标准对照

| AC | 证据（`api/tests/test_publishing.py`、`test_changes.py`、`test_perf_e2e.py`、浏览器验证） |
|---|---|
| AC-01 发布与发布阻止 | `test_publish_records_and_notifies`、`test_publishing_is_blocked_by_violations_under_current_rules`（含"规则变严后旧版本不能发布"）、`test_publishing_a_candidate_moves_the_current_version` |
| AC-02 只追加、重复发布 | `test_publications_are_append_only`（应用角色不能改、删）；重复发布 409 |
| AC-03 已发布不能生成 | `test_published_cells_are_fixed`；浏览器：发布后"重新生成"不可用 |
| AC-04 手动解锁 | `test_published_cells_are_fixed`（缺理由 422 并列出格子；带理由保存、审计、重新发布，通知名单只有被改动的人）；浏览器：解锁理由对话框 |
| AC-05 导出水印 | `test_export_watermark_follows_publication` |
| AC-06 台账、统计用已发布版本 | `test_ledgers_and_statistics_use_the_published_version` |
| AC-07 修复作业 | `test_repair_produces_a_minimal_candidate`（快照中的固定格子、基线、T12、T04）、`test_repair_preconditions` |
| AC-08 候选版本与差异 | 同上：不自动采用、不自动发布，附带差异；确认发布后类型为"repair"，通知名单 = 被改动的人 |
| AC-09 最小改动 | 同上：开始日之前无变化，改动人数 ≤ 3 |
| AC-10 50 人修复 ≤ 30 秒 | `test_perf_e2e.py`：**2.8 秒**，证明最优，只改了 2 人 2 格 |
| AC-11 修复无解 | `test_repair_without_a_solution_gives_a_diagnosis` |
| AC-12 顶班候选 | `test_cover_candidates`（每个候选都用完整校验接口复核）；100 人 **0.90 秒**（门槛 2 秒） |
| AC-13、AC-14 换班 | `test_swaps`（候选复核、不合规拒绝、执行后立即发布并通知两人、有未发布草案时拒绝） |
| AC-15 界面 | 浏览器：发布、已发布状态、不能重新生成、解锁理由；共 68 项检查通过 |

## 3. 验证与发现

- **测试先行**：12 个测试先确认全部失败，实现后第一次运行全部通过。因此补做了变异检查：

| 改动 | 结果 |
|---|---|
| 发布时不检查违规 | 被抓到 |
| 已发布后仍允许生成 | 被抓到 |
| 把覆盖规则当成"只与个人有关"的规则 | 被抓到 |
| 修改已发布班次不要求理由 | 被抓到 |

- **性能优化与等价性**：顶班候选最初用完整校验，100 人需要 3.3 秒，超过 2 秒的门槛。改为"共享规则查全表、个人规则只查被改动的人"后降到 0.9 秒。为保证结果不变，新增穷举等价测试：小科室中每个格子改成每种班种、每组同日换班，拆分检查与完整检查的结果完全一致。
- **浏览器测试脚本问题（不是界面缺陷）**：Ant Design 确认框的标题有一个隐藏副本，`.first()` 选中了它，导致等待超时；改为等待对话框本身。

## 4. 风险与未完成项

| 项 | 说明 |
|---|---|
| 护士端流程 | 护士发起换班、对方同意、护士长审批，需要先把微信用户与人员绑定（S11） |
| 通知 | 只记录"需要通知的人"，没有推送 |
| 修复和换班的界面 | 只有接口；工作台中只做了发布 |
| 修复窗口 | 缺岗开始日之后的班次都可能被调整（由"改动尽量少"约束），没有限制只调整附近几天；实测改动很小，访谈时确认是否需要限制 |

## 5. 环境清理

测试和浏览器验证结束时关闭了 API、worker、浏览器和临时数据库。
