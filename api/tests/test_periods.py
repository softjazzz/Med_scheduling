"""S07 AC-01, AC-02: periods, leave and wishes."""

from __future__ import annotations

from conftest import Api, World, assert_problem
from wardkit import make_period, small_ward


def test_period_crud_and_validation(head: Api, world: World) -> None:
    """AC-01."""
    ward = small_ward(head, world)
    period = make_period(ward, holidays=["2026-12-12"])
    assert period["holidays"] == ["2026-12-12"]
    assert (period["roster_version"], period["requests_version"], period["version"]) == (0, 0, 1)

    cases = [
        ({"start_date": "2026-12-21", "end_date": "2026-12-26"}, "PERIOD_INVALID"),  # 6 days
        ({"start_date": "2027-01-01", "end_date": "2027-03-04"}, "PERIOD_INVALID"),  # 63 days
        ({"start_date": "2026-12-14", "end_date": "2026-12-27"}, "PERIOD_OVERLAP"),
        (
            {"start_date": "2026-12-21", "end_date": "2026-12-31", "holidays": ["2027-01-01"]},
            "PERIOD_INVALID",
        ),
    ]
    for body, code in cases:
        assert_problem(head.post(ward.base + "/periods", body), 422, code)
    nxt = make_period(ward, "2026-12-21", "2027-01-17")
    listed = head.get(ward.base + "/periods").json()
    assert [p["id"] for p in listed] == [nxt["id"], period["id"]]

    path = f"{ward.base}/periods/{period['id']}"
    patched = head.patch(path, {"expected_version": 1, "holidays": []})
    assert patched.status_code == 200 and patched.json()["holidays"] == []
    assert_problem(
        head.patch(path, {"expected_version": 1, "holidays": []}), 409, "VERSION_CONFLICT"
    )
    assert head.get(path).json()["version"] == 2


def test_leave_and_wishes(head: Api, world: World, nurse: Api) -> None:
    """AC-02."""
    ward = small_ward(head, world)
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}/requests"
    staff = ward.staff[1]["id"]
    leave = head.post(
        base,
        {"staff_id": staff, "kind": "leave", "start_date": "2026-12-08", "end_date": "2026-12-09"},
    )
    assert leave.status_code == 201, leave.text
    wish = head.post(
        base,
        {
            "staff_id": staff,
            "kind": "wish",
            "start_date": "2026-12-15",
            "end_date": "2026-12-15",
            "wish_mode": "avoid",
            "wish_target": "shifts",
            "shift_codes": ["N"],
        },
    )
    assert wish.status_code == 201, wish.text
    rest_wish = head.post(
        base,
        {
            "staff_id": staff,
            "kind": "wish",
            "start_date": "2026-12-19",
            "end_date": "2026-12-20",
            "wish_mode": "prefer",
            "wish_target": "rest",
        },
    )
    assert rest_wish.status_code == 201
    assert len(head.get(base).json()) == 3
    assert head.get(f"{ward.base}/periods/{period['id']}").json()["requests_version"] == 3

    bad = [
        {"staff_id": staff, "kind": "leave", "start_date": "2026-12-01", "end_date": "2026-12-08"},
        {"staff_id": staff, "kind": "leave", "start_date": "2026-12-09", "end_date": "2026-12-08"},
        {
            "staff_id": ward.staff[0]["id"],
            "kind": "wish",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "wish_mode": "avoid",
            "wish_target": "shifts",
        },
        {
            "staff_id": staff,
            "kind": "wish",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "wish_mode": "avoid",
            "wish_target": "shifts",
            "shift_codes": ["X"],
        },
        {
            "staff_id": staff,
            "kind": "leave",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "wish_mode": "avoid",
        },
        {
            "staff_id": staff,
            "kind": "leave",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
            "reason": "生病",
        },
        {
            "staff_id": "0190f5d6-0000-7000-8000-000000000000",
            "kind": "leave",
            "start_date": "2026-12-08",
            "end_date": "2026-12-08",
        },
    ]
    for body in bad:
        resp = head.post(base, body)
        assert resp.status_code == 422, (body, resp.text)

    withdrawn = head.post(f"{base}/{leave.json()['id']}/withdraw", {"expected_version": 1})
    assert withdrawn.status_code == 200 and withdrawn.json()["withdrawn"] is True
    assert len(head.get(base).json()) == 2
    assert len(head.get(base + "?include_withdrawn=true").json()) == 3
    assert_problem(
        head.post(f"{base}/{leave.json()['id']}/withdraw", {"expected_version": 1}),
        409,
        "VERSION_CONFLICT",
    )
    # S35: unbound nurse posting to /requests gets STAFF_BINDING_REQUIRED.
    assert_problem(
        nurse.post(
            base,
            {
                "staff_id": staff,
                "kind": "leave",
                "start_date": "2026-12-08",
                "end_date": "2026-12-08",
            },
        ),
        403,
        "STAFF_BINDING_REQUIRED",
    )
