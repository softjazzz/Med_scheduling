# S18 200 人求解质量可信基线 — 实施计划

引用：[S18 规格](spec.md)、[约束模型](../../design/constraint-model.md)第 4、8 节、[S02 报告](../S02-soft-constraints/report.md)。实施前先确认 S16/S17 审核修正已提交。

## 1. 实现结构

### 1.1 固化输入与供需审计

- 从现有 `tools/synth/ward.py` 生成原压力案例，明确 `data_seed`；结果保存完整 payload 与 fingerprint，不复制生成逻辑到测试夹具。
- 在 `tools/bench/` 增加独立的供需审计模块，只依赖已验证问题、选择器和 `ProblemIndex` 的在册/可工作事实，不依赖 `ModelBuilder`、求解目标或 `solve()`。
- 对每条 T09 显式建立人员范围 `I`，只认证可安全归属的 `D_I`；覆盖下限与资质子集做包含/重叠去重，无法证明的结构返回“不支持”而不是猜值。
- 先用通用实现写 seed 0 的 `21,321` 回归，再覆盖总覆盖与资质子集重叠、班次集合、T09 人员范围、长期缺勤、中途入职、固定班次、非轮转人员和有效容差边界。

### 1.2 平衡案例与 witness

- 另建不替换原压力案例的平衡合成输入。
- 用构造算法生成完整 witness 班表；独立 `check/evaluate` 是验收 owner，求解器不能生成后再把同一结果冒充已知 witness。
- 固化 witness 的输入 fingerprint、完整规则集、版本和由同一班表得到的完整 soft 向量，作为 CI 可达上界；任何后续等价优化都必须保留该合法班表。
- 压力案例和每个 T13 变体只接受绑定自身 fingerprint 的 witness；缺少时记录缺失，不借用平衡案例或拼接多个 witness 的单项最好值。
- 阶段 2 使用 30 人、14 天的确定性交替轮转：28 人全期在册，1 人全期长期缺勤，1 人在第 8 天入职；每日固定 14 个 8 小时班次。入职人员在后半期替换 4 个原有排班格，不调用求解器。
- 平衡案例的逐人目标与该构造班表一致，所有 soft measure 可同时为零。CI 案例保留同一硬结构，将全期人员目标预先声明为 6 班，导致覆盖需求比折算目标多 24 个班次（`11,520` 分钟）；构造 witness 达到该独立下界且公平超额为零。
- witness 公开验收边界为“冻结输入 bundle + 冻结 witness bundle”：验证输入 fingerprint、规则集 fingerprint 和 witness 版本，再由独立校验器从单一 roster 重算全部 soft measures 与分层加权目标向量。全固定 roster 的求解只用于校对编译侧 measure，不参与 witness 构造或合法性判定。

### 1.3 观测与结果格式

- 阶段 3 的详细 TDD 执行步骤见 [S18 Stage 3 Solver Observability Implementation Plan](../../plans/2026-10-12-s18-stage3-observability.md)。
- 扩展 benchmark 结果 schema 并提升 schema 版本，明确 `data_seed`、`search_seed`、输入身份、模型规模采样阶段、阶段快照、最终重算质量和求解日志计数。
- 分开记录主排班 CP-SAT 与诊断子求解耗时；`SolveResult.stats` 只增加可由现有 API 完整保存的标量字段并升级为 v3，完整轨迹/list/dict 只进入显式启用的 benchmark 文件，不进入 API 持久化合同。
- 首次可行解、阶段结束解、最终解分别保存去标识化 roster；每次都通过独立质量函数重算。
- 首次可行解必须来自 CP-SAT 的第一次 solution callback；默认生产求解不安装回调、不保留历史 roster。模型 proto 样本、solver response/presolve 统计和 roster 快照分开命名，不能混用口径。
- 原始 proto 统计精确区分 boolean/integer，另存结构基线和按规则模板聚合的模型增量；观测 validator 重新编译同一输入逐项核对，不能信任结果 JSON 自报的计数。
- 优化层的原始 CP-SAT 状态、稳定 outcome、objective/bound、快照来源和 roster 必须一致；只有 `UNKNOWN` 可以明确标记为 `carried_forward`。每个中间层 roster 都要满足此前已经固定的全部词典序上界。
- 历史结果文件不改写；新 schema 使用新版本号和字段说明，避免把旧 `num_variables`、`wall_time_s` 误解为新口径。
- 阶段 3 先用已固化的 30 人 CI 受压输入验证完整合同；200 人压力案例与多 seed 对照仍属于阶段 4 非 CI 实验。

### 1.4 受控策略接口

- 阶段 4 的详细 TDD、实验重复数、晋级门槛和矩阵执行步骤见 [S18 Stage 4 Controlled Experiments Implementation Plan](../../plans/2026-10-12-s18-stage4-controlled-experiments.md)。
- 将预算分配与 hint 来源做成显式、可记录的求解选项，默认行为保持不变。
- 预算/hint 对比只改变被测维度，总时限、workers、payload 和业务规则保持一致；hint 离线准备成本单列。
- T13 消融作为声明的规则集变体构造，每组固化自己的 fingerprint、规则集和 witness，不在求解器里增加规则卡专用分支，也不宣称是同一问题的算法提升。
- workload-only/fairness-only 只移除软目标的优化参与，不删除任何硬规则；状态保持现有六类业务语义。

## 2. TDD 顺序

