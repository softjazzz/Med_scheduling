# S19 验收与完成报告

> 2026-10-13：实现及完整check.ps1验收通过；随后受控提交以Git成功记录为准。首次提交门禁失败及计时补修证据均保留如下。暂停时证据保留在[暂停交接](../../plans/2026-10-12-s19-pause-handoff.md)。

基线：`e435f78eccfb50591373e2228bac14a3bc5e916a`，`codex/s18-quality-baseline`。工作目录 `D:\LLM\nurse-scheduling`。不推送。以下只记录实际执行证据；早期迭代中的待办由本节最终结果替代，不借用旧套件全绿作本轮结论。

## 最终范围与验收（2026-10-13）

| 验收 | 实现及有效证据 |
|---|---|
| AC-01、02 | 0007服务端发布基线/允许格子授权，最终发布重校验；科室时区严格过去日期导入；公开HTTP反例与合法变更回归 |
| AC-03 | 统一ward锁顺序，真实数据库交错验证规则/人员/班种/快照一致性；5个竞争场景 |
| AC-04 | 跨日完整时段往返、当天/次日控件、600分钟保持、390px；17项真实浏览器专项，纳入134项整套 |
| AC-05、06 | 护士/模型最小投影，所有quote封存，敏感label保护；完整同名候选及400人组标记；非空resolved护士投影及公开名称搜索 |
| AC-07、09 | 实际发送前预览确认、身份/会话/过期/密文绑定、稳定request_id与并发确认；私密备注不进模型；旧会话回调/唤醒隔离；AI界面17项真实浏览器检查 |
| AC-08 | AES-GCM、上下文绑定、无key失败关闭、幂等v2和旧note标记；0008–0010真实并发降级保护；维护CLI25项；异常响应/日志4个反例修复 |
| AC-10 | 规格/任务/报告/交接更新；前期独立只读复核的确认问题已按红绿修正；最终统一门禁由受控提交脚本强制执行，不直接git commit |

### 实际命令与结果

- 最终 `./tools/check.ps1`：**engine289 passed / 64.94s、API433 passed / 208.50s、Web6 passed＋134浏览器检查、harness8 passed / 704.82ms**，全部静态检查与构建通过，退出0。浏览器即时校验最大40ms/12次，无控制台或意外网络错误。所有测试串行；随后只更新交接文档和提交说明，再交由commit-checked重跑全门禁。
- S18门禁最小修复：低精度时钟停止跳变时，公开solve回归先失败（外层0秒、真实solver0.0097891秒；1 failed/0.80s），仅将质量阶段起止两处采样改用perf_counter。预算时钟、求解策略、历史数据和validator容差不动。solve观测＋实验28项、bundle观测20项通过。第一次聚焦命令误写不存在的test_s18_observe.py，命令失败且未运行测试，改为真实test_s18_observability.py后20项通过。仓库外时钟对照5次通过，仅作诊断，不冒充200人实验。根因及后续边界同步S18报告。
- `commit-checked.sh -F <仓库外说明文件>`：engine静态检查通过，测试 **287 passed、1 failed / 64.70s**；`test_ci_mechanism_run_recomputes_full_quality_and_hint_sources` 被严格validator拒绝：`high actual time is inconsistent with solver wall time`。脚本退出1，未进入API/Web/harness及git add/commit。随后串行诊断5次，第5次复现：外层0.15599999999994907秒、solver 0.1679924秒、容差0.01秒。当前Python的monotonic使用GetTickCount64，分辨率0.015625秒；perf_counter使用QueryPerformanceCounter，分辨率0.0000001秒。尚未修改引擎计时或放宽校验。
- `./tools/check.ps1` 首次整栈运行：engine **288 passed / 66.89s**、API **433 passed / 231.67s**、Web **6 passed**，Ruff/format/Pyright/TypeScript/build全部通过；随后浏览器因新增夹具接入问题退出1，**这次整栈不能记为全通过**。
- `node e2e/run.mjs` 在修正下述整合问题后：**134 checks全部通过**，即时校验最大40ms/14次（门槛仍300ms），无控制台错误、无意外网络失败。
- `wsl -d DSH-Ubuntu -- bash -l /mnt/d/LLM/nurse-scheduling/harness/check.sh`：类型检查通过、**8 tests通过 / 715.98ms**。冷启动曾等待WSL启动，没有跳过、修改检查或运行真实模型。
- 最终提交只能执行 `& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh -F <仓库外说明文件>`，该脚本重新运行上述全栈检查，全部成功才 `git add -A` 和提交。检查期间冻结仓库编辑，无并行测试/求解；最终成功与提交身份由Git记录证明。

### 维护与界面尾修的红绿

