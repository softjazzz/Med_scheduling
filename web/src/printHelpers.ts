import type { Assignment, Period, RosterVersion } from "./api/types";

export const SLOT_ORDER: Record<string, number> = {
  primary: 0,
  standby: 1,
  oncall_tier2: 2,
  oncall_tier3: 3,
};

export interface PrintReadinessInput {
  wardId: string | undefined;
  periodId: string;
  version: number;
  period: Period | undefined;
  roster: RosterVersion | undefined;
  staffLoaded: boolean;
  shiftsLoaded: boolean;
  anyLoadingOrStale: boolean;
}

/** P1-18(a): Evaluate whether PrintView may render and strip the draft watermark.
 *
 * Strictly requires all queries non-loading & non-stale AND payload identity
 * (period.id, roster.version) to match the active props so a stale draft snapshot
 * can NEVER be misrendered without the draft watermark while switching versions.
 */
export function evaluatePrintState(input: PrintReadinessInput): {
  ready: boolean;
  published: boolean;
} {
  const ready = Boolean(
    input.wardId &&
      !input.anyLoadingOrStale &&
      input.period &&
      input.roster &&
      input.staffLoaded &&
      input.shiftsLoaded &&
      input.period.id === input.periodId &&
      input.roster.version === input.version,
  );
  if (!ready || !input.period || !input.roster) {
    return { ready: false, published: false };
  }
  const published =
    input.period.published_version === input.version && input.roster.hard_violations === 0;
  return { ready: true, published };
}

/** P1-18(b): Group non-primary (on-call) shift codes by `staff|date` in deterministic slot order. */
export function buildOncallByCell(assignments: readonly Assignment[] | undefined): Map<string, string[]> {
  const raw = new Map<string, { order: number; code: string }[]>();
  for (const item of assignments ?? []) {
    if (item.slot === "primary") continue;
    const key = `${item.staff}|${item.date}`;
    const list = raw.get(key) ?? [];
    list.push({ order: SLOT_ORDER[item.slot] ?? 99, code: item.shift_code });
    raw.set(key, list);
  }
  const out = new Map<string, string[]>();
  for (const [k, list] of raw.entries()) {
    list.sort((a, b) => a.order - b.order || a.code.localeCompare(b.code));
    out.set(k, list.map((x) => x.code));
  }
  return out;
}

/** P1-18(b): Format a monthly matrix/print cell combining primary and on-call shift codes. */
export function formatMonthlyCell(
  primaryCode: string,
  oncallCodes: readonly string[],
  emptyFallback = "",
): string {
  if (primaryCode && oncallCodes.length > 0) {
    return `${primaryCode} + ${oncallCodes.join(" + ")}`;
  }
  if (oncallCodes.length > 0) {
    return oncallCodes.join(" + ");
  }
  return primaryCode || emptyFallback;
}
