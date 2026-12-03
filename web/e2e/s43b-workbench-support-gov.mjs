// S43-B real Chrome E2E verification (AC-04..AC-08, AC-11..AC-12):
// - Workbench direct Quick-Swap + single-step Undo + server /rosters/validate + S40 toolbar invariant
// - Pure Canvas PNG export blob + mandatory diagonal "草案" watermark on unpublished vs clean published
// - Two-level cross-ward support requests (intra-dept by dept_head_nurse, cross-dept 403 for dept_head_nurse / 200 for nursing_dept -> active grant)
// - Admin User Credentials modal (set username/password for nurse_a3 + verify formal /auth/login)
// - Strict monotonic governance switch ON -> lower-layer loosen 422 GOVERNANCE_CANNOT_LOOSEN & upper-rule lock UI + 403 UPPER_RULE_LOCKED
// - Zero horizontal overflow at 1440x900 and 390x844
//
// Standalone: `node web/e2e/s43b-workbench-support-gov.mjs`

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";
import { chooseOption } from "./select-option.mjs";

const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

async function readDownloadBuffer(download) {
  const stream = await download.createReadStream();
  assert.ok(stream, "download createReadStream returned null");
  const chunks = [];
  for await (const chunk of stream) {
    chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
  }
  return Buffer.concat(chunks);
}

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
  await page.locator(".app-header").first().waitFor({ timeout: 15000 });
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
  await page
    .waitForFunction(() => !document.querySelector(".page .ant-spin-spinning"), undefined, {
      timeout: 10000,
    })
    .catch(() => undefined);
}

async function assertZeroOverflow(page, label, check) {
  await page
    .waitForFunction(() => !document.querySelector(".page .ant-spin-spinning"), undefined, {
      timeout: 10000,
    })
    .catch(() => undefined);
  const delta = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(delta === 0, `${label}: 0px horizontal overflow (delta=${delta}px)`);
}

/** Decode PNG bytes in browser canvas and count diagonal red-orange watermark pixels blended over white cells. */
async function countDraftWatermarkPixels(page, pngBuffer) {
  const base64 = pngBuffer.toString("base64");
  return page.evaluate(async (b64) => {
    const img = new Image();
    img.src = `data:image/png;base64,${b64}`;
    await new Promise((resolve, reject) => {
      img.onload = resolve;
      img.onerror = () => reject(new Error("failed to decode exported PNG"));
    });
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, 0, 0);
    const { data, width, height } = ctx.getImageData(0, 0, canvas.width, canvas.height);
    let watermarkPixels = 0;
    // rgba(212, 56, 13, 0.24) over #ffffff blends to ~(245, 207, 197): R>=225, R-B>=35, R-G>=25
    // Skip top header band (first 14% height) to measure strictly inside the roster grid area.
    const startY = Math.floor(height * 0.14);
    for (let y = startY; y < height; y += 2) {
      for (let x = 0; x < width; x += 2) {
        const idx = (y * width + x) * 4;
        const r = data[idx];
        const g = data[idx + 1];
        const b = data[idx + 2];
        if (r >= 225 && g >= 175 && g <= 228 && b >= 165 && b <= 218 && r - b >= 35 && r - g >= 25) {
          watermarkPixels += 1;
        }
      }
    }
    return { width, height, watermarkPixels };
  }, base64);
}

