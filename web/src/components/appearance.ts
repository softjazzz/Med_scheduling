// S34 T5: Workbench card appearance preferences (localStorage) & nursing group helpers.

import type { Cells } from "../api/types";

export type GridDensity = "comfortable" | "compact";

export interface CardAppearance {
  density: GridDensity;
  showHours: boolean;
  showGroupBadge: boolean;
}

export const APPEARANCE_STORAGE_KEY = "nsched.workbench.appearance.v1";

export const DEFAULT_APPEARANCE: CardAppearance = {
  density: "comfortable",
  showHours: true,
  showGroupBadge: false,
};

export function loadAppearance(): CardAppearance {
  try {
    const raw = globalThis.localStorage?.getItem(APPEARANCE_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_APPEARANCE };
    const parsed = JSON.parse(raw) as Partial<CardAppearance> | null;
    if (!parsed || typeof parsed !== "object") return { ...DEFAULT_APPEARANCE };
    return {
      density: parsed.density === "compact" ? "compact" : "comfortable",
      showHours: typeof parsed.showHours === "boolean" ? parsed.showHours : DEFAULT_APPEARANCE.showHours,
      showGroupBadge:
        typeof parsed.showGroupBadge === "boolean"
          ? parsed.showGroupBadge
          : DEFAULT_APPEARANCE.showGroupBadge,
    };
  } catch {
    return { ...DEFAULT_APPEARANCE };
  }
}

export function saveAppearance(next: CardAppearance): void {
  try {
    globalThis.localStorage?.setItem(APPEARANCE_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // ignore storage quota / private mode errors
  }
}

/** Extract nursing group name from staff.labels (`group:*` or `*组`). */
export function extractNursingGroup(labels: readonly string[] | undefined): string {
  if (!labels || labels.length === 0) return "";
  for (const label of labels) {
    const trimmed = label.trim();
    if (!trimmed) continue;
    if (trimmed.toLowerCase().startsWith("group:")) {
      return trimmed.slice(6).trim();
    }
    if (trimmed.endsWith("组")) {
      return trimmed;
    }
  }
  return "";
}

export interface GroupableRow {
  code: string;
  group?: string;
}

/** Sort rows by nursing group ascending (ungrouped last), then by staff code. */
export function sortRowsByGroup<T extends GroupableRow>(rows: readonly T[]): T[] {
  return [...rows].sort((a, b) => {
    const ga = a.group?.trim() ?? "";
    const gb = b.group?.trim() ?? "";
    if (ga && !gb) return -1;
    if (!ga && gb) return 1;
    const cmp = ga.localeCompare(gb, "zh-CN");
    if (cmp !== 0) return cmp;
    return a.code.localeCompare(b.code);
  });
}

export type GroupSyncState = "same" | "stagger";

/**
 * For each cell `${code}|${date}` belonging to a group with >= 2 members who have a shift on that day,
 * mark `"same"` if all assigned group members share the same shift code, or `"stagger"` otherwise.
 */
export function computeGroupSyncMap(
  rows: readonly GroupableRow[],
  dates: readonly string[],
  cells: Cells,
): Map<string, GroupSyncState> {
  const byGroup = new Map<string, string[]>();
  for (const row of rows) {
    const g = row.group?.trim();
    if (!g) continue;
    const list = byGroup.get(g) ?? [];
    list.push(row.code);
    byGroup.set(g, list);
  }
  const result = new Map<string, GroupSyncState>();
  for (const members of byGroup.values()) {
    if (members.length < 2) continue;
    for (let i = 0; i < dates.length; i += 1) {
      const iso = dates[i]!;
      const assigned: { code: string; shift: string }[] = [];
      for (const code of members) {
        const shift = cells[code]?.[i] ?? "";
        if (shift) assigned.push({ code, shift });
      }
      if (assigned.length < 2) continue;
      const distinct = new Set(assigned.map((a) => a.shift));
      const state: GroupSyncState = distinct.size === 1 ? "same" : "stagger";
      for (const item of assigned) {
        result.set(`${item.code}|${iso}`, state);
      }
    }
  }
  return result;
}
