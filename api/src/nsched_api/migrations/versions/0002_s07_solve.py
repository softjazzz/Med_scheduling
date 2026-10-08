"""S07: periods, requests, solve inputs, jobs, results, roster versions, job claiming.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

APP = "nsched_app"

RLS_TABLES = {
    "schedule_period": "SELECT, INSERT, UPDATE",
    "period_request": "SELECT, INSERT, UPDATE",
    "solve_input": "SELECT, INSERT",
    "solve_job": "SELECT, INSERT, UPDATE",
    "solve_result": "SELECT, INSERT",
    "roster_version": "SELECT, INSERT",
}

SCHEMA = """
CREATE TABLE schedule_period (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    start_date date NOT NULL,
    end_date date NOT NULL,
    holidays date[] NOT NULL DEFAULT '{}',
    roster_version integer NOT NULL DEFAULT 0,
    requests_version integer NOT NULL DEFAULT 0,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date >= start_date)
);
CREATE INDEX schedule_period_ward ON schedule_period (ward_id, start_date);

CREATE TABLE period_request (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    period_id uuid NOT NULL REFERENCES schedule_period (id),
    staff_id uuid NOT NULL REFERENCES staff (id),
    kind text NOT NULL CHECK (kind IN ('leave', 'wish')),
    start_date date NOT NULL,
    end_date date NOT NULL,
    wish_mode text CHECK (wish_mode IN ('prefer', 'avoid')),
    wish_target text CHECK (wish_target IN ('shifts', 'work', 'rest')),
    shift_codes text[] NOT NULL DEFAULT '{}',
    version integer NOT NULL DEFAULT 1,
    withdrawn_at timestamptz,
    created_by uuid NOT NULL REFERENCES app_user (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date >= start_date)
);
CREATE INDEX period_request_period ON period_request (period_id);

CREATE TABLE solve_input (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    period_id uuid NOT NULL REFERENCES schedule_period (id),
    fingerprint text NOT NULL,
    problem jsonb NOT NULL,
    rule_set_version integer NOT NULL,
    config_version integer NOT NULL,
    requests_version integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE solve_job (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    period_id uuid NOT NULL REFERENCES schedule_period (id),
    input_id uuid NOT NULL REFERENCES solve_input (id),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    options jsonb NOT NULL DEFAULT '{}',
    base_roster_version integer NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 2,
    lease_until timestamptz,
    worker_id text,
    cancel_requested boolean NOT NULL DEFAULT false,
    error text,
    requested_by uuid NOT NULL REFERENCES app_user (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz
);
CREATE UNIQUE INDEX solve_job_one_active ON solve_job (period_id)
    WHERE status IN ('queued', 'running');
CREATE INDEX solve_job_queue ON solve_job (created_at) WHERE status IN ('queued', 'running');

CREATE TABLE roster_version (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    period_id uuid NOT NULL REFERENCES schedule_period (id),
    version integer NOT NULL CHECK (version >= 1),
    source text NOT NULL CHECK (source IN ('solve', 'manual')),
    parent_version integer,
    cells jsonb NOT NULL,
    cell_sources jsonb NOT NULL DEFAULT '{}',
    locks jsonb NOT NULL DEFAULT '[]',
    input_id uuid REFERENCES solve_input (id),
    job_id uuid REFERENCES solve_job (id),
    rule_set_version integer NOT NULL,
    config_version integer NOT NULL,
    requests_version integer NOT NULL,
    hard_violations integer NOT NULL,
    publishable boolean NOT NULL,
    note text,
    created_by uuid REFERENCES app_user (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (period_id, version)
);

CREATE TABLE solve_result (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    job_id uuid NOT NULL UNIQUE REFERENCES solve_job (id),
    status text NOT NULL,
    publishable boolean NOT NULL,
    message text NOT NULL,
    stages jsonb NOT NULL DEFAULT '[]',
    measures jsonb NOT NULL DEFAULT '{}',
    diagnosis jsonb,
    stats jsonb NOT NULL DEFAULT '{}',
    roster_version integer,
    adopted boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Workers claim across tenants through this function only (S07 AC-08). It runs
-- as the owner (bypassing RLS) and returns just the job and tenant ids; the
-- worker then sets app.tenant_id and does everything else under RLS.
CREATE FUNCTION claim_solve_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    -- expired jobs out of attempts fail instead of being retried
    UPDATE solve_job j
       SET status = 'failed', finished_at = now(),
           error = '求解进程多次中断，作业已停止，请重新生成'
     WHERE j.status = 'running' AND j.lease_until < now() AND j.attempts >= j.max_attempts;

    RETURN QUERY
    UPDATE solve_job j
       SET status = 'running', worker_id = p_worker, attempts = j.attempts + 1,
           lease_until = now() + make_interval(secs => p_lease_seconds),
           started_at = coalesce(j.started_at, now())
     WHERE j.id = (
         SELECT c.id FROM solve_job c
          WHERE (c.status = 'queued' AND NOT c.cancel_requested)
             OR (c.status = 'running' AND c.lease_until < now() AND c.attempts < c.max_attempts)
          ORDER BY c.created_at
          FOR UPDATE SKIP LOCKED
          LIMIT 1)
    RETURNING j.id, j.tenant_id;
END;
$$;
REVOKE ALL ON FUNCTION claim_solve_job(text, integer) FROM PUBLIC;
"""


def upgrade() -> None:
    op.execute(SCHEMA)
    op.execute(f"GRANT EXECUTE ON FUNCTION claim_solve_job(text, integer) TO {APP}")
    for table, privileges in RLS_TABLES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            "WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )
        op.execute(f"GRANT {privileges} ON {table} TO {APP}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS claim_solve_job(text, integer)")
    for table in reversed(list(RLS_TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
