# S34（4A）批量框选填班、按岗位泳道双视图、跨周复制三冲突策略与护理部三态进度看板 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已修订（待 `s34-auditor` 复审）**：基于分支 `codex/s25-aurora-workbench`、采购开发计划 4A、SaaS 融合蓝图 4A 交互规格及 S26–S33 既有契约编写，已逐项吸收第 1 轮只读审计（#123）全部 2 P1 / 4 P2 |
| PRD 覆盖 | [PRD V1.3 §17.1、§17.2、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.5、3.1–3.6、5；[采购开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 4A；[医院护理排班 SaaS 融合复刻蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) §二、§三、§四.2、§六 |
| 前置 | S25（UI4 极光工作台）、S26（1B 同日多班）、S27（1A 三层组织与双层 RLS）、S28（1C 合成基准）、S29（2A 模板与规则治理）、S30（2B 完整日期约束）、S31（2C 周审批发布与工作台双胶囊）、S32（3A 大科联合求解）、S33（3B 14 天拆两周独立审批发布）已完成 |

## 1. 目标与范围边界

在**零数据库迁移（复用 `0018` 既有表与双层 fail-closed RLS）、零破坏既有单周期与双周审批发布契约、零破坏既有 591 项真实浏览器 E2E 与 200 人网格虚拟滚动性能（`p95 <= 33ms`）、严守服务端为准与历史不可变原则**的前提下，交付采购阶段四首条业务线 `4A 批量编辑与护理部看板` 并顺势落地蓝图 4A 融合交互：

1. **服务端批量区域编辑与跨周复制三冲突策略（后端 API）**：
   - 新增批量区域编辑 API（`POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/batch-edit`）与跨周复制 API（`POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/copy-from-week`）；
   - 支持 `override`（覆盖未锁定）、`skip_filled`（跳过已有工作班）、`empty_only`（仅填纯空白格）三种正交冲突策略；
   - **锁定格与已发布周期双层强保护**：已发布周期（`published_version IS NOT NULL`）一律返回 `409 PERIOD_PUBLISHED` 拒绝批量覆写或跨周复制；未发布周期内已锁定格（以服务端 `parent.locks` 为准）在任何策略下绝不静默覆盖，并在响应中返回 `skipped_locked` 列表与数量；
   - **跨月边界显式保护**：跨周复制检测源周与目标周所属自然月，跨月未显式确认时返回 `422 CROSS_MONTH_COPY_CONFIRM_REQUIRED`，显式确认后仍由服务端重跑完整规则校验（含自然月夜班上限与跨周 48h 夜班间隔）；
   - **严格组织范围鉴权**：写入受 `write_ward_ids` 约束；跨病区复制严格校验 `cross_ward_copy_ward_ids`（专员）与读写范围（管理角色）；`nurse` 一律 `403`；成功写入产生不可变新版本并记录 `audit_event`；严守 S05 AC-09 不越界调用 `save_rule_set(`。
2. **按周编辑、按月查看、月度汇总与月度 Excel/打印导出**：
   - 新增按月聚合查询 API（`GET /api/v1/wards/{ward_id}/rosters/monthly?month=YYYY-MM`）与月度 Excel 导出 API（`GET /api/v1/wards/{ward_id}/rosters/monthly/export.xlsx?month=YYYY-MM`）；
   - 同一病区在同一自然月内聚合所有与该月重叠的周周期，跨月周按该自然月起止日精确裁剪；对管理角色优先取 `published_version`，未发布周回退 `roster_version` 并显式标示草案周与草案水印；对 `nurse` 仅聚合已发布周且脱敏（用 `scheduled_minutes` 替代 `paid_minutes`，不暴露草稿、锁与管理备注）；
   - 月度出勤天数、休息天数、夜班数、周末/节假日天数、工时与班次统计 100% 由服务端计算，月视图、月度 Excel 与月度打印视图（`#/print-monthly/<wardId>/<month>`）数据完全一致。
3. **护理部按大科三态进度看板与今日概览 API**：
   - 新增按大科三态进度看板 API（`GET /api/v1/dashboard/department-progress`）与今日概览 API（`GET /api/v1/dashboard/today-overview`）；
   - 按 `院区 → 大科 → 病区` 聚合指定周或指定自然月的三态进度：`draft`（草稿）/ `pending_approval`（待审批）/ `published`（已发布）；
   - 明确记录 PRD §17.9 “完成”归并口径为**可配置默认假设**：默认 `completion_rule = "published_only"`（仅 `published` 计为完成，`approved` 归入待发布/待审批栏并单列 `approved_pending_publish_count` 透明披露），同时支持 `completion_rule = "approved_or_published"` 查询参数以备院方口径确认后零改码切换；
   - 今日概览返回指定日期各可读病区的在岗、夜班、听班、休假、缺口告警、待审批与待处理摘要；所有看板接口严格按角色组织范围隔离与 PostgreSQL RLS 过滤，`nurse` 访问返回 `403 ROLE_FORBIDDEN`，防 N+1 批量查询。
4. **工作台批量框选填班与修饰键快捷体系**：
   - `RosterGrid.tsx` 支持鼠标拖拽矩形框选与 `Shift + 点击` 扩展框选；多格选中时在工作台班表区域顶部浮现 `BatchActionBar`，支持选择班次、冲突策略（覆盖未锁定 / 跳过已有 / 仅填空白）、批量填班、批量清除、一键撤销/重做及锁定格跳过提示；
   - 支持修饰键快捷操作：`Shift + 拖拽` 快速复制源格班次、`Alt + 点击` 一键清除未锁定格、`L` 键切换选中格锁定、`Escape` 取消框选、`Ctrl/Cmd + Z` / `Ctrl/Cmd + Y` 撤销重做；
   - **零破坏既有交互与性能**：普通单击继续打开 `CellPopover`，方向键导航继续有效，200 人虚拟滚动保持 `ROW_HEIGHT = 41` 与 `p95 <= 33ms`。
5. **按组排序、按岗位泳道双视图与卡片外观自定义器**：
   - 工作台支持「按人员行（默认）」与「按岗位/班次泳道」双视图切换；按人员行支持「按代号（默认）」与「按护理分组」排序，按组排序时展示组内同日同班/错开视觉标识；
   - 卡片外观自定义器支持密度（`舒适 41px 默认` / `紧凑 34px`）、工时列显隐（默认开）、护理分组标签显隐（默认关），配置持久化至 `localStorage`（`nsched.workbench.appearance.v1`），默认状态与既有视觉、字体大小及 S25/S08 E2E 100% 兼容。
6. **跨周复制弹窗与月视图汇总、护理部看板页、今日概览页**：
   - 工作台新增跨周复制弹窗（`CrossWeekCopyModal`）：选择源周周期与三冲突策略，调用服务端 `dry_run` 预览受影响格数、锁定跳过格数及跨月提示，确认执行后即时展示服务端校验结果并提供一键撤销（切回原 head 版本）；
   - 工作台支持切换只读「月汇总」视图浏览自然月排班矩阵与汇总、导出月度 Excel 与打开月度打印页；
   - 新增「护理部进度看板」页（`#/dept-dashboard`）与「今日概览」页（`#/today`）：侧边栏按角色可见（`nursing_dept` / `dept_head_nurse` 侧边栏展示新入口，`head_nurse` / `scheduler_specialist` 保留既有 8 项侧边栏菜单并通过顶栏快捷按钮进入今日概览，`nurse` 隐藏且直访受 403 保护），支持按院区/大科/状态筛选及点击病区直达工作台对应周期。

### 明确非目标（Out of Scope）

- **不做 4B 移动端微信小程序 / 门户 H5、护士实名绑定、周四 24:00 意愿截止锁、请假防撞日历、开放班认领与换班/加减班申请审批流**；
- **不做 4C 分级听班轮转配置、呼叫发起、到岗签到、交接记录与听班事件台账**；
- **不做 4D 三口径工时台账、阶梯/标准/月固定调休与夜班费跨月冻结差额核算**；
- **不做 4E HR / 门禁 / 绩效外部接口联调与 SaaS 商业化计费/算力点模块**；
- **不新增数据库迁移（`0018` 保持为 head）**。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S34-Q1 | **零数据库迁移复用现有 `0018` 表结构与双层 RLS**。批量编辑与跨周复制直接通过 `insert_version` + `move_head` + `invalidate_active_approvals` + `audit.record` 落不可变 `roster_version`；跨病区复制授权直接复用 `user_org_scope.allow_cross_ward_copy` 与 `Principal.cross_ward_copy_ward_ids`；月度聚合与护理部看板基于 `schedule_period` / `roster_version` / `roster_approval` / `site` / `department` / `ward` 只读批量查询；卡片外观配置持久化在浏览器 `localStorage`。 | 零 schema 变更风险、零 S23 升级/降级链扰动，同时满足宪法 §3.3 历史不可变与 §3.5 多租户 RLS 隔离。 |
| S34-Q2 | **三种冲突策略定义正交且语义明确**：① `override`（覆盖未锁定）：覆盖所有未锁定格；② `skip_filled`（跳过已有工作班）：跳过当前主班为工作班（`state == "work"`）或已有听班的格子，允许填充空白格（`""`）与休息占位（`state == "rest"`）；③ `empty_only`（仅填纯空白格）：仅当目标格主班为空（`""`）且无任何听班安排时才写入，已有任何主班（含 `"休"`）或听班一律跳过。 | 兼顾临床“先铺底再补漏”（`empty_only`）、“保工作班改休息位”（`skip_filled`）与“整片重排”（`override`）三种真实高频场景，且每类策略均具备可区分的断言边界。 |
| S34-Q3 | **已发布周期与锁定格执行服务端+前端双层强保护**。对 `published_version IS NOT NULL` 的周期，服务端 `batch-edit` 与 `copy-from-week` 直接返回 `409 PERIOD_PUBLISHED`（必须走既有的缺岗修复/换班/单格显式解锁流程）；对未发布周期内的锁定格，服务端始终以数据库 `parent.locks` 为唯一准绳，绝不覆写，并在返回体中显式给出 `skipped_locked` 与 `skipped_locked_count`。若最终 `applied_count == 0`，服务端返回 `200` 且 `no_op: true, version: null`（不制造空版本号与噪声审批失效）。 | 严格遵守宪法 §2.4（已发布班次是硬固定）与 §3.1（服务端为准），避免前端绕过或无意义版本膨胀。 |
| S34-Q4 | **跨月复制保护默认开启且可显式确认**。跨周复制将源周按天偏移映射到目标周（要求同长度周周期，默认 7 天）；当源周与目标周涉及的自然月集合不完全相同时，若 `allow_cross_month=false`（默认），服务端返回 `422 CROSS_MONTH_COPY_CONFIRM_REQUIRED` 并附 `source_months` 与 `target_months`；显式传入 `allow_cross_month=true` 后放行复制并强制跑全量服务端校验（含自然月夜班上限与跨周 48h 间隔），审计详情记录 `cross_month: true`。 | 落实采购计划 4A“跨月限制”与临床防误把上月模板跨月盲贴导致月夜班超标的需求。 |
| S34-Q5 | **护理部看板三态进度“完成”归并口径为可配置默认假设（PRD §17.9）**。将 4 态工作流映射为三态：`draft`（无周期/无班表/草稿/驳回/失效）、`pending_approval`（待审批，及默认模式下的已审批待发布）、`published`（已发布）。默认 `completion_rule = "published_only"`（仅 `published` 计入 `completed_count`），响应中同时披露 `approved_pending_publish_count` 与 `completion_rule`；提供 `completion_rule = "approved_or_published"` 参数，待 PRD §17.9 院方最终确认后无需改代码即可切换。 | 透明显式标注默认假设，严格遵循 PRD §17.9 与项目文档规范。 |
| S34-Q6 | **侧边栏按角色增量扩展，零破坏 S25 既定 8 项菜单断言与虚拟滚动性能**。`nursing_dept` 与 `dept_head_nurse` 在 `.app-sider` 额外可见「今日概览」与「护理部看板」；`head_nurse` 与 `scheduler_specialist` 保持 `.app-sider .ant-menu-item` 严格 8 项（100% 兼容 `aurora-workbench.mjs` 既有断言）并在顶栏提供「今日概览」快捷入口；`nurse` 隐藏上述入口且 API/路由双层 403。工作台默认状态（人员行 + 舒适密度 41px + 显示工时 + 隐藏分组标签 + 无多格选中）保持与 S25/S08 DOM/字体/行高完全一致。 | 保证既有 591 项 E2E（含 `aurora-workbench.mjs` 与 `grid-200.mjs`）100% 零改动全绿。 |

---

## 3. 可测试验收标准（AC-01 ~ AC-08）

### AC-01：服务端批量区域操作与跨周复制 API
- **批量区域操作（`POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/batch-edit`）**：
  - 支持 `action = "fill"`（需有效在用 `shift_code`）与 `action = "clear"`（清空主班），支持 `strategy ∈ {"override", "skip_filled", "empty_only"}` 与 `dry_run: bool`；
  - 严格校验三种策略的正交行为：`override` 覆盖未锁定格；`skip_filled` 跳过已有工作班或听班、允许写入空白与休息占位；`empty_only` 仅写入主班为空且无听班的纯空白格；
  - **强保护与并发**：
    - 目标周期已发布（`published_version IS NOT NULL`）→ `409 PERIOD_PUBLISHED`；导入历史周期 → `409 PERIOD_IMPORTED`；
    - 目标格位于服务端 `parent.locks` → 在任何策略下均**不被修改**，返回 `skipped_locked` 与 `skipped_locked_count`；
    - `expected_version` 不匹配 → `409 VERSION_CONFLICT`（附 `current_version`）；支持 `Idempotency-Key` 幂等重放；
    - `batch-edit` 仅操作 `slot="primary"`：无论 `action="fill"` 还是 `action="clear"`，均无损保留所有格（含目标格）的非主班听班记录（`standby`/`oncall_tier2`/`oncall_tier3`）与既有合法跨区支援记录，绝不静默丢班；
    - 支持 `expected_version = 0`（空白周期基于在册人员空网格创建 v1）；`dry_run = true` 为只读预览不写 `idempotency_key` 与审计，仅 `dry_run = false` 强制 `Idempotency-Key` 幂等；
    - 写入生效（`applied_count > 0`）时生成不可变新版本、失效原活跃审批、返回最新服务端校验摘要（`hard_violations`, `publishable`）并记录 `audit_event(action='roster.batch_edit')`；`applied_count == 0` 时返回 `200`（`no_op: true, version: null`）且不创建冗余版本。
- **跨周复制（`POST /api/v1/wards/{ward_id}/periods/{period_id}/rosters/copy-from-week`）**：
  - 支持同病区跨周复制与跨病区跨周复制，支持 `strategy ∈ {"override", "skip_filled", "empty_only"}`、`allow_cross_month: bool`、`include_oncall: bool`、`dry_run: bool`；
  - 源周期与目标周期相同 → `422 COPY_SAME_PERIOD`；长度不等 → `422 COPY_PERIOD_LENGTH_MISMATCH`；源周期无班表 → `409 SOURCE_NO_ROSTER`；目标周期已发布 → `409 PERIOD_PUBLISHED`；
  - **跨区支援排除与听班 `service_scope` 重绑/鉴权**：
    - 显式排除源周期中的 `is_external_support = true` 记录及主班外派记录（`service_scope.level == "ward"` 且 `service_scope.id != source_ward_id`），杜绝跨周污染或触发 `FORBIDDEN_EXTERNAL_SUPPORT`；
    - 当 `include_oncall = true` 时：`standby` 的 `service_scope` 重绑为目标病区 `{"level":"ward","id":str(target_ward_id)}`；`oncall_tier2`/`oncall_tier3` 须按目标病区拓扑经 `Principal.can_use_service_scope` 复核（无权则跳过并计入 `skipped_forbidden_scope_count`）；所有复制出的记录一律重生成全新 `assignment_id`；
  - **跨月边界保护**：源/目标周跨自然月且 `allow_cross_month=false` → `422 CROSS_MONTH_COPY_CONFIRM_REQUIRED`（含 `source_months`、`target_months`）；显式 `allow_cross_month=true` 后放行复制并重跑完整服务端校验；
  - **权限与审计**：
    - 写入严格受 `write_ward_ids` 鉴权；跨病区复制对排班专员严格校验源/目标病区均在 `cross_ward_copy_ward_ids` 中（否则 `403 CROSS_WARD_COPY_FORBIDDEN`），对 `dept_head_nurse`/`nursing_dept` 校验源病区在 `read_ward_ids` 且目标病区在 `write_ward_ids`，跨租户源病区返回 `403 WARD_FORBIDDEN`；`nurse` 调用任一写入接口返回 `403 ROLE_FORBIDDEN`；
    - 成功复制记录 `audit_event(action='roster.copy_from_week')`；全切片代码严守 S05 AC-09 不新增越界 `save_rule_set(` 调用。

### AC-02：按月查看、月度汇总与月度 Excel / 打印导出
- **按月聚合 API（`GET /api/v1/wards/{ward_id}/rosters/monthly?month=YYYY-MM`）**：
  - 非法 `month` 格式 → `422 MONTH_INVALID`；
  - 聚合该病区所有与 `[month_start, month_end]` 重叠的周周期（按 `planned`+已发布优先及 `start_date ASC, id ASC` 确定性裁剪），跨月周仅裁剪并统计落在该自然月内的日期；
  - 管理角色/专员优先取每周期 `published_version`，未发布周回退 `roster_version` 并在 `periods[]` 显式标记 `is_draft: true` 及顶层 `has_draft_weeks: true`；
  - 服务端按各周期版本对应的 `solve_input` 快照精确计算每人月度 `work_days`、`rest_days`、`nights`、`weekends`、`holidays`、`paid_minutes`、`shift_counts` 及每日班次人数 `day_counts`；
  - **`nurse` 防侧信道与脱敏边界**：仅聚合已发布周期，绝不返回未发布草稿周；顶层 `has_draft_weeks` 恒返回 `false`（不泄露草稿周存在）；`periods[]` 仅含已发布周且剥离 `hard_violations`、`note`、`active_approval`、`week1_dependency_stale`；用 `scheduled_minutes` 替换 `paid_minutes` 且不含任何他人敏感字段（手机号、孕哺、工号等）。
- **月度 Excel 与打印一致性**：
  - `GET /api/v1/wards/{ward_id}/rosters/monthly/export.xlsx?month=YYYY-MM` 复用同一服务端聚合函数生成 `.xlsx`（含「月度排班表」与「月度汇总」两个工作表），当 `has_draft_weeks=true` 或任一周期存在硬违规时在标题、工作表名与文件名携带“草案”水印，并同事务写入 `audit_event(action='roster.monthly_export')`；`nurse` 导出当月无任何已发布周时返回 `403 ROSTER_NOT_PUBLISHED`；
  - 自动化测试解析导出 `.xlsx` 单元格与汇总表数值，断言与 JSON API 返回 100% 一致；月度打印视图 `#/print-monthly/<wardId>/<month>` 直接消费同一接口并在含草案周时渲染“草案”水印。

### AC-03：护理部按大科三态进度看板与今日概览 API
- **护理部三态进度看板（`GET /api/v1/dashboard/department-progress`）**：
  - 支持 `granularity=week|month`、`date=YYYY-MM-DD` / `month=YYYY-MM`、`campus_id`、`department_id`、`status=draft|pending_approval|published` 与 `completion_rule=published_only|approved_or_published`（默认 `published_only`）；
  - 按 `院区 → 大科 → 病区` 返回各病区三态进度、原始 `workflow_status`、当前版本号/发布版本号、硬违规数、第 1 周依赖过期标记及 `periods[]` 周期明细（`granularity=month` 时单病区多周按木桶规则归并：无周期或任一周 `draft` → `draft`；否则任一周 `pending_approval` → `pending_approval`；全部周已发布 → `published`），以及大科级与全局级三态计数、完成率与 `completion_rule` 标注；
  - **组织隔离与防 N+1**：仅返回当前用户 `read_ward_ids` 范围内的数据（经 PostgreSQL RLS 双层隔离）；显式筛选无权 `campus_id` 或 `department_id` 返回 `403 ORG_SCOPE_FORBIDDEN`；`nurse` 返回 `403 ROLE_FORBIDDEN`；单次请求数据库查询数恒定（`<= 6` 条 SQL，不随病区/大科数线性增长）。
- **今日概览（`GET /api/v1/dashboard/today-overview`）**：
  - 支持 `date=YYYY-MM-DD`（默认当日）、`campus_id`、`department_id` 筛选；
  - 权威版本取 `coalesce(published_version, roster_version)` 并返回 `has_roster`、`published`、`is_draft`，返回可读范围内各病区当日 `on_duty_count`、`night_count`、`oncall_count`、`rest_count`、`leave_count`、`shortage_count`、`pending_approvals_count`、`action_needed_count` 与汇总指标（全部在恒定批量 SQL 内完成，零 N+1 `solve_input` 查询）；
  - 严格按组织范围隔离，显式越权筛选返回 `403 ORG_SCOPE_FORBIDDEN`，`nurse` 返回 `403 ROLE_FORBIDDEN`。

### AC-04：工作台批量框选填班与修饰键快捷体系
- 在 `Workbench.tsx` + `RosterGrid.tsx` 中：
  - 鼠标左键按住并拖拽跨越多个格子时高亮矩形选区（`data-batch-selected="true"`），释放后在班表上方展示浮动批量操作条 `BatchActionBar`；
  - `Shift + 点击` 从锚点格扩展矩形选区；
  - 批量操作条支持选择班种、选择策略（`覆盖未锁定` / `跳过已有` / `仅填空白`）、点击「批量填班」或「批量清除」、点击「撤销」/「重做」一键回退整批变更、并清晰提示已跳过的锁定格数量；
  - 修饰键快捷操作：`Shift + 拖拽` 快速复制源格班次到拖拽区域；`Alt + 点击` 一键清空未锁定格；`L` 键切换选中格锁定态；`Escape` 退出多选；
  - **已发布周期前端双层保护**：当 `period.published_version !== null` 时，前端禁用批量操作条填班/清除动作，拦截 `Shift + 拖拽` 与 `Alt + 点击` 写操作并提示需单击格子填写解锁理由修改（与服务端 `409 PERIOD_PUBLISHED` 双层对齐）；
  - 既有单格单击打开 `CellPopover`、方向键导航及 200 人虚拟滚动（`p95 <= 33ms`、DOM 节点有界）100% 保持正常。

### AC-05：按组排序、按岗位泳道双视图与卡片外观自定义器
- **按组排序与同组标识**：工作台支持切换「按代号（默认）」与「按护理分组」排序；按分组排序时同组护士相邻排列，展示组标识并在同组同日格上标注同班/错开状态（`data-group-sync`）；
- **双视图切换**：支持「按人员（默认）」与「按岗位泳道」切换；泳道视图按班次/听班岗位分行展示每日在岗人员胶囊与人数统计，支持点击成员格触发编辑或切回人员视图；
- **卡片外观自定义器**：支持切换密度（`舒适` / `紧凑`）、开关「显示工时列」与「显示护理分组标签」，刷新页面后从 `localStorage` 恢复配置；未修改时的默认外观与既有 S25 视觉、字体尺寸、单格单 `.shift-pill` 及 41px 行高 100% 兼容。

### AC-06：跨周复制弹窗
- 工作台对未发布周期提供「跨周复制」入口，打开 `CrossWeekCopyModal`；
- 支持选择源周周期（默认当前病区最近已有班表的周周期，若用户具备跨病区复制授权则可选已授权源病区）、选择三种冲突策略（`仅填空白` / `跳过已有` / `覆盖未锁定`）；
- 切换源周或策略自动调用服务端 `dry_run=true` 预览受影响格数、被保护的锁定格数、跳过格数及是否跨月（跨月时展示显式确认勾选框）；
- 确认执行后调用 `copy-from-week` 生成新版本、切换视图并自动刷新服务端即时校验，同时展示「撤销本次复制」操作（遵循宪法 §3.3 历史不可变分流：当 `previous_version > 0` 时调用 `POST .../rosters/{previous_version}/adopt` 回切原版本；当 `previous_version == 0` 首次复制到空白周时，通过 `POST .../rosters` 写入新的空白版本清空还原，绝不调用不存在的 `adopt(0)`）。

### AC-07：护理部三态进度看板页、今日概览页与月视图汇总
- **护理部三态进度看板页（`#/dept-dashboard`）**：
  - `nursing_dept` 与 `dept_head_nurse` 侧边栏可见；支持按周/按月切换、按院区/大科/状态筛选，展示大科三态汇总进度与病区明细；点击任意病区直达工作台并自动选中该病区与对应周周期；
- **今日概览页（`#/today`）**：
  - `nursing_dept` / `dept_head_nurse` 侧边栏可见，`head_nurse` / `scheduler_specialist` 可经顶栏快捷入口直达（保持 `head_nurse` 侧边栏 8 项不变）；展示当日在岗/听班/休假/缺口/待审批/待处理指标与病区明细，支持点击病区直达工作台；
  - `nurse` 角色侧边栏不展示两页入口，直接输入 hash 访问显示无权限提示且不泄露管理数据；
- **月视图汇总**：
  - 工作台支持切换只读「月汇总」视图，按自然月展示拼接后的排班网格（清晰标识已发布周与草案周）、服务端月度出勤/夜班/工时汇总，并提供「导出月度 Excel」与「打印月表」操作。

### AC-08：真实 Chrome 桌面 `1440×900` 与移动 `390×844` 端到端验收
- 新增 `web/e2e/s34-batch-edit-dashboard.mjs` 并接入 `web/e2e/run.mjs`，覆盖：
  - 批量拖拽/Shift+点击框选填班、锁定格跳过提示、Undo/Redo、修饰键操作；
  - 跨周复制弹窗预览、跨月确认拦截与放行、执行后校验与撤销；
  - 按组排序、按岗位泳道双视图切换、卡片外观自定义器 `localStorage` 持久化；
  - 月视图汇总只读浏览与月度 Excel 导出校验；
  - `nursing_dept` / `dept_head_nurse` 访问护理部三态看板与今日概览、筛选与点击直达工作台，以及 `nurse` 403 边界；
- 桌面 `1440×900` 与移动 `390×844` 均达到：**0 console error、0 pageerror、0px 水平溢出**；
- 200 人网格滚动性能测试 `grid-200.mjs` 保持 `p95 <= 33ms` 零退化；既有 591 项 E2E 断言 100% 全绿。
