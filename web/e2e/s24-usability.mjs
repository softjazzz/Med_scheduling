// S24: workbench totals from the server, readable tables at 390px, rule form opens clean.
// Real browser, real API; synthetic data, no solver. Run alone: node e2e/s24-usability.mjs [case]
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

const CASES = ["totals", "tables", "rule-form"];
const START = "2041-03-04";
const END = "2041-03-10";

export async function verifyS24Usability({ page, baseUrl, wardId, token }, onlyCase) {
  if (onlyCase && !CASES.includes(onlyCase)) throw new Error(`Unknown S24 case: ${onlyCase}`);
  const run = (name) => !onlyCase || onlyCase === name;
  const checks = [];
  const check = (condition, description) => {
    assert.ok(condition, description);
    checks.push(description);
  };
  const request = async (method, suffix, body) => {
    const response = await fetch(`${baseUrl}/api/v1/wards/${wardId}${suffix}`, {
      method,
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
        ...(method === "GET" ? {} : { "Idempotency-Key": crypto.randomUUID() }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    assert.ok(response.ok, `${method} ${suffix} returned ${response.status}`);
    return response.json();
  };
  const choose = async (selectClass, optionText) => {
    await page.locator(`${selectClass}:visible`).click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: optionText }).click();
  };

  // The ward is chosen explicitly; earlier suites may have left another ward selected.
  const me = await (await fetch(`${baseUrl}/api/v1/me`, { headers: { Authorization: `Bearer ${token}` } })).json();
  const wardName = me.wards.find((w) => w.id === wardId)?.name;
  assert.ok(wardName, "the head nurse can access the ward");
  const inWard = async () => {
    await page.locator(".ward-select").first().waitFor();
    if ((await page.locator(".ward-select").first().innerText()).trim() !== wardName) await choose(".ward-select", wardName);
    await page.locator(".ward-select", { hasText: wardName }).first().waitFor();
  };

  // A saved synthetic draft with a few day/night shifts; the rest of the cells are rest.
  let fixture = null;
  const draft = async () => {
    if (fixture) return fixture;
    const period = await request("POST", "/periods", { start_date: START, end_date: END, holidays: [] });
    const staff = (await request("GET", "/staff")).filter((m) => !m.archived);
    const shifts = (await request("GET", "/shift-types")).filter((s) => !s.archived);
    const work = shifts.filter((s) => s.state === "work").map((s) => s.code);
    const rest = shifts.find((s) => s.state === "rest").code;
    const [day, night] = [work.find((c) => c === "A") ?? work[0], work.find((c) => c === "N") ?? work.at(-1)];
    const cells = Object.fromEntries(
      staff.map((m, i) => [m.code, Array.from({ length: 7 }, (_, d) => (i % 4 === 0 ? day : i % 7 === d ? night : rest))]),
    );
    await request("POST", `/periods/${period.id}/rosters`, { expected_version: 0, cells, locks: [], note: "S24 合计验收（合成）" });
    fixture = { period, staff, work, rest, night, cells };
    return fixture;
  };

  if (run("totals")) {
    const { period, staff, work, rest, night, cells } = await draft();
    // only this period's checks count; the page may first validate whatever was open before
    const ours = (r) => r.url().endsWith(`/periods/${period.id}/rosters/validate`) && r.ok();
    await page.goto(`${baseUrl}/#/workbench`);
    await page.reload();
    await inWard();
    const firstCheck = page.waitForResponse(ours);
    await choose(".period-select", `${START} 至 ${END}`);
    let server = await (await firstCheck).json();
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
    await page.waitForFunction(
      ([k, n]) => document.querySelector(`[data-count="${k}"]`)?.textContent.trim() === n,
      [`${START}|${night}`, String(server.day_counts[START][night])],
    );

    const shown = async () =>
      page.evaluate(() => ({
        counts: Object.fromEntries([...document.querySelectorAll("[data-count]")].map((e) => [e.dataset.count, e.textContent.trim()])),
        totals: Object.fromEntries([...document.querySelectorAll("[data-total]")].map((e) => [e.dataset.total, e.textContent.trim()])),
        violated: [...document.querySelectorAll("[data-count].violated")].map((e) => e.dataset.count),
      }));
    const expectShown = (view, body, label) => {
      for (const [iso, byCode] of Object.entries(body.day_counts)) {
        for (const [code, n] of Object.entries(byCode)) {
          assert.equal(view.counts[`${iso}|${code}`], String(n), `${label}: ${iso} ${code} shows the server count`);
        }
      }
      const rendered = Object.keys(view.totals).map((k) => k.split("|")[0]);
      check(rendered.length > 0, `${label}: per-person totals are rendered`);
      for (const code of new Set(rendered)) {
        const t = body.staff_totals[code];
        assert.equal(view.totals[`${code}|nights`], String(t.nights), `${label}: ${code} nights`);
        assert.equal(view.totals[`${code}|hours`], String(Math.round(t.paid_minutes / 6) / 10), `${label}: ${code} hours`);
      }
      const flagged = body.violations
        .filter((v) => v.staff === null)
        .flatMap((v) => v.dates.flatMap((d) => v.shift_codes.map((c) => `${d}|${c}`)))
        .filter((key) => key in view.counts);
      assert.deepEqual([...new Set(view.violated)].sort(), [...new Set(flagged)].sort(), `${label}: flagged days match the server`);
    };

    let view = await shown();
    check(Object.keys(view.counts).length === 7 * work.length, `the footer shows ${work.length} work shifts x 7 days`);
    expectShown(view, server, "initial");
    check(view.violated.length > 0, "an under-staffed day is flagged in the footer");
    check(true, "footer counts and per-person totals equal the server's validation response");

    // Edit one rest cell to the night shift; totals follow the next server response.
    const who = staff.find((m, i) => i % 4 !== 0 && cells[m.code][0] === rest).code;
    const key = `${START}|${night}`;
    const before = server.day_counts[START][night];
    const next = page.waitForResponse(ours);
    await page.locator(`[data-cell="${who}|${START}"]`).click();
    await page.locator(".cell-editor .shift-option", { hasText: new RegExp(`^${night} `) }).click();
    server = await (await next).json();
    check(server.day_counts[START][night] === before + 1, "the server count rises by one after the edit");
    await page.waitForFunction(
      ([k, n]) => document.querySelector(`[data-count="${k}"]`)?.textContent.trim() === n,
      [key, String(before + 1)],
    );
    view = await shown();
    expectShown(view, server, "after edit");
    check(true, "after an unsaved edit the footer and totals show the new server figures");

    await page.getByRole("button", { name: /放弃修改/ }).click();
    await page.getByRole("button", { name: /^确\s*定$|^放弃$/ }).click().catch(() => undefined);
  }

  if (run("tables")) {
    await draft(); // the statistics page needs a roster to list
    const measure = () =>
      page.evaluate(() => {
        // Rendered lines of text: rects of the text itself (not of tags or padding boxes),
        // with rects that overlap vertically counted as one line.
        const textRects = (node) => {
          const range = document.createRange();
          range.selectNodeContents(node);
          return [...range.getClientRects()].filter((r) => r.width > 0 && r.height > 0);
        };
        const textNodes = (el) => {
          const out = [];
          const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
          for (let node = walker.nextNode(); node; node = walker.nextNode()) if (node.textContent.trim()) out.push(node);
          return out;
        };
        const countLines = (rects) => {
          let count = 0;
          let bottom = -Infinity;
          for (const r of [...rects].sort((a, b) => a.top - b.top)) {
            if (r.top >= bottom - r.height / 2) count += 1;
            bottom = Math.max(bottom, r.bottom);
          }
          return count;
        };
        const lines = (el) => countLines(textNodes(el).flatMap(textRects));
        // Each short piece of text (one text node of up to 8 characters) must not break
        // across lines; a cell may still stack several pieces on purpose (e.g. 科室 / 模板).
        const brokenShort = (cell) =>
          textNodes(cell)
            .filter((node) => [...node.textContent.trim()].length <= 8 && countLines(textRects(node)) > 1)
            .map((node) => node.textContent.trim());
        const ths = [...document.querySelectorAll(".ant-table-thead th")].filter((th) => th.textContent.trim());
        const tds = [...document.querySelectorAll(".ant-table-tbody tr.ant-table-row > td")].filter((td) => td.textContent.trim());
        return {
          tables: document.querySelectorAll(".ant-table").length,
          wrappedHeaders: ths.filter((th) => lines(th) > 1).map((th) => th.textContent.trim()),
          wrappedShort: tds.flatMap(brokenShort),
          tall: tds.filter((td) => lines(td) > 3).map((td) => td.textContent.trim().slice(0, 12)),
          overflow: document.documentElement.scrollWidth - window.innerWidth,
        };
      });
    for (const [width, height] of [[390, 844], [1440, 900]]) {
      await page.setViewportSize({ width, height });
      try {
        for (const [route, name] of [["staff", "人员"], ["shifts", "班种"], ["rules", "规则"], ["statistics", "统计"]]) {
          await page.goto(`${baseUrl}/#/${route}`);
          await inWard();
          if (route === "statistics") {
            const range = page.locator(".ant-picker-range").first().locator("input");
            await range.nth(0).click();
            await range.nth(0).fill(START);
            await range.nth(0).press("Enter");
            await range.nth(1).fill(END);
            await range.nth(1).press("Enter");
            // the open date panel is wider than a phone; close it before measuring the page
            await page.keyboard.press("Escape");
            await page.locator(".ant-picker-dropdown:visible").waitFor({ state: "hidden" });
          }
          await page.locator(".ant-table-tbody tr.ant-table-row").first().waitFor();
          await page.waitForLoadState("networkidle");
          const m = await measure();
          check(m.tables > 0, `${width}px ${name}: a table is shown`);
          check(m.wrappedHeaders.length === 0, `${width}px ${name}: every header is one line (${m.wrappedHeaders.join("、")})`);
          check(m.wrappedShort.length === 0, `${width}px ${name}: short cells are one line (${m.wrappedShort.slice(0, 5).join("、")})`);
          check(m.tall.length === 0, `${width}px ${name}: no cell runs past three lines (${m.tall.slice(0, 5).join("、")})`);
          check(m.overflow <= 0, `${width}px ${name}: no horizontal page overflow (${m.overflow}px)`);
        }
      } finally {
        await page.setViewportSize({ width: 1440, height: 900 });
      }
    }
  }

  if (run("rule-form")) {
    const rulesBefore = (await request("GET", "/rule-set")).rules.length;
    await page.goto(`${baseUrl}/#/rules`);
    await inWard();
    await page.getByRole("button", { name: /新增规则/ }).click();
    await page.locator(".ant-modal .rule-type-card", { hasText: "每班人数" }).click();
    const modal = page.locator(".ant-modal.rule-editor");
    // wait for the server's description of the defaults, then look for red
    await modal.locator(".ant-alert-title").filter({ hasNotText: "正在生成规则说明" }).waitFor();
    await page.waitForTimeout(500);
    const red = async () => ({
      fields: await modal.locator(".ant-form-item-has-error").count(),
      alert: await modal.locator(".ant-alert-error").count(),
    });
    let r = await red();
    check(r.fields === 0 && r.alert === 0, `a new rule opens without red errors (${r.fields} fields, ${r.alert} alerts)`);

    // Once the head nurse starts editing, the server's problems show under their fields.
    await modal.getByLabel("规则名称").fill("S24 合成验收规则");
    await modal.locator(".ant-form-item-has-error").first().waitFor();
    r = await red();
    check(r.fields > 0 && r.alert > 0, `after editing, the server's errors appear (${r.fields} fields)`);
    await modal.getByRole("button", { name: /取\s*消/ }).click();
    await modal.waitFor({ state: "hidden" });

    // Pressing save on an untouched new rule shows the errors and saves nothing.
    await page.getByRole("button", { name: /新增规则/ }).click();
    await page.locator(".ant-modal .rule-type-card", { hasText: "每班人数" }).click();
    await modal.locator(".ant-alert-title").filter({ hasNotText: "正在生成规则说明" }).waitFor();
    r = await red();
    check(r.fields === 0 && r.alert === 0, "the form opens clean again for the next new rule");
    await modal.getByRole("button", { name: /保存为新版本/ }).click();
    await modal.locator(".ant-form-item-has-error").first().waitFor();
    r = await red();
    check(r.fields > 0 && r.alert > 0, `pressing save reveals the errors (${r.fields} fields)`);
    await page.waitForTimeout(500);
    check((await request("GET", "/rule-set")).rules.length === rulesBefore, "nothing was saved");
    await modal.getByRole("button", { name: /取\s*消/ }).click();
    await modal.waitFor({ state: "hidden" });
  }
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyS24Usability(args, process.argv[2]));
}
