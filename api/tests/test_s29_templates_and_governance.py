"""S29 (2A) T1-T4: hospital shift templates, winter/summer schedules, perf guard, RLS, and 0014."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from alembic import command
from conftest import Api, World, assert_problem
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from sqlalchemy.exc import DBAPIError

from nsched_api import admin, migrate
from nsched_api.db import connect_dicts
from nsched_api.domain.snapshot import build as build_snapshot
from nsched_api.pgcluster import APP_ROLE, OWNER_ROLE, LocalCluster


def _set_gucs(
    conn: psycopg.Connection[Any],
    *,
    tenant_id: uuid.UUID | None = None,
    read_ward_ids: list[uuid.UUID] | None = None,
    write_ward_ids: list[uuid.UUID] | None = None,
    read_department_ids: list[uuid.UUID] | None = None,
    read_campus_ids: list[uuid.UUID] | None = None,
    actor_role: str | None = None,
    actor_user_id: uuid.UUID | None = None,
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
    if actor_role is not None:
        conn.execute("SELECT set_config('app.actor_role', %s, true)", (actor_role,))
    if actor_user_id is not None:
        conn.execute("SELECT set_config('app.actor_user_id', %s, true)", (str(actor_user_id),))


@pytest.fixture
def isolated_0014_db(cluster: LocalCluster) -> Iterator[tuple[str, str, str]]:
    name = f"nsched_0014_{uuid.uuid4().hex[:12]}"
    cluster.create_database(name)
    try:
        url = cluster.url(OWNER_ROLE, name)
        migrate.upgrade(url, "0014")
        yield url, cluster.dsn(OWNER_ROLE, name), cluster.dsn(APP_ROLE, name)
    finally:
        cluster.drop_database(name)


def _seed_roles(owner: psycopg.Connection, world: World) -> dict[str, tuple[uuid.UUID, str]]:
    dept = admin.create_department(owner, world.tenant, "DEPT_INT", "内科大科")
    owner.execute(
        "UPDATE ward SET department_id = %s WHERE id IN (%s, %s)",
        (dept, world.ward, world.sibling_ward),
    )
    nursing = admin.create_user(owner, world.tenant, "合成护理部", "nursing_dept")
    admin.grant_org_scope(owner, world.tenant, nursing, "tenant", world.tenant, "write")
    dept_head = admin.create_user(owner, world.tenant, "合成科护长", "dept_head_nurse")
    admin.grant_org_scope(
        owner, world.tenant, dept_head, "department", dept, "read", granted_by=nursing
    )
    spec = admin.create_user(owner, world.tenant, "合成专员", "scheduler_specialist")
    admin.grant_org_scope(
        owner, world.tenant, spec, "ward", world.ward, "write", granted_by=nursing
    )
    foreign_nursing = admin.create_user(owner, world.other_tenant, "乙院护理部", "nursing_dept")
    admin.grant_org_scope(
        owner, world.other_tenant, foreign_nursing, "tenant", world.other_tenant, "write"
    )
    return {
        "nursing": (nursing, admin.issue_token(owner, nursing)),
        "dept_head": (dept_head, admin.issue_token(owner, dept_head)),
        "spec": (spec, admin.issue_token(owner, spec)),
        "foreign_nursing": (foreign_nursing, admin.issue_token(owner, foreign_nursing)),
    }


def _day_template(**overrides) -> dict:
    base = {
        "code": "TMPL_D",
        "display_name": "院标白班",
        "color": "#1677ff",
        "state": "work",
        "segments": [{"start": "08:00", "end": "16:00"}],
        "summer_segments": [{"start": "07:30", "end": "15:30"}],
        "winter_summer_schedule": {
            "enabled": True,
            "summer_start_mmdd": "05-01",
            "summer_end_mmdd": "09-30",
        },
        "paid_minutes": 480,
        "tags": ["day"],
        "is_night": False,
        "night_allowance_eligible": False,
        "overtime_eligible": True,
        "perf_eligible": True,
        "perf_group": "临床白班",
        "note": "院级标准白班",
        "sort_order": 10,
    }
    return base | overrides


# -- AC-01 & AC-05: migration 0014 schema, composite FKs, RLS, and stateful downgrade --------


def test_0014_schema_composite_fks_and_rls(
    owner: psycopg.Connection, world: World, app_dsn: str
) -> None:
    """AC-01/AC-05: 0014 tables, composite FKs, fail-closed two-layer RLS, and sync guard."""
    roles = _seed_roles(owner, world)
    nursing_id = roles["nursing"][0]
    spec_id = roles["spec"][0]
    foreign_nursing_id = roles["foreign_nursing"][0]

    # Seed one template in tenant A and one in tenant B via owner
    tmpl_a = uuid.uuid4()
    tmpl_b = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO hospital_shift_template
            (id, tenant_id, code, display_name, state, segments,
             paid_minutes, created_by, updated_by)
        VALUES (%s, %s, 'T_A', '甲模板', 'work', %s, 480, %s, %s),
               (%s, %s, 'T_B', '乙模板', 'work', %s, 480, %s, %s)
        """,
        (
            tmpl_a,
            world.tenant,
            Jsonb([{"start": "08:00", "end": "16:00", "day_offset": 0}]),
            nursing_id,
            nursing_id,
            tmpl_b,
            world.other_tenant,
            Jsonb([{"start": "08:00", "end": "16:00", "day_offset": 0}]),
            foreign_nursing_id,
            foreign_nursing_id,
        ),
    )

    # Composite FK: cross-tenant created_by on hospital_shift_template rejected
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO hospital_shift_template "
            "(id, tenant_id, code, display_name, state, created_by) "
            "VALUES (%s, %s, 'BAD_FK', '跨租户创建人', 'work', %s)",
            (uuid.uuid4(), world.tenant, foreign_nursing_id),
        )

    # Composite FK: cross-tenant template_id on shift_type rejected
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO shift_type "
            "(id, tenant_id, ward_id, code, display_name, color, state, template_id) "
            "VALUES (%s, %s, %s, 'BAD_TMPL', '跨租户模板', '#4096ff', 'work', %s)",
            (uuid.uuid4(), world.tenant, world.ward, tmpl_b),
        )

    # Composite FK: cross-tenant updated_by on rule_governance_switch rejected
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.execute(
            "INSERT INTO rule_governance_switch "
            "(id, tenant_id, scope_level, scope_id, updated_by) "
            "VALUES (%s, %s, 'tenant', %s, %s)",
            (uuid.uuid4(), world.tenant, world.tenant, foreign_nursing_id),
        )

    # Seed governance rows (tenant + ward + sibling_ward)
    gov_tenant = uuid.uuid4()
    gov_ward = uuid.uuid4()
    gov_sibling = uuid.uuid4()
    owner.execute(
        """
        INSERT INTO rule_governance_switch (id, tenant_id, scope_level, scope_id, updated_by)
        VALUES (%s, %s, 'tenant', %s, %s),
               (%s, %s, 'ward', %s, %s),
               (%s, %s, 'ward', %s, %s)
        """,
        (
            gov_tenant,
            world.tenant,
            world.tenant,
            nursing_id,
            gov_ward,
            world.tenant,
            world.ward,
            nursing_id,
            gov_sibling,
            world.tenant,
            world.sibling_ward,
            nursing_id,
        ),
    )

    # Fail-closed: empty GUCs yield 0 rows on both new tables
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute("SELECT count(*) FROM hospital_shift_template").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM rule_governance_switch").fetchone() == (0,)

    # hospital_shift_template: tenant A readable by head_nurse, tenant B hidden; writes blocked
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=world.tenant,
            read_ward_ids=[world.ward],
            write_ward_ids=[world.ward],
            actor_role="head_nurse",
            actor_user_id=world.head_nurse,
        )
        rows = conn.execute("SELECT id FROM hospital_shift_template").fetchall()
        assert rows == [(tmpl_a,)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO hospital_shift_template (id, tenant_id, code, display_name, state) "
                "VALUES (%s, %s, 'NOPE', '越权', 'work')",
                (uuid.uuid4(), world.tenant),
            )
        conn.rollback()
        _set_gucs(
            conn,
            tenant_id=world.tenant,
            read_ward_ids=[world.ward],
            write_ward_ids=[world.ward],
            actor_role="head_nurse",
            actor_user_id=world.head_nurse,
        )
        # UPDATE must be blocked by USING/WITH CHECK (0 rows updated or privilege error)
        cur = conn.execute(
            "UPDATE hospital_shift_template SET display_name = '篡改' WHERE id = %s", (tmpl_a,)
        )
        assert cur.rowcount == 0
        # Non-nursing_dept calling SECURITY DEFINER sync function is rejected
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "SELECT * FROM sync_hospital_shift_template_to_wards(%s, %s)",
                (tmpl_a, [world.ward]),
            )
        conn.rollback()

    # rule_governance_switch: head_nurse sees tenant + own ward, can update own ward only
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=world.tenant,
            read_ward_ids=[world.ward],
            write_ward_ids=[world.ward],
            actor_role="head_nurse",
            actor_user_id=world.head_nurse,
        )
        seen = {r[0] for r in conn.execute("SELECT id FROM rule_governance_switch").fetchall()}
        assert seen == {gov_tenant, gov_ward}
        # Cannot insert tenant-level governance row as head_nurse
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO rule_governance_switch (id, tenant_id, scope_level, scope_id) "
                "VALUES (%s, %s, 'ward', %s)",
                (uuid.uuid4(), world.tenant, world.sibling_ward),
            )
        conn.rollback()
        _set_gucs(
            conn,
            tenant_id=world.tenant,
            read_ward_ids=[world.ward],
            write_ward_ids=[world.ward],
            actor_role="head_nurse",
            actor_user_id=world.head_nurse,
        )
        # Can update own ward governance row
        cur = conn.execute(
            "UPDATE rule_governance_switch SET mentor_capacity = 3 WHERE id = %s", (gov_ward,)
        )
        assert cur.rowcount == 1
        # Cannot update tenant governance row
        cur = conn.execute(
            "UPDATE rule_governance_switch SET mentor_capacity = 4 WHERE id = %s", (gov_tenant,)
        )
        assert cur.rowcount == 0
        conn.rollback()

    # scheduler_specialist cannot write rule_governance_switch even for writable ward
    with psycopg.connect(app_dsn) as conn:
        _set_gucs(
            conn,
            tenant_id=world.tenant,
            read_ward_ids=[world.ward],
            write_ward_ids=[world.ward],
            actor_role="scheduler_specialist",
            actor_user_id=spec_id,
        )
        cur = conn.execute(
            "UPDATE rule_governance_switch SET mentor_capacity = 5 WHERE id = %s", (gov_ward,)
        )
        assert cur.rowcount == 0


