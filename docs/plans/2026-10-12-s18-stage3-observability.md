# S18 Stage 3 Solver Observability Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在不改变默认求解策略、业务规则或 API 持久化合同的前提下，建立可复算的求解生命周期轨迹，保存首次可行、各优化层结束和最终班表，并独立报告工时、公平与解析下界差距。

**Architecture:** 核心引擎只在 `SolveOptions.capture_trace=True` 时安装首次解回调并收集内存轨迹；默认生产路径不保存 roster 快照。`SolveResult.stats` 只保留可由现有 API 安全持久化的标量并升级为 v3，完整 `model_samples`、`solver_calls`、`snapshots` 和质量明细由 `tools/bench/` 序列化为 `nsched-s18-run/v1`，不进入 PostgreSQL。每个快照都由独立 `evaluate()` 重新计算硬违规和全部 soft measures，最终报告再独立展开 T09 逐人工时、T10 实际极差及供需下界差距。

**Tech Stack:** Python 3.12、OR-Tools CP-SAT 9.15.6755、Pydantic 2.13.5、pytest 9.1.1、Pyright、Ruff、PowerShell、Git Bash。

---

## 已确定的边界

- 本阶段只完成 S18 T3.1–T3.3；不开始预算、hint、T13 消融或 200 人多 seed 实验。
- `data_seed` 属于冻结输入；`search_seed` 属于一次求解。新产物不得再使用无歧义说明的单独 `seed` 字段。
- `SolveResult.stats` 升级为 `nsched-solve-stats/v3`，保留 `seed`、`num_variables`、`num_constraints`、`wall_time_s` 兼容别名，并用 `legacy_fields_version=nsched-solve-stats/v2` 固定旧字段语义。
- 完整轨迹是 benchmark-only 合同：不增加数据库列，不让 `api/src/nsched_api/jobs.py` 持久化 roster 快照，不在普通 API worker 中设置 `capture_trace=True`。
- 首次可行必须来自 CP-SAT 的第一次 solution callback，不能把可行性阶段结束解重命名为“首次可行”。回调只在显式采集时安装。
- 模型统计至少区分 `compiled_before_tier_bounds` 和每个 `after_tier_bound`；原始 proto 变量按精确 `[0, 1]` domain 区分 boolean/integer，并保存结构基线及 T09/T10/T11/T13 等实际出现模板的聚合增量。presolve 后口径只使用 `CpSolverResponse` 的实际字段，并标为 `solver_response_after_presolve`，不能与原始 proto 数量混称。
- 首次可行耗时来自第一次 solution callback；阶段状态、outcome、objective/bound、快照来源和沿用 roster 必须彼此绑定。优化层只有 `UNKNOWN` 可沿用上一合法解，`INFEASIBLE`、`MODEL_INVALID` 等异常状态必须结束为不可发布错误。
- 诊断计时单独累计实际诊断 CP-SAT 调用；缓存命中不算 solver call，主排班 `solver_wall_time_s` 继续只表示 `main_schedule_solves`。
- 阶段 3 的固化运行使用现有 30 人 CI 受压输入、1 worker、搜索 seed 0、10 秒预算。200 人压力实验留到阶段 4，避免在观测实现阶段提前形成算法结论。
- 不引入新依赖，不读取 `.env`，不连接本机 PostgreSQL 5432，不修改任何医院硬规则、目标权重或总预算。

## 目标产物合同

`docs/results/s18-observability-ci-pressure-30-search-0.json` 使用以下顶层结构：

