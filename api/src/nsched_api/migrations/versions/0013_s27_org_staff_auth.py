"""S27 (1A): org hierarchy, multi-level scopes, staff extensions, pregnancy privacy, and RLS.

Revision ID: 0013
Revises: 0012
"""

from __future__ import annotations

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

APP = "nsched_app"

# All 15 ward-scoped core business tables (all carry tenant_id + ward_id).
WARD_SCOPED_TABLES = (
    "staff",
    "shift_type",
    "rule_set_version",
    "schedule_period",
    "period_request",
    "solve_input",
    "solve_job",
    "solve_result",
    "roster_version",
    "roster_publication",
    "ledger_opening",
    "pattern_decision",
    "ai_session",
    "proposal",
    "ai_message_preview",
)

# All 21 pre-0013 tables that previously held the single tenant_isolation policy.
LEGACY_RLS_TABLES = (
    "site",
    "ward",
    "ward_site",
    *WARD_SCOPED_TABLES,
    "ai_event",
    "audit_event",
    "idempotency_record",
)

SCHEMA_UP = """
-- 1. Same-tenant and same-ward composite unique keys for cross-tenant/cross-ward FK enforcement.
ALTER TABLE site ADD CONSTRAINT site_tenant_id_id_key UNIQUE (tenant_id, id);
ALTER TABLE ward ADD CONSTRAINT ward_tenant_id_id_key UNIQUE (tenant_id, id);
ALTER TABLE app_user ADD CONSTRAINT app_user_tenant_id_id_key UNIQUE (tenant_id, id);
ALTER TABLE staff
    ADD CONSTRAINT staff_tenant_id_id_key UNIQUE (tenant_id, id),
    ADD CONSTRAINT staff_tenant_ward_id_key UNIQUE (tenant_id, ward_id, id);

-- 2. Department (大科) under campus (site).
CREATE TABLE department (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    campus_id uuid,
    code text NOT NULL,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, code),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id)
);

-- 3. Nullable ward.department_id for backward compatibility with single-ward setups.
ALTER TABLE ward
    ADD COLUMN department_id uuid,
    ADD CONSTRAINT ward_tenant_department_fkey
        FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id);
CREATE INDEX ward_department_idx ON ward (tenant_id, department_id)
    WHERE department_id IS NOT NULL;

-- 4. Five-role app_user and optional 1:1 staff binding.
ALTER TABLE app_user DROP CONSTRAINT app_user_role_check;
ALTER TABLE app_user
    ADD CONSTRAINT app_user_role_check
        CHECK (role IN (
            'nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist', 'nurse'
        )),
    ADD COLUMN staff_id uuid,
    ADD COLUMN employee_no text,
    ADD COLUMN job_title text,
    ADD CONSTRAINT app_user_tenant_staff_fkey
        FOREIGN KEY (tenant_id, staff_id) REFERENCES staff (tenant_id, id);
CREATE UNIQUE INDEX app_user_staff_unique ON app_user (tenant_id, staff_id)
    WHERE staff_id IS NOT NULL;

-- 5. Multi-level authorization scopes (soft-revocable, same-tenant composite FKs).
CREATE TABLE user_org_scope (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    user_id uuid NOT NULL,
    scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward')),
    scope_id uuid NOT NULL,
    access_mode text NOT NULL CHECK (access_mode IN ('read', 'write')),
    allow_cross_ward_copy boolean NOT NULL DEFAULT false,
    granted_by uuid,
    granted_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz,
    FOREIGN KEY (tenant_id, user_id) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, granted_by) REFERENCES app_user (tenant_id, id)
);
CREATE UNIQUE INDEX user_org_scope_active_uniq
    ON user_org_scope (user_id, scope_level, scope_id)
    WHERE revoked_at IS NULL;
CREATE INDEX user_org_scope_tenant_user_idx
    ON user_org_scope (tenant_id, user_id)
    WHERE revoked_at IS NULL;

-- 6. Staff profile extensions with safe defaults.
ALTER TABLE staff
    ADD COLUMN phone text,
    ADD COLUMN job_title text,
    ADD COLUMN mentor_qualified boolean NOT NULL DEFAULT false;

-- 7. Pregnancy/lactation privacy table with same-tenant + same-ward composite FK.
CREATE TABLE staff_pregnancy_lactation (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    status_type text NOT NULL CHECK (status_type IN ('pregnancy', 'lactation')),
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    terminated_at timestamptz,
    terminated_by uuid REFERENCES app_user (id),
    termination_note text,
    recorded_by uuid NOT NULL REFERENCES app_user (id),
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)
);
CREATE INDEX staff_pregnancy_active_idx
    ON staff_pregnancy_lactation (ward_id, staff_id, end_date)
    WHERE terminated_at IS NULL;
"""

