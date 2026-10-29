# S21 业务一致性整改实施计划

2026-10-27 PR 审查补修：导航并发确认按新增 AC-B4 和[补修计划](../../plans/2026-10-27-pr1-followup.md)执行；早期已完成组不重开，公开验收边界沿用已获用户确认的 B 组入口，按当前 AGENTS 分层检查。本轮用户调整合作模式：Codex 负责具体设计、实现、测试和提交，Claude 负责大方向。

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 按已授权的 A–G 范围修复可复现的不一致，保留每组独立验收及提交证据。

**Architecture:** 沿用现有 React 表单、FastAPI 事务和不可变版本，不增加服务或数据库字段。业务语义以服务端和既有规格为准；前端只保障输入不丢失及导航/显示一致。

**Tech Stack:** React 19 / Ant Design 6 / Playwright、FastAPI / psycopg / pytest、项目私有临时 PostgreSQL。

---

## 1. 必读与设计引用

- [任务书](../../plans/2026-10-24-s18-closure-and-remediation.md)第 4、6–9 节；[本规格](spec.md)。
- [系统架构](../../design/architecture.md)第 3–5、7–8 节：版本、REST、校验、审计、测试。
- [约束模型](../../design/constraint-model.md)第 3.3、5 节：选择器、不可变规则；[PRD](../../prd/2026-10-08-nurse-scheduling-prd.md) F2–F4、F9–F10。
- A：[S13 spec/plan/tasks](../S13-rule-editor/spec.md)、[S17](../S17-monthly-nth-weekday/plan.md)第 1.4 节及 AC-16。
- B–D：执行前重读 [S08 三件套](../S08-workbench/spec.md)、[S07](../S07-solve-jobs/spec.md)、[S10](../S10-publish-change/spec.md) 的相关三件套和报告。
- E：执行前重读 S07 及 [S19](../S19-audit-safety-repairs/spec.md) 的事务交错回归。
- F–G：执行前重读 [S14 三件套及报告](../S14-ledgers-statistics/spec.md)、S14-Q4 和 S10-Q8/AC-06；本文不覆盖其日期语义。

## 2. 提交 0：规格基线（仅文档）

新增本目录 spec/plan/tasks/report，同步 specs/README 与 HANDOFF；列全 AC，不把读代码假设写成已复现。运行完整受控门禁后提交，不开发 A。报告记录实际检查日志，不预填成功数字。

## 3. 提交 A：选择器保真（逐个红绿）

**Files:** `web/src/components/rule-editor/SelectorEditors.tsx`；新增 `web/e2e/selector-fidelity.mjs`；接入 `web/e2e/run.mjs`；更新本目录 tasks/report、HANDOFF。

1. 确认公开验收边界：API 预置规则→真实浏览器编辑/保存→API 回读，沿用 `browser-fixture.mjs` 临时私有 PG/API/Chrome，不 mock 内部组件、不启动求解 worker。
2. 先仅写一个人员标签＋人员池规则的编辑往返用例。运行 `node e2e/selector-fidelity.mjs`，记录丢字段红灯；失败若非目标行为先定位夹具，不冒充复现。
3. 最小修正人员同模式更新为在原对象上覆盖当前字段；标签运算方式明确切换时才删除另一类标签。显式主模式切换才替换主字段，排除条件保留。
4. 依次补指定人员＋排除、双标签、无修改保存和显式切换，各自观察再实现；班种代码/属性＋状态＋院区同样逐条处理。
5. 为不能展示的条件加护理语言提示（沿用现有标签、人员池、属性、院区文案），不扩大表单编辑范围。保留 S13 空选择校验。
6. 增加日期复合往返保护、390px、无控制台/请求错误；接入默认浏览器验收。用公开回读完整深比较，不只断言 UI 提示存在。
7. `npm run build`、专项验收和默认整合浏览器验证串行执行；审查生产差异只涉及本组，补齐实际报告，完整门禁及受控提交。

运行目录为 `web/`。预期首次目标红灯为回读字段丢失，最小实现后绿灯；预期直接通过的保护回归须如实登记。完整检查仍包含引擎规则卡/交叉验证，不因本组无引擎改动而跳过。

