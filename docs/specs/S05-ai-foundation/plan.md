# S05 AI 基础 — 实现计划

本文件记录原实施计划。2026-10-12 的隐私整改、候选代号消歧、分离加密及预览确认见 [S19计划](../S19-audit-safety-repairs/plan.md)；旧单步消息发送和包含原姓名的歧义标记不再是现行合同。

## 1. 组成

```text
web  pages/Assistant.tsx ──► api  routes/ai.py ─────────────┐
                              │  代号化 domain/pseudonym.py  │ BridgeClient（HTTP，服务令牌）
                              │  提议   domain/proposals.py  ▼
                              │                       harness/nsched-bridge（DSH 插件，WSL）
                              │                         ├─ 控制端口：建会话、投递消息、读消息、投递事件
                              │                         ├─ 每轮注入：按会话缓存的状态文字
                              │  ◄── 内部工具接口 ─────  └─ 工具：按 tool-catalog.json 注册，调用业务服务
                              └─ routes/ai_internal.py + ai/gateway.py + ai/tools.py
worker：投递待唤醒的事件（发件箱）
```

## 2. 数据（迁移 0006）

| 表 | 主要字段 | 说明 |
|---|---|---|
| `ai_session` | tenant_id, ward_id, user_id, dsh_session_id（唯一）, created_at, last_user_message_at | RLS；会话登记表（AC-10） |
| `proposal` | tenant_id, ward_id, ai_session_id, kind（rule.create / rule.update / rule.disable）, target_rule_id, origin, quote, draft（RuleEntry）, base_entry（提议时目标规则的内容，用于判断失效）, base_version, preview, status（pending / accepted / accepted_modified / rejected / stale / expired）, decision_reason, decided_by, decided_at, result_version, tool_call_id, created_at, expires_at | RLS；应用角色可以 SELECT、INSERT、UPDATE |
| `ai_event` | tenant_id, ai_session_id, proposal_id, status, request_id（唯一）, created_at, delivered_at, attempts, next_attempt_at, last_error | RLS；只记录需要唤醒的事件 |

跨医院的两个操作用 `SECURITY DEFINER` 函数完成（与 `claim_solve_job` 相同）：

- `resolve_ai_session(dsh_session_id)` → tenant_id, ward_id, user_id, role, ai_session_id（内部工具接口用）；
- `claim_ai_events(limit, retry_seconds)` → 到期未送达的事件（`FOR UPDATE SKIP LOCKED`，同时把下次尝试推后，worker 用）。

规则记忆库的新字段放在 `rule_set_version.rules` 的 `meta` 里，不需要改表。

## 3. 规则记忆库

- `RuleMeta` 增加 `origin`、`quote`（≤500）、`valid_from`、`valid_until`、`review_on`、`reason_sensitive`、`confirmed_by`、`confirmed_at`。
- 保存时按规则 `id` 与当前版本比较：新增或改动（不含确认字段）的规则写入当前用户和时间；未改动的沿用旧值；客户端传来的确认字段一律忽略。
- 保存时读取 `expected_version` 那一版（CAS 已保证它是被替换的当前版本）作比较；接口读规则时附带只读的 `confirmed_by_name`。
- `domain/rule_memory.py`：`for_period` 按周期过滤和截断（S05-Q11），`snapshot.build` 使用它；不能精确截断的规则作为提示，由 `GET /wards/{w}/periods/{p}/rule-notes` 返回，工作台显示。
- 新接口 `GET /wards/{w}/rule-set/attention?on=`：已过期、14 天内到期、已到复核日；默认按科室时区的今天。

## 4. 代号化（`domain/pseudonym.py`）

- 由本科室在册和已停用人员构建索引：姓名、工号 → 代号；从姓名推出的称呼（小X、老X、X老师、X姐、X哥、X护士，X 为姓，含常见复姓）在科室内唯一时 → 代号，否则 → `〔待确认：小刘〕`。
- 最长匹配优先，避免"刘小红"被"小红"截断。
- 还原：回复中的代号（`S\d+`，前后不是字母数字）→ 姓名（代号）。
- 信封转义：用户文本中的 `nsched-event/v1` 替换为全角斜杠形式。
- 工具输出不经过代号化，而是**从源头只放代号**；测试对每个工具的输出检查不含姓名和工号（AC-13）。

## 5. 工具（`ai/tools.py`，经 `ai/gateway.py` 确定身份）

- 登记表：名称 → 输入模型（pydantic，`extra="forbid"`）、允许的角色、处理函数。输入外层固定为 `{schema: "nsched-tool-input/v1", session_id, call_id, input}`；输出为 `{schema: "nsched-tool-result/v1", status, items, error?, trace_id}`。
- `harness/tool-catalog.json` 由 `python -m nsched_api.ai.catalog` 生成（名称、说明、DSH 参数格式），测试检查与登记表一致。bridge 只读这个文件，启动时不依赖业务服务。
- 敏感理由在所有工具输出中显示为"个人原因"；确认人只显示角色，不显示姓名。

