import type { Assignment, MonthlyRosterResponse, Period, RosterVersion } from "./api/types";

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

export type PrintViewPhase = "forbidden" | "loading" | "error" | "ready";

/** R3-B: Resolve PrintView phase so initial fetch failures surface an explicit error state
 * instead of staying stuck on the fullscreen loading spinner.
 */
export function evaluatePrintViewPhase(
  input: PrintReadinessInput & { anyLoading: boolean; error: string | null },
): { phase: PrintViewPhase; published: boolean; error: string | null } {
  if (!input.wardId) {
    return { phase: "forbidden", published: false, error: null };
  }
  if (input.error && !input.anyLoading) {
    return { phase: "error", published: false, error: input.error };
  }
  const state = evaluatePrintState(input);
  if (!state.ready) {
    return { phase: "loading", published: false, error: null };
  }
  return { phase: "ready", published: state.published, error: null };
}

export interface PrintMonthlyPhaseInput {
  wardId: string | undefined;
  month: string;
  isNurse: boolean;
  data: MonthlyRosterResponse | undefined;
  shiftsLoaded: boolean;
  anyLoading: boolean;
  anyStale: boolean;
  error: string | null;
}

/** R3-B: Resolve PrintMonthlyView phase so initial fetch failures surface an explicit error state
 * instead of staying stuck on the fullscreen loading spinner.
 */
export function evaluatePrintMonthlyPhase(
  input: PrintMonthlyPhaseInput,
): { phase: PrintViewPhase; draft: boolean; error: string | null } {
  if (!input.wardId) {
    return { phase: "forbidden", draft: false, error: null };
  }
  if (input.error && !input.anyLoading) {
    return { phase: "error", draft: false, error: input.error };
  }
  const ready = Boolean(
    !input.anyLoading &&
      !input.anyStale &&
      input.data &&
      input.shiftsLoaded &&
      input.data.ward_id === input.wardId &&
      input.data.month === input.month,
  );
  if (!ready || !input.data) {
    return { phase: "loading", draft: false, error: null };
  }
  const hasViolations =
    !input.isNurse && Boolean(input.data.periods.some((p) => (p.hard_violations ?? 0) > 0));
  const draft = !input.isNurse && Boolean(input.data.has_draft_weeks || hasViolations);
  return { phase: "ready", draft, error: null };
}

export interface MonthlyExportDescriptorInput {
  wardId: string;
  requestedMonth: string;
  isNurse: boolean;
  data: MonthlyRosterResponse | undefined;
  loading: boolean;
  stale: boolean;
}

/** R3-B: Bind monthly export URL & filename strictly to the loaded month snapshot so switching
 * months can never stamp a previous month's draft/published status onto the new month's filename.
 */
export function resolveMonthlyExportDescriptor(input: MonthlyExportDescriptorInput): {
  canExport: boolean;
  month: string;
  hasDraft: boolean;
  url: string;
  filename: string;
} {
  const snapshotMatches = Boolean(
    input.data &&
      !input.loading &&
      !input.stale &&
      input.data.ward_id === input.wardId &&
      input.data.month === input.requestedMonth,
  );
  const loadedMonth = input.data?.month ?? input.requestedMonth;
  const loadedHasDraft = Boolean(input.data?.has_draft_weeks);
  const canExport = Boolean(
    snapshotMatches && input.data && (!input.isNurse || input.data.periods.length > 0),
  );
  return {
    canExport,
    month: loadedMonth,
    hasDraft: loadedHasDraft,
    url: `/wards/${input.wardId}/rosters/monthly/export.xlsx?month=${encodeURIComponent(loadedMonth)}`,
    filename: `月度排班-${loadedMonth}${loadedHasDraft ? "-草案" : ""}.xlsx`,
  };
}

function sanitizeDownloadFilename(raw: string): string | null {
  const cleaned = raw
    .replace(/[\r\n\0]/g, "")
    .trim()
    .split(/[\\/]/)
    .pop()
    ?.trim();
  if (!cleaned || cleaned === "." || cleaned === "..") {
    return null;
  }
  return cleaned;
}

/** R4-B P2-2: Parse RFC 5987 (`filename*=UTF-8''...`) or RFC 6266 (`filename="..."`)
 * from a server `Content-Disposition` header, preferring `filename*` when both exist.
 */
export function parseContentDispositionFilename(header: string | null | undefined): string | null {
  if (!header) return null;

  const extMatch = header.match(/(?:^|;\s*)filename\*\s*=\s*(?:"([^"]*)"|([^;\r\n]+))/i);
  if (extMatch) {
    const rawExt = (extMatch[1] ?? extMatch[2] ?? "").trim();
    const rfc5987 = rawExt.match(/^([^']*)'[^']*'(.*)$/);
    const charset = (rfc5987?.[1] ?? "utf-8").trim().toLowerCase();
    const encoded = (rfc5987 ? (rfc5987[2] ?? "") : rawExt).trim();
    if (encoded && (charset === "" || charset === "utf-8" || charset === "utf8")) {
      try {
        const decoded = decodeURIComponent(encoded);
        const safe = sanitizeDownloadFilename(decoded);
        if (safe) return safe;
      } catch {
        // Fall through to plain filename= or caller fallback on malformed percent-encoding
      }
    }
  }

  const plainMatch = header.match(/(?:^|;\s*)filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;\r\n]+))/i);
  if (plainMatch) {
    const rawPlain =
      plainMatch[1] !== undefined
        ? plainMatch[1].replace(/\\(.)/g, "$1")
        : (plainMatch[2] ?? "").trim();
    const safe = sanitizeDownloadFilename(rawPlain);
    if (safe) return safe;
  }

  return null;
}

/** R4-B P2-2: Prefer the authoritative server `Content-Disposition` filename over client fallback. */
export function resolveDownloadFilename(
  contentDisposition: string | null | undefined,
  fallbackFilename: string,
): string {
  return parseContentDispositionFilename(contentDisposition) ?? fallbackFilename;
}
