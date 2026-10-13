# S18 Quality Resumption Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. 以本仓库 AGENTS.md、constitution 和受控提交流程为准。

**Goal:** 在修复实验可信性缺口后，给出同一冻结200人输入、同一60秒预算下三次重复的真实质量对照，不以其他切片进度代替质量改善。

**Architecture:** 复用S18已注册策略，不改硬规则、权重、默认生产策略或预算口径。真实solve、独立checker及公开结果包/清单validator为验收边界；历史结果只读。用户2026-10-13在质量问题讨论后授权继续，优先S18，第二阶段剩余UI/业务整改暂挂而非标为完成。

**Tech Stack:** Python3.12、OR-Tools9.15.6755、pytest、PowerShell、Git Bash。

**执行状态（2026-10-13）：** Task1已提交`6c30817`并通过完整门禁；Task2的30人机制及200人24次全部完成，15个可发布time_limit、9个T13 unknown、无策略晋级。Task3的结果报告和冻结回归已形成，结果提交走完整门禁；5×5未执行、S18未完成。[结果报告](../specs/S18-solver-quality-baseline/rescreen-2026-10-13.md)。完整解hint单变量实验已提出设计问题，未实施；不混入本批结论。

## 执行边界

- 继续D:/LLM/nurse-scheduling，基线0fe1317；不新建worktree、不推送。
- 沿用用户已确认的真实solve→结果bundle→严格validator及独立evaluate/check公开入口；不模拟solver。伪造/篡改输入仅用于验证拒绝边界。
- 只并行只读审查；所有测试/求解串行。完整检查和实验期间冻结实现文件。
- 原先第二阶段未完成项保持未完成，S06/S09/S11/S12边界不变。

## Task 1：实验结果可信性最小补修（先红后绿）

**Files:** tools/bench/s18_experiment.py、tools/bench/s18_observe.py、engine/src/nsched_engine/solve.py；engine/tests/bench/test_s18_experiment.py、test_s18_observability.py及必要专用回归文件。

1. 真实小规模run_trial产物，篡改非发布状态/控制/telemetry，validate_trial必须拒绝；不得靠空dict/list验收失败试验。
2. 真实小规模trial组成清单：混合source commit/OR-Tools版本、重复arm/repetition、错baseline、T13夹带其他输入变化必须拒绝。每个反例先运行观察FAIL，再加最小校验。
3. 运行CLI必须绑定当前HEAD及未修改的实现，不接受任意40位字符串作为实际实验来源。历史离线validator仍可验证历史提交。
4. 保留原始response objective和精确返回解目标两个字段；hint准备耗时单列，旧schema不补造历史数据。
5. 串行运行 `uv run --project engine pytest engine/tests/bench engine/tests/solve -q`、Ruff/Pyright。记录实际红绿结果；完整门禁后通过commit-checked创建实现提交。

## Task 2：冻结实现后重跑实验

**Files:** 新建docs/results/s18-stage4-rescreen-20261013/，不得覆盖旧结果。

1. 无其他CPU重任务、实现干净且source commit准确后，以新目录运行30人8-arm机制验收。
2. 按原注册顺序串行运行200人8arm×3次（data/search seed0、8workers、60秒）。每次完整保留状态、独立评分、原始目标、实际公平极差、下界差距及时间，不挑最好值、不替换失败。
3. 先比较baseline/high-first/none hint三次完整向量分布；T13和partial-objective仅诊断，不能宣称算法改善。
4. 仅原门槛3/3可发布且完整向量中位数不劣的同问题策略可晋级。若无晋级，明确无已验证策略改善，不临时调门槛/改预算。

## Task 3：质量结论与交接

**Files:** S18 spec/plan/tasks/report、docs/HANDOFF.md、docs/specs/README.md。

1. 报告三次分布、改善/退化、因果证据范围及剩余假设。未做5×5不声称跨输入稳定改善或S18完成。
2. 根据筛选结果再执行原预注册矩阵；若当批未执行，明确保留任务，不制造已完成状态。
3. 完整检查及受控提交，核对干净工作区及无本次后台任务。没有推送授权。

## Task 4：结果提交后的字节保真补修

`2ebf89d`完整门禁已通过，但提交警告暴露CRLF自动转换为LF，而manifest按原始字节哈希；当前工作区通过不能代表新检出通过。

1. 先写失败测试：公开write_trial_artifact真实小案例只写UTF-8/LF；冻结目录文件经过Git clean filter后哈希必须与无filter的原始字节一致。
2. 为本批冻结目录单独禁用Git文本转换，保留生成时原始CRLF及原manifest；不改全仓或旧批次属性。新生成trial和bound JSON显式newline为LF。
3. 观察红绿后，重验全部冻结结果、Ruff/Pyright；再次完整门禁和受控提交。提交后比对每份trial的Git blob原始字节与manifest哈希，确保克隆也能复验。

门禁追加记录：字节修复后engine425通过，API432通过/1失败于S10随机班表可替班前提，未提交。依S10原AC-09补确定性构造夹具，全部原业务断言和真实Worker保留，新测试先红后绿、相关7项通过，再重新完整门禁。详见S10 spec/plan/tasks/report；不算200人优化。
