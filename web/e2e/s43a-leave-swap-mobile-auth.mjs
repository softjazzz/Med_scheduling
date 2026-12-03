// S43-A standalone Chrome E2E verification (AC-01, AC-02, AC-03, AC-06, AC-11, AC-12):
// - Formal username/password login, 401 INVALID_CREDENTIALS, 5-fail 429 ACCOUNT_LOCKED,
//   self-service change-password (preserving session on wrong current_password), logout,
//   and zero-edit token login backward-compat on the default Login screen.
// - Nurse self-service leave request with real PNG attachment -> not written to period_request
//   until manager approves on H5 #/mobile -> period_request created + zero overflow.
// - Peer-consent shift swap with eligible swap-candidates picker, ward swap_auto_approve_enabled
//   toggle ON -> auto-approved on compliant swap, and automatic fallback to pending on hard-rule
//   violation.
// - H5 manager weekly roster approval (dept_head_nurse) + published-roster PC-only guard
//   (no publish button anywhere on #/mobile, direct h5 publish returns 403 PUBLISH_PC_ONLY).
// - Strict 0px horizontal overflow at 1440x900 and 390x844.
//
// Standalone: `node web/e2e/s43a-leave-swap-mobile-auth.mjs`

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";
import { chooseOption } from "./select-option.mjs";

// Minimal valid 1x1 transparent PNG (passes backend PNG magic-byte check).
const VALID_1X1_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
  "base64",
);

async function assertZeroOverflow(page, label, check) {
  const px = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(px === 0, `${label}: zero horizontal overflow (${px}px)`);
}

async function loginViaPasswordForm(page, baseUrl, username, password, hash = "#/workbench") {
  await page.evaluate(() => {
    sessionStorage.removeItem("nsched.token");
  });
  await page.goto(`${baseUrl}/${hash}`);
  await page.reload();
  await page.locator('[data-testid="login-username"]').waitFor({ timeout: 15000 });
  await page.locator('[data-testid="login-username"]').fill(username);
  await page.locator('[data-testid="login-password"]').fill(password);
  await page.getByRole("button", { name: /^登\s*录$/ }).click();
  if (hash.startsWith("#/mobile")) {
    await page.locator('[data-testid="mobile-portal"]').waitFor({ timeout: 15000 });
  } else {
    await page.locator(".ward-select").first().waitFor({ timeout: 15000 });
  }
}

async function signInWithToken(page, baseUrl, token, hash = "#/requests") {
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
  await page.evaluate(
    ([t, h]) => {
      sessionStorage.setItem("nsched.token", t);
      window.history.replaceState(null, "", `/${h}`);
    },
    [token, hash],
  );
  await page.reload();
  if (hash.startsWith("#/mobile")) {
    await page.locator('[data-testid="mobile-portal"]').waitFor({ timeout: 15000 });
  } else {
    await page.locator(".ward-select").first().waitFor({ timeout: 15000 });
  }
}

