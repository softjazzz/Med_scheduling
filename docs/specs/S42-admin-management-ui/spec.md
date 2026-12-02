# S42 管理与治理界面补齐 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **本地已实现（专项门禁受控提交，未推送、未合入 `main`）**（分支 `agy/s42-admin-management-ui`，基于 `codex/ui-polish-stage1` `29b6165`） |
| PRD 覆盖 | PRD F1（人员）、F2（班种与规则）、§17.1（组织与授权）、§17.2（锁定模板与冬夏基准）、§17.4（多级规则治理）、§17.5（权限与隐私脱敏、BCC 通知）、§17.8（验收） |
| 设计依据 | [项目原则](../../constitution.md) 2.3、2.9、3.1、3.3–3.6、5；[S27 规格](../S27-org-staff-authorization/spec.md)；[S29 规格](../S29-templates-rules-governance/spec.md)；[S32 规格](../S32-dept-joint-solve-smart-drawer/spec.md)；[S35 规格](../S35-requests-open-shifts-mobile-h5/spec.md)；[S40 规格](../S40-ui-polish/spec.md) |
| 前置依赖 | S03、S13、S15、S25、S27、S29、S32、S35、S38、S40、S41 已实现 |
| 工程边界 | **纯前端切片**：严禁修改 `api/`、`engine/`、数据库迁移或既有后端契约；所有业务校验、权限裁决、并发控制、隐私投影以服务端为准 |

---

## 1. 目标与范围

将后端已实现但前端尚无操作入口的 **7 项管理与治理能力** 补齐到 Web 界面，保持 S25 侧边栏项数、S40 视觉 Token / 表面层级与双端零溢出不变，且零破坏既有回归用例：

1. **单个人员维护（新增、编辑、手机号维护、归档）**：在 `#/staff` 保留既有 Excel 批量导入的基础上，补齐单人新建、编辑（含工号、姓名、职称、手机号、带教资质、层级与技能标签、人员池、可去院区、在册起止日期、周期目标工时、长期缺勤区间）与停用归档，并支持切换查看已归档人员。
2. **孕哺状态登记与提前终止**：在 `#/staff` 为具备权限的角色提供单人孕哺记录抽屉，展示当前生效状态与历史记录；仅本病区护士长（`head_nurse`）可登记孕期/哺乳期区间及提前终止（携带 `expected_version` 与终止备注），上级管理者与本人仅只读，排班专员与无关护士严禁侧信道泄露。
3. **排班专员遴选、授权与撤销**：在 `#/staff` 为护理部（`nursing_dept`）提供「排班专员授权」页签，支持按职称、工号、院区、大科、病区筛选同院候选人，为其授予一个或多个组织范围（院区 / 大科 / 病区，读/写模式与跨病区复制许可），并可查看与撤销既有授权（展示撤销后是否自动降级为 `nurse`）。
4. **跨病区支援授权与撤销（直接授权模式）**：在 `#/staff` 为科护士长（`dept_head_nurse`）与护理部（`nursing_dept`）提供「跨区支援授权」页签，按可读大科查看当前有效支援授权，在可写大科内直接授予同大科内「所属病区人员 → 支援病区」的支援权限，并支持一键撤销。
5. **护理部全院班种模板维护与受控同步**：在 `#/shifts` 为非护士角色提供「护理部班种模板」页签；护理部可新建、修改（含是否同步至病区开关与 `expected_version`）、停用全院锁定模板，以及显式同步到全院可写病区或指定多病区，并清晰反馈新建/更新病区数及 `409 SHIFT_CODE_CONFLICT` 冲突指引；其他非护士角色只读查阅。
6. **院区与大科级规则治理**：升级 `#/rules` 的 `.governance-panel`，默认保持当前病区治理视图与 S29 合同 100% 不变；对具备可读院区/大科范围的非护士角色提供「当前病区 / 大科 / 院区」层级切换，查看节点自身覆盖值、继承生效值与来源层级，护理部可编辑院区/大科/病区治理参数、重置字段恢复上级继承（传 `null`）以及维护可下放白名单（三大硬安全开关恒不可下放）。
7. **病区审计日志查看与主动 BCC 私发通知**：
   - **病区审计日志查看**：在 `#/org-reports` 为管理者角色（`nursing_dept`、`dept_head_nurse`、`head_nurse`）新增「病区审计日志」页签，查询当前病区最近审计记录（`limit` 1–200），提供前端按操作类型、操作人、关键字过滤及结构化详情展开查看，严禁向 `scheduler_specialist` 与 `nurse` 暴露。
   - **主动 BCC 私发通知发送**：在全局顶栏 `NotificationBell` 的「我的私发通知」抽屉内，为对当前病区具有写权限的角色（`session.canWrite`）新增「发送私发通知」入口与弹窗，支持勾选本病区在册收件人（或全选在册）、填写标题与正文并逐人私发，明确反馈服务端返回的已发送人数与未绑定跳过人数。