def test_0014_clean_downgrade_to_0013(isolated_0014_db: tuple[str, str, str]) -> None:
    """AC-05: clean 0014 DB downgrades to 0013 without error."""
    url, dsn, _app_dsn = isolated_0014_db
    command.downgrade(migrate.config(url), "0013")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0013",)
        assert conn.execute("SELECT to_regclass('public.hospital_shift_template')").fetchone() == (
            None,
        )
        assert conn.execute("SELECT to_regclass('public.rule_governance_switch')").fetchone() == (
            None,
        )


@pytest.mark.parametrize(
    "kind",
    ["template", "governance", "shift_is_night", "shift_perf_false", "shift_summer", "shift_note"],
)
def test_0014_stateful_downgrade_refused(isolated_0014_db: tuple[str, str, str], kind: str) -> None:
    """AC-05: any real 2A data blocks 0014->0013 downgrade and preserves data."""
    url, dsn, _app_dsn = isolated_0014_db
    with psycopg.connect(dsn, autocommit=True) as conn:
        t = admin.create_tenant(conn, "合成2A降级医院")
        w = admin.create_ward(conn, t, "W1", "合成病区")
        if kind == "template":
            conn.execute(
                "INSERT INTO hospital_shift_template (id, tenant_id, code, display_name, state) "
                "VALUES (%s, %s, 'D', '白班', 'work')",
                (uuid.uuid4(), t),
            )
        elif kind == "governance":
            conn.execute(
                "INSERT INTO rule_governance_switch (id, tenant_id, scope_level, scope_id) "
                "VALUES (%s, %s, 'tenant', %s)",
                (uuid.uuid4(), t, t),
            )
        elif kind == "shift_is_night":
            conn.execute(
                "INSERT INTO shift_type "
                "(id, tenant_id, ward_id, code, display_name, color, state, is_night) "
                "VALUES (%s, %s, %s, 'N', '夜班', '#4096ff', 'work', true)",
                (uuid.uuid4(), t, w),
            )
        elif kind == "shift_perf_false":
            conn.execute(
                "INSERT INTO shift_type "
                "(id, tenant_id, ward_id, code, display_name, color, state, perf_eligible) "
                "VALUES (%s, %s, %s, 'OFF', '休', '#8c8c8c', 'rest', false)",
                (uuid.uuid4(), t, w),
            )
        elif kind == "shift_summer":
            conn.execute(
                "INSERT INTO shift_type "
                "(id, tenant_id, ward_id, code, display_name, color, state, summer_segments) "
                "VALUES (%s, %s, %s, 'D', '白班', '#4096ff', 'work', %s)",
                (uuid.uuid4(), t, w, Jsonb([{"start": "07:30", "end": "15:30", "day_offset": 0}])),
            )
        elif kind == "shift_note":
            conn.execute(
                "INSERT INTO shift_type "
                "(id, tenant_id, ward_id, code, display_name, color, state, note) "
                "VALUES (%s, %s, %s, 'D', '白班', '#4096ff', 'work', '备注')",
                (uuid.uuid4(), t, w),
            )

    with pytest.raises(DBAPIError):
        command.downgrade(migrate.config(url), "0013")

    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0014",)


