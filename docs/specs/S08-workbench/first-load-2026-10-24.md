# S08 收口：首次加载专项定位与 200 人网格验收

日期：2026-10-24（America/Chicago）；基线 `8a95f8257a5885bfab328d6e7669c26d739ce3d2`。
分支 `codex/s21-consistency-remediation`，目录仍为 `D:\LLM\nurse-scheduling`。
依据[收口任务书 §3](../../plans/2026-10-24-s18-closure-and-remediation.md)及用户随后“专项定位、先复现再修”的授权。

## 1. 结论

确认并分别修复两项问题，未通过反复重跑挑选成功批次，也未改任何验收数值：

1. **首次加载阻塞来自测试夹具输出背压。** 两个入口都给 API 建立 stdout 管道却无人读取，
   Uvicorn 写满访问日志管道后阻塞响应。不是已经证明的 React 状态竞态，不需要改工作台加载逻辑。
2. **随后确有滚动性能红灯。** 可见行在滚动时反复构造单元格，修补为 memo 行；
   不变行可以复用，数据/锁定/标记/选择变化仍以完整 props 对象使缓存失效。

最终专项 **40 项**及整合浏览器 **175 项**通过；编辑、撤销重做、锁定、违规、来源和版本对比原检查均保留。
完整门禁不是以上结果的同义词：只以第 6 节所列**受控成功提交和日志**为凭据，不预填尚未运行的数字。
旧[补验收报告](grid-200-2026-10-24.md)和全部失败样本仍保留，本文替代其“尚未定位”的当前状态判断。

## 2. 加载异常：由偶发症状缩成可控红灯

先用 7 种真实响应交付顺序检查人员/班种/周期/版本目录/班表/质量的先后关系，
再加生命周期观测、4 倍 CPU 降速及相同的 200 人空规则夹具/首绘探针。
这些用例未复现，不冒称修复或生产红灯；临时诊断已归档到仓库外。

改为最多 100 个独立原生加载会话（桌面与 390px 交替，首次失败停止）后，
第 **51** 个会话真实失败：班表 GET 已发出，无响应；30 秒后的后台提议刷新也不再返回。
页面 visible/focused，React 轨迹只有 roster-start、没有 roster-response，不是先收到班表又清空状态。
[失败原始请求/生命周期片段](grid-200-2026-10-24/pipe-blocked-load.json)保留 50 个先前通过及首次失败的来源 SHA256。

据此提出并验证三个候选：日志管道阻塞、数据库等待、Chromium 调度。
最小化到 **不经过浏览器**的真实 Node HTTP 请求：
`fixture-output.mjs` 对已就绪私有 API 连续读 24 次 periods，
每次只加一个被 FastAPI 忽略的 8KiB 合成 query 参数，使真实访问日志总量 >192KiB。
每次检查 200 和真实数组响应；1500ms 只是该有界死锁探针的保护，不是新的产品延迟承诺。
参数不含令牌、姓名或业务内容，日志只打印序号/状态，不打印 query/认证头。

| 步骤 | 实际结果 | 唯一修补/结论 |
|---|---|---|
| 专项夹具，原代码 | 前 9 次 200，第 10 次 TimeoutError | HTTP 自身也挂起，排除仅由 Chromium/React 引起 |
| 专项夹具，单变量对照 | 24/24 为 200 | **只增加 `apiServer.stdout.resume()`**；未改 API、数据库、请求、超时、前端构建 |
| 整合入口，原输出策略 | 前 9 次 200，第 10 次超时，E2E FAILED | 同一个最小回归在第二入口也为红灯，未运行原业务流程 |
| 永久输出策略，专项入口 | 24/24 为 200 | 非协议 stdout 显式 ignore，环境 JSON 明确 capture；stderr 消费 |
| 加载复测，永久策略 | 100/100 同时出现网格与初始校验标签 | [逐次摘要与完整数据 SHA256](grid-200-2026-10-24/pipe-fixed-loads-summary.json)，不是代替 S08/全门禁的成绩 |

永久改动在 `browser-fixture.mjs` 和 `run.mjs` 的子进程启动边界；
`captureStdout=true` 只用于环境进程，首行 JSON 仍只在内存读取，**不落地、不打印其中的令牌**。
主入口原 stderr 消费/verbose 行为保留，专项入口补上 stderr 消费；worker stdout 同样不再留无人读取的管道。
不使用 `--no-access-log`，不改应用/生产日志配置，也不改变数据库审计。

