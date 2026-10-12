# S18 Stage 4 Controlled Experiments Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在不改变默认生产求解行为、医院硬规则或总预算的前提下，建立预算、hint、T13 声明变体和软目标范围的可复算单变量实验，并只把预先达标的同问题策略扩展到 5×5 数据/搜索 seed 矩阵。

**Architecture:** 引擎只增加显式、默认兼容的实验选项：预算策略、hint 模式和参与优化的 soft rule ID 集合；独立校验仍按完整原问题评分。`tools/bench/` 负责认证 witness、构造 T13 输入变体、串行运行试验、压缩保存完整快照以及验证实验清单；任何非发布状态都按原六类状态记录。先用 30 人 CI 输入做机制验收，再在冻结的 200 人输入上做三次重复的单变量筛选，最后只对基线和至多两个达标策略运行 5×5 矩阵。

**Tech Stack:** Python 3.12、OR-Tools CP-SAT 9.15.6755、Pydantic 2.13.5、pytest 9.1.1、Pyright、Ruff、PowerShell、Git Bash。

---

## 已预注册的实验合同

- 生产默认值保持现状：`budget_strategy="current"`、`hint_mode="current_assignment"`、优化全部 soft rules。API worker 不传 benchmark witness、不启用 trace。
- `current` 预算严格复现现有行为：有 soft tier 时，可行性阶段获得当前剩余时间的一半；随后各剩余 tier 平分剩余时间。
- `high_first` 使用活动调用权重：`feasibility=2`、`high=6`、其他 tier 各 `1`。每次按“当前剩余时间 × 当前权重 / 剩余权重总和”计算，避免建模开销让总墙钟预算膨胀；没有 high tier 时退回 `current`。
- hint 模式固定为三类：
  - `none`：任何 solver call 都不加 hint；
  - `current_assignment`：保持当前行为，可行性阶段无 hint，各优化层使用上一合法 incumbent；
  - `certified_witness`：可行性阶段使用绑定同一 input/ruleset 且经独立校验的完整 witness，后续层使用最新 incumbent。hint 永远不是硬约束。
- `optimized_rule_ids=None` 表示优化全部 soft rules；非空集合只能引用当前问题里的 soft rule。workload-only 取全部 soft T09，fairness-only 取全部 soft T10。无论优化哪些规则，最终都按完整原规则集重新评分。
- T13 四组是不同声明，不是算法 arm：`none`、`monthly`（每月至少一个完整周末）、`rolling`（任意 14 天至少一次连续休息两天）、`combined`。每组有独立 problem/ruleset fingerprint；没有同输入 witness 时明确记录 `unavailable`。
- 30 人机制验收：data seed 0、search seed 0、1 worker、10 秒、每 arm 1 次；这里可使用已认证 CI witness 验证三种 hint 路径。
- 200 人单变量筛选：data seed 0、search seed 0、8 workers、60 秒、每 arm **3 次重复**，串行运行。相同基础 arm 的三次结果在预算、hint 和目标范围对照间复用，不挑最好一次。
- 200 人筛选 arms：基础 arm；`high_first`；`none` hint；workload-only；fairness-only；三个新增 T13 变体。`certified_witness` 在 200 人没有合法 witness 时记录不可用，不临时把求解结果包装成 witness。
- 进入 5×5 矩阵的策略必须是**同一问题策略**，且三次筛选全部返回可发布班表、完整目标向量的逐分量中位数不劣于基础 arm，并至少满足一项：high 目标严格改善、相对下界差距严格缩小、或首次可行时间中位数至少缩短 20% 且最终向量不劣。T13 变体和 partial-objective 诊断 arm 不参与晋级。
- 5×5 矩阵始终包含基础策略；至多再包含两个晋级策略。data seed 0–4 × search seed 0–4，每格 1 次、8 workers、60 秒；seed 0/0 的三次筛选分布单列，不用其中最好值替换矩阵格。
- 所有重任务串行运行；完整检查、性能测试和 200 人实验期间不得修改仓库或并行启动其他求解任务。

### Task 1: 冻结阶段 4 决策和失败测试目录

**Files:**
- Modify: `docs/specs/S18-solver-quality-baseline/plan.md`
- Modify: `docs/specs/S18-solver-quality-baseline/tasks.md`
- Create: `engine/tests/solve/test_experiment_strategies.py`
- Create: `engine/tests/bench/test_s18_variants.py`
- Create: `engine/tests/bench/test_s18_experiment.py`

