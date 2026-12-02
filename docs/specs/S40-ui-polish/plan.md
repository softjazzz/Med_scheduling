# S40 实施计划

引用本 spec、[S25](../S25-aurora-workbench/spec.md)、[S08](../S08-workbench/spec.md)、[S34](../S34-batch-edit-swimlanes-dept-dashboard/spec.md)、[S35](../S35-requests-open-shifts-mobile-h5/spec.md)、[architecture 5.2/5.3](../../design/architecture.md)。不改变这些切片的业务合同。

1. **阶段 1（已提交 `ec4e8aa`）**：`tokens.css` 新建；`aurora.css` 合并重复外壳块并引用 token；`main.tsx` 补 `ConfigProvider` 组件 token；`App.tsx` 顶栏快捷入口分组；`Login.tsx` + `shell.css` 重做登录页。
2. **阶段 2**：新增 `web/e2e/s40-ui-polish.mjs`（复用 `browser-fixture.mjs`，公开 API 造合成周期），先对 AC-03/04/05 写断言并在阶段 1 构建上跑红，再最小实现转绿。
   - `Workbench.tsx`：只把 `.period-toolbar` 内现有元素包进 `.command-group`（`role="group"`），按 AC-03 规则切换主按钮 `type`；不动回调、权限与禁用条件。
   - `RosterGrid.tsx`：单元格追加 `weekend`/`holiday` 类名，不改虚拟化、memo 与回调。
   - `aurora.css`：命令组分隔、状态语义色、网格周末列、浮层层级。
3. **阶段 3**：`styles.css`/新建 `pages.css` 为 `.page` 统一页头、筛选栏、卡片、表格；看板指标卡。逐页 1440/390 实景核对。
4. **阶段 4**：先写 `web/e2e/s40-mobile.mjs` 并在阶段 3 构建上跑红。`styles.css` 的 `.mobile-*` 规则移到新建 `mobile.css` 并改用 token；`MobilePortal.tsx` 外包一层局部 `ConfigProvider`（只改 Button/Select/Input/DatePicker 的控件高度），底部导航加 `aria-current`；数据加载、权限与回调不动。S35、S36、S37 回归。
5. 每阶段：typecheck、单测、构建、LF 检查；真实浏览器跑 `aurora-workbench.mjs`、`grid-200.mjs`、`s40-ui-polish.mjs` 及受影响切片。提交按 AGENTS.md 用 `tools/commit-checked.sh --mode focused`，最终集成后跑一次默认全量门禁。

## 过程记录

- 阶段 1 提交 `ec4e8aa` 是直接 `git commit`，**没有经过 `commit-checked.sh`**，当时也未补规格（读到 AGENTS.md 之前）。实际运行过的只有 typecheck、Vitest 70 项、构建和登录页浏览器目测；本规格为事后补记。阶段 1 的浏览器回归在阶段 2 开始前补跑，结果记入 tasks。
