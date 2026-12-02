// S42-B (AC-06..AC-09, AC-11): Hospital shift templates CRUD/sync/archive,
// multi-level rule governance (campus / department / ward + inherit null reset + dept_head_nurse read-only),
// ward audit events tab (is_manager only + client-side filtering + detail drawer),
// manual BCC private notifications (WriteScope + sent/skipped counts + nurse inbox verification),
// and zero horizontal overflow at 1440x900 and 390x844.
//
// Standalone: `node web/e2e/s42b-gov-ops.mjs`

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";
import { chooseOption, dropdownOf, revealOption, settle } from "./select-option.mjs";

async function signInWithToken(page, token, hash = "#/workbench") {
  const normalized = hash.startsWith("#") ? hash : `#${hash}`;
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
  await page.evaluate(
    ([t, h]) => {
      sessionStorage.setItem("nsched.token", t);
      window.history.replaceState(null, "", `/${h}`);
    },
    [token, normalized],
  );
  await page.reload();
  await page.locator(".ward-select").first().waitFor({ timeout: 15000 });
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
}

async function pickMultiSelectOption(page, selectLocator, optionText) {
  await selectLocator.waitFor({ timeout: 10000 });
  await selectLocator.evaluate((el) => el.scrollIntoView({ block: "center", inline: "nearest" }));
  await settle(selectLocator, "multi-select field");
  await selectLocator.click();
  const dropdown = await dropdownOf(page, selectLocator);
  const option = await revealOption(page, dropdown, optionText);
  await option.click();
  await page.keyboard.press("Escape");
  await dropdown.waitFor({ state: "hidden", timeout: 3000 }).catch(() => undefined);
}

async function assertZeroOverflow(page, label, check) {
  await page
    .waitForFunction(() => !document.querySelector(".page .ant-spin-spinning"), undefined, {
      timeout: 10000,
    })
    .catch(() => undefined);
  await page.evaluate(
    () =>
      Promise.race([
        Promise.all(
          document
            .getAnimations()
            .filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)
            .map((a) => a.finished.catch(() => undefined)),
        ),
        new Promise((resolve) => setTimeout(resolve, 1500)),
      ]),
  );
  const delta = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(delta === 0, `${label}: 0px horizontal overflow (delta=${delta}px)`);
}

