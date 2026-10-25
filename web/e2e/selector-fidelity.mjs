// S21A: real rule editor -> saved rule set, using synthetic API fixtures only.
// Run alone (no solver worker): node e2e/selector-fidelity.mjs [case-name]
import path from "node:path";
import { fileURLToPath } from "node:url";
import { mkdirSync } from "node:fs";
import { isDeepStrictEqual } from "node:util";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

// Wait until an element has no running animations and keeps the same position for
// consecutive frames, so a click lands where the element finally rests.
async function settle(locator, what) {
  const still = await locator.evaluate(async (element) => {
    await Promise.all(element.getAnimations({ subtree: true }).map((a) => a.finished.catch(() => undefined)));
    const frame = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    let last = JSON.stringify(element.getBoundingClientRect());
    for (let i = 0; i < 30; i += 1) {
      await frame();
      const now = JSON.stringify(element.getBoundingClientRect());
      if (now === last) return true;
      last = now;
    }
    return false;
  });
  if (!still) throw new Error(`${what} kept moving and never settled`);
}

async function pickOption(page, combo, text) {
  // Long rule pages put the editor near the viewport edge; scrolling while the dropdown
  // is still positioning itself can move the option away from a pending click.
  await combo.scrollIntoViewIfNeeded();
  await settle(combo, "selector field");
  await combo.click();
  const dropdown = page.locator(".ant-select-dropdown:visible");
  await dropdown.waitFor();
  const option = dropdown.locator(".ant-select-item-option", { hasText: text }).first();
  await option.scrollIntoViewIfNeeded();
  await settle(dropdown, "selector dropdown");
  await settle(option, `selector option “${text}”`);
  const wasSelected = await option.evaluate((element) => element.classList.contains("ant-select-item-option-selected"));
  await option.click();
  // The click must visibly toggle the option (select, or deselect one already chosen)
  // before the dropdown closes. Without this, a click that never took effect saves
  // silently and only fails the later read-back, hiding whether the test or the editor
  // lost the choice. No retry: the same single click, then wait for the shown state.
  const state = wasSelected ? ":not(.ant-select-item-option-selected)" : ".ant-select-item-option-selected";
  await page.locator(`.ant-select-dropdown:visible .ant-select-item-option${state}`, { hasText: text }).first()
    .waitFor({ timeout: 3000 })
    .catch(() => {
      throw new Error(`selector option “${text}” was clicked but is not shown as ${wasSelected ? "deselected" : "selected"}`);
    });
  await page.locator(".ant-modal-title:visible").click();
  await page.locator(".ant-select-dropdown:visible").waitFor({ state: "hidden" });
}