---

## 2. 明确非目标与后端缺口（留待 S43）

本切片严守「零后端改动」红线。以下能力经核查当前后端无对应 HTTP 接口或缺少返回字段，**明确不纳入 S42，留待 S43（含后端切片）处理**：

| 编号 | 非目标 / 后端缺口项 | 实证依据（已核查后端代码） | S42 处置方式 |
|---|---|---|---|
| OOS-01 | 跨病区支援的双向申请与二级审批流 | `routes/joint_solve.py` 仅提供直接授权 `POST /departments/{department_id}/support-wards` 与撤销 `DELETE .../support-wards/{grant_id}`，无申请单与审批状态机 | S42 仅实现直接授权与撤销，并在界面明示二级审批流归属 S43 |
| OOS-02 | `tenant`（全院）级规则治理新建与 `tenant` 级排班专员授权新建 | `routes/me.py`（`GET /me`）与 `domain/org.py`（`GET /org/tree`）均不返回 `tenant_id`，前端无法凭空构造 `scope_id = tenant_id` | S42 规则治理与专员新建授权覆盖 `campus` / `department` / `ward` 三级（ID 均来自 `GET /org/tree`）；既有 `tenant` 级专员授权在列表中如实展示且支持撤销 |
| OOS-03 | 全院跨病区审计日志与服务端分页/检索 | `routes/wards.py` 仅提供病区级 `GET /wards/{ward_id}/audit-events?limit=1..200`，无全院审计接口、无服务端过滤或游标分页 | S42 实现当前病区最近 ≤200 条审计日志查看与前端内存过滤，并明示查询窗口上限 |
| OOS-04 | 跨区支援历史已撤销记录查询 | `GET /departments/{department_id}/support-wards` 固定筛选 `revoked_at IS NULL`，无 `include_revoked` 参数 | S42 展示当前有效支援授权列表 |
| OOS-05 | 护士自助请假、换班对方同意与免审批设置、H5 护士长审批、演示种子包 UI | 属于护士闭环与独立流程切片 | 不在 S42 范围 |

---

## 3. 五角色 RBAC 与隐私隔离矩阵

权限裁决一律以服务端为准；前端按 `/me` 角色与 `scopes` 进行界面显隐与只读呈现，并在收到服务端 `403` 时如实提示、不伪造成功状态。