# -- AC-01: Hospital shift template CRUD, winter/summer, perf guard, role guards -------------


def test_hospital_shift_template_crud_validation_and_role_guards(
    client: TestClient, owner: psycopg.Connection, world: World, head: Api, nurse: Api
) -> None:
    """AC-01: nursing_dept CRUD, winter/summer MM-DD checks, perf baseline, role & tenant guards."""
    roles = _seed_roles(owner, world)
    nursing = Api(client, roles["nursing"][1])
    spec = Api(client, roles["spec"][1])
    foreign_nursing = Api(client, roles["foreign_nursing"][1])

    # Create template as nursing_dept
    created_resp = nursing.post("/hospital-shift-templates", _day_template())
    assert created_resp.status_code == 201, created_resp.text
    created = created_resp.json()
    assert created["code"] == "TMPL_D"
    assert created["version"] == 1
    assert created["summer_segments"] == [{"start": "07:30", "end": "15:30", "day_offset": 0}]
    assert created["perf_eligible"] is True
    assert created["perf_group"] == "临床白班"
    assert created["overtime_eligible"] is True

    # Audit recorded
    audit_actions = [
        r[0]
        for r in owner.execute(
            "SELECT action FROM audit_event WHERE tenant_id = %s ORDER BY id",
            (world.tenant,),
        ).fetchall()
    ]
    assert "hospital_shift_template.create" in audit_actions

    # Invalid winter_summer_schedule MM-DD or enabled=True without summer_segments -> 422
    for bad_ws in (
        {"enabled": True, "summer_start_mmdd": "13-45", "summer_end_mmdd": "09-30"},
        {"enabled": True, "summer_start_mmdd": "02-30", "summer_end_mmdd": "09-30"},
        {"enabled": True, "summer_start_mmdd": "02-29", "summer_end_mmdd": "09-30"},
    ):
        assert_problem(
            nursing.post(
                "/hospital-shift-templates",
                _day_template(code=f"BAD_{uuid.uuid4().hex[:4]}", winter_summer_schedule=bad_ws),
            ),
            422,
            "VALIDATION_FAILED",
        )
    assert_problem(
        nursing.post(
            "/hospital-shift-templates",
            _day_template(code="NO_SUM", summer_segments=None),
        ),
        422,
        "VALIDATION_FAILED",
    )
    assert_problem(
        nursing.post(
            "/hospital-shift-templates",
            _day_template(code="EMPTY_SUM", summer_segments=[]),
        ),
        422,
        "VALIDATION_FAILED",
    )

    # Perf baseline: rest/leave/off/training/public_holiday with perf_eligible=True -> 422
    for bad_perf in (
        {
            "code": "P_REST",
            "display_name": "休",
            "state": "rest",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["off"],
            "perf_eligible": True,
        },
        {
            "code": "P_LEAVE",
            "display_name": "年假",
            "state": "leave",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["leave"],
            "perf_eligible": True,
        },
        _day_template(code="P_TRAIN", tags=["training"], perf_eligible=True),
        _day_template(code="P_PUB", tags=["public_holiday"], perf_eligible=True),
    ):
        body = assert_problem(
            nursing.post("/hospital-shift-templates", bad_perf), 422, "VALIDATION_FAILED"
        )
        assert any(e["path"] == "perf_eligible" for e in body["errors"]), body

    # Rest/training with perf_eligible omitted defaults to False
    off_resp = nursing.post(
        "/hospital-shift-templates",
        {
            "code": "TMPL_OFF",
            "display_name": "标准休",
            "state": "rest",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["off"],
        },
    )
    assert off_resp.status_code == 201, off_resp.text
    assert off_resp.json()["perf_eligible"] is False

    # Role guards: nurse cannot even GET; head_nurse / specialist can GET but cannot write
    assert_problem(nurse.get("/hospital-shift-templates"), 403, "ROLE_FORBIDDEN")
    assert head.get("/hospital-shift-templates").status_code == 200
    assert spec.get("/hospital-shift-templates").status_code == 200
    for non_nd in (head, spec, nurse):
        assert_problem(
            non_nd.post("/hospital-shift-templates", _day_template(code="FORB")),
            403,
            "ROLE_FORBIDDEN",
        )
        assert_problem(
            non_nd.patch(
                f"/hospital-shift-templates/{created['id']}",
                {"expected_version": 1, "display_name": "改名"},
            ),
            403,
            "ROLE_FORBIDDEN",
        )
        assert_problem(
            non_nd.post(f"/hospital-shift-templates/{created['id']}/sync", {}),
            403,
            "ROLE_FORBIDDEN",
        )
        assert_problem(
            non_nd.post(
                f"/hospital-shift-templates/{created['id']}/archive",
                {"expected_version": 1},
            ),
            403,
            "ROLE_FORBIDDEN",
        )

    # Cross-tenant isolation
    assert foreign_nursing.get("/hospital-shift-templates").json() == []

    # Version conflict & archive
    assert_problem(
        nursing.patch(
            f"/hospital-shift-templates/{created['id']}",
            {"expected_version": 99, "display_name": "冲突"},
        ),
        409,
        "VERSION_CONFLICT",
    )
    arch = nursing.post(
        f"/hospital-shift-templates/{created['id']}/archive", {"expected_version": 1}
    )
    assert arch.status_code == 200 and arch.json()["archived"] is True
    active_codes = [t["code"] for t in nursing.get("/hospital-shift-templates").json()]
    assert "TMPL_D" not in active_codes
    all_codes = [
        t["code"] for t in nursing.get("/hospital-shift-templates?include_archived=true").json()
    ]
    assert "TMPL_D" in all_codes


# -- AC-02: Controlled sync, ward lock guard, private shift freedom, nurse masking -----------


