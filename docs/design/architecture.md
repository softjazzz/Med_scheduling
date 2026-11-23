# 系统架构（全局技术设计）

| 项目 | 内容 |
|---|---|
| 文档类型 | 全局技术设计总纲，SDD 计划层 |
| 状态 | v0.1 草案（2026-10-08） |
| 上游 | [项目原则](../constitution.md)、[PRD V1.2](../prd/2026-10-08-nurse-scheduling-prd.md) |
| 子文档 | [约束模型](constraint-model.md)、[AI 助手设计](ai-harness.md) |
| 下游 | [实施切片](../specs/README.md) |

本文只写跨模块、需要统一的内容。规则引擎的细节见约束模型，AI 层的细节见 AI 助手设计。

## 1. 系统总览

```text
┌──────────────┐   ┌──────────────┐
│ 护士长网页    │   │ 护士小程序    │   （M3 起）
│ React + TS   │   │ 微信小程序    │
└──────┬───────┘   └──────┬───────┘
       │ HTTPS /api/v1     │
       ▼                   ▼
┌────────────────────────────────────────┐        ┌──────────────────────────┐
│ 排班业务服务 nsched-api（Python）       │◀──────▶│ DSH 实例（Node，每家医院一个）│
│  · REST API、认证、租户隔离              │ 远程工具 │  · nurse-scheduling 配置   │
│  · 提议服务（唯一写入关口）              │ 发件箱   │  · nsched-bridge 插件      │
│  · 即时校验（进程内，不调用求解器）       │        └──────────────────────────┘
│  · 代号化层                             │
└──────┬──────────────────────┬──────────┘
       │ 作业队列（PostgreSQL） │
       ▼                      ▼
┌──────────────────┐   ┌──────────────────────────────┐
│ 求解 worker       │   │ PostgreSQL 16+                │
│ engine + OR-Tools │   │ 业务数据、作业队列、发件箱、审计 │
└──────────────────┘   └──────────────────────────────┘
```

| 组件 | 职责 | 不负责 |
|---|---|---|
| `engine`（Python 库） | 约束模型、编译、求解、独立校验、诊断、解释依据 | 不访问数据库，不知道租户和姓名 |
| `nsched-api` | API、认证、租户隔离、版本与并发控制、提议、即时校验、代号化、审计、发件箱 | 不直接运行耗时求解 |
| 求解 worker | 从队列领取求解、重排、试算作业，调用 `engine`，写回结果 | 不处理 HTTP 请求 |
| DSH + `nsched-bridge` | 对话、规划、调用远程工具、把提议结果回注会话 | 不直接写业务数据 |
| 网页、小程序 | 展示与交互 | 不做本地求解或校验来冒充服务端结果 |

## 2. 技术选型

| 层 | 选型 | 理由 |
|---|---|---|
| 规则引擎 | Python 3.12 + OR-Tools CP-SAT（锁定版本） | CP-SAT 在旧原型中已验证；Python 生态最成熟 |
| 业务服务 | FastAPI + Pydantic v2 + psycopg 3（直接写 SQL）+ Alembic（迁移，依赖 SQLAlchemy） | 类型校验与引擎模型共用 Pydantic；事务、行级安全会话变量、`SKIP LOCKED` 写起来直接；迁移可控 |
| 环境管理 | uv + `uv.lock` | 依赖锁定、可复现 |
| 数据库 | PostgreSQL 16 及以上，开发时用 18（JSONB；行级安全 RLS 作为租户隔离的兜底） | 一个组件同时承担数据、队列、发件箱，私有化部署更简单 |
| 作业队列 | PostgreSQL `SKIP LOCKED` 队列（自研薄封装，或 procrastinate） | 不引入 Redis，减少部署组件 |
| AI 层 | DSH，锁定 npm `latest` 标签对应的版本（当前 `0.2.0-rc.2`）；Node 24 | 团队已有 ICD 项目和 jingyun-dsh 的经验 |
| 护士长网页 | React 19 + TypeScript + Vite；Ant Design（中文 B 端组件）；排班网格自研（CSS sticky + `@tanstack/react-virtual` 行虚拟化），不用 TanStack Table，因为网格只有"人员 × 日期"一种形态 | 国内医院后台常见风格；大表需要虚拟滚动 |
| 小程序 | M3 前决定：Taro（React，可与网页共享 TS 类型）或原生 | 暂不阻塞 |
| 测试 | pytest + hypothesis（基于性质的测试）；Vitest；playwright-core 驱动本机 Chrome（浏览器验证，不下载浏览器） | 求解器和校验器交叉验证需要随机生成用例 |
| 观测 | 结构化日志 + `trace_id` 贯穿；OpenTelemetry；DSH 会话日志 | 定位问题且不泄露个人信息 |
| 部署 | Docker Compose（试点和私有化部署，S12）；每家医院一个 DSH 容器。本地开发不需要 Docker | 试点规模下足够；与私有化部署同构 |

