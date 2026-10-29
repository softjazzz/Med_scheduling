# S18 Full Solution Hint Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 验证遗漏辅助变量的 assignment hint 是否造成 200 人质量损失；只新增显式实验模式，不预设改善结论，不改生产默认值。

**Architecture:** `current_solution` 从同一次 solve 的最近成功 CP-SAT response 保存原始模型全部变量，后续层只追加词典序约束，不改变变量索引。UNKNOWN 不覆盖该向量。调用级实际 hint 数量与完整向量摘要进入 benchmark trace；独立 validator 重编译核对规模、来源和摘要沿用链。另立两臂六次注册，不改旧 24 次合同或产物。

**Tech Stack:** Python 3.12、OR-Tools 9.15.6755、pytest、现有 S18 benchmark/validator、PowerShell、Git Bash。

## 授权与预注册（2026-10-13，运行前冻结）

用户已明确选择“继续完整解提示实验”。公开测试边界沿用真实 `solve()` → bundle → strict validator，不模拟求解器；必要时只模拟预算时钟，保持单调，不放宽容差。

- 默认 `current_assignment` 不变；不改预算分配、硬规则、权重、目标、workers、搜索参数及候选接受策略。
- 新模式首次 feasibility 无 hint；其后用最近成功 response 的完整原始变量向量（含辅助量/常量，不用 presolve 数量或首次 callback 代替）。长度必须等于当前原始模型变量数。
- UNKNOWN 保留此前完整向量。捕获、摘要和 hint 写入计入现有总墙钟预算，不冒充预算外 witness 准备成本。
- 默认生产调用不复制完整向量、不启用 trace；API 不开放该实验模式或持久化轨迹。
- trace 新增 `hint_variable_count`，来自调用前实际 proto；完整模式另记录 `hint_sha256`、成功 response 的 `solution_sha256`。摘要按原始索引排序的 `(index,value)` 序列编码；不保存完整向量到 API。
- 新紧凑 run/v3、新 trial/v2 强制计数与摘要合同。旧 run/v1/v2、trial/v1 只读兼容，但禁止 `current_solution` 冒充旧格式。所有非发布状态同样校验 hint。
- 30 人机制：现有 CI 输入、seed 0、1 worker、10 秒，assignment/full 各一次，真实解及每份快照严格复算。
- 200 人：冻结 `docs/results/s18-pressure-200-seed-0.json`，data/search seed 0、8 workers、60 秒、预算 current、完整目标。顺序固定 baseline r0–r2，再 hint-full r0–r2；共 6 次，全部在同一新实现提交上运行。不能复用历史 baseline 或按最好值替换失败。
- 新目录 `docs/results/s18-full-solution-hint-20261013/`；旧目录不改。runner 开始前验证完整六条身份、顺序和单因素，不接受缺失/重复/额外 arm 或其他控制漂移。
- 原晋级门槛不变：3/3 可发布，完整 high/normal/low 向量逐分量中位数不劣；并至少 high 改善、相对下界差距缩小，或首次可行中位数缩短 20%。不达标如实结束本实验；5×5 不自动开始，不宣称 200 人问题已解决。
- 所有测试/性能实验串行；完整门禁与 200 人实验期间不编辑仓库。仅受控脚本提交，不推送。

## Task 1 — 引擎完整向量（AC-11、AC-17）

Files: `engine/src/nsched_engine/solve.py`、`engine/tests/solve/test_full_solution_hint.py`。

1. 新测试通过真实 solve 构造含 T09/T10/T11 的多层问题，新模式预期成功、后层实际 hint 数等于完整变量数且大于 assignment；与默认模式同样独立评分。先运行并观察不支持新模式的红灯。
2. 最小实现：仅新模式保存成功 response 的完整向量，应用时检查长度并使用原始索引；UNKNOWN 不替换；实际 proto 统计数量/摘要；默认无额外全向量复制。
3. 真实 30 人 CI 输入增加 normal 层，只在 feasibility 后令预算时钟耗尽，要求真实 high UNKNOWN 后 normal 使用相同 hint 摘要。不得跳过失败或伪造 solver 状态；1ms 下限若使该测试不可靠，应报告并重新设计真实边界。
4. 回归 none/assignment/witness 的数量与来源；新模式禁止外部 initial_hint。测试命令：在 engine 运行 `uv run pytest tests/solve/test_full_solution_hint.py tests/solve/test_experiment_strategies.py -q`。

