// S39 (Stage 5): PRD §17.8 six-category real Chrome acceptance screenshots & end-to-end
// evidence pack, with anti-dirty-tree tmpdir default and explicit NSCHED_UPDATE_SCREENSHOTS=1
// overwrite switch (AC-03, AC-06).
//
// Runs either standalone (`node web/e2e/s39-procurement-acceptance-evidence.mjs`, with solver
// worker) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import { mkdirSync, openSync, readSync, closeSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");
const UPDATE_SCREENSHOTS = process.env.NSCHED_UPDATE_SCREENSHOTS === "1";
const screenshotDir = UPDATE_SCREENSHOTS
  ? path.join(repo, "docs", "specs", "S39-stage5-integration-acceptance", "screenshots")
  : path.join(tmpdir(), "nsched-s39-screenshots");

const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const MIN_PNG_BYTES = 10240; // > 10KB (also satisfies > 5000 bytes in spec.md)

const btn = (page, name) =>
  page.getByRole("button", { name: new RegExp(name.split("").join("\\s*")) });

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
  if (normalized.startsWith("#/mobile")) {
    await page.locator('[data-testid="mobile-portal"]').waitFor({ timeout: 15000 });
  } else {
    await page.locator(".ward-select").first().waitFor({ timeout: 15000 });
  }
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
}

async function selectPeriodByText(page, text, selector = ".period-select") {
  const sel = page.locator(selector).first();
  await sel.waitFor({ timeout: 15000 });
  if (!(await sel.innerText()).includes(text)) {
    await sel.click();
    const dropdown = page.locator(".ant-select-dropdown:visible").last();
    await dropdown.waitFor({ timeout: 10000 });
    await dropdown.locator(".ant-select-item-option", { hasText: text }).first().click();
    await page.waitForTimeout(300);
  }
}

async function captureAndVerifyPng(page, filename, opts = { fullPage: false }) {
  const filePath = path.join(screenshotDir, filename);
  await page.screenshot({ path: filePath, fullPage: Boolean(opts.fullPage) });
  const stat = statSync(filePath);
  const header = Buffer.alloc(8);
  const fd = openSync(filePath, "r");
  try {
    readSync(fd, header, 0, 8, 0);
  } finally {
    closeSync(fd);
  }
  assert.ok(header.equals(PNG_MAGIC), `S39 AC-03: ${filename} PNG magic mismatch`);
  assert.ok(
    stat.size > MIN_PNG_BYTES,
    `S39 AC-03: ${filename} size ${stat.size} bytes must be > ${MIN_PNG_BYTES}`,
  );
  return { filePath, size: stat.size };
}

