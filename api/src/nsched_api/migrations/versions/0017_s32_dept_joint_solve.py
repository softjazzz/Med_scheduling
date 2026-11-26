"""S32 (3A): department joint solve, support wards, period lock, dual-layer RLS, and worker claims.

Revision ID: 0017
Revises: 0016
"""

from __future__ import annotations

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

SCHEMA_UP = """
CREATE FUNCTION app_write_department_ids() RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    SELECT app_uuid_list('app.write_department_ids');
$$;

ALTER TABLE ward
    ADD CONSTRAINT ward_tenant_dept_id_key UNIQUE (tenant_id, department_id, id);

CREATE TABLE staff_support_ward (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    department_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    home_ward_id uuid NOT NULL,
    support_ward_id uuid NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    CHECK (home_ward_id <> support_ward_id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, home_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, department_id, home_ward_id)
        REFERENCES ward (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, department_id, support_ward_id)
        REFERENCES ward (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX staff_support_ward_active_uniq
    ON staff_support_ward (tenant_id, staff_id, support_ward_id)
    WHERE revoked_at IS NULL;

CREATE INDEX staff_support_ward_dept_idx
    ON staff_support_ward (tenant_id, department_id)
    WHERE revoked_at IS NULL;

CREATE TABLE joint_solve_job (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    department_id uuid NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    fingerprint text NOT NULL,
    problem jsonb NOT NULL,
    options jsonb NOT NULL DEFAULT '{}'::jsonb,
    attempts integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 2,
    lease_until timestamptz,
    worker_id text,
    cancel_requested boolean NOT NULL DEFAULT false,
    error text,
    result_status text,
    publishable boolean,
    result_message text,
    stages jsonb NOT NULL DEFAULT '[]'::jsonb,
    measures jsonb NOT NULL DEFAULT '{}'::jsonb,
    diagnosis jsonb,
    stats jsonb NOT NULL DEFAULT '{}'::jsonb,
    summary jsonb NOT NULL DEFAULT '{}'::jsonb,
    requested_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, requested_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX joint_solve_job_queue
    ON joint_solve_job (created_at)
    WHERE status IN ('queued', 'running');

CREATE TABLE joint_solve_job_ward (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    department_id uuid NOT NULL,
    joint_job_id uuid NOT NULL,
    ward_id uuid NOT NULL,
    period_id uuid NOT NULL,
    base_roster_version integer NOT NULL,
    rule_set_version integer NOT NULL,
    config_version integer NOT NULL,
    requests_version integer NOT NULL,
    result_roster_version integer,
    adopted boolean NOT NULL DEFAULT false,
    stale_rejected boolean NOT NULL DEFAULT false,
    UNIQUE (joint_job_id, ward_id),
    UNIQUE (joint_job_id, period_id),
    FOREIGN KEY (tenant_id, department_id, joint_job_id)
        REFERENCES joint_solve_job (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, department_id, ward_id)
        REFERENCES ward (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, ward_id, period_id)
        REFERENCES schedule_period (tenant_id, ward_id, id)
);

CREATE TABLE solve_period_lock (
    period_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    owner_kind text NOT NULL CHECK (owner_kind IN ('single', 'joint')),
    owner_job_id uuid NOT NULL,
    acquired_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, ward_id, period_id)
        REFERENCES schedule_period (tenant_id, ward_id, id)
);

CREATE INDEX solve_period_lock_owner_idx
    ON solve_period_lock (owner_kind, owner_job_id);

INSERT INTO solve_period_lock (period_id, tenant_id, ward_id, owner_kind, owner_job_id, acquired_at)
SELECT j.period_id, j.tenant_id, j.ward_id, 'single', j.id, j.created_at
  FROM solve_job j
 WHERE j.status IN ('queued', 'running')
ON CONFLICT (period_id) DO NOTHING;

ALTER TABLE roster_version
    ADD COLUMN joint_job_id uuid,
    ADD CONSTRAINT roster_version_tenant_joint_job_fkey
        FOREIGN KEY (tenant_id, joint_job_id) REFERENCES joint_solve_job (tenant_id, id);

ALTER TABLE roster_version DROP CONSTRAINT roster_version_source_check;
ALTER TABLE roster_version
    ADD CONSTRAINT roster_version_source_check
        CHECK (source IN ('solve', 'manual', 'repair', 'swap', 'import', 'joint_solve'));
"""