def test_template_sync_rules_guard_and_ward_lock_guard(
    client: TestClient, owner: psycopg.Connection, world: World, head: Api, nurse: Api
) -> None:
    """AC-02: default nursing_dept syncs via SECURITY DEFINER; ward locked fields -> 403."""
    roles = _seed_roles(owner, world)
    nursing = Api(client, roles["nursing"][1])
    spec = Api(client, roles["spec"][1])

    # Create private shift "PRIV" in ward first
    priv_resp = head.post(
        f"/wards/{world.ward}/shift-types",
        {
            "code": "PRIV",
            "display_name": "病区自建班",
            "state": "work",
            "segments": [{"start": "09:00", "end": "17:00"}],
            "paid_minutes": 480,
            "tags": ["day"],
        },
    )
    assert priv_resp.status_code == 201, priv_resp.text
    priv = priv_resp.json()
    assert priv["template_id"] is None and priv["locked_fields"] == []

    # Private shift also enforces perf_eligible=False for leave/rest/training
    assert_problem(
        head.post(
            f"/wards/{world.ward}/shift-types",
            {
                "code": "PRIV_TR",
                "display_name": "外出培训",
                "state": "work",
                "segments": [{"start": "08:00", "end": "16:00"}],
                "paid_minutes": 480,
                "tags": ["training"],
                "perf_eligible": True,
            },
        ),
        422,
        "VALIDATION_FAILED",
    )

    # Create template with colliding code "PRIV" -> sync must return 409 SHIFT_CODE_CONFLICT
    colliding = nursing.post(
        "/hospital-shift-templates", _day_template(code="PRIV", display_name="冲突模板")
    ).json()
    assert_problem(
        nursing.post(
            f"/hospital-shift-templates/{colliding['id']}/sync",
            {"ward_ids": [str(world.ward)]},
        ),
        409,
        "SHIFT_CODE_CONFLICT",
    )

    # Create template "TMPL_D" and sync to ward (nursing_dept has empty write_ward_ids!)
    tmpl = nursing.post("/hospital-shift-templates", _day_template()).json()
    before_cv = head.get(f"/wards/{world.ward}").json()["config_version"]
    sync_resp = nursing.post(
        f"/hospital-shift-templates/{tmpl['id']}/sync",
        {"ward_ids": [str(world.ward)]},
    )
    assert sync_resp.status_code == 200, sync_resp.text
    assert sync_resp.json() == {
        "synced_ward_ids": [str(world.ward)],
        "created_count": 1,
        "updated_count": 0,
    }
    after_cv = head.get(f"/wards/{world.ward}").json()["config_version"]
    assert after_cv == before_cv + 1

    # Inspect ward shift-types as head_nurse vs nurse
    head_shifts = {s["code"]: s for s in head.get(f"/wards/{world.ward}/shift-types").json()}
    synced = head_shifts["TMPL_D"]
    assert synced["template_id"] == tmpl["id"]
    assert synced["template_version"] == 1
    assert set(synced["locked_fields"]) >= {
        "state",
        "segments",
        "summer_segments",
        "winter_summer_schedule",
        "paid_minutes",
        "tags",
        "is_night",
        "night_allowance_eligible",
        "overtime_eligible",
        "perf_eligible",
        "perf_group",
    }
    assert synced["perf_group"] == "临床白班"

    nurse_shifts = {s["code"]: s for s in nurse.get(f"/wards/{world.ward}/shift-types").json()}
    nurse_d = nurse_shifts["TMPL_D"]
    assert nurse_d["paid_minutes"] == 480
    for secret in ("night_allowance_eligible", "overtime_eligible", "perf_eligible", "perf_group"):
        assert secret not in nurse_d

    # Ward head_nurse & specialist can edit display_name, color, note, sort_order
    ok_patch = head.patch(
        f"/wards/{world.ward}/shift-types/{synced['id']}",
        {
            "expected_version": synced["version"],
            "display_name": "心内白班",
            "color": "#52c41a",
            "note": "科室自定义备注",
            "sort_order": 5,
        },
    )
    assert ok_patch.status_code == 200, ok_patch.text
    assert ok_patch.json()["display_name"] == "心内白班"
    assert ok_patch.json()["note"] == "科室自定义备注"
    cur_ver = ok_patch.json()["version"]

    # Attempting to edit any locked field (even same value) -> 403 TEMPLATE_FIELD_LOCKED
    for actor in (head, spec):
        locked_resp = actor.patch(
            f"/wards/{world.ward}/shift-types/{synced['id']}",
            {"expected_version": cur_ver, "paid_minutes": 480, "perf_group": "临床白班"},
        )
        body = assert_problem(locked_resp, 403, "TEMPLATE_FIELD_LOCKED")
        locked_paths = {e["path"] for e in body["errors"]}
        assert {"paid_minutes", "perf_group"} <= locked_paths

    # Attempting to archive a template shift from ward -> 403 TEMPLATE_FIELD_LOCKED
    assert_problem(
        head.post(
            f"/wards/{world.ward}/shift-types/{synced['id']}/archive",
            {"expected_version": cur_ver},
        ),
        403,
        "TEMPLATE_FIELD_LOCKED",
    )

    # Private shift can still be freely edited and archived
    assert (
        head.patch(
            f"/wards/{world.ward}/shift-types/{priv['id']}",
            {"expected_version": priv["version"], "paid_minutes": 420},
        ).status_code
        == 200
    )
    assert (
        head.post(
            f"/wards/{world.ward}/shift-types/{priv['id']}/archive",
            {"expected_version": priv["version"] + 1},
        ).status_code
        == 200
    )

    # Rule integrity check on template sync: add a ward rule referencing TMPL_D with tag "day"
    rs_resp = head.put(
        f"/wards/{world.ward}/rule-set",
        {
            "expected_version": 0,
            "rules": [
                {
                    "rule": {
                        "id": "cov-day",
                        "template": "T02",
                        "business_label": "白班人数",
                        "params": {"shifts": {"tags_any": ["day"]}, "min": 1},
                    },
                    "meta": {},
                }
            ],
        },
    )
    assert rs_resp.status_code == 201, rs_resp.text

    # Patching template to state='rest' breaks T02 coverage rule -> 409 RULES_WOULD_BREAK & rollback
    break_resp = nursing.patch(
        f"/hospital-shift-templates/{tmpl['id']}",
        {
            "expected_version": 1,
            "state": "rest",
            "segments": [],
            "summer_segments": None,
            "winter_summer_schedule": {"enabled": False},
            "paid_minutes": 0,
            "tags": ["off"],
            "perf_eligible": False,
            "sync_wards": True,
        },
    )
    assert_problem(break_resp, 409, "RULES_WOULD_BREAK")

    # Verify atomic rollback: template still version 1 & state='work', ward shift untouched
    tmpl_after = [
        t for t in nursing.get("/hospital-shift-templates").json() if t["id"] == tmpl["id"]
    ][0]
    assert tmpl_after["version"] == 1 and tmpl_after["state"] == "work"
    ward_after = {s["code"]: s for s in head.get(f"/wards/{world.ward}/shift-types").json()}[
        "TMPL_D"
    ]
    assert ward_after["state"] == "work" and ward_after["display_name"] == "心内白班"