GUC_FUNCTIONS_UP = """
CREATE FUNCTION app_current_tenant() RETURNS uuid
LANGUAGE sql STABLE AS $$
    SELECT nullif(current_setting('app.tenant_id', true), '')::uuid;
$$;

CREATE FUNCTION app_actor_role() RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT coalesce(nullif(current_setting('app.actor_role', true), ''), '');
$$;

CREATE FUNCTION app_actor_user_id() RETURNS uuid
LANGUAGE sql STABLE AS $$
    SELECT nullif(current_setting('app.actor_user_id', true), '')::uuid;
$$;

CREATE FUNCTION app_actor_staff_id() RETURNS uuid
LANGUAGE sql STABLE AS $$
    SELECT nullif(current_setting('app.actor_staff_id', true), '')::uuid;
$$;

CREATE FUNCTION app_uuid_list(setting_name text) RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN nullif(current_setting(setting_name, true), '') IS NULL THEN '{}'::uuid[]
        ELSE string_to_array(current_setting(setting_name, true), ',')::uuid[]
    END;
$$;

CREATE FUNCTION app_read_ward_ids() RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    SELECT app_uuid_list('app.read_ward_ids');
$$;

CREATE FUNCTION app_write_ward_ids() RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    SELECT app_uuid_list('app.write_ward_ids');
$$;

CREATE FUNCTION app_read_department_ids() RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    SELECT app_uuid_list('app.read_department_ids');
$$;

CREATE FUNCTION app_read_campus_ids() RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    SELECT app_uuid_list('app.read_campus_ids');
$$;
"""