2026-10-14：开始执行 Claude 设计、用户批准的[第 1 步测量修订 2](../../plans/2026-10-13-s18-step1-measurement.md)。A（目标观测 v2）、B（缩放压力输入）、C（独立次数松弛）分别由三个 gpt-5.6-sol/medium 子代理负责；主代理维护共享规格、实验注册和集成。仅编辑/阅读并发，所有测试与求解由主代理串行排队；完整检查和正式实验期间全员停止编辑。公开测试边界沿用任务书的 solve、bundle/trial 校验、输入 bundle、次数模型求解/独立校验及合法班表投影。每个行为逐项红灯后最小实现，不模拟求解器。子代理不提交；主代理通过受控脚本统一提交，先实现后绑定提交运行实验，不推送。

2026-10-13用户授权优先继续200人质量问题：执行[质量恢复计划](../../plans/2026-10-13-s18-quality-resumption.md)，先补最小实验可信性缺口，再在干净实现提交上重跑三次筛选；UI等剩余整改暂挂、不作完成处理。

2026-10-13门禁阻断补修：沿用公开solve及S18 bundle严格校验入口，模拟低精度时钟在短阶段内不跳变，先观察阶段耗时包不住真实solver wall time的失败，再将该阶段两端采样改为perf_counter；预算时钟不动，容差不改。串行重跑原8-arm机制及引擎全套后重新执行受控提交门禁。此补修不等于恢复200人实验或完成S18其余证据加固。

1. 输入身份和供需审计失败测试 → 最小审计实现。
2. 平衡案例/witness 失败测试 → 构造并由独立校验验收。
3. 结果 schema 与阶段快照失败测试 → 观测实现。
4. 中等规模 CI 基准失败测试 → 固定可达质量上界。
5. 非 CI 的 200 人实验先做固定基准的单变量筛选，再对少数入选策略展开数据/搜索 seed 矩阵；预先固定重复次数，报告分布，不把单次运行写成结论。
6. 根据证据决定是否另立“预算策略”“有效下界/紧界”或更重搜索优化切片。

## 3. 实验矩阵

2026-10-13：质量恢复计划的最小加固已提交 `6c30817`，其后30人机制与原注册200人8×3全部完成，见[报告](rescreen-2026-10-13.md)。原晋级结果为空，5×5尚未运行。用户已批准[完整解hint单变量设计](../../plans/2026-10-13-s18-full-solution-hint.md)：新模式与baseline在同一新提交上各三次，原默认值、预算及晋级门槛不变；不得把未执行矩阵勾选完成。

| 阶段 / 维度 | 取值 |
|---|---|
| 单变量基准 | 固定数据 seed、搜索 seed、workers 和总预算；每次只改变预算 / hint / T13 / 诊断目标之一 |
| 数据 seed | 筛选后的少数策略再扩展到 0–4 |
| 搜索 seed | 0–4；原数据 seed 0 / 搜索 seed 0 / 8 workers 的重复次数在运行前固定 |
| 预算 | 当前策略；high 优先；总时限相同 |
| hint | 无；当前 assignment；与同输入绑定且独立校验通过的良好 witness |
| 已批准增量hint | `current_solution`完整原始向量；`5de78aa`两臂各三次已完成，原加权门槛入选但公平退化，见[报告](full-hint-2026-10-13.md)；5×5待续，不切换生产 |
| T13 声明变体 | 无；月度；rolling；月度 + rolling；各自固化 fingerprint 和评分规则 |
| 诊断目标 | workload-only；fairness-only；完整规则（最终评分 owner）；硬规则始终保留 |

固定单变量筛选使用 data seed 0、search seed 0、8 workers、60 秒，每 arm 三次串行重复；共享基础 arm，不为每个 factor 重新挑一次基础最好结果。只有三次均可发布、完整目标分布不劣且满足预注册改善门槛的同问题策略才可进入矩阵，最多两个。T13 和 partial-objective 只作声明/诊断，不参与策略晋级。矩阵始终包含 baseline，使用 data/search seed 0–4、每格一次；seed 0/0 的三次筛选分布另行保留。

先完成单变量对照，只把预先声明的入选策略扩展到 `5 × 5` 数据/搜索 seed；不得机械执行全部维度的 1,800 组笛卡尔积后推断单一根因。

## 4. 风险与控制

| 风险 | 控制 |
|---|---|
| 把不可达目标当作搜索失败 | 同时报告解析下界与合法 witness 上界 |
| 基准为追求好看而漂移 | 固化 payload、fingerprint、提交和生成参数；原压力案例不可修改 |
| 多次运行耗时过高 | 200 人矩阵非 CI；先做单变量和中等规模测试 |
| 阶段状态被误读 | 分开可行性状态、每层状态与整体状态；只有已有合法班表但质量层未全部证优才是 `time_limit`，其余保持 `infeasible` / `unknown` / `error` / `feasible` / `optimal` |
| 诊断消融改变业务目标 | 只用于定位；所有候选班表最终按完整原规则重算 |
| hint 或 witness 成为隐式硬约束 | hint 仅建议；合法性和质量由独立校验器重新计算 |
| 过早引入复杂算法 | LNS、分解、对称性破除和换求解器留给证据驱动的后续规格 |

## 5. 文档与提交

- 更新 `tasks.md`、切片索引、约束模型性能口径、结果 schema 说明和完成报告。
- 所有结果只使用合成数据；不连接本机 5432，不读取或记录密钥。
- 完整检查期间不改文件、不并行跑重任务；仅用 `tools/commit-checked.sh` 提交，不推送。
