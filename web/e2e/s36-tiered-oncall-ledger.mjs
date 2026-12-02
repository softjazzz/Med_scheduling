// S36 (4C): Tiered on-call definitions & rotation, Tier-2 (department) & Tier-3 (campus)
// publishing, cross-midnight call -> arrive -> duplicate-arrive conflict (409 ONCALL_ALREADY_ARRIVED)
// -> handover (actual_on_duty_minutes) -> Excel export, head_nurse 8-item sider compatibility,
// and #/mobile 390x844 nurse self check-in/handover with 0px horizontal overflow (AC-07, AC-08).
//
// Runs either standalone (`node web/e2e/s36-tiered-oncall-ledger.mjs`) or inside `web/e2e/run.mjs`.

import assert from "node:assert/strict";
import { rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

async function signInWithToken(page, token, hash = "#/oncall") {
  const normalized = hash.startsWith("#") ? hash : `#${hash}`;
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
  await page.evaluate(
    ([t, h]) => {
      sessionStorage.setItem("nsched.token", t);
      window.history.replaceState(null, "", `/${h}`);
    },
    [token, normalized],
  );
  await page.reload();
  if (normalized.startsWith("#/mobile")) {
    await page.locator('[data-testid="mobile-portal"]').waitFor({ timeout: 15000 });
  } else {
    await page.locator(".ward-select").first().waitFor({ timeout: 15000 });
  }
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => undefined);
}

function addDaysIso(isoDate, days) {
  const [y, m, d] = isoDate.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + days));
  return dt.toISOString().slice(0, 10);
}

