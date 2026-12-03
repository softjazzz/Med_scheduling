"""S32 T2: migration 0017, composite FKs, fail-closed RLS, locks, and stateful downgrade."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from alembic import command
from sqlalchemy.exc import ProgrammingError

from nsched_api import admin, migrate
from nsched_api.db import Database
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster


def _seed_org(owner: psycopg.Connection) -> dict[str, uuid.UUID]:
    t1 = admin.create_tenant(owner, "医院A")
    t2 = admin.create_tenant(owner, "医院B")
    dept_a = admin.create_department(owner, t1, "D1", "内科大科")
    dept_b = admin.create_department(owner, t1, "D2", "外科大科")
    dept_t2 = admin.create_department(owner, t2, "D1", "他院内科")

    w_a1 = admin.create_ward(owner, t1, "WA1", "心内一区", department_id=dept_a)
    w_a2 = admin.create_ward(owner, t1, "WA2", "心内二区", department_id=dept_a)
    w_b1 = admin.create_ward(owner, t1, "WB1", "神经外科", department_id=dept_b)
    w_t2 = admin.create_ward(owner, t2, "WT2", "他院心内", department_id=dept_t2)

    head_a1 = admin.create_user(owner, t1, "护士长A1", "head_nurse", [w_a1])
    nurse_a1 = admin.create_user(owner, t1, "护士A1", "nurse", [w_a1])
    dept_head_w = admin.create_user(owner, t1, "科护士长A写", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_w, "department", dept_a, "write")
    dept_head_r = admin.create_user(owner, t1, "科护士长A只读", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head_r, "department", dept_a, "read")
    nursing_dept = admin.create_user(owner, t1, "护理部主任", "nursing_dept")
    admin.grant_org_scope(owner, t1, nursing_dept, "tenant", t1, "write")
    other_head = admin.create_user(owner, t2, "他院科护士长", "dept_head_nurse")
    admin.grant_org_scope(owner, t2, other_head, "department", dept_t2, "write")

    s_a1 = uuid.uuid4()
    owner.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, 'S001', 'E001', '张一')",
        (s_a1, t1, w_a1),
    )

    p_a1, p_a2, p_b1, p_t2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for pid, tid, wid in ((p_a1, t1, w_a1), (p_a2, t1, w_a2), (p_b1, t1, w_b1), (p_t2, t2, w_t2)):
        owner.execute(
            "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date) "
            "VALUES (%s, %s, %s, '2026-12-07', '2026-12-13')",
            (pid, tid, wid),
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
        "nursing_dept": nursing_dept,
        "other_head": other_head,
        "s_a1": s_a1,
        "p_a1": p_a1,
        "p_a2": p_a2,
        "p_b1": p_b1,
        "p_t2": p_t2,
    }


def test_0017_schema_same_dept_fks_and_period_lock(owner: psycopg.Connection) -> None:
    ids = _seed_org(owner)

    # Valid support ward grant within same department
    grant_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO staff_support_ward
            (id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            grant_id,
            ids["t1"],
            ids["dept_a"],
            ids["s_a1"],
            ids["w_a1"],
            ids["w_a2"],
            ids["dept_head_w"],
        ),
    )

    # Duplicate active grant rejected
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            """
            INSERT INTO staff_support_ward
                (id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid.uuid4(),
                ids["t1"],
                ids["dept_a"],
                ids["s_a1"],
                ids["w_a1"],
                ids["w_a2"],
                ids["dept_head_w"],
            ),
        )

    # Cross-tenant support ward rejected by composite (tenant_id, support_ward_id) FK
    # (0033 allows nursing_dept-approved cross-department grants within the same tenant)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO staff_support_ward
                (id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid.uuid4(),
                ids["t1"],
                ids["dept_a"],
                ids["s_a1"],
                ids["w_a1"],
                ids["w_t2"],
                ids["dept_head_w"],
            ),
        )

    # Self-support rejected by CHECK
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            """
            INSERT INTO staff_support_ward
                (id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid.uuid4(),
                ids["t1"],
                ids["dept_a"],
                ids["s_a1"],
                ids["w_a1"],
                ids["w_a1"],
                ids["dept_head_w"],
            ),
        )

    # Joint job + cross-department ward rejected
    j_id = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO joint_solve_job
            (id, tenant_id, department_id, start_date, end_date, fingerprint, problem, requested_by)
        VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'fp1', '{}', %s)
        """,
        (j_id, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
    )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO joint_solve_job_ward
                (id, tenant_id, department_id, joint_job_id, ward_id, period_id,
                 base_roster_version, rule_set_version, config_version, requests_version)
            VALUES (%s, %s, %s, %s, %s, %s, 0, 1, 1, 0)
            """,
            (uuid.uuid4(), ids["t1"], ids["dept_a"], j_id, ids["w_b1"], ids["p_b1"]),
        )

    # solve_period_lock enforces PK uniqueness across single and joint
    owner.execute(
        """
        INSERT INTO solve_period_lock (period_id, tenant_id, ward_id, owner_kind, owner_job_id)
        VALUES (%s, %s, %s, 'joint', %s)
        """,
        (ids["p_a1"], ids["t1"], ids["w_a1"], j_id),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            """
            INSERT INTO solve_period_lock (period_id, tenant_id, ward_id, owner_kind, owner_job_id)
            VALUES (%s, %s, %s, 'single', %s)
            """,
            (ids["p_a1"], ids["t1"], ids["w_a1"], uuid.uuid4()),
        )

    # roster_version accepts source='joint_solve' and joint_job_id
    owner.execute(
        """
        INSERT INTO roster_version
            (id, tenant_id, ward_id, period_id, version, source, cells,
             rule_set_version, config_version, requests_version, hard_violations, publishable,
             joint_job_id)
        VALUES (%s, %s, %s, %s, 1, 'joint_solve', '{}', 1, 1, 0, 0, true, %s)
        """,
        (uuid.uuid4(), ids["t1"], ids["w_a1"], ids["p_a1"], j_id),
    )


def test_0017_dual_layer_rls_and_readonly_dept_head_blocked(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    db = Database(app_dsn)
    db.open()
    try:
        _run_rls_assertions(owner, db)
    finally:
        db.close()


def _run_rls_assertions(owner: psycopg.Connection, db: Database) -> None:
    ids = _seed_org(owner)
    j_id = uuid.uuid4()

    # Read-only dept_head_nurse cannot insert joint_solve_job even with read_department_ids
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        db.tx(
            ids["t1"],
            read_ward_ids=(ids["w_a1"], ids["w_a2"]),
            read_department_ids=(ids["dept_a"],),
            write_department_ids=(),
            actor_role="dept_head_nurse",
            actor_user_id=ids["dept_head_r"],
        ) as conn,
    ):
        conn.execute(
            """
                INSERT INTO joint_solve_job
                    (id, tenant_id, department_id, start_date, end_date, fingerprint, problem,
                     requested_by)
                VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'fp-ro', '{}', %s)
                """,
            (j_id, ids["t1"], ids["dept_a"], ids["dept_head_r"]),
        )

    # head_nurse cannot insert joint_solve_job
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        db.tx(
            ids["t1"],
            read_ward_ids=(ids["w_a1"],),
            write_ward_ids=(ids["w_a1"],),
            read_department_ids=(ids["dept_a"],),
            write_department_ids=(ids["dept_a"],),
            actor_role="head_nurse",
            actor_user_id=ids["head_a1"],
        ) as conn,
    ):
        conn.execute(
            """
                INSERT INTO joint_solve_job
                    (id, tenant_id, department_id, start_date, end_date, fingerprint, problem,
                     requested_by)
                VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'fp-hn', '{}', %s)
                """,
            (j_id, ids["t1"], ids["dept_a"], ids["head_a1"]),
        )

    # Writable dept_head_nurse can insert joint_solve_job, joint_solve_job_ward, staff_support_ward
    with db.tx(
        ids["t1"],
        read_ward_ids=(ids["w_a1"], ids["w_a2"]),
        write_ward_ids=(ids["w_a1"], ids["w_a2"]),
        read_department_ids=(ids["dept_a"],),
        write_department_ids=(ids["dept_a"],),
        actor_role="dept_head_nurse",
        actor_user_id=ids["dept_head_w"],
    ) as conn:
        conn.execute(
            """
            INSERT INTO joint_solve_job
                (id, tenant_id, department_id, start_date, end_date, fingerprint, problem,
                 requested_by)
            VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'fp-ok', '{}', %s)
            """,
            (j_id, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
        )
        conn.execute(
            """
            INSERT INTO joint_solve_job_ward
                (id, tenant_id, department_id, joint_job_id, ward_id, period_id,
                 base_roster_version, rule_set_version, config_version, requests_version)
            VALUES (%s, %s, %s, %s, %s, %s, 0, 1, 1, 0)
            """,
            (uuid.uuid4(), ids["t1"], ids["dept_a"], j_id, ids["w_a1"], ids["p_a1"]),
        )
        conn.execute(
            """
            INSERT INTO staff_support_ward
                (id, tenant_id, department_id, staff_id, home_ward_id, support_ward_id, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid.uuid4(),
                ids["t1"],
                ids["dept_a"],
                ids["s_a1"],
                ids["w_a1"],
                ids["w_a2"],
                ids["dept_head_w"],
            ),
        )

    # Nurse sees zero joint_solve_job rows (fail-closed)
    with db.tx(
        ids["t1"],
        read_ward_ids=(ids["w_a1"],),
        read_department_ids=(ids["dept_a"],),
        actor_role="nurse",
        actor_user_id=ids["nurse_a1"],
    ) as conn:
        assert conn.execute("SELECT id FROM joint_solve_job").fetchall() == []
        assert conn.execute("SELECT id FROM staff_support_ward").fetchall() == []

    # Worker multi-ward tx can read & update joint_solve_job
    with db.tx_for_worker_multi(
        ids["t1"], (ids["w_a1"], ids["w_a2"]), department_ids=(ids["dept_a"],)
    ) as conn:
        rows = conn.execute("SELECT id FROM joint_solve_job WHERE id = %s", (j_id,)).fetchall()
        assert len(rows) == 1
        conn.execute("UPDATE joint_solve_job SET error = 'test' WHERE id = %s", (j_id,))


