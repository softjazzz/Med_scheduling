// S19 AC-07/AC-09: real browser -> private API -> FakeBridge, never a live model.
// Run alone after building: node e2e/ai-privacy-preview.mjs

import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

// Test inputs are explicitly synthetic; callers still exercise the visible human
// preview and confirmation path rather than silently forwarding raw text.
export async function confirmAssistantMessage(page, text) {
  await page.getByRole("textbox", { name: "消息", exact: true }).fill(text);
  await page.getByRole("button", { name: "预览发送内容", exact: true }).click();
  const modal = page.getByRole("dialog", { name: "确认发送给 AI 的内容", exact: true });
  await modal.waitFor();
  if (!(await modal.getByLabel("实际发送内容", { exact: true }).innerText()).trim()) {
    throw new Error("A synthetic test message must have visible reviewed model text");
  }
  await modal.getByRole("button", { name: "确认发送", exact: true }).click();
  await modal.waitFor({ state: "hidden" });
}

export async function verifyAiPrivacyPreview({ page, baseUrl }) {
  const checks = [];
  const check = (condition, description) => {
    if (!condition) throw new Error(description);
    checks.push(description);
  };
  const sent = [];
  const observe = (request) => {
    if (request.method() === "POST" && /\/ai\/sessions\/[^/]+\/messages$/.test(new URL(request.url()).pathname)) {
      sent.push(request.postDataJSON());
    }
  };
  page.on("request", observe);
  try {
    await page.goto(`${baseUrl}/#/assistant`);
    await page.getByRole("textbox", { name: "消息", exact: true }).fill("合成护士05 希望下周休息一天");
    const openPreview = page.getByRole("button", { name: "预览发送内容", exact: true });
    await openPreview.waitFor({ timeout: 5000 });
    const previewResponse = page.waitForResponse(
      (response) => /\/message-previews$/.test(new URL(response.url()).pathname) && response.request().method() === "POST",
    );
    await openPreview.click();
    const response = await previewResponse;
    check(response.status() === 201, "message preview is created by the server");
    const preview = await response.json();
    const modal = page.getByRole("dialog", { name: "确认发送给 AI 的内容", exact: true });
    await modal.waitFor();
    check(
      (await modal.getByLabel("实际发送内容", { exact: true }).innerText()) === preview.model_text
        && preview.model_text === "S005 希望下周休息一天",
      "preview displays the exact server-pseudonymized model text",
    );
    check(sent.length === 0, "creating and viewing a preview does not send a model message");
    await modal.getByRole("button", { name: /^取\s*消$/ }).click();
    await modal.waitFor({ state: "hidden" });

    const privateNote = "合成隐私备注：健康原因仅供本科室护士长留存";
    await page.getByRole("textbox", { name: "消息", exact: true }).fill("合成护士06 希望下周休息两天");
    await page.getByRole("textbox", { name: "私密备注（不发送给 AI）", exact: true }).fill(privateNote, { timeout: 5000 });
    const revisedResponse = page.waitForResponse(
      (candidate) => /\/message-previews$/.test(new URL(candidate.url()).pathname) && candidate.request().method() === "POST",
    );
    await openPreview.click();
    const revised = await (await revisedResponse).json();
    await modal.waitFor();
    check(
      revised.id !== preview.id && revised.model_text === "S006 希望下周休息两天"
        && (await modal.getByLabel("实际发送内容", { exact: true }).innerText()) === revised.model_text,
      "editing after cancellation requires a new preview containing the revised instruction",
    );
    check(!(await modal.innerText()).includes(privateNote) && sent.length === 0,
      "private note is not in the displayed model text and cancellation sent no messages");
    const confirmedResponse = page.waitForResponse(
      (candidate) => /\/ai\/sessions\/[^/]+\/messages$/.test(new URL(candidate.url()).pathname)
        && candidate.request().method() === "POST",
    );
    await modal.getByRole("button", { name: "确认发送", exact: true }).click({ timeout: 5000 });
    check((await confirmedResponse).ok(), "confirmed preview is accepted by the server");
    await page.locator(".msg-assistant", { hasText: "收到：合成护士06（S006） 希望下周休息两天" }).waitFor();
    check(sent.length === 1 && Object.keys(sent[0]).join() === "preview_id" && sent[0].preview_id === revised.id,
      "confirmation sends only the reviewed preview ID exactly once");
    check(!(await page.locator(".assistant-messages").innerText()).includes(privateNote),
      "private note never appears in the model conversation");
    check(await page.getByRole("textbox", { name: "消息", exact: true }).inputValue() === ""
      && await page.getByRole("textbox", { name: "私密备注（不发送给 AI）", exact: true }).inputValue() === "",
    "successful confirmation clears both instruction and local private-note draft");

    // Delay the actual API response, without fabricating any business result.
    // Users cannot change the reviewed input or conversation while it is pending.
    let releaseResponse;
    let receivedResponse;
    let finishedResponse;
    const release = new Promise((resolve) => { releaseResponse = resolve; });
    const received = new Promise((resolve) => { receivedResponse = resolve; });
    const finished = new Promise((resolve) => { finishedResponse = resolve; });
    const delayPreview = async (route) => {
      try {
        const realResponse = await route.fetch();
        receivedResponse();
        await release;
        await route.fulfill({ response: realResponse });
      } finally {
        finishedResponse();
      }
    };
    await page.route("**/message-previews", delayPreview);
    await page.getByRole("textbox", { name: "消息", exact: true }).fill("合成护士07 希望下周休息一天");
    try {
      await openPreview.click();
      await received;
      check(await page.getByRole("textbox", { name: "消息", exact: true }).isDisabled()
        && await page.getByRole("textbox", { name: "私密备注（不发送给 AI）", exact: true }).isDisabled(),
      "instruction and private note cannot change while the real preview response is delayed");
      check(await page.getByRole("button", { name: /新对话/ }).isDisabled()
        && await page.locator(".assistant-session-list .ant-list-item").evaluateAll(
          (items) => items.length > 0 && items.every((item) => item.getAttribute("aria-disabled") === "true"),
        ), "conversation switching is disabled while a preview request is in flight");
    } finally {
      releaseResponse();
      await finished;
      await page.unroute("**/message-previews", delayPreview);
    }
    await modal.waitFor();
    check((await modal.getByLabel("实际发送内容", { exact: true }).innerText()) === "S007 希望下周休息一天",
      "the delayed response still previews only the locked instruction");
    const previousViewport = page.viewportSize();
    await page.setViewportSize({ width: 390, height: 844 });
    // AntD enters relative to the desktop click position. Resizing during that
    // animation is not the settled mobile layout we intend to measure.
    await modal.evaluate(async (element) => {
      await Promise.all(element.getAnimations().map((animation) => animation.finished.catch(() => undefined)));
    });
    check(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth) <= 1,
      "message preview and confirmation fit a 390px screen without horizontal overflow");
    await page.screenshot({ path: path.join(path.dirname(fileURLToPath(import.meta.url)), "out", "assistant-preview-narrow.png") });
    await modal.getByRole("button", { name: "返回修改", exact: true }).click();
    check(await page.getByRole("textbox", { name: "消息", exact: true }).inputValue() === "合成护士07 希望下周休息一天",
      "return to editing retains the draft but discards its confirmation modal");
    if (previousViewport) await page.setViewportSize(previousViewport);

    await confirmAssistantMessage(page, "合成护士10 下个月起不上夜班");
    const modifiedCard = page.locator(".proposal-card", { hasText: "合成护士10 下个月起不上夜班" });
    await modifiedCard.getByRole("button", { name: "修改后确认", exact: true }).click();
    await page.locator(".rule-editor").getByRole("textbox", { name: "规则名称", exact: true }).fill("实际采用的合成规则名称");
    const decisionResponse = page.waitForResponse(
      (candidate) => /\/ai\/proposals\/[^/]+\/accept$/.test(new URL(candidate.url()).pathname)
        && candidate.request().method() === "POST",
    );
    await page.getByRole("button", { name: "修改后确认", exact: true }).last().click();
    const decision = await (await decisionResponse).json();
    await modifiedCard.locator(".ant-tag", { hasText: /^修改后确认$/ }).waitFor();
    check(decision.status === "accepted_modified" && decision.resolved_entry?.rule.business_label === "实际采用的合成规则名称",
      "real API records the exact rule adopted through modify-then-confirm");
    check(await modifiedCard.locator(".proposal-readback").innerText() === decision.resolved_preview.readback
      && (await modifiedCard.locator(".proposal-readback").innerText()).includes("实际采用的合成规则名称"),
    "a decided proposal card shows the actually adopted rule rather than the original draft");

    // Explicit compatibility check only: strip this record's new fields from real
    // GET responses to emulate an older API/history shape. No server data changes.
    const oldShape = async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      const records = Array.isArray(body) ? body : body.proposals ?? [];
      for (const record of records) {
        if (record.id === decision.id) {
          delete record.resolved_entry;
          delete record.resolved_preview;
        }
      }
      await route.fulfill({ response, json: body });
    };
    await page.route(/\/ai\/(?:proposals(?:\?.*)?|sessions\/[^/]+\/messages)$/, oldShape);
    try {
      await page.reload();
      await modifiedCard.waitFor();
      check((await modifiedCard.innerText()).includes("历史原提议；实际采用版本请查看规则历史"),
        "legacy modified proposals without resolved fields are explicitly labelled as historical drafts");
    } finally {
      await page.unroute(/\/ai\/(?:proposals(?:\?.*)?|sessions\/[^/]+\/messages)$/, oldShape);
    }
  } finally {
    page.off("request", observe);
  }
  return checks;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runBrowserAcceptance(verifyAiPrivacyPreview).catch((error) => {
    console.error(`AI PRIVACY PREVIEW E2E FAILED: ${error.message}`);
    process.exitCode = 1;
  });
}
