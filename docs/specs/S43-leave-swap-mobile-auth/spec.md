# S43 护士自助请假、换班闭环、H5 移动审批、工作台快调导出、正式账号密码登录与跨区支援二级审批 — 规格

| 项目 | 内容 |
|---|---|
| 状态 | **本地已实现（专项门禁受控提交，未推送、未合入 `main`）**（分支 `agy/s43-leave-swap-mobile-auth`，基于 `4b20818`） |
| PRD 覆盖 | PRD F6（请假申请与审批）、F7（换班闭环与免审批设置）、F10（图片导出）、§9（移动 H5 审批与 PC 发布隔离）、§17.1（跨区支援二级审批）、§17.2（工作台直接对调）、§17.4（上层规则只能加严）、§17.5（权限与隐私脱敏） |
| 设计依据 | [项目原则](../../constitution.md) 2.2–2.5、3.1–3.6、4.1–4.3、5；[S35 规格](../S35-requests-open-shifts-mobile-h5/spec.md)；[S40 规格](../S40-ui-polish/spec.md)；[S42 规格](../S42-admin-management-ui/spec.md)；[交接报告](../../stage-reports/2026-12-02-agy-handoff.md) |
| 前置依赖 | S08、S10、S13、S23、S25–S42 已完成；数据库头版本为 `0032`（`0032_codex_audit_r8_final_closure.py`） |
| 工程边界 | 严格禁止修改 `0001`–`0032` 历史迁移；严格零新增 Python / npm 第三方依赖；100% 向后兼容既有 905 项 API 测试与 1,030 项 Chrome E2E 检查；保持 `head_nurse` PC 侧边栏严格 8 项、`RosterGrid.tsx` 零改动与 200 人滚动 `p95 <= 33ms` |

---

## 1. 目标与范围（6 大核心交付物）

在**不破坏任何既有接口契约、迁移历史、隐私隔离与回归用例**的前提下，一次性补齐阶段二全部 6 项业务闭环：

1. **能力 1 — 护士自助请假与审批闭环（F6，P0）**：
   - 已实名绑定的 `nurse` 可提交本人请假申请（进入 `pending_approval` 态，支持选填合规证明附件：仅白名单 `image/png`、`image/jpeg`、`application/pdf`，单文件 ≤ 2 MiB，服务端魔数校验并同库 RLS 隔离，**审批通过前绝不写入 `period_request`**）；
   - 护士可撤回本人 `pending_approval` 请假申请；
   - `head_nurse` / `dept_head_nurse` / `nursing_dept` 可审批通过（同一事务执行既有禁休期/最小在岗底线校验 `enforce_leave_coverage_rules` → 写入 `period_request(kind='leave')` → 递增 `requests_version` → 发送 BCC 私发通知给申请人）或驳回（必填驳回原因 + BCC 通知）；
   - **100% 保留既有契约**：管理员直接调用 `POST /wards/{ward_id}/periods/{period_id}/requests`（`kind='leave'`）及护士提交意愿（`kind='wish'`，含周四锁与 5 条上限；护士直接向该旧接口传 `kind='leave'` 仍返回 `403 FORBIDDEN`）行为完全不变。

2. **能力 2 — 完整换班闭环（F7，P0）**：
   - 开放合规换班同事查询接口 `GET /wards/{ward_id}/periods/{period_id}/swap-candidates` 给已绑定 `nurse`（仅查询**已发布**班表、仅查本人、严格脱敏且自动排除涉及跨区外派/入援的槽位；管理角色既有契约 100% 保留并增量返回 `staff_id`/`staff_name`）；
   - 在 `schedule_change_request` 上增加**对方同意（Peer Consent）**阶段：`pending_peer` → 对方 `peer-accept` → `pending`（待护士长审批），或当病区开启 `swap_auto_approve_enabled=true` **且**硬规则 0 违规 **且**无跨区外派/入援变更 **且**班表版本无漂移时自动生效（`approved`，`auto_approved=true`）；对方 `peer-decline` → `peer_declined`；申请人可在 `pending_peer` 或 `pending` 态撤回；
   - 新增病区级开关 `ward.swap_auto_approve_enabled`（默认 `false`）及配置接口 `PATCH /wards/{ward_id}/swap-settings`（含乐观并发与审计）；
   - **100% 向后兼容**：`POST .../change-requests` 新增可选字段 `require_peer_consent: bool = False`。既有测试/管理员未传该字段时行为与 S35 完全一致（直接进入 `pending` 态）；前端护士 PC 换班与 H5 `#/mobile` 换班入口统一传 `require_peer_consent: true`；
   - 前端 `ChangeRequestsTab.tsx` 接入合规换班同事选择器、对方同意/拒绝操作与病区免审批开关；`#/mobile` 新增护士自助发起换班与对方同意/拒绝卡片。