**Step 1: 在切片计划中链接本详细计划**

写明上述预算权重、三种 hint、partial-objective 完整重评分、三次筛选重复、晋级门槛和最多两个入选策略。`tasks.md` 只补测试名，不勾选 T4.1–T4.5。

**Step 2: 建立策略接口失败测试**

```python
def test_experiment_options_preserve_production_defaults() -> None:
    options = SolveOptions()
    assert options.budget_strategy == "current"
    assert options.hint_mode == "current_assignment"
    assert options.initial_hint is None
    assert options.optimized_rule_ids is None
```

**Step 3: 建立模块缺失失败测试**

```python
from s18_experiment import SCREEN_REPETITIONS, MATRIX_DATA_SEEDS, MATRIX_SEARCH_SEEDS
from s18_variants import variant_input_bundle

assert SCREEN_REPETITIONS == 3
assert MATRIX_DATA_SEEDS == range(5)
assert MATRIX_SEARCH_SEEDS == range(5)
```

**Step 4: 运行并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_experiment_strategies.py engine/tests/bench/test_s18_variants.py engine/tests/bench/test_s18_experiment.py -q
```

Expected: FAIL，明确缺少 SolveOptions 字段和两个 benchmark 模块。

### Task 2: 实现可审计预算策略

**Files:**
- Modify: `engine/src/nsched_engine/solve.py`
- Test: `engine/tests/solve/test_experiment_strategies.py`
- Test: `engine/tests/solve/test_observability.py`

**Step 1: 写预算序列失败测试**

用 fake clock/fake solver 捕获配置的预算。对 high+normal 两层断言：

```python
assert current_budgets == pytest.approx([30.0, 15.0, 15.0], abs=0.05)
assert high_first_budgets == pytest.approx([60 * 2 / 9, 60 * 6 / 9, 60 * 1 / 9], abs=0.05)
assert sum(high_first_budgets) <= 60.05
```

另测只有 normal tier 时 `high_first` 与 `current` 相同。

**Step 2: 运行并确认红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_experiment_strategies.py -k budget -q
```

Expected: FAIL，`budget_strategy` 不存在。

**Step 3: 实现最小预算计划器**

```python
BudgetStrategy = Literal["current", "high_first"]

@dataclass(frozen=True)
class _BudgetPlan:
    calls: tuple[str, ...]
    weights: tuple[int, ...]

    def budget(self, position: int, remaining_s: float) -> float:
        return remaining_s * self.weights[position] / sum(self.weights[position:])
```

`current` 的权重为 `(len(tiers), *([1] * len(tiers)))`；存在 high 时 `high_first` 为 `(2, *(6 if tier == "high" else 1 for tier in tiers))`。所有配置仍用 `_Clock.remaining()`，不得把各阶段名义预算相加后突破总墙钟预算。

**Step 4: 将策略写入标量 stats 和 solver-call trace**

新增 `budget_strategy` 标量；每次 `SolverCallSample.budget_s` 继续保存实际传入上限。默认策略现有测试必须保持相同调用次序和结果。

**Step 5: 运行聚焦测试**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_experiment_strategies.py engine/tests/solve/test_observability.py engine/tests/solve/test_soft.py -q
```

Expected: PASS。

### Task 3: 实现三种 hint 路径和独立合法性边界

**Files:**
- Modify: `engine/src/nsched_engine/solve.py`
- Modify: `tools/bench/s18_observe.py`
- Modify: `api/tests/test_solve_jobs.py`
- Test: `engine/tests/solve/test_experiment_strategies.py`
- Test: `engine/tests/bench/test_s18_observability.py`

**Step 1: 写 hint 调用级失败测试**

在 fake model 上记录 `add_hint`：

```python
assert hint_sources("none") == ["none", "none"]
assert hint_sources("current_assignment") == ["none", "current_assignment"]
assert hint_sources("certified_witness", witness) == [
    "certified_witness",
    "current_assignment",
]
```

再写不完整 roster、未知人员/班种、硬违规 witness、非 witness 模式却传 `initial_hint` 的拒绝测试。错误必须发生在 CP-SAT 调用前。

**Step 2: 运行并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_experiment_strategies.py -k hint -q
```

Expected: FAIL，缺少 hint mode 和首次调用 hint。

**Step 3: 实现最小选项与应用函数**