async function resolveS43Fixture(baseUrl, provided) {
  if (provided) return provided;
  const login = async (username, password) => {
    const resp = await fetch(`${baseUrl}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    assert.equal(resp.status, 200, `fallback login ${username} failed: ${resp.status}`);
    return (await resp.json()).token;
  };
  const head_a1_token = await login("s43_head_a1", "S43Head123");
  const dept_head_a_token = await login("s43_dept_a", "S43Dept123");
  const nursing_dept_token = await login("s43_nursing", "S43Admin123");

  const headMe = await (
    await fetch(`${baseUrl}/api/v1/me`, { headers: { Authorization: `Bearer ${head_a1_token}` } })
  ).json();
  const wardA1 = headMe.wards.find((w) => w.code === "S43A1") ?? headMe.wards[0];
  assert.ok(wardA1, "fallback resolver could not locate S43A1 ward");

  const periods = await (
    await fetch(`${baseUrl}/api/v1/wards/${wardA1.id}/periods`, {
      headers: { Authorization: `Bearer ${head_a1_token}` },
    })
  ).json();
  const pubPeriod = periods.find((p) => p.published_version !== null);
  const draftPeriod = periods.find((p) => p.published_version === null);
  assert.ok(pubPeriod && draftPeriod, "fallback resolver could not locate S43 published & draft periods");

  const users = await (
    await fetch(`${baseUrl}/api/v1/admin/users`, {
      headers: { Authorization: `Bearer ${head_a1_token}` },
    })
  ).json();
  const nurse3 = users.find((u) => u.display_name === "S43合成护士03" || u.employee_no === "S43003");
  assert.ok(nurse3, "fallback resolver could not locate nurse_a3 user");

  return {
    dept_a_id: wardA1.department_id,
    ward_a1_id: wardA1.id,
    period_published_id: pubPeriod.id,
    period_draft_id: draftPeriod.id,
    head_a1_token,
    dept_head_a_token,
    nursing_dept_token,
    nurse_a3_user_id: nurse3.id,
  };
}

export async function verifyS43bWorkbenchSupportGov(args) {
  const { page, baseUrl, expectedFailures, expectedConsole } = args;
  const s43 = await resolveS43Fixture(baseUrl, args.s43);

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  // =========================================================================
  // 1. AC-04 & AC-05: Workbench Quick-Swap + Undo + Server /validate + Canvas PNG Export
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, s43.head_a1_token, "#/workbench");

  const headSiderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(headSiderCount === 8, `S43-B: head_nurse PC sider keeps strictly 8 items (${headSiderCount})`);

  // Select draft period (2027-06-14 至 2027-06-20)
  await chooseOption(page, ".period-select", "2027-06-14 至 2027-06-20");
  await page.locator(".grid-scroll").waitFor({ timeout: 10000 });
  await page.getByText(/^当前违规 \d+ 处$/).waitFor({ timeout: 10000 });

  // S40 AC-03 toolbar invariants: 4 groups, single line, >=40px height, export-png-btn in 输出
  const toolbarGroups = await page
    .locator(".period-toolbar [role=group]")
    .evaluateAll((els) => els.map((e) => e.getAttribute("aria-label")));
  assert.deepEqual(
    toolbarGroups,
    ["周期与版本", "排班生成", "审批与发布", "输出"],
    "S40 AC-03: 4 toolbar command groups preserved",
  );
  const pngGroup = await page
    .locator('[data-testid="export-png-btn"]')
    .evaluate((el) => el.closest("[role=group]")?.getAttribute("aria-label") ?? null);
  check(pngGroup === "输出", "AC-05/S40: export-png-btn sits inside existing 输出 group");

  const toolbarMetrics = await page.evaluate(() => {
    const groupsIntact = [...document.querySelectorAll(".period-toolbar [role=group]")].every((g) => {
      const tops = [...g.querySelectorAll(".ant-btn, .ant-select")].map((e) =>
        Math.round(e.getBoundingClientRect().top),
      );
      return new Set(tops).size <= 1;
    });
    const heightsOk = [...document.querySelectorAll(".period-toolbar .ant-btn")].every(
      (b) => b.getBoundingClientRect().height >= 40,
    );
    return { groupsIntact, heightsOk };
  });
  check(
    toolbarMetrics.groupsIntact && toolbarMetrics.heightsOk,
    "S40 AC-03: 1440px toolbar groups stay single-line and all buttons >= 40px",
  );

  // Quick-Swap on draft period: S43N01|2027-06-14 ("A") <-> S43N02|2027-06-14 ("P")
  const cellA = page.locator('[data-cell="S43N01|2027-06-14"]');
  const cellB = page.locator('[data-cell="S43N02|2027-06-14"]');
  await cellA.waitFor({ timeout: 10000 });
  check(
    (await cellA.innerText()).trim().includes("A") && (await cellB.innerText()).trim().includes("P"),
    "AC-04 baseline: S43N01=A and S43N02=P on 2027-06-14",
  );

  await page.locator('[data-testid="workbench-quick-swap-btn"]').click();
  const swapModal = page.locator('[data-testid="quick-swap-modal"]');
  await swapModal.waitFor({ timeout: 5000 });

  await chooseOption(page, ".quick-swap-staff-a", "S43合成护士01（S43N01）");
  await chooseOption(page, ".quick-swap-staff-b", "S43合成护士02（S43N02）");
  await swapModal.locator('[data-testid="quick-swap-preview"]').waitFor({ timeout: 5000 });

  const validateRespP = page.waitForResponse(
    (r) =>
      r.url().includes(`/api/v1/wards/${s43.ward_a1_id}/periods/${s43.period_draft_id}/rosters/validate`) &&
      r.request().method() === "POST",
  );
  await page.locator('[data-testid="quick-swap-confirm-btn"]').click();
  await swapModal.waitFor({ state: "hidden" });
  const validateResp = await validateRespP;
  check(validateResp.status() === 200, "AC-04: Quick-Swap triggers server POST /rosters/validate (200)");
  check(
    (await cellA.innerText()).trim().includes("P") && (await cellB.innerText()).trim().includes("A"),
    "AC-04: Quick-Swap atomically swaps S43N01 (A->P) and S43N02 (P->A) in grid",
  );
  await page.getByText("有 2 格未保存").waitFor({ timeout: 5000 });
  check(true, "AC-04: Quick-Swap marks exactly 2 unsaved cells");

  // Single-step Undo restores both cells at once
  await page.getByRole("button", { name: "撤销" }).click();
  await page.waitForFunction(
    () => {
      const a = document.querySelector('[data-cell="S43N01|2027-06-14"]')?.textContent ?? "";
      const b = document.querySelector('[data-cell="S43N02|2027-06-14"]')?.textContent ?? "";
      return a.includes("A") && b.includes("P");
    },
    undefined,
    { timeout: 5000 },
  );
  check(true, "AC-04: single-step Undo cleanly reverts both swapped cells");

  // AC-05: PNG Export on UNPUBLISHED draft period -> must carry -草案 suffix & diagonal watermark
  const draftDownloadP = page.waitForEvent("download");
  await page.locator('[data-testid="export-png-btn"]').click();
  const draftDownload = await draftDownloadP;
  const draftFilename = draftDownload.suggestedFilename();
  const draftBuf = await readDownloadBuffer(draftDownload);
  check(
    draftFilename.endsWith("-草案.png") &&
      draftBuf.subarray(0, 8).equals(PNG_MAGIC) &&
      draftBuf.length > 2000,
    `AC-05: unpublished draft PNG exported with -草案 suffix and valid PNG header (${draftFilename}, ${draftBuf.length}B)`,
  );
  const draftPixels = await countDraftWatermarkPixels(page, draftBuf);
  check(
    draftPixels.watermarkPixels >= 400,
    `AC-05: draft PNG contains mandatory diagonal 草案 watermark pixels (${draftPixels.watermarkPixels})`,
  );

  // Switch to PUBLISHED clean period (2027-06-07 至 2027-06-13) -> clean PNG without -草案 or watermark
  await chooseOption(page, ".period-select", "2027-06-07 至 2027-06-13");
  await page.locator(".grid-scroll").waitFor({ timeout: 10000 });
  await page.locator(".version-stamp", { hasText: "发布版" }).waitFor({ timeout: 10000 });
  await page.getByText("当前违规 0 处").waitFor({ timeout: 10000 });

  const pubDownloadP = page.waitForEvent("download");
  await page.locator('[data-testid="export-png-btn"]').click();
  const pubDownload = await pubDownloadP;
  const pubFilename = pubDownload.suggestedFilename();
  const pubBuf = await readDownloadBuffer(pubDownload);
  check(
    pubFilename.endsWith(".png") &&
      !pubFilename.includes("-草案") &&
      pubBuf.subarray(0, 8).equals(PNG_MAGIC) &&
      pubBuf.length > 2000,
    `AC-05: clean published PNG exported without -草案 suffix (${pubFilename}, ${pubBuf.length}B)`,
  );
  const pubPixels = await countDraftWatermarkPixels(page, pubBuf);
  check(
    pubPixels.watermarkPixels < 100 && draftPixels.watermarkPixels >= pubPixels.watermarkPixels + 400,
    `AC-05: clean published PNG has no draft watermark (pub=${pubPixels.watermarkPixels}, draft=${draftPixels.watermarkPixels})`,
  );

  await assertZeroOverflow(page, "AC-11 desktop 1440px #/workbench", check);

  // =========================================================================
  // 2. AC-07: Two-Level Cross-Ward Support Requests (head_nurse -> dept_head_nurse -> nursing_dept)
  // =========================================================================
  await signInWithToken(page, s43.head_a1_token, "#/staff");
  check(
    (await page.locator('[data-testid="staff-admin-tabs"]').count()) === 0 &&
      (await page.getByText("从 Excel 导入人员").isVisible()),
    "S42A/AC-07: head_nurse preserves flat #/staff without tabs and keeps Excel import card",
  );

  await page.locator('[data-testid="staff-support-requests-open-btn"]').click();
  const supportDrawer = page.locator('[data-testid="staff-support-requests-drawer"]');
  await supportDrawer.waitFor({ timeout: 10000 });

  // Create intra-department request: S43N01 (S43内科一区 -> S43内科二区)
  await supportDrawer.locator('[data-testid="support-req-create-btn"]').click();
  const reqModal = page.locator('[data-testid="support-req-create-modal"]');
  await reqModal.waitFor({ timeout: 5000 });
  await chooseOption(page, ".support-req-staff-select", "S43合成护士01（S43N01）");
  await chooseOption(page, ".support-req-target-ward-select", "S43内科二区（合成）（S43A2 · S43内科大科（合成））");
  await reqModal.locator('[data-testid="support-req-level-preview"]', { hasText: "大科审批" }).waitFor({ timeout: 5000 });
  await reqModal.locator('[data-testid="support-req-note-input"]').fill("同大科临时支援");
  const intraCreateRespP = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/support-ward-requests") && r.request().method() === "POST",
  );
  await page.locator('[data-testid="support-req-submit-btn"]').click();
  const intraCreateResp = await intraCreateRespP;
  check(intraCreateResp.status() === 201, "AC-07: head_nurse submits intra-dept support request (201)");
  const intraReq = await intraCreateResp.json();
  check(intraReq.approval_level === "department", "AC-07: intra-dept request tagged approval_level=department");
  await reqModal.waitFor({ state: "hidden" });

  // Create cross-department request: S43N02 (S43内科一区 -> S43外科一区)
  await supportDrawer.locator('[data-testid="support-req-create-btn"]').click();
  await reqModal.waitFor({ timeout: 5000 });
  await chooseOption(page, ".support-req-staff-select", "S43合成护士02（S43N02）");
  await chooseOption(page, ".support-req-target-ward-select", "S43外科一区（合成）（S43B1 · S43外科大科（合成））");
  await reqModal.locator('[data-testid="support-req-level-preview"]', { hasText: "护理部终审" }).waitFor({ timeout: 5000 });
  await reqModal.locator('[data-testid="support-req-note-input"]').fill("跨大科紧急支援");
  const crossCreateRespP = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/support-ward-requests") && r.request().method() === "POST",
  );
  await page.locator('[data-testid="support-req-submit-btn"]').click();
  const crossCreateResp = await crossCreateRespP;
  check(crossCreateResp.status() === 201, "AC-07: head_nurse submits cross-dept support request (201)");
  const crossReq = await crossCreateResp.json();
  check(crossReq.approval_level === "nursing_dept", "AC-07: cross-dept request tagged approval_level=nursing_dept");
  await reqModal.waitFor({ state: "hidden" });

  await page.locator(".ant-drawer-close:visible").first().click();
  await supportDrawer.waitFor({ state: "hidden" });

  // =========================================================================
  // 3. AC-06: Admin User Credentials Modal (set username/password + verify login)
  // =========================================================================
  await page.locator('[data-testid="staff-credentials-open-btn"]').click();
  const credModal = page.locator('[data-testid="user-credentials-modal"]');
  await credModal.waitFor({ timeout: 10000 });
  const nurse3Btn = credModal.locator(`[data-testid="admin-user-cred-btn-${s43.nurse_a3_user_id}"]`);
  await nurse3Btn.waitFor({ timeout: 10000 });
  await nurse3Btn.click();
  await credModal.locator('[data-testid="admin-user-cred-form"]').waitFor({ timeout: 5000 });
  await credModal.locator('[data-testid="cred-username-input"]').fill("s43_nurse03_cred");
  await credModal.locator('[data-testid="cred-password-input"]').fill("S43CredPass123");
  const credSaveRespP = page.waitForResponse(
    (r) =>
      r.url().endsWith(`/api/v1/admin/users/${s43.nurse_a3_user_id}/credentials`) &&
      r.request().method() === "POST",
  );
  await credModal.locator('[data-testid="cred-submit-btn"]').click();
  check((await credSaveRespP).status() === 200, "AC-06: manager sets username & password for nurse_a3 (200)");
  await credModal.getByText("s43_nurse03_cred").waitFor({ timeout: 5000 });

  // Verify newly set credentials succeed on formal POST /api/v1/auth/login
  const loginCheckResp = await fetch(`${baseUrl}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "s43_nurse03_cred", password: "S43CredPass123" }),
  });
  check(loginCheckResp.status === 200, "AC-06: newly configured user logs in via POST /api/v1/auth/login (200)");
  const loginBody = await loginCheckResp.json();
  check(
    typeof loginBody.token === "string" &&
      loginBody.token.startsWith("nst_") &&
      loginBody.user?.username === "s43_nurse03_cred",
    "AC-06: formal login returns nst_ token and matching username",
  );
  await page.locator(".ant-modal-close:visible").first().click();
  await credModal.waitFor({ state: "hidden" });

  // =========================================================================
  // 4. AC-07 continued: dept_head_nurse approves intra-dept & blocked on cross-dept (403); nursing_dept approves cross-dept (200)
  // =========================================================================
  await signInWithToken(page, s43.dept_head_a_token, "#/staff");
  await page.getByRole("tab", { name: "跨区支援授权" }).click();
  await page.locator('[data-testid="support-ward-auth-tab"]').waitFor({ timeout: 10000 });
  check(
    (await page.locator('[data-testid="support-ward-s43-notice"]').innerText()).includes("S43"),
    "S42A/AC-07: support-ward-s43-notice preserved with S43 text",
  );

  // Approve intra-dept request
  const intraApproveRespP = page.waitForResponse(
    (r) =>
      r.url().endsWith(`/api/v1/support-ward-requests/${intraReq.id}/approve`) &&
      r.request().method() === "POST",
  );
  await page.locator(`[data-testid="support-req-approve-${intraReq.id}"]`).click();
  check((await intraApproveRespP).status() === 200, "AC-07: dept_head_nurse approves intra-dept request (200)");
  await page
    .locator('[data-testid="support-grants-table"] .ant-table-row', { hasText: "S43N01" })
    .waitFor({ timeout: 10000 });
  check(true, "AC-07: approved intra-dept support request automatically creates active staff_support_ward grant");

  // Cross-dept request shows nursing-dept-only indicator for dept_head_nurse, and server rejects direct approve with 403 NURSING_DEPT_APPROVAL_REQUIRED
  await page.locator(`[data-testid="support-req-nursing-only-${crossReq.id}"]`).waitFor({ timeout: 5000 });
  check(
    (await page.locator(`[data-testid="support-req-approve-${crossReq.id}"]`).count()) === 0,
    "AC-07: dept_head_nurse sees 需护理部终审 badge and no approve button on cross-dept request",
  );
  const forbiddenApprove = await fetch(
    `${baseUrl}/api/v1/support-ward-requests/${crossReq.id}/approve`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${s43.dept_head_a_token}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify({ expected_version: crossReq.version }),
    },
  );
  const forbiddenBody = await forbiddenApprove.json();
  check(
    forbiddenApprove.status === 403 && forbiddenBody.code === "NURSING_DEPT_APPROVAL_REQUIRED",
    `AC-07: server strictly blocks dept_head_nurse cross-dept approve (403 ${forbiddenBody.code})`,
  );

  // nursing_dept approves cross-dept request -> 200 & active grant
  await signInWithToken(page, s43.nursing_dept_token, "#/staff");
  await page.getByRole("tab", { name: "跨区支援授权" }).click();
  await page.locator('[data-testid="support-ward-auth-tab"]').waitFor({ timeout: 10000 });
  const crossApproveRespP = page.waitForResponse(
    (r) =>
      r.url().endsWith(`/api/v1/support-ward-requests/${crossReq.id}/approve`) &&
      r.request().method() === "POST",
  );
  await page.locator(`[data-testid="support-req-approve-${crossReq.id}"]`).click();
  check((await crossApproveRespP).status() === 200, "AC-07: nursing_dept approves cross-dept request (200)");
  await page
    .locator(`[data-testid="support-req-status-${crossReq.id}"]`, { hasText: "已通过" })
    .waitFor({ timeout: 10000 });
  await chooseOption(page, ".support-dept-select", "S43内科大科（合成）（DEPT_S43A）");
  await page
    .locator('[data-testid="support-grants-table"] .ant-table-row', { hasText: "S43N02" })
    .waitFor({ timeout: 10000 });
  check(true, "AC-07: approved cross-dept request materializes active staff_support_ward grant");

  await assertZeroOverflow(page, "AC-11 desktop 1440px #/staff support-wards tab", check);

  // =========================================================================
  // 5. AC-08: Strict Monotonic Governance Switch ON -> Lower-Layer Loosen 422 & Upper-Rule Lock
  // =========================================================================
  await signInWithToken(page, s43.nursing_dept_token, "#/rules");
  await chooseOption(page, ".ward-select", "S43内科一区（合成）");

  const govPanel = page.locator(".governance-panel");
  await govPanel.waitFor({ timeout: 10000 });
  await govPanel.locator(".ant-collapse-header").click();
  await govPanel.locator('[data-testid="gov-scope-bar"]').waitFor({ timeout: 10000 });

  // Switch to department scope -> select S43内科大科（合成）
  const deptGovRespP = page.waitForResponse(
    (r) => r.url().includes("/api/v1/rule-governance/scopes/department/") && r.request().method() === "GET",
  );
  await govPanel.locator('[data-testid="gov-scope-level-radio"]').getByText("大科", { exact: true }).click();
  await deptGovRespP;
  const nodeSelect = govPanel.locator('[data-testid="gov-scope-node-select"]');
  await nodeSelect.waitFor({ timeout: 10000 });
  if (!(await nodeSelect.innerText()).includes("S43内科大科")) {
    const pickDeptRespP = page.waitForResponse(
      (r) => r.url().includes(`/api/v1/rule-governance/scopes/department/${s43.dept_a_id}`),
    );
    await chooseOption(page, nodeSelect, "S43内科大科（合成）");
    await pickDeptRespP;
  }

  // Set monthly_night_max=6, delegate to ward, and turn enforce_strict_monotonic ON
  await govPanel.getByRole("spinbutton", { name: "自然月夜班上限" }).fill("6");
  const nightCard = govPanel.locator('[data-gov-key="monthly_night_max"]');
  const delegateBox = nightCard.locator('input[type="checkbox"]');
  if (!(await delegateBox.isChecked())) {
    await delegateBox.click();
  }
  await govPanel.locator('[data-testid="gov-strict-monotonic-switch"]').click();

  const strictSaveRespP = page.waitForResponse(
    (r) =>
      r.url().includes(`/api/v1/rule-governance/scopes/department/${s43.dept_a_id}`) &&
      r.request().method() === "PUT",
  );
  await govPanel.locator('[data-testid="gov-save-btn"]').click();
  const strictSaveResp = await strictSaveRespP;
  const strictSaveBody = await strictSaveResp.json();
  check(
    strictSaveResp.status() === 200 && strictSaveBody.strict_monotonic_enforced === true,
    "AC-08: nursing_dept enables enforce_strict_monotonic at department scope (200)",
  );

  // Switch to head_nurse on #/rules -> verify upper-rule lock & 422 GOVERNANCE_CANNOT_LOOSEN
  await signInWithToken(page, s43.head_a1_token, "#/rules");
  await page.locator('[data-testid="rules-upper-locked-banner"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="rule-upper-lock-tag-s43-nat-cov-a"]').waitFor({ timeout: 5000 });
  check(
    (await page.locator('[data-testid="rule-edit-btn-s43-nat-cov-a"]').isDisabled()) &&
      (await page.locator('[data-testid="rule-delete-btn-s43-nat-cov-a"]').isDisabled()) &&
      !(await page.locator('[data-testid="rule-edit-btn-s43-ward-cov-p"]').isDisabled()),
    "AC-08: national rule edit/delete controls are locked for head_nurse while ward rule remains editable",
  );

  // Verify direct API delete of national rule returns 403 UPPER_RULE_LOCKED
  const currentRuleSetResp = await fetch(`${baseUrl}/api/v1/wards/${s43.ward_a1_id}/rule-set`, {
    headers: { Authorization: `Bearer ${s43.head_a1_token}` },
  });
  const currentRuleSet = await currentRuleSetResp.json();
  const withoutNational = currentRuleSet.rules
    .filter((r) => r.rule.id !== "s43-nat-cov-a")
    .map((r) => ({ rule: r.rule, meta: r.meta }));
  const lockResp = await fetch(`${baseUrl}/api/v1/wards/${s43.ward_a1_id}/rule-set`, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${s43.head_a1_token}`,
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
    },
    body: JSON.stringify({
      expected_version: currentRuleSet.version,
      rules: withoutNational,
      note: "attempt delete national rule",
    }),
  });
  const lockBody = await lockResp.json();
  check(
    lockResp.status === 403 && lockBody.code === "UPPER_RULE_LOCKED",
    `AC-08: server rejects deleting national rule with 403 ${lockBody.code}`,
  );

  // Open governance panel as head_nurse -> verify strict bound hint & 422 on loosen, 200 on tighten
  await govPanel.locator(".ant-collapse-header").click();
  await govPanel.locator('[data-testid="gov-strict-status-tag"]', { hasText: "已启用严格模式" }).waitFor({ timeout: 5000 });
  const boundHintText = await govPanel.locator('[data-testid="gov-strict-bound-monthly_night_max"]').innerText();
  check(
    boundHintText.includes("6"),
    `AC-08: ward governance displays strict upper bound hint (${boundHintText})`,
  );

  const wardNightInput = govPanel.getByRole("spinbutton", { name: "自然月夜班上限" });
  await wardNightInput.fill("8");
  expectedFailures.push(`422 /api/v1/rule-governance/scopes/ward/${s43.ward_a1_id}`);
  expectedConsole.push("422");
  await govPanel.locator('[data-testid="gov-save-btn"]').click();
  await govPanel.locator('[data-testid="gov-save-error-alert"]').waitFor({ timeout: 5000 });
  check(
    (await govPanel.locator('[data-testid="gov-save-error-alert"]').innerText()).includes("宽松"),
    "AC-08: loosening monthly_night_max (8 > 6) surfaces 422 GOVERNANCE_CANNOT_LOOSEN clearly",
  );

  // Tighten to 5 (<= 6) -> 200
  await wardNightInput.fill("5");
  const tightenRespP = page.waitForResponse(
    (r) =>
      r.url().includes(`/api/v1/rule-governance/scopes/ward/${s43.ward_a1_id}`) &&
      r.request().method() === "PUT",
  );
  await govPanel.locator('[data-testid="gov-save-btn"]').click();
  check((await tightenRespP).status() === 200, "AC-08: tightening monthly_night_max (5 <= 6) succeeds (200)");

  await assertZeroOverflow(page, "AC-11 desktop 1440px #/rules strict governance", check);

  // =========================================================================
  // 6. AC-11: Narrow 390x844 Zero Horizontal Overflow Across Workbench, Staff, and Rules
  // =========================================================================
  await page.setViewportSize({ width: 390, height: 844 });
  await assertZeroOverflow(page, "AC-11 mobile 390px #/rules strict governance", check);

  await signInWithToken(page, s43.head_a1_token, "#/workbench");
  await page.locator(".grid-scroll").waitFor({ timeout: 10000 });
  await assertZeroOverflow(page, "AC-11 mobile 390px #/workbench", check);

  await signInWithToken(page, s43.head_a1_token, "#/staff");
  await assertZeroOverflow(page, "AC-11 mobile 390px #/staff head_nurse", check);

  await signInWithToken(page, s43.nursing_dept_token, "#/staff");
  await page.getByRole("tab", { name: "跨区支援授权" }).click();
  await page.locator('[data-testid="support-ward-auth-tab"]').waitFor({ timeout: 10000 });
  await assertZeroOverflow(page, "AC-11 mobile 390px #/staff support-wards tab", check);

  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

const isMain =
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isMain) {
  await runBrowserAcceptance(verifyS43bWorkbenchSupportGov, { withWorker: false });
}