3. **能力 3 — 移动 H5 管理者审批闭环（§9）**：
   - 在 `#/mobile` 为具备权限的管理角色（`head_nurse` / `dept_head_nurse` / `nursing_dept`）新增「待办审批」面板：
     - **请假审批**：审批通过/驳回待审护士请假申请（H5 通道允许，不触碰已发布班表）；
     - **变更/换班审批**：审批通过/驳回草稿期变更与 `overtime_comp` 申请，以及驳回任意周期变更申请；若目标周期**已发布**且为改班表类申请，服务端继续严格返回 `403 PUBLISH_PC_ONLY`，H5 明确提示「已发布班表的变更生效请在 PC 端批准」但保留 H5 驳回能力；
     - **周班表送审审批**：`dept_head_nurse` / `nursing_dept` 可在 H5 对 `pending_approval` 的周班表执行审批通过/驳回（`POST .../approvals/{id}/approve|reject`；`head_nurse` 不可自审，保持 `403 ROLE_FORBIDDEN`）；
   - **硬红线不变**：最终发布（`POST .../publish`）在 H5 / 移动端通道必须始终隐藏按钮，且服务端严格返回 `403 PUBLISH_PC_ONLY`。

4. **能力 4 — 工作台直接快捷对调（§17.2）与班表 PNG 图片导出（F10）**：
   - **快捷对调**：在工作台视图条（`.workbench-view-bar`）为可写角色提供「快捷对调」入口，打开对调弹窗选择两格（支持同日或跨日，默认带入当前选中格，并支持同日一键查看服务端合规同事），阻止锁定格、跨区外派/入援格及同格对调；确认后以单次可撤销（`Undo`/`Redo`）草稿操作写入 `draft` 并立即触发服务端 `/rosters/validate` 实时校验，保存时继续走既有 `expected_version`、已发布解锁理由与跨区一致性守卫；
   - **PNG 图片导出**：在工作台 `.period-toolbar` 的「输出」分组新增「导出图片」按钮，使用纯客户端 HTML5 `<canvas>` 2x 高清渲染导出 PNG（零新增 npm 依赖），包含病区/周期/版本头、周末与节假日着色、班次色块与二级听班标记；**未发布或存在硬违规的草案强制绘制全表斜向「草案」水印**，已发布且零违规版本无草案水印（与 Excel / 打印视图完全一致，遵循宪法 §2.5）。

5. **能力 5 — 正式账号密码登录（与令牌登录 100% 兼容）**：
   - 迁移 `0033` 在 `app_user` 增加 `username`（全局不区分大小写唯一索引）、`password_hash`、`password_updated_at`、`failed_login_count`、`locked_until`；
   - 使用 Python 标准库 `hashlib.scrypt` + 随机 16 字节盐 + `hmac.compare_digest` 哈希校验（零新增依赖）；连续失败 5 次自动锁定 15 分钟返回 `429 ACCOUNT_LOCKED`；错误统一返回 `401 INVALID_CREDENTIALS` 防枚举；
   - **严守预认证身份表最小权限红线**（`test_s39_deployment_readiness_audit.py`）：绝不向 `nsched_app` 授予 `app_user` / `api_token` 任何表级写权限；全部登录签发、失败计数、自助改密与管理员设密均通过受控 `SECURITY DEFINER` 函数完成；
   - 新增 `POST /api/v1/auth/login`、`POST /api/v1/auth/logout`、`POST /api/v1/auth/change-password`、`GET /api/v1/admin/users`、`POST /api/v1/admin/users/{user_id}/credentials`；
   - `Login.tsx` 默认呈现正式「账号密码」登录，提供一键切换至「访问令牌」模式，同时通过可见的令牌快捷输入框 + 唯一「登录」提交按钮设计，**100% 零改动兼容全部 7 个既有令牌登录 E2E 脚本**。

