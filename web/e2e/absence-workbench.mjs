// S22: public API setup, real Chrome and (for repair cases) a real solve worker.
// Run independently after a build: node e2e/absence-workbench.mjs [case-name]

import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runAbsenceAcceptance } from "./absence-browser-fixture.mjs";

const CASES = ["entry", "validation", "preview", "preview-race", "repair", "publish", "draft-head", "draft-head-mobile", "publish-blocked", "published-history", "cancel", "resume", "active-stale", "infeasible", "stale", "access"];

export async function verifyAbsenceWorkbench({ page, browser, baseUrl, wardId, token, nurseToken, startWorker, expectResponse }, onlyCase) {
  if (onlyCase && !CASES.includes(onlyCase)) throw new Error(`Unknown absence case: ${onlyCase}`);
  const checks = [];
  const run = (name) => !onlyCase || onlyCase === name;
  const check = (condition, description) => {
    assert.ok(condition, description);
    checks.push(description);
  };
  const request = async (method, suffix, body, bearer = token) => {
    const response = await fetch(`${baseUrl}/api/v1/wards/${wardId}${suffix}`, {
      method,
      headers: {
        Authorization: `Bearer ${bearer}`,
        "Content-Type": "application/json",
        ...(method === "GET" ? {} : { "Idempotency-Key": crypto.randomUUID() }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    if (!response.ok) {
      throw new Error(`${method} ${suffix} returned ${response.status}: ${await response.text()}`);
    }
    return response.json();
  };
  const rule = (id, label, params) => ({
    rule: { id, template: "T02", priority: "hard", weight: 1, business_label: label, params },
    meta: {},
  });
  const staff = (await request("GET", "/staff")).filter((member) => !member.archived);
  assert.ok(staff.length >= 4, "synthetic ward has enough staff");
  for (let index = 0; index < staff.length; index += 1) {
    if (index < 4) {
      await request("PATCH", `/staff/${staff[index].id}`, {
        expected_version: staff[index].version,
        labels: [index === 0 ? "N3" : "N1"],
      });
    } else {
      await request("POST", `/staff/${staff[index].id}/archive`, { expected_version: staff[index].version });
    }
  }
  staff.splice(4);
  const starts = ["2038-01-04", "2038-02-01", "2038-03-01"];
  const currentRules = await request("GET", "/rule-set");
  await request("PUT", "/rule-set", {
    expected_version: currentRules.version,
    note: "S22 合成验收规则",
    rules: [
      rule("s22-cov-a", "白班至少 1 人", { shifts: { codes: ["A"] }, min: 1 }),
      rule("s22-senior-night", "指定日期大夜班至少 1 名 N3", {
        staff: { labels_any: ["N3"] },
        shifts: { codes: ["N"] },
        dates: { weekdays: [0] },
        min: 1,
      }),
    ],
  });
  const setupPeriod = async (start, offset) => {
    const begin = new Date(`${start}T00:00:00Z`);
    const dates = Array.from({ length: 7 }, (_, index) => {
      const value = new Date(begin);
      value.setUTCDate(value.getUTCDate() + index);
      return value.toISOString().slice(0, 10);
    });
    const period = await request("POST", "/periods", { start_date: dates[0], end_date: dates[6], holidays: [] });
    const cells = Object.fromEntries(staff.map((member) => [member.code, Array(7).fill("休")]));
    cells[staff[0].code][0] = "N";
    for (let day = 0; day < dates.length; day += 1) cells[staff[1 + ((day + offset) % (staff.length - 1))].code][day] = "A";
    const base = `/periods/${period.id}`;
    const validation = await request("POST", `${base}/rosters/validate`, { base_version: 0, cells });
    assert.equal(validation.hard_violations, 0, `constructed ${start} roster is valid`);
    const saved = await request("POST", `${base}/rosters`, { expected_version: 0, cells, locks: [], note: "S22 合成已发布班表" });
    const published = await request("POST", `${base}/publish`, { expected_version: saved.version });
    return { period, dates, cells, version: published.published_version, label: `${dates[0]} 至 ${dates[6]}` };
  };
  const fixture = await setupPeriod(starts[0], 0);
  const choose = async (selector, optionText) => {
    await page.locator(selector).click();
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: optionText }).click();
  };
  const open = async (target = fixture) => {
    await page.goto(`${baseUrl}/#/workbench`);
    await page.reload();
    await choose(".period-select", target.label);
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
    await page.getByRole("button", { name: "缺岗修复" }).click();
    await page.getByRole("dialog", { name: "缺岗修复" }).waitFor();
  };
  const previewSingleDay = async () => {
    await open();
    const day = 1;
    const absent = staff.find((member) => fixture.cells[member.code][day] === "A");
    assert.ok(absent, "the constructed published roster has an A-shift absence target");
    await choose('[aria-label="缺岗人员"]', absent.name);
    await page.getByLabel("缺岗开始日期").fill(fixture.dates[day]);
    await page.getByLabel("缺岗结束日期").fill(fixture.dates[day]);
    await page.getByRole("button", { name: "查看合规顶班人选" }).click();
    await page.getByText(`${fixture.dates[day]} · A 白班`, { exact: true }).waitFor();
    return { absent, day };
  };
  const finishRepair = async () => {
    startWorker();
    await previewSingleDay();
    await page.getByRole("button", { name: "发起最小改动修复" }).click();
    const confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.locator(".ant-modal-confirm-title:visible", { hasText: "发起缺岗修复？" }).waitFor();
    await confirm.getByRole("button", { name: "发起修复" }).click();
    await page.getByText(/候选第 \d+ 版，尚未生效/).waitFor({ timeout: 60000 });
  };

  if (run("entry")) {
    await open();
    check(await page.getByText(`基线：已发布第 ${fixture.version} 版`).isVisible(), "the repair form names the published baseline");
    await choose('[aria-label="缺岗人员"]', staff[2].name);
    await page.getByLabel("缺岗开始日期").fill(fixture.dates[1]);
    await page.getByLabel("缺岗结束日期").fill(fixture.dates[3]);
    check(await page.getByText("已选择 3 天缺岗区间").isVisible(), "the form accepts a date range");
    await page.evaluate(() => {
      window.location.hash = "#/rules";
    });
    const confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.locator(".ant-modal-confirm-title:visible", { hasText: "放弃未保存的修改？" }).waitFor();
    check(await confirm.isVisible(), "an unfinished absence form uses the shared unsaved-navigation guard");
    await confirm.getByRole("button", { name: "留在当前页面" }).click();
    check(await page.getByRole("dialog", { name: "缺岗修复" }).isVisible(), "cancelling navigation keeps the absence form");
  }

  if (run("validation")) {
    await open();
    await choose('[aria-label="缺岗人员"]', staff[1].name);
    await page.getByLabel("缺岗开始日期").fill(fixture.dates[3]);
    await page.getByLabel("缺岗结束日期").fill(fixture.dates[1]);
    await page.getByText("结束日期不能早于开始日期", { exact: true }).waitFor();
    check(true, "a reversed absence range has a readable error");
    check(await page.getByRole("button", { name: "查看合规顶班人选" }).isDisabled(), "a reversed range cannot request candidates");
    await page.getByLabel("缺岗开始日期").fill("2038-01-01");
    await page.getByLabel("缺岗结束日期").fill(fixture.dates[1]);
    await page.getByText("日期必须在当前排班周期内", { exact: true }).waitFor();
    check(true, "an out-of-period range has a readable error");
    check(await page.getByRole("button", { name: "查看合规顶班人选" }).isDisabled(), "an out-of-period range cannot request candidates");
  }

  if (run("preview")) {
    await previewSingleDay();
    check(await page.getByText(/不新增硬违规的顶班人选 \d+ 人/).isVisible(), "the preview shows the server's suitable-candidate count");
    check(await page.getByText(/剩余工时/).first().isVisible(), "the preview shows server-provided workload ordering data");
    check(await page.getByText(/夜班 \d+ 次/).first().isVisible(), "the preview shows server-provided night counts");
  }

  if (run("preview-race")) {
    await open();
    await choose('[aria-label="缺岗人员"]', staff[2].name);
    await page.getByLabel("缺岗开始日期").fill(fixture.dates[1]);
    await page.getByLabel("缺岗结束日期").fill(fixture.dates[1]);
    let releaseResponse;
    const held = new Promise((resolve) => { releaseResponse = resolve; });
    let markReady, rejectReady;
    const ready = new Promise((resolve, reject) => { markReady = resolve; rejectReady = reject; });
    const coverRoute = async (route) => {
      try {
        const response = await route.fetch();
        markReady();
        await held;
        await route.fulfill({ response });
      } catch (error) {
        rejectReady(error);
        throw error;
      }
    };
    await page.route("**/cover-candidates?*", coverRoute);
    try {
      await page.getByRole("button", { name: "查看合规顶班人选" }).click();
      await ready;
      await page.getByLabel("缺岗开始日期").fill(fixture.dates[2]);
      await page.getByLabel("缺岗结束日期").fill(fixture.dates[2]);
      const delivered = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith("/cover-candidates"));
      releaseResponse();
      await (await delivered).finished();
      await page.waitForFunction(() => !Array.from(document.querySelectorAll("button"))
        .find((button) => button.textContent.includes("查看合规顶班人选"))?.classList.contains("ant-btn-loading"));
      check((await page.getByText(`${fixture.dates[1]} · A 白班`, { exact: true }).count()) === 0,
        "a delayed cover response cannot restore a preview for the previous date selection");
      check((await page.getByRole("button", { name: "发起最小改动修复" }).count()) === 0,
        "an obsolete cover preview cannot authorize submitting the new absence selection");
      await page.getByRole("button", { name: "查看合规顶班人选" }).click();
      await page.getByText("所选区间没有原已排工作班，无需安排顶班", { exact: true }).waitFor();
      check(true, "the current selection can request its own preview after the old response is discarded");
    } finally {
      releaseResponse();
      await page.unroute("**/cover-candidates?*", coverRoute);
    }
  }

  if (run("repair")) {
    startWorker();
    await previewSingleDay();
    let repairPosts = 0;
    page.on("request", (event) => {
      if (event.method() === "POST" && new URL(event.url()).pathname.endsWith(`/periods/${fixture.period.id}/repairs`)) repairPosts += 1;
    });
    await page.getByRole("button", { name: "发起最小改动修复" }).click();
    const confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.locator(".ant-modal-confirm-title:visible", { hasText: "发起缺岗修复？" }).waitFor();
    await confirm.getByRole("button", { name: "发起修复" }).click();
    await page.getByText(/候选第 \d+ 版，尚未生效/).waitFor({ timeout: 60000 });
    check(repairPosts === 1, "one confirmation creates exactly one repair job");
    check(await page.getByText(/改动 \d+ 人 · \d+ 格/).isVisible(), "the candidate shows the real repair diff summary");
    check(await page.locator("[data-repair-change]").count() >= 2, "the candidate lists changed people and cells");
    const jobs = await request("GET", `/periods/${fixture.period.id}/solve-jobs`);
    const job = jobs.find((item) => item.kind === "repair");
    assert.ok(job, "the public API lists the real repair job");
    const done = await (await fetch(`${baseUrl}/api/v1/wards/${wardId}/solve-jobs/${job.id}`, {
      headers: { Authorization: `Bearer ${token}` },
    })).json();
    check(done.result?.roster_version && done.result.adopted === false, "the worker result is a non-adopted candidate version");
    const unchanged = await request("GET", `/periods/${fixture.period.id}`);
    check(unchanged.published_version === fixture.version, "repair completion does not change the published version");
  }

  if (run("publish")) {
    await finishRepair();
    const jobs = await request("GET", `/periods/${fixture.period.id}/solve-jobs`);
    const job = jobs.find((item) => item.kind === "repair");
    assert.ok(job?.result?.roster_version, "the repair produced a candidate version");
    const candidate = job.result.roster_version;
    await page.getByRole("button", { name: "确认并发布候选" }).click();
    let confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.locator(".ant-modal-confirm-title:visible", { hasText: "发布修复候选？" }).waitFor();
    await confirm.getByRole("button", { name: /^取\s*消$/ }).click();
    const afterCancel = await request("GET", `/periods/${fixture.period.id}`);
    check(afterCancel.published_version === fixture.version, "cancelling publish confirmation keeps the original publication");
    await page.getByRole("button", { name: "确认并发布候选" }).click();
    confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "重新校验并发布" }).click();
    await page.getByText(`已发布候选第 ${candidate} 版`).waitFor();
    const published = await request("GET", `/periods/${fixture.period.id}`);
    check(published.published_version === candidate && published.roster_version === candidate, "explicit confirmation publishes and adopts the candidate");
    const version = await request("GET", `/periods/${fixture.period.id}/rosters/${candidate}`);
    check(version.published === true && version.source === "repair", "the published version retains its repair source");
  }

  if (run("draft-head") || run("draft-head-mobile")) {
    if (onlyCase === "draft-head-mobile") await page.setViewportSize({ width: 390, height: 844 });
    const draft = await request("POST", `/periods/${fixture.period.id}/rosters`, {
      expected_version: fixture.version,
      cells: fixture.cells,
      locks: [],
      note: "S22 合成未发布草案，修复基线仍为已发布版",
    });
    assert.notEqual(draft.version, fixture.version);
    await finishRepair();
    const jobs = await request("GET", `/periods/${fixture.period.id}/solve-jobs`);
    const job = jobs.find((item) => item.kind === "repair");
    check(job.repair.base_version === fixture.version, "repair keeps the published baseline when a separate draft exists");
    if (onlyCase === "draft-head-mobile") {
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      check(overflow <= 0, `the 390px candidate and diff have no horizontal page overflow (${overflow}px)`);
    }
    const response = page.waitForResponse((item) => item.request().method() === "POST" &&
      new URL(item.url()).pathname.endsWith(`/periods/${fixture.period.id}/publish`));
    await page.getByRole("button", { name: "确认并发布候选" }).click();
    await page.locator(".ant-modal-confirm:visible").getByRole("button", { name: "重新校验并发布" }).click();
    assert.equal((await response).status(), 200, "an existing unpublished draft must not cause a false publication conflict");
    await page.getByText(`已发布候选第 ${job.result.roster_version} 版`).waitFor();
    const current = await request("GET", `/periods/${fixture.period.id}`);
    check(current.published_version === job.result.roster_version && current.roster_version === job.result.roster_version,
      "candidate publication checks the current head and explicitly replaces the publication");
    const versions = await request("GET", `/periods/${fixture.period.id}/rosters`);
    check(versions.some((item) => item.version === draft.version), "publishing a repair retains the earlier immutable draft");
  }

  if (run("publish-blocked")) {
    await finishRepair();
    const rules = await request("GET", "/rule-set");
    await request("PUT", "/rule-set", {
      expected_version: rules.version,
      note: "S22 发布前加严合成规则",
      rules: [
        rule("s22-cov-a", "白班至少 2 人", { shifts: { codes: ["A"] }, min: 2 }),
        rule("s22-senior-night", "指定日期大夜班至少 1 名 N3", {
          staff: { labels_any: ["N3"] },
          shifts: { codes: ["N"] },
          dates: { weekdays: [0] },
          min: 1,
        }),
      ],
    });
    const publishPath = `/api/v1/wards/${wardId}/periods/${fixture.period.id}/publish`;
    expectResponse(422, publishPath);
    await page.getByRole("button", { name: "确认并发布候选" }).click();
    const confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "重新校验并发布" }).click();
    await page.getByText("当前规则重新校验未通过，候选没有发布", { exact: true }).waitFor();
    check(await page.getByText(/白班至少 2 人/).first().isVisible(), "the blocked publication shows the server violation reason");
    check(await page.getByRole("button", { name: "确认并发布候选" }).isDisabled(), "a candidate rejected by current rules cannot be published repeatedly");
    const unchanged = await request("GET", `/periods/${fixture.period.id}`);
    check(unchanged.published_version === fixture.version, "publish validation failure leaves the original publication unchanged");
    await page.getByRole("button", { name: "开始新的缺岗修复" }).click({ timeout: 3000 });
    check(await page.getByLabel("缺岗人员").isEnabled(), "a rejected candidate can be explicitly set aside without locking the form");
    await choose('[aria-label="缺岗人员"]', staff[2].name);
    await page.getByLabel("缺岗开始日期").fill(fixture.dates[1]);
    await page.getByLabel("缺岗结束日期").fill(fixture.dates[1]);
    await page.getByRole("button", { name: "查看合规顶班人选" }).click();
    await page.getByText(`${fixture.dates[1]} · A 白班`, { exact: true }).waitFor();
    const jobsAfterReset = await request("GET", `/periods/${fixture.period.id}/solve-jobs`);
    check(jobsAfterReset.filter((item) => item.kind === "repair").length === 1,
      "starting over does not automatically create a new repair or restore the rejected candidate");
  }

  if (run("published-history")) {
    await finishRepair();
    const jobs = await request("GET", `/periods/${fixture.period.id}/solve-jobs`);
    const candidate = jobs.find((item) => item.kind === "repair").result.roster_version;
    await request("POST", `/periods/${fixture.period.id}/publish`, {
      expected_version: fixture.version, version: candidate,
    });
    const repaired = await request("GET", `/periods/${fixture.period.id}/rosters/${candidate}`);
    const newer = await request("POST", `/periods/${fixture.period.id}/rosters`, {
      expected_version: candidate, cells: repaired.cells, locks: [], note: "S22 合成后续已发布版本",
    });
    await request("POST", `/periods/${fixture.period.id}/publish`, { expected_version: newer.version });
    await open();
    await page.waitForLoadState("networkidle");
    check((await page.getByText(/候选第 \d+ 版，尚未生效/).count()) === 0,
      "an old published repair is not resumed as an unadopted candidate after a later publication");
    check(await page.getByLabel("缺岗人员").isEnabled(), "historical repair results do not lock the new absence form");
    check(await page.getByText(`基线：已发布第 ${newer.version} 版`).isVisible(),
      "a fresh repair starts from the latest authoritative publication");
  }

  if (run("cancel")) {
    await previewSingleDay();
    await page.getByRole("button", { name: "发起最小改动修复" }).click();
    let confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "发起修复" }).click();
    await page.getByText("修复作业排队中", { exact: true }).waitFor();
    let cancelPosts = 0;
    page.on("request", (event) => {
      if (event.method() === "POST" && /\/solve-jobs\/[^/]+\/cancel$/.test(new URL(event.url()).pathname)) cancelPosts += 1;
    });
    await page.getByRole("button", { name: "取消修复作业" }).click();
    confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "确认取消" }).click();
    await page.getByText("修复已取消，没有产生候选班表", { exact: true }).waitFor();
    check(cancelPosts === 1, "one cancellation confirmation sends one cancel request");
    const versions = await request("GET", `/periods/${fixture.period.id}/rosters`);
    check(versions.length === 1, "cancelling a queued repair creates no candidate version");
    const unchanged = await request("GET", `/periods/${fixture.period.id}`);
    check(unchanged.published_version === fixture.version, "cancelling a repair leaves the publication unchanged");
    await page.getByRole("button", { name: "开始新的缺岗修复" }).click();
    check(await page.getByLabel("缺岗人员").isEnabled(), "a cancelled repair can be cleared so another repair can start");
  }

  if (run("resume")) {
    await previewSingleDay();
    await page.getByRole("button", { name: "发起最小改动修复" }).click();
    let confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "发起修复" }).click();
    await page.getByText("修复作业排队中", { exact: true }).waitFor();
    await page.reload();
    await page.getByText(/^当前违规 \d+ 处$/).waitFor();
    await page.getByRole("button", { name: "缺岗修复" }).click();
    const dialog = page.getByRole("dialog", { name: "缺岗修复" });
    await dialog.getByText("修复作业排队中", { exact: true }).waitFor();
    const jobs = await request("GET", `/periods/${fixture.period.id}/solve-jobs`);
    const queued = jobs.find((item) => item.kind === "repair");
    check(await dialog.getByText(`已用 0 秒 / 预算 ${queued.time_limit_s} 秒`, { exact: true }).isVisible(),
      "the repair progress displays the server time budget and elapsed time");
    check((await page.getByText("生成期间可以继续查看和操作其他页面。", { exact: true }).count()) === 0, "a resumed repair is not mislabeled as a generation job");
    await dialog.getByRole("button", { name: "取消修复作业" }).click();
    confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "确认取消" }).click();
    await dialog.getByText("修复已取消，没有产生候选班表", { exact: true }).waitFor();
    check(true, "a queued repair can be resumed and cancelled after reload");
  }

  if (run("active-stale")) {
    const { absent, day } = await previewSingleDay();
    await page.getByRole("button", { name: "发起最小改动修复" }).click();
    await page.locator(".ant-modal-confirm:visible").getByRole("button", { name: "发起修复" }).click();
    await page.getByText("修复作业排队中", { exact: true }).waitFor();
    const cells = structuredClone(fixture.cells);
    cells[absent.code][day] = "休";
    cells[staff[0].code][day] = "A";
    const validation = await request("POST", `/periods/${fixture.period.id}/rosters/validate`, {
      base_version: fixture.version, cells,
    });
    assert.equal(validation.hard_violations, 0, "the external published change honours the recorded absence");
    const newer = await request("POST", `/periods/${fixture.period.id}/rosters`, {
      expected_version: fixture.version, cells, locks: [],
      unlock_reason: "S22 合成显式解锁后发布变更", note: "S22 合成活动作业基线变化",
    });
    await request("POST", `/periods/${fixture.period.id}/publish`, { expected_version: newer.version });
    await open();
    await page.getByText("修复作业排队中", { exact: true }).waitFor();
    check((await page.getByRole("button", { name: "开始新的缺岗修复" }).count()) === 0,
      "a changed publication cannot let an active repair be hidden by starting over");
    check(await page.getByRole("button", { name: "取消修复作业" }).isVisible(),
      "a stale active repair retains its cancellation entry");
    await page.getByRole("button", { name: "取消修复作业" }).click();
    await page.locator(".ant-modal-confirm:visible").getByRole("button", { name: "确认取消" }).click();
    await page.getByText("修复已取消，没有产生候选班表", { exact: true }).waitFor();
    check(await page.getByRole("button", { name: "开始新的缺岗修复" }).isEnabled(),
      "starting over becomes available after the old active job is cancelled");
    const current = await request("GET", `/periods/${fixture.period.id}`);
    check(current.published_version === newer.version, "cancelling the old job preserves the new authoritative publication");
  }

  if (run("infeasible")) {
    const impossible = await setupPeriod(starts[1], 0);
    startWorker();
    await open(impossible);
    await choose('[aria-label="缺岗人员"]', staff[0].name);
    await page.getByLabel("缺岗开始日期").fill(impossible.dates[0]);
    await page.getByLabel("缺岗结束日期").fill(impossible.dates[0]);
    await page.getByRole("button", { name: "查看合规顶班人选" }).click();
    await page.getByText(`${impossible.dates[0]} · N 大夜班`, { exact: true }).waitFor();
    check(await page.getByText(/不新增硬违规的顶班人选 \d+ 人/).isVisible(), "the UI presents the server cover preview without treating it as a repair result");
    await page.getByRole("button", { name: "发起最小改动修复" }).click();
    const confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "发起修复" }).click();
    const deadline = Date.now() + 60000;
    let done;
    while (Date.now() < deadline) {
      const jobs = await request("GET", `/periods/${impossible.period.id}/solve-jobs`);
      const job = jobs.find((item) => item.kind === "repair");
      if (job) {
        done = await (await fetch(`${baseUrl}/api/v1/wards/${wardId}/solve-jobs/${job.id}`, {
          headers: { Authorization: `Bearer ${token}` },
        })).json();
        if (!['queued', 'running'].includes(done.status)) break;
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    check(done?.result?.status === "infeasible" && done.result.roster_version === null, "the real worker returned infeasible with no roster version");
    await page.getByText("没有可行修复方案", { exact: true }).waitFor({ timeout: 5000 });
    check(await page.getByText("没有产生候选班表", { exact: true }).isVisible(), "infeasible repair explicitly produces no candidate roster");
    check(await page.getByText("以下建议不会自动应用", { exact: true }).isVisible(), "the UI shows only server-provided diagnostic suggestions");
    check((await page.getByRole("button", { name: "确认并发布候选" }).count()) === 0, "an infeasible repair has no publish action");
    const unchanged = await request("GET", `/periods/${impossible.period.id}`);
    check(unchanged.published_version === impossible.version, "infeasible repair leaves the published version unchanged");
  }

  if (run("stale")) {
    const stale = await setupPeriod(starts[2], 1);
    await open(stale);
    const day = 1;
    const absent = staff.find((member) => stale.cells[member.code][day] === "A");
    assert.ok(absent, "the stale-period roster has an A-shift absence target");
    await choose('[aria-label="缺岗人员"]', absent.name);
    await page.getByLabel("缺岗开始日期").fill(stale.dates[day]);
    await page.getByLabel("缺岗结束日期").fill(stale.dates[day]);
    await page.getByRole("button", { name: "查看合规顶班人选" }).click();
    await page.getByText(`${stale.dates[day]} · A 白班`, { exact: true }).waitFor();
    const saved = await request("POST", `/periods/${stale.period.id}/rosters`, {
      expected_version: stale.version,
      cells: stale.cells,
      locks: [],
      note: "S22 合成并发新版本",
    });
    const newer = await request("POST", `/periods/${stale.period.id}/publish`, {
      expected_version: saved.version,
      version: saved.version,
    });
    const repairPath = `/api/v1/wards/${wardId}/periods/${stale.period.id}/repairs`;
    expectResponse(409, repairPath);
    await page.getByRole("button", { name: "发起最小改动修复" }).click();
    const confirm = page.locator(".ant-modal-confirm:visible");
    await confirm.getByRole("button", { name: "发起修复" }).click();
    await page.getByText("当前预览已过期，请从最新已发布版本重新发起", { exact: true }).waitFor();
    await page.getByRole("dialog", { name: "缺岗修复" }).waitFor({ state: "hidden" });
    await page.getByRole("button", { name: "缺岗修复" }).click();
    await page.getByRole("dialog", { name: "缺岗修复" }).waitFor();
    await page.getByText(`基线：已发布第 ${newer.published_version} 版`, { exact: true }).waitFor();
    check(true, "a version conflict refreshes the authoritative published baseline without retrying");
    check((await page.getByRole("button", { name: "发起最小改动修复" }).count()) === 0, "a stale preview cannot be submitted again");
    const jobs = await request("GET", `/periods/${stale.period.id}/solve-jobs`);
    check(!jobs.some((item) => item.kind === "repair"), "a stale preview creates no repair job");
    const current = await request("GET", `/periods/${stale.period.id}`);
    check(current.published_version === newer.published_version, "the concurrent publication remains authoritative");
  }

  if (run("access")) {
    const unpublished = await request("POST", "/periods", {
      start_date: "2038-04-05",
      end_date: "2038-04-11",
      holidays: [],
    });
    await page.goto(`${baseUrl}/#/workbench`);
    await page.reload();
    await choose(".period-select", `${unpublished.start_date} 至 ${unpublished.end_date}`);
    await page.getByText("这个周期还没有班表，点击“生成班表”", { exact: true }).waitFor();
    check((await page.getByRole("button", { name: "缺岗修复" }).count()) === 0, "an unpublished period has no repair write entry");

    const nurseContext = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const nursePage = await nurseContext.newPage();
    const nurseErrors = [];
    nursePage.on("pageerror", (error) => nurseErrors.push(error.message));
    nursePage.on("console", (message) => message.type() === "error" && nurseErrors.push(message.text()));
    try {
      await nursePage.goto(baseUrl);
      await nursePage.getByPlaceholder("nst_...").fill(nurseToken);
      await nursePage.getByRole("button", { name: /^登\s*录$/ }).click();
      await nursePage.getByText("排班工作台").first().waitFor();
      await nursePage.locator(".period-select").click();
      await nursePage.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: fixture.label }).click();
      await nursePage.getByText(/^当前违规 \d+ 处$/).waitFor();
      check((await nursePage.getByRole("button", { name: "缺岗修复" }).count()) === 0, "a nurse session has no repair write entry in the DOM");
      check(nurseErrors.length === 0, "the nurse read-only workbench has no console errors");
    } finally {
      await nurseContext.close();
    }

    await page.setViewportSize({ width: 390, height: 844 });
    try {
      await previewSingleDay();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      check(overflow <= 0, `the 390px repair preview has no horizontal page overflow (${overflow}px)`);
      const drawer = await page.getByRole("dialog", { name: "缺岗修复" }).boundingBox();
      check(!!drawer && drawer.width <= 390, "the 390px repair drawer stays within the viewport");
    } finally {
      await page.setViewportSize({ width: 1440, height: 900 });
    }
  }
  return checks;
}

export async function runAbsenceSuite() {
  let total = 0;
  for (const name of CASES) {
    console.log(`S22 CASE ${name}`);
    await runAbsenceAcceptance(async (args) => {
      const checks = await verifyAbsenceWorkbench(args, name);
      total += checks.length;
      return checks;
    });
  }
  console.log(`S22 SUITE PASSED (${total} checks, ${CASES.length} isolated cases)`);
  return total;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  if (process.argv[2]) await runAbsenceAcceptance((args) => verifyAbsenceWorkbench(args, process.argv[2]));
  else await runAbsenceSuite();
}
