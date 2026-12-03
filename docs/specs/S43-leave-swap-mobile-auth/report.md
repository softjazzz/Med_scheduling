# S43 护士自助请假、换班闭环、H5 移动审批、工作台快调导出、正式账号密码登录与跨区支援二级审批 · 完成报告

2026-12-02 在分支 `agy/s43-leave-swap-mobile-auth`（基于 `4b20818`）完成全部 6 项业务能力实现、Wave 4 独立交叉验证、CI 接入与本地受控专项提交。

**状态：本地已实现并经 `tools/commit-checked.sh --mode focused` 受控提交。未运行本机全量门禁，未推送、未合入 `main`；完整 4 套件云端 CI（含新接入的 S43-A / S43-B）与 `run.mjs` / 全量后端 pytest 回归待用户批准推送后复核。**

---

## 1. 交付摘要与工程边界

本次切片一次性补齐阶段二全部 6 项闭环，同时保持既有接口契约、迁移历史、预认证表红线与既有 E2E 零退化：

- **后端与迁移（Wave 2，33 个文件）**：
  - 迁移 `0033_s43_leave_swap_mobile_auth.py`（`down_revision = "0032"`）：新增 `leave_request`、`support_ward_request` 两张 fail-closed RLS 业务表（全库共 **59 张公共表** = 5 张非 RLS 白名单 + 54 张 RLS 业务表）；扩展 `app_user`、`ward`、`schedule_change_request`、`rule_governance_switch`、`staff_support_ward`、`bcc_notification`；新增 5 个认证 `SECURITY DEFINER` 函数 + 只读 `tenant_ward_directory()`（统一 `SET search_path = pg_catalog, public` 并 `REVOKE ALL FROM PUBLIC`，**`nsched_app` 对 `app_user`/`api_token` 保持 0 项表级写权限**）；新增护士防篡改触发器与 `0033 -> 0032` `ACCESS EXCLUSIVE` 有状态拒绝降级守卫，并同步 S23 `upgrade_preflight.py` 与 `tools/dev/upgrade_rehearsal.py`。
  - 新增 `passwords.py`（纯标准库 `hashlib.scrypt`）、`routes/auth.py`、`domain/leave_requests.py`、`routes/leave_requests.py`、`domain/support_requests.py`、`routes/support_requests.py` 与综合测试 `api/tests/test_s43_leave_swap_mobile_auth.py`（8 项端到端 API/RLS/升降级测试）；扩展 `admin.py`、`app.py`、`domain/{change_requests,changes,notifications,publishing,rule_governance,rules,wards,work_hours}.py`、`routes/{change_requests,me,publishing,rule_governance,rule_sets,wards}.py` 与 `tools/dev/e2e_env.py`（隔离独立 S43 租户夹具，不影响演示租户 9 病区契约）。
- **前端 Wave 3A（门户、正式登录、请假、换班与 H5 审批，13 个文件）**：
  - 新增 `s43aTypes.ts`、`s43aHelpers.ts`、`s43aHelpers.test.ts`（13 项单测）、`s43a.css`、`ChangePasswordModal.tsx`、`LeaveRequestsTab.tsx`、`web/e2e/s43a-leave-swap-mobile-auth.mjs`；升级 `Login.tsx`（默认账号密码登录 + `Segmented` 切换 + 可见 `nst_...` 令牌框 + 唯一 `登录` 按钮，零改动兼容既有令牌 E2E）、`App.tsx`、`Requests.tsx`、`ChangeRequestsTab.tsx`、`MobilePortal.tsx`、`mobile.css`。
- **前端 Wave 3B（工作台快捷对调、PNG 导出、跨区支援二级审批、管理员设密与上层规则加严，16 个文件）**：
  - 新增 `s43bTypes.ts`、`s43bHelpers.ts`、`s43bHelpers.test.ts`（14 项单测）、`s43b.css`、`QuickSwapModal.tsx`、`rosterPngExport.ts`（纯 HTML5 Canvas 2x 导出 + 未发布/硬违规强制斜向「草案」水印）、`SupportWardRequestPanel.tsx`、`UserCredentialsModal.tsx`、`web/e2e/s43b-workbench-support-gov.mjs`；升级 `state/draft.ts`（原子可撤销 `swapCells`）、`Workbench.tsx`、`StaffPage.tsx`、`SupportWardAuthTab.tsx`、`RuleGovernancePanel.tsx`、`govOpsHelpers.ts`、`Rules.tsx`。
