"""S19 AC-02: historical facts stop before the ward's current local date."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import Api, World, assert_problem
from openpyxl import Workbook
from test_history_import import commit, post_file
from wardkit import Ward, small_ward

from nsched_api.routes import history


def history_file(ward: Ward, days: list[str]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["工号", *days])
    for staff in ward.staff:
        sheet.append([staff["employee_no"], *["休"] * len(days)])
    result = io.BytesIO()
    workbook.save(result)
    return result.getvalue()


def test_future_roster_cannot_be_published_through_history_import(head: Api, world: World) -> None:
    ward = small_ward(head, world)
    # This violates current hard coverage, which history deliberately does not evaluate.
    content = history_file(ward, ["2099-01-01", "2099-01-02"])
    assert_problem(commit(ward, content), 422, "IMPORT_NOT_HISTORY")
    assert head.get(ward.base + "/periods").json() == []


@pytest.mark.parametrize("day", ["2026-10-13", "2026-10-14"])
def test_preview_and_commit_reject_today_or_future_in_ward_timezone(
    head: Api, world: World, monkeypatch: pytest.MonkeyPatch, day: str
) -> None:
    # Still Oct 12 UTC, but Oct 13 in the ward's Asia/Shanghai timezone.
    instant = datetime(2026, 10, 12, 16, 30, tzinfo=UTC)
    monkeypatch.setattr(history, "datetime", SimpleNamespace(now=lambda tz: instant.astimezone(tz)))
    ward = small_ward(head, world)
    content = history_file(ward, [day])
    preview = post_file(head, ward.base + "/history-import/preview", content, {}, key=None)
    for response in (preview, commit(ward, content)):
        problem = assert_problem(response, 422, "IMPORT_NOT_HISTORY")
        assert "Asia/Shanghai" in problem["detail"] and "2026-10-13" in problem["detail"]
    assert head.get(ward.base + "/periods").json() == []
    assert not any(
        e["action"] == "history.import" for e in head.get(ward.base + "/audit-events").json()
    )


def test_yesterday_is_allowed_using_ward_timezone_not_utc(
    head: Api, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    instant = datetime(2026, 10, 12, 16, 30, tzinfo=UTC)
    monkeypatch.setattr(history, "datetime", SimpleNamespace(now=lambda tz: instant.astimezone(tz)))
    ward = small_ward(head, world)
    content = history_file(ward, ["2026-10-12"])
    preview = post_file(head, ward.base + "/history-import/preview", content, {}, key=None)
    assert preview.status_code == 200, preview.text
    stored = commit(ward, content)
    assert stored.status_code == 201, stored.text
    periods = head.get(ward.base + "/periods").json()
    assert len(periods) == 1
    assert periods[0]["published_version"] == 1 and periods[0]["origin"] == "imported"


def test_file_crossing_month_and_today_is_rejected_without_partial_import(
    head: Api, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    instant = datetime(2026, 10, 31, 16, 30, tzinfo=UTC)
    monkeypatch.setattr(history, "datetime", SimpleNamespace(now=lambda tz: instant.astimezone(tz)))
    ward = small_ward(head, world)
    content = history_file(ward, ["2026-10-31", "2026-11-01"])
    assert_problem(commit(ward, content), 422, "IMPORT_NOT_HISTORY")
    # October is complete, but must not be committed before discovering November is not.
    assert head.get(ward.base + "/periods").json() == []
