# S19 暂停交接（2026-10-12）

> 历史快照：2026-10-13用户已恢复，第1–5项均已验收收尾；最新结果及受控提交门禁见[S19完成报告](../specs/S19-audit-safety-repairs/report.md)。下面保留暂停时事实，不作为当前暂停指令或当前待办。不要重做这些任务；下一阶段按总交接进入规则语义/编辑往返整改。不推送。

## 暂停原因与真实状态

用户因额度不足明确要求暂停，只写交接文档。**不要自动继续开发、测试、提交或推送，等待用户恢复。**

- 工作目录：`D:\LLM\nurse-scheduling`，未改用旧原型目录。
- 分支：`codex/s18-quality-baseline`；HEAD：`e435f78eccfb50591373e2228bac14a3bc5e916a`（`docs: record S18 build recovery acceptance`）。暂停时比跟踪远端领先8个已有提交。
- **本轮大量修改及新文件尚未提交，工作区不干净。保留全部改动，不 reset/clean，也不要重新实现已完成部分。**
- S19 仍未完成；没有运行本轮完整检查或 commit-checked，没有推送。本轮各专项绿灯不能证明当前整个工作树通过。
- 测试调度已停止，无已授予而未结束的测试窗口。最后预览组静态命令已退出；浏览器失败 session `55415` 已退出，自有 Node/API/临时PG/Chrome 已确认不存在。各已结束专项均报告清理。系统仍有其他项目/用户的 Python、Node、Chrome 和 PostgreSQL 进程，未干预；不把系统进程总数当本项目泄漏，也不得批量终止。
- 用户已确认采用逐条“发送前预览确认”，无需再问。没有真实模型验收，没有连接或迁移现有开发/生产库，没有触碰5432。

## 先读这些，不读旧 Claude JSONL

依次遵守 AGENTS、HANDOFF、constitution、specs/README 和当前切片资料。核心入口：

- [S19规格](../specs/S19-audit-safety-repairs/spec.md)、[计划](../specs/S19-audit-safety-repairs/plan.md)、[任务](../specs/S19-audit-safety-repairs/tasks.md)、[实际证据记录](../specs/S19-audit-safety-repairs/report.md)。报告仍标“实施中”，其中早期小批次是迭代证据，并非最终套件数量。
- [隐私边界合同](../design/privacy-boundary.md)：预览、加密、旧会话、幂等v2、旧数据维护的最新决定。
- [三阶段整改计划](2026-10-12-audit-remediation.md)：本轮仅第一阶段S19，第二阶段规则语义/编辑往返及第三阶段S18证据加固尚未完成。
- `docs/operations/privacy-maintenance.md`：维护与密钥操作说明，当前代码尚有下述待修问题，不可直接对现有实例执行。

## 已有验收证据

以下数量不能相加当作完整检查总数（存在相邻测试重叠）。所有测试串行、隔离合成数据库。

| 纵切 | 最新已确认结果 | 状态 |
|---|---|---|
| 发布授权、严格过去日期历史导入 | 27 passed / 20.16s | 实现完成，红绿及只读复核已记录 |
| 配置/规则统一锁与快照一致性 | 31 passed / 54.37s，5个真实交错场景 | 完成；不以sleep冒充阻塞证据 |
| 跨日班种编辑 | build通过、17项真实浏览器检查 | 完成；390px、完整时段、600分钟保持 |
| 角色投影、同名与大候选、公开名搜索 | 24 passed / 29.80s | 功能专项通过；公开名称检索不解密私密名称 |
| AES-GCM、私密幂等v2、0008降级保护等 | 36 passed / 15.16s，静态通过 | 完成；规则PUT的动态接线另见下方 |
| 预览确认、人工脚本、0009迁移 | 18 passed / 14.98s；Ruff/format 8文件通过 | 功能通过，最后类型修正未复查 |
| 旧会话工具/唤醒隔离、0010迁移、正常AI回归 | 28 passed / 28.66s，Ruff通过 | 完成；抑制不假记delivered |
| harness新隐私提示实际注入 | 类型通过、8单测通过 / 898.75ms | 完成；不是实模型遵循性验收 |
| AI预览界面 | 前一版14项浏览器检查通过 | 实际采用规则卡片的新RED仍待修 |

精确命令与逐次RED见S19报告。API解释器位于 `%LOCALAPPDATA%\nsched\venv-api\Scripts\python.exe`；不用其他项目环境。

## 恢复时优先收尾的工作（不要跳过已有失败）

### 1. 规则私密存储尾修

文件：`domain/rule_privacy.py`、`domain/rules.py`、`routes/rule_sets.py`、`routes/templates.py`、`cli.py`、`test_rule_privacy_storage.py`。

