// S21B: real navigation and API read-back; no solver or mocked application state.
// Run independently: node e2e/unsaved-navigation.mjs [case-name]
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

const CASES = ["menu", "hash", "history", "history-race", "history-branch", "history-latest", "period", "ward", "version", "mobile"];
const QUESTION = "放弃未保存的修改？";

export async function verifyUnsavedNavigation({ page, baseUrl, wardId, token, multiward }, onlyCase) {
  if (onlyCase && !CASES.includes(onlyCase)) throw new Error(`Unknown navigation case: ${onlyCase}`);
  const checks = [];
  const check = (condition, description) => {
    assert.ok(condition, description);
    checks.push(description);
  };
  const request = async (method, suffix, body, ward = wardId, bearer = token) => {
    const response = await fetch(`${baseUrl}/api/v1/wards/${ward}${suffix}`, {
      method,
      headers: {
        Authorization: `Bearer ${bearer}`,
        "Content-Type": "application/json",
        ...(method === "GET" ? {} : { "Idempotency-Key": crypto.randomUUID() }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    assert.ok(response.ok, `${method} ${suffix} returned ${response.status}`);
    return response.json();
  };
  let year = 2035;
  // A fresh synthetic 7-day period per case with one saved all-rest draft (no solver).
  const setup = async (label) => {
    const start = `${year}-02-05`;
    const period = await request("POST", "/periods", { start_date: start, end_date: `${year}-02-11`, holidays: [] });
    year += 1;
    const staff = (await request("GET", "/staff")).filter((member) => !member.archived);
    const cells = Object.fromEntries(staff.map((member) => [member.code, Array(7).fill("休")]));
    const saved = await request("POST", `/periods/${period.id}/rosters`, {
      expected_version: 0, cells, locks: [], note: `合成未保存导航验收：${label}`,
    });
    return { period, cells, saved, cellKey: `${staff[0].code}|${start}`, label: `${start} 至 ${period.end_date}` };
  };
  const unchanged = async (fixture, description, versions = 1) => {
    const list = await request("GET", `/periods/${fixture.period.id}/rosters`);
    const head = await request("GET", `/periods/${fixture.period.id}/rosters/${list.at(-1).version}`);
    assert.deepEqual(head.cells, fixture.cells, `${description}: unsaved edits never persist`);
    check(list.length === versions, `${description}: navigation creates no roster version`);
  };
  const choose = async (target, selectClass, optionText) => {
    const sel = target.locator(`${selectClass}:visible`);
    await sel.scrollIntoViewIfNeeded();
    if ((await sel.innerText()).trim() === optionText) return;
    await sel.click();
    await target.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: optionText }).click();
  };
  // Ward and period are chosen explicitly; nothing relies on default ordering.
  const wardName = async (bearer) => {
    const me = await (await fetch(`${baseUrl}/api/v1/me`, { headers: { Authorization: `Bearer ${bearer}` } })).json();
    return me.wards.find((ward) => ward.id === wardId)?.name;
  };
  const editedWard = await wardName(token);
  assert.ok(editedWard, "the head nurse can access the edited ward");
  const inWard = async (target, name) => {
    const shown = async () => (await target.locator(".ward-select").innerText()).trim();
    if ((await shown()) !== name) await choose(target, ".ward-select", name);
    await target.locator(".ward-select", { hasText: name }).waitFor();
    check((await shown()) === name, `the workbench is explicitly in ward ${name}`);
  };
  const open = async (target, fixture) => {
    await target.goto(`${baseUrl}/#/workbench`);
    await target.reload();
    await inWard(target, editedWard);
    await choose(target, ".period-select", fixture.label);
    await ready(target, fixture);
  };
  const cellOf = (target, fixture) => target.locator(`[data-cell="${fixture.cellKey}"]`);
  const ready = async (target, fixture) => {
    await cellOf(target, fixture).waitFor();
    await target.getByText(/^当前违规 \d+ 处$/).waitFor();
  };
  const edit = async (target, fixture) => {
    const cell = cellOf(target, fixture);
    await cell.click();
    await target.locator(".cell-editor .shift-option", { hasText: /^A / }).click();
    await cell.locator("xpath=self::*[contains(@class,'changed')]").waitFor();
    check((await cell.innerText()).trim() === "A", "a real cell edit is visibly unsaved");
  };
  const stillUnsaved = async (target, fixture, description) => {
    const cell = cellOf(target, fixture);
    check(
      (await cell.innerText()).trim() === "A" && (await cell.evaluate((element) => element.classList.contains("changed"))),
      `${description}: the unsaved cell is kept`,
    );
  };
  const onlySaved = async (target, fixture, description) => {
    await ready(target, fixture);
    check(
      (await cellOf(target, fixture).innerText()).trim() === "休" && (await target.locator(".grid-cell.changed").count()) === 0,
      `${description}: only the saved roster is shown afterwards`,
    );
  };
  // The confirmation must appear and carry the exact question; `answer` is "stay" or "leave".
  const answer = async (target, choice, description, buttons = { stay: /^留在当前页面$/, leave: /^放弃并离开$/ }) => {
    const dialog = target.locator(".ant-modal-confirm:visible");
    const title = dialog.locator(".ant-modal-confirm-title:visible");
    await title.waitFor({ timeout: 3000 });
    check((await title.innerText()) === QUESTION, `${description}: asks “${QUESTION}”`);
    await dialog.getByRole("button", { name: buttons[choice] }).click();
    await dialog.waitFor({ state: "hidden" });
  };
  const hashOf = (target) => new URL(target.url()).hash;
  const entry = (target) => target.evaluate(() => [window.history.length, window.history.state?.nschedIndex]);
  const menu = (target) => target.locator(".ant-menu:visible");
  const run = (name) => !onlyCase || onlyCase === name;

  if (run("menu")) {
    const fixture = await setup("menu");
    await open(page, fixture);
    await edit(page, fixture);
    await menu(page).getByText("规则", { exact: true }).click();
    await answer(page, "stay", "menu navigation");
    check(hashOf(page) === "#/workbench", "cancelling menu navigation keeps the original hash");
    await stillUnsaved(page, fixture, "cancelled menu navigation");
    await unchanged(fixture, "cancelled menu navigation");
    await menu(page).getByText("规则", { exact: true }).click();
    await answer(page, "leave", "repeated menu navigation");
    await page.waitForURL("**/#/rules");
    check(await page.getByRole("button", { name: /新增规则/ }).isVisible(), "confirmed menu navigation reaches the requested page");
    await menu(page).getByText("排班工作台", { exact: true }).click();
    await choose(page, ".period-select", fixture.label);
    await onlySaved(page, fixture, "confirmed menu navigation");
    await unchanged(fixture, "confirmed menu navigation");
  }

  if (run("hash")) {
    const fixture = await setup("hash");
    await open(page, fixture);
    await edit(page, fixture);
    await page.evaluate(() => { window.location.hash = "#/staff"; });
    await answer(page, "stay", "typed hash change");
    await page.waitForURL("**/#/workbench");
    await stillUnsaved(page, fixture, "cancelled hash change");
    await unchanged(fixture, "cancelled hash change");
    await page.evaluate(() => { window.location.hash = "#/staff"; });
    await answer(page, "leave", "repeated typed hash change");
    await page.waitForURL("**/#/staff");
    check(hashOf(page) === "#/staff", "a confirmed hash change opens the typed page");
    await unchanged(fixture, "confirmed hash change");
  }

  if (run("history")) {
    const fixture = await setup("history");
    await open(page, fixture);
    await menu(page).getByText("规则", { exact: true }).click();
    await page.waitForURL("**/#/rules");
    await menu(page).getByText("排班工作台", { exact: true }).click();
    await choose(page, ".period-select", fixture.label);
    await ready(page, fixture);
    await edit(page, fixture);
    const before = await entry(page);
    await page.goBack();
    await answer(page, "stay", "browser back");
    await page.waitForURL("**/#/workbench");
    check(JSON.stringify(await entry(page)) === JSON.stringify(before), "cancelled back returns to the same history entry");
    await stillUnsaved(page, fixture, "cancelled back");
    await page.goBack();
    await answer(page, "leave", "repeated browser back");
    await page.waitForURL("**/#/rules");
    await page.goForward();
    await page.waitForURL("**/#/workbench");
    await choose(page, ".period-select", fixture.label);
    await onlySaved(page, fixture, "confirmed back then forward");
    await edit(page, fixture);
    await page.goBack();
    await answer(page, "leave", "back before testing forward");
    await page.waitForURL("**/#/rules");
    await page.goForward();
    await page.waitForURL("**/#/workbench");
    await choose(page, ".period-select", fixture.label);
    await ready(page, fixture);
    await edit(page, fixture);
    await page.goBack();
    await answer(page, "stay", "browser back with a forward entry");
    const middle = await entry(page);
    await page.goBack();
    await answer(page, "leave", "back to the rules entry");
    await page.waitForURL("**/#/rules");
    await page.goForward();
    await page.waitForURL("**/#/workbench");
    check(JSON.stringify(await entry(page)) === JSON.stringify(middle), "forward reaches the kept workbench entry");
    await unchanged(fixture, "history navigation");
  }

  if (run("history-race")) {
    for (const width of [1440, 390]) {
      const fixture = await setup(`history-race-${width}`);
      await page.setViewportSize({ width, height: 900 });
      await open(page, fixture);
      for (const hash of ["#/rules", "#/staff", "#/workbench"]) {
        await page.evaluate((value) => { window.location.hash = value; }, hash);
        await page.waitForURL(`**/${hash}`);
        // Observe the public page render before the next actual history operation.
        await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      }
      await ready(page, fixture);
      await edit(page, fixture);
      const before = await entry(page);
      await page.goBack();
      await page.locator(".ant-modal-confirm-title:visible", { hasText: QUESTION }).waitFor();
      await page.goBack();
      await page.waitForURL("**/#/rules");
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      check(await page.locator(".ant-modal-confirm:visible").count() === 1,
        `${width}px rapid back navigation opens exactly one confirmation`);
      await answer(page, "stay", `${width}px rapid back navigation`);
      await page.waitForURL("**/#/workbench");
      check(JSON.stringify(await entry(page)) === JSON.stringify(before), `${width}px cancellation restores the original history entry`);
      await stillUnsaved(page, fixture, `${width}px rapid back cancellation`);
      await unchanged(fixture, `${width}px rapid back cancellation`);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  }

  if (run("history-branch")) {
    for (const width of [1440, 390]) {
      const fixture = await setup(`history-branch-${width}`);
      await page.setViewportSize({ width, height: 900 });
      await open(page, fixture);
      for (const hash of ["#/rules", "#/staff", "#/workbench"]) {
        await page.evaluate((value) => { window.location.hash = value; }, hash);
        await page.waitForURL(`**/${hash}`);
        await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      }
      await ready(page, fixture);
      await edit(page, fixture);
      await page.goBack();
      await page.locator(".ant-modal-confirm-title:visible", { hasText: QUESTION }).waitFor();
      await page.goBack();
      await page.waitForURL("**/#/rules");
      // A real hash navigation from the older entry truncates the workbench's forward branch.
      await page.evaluate(() => { window.location.hash = "#/requests"; });
      await page.waitForURL("**/#/requests");
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      check(await page.locator(".ant-modal-confirm:visible").count() === 1,
        `${width}px a new history branch keeps one pending confirmation`);
      await answer(page, "stay", `${width}px truncated history branch`);
      check(hashOf(page) === "#/workbench", `${width}px cancellation restores the visible workbench's address after truncation`);
      await stillUnsaved(page, fixture, `${width}px truncated branch cancellation`);
      await page.goBack();
      await answer(page, "stay", `${width}px navigation after branch restoration`);
      await page.waitForURL("**/#/workbench");
      await stillUnsaved(page, fixture, `${width}px repeated branch cancellation`);
      await unchanged(fixture, `${width}px truncated history branch`);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  }

  if (run("history-latest")) {
    for (const width of [1440, 390]) {
      const fixture = await setup(`history-latest-${width}`);
      await page.setViewportSize({ width, height: 900 });
      await open(page, fixture);
      for (const hash of ["#/rules", "#/staff", "#/workbench"]) {
        await page.evaluate((value) => { window.location.hash = value; }, hash);
        await page.waitForURL(`**/${hash}`);
        await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      }
      await ready(page, fixture);
      await edit(page, fixture);
      await page.goBack();
      await page.locator(".ant-modal-confirm-title:visible", { hasText: QUESTION }).waitFor();
      await page.goBack();
      await page.waitForURL("**/#/rules");
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      check(await page.locator(".ant-modal-confirm:visible").count() === 1,
        `${width}px confirming the last destination uses one dialog`);
      await answer(page, "leave", `${width}px last observed history destination`);
      await page.getByRole("button", { name: /新增规则/ }).waitFor();
      check(hashOf(page) === "#/rules", `${width}px the visible rules page matches the last history destination`);
      await page.evaluate(() => { window.location.hash = "#/workbench"; });
      await page.waitForURL("**/#/workbench");
      await choose(page, ".period-select", fixture.label);
      await onlySaved(page, fixture, `${width}px confirmed last destination`);
      await unchanged(fixture, `${width}px confirmed last destination`);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  }

  if (run("period")) {
    const fixture = await setup("period");
    const other = await setup("period-other");
    await open(page, fixture);
    await edit(page, fixture);
    await choose(page, ".period-select", other.label);
    await answer(page, "stay", "period switch");
    check((await page.locator(".period-select").innerText()).trim() === fixture.label, "cancelling a period switch keeps the current period");
    await stillUnsaved(page, fixture, "cancelled period switch");
    await page.getByRole("button", { name: /新建周期/ }).click();
    await answer(page, "stay", "new period while unsaved");
    check(!(await page.locator(".ant-modal:visible", { hasText: "新建排班周期" }).count()), "cancelling keeps the new-period form closed");
    await stillUnsaved(page, fixture, "cancelled new period");
    await choose(page, ".period-select", other.label);
    await answer(page, "leave", "repeated period switch");
    await ready(page, other);
    check((await page.locator(".period-select").innerText()).trim() === other.label, "a confirmed period switch opens the other period");
    await choose(page, ".period-select", fixture.label);
    await onlySaved(page, fixture, "confirmed period switch");
    await unchanged(fixture, "period switch");
  }

  if (run("ward")) {
    assert.ok(multiward?.token && multiward.wards?.length === 2, "the fixture provides a synthetic two-ward head nurse");
    const fixture = await setup("ward");
    const context = await page.context().browser().newContext({ viewport: { width: 1440, height: 900 } });
    const second = await context.newPage();
    const errors = [];
    second.on("pageerror", (error) => errors.push(error.message));
    second.on("console", (message) => message.type() === "error" && errors.push(message.text()));
    second.on("response", (response) => response.status() >= 400 && errors.push(`${response.status()} ${new URL(response.url()).pathname}`));
    try {
      await second.goto(baseUrl);
      await second.getByPlaceholder("nst_...").fill(multiward.token);
      await second.getByRole("button", { name: /^登\s*录$/ }).click();
      await second.getByText("排班工作台").first().waitFor();
      const me = await (await fetch(`${baseUrl}/api/v1/me`, { headers: { Authorization: `Bearer ${multiward.token}` } })).json();
      const names = new Map(me.wards.map((w) => [w.id, w.name]));
      const otherWard = multiward.wards.find((id) => id !== wardId);
      const selected = () => second.locator(".ward-select").innerText().then((text) => text.trim());
      if ((await selected()) !== names.get(wardId)) await choose(second, ".ward-select", names.get(wardId));
      await second.locator(".ward-select", { hasText: names.get(wardId) }).waitFor();
      check((await selected()) === names.get(wardId), "the two-ward head nurse works in the edited ward");
      await choose(second, ".period-select", fixture.label);
      await ready(second, fixture);
      await edit(second, fixture);
      await choose(second, ".ward-select", names.get(otherWard));
      await answer(second, "stay", "ward switch");
      check((await selected()) === names.get(wardId), "cancelling a ward switch keeps the current ward");
      await stillUnsaved(second, fixture, "cancelled ward switch");
      await choose(second, ".ward-select", names.get(otherWard));
      await answer(second, "leave", "repeated ward switch");
      await second.locator(".ward-select", { hasText: names.get(otherWard) }).waitFor();
      check((await selected()) === names.get(otherWard), "a confirmed ward switch opens the other ward");
      await choose(second, ".ward-select", names.get(wardId));
      await choose(second, ".period-select", fixture.label);
      await onlySaved(second, fixture, "confirmed ward switch");
      await unchanged(fixture, "ward switch");
      check(errors.length === 0, `the two-ward session has no browser or network errors${errors.length ? `: ${errors.join(" | ")}` : ""}`);
    } finally {
      await context.close();
    }
  }

  if (run("version")) {
    const fixture = await setup("version");
    const head = await request("POST", `/periods/${fixture.period.id}/rosters`, {
      expected_version: fixture.saved.version, cells: fixture.cells, locks: [], note: "合成未保存导航验收：第二版",
    });
    await open(page, fixture);
    await edit(page, fixture);
    const unload = await page.evaluate(() => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    });
    check(unload, "reload and close are still protected by beforeunload while unsaved");
    await choose(page, ".version-select", `第 ${fixture.saved.version} 版`);
    await answer(page, "stay", "version switch", { stay: /^留在当前版本$/, leave: /^放弃并切换$/ });
    check((await page.locator(".version-select").innerText()).trim().startsWith(`第 ${head.version} 版`), "the existing version-switch confirmation still keeps the current version");
    await stillUnsaved(page, fixture, "cancelled version switch");
    await unchanged(fixture, "version switch", 2);
  }

  if (run("mobile")) {
    const fixture = await setup("mobile");
    await page.setViewportSize({ width: 390, height: 844 });
    try {
      await open(page, fixture);
      await edit(page, fixture);
      await page.getByRole("button", { name: "打开导航" }).click();
      await page.locator(".ant-drawer:visible .ant-menu").getByText("规则", { exact: true }).click();
      await answer(page, "stay", "narrow-screen menu");
      check(hashOf(page) === "#/workbench", "at 390px cancelling keeps the workbench");
      await stillUnsaved(page, fixture, "narrow-screen cancel");
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      check(overflow <= 0, `the 390px workbench has no horizontal page overflow (${overflow}px)`);
      await unchanged(fixture, "narrow-screen menu");
    } finally {
      await page.setViewportSize({ width: 1440, height: 900 });
    }
  }
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyUnsavedNavigation(args, process.argv[2]));
}
