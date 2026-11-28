// S31 (2C): 30-nurse x 7-day weekly approval, publish, dual-pill & 150ms compliance dot E2E acceptance (AC-07).
//
// Runs either standalone (`node e2e/s31-weekly-approval.mjs`, with solver worker) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

const btn = (page, name) =>
  page.getByRole("button", { name: new RegExp(name.split("").join("\\s*")) });

async function apiJson(baseUrl, token, method, apiPath, body) {
  const resp = await fetch(`${baseUrl}/api/v1${apiPath}`, {
    method,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(method !== "GET" ? { "Idempotency-Key": crypto.randomUUID() } : {}),
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  const data = await resp.json().catch(() => null);
  return { status: resp.status, ok: resp.ok, data };
}

async function signInWithToken(page, baseUrl, token) {
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
  await page.evaluate((t) => {
    sessionStorage.setItem("nsched.token", t);
    window.history.replaceState(null, "", "/#/workbench");
  }, token);
  await page.reload();
  await page.locator(".ward-select").first().waitFor();
}

async function selectWardByName(page, wardName) {
  const sel = page.locator(".ward-select").first();
  if (!(await sel.innerText()).includes(wardName)) {
    await sel.click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: wardName }).click();
  }
}

async function selectPeriodByLabel(page, label) {
  await page.locator(".period-select").click();
  const dropdown = page.locator(".ant-select-dropdown:visible").last();
  await dropdown.waitFor();
  await dropdown.locator(".ant-select-item-option", { hasText: label }).first().click();
}