| 能力模块 | `nursing_dept`（护理部） | `dept_head_nurse`（科护士长） | `head_nurse`（护士长） | `scheduler_specialist`（排班专员） | `nurse`（护士） |
|---|---|---|---|---|---|
| 1. 单人新增 / 编辑 / 归档 | 仅 `ward_id ∈ write_ward_ids` 可写，否则只读 | 仅 `ward_id ∈ write_ward_ids` 可写，否则只读 | 本病区可写（`canWrite`） | 授权可写病区可写（**不展示手机号**） | 仅只读脱敏名册（无工号/编辑/归档） |
| 1a. 人员手机号查看与维护 | 可查看（及可写病区编辑） | 可查看（及可写病区编辑） | 可查看与编辑 | **不可查看他人手机号**；编辑提交不得覆盖/传空手机号 | 仅本人行可见本人手机号；不可编辑 |
| 2. 孕哺限制查看 / 登记 / 终止 | 仅可读（按服务端 `pregnancy_lactation` 投影；**禁止登记与终止**） | 仅可读（按服务端投影；**禁止登记与终止**） | **唯一可登记与提前终止角色**（本病区） | **禁止查看与操作**（无入口；服务端返 `403 PREGNANCY_PRIVACY_FORBIDDEN`） | 仅本人行/个人限制只读；不可查看他人 |
| 3. 排班专员遴选、授权与撤销 | **唯一可用角色**（局部写权受服务端范围校验） | 不可见（服务端 `403 ROLE_FORBIDDEN`） | 不可见（服务端 `403`） | 不可见（服务端 `403`） | 不可见（服务端 `403`） |
| 4. 跨病区支援授权与撤销 | 可读 `read_department_ids`，可写 `write_department_ids` | 可读 `read_department_ids`，可写 `write_department_ids` | 不可见（服务端 `403`） | 不可见（服务端 `403`） | 不可见（服务端 `403`） |
| 5. 护理部班种模板维护与同步 | **唯一可增改停与同步角色**（增改停需全院写权；局部写权仅可同步至授权病区） | 只读查看模板列表 | 只读查看模板列表 | 只读查看模板列表 | 不可见（不渲染页签；服务端 `403`） |
| 6. 院区 / 大科 / 病区规则治理 | 可查可读范围；可写授权内院区/大科/病区及下放白名单 | 可查可读院区/大科/病区；**全部层级均只读**（服务端 `PUT` 返 `403`） | 可查可读范围；**仅本病区已下放项可写**（禁止改白名单与上级） | 可查可读范围；**全部层级均只读** | 仅看本病区脱敏标量视图，只读 |
| 7a. 病区审计日志查看 | 可查看可读病区审计日志 | 可查看可读病区审计日志 | 可查看本病区审计日志 | **不可见**（服务端 `403 ROLE_FORBIDDEN`） | **不可见**（服务端 `403 ROLE_FORBIDDEN`） |
| 7b. 主动 BCC 私发通知发送 | 仅 `canWrite` 病区可发 | 仅 `canWrite` 病区可发 | 本病区可发（`canWrite`） | 授权可写病区可发（`canWrite`） | 不可见（仅收件箱只读与标已读） |

---

## 4. UI 视觉、导航与性能约束（继承 S25 / S40）

1. **导航零膨胀红线**：
   - `App.tsx` **严禁增减侧边栏菜单项或顶栏快捷入口**：`head_nurse` / `scheduler_specialist` / `nurse` 侧边栏严格保持 **8 项**，`nursing_dept` / `dept_head_nurse` 侧边栏严格保持 **10 项**，`nav[aria-label="快捷入口"]` 严格保持原有 **5 个入口**。
   - `RosterGrid.tsx` **零改动**，确保 200 人网格 `p95 ≤ 33ms`、`max ≤ 100ms`、DOM 行 `≤ 40` 不退化；`.grid-scroll`、`.grid-cell`、`.shift-pill` 禁用 `backdrop-filter`。
2. **S40 设计 Token 与表面规范**：
   - 新增与改造界面仅使用 `web/src/tokens.css` 与 `web/src/pages.css` 定义的 L2/L3 表面、圆角（卡片/表格/页签容器 `16px`）、`--line` 描边、单层 `--shadow-1`（嵌套卡片不叠加第二层阴影）、表头 `--surface-inset`（`#f7faff`）、区块间距 `.mb`（`16px`）。
   - 页标题沿用外壳 `.app-title`，不在页面内容区重复 `h1`。
   - 严禁给 AntD `Alert` 覆盖重复 `borderRadiusLG`（见 S40 阶段 4 经验）。