# -- AC-03: Effective boundary (unpublished draft & summer vs published history & stats) -----


def test_template_update_boundary_summer_freeze_and_published_history(
    client: TestClient, owner: psycopg.Connection, world: World, head: Api, app_dsn: str
) -> None:
    """AC-03: v2 sync updates drafts & summer snapshots/freezes, never mutates published P1."""
    roles = _seed_roles(owner, world)
    nursing = Api(client, roles["nursing"][1])

    # Seed template D (v1) + OFF and sync to ward
    tmpl_d = nursing.post(
        "/hospital-shift-templates",
        _day_template(
            code="D",
            display_name="标准白班",
            segments=[{"start": "08:00", "end": "16:00"}],
            summer_segments=[{"start": "07:30", "end": "15:30"}],
            winter_summer_schedule={
                "enabled": True,
                "summer_start_mmdd": "05-01",
                "summer_end_mmdd": "09-30",
            },
            paid_minutes=480,
        ),
    ).json()
    tmpl_off = nursing.post(
        "/hospital-shift-templates",
        {
            "code": "休",
            "display_name": "休息",
            "state": "rest",
            "segments": [],
            "paid_minutes": 0,
            "tags": ["off"],
        },
    ).json()
    assert (
        nursing.post(
            f"/hospital-shift-templates/{tmpl_d['id']}/sync", {"ward_ids": [str(world.ward)]}
        ).status_code
        == 200
    )
    assert (
        nursing.post(
            f"/hospital-shift-templates/{tmpl_off['id']}/sync", {"ward_ids": [str(world.ward)]}
        ).status_code
        == 200
    )

    # Seed 2 staff members
    for idx in (1, 2):
        r = head.post(
            f"/wards/{world.ward}/staff",
            {"employee_no": f"E290{idx}", "name": f"合成护士{idx}", "labels": ["N2"]},
        )
        assert r.status_code == 201, r.text
    staff_codes = sorted(s["code"] for s in head.get(f"/wards/{world.ward}/staff").json())
    s1, s2 = staff_codes[0], staff_codes[1]

    # P1: winter period -> save manual roster & publish
    p1 = head.post(
        f"/wards/{world.ward}/periods",
        {"start_date": "2026-01-05", "end_date": "2026-01-11"},
    ).json()
    p1_cells = {
        s1: ["D", "D", "D", "D", "D", "休", "休"],
        s2: ["休", "休", "D", "D", "D", "D", "D"],
    }
    v1_resp = head.post(
        f"/wards/{world.ward}/periods/{p1['id']}/rosters",
        {"expected_version": 0, "cells": p1_cells},
    )
    assert v1_resp.status_code == 201, v1_resp.text
    pub_resp = head.post(
        f"/wards/{world.ward}/periods/{p1['id']}/publish",
        {"expected_version": 1},
    )
    assert pub_resp.status_code == 200, pub_resp.text

    p1_before = head.get(f"/wards/{world.ward}/periods/{p1['id']}/rosters/1").json()
    stats_before = head.get(f"/wards/{world.ward}/statistics?from=2026-01-05&to=2026-01-11").json()
    assert any(
        a["shift_code"] == "D"
        and a["shift_version"] == 1
        and a["paid_minutes"] == 480
        and a["segments"] == [{"start": "08:00", "end": "16:00", "day_offset": 0}]
        for a in p1_before["assignments"]
    )

    # P2: winter unpublished draft
    p2 = head.post(
        f"/wards/{world.ward}/periods",
        {"start_date": "2026-01-12", "end_date": "2026-01-18"},
    ).json()
    assert (
        head.post(
            f"/wards/{world.ward}/periods/{p2['id']}/rosters",
            {"expected_version": 0, "cells": p1_cells},
        ).status_code
        == 201
    )

    # P3: summer period
    p3 = head.post(
        f"/wards/{world.ward}/periods",
        {"start_date": "2026-07-06", "end_date": "2026-07-12"},
    ).json()

    # Nursing dept updates template D to v2 and syncs
    cv_before = head.get(f"/wards/{world.ward}").json()["config_version"]
    upd_resp = nursing.patch(
        f"/hospital-shift-templates/{tmpl_d['id']}",
        {
            "expected_version": 1,
            "segments": [{"start": "08:30", "end": "16:30"}],
            "summer_segments": [{"start": "07:00", "end": "15:00"}],
            "paid_minutes": 510,
            "sync_wards": True,
        },
    )
    assert upd_resp.status_code == 200, upd_resp.text
    assert head.get(f"/wards/{world.ward}").json()["config_version"] == cv_before + 1

    # (1) P2 unpublished draft is stale; re-validate & new snapshot use v2 winter segments + 510m
    p2_v1 = head.get(f"/wards/{world.ward}/periods/{p2['id']}/rosters/1").json()
    assert p2_v1["stale"] is True
    val_p2 = head.post(
        f"/wards/{world.ward}/periods/{p2['id']}/rosters/validate",
        {"base_version": 1, "cells": p1_cells},
    )
    assert val_p2.status_code == 200, val_p2.text
    with connect_dicts(app_dsn) as conn, conn.transaction():
        _set_gucs(
            conn,
            tenant_id=world.tenant,
            read_ward_ids=[world.ward],
            actor_role="head_nurse",
            actor_user_id=world.head_nurse,
        )
        p2_row = conn.execute(
            "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p2["id"]),)
        ).fetchone()
        p3_row = conn.execute(
            "SELECT * FROM schedule_period WHERE id = %s", (uuid.UUID(p3["id"]),)
        ).fetchone()
        assert p2_row is not None and p3_row is not None
        snap_p2 = build_snapshot(conn, world.ward, p2_row)
        snap_p3 = build_snapshot(conn, world.ward, p3_row)

    snap_p2_d = {s["code"]: s for s in snap_p2.problem["shift_types"]}["D"]
    assert snap_p2_d["segments"] == [{"start": "08:30", "end": "16:30", "day_offset": 0}]
    assert snap_p2_d["paid_minutes"] == 510

    # (2) P3 summer period: snapshot AND manual save frozen assignments both use summer_segments
    snap_p3_d = {s["code"]: s for s in snap_p3.problem["shift_types"]}["D"]
    assert snap_p3_d["segments"] == [{"start": "07:00", "end": "15:00", "day_offset": 0}]
    assert snap_p3_d["paid_minutes"] == 510

    p3_save = head.post(
        f"/wards/{world.ward}/periods/{p3['id']}/rosters",
        {"expected_version": 0, "cells": p1_cells},
    )
    assert p3_save.status_code == 201, p3_save.text
    p3_roster = head.get(f"/wards/{world.ward}/periods/{p3['id']}/rosters/1").json()
    p3_d_assigns = [a for a in p3_roster["assignments"] if a["shift_code"] == "D"]
    assert p3_d_assigns
    assert all(
        a["segments"] == [{"start": "07:00", "end": "15:00", "day_offset": 0}]
        and a["paid_minutes"] == 510
        and a["shift_version"] == 2
        for a in p3_d_assigns
    )

    # (3) P1 published history & statistics are completely unchanged by v2
    p1_after = head.get(f"/wards/{world.ward}/periods/{p1['id']}/rosters/1").json()
    stats_after = head.get(f"/wards/{world.ward}/statistics?from=2026-01-05&to=2026-01-11").json()
    assert p1_after["assignments"] == p1_before["assignments"]
    assert stats_after == stats_before


