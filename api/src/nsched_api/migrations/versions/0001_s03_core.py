"""S03 core schema: tenancy, identity, ward configuration, rule sets, audit, idempotency.

Row-level security on every business table (S03 AC-02); append-only rule set
versions and audit events (AC-03). See docs/specs/S03-business-service/plan.md.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

APP = "nsched_app"

# Tables without RLS: needed before the tenant is known (authentication).
IDENTITY_TABLES = ("tenant", "app_user", "user_ward", "api_token")

# Business tables under RLS, with the privileges the application role gets.
RLS_TABLES = {
    "site": "SELECT",
    "ward": "SELECT, UPDATE",
    "ward_site": "SELECT",
    "staff": "SELECT, INSERT, UPDATE",
    "shift_type": "SELECT, INSERT, UPDATE",
    "rule_set_version": "SELECT, INSERT",
    "audit_event": "SELECT, INSERT",
    "idempotency_record": "SELECT, INSERT, UPDATE",
}

SCHEMA = """
CREATE TABLE tenant (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE site (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    code text NOT NULL,
    name text NOT NULL,
    UNIQUE (tenant_id, code)
);

CREATE TABLE ward (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    code text NOT NULL,
    name text NOT NULL,
    timezone text NOT NULL DEFAULT 'Asia/Shanghai',
    config_version integer NOT NULL DEFAULT 0,
    rule_set_version integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, code)
);

CREATE TABLE ward_site (
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    site_id uuid NOT NULL REFERENCES site (id),
    PRIMARY KEY (ward_id, site_id)
);

CREATE TABLE app_user (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    display_name text NOT NULL,
    role text NOT NULL CHECK (role IN ('head_nurse', 'nurse')),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE user_ward (
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    user_id uuid NOT NULL REFERENCES app_user (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    PRIMARY KEY (user_id, ward_id)
);

CREATE TABLE api_token (
    token_hash text PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    user_id uuid NOT NULL REFERENCES app_user (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz,
    revoked_at timestamptz
);

CREATE TABLE staff (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    code text NOT NULL,
    employee_no text NOT NULL,
    name text NOT NULL,
    labels text[] NOT NULL DEFAULT '{}',
    pools text[] NOT NULL DEFAULT '{}',
    sites text[] NOT NULL DEFAULT '{}',
    employment_start date,
    employment_end date,
    target_minutes integer,
    long_absences jsonb NOT NULL DEFAULT '[]',
    version integer NOT NULL DEFAULT 1,
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- Codes are never reused, even after archiving: rosters and history refer to them.
CREATE UNIQUE INDEX staff_code ON staff (ward_id, code);
CREATE UNIQUE INDEX staff_employee_no_active ON staff (ward_id, employee_no)
    WHERE archived_at IS NULL;

CREATE TABLE shift_type (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    code text NOT NULL,
    display_name text NOT NULL,
    color text NOT NULL,
    state text NOT NULL,
    segments jsonb NOT NULL DEFAULT '[]',
    paid_minutes integer NOT NULL DEFAULT 0,
    tags text[] NOT NULL DEFAULT '{}',
    site text,
    counts_as_rest_day boolean,
    counts_as_work_day boolean,
    sort_order integer NOT NULL DEFAULT 0,
    version integer NOT NULL DEFAULT 1,
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX shift_type_code_active ON shift_type (ward_id, code)
    WHERE archived_at IS NULL;

CREATE TABLE rule_set_version (
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    version integer NOT NULL CHECK (version >= 1),
    rules jsonb NOT NULL,
    note text,
    created_by uuid NOT NULL REFERENCES app_user (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (ward_id, version)
);

CREATE TABLE audit_event (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid REFERENCES ward (id),
    actor_user_id uuid REFERENCES app_user (id),
    action text NOT NULL,
    target_type text NOT NULL,
    target_id text,
    detail jsonb NOT NULL DEFAULT '{}',
    trace_id text NOT NULL,
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_event_ward_at ON audit_event (ward_id, at DESC);

CREATE TABLE idempotency_record (
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    user_id uuid NOT NULL REFERENCES app_user (id),
    key text NOT NULL,
    request_hash text NOT NULL,
    status_code integer,
    body jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, key)
);
"""


def upgrade() -> None:
    op.execute(SCHEMA)
    for table in IDENTITY_TABLES:
        op.execute(f"GRANT SELECT ON {table} TO {APP}")
    for table, privileges in RLS_TABLES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            "WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )
        op.execute(f"GRANT {privileges} ON {table} TO {APP}")


def downgrade() -> None:
    for table in reversed([*IDENTITY_TABLES, *RLS_TABLES]):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
