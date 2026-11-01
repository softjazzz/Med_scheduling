# S24 实施计划

引用：本 spec；[架构 5.2 手工修改与即时校验](../../design/architecture.md)；S08 spec AC-01/AC-09/AC-21；S13 规则编辑器。只写本切片增量。

## 文件和步骤

1. **服务端合计（AC-01、AC-02）**
   - 测试：`api/tests/test_workbench_api.py` 新增用例，先红。
   - 实现：`api/src/nsched_api/domain/workbench.py::validation` 增加 `day_counts`、`staff_totals`。每人合计复用 `domain/quality.py` 的人员统计函数（改成可导入的公开名称，质量报告继续调用同一函数），保证口径一致。上班类班种取 `ProblemIndex.work_codes`。
   - 性能：沿用 `test_validation_is_fast_at_100_staff`，门槛不变。
2. **网格合计（AC-03）**
   - 类型：`web/src/api/types.ts` 的 `Validation` 增加两个字段。
   - 组件：`web/src/components/RosterGrid.tsx` 增加右侧两列和底部每日人数行（粘性定位，随网格滚动保持可见），数据通过 props 传入；不在前端计数。`pages/Workbench.tsx` 传入校验结果和"校验中"状态。
   - 单元测试：`web/src/components/` 下用 Vitest 渲染网格，断言显示的是 props 中服务端数值、校验中显示更新中、覆盖违规日标红。
   - 浏览器验收：新增 `web/e2e/s24-usability.mjs`，接入 `run.mjs`；改一个格子，等待校验返回，核对底部人数和右侧合计与服务端响应一致。
3. **手机表格（AC-04）**
   - 样式：`web/src/styles.css` 窄屏规则，表头和短文字单元格不换行；规则表首列设最小宽度并允许换行。
   - 浏览器验收：同一脚本在 390×844 和 1440×900 下逐页测量表头行数、短单元格行数、页面 `scrollWidth`。
4. **规则表单（AC-05）**
   - 组件：`web/src/components/rule-editor/RuleEditor.tsx` 记录"已改过的字段"和"已尝试保存"；新增规则时只对这些字段显示错误，顶部说明框此前用 info 样式。修改已有规则时保持立即显示。保存前若最近一次校验无效，不发送保存请求并显示全部错误。
   - 浏览器验收：同一脚本覆盖首开无红、改坏后显红、直接保存显示全部错误且规则数不变、修改已有规则仍立即显示。
5. **收尾（AC-06）**：相关 API 测试、Web 单元、构建、浏览器全量脚本（`run.mjs` 已包含既有验收）串行运行；专项模式受控提交，`--focus` 列出上述测试文件。文档、HANDOFF、索引、完成报告同步。

## 方案取舍

- 合计放进即时校验而不是质量报告：质量报告只针对已保存版本，护士长改格子时需要立即看到变化；校验本来就在每次修改后调用，加计数只是同一份班表上的简单统计。
- 不用前端自己数格子：constitution 3.1 要求指标以服务端为准；即使计数很简单，也保持单一来源，避免以后口径（如跨日班、只计在岗人员）分叉。
- 表格不改为手机卡片列表：改动面大，且护士长主要在电脑上操作；本批只保证手机上能读。

## 执行记录

2026-11-01，Claude。红绿日志在仓库外 `D:\LLM\nsched-agent-handoffs\2026-11-01\S24\`。

- 计划第 2 步原写"用 Vitest 渲染网格"。项目没有 DOM 测试依赖，加依赖需要单独提交，所以改为把显示逻辑抽到纯函数 `components/gridTotals.ts` 做单元测试，渲染由浏览器验收覆盖。
- 规则表单第一版按逐字段显示实现，与 S13 既有验收冲突，已按 spec 第 5 节修订。
- 结果见 [tasks](tasks.md) 与[完成报告](report.md)。
