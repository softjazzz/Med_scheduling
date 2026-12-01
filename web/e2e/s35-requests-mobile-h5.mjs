// S35 (4B): Leave conflict calendar & embargo/min-on-duty guards, nurse self-binding &
// 5-wish quota / Thursday deadline lock, 5-type change requests, 4-state open shifts
// (anti-double-claim & auto-close), BCC private notification bell & privacy isolation,
// #/mobile 390px masked H5 portal + PC-only publish guard (403 PUBLISH_PC_ONLY),
// and head_nurse 8-item sider compatibility (AC-07, AC-08).
//
// Runs either standalone (`node web/e2e/s35-requests-mobile-h5.mjs`) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

async function signInWithToken(page, baseUrl, token, hash = "#/requests") {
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
  if (normalized.startsWith("#/mobile")) {
    await page.locator('[data-testid="mobile-portal"]').waitFor({ timeout: 15000 });
  } else {
    await page.locator(".ward-select").first().waitFor({ timeout: 15000 });
  }
}

async function selectPeriodByText(page, text, selector = ".period-select") {
  const sel = page.locator(selector).first();
  await sel.waitFor({ timeout: 15000 });
  if (!(await sel.innerText()).includes(text)) {
    await sel.click();
    const dropdown = page.locator(".ant-select-dropdown:visible").last();
    await dropdown.waitFor();
    await dropdown.locator(".ant-select-item-option", { hasText: text }).first().click();
    await page.waitForTimeout(250);
  }
}

