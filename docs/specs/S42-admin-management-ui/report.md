# S42 管理与治理界面补齐 · 完成报告

2026-12-02 在分支 `agy/s42-admin-management-ui`（基于 `codex/ui-polish-stage1` `29b6165`）完成实施与本地专项验收。

**状态：本地已完成并经 `tools/commit-checked.sh --mode focused` 受控提交。未运行本机全量门禁，未推送、未合入 `main`；完整 `run.mjs` 与云端 CI 全套回归待用户批准推送后复核。**

---

## 1. 改动摘要与工程边界

本切片严格遵循「纯前端、零后端改动」红线，在不修改既有导航结构与工作台网格的前提下，补齐后端已就绪的 7 项管理与治理 Web 入口：

- **S42A（人员、孕哺、排班专员与跨区支援，12 个文件）**：
  - `web/src/api/client.ts`（新增 `api.del`，自动携带 `Idempotency-Key`、`Authorization` 与 204 响应保护）及 `web/src/api/client.test.ts`（5 项单测）
  - `web/src/api/s42aTypes.ts`
  - `web/src/components/staffAdminHelpers.ts` 及 `web/src/components/staffAdminHelpers.test.ts`（13 项单测）
  - `web/src/components/StaffFormModal.tsx`、`web/src/components/StaffPregnancyDrawer.tsx`、`web/src/components/SpecialistAuthTab.tsx`、`web/src/components/SupportWardAuthTab.tsx`
  - `web/src/pages/StaffPage.tsx`、`web/src/pages/staff-admin.css`
  - `web/e2e/s42a-staff-auth.mjs`（独立真实 Chrome E2E）
- **S42B（全院班种模板、多级规则治理、病区审计日志与主动 BCC，13 个文件）**：
  - `web/src/api/s42bTypes.ts`
  - `web/src/components/govOpsHelpers.ts` 及 `web/src/components/govOpsHelpers.test.ts`（14 项单测）
  - `web/src/components/HospitalShiftTemplatesTab.tsx`、`web/src/components/RuleGovernancePanel.tsx`、`web/src/components/AuditEventsTab.tsx`、`web/src/components/BccSendModal.tsx`
  - `web/src/components/NotificationBell.tsx`、`web/src/components/gov-ops.css`
  - `web/src/pages/ShiftTypes.tsx`、`web/src/pages/Rules.tsx`、`web/src/pages/OrgReports.tsx`
  - `web/e2e/s42b-gov-ops.mjs`（独立真实 Chrome E2E）
- **文档与索引**：`docs/specs/S42-admin-management-ui/{spec.md, plan.md, tasks.md, report.md}`、`docs/specs/README.md`、`docs/HANDOFF.md`；工作区原有未跟踪的 `docs/stage-reports/2026-12-02-agy-handoff.md` 经 LF 洁净核查后原样保留并随本分支一并纳入暂存，未改动 `codex/ui-polish-stage1`。

### 硬边界核查（已实测确认）

- **零越界**：`api/`、`engine/`、`tools/`、`web/src/App.tsx`、`web/src/components/RosterGrid.tsx`、`web/src/api/types.ts`、`web/src/tokens.css`、`web/src/pages.css`、`web/src/aurora.css`、`web/src/styles.css`、`web/src/labels.ts` 与 `.claude/worktrees/` 均零改动；未新增任何依赖。
- **样式规范**：`staff-admin.css` 与 `gov-ops.css` 均复用 `tokens.css` 变量，0 条 `backdrop-filter` 规则，0 处 AntD `Alert` `borderRadiusLG` 覆盖。
- **文件换行**：全部修改与新增文件经字节级检查为纯 LF（0 个 CR 字节）。

---

## 2. 验收标准（AC-01..AC-12）与验证对照表

