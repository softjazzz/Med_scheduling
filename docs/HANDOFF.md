# 交接文档

| 项目 | 内容 |
|---|---|
| 写于 | 2026-10-09，最后一个提交 `eadbcb6`（已推送到 `origin/main`） |
| 仓库 | `D:\LLM\nurse-scheduling`，远端 https://github.com/softjazzz/Med_scheduling （私有） |
| 读这份之后再读 | [AGENTS.md](../AGENTS.md)（开发方式）→ [constitution.md](constitution.md)（最高优先级）→ [specs/README.md](specs/README.md)（切片状态） |

这份文档写的是**当前状态、环境里的坑和用户的偏好**。开发方式和项目原则不在这里重复，以 AGENTS.md 和 constitution.md 为准。

## 1. 项目是什么

面向中国大陆医院护理单元的智能排班产品。护士长用自然语言描述规则，AI 整理成结构化规则并由护士长确认；求解引擎生成合规、公平、可解释的班表。用户在美国（Elk Grove Village, IL）开发，产品面向中国市场。

| 组成 | 位置 | 技术 |
|---|---|---|
| 求解引擎 | `engine/` | Python 3.12，OR-Tools CP-SAT；规则模板 T02–T12 |
| 业务服务 | `api/` | FastAPI，psycopg3 原生 SQL，PostgreSQL 行级安全（`app.tenant_id`），Alembic 迁移 0001–0006 |
| 护士长工作台 | `web/` | React 19，Ant Design 6，Vite，Vitest；浏览器验证 `web/e2e/run.mjs` |
| AI 层 | `harness/`（在 WSL 里跑） | DeepSeek Harness（DSH）`0.2.0-rc.2`，插件 `harness/nsched-bridge`，模型 `deepseek-flash` |

## 2. 当前进度

切片状态见 [specs/README.md](specs/README.md)。已完成：S01–S05、S07、S08、S10（后端）、S13–S15。

最近做完的：
- **S05 AI 基础**：AI 助手页面、提议与确认、代号化、规则记忆库、真实模型验收（[报告](specs/S05-ai-foundation/report.md)）。
- **规则覆盖排查**：[design/rule-coverage.md](design/rule-coverage.md)，52 条常见规矩逐条对照。其中 G1（每周工时上限，T06 `basis: minutes`）和 G4（T11 可以作为"必须遵守"的固定安排）已完成。

### 建议的下一步（用户已同意的方向）

1. **G2："至少出现一次"的规则**（如"每月至少一个完整周末休息""每两周至少连休 2 天"）：需要一个新的规则模板，编译器和独立校验器各写一份，加规则卡和随机交叉验证。工作量中等。见 rule-coverage.md 第 3 节。
2. **G3："每月第 N 个星期几"**：扩展日期条件。工作量小。
3. 每个改动都按 AGENTS.md：先补文档，再写会失败的测试，再实现。

### 用户明确说"先不做"的

- **S06（AI 规则访谈与规律追问 + 评估集）和 S09（工作台中的 AI）**：用户认为是创新功能、很难，暂缓。S06 的思路已经和用户讨论过：先用构造数据做评估集，有种子客户后再补真实说法。
- **S11（小程序）**：需要国内主体注册小程序，属于外部前提。
- **S12（试点）**：需要真实科室，不能用模拟数据代替。

### 已知的未解决问题

- 200 人规模的排班质量明显变差（S02 报告），没有优化。
- 100 人一个月在 60 秒内能排出，但通常是"到时限"而非证明最优。
- AI 层：DeepSeek 偶尔返回格式错误的工具调用，这一轮会失败（页面已提示重试）；代号化只覆盖本科室人员，提到病人或外科室人员会原样发给模型。

## 3. 环境（Windows 11 + WSL）

### Python / 后端

- `uv` **不在 PATH 上**，位于 `%APPDATA%\Python\Python311\Scripts\uv.exe`。每个 PowerShell 命令前加：
  `$env:PATH = "$env:APPDATA\Python\Python311\Scripts;$env:PATH"`
- api 的虚拟环境在 C 盘（D 盘空间不足）：`$env:UV_PROJECT_ENVIRONMENT = "$env:LOCALAPPDATA\nsched\venv-api"`。engine 不设这个变量。
- PostgreSQL：本机装有 PostgreSQL 18 服务（端口 5432），**绝对不要连接或修改它**。测试自动从它的程序创建临时实例；开发数据库用 `tools/dev/pg.py`（端口 55432）。不需要 Docker。
- Node 20.19（Windows 侧，用 Vitest 4）；浏览器验证用本机 Chrome。

### 检查与提交

- **只能通过 `bash tools/commit-checked.sh -F <消息文件>` 提交**。它先跑完整检查（engine、api、web、浏览器验证、WSL 里的 harness 检查），通过后 `git add -A` 再提交。大约 15 分钟，建议放到后台运行。
- 因为它最后会 `git add -A`：**检查运行期间不要改仓库里的文件**，否则改动会被一起提交。可以在临时目录写草稿。
- **检查运行期间不要跑其他重任务**（另一组 pytest、对 WSL 文件的大范围搜索等）。性能测试有时间门槛（如 100 人顶班候选 ≤ 2 秒），CPU 被抢时会失败；之前两次失败都是这个原因，单独重跑都通过。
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

## 5. 测试规模（最近一次完整检查）

engine 155、api 287、web 6 个单元测试 + 浏览器验证 90 项、harness 8 项，全部通过。

## 6. 跨会话记忆

上一个 agent 的记忆文件在 `C:\Users\Coldplay\.claude\projects\D--LLM-hospital-scheduling\memory\`（开发环境、DSH 验证结果、用户所在地等），会话记录在同目录的 `37deb35c-….jsonl`。如果和本文档冲突，以本文档和仓库里的文档为准。