# -- AC-04: Rule governance switches, multi-campus inheritance, RBAC, redaction, audit -------


def test_rule_governance_defaults_bounds_and_soft_objective_order(
    client: TestClient, owner: psycopg.Connection, world: World, head: Api, nurse: Api
) -> None:
    """AC-04: soft objective order, 9 defaults, 5 parameter bounds, delegatable guard, OCC."""
    roles = _seed_roles(owner, world)
    nursing = Api(client, roles["nursing"][1])
    dept_head = Api(client, roles["dept_head"][1])
    spec = Api(client, roles["spec"][1])

    # Fixed soft objective order is readable by all authenticated roles and immutable
    expected_order = [
        {"rank": 1, "key": "department_load_balance", "label": "大科内各病区负荷均衡"},
        {"rank": 2, "key": "cross_period_fairness", "label": "跨周期公平（夜班/周末/节假日）"},
        {"rank": 3, "key": "personal_preferences", "label": "个人意愿满足"},
    ]
    for actor in (nurse, head, nursing, spec, dept_head):
        order_resp = actor.get("/rule-governance/soft-objective-order")
        assert order_resp.status_code == 200, order_resp.text
        order_body = order_resp.json()
        assert order_body["immutable"] is True
        assert order_body["soft_objective_order"] == expected_order

    assert_problem(
        nursing.put("/rule-governance/soft-objective-order", {"order": []}),
        405,
        "METHOD_NOT_ALLOWED",
    )
    assert_problem(
        nursing.post("/rule-governance/soft-objective-order", {"order": []}),
        405,
        "METHOD_NOT_ALLOWED",
    )

    # Default effective governance before any rows exist
    gov_resp = nursing.get(f"/wards/{world.ward}/rule-governance")
    assert gov_resp.status_code == 200, gov_resp.text
    gov = gov_resp.json()
    assert gov["ward_overridable_keys"] == []
    assert gov["ward_record_version"] == 0
    assert gov["can_edit_ward_governance"] is True
    assert gov["soft_objective_order"] == expected_order
    expected_defaults = {
        "pregnancy_prohibition_enabled": True,
        "independent_duty_check_enabled": True,
        "department_load_balance_enabled": True,
        "emergency_tier2_tier3_enabled": False,
        "night_interval_hours": 48,
        "monthly_night_max": 8,
        "daily_work_minutes_max": 720,
        "consecutive_night_max": 3,
        "mentor_capacity": 2,
    }
    assert set(gov["effective"]) == set(expected_defaults)
    for k, val in expected_defaults.items():
        assert gov["effective"][k]["value"] == val
        assert gov["effective"][k]["source_level"] == "default"
        assert gov["effective"][k]["locked_for_ward"] is True

    # Head nurse, dept_head_nurse, specialist cannot edit when whitelist is empty
    assert head.get(f"/wards/{world.ward}/rule-governance").json()["can_edit_ward_governance"] is (
        False
    )
    assert (
        dept_head.get(f"/wards/{world.ward}/rule-governance").json()["can_edit_ward_governance"]
        is False
    )
    assert (
        spec.get(f"/wards/{world.ward}/rule-governance").json()["can_edit_ward_governance"] is False
    )

    # Missing Idempotency-Key -> 400
    assert_problem(
        nursing.put(
            f"/rule-governance/scopes/tenant/{world.tenant}",
            {"expected_version": 0, "night_interval_hours": 36},
            key=None,
        ),
        400,
        "IDEMPOTENCY_KEY_REQUIRED",
    )

    # Parameter bounds validation (all 5 numeric params out of range -> 422)
    invalid_bounds = [
        {"night_interval_hours": 11},
        {"night_interval_hours": 97},
        {"monthly_night_max": 0},
        {"monthly_night_max": 32},
        {"daily_work_minutes_max": 239},
        {"daily_work_minutes_max": 1441},
        {"consecutive_night_max": 0},
        {"consecutive_night_max": 8},
        {"mentor_capacity": 0},
        {"mentor_capacity": 6},
    ]
    for bad in invalid_bounds:
        assert_problem(
            nursing.put(
                f"/rule-governance/scopes/tenant/{world.tenant}",
                {"expected_version": 0, **bad},
            ),
            422,
            "VALIDATION_FAILED",
        )

    # 3 hard safety switches can NEVER be added to ward_overridable_keys -> 422
    for forbidden_key in (
        "pregnancy_prohibition_enabled",
        "independent_duty_check_enabled",
        "emergency_tier2_tier3_enabled",
        "unknown_switch_key",
    ):
        assert_problem(
            nursing.put(
                f"/rule-governance/scopes/tenant/{world.tenant}",
                {"expected_version": 0, "ward_overridable_keys": [forbidden_key]},
            ),
            422,
            "VALIDATION_FAILED",
        )

    # Valid boundary min values + all 4 hard switches -> 200
    r_min = nursing.put(
        f"/rule-governance/scopes/tenant/{world.tenant}",
        {
            "expected_version": 0,
            "pregnancy_prohibition_enabled": False,
            "independent_duty_check_enabled": False,
            "department_load_balance_enabled": False,
            "emergency_tier2_tier3_enabled": True,
            "night_interval_hours": 12,
            "monthly_night_max": 1,
            "daily_work_minutes_max": 240,
            "consecutive_night_max": 1,
            "mentor_capacity": 1,
        },
    )
    assert r_min.status_code == 200, r_min.text
    assert r_min.json()["version"] == 1

    # Stale expected_version -> 409 VERSION_CONFLICT
    conflict = assert_problem(
        nursing.put(
            f"/rule-governance/scopes/tenant/{world.tenant}",
            {"expected_version": 0, "night_interval_hours": 96},
        ),
        409,
        "VERSION_CONFLICT",
    )
    assert conflict["current_version"] == 1

    # Valid boundary max values -> 200
    r_max = nursing.put(
        f"/rule-governance/scopes/tenant/{world.tenant}",
        {
            "expected_version": 1,
            "night_interval_hours": 96,
            "monthly_night_max": 31,
            "daily_work_minutes_max": 1440,
            "consecutive_night_max": 7,
            "mentor_capacity": 5,
        },
    )
    assert r_max.status_code == 200, r_max.text
    assert r_max.json()["version"] == 2
    assert r_max.json()["values"]["night_interval_hours"] == 96
    assert r_max.json()["values"]["mentor_capacity"] == 5