6. **能力 6 — 跨病区支援二级申请审批流（§17.1/§17.4）与「上层规则只能加严」闭环**：
   - 新增 `support_ward_request` 表与完整二级审批接口（`pending -> approved / rejected / withdrawn`）：
     - 病区护士长、科护士长、护理部均可发起跨区支援申请（系统根据 `home_ward.department_id` 与 `support_ward.department_id` 自动判定审批层级）；
     - **同大科申请**（`approval_level='department'`）：可由 `dept_head_nurse` 或 `nursing_dept` 审批；
     - **跨大科申请**（`approval_level='nursing_dept'`）：**仅允许 `nursing_dept` 审批**（`dept_head_nurse` 尝试审批返 `403 NURSING_DEPT_APPROVAL_REQUIRED`）；
     - 审批通过时原子写入 `staff_support_ward`、递增双病区 `config_version`、写入审计日志并发送 BCC 通知；
     - 100% 保留既有直接授权接口 `GET/POST/DELETE /departments/{department_id}/support-wards` 与 S42A 界面契约；
   - **「上层规则只能加严」审计与闭环**：
     - 现状实证审计结论（已核查 `domain/rule_governance.py`、`routes/rule_sets.py`、`test_s29_templates_and_governance.py`、`test_rule_privacy_storage.py`）：
       1. `rule_governance_switch` 既有实现仅通过 `NEVER_DELEGATABLE_KEYS` 锁定 3 个硬安全开关，未阻断下级节点把已下放数值/布尔参数改松（且既有 S29 测试明确验证默认状态下下级可设 `night_interval_hours=24 < 36`）；
       2. `rule_set_version` 既有实现带有 `meta.source_level ∈ {national, hospital, ward, personal}`，但未阻断 `head_nurse` 删除/修改 `national`/`hospital` 规则（且既有 `test_rule_privacy_storage.py` 直接替换默认模板中的 `national` 规则）。
     - S43 闭环方案（100% 兼容既有测试）：
       1. 在 `rule_governance_switch` 增加不可下放的 `enforce_strict_monotonic` 开关（默认 `false`，仅 `nursing_dept` 可在上层开启）；
       2. 当任一祖先层启用 `enforce_strict_monotonic=true` 时：① 下层节点修改治理参数严禁比父级生效值更宽松（`night_interval_hours >= parent`、`monthly_night_max <= parent`、`daily_work_minutes_max <= parent`、`consecutive_night_max <= parent`、`mentor_capacity <= parent`、`department_load_balance_enabled` 禁止 `true -> false`），违者返 `422 GOVERNANCE_CANNOT_LOOSEN`（传 `null` 恢复继承恒允许）；② 非 `nursing_dept` 角色保存病区规则集时严禁删除、降级优先级或篡改既有 `source_level IN ('national', 'hospital')` 规则，违者返 `403 UPPER_RULE_LOCKED`；
       3. 前端 `RuleGovernancePanel.tsx` 与 `Rules.tsx` 展示「上层规则只能加严」开关、参数收紧边界提示及上层规则锁定徽章。

### 明确非目标（Out of Scope）

- 不做外部微信/短信真实推送网关、微信小程序发版或院内 SSO/LDAP 实网联调（仍保留站内 BCC 通知与标准账号密码登录）；
- 不做 AI 规则访谈（S06）或工作台 AI 推演（S09）；
- 不修改 `engine/` 求解器代码与 `RosterGrid.tsx` 虚拟滚动核心；
- 不新增任何 Python (`pyproject.toml`) 或 npm (`package.json`) 依赖。

