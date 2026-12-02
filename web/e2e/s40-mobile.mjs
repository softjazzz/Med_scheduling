// S40 stage 4 (AC-07): #/mobile H5 presentation — solid bars, 44px touch targets, no overflow or clipping.
// Real browser + public API on an isolated synthetic DB. Standalone: `node e2e/s40-mobile.mjs`.

import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

const LINE = "rgb(227, 233, 245)";
const TABS = ["roster", "actions", "inbox"];
const PERIOD = "2045-06-05 至 2045-06-11";

export async function verifyMobile(args) {
  const { page, baseUrl, wardId, token, s35 } = args;
  const checks = [];
  const check = (value, text) => { assert.ok(value, text); checks.push(text); };
  const output = process.env.NSCHED_UI_EVIDENCE ?? path.join(path.dirname(fileURLToPath(import.meta.url)), "out");
  mkdirSync(output, { recursive: true });

  const call = async (method, suffix, body) => {
    const r = await fetch(`${baseUrl}/api/v1${suffix}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const data = await r.json().catch(() => null);
    assert.ok(r.ok, `S40 fixture ${method} ${suffix}: ${r.status} ${JSON.stringify(data)}`);
    return data;
  };

  // Synthetic published period with one open shift, so every tab has real content.
  const period = await call("POST", `/wards/${wardId}/periods`, { start_date: "2045-06-05", end_date: "2045-06-11", holidays: [] });
  const base = `/wards/${wardId}/periods/${period.id}`;
  let job = await call("POST", `${base}/solve-jobs`, {});
  const deadline = Date.now() + 90000;
  while (!["succeeded", "failed", "cancelled"].includes(job.status)) {
    assert.ok(Date.now() < deadline, "S40 fixture solve job timed out");
    await new Promise((resolve) => setTimeout(resolve, 350));
    job = await call("GET", `/wards/${wardId}/solve-jobs/${job.id}`);
  }
  // A job can be "succeeded" without a roster (solver found nothing in time), so check the result itself.
  assert.ok(job.status === "succeeded" && job.result?.publishable && job.result.roster_version,
    `S40 fixture solve job has no publishable roster: ${JSON.stringify({ job: job.status, status: job.result?.status, publishable: job.result?.publishable, message: job.result?.message, stats: job.result?.stats })}`);
  const fresh = await call("GET", base);
  await call("POST", `${base}/publish`, { expected_version: fresh.roster_version, note: "S40合成发布" });
  const shift = (await call("GET", `/wards/${wardId}/shift-types`)).find((s) => !s.archived && s.state === "work");
  assert.ok(shift, "S40 fixture needs a working shift type");
  await call("POST", `${base}/open-shifts`, { work_date: "2045-06-07", shift_code: shift.code, note: "S40合成开放班" });

  const settle = async () => {
    await page.waitForLoadState("networkidle", { timeout: 10000 }).catch(() => undefined);
    await page.waitForFunction(
      () => !document.querySelector(".mobile-portal .ant-spin-spinning, .mobile-portal .ant-btn-loading"),
      undefined, { timeout: 10000 });
    await page.waitForFunction(
      () => [...document.querySelectorAll('[class*="-leave"]')].every((e) => e.getBoundingClientRect().height === 0),
      undefined, { timeout: 5000 });
  };
  const animationsDone = () =>
    page.evaluate(() => Promise.all(document.getAnimations().map((a) => a.finished.catch(() => undefined))));

  const signIn = async (t) => {
    await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
    await page.evaluate((v) => {
      sessionStorage.setItem("nsched.token", v);
      window.history.replaceState(null, "", "/#/mobile");
    }, t);
    await page.reload();
    await page.locator('[data-testid="mobile-portal"]').waitFor({ timeout: 15000 });
    const select = page.locator(".mobile-period-bar .ant-select");
    await select.waitFor();
    await settle();
    if (!(await select.innerText()).includes(PERIOD)) {
      await select.click();
      await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: PERIOD }).first().click();
    }
    await settle();
  };

  const measure = () => page.evaluate(() => {
    const portal = document.querySelector(".mobile-portal");
    const name = (e) =>
      `${e.tagName.toLowerCase()}.${String(e.className).split(" ").slice(0, 3).join(".")}[${(e.textContent || e.placeholder || "").trim().slice(0, 12)}]`;
    const boxes = (selector) => [...portal.querySelectorAll(selector)]
      .map((e) => [e, e.getBoundingClientRect()])
      .filter(([, r]) => r.height > 0 && r.width > 0);
    const bad = (list, test) => list.filter(([, r]) => test(r)).map(([e, r]) => `${name(e)} ${Math.round(r.width)}x${Math.round(r.height)}`);
    const controls = boxes("button, .ant-select, input.ant-input, .ant-picker");
    const radios = boxes(".ant-radio-wrapper");
    const small = new Set();
    const walker = document.createTreeWalker(portal, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const e = walker.currentNode.parentElement;
      if (!walker.currentNode.data.trim() || e.closest(".ant-badge-count, svg, style")) continue;
      if (e.getBoundingClientRect().height > 0 && parseFloat(getComputedStyle(e).fontSize) < 12) small.add(name(e));
    }
    return {
      overflow: document.documentElement.scrollWidth - innerWidth,
      clipped: boxes("*").filter(([, r]) => r.right > innerWidth + 0.5 || r.left < -0.5).map(([e]) => name(e)).slice(0, 5),
      controls: controls.length,
      tooSmall: [...bad(controls, (r) => r.height < 43.9 || r.width < 43.9), ...bad(radios, (r) => r.height < 43.9)],
      smallText: [...small],
      // Layout faults a size check cannot see: controls touching the card header edge, stretched tags,
      // the unread badge leaving the bottom bar, square alerts.
      faults: [
        ...boxes(".ant-card-head").flatMap(([head, h]) => [...head.querySelectorAll("button, .ant-select")]
          .map((e) => [e, e.getBoundingClientRect()])
          .filter(([, r]) => r.top - h.top < 3 || h.bottom - r.bottom < 3)
          .map(([e]) => `header edge ${name(e)}`)),
        ...boxes(".ant-tag").filter(([, r]) => r.height > 32).map(([e, r]) => `stretched tag ${name(e)} ${Math.round(r.height)}`),
        ...boxes(".mobile-bottom-nav .ant-badge-count")
          .filter(([e, r]) => r.top < e.closest(".mobile-bottom-nav").getBoundingClientRect().top).map(([e]) => `badge outside bar ${name(e)}`),
        ...boxes(".ant-alert").filter(([e]) => getComputedStyle(e).borderTopLeftRadius !== "16px")
          .map(([e]) => `alert radius ${getComputedStyle(e).borderTopLeftRadius}`),
      ],
      cards: [...portal.querySelectorAll(".ant-card")].map((e) => {
        const c = getComputedStyle(e);
        return { bg: c.backgroundColor, radius: parseFloat(c.borderTopLeftRadius), border: c.borderTopColor, shadow: c.boxShadow };
      }),
    };
  });

  const verifyTabs = async (who) => {
    for (const tab of TABS) {
      await page.locator(`[data-testid="mobile-nav-${tab}"]`).click();
      await page.locator(`[data-testid="mobile-tab-${tab}"]`).waitFor();
      await settle();
      await page.screenshot({ path: path.join(output, `s40-mobile-${who}-${tab}.png`) });
      const m = await measure();
      const at = `S40 AC-07 ${who}/${tab}`;
      check(m.overflow === 0 && m.clipped.length === 0,
        `${at}: no overflow and nothing clipped at 390px (${m.overflow}px; ${m.clipped.join(" | ")})`);
      check(m.controls >= 5 && m.tooSmall.length === 0,
        `${at}: ${m.controls} touch targets are at least 44px (${m.tooSmall.join(" | ")})`);
      check(m.smallText.length === 0, `${at}: text is at least 12px (${m.smallText.join(" | ")})`);
      check(m.faults.length === 0, `${at}: header controls, tags, badge and alerts are well formed (${m.faults.join(" | ")})`);
      check(m.cards.length > 0 && m.cards.every((c) => c.bg === "rgb(255, 255, 255)" && c.radius === 16 && c.border === LINE && c.shadow !== "none"),
        `${at}: cards are white, 16px, line border, one shadow step (${JSON.stringify(m.cards[0])})`);
      const current = await page.locator('.mobile-bottom-nav [aria-current="page"]').evaluateAll((es) => es.map((e) => e.dataset.testid));
      check(current.length === 1 && current[0] === `mobile-nav-${tab}`, `${at}: current tab is exposed with aria-current (${current})`);
    }
  };

  await page.setViewportSize({ width: 390, height: 844 });

  // Head nurse: bars, scrolling and dropdown options.
  await signIn(token);
  await page.locator('[data-testid="mobile-manager-draft-card"]').waitFor();
  await page.locator('[data-testid="mobile-roster-row"]').first().waitFor();
  await page.evaluate(() => window.scrollTo(0, 600));
  await page.waitForFunction(() => window.scrollY > 300);
  const bars = await page.evaluate(() => [[".mobile-header", "Bottom"], [".mobile-bottom-nav", "Top"]].map(([s, side]) => {
    const e = document.querySelector(s);
    const c = getComputedStyle(e);
    const r = e.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom, bg: c.backgroundColor, blur: c.backdropFilter, border: c[`border${side}Color`], width: c[`border${side}Width`] };
  }));
  check(bars.every((b) => b.bg === "rgb(255, 255, 255)" && b.blur === "none" && b.border === LINE && b.width === "1px"),
    `S40 AC-07: header and bottom nav are opaque white with a 1px line (${JSON.stringify(bars)})`);
  check(Math.abs(bars[0].top) < 1 && Math.abs(bars[1].bottom - 844) < 1,
    `S40 AC-07: header stays at the top and nav at the bottom while scrolling (${bars[0].top}/${bars[1].bottom})`);
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  const gap = await page.evaluate(() => document.querySelector(".mobile-bottom-nav").getBoundingClientRect().top
    - [...document.querySelectorAll(".mobile-body .ant-card")].at(-1).getBoundingClientRect().bottom);
  check(gap >= 8, `S40 AC-07: the last card clears the bottom nav when scrolled to the end (${gap}px)`);
  await page.evaluate(() => window.scrollTo(0, 0));

  await page.locator('[data-testid="mobile-manager-draft-card"] .ant-select').nth(2).click();
  const option = page.locator(".ant-select-dropdown:visible .ant-select-item-option").first();
  await option.waitFor();
  await animationsDone();
  const optionHeight = (await option.boundingBox()).height;
  check(optionHeight >= 43.9, `S40 AC-07: dropdown options are at least 44px high (${optionHeight}px)`);
  await page.keyboard.press("Escape");
  await settle();
  await verifyTabs("head-nurse");

  // Bound nurse: own shifts, wishes, open shift claim, date range popup.
  await signIn(s35.nurse_b_token);
  await page.locator('[data-testid="mobile-my-shifts"]').waitFor();
  await verifyTabs("nurse");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  await page.locator('[data-testid="mobile-wish-card"]').waitFor();
  check(await page.locator('[data-testid="mobile-open-shifts"] button').first().isVisible(),
    "S40 AC-07: bound nurse sees the open shift claim button");
  await page.locator('[data-testid="mobile-wish-card"] .ant-picker').click();
  await page.locator(".ant-picker-dropdown:visible").waitFor();
  await animationsDone();
  await page.screenshot({ path: path.join(output, "s40-mobile-range.png") });
  const popup = await page.evaluate(() => {
    const boxes = [...document.querySelectorAll(".ant-picker-dropdown .ant-picker-panel, .ant-picker-dropdown .ant-picker-panel-container")]
      .map((e) => e.getBoundingClientRect()).filter((r) => r.width > 0);
    return {
      count: boxes.length,
      left: Math.min(...boxes.map((r) => r.left)),
      right: Math.max(...boxes.map((r) => r.right)),
      top: Math.min(...boxes.map((r) => r.top)),
      bottom: Math.max(...boxes.map((r) => r.bottom)),
      overflow: document.documentElement.scrollWidth - innerWidth,
    };
  });
  check(popup.count > 0 && popup.left >= 0 && popup.right <= 390 && popup.top >= 0 && popup.bottom <= 844 && popup.overflow <= 0,
    `S40 AC-07: date range popup fits the 390x844 viewport (${JSON.stringify(popup)})`);
  await page.keyboard.press("Escape");
  await settle();

  // Unbound nurse: binding form.
  await signIn(s35.unbound_nurse_token);
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  await page.locator('[data-testid="mobile-bind-card"]').waitFor();
  await verifyTabs("unbound");

  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance(verifyMobile, { withWorker: true });
}