def test_rule_governance_multi_campus_deterministic_inheritance_and_audit(
    client: TestClient, owner: psycopg.Connection, world: World
) -> None:
    """AC-04: deterministic chain tenant -> other campuses -> primary campus -> dept -> ward."""
    # Create two campuses with deterministic UUID ordering so primary campus has the SMALLER UUID.
    # This proves department.campus_id wins over non-primary campuses regardless of UUID sort order.
    c1 = admin.create_site(owner, world.tenant, "C_MAIN", "主院区")
    c2 = admin.create_site(owner, world.tenant, "C_SUB", "东院区")
    primary_campus, other_campus = (c1, c2) if c1 < c2 else (c2, c1)

    dept = admin.create_department(
        owner, world.tenant, "DEPT_CARDIO", "心内大科", campus_id=primary_campus
    )
    multi_ward = admin.create_ward(
        owner,
        world.tenant,
        "W_MULTI",
        "多院区病区",
        site_ids=[primary_campus, other_campus],
        department_id=dept,
    )
    nursing_id = admin.create_user(owner, world.tenant, "合成护理部", "nursing_dept")
    nursing = Api(client, admin.issue_token(owner, nursing_id))

    # 1. Tenant level
    assert (
        nursing.put(
            f"/rule-governance/scopes/tenant/{world.tenant}",
            {
                "expected_version": 0,
                "night_interval_hours": 36,
                "monthly_night_max": 10,
                "daily_work_minutes_max": 660,
                "pregnancy_prohibition_enabled": False,
                "ward_overridable_keys": ["night_interval_hours", "mentor_capacity"],
            },
        ).status_code
        == 200
    )

    # 2. Non-primary campus (larger UUID): sets monthly_night_max=9 & consecutive_night_max=4,
    #    does NOT pass ward_overridable_keys (must preserve tenant's whitelist).
    assert (
        nursing.put(
            f"/rule-governance/scopes/campus/{other_campus}",
            {
                "expected_version": 0,
                "monthly_night_max": 9,
                "consecutive_night_max": 4,
            },
        ).status_code
        == 200
    )

    # 3. Primary campus (smaller UUID, department.campus_id): sets monthly_night_max=7
    assert (
        nursing.put(
            f"/rule-governance/scopes/campus/{primary_campus}",
            {
                "expected_version": 0,
                "monthly_night_max": 7,
            },
        ).status_code
        == 200
    )

    # 4. Department level: sets daily_work_minutes_max=600
    assert (
        nursing.put(
            f"/rule-governance/scopes/department/{dept}",
            {
                "expected_version": 0,
                "daily_work_minutes_max": 600,
            },
        ).status_code
        == 200
    )

    # 5. Ward level: sets night_interval_hours=24
    assert (
        nursing.put(
            f"/rule-governance/scopes/ward/{multi_ward}",
            {
                "expected_version": 0,
                "night_interval_hours": 24,
            },
        ).status_code
        == 200
    )

    # Verify effective resolution on multi_ward
    eff_resp = nursing.get(f"/wards/{multi_ward}/rule-governance")
    assert eff_resp.status_code == 200, eff_resp.text
    body = eff_resp.json()
    eff = body["effective"]

    assert eff["night_interval_hours"]["value"] == 24
    assert eff["night_interval_hours"]["source_level"] == "ward"
    assert eff["night_interval_hours"]["source_scope_id"] == str(multi_ward)
    assert eff["night_interval_hours"]["locked_for_ward"] is False

    assert eff["daily_work_minutes_max"]["value"] == 600
    assert eff["daily_work_minutes_max"]["source_level"] == "department"
    assert eff["daily_work_minutes_max"]["source_scope_id"] == str(dept)
    assert eff["daily_work_minutes_max"]["locked_for_ward"] is True

    # Primary campus deterministically wins over other_campus (even when primary < other)
    assert eff["monthly_night_max"]["value"] == 7
    assert eff["monthly_night_max"]["source_level"] == "campus"
    assert eff["monthly_night_max"]["source_scope_id"] == str(primary_campus)

    assert eff["consecutive_night_max"]["value"] == 4
    assert eff["consecutive_night_max"]["source_level"] == "campus"
    assert eff["consecutive_night_max"]["source_scope_id"] == str(other_campus)

    assert eff["pregnancy_prohibition_enabled"]["value"] is False
    assert eff["pregnancy_prohibition_enabled"]["source_level"] == "tenant"
    assert eff["pregnancy_prohibition_enabled"]["locked_for_ward"] is True

    assert eff["independent_duty_check_enabled"]["value"] is True
    assert eff["independent_duty_check_enabled"]["source_level"] == "default"
    assert eff["independent_duty_check_enabled"]["source_scope_id"] is None

    assert body["ward_overridable_keys"] == ["mentor_capacity", "night_interval_hours"]
    assert body["ward_record_version"] == 1

    # Clearing ward override (setting to null) falls back to tenant value
    clear_resp = nursing.put(
        f"/rule-governance/scopes/ward/{multi_ward}",
        {"expected_version": 1, "night_interval_hours": None},
    )
    assert clear_resp.status_code == 200, clear_resp.text
    after_clear = nursing.get(f"/wards/{multi_ward}/rule-governance").json()
    assert after_clear["effective"]["night_interval_hours"]["value"] == 36
    assert after_clear["effective"]["night_interval_hours"]["source_level"] == "tenant"

    # Verify audit_event recorded for every write with before/after diff
    audits = owner.execute(
        "SELECT action, target_type, ward_id, detail FROM audit_event "
        "WHERE tenant_id = %s AND action = 'rule_governance.upsert' ORDER BY id",
        (world.tenant,),
    ).fetchall()
    assert len(audits) == 6
    assert audits[-1][2] == multi_ward
    assert audits[-1][3]["before"]["night_interval_hours"] == 24
    assert audits[-1][3]["after"]["night_interval_hours"] is None