## 4. 本轮：B、C、E 三路并行开发，F 只读调查（2026-10-25 Claude 修订）

依据：Codex 2026-10-25 请求（分支 `codex/s21-consistency-remediation`，当时 HEAD 为 `5ca06ba`，S21A 已提交、工作区干净、未推送）。Claude 核对 `5ca06ba` 上的实际代码后写定本节合同，行号是近似值，以函数名为准。D、G 和 F 的实现本轮不做。

### 4.1 角色

- **主代理**：建立工作区、分配测试时段、集成补丁、改共享文件、跑完整门禁、提交、写报告。只有主代理可以在主工作区 `D:\LLM\nurse-scheduling` 写入。
- **B / C / E 子代理**：各在自己的 worktree 里开发，只改第 4.2 节归给自己的文件。不提交、不推送；测试只在主代理分配的时段里跑。
- **F 子代理**：只读，不改任何文件（包括 worktree），不运行测试、浏览器或服务。

### 4.2 逐文件归属

| 文件 | 归属 | 说明 |
|---|---|---|
| `web/src/App.tsx` | **B 独占** | 菜单 `onClick`、科室 `Select.onChange`、`useHash` 的 `hashchange`（后退/前进/改 hash）都在这里 |
| `web/src/pages/Workbench.tsx` | **B 独占** | `draft.dirty`、现有 `beforeunload`（约 216 行）、切换版本确认（约 359 行）、周期 `Select.onChange`（约 458 行）、新建周期后 `setPeriodId`（约 228 行） |
| `web/src/context.ts` | **B 独占** | 只在需要通过 `Session` 暴露导航守卫时修改 |
| 新增 `web/src/state/` 下的导航守卫纯函数及其 `*.test.ts` | B（可选） | Vitest 只是补充，不能代替浏览器验收 |
| 新增 `web/e2e/unsaved-navigation.mjs` | B | 独立导航验收，必须能用 `node e2e/unsaved-navigation.mjs` 单独运行 |
| `api/src/nsched_api/routes/periods.py` | **C 独占** | `patch_period`（约 210–238 行）：只有节假日集合（去重排序后比较）变化时才加 `requests_version`；集合不变时其他行为照旧 |
| 新增 `api/tests/test_period_holiday_stale.py` | C | 建周期→保存版本→改节假日→versions `stale`；同集合（含换顺序、重复）；发布按当前快照校验的保护 |
| 新增 `web/e2e/holiday-stale.mjs` | C | 用 API 改节假日（界面没有修改入口），浏览器断言工作台已有的"需要重新生成"提示；**不改任何 `web/src` 文件** |
| `api/src/nsched_api/routes/jobs.py` | **E 独占** | `cancel_job`（约 123–145 行）：在本文件内用 `SELECT {JOB_COLUMNS} … FOR UPDATE` 锁行后再判断，不改共享的 `load_job` |
| 新增 `api/tests/test_solve_job_cancel_race.py` | E | 两个真实数据库连接，用行锁和事务边界控制交错；可参照（复制，不 import）`test_config_serialization.py::observe_transaction` 的写法 |
| `web/e2e/run.mjs`、`browser-fixture.mjs`、`fixture-output.mjs` | **主代理** | B、C 的新模块由主代理在集成时接入 `run.mjs` |
| `api/tests/conftest.py`、`wardkit.py`、`timing.py` | **主代理** | 子代理只读、只 import；需要新夹具时写在自己的新测试文件里 |
| `docs/specs/S21-consistency-remediation/*`、`docs/specs/README.md`、`docs/HANDOFF.md`、收口任务书、`docs/design/*` | **主代理** | 子代理把报告草稿交到仓库外，由主代理落盘 |

**只读，任何组都不改**（确实需要改就停下，附证据交给主代理，由 Claude 和用户决定）：