RLS_UP = """
ALTER TABLE joint_solve_job ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON joint_solve_job TO nsched_app;

CREATE POLICY org_joint_solve_job_select ON joint_solve_job FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker')
        AND department_id = ANY(app_read_department_ids())
    );

CREATE POLICY org_joint_solve_job_insert ON joint_solve_job FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
        AND department_id = ANY(app_write_department_ids())
    );

CREATE POLICY org_joint_solve_job_update ON joint_solve_job FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker')
        AND department_id = ANY(app_write_department_ids())
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker')
        AND department_id = ANY(app_write_department_ids())
    );

ALTER TABLE joint_solve_job_ward ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON joint_solve_job_ward TO nsched_app;

CREATE POLICY org_joint_solve_job_ward_select ON joint_solve_job_ward FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker')
        AND ward_id = ANY(app_read_ward_ids())
    );

CREATE POLICY org_joint_solve_job_ward_insert ON joint_solve_job_ward FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker')
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_joint_solve_job_ward_update ON joint_solve_job_ward FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker')
        AND ward_id = ANY(app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept', 'worker')
        AND ward_id = ANY(app_write_ward_ids())
    );

ALTER TABLE staff_support_ward ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON staff_support_ward TO nsched_app;

CREATE POLICY org_staff_support_ward_select ON staff_support_ward FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker'
        )
        AND (
            home_ward_id = ANY(app_read_ward_ids())
            OR support_ward_id = ANY(app_read_ward_ids())
        )
    );

CREATE POLICY org_staff_support_ward_insert ON staff_support_ward FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
        AND department_id = ANY(app_write_department_ids())
        AND home_ward_id = ANY(app_write_ward_ids())
        AND support_ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_staff_support_ward_update ON staff_support_ward FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
        AND department_id = ANY(app_write_department_ids())
        AND home_ward_id = ANY(app_write_ward_ids())
        AND support_ward_id = ANY(app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
        AND department_id = ANY(app_write_department_ids())
        AND home_ward_id = ANY(app_write_ward_ids())
        AND support_ward_id = ANY(app_write_ward_ids())
    );

ALTER TABLE solve_period_lock ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, DELETE ON solve_period_lock TO nsched_app;

CREATE POLICY org_solve_period_lock_select ON solve_period_lock FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_solve_period_lock_insert ON solve_period_lock FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_solve_period_lock_delete ON solve_period_lock FOR DELETE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );
"""

CLAIM_FUNCTIONS_0017 = """
DROP FUNCTION IF EXISTS claim_solve_job(text, integer);
CREATE FUNCTION claim_solve_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid, ward_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_reaped uuid[];
BEGIN
    WITH cancelled AS (
        UPDATE solve_job j
           SET status = 'cancelled', finished_at = now(), lease_until = NULL
         WHERE j.status = 'running' AND j.lease_until < now() AND j.cancel_requested
        RETURNING j.id
    ),
    failed AS (
        UPDATE solve_job j
           SET status = 'failed', finished_at = now(), lease_until = NULL,
               error = '求解进程多次中断，作业已停止，请重新生成'
         WHERE j.status = 'running' AND j.lease_until < now()
           AND NOT j.cancel_requested AND j.attempts >= j.max_attempts
        RETURNING j.id
    )
    SELECT coalesce(array_agg(id), '{}'::uuid[])
      INTO v_reaped
      FROM (SELECT id FROM cancelled UNION ALL SELECT id FROM failed) r;

    IF array_length(v_reaped, 1) IS NOT NULL THEN
        DELETE FROM solve_period_lock
         WHERE owner_kind = 'single' AND owner_job_id = ANY(v_reaped);
    END IF;

    RETURN QUERY
    UPDATE solve_job j
       SET status = 'running', worker_id = p_worker, attempts = j.attempts + 1,
           lease_until = now() + make_interval(secs => p_lease_seconds),
           started_at = coalesce(j.started_at, now())
     WHERE j.id = (
         SELECT c.id FROM solve_job c
          WHERE (c.status = 'queued' AND NOT c.cancel_requested)
             OR (
                 c.status = 'running'
                 AND c.lease_until < now()
                 AND NOT c.cancel_requested
                 AND c.attempts < c.max_attempts
             )
          ORDER BY c.created_at
          FOR UPDATE SKIP LOCKED
          LIMIT 1)
    RETURNING j.id, j.tenant_id, j.ward_id;
END;
$$;
REVOKE ALL ON FUNCTION claim_solve_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_solve_job(text, integer) TO nsched_app;

CREATE FUNCTION claim_joint_solve_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid, department_id uuid, ward_ids uuid[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_reaped uuid[];
BEGIN
    WITH cancelled AS (
        UPDATE joint_solve_job j
           SET status = 'cancelled', finished_at = now(), lease_until = NULL
         WHERE j.status = 'running' AND j.lease_until < now() AND j.cancel_requested
        RETURNING j.id
    ),
    failed AS (
        UPDATE joint_solve_job j
           SET status = 'failed', finished_at = now(), lease_until = NULL,
               error = '联合求解进程多次中断，作业已停止，请重新生成'
         WHERE j.status = 'running' AND j.lease_until < now()
           AND NOT j.cancel_requested AND j.attempts >= j.max_attempts
        RETURNING j.id
    )
    SELECT coalesce(array_agg(id), '{}'::uuid[])
      INTO v_reaped
      FROM (SELECT id FROM cancelled UNION ALL SELECT id FROM failed) r;

    IF array_length(v_reaped, 1) IS NOT NULL THEN
        DELETE FROM solve_period_lock
         WHERE owner_kind = 'joint' AND owner_job_id = ANY(v_reaped);
    END IF;

    RETURN QUERY
    UPDATE joint_solve_job j
       SET status = 'running', worker_id = p_worker, attempts = j.attempts + 1,
           lease_until = now() + make_interval(secs => p_lease_seconds),
           started_at = coalesce(j.started_at, now())
     WHERE j.id = (
         SELECT c.id FROM joint_solve_job c
          WHERE (c.status = 'queued' AND NOT c.cancel_requested)
             OR (
                 c.status = 'running'
                 AND c.lease_until < now()
                 AND NOT c.cancel_requested
                 AND c.attempts < c.max_attempts
             )
          ORDER BY c.created_at
          FOR UPDATE SKIP LOCKED
          LIMIT 1)
    RETURNING
        j.id,
        j.tenant_id,
        j.department_id,
        coalesce(
            (SELECT array_agg(w.ward_id ORDER BY w.ward_id)
               FROM joint_solve_job_ward w
              WHERE w.joint_job_id = j.id),
            '{}'::uuid[]
        );
END;
$$;
REVOKE ALL ON FUNCTION claim_joint_solve_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_joint_solve_job(text, integer) TO nsched_app;
"""

