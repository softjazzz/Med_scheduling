# S18 200 人求解质量可信基线 — 阶段 1–4 实施中报告

> **2026-10-24：已按用户范围调整阶段结题。** 当前处置及 AC-01 至 AC-22 的逐项证据见[结题报告](closure-2026-10-24.md)。本页保留历史实施阶段的原始报告，不代表现仍授权继续矩阵；200 人质量问题未解决。

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-13 |
| 状态 | **完整hint追加筛选完成：加权目标入选但公平退化；200人整体质量仍未解决，5×5未执行** |
| 范围 | 阶段1–3、4A、T4.0a–d、T4.6；T4.1–T4.5部分完成 |
| 分支 | `codex/s18-quality-baseline` |

## 1. 交付物

### 2026-10-13：完整解hint同提交六次筛选完成（T4.6）

详见[增量完整报告](full-hint-2026-10-13.md)。实现`5de78aa`完整门禁通过，30人两臂optimal、200人两臂各三次time_limit且全部严格复算。high/normal中位数56,820/176→51,612/89，按原合同入选hint-full；但夜班/周末极差7/5→9/6，不能称全面质量改善。一次response目标差619保留，生产默认不变；未启动矩阵、不推送。历史8×3没有晋级的结论仍只针对原来那批arm。

### 2026-10-13：重新筛选完成，但没有整体改善方案（T4.0c）

详见[重新筛选完整报告](rescreen-2026-10-13.md)及[24次清单](../../results/s18-stage4-rescreen-20261013/manifest.json)。实现提交 `6c30817` 完整检查通过（engine421/API433/Web6+134/harness8）；其后30人8-arm均optimal，200人原注册8×3全部串行完成，15个time_limit、9个T13 unknown。每份结果严格验证，全部三次分布和失败如实保留，旧结果未覆盖。冻结保护测试2 passed/48.27s。

baseline工时/夜班/周末极差中位数为34,669分钟/7/6。high-first工时降至27,407，但normal从8退化到299，不满足原门槛；关闭hint退化。workload-only工时中位数22,978，fairness-only夜班/周末均1/1，但二者不能拼成同一份班表，也不能当作完整目标改善。T13首次feasibility实际搜索约29秒即unknown，现行策略未使用其余约半分钟预算；不是证明无解。该批`selected_for_matrix=[]`，5×5未运行。完整解hint在该批结束时尚未实现；之后已获用户批准并完成T4.6追加对照，见本文顶部。

下方旧日期章节保留其发生时的事实；当前状态以上述新批次为准，不再使用“旧零预算导致无法比较”描述本次有效搜索。

