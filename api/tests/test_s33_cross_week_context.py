"""S33 T3: week1 authority, T0/T2 TOCTOU freeze, cross-week 48h/rest, and monthly night dedup."""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
from conftest import Api
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.domain.week_dependency import evaluate_week1_dependency
from nsched_api.worker import Worker

N_CROSS = {
    "code": "N",
    "display_name": "跨夜班",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "22:00", "end": "08:00"}],
    "paid_minutes": 600,
    "is_night": True,
    "tags": ["night"],
}
N_EARLY = {
    "code": "NE",
    "display_name": "早接夜",
    "color": "#475569",
    "state": "work",
    "segments": [{"start": "07:59", "end": "15:59"}],
    "paid_minutes": 480,
    "is_night": True,
    "tags": ["night"],
}
N_OK = {
    "code": "NK",
    "display_name": "准点夜",
    "color": "#334155",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "is_night": True,
    "tags": ["night"],
}


def _seed_ward(
    owner: psycopg.Connection,
    client,
    *,
    shifts: tuple[dict, ...],
    rules: list[dict],
    staff_codes: tuple[str, ...] = ("S01", "S02"),
) -> dict:
    t1 = admin.create_tenant(owner, "跨周上下文测试医院")
    ward = admin.create_ward(owner, t1, "W1", "内科一区")
    head = admin.create_user(owner, t1, "护士长", "head_nurse", [ward])
    api = Api(client, admin.issue_token(owner, head))
    base = f"/wards/{ward}"
    for s in shifts:
        r = api.post(f"{base}/shift-types", s)
        assert r.status_code == 201, r.text
    for code in staff_codes:
        r = api.post(
            f"{base}/staff",
            {
                "code": code,
                "employee_no": f"E{code}",
                "name": f"护士{code}",
                "labels": ["N2"],
                "pools": ["rotating"],
            },
        )
        assert r.status_code == 201, r.text
    r_rs = api.put(f"{base}/rule-set", {"expected_version": 0, "rules": rules})
    assert r_rs.status_code == 201, r_rs.text
    return {"tenant_id": t1, "ward_id": ward, "head_id": head, "api": api, "base": base}


def _create_period(api: Api, base: str, start: str, end: str) -> uuid.UUID:
    r = api.post(f"{base}/periods", {"start_date": start, "end_date": end})
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


