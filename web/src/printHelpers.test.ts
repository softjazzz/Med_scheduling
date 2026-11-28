import { describe, expect, it } from "vitest";

import type { Assignment, Period, RosterVersion } from "./api/types";
import { buildOncallByCell, evaluatePrintState, formatMonthlyCell } from "./printHelpers";

const SAMPLE_PERIOD: Period = {
  id: "period-1",
  start_date: "2026-12-07",
  end_date: "2026-12-13",
  days: 7,
  holidays: [],
  origin: "planned",
  roster_version: 2,
  published_version: 2,
  requests_version: 1,
  version: 2,
  approval_required: false,
  workflow_status: "published",
  active_approval: null,
};

const DRAFT_V1: RosterVersion = {
  version: 1,
  source: "manual",
  created_at: "2026-12-01T00:00:00Z",
  hard_violations: 0,
  publishable: true,
  stale: false,
  is_head: false,
  dates: ["2026-12-07"],
  cells: { S01: ["A"] },
  cell_sources: {},
  locks: [],
  parent_version: null,
  note: "draft v1",
  published: false,
};

const PUBLISHED_V2: RosterVersion = {
  ...DRAFT_V1,
  version: 2,
  note: "published v2",
  published: true,
};

describe("P1-18(a): PrintView version-mismatch watermark guard", () => {
  it("never renders or strips draft watermark when stale draft v1 is paired with requested version=2", () => {
    const state = evaluatePrintState({
      wardId: "ward-1",
      periodId: "period-1",
      version: 2,
      period: SAMPLE_PERIOD,
      roster: DRAFT_V1,
      staffLoaded: true,
      shiftsLoaded: true,
      anyLoadingOrStale: false,
    });
    expect(state.ready).toBe(false);
    expect(state.published).toBe(false);
  });

  it("blocks rendering while queries are loading or stale after dependency switch", () => {
    const state = evaluatePrintState({
      wardId: "ward-1",
      periodId: "period-1",
      version: 2,
      period: SAMPLE_PERIOD,
      roster: PUBLISHED_V2,
      staffLoaded: true,
      shiftsLoaded: true,
      anyLoadingOrStale: true,
    });
    expect(state.ready).toBe(false);
    expect(state.published).toBe(false);
  });

  it("blocks rendering when period.id mismatches requested periodId", () => {
    const state = evaluatePrintState({
      wardId: "ward-1",
      periodId: "period-2",
      version: 2,
      period: SAMPLE_PERIOD,
      roster: PUBLISHED_V2,
      staffLoaded: true,
      shiftsLoaded: true,
      anyLoadingOrStale: false,
    });
    expect(state.ready).toBe(false);
    expect(state.published).toBe(false);
  });

  it("marks published=true only when non-stale snapshots match (wardId, periodId, version) with 0 violations", () => {
    const ok = evaluatePrintState({
      wardId: "ward-1",
      periodId: "period-1",
      version: 2,
      period: SAMPLE_PERIOD,
      roster: PUBLISHED_V2,
      staffLoaded: true,
      shiftsLoaded: true,
      anyLoadingOrStale: false,
    });
    expect(ok).toEqual({ ready: true, published: true });

    const draft = evaluatePrintState({
      wardId: "ward-1",
      periodId: "period-1",
      version: 1,
      period: SAMPLE_PERIOD,
      roster: DRAFT_V1,
      staffLoaded: true,
      shiftsLoaded: true,
      anyLoadingOrStale: false,
    });
    expect(draft).toEqual({ ready: true, published: false });
  });
});

describe("P1-18(b): Monthly matrix & print on-call display", () => {
  it("projects primary + standby and oncall-only days deterministically", () => {
    const assignments: Assignment[] = [
      {
        assignment_id: "a1",
        staff: "S01",
        date: "2026-12-07",
        slot: "primary",
        shift_code: "A",
        shift_version: 1,
        paid_minutes: 480,
        service_scope: { level: "ward", id: "w1" },
        segments: [],
        source: "manual",
      },
      {
        assignment_id: "a2",
        staff: "S01",
        date: "2026-12-07",
        slot: "oncall_tier2",
        shift_code: "二值",
        shift_version: 1,
        paid_minutes: 0,
        service_scope: { level: "department", id: "d1" },
        segments: [],
        source: "manual",
      },
      {
        assignment_id: "a3",
        staff: "S01",
        date: "2026-12-07",
        slot: "standby",
        shift_code: "备班",
        shift_version: 1,
        paid_minutes: 0,
        service_scope: { level: "ward", id: "w1" },
        segments: [],
        source: "manual",
      },
      {
        assignment_id: "a4",
        staff: "S02",
        date: "2026-12-08",
        slot: "oncall_tier2",
        shift_code: "二值",
        shift_version: 1,
        paid_minutes: 0,
        service_scope: { level: "department", id: "d1" },
        segments: [],
        source: "manual",
      },
    ];

    const byCell = buildOncallByCell(assignments);
    expect(byCell.get("S01|2026-12-07")).toEqual(["备班", "二值"]);
    expect(byCell.get("S02|2026-12-08")).toEqual(["二值"]);

    expect(formatMonthlyCell("A", byCell.get("S01|2026-12-07") ?? [])).toBe("A + 备班 + 二值");
    expect(formatMonthlyCell("", byCell.get("S02|2026-12-08") ?? [])).toBe("二值");
    expect(formatMonthlyCell("N", [])).toBe("N");
    expect(formatMonthlyCell("", [], "·")).toBe("·");
  });
});
