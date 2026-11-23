import { describe, expect, it } from "vitest";

import {
  canLegacySave,
  canRedo,
  canUndo,
  changedCells,
  isLocked,
  load,
  redo,
  setCell,
  toggleLock,
  undo,
} from "./draft";

const base = { S001: ["A", "N", "休"], S002: ["休", "A", "A"] };
const dates = ["2026-12-07", "2026-12-08", "2026-12-09"];

describe("draft", () => {
  it("starts clean from a saved version", () => {
    const d = load(base, [{ staff: "S001", date: "2026-12-07" }], dates);
    expect(d.dirty).toBe(false);
    expect(changedCells(d)).toEqual([]);
    expect(isLocked(d, "S001", 0)).toBe(true);
    expect(canUndo(d)).toBe(false);
  });

  it("edits a cell without touching the saved cells", () => {
    const d = setCell(load(base, [], dates), "S002", 0, "A");
    expect(d.cells.S002).toEqual(["A", "A", "A"]);
    expect(base.S002).toEqual(["休", "A", "A"]);
    expect(d.dirty).toBe(true);
    expect(changedCells(d)).toEqual([{ staff: "S002", index: 0, before: "休", after: "A" }]);
  });

  it("ignores no-op edits and edits to locked cells", () => {
    const d0 = load(base, [{ staff: "S001", date: "2026-12-07" }], dates);
    expect(setCell(d0, "S002", 1, "A")).toBe(d0);
    expect(setCell(d0, "S001", 0, "休")).toBe(d0);
  });

  it("undoes and redoes edits and lock toggles in order", () => {
    let d = load(base, [], dates);
    d = setCell(d, "S001", 2, "A");
    d = toggleLock(d, "S001", 2);
    d = setCell(d, "S002", 0, "N");
    expect(isLocked(d, "S001", 2)).toBe(true);
    d = undo(d);
    expect(d.cells.S002?.[0]).toBe("休");
    d = undo(d);
    expect(isLocked(d, "S001", 2)).toBe(false);
    d = undo(d);
    expect(d.dirty).toBe(false);
    expect(canUndo(d)).toBe(false);
    d = redo(d);
    d = redo(d);
    expect(d.cells.S001?.[2]).toBe("A");
    expect(isLocked(d, "S001", 2)).toBe(true);
    expect(canRedo(d)).toBe(true);
    d = setCell(d, "S002", 2, "休");
    expect(canRedo(d)).toBe(false); // a new edit drops the redo stack
  });

  it("is dirty when only locks change, and clean again when they are restored", () => {
    let d = toggleLock(load(base, [], dates), "S002", 1);
    expect(d.dirty).toBe(true);
    d = toggleLock(d, "S002", 1);
    expect(d.dirty).toBe(false);
  });

  it("exports locks as staff/date pairs", () => {
    const d = toggleLock(load(base, [], dates), "S002", 2);
    expect(d.locks).toEqual([{ staff: "S002", date: "2026-12-09" }]);
  });

  it("blocks legacy cells save when roster has multi-assignments (S26 AC-03)", () => {
    expect(canLegacySave(null)).toBe(false);
    expect(canLegacySave({ has_multi_assignments: true })).toBe(false);
    expect(canLegacySave({ has_multi_assignments: false })).toBe(true);
    expect(canLegacySave({})).toBe(true);
  });
});
