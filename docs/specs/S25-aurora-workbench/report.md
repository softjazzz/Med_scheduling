# S25 工作台极光玻璃改造 · 实施记录

2026-11-16开始，2026-11-17完成。基线main `356d0be`，工作分支`codex/s25-aurora-workbench`。**代码`ad4bb8f`已通过默认完整门禁并受控提交；本次只补Markdown事实记录，未推送。**

## 改动

- 保留现有Ant Design、路由守卫、API、权限和工作台状态机，改为蓝青极光背景、204px玻璃侧栏、真实当前页面/身份与工作台面板。
- 本地提供Inter 5.3.0/Noto Sans SC 5.3.1原始字体分片及OFL，不改变npm依赖、不加载外部字体。
- 班种色收进内层标签，保留原配置、代码和违规/未保存/手工/锁定/差异标记。合计仍取原服务端validation。
- 短周期列均分剩余宽度，长周期保留最小46px/横向滚动，虚拟行高和overscan未改。
- 用户补充授权将Windows检查入口改为可配置：`NSCHED_WSL_DISTRO`默认仍为`DSH-Ubuntu`，本机显式选择D盘已有的`DSH-Ubuntu-D`，不跳过任何检查。

## 验收对照

| 标准 | 证据与边界 |
|---|---|
| AC-01 外壳/字体 | S25 shell 8项及最终33项；本地字体/OFL、八个导航、蓝色选中、标题/身份与玻璃外壳；桌面实景对照见根目录design-qa.md |
| AC-02 工作台 | S25标签/短周期铺满/原按钮、真实校验状态；原S24服务端合计、S21打印导出验收在整合入口保留 |
| AC-03 390px | S25页面无横向溢出、抽屉导航、编辑器及头部按钮；原grid-200/S21/S22/S24的手机验收保留 |
| AC-04 交互 | S25公开API建草案→真实编辑/校验→撤销/重做→保存/API回读→未保存导航取消；原导航、只读、发布、修复、打印导出整合回归 |
| AC-05 大表 | 原grid-200 40项及最终整合覆盖通过，原首绘/DOM/p95/max断言不变；首轮电源限帧与接电对照、最终原始样本见末节 |
| AC-06 收口 | 下表红绿、33项专项、视觉对照和`ad4bb8f`默认full通过；无本轮后台进程/临时API端口，文件清理边界见末节 |
| AC-07 检查环境 | 公开PowerShell检查脚本的外部命令边界测试先红后绿，32项通过；最终串行完整门禁实际在D盘harness类型检查和8项通过 |

## 红绿和实际检查

