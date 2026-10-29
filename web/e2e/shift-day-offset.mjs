// S19 AC-04: exercise the real editor and read the result through the public API.
// Also runnable alone, without a solver worker: node e2e/shift-day-offset.mjs

import path from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

export async function verifyShiftDayOffset({ page, baseUrl, wardId, token }) {
  const checks = [];
  const check = (condition, description) => {
    if (!condition) throw new Error(description);
    checks.push(description);
  };
  const endpoint = `${baseUrl}/api/v1/wards/${wardId}/shift-types`;
  const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const segments = [
    { start: "16:00", end: "00:00", day_offset: 0 },
    { start: "06:00", end: "08:00", day_offset: 1 },
  ];
  const createdResponse = await fetch(endpoint, {
    method: "POST",
    headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({
      code: "跨日卡",
      display_name: "跨日两头班",
      state: "work",
      segments,
      paid_minutes: 600,
    }),
  });
  check(createdResponse.status === 201, "cross-day split shift prepared through the API");
  const created = await createdResponse.json();
  const readShift = async () => {
    const response = await fetch(endpoint, { headers });
    check(response.status === 200, "shift types can be read after editing");
    return (await response.json()).find((shift) => shift.id === created.id);
  };

  await page.goto(`${baseUrl}/#/shifts`);
  // The integrated suite may already be on this route; reload the API-created
  // fixture instead of relying on same-hash navigation to remount the page.
  await page.reload();
  await page.getByRole("button", { name: "修改 跨日卡", exact: true }).click();
  const modal = page.locator(".shift-editor");
  await modal.getByRole("textbox", { name: "班种名称" }).fill("跨日两头班（改名）");
  const saveResponse = page.waitForResponse(
    (response) => response.url() === `${endpoint}/${created.id}` && response.request().method() === "PATCH",
  );
  await modal.getByRole("button", { name: /^保\s*存$/ }).click();
  check((await saveResponse).status() === 200, "cross-day shift can be renamed through the editor");
  await modal.waitFor({ state: "hidden" });
  const renamed = await readShift();
  check(
    renamed?.display_name === "跨日两头班（改名）" && isDeepStrictEqual(renamed.segments, segments),
    "renaming a cross-day split shift preserves every segment field, including next-day offset",
  );
  check(renamed.paid_minutes === 600, "renaming preserves explicitly configured paid minutes");

  await page.getByRole("button", { name: "修改 跨日卡", exact: true }).click();
  const secondStartDay = modal.getByRole("radiogroup", { name: "时段2开始日期", exact: true });
  await secondStartDay.waitFor({ state: "visible" });
  check(await secondStartDay.count() === 1, "each segment exposes an explicit same-day or next-day start control");
  // Ant Design button radios deliberately hide the native input (0 x 0 and
  // pointer-events:none). Click its visible label, then check the public state.
  await secondStartDay.getByText("当天", { exact: true }).click();
  check(await secondStartDay.getByRole("radio", { name: "当天", exact: true }).isChecked(), "same-day start is visibly selectable");
  const sameDayResponse = page.waitForResponse(
    (response) => response.url() === `${endpoint}/${created.id}` && response.request().method() === "PATCH",
  );
  await modal.getByRole("button", { name: /^保\s*存$/ }).click();
  check((await sameDayResponse).status() === 200, "segment start day can be changed through the editor");
  await modal.waitFor({ state: "hidden" });
  const sameDay = await readShift();
  check(
    isDeepStrictEqual(sameDay.segments, [
      { start: "16:00", end: "00:00", day_offset: 0 },
      { start: "06:00", end: "08:00", day_offset: 0 },
    ]) && sameDay.paid_minutes === 600,
    "changing a start day preserves both clock times and configured paid minutes",
  );

  const originalViewport = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "修改 跨日卡", exact: true }).click();
  await secondStartDay.getByText("次日", { exact: true }).click();
  check(await secondStartDay.getByRole("radio", { name: "次日", exact: true }).isChecked(), "next-day start is visibly selectable on a narrow screen");
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(overflow <= 1, `cross-day segment controls fit a 390px viewport (${overflow}px)`);
  const nextDayResponse = page.waitForResponse(
    (response) => response.url() === `${endpoint}/${created.id}` && response.request().method() === "PATCH",
  );
  await modal.getByRole("button", { name: /^保\s*存$/ }).click();
  check((await nextDayResponse).status() === 200, "a next-day segment can be saved from a narrow screen");
  await modal.waitFor({ state: "hidden" });
  const restored = await readShift();
  check(isDeepStrictEqual(restored.segments, segments), "the editor restores the complete cross-day split shift");
  await page.locator(".ant-table-row", { hasText: "16:00–00:00，次日06:00–08:00" }).waitFor();
  check(true, "the shift list explicitly labels next-day segment starts");
  if (originalViewport) await page.setViewportSize(originalViewport);

  const archived = await fetch(`${endpoint}/${created.id}/archive`, {
    method: "POST",
    headers: { ...headers, "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({ expected_version: restored.version }),
  });
  check(archived.status === 200, "cross-day browser fixture is archived after verification");
  await page.reload();
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runBrowserAcceptance(verifyShiftDayOffset).catch((error) => {
    console.error(`SHIFT DAY OFFSET E2E FAILED: ${error.message}`);
    process.exitCode = 1;
  });
}
