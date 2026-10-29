# S18 可行性预算：D/E/G 实现与 F0–F2 结果

日期：2026-10-23。依据：[Claude任务书](../../plans/2026-10-23-s18-feasibility-budget.md)。D/E/G实现及F0–F2正式结果已交付；G1/G2/G3/G5通过、G4未通过，生产默认保持tier_share，不执行默认切换提交。完整结果及门槛证据见第6节。

## 1. 实现及验收边界

- D：SolveOptions.feasibility_budget支持tier_share/remaining。remaining只给现有单次无目标可行性调用分配同一次clock.remaining读数，不重试；tier_share及质量层公式保持原样。stats保存模式和发起前剩余时间。API按现有标量合同原样持久化，没有新增业务请求参数。
- E：UNKNOWN消息包含分配预算、引擎已用时间、总时限和“未找到合规班表/未证明无解”；不无依据宣称已到时限。旧产物消息一字节未改。
- bench：新TrialSpec显式声明模式时身份必须带字段，run和失败telemetry必须匹配且严格检查同读数预算公式。旧TrialSpec缺字段使用None哨兵，身份保持旧格式、历史缺字段只读tier_share；执行旧实验注册也显式tier_share，避免以后默认切换改变旧注册控制。
- F：新工具tools/bench/s18_feasibility_budget.py注册30次，F0偶数seed A/B、奇数seed B/A，再F1、F2；输入、参数、提交、顺序与文件SHA256绑定。首次求解前写manifest，目录存在拒绝启动；每次严格trial校验；完成前独立目录校验全部结果并重算G1–G5。UNKNOWN不补零，中断写incomplete后停止，不自动续跑。
- G：报告和附表只追加更正，tasks把AC-20正文与实验硬墙钟分开关闭，并登记未完成T4.7d。旧results及冻结保护测试保持原字节。

公开测试入口沿用任务书已约定的solve/capture_trace、evaluate、trial/run及目录validator、现有API worker统计往返。测试只模拟Python预算时钟；对首个模型目标的观测包装仍调用真实CpSolver.solve，没有伪造求解状态或评分。近截止测试确认第一调用无目标、后两层UNKNOWN、budget=0并沿用合法上一解。

## 2. 实际红绿及检查记录

以下命令在仓库根执行时使用uv run --project engine pytest；在engine目录执行时用uv run pytest。

| 验收 | 红灯 | 绿灯 |
|---|---|---|
| remaining同读数预算 | tests/solve/test_feasibility_budget.py：1 failed/2.59s，SolveOptions缺参数 | 同项1 passed/1.53s |
| UNKNOWN实际文案 | 同文件：2 failed、4 passed/2.42s，仍为旧reached消息 | 改文案后7 passed/2.26s |
| 成功/失败模式绑定与篡改拒绝 | tests/bench/test_s18_feasibility_budget.py：2 failed/1.36s，TrialSpec缺参数 | 2 passed/4.14s |
| F注册/目录保护 | 同文件新增两项：2 failed、2 passed/2.27s，缺新模块 | 后续156项集成回归包含此四项全部通过 |
| solve及bench集成 | 155 passed、1 failed/37.21s；旧test_time_limit_without_solution_is_unknown要求包含time limit | 保留该描述且移除无依据的reached；同组156 passed/35.80s |
| API标量stats往返 | 复用现有测试新增模式/剩余时间字段，不声称新生产缺陷红灯 | test_worker_keeps_benchmark_trace_disabled_and_persists_only_scalar_stats：1 passed/7.19s |

集成命令：在engine目录执行`uv run pytest tests/solve tests/bench/test_s18_feasibility_budget.py tests/bench/test_s18_experiment.py tests/bench/test_s18_objectives_v2.py tests/bench/test_s18_trial_integrity.py tests/bench/test_s18_observability.py -q`。格式及Ruff通过，engine目录的Pyright（包含新工具）0 errors/0 warnings。一次从仓库根错误启动的Pyright扫到API等未配置路径，报312 errors/15 warnings；纠正为项目目录检查后通过，没有据此修改其他模块或依赖。