CLAIM_SOLVE_JOB_0013 = """
DROP FUNCTION IF EXISTS claim_solve_job(text, integer);
CREATE FUNCTION claim_solve_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid, ward_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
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
    RETURNING j.id, j.tenant_id, j.ward_id;
END;
$$;
REVOKE ALL ON FUNCTION claim_solve_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_solve_job(text, integer) TO nsched_app;
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)
    op.execute(CLAIM_FUNCTIONS_0017)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE staff_support_ward, joint_solve_job_ward, joint_solve_job,
                   solve_period_lock, roster_version, ward
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM staff_support_ward)
               OR EXISTS (SELECT 1 FROM joint_solve_job)
               OR EXISTS (SELECT 1 FROM joint_solve_job_ward)
               OR EXISTS (SELECT 1 FROM solve_period_lock)
               OR EXISTS (
                   SELECT 1 FROM roster_version
                    WHERE joint_job_id IS NOT NULL OR source = 'joint_solve'
               )
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0017->0016 while department joint solve data exists';
            END IF;
        END $$;
    """)

    op.execute("DROP FUNCTION IF EXISTS claim_joint_solve_job(text, integer);")
    op.execute(CLAIM_SOLVE_JOB_0013)

    op.execute("""
        ALTER TABLE roster_version
            DROP CONSTRAINT IF EXISTS roster_version_tenant_joint_job_fkey,
            DROP COLUMN IF EXISTS joint_job_id;

        ALTER TABLE roster_version DROP CONSTRAINT IF EXISTS roster_version_source_check;
        ALTER TABLE roster_version
            ADD CONSTRAINT roster_version_source_check
                CHECK (source IN ('solve', 'manual', 'repair', 'swap', 'import'));

        DROP POLICY IF EXISTS org_solve_period_lock_select ON solve_period_lock;
        DROP POLICY IF EXISTS org_solve_period_lock_insert ON solve_period_lock;
        DROP POLICY IF EXISTS org_solve_period_lock_delete ON solve_period_lock;
        DROP TABLE IF EXISTS solve_period_lock;

        DROP POLICY IF EXISTS org_joint_solve_job_ward_select ON joint_solve_job_ward;
        DROP POLICY IF EXISTS org_joint_solve_job_ward_insert ON joint_solve_job_ward;
        DROP POLICY IF EXISTS org_joint_solve_job_ward_update ON joint_solve_job_ward;
        DROP TABLE IF EXISTS joint_solve_job_ward;

        DROP POLICY IF EXISTS org_joint_solve_job_select ON joint_solve_job;
        DROP POLICY IF EXISTS org_joint_solve_job_insert ON joint_solve_job;
        DROP POLICY IF EXISTS org_joint_solve_job_update ON joint_solve_job;
        DROP TABLE IF EXISTS joint_solve_job;

        DROP POLICY IF EXISTS org_staff_support_ward_select ON staff_support_ward;
        DROP POLICY IF EXISTS org_staff_support_ward_insert ON staff_support_ward;
        DROP POLICY IF EXISTS org_staff_support_ward_update ON staff_support_ward;
        DROP TABLE IF EXISTS staff_support_ward;

        ALTER TABLE ward
            DROP CONSTRAINT IF EXISTS ward_tenant_dept_id_key;

        DROP FUNCTION IF EXISTS app_write_department_ids();
    """)