SECURITY_DEFINER_FUNCTIONS_UP = """
CREATE FUNCTION resolve_user_org_scopes(p_user_id uuid)
RETURNS TABLE (
    read_ward_ids uuid[],
    write_ward_ids uuid[],
    read_department_ids uuid[],
    write_department_ids uuid[],
    read_campus_ids uuid[],
    write_campus_ids uuid[],
    cross_ward_copy_ward_ids uuid[]
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant_id uuid;
    v_role text;
    v_active boolean;
    v_read_wards uuid[] := '{}';
    v_write_wards uuid[] := '{}';
    v_read_depts uuid[] := '{}';
    v_write_depts uuid[] := '{}';
    v_read_campuses uuid[] := '{}';
    v_write_campuses uuid[] := '{}';
    v_copy_wards uuid[] := '{}';
BEGIN
    SELECT u.tenant_id, u.role, u.active
      INTO v_tenant_id, v_role, v_active
      FROM app_user u
     WHERE u.id = p_user_id;

    IF NOT FOUND OR NOT v_active THEN
        RETURN;
    END IF;

    IF v_role = 'nurse' THEN
        SELECT coalesce(array_agg(DISTINCT w.id), '{}')
          INTO v_read_wards
          FROM user_ward uw
          JOIN ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
         WHERE uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id;

        SELECT coalesce(array_agg(DISTINCT w.department_id), '{}')
          INTO v_read_depts
          FROM ward w
         WHERE w.tenant_id = v_tenant_id AND w.id = ANY(v_read_wards)
           AND w.department_id IS NOT NULL;

        SELECT coalesce(array_agg(DISTINCT cid), '{}')
          INTO v_read_campuses
          FROM (
              SELECT ws.site_id AS cid
                FROM ward_site ws
               WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = ANY(v_read_wards)
              UNION
              SELECT d.campus_id AS cid
                FROM department d
               WHERE d.tenant_id = v_tenant_id AND d.id = ANY(v_read_depts)
                 AND d.campus_id IS NOT NULL
          ) c;

        RETURN QUERY SELECT
            v_read_wards, '{}'::uuid[], v_read_depts, '{}'::uuid[],
            v_read_campuses, '{}'::uuid[], '{}'::uuid[];
        RETURN;
    END IF;

    -- Explicit active user_org_scope write expansion (downward only, never upward).
    SELECT coalesce(array_agg(DISTINCT cid), '{}')
      INTO v_write_campuses
      FROM (
          SELECT st.id AS cid
            FROM user_org_scope s
            JOIN site st ON st.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'campus' AND s.scope_id = st.id)
             )
      ) wc;

    SELECT coalesce(array_agg(DISTINCT did), '{}')
      INTO v_write_depts
      FROM (
          SELECT d.id AS did
            FROM user_org_scope s
            JOIN department d ON d.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'campus' AND d.campus_id = s.scope_id)
                 OR (s.scope_level = 'department' AND d.id = s.scope_id)
             )
      ) wd;

    SELECT coalesce(array_agg(DISTINCT wid), '{}')
      INTO v_write_wards
      FROM (
          SELECT w.id AS wid
            FROM user_org_scope s
            JOIN ward w ON w.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                 OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                 OR (s.scope_level = 'campus' AND (
                     EXISTS (
                         SELECT 1 FROM ward_site ws
                          WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                            AND ws.site_id = s.scope_id
                     )
                     OR EXISTS (
                         SELECT 1 FROM department d
                          WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                            AND d.campus_id = s.scope_id
                     )
                 ))
             )
          UNION
          SELECT w.id AS wid
            FROM user_ward uw
            JOIN ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
           WHERE v_role = 'head_nurse'
             AND uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id
      ) ww;

    SELECT coalesce(array_agg(DISTINCT wid), '{}')
      INTO v_copy_wards
      FROM (
          SELECT w.id AS wid
            FROM user_org_scope s
            JOIN ward w ON w.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND s.allow_cross_ward_copy
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                 OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                 OR (s.scope_level = 'campus' AND (
                     EXISTS (
                         SELECT 1 FROM ward_site ws
                          WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                            AND ws.site_id = s.scope_id
                     )
                     OR EXISTS (
                         SELECT 1 FROM department d
                          WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                            AND d.campus_id = s.scope_id
                     )
                 ))
             )
      ) cw;

    IF v_role = 'nursing_dept' THEN
        SELECT coalesce(array_agg(st.id), '{}') INTO v_read_campuses
          FROM site st WHERE st.tenant_id = v_tenant_id;
        SELECT coalesce(array_agg(d.id), '{}') INTO v_read_depts
          FROM department d WHERE d.tenant_id = v_tenant_id;
        SELECT coalesce(array_agg(w.id), '{}') INTO v_read_wards
          FROM ward w WHERE w.tenant_id = v_tenant_id;
    ELSE
        -- Readable wards from explicit scopes (+ user_ward for head_nurse only; NEVER specialist).
        SELECT coalesce(array_agg(DISTINCT wid), '{}')
          INTO v_read_wards
          FROM (
              SELECT w.id AS wid
                FROM user_org_scope s
                JOIN ward w ON w.tenant_id = v_tenant_id
               WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
                 AND s.revoked_at IS NULL
                 AND (
                     (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                     OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                     OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                     OR (s.scope_level = 'campus' AND (
                         EXISTS (
                             SELECT 1 FROM ward_site ws
                              WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                                AND ws.site_id = s.scope_id
                         )
                         OR EXISTS (
                             SELECT 1 FROM department d
                              WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                                AND d.campus_id = s.scope_id
                         )
                     ))
                 )
              UNION
              SELECT w.id AS wid
                FROM user_ward uw
                JOIN ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
               WHERE v_role = 'head_nurse'
                 AND uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id
          ) rw;

        SELECT coalesce(array_agg(DISTINCT did), '{}')
          INTO v_read_depts
          FROM (
              SELECT d.id AS did
                FROM user_org_scope s
                JOIN department d ON d.tenant_id = v_tenant_id
               WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
                 AND s.revoked_at IS NULL
                 AND (
                     (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                     OR (s.scope_level = 'campus' AND d.campus_id = s.scope_id)
                     OR (s.scope_level = 'department' AND d.id = s.scope_id)
                 )
              UNION
              SELECT w.department_id AS did
                FROM ward w
               WHERE w.tenant_id = v_tenant_id AND w.id = ANY(v_read_wards)
                 AND w.department_id IS NOT NULL
          ) rd;

        SELECT coalesce(array_agg(DISTINCT cid), '{}')
          INTO v_read_campuses
          FROM (
              SELECT st.id AS cid
                FROM user_org_scope s
                JOIN site st ON st.tenant_id = v_tenant_id
               WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
                 AND s.revoked_at IS NULL
                 AND (
                     (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                     OR (s.scope_level = 'campus' AND st.id = s.scope_id)
                 )
              UNION
              SELECT ws.site_id AS cid
                FROM ward_site ws
               WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = ANY(v_read_wards)
              UNION
              SELECT d.campus_id AS cid
                FROM department d
               WHERE d.tenant_id = v_tenant_id AND d.id = ANY(v_read_depts)
                 AND d.campus_id IS NOT NULL
          ) rc;
    END IF;

    RETURN QUERY SELECT
        v_read_wards,
        v_write_wards,
        v_read_depts,
        v_write_depts,
        v_read_campuses,
        v_write_campuses,
        v_copy_wards;
END;
$$;
REVOKE ALL ON FUNCTION resolve_user_org_scopes(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_user_org_scopes(uuid) TO nsched_app;

CREATE FUNCTION promote_specialist_role(p_target_user_id uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
    v_actor uuid := app_actor_user_id();
    v_target_role text;
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL THEN
        RAISE EXCEPTION 'Missing actor context for specialist promotion'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM app_user
         WHERE id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'
    ) THEN
        RAISE EXCEPTION 'Only active nursing_dept may promote specialists'
            USING ERRCODE = '42501';
    END IF;
    SELECT role INTO v_target_role
      FROM app_user
     WHERE id = p_target_user_id AND tenant_id = v_tenant AND active
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Target user not found in current tenant'
            USING ERRCODE = '42501';
    END IF;
    IF v_target_role = 'nurse' THEN
        UPDATE app_user SET role = 'scheduler_specialist'
         WHERE id = p_target_user_id AND tenant_id = v_tenant;
        RETURN true;
    END IF;
    RETURN false;
END;
$$;
REVOKE ALL ON FUNCTION promote_specialist_role(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION promote_specialist_role(uuid) TO nsched_app;

CREATE FUNCTION demote_specialist_if_no_grants(p_target_user_id uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
    v_actor uuid := app_actor_user_id();
    v_target_role text;
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL THEN
        RAISE EXCEPTION 'Missing actor context for specialist demotion'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM app_user
         WHERE id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'
    ) THEN
        RAISE EXCEPTION 'Only active nursing_dept may demote specialists'
            USING ERRCODE = '42501';
    END IF;
    SELECT role INTO v_target_role
      FROM app_user
     WHERE id = p_target_user_id AND tenant_id = v_tenant
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Target user not found in current tenant'
            USING ERRCODE = '42501';
    END IF;
    IF v_target_role = 'scheduler_specialist'
       AND NOT EXISTS (
           SELECT 1 FROM user_org_scope
            WHERE tenant_id = v_tenant AND user_id = p_target_user_id AND revoked_at IS NULL
       )
       AND EXISTS (
           SELECT 1 FROM user_ward
            WHERE tenant_id = v_tenant AND user_id = p_target_user_id
       )
    THEN
        UPDATE app_user SET role = 'nurse'
         WHERE id = p_target_user_id AND tenant_id = v_tenant;
        RETURN true;
    END IF;
    RETURN false;
END;
$$;
REVOKE ALL ON FUNCTION demote_specialist_if_no_grants(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION demote_specialist_if_no_grants(uuid) TO nsched_app;
"""