export async function verifyS39ProcurementAcceptanceEvidence(args) {
  const { page, baseUrl, wardId, token, nursingDeptToken, s35, s38 } = args;
  assert.ok(token, "S39 requires head_nurse token");
  assert.ok(nursingDeptToken, "S39 requires nursingDeptToken from e2e_env.py");
  assert.ok(s35?.nurse_b_token, "S39 requires s35.nurse_b_token from e2e_env.py");
  assert.ok(s38?.nursing_dept_writer_token, "S39 requires s38.nursing_dept_writer_token from e2e_env.py");

  mkdirSync(screenshotDir, { recursive: true });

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
      assert.ok(r.ok, `S39 poll job ${jobId}: ${r.status}`);
      if (["succeeded", "failed", "cancelled"].includes(r.data.status)) return r.data;
      await new Promise((res) => setTimeout(res, 350));
    }
    throw new Error(`S39 timeout waiting for solve job ${jobId}`);
  };

  // Seed two isolated far-future 7-day periods for S39 so standalone & run.mjs behave identically:
  // - draftPeriod (2049-06-07..2049-06-13): solved draft with leave/wish for screenshots 02, 03, 05
  // - pubPeriod   (2049-06-14..2049-06-20): solved & published for mobile screenshot 04
  const draftPeriodRes = await apiCall("POST", `/wards/${wardId}/periods`, {
    start_date: "2049-06-07",
    end_date: "2049-06-13",
    holidays: [],
  });
  assert.ok(draftPeriodRes.ok, `S39 create draft period: ${draftPeriodRes.status}`);
  const draftPeriod = draftPeriodRes.data;

  const pubPeriodRes = await apiCall("POST", `/wards/${wardId}/periods`, {
    start_date: "2049-06-14",
    end_date: "2049-06-20",
    holidays: [],
  });
  assert.ok(pubPeriodRes.ok, `S39 create published period: ${pubPeriodRes.status}`);
  const pubPeriod = pubPeriodRes.data;

  const staffRes = await apiCall("GET", `/wards/${wardId}/staff`);
  assert.ok(staffRes.ok, `S39 fetch staff: ${staffRes.status}`);
  const activeStaff = staffRes.data.filter((s) => !s.archived);
  const staff02 = activeStaff.find((s) => s.code === "S002") ?? activeStaff[1];
  const staff03 = activeStaff.find((s) => s.code === "S003") ?? activeStaff[2];

  // Record a leave on S002 (2049-06-10) and avoid-work wishes on 2049-06-09 across active staff
  // (including S003) so daily staffing coverage genuinely leaves at least one preference unmet
  // for Screenshot 03's unsatisfied-preference explanation check (P2-02).
  const leaveRes = await apiCall("POST", `/wards/${wardId}/periods/${draftPeriod.id}/requests`, {
    staff_id: staff02.id,
    kind: "leave",
    start_date: "2049-06-10",
    end_date: "2049-06-10",
  });
  assert.ok(leaveRes.ok, `S39 seed leave request: ${leaveRes.status} ${JSON.stringify(leaveRes.data)}`);

  for (const member of activeStaff) {
    const wishRes = await apiCall("POST", `/wards/${wardId}/periods/${draftPeriod.id}/requests`, {
      staff_id: member.id,
      kind: "wish",
      start_date: "2049-06-09",
      end_date: "2049-06-09",
      wish_mode: "avoid",
      wish_target: "work",
    });
    assert.ok(
      wishRes.ok,
      `S39 seed wish request for ${member.code}: ${wishRes.status} ${JSON.stringify(wishRes.data)}`,
    );
  }

  // Solve both periods via real solver worker
  const draftJobRes = await apiCall("POST", `/wards/${wardId}/periods/${draftPeriod.id}/solve-jobs`, {
    time_limit_s: 20,
  });
  assert.ok(
    draftJobRes.ok,
    `S39 start draft solve job: ${draftJobRes.status} ${JSON.stringify(draftJobRes.data)}`,
  );
  const draftJob = await waitForJob(draftJobRes.data.id);
  assert.equal(draftJob.status, "succeeded", "S39 draft solve job succeeded");

  const draftRosterRes = await apiCall(
    "GET",
    `/wards/${wardId}/periods/${draftPeriod.id}/rosters/${draftJob.result.roster_version}`,
  );
  assert.ok(draftRosterRes.ok, `S39 load solved draft roster: ${draftRosterRes.status}`);
  const wishDayIdx = draftRosterRes.data.dates.indexOf("2049-06-09");
  assert.ok(wishDayIdx >= 0, "2049-06-09 present in draftPeriod dates");
  const shiftTypesRes = await apiCall("GET", `/wards/${wardId}/shift-types`);
  assert.ok(shiftTypesRes.ok, `S39 fetch shift types: ${shiftTypesRes.status}`);
  const primaryWorkCodes = new Set(
    shiftTypesRes.data
      .filter((s) => !s.archived && s.state === "work" && (!s.slot || s.slot === "primary"))
      .map((s) => s.code),
  );
  const isWorkingWishDay = (code) => primaryWorkCodes.has(draftRosterRes.data.cells[code]?.[wishDayIdx]);
  const unmetPrefStaffCode = isWorkingWishDay(staff03.code)
    ? staff03.code
    : activeStaff.map((s) => s.code).find((code) => isWorkingWishDay(code));
  assert.ok(
    unmetPrefStaffCode,
    `S39 must have at least one staff on a primary work shift on 2049-06-09 with unmet wish`,
  );

  const draftQualityRes = await apiCall(
    "GET",
    `/wards/${wardId}/periods/${draftPeriod.id}/rosters/${draftJob.result.roster_version}/quality`,
  );
  assert.ok(draftQualityRes.ok, `S39 load solved draft quality: ${draftQualityRes.status}`);
  check(
    draftQualityRes.data.wishes?.rate !== null && draftQualityRes.data.wishes.rate < 1,
    `S39 AC-03: draftPeriod has genuine unmet preferences (wishes.rate=${draftQualityRes.data.wishes?.rate})`,
  );

  const pubJobRes = await apiCall("POST", `/wards/${wardId}/periods/${pubPeriod.id}/solve-jobs`, {
    time_limit_s: 20,
  });
  assert.ok(pubJobRes.ok, `S39 start published solve job: ${pubJobRes.status}`);
  const pubJob = await waitForJob(pubJobRes.data.id);
  assert.equal(pubJob.status, "succeeded", "S39 published solve job succeeded");

  const pubFresh = await apiCall("GET", `/wards/${wardId}/periods/${pubPeriod.id}`);
  assert.ok(pubFresh.ok, "S39 reload pubPeriod");
  const publishRes = await apiCall("POST", `/wards/${wardId}/periods/${pubPeriod.id}/publish`, {
    expected_version: pubFresh.data.roster_version,
    note: "S39移动端验收正式发布",
  });
  assert.ok(
    publishRes.ok,
    `S39 publish pubPeriod: ${publishRes.status} ${JSON.stringify(publishRes.data)}`,
  );

  // =========================================================================
  // Screenshot 01: Rules config, governance switches & fixed priority order
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, token, "#/rules");

  const siderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(
    siderCount === 8,
    `S39 AC-06: head_nurse PC sider keeps strictly 8 menu items (${siderCount})`,
  );

  await page.locator(".soft-objective-bar").waitFor({ timeout: 10000 });
  const priorityText = await page.locator(".soft-objective-bar").innerText();
  check(
    priorityText.includes("固定软目标优先顺序") && priorityText.includes("院方固定顺序，不可调序"),
    "S39 AC-03: #/rules renders fixed soft objective priority bar without reorder controls",
  );
  for (const group of ["安全覆盖", "休息与工时", "公平与意愿"]) {
    await page.getByText(new RegExp(`^${group}（`)).first().waitFor({ timeout: 10000 });
  }
  const govPanel = page.locator(".governance-panel .ant-collapse-header").first();
  await govPanel.waitFor({ timeout: 10000 });
  await govPanel.click();
  await page.locator(".governance-grid").waitFor({ timeout: 10000 });
  await page.waitForTimeout(250);

  const overflow01 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(overflow01 <= 1, `S39 AC-03: #/rules desktop 1440x900 zero overflow (${overflow01}px)`);
  const shot01 = await captureAndVerifyPng(page, "01-rules-config-priority.png");
  check(
    true,
    `S39 AC-03: captured 01-rules-config-priority.png (${shot01.size} bytes, update=${UPDATE_SCREENSHOTS})`,
  );

  // =========================================================================
  // Screenshot 02: Manual roster grid & SmartSolveDrawer
  // =========================================================================
  await signInWithToken(page, token, "#/workbench");
  await selectPeriodByText(page, "2049-06-07 至 2049-06-13");
  await page.locator(".grid-cell").first().waitFor({ timeout: 15000 });
  await page.locator('[data-testid="smart-solve-trigger"]').click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor({ timeout: 10000 });
  await page.waitForTimeout(250);

  const drawerText02 = await page.locator('[data-testid="smart-solve-drawer"]').innerText();
  check(
    (drawerText02.includes("单病区") || drawerText02.includes("轮转") || drawerText02.includes("大科联合")) &&
      (await page.locator('[data-testid="smart-solve-next-preflight"]').isVisible()),
    "S39 AC-03: SmartSolveDrawer opens alongside manual roster grid",
  );
  const overflow02 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(overflow02 <= 1, `S39 AC-03: #/workbench + SmartSolveDrawer zero overflow (${overflow02}px)`);
  const shot02 = await captureAndVerifyPng(page, "02-manual-and-smart-solve.png");
  check(true, `S39 AC-03: captured 02-manual-and-smart-solve.png (${shot02.size} bytes)`);

  await page.locator(".smart-solve-drawer .ant-drawer-close").click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor({ state: "detached", timeout: 10000 });

  // =========================================================================
  // Screenshot 03: Violations alert & preference/rule explanation panel
  // =========================================================================
  const editCell = page.locator('[data-cell="S001|2049-06-07"]');
  await editCell.waitFor({ timeout: 10000 });
  const originalShift = (await editCell.innerText()).trim();
  const provokeShift = originalShift === "N" ? "A" : "N";
  await editCell.click();
  await page.locator(".cell-editor .shift-option", { hasText: new RegExp(`^${provokeShift} `) }).click();
  await page.locator(".grid-cell.violated").first().waitFor({ timeout: 10000 });

  // P2-02: Verify concrete conflict reason text in the violations list before switching tabs
  await page.locator(".insights .ant-typography-danger").first().waitFor({ timeout: 10000 });
  const violationReasons = await page.locator(".insights .ant-typography-danger").allInnerTexts();
  const nonEmptyViolationReasons = violationReasons.map((s) => s.trim()).filter((s) => s.length >= 2);
  check(
    nonEmptyViolationReasons.length > 0,
    `S39 AC-03: violations tab displays concrete conflict reasons (${nonEmptyViolationReasons[0]})`,
  );

  await page.getByText("查看依据", { exact: true }).click();
  await page.locator(`[data-cell="${unmetPrefStaffCode}|2049-06-09"]`).click();
  const activeInsightPane = page.locator('.insights [role="tabpanel"]:visible');
  await activeInsightPane.getByText("来源").first().waitFor({ timeout: 10000 });
  await activeInsightPane.locator(".ant-list-item", { hasText: "未满足偏好" }).first().waitFor({ timeout: 10000 });
  await page.waitForTimeout(250);

  const violatedCount = await page.locator(".grid-cell.violated").count();
  const explainItems = (await activeInsightPane.locator(".ant-list-item").allInnerTexts())
    .map((s) => s.trim())
    .filter(Boolean);
  const insightsText = await activeInsightPane.innerText();
  const unmetPrefLine = explainItems.find((line) => line.includes("未满足偏好"));
  check(
    violatedCount > 0 &&
      insightsText.includes("来源") &&
      Boolean(unmetPrefLine) &&
      /个人意愿|不希望上班/.test(unmetPrefLine ?? ""),
    `S39 AC-03: workbench displays live conflict alerts (${violatedCount} cells) and concrete unsatisfied preference explanation (${unmetPrefLine ?? "missing"})`,
  );
  const shot03 = await captureAndVerifyPng(page, "03-violations-and-preference-explain.png", {
    fullPage: true,
  });
  check(true, `S39 AC-03: captured 03-violations-and-preference-explain.png (${shot03.size} bytes)`);

  // Revert edit via Undo so workspace stays clean
  await page.getByRole("button", { name: "撤销" }).click();
  await page.waitForFunction(() => document.querySelectorAll(".grid-cell.changed").length === 0, {
    timeout: 10000,
  });

  // =========================================================================
  // Screenshot 04: Mobile 390x844 nurse preference (submit + withdraw) & published masked roster
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });
  let capturedMobilePayload = null;
  const onMobileResp = async (resp) => {
    if (resp.url().includes(`/api/v1/mobile/wards/${wardId}/periods/${pubPeriod.id}/roster`) && resp.ok()) {
      capturedMobilePayload = await resp.json().catch(() => null);
    }
  };
  page.on("response", onMobileResp);

  await signInWithToken(page, s35.nurse_b_token, "#/mobile");
  await selectPeriodByText(page, "2049-06-14 至 2049-06-20", ".mobile-period-bar .ant-select");
  await page.locator('[data-testid="mobile-my-shifts"]').waitFor({ timeout: 15000 });
  await page.locator('[data-testid="mobile-roster-row"]').first().waitFor({ timeout: 15000 });
  page.off("response", onMobileResp);

  // P2-02: Mandatory non-null mobile payload capture + recursive sensitive-key inspection on ALL rows
  check(
    capturedMobilePayload !== null &&
      typeof capturedMobilePayload === "object" &&
      Array.isArray(capturedMobilePayload.ward_roster) &&
      capturedMobilePayload.ward_roster.length > 0 &&
      Array.isArray(capturedMobilePayload.my_shifts),
    `S39 AC-03: captured non-empty mobile roster payload (${capturedMobilePayload?.ward_roster?.length ?? 0} ward rows)`,
  );
  const forbiddenApiKeys = new Set([
    "labels",
    "job_title",
    "employee_no",
    "phone",
    "paid_minutes",
    "night_allowance",
    "salary",
    "performance_minutes",
    "unit_amount_cents",
    "total_amount_cents",
  ]);
  const leakedApiPaths = [];
  const walkPayload = (node, pfx) => {
    if (Array.isArray(node)) {
      node.forEach((item, i) => walkPayload(item, `${pfx}[${i}]`));
    } else if (node && typeof node === "object") {
      for (const [k, v] of Object.entries(node)) {
        if (forbiddenApiKeys.has(k)) leakedApiPaths.push(`${pfx}.${k}`);
        walkPayload(v, `${pfx}.${k}`);
      }
    }
  };
  walkPayload(capturedMobilePayload, "payload");
  check(
    leakedApiPaths.length === 0 &&
      capturedMobilePayload.ward_roster.every((r) => typeof r.scheduled_minutes === "number"),
    `S39 AC-03: recursive check across all mobile payload rows found zero sensitive keys (leaked=${leakedApiPaths.join(",") || "none"})`,
  );

  // P2-02: Real 390px H5 nurse flow — submit wish -> verify quota & list -> withdraw wish -> verify quota reset
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  await page.locator('[data-testid="mobile-tab-actions"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="mobile-wish-card"]').waitFor({ timeout: 10000 });
  const mobileWishDates = page.locator('[data-testid="mobile-wish-card"] .ant-picker-range input');
  await mobileWishDates.nth(0).click();
  await mobileWishDates.nth(0).fill("2049-06-15");
  await mobileWishDates.nth(0).press("Enter");
  await mobileWishDates.nth(1).fill("2049-06-15");
  await mobileWishDates.nth(1).press("Enter");
  await page.locator('[data-testid="mobile-wish-submit"]').click();
  await page.getByText("意愿已提交").waitFor({ timeout: 10000 });
  await page.locator('[data-testid="mobile-wish-quota"]').getByText("已用 1/5 条").waitFor({ timeout: 10000 });
  await page.locator('[data-testid="mobile-my-wishes"]').getByText("2049-06-15").waitFor({ timeout: 10000 });

  const mobileActionsOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    mobileActionsOverflow <= 1,
    `S39 AC-03: mobile 390x844 nurse wish/actions tab zero overflow (${mobileActionsOverflow}px)`,
  );

  // Withdraw the submitted wish in H5 UI
  await page.locator('[data-testid="mobile-wish-withdraw-btn"]').first().click();
  await page.getByText("意愿已撤回").waitFor({ timeout: 10000 });
  await page.locator('[data-testid="mobile-wish-quota"]').getByText("已用 0/5 条").waitFor({ timeout: 10000 });
  check(true, "S39 AC-03: mobile 390x844 nurse submits and withdraws wish with live quota sync");

  await page.locator('[data-testid="mobile-nav-roster"]').click();
  await page.locator('[data-testid="mobile-my-shifts"]').waitFor({ timeout: 10000 });
  await page.waitForTimeout(250);

  const mobileRosterOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    mobileRosterOverflow <= 1,
    `S39 AC-03: mobile 390x844 nurse published roster zero overflow (${mobileRosterOverflow}px)`,
  );

  const mobilePageText = await page.locator('[data-testid="mobile-portal"]').innerText();
  const forbiddenUiTerms = ["夜班费", "paid_minutes", "¥", "D0005"];
  const leakedUi = forbiddenUiTerms.filter((t) => mobilePageText.includes(t));
  check(
    leakedUi.length === 0 && mobilePageText.includes("意愿与开放班"),
    `S39 AC-03: mobile nurse view masked with zero UI leakage (ui=${leakedUi.join(",") || "none"})`,
  );

  const shot04 = await captureAndVerifyPng(page, "04-mobile-nurse-preference-and-roster.png");
  check(true, `S39 AC-03: captured 04-mobile-nurse-preference-and-roster.png (${shot04.size} bytes)`);

  // =========================================================================
  // Screenshot 05: Head nurse draft editing & approval workflow drawer
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  // Submit draftPeriod for approval so ApprovalPanel shows a live Chinese approval record
  const draftFresh = await apiCall("GET", `/wards/${wardId}/periods/${draftPeriod.id}`);
  assert.ok(draftFresh.ok, "S39 reload draftPeriod");
  const submitApprovalRes = await apiCall("POST", `/wards/${wardId}/periods/${draftPeriod.id}/approvals/submit`, {
    expected_version: draftFresh.data.roster_version,
    note: "S39验收送审记录",
  });
  assert.ok(submitApprovalRes.ok, `S39 submit draftPeriod for approval: ${submitApprovalRes.status}`);

  await signInWithToken(page, token, "#/workbench");
  await selectPeriodByText(page, "2049-06-07 至 2049-06-13");
  await page.locator(".grid-cell").first().waitFor({ timeout: 15000 });
  await btn(page, "审批记录").first().click();
  const approvalDrawer = page.getByRole("dialog", { name: "审批记录" });
  await approvalDrawer.waitFor({ timeout: 10000 });
  await approvalDrawer.getByText("S39验收送审记录").first().waitFor({ timeout: 10000 });
  await page.waitForTimeout(250);

  const approvalText = await approvalDrawer.innerText();
  check(
    approvalText.includes("待审批") && !approvalText.includes("pending_approval"),
    "S39 AC-03: ApprovalPanel renders Chinese approval workflow record alongside draft workbench",
  );
  const overflow05 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(overflow05 <= 1, `S39 AC-03: #/workbench + ApprovalPanel zero overflow (${overflow05}px)`);
  const shot05 = await captureAndVerifyPng(page, "05-head-nurse-draft-and-approval.png");
  check(true, `S39 AC-03: captured 05-head-nurse-draft-and-approval.png (${shot05.size} bytes)`);

  await approvalDrawer.getByRole("button", { name: /Close|关闭/i }).click();
  await approvalDrawer.waitFor({ state: "hidden", timeout: 10000 });

  // =========================================================================
  // Screenshot 06: Stage 4 end-to-end summary (dept-dashboard, oncall, hours-payroll, org-reports)
  // =========================================================================
  await signInWithToken(page, nursingDeptToken, "#/dept-dashboard");
  await page.locator('[data-testid="dept-dashboard-page"]').waitFor({ timeout: 15000 });
  const dashOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(dashOverflow <= 1, `S39 AC-03: #/dept-dashboard loads cleanly (${dashOverflow}px overflow)`);

  await page.goto(`${baseUrl}/#/oncall`);
  await page.locator('[data-testid="oncall-ledger-page"]').waitFor({ timeout: 15000 });
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
  const oncallOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(oncallOverflow <= 1, `S39 AC-03: #/oncall loads cleanly (${oncallOverflow}px overflow)`);

  await signInWithToken(page, token, "#/hours-payroll");
  await page.locator('[data-testid="hours-payroll-page"]').waitFor({ timeout: 15000 });
  const hoursOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(hoursOverflow <= 1, `S39 AC-03: #/hours-payroll loads cleanly (${hoursOverflow}px overflow)`);

  await signInWithToken(page, s38.nursing_dept_writer_token, "#/org-reports");
  await page.locator('[data-testid="org-reports-page"]').waitFor({ timeout: 15000 });
  const monthInput = page.locator('[data-testid="org-reports-month-input"]');
  await monthInput.waitFor({ timeout: 10000 });
  await monthInput.fill(s38.month);
  await page.locator('[data-testid="org-report-table"] .ant-table-row').first().waitFor({ timeout: 15000 });
  await page.waitForTimeout(300);

  const overflow06 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(overflow06 <= 1, `S39 AC-03: #/org-reports summary view zero overflow (${overflow06}px)`);
  const shot06 = await captureAndVerifyPng(page, "06-procurement-end-to-end-summary.png");
  check(true, `S39 AC-03: captured 06-procurement-end-to-end-summary.png (${shot06.size} bytes)`);

  // Restore desktop viewport & caller's original head_nurse session
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, token, "#/workbench");

  return checks;
}

const isMain =
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isMain) {
  await runBrowserAcceptance(verifyS39ProcurementAcceptanceEvidence, { withWorker: true });
}