实现门禁将通过tools/commit-checked.sh -F <仓库外消息>执行；完整通过与最终实现hash以脚本实际输出及后续结果记录为准。本段不把聚焦回归当完整门禁。

## 3. 文案流向排查

用rg查找旧文案、result.message、solve_result、load_result、job_out及AI工具目录，结合实际调用代码确认：

1. engine/src/nsched_engine/solve.py的UNKNOWN返回SolveResult.message。
2. api/src/nsched_api/jobs.py::write_result把result.message原样写入solve_result.message；新增stats通过既有标量筛选保存，API往返测试覆盖字段值。
3. api/src/nsched_api/routes/jobs.py的历史列表和单任务查询经load_result→result_out（dict原样复制）→job_out嵌入result，不改写文案。
4. web/src/components/ResultPanel.tsx从RESULT_TEXT[result.status]取title；固定文案在web/src/labels.ts，unknown为“在时间预算内既没有找到合规班表，也没能证明排不出，请延长时间或放宽规则后重试”。没有直接显示result.message，也没有把它转述成“已用完时间”，按任务书不改UI。
5. api/src/nsched_api/ai/tools.py当前六类工具为科室资料、规则搜索、人员查询、草案编译、提议状态与规则提议，没有读取solve_result/load_result/job_out的入口。工具错误自己的message不来自本次求解消息；未发现本消息进入AI工具的路径。

旧冻结结果中tier_share的“time limit ... reached”文案在提前返回UNKNOWN时可能失实，历史原文保留。

## 4. AC-20核对与差异