原始日志：`D:\LLM\nsched-agent-handoffs\2026-11-16\S25\`。所有测试串行，仅新建隔离合成PG。

| 记录 | 结果 |
|---|---|
| baseline-build / shell-red | 旧构建完成；“工作台可见标题”断言红灯 |
| shell-green | 8项通过 |
| workspace-red | “班表编辑区”公开region缺失，红灯 |
| workspace-green | 样式/region已出现；新测试误把有图标前缀的保存按钮按完整名称查找，未通过 |
| workspace-green2 | 修正可读名称定位后11项通过 |
| short-period-red | 短周期未铺满，红灯 |
| short-period-green | 仅改列宽未解决；截图确认主区受Ant width:0影响 |
| content-width-green | 修正外壳宽度，20项通过 |
| interactions / interactions2 | 首轮停在确认框同名标题严格定位；改为等待唯一取消按钮，32项通过：真实编辑/校验、撤销/重做、保存/API回读、390px与取消导航保留未保存格子 |
| grid-200 | 原40项通过：200人桌面首绘176.30ms，DOM33，p95 16.80ms/max33.40ms；390px首绘170.10ms，DOM30，页面溢出0；完整原样本见grid-200-focused-metrics.json |
| web-unit | 12项通过 |
| integrated | 531项通过，包含S21、S22 63项/16隔离场景、S24及此前32项S25；此后另改柔和标签，不将本次整合作为最终代码全量凭据 |
| soft-label-red / soft-label-green | 深墨色文字断言先红；18%原班种色混白后33项通过；实景已复核 |
| wsl-selection-red2 / wsl-selection-green | 选定发行版未传递，2 failed/1 passed；实现显式选择后test_commit_gate 32项通过（4.38秒） |
| api-types | 在api目录运行Pyright，0 errors/0 warnings |
| harness-setup | DSH-Ubuntu-D中按原lock安装并运行harness/check.sh，类型检查及8项测试通过；没有调用真实模型 |

另有两项过程事实：

1. 首次fixture未冻结依赖解析，uv停在环境同步，主动停止本次uv后保留`environment-startup-aborted.log`，不能算TDD红灯。后续命令显式`UV_FROZEN=true`/`UV_OFFLINE=true`，依赖不升级、不联网回退。
2. `s24-timeout-before-workspace-red.log`是早期回归超时，不算目标红灯。后续截图和宽度断言定位到主区width:0；原S24用例保留，最终整合中必须通过。该轮未处理Promise先拒绝使测试进程提前退出，核实并清理了该轮API子进程，未终止其他项目服务。
3. `wsl-selection-red.log`的首轮夹具把PowerShell函数会消耗的`--`也纳入了期望，先修正外部命令边界，再取得red2中的有效产品红灯；没有改变实际WSL调用或跳过检查。
4. `api-types-wrong-root.log`是在仓库根目录误跑API环境的Pyright，导致扫描到未安装引擎测试依赖；没有据此修改生产代码。改在api目录运行后0 errors/0 warnings，不把错误工作目录的结果写成项目类型缺陷。

实际命令包括：`npm run build`、`npx vitest run`、`node e2e/aurora-workbench.mjs shell|workspace|all`（各阶段分别运行）、`node e2e/grid-200.mjs`、`node e2e/run.mjs`；API目录的`uv run --frozen --offline pytest tests/test_commit_gate.py`、`uv run --frozen --offline pyright`；以及`wsl -d DSH-Ubuntu-D -- bash -l /mnt/d/LLM/nurse-scheduling/harness/check.sh`。浏览器使用`UV_FROZEN=true`/`UV_OFFLINE=true`及仓库外截图目录，未升级锁定依赖。各阶段均先结束前项才启动后项。

## 视觉与环境

实景为仓库外`s25-desktop.png`（1440×1024视口完整页面）、`s25-mobile.png`（390×844）。等待提示自然消失和本地字体加载后取图，没有CSS隐藏提示。班表为明确合成的手工草案，包含真实服务端违规，不照抄效果稿的零违规；保留用户配置的紫色夜班。主侧栏/蓝青背景/柔和标签已对照选定图，额外工具栏和真实诊断区域的高度为保留功能的有意差异，见[设计对照](../../../design-qa.md)。

F盘当前不可见；D盘已有发行版能启动，但原来只有Windows Node可互操作调用。仅在该Linux用户目录安装官方Node v24.15.0（核对官方SHA256）及其npm 11.12.1，用用户目录链接使登录shell可见。未修改虚拟磁盘、系统服务或仓库依赖；harness按原lock初始化原生依赖缓存。README记录选择入口，不需要Docker或F盘。工具安装日志见node-install.log/harness-setup.log。

最终门禁准备期间检测到另一个项目的clinical pytest，未终止其进程，暂停本项目重任务。用户于2026-11-17确认其他任务已暂停、允许独占；再次核对无测试/构建/求解进程后准备冻结执行。

## 最终完整门禁与提交（首轮被性能门槛拦截，未提交）

2026-11-17 UTC 07:45:01–08:18:25，默认`tools/commit-checked.sh -F <仓库外消息文件>`首轮完整执行2004.40秒，退出1，HEAD仍为`356d0be`，没有提交。显式使用`NSCHED_WSL_DISTRO=DSH-Ubuntu-D`，外层不设置`UV_PROJECT_ENVIRONMENT`；检查期间未写仓库文件。

- engine：风格/格式/类型通过，625项通过（1293.76秒）。
- API：风格/格式/类型通过，556项通过，1项perf_200按原配置排除（422.20秒）。
- Web：类型、12项单元、生产构建通过；整合入口在200人桌面网格p95处退出，后续模块没有执行，不能写成整合或全量通过。
- 200人桌面：首绘253.40ms、DOM最多33行、无长任务，帧p95 33.50ms超过33ms门槛，max33.60ms；原断言未改。30人桌面/手机也集中出现33.3ms左右帧间隔。
- 本轮harness步骤因前面的Web失败未执行；此前D盘独立8项通过不代替本轮全量。

证据：full-gate.log、gate-result-attempt1.json、grid-200-full-failed-metrics.json。原始日志/样本保留，不用后续结果覆盖。

### 首轮失败调查

按systematic-debugging取证，未直接重跑门禁或放宽阈值。相同headless Chrome启动方式运行空白页→仅玻璃侧栏→移除侧栏的空白页，后两者p95均33.50ms；空白页自身也超过33ms。脚本和完整样本见frame-cadence-probe.mjs/json/log。首轮诊断脚本的Windows ESM绝对路径缺少file://，浏览器未启动；修正启动路径后才获得上述有效诊断，错误日志另存frame-probe-launcher-error.log，不作为产品红灯。

Windows GetSystemPowerStatus实际读数：ACLineStatus=0（未接电）、BatteryLifePercent=8、SystemStatusFlag=1（节电开启）。这是待对照验证的明确环境因素，尚不能单凭它认定唯一根因；未改系统电源策略。已请求用户接电，之后先复测空白页及原200人网格以验证假设，不凭无改动重跑挑绿。

用户回复“已接电”后实际读数为ACLineStatus=1、BatteryLifePercent=7、SystemStatusFlag=0。同一探针（仅输出文件名不同）中的空白页/玻璃侧栏/空白页p95都恢复到16.80ms，见power-after-ac.json与frame-cadence-after-ac.json/log。随后原始grid-200验收40项通过：200人桌面首绘140.40ms、DOM33、p95 16.80ms/max16.90ms；390px首绘141.60ms、DOM30、页面溢出0，见grid-200-after-ac.log/metrics.json。没有改Chrome参数、产品源码、断言或采样规则。对照支持首轮均匀33ms由未接电/节电运行环境引起，而非本次玻璃界面的渲染开销；不宣称所有机器或节电模式都能达到同一帧率。

### 第二轮最终结果

接电对照通过后补齐调查记录，再冻结全部文件。2026-11-17 UTC 08:22:18–08:56:46重新从头执行同一默认受控命令，退出0、耗时2067.88秒。检查后的tree与冻结tree一致，由脚本创建代码提交`ad4bb8f1515bd96f5c089139286e2cb80f5eaea7`，tree为`4dd983c22bc31f32ff30a5e57e47f59e07ca4cdf`；提交说明自动带`Check-Scope: full (tools/check.ps1)`。

| 范围 | 最终实际结果 |
|---|---|
| engine | Ruff/格式/Pyright通过；625项通过，994.10秒 |
| API | Ruff/格式/Pyright通过；556项通过，另1项perf_200按原配置排除，436.92秒 |
| Web | 类型、12项单元、生产构建通过；真实浏览器532项通过，包括S25 33项、S22 63项/16隔离场景；无控制台错误、无意外失败请求，即时校验80次最慢185ms |
| harness | `DSH-Ubuntu-D`中类型检查和8项通过；未调用真实模型 |

最终网格样本（同一整合运行，无重试）：

| 人数/宽度 | 首绘ms | DOM最多行 | 帧p95/max ms | 页面溢出px |
|---|---:|---:|---|---:|
| 30/1440 | 130.90 | 30 | 16.80/16.80 | 0 |
| 30/390 | 122.80 | 29 | 16.70/16.70 | 0 |
| 200/1440 | 142.90 | 33 | 17.00/17.30 | 0 |
| 200/390 | 138.70 | 30 | 16.80/16.80 | 0 |

仓库外证据根目录仍为`D:\LLM\nsched-agent-handoffs\2026-11-16\S25\`：

| 文件 | SHA256 |
|---|---|
| full-gate-attempt2.log | `D943332AA15E992A3D75CC8AAD3296912E600AA43B709937FF393953FBA60A59` |
| gate-result-attempt2.json | `AE84B596298E4BCF95EDA615421AD915B14CF8A05FBBC1A56E748925E4A63DE4` |
| grid-200-final-full-metrics.json | `EB20E0BB496E5BB63937C449A4DBF43E6E325228DBAF8DE02997ACBE9872BC4F` |
| s25-desktop.png | `DCF59DDDEB75459E1968A304528DCC780C46CC6EB3423FC051D7FBD859E75600` |
| s25-mobile.png | `1D219A552A3ADF9482E52C14D4FE24D0D10EC3A8057F4D85CB0B6A24E64B823E` |

### 清理与剩余边界

代码提交后`git status --short --branch`仅有本地分支名、没有改动；没有本轮pytest/Vitest/浏览器入口、API、worker、harness或提交进程，临时API端口50195和53436无监听。最终补记仅修改Markdown，走`commit-checked.sh --mode docs`，不重复完整测试、不改变已验证代码。未触碰原A/B工作树和Scribe。

发现两个早期失败遗留目录，仅含六个合成Excel/班种夹具文件：

- `C:\Users\Coldplay\AppData\Local\Temp\nsched-browser-acceptance-LkVUqo`
- `C:\Users\Coldplay\AppData\Local\Temp\nsched-browser-acceptance-Sxtimp`

已核对目录时间/文件名与本轮早期夹具一致。带路径/内容/进程检查的清理被执行工具策略拒绝；改用逐文件、非递归清理再次被拒绝。两次均在命令创建进程前返回“blocked by policy”，没有提供细分理由；按停止规则不再尝试绕过，目录保留，不宣称临时文件全部删除。没有本轮残留运行任务或临时PostgreSQL进程（单独检查匹配项目/pytest路径的postgres进程数量为0）；D盘Node与harness依赖缓存按用途保留，供后续检查使用。

没有运行真实模型、没有连接现有数据库或5432，没有修改Scribe或其他工作树。不推送、不合并；S06/S09/S11/S12及此前登记的业务功能缺口不在本轮范围。

## 2026-11-17 用户指定稿校正（AC-08）

首版的视觉验收漏检了状态、周期工具和图例的上下关系，以及班表字号和行高，用户指出首版实景与指定稿差别明显。以[用户贴图](assets/approved-layout.png)作为修订依据，与[同视口实景](assets/verified-week.png)按1487×1058比较。状态条独立、日期和主操作同排、图例在表头前；人员徽标、职级与姓名同行，41px行高匹配虚拟列表估算。编辑工具移到表格下方。桌面短周期显示实际班种简称与代码。对照截图使用真实worker生成的30人合成周班表，由服务端确认零硬违规；科室班种颜色、版本号和人数以接口为准。另有违规草案、窄屏和编辑后状态的浏览器验收。

红灯来自旧构建的“版本状态必须在主操作之前”；改动后36项S25专项通过。原始日志和导出的窄屏实景位于 D:\LLM\nsched-agent-handoffs\2026-11-17\S25-layout。模块修订通过包含 web:e2e/run.mjs 的受控专项门禁提交时完成，最终检查范围见提交说明。首版全量数字仅对应 ad4bb8f。

## 2026-11-18 班表字号（AC-09）

真实浏览器桌面断言首先测到姓名和班次为 16px、日期为 15px。桌面样式调整后，姓名、班次、日期和列标题为 13px，次要信息为 12px。未改行高或按钮尺寸。`npm --prefix web run build` 和 `node web/e2e/aurora-workbench.mjs` 通过，覆盖 390px、单元格编辑和保存，未观察到浏览器或网络错误。按用户要求保留本地合成预览。此轮检查范围为 S25 前端专项。

## 工作台外壳字号（AC-10）

在原构建运行 `node web/e2e/aurora-workbench.mjs workspace`，浏览器实测桌面标题 34px、导航 17px、主按钮 16px，触发新断言。更新共享外壳与工作台样式后，`npm --prefix web run build` 和 `node web/e2e/aurora-workbench.mjs` 通过。标题 26px，导航及操作 14px，菜单项和主按钮仍分别至少高 47px 和 40px。390px 标题 20px，班表字号、编辑及保存回归通过，无浏览器或网络错误。本次为前端专项，保留正在运行的本地预览。
