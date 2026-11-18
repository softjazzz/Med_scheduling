// S25: selected UI4 design, real browser + public API on an isolated synthetic DB.
import assert from "node:assert/strict";
import path from "node:path";
import { mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

export async function verifyAuroraWorkbench(args, onlyCase = "all") {
  const { page, baseUrl, wardId, token } = args;
  const checks = [];
  const check = (value, text) => { assert.ok(value, text); checks.push(text); };
  assert.ok(["shell", "workspace", "all"].includes(onlyCase), "known S25 case");
  await page.setViewportSize({ width: 1440, height: 1024 });
  if (onlyCase !== "workspace") {
  await page.goto(`${baseUrl}/#/workbench`);
  await page.locator(".ward-select").first().waitFor();
  check(await page.getByRole("heading", { name: "排班工作台", exact: true }).isVisible(), "S25 AC-01: current page has a visible workbench heading");
  const shell = await page.evaluate(() => {
    const sidebar = document.querySelector(".app-sider");
    const css = getComputedStyle(sidebar);
    return {
      background: getComputedStyle(document.querySelector(".app")).backgroundImage,
      blur: css.backdropFilter,
      radius: parseFloat(css.borderRadius),
      width: sidebar.getBoundingClientRect().width,
      selected: getComputedStyle(sidebar.querySelector(".ant-menu-item-selected")).color,
      fonts: getComputedStyle(document.body).fontFamily,
    };
  });
  check(shell.background.includes("radial-gradient"), "S25 AC-01: blue/cyan aurora surrounds the workspace");
  check(shell.blur.includes("blur(") && shell.radius >= 24, "S25 AC-01: sidebar has rounded glass depth");
  check(shell.width >= 190 && shell.width <= 220, "S25 AC-01: desktop sidebar matches the selected composition");
  check(shell.selected === "rgb(47, 107, 255)", "S25 AC-01: raised navigation uses the UI4 blue");
  check(shell.fonts.includes("Inter") && shell.fonts.includes("Noto Sans SC"), "S25 AC-01: UI4 typography is available locally");
  check((await page.locator(".app-sider .ant-menu-item").count()) === 8, "S25 AC-01: all eight existing destinations remain");
  check(await page.getByRole("button", { name: "退出登录" }).isVisible(), "S25 AC-01: identity and sign-out stay reachable");
  }
  if (onlyCase !== "shell") {
    await page.setViewportSize({ width: 1487, height: 1058 });
    const request = async (method, suffix, body) => {
      const response = await fetch(`${baseUrl}/api/v1/wards/${wardId}${suffix}`, {
        method, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      assert.ok(response.ok, `S25 fixture ${method} ${suffix}: ${response.status}`);
      return response.json();
    };
    const staff = (await request("GET", "/staff")).filter((s) => !s.archived);
    const shifts = (await request("GET", "/shift-types")).filter((s) => !s.archived);
    const rest = shifts.find((s) => s.code === "休" && s.state === "rest")?.code ?? shifts.find((s) => s.state === "rest").code;
    const period = await request("POST", "/periods", { start_date: "2044-11-14", end_date: "2044-11-20", holidays: [] });
    // A varied illustrative pattern, not a solver result or a claim of compliance.
    const pattern = ["A", "P", "N", "夜下", rest, rest];
    const known = new Set(shifts.map((s) => s.code));
    const cells = Object.fromEntries(staff.map((s, i) => [s.code, Array.from({ length: 7 }, (_, d) => {
      const code = pattern[(i + d + 4) % pattern.length];
      return known.has(code) ? code : rest;
    })]));
    await request("POST", `/periods/${period.id}/rosters`, { expected_version: 0, cells, locks: [] });
    await page.goto(`${baseUrl}/#/workbench`);
    await page.reload();
    const me = await (await fetch(`${baseUrl}/api/v1/me`, { headers: { Authorization: `Bearer ${token}` } })).json();
    const wardName = me.wards.find((w) => w.id === wardId).name;
    await page.locator(".ward-select").first().waitFor();
    if (!(await page.locator(".ward-select").first().innerText()).includes(wardName)) {
      await page.locator(".ward-select").first().click();
      await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: wardName }).click();
    }
    await page.locator(".period-select").click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "2044-11-14 至 2044-11-20" }).click();
    await page.locator(".grid-scroll").waitFor();
    const textSizes = (selectors) => page.evaluate((items) => items.map((item) =>
      getComputedStyle(document.querySelector(item)).fontSize), selectors);
    const mainText = [".grid-name .name", ".shift-pill", ".grid-day"];
    assert.deepEqual(await textSizes([".app-title", ".app-brand strong", ".app-sider .ant-menu-item",
      ".period-toolbar .ant-btn", ".insights .ant-tabs-tab", ".app-subtitle", ".version-stamp", ".legend"]),
    ["26px", "18px", "14px", "14px", "14px", "13px", "13px", "13px"], "S25 AC-10: desktop dashboard text");
    check((await page.locator(".app-sider .ant-menu-item").first().boundingBox()).height >= 47 &&
      (await page.locator(".period-toolbar .ant-btn").first().boundingBox()).height >= 40,
    "S25 AC-10: navigation and main controls retain their hit targets");
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
    assert.deepEqual(await textSizes([...mainText, ".grid-corner", ".grid-total-head",
      ".grid-name .meta", ".staff-emblem", ".grid-count", ".grid-total"]),
    ["13px", "13px", "13px", "13px", "13px", "12px", "12px", "12px", "12px"],
    "S25 AC-09: desktop roster typography");
    const composition = await page.evaluate(() => {
      const box = (selector) => document.querySelector(selector).getBoundingClientRect();
      return {
        statusAboveTools: box(".status-line").bottom <= box(".period-toolbar").top,
        legendAboveGrid: box(".legend").bottom <= box(".grid-scroll").top,
        panelContainsPeriod: document.querySelector(".roster-surface").contains(document.querySelector(".period-select")),
        chipInset: box(".grid-cell").width - box(".shift-pill").width,
        rowHeight: box(".grid-row").height,
      };
    });
    check(composition.statusAboveTools, "S25 AC-08: version status precedes the main controls");
    check(composition.legendAboveGrid && composition.panelContainsPeriod, "S25 AC-08: period and shift key precede the grid inside the roster panel");
    check(composition.rowHeight >= 40 && composition.chipInset >= 18, "S25 AC-08: roster uses readable rows with inset shift labels");
    check(await page.getByRole("region", { name: "班表编辑区" }).isVisible(), "S25 AC-02: editing tools and table share a readable roster surface");
    const surface = await page.getByRole("region", { name: "班表编辑区" }).evaluate((e) => ({
      radius: parseFloat(getComputedStyle(e).borderRadius),
      pillCount: e.querySelectorAll(".shift-pill").length,
      cells: e.querySelectorAll("[data-cell]").length,
      gridBlur: getComputedStyle(e.querySelector(".grid-scroll")).backdropFilter,
      shortPeriodFills: Math.abs(e.querySelector(".grid-scroll").clientWidth - e.querySelector(".grid-header").getBoundingClientRect().width) <= 2,
    }));
    check(surface.radius >= 24 && surface.pillCount === surface.cells && surface.cells > 0, "S25 AC-02: every rendered shift is a compact color label within the rounded panel");
    check(surface.gridBlur === "none", "S25 AC-05: grid cells do not repeat expensive glass effects");
    check(surface.shortPeriodFills, "S25 AC-02: a short period fills the available roster width without a blank half-panel");
    check(await page.locator(".shift-pill").first().evaluate((e) => getComputedStyle(e).color === "rgb(14, 22, 48)"), "S25 AC-02: shift labels use readable UI4 ink on soft colored fills");
    const actions = [
      ["撤销", /撤销/], ["重做", /重做/], ["保存", /保\s*存/], ["发布", /发\s*布/],
      ["放弃修改", /放弃修改/], ["导出 Excel", /导出 Excel/], ["打印", /打\s*印/],
    ];
    for (const [name, label] of actions) {
      check(await page.getByRole("button", { name: label }).isVisible(), `S25 AC-02: ${name} remains reachable`);
    }
    check(await page.getByText("锁定", { exact: true }).isVisible(), "S25 AC-02: original editing modes remain available");
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
    await page.evaluate(() => document.fonts.ready);
    const who = staff[0].code;
    const work = shifts.find((s) => s.state === "work").code;
    const cell = page.locator(`[data-cell="${who}|2044-11-14"]`);
    await cell.click();
    const editor = page.getByRole("dialog", { name: "选择班次" });
    await editor.waitFor();
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith(`/periods/${period.id}/rosters/validate`) && r.ok()),
      editor.locator(".shift-option").filter({ hasText: new RegExp(`^${work} `) }).click(),
    ]);
    const validation = await response.json();
    await page.getByText(`当前违规 ${validation.hard_violations} 处`, { exact: true }).waitFor();
    check((await cell.innerText()).trim() === work, "S25 AC-04: selecting a real shift edits the cell");
    check((await page.getByText(`当前违规 ${validation.hard_violations} 处`, { exact: true }).count()) === 1, "S25 AC-04: live status shows the server's actual violations");
    await page.getByRole("button", { name: "撤销", exact: true }).click();
    check((await cell.innerText()).trim() === rest, "S25 AC-04: undo restores the previous shift");
    await page.getByRole("button", { name: "重做", exact: true }).click();
    check((await cell.innerText()).trim() === work, "S25 AC-04: redo restores the edit");
    await page.getByRole("button", { name: /保\s*存/ }).click();
    await page.getByText(/第 2 版（当前）/).waitFor();
    const saved = await request("GET", `/periods/${period.id}/rosters/2`);
    check(saved.cells[who][0] === work, "S25 AC-04: save persists the real draft through the public API");
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
    const output = process.env.NSCHED_UI_EVIDENCE ?? path.join(path.dirname(fileURLToPath(import.meta.url)), "out");
    mkdirSync(output, { recursive: true });
    await page.waitForFunction(() => !document.querySelector(".ant-message-notice"));
    await page.screenshot({ path: path.join(output, "s25-desktop.png"), fullPage: true });
    await page.screenshot({ path: path.join(output, "s25-desktop-viewport.png") });

    await page.setViewportSize({ width: 390, height: 844 });
    assert.deepEqual(await textSizes([".app-title", ".app-subtitle"]), ["20px", "12px"], "S25 AC-10: mobile heading");
    assert.deepEqual(await textSizes(mainText), ["12px", "12px", "12px"], "S25 AC-09: mobile roster typography");
    await page.getByRole("button", { name: "打开导航" }).waitFor();
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "S25 AC-03: 390px page does not overflow horizontally");
    for (const label of ["打开导航", "退出登录"]) {
      const rect = await page.getByRole("button", { name: label }).boundingBox();
      check(rect && rect.x >= 0 && rect.x + rect.width <= 390, `S25 AC-03: ${label} stays within the mobile viewport`);
    }
    await cell.click();
    await editor.waitFor();
    const box = await editor.boundingBox();
    check(box && box.x >= 0 && box.x + box.width <= 390, "S25 AC-03: cell editor remains visible at 390px");
    await Promise.all([
      page.waitForResponse((r) => r.url().endsWith(`/periods/${period.id}/rosters/validate`) && r.ok()),
      editor.locator(".shift-option").filter({ hasText: new RegExp(`^${rest} `) }).click(),
    ]);
    await page.getByRole("button", { name: "打开导航" }).click();
    await page.getByRole("menuitem", { name: /人员/ }).click();
    await page.getByRole("button", { name: "留在当前页面" }).waitFor();
    await page.getByRole("button", { name: "留在当前页面" }).click();
    check(await page.getByRole("region", { name: "班表编辑区" }).isVisible(), "S25 AC-04: cancelling navigation retains the edited workbench");
    check((await cell.innerText()).trim() === rest, "S25 AC-04: cancelling navigation retains the unsaved cell");
    check((await request("GET", `/periods/${period.id}/rosters`)).length === 2, "S25 AC-04: navigation did not secretly save another version");
    await page.getByRole("button", { name: "放弃修改", exact: true }).click();
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
    await page.waitForFunction(() => !document.querySelector(".ant-message-notice"));
    await page.screenshot({ path: path.join(output, "s25-mobile.png"), fullPage: true });
    await page.setViewportSize({ width: 1440, height: 900 });
  }
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyAuroraWorkbench(args, process.argv[2]));
}
