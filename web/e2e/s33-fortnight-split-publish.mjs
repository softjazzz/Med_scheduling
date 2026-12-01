// S33 (3B): 14-day fortnight split joint solve, independent weekly approval/publish,
// Week-1 dependency stale banner & one-click revalidation, nurse desensitized visibility,
// and desktop 1440x900 + mobile 390x844 screenshot acceptance (AC-07, AC-08).
//
// Runs either standalone (`node e2e/s33-fortnight-split-publish.mjs`, with solver worker)
// or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");
const screenshotDir =
  process.env.NSCHED_UPDATE_SCREENSHOTS === "1"
    ? path.join(repo, "docs", "specs", "S33-fortnight-split-weekly-publish", "screenshots")
    : path.join(tmpdir(), "nsched-s33-screenshots");

const btn = (page, name) =>
  page.getByRole("button", { name: new RegExp(name.split("").join("\\s*")) });

async function signInWithToken(page, baseUrl, token) {
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
  await page.evaluate((t) => {
    sessionStorage.setItem("nsched.token", t);
    window.history.replaceState(null, "", "/#/workbench");
  }, token);
  await page.reload();
  await page.locator(".ward-select").first().waitFor({ timeout: 15000 });
}

async function selectWardByName(page, wardName) {
  const sel = page.locator(".ward-select").first();
  if (!(await sel.innerText()).includes(wardName)) {
    await sel.click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: wardName }).click();
    await page.waitForTimeout(200);
  }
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

async function submitApprovePublish(page) {
  await btn(page, "送审").first().click();
  await page.locator('[data-workflow-badge="pending_approval"]').waitFor({ timeout: 15000 });
  await btn(page, "审批通过").first().click();
  await page.locator('[data-workflow-badge="approved"]').waitFor({ timeout: 15000 });
  await btn(page, "发布").first().click();
  await page.locator(".ant-modal-confirm").getByRole("button", { name: /发\s*布/ }).click();
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });
}

