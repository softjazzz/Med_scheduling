# S42 管理与治理界面补齐 — 实施计划

| 项目 | 内容 |
|---|---|
| 对应规格 | [spec.md](spec.md)（AC-01 至 AC-12） |
| 引用设计 | [项目原则](../../constitution.md)；[S27 计划](../S27-org-staff-authorization/plan.md)；[S29 计划](../S29-templates-rules-governance/plan.md)；[S32 计划](../S32-dept-joint-solve-smart-drawer/plan.md)；[S35 计划](../S35-requests-open-shifts-mobile-h5/plan.md)；[S40 规格](../S40-ui-polish/spec.md) |
| 改动范围 | **仅 `web/` 与 `docs/specs/`**；`api/`、`engine/`、迁移、`RosterGrid.tsx`、`App.tsx` 零改动 |

---

## 1. 已核实后端 API 契约总表（零后端修改）

以下 22 个 HTTP 端点均已在 `api/src/nsched_api/routes/` 逐行核实（均挂载于 `/api/v1` 前缀下，所有写接口均通过 `run_write` 强制要求 `Idempotency-Key` 请求头）。

### 1.1 能力（1）单人维护 + 手机号 + 归档（`routes/staff.py`）

| 方法与路径 | 鉴权依赖 | 幂等键 / OCC | 请求体 / 查询参数（`extra="forbid"`） | 响应与关键错误码 |
|---|---|---|---|---|
| `GET /wards/{ward_id}/staff` | `ReadScope` | 否 / 否 | `?include_archived=false\|true` | `200 StaffDetail[]`（三层投影：`nurse` 仅 `id/code/name/archived`，本人多 `phone/pregnancy_lactation`；`scheduler_specialist` 无 `phone/pregnancy_lactation`；管理者含 `phone` 及有读权时的 `pregnancy_lactation` 摘要） |
| `GET /wards/{ward_id}/staff/{staff_id}` | `ReadScope` | 否 / 否 | — | `200 StaffDetail`；`404 STAFF_NOT_FOUND` |
| `POST /wards/{ward_id}/staff` | `WriteScope` | **是** / 否 | `employee_no`(1..32, 必填), `name`(1..32, 必填), `code?`(`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$`, 留空自动生成 `S001`), `labels?`(string[]), `pools?`(`rotating\|fixed_admin\|fixed_night`[], 默认 `["rotating"]`), `sites?`(string[]), `employment_start?`(YYYY-MM-DD\|null), `employment_end?`(YYYY-MM-DD\|null), `target_minutes?`(0..89280\|null), `long_absences?`(`{start,end,category:"leave"\|"training"\|"other"}`[]), `phone?`(`^1[3-9]\d{9}$`\|null), `job_title?`(max 32\|null), `mentor_qualified?`(bool, 默认 `false`) | `201 StaffDetail`；`422 VALIDATION_FAILED`（手机号/院区/日期）、`409`（工号或代号重复） |
| `PATCH /wards/{ward_id}/staff/{staff_id}` | `WriteScope` | **是** / **`expected_version` 必填** | `expected_version`(int, 必填) + 除 `code` 外的上述可选字段（可置 `null`：`employment_start`, `employment_end`, `target_minutes`, `phone`, `job_title`） | `200 StaffDetail`（`version+1`）；`409 VERSION_CONFLICT`(`current_version`)、`409 RULES_WOULD_BREAK`、`404 STAFF_NOT_FOUND`、`422 VALIDATION_FAILED` |
| `POST /wards/{ward_id}/staff/{staff_id}/archive` | `WriteScope` | **是** / **`expected_version` 必填** | `{ expected_version: int }` | `200 StaffDetail`(`archived: true`)；`409 VERSION_CONFLICT`、`409 RULES_WOULD_BREAK`、`404 STAFF_NOT_FOUND` |

### 1.2 能力（2）孕哺状态登记与提前终止（`routes/staff.py`、`routes/me.py`）

