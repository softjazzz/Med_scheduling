# 交接文档

> **2026-10-25 挂载恢复后提交准备（优先于下方等待记录）：** 用户回复“已挂载”后，01:40核对VHDX可见、原路径不变，同一次WSL启动等待后退出0；无残留测试/提交进程，S21A改动范围未变。恢复标准受控完整门禁，所有文件在检查期间冻结、无并行重任务。A最终门禁/提交只以包含本记录的 `fix: 保留复合选择器条件并显示隐藏筛选` 成功受控提交及[A报告](specs/S21-consistency-remediation/a-2026-10-25.md)所列实际日志为凭据，任务TA.5条件标记仅在该提交存在时成立；不预填通过数。以下缺盘为历史，不能据恢复记录跳过harness；不推送、不开始B–G。

> **2026-10-25 01:37 实际等待点（优先于下方准备提交记录）：** A组专项73/整合248及取证已通过，但提交前 WSL 检查报 `MountVhd/HCS/ERROR_PATH_NOT_FOUND`；当前仅C/D盘，F根目录及 `F:\WSL\DSH-Ubuntu\ext4.vhdx` 均不可见，注册路径仍在F。已请求用户重新挂载F，未改磁盘/WSL配置。A完整门禁尚未启动、没有A提交；HEAD仍为规格基线`263ca57`，TA.5未完成，改动保留工作区，不推送。不跳过harness、不启动B–G；本轮专项进程已退出，恢复后先确认VHDX可见和WSL启动，再冻结文件跑受控完整门禁。

> **2026-10-25 S21A 阶段点：** 规格基线已受控提交 `263ca57`（engine625/API446/Web6+175/harness8）。人员/班种保真、标签/人员主模式切换及隐藏提示共七个目标红绿切片完成；专项73、整合248通过，390px溢出0，日期/无修改保存为直接通过的保护回归。生产只改 `SelectorEditors.tsx`，API/引擎/预算/依赖/冻结结果不改；[A组报告](specs/S21-consistency-remediation/a-2026-10-25.md)包含红绿、夹具 UNKNOWN_SITE 偏离、截图取证修正、覆盖限制和后续项。最终完整门禁/提交以包含本记录的 `fix: 保留复合选择器条件并显示隐藏筛选` 受控成功提交及报告所列新日志为凭据，不预填通过数；期间冻结写入、不并行测试。不推送、不自动启动 B–G/预算/真实模型或清理副本。长程任务完成范围止于三件套＋A；用户两次意外失败停止规则保留。

> **2026-10-24 S21 长程任务：** S08 已受控提交 `f92e9e8`（engine625/API446/Web6+175/harness8 完整通过），工作区干净、未推送。本轮用户授权自主长程执行及子代理，只读核查可并发、测试/门禁串行；先提交 [S21 三件套](specs/S21-consistency-remediation/spec.md)＋报告基线，再完成 A 组选择器编辑保真并独立门禁提交，B–G 不在本轮范围。按 Claude 任务书先复现再修，规格未定义的台账语义须交回。同一意外难题两次有证据尝试仍失败即停下交回，预期 TDD 红灯不计入；不推送、不改预算、不调用真实模型或清理旧副本。基线门禁以报告所列仓库外日志及成功受控提交为准，未运行前不预填通过数。

> **2026-10-24 S08 收口更新（优先于下方暂停记录）：** 已专项定位首次加载异常为测试夹具 API stdout 无人读取、日志管道写满后阻塞响应；两个入口的有界真实 HTTP 回归均先出现第10次超时，只消费 stdout 的单变量对照及永久 stdio 策略均24/24通过，后续100个独立加载会话全部通过。随后真实发现200人滚动p95=50.3ms的性能红灯，经CPU采样后仅对不变行做memo；专项40和整合175项通过，最新200人桌面首绘83.7ms/DOM33/p95 18.1ms/max18.5ms/长任务0，390px通过。证据、失败及过程偏离见[完成报告](specs/S08-workbench/first-load-2026-10-24.md)，旧失败不覆盖。生产只改`RosterGrid.tsx`，Workbench诊断已移除，API/引擎/预算/依赖/旧结果不改。最后完整门禁以包含本记录的受控成功提交及报告中的新日志为凭据，不预填通过数；门禁期间不编辑仓库、不并行测试。不推送、不自动开始S21或300秒预算。下方“未定位/未提交”是首轮交回时的历史状态。