def test_rule_governance_role_authorization_whitelist_and_nurse_redaction(
    client: TestClient, owner: psycopg.Connection, world: World, head: Api, nurse: Api
) -> None:
    """AC-04: RBAC, head_nurse whitelist enforcement, nurse redaction, and cross-scope 403."""
    roles = _seed_roles(owner, world)
    nursing = Api(client, roles["nursing"][1])
    dept_head = Api(client, roles["dept_head"][1])
    spec = Api(client, roles["spec"][1])
    foreign_nursing = Api(client, roles["foreign_nursing"][1])

    # Nursing dept enables whitelist on tenant
    assert (
        nursing.put(
            f"/rule-governance/scopes/tenant/{world.tenant}",
            {
                "expected_version": 0,
                "night_interval_hours": 36,
                "ward_overridable_keys": ["night_interval_hours", "mentor_capacity"],
            },
        ).status_code
        == 200
    )

    # head_nurse sees can_edit_ward_governance=True and unlocked whitelisted keys
    head_view = head.get(f"/wards/{world.ward}/rule-governance")
    assert head_view.status_code == 200, head_view.text
    hv = head_view.json()
    assert hv["can_edit_ward_governance"] is True
    assert hv["effective"]["night_interval_hours"]["locked_for_ward"] is False
    assert hv["effective"]["mentor_capacity"]["locked_for_ward"] is False
    assert hv["effective"]["monthly_night_max"]["locked_for_ward"] is True
    assert hv["effective"]["pregnancy_prohibition_enabled"]["locked_for_ward"] is True

    # head_nurse can update whitelisted keys on own ward
    hn_ok = head.put(
        f"/rule-governance/scopes/ward/{world.ward}",
        {"expected_version": 0, "night_interval_hours": 24, "mentor_capacity": 3},
    )
    assert hn_ok.status_code == 200, hn_ok.text
    assert hn_ok.json()["version"] == 1
    assert hn_ok.json()["values"]["night_interval_hours"] == 24
    assert hn_ok.json()["values"]["mentor_capacity"] == 3

    # head_nurse audit_event recorded with ward_id = world.ward
    hn_audit = owner.execute(
        "SELECT ward_id, detail FROM audit_event "
        "WHERE tenant_id = %s AND actor_user_id = %s AND action = 'rule_governance.upsert'",
        (world.tenant, world.head_nurse),
    ).fetchall()
    assert len(hn_audit) == 1
    assert hn_audit[0][0] == world.ward

    # head_nurse rejected with 403 GOVERNANCE_SWITCH_LOCKED on non-whitelisted key
    locked_err = assert_problem(
        head.put(
            f"/rule-governance/scopes/ward/{world.ward}",
            {"expected_version": 1, "monthly_night_max": 6, "pregnancy_prohibition_enabled": False},
        ),
        403,
        "GOVERNANCE_SWITCH_LOCKED",
    )
    assert sorted(e["path"] for e in locked_err["errors"]) == [
        "monthly_night_max",
        "pregnancy_prohibition_enabled",
    ]

    # head_nurse cannot modify ward_overridable_keys -> 403 ROLE_FORBIDDEN
    assert_problem(
        head.put(
            f"/rule-governance/scopes/ward/{world.ward}",
            {"expected_version": 1, "ward_overridable_keys": ["monthly_night_max"]},
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # head_nurse cannot write tenant/department/campus -> 403 ROLE_FORBIDDEN
    assert_problem(
        head.put(
            f"/rule-governance/scopes/tenant/{world.tenant}",
            {"expected_version": 1, "night_interval_hours": 24},
        ),
        403,
        "ROLE_FORBIDDEN",
    )

    # head_nurse cannot write or read sibling_ward -> 403 ORG_SCOPE_FORBIDDEN
    assert_problem(
        head.put(
            f"/rule-governance/scopes/ward/{world.sibling_ward}",
            {"expected_version": 0, "night_interval_hours": 24},
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        head.get(f"/rule-governance/scopes/ward/{world.sibling_ward}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )

    # scheduler_specialist, dept_head_nurse, nurse all rejected on PUT -> 403 ROLE_FORBIDDEN
    for forbidden_actor in (spec, dept_head, nurse):
        assert_problem(
            forbidden_actor.put(
                f"/rule-governance/scopes/ward/{world.ward}",
                {"expected_version": 1, "night_interval_hours": 30},
            ),
            403,
            "ROLE_FORBIDDEN",
        )

    # nurse read redaction: only scalar effective + soft_objective_order
    nurse_view = nurse.get(f"/wards/{world.ward}/rule-governance")
    assert nurse_view.status_code == 200, nurse_view.text
    nv = nurse_view.json()
    assert set(nv.keys()) == {"effective", "soft_objective_order"}
    assert nv["effective"]["night_interval_hours"] == 24
    assert nv["effective"]["mentor_capacity"] == 3
    assert nv["effective"]["pregnancy_prohibition_enabled"] is True
    assert "ward_overridable_keys" not in nv
    assert "ward_record_version" not in nv
    assert "can_edit_ward_governance" not in nv

    # nurse cross-ward -> 403 WARD_FORBIDDEN; nurse scope endpoint -> 403 ROLE_FORBIDDEN
    assert_problem(
        nurse.get(f"/wards/{world.sibling_ward}/rule-governance"),
        403,
        "WARD_FORBIDDEN",
    )
    assert_problem(
        nurse.get(f"/rule-governance/scopes/ward/{world.ward}"),
        403,
        "ROLE_FORBIDDEN",
    )
    assert_problem(
        nurse.get(f"/rule-governance/scopes/tenant/{world.tenant}"),
        403,
        "ROLE_FORBIDDEN",
    )

    # Cross-tenant isolation: foreign_nursing cannot read or write world.tenant / world.ward
    assert_problem(
        foreign_nursing.get(f"/rule-governance/scopes/tenant/{world.tenant}"),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
    assert_problem(
        foreign_nursing.put(
            f"/rule-governance/scopes/ward/{world.ward}",
            {"expected_version": 1, "night_interval_hours": 20},
        ),
        403,
        "ORG_SCOPE_FORBIDDEN",
    )