| 方法与路径 | 鉴权依赖 | 幂等键 / OCC | 请求体 / 查询参数（`extra="forbid"`） | 响应与关键错误码 |
|---|---|---|---|---|
| `GET /wards/{ward_id}/staff/{staff_id}/pregnancy-lactation` | `ReadScope` + `can_view_pregnancy`（本人或有读权的管理者） | 否 / 否 | — | `200 PregnancyRecord[]`（`id, ward_id, staff_id, status_type, start_date, end_date, effective_state("active"\|"scheduled"\|"expired"\|"terminated"), active, restrictions, version, created_at, terminated_at, termination_note`）；`403 PREGNANCY_PRIVACY_FORBIDDEN`、`404 STAFF_NOT_FOUND` |
| `POST /wards/{ward_id}/staff/{staff_id}/pregnancy-lactation` | `PregnancyManageScope`（**仅 `head_nurse` 且在 `pregnancy_write_ward_ids`**） | **是** / 否 | `{ status_type: "pregnancy"\|"lactation", start_date: YYYY-MM-DD, end_date: YYYY-MM-DD }`（`end_date >= start_date`） | `201 PregnancyRecord`；`403 ROLE_FORBIDDEN`、`404 STAFF_NOT_FOUND`、`409 PREGNANCY_LACTATION_OVERLAP`、`422 VALIDATION_FAILED` |
| `POST /wards/{ward_id}/staff/{staff_id}/pregnancy-lactation/{record_id}/terminate` | `PregnancyManageScope`（**仅 `head_nurse`**） | **是** / **`expected_version` 必填** | `{ expected_version: int, note?: string\|null (max 200) }` | `200 PregnancyRecord`(`effective_state: "terminated"`)；`403 ROLE_FORBIDDEN`、`404 PREGNANCY_RECORD_NOT_FOUND`、`409 VERSION_CONFLICT`、`409 ALREADY_TERMINATED` |
| `GET /me/restrictions`（只读辅助） | `CurrentPrincipal` | 否 / 否 | — | `200 { bound: bool, staff_id?: string, pregnancy_lactation: PregnancyRecord[] }` |

### 1.3 能力（3）排班专员遴选、授权与撤销（`routes/org.py`）

| 方法与路径 | 鉴权依赖 | 幂等键 / OCC | 请求体 / 查询参数（`extra="forbid"`） | 响应与关键错误码 |
|---|---|---|---|---|
| `GET /org/tree` | `CurrentPrincipal` | 否 / 否 | — | `200 { campuses: OrgCampusNode[], unassigned_departments: OrgDepartmentNode[], unassigned_wards: OrgWardNode[] }` |
| `GET /admin/specialist-candidates` | `NursingDeptScope`（仅 `nursing_dept`） | 否 / 否 | `?job_title=&employee_no=&campus_id=&department_id=&ward_id=` | `200 SpecialistCandidate[]`（`user_id, staff_id, role, employee_no, name, job_title, ward_id, department_id, current_scopes[]`）；`403 ROLE_FORBIDDEN` |
| `GET /admin/specialist-grants` | `NursingDeptScope` | 否 / 否 | `?user_id=&include_revoked=false\|true` | `200 SpecialistGrant[]`（`id, user_id, scope_level, scope_id, access_mode, allow_cross_ward_copy, granted_by, granted_at, revoked_at, user_display_name, user_role, employee_no, job_title`）；`403 ROLE_FORBIDDEN` |
| `POST /admin/specialist-grants` | `NursingDeptScope` + 写范围覆盖校验 | **是** / 否 | `{ user_id: uuid, scopes: [{ scope_level: "campus"\|"department"\|"ward"\|"tenant", scope_id: uuid, access_mode: "read"\|"write", allow_cross_ward_copy: bool }] (1..50) }`（注：S42 前端构造 `campus/department/ward`） | `201 { user_id, role, grants: SpecialistGrant[] }`；`403 ORG_SCOPE_FORBIDDEN`、`404 USER_NOT_FOUND`、`422 INVALID_GRANT_TARGET` / `VALIDATION_FAILED` |
| `POST /admin/specialist-grants/{grant_id}/revoke` | `NursingDeptScope` + 写范围覆盖校验 | **是** / 否 | 空体 `{}` | `200 { id, user_id, revoked_at, demoted: bool, role }`；`403 ORG_SCOPE_FORBIDDEN`、`404 GRANT_NOT_FOUND` |

### 1.4 能力（4）跨病区支援授权与撤销（`routes/joint_solve.py`）

