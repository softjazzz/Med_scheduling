# S43 任务清单（Tasks）

每完成一项勾选 `[x]`，并核对对应验收标准编号（AC-01 ~ AC-12）。严禁跳过测试或放宽既有断言。

---

## Wave 1 — 规格与架构设计（`s43-spec-architect`）

- [x] **T1.1** 审读既有后端/前端/E2E 源码与迁移 `0032`，输出 `docs/specs/S43-leave-swap-mobile-auth/spec.md`、`plan.md`、`tasks.md` 并登记 `docs/specs/README.md`（纯 LF，覆盖 AC-01 ~ AC-12）

---

## Wave 2 — 后端迁移、核心域服务、路由与 API 测试（`s43-backend`）

- [x] **T2.1 迁移 `0033` 与双层 RLS / 降级守卫**（AC-09）
  - 编写 `api/src/nsched_api/migrations/versions/0033_s43_leave_swap_mobile_auth.py`（`down_revision = "0032"`）：新增 `leave_request`、`support_ward_request` 两张 RLS 业务表（全库 59 张公共表 = 5 张非 RLS 白名单 + 54 张 RLS 业务表），扩展 `app_user`、`ward`、`schedule_change_request`、`rule_governance_switch`、`staff_support_ward`、`bcc_notification`，编写 5 个认证 `SECURITY DEFINER` 函数 + 只读 `tenant_ward_directory()`（均设 `search_path = pg_catalog, public`、`REVOKE ALL FROM PUBLIC`，`nsched_app` 对 `app_user`/`api_token` 保持 0 项表级写权限）与护士防篡改触发器，实现 `0033 -> 0032` `ACCESS EXCLUSIVE` 空态无损与有状态拒绝守卫。
  - 同步 `upgrade_preflight.py`、`tools/dev/upgrade_rehearsal.py`、`api/tests/conftest.py`、`test_s39_deployment_readiness_audit.py`、`test_upgrade_preflight.py`、`test_upgrade_rehearsal.py`、`test_codex_r7b_closure.py`、`test_codex_r8b_closure.py`。
  - 在 `api/tests/test_s43_leave_swap_mobile_auth.py`（`test_0033_clean_downgrade_and_stateful_refusal`、`test_0033_pre_auth_zero_write_and_nurse_anti_tamper_triggers`）验证 59 表结构、预认证表 0 写权限、防篡改触发器与 `0033 <-> 0032` 升降级。

- [x] **T2.2 Cap 5 正式账号密码登录与凭据管理**（AC-06）
  - 新增 `api/src/nsched_api/passwords.py`（纯标准库 `hashlib.scrypt` + 强度校验）与 `api/src/nsched_api/routes/auth.py`，在 `app.py` 注册路由，扩展 `admin.py` 与 `routes/me.py`（返回 `user.username`）。
  - 实现 `POST /auth/login`（统一 `401 INVALID_CREDENTIALS` + 5 次失败 15 分钟锁定 `429 ACCOUNT_LOCKED`）、`POST /auth/logout`、`POST /auth/change-password`、`GET /admin/users`、`POST /admin/users/{user_id}/credentials`。
  - 在 `api/tests/test_s43_leave_swap_mobile_auth.py`（`test_cap5_password_login_lockout_logout_and_change_password`、`test_cap5_admin_users_and_role_scoped_credentials`）覆盖登录/登出/改密/暴力锁定/防枚举/层级设密/重名 409。

- [x] **T2.3 Cap 1 护士自助请假与安全附件审批流**（AC-01、AC-03）
  - 新增 `api/src/nsched_api/domain/leave_requests.py` 与 `api/src/nsched_api/routes/leave_requests.py`，在 `app.py` 注册路由，扩展 `domain/notifications.py` 发送 `leave_request_approved`/`rejected` BCC。
  - 实现 JSON + `multipart/form-data` 提交（PNG/JPEG/PDF 扩展名/MIME/魔数校验 ≤ 2 MiB）、安全附件下载（`attachment` + `nosniff` + 隐私隔离）、护士撤回、管理者审批通过（`enforce_leave_coverage_rules` → 写 `period_request(kind='leave')` + `bump_period_requests_version` + BCC，支持 H5 通道）与驳回。
  - 在 `api/tests/test_s43_leave_swap_mobile_auth.py`（`test_cap1_leave_request_attachments_coverage_privacy_and_h5`）覆盖全流程、附件类型/大小/魔数拦截、禁休期/底线拦截、隐私隔绝与旧直录接口兼容。

