# S21 业务一致性整改实施计划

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

## 4. 后续提交 B–G（本轮不实施）

| 组 | 生产入口与测试文件方向 | 红绿与依赖 |
|---|---|---|
| B | `web/src/App.tsx`、`web/src/pages/Workbench.tsx`；`web/e2e/` 导航用例 | 改格→菜单/历史/周期/科室确认；取消保留、确认丢弃、390px；先 B 再 D |
| C | `api/src/nsched_api/routes/periods.py`、`domain/rosters.py`；`api/tests/test_periods.py`（若实际名称不同先定位） | 保存版本→改假日→versions stale 红；同集合及发布当前快照保护；UI stale |
| D | `web/src/App.tsx`、打印页及工作台打印入口、`api/src/nsched_api/routes/rosters.py` | 发布版水印/第二科室/Excel 文件名红；保留旧路由；在 B 后、G 前 |
| E | `api/src/nsched_api/routes/jobs.py`；`api/tests/` 作业真实事务交错 | 两连接控制 claim/完成与取消的交错，断言终态/版本/审计；不以 sleep 同步 |
| F | `api/src/nsched_api/domain/ledgers.py` 及统计入口；`api/tests/` 台账公开 API | H1–H4 各先对规格；不一致才修、符合则保护、未定义则停问 |
| G | `api/src/nsched_api/routes/rosters.py` 和统计导出实际入口；`api/tests/` | 成功导出审计缺失红，详情无个人信息及失败无记录；在 D 后 |

这些是后续定位方向，不为未读代码伪造测试函数名。执行该组前先补确切入口/命令映射和所需旧切片三件套，随后一个公开行为测试→运行红灯→最小实现→绿灯；不预写全部假设测试再统一实现。

## 5. 并发、停止与提交

- 当前允许两个只读子代理分别核查 A 的入口和 B–G 的规格映射；实现与主文档由主代理统一落盘，不并行改共享文件。
- B/D 共用 `App.tsx`，D/G 共用 `routes/rosters.py`，必须串行。所有性能、浏览器、完整门禁串行，期间所有代理停止写仓库。
- 同一难题最多两次有依据的尝试；保留假设/命令/结果，仍未解决就停下，不通过删断言/放宽阈值/重跑碰绿灯交付。产品语义不明直接停问，不凑满两次。
- 每次提交前用 `git diff --check` 并检查范围。消息文件放仓库外，写明改了什么、原因、实际验证和未完成项，末尾沿用 HANDOFF 的署名规则。
- 唯一提交入口：`& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外消息文件>`。不单独 `git add/commit`，不推送、不建 PR。