| 方法与路径 | 鉴权依赖 | 幂等键 / OCC | 请求体 / 查询参数（`extra="forbid"`） | 响应与关键错误码 |
|---|---|---|---|---|
| `GET /departments/{department_id}/support-wards` | `DepartmentJointReadScope`（`dept_head_nurse \| nursing_dept` 且可读大科） | 否 / 否 | — | `200 SupportWardGrant[]`（仅 `revoked_at IS NULL` 的有效记录）；`403 ROLE_FORBIDDEN` / `WARD_FORBIDDEN` |
| `POST /departments/{department_id}/support-wards` | `DepartmentJointWriteScope`（`dept_head_nurse \| nursing_dept` 且可写大科） | **是** / 否 | `{ staff_id: uuid, home_ward_id: uuid, support_ward_id: uuid }`（两病区须同属该大科且不同） | `201 SupportWardGrant`；`422 SUPPORT_WARD_INVALID`、`403 WARD_FORBIDDEN` / `ROLE_FORBIDDEN`、`404 STAFF_NOT_FOUND` |
| `DELETE /departments/{department_id}/support-wards/{grant_id}` | `DepartmentJointWriteScope` | **是** / 否 | 无请求体（**前端须新增 `api.del` 并带 `Idempotency-Key`**） | `200 SupportWardGrant`(`revoked_at` 已填)；`404 SUPPORT_WARD_NOT_FOUND`、`403 ROLE_FORBIDDEN` |

### 1.5 能力（5）护理部全院班种模板维护与同步（`routes/shift_templates.py`）

| 方法与路径 | 鉴权依赖 | 幂等键 / OCC | 请求体 / 查询参数（`extra="forbid"`） | 响应与关键错误码 |
|---|---|---|---|---|
| `GET /hospital-shift-templates` | `CurrentTenantScope`（非 `nurse`） | 否 / 否 | `?include_archived=false\|true` | `200 HospitalShiftTemplate[]`；`403 ROLE_FORBIDDEN` |
| `POST /hospital-shift-templates` | `NursingDeptScope` + `has_tenant_write_scope` | **是** / 否 | `code`(1..16 无空白), `display_name`(1..32), `color`(`#RRGGBB`), `state`(`work\|rest\|leave`), `segments`, `summer_segments?`, `winter_summer_schedule?`, `paid_minutes`(0..1440), `tags`, `counts_as_rest_day?`, `counts_as_work_day?`, `is_night`, `night_allowance_eligible`, `overtime_eligible`, `perf_eligible?`, `perf_group?`(max 64), `note?`(max 200), `sort_order` | `201 HospitalShiftTemplate`；`403 ORG_SCOPE_FORBIDDEN`、`422 VALIDATION_FAILED`、`409`（代码冲突） |
| `PATCH /hospital-shift-templates/{template_id}` | `NursingDeptScope` + `has_tenant_write_scope` | **是** / **`expected_version` 必填** | `expected_version`(int, 必填), `sync_wards`(bool, 默认 `true`), 除 `code` 外的可选字段（可置 `null`：`counts_as_rest_day`, `counts_as_work_day`, `summer_segments`, `winter_summer_schedule`, `perf_group`, `note`） | `200 HospitalShiftTemplate`；`409 VERSION_CONFLICT`、`409 SHIFT_CODE_CONFLICT`（`sync_wards=true` 时）、`409 RULES_WOULD_BREAK`、`404 SHIFT_TEMPLATE_NOT_FOUND` |
| `POST /hospital-shift-templates/{template_id}/sync` | `NursingDeptScope`（局部写权须覆盖 `ward_ids`） | **是** / 否 | `{ ward_ids?: uuid[] \| null }`（`null` 表示同步至全部可写病区，最多 200 个） | `200 { synced_ward_ids: string[], created_count: number, updated_count: number }`；`409 SHIFT_CODE_CONFLICT`、`403 ORG_SCOPE_FORBIDDEN`、`404 SHIFT_TEMPLATE_NOT_FOUND` |
| `POST /hospital-shift-templates/{template_id}/archive` | `NursingDeptScope` + `has_tenant_write_scope` | **是** / **`expected_version` 必填** | `{ expected_version: int }` | `200 HospitalShiftTemplate`(`archived: true`)；`409 VERSION_CONFLICT`、`404 SHIFT_TEMPLATE_NOT_FOUND` |

### 1.6 能力（6）多级规则治理（`routes/rule_governance.py`）