## 6. 提议（`domain/proposals.py`）

- 创建：在当前规则库上合并草案（新增 / 替换 / 停用），用 `validate_entries` 校验；失败返回错误，不创建。预览含回读文字、规则说明和警告。
- 确认：幂等键；锁定提议行；若已过期则标记 expired；在当前规则库上重新合并和校验（S05-Q7），通过则调用 `save_rule_set`（来源、原话从提议带入，确认人为当前用户），否则标记 stale；写审计；按 S05-Q8 写 `ai_event`。
- 拒绝：记录理由；写审计和事件。
- 唤醒：确认或拒绝的请求在提交后立即尝试投递本提议的事件；没送达的由 worker 按 `claim_ai_events` 重试。假 bridge 只存在于业务服务进程中，worker 不投递。
- 过期：读取和确认时顺带处理。

## 7. 会话与消息（`routes/ai.py`、`ai/bridge.py`、`ai/context.py`）

- `BridgeClient` 接口：`create()`、`prompt(session, request_id, text, context)`（用户消息和唤醒事件都走它，`mode:'queue'`）、`conversation(session)`。实现：`HttpBridge`（服务令牌）和测试用的 `FakeBridge`（脚本化的回复，可以模拟工具调用）。由环境变量 `NSCHED_BRIDGE_URL` 选择；值为 `fake` 时用 `FakeBridge`（浏览器测试）。
- 注入内容（`ai/context.py`）：科室概要（班种、人数）、该会话待确认的提议、最近 24 小时状态变化的提议，全部用代号。每次 `prompt` 和 `deliver` 都附上最新内容。
- 读消息：只返回用户和 AI 的文字；事件信封显示为系统提示；代号还原为姓名；返回 AI 是否正在回答。

## 8. bridge（`harness/nsched-bridge`）

- 纯 ESM JavaScript，`// @ts-check`，用 `tsc --noEmit` 按 DSH 的类型检查；`node --test` 单元测试。
- 插件：注册工具（转发到 `/api/internal/ai/tools/{name}`，带会话 ID 和调用 ID；超时和不可达返回结构化错误）；`systemPrompt.section` 写入助手身份和规则（中文）；`systemPrompt.context` 按会话返回缓存的状态；控制端口只监听本机并校验令牌。
- 只给模型我们的工具：插件注册工具后调用 `ctx.tools.restrict({allow: 工具名单})` 屏蔽 DSH 自带的命令行、文件、网页、子代理等全部工具，并用 `ctx.tools.guard` 拒绝名单外的任何调用；控制端口的 `/health` 返回模型可见的工具列表（AC-17）。`harness/profile/cordis.patch.yml` 只设置模型。
- 会话与注入：注入函数的参数 `c.scope.session.id` 即当前会话（技术验证时观察到），按会话从缓存取状态文字。
- 安装与启动：`harness/common.sh` 把 harness 复制到 WSL 本地目录 `~/.local/share/nsched-harness`（`/mnt/d` 上 npm 很慢，node_modules 也不应进仓库），只有依赖清单变化时才重装；`package-lock.json` 回写到仓库。`harness/run.sh` 从仓库 `.env` 读密钥和令牌（不打印），DSH Home 在 `~/.local/share/nsched-dsh`；`harness/check.sh` 做类型检查和单元测试，`tools/check` 通过 `wsl -d DSH-Ubuntu` 调用它。

## 9. 界面

- 新页面"AI 助手"：左侧会话列表和"新对话"；右侧消息和输入框；提议卡片嵌在对话中，也在页面顶部汇总待确认的提议。
- 修改后确认：打开 `RuleEditor`（新增时 `initial`、修改时 `editing` 为草案），通过 `onSubmit` 把编辑后的规则交给确认接口，不走规则集保存。
- 导航"AI 助手"显示待确认提议数（每 30 秒刷新，确认或发送后立即刷新）；护士只能查看提议。
- 提议预览只列与该规则相关的警告。
- 规则页面和编辑器：来源、原话、有效期、复核日、敏感理由；"需要关注"提示条。

## 10. 测试

| 层 | 内容 |
|---|---|
| api（pytest） | 规则记忆库；提议的确认、修改后确认、拒绝、失效、过期、幂等；事件与唤醒策略；会话权限；内部接口认证和身份；代号化（含重名、复姓、最长匹配、信封转义）；每个工具的格式和"不含姓名"检查；所有写接口都无法绕过确认 |
| harness（node --test，WSL） | 工具转发和错误；注入内容按会话隔离；事件投递的 requestId；控制端口令牌；源码中不调用 `session.append` |
| 浏览器（假 bridge） | AC-21 |
| 真实模型（手动） | AC-22，`tools/dev/ai_live_acceptance.py` |

`tools/check` 增加 harness 检查（通过 `wsl -d DSH-Ubuntu` 运行）。
