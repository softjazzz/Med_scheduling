"""S33 T1: migration 0018, composite FKs, fail-closed RLS, functions, and stateful downgrade."""

from __future__ import annotations

import datetime as dt
import uuid

import psycopg
import pytest
from alembic import command
from psycopg.types.json import Jsonb
from sqlalchemy.exc import ProgrammingError

from nsched_api import admin, migrate
from nsched_api.db import Database
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster


def _seed_fortnight_org(owner: psycopg.Connection) -> dict[str, uuid.UUID]:
    t1 = admin.create_tenant(owner, "医院A")
    t2 = admin.create_tenant(owner, "医院B")
    dept_a = admin.create_department(owner, t1, "D1", "重症大科")
    dept_b = admin.create_department(owner, t1, "D2", "外科大科")
    dept_t2 = admin.create_department(owner, t2, "D1", "他院重症")

    w_a1 = admin.create_ward(owner, t1, "WA1", "ICU-A", department_id=dept_a)
    w_a2 = admin.create_ward(owner, t1, "WA2", "ICU-B", department_id=dept_a)
    w_b1 = admin.create_ward(owner, t1, "WB1", "神经外科", department_id=dept_b)
    w_t2 = admin.create_ward(owner, t2, "WT2", "他院ICU", department_id=dept_t2)

    head_a1 = admin.create_user(owner, t1, "护士长A1", "head_nurse", [w_a1])
    nurse_a1 = admin.create_user(owner, t1, "护士A1", "nurse", [w_a1])
    dept_head_w = admin.create_user(owner, t1, "科护士长A写", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_w, "department", dept_a, "write")
    dept_head_r = admin.create_user(owner, t1, "科护士长A只读", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_r, "department", dept_a, "read")

    # Staff S001 in w_a1 with employee_no E001, plus matching employee_no in w_a2 for support dedup
    s_a1 = uuid.uuid4()
    s_a2_alias = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S001', 'E001', '张一')",
        (s_a1, t1, w_a1),
    )
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S001', 'E001', '张一')",
        (s_a2_alias, t1, w_a2),
    )

    # Shift types (N = night) in w_a1 and w_a2
    for wid in (w_a1, w_a2):
        owner.execute(
            """
            INSERT INTO shift_type
                (id, tenant_id, ward_id, code, display_name, color, state, is_night, tags,
                 segments, paid_minutes)
            VALUES (%s, %s, %s, 'N', '夜班', '#334155', 'work', true, ARRAY['night'],
                    '[{"start":"22:00","end":"08:00","cross_day":true}]'::jsonb, 600)
            """,
            (uuid.uuid4(), t1, wid),
        )

    p_a1_w1, p_a1_w2 = uuid.uuid4(), uuid.uuid4()
    p_a2_w1, p_a2_w2 = uuid.uuid4(), uuid.uuid4()
    p_b1_w1, p_t2_w1 = uuid.uuid4(), uuid.uuid4()
    for pid, tid, wid, start, end in (
        (p_a1_w1, t1, w_a1, "2026-12-07", "2026-12-13"),
        (p_a1_w2, t1, w_a1, "2026-12-14", "2026-12-20"),
        (p_a2_w1, t1, w_a2, "2026-12-07", "2026-12-13"),
        (p_a2_w2, t1, w_a2, "2026-12-14", "2026-12-20"),
        (p_b1_w1, t1, w_b1, "2026-12-07", "2026-12-13"),
        (p_t2_w1, t2, w_t2, "2026-12-07", "2026-12-13"),
    ):
        owner.execute(
            "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
            "VALUES (%s, %s, %s, %s, %s)",
            (pid, tid, wid, start, end),
        )

    return {
        "t1": t1,
        "t2": t2,
        "dept_a": dept_a,
        "dept_b": dept_b,
        "dept_t2": dept_t2,
        "w_a1": w_a1,
        "w_a2": w_a2,
        "w_b1": w_b1,
        "w_t2": w_t2,
        "head_a1": head_a1,
        "nurse_a1": nurse_a1,
        "dept_head_w": dept_head_w,
        "dept_head_r": dept_head_r,
        "s_a1": s_a1,
        "p_a1_w1": p_a1_w1,
        "p_a1_w2": p_a1_w2,
        "p_a2_w1": p_a2_w1,
        "p_a2_w2": p_a2_w2,
        "p_b1_w1": p_b1_w1,
        "p_t2_w1": p_t2_w1,
    }


