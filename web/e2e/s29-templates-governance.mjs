// S29 AC-06 & AC-07 real Chrome E2E verification (desktop 1440px + mobile 390px).
// Runnable alone: node e2e/s29-templates-governance.mjs

import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

async function switchLogin(page, baseUrl, token) {
  await page.evaluate(
    ([tok]) => {
      sessionStorage.setItem("nsched.token", tok);
    },
    [token],
  );
  await page.goto(`${baseUrl}/#/shifts`);
  await page.reload();
  await page.locator(".app-header").waitFor();
}

export async function verifyS29TemplatesGovernance({
  page,
  baseUrl,
  wardId,
  token,
  nurseToken,
  nursingDeptToken,
}) {
  const checks = [];
  const check = (condition, description) => {
    if (!condition) throw new Error(description);
    checks.push(description);
  };

  // -- 1. Prepare a real hospital shift template via nursing_dept API & sync to ward --
  const deptHeaders = {
    Authorization: `Bearer ${nursingDeptToken}`,
    "Content-Type": "application/json",
  };
  const createTmplResp = await fetch(`${baseUrl}/api/v1/hospital-shift-templates`, {
    method: "POST",
    headers: { ...deptHeaders, "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({
      code: "T白",
      display_name: "全院标准白班",
      color: "#1677ff",
      state: "work",
      segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
      summer_segments: [{ start: "07:30", end: "15:30", day_offset: 0 }],
      winter_summer_schedule: {
        enabled: true,
        summer_start_mmdd: "05-01",
        summer_end_mmdd: "09-30",
      },
      paid_minutes: 480,
      tags: ["day"],
      is_night: false,
      night_allowance_eligible: false,
      overtime_eligible: true,
      perf_eligible: true,
      perf_group: "临床常规",
      sort_order: 5,
    }),
  });
  check(createTmplResp.status === 201, "nursing_dept creates a hospital shift template");
  const tmpl = await createTmplResp.json();

  const syncResp = await fetch(`${baseUrl}/api/v1/hospital-shift-templates/${tmpl.id}/sync`, {
    method: "POST",
    headers: { ...deptHeaders, "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({ ward_ids: [wardId] }),
  });
  check(syncResp.status === 200, "nursing_dept syncs template to ward via controlled sync");

  // -- 2. AC-06: ShiftTypes.tsx (head_nurse) --
  await page.goto(`${baseUrl}/#/shifts`);
  await page.reload();
  const tmplRow = page.locator(".ant-table-row", { hasText: "T白" });
  await tmplRow.waitFor();
  check((await tmplRow.innerText()).includes("护理部锁定"), "synced template shift shows 护理部锁定 badge");
  check((await tmplRow.innerText()).includes("夏（05-01~09-30）：07:30–15:30"), "synced template shift shows summer segments");
  check((await tmplRow.innerText()).includes("绩效：参与") && (await tmplRow.innerText()).includes("临床常规"), "synced template shift shows perf status and group");
  check(await page.getByRole("button", { name: "停用 T白", exact: true }).isDisabled(), "archive button is disabled for locked template shift");

  // Edit template shift -> verify locked fields disabled & PATCH payload has only 4 editable fields
  await page.getByRole("button", { name: "修改 T白", exact: true }).click();
  const shiftModal = page.locator(".shift-editor");
  await shiftModal.getByText("护理部锁定模板：仅可修改显示名称、颜色、备注与排序").waitFor();
  check(await shiftModal.getByRole("spinbutton", { name: "计入工时" }).isDisabled(), "locked paid_minutes is disabled in template edit modal");
  check(await shiftModal.getByRole("textbox", { name: "绩效分组" }).isDisabled(), "locked perf_group is disabled in template edit modal");
  await shiftModal.getByRole("textbox", { name: "班种名称" }).fill("全院标准白班（本科室）");
  await shiftModal.getByRole("textbox", { name: "备注" }).fill("本科室晨交班提前10分钟");
  let patchPayload = null;
  const patchPromise = page.waitForRequest(
    (req) => req.url().includes(`/api/v1/wards/${wardId}/shift-types/`) && req.method() === "PATCH",
  );
  const patchRespPromise = page.waitForResponse(
    (resp) => resp.url().includes(`/api/v1/wards/${wardId}/shift-types/`) && resp.request().method() === "PATCH",
  );
  await shiftModal.getByRole("button", { name: /^保\s*存$/ }).click();
  const patchReq = await patchPromise;
  patchPayload = JSON.parse(patchReq.postData() ?? "{}");
  check((await patchRespPromise).status() === 200, "saving allowed fields on template shift succeeds");
  await shiftModal.waitFor({ state: "hidden" });
  const allowedKeys = new Set(["expected_version", "display_name", "color", "note", "sort_order"]);
  const extraKeys = Object.keys(patchPayload).filter((k) => !allowedKeys.has(k));
  check(extraKeys.length === 0, `PATCH for template shift omits all locked fields (extra=${extraKeys.join(",")})`);

  // Add private shift with summer segments (independent labels) & leave shift with auto-locked perf_eligible=false
  await page.getByRole("button", { name: /新增班种/ }).click();
  await shiftModal.getByRole("textbox", { name: "班种代码" }).fill("夏白");
  await shiftModal.getByRole("textbox", { name: "班种名称" }).fill("病区夏令白班");
  await shiftModal.getByRole("switch", { name: "启用冬夏时段切换" }).click();
  const summerStart = shiftModal.getByRole("textbox", { name: "夏季时段1开始" });
  await summerStart.waitFor();
  await summerStart.click();
  await summerStart.fill("07:30");
  await summerStart.press("Enter");
  const summerEnd = shiftModal.getByRole("textbox", { name: "夏季时段1结束" });
  await summerEnd.click();
  await summerEnd.fill("12:00");
  await summerEnd.press("Enter");
  await shiftModal.getByRole("button", { name: "再加一个夏季时段" }).click();
  await shiftModal.getByRole("textbox", { name: "夏季时段2开始" }).waitFor();
  await shiftModal.getByRole("button", { name: /^保\s*存$/ }).click();
  await shiftModal.waitFor({ state: "hidden" });
  await page.locator(".ant-table-row", { hasText: "病区夏令白班" }).waitFor();
  check(true, "private shift with independent summer segment labels saved");

  await page.getByRole("button", { name: /新增班种/ }).click();
  await shiftModal.getByRole("textbox", { name: "班种代码" }).fill("年假");
  await shiftModal.getByRole("textbox", { name: "班种名称" }).fill("年休假");
  await shiftModal.getByText("假", { exact: true }).click();
  const perfSwitch = shiftModal.getByRole("switch", { name: "参与绩效" });
  check((await perfSwitch.isDisabled()) && !(await perfSwitch.isChecked()), "leave shift automatically locks perf_eligible to false");
  await shiftModal.getByText("休假/公休/外出培训不参与绩效").waitFor();
  await shiftModal.getByRole("button", { name: /^取\s*消$/ }).click();
  await shiftModal.waitFor({ state: "hidden" });

  // 390px overflow check on ShiftTypes
  await page.setViewportSize({ width: 390, height: 844 });
  const shiftOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(shiftOverflow <= 1, `ShiftTypes fits 390px viewport with 0 overflow (${shiftOverflow}px)`);
  await page.setViewportSize({ width: 1440, height: 900 });

  // -- 3. AC-07: Rules.tsx + RuleEditor.tsx (head_nurse) --
  await page.goto(`${baseUrl}/#/rules`);
  const softBar = page.getByRole("region", { name: "固定软目标优先顺序" });
  await softBar.waitFor();
  const softText = await softBar.innerText();
  check(
    softText.includes("大科内各病区负荷均衡") &&
      softText.includes("跨周期公平") &&
      softText.includes("个人意愿满足") &&
      softText.includes("院方固定顺序，不可调序"),
    "fixed 3-tier soft objective order banner is shown read-only",
  );
  check((await softBar.locator("button").count()) === 0, "soft objective banner has no reorder buttons");

  const chipCount = await page.locator(".rule-preset-chip").count();
  check(chipCount === 12, `all 12 nursing rule preset chips are rendered (${chipCount})`);

  // Chip #6: weekly-rest-days (no `shifts` key)
  await page.locator('[data-preset-id="weekly-rest-days"]').click();
  const presetModal = page.locator(".rule-preset-modal");
  await presetModal.waitFor();
  await presetModal.getByRole("button", { name: "带入规则编辑器" }).click();
  const ruleEditor = page.locator(".rule-editor");
  await ruleEditor.getByRole("textbox", { name: "规则名称" }).waitFor();
  await ruleEditor.getByRole("button", { name: "保存为新版本" }).click();
  await ruleEditor.waitFor({ state: "hidden" });

  // Chip #10: mentor-pairing (must carry meta.reason)
  await page.locator('[data-preset-id="mentor-pairing"]').click();
  await presetModal.waitFor();
  await presetModal.getByRole("button", { name: "带入规则编辑器" }).click();
  await ruleEditor.getByRole("textbox", { name: "规则名称" }).waitFor();
  check((await ruleEditor.getByRole("textbox", { name: "理由" }).inputValue()).trim().length > 0, "chip #10 pre-fills non-empty meta.reason");
  await ruleEditor.getByRole("button", { name: "保存为新版本" }).click();
  await ruleEditor.waitFor({ state: "hidden" });

  // 4-tuple transition builder: forbid + sequence
  const builder = page.locator(".shift-transition-builder");
  await builder.getByRole("button", { name: "生成规则" }).click();
  await ruleEditor.getByRole("textbox", { name: "规则名称" }).waitFor();
  await ruleEditor.getByRole("button", { name: "保存为新版本" }).click();
  await ruleEditor.waitFor({ state: "hidden" });

  await builder.locator(".transition-relation").click();
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "必须排" }).click();
  await builder.getByRole("button", { name: "生成规则" }).click();
  await ruleEditor.getByRole("textbox", { name: "规则名称" }).waitFor();
  await ruleEditor.getByRole("button", { name: "保存为新版本" }).click();
  await ruleEditor.waitFor({ state: "hidden" });

  // Verify saved rules via API
  const ruleSetResp = await fetch(`${baseUrl}/api/v1/wards/${wardId}/rule-set`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const ruleSet = await ruleSetResp.json();
  const restRule = ruleSet.rules.find((r) => r.rule.template === "T06" && r.rule.params.basis === "rest_days" && r.rule.params.window === "week");
  check(Boolean(restRule) && !("shifts" in restRule.rule.params), "chip #6 saved T06 rest_days rule without shifts key");
  const mentorRule = ruleSet.rules.find((r) => r.rule.template === "T08" && r.rule.params.mode === "mentor");
  check(Boolean(mentorRule) && Boolean(mentorRule.meta.reason), "chip #10 saved T08 mentor rule with meta.reason");
  check(
    ruleSet.rules.some((r) => r.rule.template === "T05" && r.rule.params.kind === "forbid" && r.rule.business_label.includes("次日禁止排")),
    "4-tuple transition builder saved T05.forbid rule",
  );
  check(
    ruleSet.rules.some((r) => r.rule.template === "T05" && r.rule.params.kind === "sequence" && r.rule.business_label.includes("次日必须排")),
    "4-tuple transition builder saved T05.sequence rule",
  );

  // -- 4. Governance panel editability for nursing_dept (canWrite=false, can_edit_ward_governance=true) --
  await switchLogin(page, baseUrl, nursingDeptToken);
  await page.goto(`${baseUrl}/#/rules`);
  // nursing_dept sees all wards in the tenant; select the target demo ward explicitly.
  const wardSelect = page.locator(".ward-select");
  if (!(await wardSelect.innerText()).includes("心内一病区")) {
    await wardSelect.click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "心内一病区" }).click();
  }
  const govPanel = page.locator(".governance-panel");
  await govPanel.waitFor();
  check((await govPanel.innerText()).includes("可编辑"), "nursing_dept sees editable governance panel despite canWrite=false");
  await govPanel.locator(".ant-collapse-header").click();
  const nightMaxInput = govPanel.getByRole("spinbutton", { name: "自然月夜班上限" });
  await nightMaxInput.waitFor();
  check(!(await nightMaxInput.isDisabled()), "nursing_dept can edit monthly_night_max");
  await nightMaxInput.fill("7");
  const delegateBox = govPanel.locator('[data-gov-key="night_interval_hours"]').getByRole("checkbox", { name: "允许病区微调" });
  await delegateBox.check();
  check(await delegateBox.isChecked(), "nursing_dept checks allow-ward-override for night_interval_hours");
  const govPutResp = page.waitForResponse(
    (resp) => resp.url().includes(`/api/v1/rule-governance/scopes/ward/${wardId}`) && resp.request().method() === "PUT",
  );
  await govPanel.getByRole("button", { name: "保存治理配置" }).click();
  check((await govPutResp).status() === 200, "nursing_dept saves governance config and delegates night_interval_hours");
  await page.getByText("治理开关配置已保存").waitFor();

  // Verify head_nurse now sees night_interval_hours editable while hard switch stays locked
  await switchLogin(page, baseUrl, token);
  await page.goto(`${baseUrl}/#/rules`);
  await govPanel.locator(".ant-collapse-header").click();
  const intervalInput = govPanel.getByRole("spinbutton", { name: "夜班最小间隔" });
  await intervalInput.waitFor();
  check(!(await intervalInput.isDisabled()), "head_nurse can edit delegated night_interval_hours");
  check(await govPanel.getByRole("switch", { name: "孕哺禁排硬开关" }).isDisabled(), "hard safety switch remains locked for head_nurse");

  // 390px overflow check on Rules (with governance panel expanded)
  await page.setViewportSize({ width: 390, height: 844 });
  const rulesOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(rulesOverflow <= 1, `Rules fits 390px viewport with 0 overflow (${rulesOverflow}px)`);
  await page.setViewportSize({ width: 1440, height: 900 });

  // -- 5. Nurse role redaction compatibility on ShiftTypes & Rules --
  await switchLogin(page, baseUrl, nurseToken);
  await page.goto(`${baseUrl}/#/shifts`);
  await page.locator(".ant-table-row").first().waitFor();
  check(!(await page.locator(".ant-table-thead").innerText()).includes("绩效与标记"), "nurse ShiftTypes hides redacted perf/allowance column");
  await page.goto(`${baseUrl}/#/rules`);
  await page.getByRole("region", { name: "固定软目标优先顺序" }).waitFor();
  await govPanel.locator(".ant-collapse-header").click();
  await govPanel.getByRole("switch", { name: "孕哺禁排硬开关" }).waitFor();
  check((await govPanel.innerText()).includes("只读"), "nurse Rules renders redacted governance view read-only without error");

  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runBrowserAcceptance(verifyS29TemplatesGovernance).catch((error) => {
    console.error(`S29 E2E FAILED: ${error.message}`);
    process.exitCode = 1;
  });
}
