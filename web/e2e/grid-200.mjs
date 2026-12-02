// S08 AC-09: real API/manual roster + real Chrome, never a solver or mocked response.
// node e2e/grid-200.mjs; also called by the full e2e runner.

import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";
import { desktopScrollVerdicts, resolvePerfProfile } from "./grid-200-gate.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const output = path.join(here, "out");

// Installed before navigation. Observational only: never replace fetch or render data.
export function installPaintProbe({ apiRoot, periodId, count }) {
  const expectedPaths = [
    `${apiRoot}/staff`, `${apiRoot}/shift-types`, `${apiRoot}/periods`,
    `${apiRoot}/periods/${periodId}/rosters/1`,
  ];
  const probe = window.__gridPaint = { maxRows: 0, initial: null };
  let scheduled = false;
  const inspect = () => {
    const grid = document.querySelector(".grid-scroll");
    if (!grid) return;
    probe.maxRows = Math.max(probe.maxRows, grid.querySelectorAll(".grid-row").length);
    if (probe.initial || scheduled || grid.getAttribute("data-staff-rows") !== String(count)) return;
    const ends = expectedPaths.map((pathname) => {
      const entries = performance.getEntriesByType("resource").filter((entry) => new URL(entry.name).pathname === pathname);
      return Math.max(0, ...entries.map((entry) => entry.responseEnd));
    });
    const firstName = grid.querySelector(".grid-name .name");
    if (ends.some((end) => end <= 0) || !firstName?.textContent?.startsWith("合成网格")) return;
    scheduled = true;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const row = grid.querySelector(".grid-row");
      if (!row || row.getBoundingClientRect().height <= 0) { scheduled = false; return; }
      const firstPaintAtMs = performance.now();
      probe.initial = { dataReadyAtMs: Math.max(...ends), firstPaintAtMs, firstDrawMs: firstPaintAtMs - Math.max(...ends) };
    }));
  };
  new MutationObserver(inspect).observe(document, { childList: true, subtree: true });
  new PerformanceObserver(inspect).observe({ type: "resource", buffered: true });
}

