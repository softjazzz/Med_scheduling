# S37（4D）工时、三种调休与夜班费冻结差额 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格待审计**：基于分支 `codex/s25-aurora-workbench`、开发计划 4D（PRD §17.6、§17.9）及 S29/S31/S35/S36 既有架构编写 |
| PRD 覆盖 | [PRD V1.3 §17.6、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#176-工时调休与夜班费) |
| 设计依据 | [项目原则](../../constitution.md) 2.4、2.5、3.1、3.3–3.6、5；[S27 规格](../S27-org-staff-authorization/spec.md)；[S29 规格](../S29-templates-rules-governance/spec.md)；[S31 规格](../S31-weekly-approval-publish-workbench/spec.md)；[S35 规格](../S35-requests-open-shifts-mobile-h5/spec.md)；[S36 规格](../S36-tiered-oncall-event-ledger/spec.md) |
| 前置 | S23（升级预检/演练）、S25（极光工作台 8 项侧边栏与 200 人滚动基线）、S26（1B 路线 A 多班与班种版本快照）、S27（1A 三层组织树、五角色授权与双层 RLS）、S29（2A 锁定模板、冬夏基准与绩效标记）、S31（2C 周发布与 PC 通道守卫）、S35（4B 加减班申请审批 `overtime_comp`）、S36（4C 分级听班事件与 `actual_on_duty_minutes`）已完成 |

---

## 1. 目标与范围边界

在保留现有 S14 公平台账（`/wards/{ward_id}/statistics`）与 S34 月度排班汇总零破坏的前提下，交付覆盖**三口径工时台账、双口径分开核对、三种调休模式及余额台账、夜班费申报审核、月结冻结与已结算更正防重差额**的完整业务闭环：

1. **三口径带来源工时台账与双口径分开核对**：
   - 建立带来源追溯（`source_kind`、`source_entity_id`、`source_version`、`shift_template_id`/`shift_template_version`）的工时台账 `work_hour_entry`，区分 **计划（`plan`）/ 调整（`adjusted`）/ 实绩（`actual`）** 三种口径；
   - 支持四类自动/受控落账通道：周发布自动生成（`published_plan`）、加减班审批自动落账（`approved_adjustment`，衔接 S35 `overtime_comp`）、4C 听班交接实到分钟取数（`oncall_actual`，仅取 S36 `actual_on_duty_minutes`，绝不把整个听班时段计为出勤）与受控手工补录（`manual_supplement`）及考勤实绩入口（`actual_attendance`）；
   - 明确分开核对 **人力负荷工时（`workload_minutes`）** 与 **绩效口径工时（`performance_minutes`）**，引用班种发布时模板快照版本，绝不因后续模板修改而漂移。
2. **工时与调休规则配置 + 三种调休模式与余额台账**：
   - 支持配置：班次工时是否自动生成、冬夏时段开关（衔接 S29 `winter_summer_schedule` / `summer_segments`）、加班是否进入调休、班表修改限制与申报流程、标准日工时（默认 `480` 分钟）、调休舍入粒度与有效期；
   - 交付三种可配置调休模式并固化确定性公式与验收算例：`tiered_custom`（阶梯式自定义）、`standard_hours`（按标准工时折算）、`monthly_fixed`（按月固定天数）；
   - 交付 append-only 调休余额台账 `comp_leave_ledger`，支持计提（`accrual`）、核销（`redeem`）、过期（`expire`）、冲销（`reversal`）与关联原工时记录的全链路追溯。
3. **夜班费标准配置、病区申报、护理部审核与月末冻结差额防重**：
   - 护理部配置版本化夜班费标准（按院区/大科/租户、班种、职级 `N0–N4`/`*`，支持冬夏与节假日系数）；
   - 病区按自然月发起夜班费申报，护理部 PC 端审核（通过/退回）并执行月结冻结（`settled`），全程写 `audit_event`；
   - **月末跨夜归属 + 月结冻结 + 已结算更正防重差额**：跨午夜班次按确定性归属日（默认 `shift_start_date`，与 S30/S36 一致）计入唯一自然月；月份冻结后原月申报单、明细及工时记录彻底不可篡改（DB 触发器 + 服务端双防线）；已结算后发生更正时自动生成带 `original_month`、`original_record_id`、`correction_key`（唯一幂等键）的差额记录入账至后续首个未结算自然月；同笔更正重试严格防重，差额支持独立筛选与 `.xlsx` 单独导出。
4. **权限隔离、严格脱敏与数据库安全（迁移 `0021`）**：
   - 交付迁移 `0021_s37_hours_comp_leave_night_allowance.py`（7 张新表、复合外键、双层 fail-closed RLS、冻结月防篡改 `BEFORE INSERT/UPDATE/DELETE` 触发器、`correction_key` 唯一约束、有状态 `0021 -> 0020` 降级守卫）及 S23 `HEAD_REVISION = "0021"` 同步；
   - **严格脱敏**：`nurse` 绝不可读取他人薪酬/夜班费/工时/调休明细，亦不可读取夜班费单价与绩效工时；`nurse` 仅可通过专用脱敏接口读取本人排班/实到工时与调休余额；护理部审核与月结冻结强制 PC 通道（移动通道返 `403 PUBLISH_PC_ONLY`）。
5. **前端工作台与 E2E（严守 S25 8 项侧边栏与 `RosterGrid.tsx` 零改动）**：
   - 新增 `#/hours-payroll` 页面（挂入 `EXTRA_PAGES` 并通过顶栏快捷入口与 `#/statistics` 链接可达，保持 `head_nurse` PC 侧边栏严格 **8 项**，零改动 `RosterGrid.tsx` 保持 200 人 `p95 <= 33ms`）；
   - 交付三口径工时与双口径核对、三种调休配置与余额、夜班费标准/申报/护理部审核/月结冻结/差额筛选与 `.xlsx` 导出三大页签，以及桌面 `1440×900` + 移动 `390×844` 真实 Chrome E2E 回归。

### 1.1 明确非目标（Out of Scope）

- **不做 4E 院内外部系统实时联调**：本切片为实际考勤预留 `source_kind = 'actual_attendance'` 与受控补录入口，但不实现 4E 门禁考勤实时拉取、HR 主数据同步或绩效系统推送契约（由 4E 消费本切片输出）；
- **不替代既有 S14 公平性计数台账**：`/wards/{ward_id}/ledgers` 与 `/wards/{ward_id}/statistics` 保持完全向后兼容，不改动既有 API 响应结构；
- **不硬编码院方尚未拍板的制度常量**：所有调休阶梯、标准日工时、舍入策略、有效期、跨午夜归属口径、夜班费单价与系数均配置化持久化，并在 §1.2 明确标注 §17.9 待院方确认后可零改代码覆盖的口径项。

### 1.2 PRD §17.9 待院方最终确认的可配置口径声明

以下参数在 S37 中提供**确定性默认值**供研发与验收算例验证，上线现场按院方最终书面制度在 `hours_comp_rule_config` 与 `night_allowance_standard` 中直接配置覆盖，无需改动代码：

| 口径项（PRD §17.9） | S37 确定性默认值 | 可配置覆盖方式 |
|---|---|---|
| 跨午夜班次归属自然月 | `shift_start_date`（班次开始日，与 S30/S36 保持一致） | `hours_comp_rule_config.cross_midnight_attribution`（`shift_start_date` / `shift_end_date`） |
| 标准日工时 | `480` 分钟（8 小时） | `hours_comp_rule_config.standard_day_minutes`（240–720） |
| 调休模式与参数 | 支持 `tiered_custom` / `standard_hours` / `monthly_fixed` 三种切换 | `hours_comp_rule_config.comp_mode` + `comp_mode_params` |
| 调休舍入粒度与方向 | `240` 分钟（0.5 天）+ `floor`（向下取整） | `comp_rounding_unit_minutes`（30/60/240/480）+ `comp_rounding_mode`（`floor`/`half_up`/`ceil`） |
| 调休有效期 | 默认 `NULL`（不自动过期）；验收用例测 `90` 天 | `hours_comp_rule_config.comp_expiry_days` |
| 夜班费申报审核链 | 病区提交 → 护理部审核 → 护理部月结冻结 | `hours_comp_rule_config.night_claim_workflow_mode`（支持扩展大科复核节点） |
| 听班实到计费/折算 | 严格按 S36 `actual_on_duty_minutes` 落账，不把整段听班计为出勤 | 4D 以实到分钟进工时与调休，夜班费仅认 `night_allowance_eligible` 班种 |

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S37-Q1 | **三口径工时与双口径指标同表分列**。`work_hour_entry` 每行同时记录 `caliber`（`plan`/`adjusted`/`actual`）、`source_kind`（5 类枚举，与 `caliber` 由 DB `CHECK` 强绑定）、`workload_minutes`（人力负荷工时）与 `performance_minutes`（绩效口径工时），并固化 `shift_template_id`、`shift_template_version` 与 `perf_eligible`/`is_night`/`night_allowance_eligible` 发布快照属性。 | 同一来源事件一次落账即可支持按三口径筛选与双口径并排核对，避免跨表拼接漂移；修改未来班种模板时，历史工时行保持不可变。 |
| S37-Q2 | **听班实到与周发布/加减班的幂等落账合同**。每条自动落账工时均生成确定性 `idempotency_key`（如 `plan:{period_id}:v{ver}:{assignment_id}`、`adj:cr:{request_id}`、`oncall:{event_id}`），受 `UNIQUE (tenant_id, ward_id, idempotency_key)` 保护。4C 听班仅在 `oncall_event.status = 'handed_over'` 时按 `actual_on_duty_minutes` 生成 `caliber='actual', source_kind='oncall_actual'` 记录，未交接或未呼叫的听班恒为 `0`。 | 严守路线 A“不把整个听班时段计为出勤”原则，同时确保周发布重放、补同步或交接重试绝不产生重复工时行。 |
| S37-Q3 | **金额一律以整型「分（cents）」存储**。`night_allowance_standard.unit_amount_cents`、`night_allowance_claim_item.amount_cents`、`night_allowance_claim.total_*_cents`、`settlement_delta_record.delta_amount_cents` 均使用 `integer` / `bigint`，前端展示时除以 `100` 格式化为 `¥0.00`；系数乘积采用 `Decimal` `ROUND_HALF_UP` 取整至分。 | 消除浮点舍入误差，确保财务与绩效对账 1 分不差。 |
| S37-Q4 | **月结冻结采用「DB 触发器 + 服务端状态机」双防线**。`night_allowance_claim.status = 'settled'` 为不可逆终态；DB 层 4 处触发器在 `night_allowance_claim`（`BEFORE UPDATE OR DELETE`）、`night_allowance_claim_item`（`BEFORE INSERT OR UPDATE OR DELETE`）、`work_hour_entry`（`BEFORE INSERT OR UPDATE OR DELETE`，同时校验 `OLD`/`NEW` 月份）与 `settlement_delta_record`（`BEFORE INSERT OR UPDATE OR DELETE`，同时拦截写入已冻结 `target_month` 与修改已结算差额）上全面封堵篡改（抛 `42501`）。 | 即使绕过应用路由直连 `nsched_app` 也无法对已结算月份直接补录、修改或删除，满足医院财务审计硬要求。 |
| S37-Q5 | **已结算更正强制走防重差额表，顺延首个未结算月**。对已冻结月份（`original_month`）发起更正（含延迟交接的 4C 听班与补审的 `overtime_comp` 自动钩子）时，服务端查找 `original_month` 之后首个不存在 `settled` 申报单的自然月作为 `target_month`，以确定性 `correction_key` 写入 `settlement_delta_record`（受 `UNIQUE (tenant_id, ward_id, correction_key)` 保护）。首次创建返回 `201 Created`（`deduplicated: false`）；异 `Idempotency-Key` 重试命中同 `correction_key` 且全身份+差额 9 字段（`staff_id`、`original_month`、`original_record_id`、`original_record_kind`、`delta_kind` 及四项差额）全一致时返 `200 OK`（`deduplicated: true`），任一不一致返 `409 DELTA_CORRECTION_CONFLICT`（并发冲突通过 `SAVEPOINT` 捕获 `UniqueViolation` 回查，绝不 500）。 | 彻底解决“月末跨夜 + 已结算后更正 + 同笔更正重试”对账难题，差额既不篡改原月也不重复入账，且可单独筛选与导出。 |
| S37-Q6 | **严格五角色权限与 `nurse` 零薪酬侧信道**。沿用系统既有 5 角色（`nursing_dept` / `dept_head_nurse` / `head_nurse` / `scheduler_specialist` / `nurse`）：`nurse` 在 RLS 与路由层均**完全禁止**读取夜班费标准/申报单/明细/差额及他人数据（`403 ROLE_FORBIDDEN` + RLS 0 行）；`nurse` 本人仅通过 `GET /api/v1/hours-payroll/my-summary` 读取脱敏工时（`workload_minutes`）与调休余额，严禁返回 `performance_minutes`、`paid_minutes`、单价或任何金额字段。护理部审核与月结冻结强制 `require_pc_channel(request)`（移动通道返 `403 PUBLISH_PC_ONLY`）。 | 与 PRD §17.5/§17.6 及 S27/S35/S36 脱敏红线完全一致。 |
| S37-Q7 | **保留 S25 8 项侧边栏与 `RosterGrid.tsx` 零改动**。将 `#/hours-payroll` 加入 `App.tsx` 的 `EXTRA_PAGES`（排除出侧边栏菜单），通过顶栏按钮 `data-testid="header-hours-payroll-link"` 与 `#/statistics` 快捷入口可达；绝不改动 `RosterGrid.tsx`。 | 保障 `head_nurse` PC 侧边栏严格 8 项断言与 200 人虚拟滚动 `p95 <= 33ms` 零退化。 |

---

## 3. 核心业务规则、公式与状态机

### 3.1 三口径工时与双口径核对规则

| 口径（`caliber`） | 允许的 `source_kind` | 触发来源 | 人力负荷工时（`workload_minutes`） | 绩效口径工时（`performance_minutes`） |
|---|---|---|---|---|
| `plan`（计划） | `published_plan` | 周发布生效（按 `roster_version` 与发布时 `solve_input` 班种快照） | `state == 'work'` 时取发布快照排班时段总分钟（支持冬夏时段）；`rest`/`leave`/听班槽位为 `0` | `perf_eligible == true` 且 `state == 'work'` 时取发布快照 `paid_minutes`；`perf_eligible == false`（休假/公休/外出培训）强制为 `0` |
| `adjusted`（调整） | `approved_adjustment`、`manual_supplement` | S35 `overtime_comp` 审批通过、已发布班表变更审批、或受控补录 | `overtime_comp` 取 `delta_minutes`（加班为正、减班为负）；`comp_off` 核销调休记 `0`（仅扣调休余额） | 按 `overtime_eligible`/`perf_eligible` 计入绩效增量分钟；非绩效补录可独立置 `0` |
| `actual`（实绩） | `oncall_actual`、`actual_attendance`、`manual_supplement` | S36 `oncall_event` 交接完成（`handed_over`）、考勤实绩导入或受控实绩补录 | `oncall_actual` 严格取 `actual_on_duty_minutes`（**绝不取整段听班时长**） | `oncall_actual` 默认同 `actual_on_duty_minutes`（可由规则配置乘数或 `perf_eligible` 控制） |

- **双口径分开核对视图**：服务端汇总接口 `GET /api/v1/hours-payroll/reconcile` 按人/按病区/按自然月分别输出 `plan` / `adjusted` / `actual` 三口径下的 `workload_minutes` 与 `performance_minutes` 及差异列（`adjusted - plan`、`actual - adjusted`、`workload - performance`），前端分列清晰呈现，绝不混加。

### 3.2 三种调休模式确定性公式与验收算例

设标准日工时 `D = standard_day_minutes`（默认 `480`），舍入粒度 `U = comp_rounding_unit_minutes`（默认 `240`，即 0.5 天），舍入方向 `R = comp_rounding_mode`（`floor` / `half_up` / `ceil`），舍入函数定义为：
- `round_to_unit(m, U, 'floor') = floor(m / U) * U`
- `round_to_unit(m, U, 'half_up') = floor((m + U / 2) / U) * U`（整数半入）
- `round_to_unit(m, U, 'ceil') = ceil(m / U) * U`
- 折算天数：`granted_days = round(granted_minutes / D, 2)`

1. **模式 A：`tiered_custom`（阶梯式自定义）**
   - 配置：`tiers = [{min_minutes, max_minutes, grant_minutes}]`（有序不重叠区间，`max_minutes = null` 表示无上限）。
   - 公式：给定超额/加班分钟 `E >= 0`，若存在档位满足 `min_minutes <= E` 且（`max_minutes IS NULL` 或 `E <= max_minutes`），则 `granted_minutes = tier.grant_minutes`；否则 `0`。
   - **验收算例**：`tiers = [{60, 239, 120}, {240, 479, 240}, {480, null, 480}]`，`D = 480`：
     - `E = 50` → `0` 分钟（`0.00` 天）
     - `E = 180` → `120` 分钟（`0.25` 天）
     - `E = 300` → `240` 分钟（`0.50` 天）
     - `E = 540` → `480` 分钟（`1.00` 天）
2. **模式 B：`standard_hours`（按标准工时折算）**
   - 公式：给定超额/加班分钟 `E >= 0`，`granted_minutes = round_to_unit(E, U, R)`，`granted_days = round(granted_minutes / D, 2)`。
   - **验收算例**：`D = 480`, `U = 240`：
     - `R = 'floor'`, `E = 600` → `480` 分钟（`1.00` 天）；`E = 720` → `720` 分钟（`1.50` 天）；`E = 230` → `0` 分钟；
     - `R = 'half_up'`, `E = 360` → `480` 分钟（`1.00` 天）。
3. **模式 C：`monthly_fixed`（按月固定天数）**
   - 配置：`fixed_days_per_month`（如 `2.0`），`include_approved_overtime`（默认 `true`）。
   - 公式：每月基础计提 `base_minutes = round(fixed_days_per_month * D)`；若 `include_approved_overtime = true`，叠加当月核定加班折算 `overtime_minutes = round_to_unit(E, U, R)`；总计提 `granted_minutes = base_minutes + overtime_minutes`。
   - **验收算例**：`D = 480`, `fixed_days_per_month = 2.0`, `U = 240`, `R = 'floor'`：
     - `include_approved_overtime = true`, `E = 240` → `960 + 240 = 1200` 分钟（`2.50` 天）；
     - `include_approved_overtime = false`, `E = 240` → `960` 分钟（`2.00` 天）。

### 3.3 夜班费申报审核与月结冻结状态机

```text
  [病区生成/刷新草案 POST /night-claims/generate]
                       │
                       ▼
                    draft ◄────[护理部退回 POST .../reject (PC-only)]────┐
                       │                                                 │
         [病区提交 POST .../submit]                                      │
                       │                                                 │
                       ▼                                                 │
                   submitted ────────────────────────────────────────────┘
                       │
      [护理部审核通过 POST .../approve (PC-only)]
                       │
                       ▼
                    approved
                       │
      [护理部月结冻结 POST .../settle (PC-only)]
                       │
                       ▼
                    settled（终态：原月报表/明细/工时全面锁定，仅允许生成后续月差额）
```

### 3.4 角色权限与脱敏矩阵

| 功能模块 | `nurse` | `scheduler_specialist` | `head_nurse` | `dept_head_nurse` | `nursing_dept` |
|---|---|---|---|---|---|
| 工时与调休规则配置 | 禁读写（`403`） | 本病区只读（不可改配置，`403`） | 本病区读；可写本病区允许覆盖项 | 本大科读；持大科写权可写大科/病区配置 | 租户/院区/大科/病区读写（须对应写权） |
| 三口径工时与双口径核对 | 仅 `GET /my-summary` 读本人 `workload_minutes`（无绩效/薪酬/他人） | 获授病区读/同步/受控补录（`write_ward_ids`） | 本病区读/同步/受控补录（`write_ward_ids`） | 本大科读；获授病区写 | 授权范围读/写 |
| 调休计提/核销/过期 | 仅 `GET /my-summary` 读本人余额与流水 | 获授病区计提/核销/过期操作（`write_ward_ids`） | 本病区计提/核销/过期操作 | 本大科读；获授病区写 | 授权范围读/写 |
| 夜班费标准配置 | **禁止读/写（`403` + RLS 0 行）** | 只读本院区/大科/全院生效标准 | 只读本院区/大科/全院生效标准 | 只读本院区/大科/全院生效标准 | 持写权配置/版本更新（PC-only） |
| 夜班费申报与差额导出 | **禁止读/写/导出（`403` + RLS 0 行）** | 仅只读本病区申报与差额（不可提交申报、不可发起财务差额更正，`403`） | 本病区生成/提交申报、发起已结算更正差额、查看与导出本病区差额 | 本大科读/导出；获授病区提交申报与更正 | 护理部审核（通过/退回，PC-only）、月结冻结（PC-only）、跨病区查看与导出 |

---

## 4. 验收标准（AC-01 ~ AC-09）

- **AC-01（三口径带来源工时台账与自动/受控落账）**：
  - 周发布生效后自动生成（或幂等同步）`caliber='plan', source_kind='published_plan'` 工时记录，携带 `source_entity_id`、`source_version`、`shift_template_id`、`shift_template_version`；后续修改班种模板 `paid_minutes` 或时段时，已落账工时记录数值**绝不漂移**；
  - S35 `overtime_comp` 申请审批通过后自动落账 `caliber='adjusted', source_kind='approved_adjustment'`；
  - S36 `oncall_event` 完成交接（`handed_over`）后，仅按 `actual_on_duty_minutes` 落账 `caliber='actual', source_kind='oncall_actual'`（如 10 小时听班实际到岗交接 135 分钟，台账仅记 `135` 分钟而非 `600` 分钟；未交接听班计 `0`）；
  - 支持受控手工补录（`manual_supplement`）与考勤实绩落账（`actual_attendance`），相同来源重复同步严格幂等不产生重复行。
- **AC-02（双口径分开核对：人力负荷 vs 绩效口径）**：
  - `GET /api/v1/hours-payroll/reconcile` 按人、按自然月、按三口径分别返回 `workload_minutes`（人力负荷）与 `performance_minutes`（绩效口径）及口径差值；
  - 标记 `perf_eligible = false` 的班种（如休假、公休、外出培训）其 `performance_minutes` 恒为 `0`，即使调整/排班记录存在也不误计入绩效；
  - 启用 S29 冬夏时段时，夏季日期按 `summer_segments` 展开 `workload_minutes`，冬季日期按 `segments` 展开，双口径核对数值与快照 100% 一致。
- **AC-03（工时与调休规则配置 + 三种调休模式与余额台账）**：
  - 支持配置并读取班次工时自动生成开关、冬夏时段开关、加班进调休开关、班表修改限制与申报流程、标准日工时（如 `480`）、舍入粒度/模式、调休有效期及跨午夜归属口径；
  - 分别配置 `tiered_custom`、`standard_hours`、`monthly_fixed` 三种模式并执行计提，实测结果与 §3.2 算例 100% 精确一致，且 `calc_trace` 完整记录计算依据；
  - 调休核销（`redeem`）扣减余额并关联原工时/审批记录，余额不足返 `409 COMP_BALANCE_INSUFFICIENT`；过期批处理（`expire`）对超期未用余额精准扣减且幂等防重；每笔流水可追溯至 `source_work_hour_entry_id`。
- **AC-04（夜班费标准配置、病区申报、护理部审核与 PC-only 守卫）**：
  - 护理部可按院区/大科/租户、班种、职级（`N0–N4`/`*`）及冬夏/节假日系数配置版本化夜班费标准，非护理部或只读角色写入返 `403 ROLE_FORBIDDEN`；
  - 病区（`head_nurse` / 获授 `dept_head_nurse`）按自然月生成并提交夜班费申报单（`draft -> submitted`），护理部审核通过（`submitted -> approved`）或退回（`submitted -> rejected` 后病区可修订再提交）并写 `audit_event`；
  - 移动通道（`X-Client-Channel: h5/mobile/miniprogram`）调用护理部审核或月结冻结返 `403 PUBLISH_PC_ONLY`。
- **AC-05（月末跨夜归属、月结冻结防篡改与已结算更正防重差额 + 单独导出）**：
  - **月末跨夜归属**：`2026-11-30 22:00 – 2026-12-01 08:00` 跨午夜夜班按默认 `shift_start_date` 归属 `2026-11`，在 `2026-11` 计费 1 次、在 `2026-12` 计费 0 次，既不重复也不漏算；
  - **月结冻结不可篡改**：`2026-11` 执行 `settle` 变为 `settled` 后，尝试再次修改/退回申报单返 `409 MONTH_ALREADY_SETTLED`；直连 `nsched_app` 尝试对已冻结月执行 `INSERT`/`UPDATE`/`DELETE`（含 `night_allowance_claim`、`night_allowance_claim_item`、`work_hour_entry` 与目标月已冻结的 `settlement_delta_record`）均被 DB 触发器以 `42501` 拦截；
  - **已结算更正防重差额**：对已冻结 `2026-11` 的记录发起更正（含手工更正、延迟交接的 4C 听班与补审 `overtime_comp`），原 `2026-11` 申报总额与明细**零变化**；服务端自动生成 `settlement_delta_record`（`original_month='2026-11'`、`original_record_id`、`target_month='2026-12'`、`correction_key`）并计入 `2026-12` 未结算申报单；
  - **同笔更正重试防重**：首次创建返 `201 Created`（`deduplicated: false`）；携带相同或不同 `Idempotency-Key` 对同一 `correction_key` 重试更正，差额仅入账一次（全身份+差额 9 字段一致返 `200 OK` + `deduplicated: true`，任一字段不一致返 `409 DELTA_CORRECTION_CONFLICT`）；
  - **差额独立筛选与导出**：`GET /api/v1/hours-payroll/deltas` 支持按 `target_month` / `original_month` / `ward_id` / `delta_kind` 独立筛选；`GET /api/v1/hours-payroll/deltas/export.xlsx` 单独导出差额表，行数、原月份、原记录 ID、差额工时与差额金额与 JSON 100% 一致，并写 `audit_event`。
- **AC-06（权限隔离与 `nurse` 严格脱敏）**：
  - 跨病区、跨大科、跨院区、跨租户访问工时/调休/夜班费/差额/导出均返 `403 ORG_SCOPE_FORBIDDEN`（无筛选列表受 RLS 约束返回空集，不泄露存在性）；
  - `nurse` 访问夜班费标准、申报单、明细、差额、全病区工时核对或导出均返 `403 ROLE_FORBIDDEN`；直连 `nsched_app` 以 `nurse` 身份查 `night_allowance_standard` / `night_allowance_claim` / `night_allowance_claim_item` / `settlement_delta_record` 均返 0 行；
  - `nurse` 访问 `GET /api/v1/hours-payroll/my-summary` 仅返回本人脱敏工时（`workload_minutes`）与调休余额，响应严格排除 `performance_minutes`、`paid_minutes`、`unit_amount_cents`、`amount_cents`、他人信息及 `phone`/`labels`。
- **AC-07（迁移 `0021`、双层 RLS、冻结触发器与 S23 同步）**：
  - 迁移 `0021` 建表含全部复合 FK、`correction_key` 唯一约束、7 表双层 fail-closed RLS（未设 GUC 返 0 行、写被拒）与冻结月防篡改触发器；
  - `0021 -> 0020` 有状态降级守卫在存在任意 S37 数据时原子拒绝且数据不丢，干净库可无损回溯；
  - `upgrade_preflight.py` 与 `upgrade_rehearsal.py` 同步至 `HEAD_REVISION = "0021"` 并通过完整演练；
  - 严守 S05 AC-09 静态守卫（不越界调用 `save_rule_set(`）。
- **AC-08（前端 `#/hours-payroll` 工作台与 8 项侧边栏不变量）**：
  - 新增 `#/hours-payroll` 页面，包含「三口径工时与双口径核对」、「调休规则与余额」、「夜班费申报与冻结差额」三个页签；
  - `head_nurse` PC 侧边栏 `.app-sider .ant-menu-item` 严格保持 **8 项**，通过顶栏 `data-testid="header-hours-payroll-link"` 及 `#/statistics` 链接可达 `#/hours-payroll`；
  - `nurse` 仅可见脱敏的个人工时与调休余额视图，不渲染夜班费与薪酬列；
  - 零改动 `web/src/components/RosterGrid.tsx`，200 人滚动 `p95 <= 33ms` 零退化。
- **AC-09（真实 Chrome 桌面与 390px 端到端验收及全量回归）**：
  - 新增 `web/e2e/s37-hours-comp-night-allowance.mjs` 接入 `web/e2e/run.mjs`，在真实无头 Chrome 验收：
    - 桌面 `1440×900`：配置调休规则并验证三种模式计提 → 三口径工时与双口径核对 → 病区提交夜班费申报 → 护理部审核并月结冻结 → 对已冻结月发起更正并重试防重 → 独立筛选与导出差额 `.xlsx` → 校验 `head_nurse` 侧边栏严格 8 项；
    - 移动 `390×844`：护士查看脱敏个人工时与调休余额（确认无夜班费/金额泄漏且 0px 水平溢出）；
  - 0 console error、0 pageerror、0 意外失败请求；200 人滚动 `p95 <= 33ms`；既有 660 项 + S37 新增项 100% 全绿。

---

## 5. 错误码合同

| 场景 | HTTP 状态 | 错误码 | 数据保证 |
|---|---|---|---|
| 角色无权配置标准/审核/冻结/查看薪酬（含 `nurse` 查夜班费） | `403 Forbidden` | `ROLE_FORBIDDEN` | 不写入，不泄露 |
| 跨病区/跨大科/跨院区/跨租户或不存在的组织范围 | `403 Forbidden` | `ORG_SCOPE_FORBIDDEN` | 不泄露存在性 |
| 移动通道尝试执行护理部审核或月结冻结 | `403 Forbidden` | `PUBLISH_PC_ONLY` | 状态不变 |
| 找不到指定规则、工时、申报单或差额记录（含 RLS 不可见） | `404 Not Found` | `HOURS_PAYROLL_NOT_FOUND` | 不泄露 |
| 尝试修改/退回/重复结算已冻结自然月 | `409 Conflict` | `MONTH_ALREADY_SETTLED` | 原月快照与明细零变化 |
| 同一 `correction_key` 以不同差额载荷重试更正 | `409 Conflict` | `DELTA_CORRECTION_CONFLICT` | 不产生第二条差额，原差额不变 |
| 调休核销时可用余额不足 | `409 Conflict` | `COMP_BALANCE_INSUFFICIENT` | 余额不变 |
| 申报单非法状态转换（如 `draft -> approve`、`submitted -> settle`） | `409 Conflict` | `CLAIM_INVALID_STATE_TRANSITION` | 状态不变 |
| 乐观锁版本不匹配 | `409 Conflict` | `VERSION_CONFLICT` | 状态不变 |
| 调休阶梯区间重叠/非法、月份格式非法、金额为负等校验错误 | `422 Unprocessable Entity` | `VALIDATION_FAILED` | 返回字段路径 |
