// Totals shown around the roster grid (S24 AC-03). Every number comes from the
// server's instant validation; nothing is counted here. While a check is pending the
// old numbers are hidden rather than shown as current.

import type { ShiftType, Validation } from "../api/types";

const PENDING = "…";
const MISSING = "—";

export interface DayCountRow {
  code: string;
  name: string;
  cells: { iso: string; text: string; violated: boolean }[];
}

export function dayCountRows(
  shifts: ReadonlyMap<string, ShiftType>,
  dates: string[],
  validation: Validation | null,
  pending: boolean,
): DayCountRow[] {
  const work = [...shifts.values()].filter((s) => s.state === "work").sort((a, b) => a.sort_order - b.sort_order);
  const flagged = new Set(
    (validation?.violations ?? [])
      .filter((v) => v.staff === null)
      .flatMap((v) => v.dates.flatMap((d) => v.shift_codes.map((c) => `${d}|${c}`))),
  );
  return work.map((s) => ({
    code: s.code,
    name: s.display_name,
    cells: dates.map((iso) => {
      const count = validation?.day_counts?.[iso]?.[s.code];
      return {
        iso,
        text: pending ? PENDING : count === undefined ? MISSING : String(count),
        violated: !pending && flagged.has(`${iso}|${s.code}`),
      };
    }),
  }));
}

export function staffTotalText(
  validation: Validation | null,
  code: string,
  pending: boolean,
): { nights: string; hours: string } {
  if (pending) return { nights: PENDING, hours: PENDING };
  const totals = validation?.staff_totals?.[code];
  if (!totals) return { nights: MISSING, hours: MISSING };
  return { nights: String(totals.nights), hours: String(Math.round(totals.paid_minutes / 6) / 10) };
}
