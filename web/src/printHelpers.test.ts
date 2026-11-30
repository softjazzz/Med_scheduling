import { describe, expect, it } from "vitest";

import type { Assignment, MonthlyRosterResponse, Period, RosterVersion } from "./api/types";
import { buildOncallSchedulesScopeKey } from "./components/OncallSchedulesTab";
import {
  buildOncallByCell,
  evaluatePrintMonthlyPhase,
  evaluatePrintState,
  evaluatePrintViewPhase,
  formatMonthlyCell,
  parseContentDispositionFilename,
  resolveDownloadFilename,
  resolveMonthlyExportDescriptor,
} from "./printHelpers";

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

const SAMPLE_MONTHLY_DRAFT: MonthlyRosterResponse = {
  ward_id: "ward-1",
  ward_name: "心内一区",
  month: "2026-06",
  dates: ["2026-06-01"],
  holidays: [],
  staff: [{ code: "S01", name: "甲", labels: ["N2"], pools: ["rotating"] }],
  cells: { S01: ["A"] },
  assignments: [],
  day_sources: {},
  day_counts: {},
  periods: [
    {
      id: "p-jun",
      start_date: "2026-06-01",
      end_date: "2026-06-07",
      version: 1,
      published: false,
      hard_violations: 0,
    },
  ],
  has_draft_weeks: true,
  staff_summary: {},
};

const SAMPLE_MONTHLY_PUBLISHED: MonthlyRosterResponse = {
  ...SAMPLE_MONTHLY_DRAFT,
  month: "2026-07",
  periods: [
    {
      id: "p-jul",
      start_date: "2026-07-01",
      end_date: "2026-07-07",
      version: 2,
      published: true,
      hard_violations: 0,
    },
  ],
  has_draft_weeks: false,
};

describe("R3-B: MonthlyRosterView export filename snapshot binding", () => {
  it("disables export and never stamps previous month draft status onto new month during switch", () => {
    // Switching requestedMonth to 2026-07 while 2026-06 draft snapshot is still loaded/stale
    const switching = resolveMonthlyExportDescriptor({
      wardId: "ward-1",
      requestedMonth: "2026-07",
      isNurse: false,
      data: SAMPLE_MONTHLY_DRAFT,
      loading: true,
      stale: true,
    });
    expect(switching.canExport).toBe(false);
    expect(switching.month).toBe("2026-06");
    expect(switching.filename).toBe("月度排班-2026-06-草案.xlsx");
    expect(switching.filename).not.toContain("2026-07");

    // Once 2026-07 published snapshot settles, export enables with published filename
    const settled = resolveMonthlyExportDescriptor({
      wardId: "ward-1",
      requestedMonth: "2026-07",
      isNurse: false,
      data: SAMPLE_MONTHLY_PUBLISHED,
      loading: false,
      stale: false,
    });
    expect(settled.canExport).toBe(true);
    expect(settled.month).toBe("2026-07");
    expect(settled.hasDraft).toBe(false);
    expect(settled.filename).toBe("月度排班-2026-07.xlsx");
    expect(settled.url).toBe("/wards/ward-1/rosters/monthly/export.xlsx?month=2026-07");
  });
});

describe("R3-B: OncallSchedulesTab date-range stale-mutation scope guard", () => {
  it("changes scope key whenever date_from or date_to changes so stale writes cannot reload new range", () => {
    const june = buildOncallSchedulesScopeKey("oncall_tier2", "department", "dept-1", "2026-06-01", "2026-06-07");
    const july = buildOncallSchedulesScopeKey("oncall_tier2", "department", "dept-1", "2026-07-01", "2026-07-07");
    const extended = buildOncallSchedulesScopeKey("oncall_tier2", "department", "dept-1", "2026-06-01", "2026-06-14");
    expect(june).not.toBe(july);
    expect(june).not.toBe(extended);
    expect(june).toBe(
      buildOncallSchedulesScopeKey("oncall_tier2", "department", "dept-1", "2026-06-01", "2026-06-07"),
    );
  });
});