async function measureScroll(grid) {
  return grid.evaluate(async (element) => {
    const framesMs = [];
    const longTasks = [];
    const rowSamples = [];
    const layoutSamples = [];
    const countRows = () => {
      const count = element.querySelectorAll(".grid-row").length;
      rowSamples.push(count);
    };
    const mutations = new MutationObserver(countRows);
    mutations.observe(element, { childList: true, subtree: true });
    if (!PerformanceObserver.supportedEntryTypes.includes("longtask")) throw new Error("Chrome longtask observation is required");
    const collect = (entries) => {
      for (const entry of entries) longTasks.push({ startTime: entry.startTime, duration: entry.duration });
    };
    const observer = new PerformanceObserver((list) => collect(list.getEntries()));
    observer.observe({ type: "longtask", buffered: true });
    const header = element.querySelector(".grid-header");
    const name = element.querySelector(".grid-name");
    const corner = element.querySelector(".grid-corner");
    const layout = () => ({ paneY: element.getBoundingClientRect().y, headerY: header.getBoundingClientRect().y, statusHeight: document.querySelector(".status-line")?.getBoundingClientRect().height, pageScrollY: scrollY });
    const initial = { ...layout(), nameX: name.getBoundingClientRect().x, cornerX: corner.getBoundingClientRect().x };
    const stepPx = element.querySelector(".grid-row").getBoundingClientRect().height * 3;
    const scrollStartMs = performance.now();
    let previous;
    let settled = 0;
    await new Promise((resolve) => {
      const next = (timestamp) => {
        if (previous !== undefined) framesMs.push(timestamp - previous);
        previous = timestamp;
        countRows();
        layoutSamples.push(layout());
        const end = element.scrollHeight - element.clientHeight;
        if (element.scrollTop < end - 0.5) element.scrollTop = Math.min(end, element.scrollTop + stepPx);
        else if (++settled >= 2) { resolve(); return; }
        requestAnimationFrame(next);
      };
      requestAnimationFrame(next);
    });
    const scrollEndMs = performance.now();
    // Exercise the actual horizontal scroll boundary as well, not just CSS declarations.
    element.scrollLeft = element.scrollWidth - element.clientWidth;
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    countRows();
    collect(observer.takeRecords());
    observer.disconnect();
    mutations.disconnect();
    const last = element.querySelector(".grid-row:last-child");
    const lastName = last.querySelector(".grid-name");
    const pane = element.getBoundingClientRect();
    const row = last.getBoundingClientRect();
    const headerBox = header.getBoundingClientRect();
    const nameBox = lastName.getBoundingClientRect();
    const sorted = [...framesMs].sort((a, b) => a - b);
    const duringScroll = longTasks.filter((task) => task.duration > 50 && task.startTime <= scrollEndMs && task.startTime + task.duration >= scrollStartMs);
    return {
      stepPx, scrollStartMs, scrollEndMs, framesMs, rowSamples, layoutSamples,
      maxRows: Math.max(window.__gridPaint.maxRows, ...rowSamples),
      p95Ms: sorted[Math.ceil(sorted.length * 0.95) - 1], maxFrameMs: Math.max(...framesMs),
      longTasks: duringScroll,
      scrollTop: element.scrollTop, scrollHeight: element.scrollHeight, clientHeight: element.clientHeight,
      scrollLeft: element.scrollLeft, scrollWidth: element.scrollWidth, clientWidth: element.clientWidth,
      initial, final: { ...layout(), nameX: nameBox.x, cornerX: corner.getBoundingClientRect().x },
      lastName: lastName.textContent,
      lastValues: [...last.querySelectorAll(".grid-cell")].map((cell) => cell.textContent.trim()),
      dateHeaders: element.querySelectorAll(".grid-day").length,
      holidayHeaders: element.querySelectorAll(".grid-day.holiday").length,
      pageOverflowPx: document.documentElement.scrollWidth - innerWidth,
      lastRowVisible: row.top >= headerBox.bottom - 1 && row.bottom <= pane.bottom + 1 && nameBox.left >= pane.left && nameBox.right <= pane.right,
      headerOnTop: !!document.elementFromPoint(pane.left + 150, headerBox.top + 5)?.closest(".grid-header"),
      nameOnTop: !!document.elementFromPoint(nameBox.left + 10, Math.min(row.bottom - 5, innerHeight - 5))?.closest(".grid-name"),
    };
  });
}

