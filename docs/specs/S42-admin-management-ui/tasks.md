# S42 管理与治理界面补齐 — 任务清单

每完成一项即勾选 `[x]`，并保留对应验收标准编号与测试证据。下拉选项一律使用 `web/e2e/select-option.mjs` 的 `chooseOption`；全部写入文件须为纯 LF。

## Phase 1：规格与契约发现（`s42-spec-architect`）

- [x] **T0 核查后端契约并定稿 S42 三件套**（对应 AC-01..AC-12）：逐行核实 `routes/staff.py`、`routes/org.py`、`routes/joint_solve.py`、`routes/shift_templates.py`、`routes/rule_governance.py`、`routes/wards.py`、`routes/notifications.py`、`routes/me.py`、`auth.py` 与 S25/S29/S40 E2E 断言；编写 `spec.md`、`plan.md`、`tasks.md` 并更新 `docs/specs/README.md`。

## Wave 2A：人员、孕哺、专员与跨区支援（`s42a-staff-auth-dev`）

- [x] **T1 扩展 HTTP 客户端 `api.del` 与 S42A 纯逻辑单测（TDD 红→绿）**（对应 AC-01、AC-02、AC-05、AC-10）：
  - 在 `web/src/api/client.test.ts`（5/5）与 `web/src/components/staffAdminHelpers.test.ts`（13/13）完成红→绿单元测试，覆盖 `api.del` 带 `Idempotency-Key`、手机号校验、专员编辑不传 `phone`、孕哺状态映射与组织树范围过滤；
  - 实现 `web/src/api/client.ts` 的 `api.del`、`web/src/api/s42aTypes.ts` 与 `web/src/components/staffAdminHelpers.ts`。
- [x] **T2 单个人员 CRUD、手机号维护、归档与三层脱敏（`#/staff`）**（对应 AC-01、AC-02）：
  - 实现 `web/src/components/StaffFormModal.tsx`、`web/src/pages/staff-admin.css` 并改造 `web/src/pages/StaffPage.tsx`；
  - 支持新增、编辑（携带 `expected_version`）、停用归档（处理 `409 VERSION_CONFLICT` 与 `409 RULES_WOULD_BREAK`）、显示已停用开关，完整保留既有 Excel 导入卡片与表格行为；
  - 落实 `nurse` 脱敏与 `scheduler_specialist` 不展示/不覆盖手机号。
- [x] **T3 孕哺状态登记与提前终止（`#/staff`）**（对应 AC-03）：
  - 实现 `web/src/components/StaffPregnancyDrawer.tsx` 并接入 `StaffPage.tsx`（含 Wave 3 修复：防止 AntD `<DatePicker>` 内按 `Enter` 提前触发登记表单提交）；
  - 本病区 `head_nurse` 可登记孕期/哺乳期并处理 `409 PREGNANCY_LACTATION_OVERLAP`，可携带 `expected_version` 与备注提前终止；`dept_head_nurse` / `nursing_dept` 只读；`scheduler_specialist` 零入口零请求。
- [x] **T4 排班专员遴选授权与跨病区支援直接授权（`#/staff`）**（对应 AC-04、AC-05）：
  - 实现 `web/src/components/SpecialistAuthTab.tsx`（候选筛选、多范围 `campus/department/ward` 授权、已撤销切换、撤销与降级提示，仅 `nursing_dept`）；
  - 实现 `web/src/components/SupportWardAuthTab.tsx`（大科切换、同大科跨区直接授权、`DELETE` 撤销与 S43 二级审批说明，`dept_head_nurse` / `nursing_dept`）；
  - 在 `StaffPage.tsx` 按角色挂载页签，`head_nurse`/`scheduler_specialist`/`nurse` 维持平铺 `.page` 结构。
- [x] **T5 S42A 真实浏览器 E2E 与双端零溢出验收**（对应 AC-01..AC-05、AC-10、AC-11）：
  - 编写并运行 `web/e2e/s42a-staff-auth.mjs`（使用 `runBrowserAcceptance` 与 `chooseOption`）：**44/44 项通过**，覆盖单人增改停、422/409 处理、手机号校验与专员隔离、护士长孕哺登记/重叠提示/终止与科护士长只读、护理部专员遴选授权与撤销降级、大科跨区支援直接授权与 `DELETE`+`Idempotency-Key` 撤销，以及 `1440×900` 与 `390×844` 零横向溢出。

## Wave 2B：全院班种模板、多级规则治理、审计日志与主动 BCC（`s42b-gov-ops-dev`）

- [x] **T6 S42B 纯逻辑单测（TDD 红→绿）**（对应 AC-06..AC-10）：
  - 在 `web/src/components/govOpsHelpers.test.ts`（14/14）完成红→绿单元测试，覆盖院区/大科治理差分载荷、字段 `null` 恢复继承、3 项硬安全开关禁止下放守卫、模板冬夏与休假绩效自动锁定、审计日志动作标签（含 Wave 3 对齐 4 个后端审计动作码）与前端过滤、BCC 收件人/长度校验；
  - 实现 `web/src/api/s42bTypes.ts` 与 `web/src/components/govOpsHelpers.ts`。
