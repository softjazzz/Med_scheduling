// S34 (4A): Batch selection & modifiers, cross-week copy (3 strategies, cross-month guard, undo),
// group sorting, swimlane dual view, card appearance localStorage persistence, monthly view & Excel,
// nursing department 3-state progress dashboard, today overview, nurse 403 isolation,
// and desktop 1440x900 + mobile 390x844 zero-overflow acceptance (AC-04 .. AC-08).
//
// Runs either standalone (`node e2e/s34-batch-edit-dashboard.mjs`) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import { statSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

async function signInWithToken(page, baseUrl, token, hash = "#/workbench") {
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
}

async function selectPeriodByText(page, text) {
  const sel = page.locator(".period-select").first();
  await sel.waitFor({ timeout: 15000 });
  if (!(await sel.innerText()).includes(text)) {
    await sel.click();
    const dropdown = page.locator(".ant-select-dropdown:visible").last();
    await dropdown.waitFor();
    await dropdown.locator(".ant-select-item-option", { hasText: text }).first().click();
    await page.waitForTimeout(250);
  }
}

export async function verifyS34BatchEditDashboard(args) {
  const { page, baseUrl, wardId, token, nurseToken, nursingDeptToken } = args;
  assert.ok(nursingDeptToken, "S34 requires nursingDeptToken from e2e_env.py");
  assert.ok(nurseToken, "S34 requires nurseToken from e2e_env.py");

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  const apiCall = async (method, suffix, body, authToken = token) => {
    const resp = await fetch(`${baseUrl}/api/v1${suffix}`, {
      method,
      headers: {
        Authorization: `Bearer ${authToken}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const data = await resp.json().catch(() => null);
    return { status: resp.status, ok: resp.ok, data };
  };

  // Seed isolated far-future 7-day periods for S34 so they never collide with earlier suites
  const staffRes = await apiCall("GET", `/wards/${wardId}/staff`);
  assert.ok(staffRes.ok, "fetch staff for S34");
  const activeStaff = staffRes.data.filter((s) => !s.archived).sort((a, b) => a.code.localeCompare(b.code));
  const shiftsRes = await apiCall("GET", `/wards/${wardId}/shift-types`);
  assert.ok(shiftsRes.ok, "fetch shifts for S34");
  const activeShifts = shiftsRes.data.filter((s) => !s.archived);
  const restCode = activeShifts.find((s) => s.state === "rest")?.code ?? "休";

  // Temporarily tag first two staff with "一组" so group sorting & sync indicators can be verified
  const s1 = activeStaff[0];
  const s2 = activeStaff[1];
  const origLabels1 = [...(s1.labels ?? [])];
  const origLabels2 = [...(s2.labels ?? [])];
  for (const st of [s1, s2]) {
    const nextLabels = st.labels.includes("一组") ? st.labels : [...st.labels, "一组"];
    const upd = await apiCall("PATCH", `/wards/${wardId}/staff/${st.id}`, {
      expected_version: st.version,
      labels: nextLabels,
    });
    assert.ok(upd.ok, `tag ${st.code} with 一组: ${upd.status}`);
  }

  try {
    const w1 = await apiCall("POST", `/wards/${wardId}/periods`, {
      start_date: "2045-06-05",
      end_date: "2045-06-11",
      holidays: [],
    });
    assert.ok(w1.ok, `create S34 W1: ${w1.status}`);
    const w2 = await apiCall("POST", `/wards/${wardId}/periods`, {
      start_date: "2045-06-12",
      end_date: "2045-06-18",
      holidays: [],
    });
    assert.ok(w2.ok, `create S34 W2: ${w2.status}`);
    const w3 = await apiCall("POST", `/wards/${wardId}/periods`, {
      start_date: "2045-07-03",
      end_date: "2045-07-09",
      holidays: [],
    });
    assert.ok(w3.ok, `create S34 W3: ${w3.status}`);

    // Populate W1 v1 with a deterministic grid and lock S001|2045-06-05
    const w1Cells = Object.fromEntries(
      activeStaff.map((s, idx) => [
        s.code,
        idx === 0
          ? ["A", "A", "P", restCode, "A", "A", restCode]
          : idx === 1
            ? ["A", "P", "P", restCode, "A", "P", restCode]
            : ["A", "P", restCode, "A", "P", restCode, "A"],
      ]),
    );
    const w1Save = await apiCall("POST", `/wards/${wardId}/periods/${w1.data.id}/rosters`, {
      expected_version: 0,
      cells: w1Cells,
      locks: [{ staff: s1.code, date: "2045-06-05" }],
      note: "S34 W1 初始班表",
    });
    assert.ok(w1Save.ok, `seed S34 W1 roster: ${w1Save.status}`);

    // Populate W3 v1 (different month) with rest shifts so cross-month copy has previous_version > 0
    const w3Cells = Object.fromEntries(
      activeStaff.map((s) => [s.code, Array.from({ length: 7 }, () => restCode)]),
    );
    const w3Save = await apiCall("POST", `/wards/${wardId}/periods/${w3.data.id}/rosters`, {
      expected_version: 0,
      cells: w3Cells,
      locks: [],
      note: "S34 W3 初始班表",
    });
    assert.ok(w3Save.ok, `seed S34 W3 roster: ${w3Save.status}`);

    await page.setViewportSize({ width: 1440, height: 900 });
    await signInWithToken(page, baseUrl, token, "#/workbench");

    // Verify S25 compatibility: head_nurse sider keeps strictly 8 menu items + header today button
    const headSiderCount = await page.locator(".app-sider .ant-menu-item").count();
    check(headSiderCount === 8, `S34 AC-07: head_nurse sider keeps strictly 8 menu items (${headSiderCount})`);
    check(
      await page.locator('[data-testid="header-today-link"]').isVisible(),
      "S34 AC-07: head_nurse header shows quick link to 今日概览",
    );

    // -- AC-04: Batch selection, lock protection, Undo/Redo, modifier keys --
    await selectPeriodByText(page, "2045-06-05 至 2045-06-11");
    await page.locator(`[data-cell="${s1.code}|2045-06-05"]`).waitFor({ timeout: 15000 });

    // Click locked cell (sets selected anchor without opening editor), then Shift+Click S002|2045-06-07
    await page.locator(`[data-cell="${s1.code}|2045-06-05"]`).click();
    await page.locator(`[data-cell="${s2.code}|2045-06-07"]`).click({ modifiers: ["Shift"] });
    await page.locator('[data-testid="batch-action-bar"]').waitFor({ timeout: 5000 });
    const selectedCells = await page.locator('[data-batch-selected="true"]').count();
    check(selectedCells === 6, `S34 AC-04: Shift+Click rectangular selection highlighted 6 cells (${selectedCells})`);

    // Fill with P (override strategy) -> locked cell S001|2045-06-05 stays A, skipped_locked tag appears
    await page.locator('[data-testid="batch-shift-select"]').click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "P " }).first().click();
    await page.locator('[data-testid="batch-fill-btn"]').click();
    await page.locator('[data-testid="batch-skipped-locked"]').waitFor({ timeout: 5000 });
    const lockedTextAfter = (await page.locator(`[data-cell="${s1.code}|2045-06-05"] .shift-pill`).innerText()).trim();
    const unlockedTextAfter = (await page.locator(`[data-cell="${s2.code}|2045-06-05"] .shift-pill`).innerText()).trim();
    check(
      lockedTextAfter === "A" && unlockedTextAfter === "P",
      `S34 AC-04: batch fill updated unlocked cells (${unlockedTextAfter}) while protecting locked cell (${lockedTextAfter})`,
    );

    // Single-step Undo & Redo
    await page.locator('[data-testid="batch-undo-btn"]').click();
    const afterUndo = (await page.locator(`[data-cell="${s2.code}|2045-06-05"] .shift-pill`).innerText()).trim();
    check(afterUndo === "A", `S34 AC-04: single-step batch undo restored cell (${afterUndo})`);
    await page.locator('[data-testid="batch-redo-btn"]').click();
    const afterRedo = (await page.locator(`[data-cell="${s2.code}|2045-06-05"] .shift-pill`).innerText()).trim();
    check(afterRedo === "P", `S34 AC-04: single-step batch redo reapplied cell (${afterRedo})`);

    // Escape clears selection
    await page.keyboard.press("Escape");
    await page.locator('[data-testid="batch-action-bar"]').waitFor({ state: "detached", timeout: 5000 });
    check(true, "S34 AC-04: Escape dismisses batch selection");

    // Alt+Click clears unlocked cell without opening CellPopover
    await page.locator(`[data-cell="${s2.code}|2045-06-05"]`).click({ modifiers: ["Alt"] });
    const afterAltClear = (await page.locator(`[data-cell="${s2.code}|2045-06-05"] .shift-pill`).innerText()).trim();
    check(afterAltClear === "·", `S34 AC-04: Alt+Click cleared unlocked cell (${afterAltClear})`);

    // Discard unsaved edits on W1
    await page.getByRole("button", { name: "放弃修改" }).click();
    await page.waitForTimeout(200);

    // -- AC-05: Group sorting, Swimlane dual view, Card appearance localStorage --
    await page.locator('[data-testid="sort-mode-switch"]').getByText("按护理分组").click();
    const syncCount = await page.locator("[data-group-sync]").count();
    check(syncCount > 0, `S34 AC-05: group sorting marks same/stagger cells (${syncCount})`);

    await page.locator('[data-testid="view-mode-switch"]').getByText("按岗位泳道").click();
    await page.locator('[data-testid="swimlane-grid"]').waitFor({ timeout: 5000 });
    const laneCount = await page.locator("[data-swimlane]").count();
    check(laneCount > 0, `S34 AC-05: swimlane view renders shift lanes (${laneCount})`);

    await page.locator('[data-testid="view-mode-switch"]').getByText("按人员").click();
    await page.locator(".grid-scroll").waitFor({ timeout: 5000 });

    // Card appearance customizer + localStorage persistence
    await page.locator('[data-testid="appearance-trigger"]').click();
    await page.locator('[data-testid="appearance-popover-content"]').waitFor();
    await page.locator('[data-testid="appearance-density"]').getByText("紧凑").click();
    await page.locator('[data-testid="appearance-show-hours"]').click();
    await page.locator('[data-testid="appearance-show-group"]').click();
    await page.waitForTimeout(150);
    check(
      (await page.locator('.grid-scroll[data-density="compact"]').count()) === 1 &&
        (await page.locator(".total-hours").count()) === 0 &&
        (await page.locator(".staff-group-tag").count()) > 0,
      "S34 AC-05: card appearance switches density, hours column, and group badge",
    );

    // Reload and verify persistence
    await page.reload();
    await selectPeriodByText(page, "2045-06-05 至 2045-06-11");
    await page.locator('.grid-scroll[data-density="compact"]').waitFor({ timeout: 10000 });
    check(
      (await page.locator(".total-hours").count()) === 0 && (await page.locator(".staff-group-tag").count()) > 0,
      "S34 AC-05: card appearance persists across reload via localStorage",
    );

    // Reset appearance back to default for clean S25/grid-200 state
    await page.locator('[data-testid="appearance-trigger"]').click();
    await page.locator('[data-testid="appearance-reset"]').click();
    await page.locator('.grid-scroll[data-density="comfortable"]').waitFor({ timeout: 5000 });
    await page.keyboard.press("Escape");

    // -- AC-06: Cross-week copy modal (same-month empty W2 + undo previous_version==0, cross-month W3 + undo > 0) --
    await selectPeriodByText(page, "2045-06-12 至 2045-06-18");
    await page.locator('[data-testid="cross-week-copy-trigger"]').click();
    await page.locator('[data-testid="copy-source-period"]').click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "2045-06-05 至 2045-06-11" }).first().click();
    await page.locator('[data-testid="copy-preview-panel"]').waitFor({ timeout: 10000 });
    const w2Affected = Number((await page.locator('[data-testid="copy-preview-affected"]').innerText()).trim());
    check(w2Affected > 0, `S34 AC-06: dry_run preview computed ${w2Affected} affected cells for empty W2`);
    await page.locator("#cross-week-copy-confirm").click();
    await page.locator('[data-testid="cross-week-copy-undo-banner"]').waitFor({ timeout: 10000 });
    check(true, "S34 AC-06: cross-week copy into empty W2 succeeded");
    // Undo when previous_version == 0 (writes blank new version, never calls adopt(0))
    await page.locator('[data-testid="undo-cross-week-copy"]').click();
    await page.locator('[data-testid="cross-week-copy-undo-banner"]').waitFor({ state: "detached", timeout: 10000 });
    check(true, "S34 AC-06: undo first-time copy (previous_version == 0) succeeded without adopt(0)");

    // Cross-month copy into W3 (2045-07)
    await selectPeriodByText(page, "2045-07-03 至 2045-07-09");
    await page.locator('[data-testid="cross-week-copy-trigger"]').click();
    await page.locator('[data-testid="copy-source-period"]').click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "2045-06-05 至 2045-06-11" }).first().click();
    await page.locator('[data-testid="copy-strategy"]').click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "覆盖未锁定" }).first().click();
    await page.locator('[data-testid="cross-month-warning"]').waitFor({ timeout: 10000 });
    check(
      await page.locator("#cross-week-copy-confirm").isDisabled(),
      "S34 AC-06: cross-month copy confirm button stays disabled until explicitly acknowledged",
    );
    await page.locator('[data-testid="cross-month-confirm"]').click();
    check(
      !(await page.locator("#cross-week-copy-confirm").isDisabled()),
      "S34 AC-06: acknowledging cross-month risk enables copy confirmation",
    );
    await page.locator("#cross-week-copy-confirm").click();
    await page.locator('[data-testid="cross-week-copy-undo-banner"]').waitFor({ timeout: 10000 });
    // Undo when previous_version > 0 (calls adopt)
    await page.locator('[data-testid="undo-cross-week-copy"]').click();
    await page.locator('[data-testid="cross-week-copy-undo-banner"]').waitFor({ state: "detached", timeout: 10000 });
    check(true, "S34 AC-06: cross-month copy and adopt-based undo succeeded");

    // -- AC-07: Monthly view & Excel export --
    await selectPeriodByText(page, "2045-06-05 至 2045-06-11");
    await page.locator('[data-testid="view-mode-switch"]').getByText("月汇总").click();
    await page.locator('[data-testid="monthly-roster-view"]').waitFor({ timeout: 10000 });
    await page.locator('[data-testid="monthly-summary-table"]').waitFor({ timeout: 10000 });
    check(true, "S34 AC-07: monthly roster view renders matrix and server summary table");
    const [xlsxDownload] = await Promise.all([
      page.waitForEvent("download"),
      page.locator('[data-testid="monthly-export-excel"]').click(),
    ]);
    const xlsxPath = path.join(tmpdir(), `s34-monthly-${Date.now()}.xlsx`);
    await xlsxDownload.saveAs(xlsxPath);
    check(
      xlsxDownload.suggestedFilename().endsWith(".xlsx") && statSync(xlsxPath).size > 1000,
      `S34 AC-07: monthly Excel exported (${xlsxDownload.suggestedFilename()})`,
    );

    // -- AC-07 & AC-08: Nursing department 3-state progress dashboard & Today overview (desktop + 390px) --
    await signInWithToken(page, baseUrl, nursingDeptToken, "#/dept-dashboard");
    await page.locator('[data-testid="dept-dashboard-page"]').waitFor({ timeout: 15000 });
    await page.locator('[data-testid="dept-ward-table"]').waitFor({ timeout: 15000 });
    const deptSiderCount = await page.locator(".app-sider .ant-menu-item").count();
    check(deptSiderCount === 10, `S34 AC-07: nursing_dept sider exposes 10 items including dashboards (${deptSiderCount})`);

    await page.locator('[data-testid="dept-granularity"]').getByText("按月").click();
    await page.waitForTimeout(300);
    const deskDeptOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(deskDeptOverflow <= 1, `S34 AC-08: desktop 1440x900 dept-dashboard zero overflow (${deskDeptOverflow}px)`);

    // Click first ward jump -> lands on workbench
    await page.locator('[data-testid^="dept-ward-jump-"]').first().click();
    await page.locator(".period-select").first().waitFor({ timeout: 15000 });
    check(true, "S34 AC-07: clicking ward in dept dashboard navigates directly to workbench");

    // Today overview desktop + mobile 390x844
    await page.goto(`${baseUrl}/#/today`);
    await page.locator('[data-testid="today-overview-page"]').waitFor({ timeout: 15000 });
    await page.locator('[data-testid="today-ward-table"]').waitFor({ timeout: 15000 });
    const deskTodayOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(deskTodayOverflow <= 1, `S34 AC-08: desktop 1440x900 today-overview zero overflow (${deskTodayOverflow}px)`);

    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(250);
    const mobileTodayOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(mobileTodayOverflow <= 1, `S34 AC-08: mobile 390x844 today-overview zero overflow (${mobileTodayOverflow}px)`);

    await page.goto(`${baseUrl}/#/dept-dashboard`);
    await page.locator('[data-testid="dept-dashboard-page"]').waitFor({ timeout: 15000 });
    await page.waitForTimeout(250);
    const mobileDeptOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(mobileDeptOverflow <= 1, `S34 AC-08: mobile 390x844 dept-dashboard zero overflow (${mobileDeptOverflow}px)`);

    // -- Nurse 403 isolation --
    await page.setViewportSize({ width: 1440, height: 900 });
    await signInWithToken(page, baseUrl, nurseToken, "#/dept-dashboard");
    await page.locator('[data-testid="dept-dashboard-forbidden"]').waitFor({ timeout: 10000 });
    const nurseSiderCount = await page.locator(".app-sider .ant-menu-item").count();
    check(nurseSiderCount === 8, `S34 AC-07: nurse sider hides dashboards (${nurseSiderCount})`);
    await page.goto(`${baseUrl}/#/today`);
    await page.locator('[data-testid="today-overview-forbidden"]').waitFor({ timeout: 10000 });
    const nurseDeptApi = await apiCall("GET", "/dashboard/department-progress", undefined, nurseToken);
    const nurseTodayApi = await apiCall("GET", "/dashboard/today-overview", undefined, nurseToken);
    check(
      nurseDeptApi.status === 403 && nurseTodayApi.status === 403,
      `S34 AC-07: nurse receives 403 on dashboard APIs (${nurseDeptApi.status}, ${nurseTodayApi.status})`,
    );

    // Restore head_nurse session and clean localStorage
    await page.evaluate(() => localStorage.removeItem("nsched.workbench.appearance.v1"));
    await signInWithToken(page, baseUrl, token, "#/workbench");
  } finally {
    // Restore original labels of s1 and s2
    const freshStaff = await apiCall("GET", `/wards/${wardId}/staff`);
    if (freshStaff.ok) {
      for (const [origId, origLabels] of [
        [s1.id, origLabels1],
        [s2.id, origLabels2],
      ]) {
        const cur = freshStaff.data.find((x) => x.id === origId);
        if (cur) {
          await apiCall("PATCH", `/wards/${wardId}/staff/${origId}`, {
            expected_version: cur.version,
            labels: origLabels,
          });
        }
      }
    }
  }

  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyS34BatchEditDashboard(args), { withWorker: false });
}