---

## 2. 五角色 RBAC 与隐私安全矩阵

权限与隐私裁决一律以服务端 + PostgreSQL 双层 fail-closed RLS 为准。

| 能力 | `nursing_dept` | `dept_head_nurse` | `head_nurse` | `scheduler_specialist` | `nurse` |
|---|---|---|---|---|---|
| 1. 护士请假申请与附件 | 查看/审批/驳回可读可写病区请假与附件 | 查看/审批/驳回可读可写病区请假与附件 | 查看/审批/驳回本病区请假与附件 | 仅可查看授权病区请假列表（**不可审批、不可下载敏感附件**） | 已绑定可提交/撤回**本人**请假、下载**本人**附件；绝不可见他人请假或附件 |
| 2. 合规换班同事查询 | 可查任意可写/可读病区 | 可查任意可写/可读病区 | 可查本病区 | 可查授权病区 | 已绑定可查**本人已发布班表**的脱敏合规同事列表；禁止查他人或未发布草案 |
| 2a. 换班对方同意/拒绝 | 不可代他人点对方同意 | 不可代他人点对方同意 | 不可代他人点对方同意 | 不可代他人点对方同意 | 仅 `target_staff_id == 本人` 可对 `pending_peer` 申请执行同意/拒绝 |
| 2b. 病区免审批开关 | 可写病区可修改 | 可写病区可修改 | 本病区可修改 | 不可修改（`403 ROLE_FORBIDDEN`） | 不可修改（`403 ROLE_FORBIDDEN`） |
| 3. H5 移动审批 | 请假/草稿变更/周班表审批均可用；**发布严禁 `403 PUBLISH_PC_ONLY`** | 请假/草稿变更/周班表审批均可用；**发布严禁 `403 PUBLISH_PC_ONLY`** | 请假/草稿变更审批可用；周班表仅送审不可自审；**发布严禁** | 仅可移动调草稿/送审；不可审批请假或周班表；**发布严禁** | 仅本人请假/换班/意愿/开放班/通知；无管理审批入口 |
| 4. 工作台快捷对调与 PNG 导出 | 可写病区可对调；可读病区可导出 PNG | 可写病区可对调；可读病区可导出 PNG | 本病区可对调与导出 PNG | 授权可写病区可对调；可读病区可导出 PNG | 仅只读查看已发布班表并导出已发布 PNG（无对调入口） |
| 5. 账号密码管理 | 自助改密；可给权限范围内账号设用户名/密码 | 自助改密；可给可写病区 `head_nurse`/`specialist`/`nurse` 设密 | 自助改密；仅可给本病区 `nurse` 设密 | 仅自助改密（不可管他人账号） | 仅自助改密（不可管他人账号） |
| 6. 跨区支援二级申请审批 | 可发起；可审同大科与**跨大科（唯一终审角色）** | 可发起；可审**同大科**；跨大科审批返 `403 NURSING_DEPT_APPROVAL_REQUIRED` | 可发起本病区相关申请/撤回本人申请；不可审批（`403`） | 不可见/不可操作（`403 ROLE_FORBIDDEN`） | 不可见/不可操作（`403 ROLE_FORBIDDEN`） |
| 6a. 上层规则只能加严开关 | 唯一可开启/关闭该开关及修改 `national`/`hospital` 规则角色 | 只读查看 | 仅查看；开启后严禁放宽治理参数或删改上层规则 | 只读查看；开启后严禁删改上层规则 | 仅看脱敏标量视图 |

### 安全与隐私硬规则