结果受控提交`2ebf89d`完整检查为engine423/API433/Web6+134/harness8。提交后发现Git的CRLF→LF转换会使原始字节哈希失效；已按TDD补修当前目录字节保真及新writer显式LF，未改实验内容/哈希/评分。两项先红后绿，相关19项通过；精确目录索引恢复原始字节，补修继续走完整门禁。详见[新报告§7](rescreen-2026-10-13.md#7-结果提交与-git-字节保真补修)。

### 2026-10-13：质量恢复前的最小证据加固（T4.0b）

用户在200人质量问题讨论后要求继续，本批优先恢复S18可信筛选；UI/业务剩余整改暂挂且仍未完成。基线0fe1317，仍在D:/LLM/nurse-scheduling，不推送。详细计划见[质量恢复计划](../../plans/2026-10-13-s18-quality-resumption.md)。

实际交付：非发布trial核对真实solver调用、状态、控制、有限计时和计数；清单拒绝混合提交/OR-Tools版本、重复trial/arm重复号/文件、重复间控制漂移及错baseline；T13按完整payload验证仅新增已注册规则；screening入口在写文件前校验完整8×3注册与顺序；CLI执行前绑定当前HEAD并拒绝实现脏状态。旧产物离线validator不要求当前HEAD，旧24次失败记录保留原文件。

新增观测扩展`nsched-s18-objectives/v1`，分别保存精确objective、原始response_objective及两者差值。精确值仍控制下一层上界，原始差异不被覆盖或要求人为归零。认证hint离线构造/认证成本与引擎内部hint校验成本分列，不移动原总预算时钟。历史schema不补写不存在的数据。本批不修改模型、权重、预算分配或默认hint，不声称已有质量改善。

实际TDD（全部真实CP-SAT，主代理串行执行）：

- `uv run pytest tests/bench/test_s18_trial_integrity.py -q --tb=short`：初始8 failed/1.65s（失败trial控制重新标注及unknown冒充证明/错误）→8 passed/0.79s；再加来源/重复/T13/CLI反例，7 failed、8 passed/6.12s→15 passed/2.02s。
- 非发布调用细节追加6种篡改及真实INFEASIBLE：3 failed、19 passed/1.97s（虚构首次解/目标、负计数）；修正后连原实验回归37 passed/17.42s。
- 不完整注册和hint成本：2 failed/1.16s→完整性24 passed/2.09s；stats层负数/NaN/别名篡改7 failed/0.99s→完整性加原实验46 passed/17.10s。
- `uv run pytest tests/bench/test_s18_raw_objective.py -q --tb=short`：原始观测字段1 failed/1.19s→1 passed/1.13s；删除字段和hint校验成本3 failed、1 passed/1.47s；hint计时6 failed/1.64s。其余数值、历史兼容等为保护测试，不追认先红。
- 相邻回归曾出现2 failed、50 passed/12.99s：新增差值校验前置遮蔽了既有“solver-call objective”和“fixed high objective”的拒绝路径。将新增校验移至既有校验之后，未修改既有断言。
- 最终 `uv run pytest tests/bench tests/solve -q --tb=short`：**170 passed/45.47s**。Ruff/Pyright均0错误，64文件格式检查通过。中间类型检查发现preparation可空类型已收窄；子代理从根目录格式化导致tools文件采用不同宽度，已由engine目录配置重新格式化。

完整门禁由`tools/commit-checked.sh -F <仓库外消息文件>`执行，成功后才产生包含本记录的实现提交。检查期间不修改文件/不并行测试。此时新200人筛选尚未开始，不得把170项机制/边界测试当成质量结论；实现提交后使用新结果目录运行30人机制及200人原注册8×3。

### 2026-10-13：S19提交门禁暴露的阶段计时补修

受控提交engine287 passed/1 failed：30人8-arm机制的high层外部计时短于solver wall time。仓库外原链路串行5次第5次复现，分别为0.156与0.1679924秒；当前Python3.12的monotonic使用GetTickCount64，分辨率15.625ms，超过validator的10ms容差。阶段代码完整包住本层solver，没有发现区间漏包或关联错位。仅替换诊断进程时钟为perf_counter的5次对照通过。

公开solve回归模拟同一粗时钟tick内不跳变，真实求解未模拟：先1 failed/0.80s，外层0、solver0.0097891秒。最小实现仅把质量阶段起止采样改为perf_counter，未改预算时钟、策略、校验容差、历史产物。相关solve观测/实验28项和bundle观测20项通过；最终check.ps1引擎289/API433/Web6+134/harness8全部通过。此前S19失败记录保留，最终受控提交身份查Git。并未恢复200人筛选，也未完成其他结果验证加固；其他统计/预算时钟的系统性评审仍留后续，不夸大为200人质量改善。

| 交付物 | 位置 |
|---|---|
| 固化的 200 人完整合成 payload、data seed、生成参数、基线提交和 fingerprint | `docs/results/s18-pressure-200-seed-0.json` |
| 独立供需审计器及命令行入口 | `tools/bench/s18_supply_audit.py` |
| 不复制生成逻辑的压力输入入口 | `tools/bench/s18_input.py` |
| 可复算的逐日、逐班覆盖和逐人员容量审计结果 | `docs/results/s18-supply-audit-200-seed-0.json` |
| 行为与边界测试 | `engine/tests/bench/test_s18_supply_audit.py` |
| 30 人、14 天的平衡输入及同输入 witness | `docs/results/s18-balanced-30.json`、`docs/results/s18-balanced-30-witness.json` |
| 含长期缺勤、中途入职和正供需下界的中等规模 CI 输入及 witness | `docs/results/s18-ci-pressure-30.json`、`docs/results/s18-ci-pressure-30-witness.json` |
| 非求解的构造器、witness 绑定/评分/固定适配器 | `tools/bench/s18_cases.py`、`tools/bench/s18_witness.py` |
| witness 安全边界、solver/checker 一致性和 CI 质量门槛测试 | `engine/tests/bench/test_s18_witness.py` |
| opt-in 求解轨迹、stats v3、诊断子求解计时 | `engine/src/nsched_engine/solve.py`、`engine/src/nsched_engine/diagnose.py` |
| 独立 T09/T10/下界质量报告 | `tools/bench/s18_quality.py` |
| 观测运行器与严格 validator | `tools/bench/s18_observe.py` |
| 阶段 3 聚焦测试 | `engine/tests/solve/test_observability.py`、`engine/tests/bench/test_s18_quality.py`、`engine/tests/bench/test_s18_observability.py` |
| 绑定实现提交的 30 人冻结观测产物 | `docs/results/s18-observability-ci-pressure-30-search-0.json` |
| 阶段 4 策略、trial/manifest validator 与矩阵筛选器 | `engine/src/nsched_engine/solve.py`、`tools/bench/s18_observe.py`、`tools/bench/s18_experiment.py` |
| T13 四声明变体构造器与三份 200 人冻结输入 | `tools/bench/s18_variants.py`、`docs/results/s18-pressure-200-seed-0-t13-*.json` |
| 阶段 4 合同测试 | `engine/tests/solve/test_experiment_strategies.py`、`engine/tests/bench/test_s18_observability.py`、`engine/tests/bench/test_s18_variants.py`、`engine/tests/bench/test_s18_experiment.py` |
| 绑定 `c2dd7d3` 的 30 人机制验收 | `docs/results/s18-stage4-ci-mechanism.json` |
| 200 人 24 次筛选 trial、哈希清单和状态汇总 | `docs/results/s18-stage4-screening/`、`docs/results/s18-stage4-screening-manifest.json` |
| 200 人矩阵候选 data seed 1–4 冻结输入 | `docs/results/s18-pressure-200-seed-1.json` 至 `s18-pressure-200-seed-4.json` |
| 绑定 `96fc52e` 的 200 人建模恢复产物 | `docs/results/s18-stage4-build-recovery-200-seed-0.json` |

## 2. 验收对照

| AC | 阶段结论 | 证据 |
|---|---|---|
| AC-01 | `data_seed` 已独立命名并进入输入身份；搜索 seed 属于后续求解生命周期阶段 | 固化输入顶层字段；确定性测试 |
| AC-02 | 原 S02 的 200 人、31 天、seed 0、soft payload 未修改业务含义 | fingerprint 仍为 `sha256:3399fa14adc070ad15e979510cc44ee937cd4890fdb2988e1b70b52fa74a5eb3`；固化文件与生成器逐字段相等 |
| AC-03 | seed 0 的 T09 安全下界复算为 `21,321` 分钟 | 必需工时 `1,443,360`，折算目标 `1,330,839`，有效容差 `91,200`；固化审计结果和字面量断言 |
| AC-04 | 审计器不依赖编译/求解；覆盖重叠、T09 人员范围、硬资格、固定班次、长期缺勤、中途入职和容差有效性有边界测试 | `s18_supply_audit.py` 的导入边界；11 项聚焦测试 |
| AC-05 | 平衡 witness 绑定问题 fingerprint、完整规则集 fingerprint 和版本；独立校验硬违规为零，一份 roster 同时生成全部 soft measures 和分层加权向量 | 平衡向量 `high=0, normal=0, low=0`；跨输入、规则集/版本错误、硬违规和拼接向量均有拒绝测试 |
| AC-06、AC-07 | 保存真实 callback 首次解、每个活动层结束解和最终解；每份 roster 独立复算，并绑定阶段 objective/bound/预算/耗时/结束原因 | `test_trace_captures_callback_first_solution_tier_ends_and_final_roster`、`test_stage_quality_has_solver_checker_and_final_objectives`、冻结产物 3 个快照 |
| AC-08 | stats v3 分离搜索 seed、原始 proto boolean/integer、结构基线、模板增量以及主排班/诊断子求解时间；response/presolve 口径独立 | `test_stats_v3_names_search_seed_and_keeps_v2_aliases`、`test_trace_reports_reconcilable_template_model_deltas`、严格重编译核对测试 |
| AC-09 | 独立报告逐人工时、实际公平极差、罚分、解析下界和差距，不用 measure 冒充实际极差 | 冻结结果工时 `11,520`、下界 `11,520`、差距 0；两项实际极差均 1、阈值均 1、罚分均 0 |
| AC-13 | 两份 witness 在全固定后均由 CP-SAT 证明最优，solver 与 checker 的三条 soft measure 逐条一致 | `test_fully_fixed_witness_has_identical_solver_and_checker_soft_measures` |
| AC-14 | CI 案例保留 1 人全期缺勤、1 人第 8 天入职和正的供需下界；门槛比较已验证质量上界而不是耗时/状态 | `94,080 - 82,560 = 11,520` 分钟；witness 与当前求解均为 `hours=11,520, fair-shifts=0, fair-weekends=0` |
| AC-10 | **部分完成。** `6c30817`上current/high-first各三次有真实搜索；high-first工时改善但normal退化，未晋级。多搜索seed分布未完成 | 新筛选6份budget结果及完整三次分布 |
| AC-11 | 新30人三种hint通过；200人assignment/none各三次完成，关闭hint退化；同输入认证witness明确unavailable | 新机制包、24次manifest及3份hint-none |
| AC-12 | 四组身份/规则集/模型齐全；新3组T13各三次都有约29秒实际搜索但未找到解，保留unknown；无最终质量不补造 | 新变体trial；原始模型仍为baseline32,078/47,797，monthly32,846/50,293，rolling37,881/68,669，combined38,649/71,165 |
| AC-13 | 新30人8份和200人15份可发布班表硬违规0、solver/checker一致；另9份T13 unknown不改标；旧24份unknown保留 | `test_s18_rescreen.py`全量重验及新manifest |
| AC-15 | 原注册24次均完成且无晋级；完整hint追加两臂各三次也已完成，按原加权门槛入选hint-full但公平退化；5×5未执行，S18未完成 | 两批筛选报告与manifest；完整提示见T4.6报告，生产默认不变 |
| AC-16 | **完成。** 初始编译逐规则统计只扫描新增 proto 项，trace 不改变模型；阶段 objective/上界绑定返回解整数 measures；200 人建模恢复到 `1.703` 秒且 solver 获得正预算 | 3 项结构/目标回归；`96fc52e` 恢复产物及严格 validator |

审计器对同日同班的总覆盖与资质子集覆盖取安全最大值，并在结果中保留参与去重的规则 ID。多班种集合无法安全归属时返回“不支持”；已知硬覆盖在结构容量上不可行时也不输出伪下界。

## 3. 红灯与绿灯记录

实际观察到的红灯包括：输入模块不存在、固化文件不存在、审计报告缺少序列化合同、fingerprint 篡改未有入口校验、不可行硬覆盖被误报为受支持，以及资质子集未进入去重依据。每项均先出现失败，再加入最小实现。

阶段 2 另实际观察到：构造与认证模块缺失、跨输入时错误顺序未先暴露 fingerprint、四份冻结文件缺失、全固定适配器缺失、分层目标的公开重算入口缺失。对应测试分别先红灯，再加入最小实现。构造器只用确定性交替排班和 4 个中途入职替换格，没有导入或调用 CP-SAT。

阶段 3 已实际观察到的红灯包括：观测模块和 `capture_trace` 缺失；首次 callback、阶段/最终快照、首次解耗时、活动层生命周期和模型样本缺失；stats 未区分原始 boolean/integer、结构基线和模板增量；诊断子求解耗时混在主口径；异常 tier 状态未转为错误；输入 fingerprint、阶段目标、快照 measures、沿用来源和每个中间层的已固定高层上界可被篡改而未拒绝。实现与复审修正后，严格 validator 会重新编译同一问题，独立复算每份 roster，并绑定求解状态、outcome、objective/bound、快照来源、活动层和模型计数。

阶段 3 当前已运行的代码检查点聚焦验证：

```text
uv run ruff check src tests ../tools/bench/s18_observe.py ../tools/bench/s18_quality.py
uv run pyright
uv run pytest tests/solve/test_observability.py tests/solve/test_solve.py tests/solve/test_soft.py tests/diagnose/test_diagnose.py tests/bench/test_s18_quality.py tests/bench/test_s18_observability.py -q
Ruff、Pyright 通过；60 passed in 5.54s

uv run pytest tests/test_solve_jobs.py -q  # api 目录
16 passed in 18.34s

uv run ruff check . ../tools && uv run ruff format --check . ../tools && uv run pyright && uv run pytest  # engine 目录
Ruff、格式、Pyright 通过；247 passed in 96.59s

./tools/check.ps1  # 阶段 3 实现检查点首次完整检查
engine: Ruff、格式、Pyright 通过；247 passed in 97.00s
api: Ruff、格式、Pyright 通过；298 passed in 193.16s
web: TypeScript、6 项单元测试、Vite 构建、97 项浏览器检查通过
harness: 未运行；本轮 Windows 无法访问 F:\，DSH-Ubuntu 注册的 F:\WSL\DSH-Ubuntu\ext4.vhdx 挂载返回 ERROR_PATH_NOT_FOUND
完整检查因此失败，未提交

F:\ 恢复挂载后补跑：wsl -d DSH-Ubuntu -- bash -l /mnt/d/LLM/nurse-scheduling/harness/check.sh
harness: 8 passed；受控提交脚本仍将重新执行完整检查

受控实现提交：tools/commit-checked.sh -F <仓库外消息文件>
engine: Ruff、格式、Pyright 通过；247 passed in 85.58s
api: Ruff、格式、Pyright 通过；298 passed in 222.81s
web: TypeScript、6 项单元测试、Vite 构建、97 项浏览器检查通过
harness: 8 passed
提交：b8033758034df69d9a658c3537a05524ca4e251a

uv run pytest tests/bench/test_s18_observability.py -q  # 冻结产物加入后
12 passed in 5.36s；Ruff、Pyright 通过
```

实现提交的端到端完整检查和冻结产物严格验证均已通过，因此 T3.1–T3.3 已逐项勾选。收尾文档提交仍会通过同一受控脚本再跑完整检查。

已运行：

```text
uv run --project engine pytest engine/tests/bench/test_s18_supply_audit.py -q
11 passed

uv run --project engine pytest engine/tests/bench/test_s18_witness.py -q
8 passed

uv run pytest  # engine 目录
223 passed in 59.91s

阶段 1 完整检查（已提交）：./tools/check.ps1
engine: Ruff、格式、Pyright 通过；215 passed
api: Ruff、格式、Pyright 通过；297 passed
web: TypeScript、6 项单元测试、Vite 构建、97 项浏览器检查通过
harness: 8 passed

阶段 2 首次完整检查：./tools/check.ps1
engine: Ruff、格式、Pyright 通过；223 passed
api: Ruff、格式、Pyright 通过；296 passed，1 项既有性能门槛失败
100 人求解 47.8 秒（门槛 60 秒）；顶班候选 3.54 秒（门槛 2 秒）
失败时另一个项目正在运行 `pytest -n 8` 大套件。该外部进程结束后，单独复现为 100 人求解 44.1 秒、顶班候选 1.68 秒，1 项通过；没有改生产代码或放宽门槛。

第二次完整检查中，上述性能用例已通过；API 另有既有 `test_repair_produces_a_minimal_candidate` 单次返回 `infeasible`（其余 296 项通过）。原夹具假定任意合法发布班表中“第 7 天字典序第一名在岗人员”都必然有可修复替班，该前提对 CP-SAT 的某些合法班表不成立。修正只改测试构造：先通过公开班表校验入口确认存在一个硬规则合法的单格替班，再把对应人员作为缺勤对象；没有改生产代码、状态断言或变更人数上限。目标用例连续 3 次、含前置用例的 34 项套件均通过。

第三次完整检查再次只有 100 人顶班候选性能门槛失败（3.52 秒，门槛 2 秒）。检查期间另一个项目新启动了 `pytest -n 8` 大套件；没有终止外部任务，也没有修改生产代码或放宽门槛。等待该任务及其 worker 全部退出并确认机器无其他测试进程后，最终完整检查通过：engine Ruff、格式、Pyright 及 223 项测试通过；API Ruff、格式、Pyright 及 297 项测试通过；web TypeScript、6 项单元测试、Vite 构建及 97 项浏览器检查通过；harness 8 项通过。
```

提交时第一次用裸 `bash` 启动 `commit-checked.sh`，Windows 将它解析为损坏的 WSL 入口并在检查前报 `MountVhd/ERROR_FILE_NOT_FOUND`；该次没有暂存或提交任何文件。随后显式使用 `C:\Program Files\Git\bin\bash.exe`，同一受控脚本完整通过并提交。

补交上述环境说明时，受控脚本两次稳定暴露既有 `test_published_cells_are_fixed` 的夹具前提错误：测试假定任意求解结果都存在“删除一个白班仍合法”的松弛格，CP-SAT 返回紧覆盖班表时该前提不成立；每次均为 296 通过、1 失败，脚本按约定拒绝提交。目标用例单独连续 6 次均通过，加入前置套件后复现失败。修复只改测试夹具：交换两名同标签人员的完整班表行，按构造保留覆盖、资质和个人序列，并仍由服务端独立校验确认硬违规为零；没有修改生产代码、断言强度或排除用例。原 65 项复现套件和 `test_publishing.py` 7 项随后通过。

## 4. 阶段 2–3 固化身份与质量

| 案例 | problem fingerprint | ruleset fingerprint | 已验证 soft 向量 |
|---|---|---|---|
| 平衡 30 人 | `sha256:1a931d95fd85400ed7ba98dc7fbb494a00eee20062604c382d3cf628492ff064` | `sha256:dbd7753db52cadb85cf781edc0149fce10f3487326187a8f43e850556904c647` | 工时 0，全期公平 0，周末公平 0 |
| CI 受压 30 人 | `sha256:5b0b9c9fdd64c23511aa1845c4af463cd1a4ef771703a13f082415c0310f4bc8` | 同上（规则声明相同） | 工时 `11,520`，全期公平 0，周末公平 0 |

CI 聚焦运行使用 1 worker、搜索 seed 0、10 秒预算，实测为 `optimal`，端到端约 0.281 秒。门槛断言是“分层加权向量不差于已认证 witness”，求解状态只做诚实记录，不单独充当质量证据。

阶段 3 观测产物使用同一 CI 受压输入、1 worker、搜索 seed 0、10 秒预算，绑定实现提交 `b8033758034df69d9a658c3537a05524ca4e251a`。本次活动 soft tier 只有 `high`，保存 `first_feasible`、`tier_end(high)`、`final` 三份完整 roster；每份硬违规为 0，solver/checker measures 一致。最终工时罚分 `11,520` 等于解析下界，差距 0；全期班次数和周末次数的实际极差均为 1，均未超过阈值，罚分为 0。状态实测为 `optimal`，但质量门槛由独立复算数值和下界/上界证明，不依赖该状态字样。

## 5. 阶段 4 代码检查点

本检查点只完成可复算实验工具链，没有运行 200 人 CP-SAT 对照，因此没有产生或声称新的质量结论。生产默认值仍为 `current` 预算、`current_assignment` hint、优化全部 soft rules、API 不保存 trace 或 witness。

- `high_first` 只重新分配同一总墙钟预算；无 high tier 时回退 `current`。每次调用的实际预算与 hint 来源进入 trace。
- `certified_witness` 在首次 CP-SAT 调用前检查完整人员/日期/班种和全部硬规则；hint 只写建议值，不增加约束。其他 hint 模式携带初始 roster 会被拒绝。
- `optimized_rule_ids` 只过滤分层目标表达式；求解器仍捕获全部 soft measure，独立校验器仍按完整原规则集评分。空集合、未知 ID 和 hard rule ID 在 CP-SAT 前被拒绝。
- `nsched-s18-run/v2` 用逐人员行压缩 roster；严格 validator 重新检查人员集、天数、起始日、班种和完整质量。已提交的 v1 产物继续兼容。
- monthly、rolling、combined 三份 T13 输入只在原 seed 0 payload 末尾增加预注册 hard 规则，各有独立 problem/ruleset fingerprint；witness 均明确为 unavailable。
- 串行 trial 将外层声明与内层 run 的输入、预算、hint、目标范围、seed、worker、时限和 source commit 逐项绑定；非发布状态不允许携带 roster/quality。矩阵筛选要求 3/3 可发布、完整目标向量不劣、满足预注册改善条件，并排除 T13/partial-objective 诊断 arm，最多选择两个策略。
- 阶段 4 runner 已预注册 8 个 30 人机制 arm，以及 8 个 200 人筛选 arm × 3 次重复；runner 不提供并行入口。单个 trial 通过严格 validator 后原子写入，恢复运行时只复用身份和 source commit 完全一致的既有产物，不能重跑非发布结果来挑选更好结果。
- 200 人 data seed 1–4 已由原冻结生成器生成；seed 0–4 均有逐字段等于生成器输出的确定性回归。它们只作为后续矩阵输入，当前未用于筛选结论。

本检查点实际运行：

```text
uv run ruff check . ../tools && uv run ruff format --check . ../tools && uv run pyright && uv run pytest  # engine 目录
Ruff、格式、Pyright 通过；277 passed in 101.89s

uv run pytest tests/test_solve_jobs.py -q  # api 目录
16 passed in 26.08s

./tools/check.ps1
engine: Ruff、格式、Pyright 通过；277 passed in 101.89s
api: Ruff、格式、Pyright 通过；298 passed in 281.86s
web: TypeScript、6 项单元测试、Vite 构建、97 项浏览器检查通过
harness: 8 passed
```

仓库完整检查已通过；受控提交脚本仍会重新执行同一完整检查。

受控提交脚本第一次复跑时，engine 277 项和 API 298 项再次通过；Web 浏览器检查在已通过前 44 步后，等待既有个体规则文案 `S005 不能上大夜班` 超过 30 秒，脚本按约定拒绝提交。未修改生产代码或放宽断言；随即单独重跑同一 `node e2e/run.mjs`，97 项全部通过，确认该次为瞬时 UI 等待超时。随后从完整门禁重新提交。

阶段 4 runner 与 seed 冻结的聚焦检查：

```text
uv run ruff check ../tools/bench/s18_experiment.py tests/bench/test_s18_experiment.py tests/bench/test_s18_supply_audit.py
uv run pyright
uv run pytest tests/bench/test_s18_experiment.py tests/bench/test_s18_observability.py tests/bench/test_s18_supply_audit.py -q
Ruff、Pyright 通过；44 passed in 20.33s
```

随后通过规定脚本形成干净实验实现提交 `c2dd7d356ddee73f1c9b283bc1acd9a489981af0`：engine Ruff、格式、Pyright 及 282 项测试通过；API Ruff、格式、Pyright 及 298 项测试通过；Web TypeScript、6 项单元测试、构建及 97 项浏览器检查通过；harness 8 项通过。提交前检测到另一项目的 `pytest -n 8`，等待其自然结束后才启动门禁，没有终止外部任务或与性能测试并发。

## 6. 阶段 4 实验结果

实际运行命令：

```text
uv run --project engine python tools/bench/s18_experiment.py ci-mechanism --source-commit c2dd7d356ddee73f1c9b283bc1acd9a489981af0 --out docs/results/s18-stage4-ci-mechanism.json
uv run --project engine python tools/bench/s18_experiment.py screening --source-commit c2dd7d356ddee73f1c9b283bc1acd9a489981af0 --base docs/results/s18-pressure-200-seed-0.json --monthly docs/results/s18-pressure-200-seed-0-t13-monthly.json --rolling docs/results/s18-pressure-200-seed-0-t13-rolling.json --combined docs/results/s18-pressure-200-seed-0-t13-combined.json --out-dir docs/results/s18-stage4-screening --manifest docs/results/s18-stage4-screening-manifest.json
```

30 人机制验收绑定实现提交 `c2dd7d356ddee73f1c9b283bc1acd9a489981af0`，使用 data/search seed 0、1 worker、每 arm 10 秒。8 个 arm 全部为 `optimal`，每份快照硬违规为 0，solver/checker 完整 soft measures 一致。预算和三种 hint 路径、完整目标、fairness-only 的最终完整向量均为 `high=11,520, normal=0, low=0`；workload-only 的完整重评分为 `high=11,820, normal=0, low=0`，再次证明局部目标结果不能冒充整体改善。认证 witness 的调用来源为 `certified_witness → current_assignment`，hint 没有成为硬约束。

200 人筛选固定 data/search seed 0、8 workers、60 秒总墙钟预算，每 arm 三次串行，共 24 次；运行期间没有并发测试或求解任务。全部 trial 均通过身份 validator 后原子保存，未重跑或替换非发布结果。状态分布如下：

| arm | `unknown` | publishable | 建模中位数秒（范围） | feasibility 预算中位数秒 | 初始变量 / 约束 |
|---|---:|---:|---:|---:|---:|
| baseline | 3 | 0 | 239.70（238.77–242.64） | 0.00 | 32,078 / 47,797 |
| budget-high-first | 3 | 0 | 243.25（242.81–245.25） | 0.00 | 32,078 / 47,797 |
| hint-none | 3 | 0 | 236.41（231.08–241.19） | 0.00 | 32,078 / 47,797 |
| objective-workload | 3 | 0 | 294.06（244.91–322.05） | 0.00 | 32,078 / 47,797 |
| objective-fairness | 3 | 0 | 411.44（271.06–451.53） | 0.00 | 32,078 / 47,797 |
| t13-monthly | 3 | 0 | 438.70（337.99–541.31） | 0.00 | 32,846 / 50,293 |
| t13-rolling | 3 | 0 | 285.33（278.99–294.72） | 0.00 | 37,881 / 68,669 |
| t13-combined | 3 | 0 | 328.14（281.16–330.33） | 0.00 | 38,649 / 71,165 |

关键结论不是“OR-Tools 搜索 60 秒失败”，而是当前 `solve()` 的总墙钟从建模前开始计时；200 人 Python 建模需 `231.08–541.31` 秒，进入首次 CP-SAT 调用时剩余预算已经为零。实际 solver wall 中位数只有约 `0.11–0.21` 秒，24 次均未进行有意义的 60 秒搜索。因此：

- 已确认的首要瓶颈是模型构建时间与总预算口径冲突；现有 200 人质量下降不能由本批结果归因给 CP-SAT 搜索、预算策略、hint 或软目标范围。
- `unknown` 只表示没有解或证明，不是 `infeasible`；没有班表可做硬违规、完整目标或相对下界比较。
- 200 人 certified witness 按计划记录为 unavailable；没有借用 30 人 witness。
- `selected_for_matrix=[]` 是正确筛选结果。直接运行 baseline 5×5 只会重复零预算，故矩阵暂停；恢复前必须先通过规格变更选择“优化建模至预算内”或“分离/扩大建模与搜索预算”，并使用新 source commit 和新目录。

### 6.1 阶段 4A 建模恢复与预算决策

先用同一份 30 人、31 天、72 条规则的合成输入只切换 `collect_model_stats`：旧实现关闭统计为 `0.278` 秒，开启统计为 `15.731` 秒，最终模型均为 `4,738` 变量、`7,176` 约束。结构性失败测试进一步确认 3 条规则会触发 7 次完整 proto 扫描，即结构基线 1 次、每条规则前后各 1 次。根因是 benchmark-only 模型增量统计近似按“规则数 × 不断增长的完整模型”工作，不是 OR-Tools 添加同一批约束本身需要数分钟。

提交 `ec38c02` 将统计改为：结构基线完整计数一次，每条规则只扫描本次追加变量的 domain，并用变量/约束长度差形成模板增量。30 人机制复测关闭/开启统计分别为 `0.373`/`0.505` 秒，模型规模不变；有外部负载时的 200 人预检也仅需 `3.122` 秒。结构测试保证 `base + template deltas == final full counts`，并比较开启/关闭 trace 的完整 proto 内容。

第一次绑定 `ec38c02` 的正式 200 人恢复运行没有写产物：求解进入质量层后，严格 validator 发现 CP-SAT response 的 high objective 元数据与同一次返回 roster 的 solver/checker integers 不一致并拒绝。诊断运行实际观察到阶段记录 `95,772`，而同一 high 阶段 roster 的 solver/checker 重算为 `92,892`；若沿用旧值，下一 normal 层会固定错误的宽松上界。没有删除断言或绕过 validator。新增失败测试注入 response objective 偏差，随后提交 `96fc52e` 改为从返回解的精确整数 measures 计算 `StageResult.objective`、solver-call objective 和下一层词典序上界；response bound、状态和搜索统计仍照实保留。

安静机器上的最终恢复命令：

```text
uv run --project engine python tools/bench/s18_observe.py --input docs/results/s18-pressure-200-seed-0.json --source-commit 96fc52e559d1495a1c349703f586603dbd532c8d --search-seed 0 --workers 8 --time-limit 60 --out docs/results/s18-stage4-build-recovery-200-seed-0.json
```

严格 validator 通过，结果如下：

| 指标 | 结果 |
|---|---:|
| 建模 | `1.703s` |
| 首次 feasibility 预算 / 状态 | `28.625s` / `OPTIMAL` |
| CP-SAT 累计 | `56.020s` |
| 引擎端到端 | `61.141s` |
| 最终状态 | `time_limit`，有可发布班表 |
| 模型规模 | `32,078` 变量 / `47,797` 约束 |
| 完整目标向量 | high `46,415` / normal `91` / low `0` |
| 工时罚分 / 安全下界 / 差距 | `45,755` / `21,321` / `24,434` 分钟 |
| 夜班公平实际极差 / 罚分 | `7` / `7` |
| 周末公平实际极差 / 阈值 / 罚分 | `5` / `1` / `4` |

该单次结果只证明建模和预算通路恢复，不证明 200 人质量问题已解决。工时和公平仍明显不理想，而且只有一个 data/search seed；不能据此判断 current、high-first、hint 或目标范围谁更好。旧 24 次筛选绑定旧实现且 solver 预算为零，继续原样保留；下一步必须在新 source commit、新目录中按原注册顺序重跑三次单变量筛选，再由原门槛选择矩阵 arm。

预算口径结论：本轮不改 `time_limit_s` 语义，也不扩大预算。它继续表示端到端总墙钟目标，`build_time_s`、`solver_wall_time_s`、`engine_wall_time_s` 分列；若以后需要纯搜索研究预算，应新增明确命名、仅供离线实验的字段，不能静默改写生产选项。此次端到端实测比 60 秒目标多 `1.141` 秒，说明它是目标而非硬实时截止；是否增加守卫余量属于后续独立决策，不影响本轮“solver 获得正预算”的验收。

两个实现提交均通过规定脚本的完整检查：`ec38c02` 为 engine 286、API 298、Web 单元 6 + 浏览器 97、harness 8；`96fc52e` 为 engine 287、API 298、Web 单元 6 + 浏览器 97、harness 8。运行完整门禁和正式性能验收前均等待其他项目测试自然结束，没有终止外部任务或并发抢占 CPU。

冻结结果回归实际通过：

```text
uv run pytest tests/bench/test_s18_experiment.py -q
15 passed in 18.03s

uv run ruff check tests/bench/test_s18_experiment.py
uv run ruff format --check tests/bench/test_s18_experiment.py
uv run pyright
uv run pytest tests/bench/test_s18_experiment.py tests/bench/test_s18_observability.py tests/bench/test_s18_supply_audit.py -q
Ruff、格式、Pyright 通过；46 passed in 26.02s
```

测试重新验证 30 人 8 个 trial，重建 200 人 manifest 的 24 个身份和文件 sha256，并断言每次建模超过 60 秒、feasibility `budget_s=0.0`、状态为 `unknown`、无矩阵入选策略。

结果提交通过规定脚本一次完成，提交为 `fb43ea0`：engine Ruff、格式、Pyright 及 284 项测试通过；API Ruff、格式、Pyright 及 298 项测试通过；Web TypeScript、6 项单元测试、构建及 97 项浏览器检查通过；harness 8 项通过。提交前再次等待另一项目的并行测试自然结束，完整门禁期间没有并发重任务或文件修改。

交接文档收尾提交的第一次门禁中，100 人生成以 38.6 秒通过 60 秒门槛，但同一用例随后查询顶班候选耗时 2.20 秒，超过 2 秒门槛，脚本按约定拒绝提交；其余 API 297 项通过。未修改生产代码、测试或门槛；机器空闲后单独重跑该完整参数用例，100 人生成 35.1 秒、顶班候选 0.91 秒、质量 0.09 秒、解释 0.12 秒，测试通过。随后从完整门禁重新提交。

## 7. 未完成项与边界

- S18 阶段 4 的24次重新筛选和完整提示追加两臂各三次已完成；data/search seed 5×5矩阵、相应多seed验收和整体收尾未完成。完整提示仅按本批加权目标获得准入，公平指标退化，生产默认不变；旧零预算筛选不能用于新实现的矩阵选择。
- `21,321` 是已认证的工时罚分安全下界，不是最优排班质量，也不证明剩余 `3,995` 分钟一定可消除。
- 30 人 witness 只证明自身 fingerprint 对应的可达上界，不是 200 人压力案例的 hint 或上界。原 200 人案例仍明确没有同输入合法 witness。
- 第一版对跨多个班种的覆盖下限返回“不支持”，不会用不安全的拆分或简单相加制造下界。
- 阶段 1–2 都没有改变求解器、业务权重、原 200 人硬规则/覆盖需求或生产默认策略。

## 8. 数据与环境

所有内容由 `tools/synth/ward.py` 或 `tools/bench/s18_cases.py` 生成，只含人员代号；未读取 `.env`，未访问本机 PostgreSQL 5432，未启动服务或容器。完整检查期间 F:\ 曾短暂不可见，导致第一次 harness 挂载失败；F:\ 恢复后 harness 分项和受控提交脚本中的完整检查均通过。阶段 4 与阶段 4A 的实验、完整门禁开始前都等待另一项目的 pytest 自然结束；没有终止外部任务，也没有并发运行性能测试。所有本项目进程均以前台方式结束。