3. **双端零溢出与可达性**：
   - 所有涉及页面及新增页签/抽屉/弹窗在桌面 **`1440×900`** 与窄屏 **`390×844`** 下均满足 `document.documentElement.scrollWidth - window.innerWidth === 0`（宽表格在自身 `.ant-table-content` 容器内横向滚动）。
   - 保留既有 `data-testid`、`aria-label` 与核心中文文案；所有新增表单控件、按钮、页签均具备语义化中文 `aria-label` 与稳定 `data-testid`。
4. **写操作工程约束（Constitution 3.4）**：
   - 全部写请求（含新增的 `DELETE`）自动携带 `Idempotency-Key`。
   - 涉及乐观并发控制的接口（`PATCH /staff/{id}`、`POST /staff/{id}/archive`、`POST .../pregnancy-lactation/{record_id}/terminate`、`PATCH /hospital-shift-templates/{id}`、`POST /hospital-shift-templates/{id}/archive`、`PUT /rule-governance/scopes/{level}/{id}`）必须携带最新 `expected_version`，冲突（`409 VERSION_CONFLICT`）时给出清晰中文提示并引导刷新，不得静默覆盖。
   - 不在客户端本地计算替代服务端规则校验或隐私脱敏；所有错误优先展示服务端 `ApiError.display` 与字段级 `errors`。

---

## 5. 验收标准（Acceptance Criteria）

- **AC-01 单个人员 CRUD、手机号维护与归档（`#/staff`）**：
  - 具有 `canWrite` 的角色可在 `#/staff` 点击「新增人员」通过 `POST /wards/{ward_id}/staff` 创建单名人员（支持留空代号由服务端自动生成，支持填写工号、姓名、职称、11 位手机号、带教资质、层级与技能、人员池、可去院区、在册起止日期、目标工时与长期缺勤区间），创建后立即出现在名册并刷新 `session.refreshMe()`。
  - 点击单行「编辑」可修改上述字段（代号只读不可改）并通过 `PATCH /wards/{ward_id}/staff/{staff_id}` 携带 `expected_version` 保存；非法手机号等服务端 `422` 错误在对应表单字段就地展示；`409 VERSION_CONFLICT` 展示冲突提示不静默覆盖。
  - 点击「停用」经二次确认后调用 `POST /wards/{ward_id}/staff/{staff_id}/archive`（携带 `expected_version`）；若规则引用该人员返回 `409 RULES_WOULD_BREAK`，清晰展示受影响规则提示；开启「显示已停用」开关后通过 `?include_archived=true` 展示已归档人员并标注「已停用」标签且禁用编辑/停用。
  - 既有 Excel 批量导入卡片、预览错误表与确认提交流程 100% 保持原位与原行为不变。
- **AC-02 人员手机号与三层投影隐私隔离**：
  - 管理者角色（`head_nurse`、`dept_head_nurse`、`nursing_dept`）可见手机号列并在编辑弹窗维护手机号。
  - `scheduler_specialist` 不渲染他人手机号列，编辑其他人员时不向 `PATCH` 载荷发送 `phone` 字段（防止误清他人手机号）。
  - `nurse` 仅可见脱敏名册（不展示新增/编辑/停用按钮、不展示 Excel 导入、不展示他人手机号与工号，仅本人行在服务端返回 `phone` 时展示本人手机号）。
- **AC-03 孕哺状态登记与提前终止（`#/staff`）**：
  - 本病区 `head_nurse` 可打开任意在册人员的孕哺限制抽屉，查看历史与当前状态（`active` / `scheduled` / `expired` / `terminated`）及五项生效限制摘要；可提交孕期（`pregnancy`）或哺乳期（`lactation`）登记（`POST .../pregnancy-lactation`），重叠日期命中 `409 PREGNANCY_LACTATION_OVERLAP` 时清晰展示服务端提示；可对未终止记录执行「提前终止」（填写可选备注并携带 `expected_version` 调用 `POST .../terminate`），终止后状态更新为「已终止」。
  - `dept_head_nurse` 与 `nursing_dept` 可在有读权的病区只读查看孕哺抽屉与列表状态标签，界面不展示登记表单与终止按钮。
  - `scheduler_specialist` 不展示孕哺状态列、不展示孕哺入口且不发出任何 `/pregnancy-lactation` 请求；`nurse` 不可查看他人孕哺信息。
