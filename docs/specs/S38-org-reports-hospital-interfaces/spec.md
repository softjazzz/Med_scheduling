# S38（4E）多维组织报表与 HR/门禁/绩效院内接口契约 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格待审计**：基于分支 `codex/s25-aurora-workbench`、开发计划 4E（PRD §17.7、§17.9）及 S27/S31/S34/S35/S36/S37 既有架构编写 |
| PRD 覆盖 | [PRD V1.3 §17.7、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#177-报表和院内接口) |
| 设计依据 | [项目原则](../../constitution.md) 2.4、2.5、3.1、3.3–3.6、5；[S27 规格](../S27-org-staff-authorization/spec.md)；[S31 规格](../S31-weekly-approval-publish-workbench/spec.md)；[S34 规格](../S34-batch-edit-swimlanes-dept-dashboard/spec.md)；[S36 规格](../S36-tiered-oncall-event-ledger/spec.md)；[S37 规格](../S37-hours-comp-leave-night-allowance/spec.md) |
| 前置 | S23（升级预检/演练）、S25（极光工作台 8 项侧边栏与 200 人滚动基线）、S27（1A 院区→大科→病区组织树、五角色授权与双层 RLS）、S31（2C 周发布与 PC 通道守卫）、S35（4B 请假/加减班审批）、S36（4C 分级听班事件与 `actual_on_duty_minutes`）、S37（4D 三口径工时台账、夜班费申报冻结与防重差额表）已完成 |

---

## 1. 目标与范围边界

在保持既有 S14 统计台账（`/wards/{ward_id}/statistics`）、S34 月度排班汇总与 S37 工时/夜班费模块零破坏的前提下，交付覆盖**五维多口径组织报表（含 `.xlsx` 导出）**、**三大院内接口契约（HR 主数据 / 门禁实际考勤 / 绩效推送与差额重放）**及**Excel 临时异动补录**的完整业务与契约闭环：

1. **五维多口径组织报表与 `.xlsx` 导出**：
   - 支持按五个组织与人员维度钻取与汇总：**院区（`campus`）**、**大科（`department`）**、**病区（`ward`）**、**护士职级（`staff_level`：`N0`–`N4` 及未标注 `UNSPECIFIED`）**、**个人（`staff`）**；
   - 汇总五大核心业务指标：
     1. **值班**：包含主班值班班次与 4C 分级听班（备班 `standby` / 大科二值 `oncall_tier2` / 院区三值 `oncall_tier3`）排班班次、实到次数与实到分钟数；
     2. **夜班人次**：按归属自然月统计的有效夜班人次（`is_night = true`）；
     3. **休假**：统计休假天数/人次（覆盖发布班表 `state = 'leave'`、审批通过请假/休假申请及实际考勤休假记录）；
     4. **工时（双口径分列）**：严格分开输出 **人力负荷工时（`workload_minutes`）** 与 **绩效口径工时（`performance_minutes`）**，绝不混加；
     5. **夜班费（含已结算差额）**：以整型分输出当月基础夜班费（`base_amount_cents`）、入账差额（`delta_amount_cents`）与应发合计（`total_payable_amount_cents`）；
   - **独立口径选择与来源可追溯**：支持在三口径之间独立切换——`published_plan`（已发布排班计划）、`approved_adjusted`（审批调整后班次）、`actual_attendance`（实际考勤口径，融合门禁实际考勤与 4C 听班实到）；支持全表统一切换，也支持五大指标各自独立指定取数口径；每条汇总项均附带实际取数口径（`caliber`）与来源记录数（`source_record_count`）供审计核对；
   - JSON 接口与 `.xlsx` 导出共用同一领域聚合查询，数据 100% 一致，导出写脱敏 `audit_event`（严禁记录明文姓名）。
2. **三大院内接口契约 + Excel 临时异动补录**：
   - **HR 主数据同步接口**：接收院内 HR 推送的人员、病区归属、职级/能级（`N0–N4`）、职称、手机号与在册日期；支持按 `external_emp_no`（工号）或 `staff_code`（代号）关联身份、按批次幂等键（`delivery_id`）防重复投递、增量变更留痕与冲突/未知病区拒绝；因全库多表存在 `FOREIGN KEY (tenant_id, ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)` 且无级联更新，严禁就地 `UPDATE staff SET ward_id`，跨病区调动默认拒绝（`409 HR_IDENTITY_CONFLICT`），显式开启 `allow_cross_ward_transfer = true` 时按「归档原病区档案 + 目标病区建档」执行并记 `action = 'transfer'`；
   - **门禁实际考勤接入接口**：接收门禁系统打卡/考勤记录，支持跨午夜归属判定与 `actual_attendance` 工时自动落账至 S37 `work_hour_entry`；**当打卡归属月命中已冻结自然月（`night_allowance_claim.status = 'settled'`）时，安全降级为防重差额自动写入 S37 `settlement_delta_record`（顺延至首个未结算月），绝不触发冻结月 `42501` 崩溃**；支持按 `external_punch_id` 与批次键双重幂等防重及未匹配人员/异常打卡拒绝；
   - **绩效系统推送/拉取导出接口**：向绩效系统输出排班结果、双口径工时与夜班费申报表（含已结算更正差额）；支持按 `batch_key` 幂等生成、**增量差额推送**（已推送批次不重复推送旧记录，仅增量推送新增差额或新记录）、**显式批次重放**（下游超时补偿，载荷指纹严格一致）与完整投递日志及 `.xlsx` 拉取导出；
   - **Excel 临时异动补录**：支持下载标准模板、上传 `.xlsx`（覆盖临时人员异动 `staff_change` 与临时考勤补录 `attendance_supplement`），提供零落库预检（dry-run 行级校验与冻结月转差额提示）和确认提交（复用批次幂等防重与冻结月差额护栏）。
3. **权限隔离、脱敏与迁移 `0022`**：
   - 交付迁移 `0022_s38_org_reports_hospital_interfaces.py`（5 张新表 + 复合外键 + 幂等唯一键 + 双层 fail-closed RLS + `settlement_delta_record` 约束扩展 + 有状态 `0022 -> 0021` 降级守卫）与 S23 `HEAD_REVISION = "0022"` 同步；
   - 复用 5 角色权限体系：`nursing_dept` 管全院接口与绩效推送，`dept_head_nurse` / `head_nurse` 按组织范围查报表与执行补录，`scheduler_specialist` 仅授权范围只读组织报表，`nurse` 严禁读取院内接口/全院报表/他人夜班费（`403 ROLE_FORBIDDEN` + RLS 0 行），仅可通过专用脱敏接口查看本人报表；
   - HR 同步、门禁批处理、绩效推送与重放、Excel 补录提交均受 PC/可信系统通道守卫（移动通道返 `403 PUBLISH_PC_ONLY`）。
4. **前端工作台与 E2E（保持 S25 8 项侧边栏与 `RosterGrid.tsx` 零改动）**：
   - 新增 `#/org-reports` 页面（挂入 `EXTRA_PAGES`，顶栏新增 `header-org-reports-link` 且 390px 窄屏仅显图标，在 `Statistics.tsx` 新增快捷入口），严守 `head_nurse` PC 侧边栏 **8 项**，零改动 `RosterGrid.tsx`；
   - 提供「五维多口径组织报表」、「院内接口契约与投递台账」、「Excel 临时异动补录」三大页签；`nurse` 访问时仅渲染脱敏个人多口径报表。

### 1.1 明确非目标（Out of Scope）与「合成契约测试 vs 院方实际联调」边界声明

- **明确区分合成契约测试与院方真实环境联调（开发计划 4E 强制要求）**：
  - 本切片交付的所有 HR、门禁、绩效接口与契约验证均在隔离合成环境中运行，标记为 `contract_mode = 'synthetic_contract'`（**合成契约测试已通过**）；
  - 本切片**不连接任何真实医院 HR、门禁或绩效生产/测试系统**，不内置任何院方私密凭据或专属网关地址；**PRD §17.9 院方真实环境联调（责任方、真实字段映射微调、认证方式与网络联调）明确标注为「待外部对接」**，由阶段五现场联调承接。
- **不替代既有 S14 / S34 / S37 页面与接口**：既有 `/wards/{ward_id}/statistics`、`#/statistics`、`#/hours-payroll` 保持 100% 向后兼容。

### 1.2 PRD §17.9 待院方最终确认的可配置/待联调项声明

| 待确认项（PRD §17.9） | S38 合成契约确定性默认实现 | 院方联调对接方式 |
|---|---|---|
| HR 主数据字段映射与同步方式 | 标准 REST JSON 批量推入（`external_emp_no` / `staff_code`、`ward_code`、`staff_level` `N0–N4`）+ `delivery_id` 幂等键 | 联调时由院方适配器按本契约映射字段，或扩展 `contract_mode = 'hospital_live'` |
| 门禁考勤打卡字段与异常阈值 | `external_punch_id`、`clock_in_at`/`clock_out_at`（Asia/Shanghai）、单次打卡 `(0, 24h]` 有效、跨午夜归属继承 S37 `hours_comp_rule_config` | 联调时对接院方门禁视图/推送适配器，归属规则通过 S37 配置表零改代码切换 |
| 绩效系统接收协议（推 vs 拉） | 同时提供推送批次生成/增量差额重放 API 与 JSON/`.xlsx` 拉取导出契约 | 联调时按院方绩效系统选定推送回调或定时拉取模式 |
| 报表默认取数口径 | 默认三口径均可独立选择，UI 默认展示 `actual_attendance`（实绩）并一键切换 `published_plan` / `approved_adjusted` | 院方按管理习惯在查询参数中独立指定各指标口径 |

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S38-Q1 | **统一投递批次台账 + 三类专用业务留痕表**。新增 `integration_delivery_batch` 统一承载 HR、门禁、绩效推送、Excel 临时补录的幂等键、载荷摘要（`payload_sha256`）、`contract_mode` 与状态统计；再分别以 `hr_sync_record`、`attendance_punch_record`、`performance_push_batch` + `performance_push_item` 持久化业务级明细与防重指纹。 | 统一审计与幂等语义，同时确保每类院内接口的字段约束、冲突原因与差额重放状态结构清晰可查。 |
| S38-Q2 | **门禁考勤与 Excel 考勤补录严守 S37 冻结月防线**。写入 `work_hour_entry` 前主动检查 `(tenant_id, ward_id, settlement_month)` 是否存在 `night_allowance_claim.status = 'settled'`；若未冻结则以 `idempotency_key = 'att:' || external_punch_id` 幂等落账；若已冻结则自动顺延至首个未结算月，以 `correction_key = 'att_late:' || external_punch_id` 幂等写入 `settlement_delta_record`（`original_record_kind = 'attendance_punch'`）。 | 既不破坏 S37 冻结月 DB `42501` 硬护栏，又避免门禁延迟回传或跨月补录触发 500 崩溃，与 S37 延迟听班/补审逻辑完全一致。 |
| S38-Q3 | **绩效推送采用「记录级指纹防重 + 批次级显式重放」双机制**。`performance_push_batch` 按 `(tenant_id, batch_key)` 幂等；`performance_push_item` 按 `(tenant_id, item_kind, source_record_id, record_fingerprint)` 记录已推送指纹。增量推送自动过滤已推送且未变动的旧记录，仅纳入新增差额或新记录；显式重放仅重发既有批次快照并递增 `replay_count`。 | 彻底消除“已推送批次重复推旧记录导致绩效重复发钱”的财务风险，同时支持下游超时安全重放。 |
| S38-Q4 | **五维三口径报表采用实时聚合 + 指标级独立口径追溯**。每项指标支持独立指定 `published_plan` / `approved_adjusted` / `actual_attendance`：计划口径取 S37 `work_hour_entry(caliber='plan')` + 发布班表休假/听班排班；调整口径叠加 `caliber='adjusted'` + 已审批请假/变更；实绩口径融合 `source_kind IN ('actual_attendance', 'oncall_actual', 'manual_supplement')` 及 4C `oncall_event(status='handed_over')`。夜班费按 S37 `night_allowance_claim_item` 与 `settlement_delta_record` 聚合。JSON 与 `.xlsx` 共用唯一聚合函数。 | 保证多维钻取口径严格对齐 S36/S37 权威数据，消除静态汇总表与业务流水漂移风险。 |
| S38-Q5 | **严格五角色权限隔离与 `nurse` 零侧信道**。5 张 S38 新表在 DB RLS 层对 `nurse` 恒返 0 行；路由层对 `nurse` 访问组织报表或任一院内接口均返 `403 ROLE_FORBIDDEN`；`nurse` 仅通过 `GET /api/v1/org-reports/my-report` 读取本人脱敏三口径数据（严禁返回 `performance_minutes`、`*_cents`、能级或他人信息）。HR/门禁/绩效批处理写接口限 `nursing_dept` 且强制 `require_pc_channel(request)`。 | 与 PRD §17.5/§17.7 及 S27/S35/S36/S37 权限脱敏红线保持绝对一致。 |
| S38-Q6 | **严守 S25 8 项侧边栏与 `RosterGrid.tsx` 零改动**。将 `#/org-reports` 加入 `App.tsx` 的 `EXTRA_PAGES`（排除出 `siderDashboardPages`），顶栏新增 `data-testid="header-org-reports-link"`（390px 窄屏仅显图标防溢出），在 `Statistics.tsx` 新增快捷入口；绝不修改 `RosterGrid.tsx`。 | 保障 `head_nurse` PC 侧边栏严格 8 项断言与 200 人滚动 `p95 <= 33ms` 零退化。 |

---

## 3. 核心业务规则、口径定义与权限矩阵

### 3.1 五维三口径组织报表取数规则

#### 五个分组维度（`group_by`）
| 维度枚举 | 分组主键 | 标签来源 | 适用角色范围 |
|---|---|---|---|
| `campus` | `site.id` | 院区名称与代码 | `nursing_dept`（及跨院区授权者） |
| `department` | `department.id` | 大科名称与代码 | `nursing_dept`、`dept_head_nurse`（本大科） |
| `ward` | `ward.id` | 病区名称与代码 | 全部非 `nurse` 角色（受 `read_ward_ids` 约束） |
| `staff_level` | 职级 `N0`–`N4` / `UNSPECIFIED` | 从 `staff.labels` 提取唯一层级标签 | 全部非 `nurse` 角色（按可读病区汇总） |
| `staff` | `staff.id` | 护士代号、姓名（导出审计脱敏）与所属病区/职级 | 全部非 `nurse` 角色（按可读病区汇总） |

#### 五大指标 × 三口径取数映射
| 指标 | `published_plan`（已发布排班计划） | `approved_adjusted`（审批调整后班次） | `actual_attendance`（实际考勤口径） |
|---|---|---|---|
| **值班**（`duty`） | 已发布计划在岗主班数（`work_hour_entry` `caliber='plan'`）+ 已发布 4C 听班排班次数（`oncall_schedule_entry` `status='published'`） | 计划主班数叠加审批变更净增减（`caliber='adjusted'`）+ 已发布听班排班次数（`oncall_schedule_entry` `status='published'`） | 门禁实际出勤班次数（`work_hour_entry` `source_kind='actual_attendance'` 且关联 `punch_type='work'`）+ 4C 听班实到次数与实到分钟数（`oncall_event` `status='handed_over'` / `source_kind='oncall_actual'`） |
| **夜班人次**（`night_shifts`） | `work_hour_entry` `caliber='plan'` 且 `is_night=true` 计次 | `plan` 夜班数 + `caliber='adjusted'` 中 `is_night=true` 净调整次数（按符号增减） | `caliber='actual'` 中 `is_night=true` 计次（含门禁夜班打卡与实绩补录） |
| **休假**（`leave`） | 已发布排班快照中 `state='leave'` 的班次/天数 | 计划休假 + 审批通过的请假申请（`period_request` `kind='leave'` 且 `status='approved'`）与调休核销（`comp_leave_ledger` `entry_type='redeem'`）增量 | 实际考勤中标记 `punch_type='leave'` 的记录数（`attendance_punch_record` `routing_mode<>'rejected'`）+ 审批生效且无打卡冲突的休假天数 |
| **工时**（`hours`） | `work_hour_entry` `caliber='plan'` 的 `workload_minutes` 与 `performance_minutes`（双列分报） | `plan` + `caliber='adjusted'` 的 `workload_minutes` 与 `performance_minutes` 净合计（双列分报） | `caliber='actual'`（`actual_attendance` + `oncall_actual` + 实绩 `manual_supplement`）的 `workload_minutes` 与 `performance_minutes`（双列分报） |
| **夜班费**（`night_allowance`） | 基于 `work_hour_entry(caliber='plan', night_allowance_eligible=true)` 按生效 `night_allowance_standard` 计算的计划应计夜班费（`base_amount_cents`，`delta_amount_cents = 0`） | 当月 `night_allowance_claim_item` 汇总（`base_amount_cents`）+ `settlement_delta_record(target_month=month)` 差额（`delta_amount_cents`） | 当月已审核/已结算 `night_allowance_claim`（`status IN ('approved', 'settled')`）下明细汇总（`base_amount_cents`）+ `settlement_delta_record(target_month=month)` 差额（含延迟门禁与听班差额，`delta_amount_cents`） |

- 每条返回行均包含 `trace` 对象：`{ calibers: { duty, night_shifts, leave, hours, night_allowance }, source_record_counts: { work_hour_entries, oncall_records, attendance_punches, leave_records, claim_items, delta_records } }`，确保任意汇总数字均可追回来源口径与记录条数。
- **`nurse` 个人脱敏报表（`GET /api/v1/org-reports/my-report`）数据源约束**：严禁读取 5 张 S38 院内接口表（其在 RLS 层对 `nurse` 恒返 0 行）且不引入任何 `SECURITY DEFINER` 旁路；`my-report` 仅读取 `nurse` 已有本人 RLS 读权的权威表（`work_hour_entry`、`oncall_event`、已发布班表快照与本人 `period_request`），其中 `actual_attendance` 实绩工时与出勤直接来自已落账的 `work_hour_entry(caliber='actual')` 与 `oncall_event(status='handed_over')`。

### 3.2 角色权限与通道守卫矩阵

| 功能模块 | `nurse` | `scheduler_specialist` | `head_nurse` | `dept_head_nurse` | `nursing_dept` | 通道要求 |
|---|---|---|---|---|---|---|
| 五维多口径组织报表查询与 `.xlsx` 导出 | **禁止（`403 ROLE_FORBIDDEN`）** | 仅授权范围只读查询与导出（按 `read_ward_ids`） | 本病区/可读范围查询与导出 | 本大科及下属病区查询与导出 | 全院/授权院区大科病区查询与导出 | PC / H5 均可读 |
| 个人脱敏多口径报表（`GET /my-report`） | 仅本人脱敏数据（零金额/零绩效/零能级/零他人） | — | — | — | — | PC / H5 均可读 |
| HR 主数据同步（`POST /integrations/hr/sync`） | **禁止（`403`）** | **禁止（`403`）** | **禁止（`403`）** | **禁止（`403`）** | 持写权可执行（按 `write_ward_ids` 校验目标病区） | **PC / 可信通道（移动返 `403 PUBLISH_PC_ONLY`）** |
| 门禁实际考勤接入（`POST /integrations/attendance/punches`） | **禁止（`403`）** | **禁止（`403`）** | **禁止（`403`）** | **禁止（`403`）** | 持写权可执行（按 `write_ward_ids` 校验目标病区） | **PC / 可信通道（移动返 `403 PUBLISH_PC_ONLY`）** |
| 绩效系统推送、增量差额重放与批次导出 | **禁止（`403`）** | **禁止（`403`）** | **禁止（`403`）** | **禁止（`403`）** | 持写权可执行与导出 | **PC / 可信通道（写操作移动返 `403 PUBLISH_PC_ONLY`）** |
| Excel 临时异动补录（预检 + 提交） | **禁止（`403`）** | **禁止（`403`）** | 本病区（`write_ward_ids`）可预检与提交 | 授权病区可预检与提交 | 授权病区可预检与提交 | 提交强制 **PC 通道（移动返 `403 PUBLISH_PC_ONLY`）** |
| 院内接口投递台账查询 | **禁止（`403` + RLS 0 行）** | **禁止（`403`）** | 仅可读本人/本病区补录批次 | 仅可读本大科相关批次 | 全院/授权范围可读 | PC / H5 均可读 |

---

## 4. 验收标准（AC-01 ~ AC-09）

- **AC-01（五维多口径组织报表与指标独立口径切换 + `.xlsx` 导出一致性）**：
  - `GET /api/v1/org-reports/summary` 支持按 `campus`、`department`、`ward`、`staff_level`（`N0`–`N4`）、`staff` 五个维度分组汇总值班（含 4C 听班实到）、夜班人次、休假、双口径工时（人力负荷 + 绩效口径）与夜班费（含已结算差额）；
  - 同一数据集切换 `published_plan` / `approved_adjusted` / `actual_attendance` 三口径及对单指标独立覆盖口径（如值班选 `actual_attendance`、工时选 `published_plan`）时，返回结果与各口径底层事实 100% 吻合，且每条汇总项均携带 `trace.calibers` 与 `trace.source_record_counts`；
  - `GET /api/v1/org-reports/export.xlsx` 导出结果与 JSON 汇总行数、五维标签、口径标识、五大指标数值 100% 一致，并写脱敏 `audit_event`（不含护士明文姓名）。
- **AC-02（HR 主数据同步契约：身份关联、幂等防重、增量留痕与冲突拒绝）**：
  - `POST /api/v1/integrations/hr/sync` 支持按 `external_emp_no` 或 `staff_code` 关联已有人员并更新职级（`N0–N4`）/职称/手机号/在册日期，新工号自动建档，`hr_sync_record` 完整留存变更字段与脱敏前后快照；跨病区调动严禁就地 `UPDATE staff SET ward_id`（防止违反全库 17 处复合 FK），默认返 `409 HR_IDENTITY_CONFLICT`，显式开启 `allow_cross_ward_transfer=true` 时归档原病区档案并在目标病区新建档案（`action='transfer'`，历史 FK 零破坏）；
  - 相同 `delivery_id` + 相同载荷重试返回 `200 OK`（`deduplicated: true`）且不重复写记录；相同 `delivery_id` + 异载荷返回 `409 INTEGRATION_IDEMPOTENCY_CONFLICT`；
  - 传入未知 `ward_code`、越权病区、非法职级（如 `N9`）、同批重复工号或 `external_emp_no` 与 `staff_code` 指向不同人员时拒绝（`422` / `403` / `409`），原子模式零脏写入。
- **AC-03（门禁实际考勤接入契约：跨午夜归属、自动落账、冻结月差额护栏与防重）**：
  - `POST /api/v1/integrations/attendance/punches` 接入实际打卡记录，正确识别跨午夜打卡并按病区 `cross_midnight_attribution` 归属唯一 `work_date` 与 `settlement_month`，未冻结月自动幂等写入 S37 `work_hour_entry`（`caliber='actual', source_kind='actual_attendance'`）；
  - 当打卡归属月已月结冻结（`night_allowance_claim.status = 'settled'`）时，**不触发 `42501` 崩溃**，而是自动顺延至首个未结算月并幂等写入 `settlement_delta_record`（`original_record_kind='attendance_punch'`、`correction_key='att_late:' || external_punch_id`），在 `attendance_punch_record` 标记 `routing_mode='settled_month_delta'`；
  - 相同 `delivery_id` 或相同 `external_punch_id` 重复投递严格幂等防重（异载荷返 `409`）；未匹配人员或异常打卡（下班早于上班、超 24 小时）明确拒绝并记录 `reject_reason`。
- **AC-04（绩效系统推送与拉取导出契约：幂等生成、增量差额推送、显式重放与投递日志）**：
  - `POST /api/v1/integrations/performance/push` 输出排班结果、双口径工时与夜班费申报表（含已结算差额），按 `batch_key` 幂等生成（同 `batch_key` + 同参数返 `200` `deduplicated: true`，异参数返 `409`）；
  - **差额重放/增量防重**：在首次推送完成后，若原月无新增差额，再次以新 `batch_key` 执行增量推送仅返回 `0` 条新增记录（绝不重复推送旧记录）；若随后产生新的 `settlement_delta_record`，增量推送仅包含该新增差额记录；
  - `POST /api/v1/integrations/performance/batches/{batch_id}/replay` 允许显式重放已有批次，递增 `replay_count`、保持载荷指纹不变并追加 `integration_delivery_batch` 日志；`GET .../export.xlsx` 导出内容与批次 JSON 100% 一致；所有批次均明确标注 `contract_mode = 'synthetic_contract'`。
- **AC-05（Excel 临时异动补录：模板、dry-run 预检、提交防重与冻结月护栏）**：
  - `GET /api/v1/integrations/excel-supplement/template.xlsx` 支持下载 `staff_change` 与 `attendance_supplement` 模板；
  - `POST /api/v1/integrations/excel-supplement/preview` 执行零落库预检，精准报告行号、列名、错误原因及命中已冻结月将自动转差额的提示；
  - `POST /api/v1/integrations/excel-supplement/commit` 拒绝含错误行的文件（`422`）；合法文件复用批次幂等防重提交，考勤补录命中已冻结月时安全写入 `settlement_delta_record` 而非崩溃。
- **AC-06（权限隔离、PC 通道守卫与 `nurse` 严格脱敏）**：
  - 跨病区/跨大科/跨院区/跨租户查询报表或执行补录/同步均返 `403 ORG_SCOPE_FORBIDDEN`；
  - `scheduler_specialist` 仅可只读授权范围组织报表，调用 HR/门禁/绩效/Excel 补录写接口返 `403 ROLE_FORBIDDEN`；`head_nurse`/`dept_head_nurse` 调用全院 HR/门禁/绩效推送返 `403 ROLE_FORBIDDEN`；
  - `nurse` 访问组织报表、导出、任一院内接口或投递台账均返 `403 ROLE_FORBIDDEN`；直连 `nsched_app` 以 `nurse` 身份查询 5 张 S38 新表均返 0 行；`GET /api/v1/org-reports/my-report` 仅返回 `nurse` 本人脱敏三口径数据（零金额、零绩效工时、零能级、零他人信息）；
  - 移动通道（`X-Client-Channel: h5/mobile/miniprogram`）调用 HR 同步、门禁批处理、绩效推送/重放、Excel 补录提交均返 `403 PUBLISH_PC_ONLY`。
- **AC-07（迁移 `0022`、双层 fail-closed RLS 与 S23 同步）**：
  - 迁移 `0022_s38_org_reports_hospital_interfaces.py` 建表含全部复合 FK、幂等唯一键、5 表双层 fail-closed RLS（未设 GUC 返 0 行、写被拒）与 `settlement_delta_record` 约束扩展；
  - `0022 -> 0021` 有状态降级守卫在存在任意 S38 数据或 `original_record_kind='attendance_punch'` 差额时原子拒绝且数据不丢，干净库可无损回溯；
  - `upgrade_preflight.py` 与 `upgrade_rehearsal.py` 同步至 `HEAD_REVISION = "0022"` 并通过全链演练；严守 S05 AC-09 静态检查。
- **AC-08（前端 `#/org-reports` 工作台、8 项侧边栏不变量与零改动 `RosterGrid.tsx`）**：
  - 新增 `#/org-reports` 页面，包含「五维多口径组织报表」、「院内接口契约与投递台账」（显著标示“合成契约测试 / §17.9 院方真实联调待外部对接”）、「Excel 临时异动补录」三个页签；
  - `head_nurse` PC 侧边栏 `.app-sider .ant-menu-item` 严格保持 **8 项**，通过顶栏 `data-testid="header-org-reports-link"`（390px 仅显图标）与 `Statistics.tsx` 快捷入口可达 `#/org-reports`；
  - `nurse` 访问 `#/org-reports` 仅展示脱敏个人多口径报表，不渲染金额/夜班费/绩效列或院内接口页签；零改动 `web/src/components/RosterGrid.tsx`。
- **AC-09（真实 Chrome 桌面与 390px 端到端验收及全量回归）**：
  - 新增 `web/e2e/s38-org-reports-hospital-interfaces.mjs` 接入 `web/e2e/run.mjs`，在真实无头 Chrome 验收：
    - 桌面 `1440×900`：五维钻取与三口径独立切换 → `.xlsx` 导出 → 触发 HR 同步与门禁考勤接入（含冻结月转差额）→ 绩效推送与增量差额重放 → Excel 临时异动补录预检与提交 → 校验 `head_nurse` 侧边栏严格 8 项；
    - 移动 `390×844`：护士查看脱敏个人多口径报表（确认无金额/夜班费/接口泄漏且 0px 水平溢出，顶栏 `header-org-reports-link` 无溢出）；
  - 0 console error、0 pageerror、0 意外失败请求；200 人滚动 `p95 <= 33ms`；既有 677 项 + S38 新增项 100% 全绿。

---

## 5. 错误码合同

| 场景 | HTTP 状态 | 错误码 | 数据保证 |
|---|---|---|---|
| 角色无权访问报表/院内接口/补录（含 `nurse` 查报表与接口） | `403 Forbidden` | `ROLE_FORBIDDEN` | 不写入，不泄露 |
| 跨病区/跨大科/跨院区/跨租户或越权目标组织范围 | `403 Forbidden` | `ORG_SCOPE_FORBIDDEN` | 不泄露存在性 |
| 移动通道尝试调用 HR/门禁/绩效批处理或 Excel 补录提交 | `403 Forbidden` | `PUBLISH_PC_ONLY` | 状态不变 |
| 找不到指定投递批次或绩效推送批次（含 RLS 不可见） | `404 Not Found` | `INTEGRATION_BATCH_NOT_FOUND` | 不泄露 |
| 同 `delivery_id`/`batch_key`/`external_punch_id` 携带不同载荷重试 | `409 Conflict` | `INTEGRATION_IDEMPOTENCY_CONFLICT` | 原批次与业务表零变化 |
| HR 同步出现 `external_emp_no` 与 `staff_code` 指向不同人员等身份冲突 | `409 Conflict` | `HR_IDENTITY_CONFLICT` | 原子拒绝，零脏写 |
| 未知病区编码、非法职级、异常打卡时段、Excel 模板/行校验失败 | `422 Unprocessable Entity` | `VALIDATION_FAILED` | 返回行号/字段路径，零脏写 |