1. **请假附件安全**：仅允许 `image/png`、`image/jpeg`、`application/pdf`，大小 `1..2097152` 字节（2 MiB）；服务端同时校验 MIME 与文件头魔数（PNG `\x89PNG\r\n\x1a\n`、JPEG `\xff\xd8\xff`、PDF `%PDF-`），文件名清洗为安全 basename（去除路径分隔符与控制字符），下载响应强制 `Content-Disposition: attachment` + `X-Content-Type-Options: nosniff`；附件字节存储于受双层 RLS 保护的 `leave_request` 表中，绝不落本地任意路径，绝不发送给 AI 模型或求解引擎。
2. **密码存储与防暴力破解**：密码仅存 `scrypt` 派生哈希，永不明文落库、永不写入日志/审计/API 响应；连续 5 次密码错误锁定 15 分钟（`429 ACCOUNT_LOCKED`）；不存在账号、停用账号、未设密账号与密码错误统一返回 `401 INVALID_CREDENTIALS`。
3. **预认证表隔离**：`nsched_app` 对 `tenant`、`app_user`、`user_ward`、`api_token` 保持 0 项表级写权限；全部密码与登录写入仅经 `SECURITY DEFINER` 函数（`SET search_path = pg_catalog, public`）执行。

---

## 3. 可测试验收标准（AC-01 ~ AC-12）

### AC-01：护士自助请假申请、安全附件与审批落盘（Cap 1）
- 已绑定 `nurse` 调用 `POST /api/v1/wards/{ward_id}/periods/{period_id}/leave-requests`（支持 `multipart/form-data` 或 JSON）成功创建 `status='pending_approval'` 请假申请（`201`）；未绑定护士返 `403 STAFF_BINDING_REQUIRED`；指定他人 `staff_id` 返 `403 FORBIDDEN`；日期越界或导入历史周期返 `422`/`409 PERIOD_IMPORTED`。
- 提交此时**绝不写入 `period_request`**，不影响排班求解输入。
- 附件校验：合法 PNG/JPEG/PDF（≤ 2 MiB）可上传并在列表返回脱敏元信息，本人及病区管理者可通过 `GET .../leave-requests/{id}/attachment` 下载（带 `nosniff` 与安全 `Content-Disposition`）；非法扩展名/魔数伪造返 `422 INVALID_ATTACHMENT_TYPE`，超过 2 MiB 返 `413 ATTACHMENT_TOO_LARGE`；无关护士、跨病区、跨租户及 `scheduler_specialist` 访问附件返 `403`/`404`。
- 护士可撤回本人 `pending_approval` 请假申请（`POST .../withdraw`，带 `expected_version`）；非 `pending_approval` 态撤回返 `409 REQUEST_STATE_CONFLICT`。
- `head_nurse`/`dept_head_nurse`/`nursing_dept` 审批通过（`POST .../approve`，带 `expected_version`）：先执行 `enforce_leave_coverage_rules`（命中禁休期返 `422 LEAVE_EMBARGO_BLOCKED`，跌破底线返 `422 LEAVE_MIN_ON_DUTY_BREACHED`，保持 `pending_approval` 不落脏数据）；校验通过后在同一事务内写入 `period_request(kind='leave')`、递增 `schedule_period.requests_version`、关联 `period_request_id`、写 `audit_event` 并向申请人发送 `leave_request_approved` BCC 通知。
- 管理者驳回（`POST .../reject`，必填非空 `note`）更新为 `rejected` 并发送 `leave_request_rejected` BCC 通知；`nurse` 与 `scheduler_specialist` 调用审批/驳回返 `403 ROLE_FORBIDDEN`。
- 既有 `POST /wards/{ward_id}/periods/{period_id}/requests`（管理员直录请假、护士仅意愿）行为 100% 不变。

