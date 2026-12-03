// Unsaved edits of a roster version (S08-Q1; S31 multi-assignment oncall extension):
// pure, immutable, with undo / redo. Nothing here judges whether an edit is allowed
// by the rules: the server does.

import type {
  Assignment,
  AssignmentInputPayload,
  AssignmentSlot,
  Cells,
  ConflictStrategy,
  Lock,
  OncallEntry,
  OncallSlot,
  RosterVersion,
  ServiceScope,
  ShiftType,
} from "../api/types";

interface Snapshot {
  cells: Cells;
  oncall: Record<string, OncallEntry[]>;
  locks: ReadonlySet<string>;
}

export interface Draft {
  readonly saved: Snapshot;
  readonly baseAssignments: readonly Assignment[];
  readonly cells: Cells;
  readonly oncall: Record<string, OncallEntry[]>;
  readonly lockKeys: ReadonlySet<string>;
  readonly dates: readonly string[];
  readonly past: readonly Snapshot[];
  readonly future: readonly Snapshot[];
  readonly dirty: boolean;
  readonly hasMultiAssignments: boolean;
  readonly locks: Lock[];
}

const key = (staff: string, date: string) => `${staff}|${date}`;

const SLOT_ORDER: Record<OncallSlot, number> = {
  standby: 0,
  oncall_tier2: 1,
  oncall_tier3: 2,
};

export function shiftSlotFromTags(tags: readonly string[] | undefined): AssignmentSlot {
  if (!tags || tags.length === 0) return "primary";
  const set = new Set(tags);
  if (set.has("standby")) return "standby";
  if (set.has("oncall_tier2") || set.has("tier2")) return "oncall_tier2";
  if (set.has("oncall_tier3") || set.has("tier3")) return "oncall_tier3";
  return "primary";
}

function sortOncall(entries: readonly OncallEntry[]): OncallEntry[] {
  return [...entries].sort((a, b) => SLOT_ORDER[a.slot] - SLOT_ORDER[b.slot] || a.shift_code.localeCompare(b.shift_code));
}

function sameOncallList(a: readonly OncallEntry[] | undefined, b: readonly OncallEntry[] | undefined): boolean {
  const x = a ?? [];
  const y = b ?? [];
  if (x.length !== y.length) return false;
  return x.every(
    (entry, i) =>
      entry.slot === y[i]?.slot &&
      entry.shift_code === y[i]?.shift_code &&
      entry.service_scope?.level === y[i]?.service_scope?.level &&
      entry.service_scope?.id === y[i]?.service_scope?.id,
  );
}

function sameOncall(a: Record<string, OncallEntry[]>, b: Record<string, OncallEntry[]>): boolean {
  const keysA = Object.keys(a).filter((k) => (a[k]?.length ?? 0) > 0);
  const keysB = Object.keys(b).filter((k) => (b[k]?.length ?? 0) > 0);
  if (keysA.length !== keysB.length) return false;
  return keysA.every((k) => sameOncallList(a[k], b[k]));
}

function sameLocks(a: ReadonlySet<string>, b: ReadonlySet<string>): boolean {
  return a.size === b.size && [...a].every((k) => b.has(k));
}

function sameCells(a: Cells, b: Cells): boolean {
  const codes = Object.keys(a);
  if (codes.length !== Object.keys(b).length) return false;
  return codes.every((c) => {
    const x = a[c];
    const y = b[c];
    return !!x && !!y && x.length === y.length && x.every((v, i) => v === y[i]);
  });
}

function hasAnyOncall(oncall: Record<string, OncallEntry[]>): boolean {
  return Object.values(oncall).some((list) => list.length > 0);
}

function make(
  saved: Snapshot,
  current: Snapshot,
  dates: readonly string[],
  past: readonly Snapshot[],
  future: readonly Snapshot[],
  baseAssignments: readonly Assignment[],
): Draft {
  return {
    saved,
    baseAssignments,
    cells: current.cells,
    oncall: current.oncall,
    lockKeys: current.locks,
    dates,
    past,
    future,
    dirty:
      !sameCells(saved.cells, current.cells) ||
      !sameOncall(saved.oncall, current.oncall) ||
      !sameLocks(saved.locks, current.locks),
    hasMultiAssignments: hasAnyOncall(current.oncall),
    locks: [...current.locks].sort().map((k) => {
      const [staff = "", date = ""] = k.split("|");
      return { staff, date };
    }),
  };
}

