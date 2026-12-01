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

  it("emits full assignments for primary-only cross-ward or unknown-night drafts (P1-1)", () => {
    const wardId = "ward-a";
    const otherWardId = "ward-b";

    // (a) Primary-only draft with outgoing float-out (service_scope.id !== wardId)
    const floatOutAssignments = [
      {
        assignment_id: "a-float",
        staff: "S001",
        staff_id: "uuid-s1",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "A",
        shift_version: 2,
        service_scope: { level: "ward" as const, id: otherWardId },
        segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
        paid_minutes: 480,
        is_night: false,
        source: "joint_solve",
      },
      {
        assignment_id: "a-local",
        staff: "S002",
        staff_id: "uuid-s2",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "休",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [],
        paid_minutes: 0,
        is_night: false,
        source: "joint_solve",
      },
    ];
    const dFloat = load(base, [], dates, floatOutAssignments);
    const dFloatEdited = setCell(dFloat, "S002", 0, "A");
    const floatPayload = buildRosterPayload(
      dFloatEdited,
      { has_multi_assignments: false, assignments: floatOutAssignments },
      wardId,
    );
    expect(floatPayload.assignments).toBeDefined();
    // Untouched float-out cell preserves service_scope to ward-b, staff_id, segments, source verbatim
    const keptFloat = floatPayload.assignments?.find((a) => a.staff === "S001" && a.date === "2026-12-07");
    expect(keptFloat).toMatchObject({
      assignment_id: "a-float",
      staff_id: "uuid-s1",
      shift_code: "A",
      service_scope: { level: "ward", id: otherWardId },
      segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
      is_night: false,
      source: "joint_solve",
    });
    // Edited cell clears stale segments/is_night/night_status and resets scope to local ward
    const editedLocal = floatPayload.assignments?.find((a) => a.staff === "S002" && a.date === "2026-12-07");
    expect(editedLocal).toMatchObject({
      staff: "S002",
      date: "2026-12-07",
      slot: "primary",
      shift_code: "A",
      service_scope: { level: "ward", id: wardId },
    });
    expect(editedLocal?.segments).toBeUndefined();
    expect(editedLocal?.is_night).toBeUndefined();
    expect(editedLocal?.night_status).toBeUndefined();

    // (b) Primary-only draft with night_status='unknown' emits full assignments preserving unknown
    const unknownAssignments = [
      {
        assignment_id: "a-unk",
        staff: "S001",
        staff_id: "uuid-s1",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "A",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [{ start: "16:00", end: "23:00", day_offset: 0 }],
        paid_minutes: 420,
        night_status: "unknown" as const,
        source: "manual",
      },
    ];
    const dUnk = setCell(load(base, [], dates, unknownAssignments), "S002", 0, "A");
    const unkPayload = buildRosterPayload(
      dUnk,
      { has_multi_assignments: false, assignments: unknownAssignments },
      wardId,
    );
    expect(unkPayload.assignments).toBeDefined();
    expect(unkPayload.assignments?.find((a) => a.staff === "S001" && a.date === "2026-12-07")).toMatchObject({
      assignment_id: "a-unk",
      night_status: "unknown",
    });
  });

  it("preserves both incoming external supporter and outgoing float-out across unrelated edits on multi-assignment draft (P1-1)", () => {
    const wardId = "ward-b";
    const homeWardId = "ward-a";
    const targetWardId = "ward-c";
    const serverAssignments = [
      {
        assignment_id: "a-float-out",
        staff: "S001",
        staff_id: "uuid-b1",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "A",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: targetWardId },
        segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
        paid_minutes: 480,
        is_night: false,
        source: "joint_solve",
      },
      {
        assignment_id: "a-sb",
        staff: "S001",
        staff_id: "uuid-b1",
        date: "2026-12-08",
        slot: "standby" as const,
        shift_code: "SB",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [{ start: "18:00", end: "22:00", day_offset: 0 }],
        paid_minutes: 120,
        is_night: false,
        source: "manual",
      },
      {
        assignment_id: "a-local-s2",
        staff: "S002",
        staff_id: "uuid-b2",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "休",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [],
        paid_minutes: 0,
        is_night: false,
        source: "joint_solve",
      },
      {
        assignment_id: "a-ext-in",
        staff: "S001",
        staff_id: "uuid-ext-a1",
        date: "2026-12-08",
        slot: "primary" as const,
        shift_code: "N",
        shift_version: 3,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [{ start: "22:00", end: "08:00", day_offset: 0 }],
        paid_minutes: 600,
        is_night: true,
        source: "joint_solve",
        is_external_support: true,
        home_ward_id: homeWardId,
      },
    ];

    const d0 = load(base, [], dates, serverAssignments);
    // Edit unrelated local cell S002 on day 0
    const d1 = setCell(d0, "S002", 0, "A");
    const payload = buildRosterPayload(d1, { has_multi_assignments: true, assignments: serverAssignments }, wardId);
    expect(payload.assignments).toBeDefined();

    // Outgoing float-out preserved verbatim (not reset to ward-b!)
    const floatOut = payload.assignments?.find(
      (a) => a.staff === "S001" && a.date === "2026-12-07" && a.slot === "primary" && !a.is_external_support,
    );
    expect(floatOut).toMatchObject({
      assignment_id: "a-float-out",
      staff_id: "uuid-b1",
      service_scope: { level: "ward", id: targetWardId },
      source: "joint_solve",
    });

    // Incoming external supporter preserved verbatim (even with same staff code S001!)
    const extIn = payload.assignments?.find((a) => a.is_external_support === true);
    expect(extIn).toMatchObject({
      assignment_id: "a-ext-in",
      staff: "S001",
      staff_id: "uuid-ext-a1",
      date: "2026-12-08",
      slot: "primary",
      shift_code: "N",
      service_scope: { level: "ward", id: wardId },
      is_night: true,
      is_external_support: true,
      home_ward_id: homeWardId,
      source: "joint_solve",
    });

    // Oncall slot preserved verbatim
    const sb = payload.assignments?.find((a) => a.slot === "standby");
    expect(sb).toMatchObject({ assignment_id: "a-sb", shift_code: "SB" });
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

  it("preserves orig.service_scope when editing a float-out cell to work OR rest (R7-A Item 3)", () => {
    const wardId = "ward-a";
    const targetWardId = "ward-b";
    const serverAssignments = [
      {
        assignment_id: "a-fo-1",
        staff: "S001",
        staff_id: "uuid-s1",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "A",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: targetWardId },
        segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
        paid_minutes: 480,
        is_night: false,
        source: "joint_solve",
      },
      {
        assignment_id: "a-loc-2",
        staff: "S002",
        staff_id: "uuid-s2",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "休",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [],
        paid_minutes: 0,
        is_night: false,
        source: "joint_solve",
      },
    ];
    const d0 = load(base, [], dates, serverAssignments);

    // (a) Edit float-out cell to another work shift "N" -> MUST keep targetWardId scope!
    const dWork = setCell(d0, "S001", 0, "N");
    const workPayload = buildRosterPayload(
      dWork,
      { has_multi_assignments: false, assignments: serverAssignments },
      wardId,
    );
    const editedWork = workPayload.assignments?.find((a) => a.staff === "S001" && a.date === "2026-12-07");
    expect(editedWork).toMatchObject({
      assignment_id: "a-fo-1",
      staff_id: "uuid-s1",
      shift_code: "N",
      service_scope: { level: "ward", id: targetWardId },
    });

    // (b) Edit float-out cell to rest/off "休" -> MUST STILL keep targetWardId scope (never silently pull back)!
    const dRest = setCell(d0, "S001", 0, "休");
    const restPayload = buildRosterPayload(
      dRest,
      { has_multi_assignments: false, assignments: serverAssignments },
      wardId,
    );
    const editedRest = restPayload.assignments?.find((a) => a.staff === "S001" && a.date === "2026-12-07");
    expect(editedRest).toMatchObject({
      assignment_id: "a-fo-1",
      staff_id: "uuid-s1",
      shift_code: "休",
      service_scope: { level: "ward", id: targetWardId },
    });
  });

  it("emits full assignments for pure local roster with sourceAssignments so frozen metadata survives template upgrades (R7-A Item 3)", () => {
    const wardId = "ward-local";
    const localAssignments = [
      {
        assignment_id: "a-loc-s1-0",
        staff: "S001",
        staff_id: "uuid-s1",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "A",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
        paid_minutes: 480,
        is_night: false,
        source: "manual",
      },
      {
        assignment_id: "a-loc-s2-0",
        staff: "S002",
        staff_id: "uuid-s2",
        date: "2026-12-07",
        slot: "primary" as const,
        shift_code: "休",
        shift_version: 1,
        service_scope: { level: "ward" as const, id: wardId },
        segments: [],
        paid_minutes: 0,
        is_night: false,
        source: "manual",
      },
    ];
    const d0 = load(base, [], dates, localAssignments);
    const dEdited = setCell(d0, "S002", 0, "A");
    const payload = buildRosterPayload(
      dEdited,
      { has_multi_assignments: false, assignments: localAssignments },
      wardId,
    );
    expect(payload.assignments).toBeDefined();
    const untouched = payload.assignments?.find((a) => a.staff === "S001" && a.date === "2026-12-07");
    expect(untouched).toMatchObject({
      assignment_id: "a-loc-s1-0",
      staff_id: "uuid-s1",
      shift_code: "A",
      shift_version: 1,
      segments: [{ start: "08:00", end: "16:00", day_offset: 0 }],
      paid_minutes: 480,
      is_night: false,
    });
  });
});