```python
HintMode = Literal["none", "current_assignment", "certified_witness"]

@dataclass(frozen=True)
class SolveOptions:
    # existing fields...
    budget_strategy: BudgetStrategy = "current"
    hint_mode: HintMode = "current_assignment"
    initial_hint: Roster | None = field(default=None, repr=False, compare=False)
    optimized_rule_ids: frozenset[str] | None = None
```

`certified_witness` 先确认完整 cell 集、有效人员/日期/班种并调用独立 `evaluate()`；硬违规非零立即拒绝。`_apply_roster_hint()` 对每个 assignment 变量写 0/1，不增加约束。其他模式禁止携带 `initial_hint`，避免“传了但没用”。

**Step 4: 扩展 call trace**

`SolverCallSample` 新增 `hint_source: Literal["none", "current_assignment", "certified_witness"]`。严格 validator 检查第一调用和各 tier 的来源序列，不能只信 run metadata。

**Step 5: 固定 API 边界**

扩展 worker 测试：默认必须是 `current`、`current_assignment`、无 initial hint、优化全部 soft rules；数据库不得出现 witness roster 或 trace。

**Step 6: 运行聚焦测试**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_experiment_strategies.py engine/tests/bench/test_s18_observability.py -q
Push-Location api
uv run pytest tests/test_solve_jobs.py -q
Pop-Location
```

Expected: PASS。

### Task 4: 实现 partial-objective、完整评分不变

**Files:**
- Modify: `engine/src/nsched_engine/compile/model_builder.py`
- Modify: `engine/src/nsched_engine/solve.py`
- Modify: `tools/bench/s18_observe.py`
- Test: `engine/tests/solve/test_experiment_strategies.py`
- Test: `engine/tests/bench/test_s18_observability.py`

**Step 1: 写失败测试**

构造同层 T09、T10、T11，分别只选择一组优化。断言：

```python
assert set(result.measures) == {"hours", "fair", "wish"}  # 完整评分
assert result.stats["optimized_rule_count"] == 1
assert result.trace is not None
assert [stage.tier for stage in result.stages] == ["high"]
```

未知 ID、hard rule ID、空集合必须拒绝；完整默认路径的目标必须保持不变。

**Step 2: 运行并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_experiment_strategies.py -k objective -q
```

Expected: FAIL，选项未参与 tier objective。

**Step 3: 最小实现**

给 `ModelBuilder.tier_objective(tier, rule_ids=None)` 增加可选过滤；`solve()` 的 `soft_rules` 仍包含全部 soft rule 以捕获/校验完整 measures，只有 `tiers` 从 `optimized_rule_ids` 构造。stats 只保存标量：`objective_scope`、`optimized_rule_count`、稳定排序 ID 的 sha256；完整 ID 列表只进入 benchmark run metadata。

**Step 4: 收紧 validator**

`validate_run_bundle()` 从 run metadata 读取优化 ID，重新编译并推导真实活动 tiers；每份 snapshot 仍按完整问题重算。篡改优化 ID、活动层或最终完整向量必须失败。

