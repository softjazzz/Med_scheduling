"""S31 T1: migration 0016, composite FKs, dual-layer fail-closed RLS, and stateful downgrade."""

from __future__ import annotations

import uuid

import psycopg
import pytest
from alembic import command
from sqlalchemy.exc import ProgrammingError

from nsched_api import admin, migrate
from nsched_api.db import Database
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster


def _seed_two_tenants(owner: psycopg.Connection) -> dict[str, uuid.UUID]:
    t1 = admin.create_tenant(owner, "医院A")
    t2 = admin.create_tenant(owner, "医院B")
    dept_a = admin.create_department(owner, t1, "D1", "内科大科")
    dept_b = admin.create_department(owner, t1, "D2", "外科大科")
    w1 = admin.create_ward(owner, t1, "W1", "心内科", department_id=dept_a)
    w2 = admin.create_ward(owner, t1, "W2", "神经外科", department_id=dept_b)
    w_other = admin.create_ward(owner, t2, "W1", "心内科")

    head1 = admin.create_user(owner, t1, "护士长1", "head_nurse", [w1])
    nurse1 = admin.create_user(owner, t1, "护士1", "nurse", [w1])
    dept_head = admin.create_user(owner, t1, "科护士长A", "dept_head_nurse")
    admin.grant_org_scope(owner, t1, dept_head, "department", dept_a, "write")
    nursing_dept = admin.create_user(owner, t1, "护理部主任", "nursing_dept")
    other_head = admin.create_user(owner, t2, "他院护士长", "head_nurse", [w_other])

    p1 = uuid.uuid4()
    p2 = uuid.uuid4()
    p_other = uuid.uuid4()
    for pid, tid, wid in ((p1, t1, w1), (p2, t1, w2), (p_other, t2, w_other)):
        owner.execute(
            "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, "
            "roster_version, approval_required) VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', "
            "1, true)",
            (pid, tid, wid),
        )
        owner.execute(
            "INSERT INTO roster_version (id, tenant_id, ward_id, period_id, version, source, "
            "cells, rule_set_version, config_version, requests_version, hard_violations, "
            "publishable) VALUES (%s, %s, %s, %s, 1, 'manual', '{}', 1, 1, 0, 0, true)",
            (uuid.uuid4(), tid, wid, pid),
        )

    return {
        "t1": t1,
        "t2": t2,
        "w1": w1,
        "w2": w2,
        "w_other": w_other,
        "head1": head1,
        "nurse1": nurse1,
        "dept_head": dept_head,
        "nursing_dept": nursing_dept,
        "other_head": other_head,
        "p1": p1,
        "p2": p2,
        "p_other": p_other,
    }


def test_0016_schema_composite_fks_and_one_active_index(owner: psycopg.Connection) -> None:
    ids = _seed_two_tenants(owner)
    a1 = uuid.uuid4()

    # Valid insert succeeds
    owner.execute(
        """
        INSERT INTO roster_approval (
            id, tenant_id, ward_id, period_id, roster_version,
            rule_set_version, config_version, requests_version,
            status, submitted_by
        ) VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s)
        """,
        (a1, ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
    )

    # Partial unique index prevents second active approval for same period
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            """
            INSERT INTO roster_approval (
                id, tenant_id, ward_id, period_id, roster_version,
                rule_set_version, config_version, requests_version,
                status, submitted_by
            ) VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'approved', %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
        )

    # Cross-ward period FK rejected (use p2 with w1 so unique active index does not fire first)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO roster_approval (
                id, tenant_id, ward_id, period_id, roster_version,
                rule_set_version, config_version, requests_version,
                status, submitted_by
            ) VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["w1"], ids["p2"], ids["head1"]),
        )

    # Cross-tenant user FK rejected
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO roster_approval (
                id, tenant_id, ward_id, period_id, roster_version,
                rule_set_version, config_version, requests_version,
                status, submitted_by
            ) VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["w2"], ids["p2"], ids["other_head"]),
        )

    # Cross-tenant approval_id on roster_publication rejected
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO roster_publication (
                id, tenant_id, ward_id, period_id, version, kind,
                changes, notify, published_by, approval_id
            ) VALUES (%s, %s, %s, %s, 1, 'publish', '[]', '{}', %s, %s)
            """,
            (uuid.uuid4(), ids["t2"], ids["w_other"], ids["p_other"], ids["other_head"], a1),
        )


