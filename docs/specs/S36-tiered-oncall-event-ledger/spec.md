# S36（4C）分级听班与事件台账 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格编写完成（待审计）**：基于分支 `codex/s25-aurora-workbench`、开发计划 4C（PRD §17.3）及 1B 路线 A 听班约定编写 |
| PRD 覆盖 | [PRD V1.3 §17.3、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.4、2.5、3.1、3.3–3.6、5；[S26 规格](../S26-multi-assignment-compatibility/spec.md)；[S27 规格](../S27-org-staff-authorization/spec.md)；[S31 规格](../S31-weekly-approval-publish-workbench/spec.md)；[S35 计划](../S35-requests-open-shifts-mobile-h5/plan.md) |
| 前置 | S23（升级预检/演练）、S25（极光工作台 8 项侧边栏与 200 人滚动基线）、S26（1B 路线 A 多班与听班槽位）、S27（1A 三层组织树、五角色授权与双层 RLS）、S31（2C 周发布与 PC 通道守卫）、S35（4B BCC 私发通知与 `#/mobile` 门户 H5）已完成 |

---

## 1. 目标与范围边界

在严守**路线 A“听班本身不计为出勤，仅通过事件台账记录精确呼叫/到岗/交接时间轴与实到分钟数 `actual_on_duty_minutes`”**原则下，交付覆盖病区、大科、院区三级组织的分级听班配置、分级发布与事件台账闭环：

1. **分级听班配置与轮转维护**：分别维护病区级**备班**（`standby`）、大科级**二值**（`oncall_tier2`）、院区级**三值**（`oncall_tier3`）的名称、描述、分组、班次代码/默认时段、人员资格名单与轮转顺序，按角色与组织范围严格鉴权；
2. **分级发布与跨日关联**：二值按大科独立排班并发布、三值按院区独立排班并发布（均受 PC 通道守卫并触发 BCC 通知），备班随病区周发布生效；呼叫事件强制关联权威已发布听班班次与归属日 `duty_date`，跨午夜呼叫/签到/交接仍精确归属该听班班次与归属日；
3. **呼叫 → 签到到岗 → 交接事件生命周期与幂等**：实现 `called -> arrived -> handed_over` 及 `called -> cancelled` 状态机；支持护士本人或有权管理者执行签到到岗与交接；相同 `Idempotency-Key` 重复签到幂等重放，不同 key 对已签到事件重复签到返回 `409 ONCALL_ALREADY_ARRIVED`；交接时服务端精确计算 `actual_on_duty_minutes` 并触发 BCC 通知；
4. **在岗冲突拦截**：在呼叫与签到两个时机同步检测目标护士是否已有另一进行中的听班到岗事件，或正处于任意已发布主班工作时段内（含跨午夜前一日夜班延伸段），命中即拦截返回 `409 ONCALL_DUTY_CONFLICT` 并附冲突来源；
5. **跨区只读隔离与台账导出一致**：按病区/大科/院区组织范围与 PostgreSQL 双层 RLS 严格隔离，跨大科/跨院区/跨租户读取返 `403` 或空集，护士仅可读本人事件且剥离敏感字段；支持按范围/日期/级别导出 `.xlsx` 事件台账，与 JSON 列表 100% 一致并写 `audit_event`；
6. **数据库迁移 `0020` 与前后端端到端交付**：交付迁移 `0020`（4 张新表、复合 FK、双层 fail-closed RLS + 护士防非签到列篡改触发器、有状态降级守卫）、S23 同步至 `0020`、PC 端 `#/oncall` 页面（保 `head_nurse` 侧边栏严格 8 项）、移动端 `#/mobile` 听班签到入口及真实 Chrome 双端 E2E 回归。

### 1.1 明确非目标（Out of Scope）

- **不做 4D 薪酬/调休/夜班费核算公式**：本切片仅冻结并输出事件原始时间轴（`called_at`、`arrived_at`、`handed_over_at`）及服务端计算的 `actual_on_duty_minutes`，不实现阶梯/标准工时/月固定调休公式、夜班费/听班费金额计算或已结算月份差额更正（交由 4D 消费）；
- **不做 4E HR/门禁/绩效系统外部接口对接**：不接入院内门禁打卡回流或绩效推送契约；
- **不把整个听班时段计为出勤**：无论是备班、二值还是三值，未产生 `handed_over` 事件的听班时段其出勤实绩恒为 `0`；产生事件时仅以 `arrived_at -> handed_over_at` 的 `actual_on_duty_minutes` 记为实到分钟，绝不将整段 `shift_start_at -> shift_end_at` 计为出勤。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S36-Q1 | **三级听班严格绑定三级组织范围**。`standby` ↔ `scope_level='ward'`（`ward_id`）；`oncall_tier2` ↔ `scope_level='department'`（`department_id`）；`oncall_tier3` ↔ `scope_level='campus'`（`campus_id -> site.id`）。数据库层以 `CHECK` 约束 + 复合外键强绑定，杜绝跨层级错挂。 | 与 PRD §17.3 及 S27 三层组织树一一对应，避免二值挂病区或三值挂大科导致权限失控。 |
| S36-Q2 | **分级角色鉴权矩阵**。维护配置/轮转/分级排班发布及呼叫管理：`standby` 限本病区有写权管理者（本病区 `head_nurse` 及显式获授该病区写权的专员/上级，`ward_id ∈ write_ward_ids`）；`oncall_tier2` 限本大科有写权的 `dept_head_nurse` / `nursing_dept`（`department_id ∈ write_department_ids`）；`oncall_tier3` 限本院区有写权的 `nursing_dept`（`campus_id ∈ write_campus_ids`，与 S27-Q2 及 `auth.py:123` 一致，仅持默认只读权而无显式院区/租户写权时不可写入）。越权统一返 `403`（`ROLE_FORBIDDEN` 或 `ORG_SCOPE_FORBIDDEN`）。 | 满足 AC-01“病区护长仅管本病区备班、大科护长管本大科二值、护理部管院区三值，越权返 403”，并严格遵守 S27 读/写权分离原则，杜绝只读或异院区 `nursing_dept` 越权写入。 |
| S36-Q3 | **权威已发布班次双源关联**。备班（`standby`）随病区周发布生效，事件通过 `source_kind='ward_roster_assignment'` 绑定 `(source_ward_id, source_period_id, source_roster_version, source_assignment_id)`，且强制 `source_roster_version == schedule_period.published_version`；二值/三值通过 `oncall_schedule_entry` 独立按大科/院区发布（`status='published'`），事件通过 `source_kind='tiered_oncall_schedule'` 绑定 `source_schedule_entry_id`（亦兼容关联病区已发布班表中的对应大科/院区听班安排）。未发布草稿一律拒绝发起呼叫（`409 ONCALL_SHIFT_NOT_PUBLISHED`）。 | 兼顾备班融入病区周排班、二值/三值跨病区独立排班发布的医院现场实践（PRD §17.3），同时确保每条呼叫事件可回溯至不可变已发布班次且兼容跨病区支援。 |
| S36-Q4 | **跨日归属与实到分钟口径**。服务端按 `Asia/Shanghai` 将权威听班班次的 `duty_date` 与 `segments[]`（沿用 S26 `day_offset` 与 `end <= start` 跨午夜语义）展开为半开区间 `[shift_start_at, shift_end_at)`。呼叫时刻 `called_at` 须满足 `shift_start_at <= called_at < shift_end_at`（否则 `422 ONCALL_TIME_OUT_OF_SHIFT_WINDOW`）；临床延时到岗/延时交接（`arrived_at >= called_at`、`handed_over_at >= arrived_at`，允许晚于 `shift_end_at`）及跨午夜操作（如 `23:30` 呼叫、`次日 00:15` 签到、`02:30` 交接）归属日 `duty_date` 始终不变。交接时服务端计算 `actual_on_duty_minutes = floor((handed_over_at - arrived_at).total_seconds() / 60)`（非负整数，表级 `CHECK` 强校验）。 | 明确 4C → 4D 的确定性数据契约；呼叫窗口与主班冲突区间口径统一为半开区间，延时交接与跨午夜均不拆分归属日。 |
| S36-Q5 | **重复签到幂等与双在岗防线**。签到与交接接口强制 `Idempotency-Key`：相同 key 相同请求体由 `idempotency_record` 幂等重放；不同 key 对已签到（`arrived` / `handed_over`）事件重复签到返 `409 ONCALL_ALREADY_ARRIVED`。并发防护采用“事务级人员咨询锁 `pg_advisory_xact_lock('oncall_staff:' || staff_id)` + 数据库部分唯一索引 `UNIQUE (tenant_id, staff_id) WHERE status = 'arrived'`”双保险。 | 防止网络重试产生双记录，也在高并发下彻底封堵同一护士同时存在两条进行中听班到岗事件的竞态。 |
| S36-Q6 | **护士自签到/自交接的双层防篡改保护**。PostgreSQL 对 `oncall_event` 同时施加：① 分状态 RLS 策略（`nurse` 仅可 `called -> arrived` 与 `arrived -> handed_over` 且限本人 `staff_id`）；② `BEFORE UPDATE` 触发器 `guard_oncall_event_nurse_columns()`，拒绝 `nurse` 修改任何非签到/非交接列（`tier`、`scope_*`、`duty_date`、`source_*`、`shift_*`、`called_*`、`cancelled_*` 等）。 | 防止具有本人事件 `UPDATE` 权限的护士会话在数据库层绕过应用逻辑篡改归属日、班次来源或呼叫时间。 |
| S36-Q7 | **保留 S25 8 项侧边栏与 200 人滚动零退化**。`App.tsx` 中 `PAGES` 保持 8 项不变，将 `#/oncall` 放入 `EXTRA_PAGES` 并在顶栏提供 `data-testid="header-oncall-link"` 快捷入口；`#/mobile` 复用现有底部 Tab 结构增量挂载「我的听班与签到」卡片；不改动 `RosterGrid.tsx` 虚拟滚动逻辑。 | 严守 S25 `head_nurse` 侧边栏严格 8 项断言与 200 人网格 `p95 <= 33ms` 性能红线。 |

---

## 3. 核心业务规则与状态机

### 3.1 分级听班角色权限矩阵

| 级别 | 归属范围 | 配置/轮转/排班与发布（写） | 发起呼叫 / 取消呼叫 | 签到到岗 / 完成交接 | 读取列表与导出 `.xlsx` |
|---|---|---|---|---|---|
| `standby`（备班） | `ward`（病区） | 本病区有写权 `head_nurse` / 获授专员 / 获授上级；越权返 `403` | 同左（仅已发布备班） | 本人 `nurse` 或同左有权管理者 | 本病区有读权管理者；`nurse` 仅本人事件 |
| `oncall_tier2`（二值） | `department`（大科） | 本大科有写权 `dept_head_nurse` / `nursing_dept`；`head_nurse` / 异大科 / 仅读权 / `nurse` 一律 `403` | 同左（仅已发布二值） | 本人 `nurse` 或同左有权管理者 | 本大科有读权 `dept_head_nurse` / `nursing_dept`；`nurse` 仅本人事件；异大科 `403` |
| `oncall_tier3`（三值） | `campus`（院区） | 本院区有写权的 `nursing_dept`（`campus_id ∈ write_campus_ids`）；仅只读 `nursing_dept`、`head_nurse`、`dept_head_nurse`、`scheduler_specialist`、`nurse` 一律 `403` | 同左（仅已发布三值） | 本人 `nurse` 或本院区有写权的 `nursing_dept` | 本院区有读权的 `nursing_dept`；`nurse` 仅本人事件；异院区/异租户 `403` |

> **护士导出与脱敏边界**：`nurse` 访问 `GET /api/v1/oncall/events` 仅返回本人事件，响应严格排除 `phone`、`labels`（能级）、`paid_minutes`、薪酬/补贴字段及他人信息；已绑定 `nurse` 调用 `GET /api/v1/oncall/events/export.xlsx` 仅导出本人脱敏台账并记审计（`ward_id = staff_ward_id`），传入越权或非本病区 `scope_id` 一律返回 `403 ORG_SCOPE_FORBIDDEN`。

### 3.2 事件状态机

```text
           [发起呼叫 POST /oncall/events]
                         │
                         ▼
                      called ────[取消 POST .../cancel]────► cancelled（终态）
                         │
          [签到到岗 POST .../arrive]
                         │
                         ▼
                      arrived（在岗中：同人全租户至多 1 条）
                         │
          [交接完成 POST .../handover]
                         │
                         ▼
                    handed_over（终态，锁定 actual_on_duty_minutes）
```

- 禁止非法流转：`called -> handed_over`、`arrived -> cancelled`、`cancelled -> arrived`、`handed_over -> *` 均返 `409 ONCALL_INVALID_STATE_TRANSITION`；
- 已处于 `arrived` 或 `handed_over` 时以**不同** `Idempotency-Key` 再次调用 `/arrive` 返 `409 ONCALL_ALREADY_ARRIVED`；以**相同** `Idempotency-Key` 且相同请求体调用则幂等重放首次 `200` 响应。

### 3.3 在岗冲突判定算法

在发起呼叫（检验时刻 `ts = called_at`）与签到到岗（检验时刻 `ts = arrived_at`）事务内，先持人员事务咨询锁 `pg_advisory_xact_lock('oncall_staff:' || staff_id)`，依次校验：

1. **另一进行中的听班到岗事件**：查询同租户该 `staff_id` 是否存在 `id <> current_event_id` 且 `status = 'arrived'` 的 `oncall_event`（或在 `arrived_at <= ts < handed_over_at` 内的已交接事件）；命中即返 `409 ONCALL_DUTY_CONFLICT`，`detail.conflict` 携带 `conflict_kind = "active_oncall_event"`、`conflict_event_id`、`tier`、`duty_date`、`arrived_at`。
2. **已发布主班在岗时段**：查询同租户中该护士所属病区（及跨病区支援已发布班表）覆盖 `[ts_local_date - 1d, ts_local_date + 1d]` 的全部权威已发布班表（`schedule_period.published_version` 对应 `roster_version`），筛出该护士 `slot = 'primary'` 且对应班种 `state = 'work'`（严格排除 `rest`、`leave`、`ONCALL_ONLY`）的记录；将每条 `segments[]` 按 `Asia/Shanghai` 展开为半开区间 `[seg_start, seg_end)`；若存在任意区间满足 `seg_start <= ts < seg_end`，即返 `409 ONCALL_DUTY_CONFLICT`，`detail.conflict` 携带 `conflict_kind = "published_primary_shift"`、`ward_id`、`period_id`、`roster_version`、`date`、`shift_code`、`segment_start`、`segment_end`。

---

## 4. 验收标准（AC-01 ~ AC-08）

- **AC-01（分级听班配置与轮转顺序维护）**：
  - 支持新增、查询、更新、停用三级听班定义（`standby` / `oncall_tier2` / `oncall_tier3`）的名称、描述、分组、班次代码/默认时段及组织范围，并维护该定义下的人员资格与轮转顺序（支持调整顺序、增删成员）；
  - 按角色与组织范围严格鉴权：病区 `head_nurse` 仅可维护本病区 `standby`（尝试维护异病区 `standby`、大科 `oncall_tier2` 或院区 `oncall_tier3` 均返 `403`）；大科 `dept_head_nurse`（持大科写权）可维护本大科 `oncall_tier2`（尝试维护异大科 `oncall_tier2` 或院区 `oncall_tier3` 返 `403`）；持院区写权的 `nursing_dept` 可维护对应院区 `oncall_tier3`（仅持只读权、异院区或跨租户均返 `403`）；`nurse` 与仅读角色写操作均返 `403`。
- **AC-02（分级发布与跨日关联）**：
  - 二值支持按大科生成/编辑草案并发布，三值支持按院区生成/编辑草案并发布（移动通道 `X-Client-Channel: h5/mobile` 调用发布返 `403 PUBLISH_PC_ONLY`，发布触发 BCC 通知）；备班随病区周发布生效；
  - 发起呼叫强制校验目标听班班次已发布（未发布草稿返 `409 ONCALL_SHIFT_NOT_PUBLISHED`）；
  - **跨午夜核心用例**：已发布 `2026-12-14` 的跨午夜听班班次（`22:00–次日 08:00`，有效呼叫窗口为半开区间 `[2026-12-14T22:00+08:00, 2026-12-15T08:00+08:00)`），于 `2026-12-14T23:30:00+08:00` 发起呼叫、`2026-12-15T00:15:00+08:00` 签到到岗、`2026-12-15T02:30:00+08:00` 交接结束 → 事件 `duty_date` 始终精确归属 `2026-12-14` 且关联同一权威已发布班次，`actual_on_duty_minutes == 135`（而非整段 600 分钟）；临床延时交接（如 `08:30` 交接）仍归属 `2026-12-14`；呼叫时间超出 `[shift_start_at, shift_end_at)` 返 `422 ONCALL_TIME_OUT_OF_SHIFT_WINDOW`。
- **AC-03（呼叫 → 签到到岗 → 交接事件生命周期与重复签到幂等）**：
  - 完整验证 `called -> arrived -> handed_over` 与 `called -> cancelled` 状态机及非法转换拦截（`409 ONCALL_INVALID_STATE_TRANSITION`）；
  - 支持护士本人与有权管理者执行签到到岗与交接；
  - **重复签到幂等**：使用相同 `Idempotency-Key` 重复提交 `/arrive` 返回一致的 `200` 幂等重放且不产生双记录、不递增 `version`；使用不同 `Idempotency-Key` 对已签到事件再次提交 `/arrive` 返回 `409 ONCALL_ALREADY_ARRIVED` 且状态与时间不被篡改；
  - 交接完成时服务端精确计算 `actual_on_duty_minutes`，并向值班护士写入 BCC 私发通知（`oncall_called` / `oncall_handed_over`）。
- **AC-04（在岗冲突拦截）**：
  - **场景 A（双听班到岗冲突）**：护士在事件 E1 处于 `arrived` 在岗中时，对其发起另一听班事件 E2 的呼叫或签到，服务端拦截并返回 `409 ONCALL_DUTY_CONFLICT` 且 `conflict.conflict_kind == "active_oncall_event"`，不写入/不流转；E1 完成交接后，非重叠时段的新事件可正常呼叫与签到；
  - **场景 B（已发布主班在岗时段冲突，含跨午夜）**：护士在某日已发布主班（如白班 `08:00–16:00` 或前一日跨午夜夜班 `22:00–次日 08:00`）的在岗时段内，尝试发起听班呼叫或签到，服务端拦截并返回 `409 ONCALL_DUTY_CONFLICT` 且 `conflict.conflict_kind == "published_primary_shift"`（附 `ward_id`、`period_id`、`date`、`shift_code`、`segment_start`、`segment_end`）；若主班为 `rest`/`leave` 或时刻在主班时段之外（如 `08:00` 交班后），则正常放行。
- **AC-05（未授权跨区读取拒绝与导出一致）**：
  - 跨病区、跨大科、跨院区、跨租户读取配置/排班/事件/导出时，指定越权 `scope_id` 统一返 `403 ORG_SCOPE_FORBIDDEN`（不泄露存在性），无筛选列表受 RLS 约束绝不泄露跨区数据；
  - `nurse` 仅可读本人听班事件，访问他人事件返 `403`/`404`，响应不含他人敏感字段及 `phone`/`labels`/`paid_minutes`/薪酬字段；
  - `GET /api/v1/oncall/events/export.xlsx` 按范围/日期/级别/状态筛选导出 `.xlsx`，其数据行数、归属日、时间轴、状态、实到分钟数与同条件 JSON 查询结果 100% 一致，并在 `audit_event` 写入 `oncall.export_ledger` 审计记录（不含员工明文姓名）。
- **AC-06（迁移 `0020`、双层 RLS 防篡改与 S23 同步）**：
  - 迁移 `0020` 建表含复合外键、`UNIQUE (tenant_id, staff_id) WHERE status = 'arrived'` 并发防线、双层 fail-closed RLS（未设 GUC 返 0 行，写被拒）及 `guard_oncall_event_nurse_columns` 触发器（直连 `nsched_app` 以 `nurse` 身份尝试篡改 `duty_date`/`called_at`/`shift_code`/`scope_id` 被 DB 层 `42501` 拦截）；
  - `0020 -> 0019` 有状态降级守卫在存在任意 S36 数据时原子拒绝且数据不丢，干净库可顺利回溯；
  - `upgrade_preflight.py` 与 `upgrade_rehearsal.py` 同步至 `HEAD_REVISION = "0020"` 并通过演练；
  - 严守 S05 AC-09 静态守卫（不越界调用 `save_rule_set(`）。
- **AC-07（前端分级听班页面与移动端签到入口）**：
  - 新增 `#/oncall` 页面（支持备班/二值/三值配置与轮转顺序维护、二值/三值分级排班发布、发起呼叫、签到到岗、交接完成、Excel 导出，醒目提示「仅记录实到分钟，整段听班不计出勤」）；
  - `#/mobile` 新增护士本人听班事件列表与一键「签到到岗」/「完成交接」入口；
  - `head_nurse` PC 侧边栏 `.app-sider .ant-menu-item` 严格保持 **8 项**（通过顶栏 `data-testid="header-oncall-link"` 可达 `#/oncall`）；`RosterGrid.tsx` 200 人虚拟滚动零退化。
- **AC-08（真实 Chrome 桌面与移动端端到端验收）**：
  - 新增 `web/e2e/s36-tiered-oncall-ledger.mjs` 接入 `web/e2e/run.mjs`，在真实无头 Chrome 中验收桌面 `1440×900`（配置轮转 → 分级发布 → 发起呼叫 → 签到 → 重复签到冲突提示 → 交接 → Excel 导出与 8 项侧边栏校验）与移动 `390×844`（护士 `#/mobile` 听班签到/交接与 0px 水平溢出）；
  - 0 console error、0 pageerror、0 意外失败请求；200 人滚动 `p95 <= 33ms` 零退化；既有 645 项 E2E 100% 全绿。

---

## 5. 错误码合同

| 场景 | HTTP 状态 | 错误码 | 数据保证 |
|---|---|---|---|
| 角色无权维护/发布/操作该级别听班 | `403 Forbidden` | `ROLE_FORBIDDEN` | 不写入，不泄露 |
| 跨病区/跨大科/跨院区/跨租户或不存在的 `scope_id` | `403 Forbidden` | `ORG_SCOPE_FORBIDDEN` | 不泄露存在性 |
| 移动通道尝试发布二值/三值听班表 | `403 Forbidden` | `PUBLISH_PC_ONLY` | 草稿不变 |
| 找不到指定听班定义、排班记录或事件（含 RLS 不可见） | `404 Not Found` | `ONCALL_NOT_FOUND` | 不泄露 |
| 对未发布草稿听班班次发起呼叫 | `409 Conflict` | `ONCALL_SHIFT_NOT_PUBLISHED` | 不创建事件 |
| 不同 `Idempotency-Key` 对已签到/已交接事件重复签到 | `409 Conflict` | `ONCALL_ALREADY_ARRIVED` | 不产生双记录，不改时间与版本 |
| 呼叫或签到时命中另一在岗听班事件或已发布主班在岗时段 | `409 Conflict` | `ONCALL_DUTY_CONFLICT` | 返回冲突来源，不写入/不流转 |
| 非法状态转换（如 `called -> handed_over`、`arrived -> cancelled`） | `409 Conflict` | `ONCALL_INVALID_STATE_TRANSITION` | 状态不变 |
| 乐观锁版本不匹配 | `409 Conflict` | `VERSION_CONFLICT` | 状态不变 |
| 同范围重名活跃定义或重复排班条目 | `409 Conflict` | `ONCALL_DUPLICATE` | 不产生重复行 |
| 呼叫时刻超出听班班次有效时段窗口 | `422 Unprocessable Entity` | `ONCALL_TIME_OUT_OF_SHIFT_WINDOW` | 不创建事件 |
| 交接时刻早于签到时刻、或成员不在目标组织范围等校验错误 | `422 Unprocessable Entity` | `VALIDATION_FAILED` | 返回字段路径 |