| 文件 | 原因 |
|---|---|
| `api/src/nsched_api/jobs.py` | `load_job`、`write_result` 被 worker 共用；`time_budget` 是 300 秒预算任务的目标 |
| `api/src/nsched_api/worker.py` | claim（`Worker.claim`）、续租（`_renew`）、完成（`_finish`：已经 `FOR UPDATE`，检查 `running`、`worker_id`、`cancel_requested`）、失败（`_fail`） |
| `api/src/nsched_api/migrations/versions/*` | `claim_solve_job`（`0002_s07_solve.py`）只选 `queued AND NOT cancel_requested`，并用 `FOR UPDATE SKIP LOCKED`；不新增迁移 |
| `api/src/nsched_api/domain/rosters.py` | `is_stale` 已比较 `requests_version`；`insert_version`、`move_head` 被完成路径使用 |
| `api/src/nsched_api/domain/snapshot.py`、`domain/publishing.py`、`routes/publishing.py` | 快照、发布校验与修复路径 |
| `api/src/nsched_api/audit.py`、`idempotency.py` | 审计和幂等合同 |
| `web/src/api/types.ts`、`web/src/components/*`、其他页面 | B 以外不碰前端；B 也不改这些文件 |
| 现有测试（`test_solve_jobs.py`、`test_periods.py`、`test_publishing.py`、`test_config_serialization.py` 等） | 作为保护回归，原样保留 |
| `package.json`、锁文件、`pyproject.toml`、`uv.lock` | 不改依赖 |

**E 的交错依据**（读代码所得，待测试证实）：
- claim 在事务里锁住 queued 行后，不加锁的 `load_job` 仍读到 queued，随后的 UPDATE 会在 claim 提交后把 running 覆盖成 cancelled。
- 改为 `FOR UPDATE` 后：取消先拿锁时，`SKIP LOCKED` 的 claim 跳过这一行；claim 先提交时，取消读到 running，只设 `cancel_requested`，由 `_finish` 改成 cancelled，不写班表版本。
- 取消与 `_finish` 交错时，两边都 `FOR UPDATE`，自然串行；红灯须实际观察到，不能凭推断。

### 4.3 工作区与环境隔离

本节合同和相关文档修订先由主代理用受控脚本单独提交，记为 **R1**，它的父提交是 `5ca06ba`。R1 提交后主工作区干净，此时由主代理建立三个 worktree，基线都用 R1（`git worktree add --detach <路径> <R1>`），并在 `base.txt` 和 tasks TP.1 中写下 R1 的完整哈希：

| 组 | worktree | 基线 | API 虚拟环境（`UV_PROJECT_ENVIRONMENT`） |
|---|---|---|---|
| B | `D:\LLM\nsched-s21b` | R1 | `%LOCALAPPDATA%\nsched\venv-api-s21b`（浏览器夹具会从该 worktree 启动 API） |
| C | `D:\LLM\nsched-s21c` | R1 | `%LOCALAPPDATA%\nsched\venv-api-s21c` |
| E | `D:\LLM\nsched-s21e` | R1 | `%LOCALAPPDATA%\nsched\venv-api-s21e` |
| F | 不建，只读主工作区 | — | — |
| 主代理 | `D:\LLM\nurse-scheduling` | 依次为最新集成提交 | 原 `%LOCALAPPDATA%\nsched\venv-api`。主代理的 shell 里不设置 `UV_PROJECT_ENVIRONMENT`：`check.ps1` 只在 api 步骤里设置它，之后恢复原值，浏览器步骤会继承外层的值 |

- **Python**：每个 worktree 用自己的 API 环境，因为 API 以可编辑方式安装 `../engine`，共用会互相改指向。在 worktree 中设好环境变量后执行 `uv sync --project api --frozen --offline`。离线缺包时停下问主代理，不自行联网，也不改锁文件。每次命令都显式设置这个变量，绝不使用默认的 `venv-api`。C、E 不运行 engine 测试。
- **Web（B、C 浏览器模块）**：`web/node_modules` 用目录联接指向主工作区的 `web/node_modules`（`New-Item -ItemType Junction`）；锁文件相同，禁止 `npm install`。浏览器夹具使用动态端口、私有临时 PostgreSQL，不连 5432。
- 各 worktree 的 `web/e2e/out`、构建输出、日志都留在 worktree 或仓库外临时目录，不进补丁。
- 集成提交完成并核对后，由主代理 `git worktree remove` 本轮新建的 worktree，并删除对应的 `venv-api-s21*`。只清理本轮新建的东西，不碰其他副本。

