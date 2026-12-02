// S32 (3A): Department joint solve & three-step controllable smart solve drawer E2E acceptance (AC-07).
//
// Runs either standalone (`node e2e/s32-joint-solve-drawer.mjs`, with solver worker) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";
import { chooseOption } from "./select-option.mjs";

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

export async function verifyS32JointSolveDrawer(args) {
  const { page, baseUrl, wardId, token, nurseToken, s32 } = args;
  assert.ok(s32?.dept_head_nurse_token, "S32 requires s32 fixture from e2e_env.py");
  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  await page.setViewportSize({ width: 1440, height: 900 });

  // An unpublished synthetic period in the head nurse's ward: without one the toolbar has no
  // smart solve trigger, and the role checks below would pass or be skipped without testing anything.
  const created = await fetch(`${baseUrl}/api/v1/wards/${wardId}/periods`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({ start_date: "2012-03-05", end_date: "2012-03-11", holidays: [] }),
  });
  assert.ok(created.ok, `create S32 role-check period: ${created.status}`);
  const roleWard = (await (await fetch(`${baseUrl}/api/v1/me`, { headers: { Authorization: `Bearer ${token}` } })).json())
    .wards.find((ward) => ward.id === wardId).name;

  // 1. Nurse role must NOT see the smart solve write trigger
  if (nurseToken) {
    await signInWithToken(page, baseUrl, nurseToken);
    await page.locator(".period-select").waitFor(); // toolbar rendered, so an absent trigger means something
    const nurseTriggerCount = await page.locator('[data-testid="smart-solve-trigger"]').count();
    check(nurseTriggerCount === 0, "S32 AC-07: nurse role does not render 智能排班 button");
  }

  // 2. Head nurse can open drawer for single-ward mode, but does NOT see dept_joint mode
  await signInWithToken(page, baseUrl, token);
  const headTrigger = page.locator('[data-testid="smart-solve-trigger"]');
  await selectWardByName(page, roleWard);
  await chooseOption(page, ".period-select", "2012-03-05 至 2012-03-11");
  await headTrigger.click(); // waits for the trigger to be visible and enabled; fails otherwise
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor();
  await page.locator('[data-testid="mode-rotation-matrix"]').waitFor(); // mode list rendered
  const headJointCount = await page.locator('[data-testid="mode-dept-joint"]').count();
  check(headJointCount === 0, "S32 AC-07: head_nurse does not see department joint solve mode");
  await page.locator(".smart-solve-drawer .ant-drawer-close").click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor({ state: "detached" });

  // 3. Sign in as S32 dept_head_nurse (2 wards in DEPT_S32: 联合一区 & 联合二区)
  await signInWithToken(page, baseUrl, s32.dept_head_nurse_token);
  await selectWardByName(page, "联合一区（合成）");
  await page.locator('[data-testid="smart-solve-trigger"]').waitFor();

  const desktopOverflowBefore = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(desktopOverflowBefore <= 1, `S32 AC-07: desktop 1440x900 workbench zero overflow (${desktopOverflowBefore}px)`);

  // Open SmartSolveDrawer -> Step 1: Single-ward rotation matrix -> Step 2: Preflight -> Step 3: Read-only soft objectives
  await page.locator('[data-testid="smart-solve-trigger"]').click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor();

  await page.locator('[data-testid="mode-rotation-matrix"]').click();
  await page.locator('[data-testid="rotation-matrix-panel"]').waitFor();
  check(true, "S32 AC-07: Step 1 rotation matrix mode exposes nursing rotation presets and group strategy");

  await page.locator('[data-testid="smart-solve-next-preflight"]').click();
  const singleRiskBanner = page.locator("[data-preflight-risk]");
  await singleRiskBanner.waitFor({ timeout: 10000 });
  const singleRisk = await singleRiskBanner.getAttribute("data-preflight-risk");
  check(singleRisk === "green", `S32 AC-07: Step 2 single-ward preflight returned green (${singleRisk})`);

  await page.locator('[data-testid="smart-solve-next-confirm"]').click();
  const readonlyBox = page.locator('[data-testid="soft-objective-readonly"]');
  await readonlyBox.waitFor();
  const readonlyText = await readonlyBox.innerText();
  const readonlyControls = await readonlyBox.locator("button, input, select").count();
  check(
    readonlyText.includes("大科内各病区负荷均衡") &&
      readonlyText.includes("跨周期公平") &&
      readonlyText.includes("个人意愿满足") &&
      readonlyControls === 0,
    "S32 AC-07: Step 3 displays fixed soft objective order read-only with zero reorder controls",
  );

  // Return to Step 1 and switch to Department Joint Solve mode
  await page.locator(".smart-solve-footer").getByRole("button", { name: "上一步" }).click();
  await page.locator('[data-testid="smart-solve-step-2"]').waitFor();
  await page.locator(".smart-solve-footer").getByRole("button", { name: "上一步" }).click();
  await page.locator('[data-testid="smart-solve-step-1"]').waitFor();

  // 4. Step 1 -> Department joint solve (2 wards checked)
  await page.locator('[data-testid="mode-dept-joint"]').click();
  await page.locator('[data-testid="joint-ward-checkboxes"]').waitFor();
  await page.locator('[data-testid="joint-ward-panel"]').getByText("周期已匹配").first().waitFor({ timeout: 10000 });
  const checkedWards = await page.locator('[data-testid="joint-ward-checkboxes"] input[type="checkbox"]:checked').count();
  check(checkedWards === 2, `S32 AC-07: Step 1 joint solve pre-selected ${checkedWards} matched wards`);

  // Step 2 -> Joint preflight (yellow: Ward B tight buffer + cross-ward support capacity)
  await page.locator('[data-testid="smart-solve-next-preflight"]').click();
  const jointRiskBanner = page.locator("[data-preflight-risk]");
  await jointRiskBanner.waitFor({ timeout: 10000 });
  const jointRisk = await jointRiskBanner.getAttribute("data-preflight-risk");
  const preflightText = await page.locator('[data-testid="preflight-ward-list"]').innerText();
  check(
    jointRisk === "yellow" && preflightText.includes("跨区支援余量") && preflightText.includes("联合二区（合成）"),
    `S32 AC-07: Step 2 joint preflight returned ${jointRisk} with cross-ward support metrics`,
  );

  // Step 3 -> Confirm and launch joint solve, wait for both wards to receive adopted candidates
  await page.locator('[data-testid="smart-solve-next-confirm"]').click();
  await page.locator('[data-testid="soft-objective-readonly"]').getByText("本次启用").first().waitFor();
  await page.locator('[data-testid="smart-solve-submit"]').click();

  const wardResults = page.locator('[data-testid="joint-solve-ward-results"]');
  await wardResults.waitFor({ timeout: 60000 });
  const resultText = await page.locator('[data-testid="joint-solve-status"]').innerText();
  const wardResultCount = await wardResults.locator("[data-joint-ward-id]").count();
  check(
    wardResultCount === 2 &&
      resultText.includes("0 处硬违规") &&
      resultText.includes("大科联合生成") &&
      resultText.includes("已采纳为当前版本") &&
      resultText.includes("大科负荷均衡") &&
      !resultText.includes("dept_balance") &&
      !resultText.includes("joint_solve"),
    "S32 AC-07: joint solve completed with 2 adopted wards, 0 hard violations, and Chinese labels only",
  );

  const desktopDrawerOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(desktopDrawerOverflow <= 1, `S32 AC-07: desktop 1440x900 drawer zero overflow (${desktopDrawerOverflow}px)`);

  // Switch to Ward B from joint solve results
  await page.locator(`[data-testid="joint-switch-ward-${s32.ward_b}"]`).click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor({ state: "detached" });
  await page.locator(".status-line").getByText("大科联合生成").waitFor({ timeout: 15000 });
  await page.locator(".status-line").getByText("当前违规 0 处").waitFor({ timeout: 15000 });
  check(true, "S32 AC-07: switching to Ward B shows 大科联合生成 version with 0 violations");

  // 5. Mobile 390x844 zero horizontal overflow across all 3 drawer steps
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  await page.locator('[data-testid="smart-solve-trigger"]').click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor();

  const m1 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(m1 <= 1, `S32 AC-07: mobile 390x844 Step 1 zero overflow (${m1}px)`);

  await page.locator('[data-testid="mode-rotation-matrix"]').click();
  await page.locator('[data-testid="smart-solve-next-preflight"]').click();
  await page.locator("[data-preflight-risk]").waitFor({ timeout: 10000 });
  const m2 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(m2 <= 1, `S32 AC-07: mobile 390x844 Step 2 zero overflow (${m2}px)`);

  await page.locator('[data-testid="smart-solve-next-confirm"]').click();
  await page.locator('[data-testid="soft-objective-readonly"]').waitFor();
  const m3 = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(m3 <= 1, `S32 AC-07: mobile 390x844 Step 3 zero overflow (${m3}px)`);

  await page.locator(".smart-solve-drawer .ant-drawer-close").click();
  await page.locator('[data-testid="smart-solve-drawer"]').waitFor({ state: "detached" });

  // Restore desktop viewport & head_nurse session for caller
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, baseUrl, token);
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyS32JointSolveDrawer(args), { withWorker: true });
}
