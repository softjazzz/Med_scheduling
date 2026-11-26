"""S33 T2: 14-day fortnight split joint solve, contiguous checks, 2xN locks, and weekly split."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import psycopg
from conftest import Api, assert_problem
from wardkit import OFF, A, N

from nsched_api import admin
from nsched_api.db import Database
from nsched_api.worker import Worker

POST_N = {
    "code": "夜下",
    "display_name": "夜下",
    "color": "#d3adf7",
    "state": "rest",
    "tags": ["post_night"],
}
BASE_SHIFTS = (A, N, POST_N, OFF)


def _add_staff(
    api: Api, base: str, code: str, name: str, *, labels: list[str], pools: list[str]
) -> str:
    r = api.post(
        f"{base}/staff",
        {
            "code": code,
            "employee_no": f"E{code}",
            "name": name,
            "labels": labels,
            "pools": pools,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _seed_fortnight_dept(
    owner: psycopg.Connection,
    client,
    *,
    wa_staff_count: int = 3,
    wb_staff_count: int = 1,
    wa_need: int = 2,
    wb_need: int = 2,
    w1_start: date = date(2026, 12, 7),
    w1_days: int = 7,
    w2_start: date | None = None,
    w2_days: int = 7,
) -> dict:
    t1 = admin.create_tenant(owner, "双周联合求解测试医院")
    dept_a = admin.create_department(owner, t1, "DEPT-A", "重症大科")
    dept_b = admin.create_department(owner, t1, "DEPT-B", "外科大科")
    wa = admin.create_ward(owner, t1, "ICU-A", "重症一区", department_id=dept_a)
    wb = admin.create_ward(owner, t1, "ICU-B", "重症二区", department_id=dept_a)
    wc = admin.create_ward(owner, t1, "SURG-C", "外科病区", department_id=dept_b)

    dept_head_id = admin.create_user(owner, t1, "科护士长A", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_id, "department", dept_a, "write")
    head_a_id = admin.create_user(owner, t1, "护士长A", "head_nurse", [wa])
    head_b_id = admin.create_user(owner, t1, "护士长B", "head_nurse", [wb])
    head_c_id = admin.create_user(owner, t1, "护士长C", "head_nurse", [wc])

    dept_api = Api(client, admin.issue_token(owner, dept_head_id))
    head_a_api = Api(client, admin.issue_token(owner, head_a_id))
    head_b_api = Api(client, admin.issue_token(owner, head_b_id))
    head_c_api = Api(client, admin.issue_token(owner, head_c_id))

    w1_end = w1_start + timedelta(days=w1_days - 1)
    w2_s = w2_start if w2_start is not None else (w1_end + timedelta(days=1))
    w2_e = w2_s + timedelta(days=w2_days - 1)

    wa_staff_ids: list[str] = []
    wb_staff_ids: list[str] = []
    for wid, api, count, need, prefix, bucket in (
        (wa, head_a_api, wa_staff_count, wa_need, "SA", wa_staff_ids),
        (wb, head_b_api, wb_staff_count, wb_need, "SB", wb_staff_ids),
    ):
        base = f"/wards/{wid}"
        for shift in BASE_SHIFTS:
            r = api.post(f"{base}/shift-types", shift)
            assert r.status_code == 201, r.text
        for idx in range(1, count + 1):
            code = f"{prefix}{idx:02d}"
            sid = _add_staff(api, base, code, f"护士{code}", labels=["N2"], pools=["rotating"])
            bucket.append(sid)
        rules = [
            {
                "rule": {
                    "id": f"cov-{prefix.lower()}",
                    "template": "T02",
                    "priority": "hard",
                    "business_label": "白班覆盖",
                    "params": {"shifts": {"codes": ["A"]}, "min": need},
                }
            }
        ]
        r = api.put(f"{base}/rule-set", {"expected_version": 0, "rules": rules})
        assert r.status_code == 201, r.text

    def _mk_period(api: Api, wid: uuid.UUID, s: date, e: date) -> uuid.UUID:
        resp = api.post(
            f"/wards/{wid}/periods",
            {"start_date": s.isoformat(), "end_date": e.isoformat()},
        )
        assert resp.status_code == 201, resp.text
        return uuid.UUID(resp.json()["id"])

    pa_w1 = _mk_period(head_a_api, wa, w1_start, w1_end)
    pa_w2 = _mk_period(head_a_api, wa, w2_s, w2_e)
    pb_w1 = _mk_period(head_b_api, wb, w1_start, w1_end)
    pb_w2 = _mk_period(head_b_api, wb, w2_s, w2_e)
    pc_w1 = _mk_period(head_c_api, wc, w1_start, w1_end)
    pc_w2 = _mk_period(head_c_api, wc, w2_s, w2_e)

    return {
        "tenant_id": t1,
        "dept_id": dept_a,
        "wa": wa,
        "wb": wb,
        "wc": wc,
        "pa_w1": pa_w1,
        "pa_w2": pa_w2,
        "pb_w1": pb_w1,
        "pb_w2": pb_w2,
        "pc_w1": pc_w1,
        "pc_w2": pc_w2,
        "dept_api": dept_api,
        "head_a_api": head_a_api,
        "head_b_api": head_b_api,
        "wa_staff_ids": wa_staff_ids,
        "wb_staff_ids": wb_staff_ids,
        "w1_start": w1_start,
        "w1_end": w1_end,
        "w2_start": w2_s,
        "w2_end": w2_e,
    }


def test_fortnight_validation_rejects_invalid_length_gap_mismatch_dup_published_and_cross_dept(
    owner: psycopg.Connection, client
) -> None:
    # 1. Invalid week length (8 days)
    env_len = _seed_fortnight_dept(owner, client, w1_days=8, w2_days=7)
    r_len = env_len["dept_api"].post(
        f"/departments/{env_len['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {
                    "ward_id": str(env_len["wa"]),
                    "week1_period_id": str(env_len["pa_w1"]),
                    "week2_period_id": str(env_len["pa_w2"]),
                },
                {
                    "ward_id": str(env_len["wb"]),
                    "week1_period_id": str(env_len["pb_w1"]),
                    "week2_period_id": str(env_len["pb_w2"]),
                },
            ],
        },
    )
    assert_problem(r_len, 422, "FORTNIGHT_WEEK_LENGTH_INVALID")

    # 2. Non-contiguous weeks (1-day gap)
    env_gap = _seed_fortnight_dept(
        owner, client, w1_start=date(2026, 12, 7), w2_start=date(2026, 12, 15)
    )
    r_gap = env_gap["dept_api"].post(
        f"/departments/{env_gap['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {
                    "ward_id": str(env_gap["wa"]),
                    "week1_period_id": str(env_gap["pa_w1"]),
                    "week2_period_id": str(env_gap["pa_w2"]),
                },
                {
                    "ward_id": str(env_gap["wb"]),
                    "week1_period_id": str(env_gap["pb_w1"]),
                    "week2_period_id": str(env_gap["pb_w2"]),
                },
            ],
        },
    )
    assert_problem(r_gap, 422, "FORTNIGHT_WEEKS_NOT_CONTIGUOUS")

    # 3. Cross-ward date mismatch, duplicate ward, cross-department, published
    env = _seed_fortnight_dept(owner, client)
    pb_shifted = env["head_b_api"].post(
        f"/wards/{env['wb']}/periods",
        {"start_date": "2026-12-21", "end_date": "2026-12-27"},
    )
    assert pb_shifted.status_code == 201
    r_mis = env["dept_api"].post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {
                    "ward_id": str(env["wa"]),
                    "week1_period_id": str(env["pa_w1"]),
                    "week2_period_id": str(env["pa_w2"]),
                },
                {
                    "ward_id": str(env["wb"]),
                    "week1_period_id": str(env["pb_w2"]),
                    "week2_period_id": pb_shifted.json()["id"],
                },
            ],
        },
    )
    assert_problem(r_mis, 422, "JOINT_PERIOD_MISMATCH")

    r_dup = env["dept_api"].post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {
                    "ward_id": str(env["wa"]),
                    "week1_period_id": str(env["pa_w1"]),
                    "week2_period_id": str(env["pa_w2"]),
                },
                {
                    "ward_id": str(env["wa"]),
                    "week1_period_id": str(env["pa_w1"]),
                    "week2_period_id": str(env["pa_w2"]),
                },
            ],
        },
    )
    assert_problem(r_dup, 422, "JOINT_DUPLICATE_WARD")

    r_cross = env["dept_api"].post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {
                    "ward_id": str(env["wa"]),
                    "week1_period_id": str(env["pa_w1"]),
                    "week2_period_id": str(env["pa_w2"]),
                },
                {
                    "ward_id": str(env["wc"]),
                    "week1_period_id": str(env["pc_w1"]),
                    "week2_period_id": str(env["pc_w2"]),
                },
            ],
        },
    )
    assert_problem(r_cross, 403, "WARD_FORBIDDEN")

    # Published week2 rejected with 409 PERIOD_PUBLISHED
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (env["pa_w2"],),
    )
    r_pub = env["dept_api"].post(
        f"/departments/{env['dept_id']}/joint-solve-jobs",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": [
                {
                    "ward_id": str(env["wa"]),
                    "week1_period_id": str(env["pa_w1"]),
                    "week2_period_id": str(env["pa_w2"]),
                },
                {
                    "ward_id": str(env["wb"]),
                    "week1_period_id": str(env["pb_w1"]),
                    "week2_period_id": str(env["pb_w2"]),
                },
            ],
        },
    )
    assert_problem(r_pub, 409, "PERIOD_PUBLISHED")


def test_fortnight_joint_solve_splits_two_weeks_support_and_locks(
    owner: psycopg.Connection, client, app_dsn: str
) -> None:
    env = _seed_fortnight_dept(
        owner, client, wa_staff_count=3, wb_staff_count=1, wa_need=2, wb_need=2
    )
    dept_api: Api = env["dept_api"]
    head_a_api: Api = env["head_a_api"]
    head_b_api: Api = env["head_b_api"]

    # Grant 1 support nurse from WA -> WB
    sup = dept_api.post(
        f"/departments/{env['dept_id']}/support-wards",
        {
            "staff_id": env["wa_staff_ids"][0],
            "home_ward_id": str(env["wa"]),
            "support_ward_id": str(env["wb"]),
        },
    )
    assert sup.status_code == 201, sup.text

    fortnight_payload = {
        "split_mode": "fortnight_split",
        "fortnight_wards": [
            {
                "ward_id": str(env["wa"]),
                "week1_period_id": str(env["pa_w1"]),
                "week2_period_id": str(env["pa_w2"]),
            },
            {
                "ward_id": str(env["wb"]),
                "week1_period_id": str(env["pb_w1"]),
                "week2_period_id": str(env["pb_w2"]),
            },
        ],
        "department_load_balance_enabled": True,
        "time_limit_s": 20,
    }

    # Preflight returns scope="joint_fortnight"
    pf = dept_api.post(
        f"/departments/{env['dept_id']}/joint-solve-preflight",
        {
            "split_mode": "fortnight_split",
            "fortnight_wards": fortnight_payload["fortnight_wards"],
            "department_load_balance_enabled": True,
        },
    )
    assert pf.status_code == 200, pf.text
    pf_body = pf.json()
    assert pf_body["scope"] == "joint_fortnight"
    assert len(pf_body["wards"]) == 2
    assert all(w["days"] == 14 for w in pf_body["wards"])
    assert all("week1_period_id" in w and "week2_period_id" in w for w in pf_body["wards"])

    # Enqueue fortnight joint job
    r_create = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", fortnight_payload)
    assert r_create.status_code == 202, r_create.text
    job_body = r_create.json()
    assert job_body["split_mode"] == "fortnight_split"
    assert len(job_body["wards"]) == 4
    job_id = job_body["id"]

    # All 4 periods are locked -> single-ward solve on any week returns 409 JOB_ALREADY_ACTIVE
    for api_u, wid, pid in (
        (head_a_api, env["wa"], env["pa_w1"]),
        (head_a_api, env["wa"], env["pa_w2"]),
        (head_b_api, env["wb"], env["pb_w1"]),
        (head_b_api, env["wb"], env["pb_w2"]),
    ):
        blocked = api_u.post(f"/wards/{wid}/periods/{pid}/solve-jobs", {})
        assert_problem(blocked, 409, "JOB_ALREADY_ACTIVE")

    # Queued cancel releases all 4 locks
    r_cancel = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs/{job_id}/cancel", {})
    assert r_cancel.status_code == 200, r_cancel.text
    assert r_cancel.json()["status"] == "cancelled"
    locks_left = owner.execute(
        "SELECT count(*) FROM solve_period_lock WHERE owner_job_id = %s",
        (uuid.UUID(job_id),),
    ).fetchone()
    assert locks_left == (0,)

    # Re-enqueue and run Worker to completion
    r_create2 = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", fortnight_payload)
    assert r_create2.status_code == 202, r_create2.text
    job2_id = r_create2.json()["id"]

    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == uuid.UUID(job2_id)
    finally:
        db.close()

    # Locks released after completion
    locks_after = owner.execute(
        "SELECT count(*) FROM solve_period_lock WHERE owner_job_id = %s",
        (uuid.UUID(job2_id),),
    ).fetchone()
    assert locks_after == (0,)

    g2 = dept_api.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{job2_id}")
    assert g2.status_code == 200, g2.text
    j2 = g2.json()
    assert j2["status"] == "succeeded"
    assert j2["split_mode"] == "fortnight_split"
    assert j2["publishable"] is True
    assert len(j2["wards"]) == 4
    assert all(w["adopted"] is True and w["result_roster_version"] == 1 for w in j2["wards"])

    # Verify each ward's week1 & week2 rosters
    w1_dates = {(env["w1_start"] + timedelta(days=i)).isoformat() for i in range(7)}
    w2_dates = {(env["w2_start"] + timedelta(days=i)).isoformat() for i in range(7)}

    for wid, api_u, p_w1, p_w2, is_home in (
        (env["wa"], head_a_api, env["pa_w1"], env["pa_w2"], True),
        (env["wb"], head_b_api, env["pb_w1"], env["pb_w2"], False),
    ):
        v1 = api_u.get(f"/wards/{wid}/periods/{p_w1}/rosters/1").json()
        v2 = api_u.get(f"/wards/{wid}/periods/{p_w2}/rosters/1").json()
        assert v1["source"] == "joint_solve" and v1["hard_violations"] == 0 and v1["publishable"]
        assert v2["source"] == "joint_solve" and v2["hard_violations"] == 0 and v2["publishable"]
        assert all(len(row) == 7 for row in v1["cells"].values())
        assert all(len(row) == 7 for row in v2["cells"].values())

        # Support assignments stay strictly within their respective week dates
        assert all(a["date"] in w1_dates for a in v1["assignments"])
        assert all(a["date"] in w2_dates for a in v2["assignments"])
        if is_home:
            # WA floats out to WB in both weeks
            w1_floats = [
                d
                for m in v1["cell_sources"].values()
                for d, src in m.items()
                if src == "joint_float_out"
            ]
            w2_floats = [
                d
                for m in v2["cell_sources"].values()
                for d, src in m.items()
                if src == "joint_float_out"
            ]
            assert len(w1_floats) == 7 and set(w1_floats) <= w1_dates
            assert len(w2_floats) == 7 and set(w2_floats) <= w2_dates
        else:
            # WB receives external support in assignments only, NOT in cells
            w1_ext = [a for a in v1["assignments"] if a.get("is_external_support")]
            w2_ext = [a for a in v2["assignments"] if a.get("is_external_support")]
            assert len(w1_ext) == 7 and all(a["home_ward_id"] == str(env["wa"]) for a in w1_ext)
            assert len(w2_ext) == 7 and all(a["home_ward_id"] == str(env["wa"]) for a in w2_ext)
            assert set(v1["cells"].keys()) == {"SB01"}
            assert set(v2["cells"].keys()) == {"SB01"}

        # Check week2 depends_on_* persisted in DB
        dep = owner.execute(
            "SELECT depends_on_period_id, depends_on_version, depends_on_published_version, "
            "depends_on_fingerprint FROM roster_version WHERE period_id = %s AND version = 1",
            (p_w2,),
        ).fetchone()
        assert dep is not None
        assert dep[0] == p_w1
        assert dep[1] == 1
        assert dep[2] is None
        assert isinstance(dep[3], str) and len(dep[3]) == 64

    # Independent per-week drift protection: enqueue fortnight job, edit WA week2 while queued
    r_create3 = dept_api.post(f"/departments/{env['dept_id']}/joint-solve-jobs", fortnight_payload)
    assert r_create3.status_code == 202, r_create3.text
    job3_id = r_create3.json()["id"]

    wa_w2_v1 = head_a_api.get(f"/wards/{env['wa']}/periods/{env['pa_w2']}/rosters/1").json()
    r_edit = head_a_api.post(
        f"/wards/{env['wa']}/periods/{env['pa_w2']}/rosters",
        {
            "expected_version": 1,
            "assignments": wa_w2_v1["assignments"],
            "note": "在途手工改稿触发第2周漂移",
        },
    )
    assert r_edit.status_code == 201, r_edit.text
    assert r_edit.json()["version"] == 2

    db = Database(app_dsn)
    db.open()
    try:
        worker = Worker(db)
        assert worker.run_once() == uuid.UUID(job3_id)
    finally:
        db.close()

    j3 = dept_api.get(f"/departments/{env['dept_id']}/joint-solve-jobs/{job3_id}").json()
    by_pid = {w["period_id"]: w for w in j3["wards"]}
    assert by_pid[str(env["pa_w2"])]["adopted"] is False
    assert by_pid[str(env["pa_w2"])]["stale_rejected"] is True
    assert by_pid[str(env["pa_w1"])]["adopted"] is True
    assert by_pid[str(env["pb_w1"])]["adopted"] is True
    assert by_pid[str(env["pb_w2"])]["adopted"] is True
    # WA week2 head remains version 2 (not overwritten by stale joint solve v3)
    p_row = owner.execute(
        "SELECT roster_version FROM schedule_period WHERE id = %s", (env["pa_w2"],)
    ).fetchone()
    assert p_row == (2,)