export async function verifyS35RequestsMobileH5(args) {
  const { page, baseUrl, wardId, token, s35 } = args;
  assert.ok(s35?.unbound_nurse_token, "S35 requires s35.unbound_nurse_token from e2e_env.py");
  assert.ok(s35?.nurse_b_token, "S35 requires s35.nurse_b_token from e2e_env.py");

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  const apiCall = async (method, suffix, body, authToken = token, extraHeaders = {}) => {
    const resp = await fetch(`${baseUrl}/api/v1${suffix}`, {
      method,
      headers: {
        Authorization: `Bearer ${authToken}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
        ...extraHeaders,
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const data = await resp.json().catch(() => null);
    return { status: resp.status, ok: resp.ok, data };
  };

  const waitForJob = async (jobId, authToken = token) => {
    const deadline = Date.now() + 90000;
    while (Date.now() < deadline) {
      const r = await apiCall("GET", `/wards/${wardId}/solve-jobs/${jobId}`, undefined, authToken);
      assert.ok(r.ok, `poll job ${jobId}: ${r.status}`);
      if (["succeeded", "failed", "cancelled"].includes(r.data.status)) return r.data;
      await new Promise((res) => setTimeout(res, 350));
    }
    throw new Error(`timeout waiting for job ${jobId}`);
  };

  // Seed isolated far-future 7-day periods for S35:
  // P1: open wish deadline (far future), generated & published for S35 full workflow
  // P2: past preference_deadline_at (locked) to verify Thursday deadline guard
  const p1Res = await apiCall("POST", `/wards/${wardId}/periods`, {
    start_date: "2046-05-07",
    end_date: "2046-05-13",
    holidays: [],
  });
  assert.ok(p1Res.ok, `create S35 P1: ${p1Res.status}`);
  const p1 = p1Res.data;

  const p2Res = await apiCall("POST", `/wards/${wardId}/periods`, {
    start_date: "2046-05-14",
    end_date: "2046-05-20",
    holidays: [],
    preference_deadline_at: "2020-01-01T00:00:00+08:00",
  });
  assert.ok(p2Res.ok, `create S35 P2: ${p2Res.status}`);
  const p2 = p2Res.data;

  // Generate a valid publishable roster for P1 via real solver worker
  const jobRes = await apiCall("POST", `/wards/${wardId}/periods/${p1.id}/solve-jobs`, {
    time_limit_s: 15,
  });
  assert.ok(jobRes.ok, `start generate job for S35 P1: ${jobRes.status}`);
  const finishedJob = await waitForJob(jobRes.data.id);
  assert.equal(finishedJob.status, "succeeded", "S35 P1 solver job succeeded");
  assert.ok(finishedJob.result?.publishable, "S35 P1 roster is publishable");

  // Fetch active staff for reference
  const staffRes = await apiCall("GET", `/wards/${wardId}/staff`);
  assert.ok(staffRes.ok, "fetch staff for S35");
  const activeStaff = staffRes.data.filter((s) => !s.archived).sort((a, b) => a.code.localeCompare(b.code));
  const staff01 = activeStaff.find((s) => s.code === "S001") ?? activeStaff[0];
  const staff02 = activeStaff.find((s) => s.code === "S002") ?? activeStaff[1];

  // =========================================================================
  // 1. Desktop 1440x900: head_nurse 8-item sider + leave conflict calendar + embargo/baseline rules
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, baseUrl, token, "#/requests");

  const siderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(siderCount === 8, `S35 AC-07: head_nurse PC sider keeps strictly 8 menu items (${siderCount})`);
  check(
    await page.locator('[data-testid="notification-bell"]').isVisible(),
    "S35 AC-07: header shows BCC notification bell",
  );
  check(
    await page.locator('[data-testid="header-mobile-link"]').isVisible(),
    "S35 AC-07: header shows quick link to #/mobile portal",
  );

  await selectPeriodByText(page, "2046-05-07 至 2046-05-13");
  await page.locator('[data-testid="leave-conflict-panel"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="conflict-day-2046-05-07"]').waitFor({ timeout: 10000 });
  check(true, "S35 AC-07: right-column same-day leave conflict calendar renders for selected period");

  // Configure embargo rule via UI drawer on 2046-05-08
  await page.locator('[data-testid="leave-rules-btn"]').click();
  await page.locator('[data-testid="leave-rules-drawer"]').waitFor({ timeout: 5000 });
  const drawer = page.locator('[data-testid="leave-rules-drawer"]');
  await drawer.getByPlaceholder("例如：节假日禁休期 / 三甲评审最低在岗").fill("S35全院检查禁休");
  const ruleRange = drawer.locator(".ant-picker-range input");
  await ruleRange.nth(0).click();
  await ruleRange.nth(0).fill("2046-05-08");
  await ruleRange.nth(0).press("Enter");
  await ruleRange.nth(1).fill("2046-05-08");
  await ruleRange.nth(1).press("Enter");
  await drawer.locator('[data-testid="leave-rule-submit"]').click();
  await page.getByText("已保存禁休期/底线规则").waitFor({ timeout: 10000 });
  await page.locator(".ant-drawer-close:visible").first().click();
  await page.locator('[data-testid="conflict-day-2046-05-08"]').getByText("禁休期：S35全院检查禁休").waitFor({ timeout: 10000 });
  check(true, "S35 AC-03/07: embargo rule configured via UI and highlighted on conflict calendar");

  // Also create a strict min_on_duty rule on 2046-05-09 (requires all active staff)
  const minRuleRes = await apiCall("POST", `/wards/${wardId}/leave-coverage-rules`, {
    rule_kind: "min_on_duty",
    name: "S35最小在岗底线",
    start_date: "2046-05-09",
    end_date: "2046-05-09",
    min_total_on_duty: activeStaff.length,
  });
  assert.ok(minRuleRes.ok, `create min_on_duty rule: ${minRuleRes.status}`);

  // Verify server guards reject embargo (422 LEAVE_EMBARGO_BLOCKED) and baseline (422 LEAVE_MIN_ON_DUTY_BREACHED)
  const embargoBlock = await apiCall("POST", `/wards/${wardId}/periods/${p1.id}/requests`, {
    staff_id: staff01.id,
    kind: "leave",
    start_date: "2046-05-08",
    end_date: "2046-05-08",
  });
  check(
    embargoBlock.status === 422 && embargoBlock.data?.code === "LEAVE_EMBARGO_BLOCKED",
    `S35 AC-03: embargo date blocks leave with 422 LEAVE_EMBARGO_BLOCKED (got ${embargoBlock.status} ${embargoBlock.data?.code})`,
  );

  const baselineBlock = await apiCall("POST", `/wards/${wardId}/periods/${p1.id}/requests`, {
    staff_id: staff01.id,
    kind: "leave",
    start_date: "2046-05-09",
    end_date: "2046-05-09",
  });
  check(
    baselineBlock.status === 422 && baselineBlock.data?.code === "LEAVE_MIN_ON_DUTY_BREACHED",
    `S35 AC-03: min-on-duty baseline blocks leave with 422 LEAVE_MIN_ON_DUTY_BREACHED (got ${baselineBlock.status} ${baselineBlock.data?.code})`,
  );

  // =========================================================================
  // 2. Nurse real-name binding + 5/6 wish quota + Thursday deadline lock
  // =========================================================================
  await signInWithToken(page, baseUrl, s35.unbound_nurse_token, "#/requests");
  await selectPeriodByText(page, "2046-05-07 至 2046-05-13");
  await page.locator('[data-testid="self-bind-card"]').waitFor({ timeout: 10000 });
  await page.getByLabel("工号").fill(s35.unbound_target_employee_no);
  await page.getByLabel("姓名").fill(s35.unbound_target_name);
  await page.locator('[data-testid="self-bind-submit"]').click();
  await page.getByText("实名绑定成功").waitFor({ timeout: 10000 });
  await page.locator('[data-testid="nurse-wish-card"]').waitFor({ timeout: 10000 });
  check(true, "S35 AC-01/07: unbound nurse completes self-service real-name binding via UI");

  // Submit 1st wish via UI
  const nurseDates = page.locator('[data-testid="nurse-wish-card"] .ant-picker-range input');
  await nurseDates.nth(0).click();
  await nurseDates.nth(0).fill("2046-05-07");
  await nurseDates.nth(0).press("Enter");
  await nurseDates.nth(1).fill("2046-05-07");
  await nurseDates.nth(1).press("Enter");
  await page.locator('[data-testid="nurse-wish-submit"]').click();
  await page.getByText("意愿已提交").waitFor({ timeout: 10000 });
  await page.locator('[data-testid="nurse-wish-quota"]').getByText("已用 1/5 条").waitFor({ timeout: 10000 });
  check(true, "S35 AC-01/07: nurse submits 1st wish via UI and quota badge shows 已用 1/5 条");

  // Submit wishes 2..5 via API, then verify 6th fails with 422 PREFERENCE_LIMIT_EXCEEDED
  for (let d = 8; d <= 11; d += 1) {
    const dayStr = `2046-05-${String(d).padStart(2, "0")}`;
    const r = await apiCall(
      "POST",
      `/wards/${wardId}/periods/${p1.id}/requests`,
      { kind: "wish", start_date: dayStr, end_date: dayStr, wish_mode: "avoid", wish_target: "work" },
      s35.unbound_nurse_token,
    );
    assert.equal(r.status, 201, `wish #${d - 6} should succeed`);
  }
  const wish6 = await apiCall(
    "POST",
    `/wards/${wardId}/periods/${p1.id}/requests`,
    { kind: "wish", start_date: "2046-05-12", end_date: "2046-05-12", wish_mode: "avoid", wish_target: "work" },
    s35.unbound_nurse_token,
  );
  check(
    wish6.status === 422 && wish6.data?.code === "PREFERENCE_LIMIT_EXCEEDED",
    `S35 AC-01: 6th wish blocked with 422 PREFERENCE_LIMIT_EXCEEDED (got ${wish6.status} ${wish6.data?.code})`,
  );

  // Verify past Thursday deadline on P2 blocks nurse wish with 409 PREFERENCE_DEADLINE_PASSED
  const lockedWish = await apiCall(
    "POST",
    `/wards/${wardId}/periods/${p2.id}/requests`,
    { kind: "wish", start_date: "2046-05-15", end_date: "2046-05-15", wish_mode: "avoid", wish_target: "work" },
    s35.unbound_nurse_token,
  );
  check(
    lockedWish.status === 409 && lockedWish.data?.code === "PREFERENCE_DEADLINE_PASSED",
    `S35 AC-01: past Thursday deadline blocks wish with 409 PREFERENCE_DEADLINE_PASSED (got ${lockedWish.status} ${lockedWish.data?.code})`,
  );

  // =========================================================================
  // 3. 5-type change requests & 4-state open shifts + BCC notification bell
  // =========================================================================
  // Submit an overtime_comp change request as newly bound nurse (S004), then approve in UI as head_nurse
  const crRes = await apiCall(
    "POST",
    `/wards/${wardId}/periods/${p1.id}/change-requests`,
    {
      request_type: "overtime_comp",
      target_date: "2046-05-10",
      payload: { comp_mode: "overtime", delta_minutes: 90 },
      note: "S35E2E加班申请",
    },
    s35.unbound_nurse_token,
  );
  assert.equal(crRes.status, 201, `create overtime_comp change request: ${crRes.status}`);

  // Also test shift_swap creation as head_nurse
  const swapRes = await apiCall("POST", `/wards/${wardId}/periods/${p1.id}/change-requests`, {
    request_type: "shift_swap",
    requester_staff_id: staff01.id,
    target_staff_id: staff02.id,
    target_date: "2046-05-10",
    note: "S35E2E换班",
  });
  assert.equal(swapRes.status, 201, `create shift_swap change request: ${swapRes.status}`);

  // Switch to head_nurse desktop: approve overtime_comp in ChangeRequestsTab UI
  await signInWithToken(page, baseUrl, token, "#/requests");
  await selectPeriodByText(page, "2046-05-07 至 2046-05-13");
  await page.getByRole("tab", { name: "班表变更申请" }).click();
  await page.locator('[data-testid="change-requests-tab"]').waitFor({ timeout: 10000 });
  const crRow = page.locator('[data-testid="change-requests-tab"] .ant-table-row', {
    hasText: "S35E2E加班申请",
  });
  await crRow.waitFor({ timeout: 10000 });
  await crRow.locator('[data-testid="change-req-approve"]').click();
  await page.getByText("审批已通过并生效").waitFor({ timeout: 10000 });
  check(true, "S35 AC-02/07: head_nurse approves change request in UI");

  // Pick a day in P1 where S004 already works A or P so a primary open shift on that slot is 100% hard-rule clean
  const p1Initial = await apiCall("GET", `/wards/${wardId}/periods/${p1.id}`);
  assert.ok(p1Initial.ok, "fetch P1 for open shift date");
  const rInitial = await apiCall(
    "GET",
    `/wards/${wardId}/periods/${p1.id}/rosters/${p1Initial.data.roster_version}`,
  );
  assert.ok(rInitial.ok, "fetch P1 roster for open shift date");
  const s004Cells = rInitial.data.cells.S004 ?? [];
  let openShiftDayIdx = s004Cells.findIndex((c) => c === "A" || c === "P");
  if (openShiftDayIdx < 0) openShiftDayIdx = 0;
  const openShiftDate = rInitial.data.dates[openShiftDayIdx];
  const openShiftCode = s004Cells[openShiftDayIdx] === "P" ? "P" : "A";

  // Publish an open shift (primary slot on the verified clean date) via UI
  await page.getByRole("tab", { name: "开放班认领" }).click();
  await page.locator('[data-testid="open-shifts-tab"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="new-open-shift-btn"]').click();
  const osModal = page.locator(".ant-modal:visible").last();
  await osModal.waitFor({ timeout: 5000 });
  const osDateInput = osModal.locator(".ant-picker input").first();
  await osDateInput.click();
  await osDateInput.press("Control+A");
  await osDateInput.fill(openShiftDate);
  await osDateInput.press("Enter");
  if (openShiftCode !== "A") {
    await osModal.locator(".ant-select").nth(0).click();
    await page
      .locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: `（${openShiftCode}）` })
      .first()
      .click();
  }
  await osModal.getByPlaceholder("例如：临时缺岗急需补班").fill("S35开放班补位");
  await osModal.getByRole("button", { name: /发\s*布/ }).click();
  await page.getByText("已发布开放班").waitFor({ timeout: 10000 });
  const osRow = page.locator('[data-testid="open-shifts-tab"] .ant-table-row', { hasText: "S35开放班补位" });
  await osRow.waitFor({ timeout: 10000 });
  check(true, "S35 AC-04/07: head_nurse publishes open shift via UI");

  // Nurse A (newly bound D0004) claims the open shift via UI
  await signInWithToken(page, baseUrl, s35.unbound_nurse_token, "#/requests");
  await selectPeriodByText(page, "2046-05-07 至 2046-05-13");
  await page.getByRole("tab", { name: "开放班认领" }).click();
  const nurseOsRow = page.locator('[data-testid="open-shifts-tab"] .ant-table-row', { hasText: "S35开放班补位" });
  await nurseOsRow.waitFor({ timeout: 10000 });
  await nurseOsRow.locator('[data-testid="open-shift-claim"]').click();
  await page.getByText("已认领，等待护士长审批").waitFor({ timeout: 10000 });
  check(true, "S35 AC-04/07: nurse A claims open shift via UI");

  // Nurse B tries to claim the same already-claimed open shift -> 409 OPEN_SHIFT_ALREADY_CLAIMED
  const osListRes = await apiCall("GET", `/wards/${wardId}/periods/${p1.id}/open-shifts`);
  const claimedShift = osListRes.data.find((x) => x.note === "S35开放班补位");
  assert.ok(claimedShift, "locate claimed open shift");
  const doubleClaim = await apiCall(
    "POST",
    `/wards/${wardId}/periods/${p1.id}/open-shifts/${claimedShift.id}/claim`,
    { expected_version: claimedShift.version },
    s35.nurse_b_token,
  );
  check(
    doubleClaim.status === 409 && doubleClaim.data?.code === "OPEN_SHIFT_ALREADY_CLAIMED",
    `S35 AC-04: second nurse double-claim blocked with 409 OPEN_SHIFT_ALREADY_CLAIMED (got ${doubleClaim.status} ${doubleClaim.data?.code})`,
  );

  // Head nurse approves open shift in UI -> auto closes to closed & sends BCC notification
  await signInWithToken(page, baseUrl, token, "#/requests");
  await selectPeriodByText(page, "2046-05-07 至 2046-05-13");
  await page.getByRole("tab", { name: "开放班认领" }).click();
  const headOsRow = page.locator('[data-testid="open-shifts-tab"] .ant-table-row', { hasText: "S35开放班补位" });
  await headOsRow.waitFor({ timeout: 10000 });
  await headOsRow.locator('[data-testid="open-shift-approve"]').click();
  await page.getByText("开放班已审批通过并自动关闭").waitFor({ timeout: 10000 });
  await headOsRow.getByText("已关闭").waitFor({ timeout: 10000 });
  check(true, "S35 AC-04/07: head_nurse approves open shift and it auto-closes to 已关闭");

  // Publish P1 roster on PC channel so nurse has published roster for #/mobile & publish BCC
  const p1Fresh = await apiCall("GET", `/wards/${wardId}/periods/${p1.id}`);
  assert.ok(p1Fresh.ok, "reload P1");
  const pubRes = await apiCall("POST", `/wards/${wardId}/periods/${p1.id}/publish`, {
    expected_version: p1Fresh.data.roster_version,
    note: "S35正式发布",
  });
  assert.ok(pubRes.ok, `publish P1 on PC channel: ${pubRes.status} ${JSON.stringify(pubRes.data)}`);

  // Nurse A checks BCC notification bell on desktop: verifies unread notifications & privacy isolation
  await signInWithToken(page, baseUrl, s35.unbound_nurse_token, "#/requests");
  await page.locator('[data-testid="notification-bell"]').click();
  await page.locator('[data-testid="notification-drawer"]').waitFor({ timeout: 5000 });
  await page.locator('[data-testid="notification-item"]').first().waitFor({ timeout: 10000 });
  const drawerText = await page.locator('[data-testid="notification-drawer"]').innerText();
  check(
    !drawerText.includes("合成护士05") && !drawerText.includes("D0005"),
    "S35 AC-05/07: nurse A BCC inbox contains no third-party nurse B identity",
  );
  await page.locator('[data-testid="notification-read-all"]').click();
  await page.getByText("已全部标为已读").waitFor({ timeout: 10000 });
  check(true, "S35 AC-05/07: nurse A reads BCC notifications and marks all read via bell drawer");

  // =========================================================================
  // 4. Mobile 390x844 (#/mobile): masked nurse view + head_nurse draft/submit + 403 PUBLISH_PC_ONLY
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });

  // Capture network request & response for mobile masked roster
  let capturedMobileChannel = null;
  let capturedMobilePayload = null;
  const onReq = (req) => {
    if (req.url().includes(`/api/v1/mobile/wards/${wardId}/periods/${p1.id}/roster`)) {
      capturedMobileChannel = req.headers()["x-client-channel"] ?? null;
    }
  };
  const onResp = async (resp) => {
    if (resp.url().includes(`/api/v1/mobile/wards/${wardId}/periods/${p1.id}/roster`) && resp.ok()) {
      capturedMobilePayload = await resp.json().catch(() => null);
    }
  };
  page.on("request", onReq);
  page.on("response", onResp);

  await signInWithToken(page, baseUrl, s35.unbound_nurse_token, "#/mobile");
  await selectPeriodByText(page, "2046-05-07 至 2046-05-13", ".mobile-period-bar .ant-select");
  await page.locator('[data-testid="mobile-my-shifts"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="mobile-roster-row"]').first().waitFor({ timeout: 10000 });
  page.off("request", onReq);
  page.off("response", onResp);

  check(
    capturedMobileChannel === "h5",
    `S35 AC-07: #/mobile automatically attaches X-Client-Channel: h5 (got ${capturedMobileChannel})`,
  );
  const firstEntry = capturedMobilePayload?.ward_roster?.[0] ?? {};
  const forbiddenKeys = ["labels", "job_title", "employee_no", "phone", "paid_minutes", "night_allowance", "salary"];
  const leakedKeys = forbiddenKeys.filter((k) => k in firstEntry);
  check(
    leakedKeys.length === 0 && typeof firstEntry.scheduled_minutes === "number",
    `S35 AC-07: mobile nurse roster payload strictly masked (leaked=${leakedKeys.join(",") || "none"})`,
  );
  const nurseMobileOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    nurseMobileOverflow <= 0,
    `S35 AC-08: nurse #/mobile 390x844 has 0px horizontal overflow (${nurseMobileOverflow}px)`,
  );

  // P2-03: Controlled slow-response race test on MobilePortal — switching rapidly from P1 (slow)
  // to P2 (fast, unpublished) must never allow the late-arriving P1 response to overwrite P2.
  const raceRoutePattern = `**/api/v1/mobile/wards/${wardId}/periods/*/roster`;
  let delayedP1Fired = false;
  const raceHandler = async (route) => {
    const url = route.request().url();
    if (url.includes(`/periods/${p1.id}/roster`)) {
      delayedP1Fired = true;
      await new Promise((res) => setTimeout(res, 750));
    }
    await route.continue();
  };
  await page.route(raceRoutePattern, raceHandler);
  try {
    // Switch to P2 first, then rapidly bounce P1 (slow 750ms) -> P2 (fast)
    await selectPeriodByText(page, "2046-05-14 至 2046-05-20", ".mobile-period-bar .ant-select");
    await page.getByText("当前周期尚未发布正式班表").waitFor({ timeout: 10000 });
    await selectPeriodByText(page, "2046-05-07 至 2046-05-13", ".mobile-period-bar .ant-select");
    await selectPeriodByText(page, "2046-05-14 至 2046-05-20", ".mobile-period-bar .ant-select");
    await page.getByText("当前周期尚未发布正式班表").waitFor({ timeout: 10000 });
    // Wait past P1's 750ms delay and verify P1's published roster did NOT overwrite P2
    await page.waitForTimeout(950);
    const stillUnpublished = await page.getByText("当前周期尚未发布正式班表").isVisible();
    const leakedRows = await page.locator('[data-testid="mobile-roster-row"]').count();
    check(
      delayedP1Fired && stillUnpublished && leakedRows === 0,
      `P2-03: MobilePortal async race guard discards slow stale P1 response (fired=${delayedP1Fired}, rows=${leakedRows})`,
    );
  } finally {
    await page.unroute(raceRoutePattern, raceHandler);
  }

  // Switch to head_nurse on #/mobile (390x844): verify no publish button, edit draft & submit approval
  await signInWithToken(page, baseUrl, token, "#/mobile");
  await selectPeriodByText(page, "2046-05-07 至 2046-05-13", ".mobile-period-bar .ant-select");
  await page.locator('[data-testid="mobile-pc-publish-banner"]').waitFor({ timeout: 10000 });
  const publishBtnCount = await page.getByRole("button", { name: /发布班表|确认发布/ }).count();
  check(publishBtnCount === 0, "S35 AC-07: head_nurse #/mobile hides publish button");

  // Edit a draft cell on mobile (pick S001's current shift on 2046-05-13 so hard_violations stays 0) and submit approval
  const p1BeforeMobile = await apiCall("GET", `/wards/${wardId}/periods/${p1.id}`);
  assert.ok(p1BeforeMobile.ok, "fetch P1 before mobile edit");
  const rBeforeMobile = await apiCall(
    "GET",
    `/wards/${wardId}/periods/${p1.id}/rosters/${p1BeforeMobile.data.roster_version}`,
  );
  assert.ok(rBeforeMobile.ok, "fetch P1 roster before mobile edit");
  const dayIdx = rBeforeMobile.data.dates.indexOf("2046-05-13");
  const keepShiftCode = rBeforeMobile.data.cells.S001[dayIdx];

  await page.locator('[data-testid="mobile-manager-draft-card"]').waitFor({ timeout: 10000 });
  const mgrCard = page.locator('[data-testid="mobile-manager-draft-card"]');
  await mgrCard.evaluate((el) => el.scrollIntoView({ block: "center" }));
  const pickMgrSelect = async (idx, optionText) => {
    const sel = mgrCard.locator(".ant-select").nth(idx);
    await sel.evaluate((el) => el.scrollIntoView({ block: "center" }));
    await sel.click();
    const dropdown = page.locator(".ant-select-dropdown:visible").last();
    await dropdown.waitFor({ timeout: 10000 });
    const opt = dropdown.locator(".ant-select-item-option", { hasText: optionText }).first();
    await opt.scrollIntoViewIfNeeded();
    await opt.click();
  };
  await pickMgrSelect(0, "S001");
  await pickMgrSelect(1, "2046-05-13");
  await pickMgrSelect(2, `（${keepShiftCode}）`);
  await page.locator('[data-testid="mobile-save-draft"]').click();
  await page.getByText(/移动端草稿已保存为第 \d+ 版/).waitFor({ timeout: 10000 });
  check(true, "S35 AC-07: head_nurse edits and saves draft on #/mobile");

  await page.locator('[data-testid="mobile-submit-approval"]').click();
  await page.getByText("已从移动端送审，请在 PC 端完成最终发布").waitFor({ timeout: 10000 });
  check(true, "S35 AC-07: head_nurse submits approval from #/mobile");

  const p1AfterEdit = await apiCall("GET", `/wards/${wardId}/periods/${p1.id}`);
  assert.ok(p1AfterEdit.ok, "fetch P1 after mobile edit");
  // Ensure mobile direct call to publish API with X-Client-Channel: h5 is rejected with 403 PUBLISH_PC_ONLY
  const mobilePublishBlock = await apiCall(
    "POST",
    `/wards/${wardId}/periods/${p1.id}/publish`,
    { expected_version: p1AfterEdit.data.roster_version, note: "尝试移动端发布" },
    token,
    { "X-Client-Channel": "h5" },
  );
  check(
    mobilePublishBlock.status === 403 && mobilePublishBlock.data?.code === "PUBLISH_PC_ONLY",
    `S35 AC-07/08: mobile channel direct publish API blocked with 403 PUBLISH_PC_ONLY (got ${mobilePublishBlock.status} ${mobilePublishBlock.data?.code})`,
  );

  const headMobileOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    headMobileOverflow <= 0,
    `S35 AC-08: head_nurse #/mobile 390x844 has 0px horizontal overflow (${headMobileOverflow}px)`,
  );

  // Restore desktop viewport & head_nurse session
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, baseUrl, token, "#/workbench");

  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance(verifyS35RequestsMobileH5, { withWorker: true });
}
