# S31（2C）周审批、发布、工作台双胶囊交互与 30 人 × 7 天验收 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **规格已修订（待 `s31-auditor` 复审）**：基于分支 `codex/s25-aurora-workbench`、采购开发计划 2C、开工前技术评审决定 #4、融合蓝图 2C 工作台交互及 S08/S10/S22/S25/S26/S27/S29/S30 既有契约编写，已逐项吸收第 1 轮只读审计（#74）全部 3 P1 / 3 P2 / 2 P3 |
| PRD 覆盖 | [PRD V1.3 §17.4、§17.5、§17.8、§17.9](../../prd/2026-10-08-nurse-scheduling-prd.md#17-院方采购场景需求冻结2026-11-23) |
| 设计依据 | [项目原则](../../constitution.md) 2.1–2.6、3.1–3.6、5；[采购开发计划](../../plans/2026-11-23-hospital-procurement-development.md) 决定 #4 与 2C；[融合蓝图](../../plans/2026-11-25-hospital-saas-fusion-blueprint.md) §四.2 与 §六；[S26](../S26-multi-assignment-compatibility/spec.md)、[S27](../S27-org-staff-authorization/spec.md)、[S29](../S29-templates-rules-governance/spec.md)、[S30](../S30-full-date-constraints/spec.md) |
| 前置 | S26（1B 同日多班）、S27（1A 五角色与双层 RLS）、S28（1C 30 人合成基准）、S29（2A 模板与规则治理）、S30（2B 完整日期约束）已完成 |

## 1. 目标与范围边界

在**不破坏既有 S08/S10/S22/S25/S26 发布与工作台回归、不拖慢 200 人虚拟滚动（`p95 <= 33ms`）、严守多租户双层 RLS 隔离与服务端为准原则**的前提下，交付采购阶段二收口切片 `2C 周审批、发布、工作台双胶囊交互与 30 人 × 7 天验收`：

1. **单病区按周审批与发布状态机**：
   - 建立 `draft` → `pending_approval` → `approved` → `published` 四态流转，支持审批驳回回退 `draft` 与送审人撤回送审；
   - 保持对既有 S08/S10/S22/S25 无审批直接发布测试与 S26 `PUBLISH_MULTI_ASSIGNMENT_NOT_READY` 守卫测试的 100% 向后兼容；
   - 打通经 2B 完整约束校验且经 2C 审批通过的同日多班/听班（路线 A）班表发布闭环。
2. **审批期间变更重校验与版本并发守卫**：
   - 送审、撤回、审批、驳回与发布全链路携带 `expected_version` 并在事务内锁行；
   - 审批期间班表被编辑或采纳新版本时，在途/已批审批记录自动原子失效，过期审批或发布请求必返回 `409`，绝不覆盖更新；
   - 规则/配置/请假变化或产生硬违规时，审批与发布必触发服务端独立重校验（含完整 `assignments` 路线 A 校验）并拦截。
3. **发布幂等与防重复生效**：
   - 相同 `Idempotency-Key` 重复发布仅产生一次有效发布并重放响应（`Idempotent-Replayed: true`）；
   - 不同 `Idempotency-Key` 重复发布已发布版本返回明确冲突 `409 ALREADY_PUBLISHED`；
   - 并发发布在周期行锁下严格串行化，绝不产生双条 `roster_publication` 记录。
4. **五角色审批/发布授权、审批记录筛选与审计留痕**：
   - 严格落实 S27 `0013` 既定五角色（`nursing_dept`、`dept_head_nurse`、`head_nurse`、`scheduler_specialist`、`nurse`；注：本系统以 `nursing_dept` 承担全院护理管理/管理员职责，数据库枚举无独立 `admin` 角色）的送审、审批、PC 发布与只读脱敏权限；
   - 提供按状态、病区、周期、审批人、送审人筛选审批记录的公开 API 与工作台抽屉；
   - 新增 `roster_approval` 表配备同租户/同病区复合 FK 与双层 fail-closed RLS，同步升级 S23 预检与隔离恢复演练至迁移 `0016`（含 `0016 -> 0015` 有状态降级拒绝）。
5. **工作台同日多班双胶囊、内联 Popover、150ms 合规绿点与草稿虚线框**：
   - 解除前端 `has_multi_assignments` 只读锁，在 `RosterGrid.tsx` 支持主班 + 听班双胶囊与仅听班斜纹胶囊展示，保留全部既有 S08/S22/S24/S25 选择器与快捷键零回归；
   - 升级格内编辑器为无遮罩内联 Popover（主班快选 + 同日附加备班/二值/三值），通过服务端轻量化增量校验接口在 `150ms` 防抖/响应预算内显示候选班次实时合规绿点/红点与违规原因提示（不阻断草稿编辑且零误写）；
   - 增加草稿虚线框、待审批/已审批/已发布清晰徽标与锁定提示。
6. **30 人 × 7 天真实 Chrome 全流程端到端验收与阶段二全量回归**：
   - 跑通「配置 → 生成求解 → 编辑（含双胶囊与合规绿点）→ 即时校验 → 送审 → 变更失效防覆盖 → 重新送审 → 审批 → PC 发布 → 统计/打印视图」真实浏览器闭环，覆盖 `1440×900` 桌面端与 `390×844` 移动端零水平溢出、0 console error、0 pageerror；
   - 阶段二（2A+2B+2C）全量回归（Engine + API + Web E2E 536+ 检查 + 200 人网格 `p95 <= 33ms` + S23 `0016` 演练）零破坏。

### 明确非目标（Out of Scope）

- **不做 3A 大科多病区联合求解**：不改造多病区联合快照、跨病区调剂变量及大科负荷均衡优化；
- **不做 3B 14 天拆两个 7 天周单元分别审批发布**：本切片仅做单病区单周期（7 天周单元）审批与发布状态机；
- **不做 4A 批量框选、按岗位泳道双视图、修饰键拖拽体系与护理部大科三态总看板**；
- **不做 4B 移动端微信小程序/门户 H5、护士意愿周四截止锁与换班/加减班申请审批流**（本切片仅在后端预留 PC 发布通道守卫 `X-Client-Channel`）。

---

## 2. 产品与架构决定

| 编号 | 决定 | 理由 |
|---|---|---|
| S31-Q1 | **审批门禁采用「显式开关 + 隐式激活 + 多班强制审批」三合一向后兼容策略，并明确发布后换班/修复口径**。`schedule_period` 新增 `approval_required boolean NOT NULL DEFAULT false`（`POST /periods` 可选传入，默认 `false`）：① 当 `approval_required=true` 时，首次发布或发布后的手工解锁改稿（`source="manual"`）未获 `approved` 均禁止发布（`409 APPROVAL_REQUIRED`）；对于**已发布周期的换班（`source="swap"`）与缺岗修复（`source="repair"`）**，因其属于发布后运营微调且已强制执行基线授权与全量硬约束重校验，单班变更豁免重复周审批（多班版本仍须审批）；② 当 `approval_required=false` 但当前 `roster_version` 已主动进入审批流（存在 `pending_approval` 或最新为 `rejected` 记录）时，亦强制要求审批通过后方可发布（`409 APPROVAL_REQUIRED`）；③ 当版本含同日多班/听班（`_row_is_multi`）时，若存在匹配的 `approved` 记录且通过 S30 全量路线 A 校验则**放行发布（200）**，若无 `approved` 记录则维持返回 `422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`；④ 纯单班且 `approval_required=false` 且未送审的历史路径仍允许 `head_nurse`/`dept_head_nurse`/`nursing_dept` 直接发布。 | 既完整交付 AC-01 四态状态机、发布后换班/修复可用性与多班发布闭环，又 100% 零改动兼容 S08/S10/S22/S25 直接发布回归测试与 S26 `test_multi_assignment_publishing_guard.py`。 |
| S31-Q2 | **新增迁移 `0016_s31_weekly_approval_publish.py` 建立独立 `roster_approval` 表并同步 S23 至 `0016`**。`roster_publication` 仅记录已生效发布的不可变快照，无法承载 `pending_approval`/`approved`/`rejected`/`withdrawn`/`invalidated` 状态流转与多维筛选。`roster_approval` 配备同租户/同病区复合 FK、部分唯一索引 `roster_approval_one_active_per_period`（每周期至多 1 条在途/已批记录）、双层 fail-closed RLS（`SELECT` 采用严格角色白名单，同时拒绝 `nurse` 与空角色 `''`；`UPDATE` 对 `worker` 仅放行将活跃记录置为 `invalidated`；无 `DELETE` 权限），`roster_publication` 增加可空 `approval_id` 外键追溯；`0016 -> 0015` 降级在存在任意审批记录、开启 `approval_required` 的周期或关联 `approval_id` 的发布记录时拒绝降级并保留数据。 | 满足 AC-04 安全与数据完整性要求，消除 worker 自动采纳时 RLS 静默失效隐患，且符合 S23 不可静默丢数据原则。 |
| S31-Q3 | **审批期间班表变更在写事务内原子置废原审批，审批与发布统一按「先硬校验、后漂移校验」顺序执行**。凡 `save_manual_version`、`adopt_version` 或 `jobs.py::write_result`（worker 自动采纳新版本）变更 `schedule_period.roster_version` 时，同一事务内将该周期所有 `status IN ('pending_approval', 'approved')` 的 `roster_approval` 原子置为 `invalidated`（`invalidated_reason='roster_version_changed'`）并写 `audit_event`。审批通过与发布时，**先**执行全量 `check_publishable`（含跨层级治理开关与孕哺窗口，有硬违规即返 `422 PUBLISH_BLOCKED`），**再**核对 `rule_set_version`/`config_version`/`requests_version` 与审批快照是否漂移（漂移则返 `409 APPROVAL_STALE_REVALIDATE_REQUIRED`）。 | 避免 `ApiError` 回滚丢失状态与漂移短路掩盖硬违规，严格落实决定 #4 与 AC-02 过期结果不得覆盖现行版本。 |
| S31-Q4 | **五角色权限矩阵严格对齐 S27 `0013`（以 `nursing_dept` 作为全院最高管理/审批角色）并封堵 `nurse` 周期状态侧信道**。`head_nurse`、`scheduler_specialist`（以及上级 `dept_head_nurse`/`nursing_dept`）可在写权病区送审与撤回；仅 `dept_head_nurse`（管辖大科病区）与 `nursing_dept`（全院）可审批通过或驳回；PC 发布仅限 `head_nurse`/`dept_head_nurse`/`nursing_dept`（写权病区），`scheduler_specialist` 无发布权（`403 ROLE_FORBIDDEN`）；`nurse` 对全部审批与发布写/读接口均返 `403`（DB 层 RLS 同步兜底），读取周期列表/详情时不查询 `roster_approval`、`active_approval=None`，且 `workflow_status` 仅按 `published_version is not None` 返回 `"published"` 或 `"draft"`（不因管理层新建未发布草稿而暴露编辑状态）。后端同时对显式携带 `X-Client-Channel: mobile\|miniprogram` 的发布请求返回 `403 PUBLISH_PC_ONLY`。 | 对齐 S27 真实角色枚举与 PRD §17.5，彻底消除护士侧信道，为 4B 移动端隔离提前固化服务端防线。 |
| S31-Q5 | **发布幂等与并发防重复用 `run_write` 幂等框架 + `schedule_period` 行级悲观锁**。`POST .../publish` 沿用 `Idempotency-Key`（同键同体 `200` + `Idempotent-Replayed: true`，同键异体 `422 IDEMPOTENCY_KEY_REUSED`），结合 `lock_config` 与 `SELECT ... FOR UPDATE` 串行化并发请求；异键重复发布已发布版本返回 `409 ALREADY_PUBLISHED`，零双发布记录。 | 复用经 S03/S10 验证的事务幂等机制，零竞态风险。 |
| S31-Q6 | **候选班次 150ms 合规绿点由服务端轻量化增量接口 `POST .../rosters/cell-candidates` 计算（原则 3.1）**。前端打开格内内联 Popover 时发起防抖/带序号丢弃（latest-wins）请求，服务端单次构建 `problem` 后对目标 `(staff, date)` 逐一评估各可选主班及附加听班槽位，返回 `{ shift_code, slot, compliant, hard_violations, reasons }`；前端展示 🟢/🔴 合规点与悬停原因，绝不在浏览器本地推算硬规则，且点击红点班次仍允许写入草稿（由服务端标记违规并阻断送审/发布）。 | 严格遵守「服务端为准」，实测单格评估 <30ms，充裕满足 150ms 交互响应目标。 |
| S31-Q7 | **200 人虚拟滚动零退化策略**。`RosterGrid.tsx` 保持 `ROW_HEIGHT = 41` 与 `VirtualRow` `React.memo` 结构；纯单班单元格不增加任何额外 DOM 节点，仅在存在非主班听班时渲染双胶囊（`.shift-pill.dual-pill`）；草稿虚线框通过顶层 `.roster-surface[data-workflow-status="draft"]` CSS 类统一驱动而非逐格内联样式计算；内联 Popover 仅在点击单格时挂载单个浮层。 | 确保 `web/e2e/grid-200.mjs` 桌面滚动 `p95 <= 33ms`、长任务为 0 且零选择器回归。 |

---

## 3. 可测试验收标准（AC-01 ~ AC-08）

### AC-01：按周审批与发布状态机（含向后兼容）
- **四态流转**：在启用审批门禁的周期（`approval_required=true`）或主动送审的周期中：
  - 初始 `workflow_status = "draft"`，直接调用 `POST .../publish` 返回 `409 APPROVAL_REQUIRED`；
  - `POST .../approvals/submit`（合法无违规版本）→ 返回 `201`，周期 `workflow_status = "pending_approval"`；
  - 待审批状态下 `POST .../approvals/{id}/withdraw` → 返回 `200`，审批状态变为 `withdrawn`，周期回退 `draft`，允许重新送审；
  - 待审批状态下 `POST .../approvals/{id}/reject`（必填驳回意见）→ 返回 `200`，审批状态变为 `rejected`，周期回退 `draft`；
  - 重新送审后 `POST .../approvals/{id}/approve` → 返回 `200`，审批状态变为 `approved`，周期 `workflow_status = "approved"`；
  - 已审批状态下 `POST .../publish` → 返回 `200`，周期 `workflow_status = "published"`，且 `roster_publication.approval_id` 关联该审批单；
  - 对含硬违规（`hard_violations > 0`）的班表送审 → 返回 `422 PUBLISH_BLOCKED`，不创建审批单；
- **多班发布打通与 S26 兼容**：
  - 含同日多班/听班的版本未获 `approved` 直接调用 `POST .../publish` → 仍返回 `422 PUBLISH_MULTI_ASSIGNMENT_NOT_READY`（兼容 S26 测试）；
  - 同一多班版本经 `submit` → `approve`（通过 S30 路线 A 校验）后再调 `POST .../publish` → 返回 `200` 成功发布；
- **既有单班无审批路径与发布后换班/修复兼容**：`approval_required=false` 且无在途/驳回审批记录的纯单班版本，沿用既有 `POST .../publish` 直接发布语义（`200`）；已发布周期（含 `approval_required=true`）的单班换班（`POST .../swaps`）与缺岗修复（`source="repair"`）沿用既有重校验后直接发布语义，不因周审批门禁阻断，S08/S10/S22/S25 既有测试 100% 零破坏。

### AC-02：审批期间变更重校验与版本并发守卫
- **版本并发绑定**：`submit`、`withdraw`、`approve`、`reject`、`publish` 全部强制校验 `expected_version == schedule_period.roster_version`（且审批操作额外校验 `approval.roster_version == expected_version`），不匹配时返回 `409 VERSION_CONFLICT`（附 `current_version`）；
- **审批期间编辑自动失效**：版本 `v1` 送审处于 `pending_approval`（或已处于 `approved`）期间，若有新版本 `v2` 通过手工保存（`POST .../rosters`）或采纳（`POST .../rosters/{v}/adopt`）成为新 head：
  - 原 `v1` 审批单在同一事务内自动转为 `invalidated`（`invalidated_reason = "roster_version_changed"`）并记入 `audit_event`；
  - 周期 `workflow_status` 自动回退 `draft`；
  - 随后对原 `v1` 发起的 `approve`（携带 `expected_version=1`）或 `publish`（携带 `expected_version=1` 或针对未送审的 `v2`）均被拒绝（`409`），**绝不覆盖 `v2`**；必须基于 `v2` 重新校验并送审；
- **规则/配置/请假漂移重校验**：版本 `v1` 送审后若未改班表但病区规则/人员/请假发生变化（`rule_set_version`/`config_version`/`requests_version` 递增），审批通过或发布时服务端必重跑完整校验：若出现硬违规返 `422 PUBLISH_BLOCKED`，若输入已漂移返 `409 APPROVAL_STALE_REVALIDATE_REQUIRED`，拒绝直接审批/发布。

### AC-03：发布幂等与防重复生效
- **同键重放**：携带相同 `Idempotency-Key` 与相同请求体连续两次调用 `POST .../publish`，首次返回 `200`，第二次返回 `200` 且带响应头 `Idempotent-Replayed: true`，数据库中该周期仅存在 **1** 条 `roster_publication` 记录与 **1** 条 `roster.publish` 审计记录；
- **同键异体拒绝**：相同 `Idempotency-Key` 携带不同请求体返回 `422 IDEMPOTENCY_KEY_REUSED`；
- **异键重复发布冲突**：更换新 `Idempotency-Key` 再次发布已发布的同一版本，返回 `409 ALREADY_PUBLISHED`，不新增发布记录；
- **并发发布串行化**：两个并发请求使用不同 `Idempotency-Key` 同时发布同一待发布版本，经行锁串行化后恰好 1 个成功（`200`）、1 个返回 `409 ALREADY_PUBLISHED`，数据库中 `roster_publication` 仅 1 条。

### AC-04：五角色审批/发布授权、审批记录筛选、RLS 与 S23 演练同步
- **五角色矩阵验证（真实隔离 PG API 测试）**：
  - `head_nurse`、`scheduler_specialist` 可在授权病区 `submit` / `withdraw`；两者调用 `approve` / `reject` 返回 `403 ROLE_FORBIDDEN`；
  - `dept_head_nurse` 仅可审批/驳回/发布管辖大科下属病区，访问异大科病区返回 `403 WARD_FORBIDDEN`；
  - `nursing_dept` 可在全院任意同租户病区送审、审批、驳回、发布与查询；
  - `scheduler_specialist` 调用 `POST .../publish` 返回 `403 ROLE_FORBIDDEN`；
  - `nurse` 调用任意审批提交/撤回/审批/驳回/记录查询与发布接口均返回 `403`，且仅可查看已发布班表脱敏视图；
  - 携带 `X-Client-Channel: mobile` 或 `miniprogram` 调用 `POST .../publish` 返回 `403 PUBLISH_PC_ONLY`；
  - 跨租户访问/伪造跨租户 ID 返回 `403` / `404`（RLS 零泄漏）；
- **审批记录筛选**：`GET /api/v1/approvals` 支持按 `status`、`ward_id`、`period_id`、`decided_by`、`submitted_by` 组合筛选，返回脱敏后的审批人/送审人显示名、版本号、时间戳与意见，仅返回调用方 `read_ward_ids` 范围内的记录；
- **全量审计与 DB 约束**：每次 `submit`、`withdraw`、`approve`、`reject`、`invalidate`、`publish` 均写入 `audit_event`；`roster_approval` 具备同租户复合 FK 与双层 fail-closed RLS（通过直连 `nsched_app` RLS 隔离测试）；
- **S23 升级/降级同步**：`upgrade_preflight.py` 更新至 `HEAD_REVISION = "0016"`，隔离合成演练 `upgrade_rehearsal.py` 通过且包含 `0016 -> 0015` 有状态降级拒绝检查。

### AC-05：工作台同日多班双胶囊与内联 Popover
- **双胶囊渲染**：`RosterGrid.tsx` 对含主班 + 听班（`standby` / `oncall_tier2` / `oncall_tier3`）的单元格渲染双胶囊 `.shift-pill.dual-pill`（展示主班代码与听班代码），对仅听班单元格渲染 `.shift-pill.oncall-only-pill`；
- **内联 Popover 编辑**：点击可编辑单元格弹出无遮罩/轻量化内联 Popover（保留 `role="dialog"`、`aria-label="选择班次"`、`.cell-editor`、`.shift-option` 选择器）：
  - 主班区单点即切换主班并关闭（`.shift-option` 文本前缀严格保持 `{s.code} {s.display_name}`，兼容既有 `web/e2e/run.mjs` 与 `aurora-workbench.mjs` 的 `^${code} ` 匹配）；
  - 附加听班区使用独立按钮类名（`.oncall-option`，不混入 `.shift-option`），支持为主班添加/切换/清除同日 `standby` / `oncall_tier2` / `oncall_tier3` 听班，即时校验（`POST .../rosters/validate`）与保存均自动以完整 `assignments` 载荷提交后端，刷新回读完整保留；
  - 保留 `Escape` 关闭、锁定模式、查看依据模式、撤销/重做（Undo/Redo）零回归。

### AC-06：候选人 150ms 合规绿点与草稿虚线框视觉区分
- **150ms 合规绿点/红点**：打开格内 Popover 时调用 `POST .../rosters/cell-candidates`（客户端防抖 + 最新序号生效，30 人 × 7 天单次服务端评估耗时 `<= 150ms`），每个候选班次在 `{s.code} {s.display_name}` **之后**展示无文本纯 CSS 合规圆点（`<span className="compliance-dot ok|violated" aria-hidden="true" />`，悬停显示违规原因），绝不在班次代码前插入 Emoji 或额外字符；
- **不阻断编辑且零误写**：点击红点班次仍可写入本地草稿并即时在网格高亮违规标记（不向后端静默写入，需显式点击「保存」）；
- **草稿虚线框与四态视觉区分**：
  - `draft` 状态下工作台网格具备 `.roster-surface[data-workflow-status="draft"]` 草稿虚线框视觉区分；
  - 状态栏清晰区分 `草稿`、`待审批`、`已审批`、`已发布` 徽标与锁定提示（已发布态提示需通过缺岗修复/换班/解锁理由变更，待审批态提示编辑将使当前审批失效）。

### AC-07：30 人 × 7 天真实 Chrome 全流程端到端验收
- 新增 `web/e2e/s31-weekly-approval.mjs` 并在真实无头 Chrome 中跑通完整 30 人 × 7 天流程：
  1. 配置确认（30 名合成护士、含备班班种 `SB`、开启审批门禁的 7 天周期）；
  2. 生成求解（经真实 worker 完成并采纳）；
  3. 格内编辑（验证内联 Popover 🟢/🔴 合规点、附加听班渲染双胶囊、验证草稿虚线框与即时校验）；
  4. 保存并送审（状态变为 `待审批`）；
  5. 审批期间修改草稿验证原审批自动失效（防覆盖）→ 重新送审 → `dept_head_nurse` 审批通过（状态变为 `已审批`）；
  6. PC 发布（状态变为 `已发布`）+ 审批记录筛选面板验证（按状态/周期/审批人筛选命中）；
  7. 统计页签与打印视图（`#/print/...`）验证无草案水印且班表数据与服务端一致；
- 同时在桌面 `1440×900` 与移动 `390×844` 视口验证：`document.documentElement.scrollWidth <= window.innerWidth`（零水平溢出）、`0 console.error`、`0 pageerror`、`0 unexpected 4xx/5xx`。

### AC-08：阶段二（2A+2B+2C）全量回归零破坏
- 既有 `web/e2e/run.mjs` 全量 536+ 浏览器检查（含 `grid-200.mjs` 200 人桌面滚动 `p95 <= 33ms`、`absence-workbench.mjs`、`s24-usability.mjs`、`aurora-workbench.mjs`、`print-export.mjs`）100% 通过；
- 既有 `engine` 全量 pytest、`api` 全量 pytest（含 S26 `test_multi_assignment_publishing_guard.py`、S27 RLS/五角色、S28 基准、S29 模板治理、S30 完整日期约束）与 S23 `upgrade_rehearsal.py` 100% 通过。