def test_0018_schema_constraints_and_composite_fks(owner: psycopg.Connection) -> None:
    ids = _seed_fortnight_org(owner)

    # 1. joint_solve_job.split_mode supports fortnight_split and rejects unknown mode
    j_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO joint_solve_job
            (id, tenant_id, department_id, start_date, end_date, split_mode,
             fingerprint, problem, requested_by)
        VALUES (%s, %s, %s, '2026-12-07', '2026-12-20', 'fortnight_split', 'fp1', '{}', %s)
        """,
        (j_id, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            """
            INSERT INTO joint_solve_job
                (id, tenant_id, department_id, start_date, end_date, split_mode,
                 fingerprint, problem, requested_by)
            VALUES (%s, %s, %s, '2026-12-07', '2026-12-20', 'invalid_mode', 'fp2', '{}', %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["dept_a"], ids["dept_head_w"]),
        )

    # 2. joint_solve_job_ward allows same ward_id with week_index 1 & 2, rejects dup (job,ward,wk)
    for w_idx, pid in ((1, ids["p_a1_w1"]), (2, ids["p_a1_w2"])):
        owner.execute(
            """
            INSERT INTO joint_solve_job_ward
                (id, tenant_id, department_id, joint_job_id, ward_id, period_id, week_index,
                 base_roster_version, rule_set_version, config_version, requests_version)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 1, 1, 0)
            """,
            (uuid.uuid4(), ids["t1"], ids["dept_a"], j_id, ids["w_a1"], pid, w_idx),
        )
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            """
            INSERT INTO joint_solve_job_ward
                (id, tenant_id, department_id, joint_job_id, ward_id, period_id, week_index,
                 base_roster_version, rule_set_version, config_version, requests_version)
            VALUES (%s, %s, %s, %s, %s, %s, 1, 0, 1, 1, 0)
            """,
            (uuid.uuid4(), ids["t1"], ids["dept_a"], j_id, ids["w_a1"], ids["p_a2_w1"]),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            """
            INSERT INTO joint_solve_job_ward
                (id, tenant_id, department_id, joint_job_id, ward_id, period_id, week_index,
                 base_roster_version, rule_set_version, config_version, requests_version)
            VALUES (%s, %s, %s, %s, %s, %s, 3, 0, 1, 1, 0)
            """,
            (uuid.uuid4(), ids["t1"], ids["dept_a"], j_id, ids["w_a2"], ids["p_a2_w1"]),
        )

    # 3. roster_version depends_on_* CHECK and same-tenant same-ward composite FK
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells,
             rule_set_version, config_version, requests_version, hard_violations, publishable,
             depends_on_period_id, depends_on_version, depends_on_published_version,
             depends_on_fingerprint)
        VALUES (%s, %s, %s, %s, 1, 'joint_solve', '{}', 1, 1, 0, 0, true, %s, 1, NULL, 'abc')
        """,
        (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w2"], ids["p_a1_w1"]),
    )

    # depends_on_published_version without depends_on_period_id rejected by CHECK
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            """
            INSERT INTO roster_version
                (id, tenant_id, ward_id, period_id, version, source, cells,
                 rule_set_version, config_version, requests_version, hard_violations, publishable,
                 depends_on_period_id, depends_on_version, depends_on_published_version)
            VALUES (%s, %s, %s, %s, 2, 'manual', '{}', 1, 1, 0, 0, true, NULL, NULL, 1)
            """,
            (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w2"]),
        )

    # cross-ward depends_on_period_id rejected by composite FK
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO roster_version
                (id, tenant_id, ward_id, period_id, version, source, cells,
                 rule_set_version, config_version, requests_version, hard_violations, publishable,
                 depends_on_period_id, depends_on_version)
            VALUES (%s, %s, %s, %s, 3, 'manual', '{}', 1, 1, 0, 0, true, %s, 1)
            """,
            (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w2"], ids["p_a2_w1"]),
        )

    # 4. roster_approval depends_on_* CHECK and composite FK
    owner.execute(
        """
        INSERT INTO roster_approval
            (id, tenant_id, ward_id, period_id, roster_version, rule_set_version,
             config_version, requests_version, status, submitted_by,
             depends_on_period_id, depends_on_version, depends_on_published_version)
        VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s, %s, 1, 1)
        """,
        (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w2"], ids["head_a1"], ids["p_a1_w1"]),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            """
            INSERT INTO roster_approval
                (id, tenant_id, ward_id, period_id, roster_version, rule_set_version,
                 config_version, requests_version, status, submitted_by,
                 depends_on_period_id, depends_on_version, depends_on_published_version)
            VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'rejected', %s, NULL, NULL, 1)
            """,
            (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w2"], ids["head_a1"]),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO roster_approval
                (id, tenant_id, ward_id, period_id, roster_version, rule_set_version,
                 config_version, requests_version, status, submitted_by,
                 depends_on_period_id, depends_on_version)
            VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'rejected', %s, %s, 1)
            """,
            (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w2"], ids["head_a1"], ids["p_a2_w1"]),
        )


def test_0018_claim_joint_solve_job_deduplicates_ward_ids_and_external_nights_filters_support(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    ids = _seed_fortnight_org(owner)
    j_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO joint_solve_job
            (id, tenant_id, department_id, start_date, end_date, split_mode,
             fingerprint, problem, requested_by)
        VALUES (%s, %s, %s, '2026-12-07', '2026-12-20', 'fortnight_split', 'fp', '{}', %s)
        """,
        (j_id, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
    )
    for wid, pid, w_idx in (
        (ids["w_a1"], ids["p_a1_w1"], 1),
        (ids["w_a1"], ids["p_a1_w2"], 2),
        (ids["w_a2"], ids["p_a2_w1"], 1),
        (ids["w_a2"], ids["p_a2_w2"], 2),
    ):
        owner.execute(
            """
            INSERT INTO joint_solve_job_ward
                (id, tenant_id, department_id, joint_job_id, ward_id, period_id, week_index,
                 base_roster_version, rule_set_version, config_version, requests_version)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 1, 1, 0)
            """,
            (uuid.uuid4(), ids["t1"], ids["dept_a"], j_id, wid, pid, w_idx),
        )

    # Seed published week1 in w_a1 (home float-out to w_a2, ext=false) and w_a2 (mirror, ext=true)
    home_assign = [
        {
            "assignment_id": "a-home-1",
            "staff": "S001",
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "N",
            "segments": [{"start": "22:00", "end": "08:00", "cross_day": True}],
            "service_scope": {"level": "ward", "id": str(ids["w_a2"])},
            "is_external_support": False,
        }
    ]
    support_assign = [
        {
            "assignment_id": "a-support-1",
            "staff": "S001",
            "date": "2026-12-07",
            "slot": "primary",
            "shift_code": "N",
            "segments": [{"start": "22:00", "end": "08:00", "cross_day": True}],
            "service_scope": {"level": "ward", "id": str(ids["w_a2"])},
            "is_external_support": True,
            "home_ward_id": str(ids["w_a1"]),
        }
    ]
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version, hard_violations, publishable)
        VALUES (%s, %s, %s, %s, 1, 'joint_solve', '{"S001":["N"]}'::jsonb, %s, 1, 1, 0, 0, true)
        """,
        (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w1"], Jsonb(home_assign)),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (ids["p_a1_w1"],),
    )
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells, assignments,
             rule_set_version, config_version, requests_version, hard_violations, publishable)
        VALUES (%s, %s, %s, %s, 1, 'joint_solve', '{}'::jsonb, %s, 1, 1, 0, 0, true)
        """,
        (uuid.uuid4(), ids["t1"], ids["w_a2"], ids["p_a2_w1"], Jsonb(support_assign)),
    )
    owner.execute(
        "UPDATE schedule_period SET roster_version = 1, published_version = 1 WHERE id = %s",
        (ids["p_a2_w1"],),
    )

    db = Database(app_dsn)
    db.open()
    try:
        # 1. claim_joint_solve_job returns DISTINCT ward_ids (length 2, not 4)
        with db.tx() as conn:
            claimed = conn.execute("SELECT * FROM claim_joint_solve_job('w-s33', 60)").fetchone()
        assert claimed is not None
        assert claimed["job_id"] == j_id
        assert claimed["ward_ids"] == sorted([ids["w_a1"], ids["w_a2"]])

        # 2. published_external_night_assignments filters out is_external_support=true
        with db.tx(
            ids["t1"],
            read_ward_ids=(ids["w_a1"], ids["w_a2"]),
            actor_role="head_nurse",
            actor_user_id=ids["head_a1"],
        ) as conn:
            nights = conn.execute(
                "SELECT * FROM published_external_night_assignments(%s, %s, %s)",
                (ids["w_a1"], dt.date(2026, 12, 1), dt.date(2026, 12, 31)),
            ).fetchall()
        assert [r["assignment_id"] for r in nights] == ["a-home-1"]

        # 3. Dual-layer RLS: nurse sees 0 rows in joint_solve_job and external night fn
        with db.tx(
            ids["t1"],
            read_ward_ids=(ids["w_a1"],),
            read_department_ids=(ids["dept_a"],),
            actor_role="nurse",
            actor_user_id=ids["nurse_a1"],
        ) as conn:
            assert conn.execute("SELECT id FROM joint_solve_job").fetchall() == []
            assert (
                conn.execute(
                    "SELECT * FROM published_external_night_assignments(%s, %s, %s)",
                    (ids["w_a1"], dt.date(2026, 12, 1), dt.date(2026, 12, 31)),
                ).fetchall()
                == []
            )
    finally:
        db.close()


def test_0018_stateful_downgrade_guard_and_clean_downgrade(cluster: LocalCluster) -> None:
    db_name = f"t_s33_down_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    url = cluster.url(OWNER_ROLE, db_name)
    dsn = cluster.dsn(OWNER_ROLE, db_name)
    migrate.upgrade(url, "0018")

    with psycopg.connect(dsn, autocommit=True) as conn:
        ids = _seed_fortnight_org(conn)
        j_id = uuid.uuid4()
        conn.execute(
            """
            INSERT INTO joint_solve_job
                (id, tenant_id, department_id, start_date, end_date, split_mode,
                 fingerprint, problem, requested_by)
            VALUES (%s, %s, %s, '2026-12-07', '2026-12-20', 'fortnight_split', 'fp', '{}', %s)
            """,
            (j_id, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
        )

    # Refused while fortnight_split data exists
    with pytest.raises((psycopg.Error, ProgrammingError)):
        command.downgrade(migrate.config(url), "0017")

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM joint_solve_job")
        # Also test refusal on depends_on_period_id
        conn.execute(
            """
            INSERT INTO roster_version
                (id, tenant_id, ward_id, period_id, version, source, cells,
                 rule_set_version, config_version, requests_version, hard_violations, publishable,
                 depends_on_period_id, depends_on_version)
            VALUES (%s, %s, %s, %s, 1, 'manual', '{}', 1, 1, 0, 0, true, %s, 1)
            """,
            (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1_w2"], ids["p_a1_w1"]),
        )

    with pytest.raises((psycopg.Error, ProgrammingError)):
        command.downgrade(migrate.config(url), "0017")

    # Clean data and downgrade cleanly to 0017
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM roster_version")

    command.downgrade(migrate.config(url), "0017")
    with psycopg.connect(dsn, autocommit=True) as conn:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        assert ver == ("0017",)
        cols = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'joint_solve_job' AND column_name = 'split_mode'"
        ).fetchall()
        assert cols == []
        uniq = conn.execute(
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = 'joint_solve_job_ward'::regclass "
            "AND conname = 'joint_solve_job_ward_joint_job_id_ward_id_key'"
        ).fetchone()
        assert uniq is not None