- **CI 与文档**：`.github/workflows/ci.yml` 在 S42-B 后接入 `S43-A` 与 `S43-B` 两步真实 Chrome E2E；更新 `docs/specs/S43-leave-swap-mobile-auth/{spec,tasks,report}.md`、`docs/specs/README.md` 与 `docs/HANDOFF.md`。

### 硬边界核查（已实测确认）

- **零越界**：历史迁移 `0001`–`0032`、`engine/**`、`web/src/components/RosterGrid.tsx`、`web/src/api/{client,types}.ts`、`web/src/labels.ts`、`pyproject.toml`、`uv.lock`、`package.json`、`package-lock.json` 与 `.claude/worktrees/` 均零改动；零新增 Python / npm 依赖。
- **样式与布局不变量**：`s43a.css`、`s43b.css`、`mobile.css` 均复用 S40 设计变量，**0 条 `backdrop-filter`**、**0 处 AntD `Alert` `borderRadiusLG` 覆盖**；`head_nurse` PC 侧边栏保持 8 项、`nursing_dept` 10 项、顶栏快捷入口 5 项、工作台 `.period-toolbar` 保持 4 个命名分组单行、`#/staff` 对 `head_nurse` 保持无 `staff-admin-tabs` 平铺布局且 `SupportWardAuthTab` 保留 `[data-testid="support-ward-s43-notice"]`（含 `S43` 字样）。
- **文件换行**：全部修改与新增文件经字节级核查为纯 LF（**0 个 CR 字节**）。

---

## 2. 验收标准（AC-01..AC-12）与验证对照表

