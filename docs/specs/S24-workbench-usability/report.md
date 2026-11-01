# S24 完成报告

日期：2026-11-01。执行：Claude。分支 `codex/s24-frontend-usability`（基于 main `c69b470`），规格提交 `0236ce3`。红绿日志在仓库外 `D:\LLM\nsched-agent-handoffs\2026-11-01\S24\`。

## 1. 改了什么

- **服务端合计**：即时校验 `POST …/rosters/validate` 多返回 `day_counts`（每天每个上班类班种的人数）和 `staff_totals`（每人夜班数、计入工时）。每人合计直接调用质量报告的同一个函数（`quality.staff_stats`，由 `_staff_stats` 改名公开），口径一致。草案里不是班种的代码不计入合计。
- **网格合计**：排班表右侧固定"夜班""工时"两列，底部固定每个上班类班种一行"人数"。数字只来自最近一次校验返回；新校验在路上时显示"…"，不拿旧数冒充；某天某班种人数不够时，按服务端违规标红。
- **手机表格**：390px 下表头和短文字不再折成一字一行，表格在自己的框里左右滑动；规则名称列允许换行（最小 240px）。另给统计页期初表、历史导入预览表、人员导入错误表补了横向滚动。
- **规则表单**：从空白新增规则时，选好类型后先不显示红字；改动任一字段或点"保存"后，服务端的问题照常显示。修改已有规则、从 AI 提议或历史规律带入的规则不变。

## 2. 验收对照

| AC | 测试 | 结果 |
|---|---|---|
| AC-01 每日人数 | `api/tests/test_workbench_api.py::test_validation_returns_server_totals` | 红（`KeyError: 'day_counts'`）→ 绿 |
| AC-02 每人合计、性能 | 同上；`test_validation_is_fast_at_100_staff` | 绿；100 人 × 31 天 p95 65ms（门槛 300ms 未改） |
| AC-03 网格合计显示 | `web/src/components/gridTotals.test.ts`（4 项）；`web/e2e/s24-usability.mjs totals` | 单元红（模块缺失）→ 绿；浏览器旧构建红 → 新构建绿：初始和改一格后，底部人数、右侧合计、标红日期都和服务端响应逐项一致 |
| AC-04 手机表格 | `s24-usability.mjs tables` | 旧样式红（390px 人员页表头折行）→ 绿：390 与 1440 两种宽度，人员、班种、规则、统计四页 |
| AC-05 规则表单 | `s24-usability.mjs rule-form`；`run.mjs` 的 S13 规则编辑器用例 | 旧构建红（首开 1 个红字段、1 个红提示框）→ 绿；S13"缺理由先提示、保存被拒、补理由后保存"仍通过 |
| AC-06 不退化 | `node web/e2e/run.mjs`（含 S08/S13/S21/S22 全部浏览器验收和 S24） | **E2E PASSED (499 checks)**，此前为 447 项；S22 套件 63 项通过 |

## 3. 实际运行的命令和结果

- API：`uv run pytest tests/test_workbench_api.py tests/test_quality_explain.py tests/test_changes.py tests/test_publishing.py tests/test_ledgers.py -q` → 29 passed。`ruff check`、`ruff format --check`、`pyright` → 0 问题（`workbench.py` 一行超长，ruff format 后通过；格式化只改换行，重新跑了 `test_workbench_api.py` 7 passed）。
- Web：`tsc -b` 通过；`vitest run` 12 passed；`npm run build` 通过。
- 浏览器：`node e2e/s24-usability.mjs` → 52 checks 通过；`node e2e/run.mjs` → 499 checks 通过（第三次完整运行）。
- 提交用专项模式，实际范围以提交说明的 `Check-Scope`/`Check-Run` 为准。**没有跑全量门禁**（engine、harness 未跑）。

## 4. 过程中的失败（如实记录）

1. 第一版每人合计在草案含非班种代码时报 500，被既有 `test_instant_validation` 拦下，改为只统计已知班种。
2. 表格测量第一版把 antd 隐藏的测量行、标签的边框、单元格内按设计分两行的内容都算成"折行"，属于测量误差；改为按每段文字的实际行数判断，并在旧样式上复核仍为红。
3. 统计页 390px 报页面横向溢出 194px，查明是测试打开的日期面板没关（面板本身比手机宽），测试里先关面板再测。这个日期面板在手机上会超出屏幕，属于真实的小问题，本批未修。
4. 第一次完整浏览器运行失败：规则表单第一版按"逐字段显示、保存前前端拦截"实现，与 S13 AC-07/AC-12 冲突。先修订 S24 规格（spec 第 5 节），再改实现。
5. 第二次完整运行失败：S24 用例在整套里抓到了上一个套件留下的 2099 年周期的校验响应。改为只等本周期的校验，并等底部显示本周期数据后再比较。第三次完整运行通过。

## 5. 未完成项

- 走查中的第 4 个主要问题：人员页不能单独修改一个人，仍只能整表导入。
- 次要问题：没有上手引导；工作台顶部状态用词偏技术、模式切换不像按钮；请假页没有日历视图；登录需粘贴令牌；页面加载时会闪空白提示；"夜下"和"休息"颜色接近；手机上日期范围面板超出屏幕。
- 未在真实护士长身上验证；数据全部为合成数据。

## 6. 风险

- 校验接口每次多算一遍每人合计，100 人时 p95 65ms，200 人未单独测；S08 的 200 人浏览器验收在完整浏览器运行中通过。
- 网格底部人数行占用约 78px 高度，同屏可见人数比以前少两三行。
- `grid-200.mjs` 的就绪判断从 `aria-rowcount` 改为 `data-staff-rows`（网格新增人数行后 `aria-rowcount` 如实变大），断言和门槛没有改。

## 7. 环境清理

走查和每次浏览器验收都使用临时 PostgreSQL 实例（不是 5432），结束后已停止并删除。走查截图在会话临时目录，不在仓库内。
