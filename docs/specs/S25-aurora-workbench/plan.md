# S25 实施计划

引用本spec、[architecture 5.2/5.3/8](../../design/architecture.md)、[S08](../S08-workbench/spec.md)、[S21](../S21-consistency-remediation/spec.md)、[S22](../S22-absence-workbench/spec.md)、[S24](../S24-workbench-usability/spec.md)。本轮不改变这些合同。

1. `web/e2e/aurora-workbench.mjs`：复用现有隔离浏览器夹具，以公开API创建合成周期/手工版本。先验外壳（旧构建红），再工作台标签/工具栏/真实交互，最后390px；每一项独立红绿，不批量实现。
2. `web/src/App.tsx`、`main.tsx`、`styles.css`与新增`aurora.css`：保留hash守卫、科室切换及原组件，只改外壳结构、主题和样式。字体放`web/public/fonts`（保留OFL及来源版本），不修改依赖。共享外壳影响其他页，必须跑S24表格和导航回归。
3. `Workbench.tsx`、`RosterGrid.tsx`：只增加布局语义、标签容器/样式，不改状态机/回调/虚拟化；合计来自原validation。班种色作用于内层标签，原gridcell标记保留。
4. 新验收接入`web/e2e/run.mjs`。用已有S24合计、S21导航/打印、S22修复、grid-200验证现有功能；不因实现改颜色而重写业务期望值。
5. 目标开发串行构建/测试，日志保存仓库外。完成报告、索引/HANDOFF与设计补充同步后冻结全部写入，通过默认`commit-checked.sh -F <仓库外消息>`一次完整门禁提交。不推送。

2026-11-16用户补充授权：F盘不可见，但D盘已有`DSH-Ubuntu-D`。为`tools/check.ps1`增加显式发行版环境变量（保留旧默认值），在`api/tests/test_commit_gate.py`补公开PowerShell脚本的参数/步骤/失败测试。仅外部命令用受控命令边界记录，真实完整门禁仍运行全部实际工具；不引入跳过选项。本轮全量显式使用`NSCHED_WSL_DISTRO=DSH-Ubuntu-D`。

视觉目标是生成的修正版`exec-eb2532b4-f405-4d3a-9209-5229fa873fed.png`，随规格保存。最终截图放仓库外；与目标比较配色、层次、侧栏和网格，不能将截图或构建成功当作交互验收。

视觉校正按AC-08先断言真实浏览器元素位置和尺寸，再重排现有组件，串行验证桌面、390px和虚拟列表。