| 验收标准 | 对应后端 pytest / 前端单测 / 真实 Chrome E2E 证据 | 实测结果 | 边界与说明 |
|---|---|---|---|
| **AC-01** 护士自助请假、安全附件与审批落盘（Cap 1） | `test_s43_leave_swap_mobile_auth.py`（`test_cap1_leave_request_attachments_coverage_privacy_and_h5`）；`s43aHelpers.test.ts`（13 项）；`e2e/s43a-leave-swap-mobile-auth.mjs`（30/30） | 通过 | 验证 `pending_approval` 提交不提前落 `period_request`、PNG/JPEG/PDF 扩展名/MIME/魔数校验与 ≤2 MiB 限制、`attachment`+`nosniff` 下载、跨人/`scheduler_specialist` 隔离、禁休期/底线校验、审批落 `period_request(kind='leave')` + BCC 与既有直录接口兼容 |
| **AC-02** 合规换班同事查询、对方同意与免审批开关（Cap 2） | `test_s43_leave_swap_mobile_auth.py`（`test_cap2_and_cap3_swap_loop_auto_approve_fallback_and_h5_guards`）；`test_s35_*`（4 套件）；`s43aHelpers.test.ts`；`e2e/s43a-leave-swap-mobile-auth.mjs`（30/30） | 通过 | 验证 bound `nurse` 查已发布脱敏合规同事（排除跨区外派/入援）、`require_peer_consent` 默认 `false` 兼容旧测试、`peer-accept`/`peer-decline`、`swap_auto_approve_enabled` 开启后 0 违规无漂移自动落新版本，存在硬违规/跨区变更/漂移时回滚降级 `pending` 并给中文原因 |
| **AC-03** H5 移动管理者审批闭环与 PC 发布隔离（Cap 3） | `test_s43_leave_swap_mobile_auth.py`（`test_cap1_*`、`test_cap2_and_cap3_*`）；`s43aHelpers.test.ts`；`e2e/s43a-leave-swap-mobile-auth.mjs`（30/30）；`e2e/s40-mobile.mjs`（60/60） | 通过 | 验证 `#/mobile`（`390×844`）管理者请假审批、草稿变更审批/驳回与 `dept_head_nurse`/`nursing_dept` 周班表审批；已发布变更批准与 `POST .../publish` 在 H5 下严格返 `403 PUBLISH_PC_ONLY` 且无发布按钮；触控 ≥ 44px、0px 溢出 |
| **AC-04** 工作台直接快捷对调（Cap 4A） | `draft.test.ts`（16 项）；`s43bHelpers.test.ts`（14 项）；`e2e/s43b-workbench-support-gov.mjs`（40/40）；`e2e/s40-ui-polish.mjs`（29/29） | 通过 | `.workbench-view-bar` 入口打开 `QuickSwapModal`，阻断同格/锁定格/外派入援格，确认后单步可撤销 `swapCells` 更新草稿并触发服务端 `/rosters/validate`；`RosterGrid.tsx` 零改动，`.period-toolbar` 保持 4 分组单行 |
| **AC-05** 班表 PNG 图片导出与草案水印（Cap 4B） | `s43bHelpers.test.ts`（14 项）；`e2e/s43b-workbench-support-gov.mjs`（40/40）；`e2e/s40-ui-polish.mjs`（29/29） | 通过 | `.period-toolbar`「输出」分组纯 Canvas 导出 PNG（0 新依赖），校验真实 PNG 文件头魔数与像素非空；未发布/硬违规版强制绘制斜向「草案」水印且文件名含 `-草案.png`，已发布 0 违规版无草案水印 |
| **AC-06** 正式账号密码登录、防爆破与凭据管理（Cap 5） | `test_s43_leave_swap_mobile_auth.py`（`test_cap5_*` 2 项）；`test_auth_errors.py`；`s43aHelpers.test.ts`；`s43bHelpers.test.ts`；`e2e/s43a-leave-swap-mobile-auth.mjs`（30/30）；`e2e/s43b-workbench-support-gov.mjs`（40/40） | 通过 | stdlib `scrypt` 哈希、`POST /auth/login|logout|change-password`、统一 `401 INVALID_CREDENTIALS`、5 次失败 `429 ACCOUNT_LOCKED`、角色分层设密 `GET /admin/users` & `POST /admin/users/{id}/credentials`；`Login.tsx` 默认账号密码登录并零改动兼容既有令牌 E2E |
| **AC-07** 跨病区支援二级申请审批流（Cap 6A） | `test_s43_leave_swap_mobile_auth.py`（`test_cap6_support_ward_requests_two_level_and_atomic_grant`）；`s43bHelpers.test.ts`；`e2e/s43b-workbench-support-gov.mjs`（40/40）；`e2e/s42a-staff-auth.mjs`（44/44） | 通过 | 同大科（`approval_level='department'`）由 `dept_head_nurse`/`nursing_dept` 审批；跨大科（`nursing_dept`）`dept_head_nurse` 返 `403 NURSING_DEPT_APPROVAL_REQUIRED`、仅 `nursing_dept` 可批并原子写入 `staff_support_ward` + 递增双区 `config_version` + BCC；既有直接授权与 S42A 断言零退化 |
| **AC-08** 「上层规则只能加严」治理开关与上层规则锁定（Cap 6B） | `test_s43_leave_swap_mobile_auth.py`（`test_cap6_strict_monotonic_governance_and_upper_rule_lock`）；`test_s29_templates_and_governance.py`；`test_rule_privacy_storage.py`；`govOpsHelpers.test.ts`（14 项）；`s43bHelpers.test.ts`；`e2e/s43b-workbench-support-gov.mjs`（40/40）；`e2e/s29-templates-governance.mjs`（30/30）；`e2e/s42b-gov-ops.mjs`（31/31） | 通过 | 不可下放 `enforce_strict_monotonic` 默认 `false` 保持 S29/S03 兼容；开启后下层放宽参数返 `422 GOVERNANCE_CANNOT_LOOSEN`、收紧或 `null` 继承返 `200`，非 `nursing_dept` 删改 `national`/`hospital` 规则返 `403 UPPER_RULE_LOCKED` 且前端锁定控件 |
| **AC-09** 迁移 `0033`、双层 RLS、预认证红线与 S23 同步 | `test_s43_leave_swap_mobile_auth.py`（`test_0033_*` 2 项）；`test_org_rls.py`；`test_s39_deployment_readiness_audit.py`；`test_upgrade_preflight.py`；`test_upgrade_rehearsal.py`；`test_codex_r{6b,7b,8a,8b}_closure.py` | 通过 | 59 张公共表（5 白名单 + 54 RLS）；`nsched_app` 对 4 张预认证表保持 0 项表写权限；`0033 -> 0032` 空态无损降级与有状态 `ACCESS EXCLUSIVE` 拒绝守卫通过；S23 预检与合成演练同步至头版本 `0033` |
| **AC-10** 后端与前端单元测试覆盖 | 后端 21 个定向 pytest 套件（**206 passed**）+ `ruff` + `pyright`；前端 `npm run typecheck` + Vitest（**16 文件 / 139 passed**）+ `npm run build` | **定向通过；后端全量待 CI** | 全部新增后端与前端单测及 21 个核心回归套件通过；**未在本机运行**全量 905+ API pytest 与 `engine` pytest（见第 5 节） |
| **AC-11** 真实 Chrome 桌面 `1440×900` 与移动 `390×844` 验收 | `e2e/s43a-leave-swap-mobile-auth.mjs`（30/30）；`e2e/s43b-workbench-support-gov.mjs`（40/40）；`e2e/s40-mobile.mjs`（60/60） | 通过 | 统一使用 `chooseOption`；0 console error / 0 pageerror / 0 非预期 4xx/5xx；`1440×900` 与 `390×844` 横向溢出严格 `0px` |
| **AC-12** 既有回归与性能零退化 | 8 套串行真实 Chrome E2E 共 **358/358 通过**（含 `s42a` 44、`s42b` 31、`s29` 30、`s40-ui-polish` 29、`s40-pages` 94、`s40-mobile` 60）；边界与 LF 核查 | **本机专项通过；全量待 CI** | 原断言零修改；`RosterGrid.tsx` 零改动；0 CR 字节；**未在本机运行** `run.mjs`、`s35-requests-mobile-h5.mjs`、`grid-200.mjs` 及全量 `tools/check.ps1`（见第 5 节） |