def test_week2_reads_week1_published_version_ignores_unpublished_draft_and_freezes_solve_job_t0(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    rules = [
        {
            "rule": {
                "id": "max-consec-work",
                "template": "T07",
                "priority": "hard",
                "business_label": "连续上班不超过5天",
                "params": {"shifts": {"states": ["work"]}, "max_run": 5},
            }
        }
    ]
    env = _seed_ward(owner, client, shifts=(A, N, OFF), rules=rules)
    api: Api = env["api"]
    base: str = env["base"]

    p1 = _create_period(api, base, "2026-12-07", "2026-12-13")
    p2 = _create_period(api, base, "2026-12-14", "2026-12-20")

    # Week 1 v1: S01 works last 5 days (Wed..Sun) -> publish v1
    r_s1 = api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["休", "休", "A", "A", "A", "A", "A"],
                "S02": ["A", "A", "休", "休", "A", "A", "休"],
            },
        },
    )
    assert r_s1.status_code == 201, r_s1.text
    r_pub1 = api.post(f"{base}/periods/{p1}/publish", {"expected_version": 1})
    assert r_pub1.status_code == 200, r_pub1.text

    # Week 1 unpublished draft v2: unlock Sunday and change S01 Sun to OFF (NOT published!)
    r_s1_v2 = api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 1,
            "cells": {
                "S01": ["休", "休", "A", "A", "A", "A", "休"],
                "S02": ["A", "A", "休", "休", "A", "A", "休"],
            },
            "unlock_reason": "测试未发布草稿不影响第2周",
        },
    )
    assert r_s1_v2.status_code == 201, r_s1_v2.text
    assert r_s1_v2.json()["version"] == 2

    # Week 2 validate: S01 working Mon violates max_run=5 (reads published v1, ignores draft v2)
    r_val_bad = api.post(
        f"{base}/periods/{p2}/rosters/validate",
        {
            "base_version": 0,
            "cells": {
                "S01": ["A", "休", "休", "休", "休", "休", "休"],
                "S02": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_val_bad.status_code == 200, r_val_bad.text
    assert r_val_bad.json()["hard_violations"] > 0

    # Changing S01 Mon to rest clears violation; manual save records depends_on_published_version=1
    r_save_w2 = api.post(
        f"{base}/periods/{p2}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["休", "A", "A", "休", "休", "休", "休"],
                "S02": ["A", "休", "休", "A", "A", "休", "休"],
            },
        },
    )
    assert r_save_w2.status_code == 201, r_save_w2.text
    assert r_save_w2.json()["hard_violations"] == 0

    dep_row = owner.execute(
        "SELECT depends_on_period_id, depends_on_version, depends_on_published_version "
        "FROM roster_version WHERE period_id = %s AND version = 1",
        (p2,),
    ).fetchone()
    assert dep_row == (p1, 1, 1)

    # T0/T2 TOCTOU freeze: enqueue single-ward solve job on p2 while w1.published_version == 1
    r_job = api.post(f"{base}/periods/{p2}/solve-jobs", {"time_limit_s": 15})
    assert r_job.status_code == 202, r_job.text
    job_id = uuid.UUID(r_job.json()["id"])

    # Before worker runs, publish Week 1 v2!
    r_pub1_v2 = api.post(f"{base}/periods/{p1}/publish", {"expected_version": 2})
    assert r_pub1_v2.status_code == 200, r_pub1_v2.text

    # Worker finishes p2 solve -> must persist T0 frozen depends_on_published_version=1 (not 2)
    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == job_id
        dep_after = owner.execute(
            "SELECT depends_on_period_id, depends_on_version, depends_on_published_version, "
            "depends_on_fingerprint FROM roster_version WHERE period_id = %s AND version = 2",
            (p2,),
        ).fetchone()
        assert dep_after is not None
        assert dep_after[0] == p1
        assert dep_after[1] == 1
        assert dep_after[2] == 1
        with db.tx(
            env["tenant_id"],
            read_ward_ids=(env["ward_id"],),
            actor_role="head_nurse",
            actor_user_id=env["head_id"],
        ) as conn:
            chk = evaluate_week1_dependency(
                conn,
                env["ward_id"],
                {
                    "depends_on_period_id": dep_after[0],
                    "depends_on_version": dep_after[1],
                    "depends_on_published_version": dep_after[2],
                    "depends_on_fingerprint": dep_after[3],
                },
            )
            assert chk.stale is True
            assert chk.expected_week1_version == 1
            assert chk.current_week1_version == 2
    finally:
        db.close()


def test_cross_week_48h_night_interval_boundary_without_governance_row(
    owner: psycopg.Connection, client
) -> None:
    rules = [
        {
            "rule": {
                "id": "night-48h",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜班间隔不少于48小时",
                "params": {
                    "kind": "min_shift_interval",
                    "shifts": {"codes": ["N", "NE", "NK"]},
                    "min_interval_hours": 48,
                },
            }
        }
    ]
    env = _seed_ward(owner, client, shifts=(A, N_CROSS, N_EARLY, N_OK, OFF), rules=rules)
    api: Api = env["api"]
    base: str = env["base"]

    p1 = _create_period(api, base, "2026-12-07", "2026-12-13")
    p2 = _create_period(api, base, "2026-12-14", "2026-12-20")

    # Week 1: S01 works N (22:00-08:00 cross-day) on Sun 2026-12-13 -> ends Mon 2026-12-14 08:00
    r_s1 = api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["休", "休", "休", "休", "休", "休", "N"],
                "S02": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_s1.status_code == 201, r_s1.text
    assert api.post(f"{base}/periods/{p1}/publish", {"expected_version": 1}).status_code == 200

    # Week 2 Wed 2026-12-16: NE starts 07:59 (47h59m after Mon 08:00) -> blocked
    r_early = api.post(
        f"{base}/periods/{p2}/rosters/validate",
        {
            "base_version": 0,
            "cells": {
                "S01": ["休", "休", "NE", "休", "休", "休", "休"],
                "S02": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_early.status_code == 200, r_early.text
    assert r_early.json()["hard_violations"] > 0

    # Week 2 Wed 2026-12-16: NK starts 08:00 (48h00m after Mon 08:00) -> allowed
    r_ok = api.post(
        f"{base}/periods/{p2}/rosters/validate",
        {
            "base_version": 0,
            "cells": {
                "S01": ["休", "休", "NK", "休", "休", "休", "休"],
                "S02": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["hard_violations"] == 0


def test_cross_month_weekly_night_max_and_same_period_replacement_no_double_count(
    owner: psycopg.Connection, client
) -> None:
    rules = [
        {
            "rule": {
                "id": "monthly-night-max-2",
                "template": "T06",
                "priority": "hard",
                "business_label": "自然月夜班上限2个",
                "params": {
                    "basis": "shifts",
                    "shifts": {"codes": ["N"]},
                    "window": "month",
                    "max": 2,
                    "include_external_published_nights": True,
                },
            }
        }
    ]
    env = _seed_ward(owner, client, shifts=(A, N, OFF), rules=rules)
    api: Api = env["api"]
    base: str = env["base"]

    # Cross-month week 1: Oct 26 .. Nov 1 (Sun Nov 1 is in November)
    p1 = _create_period(api, base, "2026-10-26", "2026-11-01")
    # Week 2: Nov 2 .. Nov 8 (all in November)
    p2 = _create_period(api, base, "2026-11-02", "2026-11-08")

    # Week 1: S01 has 1 night on Nov 1 (and 1 night on Oct 27 which is in October)
    r_s1 = api.post(
        f"{base}/periods/{p1}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["休", "N", "休", "休", "休", "休", "N"],
                "S02": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_s1.status_code == 201, r_s1.text
    assert api.post(f"{base}/periods/{p1}/publish", {"expected_version": 1}).status_code == 200

    # Week 2: S01 with 2 nights in Nov -> 1 (W1 Nov 1) + 2 = 3 > 2 -> blocked!
    r_over = api.post(
        f"{base}/periods/{p2}/rosters/validate",
        {
            "base_version": 0,
            "cells": {
                "S01": ["休", "休", "N", "休", "休", "N", "休"],
                "S02": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_over.status_code == 200, r_over.text
    assert r_over.json()["hard_violations"] > 0

    # Week 2: S01 with 1 night (Nov 5) -> 1 + 1 = 2 <= 2 -> valid and publishable
    r_s2 = api.post(
        f"{base}/periods/{p2}/rosters",
        {
            "expected_version": 0,
            "cells": {
                "S01": ["休", "休", "休", "N", "休", "休", "休"],
                "S02": ["休", "休", "休", "休", "休", "休", "休"],
            },
        },
    )
    assert r_s2.status_code == 201, r_s2.text
    assert r_s2.json()["hard_violations"] == 0
    assert api.post(f"{base}/periods/{p2}/publish", {"expected_version": 1}).status_code == 200

    # Swap S01 and S02 on Nov 5 -> no double count via replaced_assignment_ids
    r_swap = api.post(
        f"{base}/periods/{p2}/swaps",
        {
            "staff_a": "S01",
            "staff_b": "S02",
            "date": date(2026, 11, 5).isoformat(),
            "expected_version": 1,
        },
    )
    assert r_swap.status_code == 200, r_swap.text
    # Verify swap version also recorded depends_on_period_id = p1, depends_on_published_version = 1
    dep_swap = owner.execute(
        "SELECT depends_on_period_id, depends_on_version, depends_on_published_version "
        "FROM roster_version WHERE period_id = %s AND version = 2",
        (p2,),
    ).fetchone()
    assert dep_swap == (p1, 1, 1)
