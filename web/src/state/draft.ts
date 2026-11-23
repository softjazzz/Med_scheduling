// Unsaved edits of a roster version (S08-Q1): pure, immutable, with undo / redo.
// Nothing here judges whether an edit is allowed by the rules: the server does.

import type { Cells, Lock } from "../api/types";

interface Snapshot {
  cells: Cells;
  locks: ReadonlySet<string>;
}

export interface Draft {
  readonly saved: Snapshot;
  readonly cells: Cells;
  readonly lockKeys: ReadonlySet<string>;
  readonly dates: readonly string[];
  readonly past: readonly Snapshot[];
  readonly future: readonly Snapshot[];
  readonly dirty: boolean;
  readonly locks: Lock[];
}

const key = (staff: string, date: string) => `${staff}|${date}`;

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

function make(
  saved: Snapshot,
  current: Snapshot,
  dates: readonly string[],
  past: readonly Snapshot[],
  future: readonly Snapshot[],
): Draft {
  return {
    saved,
    cells: current.cells,
    lockKeys: current.locks,
    dates,
    past,
    future,
    dirty: !sameCells(saved.cells, current.cells) || !sameLocks(saved.locks, current.locks),
    locks: [...current.locks].sort().map((k) => {
      const [staff = "", date = ""] = k.split("|");
      return { staff, date };
    }),
  };
}

export function load(cells: Cells, locks: Lock[], dates: readonly string[]): Draft {
  const snap = { cells, locks: new Set(locks.map((l) => key(l.staff, l.date))) };
  return make(snap, snap, dates, [], []);
}

function current(d: Draft): Snapshot {
  return { cells: d.cells, locks: d.lockKeys };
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
  const snap = { cells: { ...d.cells, [staff]: next }, locks: d.lockKeys };
  return make(d.saved, snap, d.dates, [...d.past, current(d)], []);
}

export function toggleLock(d: Draft, staff: string, index: number): Draft {
  const date = d.dates[index];
  if (date === undefined || !d.cells[staff]) return d;
  const locks = new Set(d.lockKeys);
  const k = key(staff, date);
  if (locks.has(k)) locks.delete(k);
  else locks.add(k);
  return make(d.saved, { cells: d.cells, locks }, d.dates, [...d.past, current(d)], []);
}

export const canUndo = (d: Draft) => d.past.length > 0;
export const canRedo = (d: Draft) => d.future.length > 0;

/** S26 (1B) AC-03: prevent legacy cells-only saves against multi-assignment versions. */
export function canLegacySave(
  roster: { has_multi_assignments?: boolean } | null | undefined,
): boolean {
  return !!roster && !roster.has_multi_assignments;
}

export function undo(d: Draft): Draft {
  const prev = d.past[d.past.length - 1];
  if (!prev) return d;
  return make(d.saved, prev, d.dates, d.past.slice(0, -1), [current(d), ...d.future]);
}

export function redo(d: Draft): Draft {
  const [next, ...rest] = d.future;
  if (!next) return d;
  return make(d.saved, next, d.dates, [...d.past, current(d)], rest);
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
      if (before?.[index] !== after) out.push({ staff, index, before: before?.[index], after });
    });
  }
  return out;
}