**Step 5: 运行聚焦测试**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_experiment_strategies.py engine/tests/solve/test_soft.py engine/tests/bench/test_s18_observability.py -q
```

Expected: PASS。

### Task 5: 增加紧凑、可复算的 run schema v2

**Files:**
- Modify: `tools/bench/s18_observe.py`
- Modify: `engine/tests/bench/test_s18_observability.py`

**Step 1: 写 v1 兼容和 v2 紧凑编码失败测试**

```python
v2 = build_run_bundle(..., compact_rosters=True)
assert v2["schema_version"] == "nsched-s18-run/v2"
assert v2["roster_encoding"] == "staff_rows"
assert len(v2["snapshots"][0]["roster"]["rows"]) == len(problem.staff)
validate_run_bundle(input_bundle, v2)
validate_run_bundle(input_bundle, frozen_v1_bundle)
```

篡改 row 长度、staff 集、start、任一 shift code 或 quality 时必须失败。

**Step 2: 实现 codec，不改 v1**

v2 roster 结构：

```json
{
  "start": "2026-12-01",
  "rows": {
    "S001": ["A", "P", "休"],
    "S002": ["休", "A", "N"]
  }
}
```

解码器必须按 horizon 验证完整人员和天数。v1 的 cell-list 解析保持原样，已有阶段 3 artifact 不改写。

**Step 3: 运行兼容测试**

Run:

```powershell
uv run --project engine pytest engine/tests/bench/test_s18_observability.py -q
```

Expected: PASS，包括已提交 v1 artifact。

### Task 6: 构造并冻结 T13 声明变体

**Files:**
- Create: `tools/bench/s18_variants.py`
- Create: `engine/tests/bench/test_s18_variants.py`
- Modify: `engine/pyproject.toml`
- Create later: `docs/results/s18-pressure-200-seed-0-t13-monthly.json`
- Create later: `docs/results/s18-pressure-200-seed-0-t13-rolling.json`
- Create later: `docs/results/s18-pressure-200-seed-0-t13-combined.json`

**Step 1: 写通用变体失败测试**

要求 `none` 与基础 payload/fingerprint 完全一致；其他三组只新增预声明 T13，基础规则逐字段不变。四组 fingerprint 和 ruleset fingerprint 必须互异，且 case ID 明确变体。

**Step 2: 固定两条规则声明**

```python
MONTHLY_RULE = {
    "id": "s18-full-weekend-monthly",
    "template": "T13",
    "business_label": "每月至少一个完整周末休息",
    "params": {
        "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
        "dates": {"weekdays": [5]},
        "window": "month",
        "min_occurrences": 1,
    },
}
ROLLING_RULE = {
    "id": "s18-two-days-off-rolling",
    "template": "T13",
    "business_label": "任意十四天至少一次连续休息两天",
    "params": {
        "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
        "window": "rolling",
        "window_days": 14,
        "min_occurrences": 1,
    },
}
```

两条均为 hard。若基础输入已存在相同 ID，直接拒绝，不覆盖。

**Step 3: 明确 witness 缺失**

变体 bundle 的 metadata 写 `witness: {"status": "unavailable", "reason": "no same-input certified witness"}`。不得借用 30 人 witness 或基础 200 人候选。

**Step 4: 运行测试并生成冻结输入**

Run:

```powershell
uv run --project engine pytest engine/tests/bench/test_s18_variants.py -q
uv run --project engine python tools/bench/s18_variants.py --base docs/results/s18-pressure-200-seed-0.json --out-dir docs/results
```

Expected: 三份新增输入通过 parse/fingerprint 重算；基础冻结文件不变。

### Task 7: 实现实验 trial、清单和筛选 validator

**Files:**
- Create: `tools/bench/s18_experiment.py`
- Create: `engine/tests/bench/test_s18_experiment.py`
- Modify: `engine/pyproject.toml`
- Modify: `tools/bench/s18_observe.py`

**Step 1: 写清单身份失败测试**

实验清单 `nsched-s18-experiment/v1` 必须绑定 source commit、factor、基础/arm ID、输入 fingerprint、规则集 fingerprint、data/search seed、workers、总预算、重复序号、预算策略、hint binding、优化 ID 和 trial 文件 sha256。缺任一控制字段或跨 factor 同时改变两个维度必须拒绝。

**Step 2: 写六类状态测试**

publishable trial 使用 `nsched-s18-run/v2` 严格复算；`infeasible`、`unknown`、`error` 允许没有 roster，但必须保存原状态、solver calls、stats 和错误/诊断摘要，且不得伪造质量。`feasible`、`time_limit`、`optimal` 必须有可复算最终 roster。

**Step 3: 写筛选规则测试**

```python
assert select_for_matrix(baseline, improved) == ["improved"]
assert select_for_matrix(baseline, one_failed_repeat) == []
assert select_for_matrix(baseline, faster_but_quality_worse) == []
assert len(select_for_matrix(baseline, arm_a, arm_b, arm_c)) <= 2
```

T13 和 partial-objective arms 即使数值更好也必须标为 `diagnostic_only`，不能晋级为同问题策略。

**Step 4: 实现串行 runner**

公开函数：

```python
def run_trial(spec: TrialSpec, *, source_commit: str) -> dict[str, Any]: ...
def validate_trial(spec: TrialSpec, artifact: Mapping[str, Any]) -> None: ...
def build_experiment_manifest(specs: Sequence[TrialSpec], artifacts: Sequence[Path]) -> dict: ...
def select_for_matrix(manifest: Mapping[str, Any]) -> tuple[str, ...]: ...
```

runner 不提供并行选项。写文件前先 validator；清单按 factor/arm/repetition 排序。

**Step 5: 运行聚焦测试**

Run:

```powershell
uv run --project engine ruff check ../tools/bench/s18_experiment.py tests/bench/test_s18_experiment.py
uv run --project engine pyright
uv run --project engine pytest tests/bench/test_s18_experiment.py tests/bench/test_s18_observability.py -q
```

Expected: PASS。

### Task 8: 完成代码检查点并受控提交

**Files:**
- Modify: `docs/specs/S18-solver-quality-baseline/report.md`（只记录已完成的实现与测试，不勾选实验任务）

**Step 1: 运行 engine 与 API 聚焦/全套**

Run:

```powershell
Push-Location engine
uv run ruff check . ../tools
uv run ruff format --check . ../tools
uv run pyright
uv run pytest
Pop-Location
Push-Location api
uv run pytest tests/test_solve_jobs.py -q
Pop-Location
```

Expected: 全部 PASS；记录实际数量和耗时。

**Step 2: 运行仓库完整检查**

Run: `./tools/check.ps1`

Expected: engine、API、web、浏览器、harness 全部通过；期间不改文件。

**Step 3: 受控提交**

提交建议：`feat: add S18 controlled experiment strategies`。消息末尾保留规定的 Claude co-author。仅用：

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外消息文件>
```