export function load(
  cells: Cells,
  locks: Lock[],
  dates: readonly string[],
  assignments?: readonly Assignment[],
): Draft {
  const oncall: Record<string, OncallEntry[]> = {};
  if (assignments) {
    for (const item of assignments) {
      if (item.is_external_support || item.slot === "primary") continue;
      const k = key(item.staff, item.date);
      const list = oncall[k] ?? [];
      list.push({
        slot: item.slot,
        shift_code: item.shift_code,
        ...(item.assignment_id ? { assignment_id: item.assignment_id } : {}),
        ...(item.service_scope ? { service_scope: item.service_scope } : {}),
      });
      oncall[k] = list;
    }
    for (const k of Object.keys(oncall)) {
      oncall[k] = sortOncall(oncall[k]!);
    }
  }
  const snap: Snapshot = { cells, oncall, locks: new Set(locks.map((l) => key(l.staff, l.date))) };
  return make(snap, snap, dates, [], [], assignments ? [...assignments] : []);
}

function current(d: Draft): Snapshot {
  return { cells: d.cells, oncall: d.oncall, locks: d.lockKeys };
}

export function isLocked(d: Draft, staff: string, index: number): boolean {
  const date = d.dates[index];
  return date !== undefined && d.lockKeys.has(key(staff, date));
}

export function setCell(d: Draft, staff: string, index: number, value: string): Draft {
  const row = d.cells[staff];
  if (!row || row[index] === value || isLocked(d, staff, index)) return d;
  const next = [...row];
  next[index] = value;
  const snap: Snapshot = { cells: { ...d.cells, [staff]: next }, oncall: d.oncall, locks: d.lockKeys };
  return make(d.saved, snap, d.dates, [...d.past, current(d)], [], d.baseAssignments);
}

export interface SwapCellTarget {
  staff: string;
  index: number;
}

/**
 * S43 AC-04: single-step atomic undoable primary-slot swap between two unlocked cells.
 * Preserves oncall entries, locks, and baseAssignments; returns original draft on no-op or guard hit.
 */
export function swapCells(d: Draft, a: SwapCellTarget, b: SwapCellTarget): Draft {
  if (a.staff === b.staff && a.index === b.index) return d;
  const rowA = d.cells[a.staff];
  const rowB = d.cells[b.staff];
  if (!rowA || !rowB) return d;
  if (d.dates[a.index] === undefined || d.dates[b.index] === undefined) return d;
  if (isLocked(d, a.staff, a.index) || isLocked(d, b.staff, b.index)) return d;

  const valA = rowA[a.index] ?? "";
  const valB = rowB[b.index] ?? "";
  if (valA === valB) return d;

  const nextCells: Cells = { ...d.cells };
  if (a.staff === b.staff) {
    const nextRow = [...rowA];
    nextRow[a.index] = valB;
    nextRow[b.index] = valA;
    nextCells[a.staff] = nextRow;
  } else {
    const nextRowA = [...rowA];
    const nextRowB = [...rowB];
    nextRowA[a.index] = valB;
    nextRowB[b.index] = valA;
    nextCells[a.staff] = nextRowA;
    nextCells[b.staff] = nextRowB;
  }

  const snap: Snapshot = { cells: nextCells, oncall: d.oncall, locks: d.lockKeys };
  return make(d.saved, snap, d.dates, [...d.past, current(d)], [], d.baseAssignments);
}

export interface BatchApplyOutcome {
  draft: Draft;
  applied: number;
  skippedLocked: number;
  skippedFilled: number;
}

/**
 * S34 T4: single-step undoable batch primary-slot edit with 3 orthogonal conflict strategies.
 * Matches server-side `domain/batch_ops.py::_can_apply_primary` semantics and preserves non-primary oncall.
 */
export function applyBatchCells(
  d: Draft,
  targets: readonly { staff: string; index: number }[],
  action: "fill" | "clear",
  shiftCode: string,
  strategy: ConflictStrategy,
  shifts: ReadonlyMap<string, ShiftType>,
): BatchApplyOutcome {
  const desired = action === "fill" ? shiftCode : "";
  const seen = new Set<string>();
  const nextCells: Cells = { ...d.cells };
  const clonedRows = new Set<string>();
  let applied = 0;
  let skippedLocked = 0;
  let skippedFilled = 0;

  for (const t of targets) {
    const row = nextCells[t.staff];
    const date = d.dates[t.index];
    if (!row || date === undefined) continue;
    const cellKey = key(t.staff, date);
    if (seen.has(cellKey)) continue;
    seen.add(cellKey);

    if (d.lockKeys.has(cellKey)) {
      skippedLocked += 1;
      continue;
    }

    const cur = row[t.index] ?? "";
    const hasNonPrimary = (d.oncall[cellKey]?.length ?? 0) > 0;
    let canApply = true;
    if (strategy === "skip_filled") {
      if (hasNonPrimary || (cur !== "" && shifts.get(cur)?.state === "work")) {
        canApply = false;
      }
    } else if (strategy === "empty_only") {
      if (action === "clear" || cur !== "" || hasNonPrimary) {
        canApply = false;
      }
    }

    if (!canApply) {
      skippedFilled += 1;
      continue;
    }
    if (cur === desired) continue;

    if (!clonedRows.has(t.staff)) {
      nextCells[t.staff] = [...row];
      clonedRows.add(t.staff);
    }
    nextCells[t.staff]![t.index] = desired;
    applied += 1;
  }

  if (applied === 0) {
    return { draft: d, applied: 0, skippedLocked, skippedFilled };
  }
  const snap: Snapshot = { cells: nextCells, oncall: d.oncall, locks: d.lockKeys };
  return {
    draft: make(d.saved, snap, d.dates, [...d.past, current(d)], [], d.baseAssignments),
    applied,
    skippedLocked,
    skippedFilled,
  };
}