- **AC-04 排班专员遴选、授权与撤销（`#/staff`）**：
  - 仅 `nursing_dept` 在 `#/staff` 见到「排班专员授权」页签；非 `nursing_dept` 角色完全不渲染该页签且不发起 `/admin/specialist-*` 请求。
  - 支持按职称、工号、院区、大科、病区筛选候选人（`GET /admin/specialist-candidates`），在授权弹窗中选择候选人并配置一条或多条组织范围（`campus` / `department` / `ward`，`read` / `write`、`allow_cross_ward_copy`）提交 `POST /admin/specialist-grants`（携带 `Idempotency-Key`），成功后展示目标用户最新角色（如 `nurse` 自动升为 `scheduler_specialist`）并刷新授权列表。
  - 支持切换「显示已撤销」查看授权台账（`GET /admin/specialist-grants?include_revoked=...`），支持撤销有效授权（`POST /admin/specialist-grants/{grant_id}/revoke`），撤销后明确提示是否触发自动降级（`demoted` / `role`）。
- **AC-05 跨病区支援授权与撤销（`#/staff`）**：
  - 仅 `dept_head_nurse` 与 `nursing_dept` 在 `#/staff` 见到「跨区支援授权」页签；其他角色不渲染且不请求 `/departments/*/support-wards`。
  - 通过 `GET /org/tree` 加载可读大科列表，切换大科后调用 `GET /departments/{department_id}/support-wards` 展示当前有效跨区支援授权（含人员代号/姓名、所属病区名称、支援病区名称、创建时间）。
  - 对 `department_id ∈ write_department_ids` 的大科，支持「新增跨区支援」：选定所属病区后加载该病区在册人员，选择目标支援病区（排除所属病区自身），调用 `POST /departments/{department_id}/support-wards` 创建授权；支持对有效记录点击「撤销支援」二次确认后调用 `DELETE /departments/{department_id}/support-wards/{grant_id}`（使用 `api.del` 并携带 `Idempotency-Key`）。
  - 页签内明示「当前为大科直接授权；跨区支援双向申请与二级审批流在 S43 提供」。
- **AC-06 护理部全院班种模板维护与受控同步（`#/shifts`）**：
  - 非 `nurse` 角色在 `#/shifts` 通过顶层页签在「病区班种」（默认激活）与「护理部班种模板」间切换；`nurse` 不渲染模板页签且不请求 `/hospital-shift-templates`。
  - `nursing_dept` 可在模板页签切换「显示已停用」、新增模板（`POST /hospital-shift-templates`，支持冬夏时段基准与休假类绩效自动锁定）、修改模板（`PATCH` 携带 `expected_version` 与 `sync_wards` 勾选框，默认勾选同步）、停用模板（`POST .../archive` 携带 `expected_version`）。
  - `nursing_dept` 可点击「同步到病区」弹窗选择「同步到全部可写病区」（`ward_ids: null`）或指定病区多选（来自 `/org/tree`），调用 `POST /hospital-shift-templates/{id}/sync` 后展示 `created_count` / `updated_count` 同步结果；命中 `409 SHIFT_CODE_CONFLICT` 时清晰提示冲突原因与处理指引。
  - `dept_head_nurse`、`head_nurse`、`scheduler_specialist` 在模板页签仅只读查阅，不展示新增/修改/同步/停用按钮。