| 验收标准 | 对应单测与真实 Chrome E2E 证据 | 实测结果 | 边界与说明 |
|---|---|---|---|
| **AC-01** 单人 CRUD、手机号与归档（`#/staff`） | `staffAdminHelpers.test.ts`（13 项）；`e2e/s42a-staff-auth.mjs`（44/44） | 通过 | 覆盖单人新增（留空代号自动生成）、编辑（`expected_version`）、非法手机号 `422` 就地报错、`409 VERSION_CONFLICT` 提示、停用归档与「显示已停用」切换，以及既有 Excel 导入卡片保留 |
| **AC-02** 手机号与三层投影隐私隔离 | `staffAdminHelpers.test.ts`；`e2e/s42a-staff-auth.mjs`（44/44） | 通过 | 管理者可见并维护手机号；`scheduler_specialist` 不渲染他人手机号且 `PATCH` 载荷不含 `phone`；`nurse` 仅见脱敏名册且无操作/导入入口 |
| **AC-03** 孕哺状态登记与提前终止（`#/staff`） | `staffAdminHelpers.test.ts`；`e2e/s42a-staff-auth.mjs`（44/44） | 通过 | 本病区 `head_nurse` 完成孕期/哺乳期登记、`409 PREGNANCY_LACTATION_OVERLAP` 提示及带 `expected_version` 与备注的提前终止；`dept_head_nurse`/`nursing_dept` 严格只读；`scheduler_specialist` 无入口且 0 次 `/pregnancy-lactation` 请求；`nurse` 不可看他人 |
| **AC-04** 排班专员遴选、授权与撤销（`#/staff`） | `staffAdminHelpers.test.ts`；`e2e/s42a-staff-auth.mjs`（44/44） | 通过 | 仅 `nursing_dept` 渲染「排班专员授权」页签；覆盖候选人筛选、`campus/department/ward` 授权与角色升级反馈、`include_revoked` 切换及撤销降级提示；非 `nursing_dept` 0 请求 |
| **AC-05** 跨病区支援授权与撤销（`#/staff`） | `client.test.ts`（5 项）；`staffAdminHelpers.test.ts`；`e2e/s42a-staff-auth.mjs`（44/44） | 通过 | 仅 `dept_head_nurse`/`nursing_dept` 渲染「跨区支援授权」页签；覆盖大科切换、直接授权与 `DELETE`（`api.del` + `Idempotency-Key`）撤销，并明示二级审批归属 S43 |
| **AC-06** 护理部全院班种模板维护与受控同步（`#/shifts`） | `govOpsHelpers.test.ts`（14 项）；`e2e/s42b-gov-ops.mjs`（31/31）；`e2e/s29-templates-governance.mjs`（30/30） | 通过 | Tab 1「病区班种」默认激活兼容 S15/S29；`nursing_dept` 完成模板新增、编辑（`expected_version` + `sync_wards`）、全院/指定病区同步及停用；其他非护士只读；`nurse` 平铺渲染且 0 次 `/hospital-shift-templates` 请求 |
| **AC-07** 院区与大科级规则治理（`#/rules`） | `govOpsHelpers.test.ts`（14 项）；`e2e/s42b-gov-ops.mjs`（31/31）；`e2e/s29-templates-governance.mjs`（30/30） | 通过 | 默认病区视图 100% 保留 S29 `.governance-panel` 与 `data-gov-key`；支持 `campus/department/ward` 切换、生效值/继承来源展示、`null` 恢复继承与 3 项硬安全开关禁下放；`dept_head_nurse`/`head_nurse`/`scheduler_specialist` 对上级严格只读 |
| **AC-08** 病区审计日志查看（`#/org-reports`） | `govOpsHelpers.test.ts`（14 项）；`e2e/s42b-gov-ops.mjs`（31/31） | 通过 | 仅管理者（`nursing_dept`/`dept_head_nurse`/`head_nurse`）可见；支持 50/100/200 条数查询、中文动作标签、前端过滤、详情抽屉与 ≤200 条窗口标注；`scheduler_specialist` 与 `nurse` 不可见且 0 次 `/audit-events` 请求 |
| **AC-09** 主动 BCC 私发通知发送（`NotificationBell`） | `govOpsHelpers.test.ts`（14 项）；`e2e/s42b-gov-ops.mjs`（31/31） | 通过 | `session.canWrite` 角色可在抽屉打开弹窗、多选/全选在册人员并提交 `POST /wards/{wid}/notifications/bcc`，展示 `sent_count` 与 `skipped_unbound_count`，已绑定护士在本人收件箱查收且不泄露其他收件人；只读与 `nurse` 不可见 |
| **AC-10** 前端客户端与单元测试覆盖 | `npm run typecheck`；`npm test`（Vitest）；`npm run build` | 通过 | `typecheck` 0 错误；Vitest **14 文件 / 112 项**全部通过（80 既有 + 5 `client` + 13 `staffAdminHelpers` + 14 `govOpsHelpers`）；`vite build` 通过 |
| **AC-11** 真实浏览器 E2E 与双端零溢出 | `e2e/s42a-staff-auth.mjs`（44/44）；`e2e/s42b-gov-ops.mjs`（31/31）；`e2e/s40-pages.mjs`（94/94）；`e2e/s40-ui-polish.mjs`（29/29） | 通过 | 统一使用 `chooseOption`；0 控制台错误、0 非预期 4xx/5xx；`1440×900` 与 `390×844` 横向溢出严格 `0px`，符合 S40 表面与圆角规范 |
| **AC-12** 既有功能与门禁零回归 | `e2e/s29-templates-governance.mjs`（30/30）；`e2e/s40-pages.mjs`（94/94）；`e2e/s40-ui-polish.mjs`（29/29）；边界与 LF 检查 | **本机专项通过；全量待 CI** | 8/10 侧边栏项数与 5 项顶栏快捷入口未变；**未在本机运行** `aurora-workbench.mjs`、`s34`、`s35`、`s38`、`grid-200.mjs`、`run.mjs` 及全量 `tools/check.ps1`（见第 5 节） |