def test_0017_claim_functions_reap_expired_and_release_locks(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    db = Database(app_dsn)
    db.open()
    try:
        _run_claim_assertions(owner, db)
    finally:
        db.close()


def _run_claim_assertions(owner: psycopg.Connection, db: Database) -> None:
    ids = _seed_org(owner)

    # Seed expired running joint job with cancel_requested = true
    j_cancel = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO joint_solve_job
            (id, tenant_id, department_id, start_date, end_date, status, fingerprint, problem,
             attempts, max_attempts, lease_until, worker_id, cancel_requested, requested_by)
        VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'running', 'fp', '{}',
                1, 2, now() - interval '10 seconds', 'dead-w', true, %s)
        """,
        (j_cancel, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
    )
    owner.execute(
        """
        INSERT INTO solve_period_lock (period_id, tenant_id, ward_id, owner_kind, owner_job_id)
        VALUES (%s, %s, %s, 'joint', %s)
        """,
        (ids["p_a1"], ids["t1"], ids["w_a1"], j_cancel),
    )

    # Seed queued joint job on p_a2
    j_queued = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO joint_solve_job
            (id, tenant_id, department_id, start_date, end_date, status, fingerprint, problem,
             requested_by)
        VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'queued', 'fp2', '{}', %s)
        """,
        (j_queued, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
    )
    owner.execute(
        """
        INSERT INTO joint_solve_job_ward
            (id, tenant_id, department_id, joint_job_id, ward_id, period_id,
             base_roster_version, rule_set_version, config_version, requests_version)
        VALUES (%s, %s, %s, %s, %s, %s, 0, 1, 1, 0)
        """,
        (uuid.uuid4(), ids["t1"], ids["dept_a"], j_queued, ids["w_a2"], ids["p_a2"]),
    )

    with db.tx() as conn:
        claimed = conn.execute("SELECT * FROM claim_joint_solve_job('w1', 60)").fetchone()
    assert claimed is not None
    assert claimed["job_id"] == j_queued
    assert claimed["department_id"] == ids["dept_a"]
    assert claimed["ward_ids"] == [ids["w_a2"]]

    row = owner.execute("SELECT status FROM joint_solve_job WHERE id = %s", (j_cancel,)).fetchone()
    assert row is not None and row[0] == "cancelled"
    lock_left = owner.execute(
        "SELECT 1 FROM solve_period_lock WHERE period_id = %s", (ids["p_a1"],)
    ).fetchone()
    assert lock_left is None