---

## 3. 实际执行的检查命令与结果

Wave 2 与 Wave 4 验证阶段在最终代码上串行执行了以下检查，全部退出码 0、零浏览器控制台与非预期网络错误：

### 后端检查（`api/`）

| 检查项 | 命令 | 实际结果 |
|---|---|---|
| Ruff 语法与规范检查 | `uv run --offline ruff check . ../tools/dev` | **0 errors** |
| Ruff 格式检查 | `uv run --offline ruff format --check . ../tools/dev` | **279 files already formatted** |
| Pyright 类型检查 | `uv run --offline pyright` | **0 errors, 0 warnings, 0 informations** |
| 定向 API pytest（21 套件） | `uv run --offline pytest`（覆盖 `test_s43_leave_swap_mobile_auth.py`、`test_org_rls.py`、`test_org_authorization.py`、`test_auth_errors.py`、`test_s35_*` ×4、`test_s29_templates_and_governance.py`、`test_rule_privacy_storage.py`、`test_publishing.py`、`test_changes.py`、`test_s31_weekly_approval_publish.py`、`test_s32_joint_solve_auth_audit.py`、`test_s39_deployment_readiness_audit.py`、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py`、`test_codex_r{6b,7b,8a,8b}_closure.py`） | **206 passed, 0 failed**（其中 `test_s43_leave_swap_mobile_auth.py` **8/8 passed**，且 Wave 4 最终态复跑 `8 passed`） |

### 前端静态、单测与构建检查（`web/`）

| 检查项 | 命令 | 实际结果 |
|---|---|---|
| TypeScript 类型检查 | `npm run typecheck` | **0 errors** |
| 前端单元测试（Vitest） | `npm test` | **16 test files passed, 139 tests passed**（含 `s43aHelpers.test.ts` 13、`s43bHelpers.test.ts` 14、`draft.test.ts` 16、`govOpsHelpers.test.ts` 14） |
| 前端生产构建 | `npm run build` | **PASS**（`vite build` 0 错误） |

### 串行真实 Chrome E2E（8/8 套件，共 358 项检查，0 浏览器/网络错误）

| 序号 | 命令 | 实际结果 |
|---|---|---|
| 1 | `node e2e/s43a-leave-swap-mobile-auth.mjs` | **30 passed** |
| 2 | `node e2e/s43b-workbench-support-gov.mjs` | **40 passed** |
| 3 | `node e2e/s42a-staff-auth.mjs` | **44 passed**（原断言零修改） |
| 4 | `node e2e/s42b-gov-ops.mjs` | **31 passed**（原断言零修改） |
| 5 | `node e2e/s29-templates-governance.mjs` | **30 passed**（原断言零修改） |
| 6 | `node e2e/s40-ui-polish.mjs` | **29 passed**（原断言零修改） |
| 7 | `node e2e/s40-pages.mjs` | **94 passed**（原断言零修改） |
| 8 | `node e2e/s40-mobile.mjs` | **60 passed**（原断言零修改） |

### 本次受控专项提交门禁

```powershell
& 'C:\Program Files\Git\bin\bash.exe' tools/commit-checked.sh --mode focused `
  --focus api:tests/test_s43_leave_swap_mobile_auth.py `
  --focus web:e2e/s43a-leave-swap-mobile-auth.mjs `
  --focus web:e2e/s43b-workbench-support-gov.mjs `
  -F 'D:/Temp/nsched-s43-commit-msg.txt'