---

## 3. 实际执行的检查命令与结果

Wave 3 独立验证阶段在最终代码状态上串行执行了以下检查，全部退出码 0、零浏览器控制台与非预期网络错误：

| 检查项 | 命令 | 实际结果 |
|---|---|---|
| TypeScript 类型检查 | `npm run typecheck` | 0 错误 |
| 前端单元测试（Vitest） | `npm test` | **14 个测试文件 / 112 项测试全部通过** |
| 前端生产构建 | `npm run build` | 通过（0 错误） |
| S42A 真实 Chrome 验收 | `node e2e/s42a-staff-auth.mjs` | **44/44 项通过**（含 1440×900 与 390×844 0px 溢出） |
| S42B 真实 Chrome 验收 | `node e2e/s42b-gov-ops.mjs` | **31/31 项通过**（含 1440×900 与 390×844 0px 溢出、8/10 侧边栏项数） |
| S29 模板与治理回归 | `node e2e/s29-templates-governance.mjs` | **30/30 项通过**（原断言零修改） |
| S40 管理页与看板回归 | `node e2e/s40-pages.mjs` | **94/94 项通过**（原断言零修改） |
| S40 界面精修回归 | `node e2e/s40-ui-polish.mjs` | **29/29 项通过**（原断言零修改） |

本次提交通过受控专项门禁执行：

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh --mode focused `
  --focus web:e2e/s42a-staff-auth.mjs `
  --focus web:e2e/s42b-gov-ops.mjs `
  --focus web:e2e/s29-templates-governance.mjs `
  -F 'D:/Temp/nsched-s42-commit-msg.txt'
