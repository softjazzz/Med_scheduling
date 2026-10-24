# S18 可行性预算：D/E/G 实现与 F0–F2 结果

日期：2026-10-23。依据：[Claude任务书](../../plans/2026-10-23-s18-feasibility-budget.md)。本报告在实现门禁启动前记录已发生的事实；实验和默认切换结论不得预填。当前实现默认仍为tier_share。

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

注册参数与顺序在tasks和已纳入实现提交的任务书。目录计划为docs/results/s18-feasibility-budget-20261023/，执行时绑定本轮已通过完整门禁的实现提交。F0两臂各10次、F1/F2各5次，严格串行；现阶段尚未运行，不填写表格或门槛通过。

只有G1–G5全过才单独切换默认；成功组质量分布不作为门槛，不宣称质量优化。中断停止保留，结果与默认切换各自完整门禁。本轮没有推送、5×5或分步求解授权。

环境恢复记录：恢复工作时未发现本项目遗留测试/求解进程；F盘短暂不可见且DSH-Ubuntu报MountVhd/ERROR_PATH_NOT_FOUND，用户挂载后已核对F:\WSL\DSH-Ubuntu\ext4.vhdx存在。只用合成数据，不读取密钥目录、不连接5432。完整门禁期间停止编辑仓库和其他本项目重任务。

实现门禁前还发现映像被Windows附加为PhysicalDrive2，WSL报ERROR_SHARING_VIOLATION。用户明确授权卸载该映像重试；普通Dismount-DiskImage和WSL定向卸载/停止状态下重试均未释放占用，当前会话非管理员，已请用户在管理员PowerShell释放该映像。完整门禁不能跳过harness；是否最终恢复及通过以实际日志和提交为准。门禁日志使用仓库外`nsched-feasibility-20261023-implementation-check.stdout.log`和`.stderr.log`，不覆盖旧日志。