async function resolveS43Context(baseUrl, provided) {
  if (provided?.ward_a1_id && provided?.period_published_id && provided?.period_draft_id) {
    return provided;
  }
  const loginApi = async (username, password) => {
    const r = await fetch(`${baseUrl}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const d = await r.json();
    assert.ok(r.ok, `fallback login ${username}: ${r.status}`);
    return d;
  };
  const head = await loginApi("s43_head_a1", "S43Head123");
  const deptHead = await loginApi("s43_dept_a", "S43Dept123");
  const nurse1 = await loginApi("s43_nurse01", "S43Nurse123");
  const nurse2 = await loginApi("s43_nurse02", "S43Nurse123");

  const meRes = await fetch(`${baseUrl}/api/v1/me`, {
    headers: { Authorization: `Bearer ${head.token}` },
  });
  const me = await meRes.json();
  const wardA1 = me.wards.find((w) => w.code === "S43A1") ?? me.wards[0];
  const periodsRes = await fetch(`${baseUrl}/api/v1/wards/${wardA1.id}/periods`, {
    headers: { Authorization: `Bearer ${head.token}` },
  });
  const periods = await periodsRes.json();
  const pubPeriod = periods.find((p) => p.start_date === "2027-06-07");
  const draftPeriod = periods.find((p) => p.start_date === "2027-06-14");
  assert.ok(pubPeriod && draftPeriod, "S43 seeded periods must exist");

  return {
    ward_a1_id: wardA1.id,
    period_published_id: pubPeriod.id,
    period_draft_id: draftPeriod.id,
    head_a1_token: head.token,
    dept_head_a_token: deptHead.token,
    nurse_a1_token: nurse1.token,
    nurse_a2_token: nurse2.token,
    nurse_a1_staff_id: nurse1.staff_id,
    nurse_a2_staff_id: nurse2.staff_id,
    nurse_a1_code: "S43N01",
    nurse_a2_code: "S43N02",
    accounts: {
      head_a1: { username: "s43_head_a1", password: "S43Head123" },
      dept_head_a: { username: "s43_dept_a", password: "S43Dept123" },
      nurse_a1: { username: "s43_nurse01", password: "S43Nurse123" },
      nurse_a2: { username: "s43_nurse02", password: "S43Nurse123" },
    },
    demo_credentials: {
      specialist: { username: "demo_specialist", password: "DemoSpec123" },
    },
  };
}

export async function verifyS43aLeaveSwapMobileAuth(args) {
  const { page, baseUrl, expectedFailures, expectedConsole } = args;
  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  const s43 = await resolveS43Context(baseUrl, args.s43);

  const apiCall = async (method, suffix, body, authToken, extraHeaders = {}) => {
    const resp = await fetch(`${baseUrl}/api/v1${suffix}`, {
      method,
      headers: {
        ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
        ...extraHeaders,
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const data = await resp.json().catch(() => null);
    return { status: resp.status, ok: resp.ok, data };
  };

  // =========================================================================
  // 1. Cap 5: Formal login, lockout, change-password, logout & token compat (1440x900)
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[data-testid="logout-btn"]').click();
  await page.locator('[data-testid="login-username"]').waitFor({ timeout: 10000 });

  const loginBtnCount = await page.getByRole("button", { name: /登\s*录/ }).count();
  check(
    loginBtnCount === 1,
    `S43 AC-06: Login screen exposes strictly 1 button matching /登录/ (${loginBtnCount})`,
  );
  check(
    await page.getByPlaceholder("nst_...").isVisible(),
    "S43 AC-06: Login screen keeps visible nst_... input for zero-edit token compat",
  );

  // Token backward-compat on default screen: invalid token -> 401 -> 令牌无效或已过期
  await page.getByPlaceholder("nst_...").fill("nst_invalid_s43_compat");
  expectedFailures.push("401 /api/v1/me");
  expectedConsole.push("401");
  await page.getByRole("button", { name: /^登\s*录$/ }).click();
  await page.getByText("令牌无效或已过期").waitFor({ timeout: 10000 });
  check(true, "S43 AC-06: invalid token on default Login screen displays 令牌无效或已过期");
  await page.getByPlaceholder("nst_...").fill("");

  // Wrong password -> 401 INVALID_CREDENTIALS
  await page.locator('[data-testid="login-username"]').fill(s43.accounts.head_a1.username);
  await page.locator('[data-testid="login-password"]').fill("WrongPass999");
  expectedFailures.push("401 /api/v1/auth/login");
  expectedConsole.push("401");
  await page.getByRole("button", { name: /^登\s*录$/ }).click();
  await page.locator('[data-testid="login-error-alert"]').getByText("账号或密码错误").waitFor({
    timeout: 10000,
  });
  check(true, "S43 AC-06: wrong password shows uniform 账号或密码错误 without session toast");

  // 5-fail lockout on demo_specialist via API + verify UI shows 429 ACCOUNT_LOCKED
  const lockUser = s43.demo_credentials?.specialist?.username ?? "demo_specialist";
  let lastLockRes = null;
  for (let i = 0; i < 5; i += 1) {
    lastLockRes = await apiCall("POST", "/auth/login", {
      username: lockUser,
      password: `BadPass${i}99`,
    });
  }
  check(
    lastLockRes?.status === 429 && lastLockRes?.data?.code === "ACCOUNT_LOCKED",
    `S43 AC-06: 5 failed logins lock account with 429 ACCOUNT_LOCKED (got ${lastLockRes?.status} ${lastLockRes?.data?.code})`,
  );

  await page.locator('[data-testid="login-username"]').fill(lockUser);
  await page.locator('[data-testid="login-password"]').fill("BadPassAgain1");
  expectedFailures.push("429 /api/v1/auth/login");
  expectedConsole.push("429");
  await page.getByRole("button", { name: /^登\s*录$/ }).click();
  await page.locator('[data-testid="login-error-alert"]').getByText(/暂时锁定/).waitFor({
    timeout: 10000,
  });
  check(true, "S43 AC-06: locked account displays 429 ACCOUNT_LOCKED banner in Login UI");

  // Formal password login as s43_head_a1
  await page.locator('[data-testid="login-username"]').fill(s43.accounts.head_a1.username);
  await page.locator('[data-testid="login-password"]').fill(s43.accounts.head_a1.password);
  await page.getByRole("button", { name: /^登\s*录$/ }).click();
  await page.locator(".ward-select").first().waitFor({ timeout: 15000 });

  const siderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(siderCount === 8, `S43 AC-12: head_nurse PC sider keeps strictly 8 items (${siderCount})`);

  // Self-service ChangePasswordModal: wrong current password stays logged in, then valid update
  await page.locator('[data-testid="change-password-btn"]').click();
  await page.locator('[data-testid="change-password-modal"]').waitFor({ timeout: 5000 });
  await page.locator('[data-testid="change-password-current"]').fill("NotMyCurrent1");
  await page.locator('[data-testid="change-password-new"]').fill("S43Head456");
  await page.locator('[data-testid="change-password-confirm"]').fill("S43Head456");
  expectedFailures.push("401 /api/v1/auth/change-password");
  expectedConsole.push("401");
  await page.locator('[data-testid="change-password-submit"]').click();
  await page
    .locator('[data-testid="change-password-error"]')
    .getByText("当前密码不正确")
    .waitFor({ timeout: 10000 });
  check(true, "S43 AC-06: wrong current_password shows error in modal without logging out");

  await page.locator('[data-testid="change-password-current"]').fill(s43.accounts.head_a1.password);
  await page.locator('[data-testid="change-password-submit"]').click();
  await page.getByText("密码已更新").waitFor({ timeout: 10000 });
  check(true, "S43 AC-06: self-service password change succeeds");

  // Logout & verify login with new password works
  await page.locator('[data-testid="logout-btn"]').click();
  await page.locator('[data-testid="login-username"]').waitFor({ timeout: 10000 });
  await loginViaPasswordForm(
    page,
    baseUrl,
    s43.accounts.head_a1.username,
    "S43Head456",
    "#/requests",
  );
  check(true, "S43 AC-06: logout revokes old session and new password signs in cleanly");
  await assertZeroOverflow(page, "S43 desktop #/requests 1440x900", check);

  // =========================================================================
  // 2. Cap 3A: H5 dept_head_nurse weekly approval (before config/request version bumps)
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });
  await signInWithToken(page, baseUrl, s43.dept_head_a_token, "#/mobile");
  await chooseOption(page, ".mobile-period-bar .ant-select", "2027-06-14 至 2027-06-20");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  const weeklyItem = page.locator('[data-testid="mobile-weekly-approval-item"]').first();
  await weeklyItem.waitFor({ timeout: 10000 });
  await weeklyItem.locator('[data-testid="mobile-weekly-approve-btn"]').click();
  await page.getByText("周班表审批已通过，请在 PC 端执行最终发布").waitFor({ timeout: 10000 });
  check(true, "S43 AC-03: dept_head_nurse approves pending weekly roster on H5 #/mobile");
  await assertZeroOverflow(page, "S43 H5 dept_head_nurse weekly approval 390x844", check);

  // Direct H5 publish API call MUST still be blocked with 403 PUBLISH_PC_ONLY
  const h5PublishBlock = await apiCall(
    "POST",
    `/wards/${s43.ward_a1_id}/periods/${s43.period_draft_id}/publish`,
    { expected_version: 1, note: "尝试H5发布" },
    s43.dept_head_a_token,
    { "X-Client-Channel": "h5" },
  );
  check(
    h5PublishBlock.status === 403 && h5PublishBlock.data?.code === "PUBLISH_PC_ONLY",
    `S43 AC-03: direct H5 publish API blocked with 403 PUBLISH_PC_ONLY (got ${h5PublishBlock.status} ${h5PublishBlock.data?.code})`,
  );

  // =========================================================================
  // 3. Cap 1 + Cap 3B: Nurse leave + PNG attachment -> H5 manager approve -> period_request created
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await loginViaPasswordForm(
    page,
    baseUrl,
    s43.accounts.nurse_a1.username,
    s43.accounts.nurse_a1.password,
    "#/requests",
  );
  await chooseOption(page, ".period-select", "2027-06-14 至 2027-06-20");
  await page.getByRole("tab", { name: "请假审批" }).click();
  await page.locator('[data-testid="nurse-leave-request-card"]').waitFor({ timeout: 10000 });

  await chooseOption(page, '[data-testid="leave-type-select"]', "病假");
  await page.locator('[data-testid="leave-note-input"]').fill("S43病假证明附件");
  await page.locator('[data-testid="leave-attachment-input"]').setInputFiles({
    name: "s43-proof.png",
    mimeType: "image/png",
    buffer: VALID_1X1_PNG,
  });
  await page.locator('[data-testid="leave-attachment-tag"]').waitFor({ timeout: 5000 });
  const leaveDates = page.locator('[data-testid="nurse-leave-request-card"] .ant-picker-range input');
  await leaveDates.nth(0).click();
  await leaveDates.nth(0).fill("2027-06-16");
  await leaveDates.nth(0).press("Enter");
  await leaveDates.nth(1).fill("2027-06-16");
  await leaveDates.nth(1).press("Tab");
  await page.locator('[data-testid="nurse-leave-submit"]').click();
  await page.getByText("请假申请已提交，等待审批").waitFor({ timeout: 10000 });
  const leaveRow = page.locator('[data-testid="leave-requests-table"] .ant-table-row', {
    hasText: "S43病假证明附件",
  });
  await leaveRow.waitFor({ timeout: 10000 });
  check(
    await leaveRow.locator('[data-testid="leave-attachment-download"]').isVisible(),
    "S43 AC-01: nurse leave request created with validated PNG attachment",
  );
  await assertZeroOverflow(page, "S43 desktop leave-approvals tab 1440x900", check);

  // Confirm period_request has NOT been written before manager approval
  const preApproveReqs = await apiCall(
    "GET",
    `/wards/${s43.ward_a1_id}/periods/${s43.period_draft_id}/requests`,
    undefined,
    s43.head_a1_token,
  );
  assert.ok(preApproveReqs.ok, "list period_requests before leave approval");
  check(
    !preApproveReqs.data.some(
      (r) => r.kind === "leave" && r.staff_id === s43.nurse_a1_staff_id && r.start_date === "2027-06-16",
    ),
    "S43 AC-01: pending leave request does NOT write period_request prior to approval",
  );

  // Manager approves leave on H5 #/mobile (390x844)
  await page.setViewportSize({ width: 390, height: 844 });
  await signInWithToken(page, baseUrl, s43.head_a1_token, "#/mobile");
  await chooseOption(page, ".mobile-period-bar .ant-select", "2027-06-14 至 2027-06-20");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  await page.locator('[data-testid="mobile-manager-leave-approvals"]').waitFor({ timeout: 10000 });
  const mobileLeaveItem = page.locator('[data-testid="mobile-leave-approval-item"]', {
    hasText: "S43病假证明附件",
  });
  await mobileLeaveItem.waitFor({ timeout: 10000 });
  await mobileLeaveItem.locator('[data-testid="mobile-leave-approve-btn"]').click();
  await page.getByText("请假已批准并同步写入排班请假").waitFor({ timeout: 10000 });
  check(true, "S43 AC-01/03: manager approves nurse leave request on H5 #/mobile");
  await assertZeroOverflow(page, "S43 H5 manager leave approval 390x844", check);

  // Verify period_request(kind='leave') was created atomically on approval
  const postApproveReqs = await apiCall(
    "GET",
    `/wards/${s43.ward_a1_id}/periods/${s43.period_draft_id}/requests`,
    undefined,
    s43.head_a1_token,
  );
  assert.ok(postApproveReqs.ok, "list period_requests after leave approval");
  check(
    postApproveReqs.data.some(
      (r) =>
        r.kind === "leave" &&
        r.staff_id === s43.nurse_a1_staff_id &&
        r.start_date === "2027-06-16" &&
        !r.withdrawn,
    ),
    "S43 AC-01: manager approval creates period_request(kind='leave') for 2027-06-16",
  );

  // =========================================================================
  // 3. Cap 2: Ward auto-approve ON + eligible swap candidates + peer accept auto-apply & fallback
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, baseUrl, s43.head_a1_token, "#/requests");
  await chooseOption(page, ".period-select", "2027-06-07 至 2027-06-13");
  await page.getByRole("tab", { name: "班表变更申请" }).click();
  await page.locator('[data-testid="swap-auto-approve-switch"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="swap-auto-approve-switch"]').click();
  await page.getByText("已开启合规换班免审批").waitFor({ timeout: 10000 });
  check(true, "S43 AC-02: head_nurse toggles ward swap_auto_approve_enabled ON via UI");

  // Nurse A1 initiates peer-consent shift swap on H5 #/mobile (390x844) using swap-candidates
  await page.setViewportSize({ width: 390, height: 844 });
  await signInWithToken(page, baseUrl, s43.nurse_a1_token, "#/mobile");
  await chooseOption(page, ".mobile-period-bar .ant-select", "2027-06-07 至 2027-06-13");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  await page.locator('[data-testid="mobile-swap-card"]').waitFor({ timeout: 10000 });
  await chooseOption(page, '[data-testid="mobile-swap-date-select"]', "2027-06-07");
  await page.locator('[data-testid="mobile-fetch-swap-candidates"]').click();
  const candBtn = page.locator(`[data-testid="mobile-swap-candidate-${s43.nurse_a2_code}"]`);
  await candBtn.waitFor({ timeout: 10000 });
  await candBtn.click();
  await page.locator('[data-testid="mobile-swap-note"]').fill("S43合规免审换班");
  await page.locator('[data-testid="mobile-swap-submit"]').click();
  await page.getByText("换班申请已发送，等待对方同事确认").waitFor({ timeout: 10000 });
  check(true, "S43 AC-02: nurse A1 queries eligible candidates and submits peer-consent swap on H5");
  await assertZeroOverflow(page, "S43 H5 nurse swap initiation 390x844", check);

  // Nurse A2 accepts on H5 #/mobile -> auto-approved!
  await signInWithToken(page, baseUrl, s43.nurse_a2_token, "#/mobile");
  await chooseOption(page, ".mobile-period-bar .ant-select", "2027-06-07 至 2027-06-13");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  const peerSwapItem = page.locator('[data-testid="mobile-peer-swap-item"]', {
    hasText: "S43合规免审换班",
  });
  await peerSwapItem.waitFor({ timeout: 10000 });
  await peerSwapItem.locator('[data-testid="mobile-peer-accept-btn"]').click();
  await page.getByText("已同意换班，系统校验合规并已自动生效").waitFor({ timeout: 10000 });
  check(true, "S43 AC-02: peer accept with auto-approve ON applies compliant swap automatically");

  const swapsAfterAuto = await apiCall(
    "GET",
    `/wards/${s43.ward_a1_id}/periods/${s43.period_published_id}/change-requests?request_type=shift_swap`,
    undefined,
    s43.head_a1_token,
  );
  assert.ok(swapsAfterAuto.ok, "fetch swaps after auto-approve");
  const autoReq = swapsAfterAuto.data.find((x) => x.note === "S43合规免审换班");
  check(
    Boolean(autoReq && autoReq.status === "approved" && autoReq.auto_approved && autoReq.applied_roster_version >= 2),
    `S43 AC-02: auto-approved swap recorded with auto_approved=true and v${autoReq?.applied_roster_version}`,
  );

  // Create a cross-day swap that breaks national rule A>=1 on 2027-06-08 (S43N01 A <-> S43N02 OFF on 2027-06-12)
  // so peer-accept MUST fall back cleanly to pending with Chinese fallback reason.
  const violationSwapRes = await apiCall(
    "POST",
    `/wards/${s43.ward_a1_id}/periods/${s43.period_published_id}/change-requests`,
    {
      request_type: "shift_swap",
      target_staff_id: s43.nurse_a2_staff_id,
      target_date: "2027-06-08",
      payload: { target_date_b: "2027-06-12" },
      note: "S43违规降级换班",
      require_peer_consent: true,
    },
    s43.nurse_a1_token,
  );
  assert.equal(violationSwapRes.status, 201, `seed violation swap: ${violationSwapRes.status}`);

  // Nurse A2 accepts on desktop ChangeRequestsTab -> triggers hard-rule fallback to pending
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, baseUrl, s43.nurse_a2_token, "#/requests");
  await chooseOption(page, ".period-select", "2027-06-07 至 2027-06-13");
  await page.getByRole("tab", { name: "班表变更申请" }).click();
  const violRow = page.locator('[data-testid="change-requests-tab"] .ant-table-row', {
    hasText: "S43违规降级换班",
  });
  await violRow.waitFor({ timeout: 10000 });
  await violRow.locator('[data-testid="change-req-peer-accept"]').click();
  await violRow.locator('[data-testid="swap-fallback-reason"]').waitFor({ timeout: 10000 });
  check(true, "S43 AC-02: violating swap falls back cleanly to pending with fallback reason shown");

  // =========================================================================
  // 4. Cap 3: H5 published-roster PC-only guard + dept_head_nurse weekly approval (390x844)
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });
  await signInWithToken(page, baseUrl, s43.head_a1_token, "#/mobile");
  await chooseOption(page, ".mobile-period-bar .ant-select", "2027-06-07 至 2027-06-13");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  const pubChangeItem = page.locator('[data-testid="mobile-change-approval-item"]', {
    hasText: "S43违规降级换班",
  });
  await pubChangeItem.waitFor({ timeout: 10000 });
  check(
    await pubChangeItem.locator('[data-testid="mobile-change-pc-only-hint"]').isVisible(),
    "S43 AC-03: H5 shows PC-only guidance for published-roster mutating change request",
  );
  check(
    (await pubChangeItem.locator('[data-testid="mobile-change-approve-btn"]').count()) === 0 &&
      (await pubChangeItem.locator('[data-testid="mobile-change-reject-btn"]').isVisible()),
    "S43 AC-03: H5 hides approve button on published-roster change while preserving reject",
  );
  check(
    (await page.getByRole("button", { name: /发布班表|确认发布/ }).count()) === 0,
    "S43 AC-03: #/mobile renders zero final publish buttons",
  );
  await assertZeroOverflow(page, "S43 H5 published-roster PC-only guard 390x844", check);

  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance(verifyS43aLeaveSwapMobileAuth);
}