export async function verifyS31WeeklyApproval(args) {
  const { page, baseUrl, wardId, token, deptHeadNurseToken, specialistToken } = args;
  assert.ok(deptHeadNurseToken, "S31 requires deptHeadNurseToken");
  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  await page.setViewportSize({ width: 1440, height: 900 });

  // 1. Verify 30-nurse synthetic ward config & ensure standby shift type SB exists
  const meResp = await apiJson(baseUrl, token, "GET", "/me");
  assert.ok(meResp.ok, "S31 /me");
  const wardName = meResp.data.wards.find((w) => w.id === wardId)?.name;
  assert.ok(wardName, "S31 ward name resolved");

  const staffResp = await apiJson(baseUrl, token, "GET", `/wards/${wardId}/staff`);
  assert.ok(staffResp.ok, "S31 list staff");
  const activeStaff = staffResp.data.filter((s) => !s.archived);
  check(activeStaff.length >= 30, `S31 AC-07: ward has ${activeStaff.length} (>= 30) active nurses`);

  const shiftsResp = await apiJson(baseUrl, token, "GET", `/wards/${wardId}/shift-types`);
  assert.ok(shiftsResp.ok, "S31 list shift-types");
  let sbShift = shiftsResp.data.find((s) => s.code === "SB" && !s.archived);
  if (!sbShift) {
    const createSb = await apiJson(baseUrl, token, "POST", `/wards/${wardId}/shift-types`, {
      code: "SB",
      display_name: "备班",
      color: "#722ed1",
      state: "work",
      segments: [{ start: "17:00", end: "21:00", day_offset: 0 }],
      paid_minutes: 240,
      tags: ["standby"],
      counts_as_work_day: false,
      counts_as_rest_day: false,
    });
    assert.ok(createSb.ok, `S31 create SB shift failed: ${createSb.status} ${JSON.stringify(createSb.data)}`);
    sbShift = createSb.data;
  }
  check(Boolean(sbShift && sbShift.tags.includes("standby")), "S31 AC-07: standby shift SB is configured");

  // Optional check: specialist has no publish permission on API
  if (specialistToken) {
    const specMe = await apiJson(baseUrl, specialistToken, "GET", "/me");
    check(specMe.ok && specMe.data.role === "scheduler_specialist", "S31 AC-04: specialist token authenticated");
  }

  // 2. Create a 7-day approval_required=true period via UI PeriodModal
  await signInWithToken(page, baseUrl, token);
  await selectWardByName(page, wardName);
  await btn(page, "新建周期").click();
  await page.locator(".ant-modal").waitFor();
  const rangeInputs = page.locator(".ant-modal .ant-picker-range input");
  await rangeInputs.nth(0).click();
  await rangeInputs.nth(0).fill("2045-01-09");
  await rangeInputs.nth(0).press("Enter");
  await rangeInputs.nth(1).fill("2045-01-15");
  await rangeInputs.nth(1).press("Enter");
  await page.locator(".ant-modal .ant-switch").click();
  await btn(page, "创建").click();
  await page.locator(".ant-modal").waitFor({ state: "hidden" });

  const periodsResp = await apiJson(baseUrl, token, "GET", `/wards/${wardId}/periods`);
  assert.ok(periodsResp.ok, "S31 list periods");
  const period = periodsResp.data.find((p) => p.start_date === "2045-01-09" && p.end_date === "2045-01-15");
  assert.ok(period, "S31 approval period created");
  check(period.approval_required === true && period.days === 7, "S31 AC-07: created 7-day period with approval_required=true via PeriodModal");

  // 3. Generate & solve via real solver worker
  await selectPeriodByLabel(page, "2045-01-09 至 2045-01-15");
  await btn(page, "生成班表").click();
  await page.locator(".grid-scroll").waitFor({ timeout: 60000 });
  await page.getByText("当前违规 0 处", { exact: true }).waitFor({ timeout: 60000 });
  check(true, "S31 AC-07: 30x7 roster generated and solved with 0 violations");

  // Verify draft dashed border frame
  const draftFrame = await page.evaluate(() => {
    const surface = document.querySelector(".roster-surface");
    const grid = surface?.querySelector(".grid-scroll");
    return {
      status: surface?.getAttribute("data-workflow-status"),
      borderStyle: grid ? getComputedStyle(grid).borderTopStyle : null,
    };
  });
  check(
    draftFrame.status === "draft" && draftFrame.borderStyle === "dashed",
    "S31 AC-06: draft state displays dashed border frame on roster surface",
  );

  // 4. Open CellPopover, verify 150ms compliance dots, attach SB to form dual-pill, verify instant validation
  const v1Resp = await apiJson(baseUrl, token, "GET", `/wards/${wardId}/periods/${period.id}/rosters/1`);
  assert.ok(v1Resp.ok, "S31 fetch v1");
  // Pick a nurse with day shift "A" on 2045-01-09 so attaching SB (17:00-21:00) is non-overlapping and compliant
  let targetStaff = Object.keys(v1Resp.data.cells).sort().find((code) => v1Resp.data.cells[code]?.[0] === "A");
  if (!targetStaff) targetStaff = Object.keys(v1Resp.data.cells).sort()[0];
  const targetDate = "2045-01-09";
  const targetCell = page.locator(`[data-cell="${targetStaff}|${targetDate}"]`);
  await targetCell.scrollIntoViewIfNeeded();
  await targetCell.click();

  const popover = page.getByRole("dialog", { name: "选择班次" });
  await popover.waitFor();
  await page.locator('.cell-editor[data-candidates-loading="false"]').waitFor({ timeout: 10000 });

  const candidateInfo = await popover.evaluate((el) => {
    const primaryOpts = [...el.querySelectorAll(".shift-option")];
    const dots = el.querySelectorAll(".shift-option .compliance-dot");
    const okDots = el.querySelectorAll(".shift-option .compliance-dot.ok");
    const sbBtn = el.querySelector('.oncall-option[data-oncall-code="SB"]');
    return {
      ms: Number(el.getAttribute("data-candidates-ms") ?? "999"),
      primaryCount: primaryOpts.length,
      dotCount: dots.length,
      okDotCount: okDots.length,
      firstOptionText: primaryOpts[0]?.textContent?.trim() ?? "",
      hasSbOncall: Boolean(sbBtn),
      sbCompliant: sbBtn?.getAttribute("data-compliant"),
    };
  });
  check(
    candidateInfo.dotCount === candidateInfo.primaryCount && candidateInfo.okDotCount > 0,
    `S31 AC-06: CellPopover renders compliance dots after shift text (${candidateInfo.dotCount} dots, ${candidateInfo.ms} ms)`,
  );
  check(
    candidateInfo.ms <= 150,
    `S31 AC-06: cell-candidates server evaluation ${candidateInfo.ms} ms <= 150 ms`,
  );
  check(
    /^[A-Za-z0-9\u4e00-\u9fa5]+ /.test(candidateInfo.firstOptionText),
    `S31 AC-05: shift-option preserves clean code prefix ("${candidateInfo.firstOptionText}")`,
  );
  check(candidateInfo.hasSbOncall, "S31 AC-05: same-day oncall section exposes SB via .oncall-option");

  const [validateResp] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith(`/periods/${period.id}/rosters/validate`) && r.ok()),
    popover.locator('.oncall-option[data-oncall-code="SB"]').click(),
  ]);
  const validateJson = await validateResp.json();
  await page.keyboard.press("Escape");
  await popover.waitFor({ state: "hidden" });

  await targetCell.locator('.shift-pill.dual-pill[data-oncall-code="SB"]').waitFor();
  check(
    validateJson.hard_violations === 0,
    `S31 AC-05: dual-pill rendered and instant validation passed (${validateJson.hard_violations} violations)`,
  );

  // 5. Save v2 and submit for approval
  await btn(page, "保存").click();
  await page.getByText(/第 2 版（当前）/).waitFor();
  await page.getByText("当前违规 0 处", { exact: true }).waitFor();

  const publishDisabledBeforeApproval = await btn(page, "发布").isDisabled();
  check(publishDisabledBeforeApproval, "S31 AC-01: publish button is disabled before approval");

  await btn(page, "送审").click();
  await page.locator('[data-workflow-badge="pending_approval"]').waitFor();
  check(true, "S31 AC-01: v2 submitted -> workflow status becomes 待审批");

  const periodPending = await apiJson(baseUrl, token, "GET", `/wards/${wardId}/periods/${period.id}`);
  const v2ApprovalId = periodPending.data?.active_approval?.id;
  assert.ok(v2ApprovalId, "S31 v2 approval id present");

  // 6. Edit during pending_approval -> v3 saved -> original v2 approval auto-invalidated (anti-overwrite)
  // Pick a nurse with day shift "A" on 2045-01-10 so attaching SB (17:00-21:00) has zero time overlap
  // and does not convert a rest day ("休") into ONCALL_ONLY (which would violate weekly rest rules).
  const targetStaff2 =
    Object.keys(v1Resp.data.cells)
      .sort()
      .find((code) => v1Resp.data.cells[code]?.[1] === "A") ??
    targetStaff;
  const targetCell2 = page.locator(`[data-cell="${targetStaff2}|2045-01-10"]`);
  await targetCell2.scrollIntoViewIfNeeded();
  await targetCell2.click();
  await popover.waitFor();
  await page.locator('.cell-editor[data-candidates-loading="false"]').waitFor({ timeout: 10000 });
  await popover.locator('.oncall-option[data-oncall-code="SB"]').click();
  await page.keyboard.press("Escape");
  await popover.waitFor({ state: "hidden" });
  await btn(page, "保存").click();
  await page.getByText(/第 3 版（当前）/).waitFor();
  await page.locator('[data-workflow-badge="draft"]').waitFor();
  check(true, "S31 AC-02: editing during pending_approval auto-invalidates v2 approval and returns to draft");

  // Verify stale v2 approval cannot overwrite v3 (Node-side API call so browser has 0 4xx)
  const staleApprove = await apiJson(
    baseUrl,
    deptHeadNurseToken,
    "POST",
    `/wards/${wardId}/periods/${period.id}/approvals/${v2ApprovalId}/approve`,
    { expected_version: 2 },
  );
  check(
    staleApprove.status === 409,
    `S31 AC-02: stale v2 approval rejected with 409 (got ${staleApprove.status})`,
  );

  // Re-submit v3
  await page.getByText("当前违规 0 处", { exact: true }).waitFor();
  await btn(page, "送审").click();
  await page.locator('[data-workflow-badge="pending_approval"]').waitFor();
  check(true, "S31 AC-02: v3 re-submitted for approval");

  // 7. Switch to dept_head_nurse -> approve -> PC publish
  await signInWithToken(page, baseUrl, deptHeadNurseToken);
  await selectWardByName(page, wardName);
  await selectPeriodByLabel(page, "2045-01-09 至 2045-01-15");
  await page.locator('[data-workflow-badge="pending_approval"]').waitFor();

  await btn(page, "审批通过").click();
  await page.locator('[data-workflow-badge="approved"]').waitFor();
  check(true, "S31 AC-01/04: dept_head_nurse approved v3 -> status becomes 已审批");

  await btn(page, "发布").click();
  const confirmModal = page.locator(".ant-modal-confirm");
  await confirmModal.waitFor();
  await confirmModal.getByRole("button", { name: /^发\s*布$/ }).click();
  await page.locator('[data-workflow-badge="published"]').waitFor();
  check(true, "S31 AC-01/07: PC publish succeeded -> status becomes 已发布");

  // 8. Open ApprovalPanel drawer & verify multi-dimensional filtering
  await btn(page, "审批记录").click();
  const drawer = page.getByRole("dialog", { name: "审批记录" });
  await drawer.waitFor();
  await drawer.locator(".ant-table-row").first().waitFor();
  const initialRowCount = await drawer.locator(".ant-table-row").count();
  check(initialRowCount >= 2, `S31 AC-04: approval drawer shows invalidated + approved history (${initialRowCount} rows)`);

  // Filter by status = 已审批
  await drawer.locator(".approval-filters .ant-select").nth(0).click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "已审批" }).click();
  await page.waitForTimeout(300);
  const approvedText = await drawer.locator(".ant-table-tbody").innerText();
  check(approvedText.includes("已审批") && !approvedText.includes("已失效"), "S31 AC-04: approval drawer filters by status=approved");

  // Filter by approver = 演示科护士长
  await drawer.locator(".approval-filters .ant-select").last().click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "演示科护士长" }).click();
  await page.waitForTimeout(300);
  const approverRows = await drawer.locator(".ant-table-row").count();
  check(approverRows >= 1, "S31 AC-04: approval drawer filters by decided_by approver");

  await drawer.getByRole("button", { name: /Close|关闭/i }).click();
  await drawer.waitFor({ state: "hidden" });

  // 9. Statistics tab & PrintView verification
  await page.getByRole("tab", { name: "统计", exact: true }).click();
  await page.locator(".insights .ant-table").waitFor();
  check(true, "S31 AC-07: statistics tab renders for published multi-assignment roster");

  await page.goto(`${baseUrl}/#/print/${wardId}/${period.id}/3`);
  await page.locator(".print-table").waitFor();
  const printState = await page.evaluate(() => ({
    hasWatermark: Boolean(document.querySelector(".watermark")),
    heading: document.querySelector(".print-view h2")?.textContent ?? "",
    dualCount: document.querySelectorAll(".print-dual").length,
  }));
  check(
    !printState.hasWatermark && printState.heading.includes("已发布") && printState.dualCount >= 1,
    `S31 AC-07: PrintView has no draft watermark and renders ${printState.dualCount} dual-pill cell(s)`,
  );

  // 10. Desktop 1440x900 and Mobile 390x844 zero horizontal overflow
  await page.goto(`${baseUrl}/#/workbench`);
  await page.locator(".grid-scroll").waitFor();
  const desktopOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  check(desktopOverflow, "S31 AC-07: desktop 1440x900 has zero horizontal overflow");

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  const mobileOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  check(mobileOverflow, "S31 AC-07: mobile 390x844 has zero horizontal overflow");

  // Restore viewport and head_nurse session for caller
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, baseUrl, token);
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyS31WeeklyApproval(args), { withWorker: true });
}