该机制解释两类旧表现：容量耗尽时卡在班表响应，网格为空；卡在校验响应，则没有“当前违规”标签。
旧首轮只采集 response，不能逐条反推其 POST 是否发出；不追溯断言每一次历史超时都必然同源。
本轮已关闭的是通过两个入口单变量红绿确认的输出背压缺陷，原 UI 等候上限和失败阻断仍保留。

## 3. 性能红灯与最小行缓存修补

管道修好后的首次整合并非直接通过：200/1440 的 p95 **50.3ms**、max **66.9ms**，
6 个 >50ms long task；[原始失败数据](grid-200-2026-10-24/performance-red.json)包含全部帧和请求，未过滤。

只对滚动阶段采样，使用诊断构建 `npm run build -- --sourcemap` 和 `node e2e/grid-200.mjs --profile`。
采样轮本身 p95=33.4ms 仍失败，**不作为正式验收**。
[CPU 摘要](grid-200-2026-10-24/profile-summary.json)及完整 profile 的 SHA256 保留：
单一调用路径样本包括单元格 map 83.485ms、React updateProperties 51.748ms，
测试 layout() 下 getBoundingClientRect 264.171ms；不能把这些抽样数解释为精确墙钟分摊。
源码映射定位的是基线 `RosterGrid.tsx:108/86`，不是新文件相同行号；完整原 map 被后续常规构建覆盖，映射摘要保留。

将原样行 JSX 提为 memo `VirtualRow`，传完整 `GridProps`、人员对象和固定位置/宽度：
滚动仅改变可见范围时，保留行不必重复创建 31 个单元格；父层业务 props 更新仍使行重绘。
没有自定义“忽略某字段”的比较器，没有减小 overscan 或修改网格结构/样式/单元格处理。
首次专项复验 40 项通过：200/1440 p95=18.3ms、max=18.8ms、long task=0，
[原样数据](grid-200-2026-10-24/performance-green-focused.json)。
随后再跑整合业务入口 175 项通过，覆盖缓存之后的真实修改/撤销/锁定/违规等行为。

## 4. 最终整合量化结果与 AC

[完整精度帧/DOM/坐标/末行数据](grid-200-2026-10-24/completed-browser.json)，四组为同一次最终整合运行：

| 人数 / 宽度 | 首绘 ms | 最大行 DOM | rAF p95 / max ms | >50ms long task |
|---|---:|---:|---:|---:|
| 30 / 1440 | 82.30 | 30 | 18.10 / 18.10 | 0 |
| 30 / 390 | 77.20 | 29 | 18.00 / 18.00 | 0 |
| 200 / 1440 | 83.70 | 33 | 18.10 / 18.50 | 0 |
| 200 / 390 | 86.80 | 30 | 18.10 / 18.20 | 0 |

四组均达到底部及水平最右边界，末行可完整显示，末行内容与公开 API 回读一致；
sticky 前后坐标相等、命中测试通过；两组 390px 页面溢出均 0px，console/network errors 均 0。
截图已人工查看，保存在 Temp 下 `nsched-s08-output-20261024-final-browser-evidence/`：
桌面 SHA256 `1f3cbf2a264b0c2c63cc801bb63b137d4f6e5a210e5c8505d351d4ea52df66c6`，
390px SHA256 `2356abf23bc0b6d462120ddeeb2b23ad29ff24728811dc1ba0da3a6b5ec7afab`。
这两张截图与行缓存前既有成功截图的哈希相同，不借缓存改变显示内容。

| AC | 证据 |
|---|---|
| AC-09 | 原 40 项量化补验收；固定 2s/40行/33ms/100ms 判据，全部帧保留 |
| AC-10/11/12/13 | 原整合业务检查仍验证修改、撤销/重做、标记、锁定、来源/依据、版本差异 |
| AC-19 | 公开导入与手工保存/回读；网格验收无求解作业，校验/统计来自 API |
| AC-20 | 日志容量回归 1 项＋原 134 项＋网格 40 项＝175；无自动重试/排除/跳过 |
| AC-21 | 30/200 人均做 390px 行数、末行、sticky、真实水平滚动及无页面溢出检查 |

## 5. 命令和完整证据索引

在 web 目录运行（全部串行，浏览器运行中不编辑仓库）：

