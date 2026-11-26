"""S31 T4: single-cell candidate shift 150ms server-side compliance evaluation."""

from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg
from conftest import Api, World
from wardkit import make_period, small_ward

STANDBY_SB = {
    "code": "SB",
    "display_name": "病区备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "16:00", "end": "20:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}

STANDBY_EARLY = {
    "code": "SBE",
    "display_name": "早间备班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "06:00", "end": "10:00", "day_offset": 0}],
    "paid_minutes": 0,
    "tags": ["standby"],
    "counts_as_work_day": False,
    "counts_as_rest_day": False,
}

SENSITIVE_TERMS = ("孕", "哺", "怀孕", "哺乳", "妊娠", "pregnancy", "lactation")


def test_cell_candidates_30x7_compliance_redaction_speed_and_readonly(
    head: Api, owner: psycopg.Connection, world: World
) -> None:
    ward = small_ward(head, world, n_staff=30, rules=[], extra_shifts=(STANDBY_SB, STANDBY_EARLY))
    owner.execute(
        "INSERT INTO rule_governance_switch "
        "(id, tenant_id, scope_level, scope_id, pregnancy_prohibition_enabled, "
        "night_interval_hours, monthly_night_max) "
        "VALUES (%s, %s, 'tenant', %s, true, 48, 6)",
        (uuid.uuid4(), world.tenant, world.tenant),
    )
    period = make_period(ward, start="2026-12-07", end="2026-12-13")
    base = f"{ward.base}/periods/{period['id']}"
    staff_codes = [ward.code_of(i) for i in range(30)]
    s0, s1 = staff_codes[0], staff_codes[1]

    # Mark s1 with an active pregnancy restriction window covering the whole week
    preg_resp = head.post(
        f"{ward.base}/staff/{ward.staff[1]['id']}/pregnancy-lactation",
        {
            "status_type": "pregnancy",
            "start_date": "2026-12-01",
            "end_date": "2027-03-01",
        },
    )
    assert preg_resp.status_code == 201, preg_resp.text

    # Build a 30x7 draft where s0 has N on day 0 (2026-12-07) and A on day 1 (2026-12-08)
    cells: dict[str, list[str]] = {code: ["休"] * 7 for code in staff_codes}
    cells[s0][0] = "N"
    cells[s0][1] = "A"
    cells[s1][0] = "A"

    before_versions = owner.execute(
        "SELECT count(*) FROM roster_version WHERE period_id = %s", (period["id"],)
    ).fetchone()
    before_audits = owner.execute(
        "SELECT count(*) FROM audit_event WHERE ward_id = %s", (world.ward,)
    ).fetchone()

    # 1) Evaluate s0 on 2026-12-08 (day after N): N violates 48h interval; SB with A is compliant
    resp1 = head.post(
        base + "/rosters/cell-candidates",
        {
            "base_version": 0,
            "staff": s0,
            "date": "2026-12-08",
            "cells": cells,
        },
        key=None,
    )
    assert resp1.status_code == 200, resp1.text
    body1 = resp1.json()
    assert body1["staff"] == s0
    assert body1["date"] == "2026-12-08"
    assert body1["elapsed_ms"] <= 150.0, body1
    by_code_slot1: dict[tuple[str, str], dict[str, Any]] = {
        (o["shift_code"], o["slot"]): o for o in body1["options"]
    }
    assert ("N", "primary") in by_code_slot1
    assert by_code_slot1[("N", "primary")]["compliant"] is False
    assert by_code_slot1[("N", "primary")]["hard_violations"] >= 1
    assert by_code_slot1[("休", "primary")]["compliant"] is True
    assert ("SB", "standby") in by_code_slot1
    assert by_code_slot1[("SB", "standby")]["compliant"] is True
    # SBE (06:00-10:00) on 2026-12-08 overlaps cross-midnight N (22:00-08:00) and A (08:00-16:00)
    assert ("SBE", "standby") in by_code_slot1
    assert by_code_slot1[("SBE", "standby")]["compliant"] is False

    # 2) Evaluate s1 (restricted window) on 2026-12-08: N is violated, ZERO sensitive words leaked
    resp2 = head.post(
        base + "/rosters/cell-candidates",
        {
            "base_version": 0,
            "staff": s1,
            "date": "2026-12-08",
            "cells": cells,
        },
        key=None,
    )
    assert resp2.status_code == 200, resp2.text
    body2 = resp2.json()
    assert body2["elapsed_ms"] <= 150.0, body2
    by_code_slot2 = {(o["shift_code"], o["slot"]): o for o in body2["options"]}
    assert by_code_slot2[("N", "primary")]["compliant"] is False
    assert by_code_slot2[("A", "primary")]["compliant"] is True
    raw_text = json.dumps(body2, ensure_ascii=False).lower()
    for term in SENSITIVE_TERMS:
        assert term not in raw_text, f"Leaked sensitive term {term!r} in {raw_text}"

    # 4) Strictly read-only: no roster_version or audit_event written
    assert (
        owner.execute(
            "SELECT count(*) FROM roster_version WHERE period_id = %s", (period["id"],)
        ).fetchone()
        == before_versions
    )
    assert (
        owner.execute(
            "SELECT count(*) FROM audit_event WHERE ward_id = %s", (world.ward,)
        ).fetchone()
        == before_audits
    )