- [x] **T2.4 Cap 2 换班闭环（合规同事、对方同意、病区免审批开关）**（AC-02、AC-03）
  - 扩展 `domain/wards.py`、`routes/wards.py`（`PATCH /wards/{wid}/swap-settings` + `ward_summary.swap_auto_approve_enabled`）。
  - 扩展 `routes/publishing.py`、`domain/publishing.py` 与 `domain/changes.py`：开放 `GET .../swap-candidates` 给已绑定 `nurse`（仅已发布班表、脱敏且排除跨区外派/入援槽位）。
  - 扩展 `routes/change_requests.py`、`domain/change_requests.py`、`domain/work_hours.py`、`domain/notifications.py`：`require_peer_consent` 可选开关、`peer-accept`（含受控 `worker` 免审批自动落盘或硬规则违规/跨区变更/版本漂移回滚降级 `pending`）、`peer-decline`、`pending_peer` 撤回与 H5 `403 PUBLISH_PC_ONLY` 守卫。
  - 在 `api/tests/test_s43_leave_swap_mobile_auth.py`（`test_cap2_and_cap3_swap_loop_auto_approve_fallback_and_h5_guards`）覆盖合规同事脱敏查询、对方拒绝、对方同意→人工审批、开启免审批自动生效、违规/漂移回退 `pending`、H5 周审批与 PC-only 拦截及既有 S35/R2A 兼容。

- [x] **T2.5 Cap 6 跨病区支援二级审批与「上层规则只能加严」**（AC-07、AC-08）
  - 新增 `api/src/nsched_api/domain/support_requests.py` 与 `api/src/nsched_api/routes/support_requests.py`，注册至 `app.py`，扩展 `domain/notifications.py`。
  - 扩展 `domain/rule_governance.py`、`routes/rule_governance.py`（`enforce_strict_monotonic` 不可下放开关 + `422 GOVERNANCE_CANNOT_LOOSEN` + `strict_monotonic_enforced`/`strict_bounds` 输出）与 `domain/rules.py`、`routes/rule_sets.py`（开启时非 `nursing_dept` 删改 `national`/`hospital` 规则返 `403 UPPER_RULE_LOCKED`）。
  - 在 `api/tests/test_s43_leave_swap_mobile_auth.py`（`test_cap6_support_ward_requests_two_level_and_atomic_grant`、`test_cap6_strict_monotonic_governance_and_upper_rule_lock`）覆盖同大科/跨大科二级审批、越权 `403 NURSING_DEPT_APPROVAL_REQUIRED`、原子插入 `staff_support_ward`、单调加严放宽拦截与上层规则锁定。

- [x] **T2.6 E2E 合成种子同步与定向后端回归**（AC-09、AC-10）
  - 更新 `tools/dev/e2e_env.py` 为演示账号配置合成 `username`/`password` 并隔离独立 S43 租户拓扑（Wave 4 修复 `pub_cells` `"休"` 班种、独立租户隔离恢复演示租户 9 病区以及 `solve_input`/`input_id` 补齐）。
  - 后端静态检查（`ruff check` 0 错、`ruff format --check` 279 文件、`pyright` 0 错 0 警）与 21 个定向 pytest 套件 **206 passed, 0 failed**（含 `test_s43_leave_swap_mobile_auth.py` 8/8 与 `test_upgrade_rehearsal.py`）。

---

## Wave 3A — 前端门户、认证、请假、换班与 H5 审批（`s43-fe-portal-auth`）

- [x] **T3A.1 类型、纯逻辑辅助与 Vitest 单测**（AC-10）
  - 新增 `web/src/api/s43aTypes.ts`、`web/src/components/s43aHelpers.ts`、`web/src/components/s43a.css` 与 `web/src/components/__tests__/s43aHelpers.test.ts`（13/13 通过）。

- [x] **T3A.2 正式账号密码登录（兼令牌零改动兼容）与本人改密**（AC-06）
  - 升级 `web/src/pages/Login.tsx`（默认账号密码登录 + `Segmented` 切换 + 可见 `nst_...` 令牌框 + 唯一「登录」按钮；Wave 4 修复 AntD v6 按钮 loading 态导致可访问名变化的问题）。
  - 新增 `web/src/components/ChangePasswordModal.tsx`，在 `web/src/App.tsx` 顶栏接入本人修改密码入口与 `POST /auth/logout`（严守侧边栏 8/10 项与快捷入口 5 项不变）。

- [x] **T3A.3 护士自助请假页签与换班闭环升级**（AC-01、AC-02）
  - 新增 `web/src/components/LeaveRequestsTab.tsx` 并挂载到 `web/src/pages/Requests.tsx`（默认首标签「请假与意愿」100% 保持原契约）。
  - 升级 `web/src/components/ChangeRequestsTab.tsx`：接入合规换班同事选择器、对方同意/拒绝操作、病区 `swap_auto_approve_enabled` 开关与自动审批标识。

- [x] **T3A.4 移动 H5 换班与管理者审批闭环**（AC-02、AC-03）
  - 升级 `web/src/pages/MobilePortal.tsx` 与 `web/src/mobile.css`：护士端新增自助请假、换班发起与对方同意/拒绝；管理端新增「待办审批」卡片（请假审批、草稿变更审批/驳回、周班表审批/驳回，**严格隐藏发布按钮**，全部控件 ≥ 44px、390px 0px 溢出；Wave 4 修复周班表审批请求发送 `item.roster_version`）。