- `uv run pytest tests/test_privacy_maintenance.py -q --tb=short`：先 **6 failed、18 passed / 11.76s**（两种未分类展示字段、两份投影依赖变更、两种CLI非法参数）；最小修复后 **24 passed / 10.05s**。
- 再补真实数据库错误原子性保护回归，最终 **25 passed / 12.03s**：序列见证规则行已在事务内加密，随后提议触发器抛错，两类原记录全部原样回滚，无新增审计/事件。此项为实现后保护回归，不虚构RED。两文件Ruff/format/Pyright通过。
- `npm run build`、`node e2e/ai-privacy-preview.mjs`：build及17项通过。利用暂停前已观察的实际采用卡片RED，改为展示resolved内容/有效期/警告；旧缺resolved明确显示历史原提议。合成390px截图人工检查通过。
- 浏览器专项清理改用可追踪的自有BrowserServer进程；正常关闭最多等待10秒，必要时仅终止该子进程树；失败截图限制5秒，避免阻塞API/临时库清理。

整合失败全部保留：①同一hash页面没有重挂载，API新建夹具未显示，增加显式reload；②新旧AI验收共享会话，严格定位器命中两条回复，通过页面新建独立会话；③护士隐私断言仍按应隐藏的私密名称找行，改按API规则ID定位，保留个人原因断言并增加名称/原话不可见断言；④点击打开弹窗后立即count抢在挂载之前，先等待目标控件可见再执行原断言。每次均重新跑整套浏览器，没有排除失败用例、放宽断言、扩大时间阈值或用固定睡眠掩盖。

## 历史迭代证据（以下保留当时状态）

## 2026-10-13 恢复：首批三项收尾

恢复核对HEAD、分支和未提交工作树与暂停时一致。本批未新建代理；所有命令串行使用API私有虚拟环境和测试自建的临时PG。没有连接现有开发/生产实例。

| 项目 | 实际命令（api目录，`uv run`） | 结果 |
|---|---|---|
| 规则私密缓存动态接线及相邻回归 | `pytest tests/test_rule_privacy_storage.py tests/test_rule_memory.py tests/test_config.py -q --tb=short` | **30 passed / 19.27s**；暂停文档的31是预计数错误，本次无筛选、无跳过，保留reason/quote/note三参数 |
| 提议原记录/实际采用内容与授权投影 | `pytest tests/test_proposal_privacy_storage.py -q --tb=short` | **12 passed / 13.86s**；含旧accepted_modified未知分支、护士读取非空resolved不泄露、更新/禁用、坏封套和无key |
| 上游错误原文泄露RED | `pytest tests/test_ai_error_privacy.py -q --tb=short` | **4 failed / 8.03s**：create/read/confirm响应reason含合成私密原文，reject后的通知日志含异常原文 |
| 修复后相邻回归 | `pytest tests/test_ai_error_privacy.py tests/test_ai.py tests/test_ai_previews.py tests/test_ai_legacy_events.py tests/test_proposal_privacy_storage.py tests/test_privacy_boundaries.py tests/test_pseudonym.py -q --tb=short` | **75 passed / 36.74s** |

最小修复：`routes/ai.py`的不可用响应不再接受/序列化上游异常，相关三处捕获抑制异常链；通知失败仅记录固定AI_UNAVAILABLE及提议ID，不记录traceback。已提交的人类决定不回滚，事件重试机制不改。未修改全局异常处理或展开新安全功能。security-auditor的错误最小披露原则用于这两处边界；既定HTTP/FakeBridge公开入口验证，未削弱断言。

静态检查：`ruff check`、`ruff format --check`及显式API解释器的`pyright --pythonpath`覆盖以下13文件，全部通过（13 files already formatted；0 errors/0 warnings）：

`domain/rule_privacy.py`、`domain/rules.py`、`domain/proposals.py`、`routes/rule_sets.py`、`routes/templates.py`、`cli.py`、`routes/ai.py`、`routes/ai_previews.py`、`tests/test_rule_privacy_storage.py`、`tests/test_proposal_privacy_storage.py`、`tests/test_ai_error_privacy.py`、`tests/test_ai_preview_migration.py`、`tests/test_privacy_boundaries.py`。源码相对`api/src/nsched_api`；测试相对`api`。暂停前的fetchone Optional收窄修正和投影测试格式修正现已复查通过。

这些数量相互重叠，不能相加为全套测试总数。所有命令均正常退出，fixture完成临时PG清理；本批未启动常驻服务/浏览器/真实模型。完整检查、受控提交仍未运行。下一批仍为维护工具（已记录的装饰字段、manifest依赖、CLI回显、事务回滚验收）和AI卡片/有界浏览器清理，之后才能全门禁。S18仍暂停。

