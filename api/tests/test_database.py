"""S03 AC-01, AC-02, AC-03, AC-28: schema, row-level security, append-only tables."""

from __future__ import annotations

import psycopg
import pytest
from conftest import DBNAME

from nsched_api import admin, migrate
from nsched_api.db import trusted
from nsched_api.pgcluster import OWNER_ROLE, LocalCluster


def test_migrations_run_on_an_empty_database(cluster: LocalCluster) -> None:
    """AC-01: a fresh database migrates from zero to head."""
    cluster.create_database("nsched_fresh")
    try:
        migrate.upgrade(cluster.url(OWNER_ROLE, "nsched_fresh"))
        with psycopg.connect(cluster.dsn(OWNER_ROLE, "nsched_fresh")) as conn:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        assert row is not None
    finally:
        cluster.drop_database("nsched_fresh")


def test_cluster_is_private_and_local(cluster: LocalCluster) -> None:
    """AC-28: own data directory, loopback only."""
    with psycopg.connect(cluster.dsn(OWNER_ROLE, DBNAME)) as conn:
        listen = conn.execute("SHOW listen_addresses").fetchone()
        port = conn.execute("SHOW port").fetchone()
    assert listen == ("127.0.0.1",)
    assert port == (str(cluster.port),)
    assert cluster.port != 5432


def _two_tenants(owner: psycopg.Connection):
    a = admin.create_tenant(owner, "医院甲")
    b = admin.create_tenant(owner, "医院乙")
    wa = admin.create_ward(owner, a, "W1", "心内科")
    wb = admin.create_ward(owner, b, "W1", "骨科")
    return a, b, wa, wb


def test_rls_hides_everything_without_tenant_and_other_tenants_rows(
    owner: psycopg.Connection, app_dsn: str
) -> None:
    """AC-02: fail-closed without tenant or read_ward_ids; isolates cross-tenant & cross-ward."""
    a, _b, wa, _wb = _two_tenants(owner)
    wa_other = admin.create_ward(owner, a, "W2", "外科")
    with psycopg.connect(app_dsn) as conn:
        assert conn.execute("SELECT count(*) FROM ward").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(a),))
        assert conn.execute("SELECT count(*) FROM ward").fetchone() == (0,)
        conn.execute("SELECT set_config('app.read_ward_ids', %s, true)", (str(wa),))
        rows = conn.execute("SELECT id FROM ward").fetchall()
        assert rows == [(wa,)]
        assert wa_other not in [r[0] for r in rows]


def test_rls_blocks_writes_into_another_tenant(owner: psycopg.Connection, app_dsn: str) -> None:
    """AC-02: WITH CHECK rejects rows of another tenant or ward outside write_ward_ids."""
    a, b, wa, wb = _two_tenants(owner)
    with psycopg.connect(app_dsn) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(a),))
        conn.execute("SELECT set_config('app.read_ward_ids', %s, true)", (str(wa),))
        conn.execute("SELECT set_config('app.write_ward_ids', %s, true)", (str(wa),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO staff (id, tenant_id, ward_id, code, employee_no, name) "
                "VALUES (gen_random_uuid(), %s, %s, 'S001', 'E1', 'x')",
                (b, wb),
            )


@pytest.mark.parametrize("table", ["rule_set_version", "audit_event"])
@pytest.mark.parametrize("statement", ["UPDATE {t} SET tenant_id = tenant_id", "DELETE FROM {t}"])
def test_append_only_tables(owner: psycopg.Connection, app_dsn: str, table: str, statement: str):
    """AC-03: the application role cannot update or delete."""
    a, _b, wa, _wb = _two_tenants(owner)
    with psycopg.connect(app_dsn) as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(a),))
        conn.execute("SELECT set_config('app.read_ward_ids', %s, true)", (str(wa),))
        conn.execute("SELECT set_config('app.write_ward_ids', %s, true)", (str(wa),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(trusted(statement.format(t=table)))
