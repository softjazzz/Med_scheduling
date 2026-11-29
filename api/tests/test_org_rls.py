"""S27 (1A) T1.1: PostgreSQL fail-closed two-layer RLS, composite FKs, and 0013 migration guards.

Tests run directly against an isolated temporary PostgreSQL instance as ``nsched_app``
(bypassing FastAPI) using synthetic data only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

import psycopg
import pytest
from alembic import command
from sqlalchemy.exc import DBAPIError

from nsched_api import admin, migrate
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster


@dataclass(frozen=True)
class OrgFixture:
    tenant_a: uuid.UUID
    tenant_b: uuid.UUID
    campus_a: uuid.UUID
    campus_b: uuid.UUID
    campus_x: uuid.UUID
    dept_icu: uuid.UUID
    dept_surg: uuid.UUID
    dept_east: uuid.UUID
    dept_x: uuid.UUID
    ward_a1: uuid.UUID
    ward_a2: uuid.UUID
    ward_b1: uuid.UUID
    ward_c1: uuid.UUID
    ward_x1: uuid.UUID
    staff_a1_s1: uuid.UUID
    staff_a1_s2: uuid.UUID
    staff_a2_s3: uuid.UUID
    staff_b1_s4: uuid.UUID
    staff_c1_s5: uuid.UUID
    staff_x1_s6: uuid.UUID
    user_nursing_a: uuid.UUID
    user_dept_icu: uuid.UUID
    user_head_a1: uuid.UUID
    user_nurse_s1: uuid.UUID
    user_nurse_s2: uuid.UUID
    user_spec_s1: uuid.UUID
    user_spec_s2: uuid.UUID
    user_nursing_b: uuid.UUID
    user_head_x1: uuid.UUID
    session_a1: uuid.UUID
    session_a2: uuid.UUID
    session_b1: uuid.UUID
    session_c1: uuid.UUID
    session_x1: uuid.UUID
    proposal_a1: uuid.UUID
    proposal_a2: uuid.UUID
    proposal_b1: uuid.UUID
    proposal_c1: uuid.UUID
    proposal_x1: uuid.UUID
    event_a1: uuid.UUID
    event_a2: uuid.UUID
    event_b1: uuid.UUID
    event_c1: uuid.UUID
    event_x1: uuid.UUID
    preg_a1_s1: uuid.UUID
    preg_b1_s4: uuid.UUID
    preg_x1_s6: uuid.UUID


def _set_gucs(
    conn: psycopg.Connection,
    *,
    tenant_id: uuid.UUID | None = None,
    read_ward_ids: list[uuid.UUID] | None = None,
    write_ward_ids: list[uuid.UUID] | None = None,
    read_department_ids: list[uuid.UUID] | None = None,
    read_campus_ids: list[uuid.UUID] | None = None,
    pregnancy_read_ward_ids: list[uuid.UUID] | None = None,
    pregnancy_write_ward_ids: list[uuid.UUID] | None = None,
    actor_role: str | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_staff_id: uuid.UUID | None = None,
    has_tenant_write_scope: bool | None = None,
) -> None:
    def _join(ids: list[uuid.UUID] | None) -> str:
        return ",".join(str(x) for x in (ids or ()))

    if tenant_id is not None:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
    if read_ward_ids is not None:
        conn.execute("SELECT set_config('app.read_ward_ids', %s, true)", (_join(read_ward_ids),))
    if write_ward_ids is not None:
        conn.execute("SELECT set_config('app.write_ward_ids', %s, true)", (_join(write_ward_ids),))
    if read_department_ids is not None:
        conn.execute(
            "SELECT set_config('app.read_department_ids', %s, true)",
            (_join(read_department_ids),),
        )
    if read_campus_ids is not None:
        conn.execute(
            "SELECT set_config('app.read_campus_ids', %s, true)",
            (_join(read_campus_ids),),
        )
    if pregnancy_read_ward_ids is not None:
        conn.execute(
            "SELECT set_config('app.pregnancy_read_ward_ids', %s, true)",
            (_join(pregnancy_read_ward_ids),),
        )
    if pregnancy_write_ward_ids is not None:
        conn.execute(
            "SELECT set_config('app.pregnancy_write_ward_ids', %s, true)",
            (_join(pregnancy_write_ward_ids),),
        )
    if actor_role is not None:
        conn.execute("SELECT set_config('app.actor_role', %s, true)", (actor_role,))
    if actor_user_id is not None:
        conn.execute("SELECT set_config('app.actor_user_id', %s, true)", (str(actor_user_id),))
    if actor_staff_id is not None:
        conn.execute("SELECT set_config('app.actor_staff_id', %s, true)", (str(actor_staff_id),))
    if has_tenant_write_scope is not None:
        conn.execute(
            "SELECT set_config('app.has_tenant_write_scope', %s, true)",
            ("true" if has_tenant_write_scope else "false",),
        )


def _seed_staff(
    conn: psycopg.Connection,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    code: str,
    emp: str,
    name: str,
) -> uuid.UUID:
    sid = uuid.uuid4()
    conn.execute(
        "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (sid, tenant_id, ward_id, code, emp, name),
    )
    return sid


def _seed_ai_chain(
    conn: psycopg.Connection, tenant_id: uuid.UUID, ward_id: uuid.UUID, user_id: uuid.UUID, tag: str
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    session_id, proposal_id, event_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    conn.execute(
        "INSERT INTO ai_session (id, tenant_id, ward_id, user_id, dsh_session_id, privacy_version) "
        "VALUES (%s, %s, %s, %s, %s, 1)",
        (session_id, tenant_id, ward_id, user_id, f"synthetic-dsh-{tag}-{session_id.hex[:8]}"),
    )
    conn.execute(
        "INSERT INTO proposal (id, tenant_id, ward_id, ai_session_id, kind, target_rule_id, "
        "origin, quote, draft, base_version, preview, expires_at, status) "
        "VALUES (%s, %s, %s, %s, 'rule.create', %s, 'interview', '', '{}', 0, '{}', "
        "now() + interval '1 day', 'pending')",
        (proposal_id, tenant_id, ward_id, session_id, f"rule-{tag}"),
    )
    conn.execute(
        "INSERT INTO ai_event (id, tenant_id, ai_session_id, proposal_id, status, request_id) "
        "VALUES (%s, %s, %s, %s, 'accepted', %s)",
        (event_id, tenant_id, session_id, proposal_id, f"req-{tag}-{event_id.hex[:8]}"),
    )
    return session_id, proposal_id, event_id


@pytest.fixture
def org(owner: psycopg.Connection) -> OrgFixture:
    """Two campuses, same-dept two wards (A1/A2), cross-dept (B1), cross-campus (C1), tenant B."""
    tenant_a = admin.create_tenant(owner, "合成医院甲")
    tenant_b = admin.create_tenant(owner, "合成医院乙")

    campus_a = admin.create_site(owner, tenant_a, "CAMPUS_A", "本部院区")
    campus_b = admin.create_site(owner, tenant_a, "CAMPUS_B", "东院区")
    campus_x = admin.create_site(owner, tenant_b, "CAMPUS_X", "乙院本部")

    dept_icu = admin.create_department(owner, tenant_a, "DEPT_ICU", "重症医学大科", campus_a)
    dept_surg = admin.create_department(owner, tenant_a, "DEPT_SURG", "外科大科", campus_a)
    dept_east = admin.create_department(owner, tenant_a, "DEPT_EAST", "东院综合大科", campus_b)
    dept_x = admin.create_department(owner, tenant_b, "DEPT_X", "乙院内科大科", campus_x)

    ward_a1 = admin.create_ward(
        owner, tenant_a, "WARD_ICU1", "重症一区", [campus_a], department_id=dept_icu
    )
    ward_a2 = admin.create_ward(
        owner, tenant_a, "WARD_ICU2", "重症二区", [campus_a], department_id=dept_icu
    )
    ward_b1 = admin.create_ward(
        owner, tenant_a, "WARD_SURG1", "外科一区", [campus_a], department_id=dept_surg
    )
    ward_c1 = admin.create_ward(
        owner, tenant_a, "WARD_EAST1", "东院一区", [campus_b], department_id=dept_east
    )
    ward_x1 = admin.create_ward(
        owner, tenant_b, "WARD_X1", "乙院一区", [campus_x], department_id=dept_x
    )

    staff_a1_s1 = _seed_staff(owner, tenant_a, ward_a1, "S001", "E0001", "合成甲一")
    staff_a1_s2 = _seed_staff(owner, tenant_a, ward_a1, "S002", "E0002", "合成甲二")
    staff_a2_s3 = _seed_staff(owner, tenant_a, ward_a2, "S003", "E0003", "合成甲三")
    staff_b1_s4 = _seed_staff(owner, tenant_a, ward_b1, "S004", "E0004", "合成甲四")
    staff_c1_s5 = _seed_staff(owner, tenant_a, ward_c1, "S005", "E0005", "合成甲五")
    staff_x1_s6 = _seed_staff(owner, tenant_b, ward_x1, "S006", "E0006", "合成乙一")

    user_nursing_a = admin.create_user(owner, tenant_a, "合成护理部甲", "nursing_dept")
    user_dept_icu = admin.create_user(owner, tenant_a, "合成重症科护长", "dept_head_nurse")
    admin.grant_org_scope(
        owner, tenant_a, user_dept_icu, "department", dept_icu, "read", granted_by=user_nursing_a
    )
    user_head_a1 = admin.create_user(owner, tenant_a, "合成重症一区护长", "head_nurse", [ward_a1])
    user_nurse_s1 = admin.create_user(
        owner, tenant_a, "合成护士一", "nurse", [ward_a1], staff_id=staff_a1_s1, employee_no="E0001"
    )
    user_nurse_s2 = admin.create_user(
        owner, tenant_a, "合成护士二", "nurse", [ward_a1], staff_id=staff_a1_s2, employee_no="E0002"
    )
    user_spec_s1 = admin.create_user(
        owner, tenant_a, "合成专员一", "scheduler_specialist", [ward_b1], employee_no="E0101"
    )
    admin.grant_org_scope(
        owner, tenant_a, user_spec_s1, "department", dept_icu, "write", granted_by=user_nursing_a
    )
    user_spec_s2 = admin.create_user(
        owner, tenant_a, "合成专员二", "scheduler_specialist", employee_no="E0102"
    )
    admin.grant_org_scope(
        owner, tenant_a, user_spec_s2, "ward", ward_a2, "write", granted_by=user_nursing_a
    )

    user_nursing_b = admin.create_user(owner, tenant_b, "合成护理部乙", "nursing_dept")
    user_head_x1 = admin.create_user(owner, tenant_b, "合成乙院护长", "head_nurse", [ward_x1])

    session_a1, proposal_a1, event_a1 = _seed_ai_chain(owner, tenant_a, ward_a1, user_head_a1, "a1")
    session_a2, proposal_a2, event_a2 = _seed_ai_chain(
        owner, tenant_a, ward_a2, user_dept_icu, "a2"
    )
    session_b1, proposal_b1, event_b1 = _seed_ai_chain(
        owner, tenant_a, ward_b1, user_nursing_a, "b1"
    )
    session_c1, proposal_c1, event_c1 = _seed_ai_chain(
        owner, tenant_a, ward_c1, user_nursing_a, "c1"
    )
    session_x1, proposal_x1, event_x1 = _seed_ai_chain(owner, tenant_b, ward_x1, user_head_x1, "x1")

    preg_a1_s1, preg_b1_s4, preg_x1_s6 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for pid, tid, wid, sid, rec_by in (
        (preg_a1_s1, tenant_a, ward_a1, staff_a1_s1, user_head_a1),
        (preg_b1_s4, tenant_a, ward_b1, staff_b1_s4, user_nursing_a),
        (preg_x1_s6, tenant_b, ward_x1, staff_x1_s6, user_head_x1),
    ):
        owner.execute(
            "INSERT INTO staff_pregnancy_lactation "
            "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, recorded_by) "
            "VALUES (%s, %s, %s, %s, 'pregnancy', %s, %s, %s)",
            (pid, tid, wid, sid, date(2026, 11, 1), date(2027, 5, 1), rec_by),
        )

    return OrgFixture(
        tenant_a=tenant_a,
        tenant_b=tenant_b,
        campus_a=campus_a,
        campus_b=campus_b,
        campus_x=campus_x,
        dept_icu=dept_icu,
        dept_surg=dept_surg,
        dept_east=dept_east,
        dept_x=dept_x,
        ward_a1=ward_a1,
        ward_a2=ward_a2,
        ward_b1=ward_b1,
        ward_c1=ward_c1,
        ward_x1=ward_x1,
        staff_a1_s1=staff_a1_s1,
        staff_a1_s2=staff_a1_s2,
        staff_a2_s3=staff_a2_s3,
        staff_b1_s4=staff_b1_s4,
        staff_c1_s5=staff_c1_s5,
        staff_x1_s6=staff_x1_s6,
        user_nursing_a=user_nursing_a,
        user_dept_icu=user_dept_icu,
        user_head_a1=user_head_a1,
        user_nurse_s1=user_nurse_s1,
        user_nurse_s2=user_nurse_s2,
        user_spec_s1=user_spec_s1,
        user_spec_s2=user_spec_s2,
        user_nursing_b=user_nursing_b,
        user_head_x1=user_head_x1,
        session_a1=session_a1,
        session_a2=session_a2,
        session_b1=session_b1,
        session_c1=session_c1,
        session_x1=session_x1,
        proposal_a1=proposal_a1,
        proposal_a2=proposal_a2,
        proposal_b1=proposal_b1,
        proposal_c1=proposal_c1,
        proposal_x1=proposal_x1,
        event_a1=event_a1,
        event_a2=event_a2,
        event_b1=event_b1,
        event_c1=event_c1,
        event_x1=event_x1,
        preg_a1_s1=preg_a1_s1,
        preg_b1_s4=preg_b1_s4,
        preg_x1_s6=preg_x1_s6,
    )


def test_fail_closed_when_tenant_set_but_read_ward_ids_missing(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    """AC-02: setting only app.tenant_id without app.read_ward_ids must yield 0 rows."""
    t = admin.create_tenant(owner, "合成隔离测试院")
    w = admin.create_ward(owner, t, "W1", "合成科室")
    _seed_staff(owner, t, w, "S001", "E0001", "合成甲")
    with psycopg.connect(app_dsn) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(t),))
        assert conn.execute("SELECT count(*) FROM ward").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM staff").fetchone() == (0,)


def test_fail_closed_empty_gucs_across_all_rls_tables(org: OrgFixture, app_dsn: str) -> None:
    """AC-02: unset or empty GUC returns 0 rows on ward/department/staff/ai_event/pregnancy."""
    tables = (
        "ward",
        "department",
        "site",
        "ward_site",
        "staff",
        "ai_session",
        "ai_event",
        "staff_pregnancy_lactation",
        "user_org_scope",
    )
    with psycopg.connect(app_dsn) as conn:
        for tbl in tables:
            assert conn.execute(f"SELECT count(*) FROM {tbl}").fetchone() == (0,), tbl

    with psycopg.connect(app_dsn) as conn:
        _set_gucs(conn, tenant_id=org.tenant_a)
        for tbl in tables:
            assert conn.execute(f"SELECT count(*) FROM {tbl}").fetchone() == (0,), tbl


def test_rls_same_department_read_hides_cross_dept_campus_and_tenant(
    org: OrgFixture, app_dsn: str
) -> None:
    """AC-02: read_ward_ids={A1, A2} exposes only A1/A2 across ward/staff/ai_event/dept/site."""
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1, org.ward_a2],
            actor_role="dept_head_nurse",
            actor_user_id=org.user_dept_icu,
        )
        wards = {r[0] for r in conn.execute("SELECT id FROM ward").fetchall()}
        assert wards == {org.ward_a1, org.ward_a2}

        staff_codes = {r[0] for r in conn.execute("SELECT code FROM staff").fetchall()}
        assert staff_codes == {"S001", "S002", "S003"}

        events = {r[0] for r in conn.execute("SELECT id FROM ai_event").fetchall()}
        assert events == {org.event_a1, org.event_a2}

        depts = {r[0] for r in conn.execute("SELECT id FROM department").fetchall()}
        assert depts == {org.dept_icu}

        sites = {r[0] for r in conn.execute("SELECT id FROM site").fetchall()}
        assert sites == {org.campus_a}


def test_rls_write_scope_blocks_other_wards_and_tenants(org: OrgFixture, app_dsn: str) -> None:
    """AC-02: write_ward_ids={A1} allows A1 writes and rejects A2/B1/C1/X1 via WITH CHECK."""
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1, org.ward_a2],
            write_ward_ids=[org.ward_a1],
            actor_role="head_nurse",
            actor_user_id=org.user_head_a1,
        )
        # In-scope write succeeds
        conn.execute(
            "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
            "VALUES (%s, %s, %s, 'S099', 'E0099', '合成允许')",
            (uuid.uuid4(), org.tenant_a, org.ward_a1),
        )
        conn.rollback()

    for target_tenant, target_ward in (
        (org.tenant_a, org.ward_a2),
        (org.tenant_a, org.ward_b1),
        (org.tenant_a, org.ward_c1),
        (org.tenant_b, org.ward_x1),
    ):
        with psycopg.connect(app_dsn) as conn:
            _set_gucs(
                conn,
                tenant_id=org.tenant_a,
                read_ward_ids=[org.ward_a1, org.ward_a2],
                write_ward_ids=[org.ward_a1],
                actor_role="head_nurse",
                actor_user_id=org.user_head_a1,
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
                    "VALUES (%s, %s, %s, 'S999', 'E0999', '合成越权')",
                    (uuid.uuid4(), target_tenant, target_ward),
                )

    # ai_event inherits write RLS via ai_session
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1, org.ward_a2],
            write_ward_ids=[org.ward_a1],
            actor_role="head_nurse",
            actor_user_id=org.user_head_a1,
        )
        conn.execute(
            "INSERT INTO ai_event (id, tenant_id, ai_session_id, proposal_id, status, request_id) "
            "VALUES (%s, %s, %s, %s, 'accepted', %s)",
            (uuid.uuid4(), org.tenant_a, org.session_a1, org.proposal_a1, f"ok-{uuid.uuid4().hex}"),
        )
        conn.rollback()

    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1, org.ward_a2],
            write_ward_ids=[org.ward_a1],
            actor_role="head_nurse",
            actor_user_id=org.user_head_a1,
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO ai_event "
                "(id, tenant_id, ai_session_id, proposal_id, status, request_id) "
                "VALUES (%s, %s, %s, %s, 'accepted', %s)",
                (
                    uuid.uuid4(),
                    org.tenant_a,
                    org.session_a2,
                    org.proposal_a2,
                    f"bad-{uuid.uuid4().hex}",
                ),
            )


def test_rls_pregnancy_lactation_minimal_visibility_and_write_guard(
    org: OrgFixture, app_dsn: str
) -> None:
    """AC-02 & AC-08: pregnancy table visible only to self (any role) or authorized managers."""
    # Peer nurse S002 in same ward A1 sees 0 rows
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1],
            actor_role="nurse",
            actor_user_id=org.user_nurse_s2,
            actor_staff_id=org.staff_a1_s2,
        )
        assert conn.execute("SELECT id FROM staff_pregnancy_lactation").fetchall() == []

    # Specialist with S002 staff_id and A1 write scope still sees 0 rows of S001
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1, org.ward_a2],
            write_ward_ids=[org.ward_a1, org.ward_a2],
            actor_role="scheduler_specialist",
            actor_user_id=org.user_spec_s1,
            actor_staff_id=org.staff_a1_s2,
        )
        assert conn.execute("SELECT id FROM staff_pregnancy_lactation").fetchall() == []

    # Nurse self (S001) sees own row
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1],
            actor_role="nurse",
            actor_user_id=org.user_nurse_s1,
            actor_staff_id=org.staff_a1_s1,
        )
        assert conn.execute("SELECT id FROM staff_pregnancy_lactation").fetchall() == [
            (org.preg_a1_s1,)
        ]

    # Specialist self (S001) sees own row even when granted only A2
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a2],
            write_ward_ids=[org.ward_a2],
            actor_role="scheduler_specialist",
            actor_user_id=org.user_spec_s2,
            actor_staff_id=org.staff_a1_s1,
        )
        assert conn.execute("SELECT id FROM staff_pregnancy_lactation").fetchall() == [
            (org.preg_a1_s1,)
        ]

    # Dept head nurse of DEPT_ICU sees A1's pregnancy row, not B1 or X1
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1, org.ward_a2],
            pregnancy_read_ward_ids=[org.ward_a1, org.ward_a2],
            actor_role="dept_head_nurse",
            actor_user_id=org.user_dept_icu,
        )
        assert conn.execute("SELECT id FROM staff_pregnancy_lactation").fetchall() == [
            (org.preg_a1_s1,)
        ]

    # Nursing dept of tenant A sees A1 & B1, not X1
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            read_ward_ids=[org.ward_a1, org.ward_a2, org.ward_b1, org.ward_c1],
            pregnancy_read_ward_ids=[org.ward_a1, org.ward_a2, org.ward_b1, org.ward_c1],
            actor_role="nursing_dept",
            actor_user_id=org.user_nursing_a,
        )
        rows = {r[0] for r in conn.execute("SELECT id FROM staff_pregnancy_lactation").fetchall()}
        assert rows == {org.preg_a1_s1, org.preg_b1_s4}

    # Only head_nurse with write_ward_ids may insert into staff_pregnancy_lactation
    for role in ("nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept"):
        with psycopg.connect(app_dsn) as conn:
            _set_gucs(
                conn,
                tenant_id=org.tenant_a,
                read_ward_ids=[org.ward_a1],
                write_ward_ids=[org.ward_a1],
                actor_role=role,
                actor_user_id=org.user_head_a1,
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO staff_pregnancy_lactation "
                    "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
                    "recorded_by) VALUES (%s, %s, %s, %s, 'lactation', %s, %s, %s)",
                    (
                        uuid.uuid4(),
                        org.tenant_a,
                        org.ward_a1,
                        org.staff_a1_s2,
                        date(2026, 11, 1),
                        date(2027, 1, 1),
                        org.user_head_a1,
                    ),
                )


def test_rls_prevents_self_escalation_and_enforces_specialist_scope_rules(
    org: OrgFixture, app_dsn: str
) -> None:
    """AC-02: block non-nursing_dept mutations & promote/demote; specialist ignores user_ward."""
    for role, actor_id in (
        ("nurse", org.user_nurse_s2),
        ("head_nurse", org.user_head_a1),
        ("dept_head_nurse", org.user_dept_icu),
        ("scheduler_specialist", org.user_spec_s1),
    ):
        with psycopg.connect(app_dsn) as conn:
            _set_gucs(
                conn,
                tenant_id=org.tenant_a,
                read_ward_ids=[org.ward_a1],
                write_ward_ids=[org.ward_a1],
                actor_role=role,
                actor_user_id=actor_id,
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(
                    "INSERT INTO user_org_scope "
                    "(id, tenant_id, user_id, scope_level, scope_id, access_mode, granted_by) "
                    "VALUES (%s, %s, %s, 'ward', %s, 'write', %s)",
                    (uuid.uuid4(), org.tenant_a, actor_id, org.ward_a1, actor_id),
                )
            conn.rollback()
            _set_gucs(
                conn,
                tenant_id=org.tenant_a,
                actor_role=role,
                actor_user_id=actor_id,
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT promote_specialist_role(%s)", (org.user_nurse_s2,))
            conn.rollback()
            _set_gucs(
                conn,
                tenant_id=org.tenant_a,
                actor_role=role,
                actor_user_id=actor_id,
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT demote_specialist_if_no_grants(%s)", (org.user_spec_s1,))

    # Direct UPDATE on app_user is forbidden for nsched_app
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            actor_role="nursing_dept",
            actor_user_id=org.user_nursing_a,
            has_tenant_write_scope=True,
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "UPDATE app_user SET role = 'nursing_dept' WHERE id = %s", (org.user_nurse_s2,)
            )

    # Cross-tenant promote by tenant A nursing_dept is rejected
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            actor_role="nursing_dept",
            actor_user_id=org.user_nursing_a,
            has_tenant_write_scope=True,
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT promote_specialist_role(%s)", (org.user_head_x1,))

    # Specialist scope ignores user_ward (user_spec_s1 has user_ward=B1, grant=DEPT_ICU)
    with psycopg.connect(app_dsn) as conn:
        row = conn.execute(
            "SELECT read_ward_ids, write_ward_ids, write_department_ids "
            "FROM resolve_user_org_scopes(%s)",
            (org.user_spec_s1,),
        ).fetchone()
        assert row is not None
        assert set(row[0]) == {org.ward_a1, org.ward_a2}
        assert set(row[1]) == {org.ward_a1, org.ward_a2}
        assert set(row[2]) == {org.dept_icu}
        assert org.ward_b1 not in set(row[0])

    # Legitimate nursing_dept grant -> promote -> revoke -> demote cycle
    grant_id = uuid.uuid4()
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=org.tenant_a,
            actor_role="nursing_dept",
            actor_user_id=org.user_nursing_a,
            has_tenant_write_scope=True,
        )
        conn.execute(
            "INSERT INTO user_org_scope "
            "(id, tenant_id, user_id, scope_level, scope_id, access_mode, granted_by) "
            "VALUES (%s, %s, %s, 'ward', %s, 'write', %s)",
            (grant_id, org.tenant_a, org.user_nurse_s2, org.ward_a2, org.user_nursing_a),
        )
        conn.execute("SELECT promote_specialist_role(%s)", (org.user_nurse_s2,))
        assert conn.execute(
            "SELECT role FROM app_user WHERE id = %s", (org.user_nurse_s2,)
        ).fetchone() == ("scheduler_specialist",)

        # While specialist, user_ward=A1 must NOT be merged into scopes
        scopes = conn.execute(
            "SELECT read_ward_ids, write_ward_ids FROM resolve_user_org_scopes(%s)",
            (org.user_nurse_s2,),
        ).fetchone()
        assert scopes is not None
        assert set(scopes[0]) == {org.ward_a2}
        assert set(scopes[1]) == {org.ward_a2}

        # Revoke last grant -> demote back to nurse
        conn.execute("UPDATE user_org_scope SET revoked_at = now() WHERE id = %s", (grant_id,))
        conn.execute("SELECT demote_specialist_if_no_grants(%s)", (org.user_nurse_s2,))
        assert conn.execute(
            "SELECT role FROM app_user WHERE id = %s", (org.user_nurse_s2,)
        ).fetchone() == ("nurse",)
        conn.commit()


def test_composite_foreign_keys_reject_cross_tenant_and_cross_ward_links(
    org: OrgFixture, owner: psycopg.Connection
) -> None:
    """AC-02: composite FKs prevent cross-tenant org/grant links and cross-ward pregnancy rows."""
    # department -> cross-tenant site
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO department (id, tenant_id, campus_id, code, name) "
            "VALUES (%s, %s, %s, 'BAD_DEPT', '跨租户大科')",
            (uuid.uuid4(), org.tenant_a, org.campus_x),
        )

    # ward -> cross-tenant department
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute("UPDATE ward SET department_id = %s WHERE id = %s", (org.dept_x, org.ward_a1))

    # user_org_scope -> cross-tenant user
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO user_org_scope "
            "(id, tenant_id, user_id, scope_level, scope_id, access_mode) "
            "VALUES (%s, %s, %s, 'ward', %s, 'read')",
            (uuid.uuid4(), org.tenant_a, org.user_head_x1, org.ward_a1),
        )

    # user_org_scope -> cross-tenant granted_by
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO user_org_scope "
            "(id, tenant_id, user_id, scope_level, scope_id, access_mode, granted_by) "
            "VALUES (%s, %s, %s, 'ward', %s, 'read', %s)",
            (uuid.uuid4(), org.tenant_a, org.user_nurse_s2, org.ward_a1, org.user_nursing_b),
        )

    # app_user -> cross-tenant staff
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO app_user (id, tenant_id, display_name, role, staff_id) "
            "VALUES (%s, %s, '跨租户绑定', 'nurse', %s)",
            (uuid.uuid4(), org.tenant_a, org.staff_x1_s6),
        )

    # staff_pregnancy_lactation -> staff in ward A1 inserted under ward A2
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO staff_pregnancy_lactation "
            "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, recorded_by) "
            "VALUES (%s, %s, %s, %s, 'pregnancy', %s, %s, %s)",
            (
                uuid.uuid4(),
                org.tenant_a,
                org.ward_a2,
                org.staff_a1_s1,
                date(2026, 11, 1),
                date(2027, 1, 1),
                org.user_head_a1,
            ),
        )


@pytest.fixture
def isolated_0013_db(cluster: LocalCluster) -> Iterator[tuple[str, str, str]]:
    name = f"nsched_0013_{uuid.uuid4().hex[:12]}"
    cluster.create_database(name)
    try:
        url = cluster.url(OWNER_ROLE, name)
        migrate.upgrade(url, "0013")
        yield url, cluster.dsn(OWNER_ROLE, name), cluster.dsn(APP_ROLE, name)
    finally:
        cluster.drop_database(name)


def test_clean_0013_downgrade_to_0012_preserves_0010_ai_event_suppression(
    isolated_0013_db: tuple[str, str, str],
) -> None:
    """AC-01: clean DB downgrades 0013->0012 cleanly and keeps 0010 suppressed_at IS NULL guard."""
    url, dsn, app_dsn = isolated_0013_db
    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "合成回溯医院")
        w = admin.create_ward(conn, t, "W1", "合成回溯病区")
        u = admin.create_user(conn, t, "合成护长", "head_nurse", [w])
        session_id, proposal_id, suppressed_id = _seed_ai_chain(conn, t, w, u, "sup")
        conn.execute("UPDATE ai_event SET suppressed_at = now() WHERE id = %s", (suppressed_id,))
        active_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO ai_event (id, tenant_id, ai_session_id, proposal_id, status, request_id) "
            "VALUES (%s, %s, %s, %s, 'accepted', %s)",
            (active_id, t, session_id, proposal_id, f"active-{active_id.hex[:8]}"),
        )

    # At 0013, claim_ai_events returns (event_id, tenant_id, ward_id) and skips suppressed_id
    with psycopg.connect(app_dsn) as conn:
        claimed = conn.execute("SELECT * FROM claim_ai_events(20, 60)").fetchall()
        assert claimed == [(active_id, t, w)]
        conn.rollback()

    # Clean downgrade 0013 -> 0012 succeeds
    command.downgrade(migrate.config(url), "0012")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0012",)
        assert conn.execute(
            "SELECT policyname FROM pg_policies "
            "WHERE schemaname = 'public' AND tablename = 'ai_event'"
        ).fetchall() == [("tenant_isolation",)]

    # At 0012, claim_ai_events must still exclude suppressed_id (0010 semantics preserved)
    with psycopg.connect(app_dsn) as conn:
        claimed_0012 = conn.execute("SELECT * FROM claim_ai_events(20, 60)").fetchall()
        assert claimed_0012 == [(active_id, t)]


@pytest.mark.parametrize(
    "kind",
    ["department", "user_org_scope", "pregnancy", "new_role", "staff_phone", "staff_mentor"],
)
def test_stateful_0013_downgrade_to_0012_is_refused_and_preserves_data(
    isolated_0013_db: tuple[str, str, str], kind: str
) -> None:
    """AC-01: any real 1A data blocks 0013->0012 downgrade atomically and leaves rows intact."""
    url, dsn, _app_dsn = isolated_0013_db
    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "合成守卫医院")
        w = admin.create_ward(conn, t, "W1", "合成守卫病区")
        u = admin.create_user(conn, t, "合成护长", "head_nurse", [w])
        s = _seed_staff(conn, t, w, "S001", "E0001", "合成护士")
        if kind == "department":
            admin.create_department(conn, t, "DEPT_1", "合成大科")
        elif kind == "user_org_scope":
            admin.grant_org_scope(conn, t, u, "ward", w, "write")
        elif kind == "pregnancy":
            conn.execute(
                "INSERT INTO staff_pregnancy_lactation "
                "(id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, "
                "recorded_by) VALUES (%s, %s, %s, %s, 'pregnancy', '2026-11-01', '2027-03-01', %s)",
                (uuid.uuid4(), t, w, s, u),
            )
        elif kind == "new_role":
            admin.create_user(conn, t, "合成护理部", "nursing_dept")
        elif kind == "staff_phone":
            conn.execute("UPDATE staff SET phone = '13800000001' WHERE id = %s", (s,))
        elif kind == "staff_mentor":
            conn.execute("UPDATE staff SET mentor_qualified = true WHERE id = %s", (s,))

    with pytest.raises(DBAPIError) as caught:
        command.downgrade(migrate.config(url), "0012")
    assert isinstance(caught.value.orig, psycopg.Error)
    assert caught.value.orig.sqlstate == "P0001"

    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0013",)
        if kind == "department":
            assert conn.execute("SELECT count(*) FROM department").fetchone() == (1,)
        elif kind == "user_org_scope":
            assert conn.execute("SELECT count(*) FROM user_org_scope").fetchone() == (1,)
        elif kind == "pregnancy":
            assert conn.execute("SELECT count(*) FROM staff_pregnancy_lactation").fetchone() == (1,)
        elif kind == "new_role":
            assert conn.execute(
                "SELECT count(*) FROM app_user WHERE role = 'nursing_dept'"
            ).fetchone() == (1,)
        elif kind == "staff_phone":
            assert conn.execute("SELECT phone FROM staff WHERE id = %s", (s,)).fetchone() == (
                "13800000001",
            )
        elif kind == "staff_mentor":
            assert conn.execute(
                "SELECT mentor_qualified FROM staff WHERE id = %s", (s,)
            ).fetchone() == (True,)