| 方法与路径 | 鉴权依赖 | 幂等键 / OCC | 请求体 / 查询参数（`extra="forbid"`） | 响应与关键错误码 |
|---|---|---|---|---|
| `GET /wards/{ward_id}/rule-governance` | `ReadScope` | 否 / 否 | — | `200 RuleGovernanceResponse`（既有 S29 契约不变） |
| `GET /rule-governance/scopes/{scope_level}/{scope_id}` | `CurrentPrincipal`（非 `nurse` 且可读该范围） | 否 / 否 | `scope_level ∈ {campus, department, ward, tenant}` | `200 ScopeRuleGovernanceResponse`（`scope_level, scope_id, version, values, ward_overridable_keys, effective, effective_ward_overridable_keys, soft_objective_order`）；`403 ROLE_FORBIDDEN` / `ORG_SCOPE_FORBIDDEN` |
| `PUT /rule-governance/scopes/{scope_level}/{scope_id}` | `nursing_dept`（可写范围内全层级）或 `head_nurse`（仅本病区已下放项） | **是** / **`expected_version` 必填**（新建节点传 `0`） | `expected_version`(int≥0) + 9 项治理键可选（传 `null` 表示清除本级覆盖、恢复上级继承）+ `ward_overridable_keys?`(string[], 非 `null`, 严禁含 3 个硬安全开关) | `200 ScopeRuleGovernanceResponse`；`409 VERSION_CONFLICT`、`403 ROLE_FORBIDDEN` / `ORG_SCOPE_FORBIDDEN` / `GOVERNANCE_SWITCH_LOCKED`、`422 VALIDATION_FAILED` |

### 1.7 能力（7a）病区审计日志与（7b）主动 BCC 私发通知（`routes/wards.py`、`routes/notifications.py`）

| 方法与路径 | 鉴权依赖 | 幂等键 / OCC | 请求体 / 查询参数（`extra="forbid"`） | 响应与关键错误码 |
|---|---|---|---|---|
| `GET /wards/{ward_id}/audit-events` | `ReadScope` + `is_manager`（`nursing_dept \| dept_head_nurse \| head_nurse`） | 否 / 否 | `?limit=50`（1..200） | `200 AuditEvent[]`（`id, action, target_type, target_id, detail, trace_id, at, actor`）；`403 ROLE_FORBIDDEN` |
| `POST /wards/{ward_id}/notifications/bcc` | `WriteScope` | **是** / 否 | `{ recipient_staff_ids: uuid[] (1..500), title: string (1..120), body: string (1..1000), ref_type?: string (默认 "ward"), ref_id?: string\|null }` | `201 { sent_count: number, skipped_unbound_count: number }`；`422 VALIDATION_FAILED`（含非本病区或已归档人员）、`403 ROLE_FORBIDDEN` |

---

## 2. 界面落位与 S25/S40 兼容方案

1. **`App.tsx` 与 `RosterGrid.tsx` 零改动**：
   - 不增减任何侧边栏项或顶栏快捷入口，天然 100% 满足 `aurora-workbench.mjs`、`s34..s39`（侧边栏严格 8 / 10 项）与 `s40-ui-polish.mjs`（顶栏 5 快捷入口与 390px 瞬态防溢出）。
2. **`#/staff`（`StaffPage.tsx`，由 `s42a` 独占）**：
   - 对 `head_nurse`、`scheduler_specialist`、`nurse`：保持原有平铺 `.page` 结构（顶部 `.toolbar` L2 面板 + Excel 导入 `Card` + 人员 `Table`），完全兼容 `run.mjs`（直接上传导入）与 `s40-pages.mjs`。
   - 对 `nursing_dept` 与 `dept_head_nurse`：以 `.page > .ant-tabs` 呈现（符合 `pages.css` 与 `s40-pages.mjs` 白底 16px 容器规范），默认激活 Tab 1「病区人员名册」，并按角色追加 Tab 2「排班专员授权」（仅 `nursing_dept`）与「跨区支援授权」（`nursing_dept` 与 `dept_head_nurse`）。
3. **`#/shifts`（`ShiftTypes.tsx`，由 `s42b` 独占）**：
   - 对 `nurse`：保持原有平铺结构，不加载医院模板接口。
   - 对非 `nurse` 角色：以 `.page > .ant-tabs` 呈现，默认激活 Tab 1「病区班种」（完整保留 S15/S29 全部控件、`aria-label` 与 `.shift-editor`），Tab 2「护理部班种模板」按需加载（首次切换时请求 `GET /hospital-shift-templates` 与 `GET /org/tree`）。