export function setCellOncall(
  d: Draft,
  staff: string,
  date: string,
  slot: OncallSlot,
  shiftCode: string | null,
  serviceScope?: ServiceScope,
): Draft {
  const index = d.dates.indexOf(date);
  if (index < 0 || !d.cells[staff] || isLocked(d, staff, index)) return d;
  const k = key(staff, date);
  const existing = d.oncall[k] ?? [];
  const filtered = existing.filter((item) => item.slot !== slot);
  const nextList =
    shiftCode && shiftCode.trim()
      ? sortOncall([
          ...filtered,
          {
            slot,
            shift_code: shiftCode,
            ...(serviceScope ? { service_scope: serviceScope } : {}),
          },
        ])
      : filtered;
  if (sameOncallList(existing, nextList)) return d;
  const nextOncall = { ...d.oncall };
  if (nextList.length > 0) nextOncall[k] = nextList;
  else delete nextOncall[k];
  const snap: Snapshot = { cells: d.cells, oncall: nextOncall, locks: d.lockKeys };
  return make(d.saved, snap, d.dates, [...d.past, current(d)], [], d.baseAssignments);
}

export function toggleLock(d: Draft, staff: string, index: number): Draft {
  const date = d.dates[index];
  if (date === undefined || !d.cells[staff]) return d;
  const locks = new Set(d.lockKeys);
  const k = key(staff, date);
  if (locks.has(k)) locks.delete(k);
  else locks.add(k);
  return make(
    d.saved,
    { cells: d.cells, oncall: d.oncall, locks },
    d.dates,
    [...d.past, current(d)],
    [],
    d.baseAssignments,
  );
}

export const canUndo = (d: Draft) => d.past.length > 0;
export const canRedo = (d: Draft) => d.future.length > 0;

function requiresFullAssignments(item: Assignment, wardId?: string): boolean {
  if (item.slot !== "primary") return true;
  if (item.is_external_support) return true;
  if (item.night_status === "unknown") return true;
  const scope = item.service_scope;
  if (scope) {
    if (scope.level !== "ward") return true;
    if (wardId && scope.id && scope.id !== wardId) return true;
  }
  return false;
}

function toAssignmentInput(item: Assignment): AssignmentInputPayload {
  const out: AssignmentInputPayload = {
    assignment_id: item.assignment_id,
    staff: item.staff,
    date: item.date,
    slot: item.slot,
    shift_code: item.shift_code,
    service_scope: item.service_scope,
    segments: item.segments,
    paid_minutes: item.paid_minutes,
    source: item.source,
  };
  if (item.staff_id !== undefined && item.staff_id !== null) out.staff_id = item.staff_id;
  if (item.shift_version !== undefined && item.shift_version !== null) out.shift_version = item.shift_version;
  if (item.is_night !== undefined && item.is_night !== null) out.is_night = item.is_night;
  if (item.night_status !== undefined && item.night_status !== null) out.night_status = item.night_status;
  if (item.is_external_support) out.is_external_support = true;
  if (item.home_ward_id !== undefined && item.home_ward_id !== null) out.home_ward_id = item.home_ward_id;
  return out;
}

/** S26 (1B) AC-03 & R6-A P1-1: prevent legacy cells-only saves when rich assignment metadata exists. */
export function canLegacySave(
  roster: { has_multi_assignments?: boolean; assignments?: readonly Assignment[] } | null | undefined,
  wardId?: string,
): boolean {
  if (!roster || roster.has_multi_assignments) return false;
  if (roster.assignments && roster.assignments.some((a) => requiresFullAssignments(a, wardId))) {
    return false;
  }
  return true;
}

export function undo(d: Draft): Draft {
  const prev = d.past[d.past.length - 1];
  if (!prev) return d;
  return make(d.saved, prev, d.dates, d.past.slice(0, -1), [current(d), ...d.future], d.baseAssignments);
}

export function redo(d: Draft): Draft {
  const [next, ...rest] = d.future;
  if (!next) return d;
  return make(d.saved, next, d.dates, [...d.past, current(d)], rest, d.baseAssignments);
}