CLAIM_FUNCTIONS_0013 = """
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

DROP FUNCTION IF EXISTS claim_ai_events(integer, integer);
CREATE FUNCTION claim_ai_events(p_limit integer, p_retry_seconds integer)
RETURNS TABLE (event_id uuid, tenant_id uuid, ward_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    RETURN QUERY
    UPDATE ai_event e
       SET attempts = e.attempts + 1,
           next_attempt_at = now() + make_interval(secs => p_retry_seconds)
      FROM ai_session s
     WHERE s.id = e.ai_session_id
       AND e.id IN (
           SELECT c.id FROM ai_event c
            WHERE c.delivered_at IS NULL AND c.next_attempt_at <= now()
              AND c.attempts < 10 AND c.suppressed_at IS NULL
            ORDER BY c.next_attempt_at
            FOR UPDATE SKIP LOCKED
            LIMIT p_limit)
    RETURNING e.id, e.tenant_id, s.ward_id;
END;
$$;
REVOKE ALL ON FUNCTION claim_ai_events(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_ai_events(integer, integer) TO nsched_app;
"""

CLAIM_FUNCTIONS_0012 = """
DROP FUNCTION IF EXISTS claim_solve_job(text, integer);
CREATE FUNCTION claim_solve_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid)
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
    RETURNING j.id, j.tenant_id;
END;
$$;
REVOKE ALL ON FUNCTION claim_solve_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_solve_job(text, integer) TO nsched_app;

DROP FUNCTION IF EXISTS claim_ai_events(integer, integer);
CREATE FUNCTION claim_ai_events(p_limit integer, p_retry_seconds integer)
RETURNS TABLE (event_id uuid, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    RETURN QUERY
    UPDATE ai_event e
       SET attempts = e.attempts + 1,
           next_attempt_at = now() + make_interval(secs => p_retry_seconds)
     WHERE e.id IN (
         SELECT c.id FROM ai_event c
          WHERE c.delivered_at IS NULL AND c.next_attempt_at <= now()
            AND c.attempts < 10 AND c.suppressed_at IS NULL
          ORDER BY c.next_attempt_at
          FOR UPDATE SKIP LOCKED
          LIMIT p_limit)
    RETURNING e.id, e.tenant_id;
END;
$$;
REVOKE ALL ON FUNCTION claim_ai_events(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_ai_events(integer, integer) TO nsched_app;
"""