export async function verifyS36TieredOncallLedger(args) {
  const { page, baseUrl, token, s36 } = args;
  assert.ok(s36?.dept_head_nurse_token, "S36 requires s36.dept_head_nurse_token from e2e_env.py");
  assert.ok(s36?.nursing_dept_writer_token, "S36 requires s36.nursing_dept_writer_token from e2e_env.py");
  assert.ok(s36?.nurse_token, "S36 requires s36.nurse_token from e2e_env.py");

  const checks = [];
  const check = (cond, msg) => {
    assert.ok(cond, msg);
    checks.push(msg);
  };

  const apiCall = async (method, suffix, body, authToken, extraHeaders = {}) => {
    const resp = await fetch(`${baseUrl}/api/v1${suffix}`, {
      method,
      headers: {
        Authorization: `Bearer ${authToken}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
        ...extraHeaders,
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const data = await resp.json().catch(() => null);
    return { status: resp.status, ok: resp.ok, data };
  };

  // =========================================================================
  // 1. Desktop 1440x900: head_nurse PC sider strictly 8 items + header-oncall-link
  // =========================================================================
  await page.setViewportSize({ width: 1440, height: 900 });
  await signInWithToken(page, token, "#/workbench");

  const siderCount = await page.locator(".app-sider .ant-menu-item").count();
  check(siderCount === 8, `S36 AC-07: head_nurse PC sider keeps strictly 8 menu items (${siderCount})`);

  const headerLink = page.locator('[data-testid="header-oncall-link"]');
  await headerLink.waitFor({ timeout: 10000 });
  await headerLink.click();
  await page.locator('[data-testid="oncall-ledger-page"]').waitFor({ timeout: 10000 });
  const bannerText = await page.locator('[data-testid="oncall-policy-banner"]').innerText();
  check(
    bannerText.includes("仅记录实到分钟，整段听班不计出勤"),
    "S36 AC-07: header-oncall-link navigates to #/oncall and shows Route A policy banner",
  );

  // =========================================================================
  // 2. Desktop 1440x900: dept_head_nurse Tier-2 definition, rotation, generate & publish
  // =========================================================================
  await signInWithToken(page, s36.dept_head_nurse_token, "#/oncall");
  await page.locator('[data-testid="oncall-definitions-tab"]').waitFor({ timeout: 10000 });

  await page.locator('[data-testid="oncall-add-definition-btn"]').click();
  const defModal = page.locator('[data-testid="oncall-definition-modal"]');
  await defModal.waitFor({ timeout: 5000 });
  await defModal.getByLabel("定义名称").fill("S36大科夜班二值");
  await defModal.getByLabel("班次代码").fill("二值");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("听班定义已创建").waitFor({ timeout: 10000 });
  await page.locator(".ant-table-row", { hasText: "S36大科夜班二值" }).waitFor({ timeout: 10000 });
  check(true, "S36 AC-01/07: dept_head_nurse creates Tier-2 on-call definition via UI");

  // Maintain rotation order: add OC02 then OC01, move OC01 up to #1
  await page.locator('[data-testid^="oncall-rotation-btn-"]').first().click();
  const rotDrawer = page.locator('[data-testid="oncall-rotation-drawer"]');
  await rotDrawer.waitFor({ timeout: 5000 });

  const pickStaff = async (labelPart) => {
    await rotDrawer.locator('[data-testid="rotation-staff-select"]').click();
    const dd = page.locator(".ant-select-dropdown:visible").last();
    await dd.waitFor({ timeout: 5000 });
    await dd.locator(".ant-select-item-option", { hasText: labelPart }).first().click();
    await rotDrawer.locator('[data-testid="rotation-add-member-btn"]').click();
  };
  await pickStaff("OC02");
  await pickStaff("OC01");
  await rotDrawer.locator('[data-testid="rotation-move-up-OC01"]').click();
  await page.locator('[data-testid="rotation-save-btn"]').click();
  await page.getByText("轮转顺序已保存").waitFor({ timeout: 10000 });
  await page.locator(".ant-table-row", { hasText: "2 人" }).waitFor({ timeout: 10000 });
  check(true, "S36 AC-01/07: rotation members added and reordered via UI drawer");

  // Generate & publish Tier-2 schedules
  await page.getByRole("tab", { name: "分级排班与发布" }).click();
  await page.locator('[data-testid="oncall-schedules-tab"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="schedule-generate-btn"]').click();
  await page.getByText(/已按轮转顺序生成 \d+ 条听班草案/).waitFor({ timeout: 10000 });

  // Verify mobile channel publish is blocked with 403 PUBLISH_PC_ONLY
  const schedListRes = await apiCall(
    "GET",
    `/oncall/schedules?tier=oncall_tier2&scope_level=department&scope_id=${s36.department_id}`,
    undefined,
    s36.dept_head_nurse_token,
  );
  assert.ok(schedListRes.ok && schedListRes.data.length >= 2, "generated >= 2 Tier-2 draft schedules");
  const firstDate = schedListRes.data[0].duty_date;
  const lastDate = schedListRes.data[schedListRes.data.length - 1].duty_date;
  const h5PubRes = await apiCall(
    "POST",
    "/oncall/schedules/publish",
    {
      tier: "oncall_tier2",
      scope_level: "department",
      scope_id: s36.department_id,
      date_from: firstDate,
      date_to: lastDate,
    },
    s36.dept_head_nurse_token,
    { "X-Client-Channel": "h5" },
  );
  check(
    h5PubRes.status === 403 && h5PubRes.data?.code === "PUBLISH_PC_ONLY",
    `S36 AC-02: mobile channel Tier-2 publish rejected with 403 PUBLISH_PC_ONLY (got ${h5PubRes.status} ${h5PubRes.data?.code})`,
  );

  // Publish on PC UI
  await page.locator('[data-testid="schedule-publish-btn"]').click();
  await page.getByText(/已发布 \d+ 条大科二值排班/).waitFor({ timeout: 10000 });
  await page.locator(".ant-table-row", { hasText: "已发布" }).first().waitFor({ timeout: 10000 });
  check(true, "S36 AC-02/07: Tier-2 schedules generated and published on PC workbench");

  // =========================================================================
  // 3. Desktop 1440x900: nursing_dept Tier-3 (campus) definition, rotation & publish
  // =========================================================================
  await signInWithToken(page, s36.nursing_dept_writer_token, "#/oncall");
  await page.locator('[data-testid="oncall-definitions-tab"]').waitFor({ timeout: 10000 });
  await page.locator('[data-testid="oncall-add-definition-btn"]').click();
  const tier3Modal = page.locator('[data-testid="oncall-definition-modal"]');
  await tier3Modal.waitFor({ timeout: 5000 });
  await tier3Modal.getByLabel("定义名称").fill("S36院区总值三值");
  await tier3Modal.getByLabel("班次代码").fill("三值");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("听班定义已创建").waitFor({ timeout: 10000 });
  await page.locator(".ant-table-row", { hasText: "S36院区总值三值" }).waitFor({ timeout: 10000 });

  await page.locator('[data-testid^="oncall-rotation-btn-"]').first().click();
  const tier3Drawer = page.locator('[data-testid="oncall-rotation-drawer"]');
  await tier3Drawer.waitFor({ timeout: 5000 });
  await tier3Drawer.locator('[data-testid="rotation-staff-select"]').click();
  const dd3 = page.locator(".ant-select-dropdown:visible").last();
  await dd3.waitFor({ timeout: 5000 });
  await dd3.locator(".ant-select-item-option", { hasText: "OC02" }).first().click();
  await tier3Drawer.locator('[data-testid="rotation-add-member-btn"]').click();
  await page.locator('[data-testid="rotation-save-btn"]').click();
  await page.getByText("轮转顺序已保存").waitFor({ timeout: 10000 });

  await page.getByRole("tab", { name: "分级排班与发布" }).click();
  await page.locator('[data-testid="schedule-generate-btn"]').click();
  await page.getByText(/已按轮转顺序生成 \d+ 条听班草案/).waitFor({ timeout: 10000 });
  await page.locator('[data-testid="schedule-publish-btn"]').click();
  await page.getByText(/已发布 \d+ 条院区三值排班/).waitFor({ timeout: 10000 });
  check(true, "S36 AC-02/07: nursing_dept creates and publishes Tier-3 campus schedules via UI");

  // P2-03: Controlled slow-response race test on OncallLedger — rapid tier switch
  // (oncall_tier3 delayed 750ms -> oncall_tier2 fast) must never let stale Tier-3 data overwrite Tier-2.
  await page.getByRole("tab", { name: "配置与轮转" }).click();
  await page.locator('[data-testid="oncall-definitions-tab"]').waitFor({ timeout: 10000 });
  const oncallRacePattern = "**/api/v1/oncall/definitions*";
  let delayedTier3Fired = false;
  const oncallRaceHandler = async (route) => {
    const url = route.request().url();
    if (url.includes("tier=oncall_tier3")) {
      delayedTier3Fired = true;
      await new Promise((res) => setTimeout(res, 750));
    }
    await route.continue();
  };
  await page.route(oncallRacePattern, oncallRaceHandler);
  try {
    const tierSeg = page.locator('[data-testid="oncall-tier-select"]');
    // First switch to Tier-2 cleanly, then trigger slow Tier-3 -> immediately switch back to fast Tier-2
    await tierSeg.getByText("大科二值").click();
    await page.locator(".ant-table-row", { hasText: "S36大科夜班二值" }).waitFor({ timeout: 10000 });
    await tierSeg.getByText("院区三值").click();
    await page.waitForTimeout(40);
    await tierSeg.getByText("大科二值").click();
    await page.locator(".ant-table-row", { hasText: "S36大科夜班二值" }).waitFor({ timeout: 10000 });
    // Wait past Tier-3's 750ms delay and confirm Tier-2 rows were NOT overwritten by stale Tier-3
    await page.waitForTimeout(950);
    const tier2Visible = await page.locator(".ant-table-row", { hasText: "S36大科夜班二值" }).isVisible();
    const tier3Leaked = await page.locator(".ant-table-row", { hasText: "S36院区总值三值" }).count();
    check(
      delayedTier3Fired && tier2Visible && tier3Leaked === 0,
      `P2-03: OncallLedger async race guard discards slow stale Tier-3 response (fired=${delayedTier3Fired}, tier2=${tier2Visible}, tier3Leaked=${tier3Leaked})`,
    );
  } finally {
    await page.unroute(oncallRacePattern, oncallRaceHandler);
  }

  // =========================================================================
  // 4. Desktop 1440x900: Call -> Cross-midnight Arrive -> Duplicate Arrive 409 -> Handover -> Excel
  // =========================================================================
  await signInWithToken(page, s36.dept_head_nurse_token, "#/oncall");
  await page.getByRole("tab", { name: "呼叫与事件台账" }).click();
  await page.locator('[data-testid="oncall-events-tab"]').waitFor({ timeout: 10000 });

  // S41: the backfilled cross-midnight event must never sit next to "now". firstDate is the
  // browser's today (UTC on CI), so its next night overlaps the real-time mobile call in
  // section 5 between Shanghai 00:15 and 02:30. Use an OC01 duty >= 2 days after firstDate:
  // its window then starts >= 2 days after Shanghai's today in any browser time zone.
  const dayIndex = (iso) => Date.parse(`${iso}T00:00:00Z`) / 86_400_000;
  const crossDate = schedListRes.data
    .filter((s) => s.staff_id === s36.nurse_staff_id && dayIndex(s.duty_date) - dayIndex(firstDate) >= 2)
    .map((s) => s.duty_date)
    .sort()
    .at(-1);
  assert.ok(crossDate, `S41: an OC01 Tier-2 duty >= 2 days after ${firstDate} is required for the cross-midnight backfill`);

  // Open Call Modal and initiate cross-midnight call at 23:30 on crossDate
  await page.locator('[data-testid="oncall-call-btn"]').click();
  const callModal = page.locator('[data-testid="oncall-call-modal"]');
  await callModal.waitFor({ timeout: 5000 });
  const nextDate = addDaysIso(crossDate, 1);
  await callModal.locator('[data-testid="call-schedule-select"]').click();
  const scheduleOptions = page.locator(".ant-select-dropdown:visible").last();
  await scheduleOptions.waitFor({ timeout: 5000 });
  await scheduleOptions.locator(".ant-select-item-option", { hasText: `${crossDate} · ${s36.nurse_name}` }).first().click();
  await callModal.locator('[data-testid="call-at-input"]').fill(`${crossDate} 23:30`);
  await callModal.locator('[data-testid="call-reason-input"]').fill("S36夜间急诊手术增援");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("已发起听班呼叫并发送私发通知").waitFor({ timeout: 10000 });
  await page.locator(".ant-table-row", { hasText: "已呼叫" }).first().waitFor({ timeout: 10000 });
  check(true, "S36 AC-02/03: on-call event initiated via UI");

  // Arrive cross-midnight at nextDate 00:15 via explicit Backfill toggle (P1-11)
  await page.locator('[data-testid^="event-arrive-btn-"]').first().click();
  const arriveModal = page.locator('[data-testid="oncall-arrive-modal"]');
  await arriveModal.waitFor({ timeout: 5000 });
  check(
    (await arriveModal.locator('[data-testid="arrive-realtime-hint"]').isVisible()) &&
      (await arriveModal.locator('[data-testid="arrive-at-input"]').count()) === 0,
    "P1-11: PC arrive modal defaults to real-time server clock without prefilled datetime input",
  );
  await arriveModal.locator('[data-testid="arrive-backfill-checkbox"]').check();
  await arriveModal.locator('[data-testid="arrive-at-input"]').waitFor({ timeout: 5000 });
  await arriveModal.locator('[data-testid="arrive-at-input"]').fill(`${nextDate} 00:15`);
  await arriveModal.locator('[data-testid="arrive-note-input"]').fill("已到岗接诊");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("签到到岗已记录").waitFor({ timeout: 10000 });
  await page.locator(".ant-table-row", { hasText: "已到岗" }).first().waitFor({ timeout: 10000 });
  check(true, "S36 AC-03: cross-midnight arrival backfilled via explicit Backfill toggle");

  // Verify duplicate arrival with a different Idempotency-Key returns 409 ONCALL_ALREADY_ARRIVED
  const eventsRes = await apiCall(
    "GET",
    `/oncall/events?tier=oncall_tier2&scope_level=department&scope_id=${s36.department_id}`,
    undefined,
    s36.dept_head_nurse_token,
  );
  assert.ok(eventsRes.ok && eventsRes.data.length === 1, "expected 1 Tier-2 event");
  const ev1 = eventsRes.data[0];
  const dupArrive = await apiCall(
    "POST",
    `/oncall/events/${ev1.id}/arrive`,
    { arrived_at: `${nextDate}T00:20:00+08:00`, arrival_note: "重复签到" },
    s36.dept_head_nurse_token,
  );
  check(
    dupArrive.status === 409 && dupArrive.data?.code === "ONCALL_ALREADY_ARRIVED",
    `S36 AC-03: duplicate arrival rejected with 409 ONCALL_ALREADY_ARRIVED (got ${dupArrive.status} ${dupArrive.data?.code})`,
  );

  // Handover cross-midnight at nextDate 02:30 via explicit Backfill toggle -> 135 min on crossDate
  await page.locator('[data-testid^="event-handover-btn-"]').first().click();
  const handoverModal = page.locator('[data-testid="oncall-handover-modal"]');
  await handoverModal.waitFor({ timeout: 5000 });
  check(
    (await handoverModal.locator('[data-testid="handover-realtime-hint"]').isVisible()) &&
      (await handoverModal.locator('[data-testid="handover-at-input"]').count()) === 0,
    "P1-11: PC handover modal defaults to real-time server clock without prefilled datetime input",
  );
  await handoverModal.locator('[data-testid="handover-backfill-checkbox"]').check();
  await handoverModal.locator('[data-testid="handover-at-input"]').waitFor({ timeout: 5000 });
  await handoverModal.locator('[data-testid="handover-at-input"]').fill(`${nextDate} 02:30`);
  await handoverModal.locator('[data-testid="handover-note-input"]').fill("手术结束交接完成");
  await page.locator(".ant-modal-footer button.ant-btn-primary").click();
  await page.getByText("交接完成，实到 135 分钟").waitFor({ timeout: 10000 });
  await page.locator(".ant-table-row", { hasText: "135 分钟" }).first().waitFor({ timeout: 10000 });
  check(true, "S36 AC-02/03: cross-midnight handover computes exact 135 actual_on_duty_minutes on original duty_date");

  // P1-11: Verify PC manager default real-time arrive & handover submit null timestamps (never +15/+90min)
  const pcRealtimeStaffId =
    schedListRes.data.find((s) => s.staff_id !== s36.nurse_staff_id)?.staff_id ?? s36.nurse_staff_id;
  const pcNowUtc = new Date();
  const pcCalledShanghai = new Date(pcNowUtc.getTime() + 8 * 3600_000 - 2 * 60_000);
  const pcPad2 = (n) => String(n).padStart(2, "0");
  const pcDutyDate = `${pcCalledShanghai.getUTCFullYear()}-${pcPad2(pcCalledShanghai.getUTCMonth() + 1)}-${pcPad2(pcCalledShanghai.getUTCDate())}`;
  const pcCalledAtIso = `${pcDutyDate}T${pcPad2(pcCalledShanghai.getUTCHours())}:${pcPad2(pcCalledShanghai.getUTCMinutes())}:${pcPad2(pcCalledShanghai.getUTCSeconds())}+08:00`;

  const pcDefRes = await apiCall(
    "POST",
    "/oncall/definitions",
    {
      tier: "oncall_tier2",
      scope_level: "department",
      scope_id: s36.department_id,
      name: "S36PC实时二值",
      shift_code: "PC实",
      default_segments: [{ start: "00:00", end: "00:00", day_offset: 0 }],
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(pcDefRes.ok, `create PC realtime def: ${pcDefRes.status}`);
  const pcRotRes = await apiCall(
    "PUT",
    `/oncall/definitions/${pcDefRes.data.id}/rotation`,
    {
      expected_version: pcDefRes.data.version,
      members: [{ staff_id: pcRealtimeStaffId, sort_order: 0 }],
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(pcRotRes.ok, `set PC realtime rotation: ${pcRotRes.status}`);
  const pcSchedRes = await apiCall(
    "POST",
    "/oncall/schedules",
    {
      definition_id: pcDefRes.data.id,
      duty_date: pcDutyDate,
      staff_id: pcRealtimeStaffId,
      segments: [{ start: "00:00", end: "00:00", day_offset: 0 }],
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(pcSchedRes.ok, `create PC realtime sched: ${pcSchedRes.status}`);
  const pcPubRes = await apiCall(
    "POST",
    "/oncall/schedules/publish",
    {
      tier: "oncall_tier2",
      scope_level: "department",
      scope_id: s36.department_id,
      date_from: pcDutyDate,
      date_to: pcDutyDate,
      definition_id: pcDefRes.data.id,
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(pcPubRes.ok, `publish PC realtime sched: ${pcPubRes.status}`);
  const pcCallRes = await apiCall(
    "POST",
    "/oncall/events",
    {
      source_kind: "tiered_oncall_schedule",
      source_schedule_entry_id: pcSchedRes.data.id,
      called_at: pcCalledAtIso,
      call_reason: "PC实时签到验收",
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(pcCallRes.ok, `create PC realtime call: ${pcCallRes.status}`);
  const pcEvId = pcCallRes.data.id;

  let pcArrivePayload = null;
  let pcHandoverPayload = null;
  const onPcRealtimeReq = (req) => {
    if (req.method() !== "POST") return;
    if (req.url().endsWith(`/oncall/events/${pcEvId}/arrive`)) {
      pcArrivePayload = req.postDataJSON();
    } else if (req.url().endsWith(`/oncall/events/${pcEvId}/handover`)) {
      pcHandoverPayload = req.postDataJSON();
    }
  };
  page.on("request", onPcRealtimeReq);
  try {
    await page.getByRole("button", { name: /刷\s*新/ }).click();
    await page.locator(`[data-testid="event-arrive-btn-${pcEvId}"]`).waitFor({ timeout: 10000 });
    await page.locator(`[data-testid="event-arrive-btn-${pcEvId}"]`).click();
    await arriveModal.waitFor({ timeout: 5000 });
    await arriveModal.locator('[data-testid="arrive-note-input"]').fill("PC实时签到");
    await Promise.all([
      page.waitForResponse(
        (res) =>
          res.request().method() === "POST" &&
          res.url().endsWith(`/oncall/events/${pcEvId}/arrive`) &&
          res.ok(),
      ),
      page.locator(".ant-modal-footer button.ant-btn-primary").click(),
    ]);

    await page.locator(`[data-testid="event-handover-btn-${pcEvId}"]`).waitFor({ timeout: 10000 });
    await page.locator(`[data-testid="event-handover-btn-${pcEvId}"]`).click();
    await handoverModal.waitFor({ timeout: 5000 });
    await handoverModal.locator('[data-testid="handover-note-input"]').fill("PC实时交接");
    await Promise.all([
      page.waitForResponse(
        (res) =>
          res.request().method() === "POST" &&
          res.url().endsWith(`/oncall/events/${pcEvId}/handover`) &&
          res.ok(),
      ),
      page.locator(".ant-modal-footer button.ant-btn-primary").click(),
    ]);
    await page
      .locator(`[data-testid="event-handover-btn-${pcEvId}"]`)
      .waitFor({ state: "detached", timeout: 10000 });
  } finally {
    page.off("request", onPcRealtimeReq);
  }
  const pcEvAfter = await apiCall(
    "GET",
    `/oncall/events/${pcEvId}`,
    undefined,
    s36.dept_head_nurse_token,
  );
  check(
    pcArrivePayload !== null &&
      pcArrivePayload.arrived_at === null &&
      pcHandoverPayload !== null &&
      pcHandoverPayload.handed_over_at === null &&
      pcEvAfter.ok &&
      pcEvAfter.data.status === "handed_over" &&
      pcEvAfter.data.actual_on_duty_minutes >= 0 &&
      pcEvAfter.data.actual_on_duty_minutes <= 5,
    `P1-11: PC default real-time arrive/handover submits null timestamps (arrived_at=${pcArrivePayload?.arrived_at}, handed_over_at=${pcHandoverPayload?.handed_over_at}, actual=${pcEvAfter.data?.actual_on_duty_minutes}m)`,
  );

  // Export Excel ledger
  const [downloadEv] = await Promise.all([
    page.waitForEvent("download"),
    page.locator('[data-testid="oncall-export-btn"]').click(),
  ]);
  const xlsxPath = path.join(tmpdir(), `s36-export-${Date.now()}.xlsx`);
  await downloadEv.saveAs(xlsxPath);
  const xlsxSize = statSync(xlsxPath).size;
  rmSync(xlsxPath, { force: true });
  check(
    downloadEv.suggestedFilename().endsWith(".xlsx") && xlsxSize > 1000,
    `S36 AC-05/07: event ledger exported as Excel (${downloadEv.suggestedFilename()}, ${xlsxSize} bytes)`,
  );

  // =========================================================================
  // 5. Mobile 390x844: Nurse #/mobile on-call check-in & handover + 0px overflow
  // =========================================================================
  // P1-11: Create a real current-time published Tier-2 shift & call (called_at = now - 2min)
  // so mobile check-in/handover uses real server now() without any fabricated +15/+45min timestamps.
  const nowUtc = new Date();
  const calledShanghai = new Date(nowUtc.getTime() + 8 * 3600_000 - 2 * 60_000);
  const pad2 = (n) => String(n).padStart(2, "0");
  const mobileDutyDate = `${calledShanghai.getUTCFullYear()}-${pad2(calledShanghai.getUTCMonth() + 1)}-${pad2(calledShanghai.getUTCDate())}`;
  const calledAtIso = `${mobileDutyDate}T${pad2(calledShanghai.getUTCHours())}:${pad2(calledShanghai.getUTCMinutes())}:${pad2(calledShanghai.getUTCSeconds())}+08:00`;

  const mobileDefRes = await apiCall(
    "POST",
    "/oncall/definitions",
    {
      tier: "oncall_tier2",
      scope_level: "department",
      scope_id: s36.department_id,
      name: "S36移动端实时二值",
      shift_code: "实二",
      default_segments: [{ start: "00:00", end: "00:00", day_offset: 0 }],
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(mobileDefRes.ok, `create mobile realtime def: ${mobileDefRes.status}`);
  const mobileRotRes = await apiCall(
    "PUT",
    `/oncall/definitions/${mobileDefRes.data.id}/rotation`,
    {
      expected_version: mobileDefRes.data.version,
      members: [{ staff_id: s36.nurse_staff_id, sort_order: 0 }],
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(mobileRotRes.ok, `set mobile realtime rotation: ${mobileRotRes.status}`);
  const mobileSchedRes = await apiCall(
    "POST",
    "/oncall/schedules",
    {
      definition_id: mobileDefRes.data.id,
      duty_date: mobileDutyDate,
      staff_id: s36.nurse_staff_id,
      segments: [{ start: "00:00", end: "00:00", day_offset: 0 }],
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(mobileSchedRes.ok, `create mobile realtime sched: ${mobileSchedRes.status}`);
  const mobilePubRes = await apiCall(
    "POST",
    "/oncall/schedules/publish",
    {
      tier: "oncall_tier2",
      scope_level: "department",
      scope_id: s36.department_id,
      date_from: mobileDutyDate,
      date_to: mobileDutyDate,
      definition_id: mobileDefRes.data.id,
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(mobilePubRes.ok, `publish mobile realtime sched: ${mobilePubRes.status}`);
  const mobileCallRes = await apiCall(
    "POST",
    "/oncall/events",
    {
      source_kind: "tiered_oncall_schedule",
      source_schedule_entry_id: mobileSchedRes.data.id,
      called_at: calledAtIso,
      call_reason: "移动端听班签到验收",
    },
    s36.dept_head_nurse_token,
  );
  assert.ok(mobileCallRes.ok, `create mobile call event: ${mobileCallRes.status}`);
  const mobileEvId = mobileCallRes.data.id;

  await page.setViewportSize({ width: 390, height: 844 });
  await signInWithToken(page, s36.nurse_token, "#/mobile");
  await page.locator('[data-testid="mobile-nav-actions"]').click();
  await page.locator('[data-testid="mobile-oncall-card"]').waitFor({ timeout: 10000 });

  const overflowBefore = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    overflowBefore <= 1,
    `S36 AC-08: #/mobile on-call card has 0px horizontal overflow at 390px (delta=${overflowBefore}px)`,
  );

  await page.locator('[data-testid="mobile-oncall-arrive-btn"]').first().click();
  await page.getByText("听班签到到岗成功").waitFor({ timeout: 10000 });
  await page.locator('[data-testid="mobile-oncall-handover-btn"]').first().waitFor({ timeout: 10000 });
  check(true, "S36 AC-07/08: nurse completes one-click on-call arrival on 390px #/mobile");

  await page.locator('[data-testid="mobile-oncall-handover-btn"]').first().click();
  await page.getByText(/交接完成，实到 \d+ 分钟/).waitFor({ timeout: 10000 });
  const mobileEvAfter = await apiCall(
    "GET",
    `/oncall/events/${mobileEvId}`,
    undefined,
    s36.dept_head_nurse_token,
  );
  check(
    mobileEvAfter.ok &&
      mobileEvAfter.data.status === "handed_over" &&
      mobileEvAfter.data.actual_on_duty_minutes >= 0 &&
      mobileEvAfter.data.actual_on_duty_minutes <= 5,
    `P1-11: mobile real-time handover records actual elapsed minutes (${mobileEvAfter.data?.actual_on_duty_minutes}), never fabricated 45 min`,
  );
  const overflowAfter = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  check(
    overflowAfter <= 1,
    `S36 AC-08: #/mobile stays 0px horizontal overflow after handover (delta=${overflowAfter}px)`,
  );

  // Restore desktop viewport for any subsequent checks
  await page.setViewportSize({ width: 1440, height: 900 });
  return checks;
}

const isMain =
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isMain) {
  await runBrowserAcceptance(verifyS36TieredOncallLedger, { withWorker: false });
}
