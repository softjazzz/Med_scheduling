# S08 护士长工作台 — 实施计划

引用：[系统架构](../../design/architecture.md) 第 2、4、5.2 节。本文只写本切片的增量。

## 1. 服务端（api）

| 接口 | 说明 |
|---|---|
| `POST /wards/{w}/periods/{p}/rosters/validate` | `{base_version, cells}` → 硬违规、按格子汇总的标记、软规则违反量。用当前配置组装快照（不含锁定），调用引擎 `evaluate`。不写库，不需要幂等键 |
| `POST /wards/{w}/periods/{p}/rosters` | `{expected_version, cells, locks, note}` → 新的手工版本。存一份当前快照作为该版本的输入（质量报告、解释都用它），计算格子来源，CAS 移动当前版本指针 |
| `GET /wards/{w}/periods/{p}/rosters/{a}/diff/{b}` | 引擎 `diff()` |
| `GET /wards/{w}/periods/{p}/rosters/{v}/export.xlsx` | openpyxl 生成；姓名来自人员表（只在导出和界面中出现） |
| 生成作业 | 快照的 `fixed` 来自当前版本的锁定格子 |
| 静态文件 | 设置 `NSCHED_WEB_DIST` 时，API 在 `/` 提供前端构建产物，单一端口，便于浏览器测试和试点部署 |

## 2. 前端（web/）

```text
web/
  package.json            依赖精确锁定（package-lock.json）
  vite.config.ts          开发时代理 /api 到 8000
  src/
    api/client.ts         fetch 封装：令牌、幂等键、problem+json 错误
    api/types.ts          响应类型（S08-Q8：手写，集中一处）
    state/draft.ts        草稿：格子修改、撤销 / 重做、锁定（纯函数，Vitest 测试）
    pages/                Login、Workbench（网格、生成、结果、版本、统计）、Config（人员、班种、规则）
    components/RosterGrid.tsx   虚拟滚动网格（@tanstack/react-virtual）
  e2e/                    浏览器测试（playwright-core + 本机 Chrome，不下载浏览器）
```

- **组件库**：Ant Design（中文 B 端组件、`zh_CN` 语言包）。网格自己实现：用 CSS sticky 固定首列和表头，用 `@tanstack/react-virtual` 做行虚拟化。不使用 TanStack Table，网格只有"人员 × 日期"一种形态，用不上它的排序和分组。
- **校验节流**：每次修改后，与上一次请求合并，在 150 毫秒内发出校验请求；只采用最新一次请求的结果，较早的响应丢弃。
- **服务端为准**：前端不计算违规、统计或解释，只展示服务端结果（AC-19）。

## 3. 浏览器测试

2026-10-24 AC-09 补验收沿用[收口整改任务书 §3](../../plans/2026-10-24-s18-closure-and-remediation.md)，在本地 `codex/s21-consistency-remediation` 上实施（基于已整合实验及计时整改的 `8a95f82`，不回退到早期 R0）：

