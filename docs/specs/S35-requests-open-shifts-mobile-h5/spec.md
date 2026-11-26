# S35（4B）申请审批、请假防撞、开放班认领、BCC 私发通知与门户 H5 脱敏视图 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已修订（待 `s35-auditor` 复审）**：基于分支 `codex/s25-aurora-workbench`、采购开发计划 4B、SaaS 融合蓝图 4B 交互规格及 S26–S34 既有契约编写，已逐项吸收第 1 轮只读审计（#139）全部 3 P1 / 3 P2 |
| PRD 覆盖 | [PRD V1.3 §17.5、§17.8、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.5、3.1–3.6、4.1–4.3、5；[采购开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 4B；[医院护理排班 SaaS 融合复刻蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) §二、§三、§四.4、§六 |
| 前置 | S10（发布与变更后端）、S23（升级预检与恢复演练）、S25（UI4 极光工作台）、S26（1B 同日多班）、S27（1A 三层组织与双层 RLS）、S29（2A 模板与规则治理）、S30（2B 完整日期约束）、S31（2C 周审批发布与 PC 发布守卫）、S32（3A 大科联合求解）、S33（3B 14 天拆两周独立审批发布）、S34（4A 批量编辑与护理部看板）已完成 |

## 1. 目标与范围边界

在**不破坏既有单周期与双周审批发布契约、不破坏既有 619 项真实浏览器 E2E、保持 `head_nurse` PC 侧边栏严格 8 项与 200 人网格虚拟滚动性能（`p95 <= 33ms`）、严守服务端为准/历史不可变/双层 fail-closed RLS 原则**的前提下，交付采购阶段四 `4B 申请和移动端` 并顺势落地蓝图 4B 融合交互：

1. **护士实名绑定与本人意愿提交（含周四截止锁与 5 条上限）**：
   - 护士实名绑定本人 `staff_id` 后方可自助提交/撤回排班意愿，仅可操作本人记录（越权指定他人返回 `403 FORBIDDEN`）；
   - 单周期每人有效意愿上限 **5 条**（不含已撤回记录），提交第 6 条服务端返回 `422 PREFERENCE_LIMIT_EXCEEDED`；
   - 周四 `24:00`（`Asia/Shanghai`，支持周期级自定义覆盖）前允许提交与撤回，截止后提交/修改/撤回一律返回 `409 PREFERENCE_DEADLINE_PASSED`；
   - 并发提交通过事务级咨询锁 + `Idempotency-Key` 保证幂等重放且绝不突破 5 条上限。
2. **5 类班表变更申请与按版本重校验审批**：
   - 交付 5 类结构化申请：`roster_change`（班表修改）、`overtime_comp`（加减班时长）、`shift_swap`（换班）、`oncall_swap`（值班调换）、`standalone_oncall`（独立值班）；
   - 支持提交、撤回、多维筛选（病区、类型、状态、提交时间、审批时间）及管理员审批通过/驳回；
   - 审批通过时按最新权威发布版本重校验全部硬规则（含 S30 48h 夜班间隔、自然月夜班上限、孕哺禁忌、带教配比、跨周第 1 周依赖），发现基准版本漂移返回 `409 ROSTER_VERSION_DRIFT` 绝不静默覆盖；审批生效落盘产生不可变新 `roster_version` 与发布/变更留痕，全流程写入 `audit_event`。
3. **请假同日防撞查询与禁休期/最小在岗底线拦截**：
   - 新增只读同日防撞查询接口，按日返回已有请假/排班占用、禁休期命中情况与扣减后的剩余在岗人数；对 `nurse` 严格脱敏仅返回聚合计数，不泄露他人姓名与请假记录；
   - 新增病区级禁休期（`embargo`）与最小在岗底线（`min_on_duty`，含总在岗人数、N3+ 高年资人数、合格带教人数）配置接口；
   - 提交请假时服务端逐日校验，命中禁休期返回 `422 LEAVE_EMBARGO_BLOCKED`，跌破最小在岗底线返回 `422 LEAVE_MIN_ON_DUTY_BREACHED`，均附清晰中文原因与冲突日期列表。
4. **四态开放班认领（`open -> claimed -> approved -> closed`）**：
   - 护士长/有写权限角色发布空缺开放班（`open`），本病区在册护士认领（`claimed`）或撤回认领（回退 `open`）；
   - 并发认领通过行级 `FOR UPDATE` 与状态条件更新实现原子唯一，绝不双抢（竞争失败者返回 `409 OPEN_SHIFT_ALREADY_CLAIMED`）；
   - 护士长审批通过时按最新权威版本重校验硬规则（严防孕哺禁忌、48h 夜班间隔、月夜班上限等违规认领生效，违规返回 `422 OPEN_SHIFT_RULE_VIOLATION`；版本漂移返回 `409 ROSTER_VERSION_DRIFT`），落盘新版本后自动关闭开放班（`approved -> closed`），亦支持手动关闭未认领开放班。
5. **BCC 逐人私发站内通知**：
   - 发布班表、5 类申请审批通过/驳回、开放班审批生效或管理员主动定向发送时，按目标收件人逐条生成独立私发通知记录（`bcc_notification`）；
   - 每条通知仅包含收件人本人的班次或审批结论，绝不泄露他人姓名、班次、请假/孕哺等敏感原因；
   - 支持收件人查询未读/已读列表与单条/全部已读标记；PostgreSQL 双层 fail-closed RLS 强制仅 `recipient_user_id = app_actor_user_id()` 可读/更新已读状态。
6. **门户 H5 移动脱敏视图（`#/mobile`）与 PC 发布硬隔离**：
   - 提供 `390×844` 专属移动门户视图（`#/mobile`）：护士可查本人及本病区已发布脱敏班表、提交/撤回意愿、认领开放班与查看 BCC 私发通知；
   - 服务端门户脱敏视图严格剥离能级（`labels`）、职称、工号、手机号、`paid_minutes`、夜班费/薪酬及管理备注，仅输出姓名、日期、班次与按时段计算的 `scheduled_minutes`；
   - 护士长可在移动 H5 编辑草稿与送审，但界面隐藏发布按钮并提示「请在 PC 端执行最终发布」；前端在 `#/mobile` 路由自动携带 `X-Client-Channel: h5`，即便移动会话直调发布 API，服务端仍强制返回 `403 PUBLISH_PC_ONLY`。
7. **数据库迁移 `0019` 与 S23 预检/演练同步**：
   - 新增 Alembic 迁移 `0019`（新增 `schedule_change_request`、`ward_leave_coverage_rule`、`open_shift`、`bcc_notification` 四张业务表，扩展 `schedule_period.preference_deadline_at`，补充 `period_request` 护士本人意愿 RLS 与受控 `bump_period_requests_version` / `bind_self_staff` 函数，落实复合 FK、双层 fail-closed RLS 与 `0019 -> 0018` 有状态降级守卫）；
   - 同步更新 S23 `upgrade_preflight.py`（`HEAD_REVISION = "0019"`）与 `tools/dev/upgrade_rehearsal.py`（升级至 `0019`、恢复校验及 `0019 -> 0018` 有状态降级拒绝演练）。

### 明确非目标（Out of Scope）

- **不做依赖外部国内微信资质主体与线上审核的小程序发版与真实微信登录联调**（沿用 S11 外部依赖边界，本期交付完整公开 API 与门户 H5 脱敏视图）；
- **不做 4C 分级听班呼叫发起、到岗签到、交接记录与听班事件台账**；
- **不做 4D 三口径工时台账、阶梯/标准/月固定调休核算与夜班费跨月冻结差额结算**；
- **不做 4E HR / 门禁 / 绩效院内外部接口联调与 SaaS 商业化计费/算力点模块**；
- **不做外部短信/微信模板消息真实网关投递**（本期交付站内 BCC 逐人私发通知闭环，保留通道扩展点）。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S35-Q1 | **周四截止锁统一以 `Asia/Shanghai` 自然周计算，并允许周期级覆盖**。当 `schedule_period.preference_deadline_at IS NULL` 时，默认截止时间为该排班周期首日（`start_date`）所在自然周（周一为每周首日）上一周的周四 `24:00:00+08:00`（即上周五 `00:00:00+08:00`，公式：`monday(start_date) - 3 days` 的 `00:00:00 Asia/Shanghai`）。服务端以 `now() >= deadline` 判定已截止，返回 `409 PREFERENCE_DEADLINE_PASSED`。周期创建/更新支持可选 `preference_deadline_at` 覆盖，便于特殊节假日周期与确定性测试。 | 满足 PRD §17.5「每周四 24:00 前提交下周意愿」的精确时区语义，消除跨时区歧义与测试时钟抖动。 |
| S35-Q2 | **护士意愿并发上限防超限采用 `pg_advisory_xact_lock` + 现有 `Idempotency-Key`**。提交意愿时在事务内先按 `(period_id, staff_id)` 获取事务级咨询锁，再统计未撤回意愿条数（`kind = 'wish' AND withdrawn_at IS NULL`），达到 5 条立即返回 `422 PREFERENCE_LIMIT_EXCEEDED`。同时通过受控 `SECURITY DEFINER` 函数 `bump_period_requests_version` 递增 `schedule_period.requests_version`，绝不向 `nurse` 开放 `schedule_period` 写权限。 | 在不放宽 `schedule_period` RLS 的前提下，彻底消除高并发竞态导致的第 6 条穿透。 |
| S35-Q3 | **5 类申请统一落表 `schedule_change_request`，审批生效严格遵循版本防漂移、PC 发布隔离与硬规则零妥协**。换班申请不占用个人意愿 5 条额度（PRD §17.9 明确记录为默认假设：意愿额度仅计 `period_request.kind='wish'`）。全部 5 类申请创建时要求目标周期为非导入周期（`ensure_planned`）且 `roster_version >= 1`（否则 `409 NO_ROSTER`）。涉及班表变动的 4 类申请（`roster_change`/`shift_swap`/`oncall_swap`/`standalone_oncall`）提交时锁定 `base_roster_version`，审批通过时若目标周期已发布则强制执行 `require_pc_channel`（移动通道返 `403 PUBLISH_PC_ONLY`）、`can_publish_ward`（排班专员返 `403 ROLE_FORBIDDEN`）并要求 `published_version == base_roster_version == roster_version`（否则返 `409 ROSTER_VERSION_DRIFT` 或 `409 UNPUBLISHED_CHANGES`）；通过独立硬规则校验与听班 `service_scope` 鉴权后生成不可变新版本（复用 `roster_version` 既有 `source` 值 `'swap'`/`'manual'`）。`overtime_comp` 仅登记加减班时长调整、不修改班表格子，故免除 `ROSTER_VERSION_DRIFT`/`PUBLISH_PC_ONLY` 校验但仍强制 `expected_version` 乐观并发、`ensure_planned`、`audit_event` 与 BCC 通知。 | 严格遵守宪法 §2.2、§2.4、§3.3 与 PRD §17.5，杜绝移动通道借变更审批绕过 PC 发布隔离，避免版本漂移静默覆盖与历史模型破坏。 |
| S35-Q4 | **开放班四态流转默认“审批即落盘并自动关闭”，同时保留显式关闭入口**。`open_shift` 状态域为 `('open', 'claimed', 'approved', 'closed')`：认领（`open -> claimed`）使用 `FOR UPDATE` 原子防双抢；审批通过（`POST .../approve`）默认 `auto_close = true`，在同一事务内完成版本重校验、硬规则复核、班表新版本落盘、写入 `approved_by`/`approved_at` 并自动置为 `closed`（`close_reason = 'approved_applied'`），响应附 `transition_history`；传入 `auto_close = false` 时停留在 `approved` 态供人工调用 `POST .../close` 关闭；未认领开放班亦可直接手动关闭（`close_reason = 'manual_close'`）。 | 同时满足临床“一键审批即生效关单”与四态完整可观测、可审计要求。 |
| S35-Q5 | **BCC 通知执行数据库级收件人单人隔离（Strict Recipient-Only RLS）**。`bcc_notification` 的 `SELECT`/`UPDATE` 策略仅允许 `recipient_user_id = app_actor_user_id()`，即使同一病区护士长或同科护士也无法通过 SQL 窥探他人收件箱；每条通知正文与 `payload` 在写入前即按收件人逐条构造脱敏内容，不含任何第三方人员信息或孕哺/疾病敏感原因。 | 从应用层与 PostgreSQL RLS 双层根除通知隐私泄露与群发侧信道。 |
| S35-Q6 | **严保 `head_nurse` PC 侧边栏 8 项不变与 200 人工作台零退化**。请假同日防撞日历、5 类申请审批中心与四态开放班认领全部收拢进既有「请假与意愿」页（`#/requests`）的多标签页结构（默认首标签保持既有表单控件与 DOM 契约不变）；BCC 通知以顶栏铃铛抽屉承载；门户 H5 作为独立路由 `#/mobile` 渲染（无桌面侧边栏），顶栏提供快捷入口；不修改 `RosterGrid.tsx` 虚拟滚动核心。 | 100% 兼容 S25 `aurora-workbench.mjs` 8 项菜单断言、S08 `grid-200.mjs` `p95 <= 33ms` 性能基线及全部 619 项既有 E2E。 |

---

## 3. 可测试验收标准（AC-01 ~ AC-08）

### AC-01：护士实名绑定、本人意愿提交与周四截止锁
- **实名绑定**：
  - 未绑定 `staff_id` 的 `nurse` 调用意愿提交接口返回 `403 STAFF_BINDING_REQUIRED`；
  - `POST /api/v1/me/bind-staff` 校验 `ward_id`（须在 `read_ward_ids`）、`employee_no` 与 `name` 匹配本病区在册未绑定人员，成功后绑定 `app_user.staff_id` 并写 `audit_event(action='user.bind_staff')`；姓名/工号不匹配返 `422 STAFF_IDENTITY_MISMATCH`，已被他人绑定返 `409 STAFF_ALREADY_BOUND`，非 `nurse` 或已绑定返 `409 STAFF_ALREADY_BOUND`；
- **本人越权保护**：
  - 护士提交/撤回意愿（`POST /api/v1/wards/{ward_id}/periods/{period_id}/requests` 及 `.../withdraw`）仅允许 `kind = 'wish'` 且 `staff_id == principal.staff_id`（可省略 `staff_id` 由服务端自动注入本人 ID）；尝试为他人提交或撤回他人意愿、或以 `nurse` 身份直接提交 `kind = 'leave'` 返回 `403 FORBIDDEN`；
- **5 条上限与撤回释放**：
  - 同一周期同一护士最多持有 5 条有效意愿（`withdrawn_at IS NULL`）；第 1–5 条返回 `201`，提交第 6 条返回 `422 PREFERENCE_LIMIT_EXCEEDED`；撤回 1 条后释放额度，允许再提交 1 条；
- **周四截止锁**：
  - 截止时间（默认周期所在周前一周的周四 `24:00:00 Asia/Shanghai`，或周期 `preference_deadline_at`）之前允许护士提交与撤回意愿；
  - 达到或超过截止时间后，护士提交、修改或撤回意愿一律返回 `409 PREFERENCE_DEADLINE_PASSED`（附 `deadline_at`）；管理角色代录不受护士周四锁阻断但保留审计；
- **并发与幂等**：
  - 同一 `Idempotency-Key` 重复提交返回首次 `201` 结果不重复计数；
  - 当已有 4 条有效意愿时，多路并发使用不同 `Idempotency-Key` 同时提交第 5/6 条，最终仅 1 条成功（`201`）、其余全部返回 `422 PREFERENCE_LIMIT_EXCEEDED`，数据库有效意愿总数严格等于 5。

### AC-02：5 类申请与按版本重校验审批
- **5 类申请覆盖**：
  - 新增 `POST /api/v1/wards/{ward_id}/periods/{period_id}/change-requests`、`GET /api/v1/wards/{ward_id}/periods/{period_id}/change-requests`、`GET /api/v1/change-requests`（支持 `ward_id`、`request_type`、`status`、`submitted_from`/`submitted_to`、`decided_from`/`decided_to` 筛选）、`POST .../withdraw`、`POST .../approve`、`POST .../reject`；
  - 完整支持 5 类申请：`roster_change`（班表修改）、`overtime_comp`（加减班时长，`delta_minutes != 0`）、`shift_swap`（换班）、`oncall_swap`（值班调换，`slot ∈ {standby, oncall_tier2, oncall_tier3}`）、`standalone_oncall`（独立值班）；
- **权限与生命周期**：
  - 全部创建与审批入口强制调用 `ensure_planned(period)`（导入历史周期返 `409 PERIOD_IMPORTED`）；创建时要求目标周期已有班表（`roster_version >= 1`，否则 `409 NO_ROSTER`）；
  - 已绑定护士可提交本人相关申请及撤回本人 `pending` 申请，不可越权替他人提交或自行审批（审批返 `403 ROLE_FORBIDDEN`）；护士列表仅可见本人作为申请人或换班对象的记录；
  - 护士长/有写权限管理角色可审批通过或驳回（驳回必填 `note`，空原因返 `422 VALIDATION_FAILED`）；非 `pending` 态重复审批/驳回/撤回返 `409 REQUEST_STATE_CONFLICT`；
- **按版本重校验、PC 发布隔离与防漂移**：
  - 审批通过时服务端校验 `expected_version`（不匹配返 `409 VERSION_CONFLICT`）；
  - 涉及班表变更的 4 类申请（`roster_change`、`shift_swap`、`oncall_swap`、`standalone_oncall`）：
    - 若目标周期已发布（`published_version IS NOT NULL`），强制执行 `require_pc_channel(request)`（移动通道返 `403 PUBLISH_PC_ONLY`）与 `can_publish_ward(ward_id)`（排班专员返 `403 ROLE_FORBIDDEN`），且要求 `period.roster_version == period.published_version`（否则 `409 UNPUBLISHED_CHANGES`）；
    - 若审批期间班表权威版本已变化（`current_version != base_roster_version`），一律返回 `409 ROSTER_VERSION_DRIFT`（附 `base_roster_version` 与 `current_version`），绝不静默覆盖；
    - 审批通过前重跑独立硬规则校验（含 48h 夜班间隔、自然月夜班上限、孕哺禁忌、带教配比、同日时段不重叠及第 1 周依赖检查），违规返回 `422 CHANGE_RULE_VIOLATION` 并列出具体中文原因；`oncall_swap` 与 `standalone_oncall` 须经 `resolve_assignments` / `Principal.can_use_service_scope` 校验权限、禁伪造 `is_external_support=true` 并无损保留其余槽位；
    - 校验通过后生成不可变新 `roster_version`（若周期已发布同步写入 `roster_publication`、推进 `published_version` 并失效受影响的下游第 2 周审批），写入 `applied_roster_version`；
  - `overtime_comp` 不修改班表格子，免除 `ROSTER_VERSION_DRIFT` 与 `PUBLISH_PC_ONLY` 校验，审批通过后记入审核结果；全流程记录 `audit_event`（`change_request.create` / `withdraw` / `approve` / `reject`）。

### AC-03：请假同日防撞查询与禁休期/最小在岗底线拦截
- **规则配置 API**：
  - 新增 `GET/POST /api/v1/wards/{ward_id}/leave-coverage-rules` 与 `PATCH /api/v1/wards/{ward_id}/leave-coverage-rules/{rule_id}`，支持配置病区禁休期（`rule_kind='embargo'`）与最小在岗底线（`rule_kind='min_on_duty'`，`min_total_on_duty`、`min_senior_n3`、`min_mentor_count`）；仅 `head_nurse`/`dept_head_nurse`/`nursing_dept` 在 `write_ward_ids` 内可写，`nurse` 写入返 `403 ROLE_FORBIDDEN`；
- **只读同日防撞查询 API**：
  - `GET /api/v1/wards/{ward_id}/periods/{period_id}/leave-conflicts?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD[&staff_id=...]` 逐日返回：在册可用人数（复用 `domain/config.py` `NON_COVERAGE_LABELS` 排除实习生/进修生，并扣除不在册/长期缺勤窗口；N3+ 按 `labels` 含 `N3`/`N4` 判定）、当日已有请假人数、排班在岗人数、命中的禁休期规则、最小在岗底线与扣除本次候选请假后的预计剩余人数（候选 `staff_id` 当日已有请假时按人去重不重复扣减）及 `would_breach_baseline` 标记；
  - 管理角色可见当日已有请假人员代号与姓名；`nurse` 调用时 `existing_leaves` 返回空数组（仅保留聚合人数与是否触线）；任何角色调用 `leave-conflicts` 与底线拦截报错均**严禁泄露**孕哺状态或原因；
- **服务端底线拦截**：
  - 提交请假（`POST /api/v1/wards/{ward_id}/periods/{period_id}/requests`，`kind='leave'`）时，若任一日期命中活跃禁休期规则，服务端返回 `422 LEAVE_EMBARGO_BLOCKED`（含清晰中文原因、规则名称与 `conflict_dates`）；
  - 若任一日期扣除本次请假后剩余可用总人数、N3+ 人数或合格带教人数跌破活跃底线规则，服务端返回 `422 LEAVE_MIN_ON_DUTY_BREACHED`（含清晰中文原因、`conflict_dates`、`required` 与 `remaining`）。

### AC-04：四态开放班认领（`open -> claimed -> approved -> closed`）
- **四态全生命周期 API**：
  - 新增 `GET/POST /api/v1/wards/{ward_id}/periods/{period_id}/open-shifts`、`POST .../open-shifts/{open_shift_id}/claim`、`POST .../open-shifts/{open_shift_id}/withdraw-claim`、`POST .../open-shifts/{open_shift_id}/approve`、`POST .../open-shifts/{open_shift_id}/close`；
  - 创建与审批入口强制调用 `ensure_planned(period)`（导入周期返 `409 PERIOD_IMPORTED`）；创建重复活跃槽位开放班时唯一索引冲突映射为结构化 `409 OPEN_SHIFT_DUPLICATE`（绝不暴露数据库 500）；
  - 支持 `open -> claimed`（在册已绑定护士认领）、`claimed -> open`（认领人本人撤回或管理员释放）、`claimed -> approved -> closed`（护士长审批通过后落盘并自动关闭，支持 `auto_close=false` 停留在 `approved` 后手动 `close`）及 `open -> closed`（管理员手动关闭）；
- **并发原子唯一不双抢**：
  - 两名及以上护士并发认领同一 `open` 开放班时，服务端通过行锁与状态条件更新保证严格仅 1 人成功（`200`），其余返回 `409 OPEN_SHIFT_ALREADY_CLAIMED`；
- **审批版本重校验、PC 发布隔离与孕哺/硬规则强拦截**：
  - 目标周期原已发布（`published_version IS NOT NULL`）时，审批通过强制执行 `require_pc_channel(request)`（移动通道返 `403 PUBLISH_PC_ONLY`）与 `can_publish_ward(ward_id)`（排班专员返 `403 ROLE_FORBIDDEN`）；
  - 护士长审批通过时复核权威班表版本（版本漂移返 `409 ROSTER_VERSION_DRIFT`），听班槽位（`standby`/`oncall_tier2`/`oncall_tier3`）经 `resolve_assignments` / `Principal.can_use_service_scope` 鉴权并无损保留其余槽位，且重跑完整独立硬规则校验；
  - 若认领人为孕哺期人员认领夜班/二值/高危班，或认领后违反 48h 夜班间隔、自然月夜班上限、同日时段重叠等任意硬规则，服务端严格拦截并返回 `422 OPEN_SHIFT_RULE_VIOLATION`（附具体中文违规明细），开放班状态保持 `claimed` 不落脏版本；
  - 校验通过后生成不可变新 `roster_version`（若周期已发布同步推进 `published_version` 与 `roster_publication`），记录 `audit_event` 并自动关闭开放班。

### AC-05：BCC 逐人私发通知与双层 RLS 隔离
- **触发与逐人独立生成**：
  - 班表发布（`publish`）、5 类申请审批通过/驳回、开放班审批通过及管理员定向私发（`POST /api/v1/wards/{ward_id}/notifications/bcc`）均按目标收件人逐条写入独立 `bcc_notification` 行；
  - 定向私发接口严格校验 `recipient_staff_ids` 均属本病区在册非归档人员（越界或未知人员返 `422 VALIDATION_FAILED`），未绑定活跃账号的人员安全跳过并在响应返回 `sent_count` 与 `skipped_unbound_count`；
  - 班表发布通知中，护士 A 仅收到与本人相关的班次变更/生效摘要，正文与 `payload` 中**绝不包含**护士 B 的姓名、工号、班次、请假/孕哺状态或其他收件人列表；
- **收件箱与已读闭环**：
  - `GET /api/v1/notifications` 返回当前登录用户的私发通知列表与 `unread_count`；`POST /api/v1/notifications/{id}/read` 与 `POST /api/v1/notifications/read-all` 标记已读并幂等；
- **双层 Fail-Closed RLS**：
  - 应用层与 PostgreSQL RLS 双重强制 `tenant_id = app_current_tenant() AND recipient_user_id = app_actor_user_id()`；跨租户、同病区其他护士、乃至同病区护士长尝试直接读取或标记他人通知已读均不可见（API 返回 `404 NOTIFICATION_NOT_FOUND`，直连 PostgreSQL `nsched_app` 查询返回 0 行）。

### AC-06：迁移 `0019`、双层 RLS、降级守卫与 S23 同步
- **迁移 `0019` 完整性**：
  - 新增 `0019_s35_requests_open_shifts_notifications.py`（`down_revision = "0018"`），4 张新表全部具备同租户/同病区复合外键、关键查询与并发唯一索引、`ENABLE ROW LEVEL SECURITY` 与最小权限策略；
  - 严守 S05 AC-09，全切片不在 `routes/rule_sets.py` 与 `domain/proposals.py` 之外调用 `save_rule_set(`；
- **有状态降级守卫（`0019 -> 0018`）**：
  - 当数据库存在任意 S35 数据（`schedule_change_request`、`ward_leave_coverage_rule`、`open_shift`、`bcc_notification` 任一非空，或 `schedule_period.preference_deadline_at IS NOT NULL`）时，`downgrade 0019 -> 0018` 以 `ACCESS EXCLUSIVE` 锁检测并显式 `RAISE EXCEPTION` 拒绝降级，保持版本 `0019` 与全部数据完好；空态下可无损降级回 `0018` 并完整恢复原策略；
- **S23 同步通过**：
  - `upgrade_preflight.py` 更新 `HEAD_REVISION = "0019"` 及 `REVISIONS` 集合；
  - `tools/dev/upgrade_rehearsal.py` 升级验证更新至 `0019` 并新增 `0019 -> 0018` 有状态降级拒绝演练，运行演练脚本全部检查项通过且 `passed: true`。

### AC-07：前端融合交互与门户 H5 脱敏视图（`#/mobile`）
- **请假页右栏同日防撞日历与拦截提示**：
  - `#/requests` 默认「请假与意愿」页签保留既有代录表单与记录表，右侧新增实时联动「同日防撞日历」面板（展示所选日期范围的同日请假占用、剩余在岗人数、禁休期与底线预警，管理角色可打开「禁休期与底线规则」配置抽屉）；命中禁休期或底线拦截时展示服务端清晰中文错误提示；
  - 护士登录 `#/requests` 时展示本人意愿提交卡片（含周四截止倒计时与 `已用 X/5 条` 配额提示，未绑定时引导实名绑定）；
- **5 类申请中心与四态开放班认领中心**：
  - `#/requests` 新增「班表变更申请」与「开放班认领」两个页签，完整支持 5 类申请提交/筛选/撤回/审批/驳回与开放班发布/认领/撤回/审批/关闭；
- **BCC 通知铃铛与收件箱**：
  - 顶栏右侧新增通知铃铛图标与未读角标（`data-testid="notification-bell"`），点击打开私发通知抽屉支持查看与标为已读；
- **门户 H5 移动视图（`#/mobile`）与 PC 发布隔离**：
  - `#/mobile` 提供 `390×844` 专属移动界面（底部导航、0px 水平溢出）：
    - 护士视图：查看本人班次与本病区已发布脱敏班表（仅姓名、日期、班次、排班工时，前端与网络响应均不含能级/夜班费/薪酬字段）、提交/撤回本人意愿、认领开放班、查 BCC 私发通知；
    - 护士长视图：查看/编辑草稿并送审，**隐藏发布按钮**并提示「排班发布仅支持 PC 端操作」；`#/mobile` 下前端自动发送 `X-Client-Channel: h5`，实测移动通道直调发布 API 仍被服务端 `403 PUBLISH_PC_ONLY` 拦截；
- **严格兼容 S25 菜单与工作台基线**：
  - `head_nurse` PC 端 `.app-sider .ant-menu-item` 严格保持 **8 项**不变。

### AC-08：真实 Chrome 桌面 `1440×900` 与移动 `390×844` 端到端验收
- 新增 `web/e2e/s35-requests-mobile-h5.mjs` 并接入 `web/e2e/run.mjs`：
  - 桌面 `1440×900` 验证：配置禁休期/底线规则 → 触发同日防撞日历展示与请假拦截 → 护士实名绑定与本人意愿 5 条上限/周四截止拦截 → 5 类申请提交与按版本重校验审批 → 四态开放班认领（含防双抢与审批自动关闭）→ BCC 通知铃铛查收与隐私脱敏断言 → 断言 `head_nurse` 侧边栏严格 8 项；
  - 移动 `390×844` 验证：访问 `#/mobile`，验证护士脱敏班表（无能级/薪酬字段、0px 水平溢出）、护士长移动改草稿与送审（无发布按钮）以及移动通道直调发布 API 被服务端 `403 PUBLISH_PC_ONLY` 拦截；
- 全程 **0 console error / 0 pageerror / 0 未预期 4xx/5xx**，200 人网格虚拟滚动 `p95 <= 33ms` 零退化，既有 619 项 E2E 全部通过。