- 旧note-only经4个HTTP入口泄漏先观察4 failed / 9.86s；新增可信 `public_note` 标记后相关28项通过 / 25.40s。
- 之后敏感reason、非敏感quote、note-only三种规则PUT仍在幂等库留下裸请求SHA，真实RED 3 failed / 11.61s。
- `requires_private_storage`已统一封存/legacy判定/PUT的 `private_response`；独立静态复核无接线遗漏。**最新31项GREEN尚未运行。**
- 待跑 `test_rule_privacy_storage.py test_rule_memory.py test_config.py` 及静态检查；纯结构无key路径必须保持可用。

### 2. 提议存储与实际采用内容

文件：`domain/proposals.py`、`test_proposal_privacy_storage.py`；routes/ai.py同时有下组错误边界改动，注意共享。

- 原提议/拒绝理由加密、修改确认保持旧私密规则与确认戳：前3项已通过 / 9.12s。
- 旧 `accepted_modified` 缺resolved时把原draft冒充采用结果：真实RED 1 failed / 8.27s，最小未知分支已实现，静态复核通过。
- **最新约12项存储回归尚未运行**，包括更新/禁用、无key、篡改、实际resolved与原提议分离；护士读取非空resolved的断言暂停时已在测试文件中，不能冒称通过。

### 3. AI公共异常边界

文件：`routes/ai.py`、`test_ai_error_privacy.py`。

- 已确认 `_unavailable` 将BridgeError原文放入response，`_notify` 的 `log.exception` 可记录外部异常原文。
- 新测试已写：create/read/preview-confirm三参数HTTP反例；实际reject后RuntimeError日志反例。**尚未运行RED，生产修复尚未完成。**
- 恢复先观察失败，再用固定错误码/安全关联ID替换，保留决定已提交与后续重试语义，然后跑本组全部专项和静态。

### 4. 维护工具收尾

文件：`privacy_maintenance.py`、`test_privacy_maintenance.py`、操作文档。

- dry-run、连接拒绝、未知历史副本阻断、成功apply和重复不重加密：前14项通过 / 10.35s。
- 旧 `ai_event.last_error` 原文未阻断：RED 1 failed / 9.56s，最小扫描已落盘，**后续18项GREEN未跑**。
- 已写但未运行的新RED：旧规则description/confirmed_by_name不能原样保留；manifest须绑定privacy.py与rule_text.py；CLI非法参数不得由argparse回显。暂停时这三类生产修复尚未完成，预期下一批共24项含6个新RED。
- Pyright此前3个ConnParam收窄问题在修，最终结果未确认。
- 原已批准补一个真实数据库写失败的事务原子回滚保护回归；尚无完成证据，不虚构RED。
- 不再扩展一般建议（如hostaddr增强）。未知历史快照/缓存/日志保守阻断，不删除历史或改fingerprint来凑清理通过。

### 5. AI界面及预览静态尾修

文件：`web/src/pages/Assistant.tsx`、`web/src/api/types.ts`、`web/e2e/ai-privacy-preview.mjs`、`browser-fixture.mjs`、`run.mjs`。

- 卡片实际采用内容真实RED已命中：后端采用新规则，UI仍显示原提议。**暂停时尚未完成UI修复/最终GREEN**；旧缺resolved记录要明确“历史原提议/实际内容未记录”，不猜测。
- 浏览器失败清理曾因Chrome.close迟退数分钟；计划增加有界清理，完成状态以当前diff为准，未验收。不要操作其他浏览器/项目进程。
- `test_ai_preview_migration.py` 最后Pyright因fetchone Optional失败；预览组已补 `assert stored is not None`，**尚未复查**。功能18项仍是修正前已通过的证据。

## 完成这些之后再做

1. 串行跑最新聚焦回归、统一静态；更新任务勾选和实际报告。不要继续无边界探索，也不要沿用旧GREEN覆盖新改动。
2. 所有编辑者停止后，运行 `tools/check.ps1` 完整门禁；期间不改仓库文件，不并行测试/求解。若失败修最小问题再验收，不能放宽性能阈值或删断言。
3. 完整检查后更新最终报告/HANDOFF/README，外部临时文件准备提交说明，再使用规定 `tools/commit-checked.sh -F`（会重新跑全检查）。本轮没有执行提交；不绕过脚本。文档要求的署名行见HANDOFF。
4. 没有新的推送授权，不能推送。然后才进入第二阶段整改；S18筛选要等第三阶段验证加固完成。200人质量问题仍未解决，不将建模恢复或400人消歧测试当质量结论。

## 必须保留的边界

不读取密钥目录/.env原文，不显示凭据；只用合成数据；不碰PG18的5432。隐私是人工预览加访问/存储边界，不承诺自动识别任意患者/外科室姓名或疾病。旧DSH上下文、WAL、备份和外部导出未被清洗；维护、密钥托管、恢复演练尚未在现有实例执行。旧13项真实DeepSeek验收只证明旧链路，本轮未跑新实模型流程。S06/S09暂缓，S11/S12外部条件不满足，不启动。

## 建议技能

恢复使用 Code、tdd；需要调整执行计划用writing-plans。安全尾修按security-auditor边界处理；只读复核不替代运行验收。详细技能指令由接手会话自行读取，不从本摘要推测。
