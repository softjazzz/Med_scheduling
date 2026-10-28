// S21D: print status, ward-bound print links and Excel file names, read through a real
// browser. Data is prepared through the public API with hand-saved all-rest rosters (no
// solver). Run independently: node e2e/print-export.mjs
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

export async function verifyPrintExport({ page, baseUrl, wardId, token, grid, multiward }) {
  const checks = [];
  const check = (condition, description) => {
    assert.ok(condition, description);
    checks.push(description);
  };
  assert.ok(grid?.ward && grid.token, "the fixture provides the synthetic GRID ward");
  assert.ok(multiward?.token && multiward.wards?.includes(wardId) && multiward.wards.includes(grid.ward), "the fixture provides a two-ward head nurse");
  const call = async (ward, bearer, method, suffix, body) => {
    const response = await fetch(`${baseUrl}/api/v1/wards/${ward}${suffix}`, {
      method,
      headers: {
        Authorization: `Bearer ${bearer}`,
        "Content-Type": "application/json",
        ...(method === "GET" ? {} : { "Idempotency-Key": crypto.randomUUID() }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    assert.ok(response.ok, `${method} ${suffix} returned ${response.status}: ${await response.clone().text()}`);
    return response.json();
  };
  // An all-rest roster saved by hand in a fresh 7-day period of the given ward.
  const restRoster = async (ward, bearer, start, end) => {
    const shifts = await call(ward, bearer, "GET", "/shift-types");
    let rest = shifts.find((s) => s.state === "rest" && !s.archived);
    if (!rest) {
      rest = await call(ward, bearer, "POST", "/shift-types", {
        code: "S21休", display_name: "合成休息", state: "rest", tags: ["off"],
      });
    }
    let staff = (await call(ward, bearer, "GET", "/staff")).filter((s) => !s.archived);
    if (!staff.length) {
      await call(ward, bearer, "POST", "/staff", { code: "S21D01", employee_no: "S21D01", name: "合成打印护士01" });
      staff = (await call(ward, bearer, "GET", "/staff")).filter((s) => !s.archived);
    }
    const period = await call(ward, bearer, "POST", "/periods", { start_date: start, end_date: end, holidays: [] });
    const days = (Date.parse(end) - Date.parse(start)) / 86400000 + 1;
    const cells = Object.fromEntries(staff.map((s) => [s.code, Array(days).fill(rest.code)]));
    const saved = await call(ward, bearer, "POST", `/periods/${period.id}/rosters`, {
      expected_version: 0, cells, locks: [], note: "合成打印导出验收",
    });
    return { period, cells, saved, label: `${start} 至 ${end}` };
  };

  const published = await restRoster(grid.ward, grid.token, "2099-04-06", "2099-04-12");
  check(published.saved.publishable === true, "the GRID roster has no hard violations");
  await call(grid.ward, grid.token, "POST", `/periods/${published.period.id}/publish`, { expected_version: 1 });
  await call(grid.ward, grid.token, "POST", `/periods/${published.period.id}/rosters`, {
    expected_version: 1, cells: published.cells, locks: [], unlock_reason: "合成草案", note: "合成草案",
  });
  const demo = await restRoster(wardId, token, "2099-05-04", "2099-05-10");

  const context = await page.context().browser().newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
  const tab = await context.newPage();
  const errors = [];
  tab.on("pageerror", (error) => errors.push(error.message));
  tab.on("console", (message) => message.type() === "error" && errors.push(message.text()));
  tab.on("response", (response) => response.status() >= 400 && errors.push(`${response.status()} ${new URL(response.url()).pathname}`));
  try {
    await tab.goto(baseUrl);
    await tab.getByPlaceholder("nst_...").fill(multiward.token);
    await tab.getByRole("button", { name: /^登\s*录$/ }).click();
    await tab.getByText("排班工作台").first().waitFor();
    const me = await (await fetch(`${baseUrl}/api/v1/me`, { headers: { Authorization: `Bearer ${multiward.token}` } })).json();
    const names = new Map(me.wards.map((w) => [w.id, w.name]));
    const sessionWard = (await tab.locator(".ward-select").innerText()).trim();
    const heading = tab.locator(".print-view h2");
    const openPrint = async (hash) => {
      await tab.goto(`${baseUrl}/${hash}`);
      await tab.reload();
      await heading.waitFor({ timeout: 10000 });
    };

    // AC-D1: a published version without violations prints without the draft mark.
    await openPrint(`#/print/${grid.ward}/${published.period.id}/1`);
    const publishedText = await heading.innerText();
    check(publishedText.includes(names.get(grid.ward)) && publishedText.includes(published.period.start_date), "the ward-bound print link shows the GRID ward and period from the server");
    check(publishedText.includes("已发布") && !publishedText.includes("草案"), "a published clean version prints as published");
    check((await tab.locator(".print-view .watermark").count()) === 0, "a published clean version prints without the draft watermark");
    check((await tab.title()).includes("已发布"), "the print window title says published");

    // AC-D1: any other version stays a draft and says why.
    await openPrint(`#/print/${grid.ward}/${published.period.id}/2`);
    const draftText = await heading.innerText();
    check(draftText.includes("草案") && draftText.includes("未发布"), "an unpublished version prints as a draft with its reason");
    check((await tab.locator(".print-view .watermark").count()) === 1, "an unpublished version keeps the draft watermark");
    await openPrint(`#/print/${wardId}/${demo.period.id}/1`);
    const violationText = await heading.innerText();
    check(violationText.includes("草案") && violationText.includes("违规"), "a version with violations prints as a draft and names the violations");

    // AC-D2: a link to the ward that is not the new tab's default still finds its data.
    const otherWard = [...names.entries()].find(([, name]) => name !== sessionWard)?.[0];
    const otherPeriod = otherWard === grid.ward ? published.period : demo.period;
    await openPrint(`#/print/${otherWard}/${otherPeriod.id}/1`);
    const otherText = await heading.innerText();
    check(otherText.includes(names.get(otherWard)) && otherText.includes(otherPeriod.start_date), `a new tab defaulting to ${sessionWard} prints ${names.get(otherWard)} from its own link`);
    check((await tab.locator(".print-table tbody tr").count()) > 0, "the second-ward print shows its roster rows");

    // AC-D3: the workbench download name follows the same rule.
    await tab.goto(`${baseUrl}/#/workbench`);
    await tab.reload();
    const choose = async (selectClass, text) => {
      await tab.locator(`${selectClass}:visible`).click();
      await tab.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: text }).click();
    };
    if ((await tab.locator(".ward-select").innerText()).trim() !== names.get(grid.ward)) await choose(".ward-select", names.get(grid.ward));
    await choose(".period-select", published.label);
    await tab.getByText(/^当前违规 \d+ 处$/).waitFor();
    const download = async () => {
      const pending = tab.waitForEvent("download");
      await tab.getByRole("button", { name: /导出\s*Excel/ }).click();
      return (await pending).suggestedFilename();
    };
    const draftName = await download();
    check(draftName.includes("草案") && draftName.includes("第2版"), `the current unpublished version downloads as a draft (${draftName})`);
    const versionUrl = `**/api/v1/wards/${grid.ward}/periods/${published.period.id}/rosters/1`;
    let reached;
    let release;
    let finished;
    const responseReached = new Promise((resolve) => { reached = resolve; });
    const responseRelease = new Promise((resolve) => { release = resolve; });
    const responseFinished = new Promise((resolve) => { finished = resolve; });
    const holdVersion = async (route) => {
      try {
        const response = await route.fetch();
        reached();
        await responseRelease;
        await route.fulfill({ response });
      } finally {
        finished();
      }
    };
    await tab.route(versionUrl, holdVersion);
    try {
      await choose(".version-select", "第 1 版");
      await responseReached;
      const exportButton = tab.getByRole("button", { name: /导出\s*Excel/ });
      check(await exportButton.count() === 0 || !(await exportButton.isEnabled()),
        "a pending version response cannot export the previously loaded roster");
    } finally {
      release();
      await responseFinished;
      await tab.unroute(versionUrl, holdVersion);
    }
    await tab.getByText(/^当前违规 \d+ 处$/).waitFor();
    const publishedName = await download();
    check(!publishedName.includes("草案") && publishedName.includes("第1版"), `the published clean version downloads without the draft mark (${publishedName})`);
    check(errors.length === 0, `the print/export session has no browser or network errors${errors.length ? `: ${errors.join(" | ")}` : ""}`);
  } finally {
    await context.close();
  }

  // AC-D2: the old two-part link keeps working for the single-ward head nurse.
  await page.goto(`${baseUrl}/#/print/${demo.period.id}/1`);
  await page.reload();
  const legacy = page.locator(".print-view h2");
  await legacy.waitFor({ timeout: 10000 });
  check((await legacy.innerText()).includes(demo.period.start_date), "the old two-part print link still opens the session ward's roster");
  await page.goto(`${baseUrl}/#/workbench`);
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyPrintExport(args));
}
