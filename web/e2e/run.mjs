// Browser verification of the workbench (S08 AC-20, AC-21; constitution section 5 item 3).
//
// Starts a throwaway database (tools/dev/e2e_env.py), the API serving web/dist and a
// worker, then drives the local Chrome headless through the main flow. Fails on any
// console error, page error or unexpected failed request. Cleans everything up.
//
//   npm run build && npm run e2e

import { spawn, spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdirSync, rmSync, statSync } from "node:fs";
import { createServer } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { verifyShiftDayOffset } from "./shift-day-offset.mjs";
import { confirmAssistantMessage, verifyAiPrivacyPreview } from "./ai-privacy-preview.mjs";
import { verifyGrid200 } from "./grid-200.mjs";
import { verifyFixtureOutput } from "./fixture-output.mjs";
import { verifySelectorFidelity } from "./selector-fidelity.mjs";
import { verifyHolidayStale } from "./holiday-stale.mjs";
import { verifyUnsavedNavigation } from "./unsaved-navigation.mjs";
import { verifyPrintExport } from "./print-export.mjs";
import { runAbsenceSuite } from "./absence-workbench.mjs";
import { verifyS24Usability } from "./s24-usability.mjs";
import { verifyAuroraWorkbench } from "./aurora-workbench.mjs";
import { verifyS31WeeklyApproval } from "./s31-weekly-approval.mjs";
import { verifyS32JointSolveDrawer } from "./s32-joint-solve-drawer.mjs";
import { verifyS33FortnightSplitPublish } from "./s33-fortnight-split-publish.mjs";
import { verifyS34BatchEditDashboard } from "./s34-batch-edit-dashboard.mjs";
import { verifyS35RequestsMobileH5 } from "./s35-requests-mobile-h5.mjs";
import { verifyS36TieredOncallLedger } from "./s36-tiered-oncall-ledger.mjs";
import { verifyS37HoursCompNightAllowance } from "./s37-hours-comp-night-allowance.mjs";
import { verifyS38OrgReportsHospitalInterfaces } from "./s38-org-reports-hospital-interfaces.mjs";
import { verifyS39ProcurementAcceptanceEvidence } from "./s39-procurement-acceptance-evidence.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");
const out = path.join(here, "out");
const dist = path.resolve(here, "..", "dist");
const chrome = process.env.CHROME_PATH ?? "C:/Program Files/Google/Chrome/Application/chrome.exe";
const appData = process.env.APPDATA ?? "";
const localAppData = process.env.LOCALAPPDATA ?? "";
const uvGuess = path.join(appData, "Python", "Python311", "Scripts", "uv.exe");
const uv = process.env.NSCHED_UV ?? (existsSync(uvGuess) ? uvGuess : "uv");
const env = {
  ...process.env,
  UV_PROJECT_ENVIRONMENT: process.env.UV_PROJECT_ENVIRONMENT ?? path.join(localAppData, "nsched", "venv-api"),
  PYTHONUTF8: "1",
  // Isolated synthetic test key, never a developer/production key.
  NSCHED_PRIVACY_ACTIVE_KEY_ID: "browser-test",
  NSCHED_PRIVACY_KEYS_JSON: JSON.stringify({ "browser-test": randomBytes(32).toString("base64") }),
};

const children = [];
const results = [];
let step = "start";

function log(message) {
  console.log(`  ${message}`);
}

function check(condition, message) {
  if (!condition) throw new Error(`[${step}] ${message}`);
  results.push(`ok  ${step}: ${message}`);
}

