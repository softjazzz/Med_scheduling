// S42-A real Chrome E2E verification (AC-01..AC-05, RBAC isolation, 1440x900 & 390x844 zero overflow).
// Standalone: `node e2e/s42a-staff-auth.mjs`

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";
import { chooseOption } from "./select-option.mjs";

async function switchLogin(page, baseUrl, token, hash = "#/staff") {
  await page.evaluate(
    ([tok]) => {
      sessionStorage.setItem("nsched.token", tok);
    },
    [token],
  );
  await page.goto(`${baseUrl}/${hash}`);
  await page.reload();
  await page.locator(".app-header").waitFor();
  await page.locator(".page").first().waitFor();
  await page
    .waitForFunction(() => !document.querySelector(".page .ant-spin-spinning"), undefined, {
      timeout: 10000,
    })
    .catch(() => undefined);
}

async function fillDateInput(locator, isoDate) {
  await locator.click();
  await locator.fill(isoDate);
  await locator.press("Tab");
}

async function assertZeroOverflow(page, label, check) {
  const px = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(px === 0, `${label}: zero horizontal overflow (${px}px)`);
}

export async function verifyS42aStaffAuth({
  page,
  baseUrl,
  wardId,
  token,
  nursingDeptToken,
  deptHeadNurseToken,
  specialistToken,
  expectedFailures,
  expectedConsole,
  s32,
  s35,
}) {
  const checks = [];
  const check = (cond, text) => {
    assert.ok(cond, text);
    checks.push(text);
  };

  // -- 1. AC-01: Single staff CRUD, 422 phone validation, 409 VERSION_CONFLICT, archive & include_archived (head_nurse) --
  await page.setViewportSize({ width: 1440, height: 900 });
  await switchLogin(page, baseUrl, token, "#/staff");

  check(
    (await page.locator('[data-testid="staff-admin-tabs"]').count()) === 0,
    "AC-01 head_nurse keeps flat .page layout without admin tabs",
  );
  check(
    await page.getByText("从 Excel 导入人员").isVisible(),
    "AC-01 head_nurse preserves existing Excel import card",
  );

  await page.locator('[data-testid="staff-create-btn"]').click();
  const formModal = page.locator('[data-testid="staff-form-modal"]');
  await formModal.waitFor();

  await formModal.locator('[data-testid="staff-form-employee-no"]').fill("E4201");
  await formModal.locator('[data-testid="staff-form-name"]').fill("测试护师甲");
  await formModal.locator('[data-testid="staff-form-job-title"]').fill("主管护师");
  await formModal.locator('[data-testid="staff-form-phone"]').fill("12345");

  expectedFailures.push(`422 /api/v1/wards/${wardId}/staff`);
  expectedConsole.push("422");
  await page.locator('[data-testid="staff-form-submit"]').click();
  await formModal.getByText(/手机号格式不正确/).waitFor();
  check(true, "AC-01 invalid phone surfaces server 422 error in-place on phone field");

  await formModal.locator('[data-testid="staff-form-phone"]').fill("13812345678");
  await formModal.locator('[data-testid="staff-form-mentor"]').click();
  await formModal.locator('[data-testid="staff-form-target-hours"]').fill("40");
  await page.locator('[data-testid="staff-form-submit"]').click();
  await formModal.waitFor({ state: "hidden" });

  const createdRow = page.locator(".ant-table-row", { hasText: "测试护师甲" });
  await createdRow.waitFor();
  const createdRowText = await createdRow.innerText();
  check(
    createdRowText.includes("13812345678") &&
      createdRowText.includes("主管护师") &&
      createdRowText.includes("带教"),
    "AC-01 newly created staff appears with phone, job title, and mentor badge",
  );

  // Locate created staff id/code via API for deterministic conflict & edit verification
  const staffResp = await fetch(`${baseUrl}/api/v1/wards/${wardId}/staff`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const staffList = await staffResp.json();
  const createdStaff = staffList.find((s) => s.employee_no === "E4201");
  check(Boolean(createdStaff), "AC-01 created staff persisted with auto-generated code");

  // Open edit modal -> verify code is read-only -> provoke 409 VERSION_CONFLICT -> refresh
  await page.locator(`[data-testid="staff-edit-btn-${createdStaff.code}"]`).click();
  await formModal.waitFor();
  check(
    await formModal.locator('[data-testid="staff-form-code"]').isDisabled(),
    "AC-01 code field is read-only in edit modal",
  );

  const concurrentPatch = await fetch(
    `${baseUrl}/api/v1/wards/${wardId}/staff/${createdStaff.id}`,
    {
      method: "PATCH",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify({ expected_version: createdStaff.version, job_title: "副主任护师" }),
    },
  );
  check(concurrentPatch.status === 200, "AC-01 concurrent background update bumps staff version");

  await formModal.locator('[data-testid="staff-form-name"]').fill("测试护师甲冲突");
  expectedFailures.push(`409 /api/v1/wards/${wardId}/staff/${createdStaff.id}`);
  expectedConsole.push("409");
  await page.locator('[data-testid="staff-form-submit"]').click();
  await page.locator('[data-testid="staff-form-error"]').waitFor();
  check(
    (await page.locator('[data-testid="staff-form-error"]').innerText()).includes("刷新"),
    "AC-01 409 VERSION_CONFLICT shows conflict guidance without silent overwrite",
  );
  await page.locator('[data-testid="staff-form-error"]').getByRole("button", { name: "刷新名册" }).click();
  await formModal.waitFor({ state: "hidden" });

  // Edit with fresh version and update phone
  await page.locator(`[data-testid="staff-edit-btn-${createdStaff.code}"]`).click();
  await formModal.waitFor();
  await formModal.locator('[data-testid="staff-form-name"]').fill("测试护师甲已改");
  await formModal.locator('[data-testid="staff-form-phone"]').fill("13987654321");
  await page.locator('[data-testid="staff-form-submit"]').click();
  await formModal.waitFor({ state: "hidden" });
  const updatedRow = page.locator(".ant-table-row", { hasText: "测试护师甲已改" });
  await updatedRow.waitFor();
  check(
    (await updatedRow.innerText()).includes("13987654321"),
    "AC-01 edit with fresh expected_version updates name and phone",
  );

  // Archive staff & verify include_archived toggle
  await page.locator(`[data-testid="staff-archive-btn-${createdStaff.code}"]`).click();
  await page.locator(".ant-popconfirm:visible").getByRole("button", { name: /确认停用/ }).click();
  await updatedRow.waitFor({ state: "hidden" });
  check(true, "AC-01 archived staff leaves default active list");

  await page.locator('[data-testid="staff-include-archived-switch"]').click();
  await page.locator(`[data-testid="staff-archived-tag-${createdStaff.code}"]`).waitFor();
  check(
    (await page.locator(`[data-testid="staff-edit-btn-${createdStaff.code}"]`).isDisabled()) &&
      (await page.locator(`[data-testid="staff-archive-btn-${createdStaff.code}"]`).isDisabled()),
    "AC-01 include_archived shows archived badge and disables edit/archive buttons",
  );
  await page.locator('[data-testid="staff-include-archived-switch"]').click();

  // -- 2. AC-03: Pregnancy / lactation register, 409 overlap, and early terminate (head_nurse) --
  await page.locator('[data-testid="staff-pregnancy-btn-S001"]').click();
  const pregDrawer = page.locator('[data-testid="staff-pregnancy-drawer"]');
  await pregDrawer.waitFor();
  check(
    await pregDrawer.locator('[data-testid="pregnancy-create-form"]').isVisible(),
    "AC-03 head_nurse sees pregnancy registration form",
  );

  await fillDateInput(pregDrawer.locator('[data-testid="pregnancy-start-date"]'), "2026-12-01");
  await fillDateInput(pregDrawer.locator('[data-testid="pregnancy-end-date"]'), "2027-03-31");
  await pregDrawer.locator('[data-testid="pregnancy-create-submit"]').click();
  await pregDrawer.locator('[data-testid="pregnancy-records-list"]').getByText("2026-12-01 至 2027-03-31").waitFor();
  check(true, "AC-03 head_nurse registers pregnancy record and sees restriction summary");

  // Overlapping dates -> 409 PREGNANCY_LACTATION_OVERLAP
  await fillDateInput(pregDrawer.locator('[data-testid="pregnancy-start-date"]'), "2026-12-15");
  await fillDateInput(pregDrawer.locator('[data-testid="pregnancy-end-date"]'), "2027-01-15");
  expectedFailures.push(`409 /api/v1/wards/${wardId}/staff/`);
  expectedConsole.push("409");
  await pregDrawer.locator('[data-testid="pregnancy-create-submit"]').click();
  await pregDrawer.locator('[data-testid="pregnancy-action-error"]').waitFor();
  check(
    (await pregDrawer.locator('[data-testid="pregnancy-action-error"]').innerText()).includes("重叠"),
    "AC-03 overlapping pregnancy dates surface 409 PREGNANCY_LACTATION_OVERLAP message",
  );

  // Early terminate with note
  await pregDrawer.locator('[data-testid^="pregnancy-terminate-btn-"]').first().click();
  await pregDrawer.locator('[data-testid="pregnancy-terminate-note"]').fill("提前休假结束");
  await pregDrawer.locator('[data-testid="pregnancy-terminate-confirm"]').click();
  await pregDrawer.getByText("已终止").first().waitFor();
  await pregDrawer.getByText(/提前休假结束/).waitFor();
  check(true, "AC-03 head_nurse early-terminates pregnancy record with expected_version and note");

  // Seed a lactation record for read-only verification by dept_head_nurse
  await pregDrawer.getByText("哺乳期", { exact: true }).click();
  await fillDateInput(pregDrawer.locator('[data-testid="pregnancy-start-date"]'), "2027-06-01");
  await fillDateInput(pregDrawer.locator('[data-testid="pregnancy-end-date"]'), "2027-09-30");
  await pregDrawer.locator('[data-testid="pregnancy-create-submit"]').click();
  await pregDrawer.getByText("2027-06-01 至 2027-09-30").waitFor();

  await page.locator(".ant-drawer-close").click();
  await pregDrawer.waitFor({ state: "hidden" });

  // Prepare phone on nurse_b (S005) via head_nurse API for self-phone AC-02 verification
  const s005 = staffList.find((s) => s.code === "S005");
  if (s005) {
    const setSelfPhone = await fetch(`${baseUrl}/api/v1/wards/${wardId}/staff/${s005.id}`, {
      method: "PATCH",
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify({ expected_version: s005.version, phone: "13666668888" }),
    });
    check(setSelfPhone.status === 200, "AC-02 fixture sets phone on bound nurse S005");
  }

  // -- 3. AC-02 & AC-03: scheduler_specialist privacy isolation (no phone column/input, no pregnancy requests) --
  // Grant demo specialist_user write scope on wardId (e2e_env seeds user_ward only without user_org_scope).
  const specMeResp = await fetch(`${baseUrl}/api/v1/me`, {
    headers: { Authorization: `Bearer ${specialistToken}` },
  });
  check(specMeResp.status === 200, "AC-02 fixture fetches scheduler_specialist /me");
  const specMe = await specMeResp.json();
  const specGrantResp = await fetch(`${baseUrl}/api/v1/admin/specialist-grants`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${nursingDeptToken}`,
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
    },
    body: JSON.stringify({
      user_id: specMe.user.id,
      scopes: [
        {
          scope_level: "ward",
          scope_id: wardId,
          access_mode: "write",
          allow_cross_ward_copy: false,
        },
      ],
    }),
  });
  check(specGrantResp.status === 201, "AC-02 fixture grants ward write scope to scheduler_specialist");

  const forbiddenRequests = [];
  const trackForbidden = (req) => {
    const pathname = new URL(req.url()).pathname;
    if (
      pathname.includes("/pregnancy-lactation") ||
      pathname.includes("/admin/specialist-") ||
      pathname.includes("/support-wards")
    ) {
      forbiddenRequests.push(`${req.method()} ${pathname}`);
    }
  };
  page.on("request", trackForbidden);
  await switchLogin(page, baseUrl, specialistToken, "#/staff");

  const specHeaders = await page.locator(".ant-table-thead th").allInnerTexts();
  check(
    !specHeaders.includes("手机号") && !specHeaders.includes("孕哺状态"),
    `AC-02/AC-03 scheduler_specialist hides phone & pregnancy columns (${specHeaders.join(",")})`,
  );
  check(
    (await page.locator('[data-testid^="staff-pregnancy-btn-"]').count()) === 0 &&
      (await page.locator('[data-testid="staff-admin-tabs"]').count()) === 0,
    "AC-03/AC-04 scheduler_specialist has zero pregnancy buttons and zero admin tabs",
  );

  // Edit S002 as scheduler_specialist and verify PATCH omits `phone` and `code`
  await page.locator('[data-testid="staff-edit-btn-S002"]').click();
  await formModal.waitFor();
  check(
    (await formModal.locator('[data-testid="staff-form-phone"]').count()) === 0,
    "AC-02 scheduler_specialist edit modal renders no phone input",
  );
  await formModal.locator('[data-testid="staff-form-job-title"]').fill("护师");
  const specPatchReqPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/wards/${wardId}/staff/`) && req.method() === "PATCH",
  );
  await page.locator('[data-testid="staff-form-submit"]').click();
  const specPatchReq = await specPatchReqPromise;
  const specPatchBody = JSON.parse(specPatchReq.postData() ?? "{}");
  await formModal.waitFor({ state: "hidden" });
  check(
    !("phone" in specPatchBody) && !("code" in specPatchBody) && typeof specPatchBody.expected_version === "number",
    `AC-02 scheduler_specialist PATCH omits phone & code (${Object.keys(specPatchBody).join(",")})`,
  );
  page.off("request", trackForbidden);
  check(
    forbiddenRequests.length === 0,
    `AC-03/AC-04 scheduler_specialist made zero forbidden requests (${forbiddenRequests.join(",")})`,
  );

  // -- 4. AC-02 & AC-03: nurse redacted roster & self-only phone/restrictions --
  await switchLogin(page, baseUrl, s35.nurse_b_token, "#/staff");
  const nurseHeaders = await page.locator(".ant-table-thead th").allInnerTexts();
  check(
    !nurseHeaders.includes("工号") &&
      (await page.locator('[data-testid="staff-create-btn"]').count()) === 0 &&
      (await page.getByText("从 Excel 导入人员").count()) === 0 &&
      (await page.locator('[data-testid^="staff-edit-btn-"]').count()) === 0,
    "AC-02 nurse sees redacted roster without employee_no, create, import, or edit controls",
  );
  const selfRow = page.locator(".ant-table-row", { hasText: "S005" });
  await selfRow.waitFor();
  check(
    (await selfRow.innerText()).includes("13666668888") && (await selfRow.innerText()).includes("本人"),
    "AC-02 nurse sees own phone on self row",
  );
  check(
    (await page.locator('[data-testid="staff-pregnancy-btn-S001"]').count()) === 0,
    "AC-03 nurse cannot view other staff pregnancy restrictions",
  );
  await page.locator('[data-testid="staff-pregnancy-btn-S005"]').click();
  await pregDrawer.waitFor();
  check(
    (await pregDrawer.locator('[data-testid="pregnancy-readonly-banner"]').isVisible()) &&
      (await pregDrawer.locator('[data-testid="pregnancy-create-form"]').count()) === 0,
    "AC-03 nurse self pregnancy drawer is strictly read-only",
  );
  await page.locator(".ant-drawer-close").click();
  await pregDrawer.waitFor({ state: "hidden" });

  // -- 5. AC-03 (dept_head_nurse read-only pregnancy) & AC-05 (cross-ward support direct grant/DELETE revoke) --
  await switchLogin(page, baseUrl, deptHeadNurseToken, "#/staff");
  check(
    (await page.getByRole("tab", { name: "病区人员名册" }).isVisible()) &&
      (await page.getByRole("tab", { name: "跨区支援授权" }).isVisible()) &&
      (await page.getByRole("tab", { name: "排班专员授权" }).count()) === 0,
    "AC-04/AC-05 dept_head_nurse sees roster + support-wards tabs only (no specialist tab)",
  );
  await page.locator('[data-testid="staff-pregnancy-btn-S001"]').click();
  await pregDrawer.waitFor();
  await pregDrawer.getByText("2027-06-01 至 2027-09-30").waitFor();
  check(
    (await pregDrawer.locator('[data-testid="pregnancy-readonly-banner"]').isVisible()) &&
      (await pregDrawer.locator('[data-testid="pregnancy-create-form"]').count()) === 0 &&
      (await pregDrawer.locator('[data-testid^="pregnancy-terminate-btn-"]').count()) === 0,
    "AC-03 dept_head_nurse pregnancy drawer is strictly read-only",
  );
  await page.locator(".ant-drawer-close").click();
  await pregDrawer.waitFor({ state: "hidden" });

  // Switch to S32 dept_head_nurse (2-ward department DEPT_S32: S32A + S32B)
  await switchLogin(page, baseUrl, s32.dept_head_nurse_token, "#/staff");
  await page.getByRole("tab", { name: "跨区支援授权" }).click();
  await page.locator('[data-testid="support-ward-auth-tab"]').waitFor();
  check(
    (await page.locator('[data-testid="support-ward-s43-notice"]').innerText()).includes("S43"),
    "AC-05 support-wards tab clearly states S43 two-level approval scope boundary",
  );

  await page.locator('[data-testid="support-grant-open-btn"]').click();
  const supportModal = page.locator('[data-testid="support-grant-modal"]');
  await supportModal.waitFor();
  const homeStaffRespPromise = page.waitForResponse(
    (resp) => resp.url().includes(`/api/v1/wards/${s32.ward_a}/staff`) && resp.status() === 200,
  );
  await chooseOption(page, ".support-home-ward-select", "联合一区（合成）（S32A）");
  await homeStaffRespPromise;
  await chooseOption(page, ".support-staff-select", "一区合成护士01（A01）");
  await chooseOption(page, ".support-target-ward-select", "联合二区（合成）（S32B）");
  await page.locator('[data-testid="support-grant-submit"]').click();
  await supportModal.waitFor({ state: "hidden" });

  const grantedSupportRow = page
    .locator('[data-testid="support-grants-table"] .ant-table-row', { hasText: "A01" })
    .first();
  await grantedSupportRow.waitFor();
  check(true, "AC-05 dept_head_nurse creates direct cross-ward support grant");

  const delReqPromise = page.waitForRequest(
    (req) =>
      req.url().includes(`/api/v1/departments/${s32.department_id}/support-wards/`) &&
      req.method() === "DELETE",
  );
  await grantedSupportRow.locator('[data-testid^="support-revoke-btn-"]').click();
  await page.locator(".ant-popconfirm:visible").getByRole("button", { name: /确认撤销/ }).click();
  const delReq = await delReqPromise;
  const delHeaders = await delReq.allHeaders();
  check(
    Boolean(delHeaders["idempotency-key"]),
    "AC-05/AC-10 DELETE support-ward grant sends Idempotency-Key header via api.del",
  );
  await grantedSupportRow.waitFor({ state: "hidden" });
  check(true, "AC-05 revoked support-ward grant removed from active table");

  // -- 6. AC-04: nursing_dept specialist selection, grant promotion & revoke demotion --
  await switchLogin(page, baseUrl, nursingDeptToken, "#/staff");
  check(
    (await page.getByRole("tab", { name: "病区人员名册" }).isVisible()) &&
      (await page.getByRole("tab", { name: "排班专员授权" }).isVisible()) &&
      (await page.getByRole("tab", { name: "跨区支援授权" }).isVisible()),
    "AC-04 nursing_dept sees all three management tabs on #/staff",
  );

  const orgTreeRespPromise = page.waitForResponse(
    (resp) => resp.url().includes("/api/v1/org/tree") && resp.status() === 200,
  );
  await page.getByRole("tab", { name: "排班专员授权" }).click();
  await page.locator('[data-testid="specialist-auth-tab"]').waitFor();
  await orgTreeRespPromise;
  await page.locator('[data-testid="specialist-filter-employee-no"]').fill("D0005");
  const filterRespPromise = page.waitForResponse(
    (resp) =>
      resp.url().includes("/api/v1/admin/specialist-candidates") &&
      resp.url().includes("employee_no=D0005") &&
      resp.status() === 200,
  );
  await page.locator('[data-testid="specialist-filter-search"]').click();
  await filterRespPromise;

  const candidateRow = page.locator('[data-testid="specialist-candidates-table"] .ant-table-row', {
    hasText: "D0005",
  });
  await candidateRow.waitFor();
  check(
    (await candidateRow.innerText()).includes("护士"),
    "AC-04 specialist candidate filter locates nurse D0005",
  );

  await candidateRow.locator('[data-testid^="specialist-grant-open-"]').click();
  const grantModal = page.locator('[data-testid="specialist-grant-modal"]');
  await grantModal.waitFor();
  await chooseOption(page, ".specialist-scope-level-0", "大科");
  await chooseOption(page, ".specialist-scope-level-0", "病区");
  await chooseOption(page, ".specialist-scope-mode-0", "只读");
  await chooseOption(page, ".specialist-scope-mode-0", "读写");
  await grantModal.locator('[data-testid="specialist-scope-copy-0"]').click();
  await page.locator('[data-testid="specialist-grant-submit"]').click();
  await grantModal.waitFor({ state: "hidden" });

  await page.locator('[data-testid="specialist-last-action-alert"]').waitFor();
  check(
    (await page.locator('[data-testid="specialist-last-action-alert"]').innerText()).includes("排班专员"),
    "AC-04 granting specialist scope promotes nurse to scheduler_specialist",
  );

  const activeGrantRow = page
    .locator('[data-testid="specialist-grants-table"] .ant-table-row', { hasText: "D0005" })
    .first();
  await activeGrantRow.waitFor();
  await activeGrantRow.locator('[data-testid^="specialist-revoke-btn-"]').click();
  await page.locator(".ant-popconfirm:visible").getByRole("button", { name: /确认撤销/ }).click();
  await page
    .locator('[data-testid="specialist-last-action-alert"]', { hasText: "自动降级" })
    .waitFor();
  check(true, "AC-04 revoking last specialist grant displays automatic demotion to nurse");

  await page.locator('[data-testid="specialist-include-revoked"]').click();
  const revokedRow = page
    .locator('[data-testid="specialist-grants-table"] .ant-table-row', { hasText: "D0005" })
    .first();
  await revokedRow.waitFor();
  check(
    (await revokedRow.innerText()).includes("已撤销"),
    "AC-04 include_revoked toggle displays revoked specialist grant",
  );

  // -- 7. AC-11: Zero horizontal overflow at 1440x900 and 390x844 across all tabs --
  for (const [width, height] of [
    [1440, 900],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    for (const tabName of ["病区人员名册", "排班专员授权", "跨区支援授权"]) {
      await page.getByRole("tab", { name: tabName }).click();
      await page
        .waitForFunction(() => !document.querySelector(".page .ant-spin-spinning"), undefined, {
          timeout: 10000,
        })
        .catch(() => undefined);
      await assertZeroOverflow(page, `AC-11 #/staff/${tabName} @${width}x${height}`, check);
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyS42aStaffAuth(args));
}
