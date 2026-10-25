// S21C: a holiday change marks the saved roster as needing regeneration in the workbench.
// Public API changes the period (the UI has no holiday editor); the browser only reads.
// Run independently: node e2e/holiday-stale.mjs
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

export async function verifyHolidayStale({ page, baseUrl, wardId, token }) {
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
  // A separate synthetic 7-day period with a hand-saved all-rest draft: no solver, and the
  // demo ward's rules and other periods stay untouched.
  const period = await request("POST", "/periods", {
    start_date: "2098-03-02", end_date: "2098-03-08", holidays: ["2098-03-03", "2098-03-04"],
  });
  const label = `${period.start_date} 至 ${period.end_date}`;
  const staff = (await request("GET", "/staff")).filter((member) => !member.archived);
  const cells = Object.fromEntries(staff.map((member) => [member.code, Array(7).fill("休")]));
  await request("POST", `/periods/${period.id}/rosters`, {
    expected_version: 0, cells, locks: [], note: "合成节假日过期验收",
  });
  const cell = page.locator(`[data-cell="${staff[0].code}|2098-03-02"]`);
  const staleAlert = page.locator(".ant-alert:visible", { hasText: "需要重新生成" });
  const show = async () => {
    await page.goto(`${baseUrl}/#/workbench`);
    await page.reload();
    await page.locator(".period-select:visible").click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: label }).click();
    await cell.waitFor();
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
  };
  const patch = async (holidays) => {
    const current = await request("GET", `/periods/${period.id}`);
    return request("PATCH", `/periods/${period.id}`, { expected_version: current.version, holidays });
  };

  await show();
  check((await staleAlert.count()) === 0, "a freshly saved roster shows no regeneration warning");

  const same = await patch(["2098-03-04", "2098-03-03", "2098-03-04"]);
  check(same.requests_version === period.requests_version, "re-saving the same holiday set keeps the period input version");
  await show();
  check((await staleAlert.count()) === 0, "the same holiday set in another order adds no regeneration warning");

  const changed = await patch(["2098-03-03", "2098-03-07"]);
  await show();
  await staleAlert.waitFor({ timeout: 5000 });
  check(await staleAlert.isVisible(), "the workbench shows the existing “需要重新生成” warning after a holiday change");
  check((await staleAlert.innerText()).includes("节假日"), "the warning names holidays as a possible change (S21 AC-D4)");
  check(changed.requests_version === period.requests_version + 1, "a changed holiday set advances the period input version");
  const versions = await request("GET", `/periods/${period.id}/rosters`);
  check(versions.length === 1 && versions[0].stale === true, "the saved version is reported stale by the API");
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await runBrowserAcceptance((args) => verifyHolidayStale(args));
}
