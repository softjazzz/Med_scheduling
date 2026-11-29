// S37 (4D): Three-caliber work hours & dual-caliber reconcile, three comp-leave modes
// (tiered_custom / standard_hours / monthly_fixed) + accrual/redeem, night allowance standards
// -> ward claim submit -> mobile approve/settle 403 PUBLISH_PC_ONLY -> PC approve & month-end
// freeze -> settled-month correction rollover + deduplicated retry -> delta filter & .xlsx export,
// head_nurse 8-item sider compatibility, and #/mobile 390x844 nurse desensitized card with 0px
// horizontal overflow (AC-08, AC-09).
//
// Runs either standalone (`node web/e2e/s37-hours-comp-night-allowance.mjs`) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import { rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

async function signInWithToken(page, token, hash = "#/hours-payroll") {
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

async function selectMonth(page, month) {
  const input = page.locator('[data-testid="hours-payroll-month-input"]');
  await input.waitFor({ timeout: 10000 });
  await input.fill(month);
  await page.waitForTimeout(300);
}

async function selectWardByName(page, wardName) {
  const sel = page.locator(".ward-select").first();
  await sel.waitFor({ timeout: 10000 });
  const currentText = await sel.innerText();
  if (currentText.includes(wardName)) return;
  await sel.click();
  const dd = page.locator(".ant-select-dropdown:visible").last();
  await dd.waitFor({ timeout: 5000 });
  await dd.locator(".ant-select-item-option", { hasText: wardName }).first().click();
  await page.waitForTimeout(300);
}

export async function verifyS37HoursCompNightAllowance(args) {
  const { page, baseUrl, token, s37 } = args;
  assert.ok(s37?.head_nurse_token, "S37 requires s37.head_nurse_token from e2e_env.py");
  assert.ok(
    s37?.nursing_dept_writer_token,
    "S37 requires s37.nursing_dept_writer_token from e2e_env.py",
  );
  assert.ok(s37?.nurse_token, "S37 requires s37.nurse_token from e2e_env.py");

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  const apiCall = async (method, suffix, body, authToken, extraHeaders = {}) => {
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

  // =========================================================================
  // 1. Desktop 1440x900: head_nurse PC sider strictly 8 items + header link
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, token, "#/workbench");

  const siderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(
    siderCount === 8,
    `S37 AC-08: head_nurse PC sider keeps strictly 8 menu items (${siderCount})`,
  );

  const headerLink = page.locator('[data-testid="header-hours-payroll-link"]');
  await headerLink.waitFor({ timeout: 10000 });
  await headerLink.click();
  await page.locator('[data-testid="hours-payroll-page"]').waitFor({ timeout: 10000 });
  check(true, "S37 AC-08: header-hours-payroll-link navigates to #/hours-payroll");

  // =========================================================================
  // 2. Tab 1: Three-caliber work hours & dual-caliber reconciliation + supplement
  // =========================================================================
  await signInWithToken(page, s37.head_nurse_token, "#/hours-payroll");
  await selectMonth(page, s37.month);

  const hp01Row = page.locator('[data-testid="wh-reconcile-table"] .ant-table-row', {
    hasText: "HP01",
  });
  await hp01Row.waitFor({ timeout: 10000 });
  const hp01Text = await hp01Row.innerText();
  check(
    hp01Text.includes("840") && hp01Text.includes("480") && hp01Text.includes("360"),
    "S37 AC-02/08: dual-caliber reconcile separates workload (840m) vs performance (480m, diff 360m)",
  );

  // Add controlled adjusted supplement via UI
  await page.locator('[data-testid="wh-supplement-btn"]').click();
  const suppModal = page.locator('[data-testid="wh-supplement-modal"]');
  await suppModal.waitFor({ timeout: 5000 });
  await suppModal.locator('[data-testid="supp-note-input"]').fill("S37界面受控补录加班");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("受控补录工时已落账").waitFor({ timeout: 10000 });
  await page
    .locator('[data-testid="wh-entries-table"] .ant-table-row', { hasText: "S37界面受控补录加班" })
    .waitFor({ timeout: 10000 });
  check(true, "S37 AC-01/08: controlled supplement entry recorded and shown in three-caliber table");

  // =========================================================================
  // 3. Tab 2: Three comp-leave modes config, preview, accrue & redeem
  // =========================================================================
  await page.getByRole("tab", { name: "调休规则与余额" }).click();
  await page.locator('[data-testid="comp-leave-tab"]').waitFor({ timeout: 10000 });

  const pickCompMode = async (labelText) => {
    await page.locator('[data-testid="comp-mode-select"]').click();
    const dd = page.locator(".ant-select-dropdown:visible").last();
    await dd.waitFor({ timeout: 5000 });
    await dd.locator(".ant-select-item-option", { hasText: labelText }).first().click();
  };

  // Mode A: tiered_custom preview (300 -> 240 min / 0.50 day)
  await pickCompMode("阶梯式自定义");
  await page.locator('[data-testid="comp-tiers-editor"]').waitFor({ timeout: 5000 });
  await page.locator('[data-testid="comp-preview-excess-input"]').fill("300");
  await page.locator('[data-testid="comp-preview-btn"]').click();
  await page
    .locator('[data-testid="comp-preview-result"]', { hasText: "240 分钟（0.50 天）" })
    .waitFor({ timeout: 10000 });

  // Mode B: standard_hours preview (600 -> 480 min / 1.00 day)
  await pickCompMode("按标准工时折算");
  await page.locator('[data-testid="comp-preview-excess-input"]').fill("600");
  await page.locator('[data-testid="comp-preview-btn"]').click();
  await page
    .locator('[data-testid="comp-preview-result"]', { hasText: "480 分钟（1.00 天）" })
    .waitFor({ timeout: 10000 });

  // Mode C: monthly_fixed save (2.0 days + overtime 240 -> 1200 min / 2.50 days)
  await pickCompMode("按月固定天数");
  await page.locator('[data-testid="comp-monthly-fixed-editor"]').waitFor({ timeout: 5000 });
  await page.locator('[data-testid="comp-preview-excess-input"]').fill("240");
  await page.locator('[data-testid="comp-preview-btn"]').click();
  await page
    .locator('[data-testid="comp-preview-result"]', { hasText: "1200 分钟（2.50 天）" })
    .waitFor({ timeout: 10000 });

  await page.locator('[data-testid="comp-rules-save-btn"]').click();
  await page.getByText("工时与调休规则已保存（按月固定天数）").waitFor({ timeout: 10000 });
  check(true, "S37 AC-03/08: all three comp-leave modes previewed and monthly_fixed saved via UI");

  // Accrue comp leave for HP01 (excess 240 -> +1200 min)
  await page.locator('[data-testid="comp-accrue-btn"]').click();
  const accrueModal = page.locator('[data-testid="comp-accrue-modal"]');
  await accrueModal.waitFor({ timeout: 5000 });
  await accrueModal.locator('[data-testid="accrue-excess-input"]').fill("240");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("调休计提成功：+1200 分钟（2.5 天）").waitFor({ timeout: 10000 });

  // Redeem 240 min -> remaining 960 min (2.00 days)
  await page.locator('[data-testid="comp-redeem-btn"]').click();
  const redeemModal = page.locator('[data-testid="comp-redeem-modal"]');
  await redeemModal.waitFor({ timeout: 5000 });
  await redeemModal.locator('[data-testid="redeem-minutes-input"]').fill("240");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText(/调休核销成功，当前剩余 960 分钟/).waitFor({ timeout: 10000 });
  await page
    .locator('[data-testid="comp-balances-table"] .ant-table-row', { hasText: "960 分钟" })
    .waitFor({ timeout: 10000 });
  check(true, "S37 AC-03/08: comp-leave accrued (+1200m) and redeemed (-240m -> 960m) via UI");

  // =========================================================================
  // 4. Tab 3: Night allowance standard -> claim submit -> H5 403 -> PC approve/freeze
  //    -> settled correction rollover + dedup retry -> delta filter & .xlsx export
  // =========================================================================
  // 4.1 nursing_dept configures night allowance standard for N (¥120.00)
  await signInWithToken(page, s37.nursing_dept_writer_token, "#/hours-payroll");
  await selectWardByName(page, "工时夜班费验收病区");
  await selectMonth(page, s37.month);
  await page.getByRole("tab", { name: "夜班费申报与冻结差额" }).click();
  await page.locator('[data-testid="night-allowance-tab"]').waitFor({ timeout: 10000 });

  await page.locator('[data-testid="night-std-add-btn"]').click();
  const stdModal = page.locator('[data-testid="night-std-modal"]');
  await stdModal.waitFor({ timeout: 5000 });
  await stdModal.locator('[data-testid="std-shift-code-input"]').fill("N");
  await stdModal.locator('[data-testid="std-amount-cents-input"]').fill("12000");
  await stdModal.locator('[data-testid="std-effective-from-input"]').fill("2026-01-01");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("夜班费标准已创建").waitFor({ timeout: 10000 });
  await page
    .locator('[data-testid="night-standards-table"] .ant-table-row', { hasText: "¥120.00" })
    .waitFor({ timeout: 10000 });
  check(true, "S37 AC-04/08: nursing_dept creates versioned night allowance standard (¥120.00)");

  // 4.2 head_nurse generates & submits 2026-11 claim
  await signInWithToken(page, s37.head_nurse_token, "#/hours-payroll");
  await selectMonth(page, s37.month);
  await page.getByRole("tab", { name: "夜班费申报与冻结差额" }).click();
  await page.locator('[data-testid="night-claim-generate-btn"]').click();
  await page.getByText(/2026-11 夜班费申报草案已生成/).waitFor({ timeout: 10000 });
  await page.locator('[data-testid="night-claim-submit-btn-2026-11"]').click();
  await page.getByText("2026-11 夜班费申报已提交护理部审核").waitFor({ timeout: 10000 });
  check(true, "S37 AC-04/08: head_nurse generates and submits 2026-11 night allowance claim");

  // 4.3 Verify mobile channel approve & settle are blocked with 403 PUBLISH_PC_ONLY
  const claimsRes = await apiCall(
    "GET",
    `/hours-payroll/night-claims?ward_id=${s37.ward_id}&settlement_month=${s37.month}`,
    undefined,
    s37.nursing_dept_writer_token,
  );
  assert.ok(claimsRes.ok && claimsRes.data.claims.length === 1, "expected 2026-11 claim");
  const claim202611 = claimsRes.data.claims[0];
  const h5Approve = await apiCall(
    "POST",
    `/hours-payroll/night-claims/${claim202611.id}/approve`,
    { expected_version: claim202611.version, review_note: "移动端尝试审核" },
    s37.nursing_dept_writer_token,
    { "X-Client-Channel": "h5" },
  );
  check(
    h5Approve.status === 403 && h5Approve.data?.code === "PUBLISH_PC_ONLY",
    `S37 AC-04: mobile channel approve rejected with 403 PUBLISH_PC_ONLY (got ${h5Approve.status} ${h5Approve.data?.code})`,
  );

  // 4.4 nursing_dept approves & settles (freezes) 2026-11 on PC
  await signInWithToken(page, s37.nursing_dept_writer_token, "#/hours-payroll");
  await selectWardByName(page, "工时夜班费验收病区");
  await selectMonth(page, s37.month);
  await page.getByRole("tab", { name: "夜班费申报与冻结差额" }).click();
  await page.locator('[data-testid="night-claim-approve-btn-2026-11"]').click();
  await page.getByText("2026-11 夜班费申报审核通过").waitFor({ timeout: 10000 });

  // Also check mobile channel settle returns 403 PUBLISH_PC_ONLY
  const h5Settle = await apiCall(
    "POST",
    `/hours-payroll/night-claims/${claim202611.id}/settle`,
    { expected_version: claim202611.version + 1 },
    s37.nursing_dept_writer_token,
    { "X-Client-Channel": "h5" },
  );
  check(
    h5Settle.status === 403 && h5Settle.data?.code === "PUBLISH_PC_ONLY",
    `S37 AC-04: mobile channel settle rejected with 403 PUBLISH_PC_ONLY (got ${h5Settle.status} ${h5Settle.data?.code})`,
  );

  // P1-14: On approved claim, nursing_dept can click "退回重算" -> head_nurse regenerates & resubmits
  // -> nursing_dept re-approves & freezes via UI (full stale-claim recovery loop)
  const approvedRejectBtn = page.locator('[data-testid="night-claim-reject-btn-2026-11"]');
  await approvedRejectBtn.waitFor({ timeout: 10000 });
  check(
    (await approvedRejectBtn.innerText()).includes("退回重算"),
    "P1-14: approved claim shows 退回重算 button for nursing_dept",
  );
  await approvedRejectBtn.click();
  await page.locator('[data-testid="claim-reject-note-input"]').waitFor({ timeout: 5000 });
  await page.locator('[data-testid="claim-reject-note-input"]').fill("月结前退回重算以恢复草稿");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("2026-11 夜班费申报已退回病区修改").waitFor({ timeout: 10000 });
  await page
    .locator('[data-testid="night-claims-table"] .ant-table-row', { hasText: "已退回" })
    .waitFor({ timeout: 10000 });

  await signInWithToken(page, s37.head_nurse_token, "#/hours-payroll");
  await selectMonth(page, s37.month);
  await page.getByRole("tab", { name: "夜班费申报与冻结差额" }).click();
  await page.locator('[data-testid="night-claim-generate-btn"]').click();
  await page.getByText(/2026-11 夜班费申报草案已生成/).waitFor({ timeout: 10000 });
  await page.locator('[data-testid="night-claim-submit-btn-2026-11"]').click();
  await page.getByText("2026-11 夜班费申报已提交护理部审核").waitFor({ timeout: 10000 });

  await signInWithToken(page, s37.nursing_dept_writer_token, "#/hours-payroll");
  await selectWardByName(page, "工时夜班费验收病区");
  await selectMonth(page, s37.month);
  await page.getByRole("tab", { name: "夜班费申报与冻结差额" }).click();
  await page.locator('[data-testid="night-claim-approve-btn-2026-11"]').click();
  await page.getByText("2026-11 夜班费申报审核通过").waitFor({ timeout: 10000 });
  check(
    true,
    "P1-14: approved claim rejected via UI -> regenerated & resubmitted -> re-approved cleanly",
  );

  await page.locator('[data-testid="night-claim-settle-btn-2026-11"]').click();
  await page.getByText("2026-11 已月结冻结，原月快照与工时已锁定").waitFor({ timeout: 10000 });
  await page
    .locator('[data-testid="night-claims-table"] .ant-table-row', { hasText: "已月结冻结" })
    .waitFor({ timeout: 10000 });
  check(true, "S37 AC-04/05: nursing_dept approves and freezes 2026-11 claim on PC");

  // 4.5 head_nurse submits settled-month correction -> rolls over to 2026-12 + dedup retry
  await signInWithToken(page, s37.head_nurse_token, "#/hours-payroll");
  await selectMonth(page, s37.month);
  await page.getByRole("tab", { name: "夜班费申报与冻结差额" }).click();

  const fixedCorrKey = `s37-e2e-corr:${s37.night_entry_id}`;
  const submitCorrectionViaUi = async () => {
    await page.locator('[data-testid="night-claim-correct-btn-2026-11"]').click();
    const corrModal = page.locator('[data-testid="delta-correction-modal"]');
    await corrModal.waitFor({ timeout: 5000 });
    await corrModal.locator('[data-testid="corr-key-input"]').fill(fixedCorrKey);
    await corrModal.locator('[data-testid="corr-reason-input"]').fill("跨月夜班差额补正");
    await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  };

  await submitCorrectionViaUi();
  await page
    .getByText("已结算更正成功：原月 2026-11 保持不变，差额顺延入账至 2026-12")
    .waitFor({ timeout: 10000 });
  await page
    .locator('[data-testid="night-deltas-table"] .ant-table-row', { hasText: "2026-12" })
    .waitFor({ timeout: 10000 });
  check(true, "S37 AC-05/09: settled-month correction rolls over to 2026-12 without mutating 2026-11");

  // Retry exact same correction -> deduplicated notice, still only 1 delta row
  await submitCorrectionViaUi();
  await page.locator('[data-testid="delta-deduplicated-alert"]').waitFor({ timeout: 10000 });
  const deltaRowsCount = await page
    .locator('[data-testid="night-deltas-table"] .ant-table-row')
    .count();
  check(
    deltaRowsCount === 1,
    `S37 AC-05/09: duplicate correction retry shows deduplicated banner and keeps strictly 1 delta row (${deltaRowsCount})`,
  );

  // Filter deltas & export .xlsx
  await page.locator('[data-testid="delta-filter-original-month"]').fill("2026-11");
  await page.locator('[data-testid="delta-filter-target-month"]').fill("2026-12");
  await page.locator('[data-testid="delta-filter-apply-btn"]').click();
  await page
    .locator('[data-testid="night-deltas-table"] .ant-table-row', { hasText: "跨月夜班差额补正" })
    .waitFor({ timeout: 10000 });

  const [downloadEv] = await Promise.all([
    page.waitForEvent("download"),
    page.locator('[data-testid="delta-export-btn"]').click(),
  ]);
  const xlsxPath = path.join(tmpdir(), `s37-deltas-${Date.now()}.xlsx`);
  await downloadEv.saveAs(xlsxPath);
  const xlsxSize = statSync(xlsxPath).size;
  rmSync(xlsxPath, { force: true });
  check(
    downloadEv.suggestedFilename().endsWith(".xlsx") && xlsxSize > 1000,
    `S37 AC-05/09: settlement deltas exported as Excel (${downloadEv.suggestedFilename()}, ${xlsxSize} bytes)`,
  );

  // =========================================================================
  // 5. Mobile 390x844: Nurse desensitized hours & comp-leave card + 0px overflow
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });
  await signInWithToken(page, s37.nurse_token, "#/mobile");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  const mobileCard = page.locator('[data-testid="mobile-hours-comp-card"]');
  await mobileCard.waitFor({ timeout: 10000 });
  const cardText = await mobileCard.innerText();
  check(
    cardText.includes("960 分钟") && cardText.includes("840"),
    "S37 AC-06/08: #/mobile nurse card displays own workload minutes (840) and comp balance (960m)",
  );
  const forbiddenTerms = ["夜班费", "单价", "¥", "绩效工时", "应付总额"];
  const leaked = forbiddenTerms.filter((t) => cardText.includes(t));
  check(
    leaked.length === 0,
    `S37 AC-06/09: #/mobile nurse card strictly hides salary/night-allowance/performance fields (leaked=${leaked.join(",") || "none"})`,
  );

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    overflow <= 1,
    `S37 AC-09: #/mobile nurse hours & comp card has 0px horizontal overflow at 390px (delta=${overflow}px)`,
  );

  // Restore desktop viewport for any subsequent checks
  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

const isMain =
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isMain) {
  await runBrowserAcceptance(verifyS37HoursCompNightAllowance, { withWorker: false });
}