Expected: 得到干净实现提交；不推送。

### Task 9: 运行 30 人机制验收并冻结 data seed 1–4

**Files:**
- Create: `docs/results/s18-stage4-ci-mechanism.json`
- Create: `docs/results/s18-pressure-200-seed-1.json`
- Create: `docs/results/s18-pressure-200-seed-2.json`
- Create: `docs/results/s18-pressure-200-seed-3.json`
- Create: `docs/results/s18-pressure-200-seed-4.json`
- Modify: `engine/tests/bench/test_s18_experiment.py`

**Step 1: 在干净实现提交上运行 CI arms**

对预算 current/high_first、hint none/current/certified witness、目标 full/workload/fairness 逐一运行；每次 1 worker、seed 0、10 秒。certified witness 必须通过 `certify_witness()` 后才能传给 solve。

Expected: 所有同问题 arm 硬违规 0；最终按完整规则评分；hint 来源序列与模式一致。机制产物只证明合同，不做 200 人结论。

**Step 2: 生成并冻结 data seed 1–4**

Run:

```powershell
1..4 | ForEach-Object {
  uv run --project engine python tools/bench/s18_input.py --data-seed $_ --out "docs/results/s18-pressure-200-seed-$_.json"
}
```

为 0–4 写确定性/fingerprint 回归。不得修改 seed 0 文件。

### Task 10: 串行执行 200 人单变量筛选

**Files:**
- Create: `docs/results/s18-stage4-screening/`（v2 trial JSON）
- Create: `docs/results/s18-stage4-screening-manifest.json`
- Modify: `docs/specs/S18-solver-quality-baseline/report.md`

**Step 1: 确认环境与 source commit**

确认工作区干净、无其他 pytest/求解任务，记录 `git rev-parse HEAD`。若 F:\/WSL 不可用，先修复环境，不在结果中跳过 harness。

**Step 2: 运行共享基础 arm 三次**

固定 data seed 0、search seed 0、8 workers、60 秒，repetition 0–2。每次保存 v2 trial 并立即严格验证。

**Step 3: 逐 factor 串行运行**

- budget：只改 `high_first`；
- hint：只改 `none`；`certified_witness` 记录 unavailable；
- objective：只改 T09 IDs 或 T10 IDs；
- T13：只换对应冻结输入，策略保持基础值。

每个可运行 arm 三次。任何非发布状态照实记录，不自动重跑替换。

**Step 4: 生成清单和分布**

每个 arm 报告六类状态计数、首次可行时间分布、各层 objective/bound、最终完整向量、工时相对下界差距、公平实际极差、模型规模和 build/solver/check 时间。T13 结果单独解释为规则声明差异。

**Step 5: 运行筛选 validator**

只输出按预注册规则晋级的同问题策略，最多两个。不得人工覆盖或按单次最好值晋级。

**2026-10-12 实际结果与停止门槛：**上述 24 次均已执行并冻结，source commit 为 `c2dd7d356ddee73f1c9b283bc1acd9a489981af0`。每次建模耗时 `231.08–541.31` 秒，先耗尽 60 秒总墙钟预算；feasibility 调用收到的 `budget_s` 均为 `0.0`，24 次状态均为 `unknown`，`selected_for_matrix=[]`。该结果只确认建模成本吞掉预算，不构成 CP-SAT 搜索策略比较。原产物不得覆盖或选择性重跑。

