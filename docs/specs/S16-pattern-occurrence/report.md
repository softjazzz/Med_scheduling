# S16 周期内排法至少出现若干次 — 完成报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-10 |
| 结论 | **S16 完成**：T13 已贯通参数、独立校验、CP-SAT、诊断、质量计量、随机交叉验证、R13、API、护理语言和规则编辑器 |
| 数据与外部操作 | 只使用合成数据；没有读取或输出密钥；没有连接 5432；没有推送、发布或其他对外操作 |

## 验收标准对照

| AC | 证据 |
|---|---|
| AC-01、AC-02 参数与选择器 | `engine/tests/test_pattern_occurrence.py`：有效参数、指纹、步骤长度、窗口参数组合；现有选择器引用与空选择校验通过完整回归 |
| AC-03 完整周末 | 同文件：跨月的周六、周日不计入上月，月内完整周末可满足规则 |
| AC-04 滚动窗口 | 同文件：15 天周期逐个检查两个 14 天窗口，不退化为整个周期一次 |
| AC-05 历史和在册边界 | 同文件：已知历史可组成排法；个人历史未知时跳过窗口；只检查完全在册的窗口 |
| AC-06 硬规则 | 同文件：求解器可生成完整周末；全周期固定上班时返回 `infeasible`、无班表且不可发布 |
| AC-07 软规则 | 求解器短缺量与独立校验器一致；固定全上班时均为 1；滚动窗口短缺可累加 |
| AC-08 独立校验 | `checker.py` 独立扫描连续模式，不引用编译器；违反记录含人员、窗口、班次和短缺数量 |
| AC-09 随机交叉验证 | `engine/tests/property/test_cross_validation.py` 强制每个 S02 样例含 T13；500 个 Hypothesis 样例覆盖硬软优先级、窗口、星期筛选和历史；4 项性质测试通过 |
| AC-10 规则卡 R13 | `R13.yaml` 只用 T02/T13 表达完整周末与双连休；可行、不可行诊断和独立语义断言共 3 项聚焦测试通过 |
| AC-11、AC-12 API 与说明 | `api/tests/test_rule_catalog.py`：目录字段与 `PatternOccurrenceParams` 一致、两类中文说明、保存与查询；该文件 149 项通过 |
| AC-13 编辑器 | T13 复用通用选择器；首项显示“第 1 天”；离开滚动窗口会清除 `window_days`；服务端说明作为规则卡文字 |
| AC-14 浏览器 | `web/e2e/run.mjs` 新增并保存“每月至少一个完整周末休息”，核对 API 参数、390px 窄屏、控制台和网络；92 项通过 |
| AC-15 回归与性能 | `./tools/check.ps1` 完整通过：engine 172、API 293、Web 单元 6 + 浏览器 92、harness 8；现有性能测试通过 |

## TDD 记录

- 参数和独立校验器的首轮测试因 `UNSUPPORTED_TEMPLATE T13` 出现 9 个预期失败，最小实现后转绿。
- CP-SAT 的 3 个测试先因 `_COMPILERS` 缺少 T13 而失败，实现后转绿。
- 随机策略先因不接受 `t13=True` 在收集阶段失败；加入强制 T13 生成后，4 项性质测试通过。
- R13 先因缺少夹具失败；API 先因目录缺少 T13 失败；浏览器先在“第 1 天”文案处超时，分别最小实现后转绿。

## 实际运行的检查

| 命令 | 结果 |
|---|---|
| `uv run --project engine pytest engine/tests/test_pattern_occurrence.py -q` | 15 passed |
| `uv run --project engine pytest engine/tests/property/test_cross_validation.py -q` | 4 passed（500 个随机样例） |
| `uv run --project engine pytest engine/tests/cards/test_cards.py -k 'R13 or every_card' -q` | 3 passed |
| `uv run --project api pytest api/tests/test_rule_catalog.py -q` | 149 passed |
| `npm run build`、`npm run e2e` | 构建通过；E2E 92 checks |
| `./tools/check.ps1` | Ruff、Pyright、engine 172、API 293、Web 6 + E2E 92、harness 8，全部通过 |

完整检查前两次分别发现新增 Python 文件的 Ruff 格式问题，并在 API 阶段发现一处测试排版问题；均按仓库格式化器修正后从头重跑，最终连续通过。没有把失败检查写成通过。

## 风险与未完成项

- T13 的重叠出现按不同起始日分别计数，这是 S16 明确记录的产品假设；仍需真实科室访谈确认。
- 不完整自然周、自然月不检查最低次数；涉及历史的窗口只有在该人员每天班次已知且全程在册时才检查。界面说明和培训材料后续应继续强调边界。
- T13 会增加辅助布尔量；现有 50/100 人性能门槛通过，原有 200 人质量风险没有在本切片处理。
- S16 没有未完成实现项。G3“每月第 N 个星期几”仍留给 S17，未提前启动。

## 环境清理

- 浏览器、API、worker 和项目私有临时 PostgreSQL 实例由验收脚本清理；没有使用本机 5432。
- 原目录 `D:\LLM\nurse-scheduling` 保持干净的 `main`；S16 在隔离 worktree 分支 `codex/s16-pattern-occurrence` 完成。
- 没有后台测试或求解任务。

## 2026-10-11 只读审核修正

GPT Pro 对 `73ac130..3388f37` 的只读增量审核确认：T13 的匹配布尔量公式本身正确，但重叠 rolling 窗口会为同一人员、同一起始日重复创建匹配变量。修正采用每条规则内、每名人员按起点复用匹配量；每个窗口的求和约束和软短缺量仍分别保留，独立校验器没有改为调用编译器。

### TDD 与规模证据

- 先加入 1 人、15 天、rolling 14、双步模式的模型规模断言；旧实现得到 56 个总变量，预期 44，测试按预期失败。复用后为 30 个 assignment + 14 个唯一匹配变量，T13 文件 `18 passed`。
- 对 200 人、31 天、rolling 14、双步模式实建 proto：修正前本地复现为 12,400 assignment、59,200 总变量、150,200 约束；修正后为 **12,400 assignment、18,400 总变量、27,800 约束**。该数据只证明建模去重，不等于已证明 200 人求解质量改善。
- T13、日期选择器、指纹、随机交叉验证、规则卡和求解聚焦回归合计 `91 passed`。随机校验继续由 CP-SAT 编译器与纯 Python 校验器分别计算。

### 剩余风险

- 原有 200 人质量问题不能直接归因于 T13 或 OR-Tools。现有合成输入的供需算术显示工时罚分存在正下界，可信基线与受控实验已另写为 [S18](../S18-solver-quality-baseline/spec.md)，尚未实施。
- 第一次完整检查在新增统计测试处得到 `194 passed, 1 failed`：测试错误地要求两个独立计时源严格满足大小关系；改为验证各字段自己的口径和非负值后，`test_solve.py` 13 项通过。第二次从头运行 `./tools/check.ps1` 全部通过：engine 195、API 296、Web 单元 6 + 浏览器 96、harness 8；格式、类型和构建均通过。
- 浏览器、API、worker、Chrome 和私有临时 PostgreSQL 均由脚本清理；未连接本机 5432。提交通过 `tools/commit-checked.sh` 再次执行同一完整检查；未推送。
