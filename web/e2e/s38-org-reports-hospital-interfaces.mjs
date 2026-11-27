// S38 (4E): Five-dimensional x three-caliber organization reports & .xlsx export,
// hospital interface contracts (HR sync w/ idempotent dedup, gate attendance punches w/
// cross-midnight & frozen-month delta rollover, performance incremental push / explicit replay /
// .xlsx export, mobile channel 403 PUBLISH_PC_ONLY), Excel temporary supplement (template ->
// dry-run preview -> idempotent commit), head_nurse 8-item PC sider invariant, and 390x844
// 0px horizontal overflow for both head_nurse and nurse (desensitized personal report).
//
// Runs standalone (`node web/e2e/s38-org-reports-hospital-interfaces.mjs`) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import { rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

async function signInWithToken(page, token, hash = "#/org-reports") {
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

async function selectAntOption(page, testId, optionText) {
  const sel = page.locator(`[data-testid="${testId}"]`).first();
  await sel.waitFor({ timeout: 10000 });
  await sel.click();
  const dd = page.locator(".ant-select-dropdown:visible").last();
  await dd.waitFor({ timeout: 5000 });
  await dd.locator(".ant-select-item-option", { hasText: optionText }).first().click();
  await page.waitForTimeout(250);
}

async function selectMonth(page, month) {
  const input = page.locator('[data-testid="org-reports-month-input"]');
  await input.waitFor({ timeout: 10000 });
  await input.fill(month);
  await page.waitForTimeout(300);
}

export async function verifyS38OrgReportsHospitalInterfaces(args) {
  const { page, baseUrl, token, s38 } = args;
  assert.ok(s38?.head_nurse_token, "S38 requires s38.head_nurse_token from e2e_env.py");
  assert.ok(
    s38?.nursing_dept_writer_token,
    "S38 requires s38.nursing_dept_writer_token from e2e_env.py",
  );
  assert.ok(s38?.nurse_token, "S38 requires s38.nurse_token from e2e_env.py");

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
  // 1. Desktop 1440x900: head_nurse PC sider strictly 8 items + header & Statistics links
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, token, "#/workbench");

  const siderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(
    siderCount === 8,
    `S38 AC-08: head_nurse PC sider keeps strictly 8 menu items (${siderCount})`,
  );

  await page.locator('[data-testid="header-org-reports-link"]').click();
  await page.locator('[data-testid="org-reports-page"]').waitFor({ timeout: 10000 });
  check(true, "S38 AC-08: header-org-reports-link navigates to #/org-reports");

  await page.goto(`${baseUrl}/#/statistics`);
  await page.locator('[data-testid="statistics-org-reports-link"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="statistics-org-reports-link"]').click();
  await page.locator('[data-testid="org-reports-page"]').waitFor({ timeout: 10000 });
  check(true, "S38 AC-08: statistics-org-reports-link navigates to #/org-reports");

  // =========================================================================
  // 2. Tab 1: Five dimensions x three calibers + independent metric override + .xlsx export
  // =========================================================================
  await signInWithToken(page, s38.nursing_dept_writer_token, "#/org-reports");
  await selectMonth(page, s38.month);

  // Check all 5 dimensions: campus, department, ward, staff_level, staff
  await selectAntOption(page, "org-report-group-by", "院区");
  await page
    .locator('[data-testid="org-report-table"] .ant-table-row', { hasText: "S38_CAMPUS" })
    .waitFor({ timeout: 10000 });

  await selectAntOption(page, "org-report-group-by", "大科");
  await page
    .locator('[data-testid="org-report-table"] .ant-table-row', { hasText: "S38_DEPT" })
    .waitFor({ timeout: 10000 });

  await selectAntOption(page, "org-report-group-by", "病区");
  await page
    .locator('[data-testid="org-report-table"] .ant-table-row', { hasText: "S38W" })
    .waitFor({ timeout: 10000 });

  await selectAntOption(page, "org-report-group-by", "职级");
  await page
    .locator('[data-testid="org-report-table"] .ant-table-row', { hasText: "N2" })
    .waitFor({ timeout: 10000 });
  await page
    .locator('[data-testid="org-report-table"] .ant-table-row', { hasText: "N3" })
    .waitFor({ timeout: 10000 });

  await selectAntOption(page, "org-report-group-by", "个人");
  await selectAntOption(page, "org-report-ward-filter", s38.ward_name);
  const or01Row = page.locator('[data-testid="org-report-table"] .ant-table-row', {
    hasText: "OR01",
  });
  await or01Row.waitFor({ timeout: 10000 });
  check(true, "S38 AC-01/08: five dimensions (campus/department/ward/staff_level/staff) drill down cleanly");

  // Switch calibers & apply independent override (global actual_attendance, hours -> published_plan)
  await selectAntOption(page, "org-report-caliber", "实际考勤口径");
  await page.waitForTimeout(250);
  const actualText = await or01Row.innerText();
  check(
    actualText.includes("540 分"),
    "S38 AC-01: actual_attendance caliber shows OR01 actual workload (540 min)",
  );

  await selectAntOption(page, "org-report-hours-caliber", "已发布排班计划");
  await page.waitForTimeout(300);
  const overrideText = await or01Row.innerText();
  check(
    overrideText.includes("600 分") && overrideText.includes("工时:已发布排班计划"),
    "S38 AC-01/08: per-metric caliber override switches OR01 hours to published_plan (600 min) with trace tag",
  );

  // Switch global caliber to approved_adjusted (reset override first)
  await page.locator('[data-testid="org-report-reset-overrides"]').click();
  await selectAntOption(page, "org-report-caliber", "审批调整后班次");
  await page.waitForTimeout(300);
  const adjText = await or01Row.innerText();
  check(
    adjText.includes("720 分"),
    "S38 AC-01: approved_adjusted caliber shows OR01 plan+adjusted workload (720 min)",
  );

  // Export .xlsx
  const [reportDl] = await Promise.all([
    page.waitForEvent("download"),
    page.locator('[data-testid="org-report-export-btn"]').click(),
  ]);
  const reportXlsx = path.join(tmpdir(), `s38-org-report-${Date.now()}.xlsx`);
  await reportDl.saveAs(reportXlsx);
  const reportSize = statSync(reportXlsx).size;
  rmSync(reportXlsx, { force: true });
  check(
    reportDl.suggestedFilename().endsWith(".xlsx") && reportSize > 1000,
    `S38 AC-01/09: org report exported as .xlsx (${reportDl.suggestedFilename()}, ${reportSize} bytes)`,
  );

  // =========================================================================
  // 3. Tab 2: Hospital interfaces (HR sync + dedup, gate attendance w/ frozen-month delta,
  //    performance push + incremental empty + explicit replay + .xlsx, mobile 403)
  // =========================================================================
  await page.getByRole("tab", { name: "院内接口契约与投递台账" }).click();
  await page.locator('[data-testid="hospital-interfaces-tab"]').waitFor({ timeout: 10000 });
  const contractAlert = await page
    .locator('[data-testid="hospital-interfaces-contract-alert"]')
    .innerText();
  check(
    contractAlert.includes("合成契约模式") && contractAlert.includes("17.9"),
    "S38 AC-08: hospital interfaces tab clearly labels synthetic contract mode vs PRD §17.9",
  );

  // 3.1 HR sync + idempotent retry
  await page.locator('[data-testid="hr-sync-delivery-id"]').fill("s38-e2e-hr-001");
  await page.locator('[data-testid="hr-sync-emp-no"]').fill("S38HR901");
  await page.locator('[data-testid="hr-sync-name"]').fill("合成HR同步护士");
  await page.locator('[data-testid="hr-sync-ward-code"]').fill(s38.ward_code);
  await page.locator('[data-testid="hr-sync-submit-btn"]').click();
  await page
    .locator('[data-testid="hr-sync-result"]', { hasText: "同步完成" })
    .waitFor({ timeout: 10000 });

  // Retry exact same delivery_id -> deduplicated
  await page.locator('[data-testid="hr-sync-submit-btn"]').click();
  await page
    .locator('[data-testid="hr-sync-result"]', { hasText: "命中幂等防重" })
    .waitFor({ timeout: 10000 });
  check(true, "S38 AC-02/09: HR master sync succeeds and identical delivery_id retry deduplicates");

  // 3.2 Gate attendance cross-midnight punch hitting frozen month 2026-10 -> delta rollover
  await page.locator('[data-testid="att-delivery-id"]').fill("s38-e2e-att-frozen-001");
  await page.locator('[data-testid="att-punch-id"]').fill("PUNCH-S38-FROZEN-001");
  await page.locator('[data-testid="att-emp-no"]').fill(s38.nurse_emp_no);
  await page.locator('[data-testid="att-ward-code"]').fill(s38.ward_code);
  await page.locator('[data-testid="att-shift-code"]').fill("N");
  await page.locator('[data-testid="att-clock-in"]').fill(`${s38.frozen_month}-15T22:00:00+08:00`);
  await page.locator('[data-testid="att-clock-out"]').fill(`${s38.frozen_month}-16T08:00:00+08:00`);
  await page.locator('[data-testid="att-submit-btn"]').click();
  await page
    .locator('[data-testid="att-result"]', { hasText: "命中已冻结月：已顺延写入差额表" })
    .waitFor({ timeout: 10000 });
  check(
    true,
    "S38 AC-03/09: cross-midnight gate punch in frozen 2026-10 safely routes to settlement_delta_record",
  );

  // 3.3 Performance push (incremental_delta) -> second push empty_no_delta -> explicit replay -> .xlsx
  await page.locator('[data-testid="perf-batch-key"]').fill("s38-e2e-perf-001");
  await page.locator('[data-testid="perf-month"]').fill(s38.month);
  await page.locator('[data-testid="perf-push-btn"]').click();
  await page
    .locator('[data-testid="perf-push-result"]', { hasText: "s38-e2e-perf-001" })
    .waitFor({ timeout: 10000 });
  const firstPerfText = await page.locator('[data-testid="perf-push-result"]').innerText();
  check(
    firstPerfText.includes("已推送") && !firstPerfText.includes("本次推送 0 条"),
    "S38 AC-04/09: initial incremental performance push delivers records",
  );

  // Second incremental push with new batch_key -> 0 new records (no duplicate push)
  await page.locator('[data-testid="perf-batch-key"]').fill("s38-e2e-perf-002");
  await page.locator('[data-testid="perf-push-btn"]').click();
  await page
    .locator('[data-testid="perf-push-result"]', { hasText: "无新增差额" })
    .waitFor({ timeout: 10000 });
  check(
    true,
    "S38 AC-04/09: repeat incremental performance push skips already-pushed records (empty_no_delta)",
  );

  // Explicit replay on s38-e2e-perf-001
  await page.locator('[data-testid="perf-replay-btn-s38-e2e-perf-001"]').click();
  await page.getByText(/已显式重放（累计重放 1 次）/).waitFor({ timeout: 10000 });
  check(true, "S38 AC-04/09: explicit performance batch replay increments replay_count to 1");

  // Export .xlsx for performance batch
  const [perfDl] = await Promise.all([
    page.waitForEvent("download"),
    page.locator('[data-testid="perf-export-btn-s38-e2e-perf-001"]').click(),
  ]);
  const perfXlsx = path.join(tmpdir(), `s38-perf-${Date.now()}.xlsx`);
  await perfDl.saveAs(perfXlsx);
  const perfSize = statSync(perfXlsx).size;
  rmSync(perfXlsx, { force: true });
  check(
    perfDl.suggestedFilename().endsWith(".xlsx") && perfSize > 1000,
    `S38 AC-04/09: performance batch exported as .xlsx (${perfDl.suggestedFilename()}, ${perfSize} bytes)`,
  );

  // 3.4 Mobile channel performance push returns 403 PUBLISH_PC_ONLY
  const h5PerfPush = await apiCall(
    "POST",
    "/integrations/performance/push",
    {
      batch_key: "s38-e2e-perf-h5-blocked",
      settlement_month: s38.month,
      scope_level: "tenant",
      caliber: "actual_attendance",
      push_mode: "incremental_delta",
      contract_mode: "synthetic_contract",
    },
    s38.nursing_dept_writer_token,
    { "X-Client-Channel": "h5" },
  );
  check(
    h5PerfPush.status === 403 && h5PerfPush.data?.code === "PUBLISH_PC_ONLY",
    `S38 AC-06: mobile channel performance push rejected with 403 PUBLISH_PC_ONLY (got ${h5PerfPush.status} ${h5PerfPush.data?.code})`,
  );

  // =========================================================================
  // 4. Tab 3: Excel temporary supplement (template -> dry-run preview -> idempotent commit)
  // =========================================================================
  await signInWithToken(page, s38.head_nurse_token, "#/org-reports");
  await page.getByRole("tab", { name: "Excel 临时异动补录" }).click();
  await page.locator('[data-testid="excel-supplement-tab"]').waitFor({ timeout: 10000 });

  // Download template .xlsx
  const [tplDl] = await Promise.all([
    page.waitForEvent("download"),
    page.locator('[data-testid="excel-supp-template-btn"]').click(),
  ]);
  const tplPath = path.join(tmpdir(), `s38-tpl-${Date.now()}.xlsx`);
  await tplDl.saveAs(tplPath);
  const tplSize = statSync(tplPath).size;
  rmSync(tplPath, { force: true });
  check(
    tplDl.suggestedFilename().endsWith(".xlsx") && tplSize > 1000,
    `S38 AC-05/09: Excel supplement template downloaded (${tplDl.suggestedFilename()}, ${tplSize} bytes)`,
  );

  // Upload fixture -> dry-run preview -> commit -> idempotent retry
  await page.locator('[data-testid="excel-supp-file-input"]').setInputFiles(s38.excel_attendance_file);
  await page.locator('[data-testid="excel-supp-delivery-id"]').fill("s38-e2e-excel-001");
  await page.locator('[data-testid="excel-supp-preview-btn"]').click();
  await page
    .locator('[data-testid="excel-supp-preview-result"]', { hasText: "允许提交" })
    .waitFor({ timeout: 10000 });

  await page.locator('[data-testid="excel-supp-commit-btn"]').click();
  await page
    .locator('[data-testid="excel-supp-commit-result"]', { hasText: "补录提交成功" })
    .waitFor({ timeout: 10000 });

  // Repeat commit with same delivery_id -> deduplicated
  await page.locator('[data-testid="excel-supp-commit-btn"]').click();
  await page
    .locator('[data-testid="excel-supp-commit-result"]', { hasText: "命中幂等防重" })
    .waitFor({ timeout: 10000 });
  check(true, "S38 AC-05/09: Excel temporary supplement dry-run preview and idempotent commit passed");

  // =========================================================================
  // 5. Mobile 390x844: head_nurse & nurse 0px horizontal overflow + nurse desensitization
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });

  // 5.1 head_nurse at 390x844 (with header-today-link + header-org-reports-link)
  await signInWithToken(page, s38.head_nurse_token, "#/org-reports");
  await page.locator('[data-testid="header-org-reports-link"]').waitFor({ timeout: 10000 });
  const headOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    headOverflow <= 1,
    `S38 AC-09: head_nurse #/org-reports has 0px horizontal overflow at 390x844 (delta=${headOverflow}px)`,
  );

  // 5.2 nurse at 390x844: desensitized personal report only, zero leakage, 0px overflow
  await signInWithToken(page, s38.nurse_token, "#/org-reports");
  await page.locator('[data-testid="org-reports-nurse-view"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="nurse-report-month-input"]').fill(s38.month);
  await page.locator('[data-testid="nurse-report-card"]').waitFor({ timeout: 10000 });
  await page.waitForTimeout(300);

  const nurseViewText = await page.locator('[data-testid="org-reports-nurse-view"]').innerText();
  check(
    nurseViewText.includes("540 分钟") && nurseViewText.includes("1 人次"),
    "S38 AC-06/08: nurse #/org-reports displays own desensitized actual_attendance report (540m, 1 night)",
  );

  const forbiddenTerms = ["夜班费", "¥", "绩效工时", "能级", "职级", "院内接口", "报表验收护士02"];
  const leaked = forbiddenTerms.filter((t) => nurseViewText.includes(t));
  check(
    leaked.length === 0,
    `S38 AC-06/09: nurse #/org-reports leaks zero salary/performance/level/interface/other-staff info (leaked=${leaked.join(",") || "none"})`,
  );

  const nurseOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    nurseOverflow <= 1,
    `S38 AC-09: nurse #/org-reports has 0px horizontal overflow at 390x844 (delta=${nurseOverflow}px)`,
  );

  // Restore desktop viewport
  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

const isMain =
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isMain) {
  await runBrowserAcceptance(verifyS38OrgReportsHospitalInterfaces, { withWorker: false });
}