4. **`#/rules`（`Rules.tsx` + `RuleGovernancePanel.tsx`，由 `s42b` 独占）**：
   - `.governance-panel` 默认保持当前病区视图，完全保留 S29 `data-gov-key`、文案、标签与 `PUT /rule-governance/scopes/ward/{ward_id}` 行为。
   - 当非 `nurse` 用户的可读范围包含院区或大科时，在治理面板顶部呈现层级切换条（`当前病区` / `大科` / `院区` + 节点下拉），按需拉取 `GET /org/tree` 与 `GET /rule-governance/scopes/{level}/{id}`。
5. **`#/org-reports`（`OrgReports.tsx` + `AuditEventsTab.tsx`，由 `s42b` 独占）**：
   - 沿用 `OrgReports.tsx` 已有 `canViewBatches`（即 `is_manager`）条件，在 `<Tabs>` 中追加第 4 个页签「病区审计日志」（`key="audit"`，默认仍激活 `summary`，切换后按需请求 `GET /wards/{ward_id}/audit-events`）。`scheduler_specialist` 与 `nurse` 均不可见。
6. **全局 `NotificationBell.tsx` + `BccSendModal.tsx`（由 `s42b` 独占）**：
   - 仅在 `session.canWrite` 时于抽屉顶部 `extra` 渲染「发送私发通知」按钮（`data-testid="bcc-send-open-btn"`），点击打开 `BccSendModal`；发送成功后调用 `notifyInboxChanged()`。

---

## 3. Wave 2 并行实施与严格零重叠文件归属

Wave 2 由两个并行开发 Agent 实施，文件集合 **100% 互斥**，合并时零文本冲突：

### 3.1 `s42a-staff-auth-dev`（能力 1、2、3、4）

| 文件路径 | 操作 | 职责 |
|---|---|---|
| `web/src/api/client.ts` | 修改 | 新增 `api.del<T>(path)`（HTTP `DELETE` + `{ write: true }` 自动附 `Idempotency-Key`） |
| `web/src/api/client.test.ts` | 新增 | Vitest 单测：验证 `api.del` 发出 `DELETE` 且携带 `Idempotency-Key` 与 `Authorization` |
| `web/src/api/s42aTypes.ts` | 新增 | `StaffDetail`、`LongAbsence`、`PregnancySummary`、`PregnancyRecord`、`OrgTree`（S42A 视图）、`SpecialistCandidate`、`SpecialistGrant`、`SpecialistGrantCreateResponse`、`SpecialistRevokeResponse` |
| `web/src/components/staffAdminHelpers.ts` | 新增 | 纯函数：人员 PATCH 差分与脱敏载荷构建（`scheduler_specialist` 不发 `phone`）、手机号格式校验、孕哺状态中文映射、组织树范围扁平化与可写过滤 |
| `web/src/components/staffAdminHelpers.test.ts` | 新增 | Vitest 单测（TDD 红→绿）覆盖全部纯逻辑与边界 |
| `web/src/components/StaffFormModal.tsx` | 新增 | 单个人员新增/编辑弹窗（全字段 + 长期缺勤动态列表 + 服务端字段级 `422` 与 `409` 处理） |
| `web/src/components/StaffPregnancyDrawer.tsx` | 新增 | 孕哺状态抽屉（历史列表 + 仅 `head_nurse` 登记与提前终止表单） |
| `web/src/components/SpecialistAuthTab.tsx` | 新增 | 排班专员候选筛选、多范围授权弹窗、台账与撤销（仅 `nursing_dept`） |
| `web/src/components/SupportWardAuthTab.tsx` | 新增 | 跨区支援大科切换、直接授权弹窗、撤销与 S43 说明（`dept_head_nurse` / `nursing_dept`） |
| `web/src/pages/StaffPage.tsx` | 修改 | 集成单人 CRUD、孕哺抽屉、已停用切换、以及按角色挂载专员/支援页签 |
| `web/src/pages/staff-admin.css` | 新增 | S42A 专用局部样式（复用 `tokens.css`，确保 390px 零溢出） |
| `web/e2e/s42a-staff-auth.mjs` | 新增 | 真实 Chrome E2E（复用 `browser-fixture.mjs` 与 `select-option.mjs` 的 `chooseOption`），覆盖 AC-01..AC-05 及 1440×900 / 390×844 零溢出 |

### 3.2 `s42b-gov-ops-dev`（能力 5、6、7a、7b）