### Task 10A: 阶段 4A 建模性能恢复

先优化建模，再评审预算口径。最小复现实验使用 `tools/synth/ward.py` 的 30 人、31 天、seed 0、soft 输入：关闭/开启 `collect_model_stats` 的建模时间分别为 `0.278`/`15.731` 秒，最终 proto 均为 `4,738` 变量、`7,176` 约束。根因假设是 `ModelBuilder.build()` 在每条规则前后调用 `model_counts()`，反复扫描不断增长的完整 proto；只有实际测试证实后才能修改实现。

**Files:**
- Modify: `engine/src/nsched_engine/compile/model_builder.py`
- Modify: `engine/tests/solve/test_observability.py`
- Modify: `docs/specs/S18-solver-quality-baseline/{spec,tasks,report}.md`
- Modify: `docs/design/constraint-model.md`
- Modify: `docs/HANDOFF.md`

**Step 1: 观察结构性红灯**

新增测试拦截 `ModelBuilder` 模块内的 `model_counts()`，对多规则输入断言初始编译的逐规则统计循环只在结构基线处全量扫描一次。生命周期阶段采样仍按声明阶段独立计数。另以独立全量计数核对 `base_model_counts + template_model_deltas == final model_counts`，并比较开启/关闭统计的最终 proto 内容。先在旧实现上观察前一测试失败。

**Step 2: 最小增量计数实现**

结构基线后保存当前变量/约束长度；每条规则编译后只扫描新增变量的 domain，并用新增变量/约束长度形成 delta。不得缓存或推断模板理论规模，不得改变编译顺序、变量 domain、约束、penalty、目标或 checker。

**Step 3: 聚焦回归与机制复测**

运行新增测试和现有 `test_trace_reports_reconcilable_template_model_deltas`、严格重编译 validator 测试。再串行复测同一 30 人输入，报告开启/关闭统计的真实耗时和相同模型规模；耗时只作诊断记录，不作为易抖动的 CI 断言。

200 人恢复运行首次进入真实质量搜索后，严格 validator 发现 CP-SAT response 的 high objective 元数据与同一次返回解的精确 measures 不一致，因而拒绝产物。新增失败测试注入这种不一致，要求 `StageResult.objective`、solver-call objective 和下一层词典序上界均取返回解的精确整数 measures；response 的 bound、状态和其他统计仍照实记录。不得放宽 solver/checker/roster 一致性校验。

**Step 4: 冻结 200 人恢复验收**

等待机器无其他 CPU 密集任务后，使用冻结 baseline、data/search seed 0、8 workers、60 秒总墙钟预算串行运行一次新 source commit。必须记录 `build_time_s`、首次 feasibility 的 `budget_s`、solver wall time、状态和模型规模；要求建模低于 60 秒且 CP-SAT 预算为正。产物写入新的恢复目录，不覆盖首轮 24 次筛选。

**Step 5: 预算口径决策**

生产默认继续以端到端总墙钟保护响应时间，建模与 CP-SAT 实际耗时分别报告。只有在性能恢复后仍需固定搜索实验时，才另立明确命名、仅供离线实验的搜索预算字段；不得静默把现有 `time_limit_s` 从端到端预算改义为纯搜索预算。完成决策记录后才允许恢复 Task 11。

**2026-10-12 实际结果：完成。** 结构性红灯在旧实现上观察到 3 条规则触发 7 次完整 proto 扫描；修复后初始编译只在结构基线全量扫描一次，逐模板增量与最终全量计数一致。30 人、72 条规则输入开启统计从 `15.731` 秒降至 `0.505` 秒，关闭统计为 `0.373` 秒，模型均为 `4,738/7,176`。

第一次绑定 `ec38c02` 的 200 人恢复运行未写产物：严格 validator 发现 high response objective 与阶段 roster 的整数 measures 不一致并拒绝。随后以失败测试固定该路径，`96fc52e` 改为从返回解精确 measures 计算阶段 objective 和词典序上界。最终冻结运行绑定 `96fc52e559d1495a1c349703f586603dbd532c8d`：建模 `1.703` 秒，首次 feasibility 预算 `28.625` 秒，solver 累计 `56.020` 秒，状态 `time_limit` 且有可发布班表；`32,078/47,797` 模型规模不变，全部快照硬违规为 0，solver/checker measures 一致。产物为 `docs/results/s18-stage4-build-recovery-200-seed-0.json`。