- **AC-07 院区与大科级规则治理（`#/rules`）**：
  - `#/rules` 的 `.governance-panel` 默认定位「当前病区」，100% 保持 S29 既有交互、文案、`data-gov-key` 与 `PUT /rule-governance/scopes/ward/{ward_id}` 合同。
  - 非 `nurse` 且拥有可读院区或大科范围时，可在治理面板内切换层级（`当前病区` / `大科` / `院区`）并选择具体院区或大科节点，调用 `GET /rule-governance/scopes/{scope_level}/{scope_id}` 展示 4 项硬开关与 5 项核心参数的生效值、继承来源标签、本级是否已覆盖以及 `ward_overridable_keys` 白名单。
  - `nursing_dept` 在拥有写权的院区/大科节点上可修改参数、对已设覆盖项执行「恢复继承」（提交 `null`）、配置可下放白名单（3 项硬安全开关始终禁用下放），通过 `PUT /rule-governance/scopes/{scope_level}/{scope_id}`（携带 `expected_version` 与 `Idempotency-Key`）保存；`dept_head_nurse`、`head_nurse`、`scheduler_specialist` 查看院区/大科节点时严格只读。
- **AC-08 病区审计日志查看（`#/org-reports`）**：
  - 仅管理者角色（`nursing_dept`、`dept_head_nurse`、`head_nurse`）在 `#/org-reports` 见到「病区审计日志」页签；`scheduler_specialist` 与 `nurse` 不渲染该页签且不请求 `/audit-events`。
  - 激活页签后调用 `GET /wards/{ward_id}/audit-events?limit=...`（默认 50，可选 50/100/200），表格展示时间、操作人、动作中文标签（附原动作码）、目标类型与 ID、`trace_id`，支持展开或弹窗查看脱敏后的 `detail` JSON，支持前端按动作/操作人/关键字实时筛选与手动刷新，并明确标注仅展示最近最多 200 条病区审计记录。
- **AC-09 主动 BCC 私发通知发送（`NotificationBell`）**：
  - 对当前病区具有 `session.canWrite` 的角色，打开顶栏「我的私发通知」抽屉后可见「发送私发通知」按钮；`nurse` 及只读角色不展示该按钮。
  - 弹窗加载当前病区未归档在册人员供多选（含「全选在册」与「清空」快捷操作），填写标题（1–120 字）与正文（1–1000 字）并提交 `POST /wards/{ward_id}/notifications/bcc`（携带 `Idempotency-Key`）。
  - 提交成功后按服务端返回明确提示 `sent_count` 与 `skipped_unbound_count`（若有未绑定账号跳过）；目标已绑定护士刷新后在本人收件箱看到该条独立私发通知且不泄露其他收件人信息。
- **AC-10 前端客户端与单元测试覆盖**：
  - `web/src/api/client.ts` 新增 `api.del` 方法，发送 HTTP `DELETE` 并自动附加 `Idempotency-Key` 与 `Authorization` / `X-Client-Channel`。
  - 新增纯逻辑单元测试（Vitest）覆盖：S42A 人员表单校验/载荷构建与专员/支援范围过滤、S42B 治理差异载荷构建（含 `null` 恢复继承与白名单校验）/模板载荷与审计过滤、`api.del` 幂等头；`npm run typecheck`、`npm run test`、`npm run build` 全部通过。
- **AC-11 真实浏览器 E2E 验收与双端零溢出**：
  - 新增独立真实 Chrome E2E 脚本 `web/e2e/s42a-staff-auth.mjs` 与 `web/e2e/s42b-gov-ops.mjs`（下拉选择统一使用 `web/e2e/select-option.mjs` 的 `chooseOption`），覆盖 AC-01..AC-09 正向全流程、跨角色权限隔离断言、0 控制台错误与 0 非预期 4xx/5xx 响应。
  - 所有受影响页面与新增页签在 `1440×900` 与 `390×844` 下横向溢出严格为 `0px`，符合 S40 AC-06 表面层级规则。
- **AC-12 既有功能与门禁零回归**：
  - 既有回归测试（`s29-templates-governance.mjs`、`s40-pages.mjs`、`s40-ui-polish.mjs`、`aurora-workbench.mjs`、`s34-batch-edit-dashboard.mjs`、`s35-requests-mobile-h5.mjs`、`s38-org-reports-hospital-interfaces.mjs` 及 `run.mjs`）原断言零修改、全部通过。
  - `api/`、`engine/`、`RosterGrid.tsx` 与 `App.tsx` 侧边栏项数（8 / 10）零破坏；全部新增与修改文件为纯 LF 换行。
