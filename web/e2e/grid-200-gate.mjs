// S08 AC-09 / S41 AC-01: verdicts for the 200-person desktop scroll measurement.
// local (default): the 2026-10-24 criteria, unchanged. ci (explicit NSCHED_PERF_PROFILE=ci,
// set only by .github/workflows/ci.yml): p95 is reported, not blocking, because 60 Hz vsync
// quantises it (33ms == at most 3 of 66 frames dropped) and shared runners drop ~5% of frames
// on their own; max <= 100ms stays blocking and no >50ms long task becomes blocking.
// Never drops samples or retries.

export function resolvePerfProfile(env) {
  const value = env.NSCHED_PERF_PROFILE;
  if (value === undefined || value === "") return "local";
  if (value === "ci") return "ci";
  throw new Error(`NSCHED_PERF_PROFILE must be unset or "ci" (got ${JSON.stringify(value)})`);
}

export function desktopScrollVerdicts(profile, { p95Ms, maxFrameMs, longTasks }) {
  if (profile !== "local" && profile !== "ci") throw new Error(`unknown perf profile ${profile}`);
  const ci = profile === "ci";
  return [
    { label: `200/1440: scroll frame p95 <= 33ms (${p95Ms.toFixed(2)}ms)`, pass: p95Ms <= 33, blocking: !ci },
    { label: `200/1440: maximum frame <= 100ms (${maxFrameMs.toFixed(2)}ms)`, pass: maxFrameMs <= 100, blocking: true },
    { label: `200/1440: no >50ms long task during scrolling (${longTasks.length})`, pass: longTasks.length === 0, blocking: ci },
  ];
}