```

该专项门禁对暂存快照执行 `git diff --cached --check`、`engine` 与 `api` 静态检查（`ruff check`、`ruff format --check`、`pyright`）、`web` 构建与全部 Vitest 单测，以及上述 3 个真实 Chrome E2E 套件；实际门禁范围以提交说明中由脚本自动写入的 `Check-Scope:` 与 `Check-Run:` 尾注为准，**不是全量门禁**。

---

## 4. Wave 3 独立验证发现并修复的真实缺陷

在 Wave 3 独立审查与真实 Chrome 实测闭环中发现并当场修复了以下问题，修复后上述 5 套真实 Chrome 验收全部 100% 转绿：

1. **P0 — `RuleGovernancePanel.tsx`（第 113–131 行）`treeLoading` 副作用自取消死循环**：`useEffect` 依赖数组包含 `treeLoading`，调用 `setTreeLoading(true)` 触发重渲染并执行清理函数（`cancelled = true`），导致 `GET /org/tree` 响应被永久丢弃、`gov-scope-node-select` 无限转圈。已移除冗余依赖并在真实 Chrome 验证院区/大科/病区三层切换与保存均正常。
2. **P1 — `StaffPregnancyDrawer.tsx` 日期控件回车误提交表单**：在 AntD `<DatePicker>` 输入框按 `Enter` 确认日期时冒泡触发登记 `<Form>` 提交，引发多余的 `409`/`422` 请求。已拦截表单内 DatePicker 的回车提交并复测通过。
3. **P2 — `govOpsHelpers.ts`（第 527–532 行）审计动作码映射偏差**：将 4 项 `AUDIT_ACTION_TEXT` 键对齐至后端实际写入的动作码（`pregnancy_lactation.create`、`pregnancy_lactation.terminate`、`staff_support_ward.grant`、`staff_support_ward.revoke`），确保审计日志中文标签准确展示。
4. **E2E 测试夹具与断言精确化**：在 `s42a`/`s42b` 脚本中为 `specialist_user` 显式调用 `POST /admin/specialist-grants` 授予目标病区写权限；将「病区班种」表格行定位限定在当前激活 `tabpanel`；收敛 `assertZeroOverflow` 等待逻辑仅追踪有限时长动画；修正 BCC 弹窗 `30 人` / `0 人` 子串等待；使用已绑定的 `s35.nurse_b_token` 验证 `#/org-reports` 护士只读隔离。

---

## 5. 诚实范围边界、未完成项与 S43 明确非目标

### 本机与云端检查边界

- **未运行本机全量门禁**：本提交使用 `commit-checked.sh --mode focused`，**不是**默认全量门禁（`tools/check.ps1`）。
- **未运行以下套件**：`aurora-workbench.mjs`、`s34-batch-edit-dashboard.mjs`、`s35-requests-mobile-h5.mjs`、`s38-org-reports-hospital-interfaces.mjs`、`grid-200.mjs`、完整 `run.mjs`、以及 `engine` / `api` 全量 pytest 与 WSL harness 均未在本轮执行。虽然 `api/`、`engine/`、`App.tsx` 与 `RosterGrid.tsx` 零改动，仍不以推理代替实测；完整回归须在用户批准推送后由 GitHub Actions CI（或本机空闲全量门禁）复核。
- **未推送、未合并**：全部改动仅保留在本地分支 `agy/s42-admin-management-ui`，未推送远程、未合入 `main`、未改动 `codex/ui-polish-stage1`。

### 明确非目标（后端缺口，留待 S43）

| 编号 | 事项 | 原因与现行处理 |
|---|---|---|
| OOS-01 | 跨病区支援双向申请与二级审批流 | 后端仅提供直接授权与撤销接口；S42 仅做直接授权/撤销并在界面明示二级审批归属 S43 |
| OOS-02 | `tenant`（全院）级规则治理新建与 `tenant` 级专员授权新建 | `GET /me` 与 `GET /org/tree` 均不返回 `tenant_id`；S42 覆盖 `campus/department/ward` 三级新建，既有 `tenant` 级专员授权仍可列表展示与撤销 |
| OOS-03 | 全院跨病区审计日志与服务端分页/检索 | 后端仅提供病区级 `GET /wards/{wid}/audit-events?limit=1..200`；S42 实现病区 ≤200 条查询与前端过滤并明示上限 |
| OOS-04 | 跨区支援历史已撤销记录查询 | 后端 `GET /departments/{did}/support-wards` 仅返回有效授权 |
| OOS-05 | 护士自助请假、换班对方同意与免审批设置、H5 护士长审批、演示种子包 UI | 属护士闭环及独立流程切片 |

---

## 6. 环境清理

- Wave 3 独立验证临时目录 `D:\Temp\nsched-s42-verify` 已删除（确认不存在）。
- 受控提交使用的临时目录 `D:\Temp\nsched-s42-commit` 与仓库外消息文件 `D:\Temp\nsched-s42-commit-msg.txt` 在提交完成后立即删除。
- 本机无残留 E2E 产生的 Chrome、uvicorn 或临时 PostgreSQL 进程。
- `.claude/worktrees/` 未触碰。