def test_0016_dual_layer_rls_and_worker_invalidation(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    ids = _seed_two_tenants(owner)
    a1 = uuid.uuid4()
    a2 = uuid.uuid4()
    a_other = uuid.uuid4()
    for aid, tid, wid, pid, sub in (
        (a1, ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
        (a2, ids["t1"], ids["w2"], ids["p2"], ids["nursing_dept"]),
        (a_other, ids["t2"], ids["w_other"], ids["p_other"], ids["other_head"]),
    ):
        owner.execute(
            """
            INSERT INTO roster_approval (
                id, tenant_id, ward_id, period_id, roster_version,
                rule_set_version, config_version, requests_version,
                status, submitted_by
            ) VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s)
            """,
            (aid, tid, wid, pid, sub),
        )

    db = Database(app_dsn)
    db.open()
    try:
        # 1) Empty context (fail-closed) sees nothing
        with db.tx() as conn:
            assert conn.execute("SELECT id FROM roster_approval").fetchall() == []

        # 2) Nurse sees nothing even in own ward
        with db.tx(
            ids["t1"],
            read_ward_ids=(ids["w1"],),
            actor_role="nurse",
            actor_user_id=ids["nurse1"],
        ) as conn:
            assert conn.execute("SELECT id FROM roster_approval").fetchall() == []

        # 3) dept_head_nurse for dept A only sees w1, not w2 or other tenant
        with db.tx(
            ids["t1"],
            read_ward_ids=(ids["w1"],),
            write_ward_ids=(ids["w1"],),
            actor_role="dept_head_nurse",
            actor_user_id=ids["dept_head"],
        ) as conn:
            rows = conn.execute("SELECT id FROM roster_approval").fetchall()
            assert [r["id"] for r in rows] == [a1]

        # 4) nursing_dept sees both wards in t1, never t2
        with db.tx(
            ids["t1"],
            read_ward_ids=(ids["w1"], ids["w2"]),
            write_ward_ids=(ids["w1"], ids["w2"]),
            actor_role="nursing_dept",
            actor_user_id=ids["nursing_dept"],
        ) as conn:
            rows = conn.execute("SELECT id FROM roster_approval ORDER BY id").fetchall()
            assert {r["id"] for r in rows} == {a1, a2}

        # 5) DELETE is not granted to nsched_app
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx(
                ids["t1"],
                read_ward_ids=(ids["w1"],),
                write_ward_ids=(ids["w1"],),
                actor_role="nursing_dept",
                actor_user_id=ids["nursing_dept"],
            ) as conn,
        ):
            conn.execute("DELETE FROM roster_approval WHERE id = %s", (a1,))

        # 6) Worker cannot INSERT or approve, only invalidate active approvals in its ward
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_worker(ids["t1"], ids["w1"]) as conn,
        ):
            conn.execute(
                """
                INSERT INTO roster_approval (
                    id, tenant_id, ward_id, period_id, roster_version,
                    rule_set_version, config_version, requests_version,
                    status, submitted_by
                ) VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s)
                """,
                (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
            )

        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_worker(ids["t1"], ids["w1"]) as conn,
        ):
            conn.execute(
                "UPDATE roster_approval SET status = 'approved' WHERE id = %s",
                (a1,),
            )

        with db.tx_for_worker(ids["t1"], ids["w1"]) as conn:
            # Worker scoped to w1 cannot see or update w2
            assert conn.execute("SELECT id FROM roster_approval").fetchall() == [{"id": a1}]
            updated = conn.execute(
                "UPDATE roster_approval SET status = 'invalidated', "
                "invalidated_reason = 'roster_version_changed', invalidated_at = now() "
                "WHERE period_id = %s AND status IN ('pending_approval', 'approved') "
                "RETURNING id",
                (ids["p1"],),
            ).fetchall()
            assert [r["id"] for r in updated] == [a1]
    finally:
        db.close()


def test_0016_downgrade_refuses_when_data_exists_and_succeeds_when_empty(
    cluster: LocalCluster,
) -> None:
    db_name = f"s31_down_{uuid.uuid4().hex[:8]}"
    cluster.create_database(db_name)
    url = cluster.url(OWNER_ROLE, db_name)
    dsn = cluster.dsn(OWNER_ROLE, db_name)

    migrate.upgrade(url, "0016")

    # Empty database downgrades cleanly 0016 -> 0015 and upgrades back to 0016
    command.downgrade(migrate.config(url), "0015")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0015",)
        assert conn.execute("SELECT to_regclass('public.roster_approval')").fetchone() == (None,)

    migrate.upgrade(url, "0016")

    # Seed approval data -> downgrade 0016 -> 0015 must fail and keep data intact
    with psycopg.connect(dsn, autocommit=True) as conn:
        ids = _seed_two_tenants(conn)
        aid = uuid.uuid4()
        conn.execute(
            """
            INSERT INTO roster_approval (
                id, tenant_id, ward_id, period_id, roster_version,
                rule_set_version, config_version, requests_version,
                status, submitted_by
            ) VALUES (%s, %s, %s, %s, 1, 1, 1, 0, 'pending_approval', %s)
            """,
            (aid, ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
        )

    with pytest.raises(ProgrammingError, match="Cannot downgrade 0016->0015"):
        command.downgrade(migrate.config(url), "0015")

    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0016",)
        assert conn.execute("SELECT count(*) FROM roster_approval").fetchone() == (1,)