## 当前红绿证据

API命令工作目录为`api`，解释器为项目的C盘私有API虚拟环境；测试创建临时PostgreSQL实例，不连接5432。所有命令串行。

| 验收 | 实际命令/入口 | RED | 当前GREEN |
|---|---|---|---|
| AC-01 | `python -m pytest tests/test_publication_guards.py -q --tb=short` | 预存v2先于首发创建，之后发布错误返回200，期望422；1 failed/8.58s | 连同`test_publishing.py test_changes.py`，17 passed/20.75s |
| AC-02 | `python -m pytest tests/test_history_boundary.py -q --tb=short`（首个未来日期用例） | 2099全休表错误201，期望422；1 failed/6.87s | 连同`test_history_import.py test_publication_guards.py test_publishing.py test_changes.py`，27 passed/20.16s，含时区、今日/昨日、混合原子拒绝 |
| AC-03 | `python -m pytest tests/test_config_serialization.py tests/test_staff_and_writes.py tests/test_config.py tests/test_import_templates.py -q --tb=short` | 人员归档错误200而非409（6.87s）；班种归档同样错误（6.38s）；快照旧config_version=6含新target_minutes=480（6.23s） | 31 passed/54.37s；含5个并发场景，反向两例是实现后补充回归，未声称先红 |
| AC-04 | `npm run build` + `node e2e/shift-day-offset.mjs`（web目录） | 跨日多段班种改名称后时段相等断言失败；随后缺少day_offset控件；Select在390px真实弹层裁切 | 最终17项真实浏览器检查通过：改名称保留全部字段/600分钟、当天/次日互改、列表次日标注、390px零溢出，无控制台/网络错误；build通过 |
| AC-05 | `python -m pytest tests/test_privacy_boundaries.py::test_nurse_cannot_read_sensitive_proposal_when_reason_is_empty -q --tb=short` | 护士响应仍包含合成敏感quote/label/readback；1 failed/6.31s | 1 passed/5.32s |
| AC-07 | `python -m pytest tests/test_ai_previews.py::test_direct_message_cannot_bypass_preview -q --tb=short`；同模块预览创建、确认用例 | 未预览直接text发送错误202（6.16s）；创建预览404（6.40s）；合法确认404而非202（6.75s） | 直发拒绝+预览创建2 passed/6.87s；确认等后续边界仍在实现 |
| AC-08 | `python -m pytest tests/test_privacy_crypto.py tests/test_privacy_storage.py -q`及新增规则/提议存储专项 | 首个新存储合同测试因尚无模块collection error/0.38s；规则明文1 failed/5.63s；提议原JSONB仍含私密文本1 failed/5.81s | 加密/幂等专项20 passed/6.73s；规则存储与历史授权回读2 passed/6.79s；维护及提议后续片仍在实现 |
| AC-09 | AI预览真实浏览器专项 | 缺少预览按钮的首RED；后续可访问名称断言暴露图标干扰 | 首片3项通过：201预览、精确代号文本、确认前发送请求数为0；取消/重编辑/确认/竞态仍待验收 |

上述是迭代记录，不表示整条AC已完成。任务勾选以完整对应验收为准。小型静态检查不代替完整门禁。

并发测试不以固定睡眠作为进入竞争区的证据：使用唯一幂等键关联事务PID，等待第二请求结束或数据库确认被第一事务阻塞后才释放；超时判失败。独立只读复核确认调度窗口已修正。生产锁采用ward行的`FOR NO KEY UPDATE`，兼容工作器外键读取；规则、配置和快照入口遵守同一锁顺序。

加密迁移降级专项：`python -m pytest tests/test_privacy_migration.py -q --tb=short`，3 passed/7.38s。规则或提议已有密文时拒绝降级，版本/列/封套/解密结果不变；仅公开历史时可降级再升级且历史不变。三个随机隔离测试库已删除，临时PG已退出。这是保护性回归，没有虚构RED过程。

随后独立复核发现降级检查/DDL存在并发窗口：两个真实writer交错反例均失败（2 failed/6.87s），提交私密数据后仍降至0007；已补固定顺序先锁表、后检查。`uv run pytest tests/test_privacy_migration.py -q` 5 passed/9.64s，含两表真实阻塞交错和原3项；Ruff/format/Pyright通过。0009同类丢表问题也观察到1 failed/7.85s，另有其自身后续验证。

