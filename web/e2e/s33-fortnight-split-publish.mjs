// S33 (3B): 14-day fortnight split joint solve, independent weekly approval/publish,
// Week-1 dependency stale banner & one-click revalidation, nurse desensitized visibility,
// and desktop 1440x900 + mobile 390x844 screenshot acceptance (AC-07, AC-08).
//
// Runs either standalone (`node e2e/s33-fortnight-split-publish.mjs`, with solver worker)
// or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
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
  const { page, baseUrl, token, s33 } = args;
  assert.ok(s33?.dept_head_nurse_token, "S33 requires s33 fixture from e2e_env.py");
  mkdirSync(screenshotDir, { recursive: true });

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  await page.setViewportSize({ width: 1440, height: 900 });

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

  // 5. Modify & republish Week 1 (swap two nurses' shifts on day 0 with explicit unlock_reason, then submit/approve/publish in UI)
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator('[data-workflow-badge="published"]').waitFor({ timeout: 15000 });
  const w1RosterResp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/periods/${s33.ward_a_w1}/rosters/1`, {
    headers: { Authorization: `Bearer ${s33.dept_head_nurse_token}` },
  });
  const w1Roster = await w1RosterResp.json();
  const day0Date = "2027-04-05";
  const baseAssignments = Array.isArray(w1Roster.assignments) ? w1Roster.assignments : [];
  const localDay0ByStaff = new Map();
  for (const a of baseAssignments) {
    if (
      a.date === day0Date &&
      (a.slot ?? "primary") === "primary" &&
      !a.is_external_support &&
      (!a.service_ward_id || a.service_ward_id === s33.ward_a)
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

  const nextCells = structuredClone(w1Roster.cells);
  nextCells[pair.s1][0] = pair.c2;
  nextCells[pair.s2][0] = pair.c1;
  const nextAssignments = baseAssignments.map((a) => {
    if (a.date === day0Date && (a.slot ?? "primary") === "primary" && !a.is_external_support) {
      if (a.staff === pair.s1) {
        const { segments: _s, is_night: _n, night_status: _ns, ...rest } = a;
        return { ...rest, shift_code: pair.c2 };
      }
      if (a.staff === pair.s2) {
        const { segments: _s, is_night: _n, night_status: _ns, ...rest } = a;
        return { ...rest, shift_code: pair.c1 };
      }
    }
    return a;
  });
  const saveV2Resp = await fetch(`${baseUrl}/api/v1/wards/${s33.ward_a}/periods/${s33.ward_a_w1}/rosters`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${s33.dept_head_nurse_token}`,
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
    },
    body: JSON.stringify({
      expected_version: 1,
      cells: nextCells,
      assignments: nextAssignments,
      locks: w1Roster.locks ?? [],
      note: "S33 验收第 1 周改版",
      unlock_reason: "S33 验收第 1 周改版",
    }),
  });
  assert.equal(saveV2Resp.status, 201, `S33: expected 201 saving Week 1 v2, got ${saveV2Resp.status}`);

  await page.reload();
  await selectWardByName(page, "双周一区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
  await page.locator(".status-line").getByText("草案 v2").waitFor({ timeout: 15000 });
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });
  await submitApprovePublish(page);
  check(true, "S33 AC-04: Week 1 unlocked, revised to v2, approved, and republished");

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

  // 8. Mobile 390x844 SmartSolveDrawer fortnight mode zero horizontal overflow
  await signInWithToken(page, baseUrl, s33.dept_head_nurse_token);
  await selectWardByName(page, "双周二区（合成）");
  await selectPeriodByText(page, "2027-04-05 至 2027-04-11");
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
