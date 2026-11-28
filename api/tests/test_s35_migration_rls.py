"""S35 T1: migration 0019, composite FKs, dual-layer fail-closed RLS, functions, and downgrade."""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path

import psycopg
import pytest
from alembic import command
from psycopg.types.json import Jsonb
from sqlalchemy.exc import ProgrammingError

from nsched_api import admin, migrate, upgrade_preflight
from nsched_api.auth import load_principal
from nsched_api.db import Database
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster


def _seed_s35_org(owner: psycopg.Connection) -> dict[str, uuid.UUID]:
    t1 = admin.create_tenant(owner, "S35测试医院A")
    t2 = admin.create_tenant(owner, "S35测试医院B")
    dept_a = admin.create_department(owner, t1, "D-S35", "内科大科")
    w1 = admin.create_ward(owner, t1, "W-S35-1", "心内科一区", department_id=dept_a)
    w2 = admin.create_ward(owner, t1, "W-S35-2", "心内科二区", department_id=dept_a)
    w_t2 = admin.create_ward(owner, t2, "W-S35-T2", "他院心内")

    head1 = admin.create_user(owner, t1, "护士长1", "head_nurse", [w1])
    spec1 = admin.create_user(owner, t1, "排班专员1", "scheduler_specialist")
    admin.grant_org_scope(owner, t1, spec1, "ward", w1, "write")
    nurse1 = admin.create_user(owner, t1, "护士1", "nurse", [w1])
    nurse2 = admin.create_user(owner, t1, "护士2", "nurse", [w1])
    nurse_unbound = admin.create_user(
        owner, t1, "未绑定护士", "nurse", [w1], trusted_employee_no="E1003"
    )
    head_t2 = admin.create_user(owner, t2, "他院护士长", "head_nurse", [w_t2])

    s1, s2, s3, s_w2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for sid, wid, code, emp, name in (
        (s1, w1, "S01", "E1001", "张一"),
        (s2, w1, "S02", "E1002", "李二"),
        (s3, w1, "S03", "E1003", "王三"),
        (s_w2, w2, "S01", "E2001", "赵四"),
    ):
        owner.execute(
            "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, t1, wid, code, emp, name),
        )
    owner.execute("UPDATE app_user SET staff_id = %s WHERE id = %s", (s1, nurse1))
    owner.execute("UPDATE app_user SET staff_id = %s WHERE id = %s", (s2, nurse2))

    p1, p2, p_t2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for pid, tid, wid in ((p1, t1, w1), (p2, t1, w2), (p_t2, t2, w_t2)):
        owner.execute(
            "INSERT INTO schedule_period (id, tenant_id, ward_id, start_date, end_date, "
            "roster_version) VALUES (%s, %s, %s, '2026-12-07', '2026-12-13', 1)",
            (pid, tid, wid),
        )

    return {
        "t1": t1,
        "t2": t2,
        "w1": w1,
        "w2": w2,
        "w_t2": w_t2,
        "head1": head1,
        "spec1": spec1,
        "nurse1": nurse1,
        "nurse2": nurse2,
        "nurse_unbound": nurse_unbound,
        "head_t2": head_t2,
        "s1": s1,
        "s2": s2,
        "s3": s3,
        "s_w2": s_w2,
        "p1": p1,
        "p2": p2,
        "p_t2": p_t2,
    }