export async function verifySelectorFidelity({ page, baseUrl, wardId, token }, onlyCase) {
  const checks = [];
  const check = (condition, description) => {
    if (!condition) throw new Error(description);
    checks.push(description);
  };
  const endpoint = `${baseUrl}/api/v1/wards/${wardId}/rule-set`;
  const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const getRules = async () => {
    const response = await fetch(endpoint, { headers });
    if (response.status !== 200) throw new Error(`Rule-set read returned ${response.status}`);
    return response.json();
  };
  const writeRules = async (current, rules) => fetch(endpoint, {
    method: "PUT",
    headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({ expected_version: current.version, rules, note: "合成选择器保真验收" }),
  });
  const original = await getRules();
  const originalRules = original.rules.map(({ rule, meta }) => ({ rule, meta }));
  const id = `s21a-${crypto.randomUUID().slice(0, 8)}`;
  const label = "合成复合选择器验收";
  const editor = page.locator(".rule-editor");
  const originalViewport = page.viewportSize();
  const cases = [
    {
      name: "staff-labels",
      staff: { labels_any: ["N3"], pools_any: ["rotating"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "层级或技能", exact: true }), "N4"),
      expectedStaff: { labels_any: ["N3", "N4"], pools_any: ["rotating"] },
    },
    {
      name: "staff-ids",
      staff: { ids: ["S001"], exclude_ids: ["S003"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "指定人员", exact: true }), "（S002）"),
      expectedStaff: { ids: ["S001", "S002"], exclude_ids: ["S003"] },
    },
    {
      name: "shift-codes",
      staff: { pools_any: ["rotating"] },
      shifts: { codes: ["S21-main"], states: ["work"], sites: ["main"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "班种", exact: true }), "A 白班"),
      expectedShifts: { codes: ["S21-main", "A"], states: ["work"], sites: ["main"] },
    },
    {
      name: "shift-tags",
      staff: { pools_any: ["rotating"] },
      shifts: { tags_any: ["day"], states: ["work"], sites: ["main"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "班次属性", exact: true }), "夜班类"),
      expectedShifts: { tags_any: ["day", "night"], states: ["work"], sites: ["main"] },
    },
    {
      name: "staff-label-operator",
      staff: { labels_all: ["N3"], labels_any: ["N3", "N4"], pools_any: ["rotating"], exclude_ids: ["S030"] },
      edit: () => editor.getByRole("switch").click(),
      expectedStaff: { labels_any: ["N3"], pools_any: ["rotating"], exclude_ids: ["S030"] },
    },
    {
      name: "staff-mode-switch",
      staff: { labels_any: ["N3"], pools_any: ["rotating"], exclude_ids: ["S003"] },
      edit: async () => {
        await editor.getByText("指定人员", { exact: true }).click();
        await pickOption(page, editor.getByRole("combobox", { name: "指定人员", exact: true }), "（S001）");
      },
      expectedStaff: { ids: ["S001"], exclude_ids: ["S003"] },
    },
    {
      name: "compound-notice",
      screenshot: "desktop",
      staff: { ids: ["S001"], labels_any: ["N2", "N3"], labels_all: ["N2"], pools_any: ["rotating"], exclude_ids: ["S003"] },
      shifts: { codes: ["S21-main"], tags_any: ["day"], states: ["work"], sites: ["main"] },
      edit: async () => {
        const staffNotice = editor.getByRole("note", { name: "人员附加筛选条件" });
        const shiftNotice = editor.getByRole("note", { name: "班次附加筛选条件" });
        check(await staffNotice.count() === 1 && await staffNotice.isVisible(), "hidden staff conditions have a visible notice");
        const staffText = await staffNotice.innerText();
        for (const text of ["任一层级或技能：N2、N3", "同时具备层级或技能：N2", "人员池：轮转", "排除人员：", "S003"]) {
          check(staffText.includes(text), `staff notice explains ${text}`);
        }
        check(await shiftNotice.count() === 1 && await shiftNotice.isVisible(), "hidden shift conditions have a visible notice");
        const shiftText = await shiftNotice.innerText();
        check(shiftText.includes("班次属性：白班类") && shiftText.includes("班次状态：所有上班班次"), "shift notice uses nursing-language tags and states");
      },
    },
    {
      name: "staff-both-labels",
      staff: { labels_all: ["N3"], labels_any: ["N3", "N4"], pools_any: ["rotating"], exclude_ids: ["S030"] },
      edit: async () => {
        await pickOption(page, editor.getByRole("combobox", { name: "层级或技能", exact: true }), "N4");
        await pickOption(page, editor.getByRole("combobox", { name: "层级或技能", exact: true }), "N3");
      },
      expectedStaff: { labels_all: ["N4"], labels_any: ["N3", "N4"], pools_any: ["rotating"], exclude_ids: ["S030"] },
    },
    {
      name: "staff-ids-compound",
      staff: { ids: ["S001"], labels_any: ["N2", "N3"], labels_all: ["N2"], pools_any: ["rotating"], exclude_ids: ["S003"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "指定人员", exact: true }), "（S002）"),
      expectedStaff: { ids: ["S001", "S002"], labels_any: ["N2", "N3"], labels_all: ["N2"], pools_any: ["rotating"], exclude_ids: ["S003"] },
    },
    {
      name: "staff-exclude",
      staff: { labels_any: ["N3"], pools_any: ["rotating"], exclude_ids: ["S030"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "排除人员", exact: true }), "（S003）"),
      expectedStaff: { labels_any: ["N3"], pools_any: ["rotating"], exclude_ids: ["S030", "S003"] },
    },
    {
      name: "staff-all-mode",
      staff: { labels_any: ["N3"], pools_any: ["rotating"], exclude_ids: ["S003"] },
      edit: () => editor.getByText("所有人", { exact: true }).click(),
      expectedStaff: { exclude_ids: ["S003"] },
    },
    {
      name: "shift-mode-switch",
      staff: { pools_any: ["rotating"] },
      shifts: { codes: ["S21-main"], tags_any: ["day"], states: ["work"], sites: ["main"] },
      edit: async () => {
        await editor.getByText("按班次属性", { exact: true }).click();
        await pickOption(page, editor.getByRole("combobox", { name: "班次属性", exact: true }), "白班类");
      },
      expectedShifts: { tags_any: ["day"], sites: ["main"] },
    },
    {
      name: "shift-any-mode",
      template: "T06",
      extraParams: { basis: "minutes", window: "horizon" },
      staff: { pools_any: ["rotating"] },
      shifts: { codes: ["S21-main"], tags_any: ["day"], states: ["work"], sites: ["main"] },
      edit: () => editor.getByText("不限", { exact: true }).click(),
      expectedShifts: { sites: ["main"] },
    },
    {
      name: "shift-site-edit",
      staff: { pools_any: ["rotating"] },
      shifts: { codes: ["S21-main"], tags_any: ["day"], states: ["work"], sites: ["main"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "院区", exact: true }), "分院"),
      expectedShifts: { codes: ["S21-main"], tags_any: ["day"], states: ["work"], sites: ["main", "branch"] },
    },
    {
      name: "shift-states",
      staff: { pools_any: ["rotating"] },
      shifts: { states: ["work"], sites: ["main"] },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "上班或休息", exact: true }), "休息"),
      expectedShifts: { states: ["work", "rest"], sites: ["main"] },
    },
    {
      name: "unchanged",
      staff: { ids: ["S001"], labels_any: ["N2", "N3"], labels_all: ["N2"], pools_any: ["rotating"], exclude_ids: ["S003"] },
      shifts: { codes: ["S21-main"], tags_any: ["day"], states: ["work"], sites: ["main"] },
      extraParams: { dates: { monthly_nth_weekdays: [{ ordinal: 1, weekday: 0 }], weekdays: [0], holidays: false, range: { start: "2026-11-01", end: "2026-11-28" } } },
      edit: async () => {},
    },
    {
      name: "date-regression",
      staff: { pools_any: ["rotating"] },
      extraParams: { dates: { monthly_nth_weekdays: [{ ordinal: 1, weekday: 0 }], weekdays: [0], holidays: false, range: { start: "2026-11-01", end: "2026-11-28" } } },
      edit: () => pickOption(page, editor.getByRole("combobox", { name: "每月第 N 个星期几", exact: true }), "第二个周一"),
      expectedDates: { monthly_nth_weekdays: [{ ordinal: 1, weekday: 0 }, { ordinal: 2, weekday: 0 }], weekdays: [0], holidays: false, range: { start: "2026-11-01", end: "2026-11-28" } },
    },
    {
      name: "mobile",
      mobile: true,
      screenshot: "mobile",
      staff: { ids: ["S001"], labels_any: ["N2", "N3"], labels_all: ["N2"], pools_any: ["rotating"], exclude_ids: ["S003"] },
      shifts: { codes: ["S21-main"], tags_any: ["day"], states: ["work"], sites: ["main"] },
      edit: async () => {
        await pickOption(page, editor.getByRole("combobox", { name: "指定人员", exact: true }), "（S002）");
        check(await editor.getByRole("note", { name: "人员附加筛选条件" }).isVisible(), "390px staff notice is visible");
        check(await editor.getByRole("note", { name: "班次附加筛选条件" }).isVisible(), "390px shift notice is visible");
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
        check(overflow <= 1, `compound selector form fits 390px (${overflow}px overflow)`);
      },
      expectedStaff: { ids: ["S001", "S002"], labels_any: ["N2", "N3"], labels_all: ["N2"], pools_any: ["rotating"], exclude_ids: ["S003"] },
    },
  ];
  const selected = onlyCase ? cases.filter((test) => test.name === onlyCase) : cases;
  if (!selected.length) throw new Error(`Unknown selector case: ${onlyCase}`);
  const shiftEndpoint = `${baseUrl}/api/v1/wards/${wardId}/shift-types`;
  const createdShifts = [];
  try {
    // The demo template has no site-bound shifts. Make the site selectors valid
    // through the public API, rather than bypassing UNKNOWN_SITE validation.
    if (selected.some((test) => test.shifts?.sites)) {
      for (const site of ["main", "branch"]) {
        const created = await fetch(shiftEndpoint, {
          method: "POST",
          headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
          body: JSON.stringify({
            code: `S21-${site}`, display_name: `合成院区班-${site}`,
            state: "work", site, tags: ["day"], paid_minutes: 480,
            segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
          }),
        });
        if (created.status !== 201) throw new Error(`Site shift fixture rejected: ${created.status}`);
        createdShifts.push(await created.json());
        check(true, `synthetic ${site} shift prepared through the API`);
      }
    }
    for (const test of selected) {
      const params = { staff: test.staff, shifts: test.shifts ?? { codes: ["A"] }, min: 0, ...test.extraParams };
      const entry = {
        rule: { id, template: test.template ?? "T02", priority: "hard", business_label: label, params },
        meta: { source_level: "ward", reason: "合成编辑保真测试" },
      };
      const response = await writeRules(await getRules(), [...originalRules, entry]);
      if (response.status !== 201) throw new Error(`${test.name}: fixture rejected (${response.status}): ${await response.text()}`);
      check(true, `${test.name}: compound rule prepared through the API`);
      if (test.mobile) await page.setViewportSize({ width: 390, height: 844 });
      await page.goto(`${baseUrl}/#/rules`);
      await page.reload();
      await page.getByRole("button", { name: `修改 ${label}`, exact: true }).click();
      // Edits may start with non-waiting reads (count/isVisible); the editor must be open
      // with the rule's draft loaded (the name field renders with it). Waiting only, no retry.
      await editor.waitFor();
      await editor.getByRole("textbox", { name: "规则名称" }).waitFor();
      await test.edit();
      if (test.screenshot && process.env.NSCHED_S21A_EVIDENCE_DIR) {
        // Capture the settled form, not Ant Design's opening animation or the
        // live-validation placeholder. These waits do not alter the assertions.
        await editor.getByText("正在生成规则说明…", { exact: true }).waitFor({ state: "hidden" });
        await editor.evaluate(async (element) => {
          await Promise.all(element.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => undefined)));
        });
        mkdirSync(process.env.NSCHED_S21A_EVIDENCE_DIR, { recursive: true });
        await page.screenshot({ path: path.join(process.env.NSCHED_S21A_EVIDENCE_DIR, `selector-${test.screenshot}.png`) });
        if (test.mobile) {
          await editor.getByRole("note", { name: "人员附加筛选条件" }).scrollIntoViewIfNeeded();
          await page.screenshot({ path: path.join(process.env.NSCHED_S21A_EVIDENCE_DIR, "selector-mobile-conditions.png") });
        }
      }
      const saved = page.waitForResponse((r) => r.url() === endpoint && r.request().method() === "PUT");
      await editor.getByRole("button", { name: "保存为新版本", exact: true }).click();
      check((await saved).status() === 201, `${test.name}: editor saved a new version`);
      await editor.waitFor({ state: "hidden" });
      const read = (await getRules()).rules.find((r) => r.rule.id === id);
      const expected = { ...params, staff: test.expectedStaff ?? params.staff, shifts: test.expectedShifts ?? params.shifts };
      if (test.expectedDates) expected.dates = test.expectedDates;
      check(isDeepStrictEqual(read?.rule.params, expected),
        `${test.name}: selector fidelity expected ${JSON.stringify(expected)}, received ${JSON.stringify(read?.rule.params)}`);
    }
    if (!onlyCase) {
      const before = await getRules();
      const invalid = await fetch(`${endpoint}/validate`, {
        method: "POST", headers,
        body: JSON.stringify({ rules: [...originalRules, {
          rule: { id, template: "T02", business_label: label, params: { staff: { ids: [] }, shifts: { codes: ["A"] }, min: 0 } },
          meta: { source_level: "ward", reason: "合成空选择保护" },
        }] }),
      });
      check(invalid.status === 200, "empty selector uses the public validation endpoint");
      const validation = await invalid.json();
      check(validation.valid === false && validation.errors.some((error) => error.code === "SELECTOR_EMPTY"), "explicit empty staff list remains invalid");
      check((await getRules()).version === before.version, "rejected validation does not change the rule-set version");
    }
  } finally {
    if (originalViewport) await page.setViewportSize(originalViewport);
    const restored = await writeRules(await getRules(), originalRules);
    check(restored.status === 201, "selector fixtures restored through the API");
    for (const shift of createdShifts) {
      const archived = await fetch(`${shiftEndpoint}/${shift.id}/archive`, {
        method: "POST",
        headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({ expected_version: shift.version }),
      });
      check(archived.status === 200, `synthetic ${shift.site} shift archived through the API`);
    }
  }
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifySelectorFidelity(args, process.argv[2]));
}
