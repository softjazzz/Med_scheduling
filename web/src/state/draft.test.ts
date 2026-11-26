import { describe, expect, it } from "vitest";

import {
  applyBatchCells,
  buildRosterPayload,
  canLegacySave,
  canRedo,
  canUndo,
  changedCells,
  isLocked,
  load,
  redo,
  setCell,
  setCellOncall,
  shiftSlotFromTags,
  toggleLock,
  undo,
} from "./draft";
import type { ShiftType } from "../api/types";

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

  it("adds, updates, clears, and undoes/redoes same-day oncall assignments (S31 AC-05)", () => {
    let d = load(base, [], dates);
    expect(d.hasMultiAssignments).toBe(false);
    d = setCellOncall(d, "S001", "2026-12-07", "standby", "SB");
    expect(d.dirty).toBe(true);
    expect(d.hasMultiAssignments).toBe(true);
    expect(d.oncall["S001|2026-12-07"]).toEqual([{ slot: "standby", shift_code: "SB" }]);
    expect(changedCells(d)).toEqual([{ staff: "S001", index: 0, before: "A", after: "A" }]);

    // No-op when setting same value
    expect(setCellOncall(d, "S001", "2026-12-07", "standby", "SB")).toBe(d);

    // Clear standby
    d = setCellOncall(d, "S001", "2026-12-07", "standby", null);
    expect(d.dirty).toBe(false);
    expect(d.hasMultiAssignments).toBe(false);
    expect(d.oncall["S001|2026-12-07"]).toBeUndefined();

    // Undo restores standby, undo again restores clean
    d = undo(d);
    expect(d.oncall["S001|2026-12-07"]).toEqual([{ slot: "standby", shift_code: "SB" }]);
    d = undo(d);
    expect(d.dirty).toBe(false);
    d = redo(d);
    expect(d.oncall["S001|2026-12-07"]).toEqual([{ slot: "standby", shift_code: "SB" }]);
  });

  it("ignores oncall edits on locked cells", () => {
    const d0 = load(base, [{ staff: "S001", date: "2026-12-07" }], dates);
    expect(setCellOncall(d0, "S001", "2026-12-07", "standby", "SB")).toBe(d0);
  });

  it("loads existing non-primary assignments and builds full assignments payload when multi", () => {
    const wardId = "ward-1";
    const d0 = load(base, [], dates, [
      {
        assignment_id: "a-1",
        staff: "S001",
        date: "2026-12-07",
        slot: "primary",
        shift_code: "A",
        shift_version: 1,
        service_scope: { level: "ward", id: wardId },
        segments: [],
        paid_minutes: 480,
        source: "manual",
      },
      {
        assignment_id: "a-2",
        staff: "S001",
        date: "2026-12-07",
        slot: "standby",
        shift_code: "SB",
        shift_version: 1,
        service_scope: { level: "ward", id: wardId },
        segments: [],
        paid_minutes: 120,
        source: "manual",
      },
    ]);
    expect(d0.dirty).toBe(false);
    expect(d0.hasMultiAssignments).toBe(true);
    expect(d0.oncall["S001|2026-12-07"]?.[0]?.shift_code).toBe("SB");

    const payload = buildRosterPayload(d0, { has_multi_assignments: true }, wardId);
    expect(payload.cells).toEqual(base);
    expect(payload.assignments).toBeDefined();
    expect(payload.assignments?.some((a) => a.staff === "S001" && a.date === "2026-12-07" && a.slot === "standby" && a.shift_code === "SB")).toBe(true);
    expect(payload.assignments?.some((a) => a.staff === "S001" && a.date === "2026-12-07" && a.slot === "primary" && a.shift_code === "A")).toBe(true);

    // Pure single-shift keeps legacy cells-only payload
    const single = load(base, [], dates);
    const singlePayload = buildRosterPayload(single, { has_multi_assignments: false }, wardId);
    expect(singlePayload).toEqual({ cells: base });
  });

  it("maps shift tags to engine slots", () => {
    expect(shiftSlotFromTags(["standby"])).toBe("standby");
    expect(shiftSlotFromTags(["tier2"])).toBe("oncall_tier2");
    expect(shiftSlotFromTags(["oncall_tier3"])).toBe("oncall_tier3");
    expect(shiftSlotFromTags(["night"])).toBe("primary");
  });

  it("applies batch edits with 3 conflict strategies, lock protection, and single-step undo/redo (S34 T4)", () => {
    const mkShift = (code: string, state: "work" | "rest" | "leave"): ShiftType => ({
      id: code,
      code,
      display_name: code,
      color: "#ddd",
      state,
      segments: [],
      paid_minutes: state === "work" ? 480 : 0,
      tags: [],
      site: null,
      counts_as_rest_day: state === "rest",
      counts_as_work_day: state === "work",
      sort_order: 0,
      version: 1,
      archived: false,
    });
    const shifts = new Map<string, ShiftType>([
      ["A", mkShift("A", "work")],
      ["P", mkShift("P", "work")],
      ["N", mkShift("N", "work")],
      ["休", mkShift("休", "rest")],
    ]);
    // S001: ["A"(locked), "N", "休"], S002: ["", "A"(has standby), "休"]
    const cells = { S001: ["A", "N", "休"], S002: ["", "A", "休"] };
    let d0 = load(cells, [{ staff: "S001", date: "2026-12-07" }], dates);
    d0 = setCellOncall(d0, "S002", "2026-12-08", "standby", "SB");
    const targets = [
      { staff: "S001", index: 0 }, // locked A
      { staff: "S001", index: 1 }, // work N
      { staff: "S001", index: 2 }, // rest 休
      { staff: "S002", index: 0 }, // empty ""
      { staff: "S002", index: 1 }, // work A + standby
      { staff: "S002", index: 2 }, // rest 休
    ];

    // 1. empty_only: only S002|0 ("") is filled
    const rEmpty = applyBatchCells(d0, targets, "fill", "P", "empty_only", shifts);
    expect(rEmpty.applied).toBe(1);
    expect(rEmpty.skippedLocked).toBe(1);
    expect(rEmpty.skippedFilled).toBe(4);
    expect(rEmpty.draft.cells.S002).toEqual(["P", "A", "休"]);
    expect(rEmpty.draft.cells.S001).toEqual(["A", "N", "休"]);
    // single-step undo restores before batch
    expect(undo(rEmpty.draft).cells.S002).toEqual(["", "A", "休"]);

    // 2. skip_filled: skips work (S001|1, S002|1) & locked (S001|0), fills rest + empty (S001|2, S002|0, S002|2)
    const rSkip = applyBatchCells(d0, targets, "fill", "P", "skip_filled", shifts);
    expect(rSkip.applied).toBe(3);
    expect(rSkip.skippedLocked).toBe(1);
    expect(rSkip.skippedFilled).toBe(2);
    expect(rSkip.draft.cells.S001).toEqual(["A", "N", "P"]);
    expect(rSkip.draft.cells.S002).toEqual(["P", "A", "P"]);
    expect(rSkip.draft.oncall["S002|2026-12-08"]).toEqual([{ slot: "standby", shift_code: "SB" }]);

    // 3. override: fills all 5 unlocked cells, preserves locked S001|0 and non-primary oncall
    const rOver = applyBatchCells(d0, targets, "fill", "P", "override", shifts);
    expect(rOver.applied).toBe(5);
    expect(rOver.skippedLocked).toBe(1);
    expect(rOver.skippedFilled).toBe(0);
    expect(rOver.draft.cells.S001).toEqual(["A", "P", "P"]);
    expect(rOver.draft.cells.S002).toEqual(["P", "P", "P"]);
    expect(rOver.draft.oncall["S002|2026-12-08"]).toEqual([{ slot: "standby", shift_code: "SB" }]);
    // single undo reverts all 5 cells at once
    const afterUndo = undo(rOver.draft);
    expect(afterUndo.cells).toEqual(cells);
    const afterRedo = redo(afterUndo);
    expect(afterRedo.cells.S001).toEqual(["A", "P", "P"]);

    // 4. clear with override: clears unlocked non-empty cells while preserving oncall
    const rClear = applyBatchCells(d0, targets, "clear", "", "override", shifts);
    expect(rClear.applied).toBe(4); // S002|0 was already ""
    expect(rClear.skippedLocked).toBe(1);
    expect(rClear.draft.cells.S001).toEqual(["A", "", ""]);
    expect(rClear.draft.cells.S002).toEqual(["", "", ""]);
    expect(rClear.draft.oncall["S002|2026-12-08"]).toEqual([{ slot: "standby", shift_code: "SB" }]);
  });
});
