// Isolated S22 browser fixture. It intentionally does not change the shared fixture:
// this one can start a real solve worker on demand for repair acceptance checks.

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

export async function runAbsenceAcceptance(verify) {
  const dist = path.join(repo, "web", "dist");
  if (!existsSync(path.join(dist, "index.html"))) throw new Error("Run npm run build first");
  const work = mkdtempSync(path.join(tmpdir(), "nsched-absence-acceptance-"));
  const uvGuess = path.join(process.env.APPDATA ?? "", "Python", "Python311", "Scripts", "uv.exe");
  const uv = process.env.NSCHED_UV ?? (existsSync(uvGuess) ? uvGuess : "uv");
  const children = [];
  const privacyEnv = {
    NSCHED_PRIVACY_ACTIVE_KEY_ID: "synthetic-absence-v1",
    NSCHED_PRIVACY_KEYS_JSON: JSON.stringify({ "synthetic-absence-v1": randomBytes(32).toString("base64") }),
  };
  const start = (args, extraEnv = {}, captureStdout = false) => {
    const child = spawn(uv, ["run", "--project", "api", ...args], {
      cwd: repo,
      env: {
        ...process.env,
        UV_PROJECT_ENVIRONMENT:
          process.env.UV_PROJECT_ENVIRONMENT ?? path.join(process.env.LOCALAPPDATA ?? "", "nsched", "venv-api"),
        PYTHONUTF8: "1",
        ...extraEnv,
        ...privacyEnv,
      },
      stdio: ["pipe", captureStdout ? "pipe" : "ignore", "pipe"],
    });
    children.push(child);
    child.stderr.resume();
    return child;
  };
  const killTree = (child) => {
    if (!child || child.exitCode !== null) return;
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
    const serviceEnv = {
      NSCHED_DATABASE_DSN: info.dsn,
      NSCHED_WEB_DIST: dist,
      NSCHED_BRIDGE_URL: "fake",
    };
    start(
      ["uvicorn", "nsched_api.app:create_app", "--factory", "--host", "127.0.0.1", "--port", String(port)],
      serviceEnv,
    );
    const deadline = Date.now() + 60000;
    while (true) {
      try {
        if ((await fetch(`${baseUrl}/api/v1/me`)).status) break;
      } catch {
        // waiting for the private API
      }
      if (Date.now() >= deadline) throw new Error("Temporary API startup timed out");
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    let worker = null;
    const startWorker = () => {
      worker ??= start(["python", "-m", "nsched_api.worker"], serviceEnv);
      return worker;
    };
    browserServer = await chromium.launchServer({
      executablePath: process.env.CHROME_PATH ?? "C:/Program Files/Google/Chrome/Application/chrome.exe",
      headless: true,
    });
    browser = await chromium.connect(browserServer.wsEndpoint());
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    const expectedResponses = [];
    let failedResourceConsole = 0;
    const expectResponse = (status, pathname) => expectedResponses.push({ status, pathname, seen: false });
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error" && /Failed to load resource/.test(message.text())) {
        failedResourceConsole += 1;
      } else if (message.type() === "error" || (message.type() === "warning" && /antd|React/.test(message.text()))) {
        errors.push(message.text());
      }
    });
    page.on("requestfailed", (request) => errors.push(`${request.method()} ${new URL(request.url()).pathname} failed`));
    page.on("response", (response) => {
      if (response.status() < 400) return;
      const pathname = new URL(response.url()).pathname;
      const expected = expectedResponses.find((item) => !item.seen && item.status === response.status() && item.pathname === pathname);
      if (expected) expected.seen = true;
      else errors.push(`${response.status()} ${pathname}`);
    });
    await page.goto(baseUrl);
    await page.getByPlaceholder("nst_...").fill(info.head_nurse_token);
    await page.getByRole("button", { name: /^登\s*录$/ }).click();
    await page.getByText("排班工作台").first().waitFor();
    const checks = await verify({
      page,
      browser,
      baseUrl,
      wardId: info.ward,
      token: info.head_nurse_token,
      nurseToken: info.nurse_token,
      startWorker,
      expectResponse,
    });
    for (const check of checks) console.log(`ok ${check}`);
    const unseen = expectedResponses.filter((item) => !item.seen);
    if (unseen.length) errors.push(`Expected HTTP failures were not observed: ${JSON.stringify(unseen)}`);
    const seenExpected = expectedResponses.length - unseen.length;
    if (failedResourceConsole > seenExpected) {
      errors.push(`${failedResourceConsole - seenExpected} unexpected failed-resource console message(s)`);
    }
    if (errors.length) throw new Error(errors.join(" | "));
    console.log(`ABSENCE ACCEPTANCE PASSED (${checks.length} checks): no unexpected browser or network errors`);
  } catch (error) {
    const page = browser?.contexts()[0]?.pages()[0];
    if (page) {
      const output = path.join(repo, "web", "e2e", "out");
      mkdirSync(output, { recursive: true });
      const screenshot = path.join(output, "absence-failure.png");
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
          new Promise((resolve) => {
            timer = setTimeout(resolve, 10000);
          }),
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
        const timer = setTimeout(() => {
          killTree(environment);
          resolve();
        }, 20000);
        environment.once("exit", () => {
          clearTimeout(timer);
          resolve();
        });
      });
    }
    if (path.dirname(work) !== path.resolve(tmpdir()) || !path.basename(work).startsWith("nsched-absence-acceptance-")) {
      throw new Error("Refusing to remove an unexpected absence fixture directory");
    }
    rmSync(work, { recursive: true, force: true });
  }
}