describe("R3-B: PrintView & PrintMonthlyView first-load error state", () => {
  it("PrintView renders explicit error phase instead of infinite spinner when initial fetch fails", () => {
    const failed = evaluatePrintViewPhase({
      wardId: "ward-1",
      periodId: "period-1",
      version: 2,
      period: undefined,
      roster: undefined,
      staffLoaded: false,
      shiftsLoaded: false,
      anyLoading: false,
      anyLoadingOrStale: true,
      error: "没有找到这个排班版本",
    });
    expect(failed).toEqual({
      phase: "error",
      published: false,
      error: "没有找到这个排班版本",
    });

    // While retry is in flight, transition back to loading
    const retrying = evaluatePrintViewPhase({
      wardId: "ward-1",
      periodId: "period-1",
      version: 2,
      period: undefined,
      roster: undefined,
      staffLoaded: false,
      shiftsLoaded: false,
      anyLoading: true,
      anyLoadingOrStale: true,
      error: "没有找到这个排班版本",
    });
    expect(retrying.phase).toBe("loading");
  });

  it("PrintMonthlyView renders explicit error phase instead of infinite spinner when initial fetch fails", () => {
    const failed = evaluatePrintMonthlyPhase({
      wardId: "ward-1",
      month: "2026-07",
      isNurse: false,
      data: undefined,
      shiftsLoaded: false,
      anyLoading: false,
      anyStale: true,
      error: "加载月度班表失败",
    });
    expect(failed).toEqual({
      phase: "error",
      draft: false,
      error: "加载月度班表失败",
    });

    const ok = evaluatePrintMonthlyPhase({
      wardId: "ward-1",
      month: "2026-07",
      isNurse: false,
      data: SAMPLE_MONTHLY_PUBLISHED,
      shiftsLoaded: true,
      anyLoading: false,
      anyStale: false,
      error: null,
    });
    expect(ok).toEqual({ phase: "ready", draft: false, error: null });
  });
});

describe("R4-B P2-2: Content-Disposition server filename parsing & fallback", () => {
  it("parses RFC 5987 UTF-8 filename* and overrides stale client draft fallback", () => {
    const encoded = encodeURIComponent("心内一区-2026-10-月度排班.xlsx");
    const header = `attachment; filename*=UTF-8''${encoded}`;
    expect(parseContentDispositionFilename(header)).toBe("心内一区-2026-10-月度排班.xlsx");
    expect(resolveDownloadFilename(header, "月度排班-2026-10-草案.xlsx")).toBe(
      "心内一区-2026-10-月度排班.xlsx",
    );
  });

  it("parses quoted and unquoted ASCII filename parameters", () => {
    expect(
      parseContentDispositionFilename('attachment; filename="ward-a-2026-10.xlsx"'),
    ).toBe("ward-a-2026-10.xlsx");
    expect(parseContentDispositionFilename("attachment; filename=monthly-report.xlsx")).toBe(
      "monthly-report.xlsx",
    );
  });

  it("prefers filename* over plain filename when both are present", () => {
    const encoded = encodeURIComponent("神外一区-2026-10-月度排班-草案.xlsx");
    const header = `attachment; filename="fallback.xlsx"; filename*=utf-8''${encoded}`;
    expect(parseContentDispositionFilename(header)).toBe("神外一区-2026-10-月度排班-草案.xlsx");
  });

  it("falls back safely when header is absent, malformed, or path-only", () => {
    expect(resolveDownloadFilename(null, "月度排班-2026-10.xlsx")).toBe("月度排班-2026-10.xlsx");
    expect(resolveDownloadFilename(undefined, "月度排班-2026-10.xlsx")).toBe(
      "月度排班-2026-10.xlsx",
    );
    expect(
      resolveDownloadFilename("attachment; filename*=UTF-8''%E0%A4%A", "月度排班-2026-10.xlsx"),
    ).toBe("月度排班-2026-10.xlsx");
    expect(
      parseContentDispositionFilename('attachment; filename="../nested/report.xlsx"'),
    ).toBe("report.xlsx");
    expect(resolveDownloadFilename('attachment; filename=".."', "fallback.xlsx")).toBe(
      "fallback.xlsx",
    );
  });
});