export async function verifyS42bGovOps(args) {
  const {
    page,
    baseUrl,
    wardId,
    token,
    nurseToken,
    nursingDeptToken,
    deptHeadNurseToken,
    specialistToken,
    s35,
  } = args;

  assert.ok(nursingDeptToken, "S42-B requires nursingDeptToken");
  assert.ok(deptHeadNurseToken, "S42-B requires deptHeadNurseToken");
  assert.ok(specialistToken, "S42-B requires specialistToken");
  assert.ok(s35?.nurse_b_token, "S42-B requires s35.nurse_b_token");

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  // =========================================================================
  // 1. Desktop 1440x900 — S25/S40 sider invariant + AC-06 Hospital Shift Templates
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, nursingDeptToken, "#/shifts");

  const ndSiderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(ndSiderCount === 10, `S42-B: nursing_dept PC sider keeps 10 items (${ndSiderCount})`);

  await chooseOption(page, ".ward-select", "心内一病区");

  // Default tab is 病区班种; switch to 护理部班种模板
  await page.getByRole("tab", { name: "护理部班种模板" }).click();
  await page.locator('[data-testid="hospital-shift-templates-tab"]').waitFor({ timeout: 10000 });

  // Create template T42 with winter/summer schedule & perf_group
  await page.locator('[data-testid="tmpl-create-btn"]').click();
  const editorModal = page.locator(".shift-template-editor");
  await editorModal.waitFor({ timeout: 5000 });
  await editorModal.locator('[data-testid="tmpl-code-input"]').fill("T42");
  await editorModal.locator('[data-testid="tmpl-name-input"]').fill("全院S42标准班");
  await editorModal.locator('[data-testid="tmpl-summer-switch"]').click();
  await editorModal.locator('[data-testid="tmpl-perf-group-input"]').fill("S42临床组");

  const createRespP = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/hospital-shift-templates") && r.request().method() === "POST",
  );
  await editorModal.getByRole("button", { name: /^保\s*存$/ }).click();
  check((await createRespP).status() === 201, "AC-06: nursing_dept creates hospital shift template T42");
  await editorModal.waitFor({ state: "hidden" });

  const t42Row = page.locator('[data-testid="hospital-shift-templates-table"] .ant-table-row', {
    hasText: "T42",
  });
  await t42Row.waitFor({ timeout: 10000 });
  check(
    (await t42Row.innerText()).includes("全院S42标准班") && (await t42Row.innerText()).includes("v1"),
    "AC-06: newly created template T42 appears in template list",
  );

  // Edit template T42 (expected_version=1, sync_wards=true)
  await page.locator('[data-testid="tmpl-edit-T42"]').click();
  await editorModal.waitFor({ timeout: 5000 });
  await editorModal.locator('[data-testid="tmpl-name-input"]').fill("全院S42标准班V2");
  check(
    await editorModal.locator('[data-testid="tmpl-sync-wards-checkbox"]').isChecked(),
    "AC-06: edit template modal checks sync_wards by default",
  );
  const patchReqP = page.waitForRequest(
    (req) => req.url().includes("/api/v1/hospital-shift-templates/") && req.method() === "PATCH",
  );
  const patchRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/hospital-shift-templates/") && r.request().method() === "PATCH",
  );
  await editorModal.getByRole("button", { name: /^保\s*存$/ }).click();
  const patchBody = JSON.parse((await patchReqP).postData() ?? "{}");
  check(
    patchBody.expected_version === 1 && patchBody.sync_wards === true && (await patchRespP).status() === 200,
    "AC-06: PATCH hospital shift template sends expected_version & sync_wards and succeeds",
  );
  await editorModal.waitFor({ state: "hidden" });
  await t42Row.getByText("全院S42标准班V2").waitFor({ timeout: 10000 });

  // Controlled sync to selected ward (心内一病区)
  await page.locator('[data-testid="tmpl-sync-T42"]').click();
  const syncModal = page.locator(".ant-modal:visible").last();
  await syncModal.waitFor({ timeout: 5000 });
  await syncModal.getByText("仅同步到指定病区").click();
  await pickMultiSelectOption(
    page,
    syncModal.locator('[data-testid="tmpl-sync-wards-select"]'),
    "心内一病区",
  );
  const syncRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/hospital-shift-templates/") && r.url().endsWith("/sync"),
  );
  await syncModal.getByRole("button", { name: /立即同步/ }).click();
  const syncResp = await syncRespP;
  check(syncResp.status() === 200, "AC-06: controlled sync to selected ward succeeds (200)");
  await syncModal.waitFor({ state: "hidden" });
  await page.locator('[data-testid="tmpl-sync-result-alert"]').waitFor({ timeout: 10000 });

  // Verify T42 shows up as locked shift in 病区班种 tab
  await page.getByRole("tab", { name: "病区班种" }).click();
  const syncedWardRow = page
    .getByRole("tabpanel", { name: "病区班种" })
    .locator(".ant-table-row", { hasText: "T42" });
  await syncedWardRow.waitFor({ timeout: 10000 });
  check(
    (await syncedWardRow.innerText()).includes("护理部锁定"),
    "AC-06: synced template T42 appears as 护理部锁定 in ward shift types tab",
  );

  // Check 1440px overflow on template tab before archiving
  await page.getByRole("tab", { name: "护理部班种模板" }).click();
  await page.locator('[data-testid="hospital-shift-templates-tab"]').waitFor({ timeout: 10000 });
  await assertZeroOverflow(page, "AC-11 desktop 1440px #/shifts templates tab", check);

  // Archive T42 and verify show-archived toggle reveals it
  await page.locator('[data-testid="tmpl-archive-T42"]').click();
  const confirmArchiveBtn = page
    .locator(".ant-modal:visible")
    .last()
    .getByRole("button", { name: /^停\s*用$/ });
  await confirmArchiveBtn.waitFor({ timeout: 5000 });
  const archiveRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/hospital-shift-templates/") && r.url().endsWith("/archive"),
  );
  await confirmArchiveBtn.click();
  check((await archiveRespP).status() === 200, "AC-06: nursing_dept archives hospital shift template T42");
  await page.getByText("模板 T42 已停用").waitFor({ timeout: 10000 });

  await page.locator('[data-testid="tmpl-show-archived-switch"]').click();
  await t42Row.getByText("已停用").waitFor({ timeout: 10000 });
  check(true, "AC-06: show-archived toggle reveals archived template T42 with 已停用 tag");

  // Negative RBAC on templates: dept_head_nurse & specialist read-only; nurse zero tab & zero request
  await signInWithToken(page, deptHeadNurseToken, "#/shifts");
  await page.getByRole("tab", { name: "护理部班种模板" }).click();
  await page.locator('[data-testid="tmpl-readonly-banner"]').waitFor({ timeout: 10000 });
  check(
    (await page.locator('[data-testid="tmpl-create-btn"]').count()) === 0 &&
      (await page.locator('[data-testid^="tmpl-sync-"]').count()) === 0,
    "AC-06 RBAC: dept_head_nurse views hospital templates strictly read-only",
  );

  let nurseTemplateCalls = 0;
  const onNurseReq = (req) => {
    if (req.url().includes("/hospital-shift-templates")) nurseTemplateCalls += 1;
  };
  page.on("request", onNurseReq);
  await signInWithToken(page, nurseToken, "#/shifts");
  await page.locator(".ant-table-row").first().waitFor({ timeout: 10000 });
  page.off("request", onNurseReq);
  check(
    (await page.getByRole("tab", { name: "护理部班种模板" }).count()) === 0 && nurseTemplateCalls === 0,
    `AC-06 RBAC: nurse hides templates tab and sends 0 /hospital-shift-templates requests (${nurseTemplateCalls})`,
  );

  // =========================================================================
  // 2. AC-07: Multi-Level Rule Governance (campus / department / ward + null reset + RBAC)
  // =========================================================================
  await signInWithToken(page, nursingDeptToken, "#/rules");
  await chooseOption(page, ".ward-select", "心内一病区");

  const govPanel = page.locator(".governance-panel");
  await govPanel.waitFor({ timeout: 10000 });
  const orgTreeRespP = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/org/tree") && r.request().method() === "GET",
  );
  await govPanel.locator(".ant-collapse-header").click();
  await govPanel.locator('[data-testid="gov-scope-bar"]').waitFor({ timeout: 10000 });
  await orgTreeRespP;

  // Switch to department level
  const deptGovRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/rule-governance/scopes/department/") && r.request().method() === "GET",
  );
  await govPanel.locator('[data-testid="gov-scope-level-radio"]').getByText("大科", { exact: true }).click();
  await deptGovRespP;
  const nodeSelect = govPanel.locator('[data-testid="gov-scope-node-select"]');
  await nodeSelect.waitFor({ timeout: 10000 });
  if (!(await nodeSelect.innerText()).includes("演示大科")) {
    await chooseOption(page, nodeSelect, "演示大科");
  }
  await govPanel.locator('[data-testid="gov-scope-mode-tag"]', { hasText: "当前层级可编辑" }).waitFor({ timeout: 10000 });
  await govPanel.getByRole("spinbutton", { name: "自然月夜班上限" }).waitFor({ timeout: 10000 });

  // Edit monthly_night_max at department level -> save -> verify 本级覆盖 -> reset to inherit (null)
  const deptNightInput = govPanel.getByRole("spinbutton", { name: "自然月夜班上限" });
  await deptNightInput.fill("6");
  const deptSaveRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/rule-governance/scopes/department/") && r.request().method() === "PUT",
  );
  await govPanel.locator('[data-testid="gov-save-btn"]').click();
  check((await deptSaveRespP).status() === 200, "AC-07: nursing_dept saves department-level rule governance");
  await page.getByText("治理开关配置已保存").waitFor({ timeout: 10000 });

  const resetNightBtn = govPanel.locator('[data-testid="gov-reset-monthly_night_max"]');
  await resetNightBtn.waitFor({ timeout: 10000 });
  await resetNightBtn.click();
  const resetReqP = page.waitForRequest(
    (req) => req.url().includes("/api/v1/rule-governance/scopes/department/") && req.method() === "PUT",
  );
  const resetRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/rule-governance/scopes/department/") && r.request().method() === "PUT",
  );
  await govPanel.locator('[data-testid="gov-save-btn"]').click();
  const resetPayload = JSON.parse((await resetReqP).postData() ?? "{}");
  check(
    resetPayload.monthly_night_max === null && (await resetRespP).status() === 200,
    "AC-07: reset-to-inherit submits null for monthly_night_max and restores parent inheritance",
  );

  // Switch to campus level and verify readable + editable
  const campusGovRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/rule-governance/scopes/campus/") && r.request().method() === "GET",
  );
  await govPanel.locator('[data-testid="gov-scope-level-radio"]').getByText("院区", { exact: true }).click();
  await campusGovRespP;
  await govPanel.locator('[data-testid="gov-scope-node-select"]').waitFor({ timeout: 10000 });
  await govPanel.locator('[data-testid="gov-scope-mode-tag"]', { hasText: "当前层级可编辑" }).waitFor({ timeout: 10000 });
  await govPanel.getByRole("spinbutton", { name: "自然月夜班上限" }).waitFor({ timeout: 10000 });
  await assertZeroOverflow(page, "AC-11 desktop 1440px #/rules multi-level governance", check);

  // Negative RBAC: dept_head_nurse is strictly read-only on ward & department governance
  await signInWithToken(page, deptHeadNurseToken, "#/rules");
  await govPanel.waitFor({ timeout: 10000 });
  await govPanel.locator(".ant-collapse-header").click();
  await govPanel.locator('[data-testid="gov-dept-head-readonly-alert"]').waitFor({ timeout: 10000 });
  const dhDeptGovRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/rule-governance/scopes/department/") && r.request().method() === "GET",
  );
  await govPanel.locator('[data-testid="gov-scope-level-radio"]').getByText("大科", { exact: true }).click();
  await dhDeptGovRespP;
  await govPanel.locator('[data-testid="gov-scope-mode-tag"]', { hasText: "当前层级只读" }).waitFor({ timeout: 10000 });
  const dhNightInput = govPanel.getByRole("spinbutton", { name: "自然月夜班上限" });
  await dhNightInput.waitFor({ timeout: 10000 });
  check(
    (await govPanel.locator('[data-testid="gov-save-btn"]').count()) === 0 &&
      (await dhNightInput.isDisabled()),
    "AC-07 RBAC: dept_head_nurse sees department governance strictly read-only with no save button",
  );

  // =========================================================================
  // 3. AC-09: Manual BCC Private Notifications (head_nurse send + nurse inbox + RBAC)
  // =========================================================================
  await signInWithToken(page, token, "#/workbench");
  const headSiderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(headSiderCount === 8, `S42-B: head_nurse PC sider keeps strictly 8 items (${headSiderCount})`);

  await page.locator('[data-testid="notification-bell"]').click();
  await page.locator('[data-testid="notification-drawer"]').waitFor({ timeout: 5000 });
  await page.locator('[data-testid="bcc-send-open-btn"]').click();

  const bccModal = page.locator(".ant-modal:visible").last();
  await bccModal.waitFor({ timeout: 5000 });
  // Wait for active staff to finish loading before clicking select-all
  await page.waitForFunction(
    () => {
      const btn = document.querySelector('[data-testid="bcc-select-all-btn"]');
      return Boolean(btn && !btn.hasAttribute("disabled") && /（[1-9]\d*\s*人）/.test(btn.textContent ?? ""));
    },
    undefined,
    { timeout: 10000 },
  );
  await bccModal.locator('[data-testid="bcc-select-all-btn"]').click();
  await bccModal.locator('[data-testid="bcc-title-input"]').fill("S42排班核对通知");
  await bccModal.locator('[data-testid="bcc-body-input"]').fill("请于今日18点前核对下周班次安排");

  const bccRespP = page.waitForResponse(
    (r) => r.url().includes(`/api/v1/wards/${wardId}/notifications/bcc`) && r.request().method() === "POST",
  );
  await bccModal.getByRole("button", { name: /发送通知/ }).click();
  const bccResp = await bccRespP;
  const bccData = await bccResp.json();
  check(
    bccResp.status() === 201 && bccData.sent_count >= 1 && bccData.skipped_unbound_count >= 1,
    `AC-09: manual BCC sent (sent=${bccData.sent_count}, skipped_unbound=${bccData.skipped_unbound_count})`,
  );
  await bccModal.waitFor({ state: "hidden" });
  const bccResultText = await page.locator('[data-testid="bcc-send-result-alert"]').innerText();
  check(
    bccResultText.includes(`已发送 ${bccData.sent_count} 人`) &&
      bccResultText.includes(`跳过 ${bccData.skipped_unbound_count} 人`),
    "AC-09: drawer feedback alert shows exact sent_count and skipped_unbound_count",
  );

  // Verify bound nurse B receives the BCC message and has NO send button
  await signInWithToken(page, s35.nurse_b_token, "#/workbench");
  await page.locator('[data-testid="notification-bell"]').click();
  await page.locator('[data-testid="notification-drawer"]').waitFor({ timeout: 5000 });
  check(
    (await page.locator('[data-testid="bcc-send-open-btn"]').count()) === 0,
    "AC-09 RBAC: nurse does not see manual BCC send trigger button",
  );
  const nurseInboxItem = page.locator('[data-testid="notification-item"]', {
    hasText: "S42排班核对通知",
  });
  await nurseInboxItem.waitFor({ timeout: 10000 });
  check(
    (await nurseInboxItem.innerText()).includes("请于今日18点前核对下周班次安排"),
    "AC-09: target bound nurse receives private BCC notification in inbox",
  );

  // =========================================================================
  // 4. AC-08: Ward Audit Events Tab (is_manager positive + specialist/nurse negative)
  // =========================================================================
  await signInWithToken(page, token, "#/org-reports");
  await page.getByRole("tab", { name: "病区审计日志" }).click();
  await page.locator('[data-testid="audit-events-tab"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="audit-window-alert"]').waitFor({ timeout: 5000 });

  const bccAuditRow = page.locator('[data-testid="audit-events-table"] .ant-table-row', {
    hasText: "notification.bcc_send",
  });
  await bccAuditRow.first().waitFor({ timeout: 10000 });
  check(true, "AC-08: head_nurse sees ward audit log including recent notification.bcc_send event");

  // Switch limit via chooseOption -> 100
  const audit100RespP = page.waitForResponse(
    (r) => r.url().includes(`/api/v1/wards/${wardId}/audit-events?limit=100`),
  );
  await chooseOption(page, '[data-testid="audit-limit-select"]', "最近 100 条");
  check((await audit100RespP).status() === 200, "AC-08: audit limit selector fetches limit=100");

  // Filter by action via chooseOption & open detail drawer
  await chooseOption(page, '[data-testid="audit-action-select"]', "发送私发通知（notification.bcc_send）");
  await bccAuditRow.first().locator('[data-testid="audit-detail-btn"]').click();
  await page.locator('[data-testid="audit-detail-drawer"]').waitFor({ timeout: 5000 });
  const detailJson = await page.locator('[data-testid="audit-detail-json"]').innerText();
  check(
    detailJson.includes("sent_count") && detailJson.includes("skipped_unbound_count"),
    "AC-08: audit detail drawer renders sanitized JSON detail cleanly",
  );
  await page.locator(".ant-drawer-close:visible").first().click();
  await page.locator('[data-testid="audit-reset-btn"]').click();
  await assertZeroOverflow(page, "AC-11 desktop 1440px #/org-reports audit tab", check);

  // Ensure specialist_user has a ward scope grant (e2e_env seeds specialist in user_ward only)
  const specMeResp = await fetch(`${baseUrl}/api/v1/me`, {
    headers: { Authorization: `Bearer ${specialistToken}` },
  });
  assert.equal(specMeResp.status, 200, "fetch specialist /me before granting ward scope");
  const specMe = await specMeResp.json();
  if (!specMe.wards?.some((w) => w.id === wardId)) {
    const grantResp = await fetch(`${baseUrl}/api/v1/admin/specialist-grants`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${nursingDeptToken}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify({
        user_id: specMe.user.id,
        scopes: [
          {
            scope_level: "ward",
            scope_id: wardId,
            access_mode: "write",
            allow_cross_ward_copy: false,
          },
        ],
      }),
    });
    assert.equal(grantResp.status, 201, `grant specialist ward scope: ${grantResp.status}`);
  }

  // Negative RBAC: scheduler_specialist & nurse never see audit tab and send 0 /audit-events requests
  let forbiddenAuditCalls = 0;
  const onAuditReq = (req) => {
    if (req.url().includes("/audit-events")) forbiddenAuditCalls += 1;
  };
  page.on("request", onAuditReq);

  await signInWithToken(page, specialistToken, "#/org-reports");
  await page.locator('[data-testid="org-reports-page"]').waitFor({ timeout: 10000 });
  check(
    (await page.getByRole("tab", { name: "病区审计日志" }).count()) === 0,
    "AC-08 RBAC: scheduler_specialist does not see 病区审计日志 tab",
  );

  await signInWithToken(page, s35.nurse_b_token, "#/org-reports");
  await page.locator('[data-testid="org-reports-nurse-view"]').waitFor({ timeout: 10000 });
  check(
    (await page.getByRole("tab", { name: "病区审计日志" }).count()) === 0,
    "AC-08 RBAC: nurse does not see 病区审计日志 tab",
  );
  page.off("request", onAuditReq);
  check(
    forbiddenAuditCalls === 0,
    `AC-08 RBAC: specialist & nurse triggered 0 /audit-events requests (${forbiddenAuditCalls})`,
  );

  // =========================================================================
  // 5. Narrow 390x844 Zero Horizontal Overflow Across All S42-B Views
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });

  await signInWithToken(page, nursingDeptToken, "#/shifts");
  await page.getByRole("tab", { name: "护理部班种模板" }).click();
  await page.locator('[data-testid="hospital-shift-templates-tab"]').waitFor({ timeout: 10000 });
  await assertZeroOverflow(page, "AC-11 mobile 390px #/shifts templates tab", check);

  await signInWithToken(page, nursingDeptToken, "#/rules");
  await govPanel.waitFor({ timeout: 10000 });
  await govPanel.locator(".ant-collapse-header").click();
  await govPanel.locator('[data-testid="gov-scope-bar"]').waitFor({ timeout: 10000 });
  await govPanel.locator('[data-testid="gov-scope-level-radio"]').getByText("大科", { exact: true }).click();
  await govPanel.locator('[data-testid="gov-scope-node-select"]').waitFor({ timeout: 10000 });
  await assertZeroOverflow(page, "AC-11 mobile 390px #/rules multi-level governance", check);

  await signInWithToken(page, token, "#/org-reports");
  await page.getByRole("tab", { name: "病区审计日志" }).click();
  await page.locator('[data-testid="audit-events-tab"]').waitFor({ timeout: 10000 });
  await assertZeroOverflow(page, "AC-11 mobile 390px #/org-reports audit tab", check);

  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

const isMain =
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isMain) {
  await runBrowserAcceptance(verifyS42bGovOps, { withWorker: false });
}