SPECIAL_POLICIES_UP = """
-- New tables: enable RLS and grant least privilege (no DELETE).
ALTER TABLE department ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON department TO nsched_app;

ALTER TABLE user_org_scope ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON user_org_scope TO nsched_app;

ALTER TABLE staff_pregnancy_lactation ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON staff_pregnancy_lactation TO nsched_app;

-- Org tree: site, department, ward, ward_site
CREATE POLICY org_site_select ON site FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR id = ANY(app_read_campus_ids())
            OR EXISTS (
                SELECT 1 FROM ward_site ws
                 WHERE ws.tenant_id = site.tenant_id
                   AND ws.site_id = site.id
                   AND ws.ward_id = ANY(app_read_ward_ids())
            )
            OR EXISTS (
                SELECT 1 FROM department d
                 WHERE d.tenant_id = site.tenant_id
                   AND d.campus_id = site.id
                   AND (
                       d.id = ANY(app_read_department_ids())
                       OR EXISTS (
                           SELECT 1 FROM ward w
                            WHERE w.tenant_id = d.tenant_id
                              AND w.department_id = d.id
                              AND w.id = ANY(app_read_ward_ids())
                       )
                   )
            )
        )
    );

CREATE POLICY org_department_select ON department FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR id = ANY(app_read_department_ids())
            OR EXISTS (
                SELECT 1 FROM ward w
                 WHERE w.tenant_id = department.tenant_id
                   AND w.department_id = department.id
                   AND w.id = ANY(app_read_ward_ids())
            )
        )
    );
CREATE POLICY org_department_insert ON department FOR INSERT
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');
CREATE POLICY org_department_update ON department FOR UPDATE
    USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept')
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');

CREATE POLICY org_ward_select ON ward FOR SELECT
    USING (tenant_id = app_current_tenant() AND id = ANY(app_read_ward_ids()));
CREATE POLICY org_ward_update ON ward FOR UPDATE
    USING (tenant_id = app_current_tenant() AND id = ANY(app_write_ward_ids()))
    WITH CHECK (tenant_id = app_current_tenant() AND id = ANY(app_write_ward_ids()));

CREATE POLICY org_ward_site_select ON ward_site FOR SELECT
    USING (tenant_id = app_current_tenant() AND ward_id = ANY(app_read_ward_ids()));

-- ai_event inherits ward RLS via ai_session
CREATE POLICY org_ai_event_select ON ai_event FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM ai_session s
             WHERE s.id = ai_event.ai_session_id
               AND s.tenant_id = ai_event.tenant_id
               AND s.ward_id = ANY(app_read_ward_ids())
        )
    );
CREATE POLICY org_ai_event_insert ON ai_event FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM ai_session s
             WHERE s.id = ai_event.ai_session_id
               AND s.tenant_id = ai_event.tenant_id
               AND s.ward_id = ANY(app_write_ward_ids())
        )
    );
CREATE POLICY org_ai_event_update ON ai_event FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM ai_session s
             WHERE s.id = ai_event.ai_session_id
               AND s.tenant_id = ai_event.tenant_id
               AND s.ward_id = ANY(app_write_ward_ids())
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM ai_session s
             WHERE s.id = ai_event.ai_session_id
               AND s.tenant_id = ai_event.tenant_id
               AND s.ward_id = ANY(app_write_ward_ids())
        )
    );

-- user_org_scope: anti-self-escalation (write restricted to nursing_dept)
CREATE POLICY org_user_scope_select ON user_org_scope FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (user_id = app_actor_user_id() OR app_actor_role() = 'nursing_dept')
    );
CREATE POLICY org_user_scope_insert ON user_org_scope FOR INSERT
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');
CREATE POLICY org_user_scope_update ON user_org_scope FOR UPDATE
    USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept')
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');

-- staff_pregnancy_lactation: strict minimal visibility (self of any role OR authorized managers)
CREATE POLICY org_pregnancy_select ON staff_pregnancy_lactation FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id())
            OR (
                app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(app_read_ward_ids())
            )
        )
    );
CREATE POLICY org_pregnancy_insert ON staff_pregnancy_lactation FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'head_nurse'
        AND ward_id = ANY(app_write_ward_ids())
    );
CREATE POLICY org_pregnancy_update ON staff_pregnancy_lactation FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'head_nurse'
        AND ward_id = ANY(app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'head_nurse'
        AND ward_id = ANY(app_write_ward_ids())
    );

-- audit_event: ward readers or tenant-level nursing_dept
CREATE POLICY org_audit_select ON audit_event FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            ward_id = ANY(app_read_ward_ids())
            OR (ward_id IS NULL AND app_actor_role() = 'nursing_dept')
        )
    );
CREATE POLICY org_audit_insert ON audit_event FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            ward_id = ANY(app_read_ward_ids())
            OR (ward_id IS NULL AND app_actor_role() = 'nursing_dept')
        )
    );

-- idempotency_record: strictly tenant + actor user
CREATE POLICY org_idempotency_select ON idempotency_record FOR SELECT
    USING (tenant_id = app_current_tenant() AND user_id = app_actor_user_id());
CREATE POLICY org_idempotency_insert ON idempotency_record FOR INSERT
    WITH CHECK (tenant_id = app_current_tenant() AND user_id = app_actor_user_id());
CREATE POLICY org_idempotency_update ON idempotency_record FOR UPDATE
    USING (tenant_id = app_current_tenant() AND user_id = app_actor_user_id())
    WITH CHECK (tenant_id = app_current_tenant() AND user_id = app_actor_user_id());
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(GUC_FUNCTIONS_UP)
    op.execute(SECURITY_DEFINER_FUNCTIONS_UP)
    op.execute(CLAIM_FUNCTIONS_0013)

    for table in LEGACY_RLS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")

    for table in WARD_SCOPED_TABLES:
        op.execute(
            f"CREATE POLICY org_ward_select ON {table} FOR SELECT "
            "USING (tenant_id = app_current_tenant() AND ward_id = ANY(app_read_ward_ids()))"
        )
        op.execute(
            f"CREATE POLICY org_ward_insert ON {table} FOR INSERT "
            "WITH CHECK (tenant_id = app_current_tenant() AND ward_id = ANY(app_write_ward_ids()))"
        )
        op.execute(
            f"CREATE POLICY org_ward_update ON {table} FOR UPDATE "
            "USING (tenant_id = app_current_tenant() AND ward_id = ANY(app_write_ward_ids())) "
            "WITH CHECK (tenant_id = app_current_tenant() AND ward_id = ANY(app_write_ward_ids()))"
        )
        op.execute(
            f"CREATE POLICY org_ward_delete ON {table} FOR DELETE "
            "USING (tenant_id = app_current_tenant() AND ward_id = ANY(app_write_ward_ids()))"
        )

    op.execute(SPECIAL_POLICIES_UP)


def downgrade() -> None:
    # Fixed lock order prevents concurrent 1A writers from sneaking past the rollback guard.
    op.execute("""
        LOCK TABLE staff_pregnancy_lactation, user_org_scope, app_user, staff, ward, department
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM department)
               OR EXISTS (SELECT 1 FROM ward WHERE department_id IS NOT NULL)
               OR EXISTS (SELECT 1 FROM user_org_scope)
               OR EXISTS (
                   SELECT 1 FROM app_user
                    WHERE role NOT IN ('head_nurse', 'nurse')
                       OR staff_id IS NOT NULL
                       OR employee_no IS NOT NULL
                       OR job_title IS NOT NULL
               )
               OR EXISTS (
                   SELECT 1 FROM staff
                    WHERE phone IS NOT NULL
                       OR job_title IS NOT NULL
                       OR mentor_qualified
               )
               OR EXISTS (SELECT 1 FROM staff_pregnancy_lactation)
            THEN
                RAISE EXCEPTION
                    'S27 organization, authorization or staff privacy data exists; '
                    'restore a compatible backup instead';
            END IF;
        END $$;
    """)

    # Drop S27 RLS policies on pre-0013 tables and restore legacy tenant_isolation policy.
    op.execute("""
        DROP POLICY IF EXISTS org_site_select ON site;
        DROP POLICY IF EXISTS org_department_select ON department;
        DROP POLICY IF EXISTS org_department_insert ON department;
        DROP POLICY IF EXISTS org_department_update ON department;
        DROP POLICY IF EXISTS org_ward_select ON ward;
        DROP POLICY IF EXISTS org_ward_update ON ward;
        DROP POLICY IF EXISTS org_ward_site_select ON ward_site;
        DROP POLICY IF EXISTS org_ai_event_select ON ai_event;
        DROP POLICY IF EXISTS org_ai_event_insert ON ai_event;
        DROP POLICY IF EXISTS org_ai_event_update ON ai_event;
        DROP POLICY IF EXISTS org_audit_select ON audit_event;
        DROP POLICY IF EXISTS org_audit_insert ON audit_event;
        DROP POLICY IF EXISTS org_idempotency_select ON idempotency_record;
        DROP POLICY IF EXISTS org_idempotency_insert ON idempotency_record;
        DROP POLICY IF EXISTS org_idempotency_update ON idempotency_record;
    """)
    for table in WARD_SCOPED_TABLES:
        op.execute(f"DROP POLICY IF EXISTS org_ward_select ON {table}")
        op.execute(f"DROP POLICY IF EXISTS org_ward_insert ON {table}")
        op.execute(f"DROP POLICY IF EXISTS org_ward_update ON {table}")
        op.execute(f"DROP POLICY IF EXISTS org_ward_delete ON {table}")

    for table in LEGACY_RLS_TABLES:
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            "WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )

    # Restore 0002 claim_solve_job and 0010 claim_ai_events (preserving suppressed_at IS NULL).
    op.execute(CLAIM_FUNCTIONS_0012)

    # Drop S27 tables/columns/constraints first, then drop the GUC and helper functions.
    op.execute("""
        DROP TABLE IF EXISTS staff_pregnancy_lactation;
        DROP TABLE IF EXISTS user_org_scope;

        ALTER TABLE staff
            DROP COLUMN IF EXISTS mentor_qualified,
            DROP COLUMN IF EXISTS job_title,
            DROP COLUMN IF EXISTS phone;

        DROP INDEX IF EXISTS app_user_staff_unique;
        ALTER TABLE app_user
            DROP CONSTRAINT IF EXISTS app_user_tenant_staff_fkey,
            DROP COLUMN IF EXISTS job_title,
            DROP COLUMN IF EXISTS employee_no,
            DROP COLUMN IF EXISTS staff_id,
            DROP CONSTRAINT IF EXISTS app_user_role_check,
            ADD CONSTRAINT app_user_role_check CHECK (role IN ('head_nurse', 'nurse'));

        DROP INDEX IF EXISTS ward_department_idx;
        ALTER TABLE ward
            DROP CONSTRAINT IF EXISTS ward_tenant_department_fkey,
            DROP COLUMN IF EXISTS department_id;

        DROP TABLE IF EXISTS department;

        DROP FUNCTION IF EXISTS demote_specialist_if_no_grants(uuid);
        DROP FUNCTION IF EXISTS promote_specialist_role(uuid);
        DROP FUNCTION IF EXISTS resolve_user_org_scopes(uuid);
        DROP FUNCTION IF EXISTS app_read_campus_ids();
        DROP FUNCTION IF EXISTS app_read_department_ids();
        DROP FUNCTION IF EXISTS app_write_ward_ids();
        DROP FUNCTION IF EXISTS app_read_ward_ids();
        DROP FUNCTION IF EXISTS app_uuid_list(text);
        DROP FUNCTION IF EXISTS app_actor_staff_id();
        DROP FUNCTION IF EXISTS app_actor_user_id();
        DROP FUNCTION IF EXISTS app_actor_role();
        DROP FUNCTION IF EXISTS app_current_tenant();

        ALTER TABLE staff
            DROP CONSTRAINT IF EXISTS staff_tenant_ward_id_key,
            DROP CONSTRAINT IF EXISTS staff_tenant_id_id_key;
        ALTER TABLE app_user DROP CONSTRAINT IF EXISTS app_user_tenant_id_id_key;
        ALTER TABLE ward DROP CONSTRAINT IF EXISTS ward_tenant_id_id_key;
        ALTER TABLE site DROP CONSTRAINT IF EXISTS site_tenant_id_id_key;
    """)