```

该专项门禁对最终暂存快照统一执行 `git diff --cached --check`、`engine` 与 `api` 静态检查（`ruff check`、`ruff format --check`、`pyright`）、`web` 生产构建与全部 Vitest 单测，以及上述 1 项后端测试套件与 2 项真实 Chrome E2E 套件；实际门禁范围以脚本自动写入提交说明的 `Check-Scope: focused` 与 `Check-Run:` 尾注为准，**不是全量门禁**。

---

## 4. Wave 4 独立验证发现并修复的 6 项缺陷

在 Wave 4 跨栈审查与真实 Chrome 串行实测闭环中，共捕获并当场修复以下 6 项真实缺陷，修复后全部 8 套真实 Chrome E2E 与后端测试 100% 转绿：

1. **`web/src/pages/Login.tsx:206-216`（`s43-fe-portal-auth`）**：AntD v6 `Button` 处于 `loading` 状态时插入加载图标，在一次失败登录后改变了按钮的可访问名称，导致既有令牌 E2E 的 `/^登\s*录$/` 匹配失效；通过显式 `aria-label="登录"` 与延迟 loading 修复。
2. **`web/src/pages/MobilePortal.tsx:729,769`（`s43-fe-portal-auth`）**：H5 周班表审批 `/approve` 与 `/reject` 请求误发 `item.version` 而非 `item.roster_version`；两处均已修正为 `item.roster_version`。
3. **`web/e2e/s43a-leave-swap-mobile-auth.mjs:293-307`（`s43-fe-portal-auth`）**：在请假弹窗 `RangePicker` 内按 `Enter` 提前触发 `<Form>` 提交，导致备注与 PNG 附件未挂载即提交；已调整填写顺序并改用 `Tab` 确认日期。
4. **`web/e2e/s43b-workbench-support-gov.mjs:243,268`（`s43-fe-workbench-gov`）**：远程 Playwright 连接下 `download.path()` 抛错；已改为通过 `download.createReadStream()` 读取下载字节并校验 PNG 魔数与水印像素。
5. **`tools/dev/e2e_env.py:1023-1028`（`s43-backend`）**：S43 种子数据的 `pub_cells` 误用 `"OFF"` 而非 `"休"`，导致 S43 周期出现 9 项硬违规；已修正为 `"休"`。
6. **`tools/dev/e2e_env.py:1016-1085,1222-1234`（`s43-backend`）**：`seed_s43_fixtures` 原本写入演示租户导致病区数超出 9 个而破坏未修改的 `s29-templates-governance.mjs`，且缺少 `solve_input`/`input_id` 导致 `GET .../rosters/1/quality` 非 200；已将 S43 夹具隔离至独立租户（演示租户恢复 9 病区）并补齐 `solve_input`/`input_id` 种子。

---

## 5. 诚实范围边界与未完成项

- **本地仅跑受控专项门禁，非全量门禁**：本次提交使用 `tools/commit-checked.sh --mode focused`，**不是**默认全量门禁（`tools/check.ps1`）。
- **本轮未在本机执行的检查**：`engine` 全量 pytest、`api` 其余全量 pytest（905+ 项中的非定向部分）、`web/e2e/run.mjs`（含 `s35-requests-mobile-h5.mjs` 与 `grid-200.mjs`）以及 WSL `harness/check.sh` 均未在本机重跑；完整 4 套件回归（含新接入 `.github/workflows/ci.yml` 的 `S43-A` 与 `S43-B`）待用户明确批准推送后由 GitHub Actions `Full CI Gate` 覆盖。
- **未推送、未合入 `main`**：全部改动仅保留在本地分支 `agy/s43-leave-swap-mobile-auth`，`origin` 无远程分支、未开 PR、未合入 `main`。
- **明确非目标（Out of Scope）**：外部微信/短信真实推送网关、微信小程序发版、院内 SSO/LDAP 实网联调、AI 规则访谈（S06）与工作台 AI 推演（S09）不在 S43 范围。

---

## 6. 环境清理

- 后端验证临时目录 `D:\Temp\nsched-s43-be` 与 Wave 4 独立验证临时目录 `D:\Temp\nsched-s43-verify` 均已删除。
- 本次受控提交使用的临时目录 `D:\Temp\nsched-s43-commit` 与仓库外提交消息文件 `D:\Temp\nsched-s43-commit-msg.txt` 在提交完成后立即删除。
- 本机无残留 E2E/测试产生的 Chrome、uvicorn、PostgreSQL 或 worker 进程；`.claude/worktrees/` 全程未触碰。
