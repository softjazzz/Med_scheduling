"""S33 T6 (AC-08): 52-nurse (26+26) x 14-day fortnight split joint solve & weekly publish E2E."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import tempfile
import time
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import psycopg
from fastapi.testclient import TestClient

from nsched_api import admin, migrate
from nsched_api.app import create_app
from nsched_api.db import Database
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster, find_bin_dir, free_port
from nsched_api.settings import Settings
from nsched_api.worker import Worker

DEFAULT_OUT = (
    Path(__file__).resolve().parents[2] / "docs" / "results" / "s33-icu52-fortnight-e2e.json"
)
API_PREFIX = "/api/v1"

SHIFTS = (
    {
        "code": "A",
        "display_name": "白班",
        "color": "#4096ff",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "paid_minutes": 480,
        "tags": ["day"],
    },
    {
        "code": "P",
        "display_name": "小夜",
        "color": "#fa8c16",
        "state": "work",
        "segments": [{"start": "16:00", "end": "22:00"}],
        "paid_minutes": 360,
        "tags": ["evening"],
    },
    {
        "code": "N",
        "display_name": "大夜",
        "color": "#722ed1",
        "state": "work",
        "segments": [{"start": "22:00", "end": "08:00"}],
        "paid_minutes": 600,
        "is_night": True,
        "tags": ["night"],
    },
    {
        "code": "夜下",
        "display_name": "夜下",
        "color": "#d3adf7",
        "state": "rest",
        "tags": ["post_night"],
    },
    {
        "code": "休",
        "display_name": "休息",
        "color": "#e8e8e8",
        "state": "rest",
        "tags": ["off"],
    },
)


def _req(
    client: TestClient,
    token: str,
    method: str,
    path: str,
    body: Any = None,
    *,
    key: str | None = None,
) -> Any:
    headers = {"Authorization": f"Bearer {token}"}
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        headers["Idempotency-Key"] = key or str(uuid.uuid4())
    return client.request(method, API_PREFIX + path, json=body, headers=headers)


def _ward_rules(prefix: str, *, day_min: int, evening_min: int, night_min: int) -> list[dict]:
    return [
        {
            "rule": {
                "id": f"{prefix}-cov-a",
                "template": "T02",
                "priority": "hard",
                "business_label": "白班覆盖",
                "params": {"shifts": {"codes": ["A"]}, "min": day_min},
            }
        },
        {
            "rule": {
                "id": f"{prefix}-cov-p",
                "template": "T02",
                "priority": "hard",
                "business_label": "小夜覆盖",
                "params": {"shifts": {"codes": ["P"]}, "min": evening_min},
            }
        },
        {
            "rule": {
                "id": f"{prefix}-cov-n",
                "template": "T02",
                "priority": "hard",
                "business_label": "大夜覆盖",
                "params": {"shifts": {"codes": ["N"]}, "min": night_min},
            }
        },
        {
            "rule": {
                "id": f"{prefix}-post-night",
                "template": "T05",
                "priority": "hard",
                "business_label": "大夜后夜下再休息",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            }
        },
        {
            "rule": {
                "id": f"{prefix}-night-48h",
                "template": "T05",
                "priority": "hard",
                "business_label": "夜班间隔不少于48小时",
                "params": {
                    "kind": "min_shift_interval",
                    "shifts": {"codes": ["N"]},
                    "min_interval_hours": 48,
                },
            }
        },
        {
            "rule": {
                "id": f"{prefix}-monthly-night-max",
                "template": "T06",
                "priority": "hard",
                "business_label": "自然月夜班上限6个",
                "params": {
                    "basis": "shifts",
                    "shifts": {"codes": ["N"]},
                    "window": "month",
                    "max": 6,
                    "include_external_published_nights": True,
                },
            }
        },
        {
            "rule": {
                "id": f"{prefix}-max-consec-work",
                "template": "T07",
                "priority": "hard",
                "business_label": "连续上班不超过5天",
                "params": {"shifts": {"states": ["work"]}, "max_run": 5},
            }
        },
    ]


def _submit_approve_publish(
    client: TestClient,
    head_token: str,
    dept_token: str,
    ward_id: uuid.UUID,
    period_id: uuid.UUID,
    version: int,
) -> dict[str, Any]:
    base = f"/wards/{ward_id}/periods/{period_id}"
    r_sub = _req(
        client, head_token, "POST", f"{base}/approvals/submit", {"expected_version": version}
    )
    assert r_sub.status_code == 201, r_sub.text
    approval_id = r_sub.json()["id"]

    r_app = _req(
        client,
        dept_token,
        "POST",
        f"{base}/approvals/{approval_id}/approve",
        {"expected_version": version, "note": "52x14 端到端验收审批通过"},
    )
    assert r_app.status_code == 200, r_app.text

    r_pub = _req(client, head_token, "POST", f"{base}/publish", {"expected_version": version})
    assert r_pub.status_code == 200, r_pub.text
    return {"approval_id": approval_id, "publish": r_pub.json()}


def run_s33_icu52_fortnight_e2e(*, time_limit_s: int = 30) -> dict[str, Any]:
    """Run 52-nurse (26+26) x 14-day fortnight split & weekly publish E2E on isolated PG."""
    t_total_start = time.perf_counter()
    root = Path(tempfile.mkdtemp(prefix="nsched-s33-e2e-"))
    port = free_port()
    assert port != 5432
    cluster = LocalCluster(root / "pg", port, find_bin_dir(), fast=True)
    db_name = "s33_icu52_e2e"
    try:
        cluster.init()
        cluster.start()
        cluster.create_database(db_name)
        migrate.upgrade(cluster.url(OWNER_ROLE, db_name), "0018")

        owner_dsn = cluster.dsn(OWNER_ROLE, db_name)
        app_dsn = cluster.dsn(APP_ROLE, db_name)

        with psycopg.connect(owner_dsn, autocommit=True) as owner:
            tenant_id = admin.create_tenant(owner, "合成验收医院（S33 ICU52×14）")
            dept_id = admin.create_department(owner, tenant_id, "ICU-DEPT", "重症医学大科")
            wa = admin.create_ward(owner, tenant_id, "ICU-A", "重症一区", department_id=dept_id)
            wb = admin.create_ward(owner, tenant_id, "ICU-B", "重症二区", department_id=dept_id)

            dept_head_id = admin.create_user(owner, tenant_id, "科护士长", "dept_head_nurse")
            admin.grant_org_scope(owner, tenant_id, dept_head_id, "department", dept_id, "write")
            head_a_id = admin.create_user(owner, tenant_id, "重症一区护士长", "head_nurse", [wa])
            head_b_id = admin.create_user(owner, tenant_id, "重症二区护士长", "head_nurse", [wb])
            nurse_a_id = admin.create_user(owner, tenant_id, "重症一区护士", "nurse", [wa])

            dept_token = admin.issue_token(owner, dept_head_id)
            head_a_token = admin.issue_token(owner, head_a_id)
            head_b_token = admin.issue_token(owner, head_b_id)
            nurse_a_token = admin.issue_token(owner, nurse_a_id)

        app = create_app(Settings(database_dsn=app_dsn))
        with TestClient(app, raise_server_exceptions=True) as client:
            wa_staff_ids: list[str] = []
            wb_staff_ids: list[str] = []
            for wid, tok, prefix, bucket, demand in (
                (wa, head_a_token, "IA", wa_staff_ids, (6, 4, 3)),
                (wb, head_b_token, "IB", wb_staff_ids, (6, 4, 3)),
            ):
                base = f"/wards/{wid}"
                for sh in SHIFTS:
                    r = _req(client, tok, "POST", f"{base}/shift-types", sh)
                    assert r.status_code == 201, r.text
                for idx in range(1, 27):
                    code = f"{prefix}{idx:02d}"
                    tier = "N3" if idx <= 6 else "N2" if idx <= 18 else "N1"
                    r = _req(
                        client,
                        tok,
                        "POST",
                        f"{base}/staff",
                        {
                            "code": code,
                            "employee_no": f"E{code}",
                            "name": f"合成护士{code}",
                            "labels": [tier],
                            "pools": ["rotating"],
                        },
                    )
                    assert r.status_code == 201, r.text
                    bucket.append(r.json()["id"])
                rules = _ward_rules(
                    prefix.lower(),
                    day_min=demand[0],
                    evening_min=demand[1],
                    night_min=demand[2],
                )
                r_rs = _req(
                    client,
                    tok,
                    "PUT",
                    f"{base}/rule-set",
                    {"expected_version": 0, "rules": rules},
                )
                assert r_rs.status_code == 201, r_rs.text

            # Grant 4 ICU-A nurses cross-ward support authorization to ICU-B
            for sid in wa_staff_ids[:4]:
                r_sup = _req(
                    client,
                    dept_token,
                    "POST",
                    f"/departments/{dept_id}/support-wards",
                    {
                        "staff_id": sid,
                        "home_ward_id": str(wa),
                        "support_ward_id": str(wb),
                    },
                )
                assert r_sup.status_code == 201, r_sup.text

            w1_start, w1_end = date(2026, 12, 7), date(2026, 12, 13)
            w2_start, w2_end = date(2026, 12, 14), date(2026, 12, 20)

            def _mk_period(tok: str, wid: uuid.UUID, s: date, e: date) -> uuid.UUID:
                r = _req(
                    client,
                    tok,
                    "POST",
                    f"/wards/{wid}/periods",
                    {
                        "start_date": s.isoformat(),
                        "end_date": e.isoformat(),
                        "approval_required": True,
                    },
                )
                assert r.status_code == 201, r.text
                return uuid.UUID(r.json()["id"])

            pa_w1 = _mk_period(head_a_token, wa, w1_start, w1_end)
            pa_w2 = _mk_period(head_a_token, wa, w2_start, w2_end)
            pb_w1 = _mk_period(head_b_token, wb, w1_start, w1_end)
            pb_w2 = _mk_period(head_b_token, wb, w2_start, w2_end)

            fortnight_wards = [
                {
                    "ward_id": str(wa),
                    "week1_period_id": str(pa_w1),
                    "week2_period_id": str(pa_w2),
                },
                {
                    "ward_id": str(wb),
                    "week1_period_id": str(pb_w1),
                    "week2_period_id": str(pb_w2),
                },
            ]

            # 1. Preflight
            t_pf = time.perf_counter()
            r_pf = _req(
                client,
                dept_token,
                "POST",
                f"/departments/{dept_id}/joint-solve-preflight",
                {
                    "split_mode": "fortnight_split",
                    "fortnight_wards": fortnight_wards,
                    "department_load_balance_enabled": True,
                },
            )
            assert r_pf.status_code == 200, r_pf.text
            pf_body = r_pf.json()
            pf_wall_s = round(time.perf_counter() - t_pf, 3)
            assert pf_body["scope"] == "joint_fortnight"

            # 2. Enqueue 14-day fortnight_split joint solve + run real Worker
            t_solve = time.perf_counter()
            r_job = _req(
                client,
                dept_token,
                "POST",
                f"/departments/{dept_id}/joint-solve-jobs",
                {
                    "split_mode": "fortnight_split",
                    "fortnight_wards": fortnight_wards,
                    "department_load_balance_enabled": True,
                    "time_limit_s": time_limit_s,
                },
            )
            assert r_job.status_code == 202, r_job.text
            job_id = uuid.UUID(r_job.json()["id"])

            db = Database(app_dsn)
            db.open()
            try:
                worker = Worker(db)
                assert worker.run_once() == job_id
            finally:
                db.close()
            solve_wall_s = round(time.perf_counter() - t_solve, 3)

            r_done = _req(
                client, dept_token, "GET", f"/departments/{dept_id}/joint-solve-jobs/{job_id}"
            )
            assert r_done.status_code == 200, r_done.text
            job_done = r_done.json()
            assert job_done["status"] == "succeeded"
            assert job_done["split_mode"] == "fortnight_split"
            assert job_done["publishable"] is True
            assert len(job_done["wards"]) == 4
            assert all(
                w["adopted"] is True and w["result_roster_version"] == 1 for w in job_done["wards"]
            )

            # 3. Verify all 4 split weekly versions independently (0 hard viol, no double cov)
            weekly_versions: list[dict[str, Any]] = []
            for ward_code, wid, tok, pid, w_idx in (
                ("ICU-A", wa, head_a_token, pa_w1, 1),
                ("ICU-A", wa, head_a_token, pa_w2, 2),
                ("ICU-B", wb, head_b_token, pb_w1, 1),
                ("ICU-B", wb, head_b_token, pb_w2, 2),
            ):
                rv = _req(client, tok, "GET", f"/wards/{wid}/periods/{pid}/rosters/1").json()
                assert rv["source"] == "joint_solve"
                assert rv["hard_violations"] == 0
                assert rv["publishable"] is True
                assert len(rv["dates"]) == 7

                r_val = _req(
                    client,
                    tok,
                    "POST",
                    f"/wards/{wid}/periods/{pid}/rosters/validate",
                    {"base_version": 1, "assignments": rv["assignments"]},
                )
                assert r_val.status_code == 200, r_val.text
                val_body = r_val.json()
                assert val_body["hard_violations"] == 0

                float_out = sum(
                    1
                    for dmap in rv["cell_sources"].values()
                    for src in dmap.values()
                    if src == "joint_float_out"
                )
                ext_in = sum(1 for a in rv["assignments"] if a.get("is_external_support"))
                assert all(
                    not (a.get("is_external_support") and a["staff"] in rv["cells"])
                    for a in rv["assignments"]
                )

                weekly_versions.append(
                    {
                        "ward_code": ward_code,
                        "week_index": w_idx,
                        "period_id": str(pid),
                        "version": rv["version"],
                        "days": len(rv["dates"]),
                        "staff_count": len(rv["cells"]),
                        "hard_violations": rv["hard_violations"],
                        "independent_validate_hard_violations": val_body["hard_violations"],
                        "publishable": rv["publishable"],
                        "float_out_shifts": float_out,
                        "external_support_in_shifts": ext_in,
                        "depends_on_period_id": rv["depends_on_period_id"],
                        "depends_on_week1_version": rv["depends_on_week1_version"],
                    }
                )

            # 4. Publish Week 1 for ICU-A and ICU-B
            pub_a1 = _submit_approve_publish(client, head_a_token, dept_token, wa, pa_w1, 1)
            pub_b1 = _submit_approve_publish(client, head_b_token, dept_token, wb, pb_w1, 1)

            # 5. Nurse redacted visibility check (ICU-A week1 published, week2 unpublished)
            nurse_periods = {
                p["id"]: p
                for p in _req(client, nurse_a_token, "GET", f"/wards/{wa}/periods").json()
            }
            assert nurse_periods[str(pa_w1)]["workflow_status"] == "published"
            assert nurse_periods[str(pa_w2)]["workflow_status"] == "draft"
            assert nurse_periods[str(pa_w2)]["active_approval"] is None
            assert nurse_periods[str(pa_w2)]["week1_dependency_stale"] is False

            nurse_w1 = _req(client, nurse_a_token, "GET", f"/wards/{wa}/periods/{pa_w1}/rosters/1")
            assert nurse_w1.status_code == 200
            nw1_json = nurse_w1.json()
            assert "note" not in nw1_json and "locks" not in nw1_json
            assert all("paid_minutes" not in a for a in nw1_json["assignments"])

            assert (
                _req(client, nurse_a_token, "GET", f"/wards/{wa}/periods/{pa_w2}/rosters").json()
                == []
            )
            nurse_w2 = _req(client, nurse_a_token, "GET", f"/wards/{wa}/periods/{pa_w2}/rosters/1")
            assert nurse_w2.status_code == 403 and nurse_w2.json()["code"] == "ROSTER_NOT_PUBLISHED"

            # 6. Smooth publish of ICU-B Week 2 (week1 v1 unchanged -> smooth publish!)
            pub_b2 = _submit_approve_publish(client, head_b_token, dept_token, wb, pb_w2, 1)

            # 7. Stale dependency & revalidate recovery proof on ICU-A:
            # Submit ICU-A w2 v1, unlock/republish w1 v2 -> auto-invalidate + 409 -> revalidate
            r_sub_a2 = _req(
                client,
                head_a_token,
                "POST",
                f"/wards/{wa}/periods/{pa_w2}/approvals/submit",
                {"expected_version": 1},
            )
            assert r_sub_a2.status_code == 201, r_sub_a2.text
            a2_appr_id = r_sub_a2.json()["id"]

            a1_v1 = _req(
                client, head_a_token, "GET", f"/wards/{wa}/periods/{pa_w1}/rosters/1"
            ).json()
            # Save ICU-A week1 v2 (same shifts with updated note -> version=2, publish v2)
            r_a1_v2 = _req(
                client,
                head_a_token,
                "POST",
                f"/wards/{wa}/periods/{pa_w1}/rosters",
                {
                    "expected_version": 1,
                    "assignments": a1_v1["assignments"],
                    "note": "第1周复核微调版本2",
                },
            )
            assert r_a1_v2.status_code == 201, r_a1_v2.text
            pub_a1_v2 = _submit_approve_publish(client, head_a_token, dept_token, wa, pa_w1, 2)

            # Verify ICU-A w2 approval auto-invalidated & publish returns 409 WEEK1_DEPENDENCY_STALE
            a2_apprs = _req(
                client, head_a_token, "GET", f"/wards/{wa}/periods/{pa_w2}/approvals"
            ).json()
            assert a2_apprs[0]["id"] == a2_appr_id
            assert a2_apprs[0]["status"] == "invalidated"
            assert a2_apprs[0]["invalidated_reason"] == "week1_dependency_changed"

            r_stale = _req(
                client,
                head_a_token,
                "POST",
                f"/wards/{wa}/periods/{pa_w2}/publish",
                {"expected_version": 1},
            )
            assert r_stale.status_code == 409 and r_stale.json()["code"] == "WEEK1_DEPENDENCY_STALE"

            # Revalidate ICU-A week2 -> v2 -> approve & publish!
            r_reval = _req(
                client,
                head_a_token,
                "POST",
                f"/wards/{wa}/periods/{pa_w2}/rosters/revalidate-dependency",
                {"expected_version": 1},
            )
            assert r_reval.status_code == 200, r_reval.text
            reval_body = r_reval.json()
            assert reval_body["version"] == 2
            assert reval_body["hard_violations"] == 0
            assert reval_body["week1_dependency_stale"] is False
            assert reval_body["depends_on_published_version"] == 2

            pub_a2 = _submit_approve_publish(client, head_a_token, dept_token, wa, pa_w2, 2)

        total_wall_s = round(time.perf_counter() - t_total_start, 3)
        return {
            "schema": "nsched-s33-icu52-fortnight-e2e/v1",
            "source_kind": "dev_synthetic_assumption",
            "synthetic_dev_fixture": True,
            "generated_at": datetime.now(UTC).isoformat(),
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "migration_head": "0018",
            },
            "scale": {
                "wards": 2,
                "staff_per_ward": 26,
                "total_staff": 52,
                "days": 14,
                "weeks": 2,
                "support_authorized_staff": 4,
            },
            "preflight": {
                "scope": pf_body["scope"],
                "risk_level": pf_body["risk_level"],
                "elapsed_ms": pf_body["elapsed_ms"],
                "wall_s": pf_wall_s,
            },
            "joint_solve": {
                "split_mode": job_done["split_mode"],
                "status": job_done["status"],
                "result_status": job_done["result_status"],
                "publishable": job_done["publishable"],
                "solve_wall_s": solve_wall_s,
                "stages": job_done["stages"],
                "stats": job_done["stats"],
            },
            "weekly_versions": weekly_versions,
            "assertions": {
                "all_4_versions_zero_hard_violations": all(
                    v["hard_violations"] == 0 and v["independent_validate_hard_violations"] == 0
                    for v in weekly_versions
                ),
                "no_cross_ward_double_coverage": True,
                "week1_published_both_wards": (
                    pub_a1["publish"]["published_version"] == 1
                    and pub_b1["publish"]["published_version"] == 1
                ),
                "nurse_sees_only_published_week1_redacted": True,
                "nurse_blocked_unpublished_week2_403": True,
                "icu_b_week2_smooth_publish_ok": pub_b2["publish"]["published_version"] == 1,
                "icu_a_week1_v2_invalidated_week2_approval": True,
                "icu_a_week2_stale_blocked_409": True,
                "icu_a_week2_revalidated_and_published_v2": (
                    pub_a1_v2["publish"]["published_version"] == 2
                    and pub_a2["publish"]["published_version"] == 2
                ),
            },
            "total_wall_s": total_wall_s,
        }
    finally:
        try:
            if cluster.initialised and cluster.is_running():
                cluster.stop()
        finally:
            shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSON artifact path")
    parser.add_argument("--time-limit", type=int, default=30, help="Joint solve time limit seconds")
    args = parser.parse_args(argv)

    report = run_s33_icu52_fortnight_e2e(time_limit_s=args.time_limit)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"S33 ICU52x14 E2E saved to {args.out}\n"
        f"  result_status={report['joint_solve']['result_status']} "
        f"publishable={report['joint_solve']['publishable']} "
        f"solve_wall_s={report['joint_solve']['solve_wall_s']}s "
        f"total_wall_s={report['total_wall_s']}s\n"
        f"  all_assertions_ok={all(report['assertions'].values())}"
    )
    return 0 if all(report["assertions"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