| 文件路径 | 操作 | 职责 |
|---|---|---|
| `web/src/api/s42bTypes.ts` | 新增 | `ScopeRuleGovernanceResponse`、`ShiftTemplateSyncResponse`、`AuditEvent`、`ManualBccSendResponse`、`OrgTree`（S42B 视图） |
| `web/src/components/govOpsHelpers.ts` | 新增 | 纯函数：多级治理差分载荷构建（支持 `null` 恢复继承与 3 项硬开关禁止下放守卫）、模板字段/冬夏载荷构建、审计动作中文标签与客户端过滤、BCC 表单校验 |
| `web/src/components/govOpsHelpers.test.ts` | 新增 | Vitest 单测（TDD 红→绿）覆盖全部纯逻辑与边界 |
| `web/src/components/HospitalShiftTemplatesTab.tsx` | 新增 | 护理部全院班种模板列表、新增/编辑/停用弹窗、受控同步到病区弹窗（含 `409 SHIFT_CODE_CONFLICT` 指引） |
| `web/src/components/RuleGovernancePanel.tsx` | 新增 | 多级规则治理面板（默认当前病区 100% 兼容 S29；支持院区/大科切换、恢复继承与白名单配置） |
| `web/src/components/AuditEventsTab.tsx` | 新增 | 病区审计日志查询（`limit` 50/100/200）、动作/操作人/关键字筛选与 `detail` 展开查看 |
| `web/src/components/BccSendModal.tsx` | 新增 | 主动 BCC 私发通知弹窗（在册人员多选/全选、标题/正文、结果回显 `sent_count` / `skipped_unbound_count`） |
| `web/src/pages/ShiftTypes.tsx` | 修改 | 对非 `nurse` 挂载「病区班种 / 护理部班种模板」页签（默认激活病区班种，S15/S29 零破坏） |
| `web/src/pages/Rules.tsx` | 修改 | 用 `RuleGovernancePanel` 替换内联治理面板，保持 S13/S29 全部交互不变 |
| `web/src/pages/OrgReports.tsx` | 修改 | 在 `canViewBatches`（`is_manager`）分支追加「病区审计日志」页签 |
| `web/src/components/NotificationBell.tsx` | 修改 | 在 `session.canWrite` 时于抽屉 `extra` 挂载「发送私发通知」按钮与 `BccSendModal` |
| `web/src/components/gov-ops.css` | 新增 | S42B 专用局部样式（复用 `tokens.css`，确保 390px 零溢出） |
| `web/e2e/s42b-gov-ops.mjs` | 新增 | 真实 Chrome E2E（复用 `browser-fixture.mjs` 与 `select-option.mjs` 的 `chooseOption`），覆盖 AC-06..AC-09 及 1440×900 / 390×844 零溢出 |

### 3.3 严格禁改文件清单（Wave 2 双方均不得触碰）

- `api/**`、`engine/**`、`tools/**`
- `web/src/App.tsx`、`web/src/components/RosterGrid.tsx`、`web/src/tokens.css`、`web/src/pages.css`、`web/src/styles.css`、`web/src/labels.ts`、`web/src/api/types.ts`
- `web/e2e/run.mjs`、`web/e2e/s29-templates-governance.mjs`、`web/e2e/s40-*.mjs`、`web/e2e/aurora-workbench.mjs` 等既有验收脚本

---

## 4. 验证与收口策略

1. **Wave 2 开发期（红→绿）**：
   - `s42a` / `s42b` 各自先写失败的 Vitest 单元测试，再实现最小代码转绿；随后执行 `npm run typecheck`、`npm run test`、`npm run build`，并运行各自新增的 `node e2e/s42a-staff-auth.mjs` / `node e2e/s42b-gov-ops.mjs`。
2. **Wave 3 集成验收**：
   - 合并 `s42a` 与 `s42b` 后串行执行：`npm run typecheck`、`npm run test`、`npm run build`、新增双 E2E（`s42a-staff-auth.mjs`、`s42b-gov-ops.mjs`）以及受影响回归 E2E（`s29-templates-governance.mjs`、`s40-pages.mjs`、`s40-ui-polish.mjs`、`aurora-workbench.mjs`、`s34-batch-edit-dashboard.mjs`、`s35-requests-mobile-h5.mjs`、`s38-org-reports-hospital-interfaces.mjs`）。
   - 检查所有改动文件为纯 LF、无残留进程与临时文件，并按 `AGENTS.md` 使用 `tools/commit-checked.sh` 受控提交（推送须经用户确认）。
