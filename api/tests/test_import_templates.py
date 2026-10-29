"""S03 AC-21 .. AC-24 (Excel import) and AC-26 (templates solve with synthetic staff)."""

from __future__ import annotations

import io
import time
from datetime import date
from statistics import median
from typing import Any

import pytest
from conftest import Api, World, assert_problem
from nsched_engine.problem.validate import parse_problem
from nsched_engine.solve import SolveOptions, solve
from openpyxl import Workbook, load_workbook
from timing import measure

from nsched_api.domain.staff_import import COLUMNS

HEADER = [name for name, _required, _note in COLUMNS]


def xlsx(rows: list[list[Any]], header: list[str] = HEADER) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(header)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def upload(
    api: Api,
    path: str,
    content: bytes,
    data: dict[str, Any] | None = None,
    key: str | None = "auto",
):
    return api.client.post(
        "/api/v1" + path,
        files={"file": ("人员.xlsx", content, "application/octet-stream")},
        data=data or {},
        headers=api.headers(key),
    )


def staff_rows(n: int, prefix: str = "E") -> list[list[Any]]:
    levels = ["N0", "N1", "N1", "N2", "N2", "N3", "N3", "N4"]
    return [
        [
            f"{prefix}{i:03d}",
            f"合成{i}",
            None,
            levels[i % len(levels)],
            None,
            "轮转",
            None,
            None,
            None,
            160,
        ]
        for i in range(n)
    ]


def test_template_download(head: Api) -> None:
    """AC-21."""
    resp = head.get("/staff-import-template")
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.content))
    assert wb.sheetnames == ["人员", "填写说明"]
    assert [c.value for c in wb["人员"][1]] == HEADER
    assert wb["填写说明"].max_row >= len(COLUMNS) + 1


def test_preview_reports_row_errors_and_writes_nothing(head: Api, world: World) -> None:
    """AC-22."""
    head.post(f"/wards/{world.ward}/staff", {"employee_no": "E000", "name": "旧名字"})
    rows = [
        ["E000", "新名字", None, "N2", "ICU、带教", "轮转", "本部", "2026-01-01", None, 160],
        ["E001", "合成一", None, "N1", None, None, None, None, None, None],
        ["E001", "重复", None, None, None, None, None, None, None, None],
        [None, "缺工号", None, None, None, None, None, None, None, None],
        ["E003", "坏数据", "bad code", "N1 N2", None, "外包", "火星", "2026-13-01", None, "很多"],
        ["E004", "反了", None, None, None, None, None, "2026-12-01", "2026-11-01", None],
    ]
    preview = upload(head, f"/wards/{world.ward}/staff-import/preview", xlsx(rows), key=None)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert (body["rows"], body["create"], body["update"], body["unchanged"]) == (6, 1, 1, 0)
    errors = {(e["row"], e["column"]) for e in body["errors"]}
    assert errors == {
        (4, "工号"),
        (5, "工号"),
        (6, "代号"),
        (6, "层级"),
        (6, "人员池"),
        (6, "可去院区"),
        (6, "在册开始"),
        (6, "周期目标工时（小时）"),
        (7, "在册结束"),
    }
    update = next(c for c in body["changes"] if c["action"] == "update")
    assert update["code"] == "S001"
    assert update["fields"] == ["name", "labels", "sites", "employment_start", "target_minutes"]
    assert len(head.get(f"/wards/{world.ward}/staff").json()) == 1