详见[旧报告2026-10-23更正](step1-measurement-2026-10-13.md#2026-10-23-更正)的逐输入UTC时间表。当前mtime与Claude给出的七个间隔差约-0.04/+0.01/-0.04/+0.00/+0.03/-0.04/+0.02秒，属于其0.1秒取整差异。单输入与总硬墙钟未达标，已求解格的下界证据保留；本轮不实现T4.7d，不重跑旧批。

## 5. F0–F2预注册及待执行事项

实现阶段预注册：参数与顺序在tasks和已纳入实现提交的任务书。目录为docs/results/s18-feasibility-budget-20261023/，绑定已通过完整门禁的实现提交。F0两臂各10次、F1/F2各5次，严格串行；实现提交时尚未运行，之后正式执行结果见第6节。

只有G1–G5全过才单独切换默认；成功组质量分布不作为门槛，不宣称质量优化。中断停止保留，结果与默认切换各自完整门禁。本轮没有推送、5×5或分步求解授权。

环境恢复记录：恢复工作时未发现本项目遗留测试/求解进程；F盘短暂不可见且DSH-Ubuntu报MountVhd/ERROR_PATH_NOT_FOUND，用户挂载后已核对F:\WSL\DSH-Ubuntu\ext4.vhdx存在。只用合成数据，不读取密钥目录、不连接5432。完整门禁期间停止编辑仓库和其他本项目重任务。

实现门禁前还发现映像被Windows附加为PhysicalDrive2，WSL报ERROR_SHARING_VIOLATION。用户明确授权卸载该映像重试；普通Dismount-DiskImage和WSL定向卸载/停止状态下重试均未释放占用，当前会话非管理员，已请用户在管理员PowerShell释放该映像。完整门禁不能跳过harness；是否最终恢复及通过以实际日志和提交为准。门禁日志使用仓库外`nsched-feasibility-20261023-implementation-check.stdout.log`和`.stderr.log`，不覆盖旧日志。

## 6. F0–F2正式结果

执行来源：`d7058aef761c4063f66c253a206dfc58298d6f33`。新目录 [manifest](../../results/s18-feasibility-budget-20261023/manifest.json) 绑定30份trial原始字节、顺序、参数和来源；CLI最终返回complete，内置完整目录validator两次通过。没有中断或重跑。实现默认tier_share，结果阶段不改生产默认。

实际执行命令：

```powershell
engine/.venv/Scripts/python.exe -u tools/bench/s18_feasibility_budget.py run --source-commit d7058aef761c4063f66c253a206dfc58298d6f33 --out-dir docs/results/s18-feasibility-budget-20261023
```

由独立隐藏进程串行执行；仓库外stdout/stderr为`C:/Users/Coldplay/AppData/Local/Temp/nsched-feasibility-20261023-experiment.stdout.log`及`.stderr.log`，stderr为空。原始JSON没有重写。

### 6.1 原始表格

工时是T09非加权分钟罚分；夜/周末为实际极差；high/normal为完整规则加权目标。首次可行为可行性调用内的callback wall time，不含建模。引擎耗时为端到端。预算和remaining列保留可核对读数，展示四舍五入不替代JSON精确相等校验。unknown/error不计为零（本批未发生）。

| trial | 状态 | 工时分钟 | 夜极差 | 周末极差 | high | normal | 首次可行秒 | 引擎秒 | 可行性预算秒 | remaining秒 |
|---|---|---|---|---|---|---|---|---|---|---|
| f0-tier_share-s0 | time_limit | 120821 | 9 | 6 | 121661 | 215 | 16.133 | 61.141 | 28 | 56 |
| f0-remaining-s0 | time_limit | 50571 | 7 | 7 | 51351 | 95 | 12.428 | 60.718 | 56.219 | 56.219 |
| f0-remaining-s1 | time_limit | 38369 | 7 | 7 | 39149 | 210 | 8.509 | 61.453 | 56.891 | 56.891 |
| f0-tier_share-s1 | time_limit | 78999 | 7 | 6 | 79719 | 129 | 11.885 | 61.375 | 27.477 | 54.953 |
| f0-tier_share-s2 | time_limit | 138379 | 8 | 5 | 139099 | 176 | 18.288 | 60.89 | 27.523 | 55.047 |
| f0-remaining-s2 | time_limit | 65326 | 7 | 5 | 65986 | 224 | 10.223 | 61.297 | 54.437 | 54.437 |
| f0-remaining-s3 | time_limit | 53326 | 7 | 6 | 54046 | 141 | 13.087 | 61.094 | 56.828 | 56.828 |
| f0-tier_share-s3 | time_limit | 55788 | 7 | 6 | 56508 | 240 | 14.038 | 61.594 | 28.11 | 56.219 |
| f0-tier_share-s4 | time_limit | 105924 | 8 | 7 | 106764 | 287 | 27.331 | 60.968 | 28.36 | 56.719 |
| f0-remaining-s4 | time_limit | 90084 | 8 | 6 | 90864 | 194 | 15.148 | 61.86 | 57.421 | 57.421 |
| f0-remaining-s5 | time_limit | 84402 | 7 | 7 | 85182 | 262 | 16.392 | 60.937 | 55.329 | 55.329 |
| f0-tier_share-s5 | time_limit | 63158 | 7 | 7 | 63938 | 123 | 13.293 | 60.969 | 27.844 | 55.688 |
| f0-tier_share-s6 | time_limit | 64521 | 7 | 6 | 65241 | 87 | 11.707 | 61.094 | 28.125 | 56.25 |
| f0-remaining-s6 | time_limit | 66720 | 7 | 7 | 67500 | 119 | 11.564 | 61.234 | 56.657 | 56.657 |
| f0-remaining-s7 | time_limit | 52366 | 7 | 6 | 53086 | 229 | 20.132 | 61.032 | 56.109 | 56.109 |
| f0-tier_share-s7 | time_limit | 87701 | 8 | 8 | 88601 | 206 | 16.995 | 62.515 | 28.125 | 56.25 |
| f0-tier_share-s8 | time_limit | 96449 | 9 | 7 | 97349 | 132 | 19.264 | 60.859 | 27.633 | 55.266 |
| f0-remaining-s8 | time_limit | 52661 | 8 | 5 | 53381 | 245 | 11.528 | 61.625 | 57.375 | 57.375 |
| f0-remaining-s9 | time_limit | 70297 | 7 | 8 | 71137 | 167 | 14.658 | 61 | 56.11 | 56.11 |
| f0-tier_share-s9 | time_limit | 67061 | 8 | 8 | 67961 | 140 | 14.45 | 60.954 | 27.758 | 55.515 |
| f1-remaining-s0 | time_limit | 0 | 1 | 1 | 60 | 0 | 2.039 | 21.969 | 28.953 | 28.953 |
| f1-remaining-s1 | time_limit | 0 | 1 | 1 | 60 | 0 | 1.158 | 21.594 | 29.422 | 29.422 |
| f1-remaining-s2 | optimal | 0 | 1 | 1 | 60 | 0 | 1.129 | 21.531 | 29.313 | 29.313 |
| f1-remaining-s3 | time_limit | 0 | 5 | 2 | 360 | 0 | 1.983 | 25.75 | 29.079 | 29.079 |
| f1-remaining-s4 | time_limit | 0 | 3 | 3 | 300 | 0 | 1.815 | 25.047 | 29.187 | 29.187 |
| f2-remaining-s0 | time_limit | 0 | 4 | 5 | 480 | 8 | 8.491 | 60.641 | 58.187 | 58.187 |
| f2-remaining-s1 | time_limit | 77 | 4 | 4 | 497 | 0 | 2.825 | 57.953 | 56.688 | 56.688 |
| f2-remaining-s2 | time_limit | 759 | 2 | 3 | 999 | 0 | 2.863 | 53.078 | 58.609 | 58.609 |
| f2-remaining-s3 | time_limit | 1517 | 6 | 2 | 1937 | 0 | 6.18 | 57.407 | 58.062 | 58.062 |
| f2-remaining-s4 | time_limit | 0 | 4 | 4 | 420 | 0 | 4.941 | 60.484 | 58.157 | 58.157 |

### 6.2 完整分布

| 组 | 状态计数 | 可发布 |
|---|---|---|
| f0/tier_share | {"time_limit": 10} | 10 |
| f0/remaining | {"time_limit": 10} | 10 |
| f1/remaining | {"time_limit": 4, "optimal": 1} | 5 |
| f2/remaining | {"time_limit": 5} | 5 |

| 组 | 指标 | 数量 | 最小 / 中位 / 最大 |
|---|---|---|---|
| f0/tier_share | hours | 10 | 55788 / 83350 / 138379 |
| f0/tier_share | night | 10 | 7 / 8 / 9 |
| f0/tier_share | weekend | 10 | 5 / 6.5 / 8 |
| f0/tier_share | high | 10 | 56508 / 84160 / 139099 |
| f0/tier_share | normal | 10 | 87 / 158 / 287 |
| f0/tier_share | first | 10 | 11.707 / 15.292 / 27.331 |
| f0/tier_share | engine | 10 | 60.859 / 61.032 / 62.515 |
| f0/tier_share | budget | 10 | 27.477 / 27.922 / 28.36 |
| f0/remaining | hours | 10 | 38369 / 59326 / 90084 |
| f0/remaining | night | 10 | 7 / 7 / 8 |
| f0/remaining | weekend | 10 | 5 / 6.5 / 8 |
| f0/remaining | high | 10 | 39149 / 60016 / 90864 |
| f0/remaining | normal | 10 | 95 / 202 / 262 |
| f0/remaining | first | 10 | 8.509 / 12.758 / 20.132 |
| f0/remaining | engine | 10 | 60.718 / 61.164 / 61.86 |
| f0/remaining | budget | 10 | 54.437 / 56.438 / 57.421 |
| f1/remaining | hours | 5 | 0 / 0 / 0 |
| f1/remaining | night | 5 | 1 / 1 / 5 |
| f1/remaining | weekend | 5 | 1 / 1 / 3 |
| f1/remaining | high | 5 | 60 / 60 / 360 |
| f1/remaining | normal | 5 | 0 / 0 / 0 |
| f1/remaining | first | 5 | 1.129 / 1.815 / 2.039 |
| f1/remaining | engine | 5 | 21.531 / 21.969 / 25.75 |
| f1/remaining | budget | 5 | 28.953 / 29.187 / 29.422 |
| f2/remaining | hours | 5 | 0 / 77 / 1517 |
| f2/remaining | night | 5 | 2 / 4 / 6 |
| f2/remaining | weekend | 5 | 2 / 4 / 5 |
| f2/remaining | high | 5 | 420 / 497 / 1937 |
| f2/remaining | normal | 5 | 0 / 0 / 8 |
| f2/remaining | first | 5 | 2.825 / 4.941 / 8.491 |
| f2/remaining | engine | 5 | 53.078 / 57.953 / 60.641 |
| f2/remaining | budget | 5 | 56.688 / 58.157 / 58.609 |

### 6.3 G1–G5逐项判定

| 门槛 | 结果 | 证据 |
|---|---|---|
| G1 | 通过 | 全部30份可发布班表经validate_trial/validate_run_bundle独立重算：硬违规0、全部soft measures一致；完整目录校验通过 |
| G2 | 通过 | F0两臂unknown+error均0，可发布均10：remaining不增失败且不降可发布数 |
| G3 | 通过 | 十个search seed逐对核对，两臂均可发布，没有A可发布而B不可发布 |
| G4 | 未通过 | F1/F2共10/10可发布，但F2 seed1/2/3工时罚分77/759/1517，只有7/10工时为0 |
| G5 | 通过 | 全部20次remaining运行由严格validator检查budget_s精确等于同次feasibility_remaining_before_s；冻结保护另逐份断言 |

G1/G5不是信任manifest里的布尔值：目录validator首先逐份执行公开trial/run校验；不满足硬/soft一致性或同读数精确预算会直接拒绝，再复算全部门槛与manifest比对。

**决定：G4未通过，不执行默认值切换提交，生产默认继续tier_share。** 这已按任务书完成条件判定，不通过修改门槛或选择性重跑争取晋级。两臂成功运行的质量差异不属于F0晋级条件；8workers搜索不确定，本批没有出现unknown，不能据此证明解决历史失败或提高可发布率。表中质量分布也不能写成质量改善。200人整体质量仍未解决。

### 6.4 完成范围与后续

D/E/G实现和F0–F2采集、严格校验、完整分布及门槛判定已完成。G4失败，默认切换按合同不执行；T4.7d、加强下界、5×5及分步求解均未启动，由Claude审核后与用户确定下一任务。

实现受控提交为`d7058aef761c4063f66c253a206dfc58298d6f33`：engine553/435.62s、API434/345.92s、Web6+134、harness8全部通过，格式、类型和构建通过；日志见仓库外implementation-check.stdout/stderr。WSL最终在该完整门禁中恢复并通过harness；无法仅凭现有日志确定用户哪一步释放了System占用，不能编造修复归因。

结果提交将包含一项公开目录校验和逐字节冻结保护测试，完整门禁启动前冻结本报告；实际结果提交hash/最终门禁摘要以成功受控脚本输出及交付消息为凭据，不预填未运行结果。无推送，原有results及旧冻结保护测试不改。

结果冻结保护实际执行：`uv run pytest tests/bench/test_s18_feasibility_budget_results.py -q`（engine目录）**1 passed/84.66s**。该项针对已生成证据，新增保护直接通过，不声称生产缺陷红灯；公开目录validator复算全部班表/评分/控制/门槛，再核对manifest及30份载荷逐字节SHA256、20次remaining精确预算和G4失败数组。初次Ruff检查提示两处长行，经format修正排版，未修改断言语义或JSON。

结果受控门禁入口仍为`tools/commit-checked.sh -F <仓库外消息>`；仓库外日志`C:/Users/Coldplay/AppData/Local/Temp/nsched-feasibility-20261023-results-check.stdout.log` / `.stderr.log`。记录在门禁开始前冻结，后续通过与提交hash以实际输出为准。由于G4不通过，没有默认值切换提交。
