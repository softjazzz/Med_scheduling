// Shared isolated browser fixture for focused acceptance checks. No solver worker.
// Uses synthetic demo data, a private temporary PostgreSQL instance and FakeBridge.

import { spawn, spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");

export async function runBrowserAcceptance(verify, { withWorker = false } = {}) {
  const dist = path.join(repo, "web", "dist");
  if (!existsSync(path.join(dist, "index.html"))) throw new Error("Run npm run build first");
  const work = mkdtempSync(path.join(tmpdir(), "nsched-browser-acceptance-"));
  const uvGuess = path.join(process.env.APPDATA ?? "", "Python", "Python311", "Scripts", "uv.exe");
  const uv = process.env.NSCHED_UV ?? (existsSync(uvGuess) ? uvGuess : "uv");
  const privacyEnv = {
    NSCHED_PRIVACY_ACTIVE_KEY_ID: "synthetic-browser-v1",
    NSCHED_PRIVACY_KEYS_JSON: JSON.stringify({ "synthetic-browser-v1": randomBytes(32).toString("base64") }),
  };
  const children = [];
  const start = (args, extraEnv = {}, captureStdout = false) => {
    const child = spawn(uv, ["run", "--project", "api", ...args], {
      cwd: repo,
      env: {
        ...process.env,
        UV_PROJECT_ENVIRONMENT: process.env.UV_PROJECT_ENVIRONMENT ?? path.join(process.env.LOCALAPPDATA ?? "", "nsched", "venv-api"),
        PYTHONUTF8: "1",
        ...extraEnv,
        ...privacyEnv,
      },
      // Only the environment emits a JSON protocol. Unread API logs can fill a pipe.
      stdio: ["pipe", captureStdout ? "pipe" : "ignore", "pipe"],
    });
    children.push(child);
    child.stderr.resume();
    return child;
  };
  const killTree = (child) => {
    if (child.exitCode !== null) return;
    if (process.platform === "win32") spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"]);
    else child.kill("SIGTERM");
  };
  let browser;
  let browserServer;
  try {
    const environment = start(["python", "tools/dev/e2e_env.py", work], {}, true);
    const info = await new Promise((resolve, reject) => {
      let output = "";
      environment.stdout.on("data", (chunk) => {
        output += chunk.toString("utf8");
        if (output.includes("\n")) resolve(JSON.parse(output.slice(0, output.indexOf("\n"))));
      });
      environment.once("exit", (code) => reject(new Error(`Temporary environment exited (${code})`)));
      environment.once("error", reject);
    });
    const port = await new Promise((resolve) => {
      const server = createServer();
      server.listen(0, "127.0.0.1", () => {
        const assigned = server.address().port;
        server.close(() => resolve(assigned));
      });
    });
    const baseUrl = `http://127.0.0.1:${port}`;
    start(["uvicorn", "nsched_api.app:create_app", "--factory", "--host", "127.0.0.1", "--port", String(port)], {
      NSCHED_DATABASE_DSN: info.dsn,
      NSCHED_WEB_DIST: dist,
      NSCHED_BRIDGE_URL: "fake",
    });
    if (withWorker) {
      start(["python", "-m", "nsched_api.worker"], { NSCHED_DATABASE_DSN: info.dsn });
    }
    const deadline = Date.now() + 60000;
    while (true) {
      try {
        if ((await fetch(`${baseUrl}/api/v1/me`)).status) break;
      } catch { /* waiting for the temporary API */ }
      if (Date.now() >= deadline) throw new Error("Temporary API startup timed out");
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    browserServer = await chromium.launchServer({
      executablePath: process.env.CHROME_PATH ?? "C:/Program Files/Google/Chrome/Application/chrome.exe",
      headless: true,
    });
    browser = await chromium.connect(browserServer.wsEndpoint());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    const expectedFailures = [];
    const expectedConsole = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error" || (message.type() === "warning" && /antd|React/.test(message.text()))) {
        const text = message.text();
        const i = expectedConsole.findIndex((needle) => text.includes(needle));
        if (i >= 0) expectedConsole.splice(i, 1);
        else errors.push(text);
      }
    });
    page.on("requestfailed", (request) => errors.push(`${request.method()} ${new URL(request.url()).pathname} failed`));
    page.on("response", (response) => {
      if (response.status() >= 400) {
        const key = `${response.status()} ${new URL(response.url()).pathname}`;
        const i = expectedFailures.findIndex((e) => key.startsWith(e));
        if (i >= 0) expectedFailures.splice(i, 1);
        else errors.push(key);
      }
    });
    await page.goto(baseUrl);
    await page.getByPlaceholder("nst_...").fill(info.head_nurse_token);
    await page.getByRole("button", { name: /^登\s*录$/ }).click();
    await page.getByText("排班工作台").first().waitFor();
    const checks = await verify({
      page,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      nurseToken: info.nurse_token,
      nursingDeptToken: info.nursing_dept_token,
      deptHeadNurseToken: info.dept_head_nurse_token,
      specialistToken: info.specialist_token,
      expectedFailures,
      expectedConsole,
      grid: info.grid,
      multiward: info.multiward,
      fixtures: info.fixtures,
      s32: info.s32,
      s33: info.s33,
      s35: info.s35,
      s36: info.s36,
      s37: info.s37,
      s38: info.s38,
    });
    for (const check of checks) console.log(`ok ${check}`);
    if (expectedFailures.length || expectedConsole.length) {
      errors.push(`Unconsumed expected failures: ${JSON.stringify({ expectedFailures, expectedConsole })}`);
    }
    if (errors.length) throw new Error(errors.join(" | "));
    console.log(`BROWSER ACCEPTANCE PASSED (${checks.length} checks): no browser or network errors`);
  } catch (error) {
    const page = browser?.contexts()[0]?.pages()[0];
    if (page) {
      const output = path.join(repo, "web", "e2e", "out");
      mkdirSync(output, { recursive: true });
      const screenshot = path.join(output, "focused-failure.png");
      await page.screenshot({ path: screenshot, fullPage: true, timeout: 5000 }).catch(() => undefined);
      console.error(`Browser failure screenshot: ${screenshot}`);
    }
    throw error;
  } finally {
    if (browserServer) {
      let timer;
      try {
        await Promise.race([
          browserServer.close().catch(() => undefined),
          new Promise((resolve) => { timer = setTimeout(resolve, 10000); }),
        ]);
      } finally {
        clearTimeout(timer);
        killTree(browserServer.process());
      }
    }
    for (const child of children.slice(1)) killTree(child);
    const environment = children[0];
    if (environment && environment.exitCode === null) {
      environment.stdin.end();
      await new Promise((resolve) => {
        const timer = setTimeout(() => { killTree(environment); resolve(); }, 20000);
        environment.once("exit", () => { clearTimeout(timer); resolve(); });
      });
    }
    if (path.dirname(work) !== path.resolve(tmpdir()) || !path.basename(work).startsWith("nsched-browser-acceptance-")) {
      throw new Error("Refusing to remove an unexpected browser fixture directory");
    }
    rmSync(work, { recursive: true, force: true });
  }
}