**所有依赖必须锁定版本**（项目原则 3.7）。

## 3. 核心数据模型

### 3.1 实体

```text
tenant（医院）
 ├─ site（院区）
 └─ ward（科室）── ward_site（科室关联的院区）
     ├─ staff（人员：代号、姓名、标签、人员池、在册窗口）── staff_site
     ├─ shift_type（班种）
     ├─ rule_set（规则集，单调递增版本）
     │    └─ rule_instance（规则实例 + 记忆字段：原话、来源、有效期、确认人）
     ├─ schedule_period（排班周期：起止、状态、截止日）
     │    ├─ demand（需求）
     │    ├─ staff_request（请假、意愿）
     │    └─ roster_version（班表版本，不可变）── assignment
     ├─ solve_job（求解 / 重排 / 试算作业）── solve_result（含指标、诊断）
     ├─ change_request（换班、缺岗修复）
     ├─ history_import（历史班表导入）── ledger（台账）
     ├─ proposal（AI 提议）
     ├─ audit_event（审计）
     └─ outbox_event（发件箱）
```

### 3.2 统一规则

| 规则 | 内容 |
|---|---|
| 主键 | UUIDv7（按时间有序）；对外展示的编号另设 |
| 租户字段 | 所有业务表都有 `tenant_id` 和 `ward_id`；PostgreSQL RLS 按会话变量过滤，作为应用层之外的兜底 |
| 不可变版本 | `rule_set`、`roster_version`、`solve_result`、`audit_event` 只追加，不更新 |
| 当前指针 | "当前规则集""当前班表"用 `head` 指针 + `version` 字段表示；修改指针时用乐观并发控制 |
| 求解输入 | 每次求解前生成完整的 `ScheduleProblem` 快照，计算指纹后存储；同一指纹加同一参数，结果可复现 |
| 个人信息 | 姓名等个人信息只存在 `staff` 表；其他表只引用代号；敏感原因字段单独加密 |
| 时间 | 存 UTC；排班日期用 `date`，按科室时区解释（默认 `Asia/Shanghai`） |

## 4. 接口约定

### 4.1 REST API

- 前缀 `/api/v1`。路径以科室为作用域，如 `/api/v1/wards/{ward_id}/periods/{period_id}/rosters`。服务端校验当前用户是否有权访问该科室。
- 写请求必须带：
  - `Idempotency-Key` 请求头；
  - 请求体中的 `expected_version`（针对有版本的资源）。
- 错误统一采用 RFC 9457（`application/problem+json`）：`{type, title, status, code, detail, trace_id, errors[]}`。业务错误码使用稳定的字符串，如 `VERSION_CONFLICT`、`RULE_INVALID`、`INFEASIBLE`。
- 长时间运行的操作（求解、重排、试算）返回 `202` 和作业编号；前端轮询作业状态，或通过 SSE 订阅。
- OpenAPI 文档由代码生成，前端 TypeScript 类型由 OpenAPI 生成，不手写。*现状（S08-Q8）：多数接口还没有声明响应模型，前端类型暂时手写在 `web/src/api/types.ts` 一个文件中；补齐响应模型后改为生成。*

### 4.2 DSH 远程工具