规则私密存储最终聚焦命令（仓库根目录）：`python -B -m pytest api/tests/test_rule_privacy_storage.py api/tests/test_rule_memory.py api/tests/test_config.py -q --tb=short -p no:cacheprovider`，23 passed/12.06s，无排除。覆盖显式无key的结构规则/内置模板/快照可用、私密写入503并回滚、授权历史回读、确认戳保持、篡改拒绝、80字标签和所有quote封存。额外RED分别为历史未还原（6.21s）、超长安全label导致job enqueue 422（10.75s）、非敏感quote明文（6.74s）。提议接受跨副本及旧数据维护仍由其他纵切验收。

班种控件最终采用“当天/次日”按钮式单选，避免两项选择依赖窄屏弹层。曾有测试直接check AntD隐藏原生input而失败，定位库CSS后改为点击可见标签并额外断言checked；未force点击、未删除业务或窄屏断言。自有PG/API/Chrome均已清理。

旧AI会话与异常边界聚焦：`python -m pytest tests/test_ai_legacy_events.py tests/test_ai_event_migration.py tests/test_ai.py -q --tb=short`，28 passed/28.66s。旧wake、旧callback、bridge原文日志、worker外层异常原文均先RED；覆盖抑制而非假记delivered、重复claim=0、新会话正常确认/通知/重试、0010真实并发降级拒绝及权限。Ruff/diff-check通过，临时PG和隔离库清理。旧last_error不自动清空，维护扫描另补。

harness提示接线通过现有WSL `harness/check.sh`：先实际apply注入合同7 pass/1 fail，改文案后类型检查和8项单测全部通过（898.75ms）；没有更改工具范围/运行时能力，没有运行真实模型。AI界面当前聚焦14项通过，含实际预览确认、私密备注、取消重编辑、真实响应延迟时锁定编辑/会话、首次自动建会话、390px无溢出；实际采用规则卡片仍在单独验收。

后续收尾聚焦证据（不替代完整门禁）：

- 角色投影/同名/400人候选/公开名称搜索：24 passed/29.80s。大候选用不含姓名的有界组标记，HTTP预览→lookup完整返回（含归档）及集合变化拒绝已验收；公开名称查询按安全名称过滤，不解密敏感名称。组标记RED 1 failed/7.28s、公开名称回归RED 1 failed/6.56s均先于对应修复。
- 预览发送、人工验收脚本与0009迁移：18 passed/14.98s。覆盖跨身份/会话、过期、密文搬运、真实并发确认、不确定发送重试，以及非TTY拒绝、逐条人工取消。0009降级真实并发反例先RED。未调用真实模型。
- 加密/幂等v2/普通写入/0008迁移：36 passed/15.16s。新v2前先观察私密请求裸SHA摘要RED 1 failed/5.86s；完整摘要与响应现在一并加密，旧kid重放、冲突422及旧格式维护503保持。独立复核通过，Ruff/format/Pyright通过。
- 旧规则note-only四个公开HTTP入口先RED（4 failed/9.86s），补可信public_note标记后连同原回归28 passed/25.40s。随后规则PUT私密reason/quote/note三类缓存裸摘要均RED（3 failed/11.61s），动态私密缓存接线待最终GREEN。

## 合同变化与交接

- 用户明确选择逐条AI发送前预览；接口、人工审查局限及字段加密设计见[隐私边界](../../design/privacy-boundary.md)。不是自动识别患者姓名/疾病的保证。
- 新增`cryptography==50.0.2`，锁文件仅新增其依赖`cffi==2.1.1`、`pycparser==3.11`，未升级既有依赖。已运行`uv lock --project api`和私有环境`uv sync --project api --frozen`。
- 旧发布候选不会回填虚构授权；已有不合历史定义的导入记录不会被自动重写。
- 浏览器历史夹具从2026年6–11月改为2025年同段，防止以未来日期冒充历史；不放宽生产日期边界。
- S15 plan/tasks为明确的事后补录；S02现行性能门槛与S14发布口径已同步。历史TDD偏差保留，不追认。

## 风险、未完成范围与清理

专项和浏览器进程均已退出，临时PG/API/Chrome由fixture清理；提交前按项目路径检查未发现自有残留进程。没有清理其他项目或用户的进程，也未连接PG18的5432或现有私有开发实例。最终提交脚本退出后仍需核对Git状态和自有进程。

没有运行新链路真实模型验收或S18性能实验，旧13项真实模型报告仅代表旧链路。没有对现有开发/生产实例执行旧数据维护；密钥托管、备份恢复演练、历史快照/DSH/WAL/导出副本处置是部署门槛，不能声称已完成。人工预览不等于通用自动脱敏，非敏感标记的业务理由/名称仍是公开配置。

三阶段整改仅第一阶段S19到此收尾。第二阶段规则语义、编辑往返及遗漏验收仍待实施；第三阶段S18结果验证加固和受控筛选/矩阵尚未恢复，200人质量问题仍未解决。S06/S09/S11/S12边界不变。
