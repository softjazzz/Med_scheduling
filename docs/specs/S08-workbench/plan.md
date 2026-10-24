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

`web/e2e/run.mjs`：
1. 用 `pgcluster` 启动临时数据库，迁移，生成演示数据；
2. 启动 API（uvicorn，提供构建好的前端）和 worker；
3. 用 playwright-core 驱动本机 Chrome（无界面）跑主流程；
4. 收集控制台错误和失败的网络请求；
5. 在 390 像素宽度下检查各页面没有横向溢出；
6. 截图保存到 `web/e2e/out/`（不提交）；
7. 结束时关闭浏览器、API、worker 和数据库，删除临时目录。

## 4. 测试策略

2026-10-24 按[计时测试整改任务书](../../plans/2026-10-24-perf-test-hardening.md)只修订 API AC-01 的预热/采样口径；p95 算法和 300 毫秒门槛不变，20 个样本及所有业务断言保留。辅助函数先红后绿，真实接口三轮复测，完整门禁包含原浏览器验收；不据此完成 AC-09 的 200 人专项验收。见[本轮报告](../../stage-reports/2026-10-24-perf-test-hardening.md)。

- api：每个新接口的 pytest（含即时校验的耗时测试）。
- web：Vitest 测试草稿逻辑（撤销、重做、锁定、合并修改）；TypeScript 严格模式；ESLint。
- 浏览器：上述 e2e，作为 `tools/check` 的一步（需要本机 Chrome）。