```jsonc
{
  "schema_version": "nsched-s18-run/v1",
  "input": {
    "case_id": "s18-ci-pressure-30",
    "data_seed": 0,
    "problem_fingerprint": "sha256:...",
    "ruleset_fingerprint": "sha256:...",
    "input_schema_version": "nsched-benchmark-input/v1"
  },
  "run": {
    "source_commit": "<40-hex commit>",
    "search_seed": 0,
    "workers": 1,
    "time_limit_s": 10.0,
    "status": "optimal",
    "ortools_version": "9.15.6755"
  },
  "engine_stats": {
    "stats_schema_version": "nsched-solve-stats/v3",
    "solver_wall_time_scope": "main_schedule_solves",
    "diagnosis_solver_wall_time_scope": "diagnostic_subsolves"
  },
  "model_samples": [],
  "solver_calls": [],
  "snapshots": [],
  "stage_quality": [],
  "final_quality": {}
}
```

每个 snapshot 必须包含 `kind`、可空 `tier`、完整按人员/日期排序的 roster、solver measures、checker measures、硬违规数和 `high/normal/low` 目标向量。`stage_quality` 必须同时保存 `objective_at_stage_end` 与 `objective_in_final_roster`。严格 validator 重新编译模型以核对活动层生命周期、原始模型计数和模板增量，独立复算每个 roster，并在每个中间层检查此前所有 lexicographic 上界，而不是只检查最终解。

### Task 1: 先冻结阶段 3 schema 与默认边界

**Files:**
- Create: `engine/tests/solve/test_observability.py`
- Modify: `engine/tests/solve/test_solve.py:245-319`
- Modify: `docs/specs/S18-solver-quality-baseline/plan.md`
- Modify: `docs/specs/S18-solver-quality-baseline/tasks.md`

**Step 1: 写 stats v3 的失败测试**

新增测试，要求 `search_seed` 与兼容别名 `seed` 相等，诊断字段存在且默认是 0，并固定旧字段语义：

```python
def test_stats_v3_names_search_seed_and_keeps_v2_aliases() -> None:
    _, result = solved(base_problem(), SolveOptions(workers=1, seed=7, diagnose=False))

    assert result.stats["stats_schema_version"] == "nsched-solve-stats/v3"
    assert result.stats["search_seed"] == result.stats["seed"] == 7
    assert result.stats["legacy_fields_version"] == "nsched-solve-stats/v2"
    assert result.stats["num_variables"] == result.stats["model_variables_total"]
    assert result.stats["wall_time_s"] == result.stats["engine_wall_time_s"]
    assert result.stats["diagnosis_solver_calls"] == 0
    assert result.stats["diagnosis_solver_wall_time_s"] == 0
```

**Step 2: 写 opt-in 轨迹的失败测试**

```python
def test_trace_is_opt_in_and_default_solve_keeps_no_roster_history() -> None:
    problem = validated(base_problem())
    ordinary = solve(problem, SolveOptions(workers=1, seed=0, diagnose=False))
    observed = solve(
        problem,
        SolveOptions(workers=1, seed=0, diagnose=False, capture_trace=True),
    )

    assert ordinary.trace is None
    assert observed.trace is not None
    assert ordinary.status == observed.status
    assert ordinary.roster == observed.roster
```

**Step 3: 运行并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_observability.py engine/tests/solve/test_solve.py -q
```

Expected: FAIL，明确缺少 `capture_trace`、`SolveResult.trace`、v3 字段，而不是既有求解用例失败。

**Step 4: 只补齐文档中的 schema 决策**

在 S18 `plan.md` 的“观测与结果格式”中写明 benchmark-only 轨迹、API 不持久化快照、stats v3 兼容字段和阶段 3 固化输入。`tasks.md` 只补计划测试名，不勾选 T3.1–T3.3。

### Task 2: 实现标量统计 v3 与诊断子求解计时

**Files:**
- Modify: `engine/src/nsched_engine/solve.py:35-159`
- Modify: `engine/src/nsched_engine/diagnose.py:79-345`
- Test: `engine/tests/solve/test_observability.py`
- Test: `engine/tests/diagnose/test_diagnose.py`

**Step 1: 增加诊断 collector 的失败测试**

用一个确定不可行的小问题运行 `diagnose=True`，断言：

```python
assert result.status == "infeasible"
assert result.stats["diagnosis_solver_calls"] > 0
assert result.stats["diagnosis_solver_wall_time_s"] >= 0
assert result.stats["diagnosis_solver_wall_time_scope"] == "diagnostic_subsolves"
assert result.stats["solver_wall_time_scope"] == "main_schedule_solves"
```

同时用 monkeypatch 的计量 solver 证明主排班累计值不包含诊断调用。

**Step 2: 运行诊断聚焦测试并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_observability.py engine/tests/diagnose/test_diagnose.py -q
```