- [x] **T7 护理部全院班种模板维护与受控同步（`#/shifts`）**（对应 AC-06）：
  - 实现 `web/src/components/HospitalShiftTemplatesTab.tsx`、`web/src/components/gov-ops.css` 并更新 `web/src/pages/ShiftTypes.tsx`；
  - 默认激活「病区班种」页签保持 S15/S29 零破坏；`nurse` 不渲染模板页签；`nursing_dept` 支持新增、编辑（`expected_version` + `sync_wards`）、停用与受控同步（全院/指定多病区及 `409 SHIFT_CODE_CONFLICT` 指引）；其他非护士只读。
- [x] **T8 院区与大科级规则治理面板升级（`#/rules`）**（对应 AC-07）：
  - 实现 `web/src/components/RuleGovernancePanel.tsx` 并接入 `web/src/pages/Rules.tsx`（含 Wave 3 P0 修复：从 `useEffect` 依赖中移除 `treeLoading`，消除 `/org/tree` 响应被重复取消导致节点下拉永久加载的循环）；
  - 默认病区视图 100% 兼容 S29；非 `nurse` 具备可读院区/大科时可切换节点查看继承生效值与本级覆盖值；`nursing_dept` 可编辑参数、恢复继承（传 `null`）与配置下放白名单；`dept_head_nurse`/`head_nurse`/`scheduler_specialist` 对院区/大科节点只读。
- [x] **T9 病区审计日志查看与主动 BCC 私发通知**（对应 AC-08、AC-09）：
  - 实现 `web/src/components/AuditEventsTab.tsx` 并接入 `web/src/pages/OrgReports.tsx`（仅 `is_manager` 可见，支持 50/100/200 条数、前端过滤与详情展开）；
  - 实现 `web/src/components/BccSendModal.tsx` 并接入 `web/src/components/NotificationBell.tsx`（仅 `session.canWrite` 可见，支持多选/全选在册人员发送、展示 `sent_count`/`skipped_unbound_count` 并刷新收件箱）。
- [x] **T10 S42B 真实浏览器 E2E 与双端零溢出验收**（对应 AC-06..AC-11）：
  - 编写并运行 `web/e2e/s42b-gov-ops.mjs`（使用 `runBrowserAcceptance` 与 `chooseOption`）：**31/31 项通过**，覆盖护理部班种模板增改同步停用及只读角色隔离、院区/大科规则治理保存与 `null` 恢复继承及科护士长只读、管理者病区审计日志查看与专员/护士隔离、护士长主动 BCC 私发与目标护士收件箱查收、8/10 侧边栏项数不变量，以及 `1440×900` 与 `390×844` 零横向溢出。

## Wave 3：集成验证与收口

- [x] **T11 合并构建与全套前端单测/类型检查**（对应 AC-10、AC-12）：
  - `npm run typecheck`：0 错误；
  - `npm test`（Vitest）：**14 个测试文件 / 112 项测试全部通过**（既有 80 + `client.test.ts` 5 + `staffAdminHelpers.test.ts` 13 + `govOpsHelpers.test.ts` 14）；
  - `npm run build`：通过（0 错误）。
- [x] **T12 本机专项浏览器回归与 S40/S25 界面不变量验收（部分完成，全量待 CI）**（对应 AC-11、AC-12）：
  - 本机已串行通过 5 个真实 Chrome E2E 套件（原断言零修改、0 控制台错误、0 非预期网络错误）：`s42a-staff-auth.mjs`（44/44）、`s42b-gov-ops.mjs`（31/31）、`s29-templates-governance.mjs`（30/30）、`s40-pages.mjs`（94/94）、`s40-ui-polish.mjs`（29/29）；
  - **诚实边界**：`aurora-workbench.mjs`、`s34-batch-edit-dashboard.mjs`、`s35-requests-mobile-h5.mjs`、`s38-org-reports-hospital-interfaces.mjs`、`grid-200.mjs` 及完整 `run.mjs` **未在本机运行**，留待 T14 推送后云端 CI 或本机全量门禁复核。
- [x] **T13 换行符与边界核查、文档收口及受控专项提交**（对应 AC-12）：
  - 核查 `git diff --name-only 29b6165`：`api/`、`engine/`、`tools/`、`App.tsx`、`RosterGrid.tsx`、`tokens.css`、`pages.css`、`aurora.css`、`styles.css`、`labels.ts`、`api/types.ts` 与 `.claude/worktrees/` 均零改动；
  - 全部修改与新增文件（含原工作区未跟踪的 `docs/stage-reports/2026-12-02-agy-handoff.md`）均为纯 LF（0 CR 字节）；无残留 Chrome/uvicorn/postgres 进程；
  - 完成 `report.md`、`docs/specs/README.md` 与 `docs/HANDOFF.md` 更新，以 `tools/commit-checked.sh --mode focused --focus web:e2e/s42a-staff-auth.mjs --focus web:e2e/s42b-gov-ops.mjs --focus web:e2e/s29-templates-governance.mjs` 受控提交（非全量门禁，不推送、不合并）。
- [ ] **T14 推送后云端 CI / 完整门禁复核（待用户批准推送）**（对应 AC-12 剩余回归）：在用户明确批准推送后，经由 GitHub Actions CI（或本机空闲串行全量门禁）补全 `run.mjs`、`aurora-workbench.mjs`、`s34`、`s35`、`s38`、`grid-200.mjs` 与后端全套回归验证。