function freePort() {
  return new Promise((resolve) => {
    const server = createServer();
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

function start(args, extraEnv = {}, captureStdout = false) {
  const child = spawn(uv, ["run", "--project", "api", ...args], {
    cwd: repo,
    env: { ...env, ...extraEnv },
    // Only the environment's first line is a protocol; API/worker output is not.
    stdio: ["pipe", captureStdout ? "pipe" : "ignore", "pipe"],
  });
  children.push(child);
  child.stderr.on("data", (d) => process.env.E2E_VERBOSE && process.stderr.write(d));
  return child;
}

function firstLine(child) {
  return new Promise((resolve, reject) => {
    let buffer = "";
    child.stdout.on("data", (d) => {
      buffer += d.toString("utf8");
      const nl = buffer.indexOf("\n");
      if (nl >= 0) resolve(buffer.slice(0, nl));
    });
    child.on("exit", (code) => reject(new Error(`environment exited early (${code})`)));
  });
}

async function waitFor(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(url);
      if (resp.status) return;
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error(`timeout waiting for ${url}`);
}

function killTree(child) {
  if (child.exitCode !== null) return;
  if (process.platform === "win32") spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"]);
  else child.kill("SIGTERM");
}

const btn = (page, name) =>
  page.getByRole("button", { name: new RegExp(name.split("").join("\\s*")) });

// Wait until an element has no running animations and keeps the same position for
// consecutive frames, so a click lands where the element finally rests (as in
// selector-fidelity.mjs).
async function settle(locator, what) {
  const still = await locator.evaluate(async (element) => {
    await Promise.all(element.getAnimations({ subtree: true }).map((a) => a.finished.catch(() => undefined)));
    const frame = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    let last = JSON.stringify(element.getBoundingClientRect());
    for (let i = 0; i < 30; i += 1) {
      await frame();
      const now = JSON.stringify(element.getBoundingClientRect());
      if (now === last) return true;
      last = now;
    }
    return false;
  });
  if (!still) throw new Error(`${what} kept moving and never settled`);
}

async function pickOption(page, combo, text) {
  // Scrolling while the dropdown is still positioning can move the option away from a
  // pending click; an ignored click then fails much later with a misleading message.
  await combo.scrollIntoViewIfNeeded();
  await settle(combo, "select field");
  await combo.click();
  const dropdown = page.locator(".ant-select-dropdown:visible").last();
  await dropdown.waitFor();
  const option = dropdown.locator(".ant-select-item-option", { hasText: text }).first();
  await option.scrollIntoViewIfNeeded();
  await settle(dropdown, "select dropdown");
  await settle(option, `select option “${text}”`);
  const wasSelected = await option.evaluate((element) => element.classList.contains("ant-select-item-option-selected"));
  await option.click();
  // One click, no retry. A single select closes once the click registered; a multiple
  // select stays open and must show the option toggled.
  const state = wasSelected ? ":not(.ant-select-item-option-selected)" : ".ant-select-item-option-selected";
  await Promise.any([
    page.locator(`.ant-select-dropdown:visible .ant-select-item-option${state}`, { hasText: text }).first().waitFor({ timeout: 3000 }),
    page.locator(".ant-select-dropdown:visible").first().waitFor({ state: "hidden", timeout: 3000 }),
  ]).catch(() => {
    throw new Error(`select option “${text}” was clicked but the choice did not take effect`);
  });
  // Multiple selects keep their dropdown open. Tab would toggle the highlighted option,
  // so close it by clicking a neutral spot (the modal title, or the page header).
  if (await page.locator(".ant-select-dropdown:visible").count()) {
    const title = page.locator(".ant-modal-title:visible");
    if (await title.count()) await title.first().click();
    else await page.locator(".app-title").click();
    await page.locator(".ant-select-dropdown:visible").first().waitFor({ state: "hidden" }).catch(() => undefined);
  }
}

async function main() {
  if (!existsSync(path.join(dist, "index.html"))) throw new Error("web/dist missing: run npm run build first");
  rmSync(out, { recursive: true, force: true });
  mkdirSync(out, { recursive: true });

  step = "environment";
  const envProc = start(["python", "tools/dev/e2e_env.py", out], {}, true);
  const info = JSON.parse(await firstLine(envProc));
  const port = await freePort();
  const baseUrl = `http://127.0.0.1:${port}`;
  start(["uvicorn", "nsched_api.app:create_app", "--factory", "--host", "127.0.0.1", "--port", String(port)], {
    NSCHED_DATABASE_DSN: info.dsn,
    NSCHED_WEB_DIST: dist,
    NSCHED_BRIDGE_URL: "fake", // scripted assistant, no model (S05-Q13)
  });
  start(["python", "-m", "nsched_api.worker"], { NSCHED_DATABASE_DSN: info.dsn });
  await waitFor(`${baseUrl}/api/v1/me`, 60000);
  log(`API on ${baseUrl}`);

  step = "fixture-output";
  for (const description of await verifyFixtureOutput({ baseUrl, wardId: info.ward, token: info.head_nurse_token })) {
    check(true, description);
  }

  const browser = await chromium.launch({ executablePath: chrome, headless: true });
  const consoleErrors = [];
  const failedRequests = [];
  const expectedFailures = [];
  const expectedConsole = [];
  const validateTimings = [];
  const watch = (page) => {
    page.on("console", (msg) => {
      // Chrome logs every 4xx; deliberately provoked ones (expectedConsole) are allowed once each.
      const expected = expectedConsole.findIndex((code) => msg.text().includes(`status of ${code}`));
      if (expected >= 0) {
        expectedConsole.splice(expected, 1);
        return;
      }
      if (msg.type() === "error" || (msg.type() === "warning" && /antd|React/.test(msg.text()))) {
        consoleErrors.push(`${msg.type()}: ${msg.text()}`);
      }
    });
    page.on("pageerror", (err) => consoleErrors.push(`pageerror: ${err.message}`));
    page.on("requestfailed", (req) => failedRequests.push(`${req.method()} ${req.url()} ${req.failure()?.errorText}`));
    page.on("response", (resp) => {
      if (resp.status() < 400) return;
      const key = `${resp.status()} ${new URL(resp.url()).pathname}`;
      const i = expectedFailures.findIndex((e) => key.startsWith(e));
      if (i >= 0) expectedFailures.splice(i, 1);
      else failedRequests.push(key);
    });
    page.on("requestfinished", (req) => {
      if (req.url().includes("/rosters/validate")) {
        const t = req.timing();
        if (t.responseEnd > 0) validateTimings.push(t.responseEnd);
      }
    });
  };

  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
    const page = await context.newPage();
    watch(page);

    // -- login ---------------------------------------------------------------------------
    step = "login";
    await page.goto(baseUrl);
    await page.getByPlaceholder("nst_...").fill("nst_not_a_real_token");
    expectedFailures.push("401 /api/v1/me");
    expectedConsole.push("401");
    await btn(page, "登录").click();
    await page.getByText("令牌无效或已过期").waitFor();
    check(true, "invalid token is rejected with a message");
    await page.getByPlaceholder("nst_...").fill(info.head_nurse_token);
    await btn(page, "登录").click();
    await page.getByText("排班工作台").first().waitFor();
    check(true, "head nurse signs in");

    // -- period ---------------------------------------------------------------------------
    step = "period";
    await btn(page, "新建周期").click();
    const range = page.locator(".ant-modal .ant-picker-range input");
    await range.nth(0).click();
    await range.nth(0).fill("2026-12-07");
    await range.nth(0).press("Enter");
    await range.nth(1).fill("2026-12-20");
    await range.nth(1).press("Enter");
    await btn(page, "创建").click();
    await page.getByText("已创建排班周期").waitFor();
    check(true, "period created");

    // -- requests -------------------------------------------------------------------------
    step = "requests";
    await page.goto(`${baseUrl}/#/requests`);
    await pickOption(page, page.getByRole("combobox", { name: "人员" }), "合成护士03");
    const dates = page.locator(".request-form .ant-picker-range input");
    await dates.nth(0).click();
    await dates.nth(0).fill("2026-12-10");
    await dates.nth(0).press("Enter");
    await dates.nth(1).fill("2026-12-11");
    await dates.nth(1).press("Enter");
    await btn(page, "添加").click();
    await page.getByText("已记录").waitFor();
    await page.locator(".ant-table-row", { hasText: "合成护士03" }).waitFor();
    check(true, "leave recorded and listed");

    // -- generate -------------------------------------------------------------------------
    step = "generate";
    await page.goto(`${baseUrl}/#/workbench`);
    await btn(page, "生成班表").click();
    await page.getByText(/排队中|生成中/).first().waitFor();
    check(true, "progress is shown while generating");
    await page.getByText("已生成合规班表", { exact: false }).first().waitFor({ timeout: 90000 });
    await page.locator(".grid-cell").first().waitFor();
    const renderedRows = await page.locator(".grid-row").count();
    check(renderedRows > 0 && renderedRows < 30, `grid renders only visible rows (${renderedRows} of 30)`);
    const leaveCell = page.locator('[data-cell$="|2026-12-10"]').filter({ hasText: /./ });
    check((await leaveCell.count()) > 0, "grid has cells for every day");
    await page.screenshot({ path: path.join(out, "workbench-generated.png"), fullPage: true });

    // -- edit + instant validation ------------------------------------------------------------
    step = "edit";
    const first = page.locator('[data-cell="S001|2026-12-07"]');
    const original = (await first.innerText()).trim();
    await first.click();
    const target = original === "N" ? "A" : "N";
    await page.locator(".cell-editor .shift-option", { hasText: new RegExp(`^${target} `) }).click();
    await page.locator(".grid-cell.violated").first().waitFor({ timeout: 5000 });
    check(true, `editing S001 to ${target} is flagged by the server`);
    check((await page.locator(".grid-cell.changed").count()) === 1, "the edited cell is marked unsaved");
    await page.getByRole("button", { name: "撤销" }).click();
    await page.waitForFunction(() => document.querySelectorAll(".grid-cell.changed").length === 0);
    check((await first.innerText()).trim() === original, "undo restores the cell");
    await page.getByRole("button", { name: "重做" }).click();
    await page.waitForFunction(() => document.querySelectorAll(".grid-cell.changed").length === 1);
    await page.locator(".grid-cell.violated").first().waitFor();
    await btn(page, "保存").click();
    await page.getByText(/不可发布/).first().waitFor();
    check(true, "a draft with violations saves as not publishable");

    // restore the cell and save a clean version
    await page.locator('[data-cell="S001|2026-12-07"]').click();
    await page.locator(".cell-editor .shift-option", { hasText: new RegExp(`^${original} `) }).click();
    await page.waitForFunction(() => document.querySelectorAll(".grid-cell.changed").length === 1);
    await btn(page, "保存").click();
    await page.getByText("已保存为第 3 版").waitFor();
    check(true, "corrected draft saved as version 3");

    // -- lock + regenerate ---------------------------------------------------------------------
    step = "lock";
    await page.getByText("锁定", { exact: true }).click();
    const lockedCell = page.locator('[data-cell="S002|2026-12-09"]');
    const lockedValue = (await lockedCell.innerText()).trim();
    await lockedCell.click();
    await lockedCell.locator(".lock-icon").waitFor();
    await btn(page, "保存").click();
    await page.getByText("已保存为第 4 版").waitFor();
    await btn(page, "重新生成").click();
    await page.getByText("已成为当前班表（第 5 版）").waitFor({ timeout: 90000 });
    await page.locator('[data-cell="S002|2026-12-09"] .lock-icon').waitFor();
    check(
      (await page.locator('[data-cell="S002|2026-12-09"]').innerText()).trim() === lockedValue,
      "the locked cell keeps its shift after regenerating",
    );

    // -- explanation -------------------------------------------------------------------------
    step = "explain";
    await page.getByText("查看依据", { exact: true }).click();
    await page.locator('[data-cell="S003|2026-12-10"]').click();
    const reason = page.locator(".insights .ant-list-item:visible", { hasText: "请假" }).first();
    await reason.waitFor();
    check(true, `leave day explained: ${(await reason.innerText()).trim()}`);
    check((await page.locator(".insights").getByText("来源").count()) > 0, "explanation shows the cell source");

    // -- versions + diff ------------------------------------------------------------------------
    step = "versions";
    await page.getByRole("tab", { name: "版本" }).click();
    await pickOption(page, page.getByRole("combobox", { name: "对比版本" }), "第 1 版");
    await page.getByText(/变化 \d+ 格/).waitFor();
    check((await page.locator(".grid-cell.diffed").count()) > 0, "changed cells are highlighted");

    // -- statistics + quality -------------------------------------------------------------------
    step = "statistics";
    await page.getByRole("tab", { name: "统计" }).click();
    await page.getByText("统计范围").waitFor();
    check((await page.locator(".insights .ant-table-row:visible").count()) > 0, "per-person statistics shown");
    await page.getByRole("tab", { name: "质量" }).click();
    await page.getByText("覆盖要求满足").waitFor();
    check(true, "quality report shown");

    // -- export + print ---------------------------------------------------------------------
    step = "export";
    const [download] = await Promise.all([page.waitForEvent("download"), btn(page, "导出 Excel").click()]);
    const saved = path.join(out, download.suggestedFilename());
    await download.saveAs(saved);
    check(download.suggestedFilename().includes("草案") && statSync(saved).size > 1000, `Excel downloaded (${download.suggestedFilename()})`);
    const [popup] = await Promise.all([page.waitForEvent("popup"), btn(page, "打印").click()]);
    watch(popup);
    await popup.locator(".print-table tbody tr").first().waitFor();
    check((await popup.locator(".watermark").innerText()).includes("草案"), "print view carries the draft watermark");
    check((await popup.locator(".print-table tbody tr").count()) === 30, "print view lists every person");
    await popup.screenshot({ path: path.join(out, "print.png") });
    await popup.close();

    // -- configuration pages -------------------------------------------------------------------
    step = "config";
    await page.goto(`${baseUrl}/#/rules`);
    for (const group of ["安全覆盖", "休息与工时", "公平与意愿"]) await page.getByText(new RegExp(`^${group}（`)).waitFor();
    check(true, "rules grouped as in PRD F2");
    await page.goto(`${baseUrl}/#/shifts`);
    await page.getByText("大夜班").first().waitFor();
    await page.goto(`${baseUrl}/#/staff`);
    await page.locator(".ant-table-row").first().waitFor();
    await page.locator('input[type="file"]').setInputFiles(info.fixtures.import_bad);
    await page.getByText(/有 \d+ 处错误/).waitFor();
    check(true, "import preview lists row errors");
    await page.locator('input[type="file"]').setInputFiles(info.fixtures.import_good);
    await page.getByText(/新增 2 人/).waitFor();
    await btn(page, "确认导入").click();
    await page.getByText("导入完成：新增 2 人").waitFor();
    await page.getByText("导入乙").waitFor();
    check(true, "import commits after a clean preview");
    await page.goto(`${baseUrl}/#/workbench`);
    await page.getByText("规则、人员、请假或节假日已变化").waitFor();
    await page.locator(".grid-scroll").evaluate((el) => el.scrollTo(0, el.scrollHeight));
    const newRow = page.locator(".grid-row", { has: page.locator(".grid-name", { hasText: "导入乙" }) });
    await newRow.waitFor();
    await page.waitForFunction(() => document.querySelectorAll(".grid-row .grid-cell.violated").length > 0);
    check((await newRow.locator(".grid-cell.violated").count()) === 14, "staff added after generation show as empty, flagged rows");

    // -- shift editor (S15) ------------------------------------------------------------------------
    step = "shift-editor";
    await page.goto(`${baseUrl}/#/shifts`);
    const shiftModal = page.locator(".shift-editor");
    const setTime = async (label, value) => {
      const input = shiftModal.getByRole("textbox", { name: label });
      await input.click();
      await input.fill(value);
      await input.press("Enter");
    };
    await btn(page, "新增班种").click();
    await shiftModal.getByRole("textbox", { name: "班种代码" }).fill("两头");
    await shiftModal.getByRole("textbox", { name: "班种名称" }).fill("两头班");
    await setTime("时段1结束", "12:00");
    await shiftModal.getByText("再加一个时段").click();
    check(Number(await shiftModal.getByRole("spinbutton", { name: "计入工时" }).inputValue()) === 8, "paid hours follow the segments (4 + 4)");
    await btn(page, "保存").click();
    await page.getByText("班种已保存").waitFor();
    await page.locator(".ant-table-row", { hasText: "08:00–12:00，16:00–20:00" }).waitFor();
    check(true, "split shift added");

    await btn(page, "新增班种").click();
    await shiftModal.getByRole("textbox", { name: "班种代码" }).fill("长夜");
    await shiftModal.getByRole("textbox", { name: "班种名称" }).fill("长夜班");
    await setTime("时段1开始", "20:00");
    await setTime("时段1结束", "08:00");
    check(Number(await shiftModal.getByRole("spinbutton", { name: "计入工时" }).inputValue()) === 12, "a shift across midnight counts 12 hours");
    await btn(page, "保存").click();
    await page.locator(".ant-table-row", { hasText: "20:00–08:00" }).waitFor();
    check(true, "overnight shift added");

    await page.getByRole("button", { name: "修改 两头" }).click();
    await shiftModal.getByRole("textbox", { name: "班种名称" }).fill("两头班（上午下午）");
    await btn(page, "保存").click();
    await page.locator(".ant-table-row", { hasText: "两头班（上午下午）" }).waitFor();
    check(true, "shift renamed");

    for (const description of await verifyShiftDayOffset({ page, baseUrl, wardId: info.ward, token: info.head_nurse_token })) {
      check(true, description);
    }

    expectedFailures.push("422 /api/v1/wards/");
    expectedConsole.push("422");
    await btn(page, "新增班种").click();
    await shiftModal.getByRole("textbox", { name: "班种代码" }).fill("坏");
    await shiftModal.getByRole("textbox", { name: "班种名称" }).fill("坏班");
    await setTime("时段1结束", "08:00");
    await btn(page, "保存").click();
    await shiftModal.getByText("时段的开始和结束时间不能相同").waitFor();
    check(true, "server errors appear under the field, in Chinese");
    await btn(page, "取消").click();

    await page.getByRole("button", { name: "停用 长夜" }).click();
    await btn(page, "停用").last().click();
    await page.getByText("已停用").first().waitFor();
    await page.locator(".ant-table-row", { hasText: "长夜班" }).waitFor({ state: "detached" });
    check(true, "unused shift archived");

    expectedFailures.push("409 /api/v1/wards/");
    expectedConsole.push("409");
    await page.getByRole("button", { name: "停用 N" }).click();
    await btn(page, "停用").last().click();
    await page.locator(".ant-modal-confirm-error").first().waitFor();
    await page.waitForTimeout(500);
    const errorDialogs = await page.locator(".ant-modal-confirm-error:visible").count();
    check(errorDialogs === 1, `exactly one error dialog (${errorDialogs})`);
    await page.locator(".ant-modal-confirm .ant-list-item", { hasText: "大夜班" }).first().waitFor();
    check(true, "archiving a shift used by rules is refused, naming the rules");
    await btn(page, "知道了").click();

    // -- rule editor (S13) ------------------------------------------------------------------------
    step = "rule-editor";
    await page.goto(`${baseUrl}/#/rules`);
    await page.getByText(/^安全覆盖（/).waitFor();
    const editor = page.locator(".rule-editor");
    await btn(page, "新增规则").click();
    await page.locator(".rule-type-card", { hasText: "每班人数" }).click();
    await editor.getByRole("textbox", { name: "规则名称" }).fill("周末白班至少 2 人");
    await pickOption(page, editor.getByRole("combobox", { name: "班种" }).first(), "A 白班");
    await editor.getByText("每周几", { exact: true }).click();
    await editor.getByText("周六", { exact: true }).click();
    await editor.getByText("周日", { exact: true }).click();
    await editor.getByRole("spinbutton", { name: "至少" }).fill("2");
    await editor.getByText("每周六、日 白班 至少 2 人").waitFor();
    check(true, "server describes the rule while editing");
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.getByText("规则已保存为新版本").waitFor();
    await page.locator(".ant-table-row", { hasText: "周末白班至少 2 人" }).waitFor();
    check(true, "coverage rule added through the form");

    // Monthly nth weekday (rule coverage G3): the first Monday of every month.
    await btn(page, "新增规则").click();
    await page.locator(".rule-type-card", { hasText: "每班人数" }).click();
    await editor.getByRole("textbox", { name: "规则名称" }).fill("每月第一个周一白班至少 1 人");
    await pickOption(page, editor.getByRole("combobox", { name: "班种" }).first(), "A 白班");
    await editor.getByText("每月第 N 个星期几", { exact: true }).click();
    await pickOption(
      page,
      editor.getByRole("combobox", { name: "每月第 N 个星期几" }),
      "第一个周一",
    );
    await editor.getByRole("spinbutton", { name: "至少" }).fill("1");
    await editor.getByText("每月第一个周一 白班 至少 1 人").waitFor();
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.locator(".ant-table-row", { hasText: "每月第一个周一白班至少 1 人" }).waitFor();
    const nthWeekdayRules = await (
      await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, { headers: { Authorization: `Bearer ${info.head_nurse_token}` } })
    ).json();
    const nthWeekday = nthWeekdayRules.rules.find((r) => r.rule.business_label === "每月第一个周一白班至少 1 人");
    check(
      nthWeekday?.rule.params.dates?.monthly_nth_weekdays?.[0]?.ordinal === 1 &&
        nthWeekday?.rule.params.dates?.monthly_nth_weekdays?.[0]?.weekday === 0,
      "monthly first Monday rule added through the form with structured parameters",
    );
    const originalNthWeekday = structuredClone(nthWeekday);

    // Preserve a compound selector even when weekdays would otherwise become the visible mode.
    const rangeStart = new Date();
    const rangeEnd = new Date(rangeStart);
    rangeEnd.setDate(rangeEnd.getDate() + 27);
    const localIso = (value) =>
      [value.getFullYear(), value.getMonth() + 1, value.getDate()]
        .map((part, index) => String(part).padStart(index ? 2 : 4, "0"))
        .join("-");
    const preservedRange = {
      start: localIso(rangeStart),
      end: localIso(rangeEnd),
    };
    const compoundPut = await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, {
      method: "PUT",
      headers: {
        Authorization: `Bearer ${info.head_nurse_token}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify({
        expected_version: nthWeekdayRules.version,
        rules: nthWeekdayRules.rules.map((entry) => ({
          rule:
            entry.rule.id === nthWeekday.rule.id
              ? {
                  ...entry.rule,
                  params: {
                    ...entry.rule.params,
                    dates: {
                      ...entry.rule.params.dates,
                      weekdays: [0],
                      range: preservedRange,
                    },
                  },
                }
              : entry.rule,
          meta: entry.meta,
        })),
        note: "浏览器复合日期选择器测试准备",
      }),
    });
    check(compoundPut.status === 201, "compound monthly date selector prepared through the API");
    await page.reload();
    await page.getByRole("button", { name: "修改 每月第一个周一白班至少 1 人" }).click();
    await pickOption(
      page,
      editor.getByRole("combobox", { name: "每月第 N 个星期几" }),
      "第二个周二",
    );
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.getByText("规则已保存为新版本").waitFor();
    const editedNthWeekdayRules = await (
      await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, {
        headers: { Authorization: `Bearer ${info.head_nurse_token}` },
      })
    ).json();
    const editedNthWeekday = editedNthWeekdayRules.rules.find(
      (r) => r.rule.id === nthWeekday.rule.id,
    );
    check(
      editedNthWeekday?.rule.params.dates?.range?.start === preservedRange.start &&
        editedNthWeekday?.rule.params.dates?.range?.end === preservedRange.end &&
        editedNthWeekday?.rule.params.dates?.weekdays?.length === 1 &&
        editedNthWeekday?.rule.params.dates?.weekdays?.[0] === 0 &&
        editedNthWeekday?.rule.params.dates?.monthly_nth_weekdays?.some(
          (item) => item.ordinal === 2 && item.weekday === 1,
        ),
      "editing a monthly condition preserves compound weekdays and date range",
    );
    const cleanupPut = await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, {
      method: "PUT",
      headers: {
        Authorization: `Bearer ${info.head_nurse_token}`,
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify({
        expected_version: editedNthWeekdayRules.version,
        rules: editedNthWeekdayRules.rules.map((entry) =>
          entry.rule.id === nthWeekday.rule.id
            ? { rule: originalNthWeekday.rule, meta: originalNthWeekday.meta }
            : { rule: entry.rule, meta: entry.meta },
        ),
        note: "浏览器复合日期选择器测试清理",
      }),
    });
    check(cleanupPut.status === 201, "compound selector test fixture cleaned up");
    const cleanedNthWeekdayRules = await (
      await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, {
        headers: { Authorization: `Bearer ${info.head_nurse_token}` },
      })
    ).json();
    const cleanedNthWeekday = cleanedNthWeekdayRules.rules.find(
      (r) => r.rule.id === nthWeekday.rule.id,
    );
    check(
      JSON.stringify(cleanedNthWeekday?.rule.params.dates) ===
        JSON.stringify(originalNthWeekday.rule.params.dates),
      "compound selector fixture restored to its original rule",
    );
    await page.reload();
    await page.getByText(/^安全覆盖（/).waitFor();

    // Working-time limit in hours (rule coverage G1).
    await btn(page, "新增规则").click();
    await page.locator(".rule-type-card", { hasText: "次数与天数上下限" }).click();
    await editor.getByRole("textbox", { name: "规则名称" }).fill("每周工时不超过 48 小时");
    await editor.getByText("工时（小时）").click();
    await editor.getByText("每周（周一至周日）").click();
    await editor.getByRole("spinbutton", { name: "最多" }).fill("48");
    await editor.getByText("所有人 每周工时最多 48 小时").waitFor();
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.locator(".ant-table-row", { hasText: "每周工时不超过 48 小时" }).waitFor();
    const capRules = await (
      await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, { headers: { Authorization: `Bearer ${info.head_nurse_token}` } })
    ).json();
    const cap = capRules.rules.find((r) => r.rule.business_label === "每周工时不超过 48 小时");
    check(cap?.rule.params.basis === "minutes" && cap?.rule.params.max === 48 * 60, "weekly hours cap entered in hours, stored in minutes");

    // Pattern occurrence (rule coverage G2): a complete weekend every month.
    await btn(page, "新增规则").click();
    await page.locator(".rule-type-card", { hasText: "周期内至少出现一次连续模式" }).click();
    await editor.getByRole("textbox", { name: "规则名称" }).fill("每月至少一个完整周末休息");
    await editor.getByText("第 1 天", { exact: true }).waitFor();
    await editor.getByText("第 2 天", { exact: true }).waitFor();
    await editor.getByText("任意连续若干天", { exact: true }).click();
    await editor.getByRole("spinbutton", { name: "连续天数" }).fill("14");
    await editor.getByText(/任意连续 14 天内至少出现 1 次/).waitFor();
    await editor.getByText("每个自然月", { exact: true }).click();
    check(
      (await editor.getByRole("spinbutton", { name: "连续天数" }).inputValue()) === "",
      "pattern editor clears rolling days when switching to a calendar month",
    );
    await editor.getByText("所有人 每月至少出现 1 次：休息类班次 → 休息类班次（从每周六开始）").waitFor();
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.locator(".ant-table-row", { hasText: "每月至少一个完整周末休息" }).waitFor();
    const patternRules = await (
      await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, { headers: { Authorization: `Bearer ${info.head_nurse_token}` } })
    ).json();
    const pattern = patternRules.rules.find((r) => r.rule.business_label === "每月至少一个完整周末休息");
    check(
      pattern?.rule.template === "T13" &&
        pattern?.rule.params.window === "month" &&
        pattern?.rule.params.window_days === undefined &&
        pattern?.rule.params.dates?.weekdays?.[0] === 5 &&
        pattern?.rule.params.steps?.every((s) => s.tags_any?.[0] === "off"),
      "complete-weekend pattern added through the form with structured parameters",
    );

    await btn(page, "新增规则").click();
    await page.locator(".rule-type-card", { hasText: "能上 / 不能上的班" }).click();
    await editor.getByRole("textbox", { name: "规则名称" }).fill("合成护士05 暂不上夜班");
    await pickOption(page, editor.getByRole("combobox", { name: "指定人员" }), "合成护士05");
    await pickOption(page, editor.getByRole("combobox", { name: "班种" }).first(), "N 大夜班");
    await editor.getByText("S005 不能上大夜班").waitFor();
    await editor.locator(".ant-form-item-explain-error", { hasText: "必须注明理由" }).waitFor();
    check(true, "missing reason is flagged by the server before saving");
    expectedFailures.push("422 /api/v1/wards/");
    expectedConsole.push("422");
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.getByText("规则需要补充理由", { exact: false }).first().waitFor();
    await editor.getByRole("textbox", { name: "理由" }).fill("本人申请，暂不上夜班");
    await editor.locator(".ant-form-item-explain-error", { hasText: "必须注明理由" }).waitFor({ state: "detached" });
    // Rule memory (S05 AC-04): quote, privacy and an end date five days out.
    await editor.getByText("来历和有效期").click();
    await editor.getByRole("textbox", { name: "原话" }).fill("05 这个月先别排夜班");
    await editor.getByText("理由涉及隐私").click();
    const soon = new Date(Date.now() + 5 * 864e5);
    const soonText = `${soon.getFullYear()}-${String(soon.getMonth() + 1).padStart(2, "0")}-${String(soon.getDate()).padStart(2, "0")}`;
    const until = editor.getByRole("textbox", { name: "到期日" });
    await until.click();
    await until.fill(soonText);
    await until.press("Enter");
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.getByText("规则已保存为新版本").last().waitFor();
    const memoRow = page.locator(".ant-table-row", { hasText: "合成护士05 暂不上夜班" });
    await memoRow.waitFor();
    check(true, "individual rule saved once a reason is given");
    await memoRow.getByText(`现在 至 ${soonText}`).waitFor();
    await memoRow.getByText("即将到期").waitFor();
    await memoRow.getByText("演示护士长").waitFor();
    await page.getByText(/有 \d+ 项规则需要关注/).waitFor();
    check(true, "rule memory: validity, confirmation and an expiry notice are shown");

    await page.getByRole("button", { name: "修改 周末白班至少 2 人" }).click();
    await editor.getByRole("spinbutton", { name: "至少" }).fill("3");
    await editor.getByText("每周六、日 白班 至少 3 人").waitFor();
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.locator(".ant-table-row", { hasText: "每周六、日 白班 至少 3 人" }).waitFor();
    check(true, "rule edited");

    await page.getByRole("button", { name: "删除 合成护士05 暂不上夜班" }).click();
    await btn(page, "删除").last().click();
    await page.locator(".ant-table-row", { hasText: "合成护士05 暂不上夜班" }).waitFor({ state: "detached" });
    check(true, "rule deleted");

    await btn(page, "版本历史").click();
    const restoreItem = page.locator(".ant-drawer .ant-list-item", { hasText: "新增规则：合成护士05 暂不上夜班" });
    await restoreItem.getByText("恢复为新版本").click();
    await page.getByText(/已把第 \d+ 版恢复为新版本/).waitFor();
    await page.locator(".ant-table-row", { hasText: "合成护士05 暂不上夜班" }).waitFor();
    const restored = await (
      await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, {
        headers: { Authorization: `Bearer ${info.head_nurse_token}` },
      })
    ).json();
    const weekend = restored.rules.find((r) => r.rule.business_label === "周末白班至少 2 人");
    const privateMemoId = restored.rules.find((r) => r.rule.business_label === "合成护士05 暂不上夜班")?.rule.id;
    check(typeof privateMemoId === "string", "restored private rule retains its public identity");
    check(
      weekend?.rule.params.min === 2 && restored.note.startsWith("恢复到第"),
      "restoring an old version brings back its rules as a new version",
    );

    // -- ledgers and statistics (S14) ------------------------------------------------------------
    step = "ledgers";
    const api = async (p) =>
      (await fetch(`${baseUrl}/api/v1/wards/${info.ward}${p}`, { headers: { Authorization: `Bearer ${info.head_nurse_token}` } })).json();
    await page.goto(`${baseUrl}/#/rules`);
    await page.getByRole("button", { name: "修改 夜班次数尽量均衡" }).click();
    await editor.getByRole("textbox", { name: "跨周期台账" }).fill("夜班");
    await editor.getByText("按台账“夜班”跨周期累计", { exact: false }).waitFor();
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.locator(".ant-table-row", { hasText: "按台账“夜班”跨周期累计" }).waitFor();
    check(true, "ledger name set through the rule editor");

    await page.goto(`${baseUrl}/#/statistics`);
    await btn(page, "录入期初值").click();
    const asOf = page.getByRole("textbox", { name: "截至日期" });
    await asOf.click();
    await asOf.fill("2026-11-30");
    await asOf.press("Enter");
    await page.getByRole("spinbutton", { name: "S001 期初次数" }).fill("5");
    await btn(page, "保存").click();
    await page.getByText("期初值已保存").waitFor();
    check(true, "opening balance saved");

    await page.goto(`${baseUrl}/#/workbench`);
    await btn(page, "新建周期").click();
    const range2 = page.locator(".ant-modal .ant-picker-range input");
    await range2.nth(0).click();
    await range2.nth(0).fill("2026-12-21");
    await range2.nth(0).press("Enter");
    await range2.nth(1).fill("2026-12-31");
    await range2.nth(1).press("Enter");
    await btn(page, "创建").click();
    await page.getByText("已创建排班周期").last().waitFor();
    await btn(page, "生成班表").click();
    await page.getByText("已生成合规班表", { exact: false }).first().waitFor({ timeout: 90000 });

    const periods = await api("/periods");
    const p1 = periods.find((p) => p.start_date === "2026-12-07");
    const p2 = periods.find((p) => p.start_date === "2026-12-21");
    const nightsOf = async (p) =>
      (await api(`/periods/${p.id}/rosters/${p.roster_version}`)).cells.S001.filter((c) => c === "N").length;
    const n1 = await nightsOf(p1);
    const jobs = await api(`/periods/${p2.id}/solve-jobs`);
    const input = await api(`/solve-jobs/${jobs[0].id}/input`);
    // the engine sees an identifier for the Chinese ledger name; there is only one ledger
    const [engineLedger] = Object.values(input.problem.history.ledgers);
    check(engineLedger.S001 === 5 + n1, `generation used the ledger: 5 + ${n1} for S001`);

    await page.goto(`${baseUrl}/#/statistics`);
    const n2 = await nightsOf(p2);
    const ledgerCell = page.locator('[data-ledger="夜班|S001"]');
    await ledgerCell.waitFor();
    check(Number((await ledgerCell.innerText()).trim()) === 5 + n1 + n2, `statistics show the running balance (${5 + n1 + n2})`);
    const [statsFile] = await Promise.all([page.waitForEvent("download"), btn(page, "导出 Excel").click()]);
    check(statsFile.suggestedFilename().includes("统计"), `statistics exported (${statsFile.suggestedFilename()})`);

    // -- publishing (S10) ---------------------------------------------------------------------------
    step = "publish";
    await page.goto(`${baseUrl}/#/workbench`);
    await page.locator(".grid-cell").first().waitFor();
    await btn(page, "发布").first().click();
    await page.locator(".ant-modal-confirm").getByRole("button", { name: /发\s*布/ }).click();
    await page.getByText(/已发布第 \d+ 版，需要通知 \d+ 人/).waitFor();
    await page.locator(".status-line .ant-tag", { hasText: "已发布" }).first().waitFor();
    check(await btn(page, "重新生成").isDisabled(), "a published period cannot be regenerated");
    const firstCell = page.locator(".grid-cell").first();
    await firstCell.click();
    const current = (await firstCell.innerText()).trim();
    await page.locator(".cell-editor .shift-option").filter({ hasNotText: new RegExp(`^${current} `) }).first().click();
    expectedFailures.push("422 /api/v1/wards/");
    expectedConsole.push("422");
    await btn(page, "保存").click();
    await page.locator(".ant-modal-confirm", { hasText: "修改了已发布的班次" }).waitFor();
    await page.getByRole("textbox", { name: "解锁理由" }).fill("测试：临时调整");
    await page.locator(".ant-modal-confirm").getByRole("button", { name: /保\s*存/ }).click();
    await page.getByText(/已保存为第 \d+ 版/).first().waitFor();
    await page.locator(".status-line .ant-tag", { hasText: /已发布的是第 \d+ 版/ }).waitFor();
    check(true, "changing published shifts asks for an audited unlock reason");

    // -- history import and patterns (S04) ------------------------------------------------------
    step = "history";
    await page.goto(`${baseUrl}/#/history`);
    await page.locator('input[type="file"]').setInputFiles(info.fixtures.history);
    await page.getByText(/匹配 30 人，将保存为 6 个历史周期/).waitFor();
    check(
      (await page.getByRole("combobox", { name: "写法 白 对应的班种" }).locator("..").locator("..").innerText()).includes("白班"),
      "the unknown spelling 白 is suggested as 白班",
    );
    await btn(page, "确认导入").click();
    await page.getByText(/已导入 30 人、6 个月的历史班表/).waitFor();
    const imported = await api(`/statistics?from=2025-06-01&to=2025-11-30`);
    check(imported.periods.length === 6 && imported.periods.every((p) => p.published), "six published history periods count in statistics");

    const patternItem = (kind) => page.locator(".patterns .ant-list-item", { has: page.locator(".ant-tag", { hasText: kind }) });
    await patternItem("从不同班").first().waitFor();
    await patternItem("固定的回避").first().waitFor();
    check((await patternItem("从不同班").first().innerText()).includes("合成护士05"), "planted never-together pattern found, with names");
    check((await patternItem("固定的回避").first().innerText()).includes("合成护士03"), "planted never-on-Friday pattern found");
    check((await patternItem("固定的回避").first().innerText()).includes("偶然出现的可能性"), "evidence includes the chance of coincidence");

    const rejectedText = await patternItem("固定的回避").first().innerText();
    await patternItem("固定的回避").first().getByRole("button", { name: /忽\s*略/ }).click();
    await page.getByText("已忽略，这条规律不会再提出").waitFor();
    await page.waitForFunction(
      (text) => ![...document.querySelectorAll(".patterns .ant-list-item")].some((el) => el.textContent?.includes(text.slice(0, 20))),
      rejectedText,
    );
    check(true, "a rejected pattern is not raised again");

    await patternItem("从不同班").first().getByRole("button", { name: "采用为规则" }).click();
    const adoptEditor = page.locator(".rule-editor");
    await adoptEditor.getByRole("textbox", { name: "规则名称" }).waitFor();
    check((await adoptEditor.getByRole("textbox", { name: "理由" }).inputValue()).length > 0, "the suggested rule arrives pre-filled, with a reason");
    await page.getByRole("button", { name: "保存为新版本" }).click();
    await page.getByText("规则已保存为新版本").last().waitFor();
    await page.waitForFunction(() => ![...document.querySelectorAll(".patterns .ant-list-item")].some((el) => el.textContent?.includes("从不同班") && el.textContent?.includes("合成护士05")));
    const rulesAfter = await api("/rule-set");
    check(rulesAfter.rules.some((r) => r.rule.template === "T08" && r.rule.business_label.includes("S005")), "adopting saves the rule and retires the pattern");

    // -- AI assistant with the fake bridge (S05 AC-21) ---------------------------------------------
    step = "assistant";
    for (const description of await verifyAiPrivacyPreview({ page, baseUrl })) check(true, description);
    await page.goto(`${baseUrl}/#/assistant`);
    // The preview acceptance already created a conversation and a decided
    // proposal. Exercise the older conversation flow in its own visible session.
    await page.getByRole("button", { name: /新对话/ }).click();
    const say = (text) => confirmAssistantMessage(page, text);
    const cardFor = (text) => page.locator(".proposal-card", { hasText: text });
    await say("合成护士05 下个月起不上夜班");
    await page.locator(".msg-user", { hasText: "合成护士05（S005）" }).waitFor();
    await page.locator(".msg-assistant", { hasText: "我整理了一条规则提议" }).waitFor();
    const aiFirst = cardFor("新增规则：合成护士05 不上夜班");
    await aiFirst.waitFor();
    check(true, "message sent, reply shown with names restored, proposal card shown");
    await page.locator(".ant-menu-item", { hasText: "AI 助手" }).locator(".ant-badge").getByText("1").waitFor();
    check(true, "pending proposals are counted on the menu");
    await aiFirst.getByRole("button", { name: /^确\s*认$/ }).click();
    await page.getByText(/已确认，规则集更新到第 \d+ 版/).waitFor();
    await aiFirst.getByText("已确认").waitFor();
    await page.locator(".msg-event", { hasText: "已确认" }).waitFor();
    await page.locator(".msg-assistant", { hasText: "提议状态已更新为 accepted" }).waitFor();
    const afterAccept = await api("/rule-set");
    const aiRule = afterAccept.rules.find((r) => r.rule.id === "ai-no-nights-s005");
    check(
      aiRule?.meta.origin === "interview" && aiRule?.meta.quote?.includes("合成护士05") && aiRule?.confirmed_by_name === "演示护士长",
      "confirming writes the rule with its quote, origin and confirmer, and wakes the assistant",
    );

    await say("合成护士06 下个月起不上夜班");
    const aiSecond = cardFor("新增规则：合成护士06 不上夜班");
    await aiSecond.waitFor();
    await aiSecond.getByRole("button", { name: "修改后确认" }).click();
    const modEditor = page.locator(".rule-editor");
    await modEditor.getByRole("textbox", { name: "规则名称" }).fill("合成护士06 暂不上夜班（护士长改过）");
    await page.getByRole("button", { name: "修改后确认" }).last().click();
    await page.getByText(/已确认，规则集更新到第 \d+ 版/).last().waitFor();
    await cardFor("合成护士06 暂不上夜班（护士长改过）").getByText("修改后确认").first().waitFor();
    const afterModify = await api("/rule-set");
    check(
      afterModify.rules.some((r) => r.rule.business_label === "合成护士06 暂不上夜班（护士长改过）"),
      "modify-then-confirm saves the head nurse's version",
    );

    await say("合成护士07 下个月起不上夜班");
    const aiThird = cardFor("新增规则：合成护士07 不上夜班");
    await aiThird.waitFor();
    await aiThird.getByRole("button", { name: /^拒\s*绝$/ }).click();
    check(await page.getByRole("textbox", { name: "拒绝理由" }).getAttribute("placeholder")
      === "私密拒绝理由（可选，仅业务侧留存）", "rejection reason is clearly identified as private and not sent to the model");
    await page.getByRole("textbox", { name: "拒绝理由" }).fill("本人已调岗");
    await page.locator(".ant-modal").getByRole("button", { name: /^拒\s*绝$/ }).click();
    await aiThird.getByText("已拒绝").waitFor();
    await aiThird.getByText("理由：本人已调岗").waitFor();
    check(true, "a proposal can be rejected with a reason");

    await say("合成护士08 下个月起不上夜班");
    const aiFourth = cardFor("新增规则：合成护士08 不上夜班");
    await aiFourth.waitFor();
    // Meanwhile the rule set gains a rule with the proposed id: the proposal goes stale.
    const ruleHead = await api("/rule-set");
    const clash = { rule: { id: "ai-no-nights-s008", template: "T02", business_label: "冲突规则", params: { shifts: { codes: ["A"] }, min: 1 } }, meta: {} };
    const clashPut = await fetch(`${baseUrl}/api/v1/wards/${info.ward}/rule-set`, {
      method: "PUT",
      headers: { Authorization: `Bearer ${info.head_nurse_token}`, "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ expected_version: ruleHead.version, rules: [...ruleHead.rules.map((r) => ({ rule: r.rule, meta: r.meta })), clash] }),
    });
    check(clashPut.status === 201, "rule set changed behind the proposal");
    await aiFourth.getByRole("button", { name: /^确\s*认$/ }).click();
    await page.getByText("提议已失效").waitFor();
    await aiFourth.getByText("已失效").waitFor();
    check(true, "a proposal whose basis changed becomes stale instead of being applied");
    await page.screenshot({ path: path.join(out, "assistant.png"), fullPage: true });

    // -- narrow screen ----------------------------------------------------------------------------
    step = "narrow";
    const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    const mobile = await phone.newPage();
    watch(mobile);
    await mobile.goto(baseUrl);
    await mobile.getByPlaceholder("nst_...").fill(info.head_nurse_token);
    await btn(mobile, "登录").click();
    for (const route of ["workbench", "requests", "staff", "shifts", "rules", "statistics", "history", "assistant"]) {
      await mobile.goto(`${baseUrl}/#/${route}`);
      await mobile.waitForLoadState("networkidle");
      await mobile.waitForTimeout(300);
      const overflow = await mobile.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      check(overflow <= 1, `no horizontal page overflow on ${route} at 390px (${overflow}px)`);
      await mobile.screenshot({ path: path.join(out, `narrow-${route}.png`) });
    }
    await mobile.goto(`${baseUrl}/#/assistant`);
    await mobile.getByRole("combobox", { name: "选择对话" }).waitFor();
    await confirmAssistantMessage(mobile, "你好");
    await mobile.locator(".msg-assistant", { hasText: "收到：你好" }).waitFor();
    const chatOverflow = await mobile.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(chatOverflow <= 1, `assistant chat works on a 390px screen (${chatOverflow}px)`);
    await mobile.goto(`${baseUrl}/#/rules`);
    await btn(mobile, "新增规则").click();
    await mobile.locator(".rule-type-card", { hasText: "周期内至少出现一次连续模式" }).click();
    await mobile.locator(".rule-editor").getByRole("textbox", { name: "规则名称" }).waitFor();
    await mobile.locator(".rule-editor").getByText("第 1 天", { exact: true }).waitFor();
    const editorOverflow = await mobile.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(editorOverflow <= 1, `rule editor fits a 390px screen (${editorOverflow}px)`);
    await mobile.screenshot({ path: path.join(out, "narrow-rule-editor.png") });
    await mobile.keyboard.press("Escape");
    await mobile.goto(`${baseUrl}/#/shifts`);
    await btn(mobile, "新增班种").click();
    await mobile.locator(".shift-editor").getByRole("textbox", { name: "班种代码" }).waitFor();
    const shiftOverflow = await mobile.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check(shiftOverflow <= 1, `shift editor fits a 390px screen (${shiftOverflow}px)`);
    await mobile.keyboard.press("Escape");
    await mobile.goto(`${baseUrl}/#/workbench`);
    await mobile.getByRole("button", { name: "打开导航" }).click();
    await mobile.locator(".ant-drawer .ant-menu-item", { hasText: "规则" }).click();
    await mobile.getByText(/^安全覆盖（/).waitFor();
    check(true, "navigation drawer works on a phone");
    await phone.close();

    // -- nurse is read-only ------------------------------------------------------------------------
    step = "nurse";
    const nurseCtx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const nursePage = await nurseCtx.newPage();
    watch(nursePage);
    await nursePage.goto(baseUrl);
    await nursePage.getByPlaceholder("nst_...").fill(info.nurse_token);
    await btn(nursePage, "登录").click();
    await nursePage.locator(".grid-cell").first().waitFor();
    check((await btn(nursePage, "重新生成").count()) === 0, "nurse sees no generate button");
    check((await btn(nursePage, "保存").count()) === 0, "nurse sees no save button");
    check((await btn(nursePage, "新建周期").count()) === 0, "nurse cannot create periods");
    await nursePage.goto(`${baseUrl}/#/staff`);
    await nursePage.locator(".ant-table-row").first().waitFor();
    check((await nursePage.getByText("从 Excel 导入人员").count()) === 0, "nurse sees no import");
    await nursePage.goto(`${baseUrl}/#/rules`);
    await nursePage.getByText(/^安全覆盖（/).waitFor();
    check((await btn(nursePage, "新增规则").count()) === 0, "nurse sees no rule editing");
    const nurseMemo = nursePage.locator(`.ant-table-row[data-row-key="${privateMemoId}"]`);
    await nurseMemo.getByText("个人原因").waitFor();
    check((await nurseMemo.getByText("本人申请").count()) === 0, "nurse sees a private reason as 个人原因");
    const publicMemoText = await nurseMemo.innerText();
    check(!publicMemoText.includes("合成护士05 暂不上夜班") && !publicMemoText.includes("05 这个月先别排夜班"),
      "nurse sees neither the private rule label nor its original quote");
    await nursePage.goto(`${baseUrl}/#/shifts`);
    await nursePage.locator(".ant-table-row").first().waitFor();
    check((await btn(nursePage, "新增班种").count()) === 0, "nurse cannot edit shift types");
    await nursePage.goto(`${baseUrl}/#/statistics`);
    await nursePage.getByText("公平台账设置").waitFor();
    check((await btn(nursePage, "录入期初值").count()) === 0, "nurse cannot edit ledgers");
    await nursePage.goto(`${baseUrl}/#/assistant`);
    await nursePage.locator(".proposal-card").first().waitFor();
    check(
      (await nursePage.getByRole("textbox", { name: "消息" }).count()) === 0 &&
        (await nursePage.locator(".proposal-card").getByRole("button").count()) === 0,
      "nurse can see proposals but cannot chat or decide",
    );
    await nurseCtx.close();

    step = "selector-fidelity";
    for (const description of await verifySelectorFidelity({ page, baseUrl, wardId: info.ward, token: info.head_nurse_token })) {
      check(true, description);
    }

    // S08 AC-09: isolated API-imported 30/200-person manual grids, no solve job.
    step = "grid-200";
    for (const description of await verifyGrid200({ page, baseUrl, grid: info.grid, fixtures: info.fixtures })) {
      check(true, description);
    }

    // S21C: a changed holiday set marks the saved roster as needing regeneration.
    step = "holiday-stale";
    for (const description of await verifyHolidayStale({ page, baseUrl, wardId: info.ward, token: info.head_nurse_token })) {
      check(true, description);
    }

    // S21B: unsaved workbench edits survive every navigation path until confirmed.
    step = "unsaved-navigation";
    for (const description of await verifyUnsavedNavigation({
      page, baseUrl, wardId: info.ward, token: info.head_nurse_token, multiward: info.multiward,
    })) {
      check(true, description);
    }

    // S21D: print status, ward-bound print links and Excel file names.
    step = "print-export";
    for (const description of await verifyPrintExport({
      page, baseUrl, wardId: info.ward, token: info.head_nurse_token, grid: info.grid, multiward: info.multiward,
    })) {
      check(true, description);
    }

    // S24: server totals on the grid, readable tables at 390px, rule form opens clean.
    step = "s24-usability";
    for (const description of await verifyS24Usability({ page, baseUrl, wardId: info.ward, token: info.head_nurse_token })) {
      check(true, description);
    }

    step = "s25-aurora-workbench";
    for (const description of await verifyAuroraWorkbench({ page, baseUrl, wardId: info.ward, token: info.head_nurse_token })) {
      check(true, description);
    }

    step = "s31-weekly-approval";
    for (const description of await verifyS31WeeklyApproval({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      deptHeadNurseToken: info.dept_head_nurse_token,
      specialistToken: info.specialist_token,
    })) {
      check(true, description);
    }

    step = "s32-joint-solve-drawer";
    for (const description of await verifyS32JointSolveDrawer({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      nurseToken: info.nurse_token,
      s32: info.s32,
    })) {
      check(true, description);
    }

    step = "s33-fortnight-split-publish";
    for (const description of await verifyS33FortnightSplitPublish({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      nurseToken: info.nurse_token,
      expectedFailures,
      expectedConsole,
      s33: info.s33,
    })) {
      check(true, description);
    }

    step = "s34-batch-edit-dashboard";
    for (const description of await verifyS34BatchEditDashboard({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      nurseToken: info.nurse_token,
      nursingDeptToken: info.nursing_dept_token,
    })) {
      check(true, description);
    }

    step = "s35-requests-mobile-h5";
    for (const description of await verifyS35RequestsMobileH5({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      nurseToken: info.nurse_token,
      s35: info.s35,
    })) {
      check(true, description);
    }

    step = "s36-tiered-oncall-ledger";
    for (const description of await verifyS36TieredOncallLedger({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      s36: info.s36,
    })) {
      check(true, description);
    }

    step = "s37-hours-comp-night-allowance";
    for (const description of await verifyS37HoursCompNightAllowance({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      s37: info.s37,
    })) {
      check(true, description);
    }

    step = "s38-org-reports-hospital-interfaces";
    for (const description of await verifyS38OrgReportsHospitalInterfaces({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      s38: info.s38,
    })) {
      check(true, description);
    }

    step = "s39-procurement-acceptance-evidence";
    for (const description of await verifyS39ProcurementAcceptanceEvidence({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      nurseToken: info.nurse_token,
      nursingDeptToken: info.nursing_dept_token,
      s35: info.s35,
      s38: info.s38,
    })) {
      check(true, description);
    }

    // -- global checks ---------------------------------------------------------------------------
    step = "global";
    const slowest = Math.max(...validateTimings);
    check(validateTimings.length > 0 && slowest <= 300, `instant validation round trips <= 300 ms (max ${slowest.toFixed(0)} ms over ${validateTimings.length})`);
    check(consoleErrors.length === 0, `no console errors${consoleErrors.length ? `: ${consoleErrors.slice(0, 5).join(" || ")}` : ""}`);
    check(failedRequests.length === 0, `no unexpected failed requests${failedRequests.length ? `: ${failedRequests.join(", ")}` : ""}`);
    check(expectedFailures.length === 0 && expectedConsole.length === 0, "every expected failure happened");
    await context.close();
  } catch (err) {
    if (failedRequests.length) console.error(`failed requests: ${failedRequests.join(", ")}`);
    if (consoleErrors.length) console.error(`console: ${consoleErrors.slice(0, 5).join(" || ")}`);
    let n = 0;
    for (const ctx of browser.contexts()) {
      for (const pg of ctx.pages()) {
        await pg.screenshot({ path: path.join(out, `failure-${n++}.png`), fullPage: true }).catch(() => undefined);
      }
    }
    throw err;
  } finally {
    await browser.close();
  }
}

let exitCode = 0;
try {
  await main();
} catch (err) {
  exitCode = 1;
  console.error(`FAILED ${err instanceof Error ? err.message : err}`);
} finally {
  for (const child of children.slice(1)) killTree(child);
  const envProc = children[0];
  if (envProc) {
    envProc.stdin.end();
    await new Promise((resolve) => {
      const timer = setTimeout(() => {
        killTree(envProc);
        resolve();
      }, 20000);
      envProc.on("exit", () => {
        clearTimeout(timer);
        resolve();
      });
    });
  }
  for (const line of results) console.log(line);
}
let absenceChecks = 0;
if (!exitCode) {
  try {
    absenceChecks = await runAbsenceSuite();
  } catch (err) {
    exitCode = 1;
    console.error(`FAILED S22 ${err instanceof Error ? err.message : err}`);
  }
}
console.log(exitCode ? "E2E FAILED" : `E2E PASSED (${results.length + absenceChecks} checks)`);
process.exit(exitCode);