export async function verifyS33FortnightSplitPublish(args) {
  const { page, baseUrl, token, s33, expectedFailures, expectedConsole } = args;
  assert.ok(s33?.dept_head_nurse_token, "S33 requires s33 fixture from e2e_env.py");
  mkdirSync(screenshotDir, { recursive: true });

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  await page.setViewportSize({ width: 1440, height: 900 });

  // R7-A Item 3: Ensure Ward B demand (A>=3, P>=2 = 5/day > 4 local nurses in Ward B)
  // mathematically guarantees cross-ward float-out support shifts from Ward A to Ward B on
  // EVERY day of Week 1 & Week 2!
  const wbRulesResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_b}/rule-set`, {
    headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
  });
  assert.equal(wbRulesResp.status, 200, "S33: expected 200 fetching Ward B rule-set");
  const wbRulesData = await wbRulesResp.json();
  const updatedWbRules = (wbRulesData.rules ?? []).map((entry) => {
    const rule = structuredClone(entry.rule);
    if (rule.template === "T02" && rule.params?.shifts?.codes?.includes("A")) {
      rule.params.min = 3;
      rule.business_label = "白班至少 3 人";
    } else if (rule.template === "T02" && rule.params?.shifts?.codes?.includes("P")) {
      rule.params.min = 2;
      rule.business_label = "小夜班至少 2 人";
    }
    return { rule, meta: { source_level: "ward", reason: "S33 双周验收强制跨区支援覆盖底线" } };
  });
  const wbRulesPut = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_b}/rule-set`, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${s33.dept_head_nurse_token}`,
      "Content-Type": "application/json",
      "Idempotency-Key": randomUUID(),
    },
    body: JSON.stringify({
      expected_version: wbRulesData.version,
      rules: updatedWbRules,
      note: "R7-A 保证跨区支援覆盖",
    }),
  });
  assert.equal(wbRulesPut.status, 201, `S33: expected 201 updating Ward B rule-set, got ${wbRulesPut.status}`);

  // 1. Sign in as S33 dept_head_nurse, open SmartSolveDrawer -> 14-day fortnight split mode
  await signInWithToken(page, baseUrl, s33.dept_head_nurse_token);
  await selectWardByName(page, "双周一区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator('[data-testid="smart-solve-trigger"]').waitFor();

  const deskOverflow0 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(deskOverflow0 <= 1, `S33 AC-07: desktop 1440x900 workbench zero overflow (${deskOverflow0}px)`);

  await page.locator('[data-testid="smart-solve-trigger"]').click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor();
  await page.locator('[data-testid="mode-dept-joint"]').click();
  await page.locator('[data-testid="joint-split-fortnight"]').click();
  await page.locator('[data-testid="joint-ward-panel"]').getByText("两周已匹配").first().waitFor({ timeout: 10000 });
  const matchedTags = await page.locator('[data-testid="joint-ward-panel"]').getByText("两周已匹配").count();
  check(matchedTags === 2, `S33 AC-07: fortnight split matched both wards' contiguous 7+7 periods (${matchedTags})`);

  // Step 2: 14-day joint preflight
  await page.locator('[data-testid="smart-solve-next-preflight"]').click();
  await page.locator("[data-preflight-risk]").waitFor({ timeout: 10000 });
  const preflightBannerText = await page.locator('[data-testid="smart-solve-step-2"]').innerText();
  check(
    preflightBannerText.includes("14 天拆两周联合快检") && preflightBannerText.includes("双周二区（合成）"),
    "S33 AC-07: Step 2 displays 14-day fortnight joint preflight metrics",
  );

  // Step 3: Launch 14-day fortnight split joint solve
  await page.locator('[data-testid="smart-solve-next-confirm"]').click();
  await page.locator('[data-testid="smart-solve-submit"]').click();

  const cardA = page.locator(`[data-testid="joint-fortnight-ward-card-${s33.ward_a}"]`);
  const cardB = page.locator(`[data-testid="joint-fortnight-ward-card-${s33.ward_b}"]`);
  await cardA.waitFor({ timeout: 90000 });
  await cardB.waitFor({ timeout: 15000 });

  const statusText = await page.locator('[data-testid="joint-solve-status"]').innerText();
  check(
    statusText.includes("第 1 周") &&
      statusText.includes("第 2 周") &&
      statusText.includes("0 处硬违规") &&
      statusText.includes("大科联合生成") &&
      statusText.includes("已采纳为当前版本") &&
      !statusText.includes("fortnight_split") &&
      !statusText.includes("joint_solve") &&
      !statusText.includes("dept_balance"),
    "S33 AC-07: fortnight joint solve produced per-ward week1/week2 cards with 0 violations and Chinese labels",
  );

  await page.screenshot({ path: path.join(screenshotDir, "s33-01-desktop-drawer-fortnight-results.png"), fullPage: false });

  // 2. Jump to Ward A Week 1 -> submit -> approve -> publish
  await page.locator(`[data-testid="joint-switch-ward-${s33.ward_a}-w1"]`).click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor({ state: "detached" });
  await page.locator(".status-line").getByText("大科联合生成").waitFor({ timeout: 15000 });
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });
  await submitApprovePublish(page);
  check(true, "S33 AC-08: Ward A Week 1 submitted, approved, and published");

  // 3. Nurse role: sees published Week 1 desensitized, zero unpublished Week 2 leakage
  await signInWithToken(page, baseUrl, s33.nurse_token);
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });
  await page.locator(".grid-cell").first().waitFor({ timeout: 15000 });
  check(
    (await page.locator('[data-testid="smart-solve-trigger"]').count()) === 0 &&
      (await page.locator('[data-testid="week1-dependency-stale-banner"]').count()) === 0,
    "S33 AC-05: nurse sees published Week 1 without management controls or stale banner",
  );
  const nursePeriodsResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/periods`, {
    headers: { Authorization: `Bearer ${s33.nurse_token}` },
  });
  const nursePeriods = await nursePeriodsResp.json();
  const nurseW2 = nursePeriods.find((p) => p.id === s33.ward_a_w2);
  const nurseW2RostersResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/periods/${s33.ward_a_w2}/rosters`, {
    headers: { Authorization: `Bearer ${s33.nurse_token}` },
  });
  const nurseW2Rosters = await nurseW2RostersResp.json();
  const nurseW2DirectResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/periods/${s33.ward_a_w2}/rosters/1`, {
    headers: { Authorization: `Bearer ${s33.nurse_token}` },
  });
  check(
    nurseW2?.week1_dependency_stale === false &&
      nurseW2?.active_approval === null &&
      Array.isArray(nurseW2Rosters) &&
      nurseW2Rosters.length === 0 &&
      nurseW2DirectResp.status === 403,
    "S33 AC-05: nurse cannot see unpublished Week 2 rosters (403) or management state",
  );
  await page.screenshot({ path: path.join(screenshotDir, "s33-02-desktop-nurse-week1-published.png"), fullPage: true });

  // 4. Sign back in as dept_head_nurse: Week 2 has no false stale after smooth Week 1 publish; submit Week 2
  await signInWithToken(page, baseUrl, s33.dept_head_nurse_token);
  await selectWardByName(page, "双周一区（合成）");
  await selectPeriodByText(page, "2027-04-12 至 2027-04-18");
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });
  check(
    (await page.locator('[data-testid="week1-dependency-stale-banner"]').count()) === 0,
    "S33 AC-04: smooth Week 1 publish does not trigger false stale banner on Week 2",
  );
  await btn(page, "送审").first().click();
  await page.locator('[data-workflow-badge="pending_approval"]').waitFor({ timeout: 15000 });
  check(true, "S33 AC-04: Week 2 submitted for approval prior to Week 1 revision");

  // 5. Modify & republish Week 1 via REAL Chrome browser UI interaction (click editable cells,
  //    swap two local nurses' shifts on day 0, click Save, fill unlock reason modal, reload, and
  //    assert BOTH UI and server API preserve staff_id, cross-ward service_scope / external
  //    support rows, and edited shifts cleanly — R6-A P1-1).
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });
  const w1RosterResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/periods/${s33.ward_a_w1}/rosters/1`, {
    headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
  });
  const w1Roster = await w1RosterResp.json();
  const wbW1BeforeResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_b}/periods/${s33.ward_b_w1}/rosters/1`, {
    headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
  });
  const wbW1Before = await wbW1BeforeResp.json();
  const day0Date = "2027-04-05";
  const baseAssignments = Array.isArray(w1Roster.assignments) ? w1Roster.assignments : [];
  const localDay0ByStaff = new Map();
  for (const a of baseAssignments) {
    if (
      a.date === day0Date &&
      (a.slot ?? "primary") === "primary" &&
      !a.is_external_support &&
      (!a.service_scope || (a.service_scope.level === "ward" && a.service_scope.id === s33.ward_a))
    ) {
      localDay0ByStaff.set(a.staff, a.shift_code);
    }
  }
  const staffCodes = [...localDay0ByStaff.keys()].sort();
  let pair = null;
  for (let i = 0; i < staffCodes.length && !pair; i += 1) {
    for (let j = i + 1; j < staffCodes.length && !pair; j += 1) {
      const c1 = localDay0ByStaff.get(staffCodes[i]);
      const c2 = localDay0ByStaff.get(staffCodes[j]);
      if (c1 !== c2) pair = { s1: staffCodes[i], c1, s2: staffCodes[j], c2 };
    }
  }
  assert.ok(pair, "S33: expected two local nurses with different day-0 shifts to swap cleanly");

  const crossWardBeforeA = baseAssignments
    .filter(
      (a) =>
        Boolean(a.is_external_support) ||
        (a.service_scope && (a.service_scope.level !== "ward" || a.service_scope.id !== s33.ward_a)),
    )
    .map((a) => ({
      staff: a.staff,
      staff_id: a.staff_id ?? null,
      date: a.date,
      slot: a.slot,
      shift_code: a.shift_code,
      service_scope: a.service_scope,
      is_external_support: Boolean(a.is_external_support),
      home_ward_id: a.home_ward_id ?? null,
    }));
  const wbBaseAssignsEarly = Array.isArray(wbW1Before.assignments) ? wbW1Before.assignments : [];
  const crossWardBeforeBEarly = wbBaseAssignsEarly
    .filter(
      (a) =>
        Boolean(a.is_external_support) ||
        (a.service_scope && (a.service_scope.level !== "ward" || a.service_scope.id !== s33.ward_b)),
    )
    .map((a) => ({
      staff: a.staff,
      staff_id: a.staff_id ?? null,
      date: a.date,
      slot: a.slot,
      shift_code: a.shift_code,
      service_scope: a.service_scope,
      is_external_support: Boolean(a.is_external_support),
      home_ward_id: a.home_ward_id ?? null,
    }));

  // R7-A Item 3: Explicitly assert non-empty cross-ward support on BOTH wards AND an identical
  // shared cross-ward support shift (staff_id, date, shift_code) BEFORE any editing!
  check(
    crossWardBeforeA.length > 0 && crossWardBeforeBEarly.length > 0,
    `R7-A Item 3: verified non-empty cross-ward support before edit (Ward A=${crossWardBeforeA.length}, Ward B=${crossWardBeforeBEarly.length})`,
  );
  const sharedSupport = crossWardBeforeA.find(
    (fa) =>
      !fa.is_external_support &&
      fa.service_scope?.level === "ward" &&
      fa.service_scope?.id === s33.ward_b &&
      Boolean(fa.staff_id) &&
      crossWardBeforeBEarly.some(
        (fb) =>
          fb.is_external_support &&
          fb.home_ward_id === s33.ward_a &&
          fb.staff_id === fa.staff_id &&
          fb.date === fa.date &&
          fb.shift_code === fa.shift_code,
      ),
  );
  check(
    Boolean(sharedSupport),
    `R7-A Item 3: confirmed identical shared cross-ward support shift on BOTH wards (${sharedSupport?.staff}@${sharedSupport?.date}:${sharedSupport?.shift_code})`,
  );

  const pickCellShift = async (staffCode, dateIso, shiftCode) => {
    const cell = page.locator(`[data-cell="${staffCode}|${dateIso}"]`);
    await cell.waitFor({ timeout: 15000 });
    await cell.click();
    const editor = page.locator(".cell-editor");
    await editor.waitFor({ timeout: 10000 });
    await editor.locator(`.shift-option[data-shift-code="${shiftCode}"]`).click();
    await editor.waitFor({ state: "detached", timeout: 10000 });
  };

  const fetchCrossWardSnapshot = async (wardId, periodId) => {
    const pResp = await fetch(`${baseUrl}/api/v1/wards/${wardId}/periods`, {
      headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
    });
    const plist = await pResp.json();
    const pObj = plist.find((p) => p.id === periodId);
    const ver = pObj.roster_version;
    const rResp = await fetch(`${baseUrl}/api/v1/wards/${wardId}/periods/${periodId}/rosters/${ver}`, {
      headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
    });
    const rData = await rResp.json();
    return {
      version: ver,
      crossWard: (rData.assignments ?? [])
        .filter(
          (a) =>
            Boolean(a.is_external_support) ||
            (a.service_scope && (a.service_scope.level !== "ward" || a.service_scope.id !== wardId)),
        )
        .map((a) => ({
          staff: a.staff,
          staff_id: a.staff_id ?? null,
          date: a.date,
          slot: a.slot,
          shift_code: a.shift_code,
          service_scope: a.service_scope,
          is_external_support: Boolean(a.is_external_support),
          home_ward_id: a.home_ward_id ?? null,
        })),
    };
  };

  // R7-A Item 3 Scenario 1: Editing a float-out cell on Ward A (changing shift_code) -> rejected
  // with 409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED, reload confirms BOTH wards 100% intact!
  expectedFailures?.push("409 /api/v1/wards/");
  expectedConsole?.push("409");
  const altWorkShift = sharedSupport.shift_code === "A" ? "P" : "A";
  await pickCellShift(sharedSupport.staff, sharedSupport.date, altWorkShift);
  await btn(page, "保存").first().click();
  await page.locator(".ant-message-error").getByText(/受援病区已存在对应的跨区支援记录/).first().waitFor({ timeout: 10000 });
  await page.reload();
  await selectWardByName(page, "双周一区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });
  const afterS1A = await fetchCrossWardSnapshot(s33.ward_a, s33.ward_a_w1);
  const afterS1B = await fetchCrossWardSnapshot(s33.ward_b, s33.ward_b_w1);
  assert.equal(afterS1A.version, 1, "R7-A Scenario 1: Ward A version must remain 1 after rejected float-out edit");
  assert.deepEqual(afterS1A.crossWard, crossWardBeforeA, "R7-A Scenario 1: Ward A cross-ward records must stay intact");
  assert.deepEqual(afterS1B.crossWard, crossWardBeforeBEarly, "R7-A Scenario 1: Ward B cross-ward records must stay intact");
  check(true, "R7-A Item 3 Scenario 1: editing float-out cell on Ward A rejected (409) & both wards intact after reload");

  // R7-A Item 3 Scenario 2: Attempting to revoke/pull back float-out by switching to rest ('休')
  // in UI -> rejected (409 CROSS_WARD_FLOAT_OUT_SYNC_REQUIRED), reload confirms BOTH wards intact!
  expectedFailures?.push("409 /api/v1/wards/");
  expectedConsole?.push("409");
  await pickCellShift(sharedSupport.staff, sharedSupport.date, "休");
  await btn(page, "保存").first().click();
  await page.locator(".ant-message-error").getByText(/受援病区已存在对应的跨区支援记录/).first().waitFor({ timeout: 10000 });
  await page.reload();
  await selectWardByName(page, "双周一区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });
  const afterS2A = await fetchCrossWardSnapshot(s33.ward_a, s33.ward_a_w1);
  const afterS2B = await fetchCrossWardSnapshot(s33.ward_b, s33.ward_b_w1);
  assert.equal(afterS2A.version, 1, "R7-A Scenario 2: Ward A version must remain 1 after rejected float-out revoke");
  assert.deepEqual(afterS2A.crossWard, crossWardBeforeA, "R7-A Scenario 2: Ward A cross-ward records must stay intact");
  assert.deepEqual(afterS2B.crossWard, crossWardBeforeBEarly, "R7-A Scenario 2: Ward B cross-ward records must stay intact");
  check(true, "R7-A Item 3 Scenario 2: switching float-out cell to rest/off rejected (409) & both wards intact after reload");

  // R7-A Item 3 Scenario 3: Mutate Ward A shift template 'A' (version increment + segment update)
  // after publish, reload browser, then click-edit ANOTHER nurse, unlock, save, reload ->
  // succeeds with ZERO 409 LEGACY_CELLS_WRITE_LOSSY & preserves untouched published cells' frozen metadata!
  const waShiftsResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/shift-types`, {
    headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
  });
  assert.equal(waShiftsResp.status, 200, "R7-A Scenario 3: expected 200 loading Ward A shift types");
  const waShifts = await waShiftsResp.json();
  const shiftA = waShifts.find((s) => s.code === "A");
  assert.ok(shiftA, "R7-A Scenario 3: expected shift A on Ward A");
  const origShiftAVersion = shiftA.version;
  const origShiftAStart = shiftA.segments?.[0]?.start;
  const patchShiftAResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/shift-types/${shiftA.id}`, {
    method: "PATCH",
    headers: {
      Authorization: `Bearer ${s33.dept_head_nurse_token}`,
      "Content-Type": "application/json",
      "Idempotency-Key": randomUUID(),
    },
    body: JSON.stringify({
      expected_version: origShiftAVersion,
      segments: [{ start: "08:30", end: "16:30" }],
    }),
  });
  assert.equal(patchShiftAResp.status, 200, `R7-A Scenario 3: expected 200 patching shift A, got ${patchShiftAResp.status}`);
  const untouchedACell = baseAssignments.find(
    (a) =>
      a.date !== day0Date &&
      a.shift_code === "A" &&
      (a.slot ?? "primary") === "primary" &&
      !a.is_external_support &&
      (!a.service_scope || (a.service_scope.level === "ward" && a.service_scope.id === s33.ward_a)),
  );
  assert.ok(untouchedACell, "R7-A Scenario 3: expected an untouched local 'A' cell on another day");

  // Reload browser so UI loads upgraded shift template A (version+1, 08:30-16:30)
  await page.reload();
  await selectWardByName(page, "双周一区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });

  // Real browser click-edit on Ward A Week 1: swap pair.s1 and pair.s2 on day0Date
  await pickCellShift(pair.s1, day0Date, pair.c2);
  await pickCellShift(pair.s2, day0Date, pair.c1);
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });

  // Click Save -> server prompts 422 UNLOCK_REASON_REQUIRED -> fill unlock reason modal -> Save
  expectedFailures?.push("422 /api/v1/wards/");
  expectedConsole?.push("422");
  await btn(page, "保存").first().click();
  const unlockModal = page.locator(".ant-modal-confirm");
  await unlockModal.waitFor({ timeout: 10000 });
  await unlockModal.getByLabel("解锁理由").fill("S33 验收第 1 周改版");
  await unlockModal.getByRole("button", { name: /保\s*存/ }).click();
  await page.locator(".status-line").getByText("草案 v2").waitFor({ timeout: 15000 });
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });

  // Reload browser and assert BOTH UI and server API on Ward A preserved everything intact
  await page.reload();
  await selectWardByName(page, "双周一区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator(".status-line").getByText("草案 v2").waitFor({ timeout: 15000 });
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });
  const cellS1Text = await page.locator(`[data-cell="${pair.s1}|${day0Date}"]`).innerText();
  const cellS2Text = await page.locator(`[data-cell="${pair.s2}|${day0Date}"]`).innerText();
  check(
    cellS1Text.includes(pair.c2) && cellS2Text.includes(pair.c1),
    `R6-A P1-1: Ward A browser UI click-edit-save-reload persisted swapped shifts (${pair.s1}->${pair.c2}, ${pair.s2}->${pair.c1})`,
  );

  const w1V2Resp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/periods/${s33.ward_a_w1}/rosters/2`, {
    headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
  });
  assert.equal(w1V2Resp.status, 200, "S33: expected 200 loading Ward A Week 1 v2");
  const w1V2 = await w1V2Resp.json();
  const crossWardAfterA = (w1V2.assignments ?? [])
    .filter(
      (a) =>
        Boolean(a.is_external_support) ||
        (a.service_scope && (a.service_scope.level !== "ward" || a.service_scope.id !== s33.ward_a)),
    )
    .map((a) => ({
      staff: a.staff,
      staff_id: a.staff_id ?? null,
      date: a.date,
      slot: a.slot,
      shift_code: a.shift_code,
      service_scope: a.service_scope,
      is_external_support: Boolean(a.is_external_support),
      home_ward_id: a.home_ward_id ?? null,
    }));
  assert.deepEqual(crossWardAfterA, crossWardBeforeA, "R6-A P1-1: Ward A cross-ward assignments must stay 100% intact after UI save");
  assert.equal(w1V2.cells[pair.s1][0], pair.c2);
  assert.equal(w1V2.cells[pair.s2][0], pair.c1);
  const untouchedAAfter = (w1V2.assignments ?? []).find(
    (a) =>
      a.staff === untouchedACell.staff &&
      a.date === untouchedACell.date &&
      (a.slot ?? "primary") === "primary" &&
      !a.is_external_support,
  );
  assert.ok(untouchedAAfter, "R7-A Scenario 3: untouched published 'A' cell missing in v2");
  assert.equal(
    untouchedAAfter.shift_version,
    origShiftAVersion,
    `R7-A Scenario 3: untouched 'A' cell must keep frozen shift_version=${origShiftAVersion}, got ${untouchedAAfter.shift_version}`,
  );
  assert.equal(
    untouchedAAfter.segments?.[0]?.start,
    origShiftAStart,
    `R7-A Scenario 3: untouched 'A' cell must keep frozen segment start=${origShiftAStart}, got ${untouchedAAfter.segments?.[0]?.start}`,
  );
  check(
    true,
    "R7-A Item 3 Scenario 3: template-upgraded post-publish UI edit succeeded without 409 LEGACY_CELLS_WRITE_LOSSY & preserved frozen metadata",
  );

  await submitApprovePublish(page);
  check(true, "S33 AC-04: Week 1 unlocked via UI, revised to v2, approved, and republished");

  // 6. Switch to Week 2: verify stale banner + ApprovalPanel Chinese invalidated reason + desktop & mobile screenshots
  await selectPeriodByText(page, "2027-04-12 至 2027-04-18");
  const staleBanner = page.locator('[data-testid="week1-dependency-stale-banner"]');
  await staleBanner.waitFor({ timeout: 15000 });
  const staleBannerText = await staleBanner.innerText();
  check(
    staleBannerText.includes("第 1 周依赖已变更，请重验") &&
      staleBannerText.includes("第 2 版") &&
      !staleBannerText.includes("WEEK1_DEPENDENCY_STALE"),
    "S33 AC-07: Week 2 displays Chinese stale dependency banner after Week 1 republish",
  );

  // Check ApprovalPanel renders Chinese invalidated_reason (not raw week1_dependency_changed)
  await btn(page, "审批记录").first().click();
  const approvalDrawer = page.getByRole("dialog", { name: "审批记录" });
  await approvalDrawer.waitFor({ timeout: 10000 });
  await approvalDrawer.getByText("第 1 周已发布版本已变更，需重新校验第 2 周").first().waitFor({ timeout: 10000 });
  const approvalDrawerText = await approvalDrawer.innerText();
  check(
    !approvalDrawerText.includes("week1_dependency_changed"),
    "S33 AC-07: ApprovalPanel translates week1_dependency_changed into Chinese",
  );
  await approvalDrawer.getByRole("button", { name: /Close|关闭/i }).click();
  await approvalDrawer.waitFor({ state: "hidden" });

  await page.screenshot({ path: path.join(screenshotDir, "s33-03-desktop-week2-stale-banner.png"), fullPage: true });

  // Mobile 390x844 check on Week 2 stale banner
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(250);
  const mobileStaleOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(mobileStaleOverflow <= 1, `S33 AC-08: mobile 390x844 Week 2 stale banner zero overflow (${mobileStaleOverflow}px)`);
  await page.screenshot({ path: path.join(screenshotDir, "s33-04-mobile-390-week2-stale-banner.png"), fullPage: false });

  // Back to desktop: click one-click revalidate -> submit -> approve -> publish Week 2
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(200);
  await page.locator('[data-testid="revalidate-week1-dependency"]').click();
  await staleBanner.waitFor({ state: "detached", timeout: 15000 });
  await page.locator(".status-line").getByText("草案 v2").waitFor({ timeout: 15000 });
  check(true, "S33 AC-04/AC-07: one-click revalidate created v2 and cleared stale banner");

  await submitApprovePublish(page);
  check(true, "S33 AC-08: revalidated Week 2 submitted, approved, and published");
  await page.screenshot({ path: path.join(screenshotDir, "s33-05-desktop-week2-published.png"), fullPage: true });

  // 7. Nurse can now view BOTH published Week 1 and published Week 2
  await signInWithToken(page, baseUrl, s33.nurse_token);
  await selectPeriodByText(page, "2027-04-12 至 2027-04-18");
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });
  await page.locator(".grid-cell").first().waitFor({ timeout: 15000 });
  check(true, "S33 AC-05/AC-08: nurse can view published Week 2 after release");

  // 8. Also perform real Chrome browser click-edit-save-reload on Ward B Week 1 (asserting
  //    incoming external support rows & staff identities survive UI edit on BOTH wards!), then
  //    run mobile 390x844 SmartSolveDrawer fortnight mode zero horizontal overflow check.
  await signInWithToken(page, baseUrl, s33.dept_head_nurse_token);
  await selectWardByName(page, "双周二区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });

  const wbBaseAssigns = Array.isArray(wbW1Before.assignments) ? wbW1Before.assignments : [];
  const wbDates = Array.isArray(wbW1Before.dates) ? wbW1Before.dates : [day0Date];
  let wbPair = null;
  let wbSwapDate = day0Date;
  let wbSwapDayIdx = 0;
  for (let dIdx = 0; dIdx < wbDates.length && !wbPair; dIdx += 1) {
    const candidateDate = wbDates[dIdx];
    const wbLocalDay = new Map();
    for (const a of wbBaseAssigns) {
      if (
        a.date === candidateDate &&
        (a.slot ?? "primary") === "primary" &&
        !a.is_external_support &&
        (!a.service_scope || (a.service_scope.level === "ward" && a.service_scope.id === s33.ward_b))
      ) {
        wbLocalDay.set(a.staff, a.shift_code);
      }
    }
    const wbStaffCodes = [...wbLocalDay.keys()].sort();
    for (let i = 0; i < wbStaffCodes.length && !wbPair; i += 1) {
      for (let j = i + 1; j < wbStaffCodes.length && !wbPair; j += 1) {
        const c1 = wbLocalDay.get(wbStaffCodes[i]);
        const c2 = wbLocalDay.get(wbStaffCodes[j]);
        if (c1 !== c2) {
          wbPair = { s1: wbStaffCodes[i], c1, s2: wbStaffCodes[j], c2 };
          wbSwapDate = candidateDate;
          wbSwapDayIdx = dIdx;
        }
      }
    }
  }
  assert.ok(wbPair, "S33: expected two Ward B local nurses with different shifts to swap");
  const crossWardBeforeB = wbBaseAssigns
    .filter(
      (a) =>
        Boolean(a.is_external_support) ||
        (a.service_scope && (a.service_scope.level !== "ward" || a.service_scope.id !== s33.ward_b)),
    )
    .map((a) => ({
      staff: a.staff,
      staff_id: a.staff_id ?? null,
      date: a.date,
      slot: a.slot,
      shift_code: a.shift_code,
      service_scope: a.service_scope,
      is_external_support: Boolean(a.is_external_support),
      home_ward_id: a.home_ward_id ?? null,
    }));

  await pickCellShift(wbPair.s1, wbSwapDate, wbPair.c2);
  await pickCellShift(wbPair.s2, wbSwapDate, wbPair.c1);
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });
  await btn(page, "保存").first().click();
  await page.locator(".status-line").getByText("草案 v2").waitFor({ timeout: 15000 });
  await page.reload();
  await selectWardByName(page, "双周二区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator(".status-line").getByText("草案 v2").waitFor({ timeout: 15000 });
  const wbCellS1Text = await page.locator(`[data-cell="${wbPair.s1}|${wbSwapDate}"]`).innerText();
  const wbCellS2Text = await page.locator(`[data-cell="${wbPair.s2}|${wbSwapDate}"]`).innerText();
  check(
    wbCellS1Text.includes(wbPair.c2) && wbCellS2Text.includes(wbPair.c1),
    `R6-A P1-1: Ward B browser UI click-edit-save-reload persisted swapped shifts (${wbPair.s1}->${wbPair.c2}, ${wbPair.s2}->${wbPair.c1})`,
  );
  const wbV2Resp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_b}/periods/${s33.ward_b_w1}/rosters/2`, {
    headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
  });
  assert.equal(wbV2Resp.status, 200, "S33: expected 200 loading Ward B Week 1 v2");
  const wbV2 = await wbV2Resp.json();
  const crossWardAfterB = (wbV2.assignments ?? [])
    .filter(
      (a) =>
        Boolean(a.is_external_support) ||
        (a.service_scope && (a.service_scope.level !== "ward" || a.service_scope.id !== s33.ward_b)),
    )
    .map((a) => ({
      staff: a.staff,
      staff_id: a.staff_id ?? null,
      date: a.date,
      slot: a.slot,
      shift_code: a.shift_code,
      service_scope: a.service_scope,
      is_external_support: Boolean(a.is_external_support),
      home_ward_id: a.home_ward_id ?? null,
    }));
  assert.deepEqual(crossWardAfterB, crossWardBeforeB, "R6-A P1-1: Ward B external support rows & staff_id must stay 100% intact after UI save");
  assert.equal(wbV2.cells[wbPair.s1][wbSwapDayIdx], wbPair.c2);
  assert.equal(wbV2.cells[wbPair.s2][wbSwapDayIdx], wbPair.c1);
  check(true, "R6-A P1-1: Ward B server API confirmed external support rows, staff_id & edited shifts intact");

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  await page.locator('[data-testid="smart-solve-trigger"]').click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor();
  await page.locator('[data-testid="mode-dept-joint"]').click();
  await page.locator('[data-testid="joint-split-fortnight"]').click();
  await page.waitForTimeout(250);
  const mobileDrawerOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(mobileDrawerOverflow <= 1, `S33 AC-08: mobile 390x844 fortnight drawer zero overflow (${mobileDrawerOverflow}px)`);
  await page.screenshot({ path: path.join(screenshotDir, "s33-06-mobile-390-drawer-fortnight.png"), fullPage: false });
  await page.locator(".smart-solve-drawer .ant-drawer-close").click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor({ state: "detached" });

  // Restore desktop viewport & head_nurse session for caller
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, baseUrl, token);
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyS33FortnightSplitPublish(args), { withWorker: true });
}
