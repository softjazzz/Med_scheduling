# S22 护士长缺岗修复工作台 — 实施计划

引用：[系统架构](../../design/architecture.md) 4.1、5.2、5.3、7、8；[S08 工作台](../S08-workbench/plan.md)、[S10 发布与变更](../S10-publish-change/plan.md)、[S21 一致性整改](../S21-consistency-remediation/spec.md)。本文只写本切片增量。

## 1. 前端结构

新增 `web/src/components/AbsenceWorkbench.tsx`，由 `Workbench.tsx` 在当前周期班表就绪时挂载。组件接收周期、人员、班种、公开 API 基路径和刷新回调，自行加载已发布版本，不读取正在查看的历史版作为修复基线。

组件状态分为：

1. `draft`：人员、开始日、结束日；任何非空选择向工作台报告未保存状态。
2. `preview`：逐个受影响工作班的服务端顶班候选及响应版本。
3. `repairJob`：真实作业的 queued/running/terminal 状态、repair 基线和 diff。
4. `candidate`：候选版本、差异与过期标记。

`Workbench.tsx` 把班表草稿 dirty 与缺岗表单 dirty 合并后交给现有 `setUnsaved`、`confirmLeave` 和 `beforeunload`，保持 S21 的单一导航保护。普通生成作业与 repair 作业分开显示，避免把 repair 误标为“生成班表”。

## 2. 类型与数据流

在 `web/src/api/types.ts` 增加：

- `Job.kind`、`Job.repair`、`Job.diff`；
- `RepairContext`、`RepairDiff`；
- `CoverCandidate`、`CoverCandidatesResponse`。

数据流：

```text
已发布版本 → 选人/日期 → 读取区间内原工作班
  → 每班 GET cover-candidates（仅展示服务端答案）
  → 确认 POST repairs（写请假＋创建真实作业）
  → GET solve-jobs/{id} 轮询
  → infeasible：诊断且无版本
  → 可行：候选版本＋真实 diff（仍未生效）
  → 明确确认 POST publish(expected_version=当前班表头, version=candidate)
  → 服务端重新校验/CAS → 刷新周期和版本并切到新发布版
```

所有写请求继续由现有 API 客户端携带新的幂等键；界面通过 pending/active 状态阻止同一次操作的重复点击。CAS 冲突不自动换版本重试。

集成核对：`repair.base_version` 用于确认已发布基线和服务端变更授权；发布接口的 `expected_version` 用当前班表头（`period.roster_version`），不能混为一个版本号。已有未发布草案时用真实worker生成候选，公开发布验收这个区别。

## 3. 错误、取消和过期

- 表单错误在请求前显示，服务端错误使用 `ApiError.display`；`PUBLISH_BLOCKED` 显示违规明细。
- 取消调用现有作业取消端点。queued 直接 cancelled；running 显示 cancel_requested，继续轮询到终态。
- 顶班预览返回的 `version`、repair 的 `base_version` 必须等于组件所持有的已发布版本；否则标记过期并禁用后续动作。
- 周期发布版本变化、409 `VERSION_CONFLICT` 或候选版本不存在时，保留说明但禁止发布，要求关闭后从最新已发布版本重新开始。
- 关闭有未提交表单的流程时先确认；作业一旦创建，请假已写入，不把它伪装成可本地撤销的草稿。

## 4. 真实浏览器验收

新增独立 `web/e2e/absence-workbench.mjs` 和本组专用 fixture；不改公共 `run.mjs`、公共浏览器夹具或 `tools/dev/e2e_env.py`。fixture 使用临时 PostgreSQL、合成账号、本机 Chrome、API 和真实 worker。规则/人员/周期/已发布班表都通过公开 API 配置或写入；只有临时环境启动由 fixture 负责。

竖切顺序：

1. 入口、表单、未保存保护与护士只读红→绿。
2. 顶班预览红→绿。
3. repair 作业、真实 worker、差异与“候选未生效”红→绿。
4. 发布取消/确认、API 回读红→绿。
5. queued 取消、无解、基线过期/冲突、重复点击红→绿。
6. 390px、控制台和网络检查。

专项命令由测试时段协调后串行执行；子树不运行 `tools/check*`、`commit-checked.sh`，不提交或推送。最终接入公共 `run.mjs`、共享夹具及完整门禁由集成负责人完成。

## 5. 交回

集成审查另见[增量计划](../../plans/2026-10-27-s22-integration.md)；原子树红绿证据保留，集成中新发现的问题先独立复现，不将保护回归追认为历史红灯。

在仓库外 `D:\LLM\nsched-agent-handoffs\2026-10-27\B-output` 生成：

- `base.txt`：基线 `594767671976eb6a22e4bfdee44133e4065cdf2c`；
- 原生 Git 生成的 staged binary patch；
- `redgreen.log`：每次红/绿/回归命令、时间、退出码和未运行项；
- `report-draft.md`：AC→证据、改动、风险、清理和集成说明。