预算决策是不改义：`time_limit_s` 继续作为端到端总墙钟目标，建模与 CP-SAT 耗时分别报告；本轮没有增加纯搜索预算。单次恢复运行只证明预算通路恢复，不是策略分布或质量改善结论。

### Task 11: 运行基线和入选策略的 5×5 矩阵

**当前状态：暂停，等待新筛选。** Task 10A 已完成，但旧筛选绑定 `c2dd7d3` 且 24 次均无搜索预算，不能选择新实现的矩阵 arm。先以 `96fc52e` 之后的新 source commit、新结果目录重跑原预注册 8 个 arm × 3 次筛选并通过同一 validator；只有 3/3 可发布且满足原门槛的策略才能进入矩阵。不得改写本轮旧筛选产物。

**Files:**
- Create: `docs/results/s18-stage4-matrix/`
- Create: `docs/results/s18-stage4-matrix-manifest.json`
- Modify: `engine/tests/bench/test_s18_experiment.py`

**Step 1: 冻结矩阵 arm 列表**

始终包含 baseline；只加入 Task 10 validator 输出的至多两个策略。把 arm 列表和筛选清单 sha256 写入矩阵清单后再运行，运行中不得改名单。

**Step 2: 串行运行 5×5**

data seed 0–4 × search seed 0–4、8 workers、60 秒、每格一次。已有 seed 0/search 0 筛选结果作为单独三次分布保留；矩阵仍有一个预先指定 repetition，不挑最好值。

**Step 3: 汇总分布**

按 arm 报告 25 格状态计数、publishable 比例、目标向量中位数/IQR/最差值、下界差距、首次可行和总耗时。只比较相同 data seed 的同问题策略；不得跨 T13 变体合并。

**Step 4: 固化清单测试**

测试逐文件 sha256、完整 5×5 cell、无重复/缺失 seed、source commit/OR-Tools/options 一致。非发布 cell 必须保留且计入比例。

### Task 12: 阶段 4 验收、报告和收尾提交

**Files:**
- Modify: `docs/specs/S18-solver-quality-baseline/spec.md`
- Modify: `docs/specs/S18-solver-quality-baseline/tasks.md`
- Modify: `docs/specs/S18-solver-quality-baseline/report.md`
- Modify: `docs/specs/README.md`
- Modify: `docs/design/constraint-model.md`
- Modify: `docs/HANDOFF.md`

**Step 1: 逐项验收**

- T4.1 ↔ AC-10；
- T4.2 ↔ AC-11；
- T4.3 ↔ AC-12；
- T4.4 ↔ AC-09、AC-13；
- T4.5 ↔ AC-10、AC-15。

只有相应冻结结果和 validator 全部通过后才勾选。若没有策略晋级，T4.5 仍以“仅 baseline 5×5”完成，不能人为放宽门槛。

**Step 2: 写结论边界**

报告分开列出：确认事实、实验结果、未证假设、不能比较的 T13 声明变体、witness 缺失和下一优化切片门槛。明确 GPT/OR-Tools 是否有责任只能由数据支持，不能从 30 人或单次最好值外推。

**Step 3: 完整检查**

Run: `./tools/check.ps1`

Expected: 全部通过；运行期间不改文件、不跑实验。

**Step 4: 受控提交**

提交建议：`docs: record S18 controlled experiment results`；通过 `tools/commit-checked.sh`，不推送。

## 阶段 4 完成判定

- 默认 API/引擎行为与阶段 3 基线兼容；实验选项显式、可追溯且不会把 hint 变成硬约束。
- 所有候选班表硬违规为 0，solver/checker soft measures 一致；partial-objective 最终仍按完整规则评分。
- T13 四组分别绑定输入和规则集身份，witness 缺失如实记录，跨组不宣称算法提升。
- 200 人筛选每 arm 固定三次，不挑最好值；矩阵只含基线和至多两个按预注册门槛晋级的策略。
- 5×5 结果完整保留非发布状态，按分布而不是单次运行给结论。
- 完整检查通过，报告能明确回答已确认的不可达部分、可改善证据及是否值得另立更重搜索优化切片。