- `web/e2e/grid-200.mjs` 接入 `run.mjs`，也通过现有 `browser-fixture.mjs` 单独运行；沿用临时 PG/API/真实 Chrome 的创建与 finally 清理，专项不启动求解 worker。
- `tools/dev/e2e_env.py` 只准备独立空科室/合成账号及生成器导出的人员 Excel、班种 JSON；人员一律经公开导入接口入库，31 天构造班表经公开手工保存/回读接口，不创建求解作业。与原 30 人主流程隔离，不改其规则和数据。
- 在同一空科室先导入 30 人并测桌面/窄屏，再按工号更新/扩展至 200 人并在另一个 31 天周期保存构造班表，测桌面/窄屏；四个独立浏览器 context，实际登录，不模拟 API 或前端结果。
- 初始绘制探针在导航前安装，只观测 ResourceTiming/DOM/rAF；滚动观测 DOM 上限、全部帧间隔、long task、末行及 sticky 坐标，不读取 React/虚拟化内部对象。保存完整原始指标和截图，不调整运行前固定的判据。
- 测试前置诊断：首轮/诊断轮 30 人窄屏的初始校验标签使状态栏 22→48px，容器/表头同时下移 26px，header 与容器间距始终 1px、页面 scrollY=0，不是 sticky 脱离。首次绘制探针保持不变；独立滚动测量在实际“当前违规”标签就绪后开始，不以 sleep/重试/删帧处理初始化。保留失败指标及截图，不修改任何数值判据或生产 UI。
- 补验收直接通过时如实记录，不制造生产红灯；若达不到判据则保留失败，先诊断，不改判据。生产修补与补验收按任务书区分，必要时另立修复提交。
- 首轮执行阻断（历史）：完整门禁曾在 200 人首次加载后等待校验标签时失败，按[首轮报告 §5](grid-200-2026-10-24.md#5-完整门禁与提交凭据)交回；随后用户授权专项定位，夹具背压及性能红绿见[后续完成报告](first-load-2026-10-24.md)。标签就绪条件、超时及数值门槛未删除/放宽；本轮不进入 S21。

`web/e2e/run.mjs`：
1. 用 `pgcluster` 启动临时数据库，迁移，生成演示数据；
2. 启动 API（uvicorn，提供构建好的前端）和 worker；
3. 用 playwright-core 驱动本机 Chrome（无界面）跑主流程；
4. 收集控制台错误和失败的网络请求；
5. 在 390 像素宽度下检查各页面没有横向溢出；
6. 截图保存到 `web/e2e/out/`（不提交）；
7. 结束时关闭浏览器、API、worker 和数据库，删除临时目录。

## 4. 测试策略

2026-10-24 用户要求继续专项定位首次加载异常：保留上一轮所有失败，先建立可控反馈，不靠多次全门禁取绿灯。沿用公开 API/真实 Chrome 边界，使用已有 30 人夹具公开保存构造版本，逐项改变真实 HTTP 响应交付先后（人员/班种/周期/版本目录/班表/质量）；`route.fetch` 请求真实私有 API 后仅等待放行，`route.fulfill({response})` 原样交付，不改业务内容。每个用例是不同交付顺序，不对同一失败重试。若仍不能复现，再做针对性加载/校验生命周期观测并明确证据边界；最小失败例固定为浏览器回归，观察红灯后才做生产修复。修复后重新完成四组 200 人补验收，最后冻结仓库运行受控完整门禁/提交，不推送。

实际定位更新：51 个原生加载会话捕获班表请求及后续刷新均挂起，页面前台且 React 没有收到班表；`fixture-output.mjs` 用 24 次真实只读请求、每次 8KiB 合成 query 产生有限日志，两个入口均在第 10 次请求超时。仅消费专项 API stdout 后 24/24 通过，定位为夹具未消费日志管道导致事件循环阻塞，不是生产状态竞态。永久修补只调整两种夹具的 stdio：环境进程明确捕获 stdout 首行，其他 stdout 显式 ignore；stderr 必须消费。保留同一有界 HTTP 回归并接入默认整合入口，移除临时生命周期标记，保留请求发起/返回诊断。无需更改 `Workbench.tsx` 或 API/引擎生产代码。

加载修补后的独立性能红灯：未采样的整合验收中 200 人桌面 p95=50.3ms（阈值33ms）、max=66.9ms、6个长任务；保留全部原样样本。CPU采样再次p95=33.4ms失败（采样成绩不作验收），映射出 `RosterGrid.tsx` 的整行/单元格 map、React `updateProperties` 与布局读取为主要热路径。先保留失败，再仅将原样行 JSX 提取为 memo 行组件：滚动时保留行的 `GridProps`/人员/位置引用不变可跳过重复构造；业务状态更新仍按完整 props 对象使行失效，不写自定义比较器，不改变 DOM、overscan、点击/锁定/标记语义。之后运行原量化验收及业务整合入口，不删布局采样或放宽任何帧率判据。

2026-10-24 按[计时测试整改任务书](../../plans/2026-10-24-perf-test-hardening.md)只修订 API AC-01 的预热/采样口径；p95 算法和 300 毫秒门槛不变，20 个样本及所有业务断言保留。辅助函数先红后绿，真实接口三轮复测，完整门禁包含原浏览器验收；不据此完成 AC-09 的 200 人专项验收。见[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。

- api：每个新接口的 pytest（含即时校验的耗时测试）。
- web：Vitest 测试草稿逻辑（撤销、重做、锁定、合并修改）；TypeScript 严格模式；ESLint。
- 浏览器：上述 e2e，作为 `tools/check` 的一步（需要本机 Chrome）。
