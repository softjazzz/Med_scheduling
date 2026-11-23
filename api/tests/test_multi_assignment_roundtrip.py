"""S26 (1B) T1.1: public API multi-assignment roundtrip, lossless legacy guard, scope auth."""

from __future__ import annotations

from typing import Any

from conftest import Api, World, assert_problem
from wardkit import make_period, small_ward

COMBO_Z = {
    "code": "Z",
    "display_name": "两头组合班",
    "color": "#fa8c16",
    "state": "work",
    "segments": [
        {"start": "08:00", "end": "12:00", "day_offset": 0},
        {"start": "16:00", "end": "20:00", "day_offset": 0},
    ],
    "paid_minutes": 420,
    "tags": ["day", "combo"],
}

NIGHT_CROSS = {
    "code": "NC",
    "display_name": "跨夜一值",
    "color": "#531dab",
    "state": "work",
    "segments": [{"start": "22:00", "end": "08:00", "day_offset": 0}],
    "paid_minutes": 480,
    "tags": ["night"],
}

STANDBY_SB = {
    "code": "SB",
    "display_name": "病区备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "08:00", "end": "12:00", "day_offset": 1}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}


def _setup_week(head: Api, world: World) -> tuple[Any, str, list[str]]:
    ward = small_ward(
        head,
        world,
        n_staff=4,
        rules=[],
        extra_shifts=(COMBO_Z, NIGHT_CROSS, STANDBY_SB),
    )
    period = make_period(ward, start="2026-12-07", end="2026-12-13")
    base = f"{ward.base}/periods/{period['id']}"
    dates = [f"2026-12-{day:02d}" for day in range(7, 14)]
    return ward, base, dates


def test_multi_assignment_roundtrip_and_legacy_write_rejected(head: Api, world: World) -> None:
    """AC-01, AC-02, AC-03: save/read multi-assignments & reject lossy legacy cells write."""
    ward, base, dates = _setup_week(head, world)
    s0, s1, s2, s3 = (ward.code_of(i) for i in range(4))
    ward_scope = {"level": "ward", "id": str(world.ward)}

    assignments: list[dict[str, Any]] = []
    for d in dates:
        # s0: single shift A (legacy-equivalent)
        assignments.append({"staff": s0, "date": d, "slot": "primary", "shift_code": "A"})
        # s1: two-segment combo shift Z (480m segments, 420m paid_minutes)
        assignments.append({"staff": s1, "date": d, "slot": "primary", "shift_code": "Z"})
        # s2: primary NC (22:00-next 08:00) + standby SB (next 08:00-12:00, adjacent boundary)
        assignments.append({"staff": s2, "date": d, "slot": "primary", "shift_code": "NC"})
        assignments.append(
            {
                "staff": s2,
                "date": d,
                "slot": "standby",
                "shift_code": "SB",
                "service_scope": ward_scope,
            }
        )
        # s3: standby-only on day 0, rest on remaining days
        if d == dates[0]:
            assignments.append(
                {
                    "staff": s3,
                    "date": d,
                    "slot": "standby",
                    "shift_code": "SB",
                    "service_scope": ward_scope,
                }
            )
        else:
            assignments.append({"staff": s3, "date": d, "slot": "primary", "shift_code": "休"})

    created = head.post(
        base + "/rosters",
        {"expected_version": 0, "assignments": assignments, "note": "s26 multi roundtrip"},
    )
    assert created.status_code == 201, created.text
    version = created.json()["version"]

    fetched = head.get(f"{base}/rosters/{version}")
    assert fetched.status_code == 200, fetched.text
    body = fetched.json()
    assert body["has_multi_assignments"] is True
    returned = body["assignments"]
    assert len(returned) == len(assignments)

    # Combo shift Z stays 1 primary record with 2 segments (480m) and paid_minutes=420
    z_day0 = [a for a in returned if a["staff"] == s1 and a["date"] == dates[0]]
    assert len(z_day0) == 1
    assert z_day0[0]["slot"] == "primary"
    assert z_day0[0]["paid_minutes"] == 420
    assert len(z_day0[0]["segments"]) == 2
    assert z_day0[0]["assignment_id"]
    assert z_day0[0]["shift_version"] is not None

    # Primary + standby both preserved with distinct slots & scopes
    s2_day0 = [a for a in returned if a["staff"] == s2 and a["date"] == dates[0]]
    assert {a["slot"] for a in s2_day0} == {"primary", "standby"}
    assert all(a["service_scope"] == ward_scope for a in s2_day0)

    # Standby-only day has no fabricated primary rest shift in assignments
    s3_day0 = [a for a in returned if a["staff"] == s3 and a["date"] == dates[0]]
    assert len(s3_day0) == 1 and s3_day0[0]["slot"] == "standby"

    # Legacy client attempting to write back via cells-only MUST be rejected without mutating
    legacy_cells = {k: list(v) for k, v in body["cells"].items()}
    legacy_cells[s0][0] = "休"
    rejected = head.post(
        base + "/rosters",
        {"expected_version": version, "cells": legacy_cells, "note": "legacy overwrite"},
    )
    assert_problem(rejected, 409, "LEGACY_CELLS_WRITE_LOSSY")

    # Head version and stored assignments remain untouched
    after = head.get(f"{base}/rosters/{version}").json()
    assert after["is_head"] is True
    assert after["assignments"] == returned


def test_legacy_cells_write_preserves_published_shift_template_version(
    head: Api, world: World
) -> None:
    """AC-03 (P1): updating same-code template v1->v2 must not let legacy cells overwrite v1."""
    ward, base, dates = _setup_week(head, world)
    s0, s1, s2, s3 = (ward.code_of(i) for i in range(4))
    cells = {
        s0: ["Z"] + ["休"] * 6,
        s1: ["A"] * 7,
        s2: ["休"] * 7,
        s3: ["休"] * 7,
    }
    saved = head.post(base + "/rosters", {"expected_version": 0, "cells": cells})
    assert saved.status_code == 201, saved.text
    v1 = saved.json()["version"]
    pub = head.post(base + "/publish", {"expected_version": v1})
    assert pub.status_code == 200, pub.text

    # Update template Z from v1 (08:00-12:00 + 16:00-20:00, paid 420) to v2 (paid 480)
    z_id = ward.shifts["Z"]["id"]
    upd = head.patch(
        f"{ward.base}/shift-types/{z_id}",
        {
            "expected_version": ward.shifts["Z"]["version"],
            "segments": [
                {"start": "09:00", "end": "13:00", "day_offset": 0},
                {"start": "17:00", "end": "21:00", "day_offset": 0},
            ],
            "paid_minutes": 480,
        },
    )
    assert upd.status_code == 200, upd.text

    # Legacy client edits only another cell (s2 day 0) via cells-only writeback
    edited_cells = {k: list(v) for k, v in cells.items()}
    edited_cells[s2][0] = "A"
    res = head.post(
        base + "/rosters",
        {
            "expected_version": v1,
            "cells": edited_cells,
            "unlock_reason": "临时增派白班",
        },
    )
    # Must either reject lossy legacy cells write (409) or preserve v1 segments/paid_minutes
    if res.status_code == 409:
        assert_problem(res, 409, "LEGACY_CELLS_WRITE_LOSSY")
    else:
        assert res.status_code == 201, res.text
        v2_body = head.get(f"{base}/rosters/{res.json()['version']}").json()
        z_rec = next(
            a for a in v2_body["assignments"] if a["staff"] == s0 and a["date"] == dates[0]
        )
        assert z_rec["paid_minutes"] == 420
        assert z_rec["segments"][0]["start"] == "08:00"


def test_forbidden_service_scope_rejected_without_new_version(head: Api, world: World) -> None:
    """AC-06 (P1): ward head nurse cannot assign unauthorized department or other campus scope."""
    ward, base, dates = _setup_week(head, world)
    s0 = ward.code_of(0)
    bad_scopes = [
        {"level": "department", "id": "dept-unauthorized"},
        {"level": "campus", "id": "other-campus"},
        {"level": "ward", "id": str(world.sibling_ward)},
    ]
    for bad_scope in bad_scopes:
        resp = head.post(
            base + "/rosters",
            {
                "expected_version": 0,
                "assignments": [
                    {
                        "staff": s0,
                        "date": dates[0],
                        "slot": "oncall_tier2",
                        "shift_code": "SB",
                        "service_scope": bad_scope,
                    }
                ],
            },
        )
        assert_problem(resp, 403, "FORBIDDEN_SERVICE_SCOPE")

    versions = head.get(base + "/rosters").json()
    assert versions == []
