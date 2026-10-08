# S01 约束核心 — 实现计划

只写本切片的增量。全局约定见 [系统架构](../../design/architecture.md)，模型语义见 [约束模型](../../design/constraint-model.md)。

## 1. 仓库初始化（按架构待决策 A1 的建议）

```text
D:\LLM\nurse-scheduling\         git init，默认分支 main
  docs/                           从 hospital-scheduling 复制：constitution.md、prd/、design/、specs/
  engine/
    pyproject.toml                Python 3.12；依赖锁定在 uv.lock
    src/nsched_engine/
    tests/
  tools/
    synth/                        合成数据生成器
    bench/                        基准测试脚本
  AGENTS.md                       协作约定（A2 已决定：不保留三 Agent 流程）
  .gitignore
```

- 依赖：`ortools`（开工当天的最新稳定版，精确锁定）、`pydantic>=2`（锁定）；开发依赖：`pytest`、`hypothesis`、`ruff`、`pyright`。
- 不设置 CI 服务；用 `tools/check.ps1` / `tools/check.sh` 一键运行代码检查、类型检查和测试。

## 2. 包结构

```text
nsched_engine/
  problem/
    models.py         Pydantic 模型：Horizon、ShiftType、Segment、Staff、Demand、RuleInstance、Fixed、ScheduleProblem
    validate.py       结构校验，一次收集全部错误（AC-01、AC-02）
    fingerprint.py    规范化后计算 SHA-256（AC-04）
  selectors.py        选择器 → frozenset（人员代号 / 班种代码 / 日期）
  index.py            ProblemIndex：预计算日期列表、在册矩阵、可用矩阵、班种属性
  templates/
    base.py           RuleTemplate 协议：validate_params / compile / check / diagnose
    t01_daily_state.py … t07_run_length.py
  compile/
    model_builder.py  建变量、域过滤、为每条规则实例创建假设变量
  solve.py            可行性求解、状态映射、返回前自检（AC-15 至 AC-19）
  check/
    checker.py        独立校验入口（AC-20、AC-21）
    rules/            每个模板一份校验实现，只依赖 problem/、selectors.py、index.py
  diagnose/
    resource_gap.py   静态资源缺口（AC-23）
    core.py           基于假设变量的不可行核心（AC-24）
  result.py           SolveResult、Violation、Diagnosis（无内部变量名，AC-25）
```

**依赖方向（AC-21）：**

- `check/` → `problem/`、`selectors.py`、`index.py`
- `compile/`、`templates/*.compile` → 同上 + `ortools`
- `check/` **禁止**导入 `compile/` 或 `ortools`。用一条测试扫描导入关系来保证。

## 3. 关键实现要点

### 3.1 变量与域过滤

- 只为"允许的组合"建变量：`x[s,d,t]`（人员 s、日期 d、班种 t）。
- 构建前先按以下规则剔除不允许的组合，以减小模型规模：
  - T03（deny / only）；
  - T04（不可用时只允许 rest / leave 状态）；
  - 在册窗口；
  - `Fixed`（被固定的格子只保留一个变量，值为 1）。
- **注意：** 域过滤只是优化，不改变语义。为了让诊断能指向具体规则（AC-23、AC-24），在诊断模式下关闭 T03 / T04 的域过滤，改为带假设变量的显式约束。

### 3.2 假设变量与不可行核心（AC-24）

- 每条硬规则实例 `r` 对应一个布尔假设变量 `a_r`；该规则的所有约束都用 `OnlyEnforceIf(a_r)` 挂上。
- 正常求解：所有 `a_r` 作为假设设为真。不可行时，调用 `SufficientAssumptionsForInfeasibility()` 取得冲突规则集。
- T01 和 `Fixed` 不挂假设变量（它们是结构性的，不能放宽）。
- **性能考虑：** 假设变量会削弱预处理。默认先不带假设变量求解；只有结果为 `infeasible` 时，再以诊断模式重新求解一次。
- **实测修正（S01 阶段 6）：** 规则卡 R1 的不可行变体（休息天数与覆盖人数的计数冲突），普通模型 0.25 秒就能证明无解，但带假设变量的模型在 8 或 16 线程下 60 秒都没有结果。因此冲突分析改为：先用短时间预算（总预算的 1/5，最多 2 秒）尝试假设变量法；拿不到核心时，改用**逐条删除法**——从全部规则出发，每次去掉一条，用普通模型重新求解，仍然无解就永久去掉。最后对保留下来的规则再求解一次作为验证。所有子求解共享 `diagnose_time_limit_s` 总预算，预算用完时标记 `minimal=false` 或 `complete=false`。

### 3.3 模板编译要点

| 模板 | 编译方式 |
|---|---|
| T01 | 每个（人员，日期）`AddExactlyOne` |
| T02 | `sum(x) >= min` / `<= max`；按日期选择器展开 |
| T05 禁止衔接 | `x[s,d,a] + x[s,d+1,b] <= 1`，预先展开为班种对集合 |
| T05 最小休息 | 根据两个班种的时段（含 `day_offset`）计算间隔，得到禁止对，再按禁止衔接编译 |
| T05 序列 | 触发指示变量 + 逐步蕴含约束（见约束模型 4.1） |
| T06 | 滑动窗口求和；`week`、`month` 按日历切分（ISO 周） |
| T07 | 连续段长度：`max_run` 用 `max_run + 1` 长度窗口的和 ≤ `max_run`；`min_run` 用"段起点"指示变量，起点后 `min_run - 1` 天必须延续 |

### 3.4 独立校验

- 输入是 `roster: dict[(staff_id, date), shift_code]`。逐条规则实例在纯 Python 中计算，不用求解器。
- 每个模板的校验实现必须由不同的思路写成：例如 T07 编译用"窗口和"，校验则直接扫描连续段，这样才有交叉验证的意义。

### 3.5 静态资源缺口（AC-23）

对每个 T02 的（日期，班种集合）：可用人数 = 被选中、在册、当天未被 T04 排除、未被 T03 排除、未被 `Fixed` 占到其他班的人员数。可用人数 < `min` 时，生成一条缺口诊断，并列出把人排除掉的规则实例和对应的人员代号。

## 4. 测试组织

```text
engine/tests/
  unit/                   每个模板一个文件：可行构造 + 违规构造（compile 和 check 分别测）
  property/               hypothesis 交叉验证（AC-22）
  cards/                  规则卡夹具（YAML）+ 断言（AC-26）
  test_imports.py         依赖方向检查（AC-21）
  test_fingerprint.py
  test_validate.py
tools/bench/              基准测试脚本，输出 JSON（AC-27 至 AC-29）
```

- **规则卡夹具用 YAML**，可读性好，后续 AI 访谈生成的规则也会落成同样的结构。
- hypothesis 生成器放在 `tools/synth/`，与合成数据生成器共用，规模控制在 3–8 人 × 5–14 天，以保证测试速度。

## 5. 风险

| 风险 | 应对 |
|---|---|
| 序列约束数量随步数线性增长 | 用基准测试量化；步数通常 ≤ 4 |
| 假设变量模式求解缓慢，诊断超时 | 诊断有独立时限；超时则只返回静态资源缺口，并说明"冲突分析未完成" |
| 交叉验证发现 `compile` 与 `check` 不一致 | 这正是测试的目的：先确定哪一方与规格不符，修正后把反例加入固定回归用例 |
