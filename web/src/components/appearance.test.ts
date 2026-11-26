import { beforeEach, describe, expect, it } from "vitest";

import {
  APPEARANCE_STORAGE_KEY,
  computeGroupSyncMap,
  DEFAULT_APPEARANCE,
  extractNursingGroup,
  loadAppearance,
  saveAppearance,
  sortRowsByGroup,
} from "./appearance";

describe("appearance and nursing group helpers (S34 T5)", () => {
  const storage = new Map<string, string>();
  beforeEach(() => {
    storage.clear();
    Object.defineProperty(globalThis, "localStorage", {
      configurable: true,
      value: {
        getItem: (k: string) => storage.get(k) ?? null,
        setItem: (k: string, v: string) => {
          storage.set(k, String(v));
        },
        removeItem: (k: string) => {
          storage.delete(k);
        },
        clear: () => storage.clear(),
      },
    });
  });

  it("extracts nursing group from group:* prefix or *组 suffix labels", () => {
    expect(extractNursingGroup(["N2", "group:A组"])).toBe("A组");
    expect(extractNursingGroup(["N3", "一组"])).toBe("一组");
    expect(extractNursingGroup(["N1", "核心骨干"])).toBe("");
    expect(extractNursingGroup([])).toBe("");
  });

  it("sorts rows by group while keeping ungrouped at the end", () => {
    const rows = [
      { code: "S003", name: "护士3", level: "N2", group: "" },
      { code: "S002", name: "护士2", level: "N2", group: "B组" },
      { code: "S004", name: "护士4", level: "N1", group: "A组" },
      { code: "S001", name: "护士1", level: "N3", group: "A组" },
    ];
    const sorted = sortRowsByGroup(rows);
    expect(sorted.map((r) => r.code)).toEqual(["S001", "S004", "S002", "S003"]);
  });

  it("computes same-group sync status (same vs stagger) per day", () => {
    const rows = [
      { code: "S001", name: "护士1", level: "N2", group: "A组" },
      { code: "S002", name: "护士2", level: "N2", group: "A组" },
      { code: "S003", name: "护士3", level: "N2", group: "B组" },
    ];
    const dates = ["2026-12-07", "2026-12-08"];
    const cells = {
      S001: ["A", "A"],
      S002: ["A", "P"],
      S003: ["A", "A"],
    };
    const sync = computeGroupSyncMap(rows, dates, cells);
    // Day 0: S001 and S002 both have "A" -> same
    expect(sync.get("S001|2026-12-07")).toBe("same");
    expect(sync.get("S002|2026-12-07")).toBe("same");
    // Day 1: S001 has "A", S002 has "P" -> stagger
    expect(sync.get("S001|2026-12-08")).toBe("stagger");
    expect(sync.get("S002|2026-12-08")).toBe("stagger");
    // Single-member group B组 has no peer -> undefined
    expect(sync.get("S003|2026-12-07")).toBeUndefined();
  });

  it("persists and restores card appearance config in localStorage with safe fallback", () => {
    expect(loadAppearance()).toEqual(DEFAULT_APPEARANCE);
    saveAppearance({ density: "compact", showHours: false, showGroupBadge: true });
    expect(storage.get(APPEARANCE_STORAGE_KEY)).toBeTruthy();
    expect(loadAppearance()).toEqual({ density: "compact", showHours: false, showGroupBadge: true });

    // Corrupted JSON falls back cleanly to defaults
    storage.set(APPEARANCE_STORAGE_KEY, "{bad-json");
    expect(loadAppearance()).toEqual(DEFAULT_APPEARANCE);
  });
});