Expected: FAIL，缺少诊断调用数和独立耗时字段。

**Step 3: 在诊断模块实现最小 collector**

实现可线程安全累加的内部数据结构，并只在真正调用 `solver.solve()` 后记录：

```python
@dataclass
class DiagnosisMetrics:
    solver_calls: int = 0
    solver_wall_time_s: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, solver: cp_model.CpSolver) -> None:
        with self._lock:
            self.solver_calls += 1
            self.solver_wall_time_s += solver.wall_time
```

把同一个 collector 传给 `_Oracle._solve()` 与 `_assumption_core()`。缓存判定、静态 gap 和 checker 运行不得增加 `solver_calls`。

**Step 4: 在 `solve()` 中分离主求解和诊断**

- stats schema 改为 `nsched-solve-stats/v3`；
- 新增 `search_seed`，保留 `seed`；
- 新增 `legacy_fields_version`；
- 所有返回路径都带 `diagnosis_wall_time_s`、`diagnosis_solver_wall_time_s`、`diagnosis_solver_calls` 和两个 scope 字段；
- `solver_wall_time_s` 的既有累计方式不变。

**Step 5: 运行聚焦测试**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_observability.py engine/tests/solve/test_solve.py engine/tests/diagnose/test_diagnose.py -q
```

Expected: PASS；现有状态语义和诊断输出不变。

### Task 3: 捕获真实首次解、层结束解和模型/响应统计

**Files:**
- Modify: `engine/src/nsched_engine/solve.py:35-235`
- Test: `engine/tests/solve/test_observability.py`
- Test: `engine/tests/solve/test_soft.py`

**Step 1: 写多层轨迹失败测试**

构造同时有 high、normal、low 三层的确定性小问题，要求：

```python
assert [s.kind for s in result.trace.snapshots] == [
    "first_feasible", "tier_end", "tier_end", "tier_end", "final"
]
assert [s.tier for s in result.trace.snapshots] == [None, "high", "normal", "low", None]
assert result.trace.snapshots[-1].roster == result.roster
assert result.trace.snapshots[0].source == "solution_callback"
```

另断言每个 solver call 有预算、原始状态、objective/bound、冲突、分支、传播数和 response 变量数；每个 tier bound 添加后约束数只增不减。

**Step 2: 写“阶段求解未返回新解”的失败测试**

复用可控 fake solver，让某一层返回 `UNKNOWN`，断言对应 `tier_end` 快照沿用上一份合法解，`StageResult.optimal=False`，不得生成空 roster 或伪 bound。

**Step 3: 运行并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_observability.py -q
```

Expected: FAIL，缺少轨迹数据结构和 callback 捕获。

**Step 4: 增加公开、只读的轨迹类型**

在 `solve.py` 定义冻结 dataclass：

```python
@dataclass(frozen=True)
class SolutionSnapshot:
    kind: Literal["first_feasible", "tier_end", "final"]
    tier: str | None
    source: Literal["solution_callback", "solver_result", "carried_forward"]
    roster: Roster
    solver_measures: dict[str, int]

@dataclass(frozen=True)
class SolveTrace:
    schema_version: Literal["nsched-solve-trace/v1"]
    model_samples: tuple[ModelSample, ...]
    solver_calls: tuple[SolverCallSample, ...]
    snapshots: tuple[SolutionSnapshot, ...]
```

`SolveOptions` 增加 `capture_trace: bool = False`，`SolveResult` 增加 `trace: SolveTrace | None = None`。不要给 `stats` 塞入 list/dict。