### AC-02：合规换班同事查询、对方同意/拒绝与免审批自动生效（Cap 2）
- 已绑定 `nurse` 调用 `GET /api/v1/wards/{ward_id}/periods/{period_id}/swap-candidates?date=YYYY-MM-DD` 返回本病区已发布班表中与本人互换无硬违规的同事列表（含 `staff`、`staff_id`、`staff_name`、`their_shift`、`my_shift`，严格不含能级/工号/手机/孕哺信息，且排除跨区外派/入援槽位）；未发布周期返 `409 PERIOD_NOT_PUBLISHED`；传他人代号返 `403 FORBIDDEN`。管理角色原有查询行为 100% 兼容。
- 病区开关：`PATCH /api/v1/wards/{ward_id}/swap-settings`（`swap_auto_approve_enabled` + `expected_version`）由 `head_nurse`/`dept_head_nurse`/`nursing_dept` 维护，默认 `false`，`GET /wards/{ward_id}` 与 `GET /me` 返回 `swap_auto_approve_enabled`。
- 同事确认流：
  - 创建 `shift_swap` 时携带 `require_peer_consent=true` → 初始状态为 `pending_peer`，并向 `target_staff_id` 发送 `swap_peer_requested` BCC 通知；未传该字段（默认 `false`）时保持 S35 既有行为直接进入 `pending`。
  - 对方护士调用 `POST .../change-requests/{id}/peer-decline` → 状态变为 `peer_declined`，向申请人发送 `swap_peer_declined` BCC 通知；非目标同事调用返 `403 FORBIDDEN`。
  - 对方护士调用 `POST .../change-requests/{id}/peer-accept`：
    - 当 `ward.swap_auto_approve_enabled == false`：状态转为 `pending`，向申请人发送 `swap_peer_accepted` BCC 通知，待护士长审批；
    - 当 `ward.swap_auto_approve_enabled == true` 且硬规则 0 违规且无跨区外派/入援变更且基准版本未漂移：自动落盘不可变新 `roster_version`（若周期已发布同步推进 `roster_publication` 与 `published_version`），状态直接变为 `approved`（`auto_approved=true`），向双方发送 `swap_auto_approved` BCC 通知；
    - 当 `ward.swap_auto_approve_enabled == true` 但存在硬规则违规、跨区变更或版本漂移：绝不绕过硬规则，自动降级停留在 `pending` 态（`auto_approved=false`，返回清晰中文 `auto_approve_fallback_reason`）交护士长人工处理。
- 申请人可在 `pending_peer` 或 `pending` 态撤回；管理角色在 `pending_peer` 态尝试审批返 `409 PEER_CONSENT_REQUIRED`。

### AC-03：移动 H5 管理者审批闭环与 PC 发布硬隔离（Cap 3）
- 管理者（`head_nurse`/`dept_head_nurse`/`nursing_dept`）在 `#/mobile`（`390×844`，请求自动带 `X-Client-Channel: h5`）看到「待办审批」入口：
  - 可直接审批通过或驳回待审护士请假申请；
  - 可审批通过/驳回草稿期变更申请与 `overtime_comp`，以及驳回已发布周期变更申请；已发布周期的班表变更批准动作明确标注需在 PC 端执行（直调仍被服务端 `403 PUBLISH_PC_ONLY` 拦截）；
  - `dept_head_nurse` / `nursing_dept` 可在 `#/mobile` 审批通过或驳回待审周班表（`POST .../approvals/{id}/approve|reject`）；`head_nurse` 不展示周班表批准按钮且直调返 `403 ROLE_FORBIDDEN`。
- `#/mobile` 全程不渲染班表最终发布按钮，且携带 `X-Client-Channel: h5` 调用 `POST .../publish` 仍严格返回 `403 PUBLISH_PC_ONLY`。
- H5 全部新增控件满足 S40 AC-07 规范：触控目标 ≥ 44px、文本 ≥ 12px、卡片 16px 白底描边、`390×844` 零横向溢出。

### AC-04：工作台直接快捷对调（Cap 4A）
- 工作台可写状态下在 `.workbench-view-bar` 提供「快捷对调」按钮（`data-testid="workbench-quick-swap-btn"`），打开对调弹窗选择格 A（人员 + 日期，默认带入当前选中格）与格 B（人员 + 日期），展示对调前后班次预览并支持同日一键查询合规换班同事。
- 阻止相同格子、锁定格或外派/入援格对调并给出清晰中文提示。
- 确认对调后原子更新本地 `draft`（支持一键撤销/重做），自动触发服务端 `POST .../rosters/validate` 展示真实违规状态；点击「保存」走既有服务端保存与发布解锁守卫，绝不绕过任何硬规则。
- `.period-toolbar` 仍严格保持 S40 AC-03 的 4 个命名命令分组，1440px 单行不折行；`RosterGrid.tsx` 零改动，200 人滚动性能不退化。