export interface CellChange {
  staff: string;
  index: number;
  before: string | undefined;
  after: string | undefined;
}

export function changedCells(d: Draft): CellChange[] {
  const out: CellChange[] = [];
  for (const [staff, row] of Object.entries(d.cells)) {
    const before = d.saved.cells[staff];
    row.forEach((after, index) => {
      const date = d.dates[index];
      const primaryChanged = before?.[index] !== after;
      const oncallChanged =
        date !== undefined && !sameOncallList(d.saved.oncall[key(staff, date)], d.oncall[key(staff, date)]);
      if (primaryChanged || oncallChanged) {
        out.push({ staff, index, before: before?.[index], after });
      }
    });
  }
  return out;
}

/**
 * Build the request payload for `/rosters/validate`, `/rosters/cell-candidates`, and `POST /rosters`.
 * Preserves legacy cells-only payload ONLY when no oncall, cross-ward support, or unknown-night
 * metadata exists; otherwise emits full assignments preserving untouched cells & external supporters.
 */
export function buildRosterPayload(
  d: Draft,
  roster: Pick<RosterVersion, "assignments" | "has_multi_assignments"> | null | undefined,
  wardId: string,
): { cells: Cells; assignments?: AssignmentInputPayload[] } {
  const sourceAssignments = d.baseAssignments.length > 0 ? d.baseAssignments : (roster?.assignments ?? []);
  const needsFullAssignments =
    d.hasMultiAssignments ||
    Boolean(roster?.has_multi_assignments) ||
    sourceAssignments.length > 0;
  if (!needsFullAssignments) {
    return { cells: d.cells };
  }

  const origPrimaryByKey = new Map<string, Assignment>();
  const origOncallByKey = new Map<string, Assignment>();
  const externalSupportRows: Assignment[] = [];
  for (const item of sourceAssignments) {
    if (item.is_external_support) {
      externalSupportRows.push(item);
      continue;
    }
    if (item.slot === "primary") {
      const ck = key(item.staff, item.date);
      if (!origPrimaryByKey.has(ck)) origPrimaryByKey.set(ck, item);
    } else {
      const ok = `${item.staff}|${item.date}|${item.slot}|${item.shift_code}`;
      if (!origOncallByKey.has(ok)) origOncallByKey.set(ok, item);
    }
  }

  const defaultScope: ServiceScope = { level: "ward", id: wardId };
  const assignments: AssignmentInputPayload[] = [];
  for (const staff of Object.keys(d.cells).sort()) {
    const row = d.cells[staff] ?? [];
    const savedRow = d.saved.cells[staff];
    for (let index = 0; index < d.dates.length; index += 1) {
      const date = d.dates[index]!;
      const code = row[index] ?? "";
      const savedCode = savedRow?.[index] ?? "";
      const cellKey = key(staff, date);
      if (code) {
        const orig = origPrimaryByKey.get(cellKey);
        if (orig && code === savedCode && orig.shift_code === code) {
          // Untouched local cell: preserve original assignment verbatim (including float-out scope,
          // frozen segments, is_night / night_status, staff_id, source).
          assignments.push(toAssignmentInput(orig));
        } else {
          // Edited local cell: send fresh shift_code and clear stale frozen metadata so server
          // resolves current template metadata cleanly. Always preserve orig.service_scope
          // (never silently rewrite a float-out cell's service_scope back to defaultScope,
          // even when switching to rest/off).
          assignments.push({
            ...(orig?.assignment_id ? { assignment_id: orig.assignment_id } : {}),
            ...(orig?.staff_id ? { staff_id: orig.staff_id } : {}),
            staff,
            date,
            slot: "primary",
            shift_code: code,
            service_scope: orig?.service_scope ?? defaultScope,
          });
        }
      }
      for (const oc of d.oncall[cellKey] ?? []) {
        const origOc = origOncallByKey.get(`${staff}|${date}|${oc.slot}|${oc.shift_code}`);
        const scopeUnchanged =
          origOc &&
          (!oc.service_scope ||
            (oc.service_scope.level === origOc.service_scope.level &&
              oc.service_scope.id === origOc.service_scope.id));
        if (origOc && scopeUnchanged) {
          assignments.push(toAssignmentInput(origOc));
        } else {
          assignments.push({
            ...(oc.assignment_id ? { assignment_id: oc.assignment_id } : {}),
            staff,
            date,
            slot: oc.slot,
            shift_code: oc.shift_code,
            service_scope: oc.service_scope ?? defaultScope,
          });
        }
      }
    }
  }
  for (const ext of externalSupportRows) {
    assignments.push(toAssignmentInput(ext));
  }
  return { cells: d.cells, assignments };
}