def test_0019_schema_constraints_indexes_and_composite_fks(owner: psycopg.Connection) -> None:
    ids = _seed_s35_org(owner)

    # 1. schedule_period.preference_deadline_at exists and accepts timestamptz
    deadline = dt.datetime(2026, 12, 3, 16, 0, tzinfo=dt.UTC)
    owner.execute(
        "UPDATE schedule_period SET preference_deadline_at = %s WHERE id = %s",
        (deadline, ids["p1"]),
    )
    row = owner.execute(
        "SELECT preference_deadline_at FROM schedule_period WHERE id = %s", (ids["p1"],)
    ).fetchone()
    assert row is not None and row[0] == deadline

    # 2. schedule_change_request: valid 5 types + composite FK + check constraints
    for rtype in (
        "roster_change",
        "overtime_comp",
        "shift_swap",
        "oncall_swap",
        "standalone_oncall",
    ):
        owner.execute(
            """
            INSERT INTO schedule_change_request
                (id, tenant_id, ward_id, period_id, request_type, requester_staff_id,
                 target_staff_id, target_date, base_roster_version, payload, submitted_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, '2026-12-08', 1, %s, %s)
            """,
            (
                uuid.uuid4(),
                ids["t1"],
                ids["w1"],
                ids["p1"],
                rtype,
                ids["s1"],
                ids["s2"] if "swap" in rtype else None,
                Jsonb({"demo": True}),
                ids["nurse1"],
            ),
        )

    # Cross-ward requester_staff_id must fail composite FK
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO schedule_change_request
                (id, tenant_id, ward_id, period_id, request_type, requester_staff_id,
                 target_date, base_roster_version, submitted_by)
            VALUES (%s, %s, %s, %s, 'roster_change', %s, '2026-12-08', 1, %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["s_w2"], ids["head1"]),
        )

    # Invalid request_type must fail check constraint
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            """
            INSERT INTO schedule_change_request
                (id, tenant_id, ward_id, period_id, request_type, requester_staff_id,
                 target_date, base_roster_version, submitted_by)
            VALUES (%s, %s, %s, %s, 'invalid_kind', %s, '2026-12-08', 1, %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["s1"], ids["head1"]),
        )

    # 3. ward_leave_coverage_rule: embargo + min_on_duty check constraint
    owner.execute(
        """
        INSERT INTO ward_leave_coverage_rule
            (id, tenant_id, ward_id, rule_kind, name, start_date, end_date, created_by)
        VALUES (%s, %s, %s, 'embargo', '春节禁休', '2026-12-07', '2026-12-09', %s)
        """,
        (uuid.uuid4(), ids["t1"], ids["w1"], ids["head1"]),
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            """
            INSERT INTO ward_leave_coverage_rule
                (id, tenant_id, ward_id, rule_kind, name, start_date, end_date, created_by)
            VALUES (%s, %s, %s, 'min_on_duty', '空阈值非法', '2026-12-07', '2026-12-09', %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["w1"], ids["head1"]),
        )

    # 4. open_shift: partial unique index open_shift_active_slot_uniq
    os1 = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO open_shift
            (id, tenant_id, ward_id, period_id, work_date, shift_code, slot,
             base_roster_version, created_by)
        VALUES (%s, %s, %s, %s, '2026-12-08', 'N', 'primary', 1, %s)
        """,
        (os1, ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        owner.execute(
            """
            INSERT INTO open_shift
                (id, tenant_id, ward_id, period_id, work_date, shift_code, slot,
                 base_roster_version, created_by)
            VALUES (%s, %s, %s, %s, '2026-12-08', 'N', 'primary', 1, %s)
            """,
            (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
        )
    # Closing the first open_shift allows creating a new one for the same slot
    owner.execute(
        "UPDATE open_shift SET status = 'closed', closed_by = %s, closed_at = now() WHERE id = %s",
        (ids["head1"], os1),
    )
    owner.execute(
        """
        INSERT INTO open_shift
            (id, tenant_id, ward_id, period_id, work_date, shift_code, slot,
             base_roster_version, created_by)
        VALUES (%s, %s, %s, %s, '2026-12-08', 'N', 'primary', 1, %s)
        """,
        (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
    )

    # 5. bcc_notification: composite FK rejects cross-ward staff
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            """
            INSERT INTO bcc_notification
                (id, tenant_id, ward_id, recipient_user_id, recipient_staff_id,
                 event_type, ref_type, ref_id, title, body, created_by)
            VALUES (%s, %s, %s, %s, %s, 'manual_bcc', 'ward', %s, '标题', '正文', %s)
            """,
            (
                uuid.uuid4(),
                ids["t1"],
                ids["w1"],
                ids["nurse1"],
                ids["s_w2"],
                str(ids["w1"]),
                ids["head1"],
            ),
        )


def test_0019_rls_isolation_nurse_policies_and_definer_functions(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    ids = _seed_s35_org(owner)
    db = Database(app_dsn)
    db.open()
    try:
        # Seed rows as owner
        cr1 = uuid.uuid4()
        cr2 = uuid.uuid4()
        owner.execute(
            """
            INSERT INTO schedule_change_request
                (id, tenant_id, ward_id, period_id, request_type, requester_staff_id,
                 target_date, base_roster_version, submitted_by)
            VALUES (%s, %s, %s, %s, 'roster_change', %s, '2026-12-08', 1, %s),
                   (%s, %s, %s, %s, 'roster_change', %s, '2026-12-09', 1, %s)
            """,
            (
                cr1,
                ids["t1"],
                ids["w1"],
                ids["p1"],
                ids["s1"],
                ids["nurse1"],
                cr2,
                ids["t1"],
                ids["w1"],
                ids["p1"],
                ids["s2"],
                ids["nurse2"],
            ),
        )
        os_id = uuid.uuid4()
        owner.execute(
            """
            INSERT INTO open_shift
                (id, tenant_id, ward_id, period_id, work_date, shift_code, slot,
                 base_roster_version, created_by)
            VALUES (%s, %s, %s, %s, '2026-12-08', 'N', 'primary', 1, %s)
            """,
            (os_id, ids["t1"], ids["w1"], ids["p1"], ids["head1"]),
        )
        n1_notif, n2_notif = uuid.uuid4(), uuid.uuid4()
        owner.execute(
            """
            INSERT INTO bcc_notification
                (id, tenant_id, ward_id, recipient_user_id, recipient_staff_id,
                 event_type, ref_type, ref_id, title, body, created_by)
            VALUES (
                %s, %s, %s, %s, %s, 'roster_published', 'period', %s,
                '给护士1', '仅护士1可见', %s
            ), (
                %s, %s, %s, %s, %s, 'roster_published', 'period', %s,
                '给护士2', '仅护士2可见', %s
            )
            """,
            (
                n1_notif,
                ids["t1"],
                ids["w1"],
                ids["nurse1"],
                ids["s1"],
                str(ids["p1"]),
                ids["head1"],
                n2_notif,
                ids["t1"],
                ids["w1"],
                ids["nurse2"],
                ids["s2"],
                str(ids["p1"]),
                ids["head1"],
            ),
        )

        # Load principals
        with db.tx() as conn:
            p_head = load_principal(conn, ids["head1"])
            p_spec = load_principal(conn, ids["spec1"])
            p_n1 = load_principal(conn, ids["nurse1"])
            p_n2 = load_principal(conn, ids["nurse2"])
            p_unb = load_principal(conn, ids["nurse_unbound"])
            p_ht2 = load_principal(conn, ids["head_t2"])
        assert p_head and p_spec and p_n1 and p_n2 and p_unb and p_ht2

        # 1. Fail-closed with no GUC context
        with db.tx() as conn:
            for tbl in (
                "schedule_change_request",
                "ward_leave_coverage_rule",
                "open_shift",
                "bcc_notification",
            ):
                assert conn.execute(f"SELECT count(*) AS n FROM {tbl}").fetchone()["n"] == 0  # type: ignore[index]

        # 2. bcc_notification strict recipient-only RLS (even head_nurse cannot read nurse1's inbox)
        with db.tx_for_principal(p_head) as conn:
            assert conn.execute("SELECT id FROM bcc_notification").fetchall() == []
        with db.tx_for_principal(p_n1) as conn:
            rows = conn.execute("SELECT id FROM bcc_notification").fetchall()
            assert [r["id"] for r in rows] == [n1_notif]
            # Can mark own notification read
            updated = conn.execute(
                "UPDATE bcc_notification SET read_at = now() WHERE id = %s RETURNING id",
                (n1_notif,),
            ).fetchone()
            assert updated is not None
        with db.tx_for_principal(p_n2) as conn:
            rows = conn.execute("SELECT id FROM bcc_notification").fetchall()
            assert [r["id"] for r in rows] == [n2_notif]
            # Cannot update nurse1's notification
            updated = conn.execute(
                "UPDATE bcc_notification SET read_at = now() WHERE id = %s RETURNING id",
                (n1_notif,),
            ).fetchone()
            assert updated is None
        with db.tx_for_principal(p_ht2) as conn:
            assert conn.execute("SELECT id FROM bcc_notification").fetchall() == []

        # 3. schedule_change_request: nurse1 only sees own request, cannot see nurse2's
        with db.tx_for_principal(p_n1) as conn:
            rows = conn.execute("SELECT id FROM schedule_change_request").fetchall()
            assert [r["id"] for r in rows] == [cr1]

        # 4. open_shift: nurse cannot mutate open -> open; can open -> claimed -> open
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.tx_for_principal(p_n1) as conn:
            conn.execute(
                "UPDATE open_shift SET shift_code = 'A' WHERE id = %s",
                (os_id,),
            )
        with db.tx_for_principal(p_n1) as conn:
            claimed = conn.execute(
                "UPDATE open_shift SET status = 'claimed', claimed_by_staff_id = %s, "
                "claimed_by_user_id = %s, claimed_at = now() WHERE id = %s RETURNING status",
                (ids["s1"], ids["nurse1"], os_id),
            ).fetchone()
            assert claimed is not None and claimed["status"] == "claimed"
        # Nurse2 cannot withdraw nurse1's claim
        with db.tx_for_principal(p_n2) as conn:
            res = conn.execute(
                "UPDATE open_shift SET status = 'open', claimed_by_staff_id = NULL, "
                "claimed_by_user_id = NULL, claimed_at = NULL WHERE id = %s RETURNING status",
                (os_id,),
            ).fetchone()
            assert res is None
        # Nurse1 cannot mutate claimed -> claimed (tampering note/shift_code)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.tx_for_principal(p_n1) as conn:
            conn.execute("UPDATE open_shift SET note = 'tampered' WHERE id = %s", (os_id,))
        # Nurse1 can withdraw own claim
        with db.tx_for_principal(p_n1) as conn:
            withdrawn = conn.execute(
                "UPDATE open_shift SET status = 'open', claimed_by_staff_id = NULL, "
                "claimed_by_user_id = NULL, claimed_at = NULL WHERE id = %s RETURNING status",
                (os_id,),
            ).fetchone()
            assert withdrawn is not None and withdrawn["status"] == "open"

        # 5. ward_leave_coverage_rule: specialist & nurse cannot insert
        for forbidden_p in (p_n1, p_spec):
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege),
                db.tx_for_principal(forbidden_p) as conn,
            ):
                conn.execute(
                    """
                    INSERT INTO ward_leave_coverage_rule
                        (id, tenant_id, ward_id, rule_kind, name, start_date, end_date, created_by)
                    VALUES (%s, %s, %s, 'embargo', '越权', '2026-12-07', '2026-12-08', %s)
                    """,
                    (uuid.uuid4(), ids["t1"], ids["w1"], forbidden_p.user_id),
                )

        # 6. period_request: nurse can insert own wish & bump version, cannot insert leave
        with db.tx_for_principal(p_n1) as conn:
            conn.execute(
                """
                INSERT INTO period_request
                    (id, tenant_id, ward_id, period_id, staff_id, kind, start_date, end_date,
                     wish_mode, wish_target, created_by)
                VALUES (%s, %s, %s, %s, %s, 'wish', '2026-12-08', '2026-12-08',
                        'prefer', 'rest', %s)
                """,
                (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["s1"], ids["nurse1"]),
            )
            conn.execute("SELECT bump_period_requests_version(%s)", (ids["p1"],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.tx_for_principal(p_n1) as conn:
            conn.execute(
                """
                INSERT INTO period_request
                    (id, tenant_id, ward_id, period_id, staff_id, kind, start_date, end_date,
                     created_by)
                VALUES (%s, %s, %s, %s, %s, 'leave', '2026-12-08', '2026-12-08', %s)
                """,
                (uuid.uuid4(), ids["t1"], ids["w1"], ids["p1"], ids["s1"], ids["nurse1"]),
            )

        # 7. bind_self_staff SECURITY DEFINER function
        with db.tx_for_principal(p_unb) as conn:
            bound = conn.execute(
                "SELECT bind_self_staff(%s, 'E1003', '王三') AS staff_id",
                (ids["w1"],),
            ).fetchone()
            assert bound is not None and bound["staff_id"] == ids["s3"]

        # 8. No DELETE privilege on new tables for nsched_app
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            db.tx_for_principal(p_head) as conn,
        ):
            conn.execute("DELETE FROM open_shift WHERE id = %s", (os_id,))
    finally:
        db.close()


def test_0019_stateful_downgrade_guard_and_clean_downgrade(cluster: LocalCluster) -> None:
    dbname = f"s35_down_{uuid.uuid4().hex[:8]}"
    cluster.create_database(dbname)
    url = cluster.url(OWNER_ROLE, dbname)
    dsn = cluster.dsn(OWNER_ROLE, dbname)
    migrate.upgrade(url, "0019")

    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "S35降级测试")
        w = admin.create_ward(conn, t, "W1", "心内科")
        u = admin.create_user(conn, t, "护士长", "head_nurse", [w])
        rule_id = uuid.uuid4()
        conn.execute(
            """
            INSERT INTO ward_leave_coverage_rule
                (id, tenant_id, ward_id, rule_kind, name, start_date, end_date, created_by)
            VALUES (%s, %s, %s, 'embargo', '禁休', '2026-12-07', '2026-12-08', %s)
            """,
            (rule_id, t, w, u),
        )

    # Stateful downgrade 0019 -> 0018 must be refused and keep data intact
    with pytest.raises((ProgrammingError, psycopg.Error)):
        command.downgrade(migrate.config(url), "0018")

    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0019",)
        assert conn.execute("SELECT count(*) FROM ward_leave_coverage_rule").fetchone() == (1,)
        conn.execute("DELETE FROM ward_leave_coverage_rule WHERE id = %s", (rule_id,))

    # Clean downgrade 0019 -> 0018 succeeds and re-upgrade to 0019 works
    command.downgrade(migrate.config(url), "0018")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0018",)
        assert conn.execute("SELECT to_regclass('public.open_shift')").fetchone() == (None,)
    migrate.upgrade(url, "0019")
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0019",)


def test_s23_head_revision_and_s05_ac09_save_rule_set_boundary() -> None:
    assert upgrade_preflight.HEAD_REVISION >= "0019"
    assert "0019" in upgrade_preflight.REVISIONS

    api_src = Path(__file__).resolve().parents[1] / "src" / "nsched_api"
    allowed = {
        api_src / "domain" / "proposals.py",
        api_src / "routes" / "templates.py",
        api_src / "routes" / "rule_sets.py",
        api_src / "domain" / "rules.py",
    }
    offenders: list[str] = []
    for py in api_src.rglob("*.py"):
        if py in allowed:
            continue
        text = py.read_text(encoding="utf-8")
        if "save_rule_set(" in text:
            offenders.append(str(py.relative_to(api_src)))
    assert offenders == [], f"S05 AC-09 violated by: {offenders}"