### 4.4 补丁交回与集成

子代理交到仓库外目录 `%TEMP%\nsched-s21\<组>\`：
1. `base.txt`：补丁的基线提交；
2. `<组>.patch`：在自己的 worktree 里执行 `git add -A` 后，用 `git diff --cached --binary <基线>` 生成，包含新文件；只暂存在自己的 worktree 里，不提交；
3. `redgreen.log`：每条红灯和绿灯的命令、时间、完整输出（未复现的单独标出）；
4. `report-draft.md`：AC 与测试对照、偏离、疑点。

主代理集成某一组时：
1. 主工作区必须干净（`git status --short` 为空），HEAD 为上一组的集成提交；
2. 先 `git apply --check --index`，再 `git apply --index`。冲突时不手工合并语义，退回该组，在其 worktree 里用 `git stash -u`、`git switch --detach <新 HEAD>`、`git stash pop` 更新后重交；
3. `git diff --cached --name-only` 必须只包含第 4.2 节归给该组的文件，否则拒收；
4. 主代理改共享文件：把新浏览器模块接入 `run.mjs`；写 `<组>-<日期>.md` 报告和 tasks；同步 README 和 HANDOFF；
5. 在集成后的主工作区按测试队列重跑该组的专项测试（这一步证明在前一组之上仍然成立，不能代替该组自己的红绿记录），再走完整门禁；
6. 只用 `& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外消息文件>` 提交。该脚本会 `git add -A`，所以主工作区里只能有这一组的改动。禁止普通 `git commit`、`cherry-pick`、`git am` 或任何绕过门禁的方式。

### 4.5 串行依赖

- **B → D → G**：B、D 共用 `App.tsx` 和 `Workbench.tsx`；D、G 共用 `routes/rosters.py`（班表导出）。G 还要改 `routes/ledgers.py` 的统计导出，所以与 F 的实现也要串行。本轮不提前做 D、G。
- **C 的提示文案**：工作台已有的过期提示写着"规则、人员或请假已变化"，没提节假日。C 不改 `Workbench.tsx`；文案补充登记为 AC-D4，由 D 在 B 之后处理。
- **E → 300 秒预算任务**：预算任务要改 `nsched_api/jobs.py` 和 `routes/jobs.py` 的时限上限，排在整个 S21 之后，不与 E 并行。
- **F**：本轮只调查。调查结果交 Claude 做语义决定，然后由主代理写进文档单独提交，F 的实现另行排期。

### 4.6 测试资源队列与门禁顺序

- **代码可以并行写，测试一律排队**：整台机器同一时间只跑一项测试类任务（pytest、Vitest、`tsc`/`vite build`、浏览器验收、求解）。子代理要跑测试时先向主代理申请时段，跑完报告，主代理再放下一个。
- **完整门禁期间**：所有代理停止一切仓库写入（包括各自的 worktree），不跑任何测试、浏览器、构建或求解。
- **集成与提交顺序固定为 B → C → E**（2026-10-25 用户修改：B 撤下待排查，先 C → E，B 之后在 E 提交之上集成）。后一组在前一组已提交的状态上集成和验证；前一组门禁失败时，后一组不插队。
- 每组仍须独立完成"公开入口红灯 → 最小实现 → 绿灯"，一条用例一条用例来，不先写完全部测试再统一实现。没能复现的，只保留保护测试，不改生产代码，并在报告里写明"未复现"。

| 次序 | 内容 | 门禁 |
|---|---|---|
| 0 | R1：本节合同和相关文档修订（只有文档），提交后才建 worktree | 完整门禁 → 受控提交 |
| 1 | B 集成：补丁、接入 `run.mjs`、B 报告、tasks、HANDOFF | 完整门禁 → 受控提交 |
| 2 | C 集成（基于 B 提交）：补丁、接入 `run.mjs`、C 报告；在设计文档中写明 `requests_version` 的含义是"周期输入版本"（AC-C1） | 完整门禁 → 受控提交 |
| 3 | E 集成（基于 C 提交）：补丁、E 报告 | 完整门禁 → 受控提交 |
| 4 | F 调查记录与 Claude 的语义决定（只有文档） | 完整门禁 → 受控提交 |

**2026-10-25 修订 2（用户决定）：分层检查，减少重复的全量门禁。** 上表中 C 及以前的提交已按全量门禁完成。从这里起，按 `AGENTS.md` 的"分层检查"执行，以下顺序替代上表剩余各行：

| 次序 | 内容 | 检查与提交模式 |
|---|---|---|
| G1 | 分层门禁：`commit-checked.sh` 支持 full/focused/docs 三种模式，并配套测试；同步 `AGENTS.md` 和本计划 | 专项：`api:tests/test_commit_gate.py`，外加静态检查 |
| E | 在 G1 之上集成 E（只有 `routes/jobs.py` 和新竞态测试，不改 worker、预算模块和迁移） | 专项：竞态测试、作业 API 回归，外加静态检查 |
| B | 在 E 之上集成 B（保留 `046ba0b` 的选择器修正），接入 `run.mjs`，收录主代理共享夹具 | 专项：导航 7 个用例、选择器 73 项、整合浏览器回归，外加构建和 390px 验收 |
| 收口 | E、B 和文档都稳定后，冻结所有工作区写入，对最终状态串行跑一次完整门禁 | 全量；失败时先定位、做专项修复，再对最终状态重跑一次全量 |

第 4.4 节第 5、6 步和第 4.6 节"每组走完整门禁"的要求，对 G1、E、B 改为上表的专项检查。脚本现在会先暂存全部改动、再检查，检查期间有任何改动就拒绝提交，不再在检查之后 `git add -A`。所有失败记录都保留，包括 S08 网格滚动 p95 33.40ms 那一次超限；不放宽门槛、不删断言、不反复重跑碰绿灯。

### 4.7 停止与边界

- 同一个意外难题，经过两次有证据的诊断或修复尝试仍未解决，就保存证据、停下交回。预期中的 TDD 红灯不算在内。产品语义不明时直接停问，不必凑满两次。
- 不重做 S21A 和 S05，不启动 S06、S09、S11、S12；不改求解预算、依赖和冻结结果；不运行真实模型验收，不清理旧副本；只用合成数据；不连 5432；不读 `D:\LLM\密钥`；不推送、不建 PR。
- 每次提交前跑 `git diff --check` 并检查范围；提交说明写清改了什么、原因、实际验证和未完成项。

### 4.8 F 只读调查的交付

F 阅读以下材料：`api/src/nsched_api/domain/ledgers.py`（`balances`、`window_start`）、`routes/ledgers.py`、`domain/statistics.py`、`api/tests/test_ledgers.py`、S14 spec/plan/tasks/report（S14-Q2/Q3/Q4）、S10 spec（S10-Q8、AC-06）。

对 H1–H4 逐项交回：
- 规格依据，引用条款位置和原句；
- 代码位置和读代码得出的行为；
- 判断：与规格一致、与规格矛盾、规格未定义、读代码无法判断，四选一；
- 疑点；
- 建议的公开 API 测试，写明输入和期望。

注意事项：
- H1、H4 不得默认当成缺陷，尤其不得把"已发布取发布版，未发布取当前版"当作错误。
- F 不决定语义，"规格未定义"的项目交 Claude 决定。
- 本轮的调查结论**不满足 AC-F1**。AC-F1 要求用公开 API 实测，属于后续 F 实现组的任务。

## 5. 后续（本轮不实施）

| 组 | 前置 | 方向 |
|---|---|---|
| D | B 已提交 | 打印状态与 Excel 一致、新打印路由带科室、文件名、AC-D4 过期提示文案 |
| G | D 已提交；若 F 实现也改 `routes/ledgers.py`，两者串行 | `roster.export`／`statistics.export` 审计 |
| F 实现 | Claude 的语义决定已经提交 | 按决定逐项先红后绿或只加保护回归 |
| 300 秒预算 | 整个 S21 完成 | 按[预算任务书](../../plans/2026-10-24-large-team-budget.md) |