**Step 5: 安装只记录第一次回调的 recorder**

抽取一个由 `boolean_value` / `value` callable 驱动的 `_capture_values()`，供普通 solver 和 callback 共用。callback 第一次触发后保存 `_Values`，不调用 `stop_search()`，不改变求解行为。若 solver 返回合法解但回调异常地未触发，直接报内部错误，不能把阶段结束值冒充首次值。

**Step 6: 记录每次真实 solver call**

从 `solver.response_proto` 读取：`num_integers`、`num_booleans`、`num_fixed_booleans`、`num_conflicts`、`num_branches`、`num_binary_propagations`、`num_integer_propagations`、`num_restarts`、`num_lp_iterations`、`wall_time`、`deterministic_time`。记录原始 CP-SAT status，并用稳定枚举表达 `proven_optimal`、`proven_infeasible`、`feasible_not_proven`、`no_solution_or_proof` 或 `solver_error`，不要把所有 FEASIBLE/UNKNOWN 都猜成“超时”。

**Step 7: 记录模型采样阶段**

- build 完成、任何 tier bound 之前：`compiled_before_tier_bounds`；
- 每次 `model.add(objective <= achieved)` 之后：`after_tier_bound`，附刚固定的 tier；
- response 中的变量数量只放在 solver-call 样本，标记 `solver_response_after_presolve`。

**Step 8: 运行 solve 全套测试**

Run:

```powershell
uv run --project engine pytest engine/tests/solve -q
```

Expected: PASS；默认 `capture_trace=False` 的既有结果保持兼容。

### Task 4: 建立独立质量明细，不复用 solver 表达式

**Files:**
- Create: `tools/bench/s18_quality.py`
- Create: `engine/tests/bench/test_s18_quality.py`
- Modify: `engine/pyproject.toml`

**Step 1: 写 T09 逐人明细失败测试**

使用 `s18-ci-pressure-30` 的构造 witness，要求每个适用人员包含 `actual_minutes`、`target_minutes`、`tolerance_minutes`、`signed_delta_minutes`、`penalty_minutes`；逐人 penalty 合计必须等于独立 checker 的 T09 measure `11,520`。

**Step 2: 写 T10 实际极差失败测试**

断言每条 T10 同时输出逐人 `roster_count`、`ledger_offset`、`combined_count`、`minimum`、`maximum`、`actual_spread`、`max_spread`、`penalty`，且不是只把 checker measure 改名为 spread。构造 `max_spread=2`、实际极差 5 的小例子，必须报告 `actual_spread=5`、`penalty=3`。

**Step 3: 写下界差距和 soft 一致性失败测试**

对 CI witness 断言：

```python
assert report["workload"]["hours"]["lower_bound_minutes"] == 11_520
assert report["workload"]["hours"]["measure_minutes"] == 11_520
assert report["workload"]["hours"]["gap_to_lower_bound_minutes"] == 0
assert report["soft_consistency"]["matches"] is True
```

不支持的供需结构必须输出 `lower_bound_minutes=None` 与审计器原因，不能输出 0。