- 格式约定：输入 `nsched-tool-input/v1`，输出 `nsched-tool-result/v1`（见 AI 助手设计第 4 节）。
- 工具由 `nsched-api` 提供，路径为 `/internal/tools/{tool_id}`，只允许 DSH 实例在内网调用。身份由会话绑定信息注入，不接受模型传入的身份参数。
- 工具输入输出中只出现代号，不出现姓名。

## 5. 关键流程

### 5.1 生成排班

```text
护士长点"生成" → API 校验周期状态，生成 ScheduleProblem 快照（含指纹）→ 入队 → 202
worker 领取 → engine 分阶段求解 → check 独立校验（违规必须为 0）
  → 写 solve_result（状态、各阶段目标值、指标、诊断）
  → 可行时：写新的 roster_version（草案）
  → 不可行时：只写诊断，不写班表
前端轮询 / SSE → 展示结果
```

### 5.2 手工修改与即时校验（≤ 300ms）

- 修改单元格时，`nsched-api` 在进程内调用 `engine.check` 的增量模式，只检查受影响的人员和日期窗口，**不调用求解器**。
- 保存时创建新的 `roster_version`，并记录有无硬违规。有硬违规的版本 `publishable=false`。

### 5.3 换班与缺岗修复

2026-11-16工作台外观见[S25](../specs/S25-aurora-workbench/spec.md)：UI4外壳、玻璃面板与本地字体；保留服务端即时校验/合计、原虚拟行高与overscan。短周期列铺满，长周期保留横向滚动；不修改本节业务流程。

- 换班：候选人列表 = 对每位候选人模拟互换后运行 `check`，只保留不违规的人。提交时再校验一次，然后走审批。
- 缺岗修复：用当前已发布版本作为基线（`T12 Stability`），已发布班次作为 `Fixed`；被修复的缺岗格子显式解除固定。求解结果作为待确认的修复方案，护士长确认后生成新版本，并通知相关人员。

2026-10-27界面接线见[S22](../specs/S22-absence-workbench/spec.md)，具体后端语义沿用S10：先保存候选版本但不移动当前/已发布指针，人工确认后重新校验并发布；`repairs.expected_version`对应已发布基线，`publish.expected_version`对应当前班表头，两者在存在未发布草案时不同。界面过期后不自动换版本重试；重新开始不会撤销已登记请假。

### 5.4 AI 提议与确认

见 AI 助手设计第 3 节：提议、确认、再校验、执行、写发件箱，最后由 `nsched-bridge` 回注会话。

## 6. 部署与环境

| 环境 | 位置 | 组成 | 数据 |
|---|---|---|---|
| 本地开发 | 美国（你的电脑） | 本机 PostgreSQL 程序创建的独立实例（测试时自动创建临时实例，不连接本机已有的数据库服务）+ nsched-api、worker、前端开发服务器直接运行；DSH 在 WSL 中运行（可选）。不需要 Docker | 只用合成数据 |
| 演示 / 测试 | 境内云（试点前搭建） | 同生产 | 合成数据 |
| 试点生产 | 境内云（阿里云或腾讯云等） | Compose；每家医院一个 DSH 容器；PostgreSQL 每日备份 | 真实数据，不出境 |
| 私有化部署 | 医院内网 | 与生产相同的部署包；模型可换成院内部署的开源模型 | 数据不出院 |

**合成数据生成器**是一等公民：可以按规则卡和规模（30 / 50 / 100 / 200 人）生成科室、人员、请假、意愿和历史班表。开发、测试、演示和 AI 评估都依赖它。

## 7. 安全与合规落地

| PRD 要求 | 技术措施 |
|---|---|
| 租户隔离 | 应用层按认证信息注入租户；数据库 RLS 兜底；每家医院独立 DSH 容器 |
| 权限 | 角色：护士长、护士、护理部（V2）、实施人员；接口按角色授权；实施人员访问客户数据须经授权并留痕 |
| 敏感信息 | 敏感原因字段加密存储；日志不记录姓名和原因；发送给模型前代号化 |
| 数据不出境 | 生产环境部署在境内；开发人员默认无生产数据访问权限；排查问题只用脱敏日志 |
| 审计 | 发布、变更、提议确认、规则修改、数据导出全部写 `audit_event` |

