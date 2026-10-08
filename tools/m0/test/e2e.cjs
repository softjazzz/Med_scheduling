// End-to-end test for deidentify.html (headless Chrome via playwright-core).
// Usage: node tools/m0/test/e2e.cjs <fixture-dir>
//   env PLAYWRIGHT_CORE  path to an installed playwright-core package
//   env CHROME_BIN       path to a Chrome/Chromium executable
// Fixtures are produced by make_fixtures.py (synthetic data only).
const fs = require("fs");
const path = require("path");
const { chromium } = require(process.env.PLAYWRIGHT_CORE || "playwright-core");
const SP = process.argv[2];
const URL = "file:///" + path.resolve(__dirname, "..", "deidentify.html").split(path.sep).join("/");
const NAMES = ["张晓梅","李娜","王芳芳","刘洋","陈静","赵敏"];
const results = []; const ok = (name, cond, detail = "") => results.push([cond ? "PASS" : "FAIL", name, detail]);
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || undefined, headless: true });
  const ctx = await browser.newContext({ acceptDownloads: true, viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  const net = [], errors = [];
  page.on("request", (r) => { if (!r.url().startsWith("file:") && !r.url().startsWith("blob:") && !r.url().startsWith("data:")) net.push(r.url()); });
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));

  // 1) xlsx upload
  await page.goto(URL);
  await page.setInputFiles("#file", path.join(SP, "test_roster.xlsx"));
  await page.waitForSelector("#step2:not(.hidden)");
  ok("xlsx: name column auto-detected", (await page.inputValue("#nameCol")) === "0");
  const checked = await page.$$eval("#dropCols input:checked", (els) => els.map((e) => e.parentElement.textContent));
  ok("xlsx: sensitive columns pre-selected", ["工号","手机","备注"].every((h) => checked.some((t) => t.includes(h))), checked.join(" | "));
  await page.click("#run");
  await page.waitForSelector("#step3:not(.hidden)");
  const r1 = await page.evaluate(() => window.__deid.result);
  const flat = JSON.stringify(r1.rows);
  ok("xlsx: 6 names mapped", r1.mapping.length === 6, JSON.stringify(r1.mapping));
  ok("xlsx: no original names remain", NAMES.every((n) => !flat.includes(n)));
  ok("xlsx: phone/工号/备注 columns dropped", !flat.includes("13800130") && !flat.includes("1000") && !flat.includes("孕期"));
  ok("xlsx: excel date serial converted", r1.rows[0].includes("2026-11-02"), r1.rows[0].join(","));
  ok("xlsx: shift codes kept", r1.rows[1].includes("A") && flat.includes("夜下"));
  const [dl] = await Promise.all([page.waitForEvent("download"), page.click("#dlData")]);
  const out = path.join(SP, "out.csv"); await dl.saveAs(out);
  const csv = fs.readFileSync(out);
  ok("download: UTF-8 BOM", csv[0] === 0xef && csv[1] === 0xbb && csv[2] === 0xbf);
  ok("download: no names in file", NAMES.every((n) => !csv.toString("utf8").includes(n)));
  ok("download: filename", dl.suggestedFilename() === "脱敏班表.csv", dl.suggestedFilename());
  await page.screenshot({ path: path.join(SP, "xlsx-result.png"), fullPage: true });

  // 2) keep 备注 column: names inside free text get replaced, phone scrubbed
  await page.uncheck("#dropCols input[value='11']");
  await page.uncheck("#dropCols input[value='2']");
  await page.click("#run");
  const r2 = await page.evaluate(() => window.__deid.result);
  const flat2 = JSON.stringify(r2.rows);
  ok("free text: name inside note replaced", flat2.includes("与S002换班"), flat2.slice(0, 300));
  ok("free text: health info flagged", r2.health.some((h) => h.includes("孕期")), JSON.stringify(r2.health));
  ok("free text: health banner visible", (await page.textContent("#residual")).includes("健康"));
  ok("free text: phone scrubbed when column kept", !flat2.includes("1380013") && flat2.includes("[已删除号码]"));

  // 3) GBK csv
  await page.goto(URL);
  await page.setInputFiles("#file", path.join(SP, "gbk.csv"));
  await page.waitForSelector("#step2:not(.hidden)");
  await page.uncheck("#dropCols input[value='4']");
  await page.click("#run");
  const r3 = await page.evaluate(() => window.__deid.result);
  const flat3 = JSON.stringify(r3.rows);
  ok("gbk csv: decoded and names mapped", r3.mapping.map((m) => m[0]).join() === "孙丽,周强", JSON.stringify(r3.mapping));
  ok("gbk csv: phone scrubbed", !flat3.includes("13912345678"));

  // 4) paste from Excel (TSV) + residual-name warning
  await page.goto(URL);
  await page.fill("#paste", "姓名\t1日\t2日\t备注\n郑美玲\tA\tP\t\n冯涛\tN\t夜下\t请吴主任审批\n");
  await page.click("#usePaste");
  await page.waitForSelector("#step2:not(.hidden)");
  await page.uncheck("#dropCols input[value='3']");
  await page.click("#run");
  const r4 = await page.evaluate(() => window.__deid.result);
  ok("paste: tsv parsed and mapped", r4.mapping.length === 2);
  ok("paste: residual name flagged", r4.residual.some((x) => x.includes("吴")), JSON.stringify(r4.residual));
  ok("paste: residual banner shown", await page.isVisible("#residual"));

  // 5) narrow screen: no horizontal page overflow
  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  ok("390px: no horizontal page scroll", overflow <= 0, `overflow=${overflow}`);
  await page.screenshot({ path: path.join(SP, "narrow.png"), fullPage: true });

  ok("no network requests", net.length === 0, net.join(" "));
  ok("no console errors", errors.length === 0, errors.join(" | "));
  await browser.close();
  for (const r of results) console.log(r.join("  "));
  process.exit(results.some((r) => r[0] === "FAIL") ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
