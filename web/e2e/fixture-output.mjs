// Regression for browser-fixture API output backpressure, through real HTTP.
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { runBrowserAcceptance } from "./browser-fixture.mjs";

export async function verifyFixtureOutput({ baseUrl, wardId, token }) {
  // FastAPI ignores this query parameter. The real access logger still writes it.
  // Bounded >192 KiB of synthetic log output exceeds the old unread pipe buffer.
  const padding = "x".repeat(8192);
  for (let index = 1; index <= 24; index++) {
    const response = await fetch(`${baseUrl}/api/v1/wards/${wardId}/periods?synthetic_output_probe=${padding}`, {
      headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(1500),
    });
    assert.equal(response.status, 200);
    assert.ok(Array.isArray(await response.json()));
    console.log(`OUTPUT_PROBE ${index}/24: HTTP 200`);
  }
  return ["real API remains responsive after >192 KiB synthetic access-log output"];
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runBrowserAcceptance(verifyFixtureOutput).catch((error) => { console.error(`OUTPUT_PROBE FAILED: ${error.name}: ${error.message}`); process.exitCode = 1; });
}