### AC-05：班表 PNG 图片导出与草案水印（Cap 4B）
- 工作台 `.period-toolbar`「输出」分组新增「导出图片」按钮（`data-testid="export-png-btn"`），纯客户端 Canvas 渲染并触发 `.png` 文件下载（零新增 npm 依赖）。
- 未发布版本或 `hard_violations > 0` 版本导出的 PNG 必含「草案」斜向水印，文件名带 `-草案.png`；已发布且 `hard_violations === 0` 版本导出干净正式班表图片，无草案水印，文件名不含 `-草案`。
- 导出的 PNG 像素非空、包含病区与周期标题及班表主体，且在 `1440×900` 下「输出」分组按钮保持单行且高度 ≥ 40px。

### AC-06：正式账号密码登录、防爆破锁定与凭据管理（Cap 5）
- 密码采用 Python 标准库 `hashlib.scrypt` 哈希存储；`POST /api/v1/auth/login` 校验账号密码成功后签发 `nst_` Bearer 令牌（默认 7 天有效）并返回用户信息；登录失败统一返回 `401 INVALID_CREDENTIALS`；连续失败 5 次自动锁定 15 分钟返回 `429 ACCOUNT_LOCKED`；成功登录后清零失败计数。
- `POST /api/v1/auth/logout` 撤销当前令牌；撤销后再调 `/me` 返回 `401 UNAUTHENTICATED`。
- `POST /api/v1/auth/change-password` 校验旧密码与新密码强度（≥ 8 位且含字母和数字）后更新本人密码哈希，并写审计记录（不含任何明文密码）。
- `POST /api/v1/admin/users/{user_id}/credentials` 与 `GET /api/v1/admin/users` 按角色层级受控设密与查看账号列表；重名返回 `409 USERNAME_TAKEN`；越级或跨范围设密返回 `403 ROLE_FORBIDDEN`/`403 WARD_FORBIDDEN`。
- `Login.tsx` 默认展示「账号密码」登录，支持一键切换「访问令牌」；同时保持 `placeholder="nst_..."` 可直接输入与唯一「登录」按钮，使全部既有令牌登录 E2E 脚本零改动通过；顶栏提供本人「修改密码」弹窗入口，`#/staff` 为管理者提供下属账号设密入口。

### AC-07：跨病区支援二级申请审批流（Cap 6A）
- 新增 `GET/POST /api/v1/support-ward-requests` 及 `POST .../withdraw`、`POST .../approve`、`POST .../reject`：
  - 同大科两病区申请自动标记 `approval_level='department'`，允许 `dept_head_nurse` 或 `nursing_dept` 审批；`head_nurse` 审批返 `403 ROLE_FORBIDDEN`；
  - 跨大科两病区申请自动标记 `approval_level='nursing_dept'`，**仅允许 `nursing_dept` 审批**；`dept_head_nurse` 尝试审批返 `403 NURSING_DEPT_APPROVAL_REQUIRED`；
  - 审批通过原子写入 `staff_support_ward`（重复有效授权返 `409 SUPPORT_ALREADY_GRANTED`）、递增两病区 `config_version`、记录审计并发送 `support_request_approved` BCC 通知；
  - 驳回必填原因并发送 `support_request_rejected` BCC 通知；申请人可撤回 `pending` 申请；
  - 既有直接授权接口 `GET/POST/DELETE /departments/{did}/support-wards` 100% 保持不变。
- 前端：`head_nurse` 在 `#/staff` 保持无 `staff-admin-tabs` 的平铺布局并通过工具栏「申请跨区支援」抽屉发起/查看本病区申请；`dept_head_nurse` 与 `nursing_dept` 在 `#/staff`「跨区支援授权」页签同时看到二级申请审批面板与既有直接授权卡片，并保留 `data-testid="support-ward-s43-notice"`（含 `S43` 字样）。

