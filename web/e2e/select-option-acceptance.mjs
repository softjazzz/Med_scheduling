// S41 T7: the shared AntD Select helper must reach options anywhere in a long, virtualised
// option list, at desktop and 390px widths. Synthetic periods only; no solver.
// Run alone: node e2e/select-option-acceptance.mjs
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";
import { chooseOption, revealOption, watchSelects } from "./select-option.mjs";

export async function verifySelectOption({ page, baseUrl, wardId, token }) {
  const checks = [];
  const check = (condition, description) => {
    if (!condition) throw new Error(description);
    checks.push(description);
  };
  const create = async (year) => {
    const response = await fetch(`${baseUrl}/api/v1/wards/${wardId}/periods`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ start_date: `${year}-02-05`, end_date: `${year}-02-11`, holidays: [] }),
    });
    if (!response.ok) throw new Error(`create synthetic period ${year}: ${response.status}`);
    return `${year}-02-05 至 ${year}-02-11`;
  };
  // Periods are listed newest first, so these early years sort to the bottom of the list.
  // AntD renders about 10 of them at once (8 visible): 2001 is the last option and is not
  // in the DOM when the list opens at the top; 2016 is above the window once 2001 is chosen.
  const labels = new Map();
  for (let year = 2001; year <= 2016; year += 1) labels.set(year, await create(year));
  const options = await (await fetch(`${baseUrl}/api/v1/wards/${wardId}/periods`, {
    headers: { Authorization: `Bearer ${token}` },
  })).json();
  check(options.length >= 16, `the period list is long enough to be virtualised (${options.length} options)`);

  const shown = async () => (await page.locator(".period-select:visible").first().innerText()).trim();
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    await page.goto(`${baseUrl}/#/workbench`);
    await page.reload();
    await page.locator(".period-select:visible").first().waitFor();
    // Down to the last option, then back up to options above the current selection.
    for (const year of [2001, 2008, 2016, 2003]) {
      await chooseOption(page, ".period-select", labels.get(year));
      await page.locator(".ant-select-dropdown:visible").first().waitFor({ state: "hidden" });
      check((await shown()) === labels.get(year), `${width}px chooses the ${year} period from a long list`);
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // A failure must carry the scene (popups, focus, recent events): opened, then closed again.
  const stop = await watchSelects(page);
  await page.locator(".period-select:visible").first().click();
  const popup = page.locator(".ant-select-dropdown:visible");
  await popup.waitFor();
  await page.keyboard.press("Escape");
  await popup.waitFor({ state: "hidden" });
  const error = await revealOption(page, popup, labels.get(2008)).then(() => null, (e) => e);
  await stop();
  check(/has no option list/.test(error?.message) && /"popups":\[\{/.test(error.message) && /"focus":"/.test(error.message)
    && /mousedown/.test(error.message) && /ant-select-dropdown-hidden/.test(error.message),
    "a failed pick reports popups, focus and recent events");
  check((await page.evaluate(() => window.nschedSelectWatch)) === undefined, "the event watch is removed afterwards");
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance(verifySelectOption);
}