def test_0017_stateful_downgrade_guard_and_clean_downgrade(cluster: LocalCluster) -> None:
    db_name = f"t_s32_down_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    url = cluster.url(OWNER_ROLE, db_name)
    dsn = cluster.dsn(OWNER_ROLE, db_name)
    migrate.upgrade(url, "0017")

    with psycopg.connect(dsn, autocommit=True) as conn:
        ids = _seed_org(conn)
        j_id = uuid.uuid4()
        conn.execute(
            """
            INSERT INTO joint_solve_job
                (id, tenant_id, department_id, start_date, end_date, fingerprint, problem,
                 requested_by)
            VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 'fp', '{}', %s)
            """,
            (j_id, ids["t1"], ids["dept_a"], ids["dept_head_w"]),
        )

    # Downgrade refused while joint_solve_job has data
    with pytest.raises((psycopg.Error, ProgrammingError)):
        command.downgrade(migrate.config(url), "0016")

    # Clean data and downgrade succeeds, restoring 0013 3-col claim_solve_job
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM joint_solve_job")

    command.downgrade(migrate.config(url), "0016")
    with psycopg.connect(dsn, autocommit=True) as conn:
        ver = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        assert ver == ("0016",)
        fn = conn.execute(
            "SELECT proname FROM pg_proc WHERE proname IN "
            "('claim_joint_solve_job', 'app_write_department_ids')"
        ).fetchall()
        assert fn == []
        claim_cols = conn.execute(
            "SELECT pg_get_function_result(oid) FROM pg_proc WHERE proname = 'claim_solve_job'"
        ).fetchone()
        assert claim_cols is not None
        assert "job_id uuid, tenant_id uuid, ward_id uuid" in claim_cols[0]