**Step 4: 运行并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/bench/test_s18_quality.py -q
```

Expected: FAIL，模块不存在。

**Step 5: 实现独立质量报告**

实现 `quality_report(problem, roster, solver_measures, supply_audit)`：

- 只依赖 `ProblemIndex`、选择器、规则参数、`evaluate()` 和 S18 供需审计结果；
- 不导入 `ModelBuilder`、`solve()` 或 CP-SAT；
- T09 逐人重算后与 `evaluation.measures[rule.id]` 精确一致；
- T10 按完整在册人员、日期/班种选择器和 ledger 重算实际极差；
- 所有 soft rule 用 `objective_vector()` 生成完整 high/normal/low 向量；
- solver/checker 任何一项不一致立即拒绝产物，而不是只写 `matches=false` 后继续。

**Step 6: 把新工具加入 Pyright 范围并运行聚焦检查**

Run:

```powershell
uv run --project engine ruff check tools/bench/s18_quality.py engine/tests/bench/test_s18_quality.py
uv run --project engine ruff format --check tools/bench/s18_quality.py engine/tests/bench/test_s18_quality.py
uv run --project engine pyright
uv run --project engine pytest engine/tests/bench/test_s18_quality.py -q
```

Expected: 全部 PASS。

### Task 5: 组装并验证 `nsched-s18-run/v1`

**Files:**
- Create: `tools/bench/s18_observe.py`
- Create: `engine/tests/bench/test_s18_observability.py`
- Modify: `engine/pyproject.toml`
- Test: `api/tests/test_solve_jobs.py`

**Step 1: 写输入身份与 seed 分离失败测试**

`build_run_bundle()` 必须从冻结输入读取 `case_id`、`data_seed`、schema 和 fingerprint；从求解选项读取 `search_seed`。测试交换两者或篡改 fingerprint 时必须拒绝。

**Step 2: 写快照独立验收失败测试**

篡改首次解 roster、checker measures、阶段目标或最终 roster 中任一处时，`validate_run_bundle()` 必须失败。验证器从 roster 重算，不能信任 JSON 内已有 measure。

**Step 3: 写阶段目标双口径失败测试**

对每个 tier 同时比较：

- `solver_objective_at_stage_end`；
- 该阶段 roster 的 `checker_objective_at_stage_end`；
- 最终 roster 的 `objective_in_final_roster`。

前两者必须相等；最终值可以更优但不能违反已固定的 lexicographic 上界。

**Step 4: 运行并观察红灯**

Run:

```powershell
uv run --project engine pytest engine/tests/bench/test_s18_observability.py -q
```

Expected: FAIL，模块不存在。

**Step 5: 实现 runner 和严格 validator**

CLI：

```text
--input <frozen benchmark input>
--source-commit <40-hex commit>
--search-seed <int>
--workers <int>
--time-limit <seconds>
--out <json>
```

`source_commit` 必填，避免在脏工作树中猜测版本。roster 序列化为按 `staff_id,date` 排序的 `{staff_id,date,shift_code}` 列表。输出前必须再次调用 `validate_run_bundle()`。

**Step 6: 明确 API 边界**

在 API worker 测试中注入 fake solve function，直接断言收到的 `options.capture_trace is False`；写入结果后断言 solve result 仍只持久化既有 `stages`、`measures`、`diagnosis`、标量 `stats` 和 roster version，没有新增轨迹字段或数据库迁移。新 v3 stats 字段均为标量，现有 JSONB 过滤应完整保存。

**Step 7: 运行阶段 3 聚焦套件**

Run:

```powershell
uv run --project engine pytest engine/tests/solve/test_observability.py engine/tests/bench/test_s18_quality.py engine/tests/bench/test_s18_observability.py -q
Push-Location api
uv run pytest tests/test_solve_jobs.py -q
Pop-Location
```

Expected: PASS。

### Task 6: 完成代码检查并建立可引用的实现提交

**Files:**
- Modify: `docs/specs/S18-solver-quality-baseline/report.md`（只记录已实际完成的红灯/绿灯，不提前勾选阶段完成）

**Step 1: 跑 engine 全套**

Run:

```powershell
Push-Location engine
uv run ruff check . ../tools
uv run ruff format --check . ../tools
uv run pyright
uv run pytest
Pop-Location
```

Expected: engine 全部通过，数量按实际记录。

**Step 2: 跑仓库完整检查**

先确认没有其他 CPU 密集测试进程；运行期间不得修改文件或启动其他求解任务。

Run:

```powershell
./tools/check.ps1
```

Expected: engine、API、web 单元/构建/浏览器、harness 全部通过。

**Step 3: 用受控脚本提交代码检查点**

提交信息建议：`feat: add S18 solver observability`，最后一行为：

```text
Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
```

Run:

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外提交说明文件>
```

Expected: 检查再次通过并产生一个本地提交；不要推送。