```powershell
node e2e/fixture-output.mjs
node e2e/run.mjs
npm run build -- --sourcemap
node e2e/grid-200.mjs --profile
npm run build
node e2e/grid-200.mjs
node e2e/run.mjs
```

`node` 为 `C:/Program Files/nodejs/node.exe`。上方同一命令的红/绿属于不同已说明代码阶段，
不是自动重试后丢弃失败；最终构建为常规无采样构建。
JS 语法检查、TypeScript/构建、`git diff --check` 均已实际通过。
临时 `e2e/initial-load.mjs` 的交付顺序/CPU/最多100会话诊断已归档到
`C:/Users/Coldplay/AppData/Local/Temp/nsched-s08-initial-load-final-20261024.mjs`，
最终复测命令为 `node <该路径> --native100`；该探针不进入默认门禁。
临时 Workbench 生命周期标记已移除，`Workbench.tsx` 对基线无差异。
默认门禁保留快速、可控、真实 HTTP 的 `fixture-output.mjs`，不是慢速随机打开来碰绿灯。

原始日志在 `C:/Users/Coldplay/AppData/Local/Temp/`，下表前缀分别追加 `.stdout.log` / `.stderr.log`：

| 阶段 | 日志前缀 | 实际结果 |
|---|---|---|
| 交付顺序/临时生命周期/CPU诊断 | `nsched-s08-load-order-20261024-{probe1,trace1,cpu4,grid200-probe,grid200-cpu4,integrated-trace1}` | 未复现，不能算修复 |
| 首次捕获加载失败 | `nsched-s08-load-order-20261024-native100` | 第51个失败，即停止 |
| 专项输出红/单变量绿/永久策略绿 | `nsched-s08-output-20261024-{red,green,policy-green}` | 9/24后超时；24/24；24/24 |
| 整合输出红灯 | `nsched-s08-output-20261024-main-red` | 第10个HTTP超时，未进入原业务流程 |
| 100会话加载复验 | `nsched-s08-output-20261024-native100-fixed` | 100/100，无失败 |
| 管道修补后性能失败 | `nsched-s08-output-20261024-main-green` | **失败**；文件名是当时意图，不是实际结论，p95=50.3ms |
| 采样诊断/行缓存后专项 | `nsched-s08-scroll-20261024-{profile,memo-green}` | 采样失败33.4ms；常规40项通过 |
| 最终常规整合 | `nsched-s08-output-20261024-final-browser` | 175 项通过 |

## 6. 完整门禁、提交与范围

只有如下脚本完整检查通过才创建本次提交：

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F C:/Users/Coldplay/AppData/Local/Temp/nsched-s08-completion-20261024-commit.txt
```

门禁日志：`C:/Users/Coldplay/AppData/Local/Temp/nsched-s08-completion-20261024-check.stdout.log` / `.stderr.log`。
**包含本记录的受控成功提交及其日志为凭据，不预填未运行过的通过数。**
此前失败全门禁（engine625/API446/Web6通过、浏览器失败、harness未执行）保持原日志，不能与本次拼接。
完整门禁期间不改任何仓库文件、不并行其他测试/求解；脚本通过后才 git add -A/commit，不推送。

本次交付统一纳入尚未提交的 S08 补验收、确定性夹具修复及必要行缓存修补，
不把失败的默认测试先行提交，也不为凑提交顺序绕过门禁；与任务书最初预计的“补验收后再修补”提交组织有差异。
生产改动仅 `RosterGrid.tsx`；API/引擎/Workbench加载逻辑、依赖、检查脚本、生产预算和旧 `docs/results/` 字节不变。
200 人样本只证明本机合成界面性能，不代表 200 人自动求解质量或真实医院试点。
S21 三件套及 A–G、300 秒预算均未开始，其他暂缓/真实模型授权边界不变。

## 7. 清理与交接

所有专项与整合测试均已按 fixture finally 关闭 API/worker/Chrome/私有 PG；不终止用户其他进程。
诊断代码已移出默认路径，运行时源文件没有 `[DEBUG-S08-load]` 标记（失败证据 JSON 中保留历史标记）。
仅保留显式 `--profile` 诊断开关，默认检查不采样，不把采样结果当验收。
F 盘路径和 WSL 已实际确认可用；共享 API 的 editable 环境仍使用主目录。
完整门禁结束后再核对本次进程/端口、提交范围和工作区干净状态，以最终交回为准。
开发只用合成数据，不读密钥/旧会话、不连接本机5432、不调用真实模型、不推送。