## 8. 测试策略

| 层 | 方法 | 门槛 |
|---|---|---|
| 约束模板 | 每个模板做单元测试：编译后可行解经 `check` 违规为 0；人为构造的违规能被 `check` 准确识别 | 全部通过 |
| 求解与校验交叉验证 | hypothesis 随机生成问题：求解结果必须通过 `check`；`check` 判定合法的手工班表，加入 `Fixed` 后求解必须可行 | 无反例 |
| 规则卡回归 | R1–R14 及后续卡片作为夹具，覆盖可行、不可行、重排 | 全部通过 |
| 性能基准 | 规则卡组合 × 规模，记录首个可行解时间和完整返回时间 | 不超过约束模型第 8 节的门槛 |
| API | 契约测试：并发冲突 409、幂等、越权 403、错误格式统一 | 全部通过 |
| AI 评估 | AI 助手设计第 10 节的评估集 | 不退化 |
| 端到端 | Playwright：主流程 + 窄屏 + 控制台无错误 | 全部通过 |

开发方式：**测试驱动**。每个切片先把 `spec.md` 的验收标准写成会失败的测试，再实现。

## 9. 代码仓库

```text
nurse-scheduling/            新建 Git 仓库（monorepo）
  docs/                      constitution、prd、design、specs
  engine/                    规则引擎（Python 库）
  api/                       nsched-api 与 worker（Python）
  web/                       护士长网页（React）
  miniapp/                   小程序（M3）
  dsh/                       nurse-scheduling 配置与 nsched-bridge 插件（TypeScript）
  tools/                     合成数据生成器、脱敏工具、基准测试
  deploy/                    Compose、环境模板
```

## 10. 决策与待决策

| 编号 | 问题 | 决策 / 建议 |
|---|---|---|
| A1 | 新仓库放在哪里？旧原型代码怎么处理？ | **已决定（2026-10-08）**：新仓库 `D:\LLM\nurse-scheduling`；`D:\LLM\hospital-scheduling` 原样保留，只作参考 |
| A2 | 旧 AGENTS.md 的三 Agent 协作流程还要不要？ | **已决定（2026-10-08）**：不保留。新 AGENTS.md 只保留"读项目原则、测试先行、证据化报告" |
| A3 | 小程序框架 | M3 开始前决定 |
| A4 | 境内云厂商 | 与国内合作方一起决定（PRD Q9） |

## 10. 院方采购场景组织树、角色与双层 RLS 扩展（S27，2026-11-23）

对应 [PRD V1.3 §17.1、§17.5](../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) 与 [S27 规格](../specs/S27-org-staff-authorization/spec.md)。本节为增量扩展，保留既有 `tenant` / `site` / `ward` / `user_ward` 的单病区向后兼容：

- **组织层级**：复用 `site` 作为院区（对外称 `campus`），新增 `department`（同租户复合外键绑定院区），`ward.department_id` 可空以兼容历史单病区与 R11 `ward_site`。
- **双层 Fail-Closed RLS**：在既有 `app.tenant_id` 租户隔离之上，`db.tx()` 注入事务级组织与身份 GUC（`app.read_ward_ids`、`app.write_ward_ids`、`app.actor_role`、`app.actor_user_id`、`app.actor_staff_id`），缺省空集一律 fail-closed；`ai_event` 经 `ai_session` 继承病区读写 RLS；`staff_pregnancy_lactation` 与 `user_org_scope` 独立施加最小可见与防自提权 RLS。
- **五角色统一解析与隐私解耦**：`auth.py::load_principal` 作为唯一身份与授权范围解析入口（`ai/gateway.py` 复用），将排班写权、私密规则读权、孕哺可见/写权与专员管理权解耦；公开班表及所有 `nurse` 可达只读接口由服务端强制剥离他人能级、手机号、孕哺与计薪敏感字段。