### Task 7: 在干净提交上生成阶段 3 固化结果

**Files:**
- Create: `docs/results/s18-observability-ci-pressure-30-search-0.json`
- Modify: `engine/tests/bench/test_s18_observability.py`

**Step 1: 记录实现提交并确认工作区干净**

Run:

```powershell
$stage3Commit = git rev-parse HEAD
git status --short --branch
```

Expected: 工作区干净；`$stage3Commit` 是 Task 6 的 40 位提交。

**Step 2: 运行 30 人观测案例**

Run:

```powershell
uv run --project engine python tools/bench/s18_observe.py `
  --input docs/results/s18-ci-pressure-30.json `
  --source-commit $stage3Commit `
  --search-seed 0 `
  --workers 1 `
  --time-limit 10 `
  --out docs/results/s18-observability-ci-pressure-30-search-0.json
```

Expected: 合法状态；硬违规 0；每个快照 solver/checker soft measures 一致；最终工时 measure 不高于已认证 witness 的 `11,520`；两项公平超额不高于 0。状态如实记录，不用 `optimal` 作为质量门槛的替代品。

**Step 3: 固化产物身份测试**

新增测试读取 JSON，断言 schema、case id、data/search seed、problem/ruleset fingerprint、source commit 格式、快照种类和最终质量。不得断言非确定性的 wall time 等于某个字面量。

**Step 4: 运行固化产物测试**

Run:

```powershell
uv run --project engine pytest engine/tests/bench/test_s18_observability.py -q
```

Expected: PASS。

### Task 8: 更新阶段状态、完成报告并受控提交

**Files:**
- Modify: `docs/specs/S18-solver-quality-baseline/spec.md`
- Modify: `docs/specs/S18-solver-quality-baseline/tasks.md`
- Modify: `docs/specs/S18-solver-quality-baseline/report.md`
- Modify: `docs/specs/README.md`
- Modify: `docs/design/constraint-model.md`
- Modify: `docs/HANDOFF.md`

**Step 1: 逐项对照验收**

- T3.1 对应 AC-01、AC-08；
- T3.2 对应 AC-06、AC-07；
- T3.3 对应 AC-09、AC-13。

只有相应测试和固化结果实际通过后才勾选。

**Step 2: 更新设计文档**

记录 stats v3 的兼容字段、benchmark-only trace、模型采样阶段、response/presolve 口径，以及主排班/诊断计时边界。不得把阶段 3 的 30 人结果写成 200 人质量结论。

**Step 3: 完成报告只写实际发生的结果**

包括红灯、绿灯、实际命令/数量、固化 artifact 身份、未完成的阶段 4–5、风险和环境清理。任何未运行的检查不得写“通过”。

**Step 4: 再跑完整检查**

Run:

```powershell
./tools/check.ps1
```

Expected: 全部通过；运行期间不修改文件。

**Step 5: 通过仓库脚本提交收尾**

提交信息建议：`docs: record S18 observability baseline`，保留规定的 Claude co-author 行。

Run:

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外提交说明文件>
```

Expected: 工作区干净、无后台任务、当前分支领先远端；不要推送。

## 阶段 3 完成判定

- `capture_trace=False` 的生产默认路径行为和性能门槛不变；API/数据库合同未扩大。
- stats v3 能区分 search seed、主排班与诊断 solver 时间，并保留 v2 兼容别名语义。
- 首次可行来自真实 callback；各层结束和最终 roster 都被保存且独立复算。
- 每个快照硬违规为 0，solver/checker soft measures 逐规则一致。
- T09 报告逐人 actual/target/tolerance/penalty，T10 报告实际极差而非仅 penalty。
- 支持的 T09 报告解析下界及最终差距；不支持时保留原因和 `null`。
- 30 人固化产物绑定输入 fingerprint、规则集 fingerprint、data/search seed 和实现提交。
- 完整仓库检查通过；文档、任务清单、报告与实现一致；只使用合成代号数据。

