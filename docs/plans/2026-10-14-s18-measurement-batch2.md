# S18 第一步测量：中断后的第二批注册

日期：2026-10-14。依据：用户要求继续完成实验与结果交付，以及原任务书第 5 节“中断保留 incomplete；重跑必须作为新的注册批次”。

## 第一批事实

- 实现提交：`e92615b4b97cf48f54109c5f14841ca9e2b927d6`。
- 原目录：`docs/results/s18-step1-measurement-20261013/`，保留全部原始字节。
- 执行会话退出码 `1073807364`；最后输出为 `m1-search-9`。进程已结束，未捕获 Python traceback；根因未知，不归因于 OR-Tools。
- manifest 保持 `incomplete`，已记录 M2 十次、M1 十次，共 20 次；C 零次，未落盘 M0。不能据此断言 M0 从未开始。
- 只读命令 `uv run --project engine python tools/bench/s18_measurement.py validate --out-dir docs/results/s18-step1-measurement-20261013` 返回 `completion_status: incomplete`，退出码 0；已有文件及哈希校验通过，不等于完整实验完成。

## 第二批预注册（执行前）

- 新目录：`docs/results/s18-step1-measurement-20261014-batch2/`。不续写第一批，不合并两批数据，不择优挑选。
- 仍使用上述实现提交和已提交的 `s18_measurement.py run`，不改引擎、工具实现、评分或容差。
- 完整执行 M2 → M1 → M0 → C，而非只重跑结果较差的种子。M2/M1/M0 分别 50/100/200 人、data seed 0、30/60/60 秒；各 search seed 0–9、8 workers、current_assignment、trace 开启，其他控制全部沿用原注册。
- C 输入顺序、每调用 60 秒、每输入 600 秒、总计 3600 秒和遍历/截止规则全部不变。新批次预算不用于补足第一批结果；两批分别报告实际完成范围。
- 使用独立隐藏进程和仓库外 stdout/stderr 日志承载同一 CLI，以降低交互执行会话中断的影响；此方式不能保证机器或应用异常时存活。严格串行，无其他本项目测试/求解并行。
- 新 manifest 必须在首个求解前落盘，绑定全部参数和来源提交；任何再次中断保留现场，不自动无限重试。
- 实验期间不编辑仓库。结束后独立验证、报告、同步任务状态，再走完整受控提交，不推送。

这不是新的求解策略，也不授权进入第二步优化或 5×5 矩阵。原任务书的其余验收与报告要求保持不变。
