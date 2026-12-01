// S40 stage 3 (AC-06): management pages and dashboards share one surface system.
// Real browser + public API on an isolated synthetic DB. Standalone: `node e2e/s40-pages.mjs`.

import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

const ROUTES = [
  ["staff", "人员"], ["shifts", "班种"], ["rules", "规则"], ["requests", "请假与意愿"],
  ["statistics", "统计与台账"], ["history", "历史与规律"], ["oncall", "分级听班"],
  ["hours-payroll", "工时与夜班费"], ["org-reports", "组织报表与接口"], ["today", "今日概览"],
];

export async function verifyPages(args) {
  const { page, baseUrl } = args;
  const checks = [];
  const check = (value, text) => { assert.ok(value, text); checks.push(text); };
  const output = process.env.NSCHED_UI_EVIDENCE ?? path.join(path.dirname(fileURLToPath(import.meta.url)), "out");
  mkdirSync(output, { recursive: true });

  const open = async (route) => {
    await page.evaluate((r) => { window.location.hash = `#/${r}`; }, route);
    await page.locator(".page").first().waitFor();
    await page.waitForLoadState("networkidle", { timeout: 10000 }).catch(() => undefined);
    await page.waitForFunction(() => !document.querySelector(".page .ant-spin-spinning"), undefined, { timeout: 10000 });
    await page.evaluate(() => Promise.all(document.getAnimations().map((a) => a.finished.catch(() => undefined))));
  };

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${baseUrl}/#/workbench`);
  await page.locator(".ward-select").first().waitFor();

  // A page-level empty state (no period yet) sits on a panel, not loose on the aurora background.
  await page.evaluate(() => { window.location.hash = "#/requests"; });
  await page.getByText("请先在排班工作台新建排班周期").waitFor();
  const empty = await page.evaluate(() => {
    const e = document.querySelector(".app-content > .ant-empty");
    if (!e) return null;
    const css = getComputedStyle(e);
    return { radius: parseFloat(css.borderTopLeftRadius), bg: css.backgroundColor, pad: parseFloat(css.paddingTop) };
  });
  check(empty && empty.radius >= 16 && empty.bg !== "rgba(0, 0, 0, 0)" && empty.pad >= 32,
    `S40 AC-06: page-level empty state sits on a rounded panel (${JSON.stringify(empty)})`);

  // Synthetic period so period-scoped pages render their full content.
  const { wardId, token } = args;
  const response = await fetch(`${baseUrl}/api/v1/wards/${wardId}/periods`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({ start_date: "2045-05-08", end_date: "2045-05-14", holidays: [] }),
  });
  assert.ok(response.ok, `S40 fixture POST /periods: ${response.status}`);
  await page.reload();
  await page.locator(".ward-select").first().waitFor();

  for (const [route, title] of ROUTES) {
    await open(route);
    await page.screenshot({ path: path.join(output, `s40-page-${route}.png`) });
    check(await page.getByRole("heading", { name: title, exact: true }).isVisible(), `S40 AC-06 ${route}: shell heading names the page`);
    const s = await page.evaluate(() => {
      const visible = (e) => e.getBoundingClientRect().height > 0;
      const css = (e) => getComputedStyle(e);
      const surface = (e) => ({ bg: css(e).backgroundColor, radius: parseFloat(css(e).borderTopLeftRadius), border: css(e).borderTopColor, shadow: css(e).boxShadow });
      const root = document.querySelector(".page");
      return {
        overflow: document.documentElement.scrollWidth - innerWidth,
        toolbars: [...root.querySelectorAll(":scope > .toolbar")].filter(visible).map(surface),
        // Cards nested in another card are inset and intentionally carry no second shadow.
        cards: [...root.querySelectorAll(".ant-card")].filter((e) => visible(e) && !e.parentElement.closest(".ant-card")).map(surface),
        nestedShadows: [...root.querySelectorAll(".ant-card .ant-card")].filter(visible).map((e) => css(e).boxShadow),
        loose: [...root.querySelectorAll(":scope > .ant-table-wrapper, :scope > .ant-tabs")].filter(visible).map(surface),
        heads: [...root.querySelectorAll(".ant-table-thead > tr > th")].filter(visible).slice(0, 3).map((e) => css(e).backgroundColor),
        gaps: [...root.querySelectorAll(".mb")].filter(visible).map((e) => css(e).marginBottom),
      };
    });
    check(s.overflow === 0, `S40 AC-06 ${route}: no horizontal overflow at 1440px`);
    check(s.toolbars.every((t) => t.radius === 16 && t.bg !== "rgba(0, 0, 0, 0)" && t.border !== "rgba(0, 0, 0, 0)"),
      `S40 AC-06 ${route}: filter bar is a rounded L2 panel (${JSON.stringify(s.toolbars)})`);
    check(s.cards.every((c) => c.radius === 16 && c.bg === "rgb(255, 255, 255)" && c.border === "rgb(227, 233, 245)" && c.shadow !== "none"),
      `S40 AC-06 ${route}: cards are white, 16px, line border and one shadow step (${JSON.stringify(s.cards.slice(0, 2))})`);
    check(s.nestedShadows.every((sh) => sh === "none"), `S40 AC-06 ${route}: nested cards do not stack a second shadow`);
    check(s.loose.every((t) => t.radius === 16 && t.bg === "rgb(255, 255, 255)"),
      `S40 AC-06 ${route}: tables/tabs placed directly on the page sit in a white 16px container (${JSON.stringify(s.loose)})`);
    check(s.heads.every((h) => h === "rgb(247, 250, 255)"), `S40 AC-06 ${route}: table headers use the inset surface`);
    check(s.gaps.every((g) => g === "16px"), `S40 AC-06 ${route}: section spacing is 16px (${s.gaps.join(",")})`);
  }

  // Dashboard metric cards (today overview; DeptDashboard shares .s34-dashboard).
  await open("today");
  const metrics = await page.evaluate(() => {
    const row = document.querySelector('[data-testid="today-summary-cards"]');
    if (!row) return null;
    const cards = [...row.querySelectorAll(".ant-card")];
    return {
      titles: [...row.querySelectorAll(".ant-statistic-title")].map((e) => getComputedStyle(e).fontSize),
      values: [...row.querySelectorAll(".ant-statistic-content")].map((e) => getComputedStyle(e).fontSize),
      heights: cards.map((c) => Math.round(c.getBoundingClientRect().height)),
      tops: cards.map((c) => Math.round(c.getBoundingClientRect().top)),
    };
  });
  check(metrics !== null, "S40 AC-06 today: summary metric cards render");
  check(metrics.titles.every((f) => f === "12px") && new Set(metrics.values).size === 1, `S40 AC-06 today: metric titles 12px and one value size (${metrics.titles}/${metrics.values})`);
  const rows = new Map();
  metrics.tops.forEach((t, i) => rows.set(t, [...(rows.get(t) ?? []), metrics.heights[i]]));
  check([...rows.values()].every((hs) => new Set(hs).size === 1), `S40 AC-06 today: metric cards in a row share one height (${JSON.stringify([...rows.entries()])})`);

  await page.setViewportSize({ width: 390, height: 844 });
  for (const [route] of ROUTES) {
    await open(route);
    const px = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    check(px === 0, `S40 AC-06 ${route}: no horizontal overflow at 390px (${px}px)`);
  }
  await page.screenshot({ path: path.join(output, "s40-page-today-390.png"), fullPage: true });
  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyPages(args));
}