export async function verifyGrid200({ page, baseUrl, grid, fixtures }) {
  assert.ok(grid?.ward && grid?.token, "isolated synthetic grid ward and account are required");
  mkdirSync(output, { recursive: true });
  const checks = [];
  const metrics = {
    schema_version: "nsched-s08-grid-browser/v1",
    perf_profile: resolvePerfProfile(process.env),
    reported_only: [],
    browser_version: page.context().browser().version(),
    node_version: process.version, platform: process.platform,
    fixture: { generator: "tools/synth/ward.py", data_seed: 7, days: 31, rule_scope: "isolated empty ruleset; display acceptance, not clinical scheduling quality" },
    cases: [],
  };
  const metricsPath = path.join(output, "grid-200-metrics.json");
  const persist = () => writeFileSync(metricsPath, JSON.stringify(metrics, null, 2) + "\n", "utf8");
  const check = (condition, description) => { assert.ok(condition, description); checks.push(description); };
  const base = `/api/v1/wards/${grid.ward}`;
  const headers = { Authorization: `Bearer ${grid.token}` };
  const api = async (suffix, body) => {
    const response = await fetch(baseUrl + base + suffix, {
      method: body === undefined ? "GET" : "POST",
      headers: { ...headers, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    assert.ok(response.ok, `${suffix}: ${response.status} ${await response.clone().text()}`);
    return response.json();
  };
  const shifts = JSON.parse(readFileSync(fixtures.grid_shifts, "utf8"));
  for (const [index, shift] of shifts.entries()) {
    await api("/shift-types", { ...shift, sort_order: index * 10, color: ["#4096ff", "#fa8c16", "#722ed1", "#52c41a", "#d9d9d9", "#f0f0f0"][index] });
  }
  for (const count of [30, 200]) {
    const form = new FormData();
    form.append("file", new Blob([readFileSync(fixtures[`grid_${count}`])]), "synthetic-grid.xlsx");
    form.append("expected_version", String((await api("")).config_version));
    const imported = await fetch(baseUrl + base + "/staff-import/commit", {
      method: "POST", headers: { ...headers, "Idempotency-Key": crypto.randomUUID() }, body: form,
    });
    assert.equal(imported.status, 200, await imported.text());
    const staff = await api("/staff");
    check(staff.length === count, `${count}: generator staff imported through the public API`);
    const month = count === 30 ? "2026-12" : "2027-01";
    const dates = Array.from({ length: 31 }, (_, index) => `${month}-${String(index + 1).padStart(2, "0")}`);
    const period = await api("/periods", { start_date: dates[0], end_date: dates[30], holidays: [dates[14]] });
    const cells = Object.fromEntries(staff.map((member, index) => [member.code, dates.map((day, d) => member.employment_start && day < member.employment_start ? "休" : shifts[(index + d) % shifts.length].code)]));
    const saved = await api(`/periods/${period.id}/rosters`, { expected_version: 0, cells, locks: [], note: "合成网格验收构造班表；不代表临床排班质量" });
    const roster = await api(`/periods/${period.id}/rosters/${saved.version}`);
    assert.equal(roster.source, "manual");
    assert.deepEqual(roster.cells, cells);
    assert.deepEqual(roster.dates, dates);
    check((await api(`/periods/${period.id}/solve-jobs`)).length === 0, `${count}: manual 31-day roster round-trips without any solve job`);

    for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
      const context = await page.context().browser().newContext({ viewport });
      const candidate = await context.newPage();
      const errors = [];
      const requests = [];
      candidate.on("pageerror", (error) => errors.push(error.message));
      candidate.on("console", (message) => {
        if (message.type() === "error" || (message.type() === "warning" && /antd|React/.test(message.text()))) errors.push(message.text());
      });
      candidate.on("requestfailed", (request) => errors.push(`${request.method()} ${new URL(request.url()).pathname} failed`));
      candidate.on("response", (response) => {
        if (response.status() >= 400) errors.push(`${response.status()} ${new URL(response.url()).pathname}`);
        const pathname = new URL(response.url()).pathname;
        if (pathname.startsWith(base)) requests.push({ phase: "response", path: pathname.slice(base.length), method: response.request().method(), status: response.status(), at: Date.now() });
      });
      candidate.on("request", (request) => {
        const pathname = new URL(request.url()).pathname;
        if (pathname.startsWith(base)) requests.push({ phase: "request", path: pathname.slice(base.length), method: request.method(), at: Date.now() });
        if (request.method() === "POST" && /\/(solve-jobs|repairs)$/.test(new URL(request.url()).pathname)) errors.push("unexpected solver request");
      });
      try {
        await candidate.addInitScript(installPaintProbe, { apiRoot: base, periodId: period.id, count });
        await candidate.goto(baseUrl);
        await candidate.getByPlaceholder("nst_...").fill(grid.token);
        await candidate.getByRole("button", { name: /^登\s*录$/ }).click();
        const pane = candidate.locator(`.grid-scroll[data-staff-rows="${count}"]`);
        await pane.locator(".grid-row").first().waitFor();
        await candidate.waitForFunction(() => !!window.__gridPaint?.initial);
        const initial = await candidate.evaluate(() => window.__gridPaint.initial);
        // First paint was already timestamped. Start the separate scrolling test
        // only once the real initial validation has populated the status toolbar;
        // otherwise its wrapping moves the entire pane, not its sticky header.
        await candidate.locator(".status-line").getByText(/^当前违规 \d+ 处$/).waitFor();
        await pane.scrollIntoViewIfNeeded();
        const profiler = process.argv.includes("--profile") && count === 200 && viewport.width === 1440
          ? await context.newCDPSession(candidate) : null;
        if (profiler) { await profiler.send("Profiler.enable"); await profiler.send("Profiler.start"); }
        const scrolling = await measureScroll(pane);
        if (profiler) {
          const { profile } = await profiler.send("Profiler.stop");
          writeFileSync(path.join(output, "grid-200-scroll.cpuprofile"), JSON.stringify(profile));
          await profiler.detach();
        }
        const result = { count, viewport, ...initial, ...scrolling, errors };
        metrics.cases.push(result);
        persist();
        console.log(`GRID ${count}/${viewport.width}: ${JSON.stringify(result)}`);
        check(initial.firstDrawMs >= 0 && initial.firstDrawMs <= 2000, `${count}/${viewport.width}: first grid paint <= 2s (${initial.firstDrawMs.toFixed(2)}ms)`);
        check(scrolling.maxRows > 0 && scrolling.maxRows <= 40, `${count}/${viewport.width}: all observed row DOM counts <= 40 (max ${scrolling.maxRows})`);
        check(scrolling.framesMs.length > 0 && scrolling.scrollTop + scrolling.clientHeight >= scrolling.scrollHeight - 1, `${count}/${viewport.width}: fixed three-row frame steps reach the bottom`);
        check(scrolling.scrollLeft > 0 && scrolling.scrollLeft + scrolling.clientWidth >= scrolling.scrollWidth - 1, `${count}/${viewport.width}: real horizontal scrolling reaches the right edge`);
        if (count === 200 && viewport.width === 1440) {
          for (const verdict of desktopScrollVerdicts(metrics.perf_profile, scrolling)) {
            if (verdict.blocking) check(verdict.pass, verdict.label);
            else {
              metrics.reported_only.push(verdict);
              console.log(`REPORT ONLY (${metrics.perf_profile}) ${verdict.pass ? "met" : "NOT met"}: ${verdict.label}`);
            }
          }
        }
        check(scrolling.lastName.includes(`S${String(count).padStart(3, "0")}`) && scrolling.lastRowVisible, `${count}/${viewport.width}: final staff row is fully visible`);
        assert.deepEqual(scrolling.lastValues, cells[`S${String(count).padStart(3, "0")}`]);
        check(scrolling.dateHeaders === 31 && scrolling.holidayHeaders === 1, `${count}/${viewport.width}: all 31 date headers, the holiday and API-backed final-row cells are displayed`);
        check(["headerY", "nameX", "cornerX"].every((key) => Math.abs(scrolling.initial[key] - scrolling.final[key]) <= 1) && scrolling.headerOnTop && scrolling.nameOnTop, `${count}/${viewport.width}: header/name stay fixed after vertical and horizontal scrolling`);
        if (viewport.width === 390) check(scrolling.pageOverflowPx <= 1, `${count}/390: no horizontal page overflow (${scrolling.pageOverflowPx}px)`);
        check(errors.length === 0, `${count}/${viewport.width}: no browser or network errors`);
        await candidate.screenshot({ path: path.join(output, `grid-${count}-${viewport.width}-bottom.png`), fullPage: true });
      } catch (error) {
        metrics.failure = { count, viewport, message: error.message, errors, requests, state: await candidate.evaluate(() => ({ visibility: document.visibilityState, focused: document.hasFocus(), probe: window.__gridPaint, grid: document.querySelector(".grid-scroll")?.getAttribute("aria-rowcount") ?? null, status: document.querySelector(".status-line")?.textContent ?? null, resources: performance.getEntriesByType("resource").filter((entry) => entry.name.includes("/api/v1/")).map((entry) => ({ path: new URL(entry.name).pathname, responseEnd: entry.responseEnd, duration: entry.duration })) })) };
        persist();
        await candidate.screenshot({ path: path.join(output, `grid-${count}-${viewport.width}-failure.png`), fullPage: true }).catch(() => undefined);
        throw error;
      } finally {
        await context.close();
      }
    }
  }
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runBrowserAcceptance(verifyGrid200).catch((error) => {
    console.error(`GRID 200 E2E FAILED: ${error.message}`);
    process.exitCode = 1;
  });
}