### AC-08：「上层规则只能加严」治理开关与上层规则锁定（Cap 6B）
- `rule_governance_switch` 新增 `enforce_strict_monotonic`（不可下放，默认 `false`，仅 `nursing_dept` 可在 `tenant`/`campus`/`department` 层开启）。
- 开启后：
  - 下级节点提交比父级生效值更宽松的治理参数返回 `422 GOVERNANCE_CANNOT_LOOSEN`（附字段与父级边界）；更严格值或 `null`（恢复继承）返回 `200`；
  - 非 `nursing_dept` 角色调用 `PUT /wards/{ward_id}/rule-set` 删除、降级优先级或篡改已有 `source_level IN ('national', 'hospital')` 规则返回 `403 UPPER_RULE_LOCKED`；新增更严格 `ward`/`personal` 规则与 `nursing_dept` 维护上层规则均正常通过。
- 未开启时（默认 `false`）100% 保持 S29 与 S03/S13 既有行为零回归。
- 前端 `RuleGovernancePanel.tsx` 与 `Rules.tsx` 清晰展示严格模式状态、边界提示与上层规则锁定标识。

### AC-09：迁移 `0033`、双层 RLS、预认证表红线与 S23 同步
- 新增 `0033_s43_leave_swap_mobile_auth.py`（`down_revision = "0032"`，严禁改动 `0001`–`0032`）；全部新增业务表（`leave_request`、`support_ward_request`）启用 fail-closed RLS + 复合外键 + 最小权限策略，全库公共表 59 张（5 张非 RLS 白名单 + 54 张 RLS 业务表），`nsched_app` 对 4 张预认证表仍保持 0 项写权限。
- 实现 `0033 -> 0032` 无损空态降级与有状态拒绝降级守卫（`ACCESS EXCLUSIVE` 锁检测全部 S43 数据）。
- 同步更新 `upgrade_preflight.py`（`HEAD_REVISION = "0033"` + `check_downgrade_preflight` 0033 守卫）与 `tools/dev/upgrade_rehearsal.py`（升级至 `0033` + 空态/有状态 `0033 -> 0032` 演练）及受头版本影响的测试断言。

### AC-10：后端与前端单元测试完整覆盖
- 新增后端 pytest 测试套件覆盖 AC-01..AC-09 全部正反向路径、4 维 RLS 隔离、并发幂等、密码防爆破与 `0033` 升降级；全量 `api/tests` 全部通过（含既有 905 项零退化）。
- 新增 Vitest 单元测试覆盖 S43A 与 S43B 纯逻辑辅助函数（附件校验、换班状态映射、`swapCells`、PNG 水印判定、支援审批级别推导、单调加严判定）；`npm run typecheck`、`npm run test`、`npm run build` 全部通过。

### AC-11：真实 Chrome 桌面 `1440×900` 与移动 `390×844` 端到端验收
- 新增真实 Chrome E2E：`web/e2e/s43a-leave-swap-mobile-auth.mjs`（覆盖账号密码登录 + 令牌兼容 + 改密 + 护士请假与附件 + 换班对方同意/免审批 + H5 管理者审批与 PC-only 拦截）与 `web/e2e/s43b-workbench-support-gov.mjs`（覆盖工作台快捷对调 + PNG 草案/正式导出 + 跨区支援同科/跨科二级审批 + 上层规则只能加严开关与拦截），下拉选择统一使用 `chooseOption`。
- 全程 0 console error / 0 pageerror / 0 未预期 4xx/5xx；所有涉及页面在 `1440×900` 与 `390×844` 下横向溢出严格为 `0px`。

### AC-12：既有回归与性能零退化
- 既有 E2E 回归（`run.mjs`、`s29-templates-governance.mjs`、`s35-requests-mobile-h5.mjs`、`s40-ui-polish.mjs`、`s40-pages.mjs`、`s40-mobile.mjs`、`s42a-staff-auth.mjs`、`s42b-gov-ops.mjs`）原断言零修改、全部通过。
- `head_nurse` PC 侧边栏严格 8 项，200 人网格 `p95 <= 33ms`、`max <= 100ms`、DOM 行 `<= 40`；全部新增与修改文件为纯 LF 换行（0 CR 字节）。
