# S18 200 人求解质量可信基线 — 阶段 1–4 实施中报告

| 项目 | 内容 |
|---|---|
| 日期 | 2026-10-12 |
| 状态 | **阶段 1–3 完成；阶段 4 工具链检查点完成，实验尚未运行** |
| 范围 | T1.1–T3.3；阶段 4 的预算、hint、目标范围、紧凑产物、T13 变体与串行 runner |
| 分支 | `codex/s18-quality-baseline` |

## 1. 交付物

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

## 6. 未完成项与边界

- S18 阶段 4 的 30 人机制验收、200 人三次单变量筛选、data/search seed 5×5 矩阵尚未运行；runner 与 seed 0–4 输入已就绪，但仍无新的 200 人 CP-SAT 质量结果。
- `21,321` 是已认证的工时罚分安全下界，不是最优排班质量，也不证明剩余 `3,995` 分钟一定可消除。
- 30 人 witness 只证明自身 fingerprint 对应的可达上界，不是 200 人压力案例的 hint 或上界。原 200 人案例仍明确没有同输入合法 witness。
- 第一版对跨多个班种的覆盖下限返回“不支持”，不会用不安全的拆分或简单相加制造下界。
- 阶段 1–2 都没有改变求解器、业务权重、原 200 人硬规则/覆盖需求或生产默认策略。

## 7. 数据与环境

所有内容由 `tools/synth/ward.py` 或 `tools/bench/s18_cases.py` 生成，只含人员代号；未读取 `.env`，未访问本机 PostgreSQL 5432，未启动服务或容器。完整检查期间 F:\ 曾短暂不可见，导致第一次 harness 挂载失败；F:\ 恢复后 harness 分项和受控提交脚本中的完整检查均通过。聚焦求解和检查均前台结束，无后台任务。