def test_commit_is_all_or_nothing_and_versioned(head: Api, world: World) -> None:
    """AC-23."""
    path = f"/wards/{world.ward}/staff-import/commit"
    bad = xlsx(staff_rows(3) + [[None, "缺工号"]])
    body = assert_problem(
        upload(head, path, bad, {"expected_version": 0}), 422, "IMPORT_HAS_ERRORS"
    )
    assert body["errors"] == [{"row": 5, "column": "工号", "message": "必填"}]
    assert head.get(f"/wards/{world.ward}/staff").json() == []

    good = xlsx(staff_rows(3) + [["E100", "指定代号", "S050", "N3"]])
    assert_problem(upload(head, path, good, {"expected_version": 7}), 409, "VERSION_CONFLICT")
    done = upload(head, path, good, {"expected_version": 0})
    assert done.status_code == 200, done.text
    assert done.json() == {"created": 4, "updated": 0, "unchanged": 0, "config_version": 1}
    codes = sorted(s["code"] for s in head.get(f"/wards/{world.ward}/staff").json())
    assert codes == ["S050", "S051", "S052", "S053"]

    # re-import with one change: only that person is updated
    rows = staff_rows(3)
    rows[1][3] = "N4"
    again = upload(head, path, xlsx(rows), {"expected_version": 1})
    assert again.json() == {"created": 0, "updated": 1, "unchanged": 2, "config_version": 2}
    events = [e["action"] for e in head.get(f"/wards/{world.ward}/audit-events").json()]
    assert events.count("staff.import") == 2


def test_import_rejects_bad_files(head: Api, world: World) -> None:
    path = f"/wards/{world.ward}/staff-import/preview"
    assert_problem(upload(head, path, b"not a spreadsheet", key=None), 422, "IMPORT_FILE_INVALID")
    no_header = xlsx([["E1", "x"]], header=["编号", "名字"])
    assert_problem(upload(head, path, no_header, key=None), 422, "IMPORT_TEMPLATE_INVALID")


def test_fifty_staff_import_is_fast(head: Api, world: World) -> None:
    """AC-24: preview and commit of 50 rows each within 2 seconds."""
    content = xlsx(staff_rows(50))
    preview = None

    def check_preview() -> None:
        nonlocal preview
        preview = upload(head, f"/wards/{world.ward}/staff-import/preview", content, key=None)
        assert preview.status_code == 200, preview.text
        assert preview.json()["create"] == 50, preview.text
        assert preview.json()["errors"] == [], preview.text

    preview_times = measure(check_preview, runs=5)
    assert preview is not None
    t1 = time.perf_counter()
    commit = upload(
        head, f"/wards/{world.ward}/staff-import/commit", content, {"expected_version": 0}
    )
    t2 = time.perf_counter()
    assert preview.json()["create"] == 50 and commit.json()["created"] == 50
    print(f"import preview median {median(preview_times):.2f}s, samples_s={preview_times}")
    assert median(preview_times) < 2.0, preview_times
    assert t2 - t1 < 2.0, t2 - t1


@pytest.mark.parametrize("template", ["apn", "long_day_night", "apcn", "icu"])
def test_each_template_solves_for_a_synthetic_ward(head: Api, world: World, template: str) -> None:
    """AC-26: template config + 30 synthetic staff + 31 days -> a roster."""
    base = f"/wards/{world.ward}"
    imported = upload(
        head, base + "/staff-import/commit", xlsx(staff_rows(30)), {"expected_version": 0}
    )
    assert imported.status_code == 200
    applied = head.post(base + "/apply-template", {"template": template, "expected_version": 0})
    assert applied.status_code == 201, applied.text
    assert applied.json()["warnings"] == []

    shift_types = head.get(base + "/shift-types").json()
    staff = head.get(base + "/staff").json()
    rules = [e["rule"] for e in head.get(base + "/rule-set").json()["rules"]]
    problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": "2026-12-01", "end": "2026-12-31"},
        "shift_types": [
            {k: s[k] for k in ("code", "display_name", "state", "segments", "paid_minutes", "tags")}
            | (
                {"counts_as_rest_day": s["counts_as_rest_day"]}
                if s["counts_as_rest_day"] is not None
                else {}
            )
            for s in shift_types
        ],
        "staff": [{"id": s["code"], "labels": s["labels"], "pools": s["pools"]} for s in staff],
        "rules": rules,
    }
    parsed = parse_problem(problem)
    assert parsed.ok, parsed.issues
    assert parsed.problem is not None
    result = solve(parsed.problem, SolveOptions(time_limit_s=20, workers=8, diagnose=False))
    assert result.status in {"optimal", "feasible", "time_limit"}, result.message
    assert result.violations == ()
    assert len(result.roster or {}) == 30 * 31
    assert date(2026, 12, 1) in {d for (_s, d) in result.roster or {}}