- [x] **T3A.5 S43A 真实 Chrome 端到端验收**（AC-11、AC-12）
  - 新增 `web/e2e/s43a-leave-swap-mobile-auth.mjs`（使用 `chooseOption`；Wave 4 修复 `RangePicker` 填值顺序与 `Tab` 确认），**30/30 通过**，桌面 `1440×900` + 移动 `390×844` 零报错零溢出。

---

## Wave 3B — 前端工作台快调、PNG 导出、跨区支援二级审批与规则加严（`s43-fe-workbench-gov`）

- [x] **T3B.1 类型、草稿对调状态、纯逻辑辅助与 Vitest 单测**（AC-04、AC-05、AC-10）
  - 新增 `web/src/api/s43bTypes.ts`、`web/src/components/s43bHelpers.ts`、`web/src/components/s43b.css`；在 `web/src/state/draft.ts` 增加原子可撤销 `swapCells`；新增 `web/src/components/__tests__/s43bHelpers.test.ts`（14/14 通过，合 `draft.test.ts` 16/16 与 `govOpsHelpers.test.ts` 14/14 均通过）。

- [x] **T3B.2 工作台直接快捷对调与 Canvas PNG 图片导出**（AC-04、AC-05）
  - 新增 `web/src/components/QuickSwapModal.tsx` 与 `web/src/components/rosterPngExport.ts`（纯 Canvas 渲染 + 草案强制斜向水印，0 新增 npm 依赖）。
  - 在 `web/src/pages/Workbench.tsx` 的 `.workbench-view-bar` 接入「快捷对调」、在 `.period-toolbar`「输出」分组接入「导出图片」（`RosterGrid.tsx` 零改动，严守 S40 AC-03 4 分组单行规范）。

- [x] **T3B.3 跨病区支援二级审批界面与管理员设密弹窗**（AC-06、AC-07）
  - 新增 `web/src/components/SupportWardRequestPanel.tsx` 与 `web/src/components/UserCredentialsModal.tsx`。
  - 升级 `web/src/components/SupportWardAuthTab.tsx`（保留 `support-ward-s43-notice` 含 `S43` 与直接授权表）及 `web/src/pages/StaffPage.tsx`（`head_nurse` 保持无 `staff-admin-tabs` 平铺布局 + 抽屉发起跨区支援 + 管理员账号设密入口）。

- [x] **T3B.4 「上层规则只能加严」治理面板与规则页锁定标识**（AC-08）
  - 升级 `web/src/components/RuleGovernancePanel.tsx`、`web/src/components/govOpsHelpers.ts` 与 `web/src/pages/Rules.tsx`（对接 `PUT /rule-governance/scopes/{level}/{id}` 与 `enforce_strict_monotonic`/`strict_bounds`，锁定非 `nursing_dept` 删改 `national`/`hospital` 规则）。

- [x] **T3B.5 S43B 真实 Chrome 端到端验收**（AC-11、AC-12）
  - 新增 `web/e2e/s43b-workbench-support-gov.mjs`（使用 `chooseOption`；Wave 4 改用 `download.createReadStream()` 兼容远程 Playwright），**40/40 通过**，覆盖工作台快调、PNG 草案/正式导出、同科/跨科支援二级审批、上层规则加严与双端 0px 溢出。

---

## Wave 4 — 独立验证、CI 接入与收口（`s43-verifier` / `s43-closer`）

- [x] **T4.1 专项验证、CI 接入、文档收口与受控专项提交（本地完成，非全量门禁）**（AC-01..AC-12 本地专项部分）
  - 后端：`ruff check` 0 错、`ruff format --check` 279 文件、`pyright` 0 错 0 警、21 个定向 pytest 套件 **206 passed**（含 `test_s43_leave_swap_mobile_auth.py` 8/8 与 `test_upgrade_rehearsal.py`）。
  - 前端：`npm run typecheck` 0 错、Vitest **16 文件 / 139 项通过**、`npm run build` 通过；8 套串行真实 Chrome E2E 共 **358 项通过**（`s43a` 30、`s43b` 40、`s42a` 44、`s42b` 31、`s29` 30、`s40-ui-polish` 29、`s40-pages` 94、`s40-mobile` 60，0 控制台/网络错误）。
  - 修复 Wave 4 发现的全部 6 项缺陷并复测 100% 转绿；将 `S43-A`、`S43-B` 接入 `.github/workflows/ci.yml`；完成 `report.md`、`docs/specs/README.md`、`docs/HANDOFF.md` 更新与纯 LF（0 CR）核查；以 `tools/commit-checked.sh --mode focused` 受控本地提交（未推送、未合并），确认临时目录与进程清理完毕。

- [ ] **T4.2 推送后云端 4 套件完整 CI / 全量回归复核（待用户批准推送）**（AC-10、AC-12 剩余全量回归）
  - 在用户明确批准推送分支 `agy/s43-leave-swap-mobile-auth` 后，由 GitHub Actions `Full CI Gate`（`engine`、`api` 全量 905+ pytest、`web` 含 `run.mjs`/`grid-200.mjs`/`s35`/`s42a`/`s42b`/`s43a`/`s43b`、`harness`）完成最终全量收口。