> **2026-10-24 S08 本轮暂停点（优先于下方准备提交记录）：** 完整门禁失败、没有提交，HEAD 仍为 `8a95f82`。engine 625 / 599.56s、API 446 / 215.15s、Web 单元 6、类型/构建通过；浏览器在 200/1440 等待“当前违规”标签 30 秒超时，harness 未执行。失败现场网格已绘制（首绘 90.3ms、aria-rowcount=201），但没有校验标签；采集的是 response 事件，故不能判断校验 POST 未发还是未返回。请求发起/返回及前台状态诊断随后补齐；专项 40、整合 174、同一班表 20 次独立首次打开诊断均通过，仍无稳定复现，不宣称修复。此前还有一次整个网格未出现，未证明两者同根。详见[报告 §5](specs/S08-workbench/grid-200-2026-10-24.md#5-完整门禁与提交凭据)及新增失败/诊断 JSON。所有本轮测试已退出；改动留在工作区，G08-4 未完成，不推送。下一步先专项定位首次加载异常；不能通过删校验等待、延长超时或不断重跑取绿灯收口，不进入 S21/预算实施。

> **2026-10-24 S08 AC-09 补验收：** 用户授权按 Claude 收口任务书补合成 200 人界面验收，在主目录新建本地分支 `codex/s21-consistency-remediation`（基于 `8a95f82`）。公开 API 导入生成器人员、手工保存/回读 31 天构造班表，不调用求解器；30/200 人 × 桌面/390px 专项 40 项、整合 174 项通过，200 人桌面首绘 97.8ms/DOM 最大 33/rAF p95 18.3ms/max 18.4ms，原始帧与坐标见[补验收报告](specs/S08-workbench/grid-200-2026-10-24.md)。两次初始化状态栏换行使容器下移的测试前置问题已诊断，首绘探针与数值判据未改；另一次空网格超时原因未明，后续未复现，不能称生产缺陷已修复。仅改测试和文档，完整门禁以包含本记录的受控成功提交和报告日志为凭据；期间不改仓库文件、不并行测试。本轮不推送；下一项为 S21 三件套，再逐组 A–G，300 秒预算尚未实施，不自动开始后续任务。

> **2026-10-24 计时测试整改：** 用户授权按 Claude [任务书](plans/2026-10-24-perf-test-hardening.md)实施，先同步 S03/S07/S08/S10 测法规格，仅改测试。新增辅助函数 12 项测试，红绿及保护用例如实区分；三轮专项均 15 passed（56.78/51.83/50.08s），完整精度样本已入[完成报告](stage-reports/2026-10-24-perf-test-hardening.md)。只读接口预热 1 次后测 5 次中位数，校验为 20 次原 exclusive p95；每次（含预热）检查业务内容，不过滤离群值、不加重试。50/100 人生成、50 人修复、导入提交原单次计时代码与阈值不变，生产代码和旧结果不变。完整门禁以包含本记录的受控成功提交及报告中的仓库外日志为凭据，未运行前不预填通过数字。随后回到 S08-AC09 和 S21，300 秒预算尚未实施；不推送。

> **2026-10-24 本地整合：** 用户明确同意将 `codex/s18-spike` 快进合入当前开发分支 `codex/s18-quality-baseline`（`51adb2e` → `b9f5fef`），六个原提交均保留；不改 `main`、不推送。已收录 Claude 的[分支交回说明](plans/2026-10-24-claude-spike-branch-report.md)、[计时测试整改任务书](plans/2026-10-24-perf-test-hardening.md)、[300 秒预算任务书](plans/2026-10-24-large-team-budget.md)。`383f542` 的证据合同修补及 `b9f5fef` 的 44 文件字节修补均已完成；共享 API 环境已恢复本目录。整合完整门禁以包含本记录的受控成功提交及[整合记录](specs/S18-solver-quality-baseline/integration-2026-10-24.md)中的日志为凭据，不预填通过数字。下一项是计时测试整改，之后继续 S08/S21，300 秒预算排在这些工作之后；本轮只整合和收录，不开发、不重新运行实验。以下“尚未合并/44 个待修”为历史状态，不再适用。

> **2026-10-24 字节保真补修：** 第一笔交接修补已提交 `383f542`（engine623/API434/Web6+134/harness8 全通过）。现按[字节报告](specs/S18-solver-quality-baseline/legacy-artifact-bytes-2026-10-24.md)恢复[精确 44 个历史 JSON](specs/S18-solver-quality-baseline/legacy-artifact-bytes-2026-10-24.json)的 Git 原始 CRLF，两个真实 Git 边界先红后绿，工作区内容及历史哈希不改；本补修仍独立完整门禁后才提交。下文“44 个需另修”为此前记录。分支不合并、不推送，生产预算不改。

> **2026-10-24 Codex 交接复核修补：** 用户要求直接修复，按[修补计划](plans/2026-10-24-s18-evidence-review-fixes.md)补齐公开目录的实际项/哈希/阶段产物闭合、次数参数及 E3 成功/失败来源绑定，逐行为先红后绿，见[报告](specs/S18-solver-quality-baseline/evidence-review-fixes-2026-10-24.md)。不重跑实验、不改结果和生产代码；完整门禁以包含本记录的受控成功提交为准。44 个旧 JSON 的换行保真另行提交；本分支仍未合并或推送，300 秒预算尚未实施。

> **2026-10-24 并行分支：S18 判定性小实验。** 用户按重启条件"另行授权"批准[小实验任务书](plans/2026-10-24-s18-decisive-spike.md)（修订 1，精简版），由 Claude 在仓库外工作区 `D:\LLM\nurse-scheduling-spike`（本地分支 `codex/s18-spike`，基于 R0 `51adb2e`）实施；不改 `engine/src/` 和生产默认值。正式实验（约 1 小时 15 分钟）和门禁只在用户确认空档时运行，避免与主工作区的测试抢 CPU。该分支未推送，合并时机由用户决定。实现提交 `ce6772f`；正式运行已完成并冻结在 `docs/results/s18-spike-2026-10-24/`，[报告](specs/S18-solver-quality-baseline/spike-2026-10-24.md)：P 的工时 gap 中位数 60 秒 35,876 → 300 秒 806，1200 秒单次 139；B 在 300 秒 3 次均为 0；E3 两阶段 8 次全部 UNKNOWN（不确定）。按任务书第 8 节，下一步候选是评估 200 人后台长时限方案，待用户决定，不据此改生产默认。新检出中 44 个阶段 4 冻结文件存在 CRLF/LF 哈希问题，需另行修复。之后用户同意 200 人联合排班后台档三步走（[任务书](plans/2026-10-24-s18-large-team-tier.md)：口径由 Claude 定，101–200 人 300 秒后台作业，Q1–Q5 预先写定；第 2 步正式验证由 Claude 在本工作区实施，正式运行和门禁等空档；第 3 步改 `jobs.py` 预算只在第 2 步全部通过且用户确认后进行，建议 Codex 实施）。第 2 步实现提交 `7b1dc65`，正式验证冻结在 `docs/results/s18-large-team-2026-10-24/`，[报告](specs/S18-solver-quality-baseline/large-team-2026-10-24.md)：Q1–Q5 全部通过（B1–B5 × 3 种子工时与 high 都等于下界，极差 1/1，引擎 175–198 秒；P1–P3 可发布但公平极差 4–7）。第 3 步尚未开始，等用户确认。

> **2026-10-24 当前阶段：S18 范围调整后结题，转 S08 补验收及 S21。** 用户确认保留 50/100 人求解要求和 200 人界面要求，暂停继续优化 200 人合成质量；不是问题已解决，也不是原 AC 全部验收。[结题报告](specs/S18-solver-quality-baseline/closure-2026-10-24.md)逐项列 AC-01 至 AC-22 的证据/缺口、历史实验/墙钟偏差及重启条件。完整 hint 曾取得加权矩阵准入但公平退化；5×5 未执行；G4 失败，默认 tier_share/current_assignment 不变。按[新任务书](plans/2026-10-24-s18-closure-and-remediation.md)顺序 R0→S08-AC09→S21 三件套→A–G，先复现再修，台账语义以现行 S14/S10 为准。R0 完整门禁以包含本记录的受控成功提交为凭据；未推送。以下日期段落为历史，不构成继续 S18 优化授权。

> R0首轮门禁engine554通过/API433通过1失败：100人顶班候选2.82秒超过2秒，未提交。原样单项复测1 passed/49.17s、候选0.87秒，根因未定，未改实现或门槛；另存第二轮全门禁日志，再失败则交回。门禁期间出现的[判定性小实验计划](plans/2026-10-24-s18-decisive-spike.md)，用户只授权随R0收录、本轮不执行，不据此启动实验。

> **2026-10-23：可行性预算任务已交付，G4失败，默认保留tier_share。** D/E/G实现提交`d7058ae`完整门禁engine553/API434/Web6+134/harness8通过。绑定该提交F0两臂ABBA→F1→F2共30次已完整串行并严格目录校验；F0各10/10可发布、unknown/error均0，G1/G2/G3/G5通过；F1/F2虽10/10可发布，100人seed1/2/3工时77/759/1517导致G4未过，依任务书不切默认、不重跑。报告`docs/specs/S18-solver-quality-baseline/feasibility-budget-2026-10-23.md`含原表/分布/红绿/文案流向/mtime差异，manifest在`docs/results/s18-feasibility-budget-20261023/`。结果提交以受控脚本实际输出为准。旧次数层单输入及总硬墙钟未达已追加更正；T4.7d、加强下界及下一步由Claude审核后与用户决定，不启动5×5/分步求解，不推送。

> **2026-10-14 当前工作：第 1 步测量结果交付，200 人质量仍未解决。** 实现提交 `e92615b` 完整门禁 engine540/API434/Web6+134/harness8 通过。用户要求继续后正式执行：第一批 M2/M1 共20份后会话中断，原目录保持 incomplete；[新预注册第二批](plans/2026-10-14-s18-measurement-batch2.md)完整运行30次观测、7份次数层及15份供需审计，严格目录校验通过。结果目录 `docs/results/s18-step1-measurement-20261014-batch2/`；50/100人各10/10可发布，200人7/10可发布、3 unknown。200人工时中位数73,966，对应已证次数下界21,321，gap52,645；3次目标元数据偏高但返回解与独立校验一致。**C总墙钟3606.035秒超3600秒约6.035秒，严格预算验收待Claude评审，不能把validator通过等同所有要求达标。** [报告](specs/S18-solver-quality-baseline/step1-measurement-2026-10-13.md)及[完整附表](specs/S18-solver-quality-baseline/step1-measurement-data-2026-10-14.md)。本轮无生产策略修改，不推送、不启动5×5；全部实验已退出。结果门禁/提交以受控脚本最终输出为准。

> 本批首轮门禁 engine540 通过、API433 通过1失败：100 人校验 p95 374ms 超过300ms；单独原样复测 p95 233ms 通过，原因尚未确定，未改阈值/断言/实现。首次失败与第二轮完整重验各自留日志，不把单项绿灯视为完整门禁通过；细节见实施报告。

> **2026-10-13最新状态：完整解hint实验完成，加权目标改善但公平退化，200人整体质量仍未解决。** 实现`5de78aa`完整门禁engine483/API434/Web6+134/harness8通过；同提交30人两臂optimal、200人两臂各三次全为可发布time_limit。high/normal中位数56,820/176→51,612/89，按原门槛入选hint-full；夜班/周末极差7/5→9/6恶化，不能切换生产默认。一次response差619原样保留，见[本轮报告](specs/S18-solver-quality-baseline/full-hint-2026-10-13.md)。结果冻结保护2项已通过，结果完整门禁/最终提交以Git及报告为准。5×5未启动。旧结果不覆盖，其他整改仍暂挂，不推送。

> **2026-10-13前序整改：S20已提交`0fe1317`。** engine365/API433/Web6+134/harness8全部通过。T10月度自然无日期不计台账；诊断不再混入软T02/T03/T04；T13补齐完整自然月288个随机样例。详见[S20报告](specs/S20-engine-semantic-repairs/report.md)。S19已提交76b8859（含S18计时精度补修）。第二阶段编辑往返/业务一致性和遗漏验收仍待补，按用户新授权暂挂。旧“先不恢复筛选”已被上方新优先级替代。[暂停交接](plans/2026-10-12-s19-pause-handoff.md)仅保留历史。

> **门禁补充：** 字节修复首次门禁engine425通过/API432通过1失败，未提交。S10随机班表不存在第7天单格顶班的前提失败，之后独立20次通过也不抹去该记录；已改为公开校验的8人两周确定性构造，全部原规则、业务断言和真实repair求解保留。新测试先红后绿、相关7项通过，随字节修复重新完整门禁；准确最终提交看Git。[S10报告](specs/S10-publish-change/report.md)。

| 项目 | 内容 |
|---|---|
| 写于 | 更新于2026-10-13；远端 `main` 已快进到 `a98c874`；当前开发分支为 `codex/s18-quality-baseline`，原24次重新筛选来源为 `6c30817`，完整提示六次对照来源为 `5de78aa`；准确提交与远端差异以 `git log` / `git status` 为准 |
| 仓库 | 当前工作目录和开发目录均为 `D:\LLM\nurse-scheduling`；没有切换到旧目录 `D:\LLM\hospital-scheduling`；远端为私有仓库 |
| 读这份之后再读 | [AGENTS.md](../AGENTS.md)（开发方式）→ [constitution.md](constitution.md)（最高优先级）→ [specs/README.md](specs/README.md)（切片状态） |

这份文档写的是**当前状态、环境里的坑和用户的偏好**。开发方式和项目原则不在这里重复，以 AGENTS.md 和 constitution.md 为准。

## 1. 项目是什么

面向中国大陆医院护理单元的智能排班产品。护士长用自然语言描述规则，AI 整理成结构化规则并由护士长确认；求解引擎生成合规、公平、可解释的班表。用户在美国（Elk Grove Village, IL）开发，产品面向中国市场。

| 组成 | 位置 | 技术 |
|---|---|---|
| 求解引擎 | `engine/` | Python 3.12，OR-Tools CP-SAT；规则模板 T02–T13 |
| 业务服务 | `api/` | FastAPI，psycopg3 原生 SQL，PostgreSQL 行级安全（`app.tenant_id`），Alembic 迁移 0001–0010 |
| 护士长工作台 | `web/` | React 19，Ant Design 6，Vite，Vitest；浏览器验证 `web/e2e/run.mjs` |
| AI 层 | `harness/`（在 WSL 里跑） | DeepSeek Harness（DSH）`0.2.0-rc.2`，插件 `harness/nsched-bridge`，模型 `deepseek-flash` |

## 2. 当前进度

第二阶段第1批S20已提交：T10和诊断各自先红后绿，T13完整月为新增保护验收（无新生产缺陷）。剩余人员/班种复合选择器编辑保真、节假日stale、未保存导航保护、打印科室/状态、台账日期/取消竞态/导出审计及S08合成200人浏览器验收仍未完成，现按2026-10-24新任务书恢复；修改后提议展示、S15事后文档、S02旧门槛回写已在S19完成，不重复开发。S20计划见[执行计划](plans/2026-10-13-s20-engine-semantics.md)。

**前序审核整改**：S19（发布授权、历史日期边界、隐私预览/加密/投影、班种跨日字段、配置并发）已实现并验收提交。执行计划见 [审核整改计划](plans/2026-10-12-audit-remediation.md)，隐私合同见 [privacy-boundary](design/privacy-boundary.md)；执行优先级以本文顶部新授权为准。S08 AC-09 的200人浏览器验收仍待补；S15计划/任务已明确事后补录。历史报告中的非严格TDD事实保留，不追认。旧数据维护、密钥托管和外部副本处置尚未在现有实例执行，部署前不得省略。

切片状态见 [specs/README.md](specs/README.md)。已完成：S01–S05、S07、S10（后端）、S13–S17、S19、S20；S08功能完成但AC-09验收待补。S16/S17 的 GPT Pro 二次复审整改已合并并推送到远端 `main` 的 `a98c874`。S18于2026-10-24范围调整后阶段结题，阶段1–3、4A、结果加固、24次重新筛选、完整提示及后续测量/预算实验保留证据；5×5未执行、200人质量未解决，不再作为V1阻塞项。

最近做完的：
- **S18结果加固与重新筛选**：`6c30817`完整门禁engine421/API433/Web6+134/harness8通过。该批30人8-arm全部optimal；同提交200人8×3得到15个time_limit、9个T13 unknown，未覆盖旧结果。baseline工时/夜班/周末极差中位数为34,669分钟/7/6；high-first工时27,407但normal从8退化到299，未达到原门槛。fairness-only可做到1/1但工时显著恶化，不能拼接其他arm的好指标。T13实际搜索约29秒，首次feasibility未知后直接返回而未用剩余预算。新增结果保护测试2项通过。之后已完成完整解hint追加对照，结论见本文顶部，不能将其与本条历史baseline跨批拼接。
- **S18 阶段 4A 建模恢复**：根因是 `capture_trace` 对每条规则前后全量扫描不断增长的 proto，不是 OR-Tools 构造同一模型本身。`ec38c02` 改为逐规则只统计新增项；`96fc52e` 又修正真实搜索暴露的 response objective 与返回解 measures 不一致问题，阶段 objective/上界改绑精确整数 measures。冻结 200 人 baseline 建模从旧中位数 `239.70s` 降至 `1.703s`，首次 feasibility 获得 `28.625s` 正预算，模型仍为 `32,078/47,797`，严格 validator 通过并返回可发布 `time_limit` 班表。单次质量仍差：工时罚分 `45,755`（下界 `21,321`），夜班/周末实际极差 `7/5`；所以只证明预算通路恢复，不证明质量已解决。产物见 `docs/results/s18-stage4-build-recovery-200-seed-0.json`。
- **S18 阶段 4 首轮实验**：30 人 8 个机制 arm 全部 `optimal`，硬违规 0、solver/checker 完整评分一致，认证 witness hint 来源正确。200 人固定 seed 0、8 workers、60 秒总预算的 8 个 arm × 3 次已严格串行执行并冻结；24 次均为 `unknown`。关键原因是 Python 建模需 `231.08–541.31` 秒，进入首次 CP-SAT 时 `budget_s=0.0`，实际 solver wall 只有约 `0.11–0.21` 秒；所以不能说 OR-Tools 搜索了 60 秒仍失败，也不能比较预算/hint/目标策略质量。`selected_for_matrix=[]`，5×5 暂停；详见 [S18 阶段报告](specs/S18-solver-quality-baseline/report.md)。
- **S18 阶段 1**：固化原 200 人 seed 0 完整合成输入及历史 fingerprint；新增不依赖 CP-SAT 编译/求解的 T09 供需审计器，按人员范围、硬资格、在册/缺勤和固定班次复算出 `1,443,360 - 1,330,839 - 91,200 = 21,321` 分钟安全下界；多班种等不能安全认证的结构返回“不支持”。完整检查通过：engine 215、API 297、Web 单元 6 + 浏览器 97、harness 8；受控提交状态以阶段报告及 `git log -1` 为准。
- **S18 阶段 2**：新增 30 人、14 天的非求解构造班表，分别固化目标可达的平衡输入和含长期缺勤/中途入职/正供需下界的 CI 输入。witness 强绑 problem fingerprint、ruleset fingerprint 和版本，由独立 checker 从单一 roster 重算完整质量向量；拒绝跨输入借用和多 witness 拼接。CI 工时下界与 witness 上界均为 `11,520` 分钟，两项公平超额均为 0。最终完整检查通过：engine 223、API 297、Web 单元 6 + 浏览器 97、harness 8。
- **S18 阶段 3**：stats 升级到 v3，并增加默认关闭的 benchmark-only 生命周期轨迹；首次可行来自真实 callback，模型原始 boolean/integer、结构基线、模板增量、主求解/诊断时间分别记录。`s18_observe.py` 严格重编译和独立复算每份快照，绑定状态/outcome/source、沿用 roster 及每层词典序上界；API 不持久化轨迹。30 人固化观测产物绑定实现提交 `b8033758034df69d9a658c3537a05524ca4e251a`，工时罚分与下界均为 `11,520`，差距 0，两项公平罚分 0。实现提交完整检查通过：engine 247、API 298、Web 单元 6 + 浏览器 97、harness 8。
- **随机班表测试稳定性**：`test_published_cells_are_fixed` 不再假定求解结果必有可删除的冗余白班，改用同标签人员整行互换构造确定合法的发布后变更。`test_repair_produces_a_minimal_candidate` 不再把字典序第一名在岗人员假定为必可修复，而是先用公开校验入口找到硬规则合法的单格替班。两处都只稳定夹具，生产语义和断言未放宽。
- **S16/S17 二次复审整改**：T13 只有月度条件自身在本期自然无日期时才不激活，复合交集为空仍计算硬约束/软短缺；API 拒绝月度空数组；含普通星期的复合选择器可无损编辑月度条件；统计字段带 schema、模型采样阶段和主求解时间范围。聚焦引擎 111 项、API 153 项、Web 单元 6 项、浏览器 97 项通过。
- **S18 规格**：已建立并按二次复审修订 [200 人求解质量可信基线规格](specs/S18-solver-quality-baseline/spec.md)，要求按 T09 人员范围安全去重供需下界、witness 绑定同一输入、区分同问题策略与 T13 规则变体，并保留完整状态语义；阶段 1–3 已完成，阶段 4 首轮实验已执行但尚未满足 AC-10 至 AC-12、AC-15。
- **S17 / G3**：日期选择器新增“每月第 N 个星期几”，支持第 1–5 个星期一至星期日；模型、指纹、短周期边界、求解、独立校验、随机交叉验证、R14、API 护理语言和编辑器均已完成（[报告](specs/S17-monthly-nth-weekday/report.md)）。
- **S16 / G2**：新增 T13“周期内排法至少出现若干次”，支持每月完整周末、任意连续 14 天至少一次双连休；求解器和独立校验器分别实现，随机交叉验证、R13、API、编辑器和浏览器验收均已完成（[报告](specs/S16-pattern-occurrence/report.md)）。
- **规则覆盖排查**：[design/rule-coverage.md](design/rule-coverage.md)，52 条常见规矩当前 45 条可直接表达、7 条表达不便、0 条不能表达；G1–G4 已完成。

### 建议的下一步

1. 原24次重新筛选来源固定`6c30817`，结果提交为`2ebf89d`，字节保真补修已提交`6c8f671`；该冻结目录使用`-text`保留原始CRLF，不要擅自格式化这些按字节哈希的文件。完整提示对照来源固定`5de78aa`，新目录显式UTF-8/LF，不改旧文件。没有新的用户授权时不要推送。
2. 按新任务书先完成R0受控提交，再从该提交创建本地`codex/s21-consistency-remediation`分支，补S08-AC09及S21三件套/A–G。每个子组独立红绿与完整门禁；不能复现的只加保护，不改生产代码。S21F规格未定义的语义交Claude审核，不自行决定。
3. S18的5×5、加强下界、T4.7d及UNKNOWN二次尝试暂不执行。原注册8×3、完整hint六次、测量及F0–F2不重跑挑结果；原晋级、公平退化与剩余缺口照实保留。重启条件见spec第7节；`time_limit_s`仍是端到端总墙钟目标，不暗改纯搜索预算，也不直接上LNS、分解或更换求解器。
4. 剩余 7 条“表达不便”尚未排入新切片；不要自行启动。

### 用户明确说"先不做"的

- **S06（AI 规则访谈与规律追问 + 评估集）和 S09（工作台中的 AI）**：用户认为是创新功能、很难，暂缓。S06 的思路已经和用户讨论过：先用构造数据做评估集，有种子客户后再补真实说法。
- **S11（小程序）**：需要国内主体注册小程序，属于外部前提。
- **S12（试点）**：需要真实科室，不能用模拟数据代替。

### 已知的未解决问题

- 200人整体质量仍未解决，证据不支持归因于OR-Tools缺陷。原输入工时安全下界为21,321分钟；历史`6c30817`筛选中high-first牺牲normal层，workload-only接近工时下界，fairness-only三次均1/1，但两组不能拼成一个方案。最新`5de78aa`完整提示对照中，工时中位数56,160→50,772分钟，加权目标改善但夜班/周末极差7/5→9/6退化，生产默认不变；单次response差619待解释。新baseline也明显差于历史筛选baseline，不能跨批归因。T13剩余总预算未利用另行处理；历史120秒结果不得与60秒结果直接比较。
- 100 人一个月在 60 秒内能排出，但通常是"到时限"而非证明最优。
- AI 层：DeepSeek 偶尔返回格式错误的工具调用，这一轮会失败（页面已提示重试）。代号化只覆盖本科室人员，不能自动识别患者、外科室人员和所有敏感原因；S19已加入人工发送前预览、私密备注分离、旧会话隔离及加密存储，但不等于通用自动脱敏。新链路未运行真实DeepSeek验收，旧13项不能冒充当前结果；旧DSH/备份/WAL等副本未清理。

## 3. 环境（Windows 11 + WSL）

### Python / 后端

- `uv` **不在 PATH 上**，位于 `%APPDATA%\Python\Python311\Scripts\uv.exe`。每个 PowerShell 命令前加：
  `$env:PATH = "$env:APPDATA\Python\Python311\Scripts;$env:PATH"`
- api 的虚拟环境在 C 盘（D 盘空间不足）：`$env:UV_PROJECT_ENVIRONMENT = "$env:LOCALAPPDATA\nsched\venv-api"`。engine 不设这个变量。
- PostgreSQL：本机装有 PostgreSQL 18 服务（端口 5432），**绝对不要连接或修改它**。测试自动从它的程序创建临时实例；开发数据库用 `tools/dev/pg.py`（端口 55432）。不需要 Docker。
- Node 20.19（Windows 侧，用 Vitest 4）；浏览器验证用本机 Chrome。

### 检查与提交

- **只能通过 `tools/commit-checked.sh -F <消息文件>` 提交**。当前机器的裸 `bash` 是 `C:\Windows\System32\bash.exe`，会走损坏的 WSL 入口并报 `MountVhd/ERROR_FILE_NOT_FOUND`；请显式执行 `& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <消息文件>`。脚本先跑完整检查（engine、api、web、浏览器验证、WSL 里的 harness 检查），通过后 `git add -A` 再提交。大约 15 分钟，建议放到后台运行。
- 因为它最后会 `git add -A`：**检查运行期间不要改仓库里的文件**，否则改动会被一起提交。可以在临时目录写草稿。
- **检查运行期间不要跑其他重任务**（另一组 pytest、对 WSL 文件的大范围搜索等）。性能测试有时间门槛，资源争用可能造成超限；历史原样重跑通过只说明该次未复现，不能证明 CPU 争用就是根因。2026-10-24 只读接口显式修订预热/聚合测法，原阈值及生成/修复/导入提交单次计时不变，详见当前任务书和报告。
- 提交说明最后一行：`Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`；用仓库本地的 git 身份。
- **推送要用户明确同意**，每次推送都要问。

### WSL 与 DSH（AI 层）

- 发行版 `DSH-Ubuntu`；Node 24 在 `~/.local/opt`，只在登录 shell 里可用（用 `bash -l`）。
- WSL 是 NAT 模式：WSL 访问 Windows 要用默认网关地址（如 `172.28.192.1`），不能用 localhost；Windows 访问 WSL 里的端口可以用 127.0.0.1。
- 从 Windows 调 WSL：用 PowerShell 执行 `wsl -d DSH-Ubuntu -- bash -l <脚本路径>`。Git Bash 会把 `/mnt/c/...` 路径改坏。`wsl.exe` 会把参数再交给 shell 解析，括号、`$` 等会出问题，复杂内容写进脚本文件或 JSON 文件再传路径。脚本必须是 LF 换行。
- 在 `bash -lc` 里 `pkill -f "dsh --profile nsched"` 会杀掉自己，用 `pkill -f "[d]sh --profile nsched"`。
- 安装位置：`harness/common.sh` 把 harness 复制到 `~/.local/share/nsched-harness` 再 `npm ci`（约 530 MB，只在依赖清单变化时重装）；DSH Home 在 `~/.local/share/nsched-dsh`。两者都不在仓库里。
- 启动：`harness/run.sh`（从仓库 `.env` 读 `DEEPSEEK_API_KEY` 和 `NSCHED_BRIDGE_TOKEN`，不打印）；检查：`harness/check.sh`（类型检查 + 8 个单元测试，`tools/check` 会调用）。
- 真实模型验收（手动，花少量费用）：`uv run --project api python tools/dev/ai_live_acceptance.py <结果.json>`。上次 13 项全部通过，结果在 `docs/specs/S05-ai-foundation/live-acceptance.json`。
- 本机开着代理软件（FlClash）：Python `urllib` 访问 WSL 网关地址会被转给代理而连不上。业务服务到 bridge 的请求已经绕过代理（`ai/bridge.py` 的 `_DIRECT`）。
- 另有一个 ICD 项目 `~/projects/dsh-icdbench`（DSH 0.1.5-rc.2），**不要碰**。

### DSH 0.2.0-rc.2 的几个事实（在真实运行中确认过）

- `tools.restrict()` 只能在某个 agent 的范围里调用（`agent/created` 事件里 `agent.ctx.inject(['tools'], …)`），全局调用会让插件加载失败。
- 用户消息记录为 `data.content`，AI 消息为 `data.message.content`；DSH 还会插入自己的"运行时上下文"用户消息，按 `source.kind === 'user'` 过滤。
- 一轮失败时，`turn/end` 的 `data.reason.kind === 'error'`。
- 会话日志是 zstd 压缩的多帧 JSONL，直接 grep 搜不到内容；用 `harness/scan-sessions.mjs` 解压后检查。
- **不要用 `session.append` 写自定义记录**：模型看不到，而且会让会话在重启后无法恢复。
- 更多见 [design/ai-harness.md](design/ai-harness.md) §3.4 的技术验证结果。

## 4. 用户的偏好和约束

- 用**中文**回复，简洁直接；用户会让 agent 连续自主推进，阶段性汇报即可。
- 用户的周额度有限：到达额度会立即停止，所以**尽量停在干净的点**（已提交、工作区干净、没有后台任务）。
- 人称用中性写法（避免"他/她"指代用户或未说明性别的人）。
- **不要读取 `D:\LLM\密钥`**。密钥只在仓库 `.env`（已被 git 忽略）；任何密钥、令牌都不能显示、打印或写进日志和提交。
- 开发只用合成数据或彻底去标识化的数据；生产数据必须留在中国大陆境内。
- 对外操作（推送、发布、发消息）先征得同意。
- 旧工作区 `D:\LLM\hospital-scheduling` 只作参考，不要在里面开发；它的 AGENTS.md 讲的是另一套多 agent 协作流程，不适用于本仓库。

## 5. 测试规模

- S18结果加固实现`6c30817`完整检查：engine421（67.43s）、API433（212.60s）、Web6+134、harness8；Ruff/格式/Pyright/TypeScript/构建均通过。新冻结结果保护测试2 passed/48.27s；结果提交仍由受控脚本重跑全门禁，实际提交状态看Git。
- 结果提交`2ebf89d`完整检查：engine423（107.75s）、API433（202.16s）、Web6+134、harness8。Git字节保真补修新增2项先红后绿，相关19 passed/59.24s；补修仍须受控完整门禁，实际状态看Git。

- 上一提交 `3388f37` 的完整检查：engine 189、api 296、web 6 个单元测试 + 浏览器 93 项、harness 8 项。
- 二次整改完整检查：engine 203、API 297、Web 单元 6 + 浏览器 97、harness 8；Ruff、格式、Pyright、TypeScript 和 Vite 构建均通过。提交脚本会再次运行同一套检查。
- S18 阶段 3 实现提交完整检查：engine 247、API 298、Web 单元 6 + 浏览器 97、harness 8；Ruff、格式、Pyright、TypeScript 和 Vite 构建均通过。
- S18 阶段 4 runner 检查点完整检查：engine 282、API 298、Web 单元 6 + 浏览器 97、harness 8；提交 `c2dd7d3`。冻结实验结果提交 `fb43ea0` 的完整检查：engine 284、API 298、Web 单元 6 + 浏览器 97、harness 8；冻结实验聚焦回归 46 项通过。
- S18 阶段 4A 建模统计提交 `ec38c02` 完整检查：engine 286、API 298、Web 单元 6 + 浏览器 97、harness 8。精确阶段目标提交 `96fc52e` 完整检查：engine 287、API 298、Web 单元 6 + 浏览器 97、harness 8。最终 200 人恢复产物绑定 `96fc52e` 并通过严格 validator。

## 6. 交接边界

仓库文档已经包含继续工作需要的事实；不要重新读取旧 Claude 会话 JSONL。若交接快照、本文档和 Git 状态不一致，以实际仓库内容与 Git 状态为准。
