// S40: UI polish — header quick links, grouped period toolbar, status semantics, weekend columns,
// overlay layer. Real browser + public API on an isolated synthetic DB (same fixture as S25).
//
// Runs standalone (`node e2e/s40-ui-polish.mjs`) after `npm run build`.

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

export async function verifyUiPolish(args) {
  const { page, baseUrl, wardId, token } = args;
  const checks = [];
  const check = (value, text) => { assert.ok(value, text); checks.push(text); };
  const request = async (method, suffix, body) => {
    const response = await fetch(`${baseUrl}/api/v1/wards/${wardId}${suffix}`, {
      method, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    assert.ok(response.ok, `S40 fixture ${method} ${suffix}: ${response.status}`);
    return response.json();
  };

  // Synthetic period with a varied manual pattern (contains real server-side violations).
  const staff = (await request("GET", "/staff")).filter((s) => !s.archived);
  const shifts = (await request("GET", "/shift-types")).filter((s) => !s.archived);
  const rest = shifts.find((s) => s.code === "休" && s.state === "rest")?.code ?? shifts.find((s) => s.state === "rest").code;
  const period = await request("POST", "/periods", { start_date: "2045-03-06", end_date: "2045-03-12", holidays: [] });
  const pattern = ["A", "P", "N", "夜下", rest, rest];
  const known = new Set(shifts.map((s) => s.code));
  const cells = Object.fromEntries(staff.map((s, i) => [s.code, Array.from({ length: 7 }, (_, d) => {
    const code = pattern[(i + d + 2) % pattern.length];
    return known.has(code) ? code : rest;
  })]));
  await request("POST", `/periods/${period.id}/rosters`, { expected_version: 0, cells, locks: [] });

  await page.setViewportSize({ width: 1440, height: 900 });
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
  await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "2045-03-06 至 2045-03-12" }).click();
  await page.locator(".grid-scroll").waitFor();
  // A closing dropdown keeps its desktop position until its leave animation ends; measure only settled UI.
  const settleDropdowns = () => page.waitForFunction(() =>
    [...document.querySelectorAll(".ant-select-dropdown")].every((d) => getComputedStyle(d).display === "none" || !d.className.includes("-leave")),
  undefined, { timeout: 10000 });
  await settleDropdowns();
  await page.getByText(/^当前违规 \d+ 处$/).waitFor();

  // AC-01: header quick links form one labelled group; every original entry stays visible.
  const quick = page.getByRole("navigation", { name: "快捷入口" });
  check(await quick.isVisible(), "S40 AC-01: header shortcuts live in one labelled navigation group");
  for (const id of ["header-today-link", "header-oncall-link", "header-hours-payroll-link", "header-org-reports-link", "header-mobile-link"]) {
    check(await quick.locator(`[data-testid="${id}"]`).isVisible(), `S40 AC-01: ${id} remains visible inside the group`);
  }

  // AC-03: the period toolbar is split into labelled command groups, in workflow order.
  const groups = await page.locator(".period-toolbar [role=group]").evaluateAll((els) => els.map((e) => e.getAttribute("aria-label")));
  assert.deepEqual(groups, ["周期与版本", "排班生成", "审批与发布", "输出"], "S40 AC-03: toolbar command groups");
  checks.push("S40 AC-03: toolbar command groups follow workflow order");
  const membership = await page.evaluate(() => {
    const groupOf = (text) => {
      const button = [...document.querySelectorAll(".period-toolbar button")].find((b) => b.textContent.replace(/\s/g, "").includes(text));
      return button?.closest("[role=group]")?.getAttribute("aria-label") ?? null;
    };
    return {
      新建周期: groupOf("新建周期"), 重新生成: groupOf("重新生成"), 智能排班: groupOf("智能排班"), 跨周复制: groupOf("跨周复制"),
      审批记录: groupOf("审批记录"), 发布: groupOf("发布"), 导出: groupOf("导出Excel"), 打印: groupOf("打印"),
      period: document.querySelector(".period-select")?.closest("[role=group]")?.getAttribute("aria-label") ?? null,
    };
  });
  assert.deepEqual(membership, {
    新建周期: "周期与版本", 重新生成: "排班生成", 智能排班: "排班生成", 跨周复制: "排班生成",
    审批记录: "审批与发布", 发布: "审批与发布", 导出: "输出", 打印: "输出", period: "周期与版本",
  }, "S40 AC-03: each original command sits in its group");
  checks.push("S40 AC-03: each original command sits in its group and stays visible");
  for (const label of [/新建周期/, /重新生成/, /智能排班/, /跨周复制/, /审批记录/, /发\s*布/, /导出 Excel/, /打\s*印/]) {
    check(await page.locator(".period-toolbar").getByRole("button", { name: label }).isVisible(), `S40 AC-03: ${label.source} stays directly visible`);
  }
  const primaries = await page.locator(".period-toolbar .ant-btn-primary").evaluateAll((els) => els.map((e) => e.textContent.replace(/\s/g, "")));
  check(primaries.length === 1 && primaries[0] === "重新生成", "S40 AC-03: with an unpublishable draft, regenerate is the single primary command");
  const groupsIntact = await page.evaluate(() => [...document.querySelectorAll(".period-toolbar [role=group]")].every((g) => {
    const tops = [...g.querySelectorAll(".ant-btn, .ant-select")].map((e) => Math.round(e.getBoundingClientRect().top));
    return new Set(tops).size <= 1;
  }));
  check(groupsIntact, "S40 AC-03: at 1440px each command group stays on one line");
  check(await page.evaluate(() => [...document.querySelectorAll(".period-toolbar .ant-btn")].every((b) => b.getBoundingClientRect().height >= 40)),
    "S40 AC-03: toolbar buttons keep a 40px hit target");

  // AC-04: status semantics and weekend columns, without glass on the grid.
  const status = await page.evaluate(() => {
    const tag = [...document.querySelectorAll(".status-line .ant-tag")].find((t) => /^当前违规 \d+ 处$/.test(t.textContent.trim()));
    const css = getComputedStyle(tag);
    return { color: css.color, count: Number(tag.textContent.match(/\d+/)[0]), shadow: css.boxShadow };
  });
  check(status.count > 0 && status.color === "rgb(212, 56, 13)", "S40 AC-04: live violation count uses the danger token");
  check(status.shadow.includes("rgb(212, 56, 13)"), "S40 AC-04: violation count carries a danger accent bar");
  const who = staff[0].code;
  const tint = await page.evaluate((code) => {
    const bg = (iso) => {
      const cell = document.querySelector(`[data-cell="${code}|${iso}"]`);
      return { cls: cell.className, bg: getComputedStyle(cell).backgroundColor, blur: getComputedStyle(cell).backdropFilter };
    };
    return { sat: bg("2045-03-11"), sun: bg("2045-03-12"), mon: bg("2045-03-06"), scroll: getComputedStyle(document.querySelector(".grid-scroll")).backdropFilter };
  }, who);
  check(tint.sat.cls.includes("weekend") && tint.sun.cls.includes("weekend") && !tint.mon.cls.includes("weekend"), "S40 AC-04: weekend cells carry a weekend marker");
  check(tint.sat.bg !== tint.mon.bg && tint.mon.bg === "rgb(255, 255, 255)", "S40 AC-04: weekend columns are tinted, weekdays stay white");
  check(tint.sat.blur === "none" && tint.mon.blur === "none" && tint.scroll === "none", "S40 AC-04: no backdrop-filter on grid or cells");

  // AC-05: the shift picker is a solid overlay with a single drop shadow.
  await page.locator(`[data-cell="${who}|2045-03-06"]`).click();
  const editor = page.getByRole("dialog", { name: "选择班次" });
  await editor.waitFor();
  const pop = await editor.evaluate((e) => {
    const css = getComputedStyle(e);
    return { bg: css.backgroundColor, radius: parseFloat(css.borderRadius), shadow: css.boxShadow, blur: css.backdropFilter };
  });
  check(pop.bg === "rgb(255, 255, 255)" && pop.radius >= 16 && pop.blur === "none", "S40 AC-05: shift picker is a solid rounded overlay");
  check(pop.shadow !== "none" && !pop.shadow.includes("inset") && pop.shadow.split("rgba").length === 2, "S40 AC-05: overlay uses exactly one drop shadow");
  await page.keyboard.press("Escape");

  // 390px: no page overflow; groups may wrap but every command stays reachable.
  await page.setViewportSize({ width: 390, height: 844 });
  await settleDropdowns();
  const overflow = await page.evaluate(() => ({
    px: document.documentElement.scrollWidth - innerWidth,
    offenders: [...document.querySelectorAll("body *")]
      .filter((e) => e.getBoundingClientRect().right > innerWidth + 0.5 && !e.closest(".grid-scroll"))
      .slice(0, 6)
      .map((e) => `${e.tagName.toLowerCase()}.${String(e.className).trim().split(/\s+/).slice(0, 3).join(".")} right=${Math.round(e.getBoundingClientRect().right)}`),
  }));
  assert.equal(overflow.px, 0, `S40 AC-03: 390px workbench has no horizontal overflow; offenders: ${overflow.offenders.join(" | ")}`);
  checks.push("S40 AC-03: 390px workbench has no horizontal overflow");
  check(await page.evaluate(() => [...document.querySelectorAll(".period-toolbar .ant-btn, .header-quick .ant-btn")].every((b) => {
    const r = b.getBoundingClientRect();
    return r.left >= 0 && r.right <= innerWidth;
  })), "S40 AC-01/03: header shortcuts and toolbar commands stay inside 390px");
  // Right after a resize the mobile CSS applies before React swaps in the short labels.
  // Reproduce that state deterministically: desktop-length labels at 390px must not widen the page.
  const transient = await page.evaluate(() => {
    // Longer than any real label, so the nav's min-content clearly exceeds 390px.
    const labels = ["今日概览今日概览", "分级听班分级听班", "工时与夜班费补贴", "组织报表与接口", "移动门户移动门户"];
    const buttons = [...document.querySelectorAll(".header-quick .ant-btn")];
    const restore = buttons.map((b) => b.innerHTML);
    buttons.forEach((b, i) => {
      const text = document.createElement("span");
      text.textContent = labels[i] ?? "工时与夜班费";
      b.append(text);
    });
    const result = { px: document.documentElement.scrollWidth - innerWidth, navRight: Math.round(document.querySelector(".header-quick").getBoundingClientRect().right) };
    buttons.forEach((b, i) => { b.innerHTML = restore[i]; });
    return result;
  });
  assert.ok(transient.px === 0 && transient.navRight <= 390, `S40 AC-01: long shortcut labels at 390px push past the viewport (page +${transient.px}px, nav right=${transient.navRight})`);
  checks.push("S40 AC-01: header shortcuts cannot widen the 390px page during the label swap after a resize");
  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyUiPolish(args));
}