## Task 2 — 结果合同（AC-01、AC-07、AC-13、AC-17）

Files: `tools/bench/s18_observe.py`、`tools/bench/s18_experiment.py`、`engine/tests/bench/test_s18_full_hint.py`。

1. 先添加公开 run/trial 测试，缺失/错误计数、来源、摘要链、bool、降级 schema 均拒绝；实际 UNKNOWN/INFEASIBLE 首次调用仍为 none/0。
2. 观察红灯，再增加 run/v3、trial/v2；新字段不可省略。共享小型调用观测 validator，独立重编译核对总变量/assignment 数；非发布失败同样进入校验。
3. 老冻结产物继续按旧格式严格校验；不补写、不改旧哈希。新格式 assignment/none/witness 摘要必须为空，full 成功解必须有摘要，UNKNOWN 摘要为空并保持最近成功链。

## Task 3 — 独立两臂注册（AC-15、AC-17）

Files: 同上 experiment/test 文件。

1. 先写 `full_hint_specs()` / `run_full_hint_screening()` 的六条控制与拒绝漂移测试，在任何写入前失败；观察缺接口红灯。
2. 最小实现：固定注册，复用现有 trial writer、manifest、summary 和原 `select_for_matrix()`；新 runner 禁止旧格式复用。
3. CLI 增加 `full-hint-ci` / `full-hint`，继承 HEAD 与实现干净 guard；30 人两臂结果保持独立。

## Task 4 — 实现检查点、实验和报告（AC-17）

1. 记录真实红绿命令/数量；更新 spec/tasks/report。串行 Ruff/format/Pyright、相关测试；通过 `tools/commit-checked.sh -F <仓库外消息文件>` 完整门禁后提交实现。
2. 在新 HEAD 运行（uv 的本机实际路径见 HANDOFF）：

```powershell
uv run --project engine python tools/bench/s18_experiment.py full-hint-ci --source-commit <HEAD> --out docs/results/s18-full-solution-hint-20261013/ci-mechanism.json
uv run --project engine python tools/bench/s18_experiment.py full-hint --source-commit <HEAD> --base docs/results/s18-pressure-200-seed-0.json --out-dir docs/results/s18-full-solution-hint-20261013 --manifest docs/results/s18-full-solution-hint-20261013/manifest.json
```

3. 每次立即严格校验，冻结全部六次状态、完整向量、工时下界差距、公平实际极差、build/solver/首次可行时间、hint 数及摘要链。报告中把推断与事实分开；不拿机制通过代替质量通过。
4. 新增原始字节/注册/独立质量的冻结回归，更新 `docs/specs/S18-solver-quality-baseline/full-hint-2026-10-13.md`、tasks、HANDOFF、索引。再次受控完整门禁提交结果，核对干净和无后台任务。

## 风险与未覆盖事项

实施复核补充：合法输入可包含常量软目标，原`model.add(True)`会创建常量变量，打破完整向量索引长度不变的前提。完整hint模式的常量层须使用不新增变量的等价恒真/恒假约束；默认assignment路径仍不改。先补真实常量high→动态normal的公开入口失败测试，并严格核对模型样本和bundle，再最小修复。不得静默给旧向量补新值。

完整 hint 只是搜索建议，未保证更优。8 workers 有运行波动，三次只支持单 seed 筛选结论。当前词典序允许后层更改解、T13 首次 UNKNOWN 未利用剩余预算等问题不在本实验中同时修改。S18 5×5、阶段5及 UI 暂挂项继续未完成。
