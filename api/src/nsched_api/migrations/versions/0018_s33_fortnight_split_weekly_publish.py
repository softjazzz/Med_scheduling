"""S33 (3B): 14-day fortnight split joint solve, week1 dependency tracking, and function updates.

Revision ID: 0018
Revises: 0017
"""

from __future__ import annotations

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

SCHEMA_UP = """
ALTER TABLE joint_solve_job
    ADD COLUMN split_mode text NOT NULL DEFAULT 'single_period'
        CHECK (split_mode IN ('single_period', 'fortnight_split'));

ALTER TABLE joint_solve_job_ward
    ADD COLUMN week_index integer NOT NULL DEFAULT 1
        CHECK (week_index IN (1, 2));

ALTER TABLE joint_solve_job_ward
    DROP CONSTRAINT joint_solve_job_ward_joint_job_id_ward_id_key;

ALTER TABLE joint_solve_job_ward
    ADD CONSTRAINT joint_solve_job_ward_job_ward_week_key
        UNIQUE (joint_job_id, ward_id, week_index);

ALTER TABLE roster_version
    ADD COLUMN depends_on_period_id uuid,
    ADD COLUMN depends_on_version integer
        CHECK (depends_on_version IS NULL OR depends_on_version >= 1),
    ADD COLUMN depends_on_published_version integer
        CHECK (depends_on_published_version IS NULL OR depends_on_published_version >= 1),
    ADD COLUMN depends_on_fingerprint text,
    ADD CONSTRAINT roster_version_depends_on_pair_check
        CHECK ((depends_on_period_id IS NULL) = (depends_on_version IS NULL)),
    ADD CONSTRAINT roster_version_depends_on_pub_check
        CHECK (depends_on_published_version IS NULL OR depends_on_period_id IS NOT NULL),
    ADD CONSTRAINT roster_version_depends_on_period_fkey
        FOREIGN KEY (tenant_id, ward_id, depends_on_period_id)
        REFERENCES schedule_period (tenant_id, ward_id, id);

CREATE INDEX roster_version_depends_on_period_idx
    ON roster_version (tenant_id, ward_id, depends_on_period_id)
    WHERE depends_on_period_id IS NOT NULL;

ALTER TABLE roster_approval
    ADD COLUMN depends_on_period_id uuid,
    ADD COLUMN depends_on_version integer
        CHECK (depends_on_version IS NULL OR depends_on_version >= 1),
    ADD COLUMN depends_on_published_version integer
        CHECK (depends_on_published_version IS NULL OR depends_on_published_version >= 1),
    ADD CONSTRAINT roster_approval_depends_on_pair_check
        CHECK ((depends_on_period_id IS NULL) = (depends_on_version IS NULL)),
    ADD CONSTRAINT roster_approval_depends_on_pub_check
        CHECK (depends_on_published_version IS NULL OR depends_on_period_id IS NOT NULL),
    ADD CONSTRAINT roster_approval_depends_on_period_fkey
        FOREIGN KEY (tenant_id, ward_id, depends_on_period_id)
        REFERENCES schedule_period (tenant_id, ward_id, id);

CREATE INDEX roster_approval_depends_on_period_active_idx
    ON roster_approval (tenant_id, ward_id, depends_on_period_id)
    WHERE status IN ('pending_approval', 'approved') AND depends_on_period_id IS NOT NULL;
"""

FUNCTIONS_0018 = """
CREATE OR REPLACE FUNCTION claim_joint_solve_job(p_worker text, p_lease_seconds integer)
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
            (SELECT array_agg(DISTINCT w.ward_id ORDER BY w.ward_id)
               FROM joint_solve_job_ward w
              WHERE w.joint_job_id = j.id),
            '{}'::uuid[]
        );
END;
$$;
REVOKE ALL ON FUNCTION claim_joint_solve_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_joint_solve_job(text, integer) TO nsched_app;

CREATE OR REPLACE FUNCTION published_external_night_assignments(
    p_ward_id uuid,
    p_range_start date,
    p_range_end date
)
RETURNS TABLE (
    staff_code text,
    assignment_id text,
    work_date date,
    shift_code text,
    slot text,
    segments jsonb,
    source_ward_id uuid,
    source_period_id uuid,
    source_version integer
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
BEGIN
    IF v_tenant IS NULL
       OR p_ward_id IS NULL
       OR p_range_start IS NULL
       OR p_range_end IS NULL
       OR p_range_start > p_range_end
       OR app_actor_role() = 'nurse'
       OR NOT (p_ward_id = ANY(app_read_ward_ids()))
       OR NOT EXISTS (
           SELECT 1 FROM ward w
            WHERE w.id = p_ward_id AND w.tenant_id = v_tenant
       )
    THEN
        RETURN;
    END IF;

    RETURN QUERY
    WITH target_staff AS (
        SELECT s.id AS target_staff_id,
               s.code AS target_staff_code,
               nullif(trim(coalesce(s.employee_no, '')), '') AS emp_no
          FROM staff s
         WHERE s.tenant_id = v_tenant
           AND s.ward_id = p_ward_id
           AND s.archived_at IS NULL
    ),
    matched_staff AS (
        SELECT DISTINCT
               ts.target_staff_code,
               ms.ward_id AS source_ward_id,
               ms.code AS source_staff_code
          FROM target_staff ts
          JOIN staff ms
            ON ms.tenant_id = v_tenant
           AND (
               ms.id = ts.target_staff_id
               OR (
                   ts.emp_no IS NOT NULL
                   AND nullif(trim(coalesce(ms.employee_no, '')), '') = ts.emp_no
               )
           )
    ),
    pub_rosters AS (
        SELECT p.id AS period_id,
               p.ward_id AS source_ward_id,
               p.start_date,
               p.end_date,
               rv.version AS source_version,
               rv.assignments,
               rv.cells,
               si.problem AS solve_problem
          FROM schedule_period p
          JOIN roster_version rv
            ON rv.tenant_id = v_tenant
           AND rv.period_id = p.id
           AND rv.version = p.published_version
          LEFT JOIN solve_input si
            ON si.tenant_id = v_tenant
           AND si.id = rv.input_id
         WHERE p.tenant_id = v_tenant
           AND p.published_version IS NOT NULL
           AND p.start_date <= p_range_end
           AND p.end_date >= p_range_start
           AND p.ward_id IN (SELECT DISTINCT ms_w.source_ward_id FROM matched_staff ms_w)
    ),
    raw_items AS (
        SELECT ms.target_staff_code AS staff_code,
               coalesce(
                   nullif(a->>'assignment_id', ''),
                   'legacy:' || left(replace(pr.period_id::text, '-', ''), 12)
                       || ':' || left(ms.source_staff_code, 35)
                       || ':' || to_char((a->>'date')::date, 'YYYYMMDD')
               ) AS assignment_id,
               (a->>'date')::date AS work_date,
               a->>'shift_code' AS shift_code,
               coalesce(nullif(a->>'slot', ''), 'primary') AS slot,
               a->'segments' AS item_segments,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem
          FROM pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND a->>'staff' = ms.source_staff_code
           AND (a->>'date')::date BETWEEN p_range_start AND p_range_end
           AND coalesce(a->>'shift_code', '') <> ''
           AND coalesce((a->>'is_external_support')::boolean, false) = false

        UNION ALL

        SELECT ms.target_staff_code AS staff_code,
               'legacy:' || left(replace(pr.period_id::text, '-', ''), 12)
                   || ':' || left(ms.source_staff_code, 35)
                   || ':' || to_char((pr.start_date + (ord.idx - 1)::integer), 'YYYYMMDD')
                   AS assignment_id,
               (pr.start_date + (ord.idx - 1)::integer) AS work_date,
               ord.code AS shift_code,
               'primary'::text AS slot,
               NULL::jsonb AS item_segments,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem
          FROM pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL jsonb_array_elements_text(
             coalesce(pr.cells -> ms.source_staff_code, '[]'::jsonb)
         ) WITH ORDINALITY AS ord(code, idx)
         WHERE pr.assignments IS NULL
           AND pr.cells ? ms.source_staff_code
           AND ord.code <> ''
           AND (pr.start_date + (ord.idx - 1)::integer) BETWEEN p_range_start AND p_range_end
    ),
    resolved AS (
        SELECT ri.staff_code,
               ri.assignment_id,
               ri.work_date,
               ri.shift_code,
               ri.slot,
               CASE
                   WHEN jsonb_typeof(ri.item_segments) = 'array'
                        AND jsonb_array_length(ri.item_segments) > 0
                   THEN ri.item_segments
                   WHEN jsonb_typeof(si_st.elem->'segments') = 'array'
                        AND jsonb_array_length(si_st.elem->'segments') > 0
                   THEN si_st.elem->'segments'
                   WHEN jsonb_typeof(st.segments) = 'array'
                   THEN st.segments
                   ELSE '[]'::jsonb
               END AS segments,
               ri.source_ward_id,
               ri.source_period_id,
               ri.source_version,
               CASE
                   WHEN st.id IS NOT NULL AND st.archived_at IS NULL
                   THEN (st.is_night OR 'night' = ANY(st.tags))
                   WHEN si_st.elem IS NOT NULL
                   THEN (
                       coalesce((si_st.elem->>'is_night')::boolean, false)
                       OR EXISTS (
                           SELECT 1
                             FROM jsonb_array_elements_text(
                                 coalesce(si_st.elem->'tags', '[]'::jsonb)
                             ) AS t(tag)
                            WHERE t.tag = 'night'
                       )
                   )
                   WHEN st.id IS NOT NULL
                   THEN (st.is_night OR 'night' = ANY(st.tags))
                   ELSE false
               END AS is_night_shift
          FROM raw_items ri
          LEFT JOIN LATERAL (
              SELECT st_in.id, st_in.is_night, st_in.tags, st_in.segments, st_in.archived_at
                FROM shift_type st_in
               WHERE st_in.tenant_id = v_tenant
                 AND st_in.ward_id = ri.source_ward_id
                 AND st_in.code = ri.shift_code
               ORDER BY (st_in.archived_at IS NULL) DESC, st_in.version DESC
               LIMIT 1
          ) st ON true
          LEFT JOIN LATERAL (
              SELECT elem
                FROM jsonb_array_elements(
                    coalesce(ri.solve_problem->'shift_types', '[]'::jsonb)
                ) AS elem
               WHERE elem->>'code' = ri.shift_code
               LIMIT 1
          ) si_st ON true
    )
    SELECT DISTINCT ON (r.staff_code, r.assignment_id)
           r.staff_code::text,
           r.assignment_id::text,
           r.work_date,
           r.shift_code::text,
           r.slot::text,
           r.segments,
           r.source_ward_id,
           r.source_period_id,
           r.source_version
      FROM resolved r
     WHERE r.is_night_shift
     ORDER BY r.staff_code, r.assignment_id, r.work_date;
END;
$$;
REVOKE ALL ON FUNCTION published_external_night_assignments(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION published_external_night_assignments(uuid, date, date) TO nsched_app;
"""

FUNCTIONS_0017_RESTORE = """
CREATE OR REPLACE FUNCTION claim_joint_solve_job(p_worker text, p_lease_seconds integer)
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

CREATE OR REPLACE FUNCTION published_external_night_assignments(
    p_ward_id uuid,
    p_range_start date,
    p_range_end date
)
RETURNS TABLE (
    staff_code text,
    assignment_id text,
    work_date date,
    shift_code text,
    slot text,
    segments jsonb,
    source_ward_id uuid,
    source_period_id uuid,
    source_version integer
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
BEGIN
    IF v_tenant IS NULL
       OR p_ward_id IS NULL
       OR p_range_start IS NULL
       OR p_range_end IS NULL
       OR p_range_start > p_range_end
       OR app_actor_role() = 'nurse'
       OR NOT (p_ward_id = ANY(app_read_ward_ids()))
       OR NOT EXISTS (
           SELECT 1 FROM ward w
            WHERE w.id = p_ward_id AND w.tenant_id = v_tenant
       )
    THEN
        RETURN;
    END IF;

    RETURN QUERY
    WITH target_staff AS (
        SELECT s.id AS target_staff_id,
               s.code AS target_staff_code,
               nullif(trim(coalesce(s.employee_no, '')), '') AS emp_no
          FROM staff s
         WHERE s.tenant_id = v_tenant
           AND s.ward_id = p_ward_id
           AND s.archived_at IS NULL
    ),
    matched_staff AS (
        SELECT DISTINCT
               ts.target_staff_code,
               ms.ward_id AS source_ward_id,
               ms.code AS source_staff_code
          FROM target_staff ts
          JOIN staff ms
            ON ms.tenant_id = v_tenant
           AND (
               ms.id = ts.target_staff_id
               OR (
                   ts.emp_no IS NOT NULL
                   AND nullif(trim(coalesce(ms.employee_no, '')), '') = ts.emp_no
               )
           )
    ),
    pub_rosters AS (
        SELECT p.id AS period_id,
               p.ward_id AS source_ward_id,
               p.start_date,
               p.end_date,
               rv.version AS source_version,
               rv.assignments,
               rv.cells,
               si.problem AS solve_problem
          FROM schedule_period p
          JOIN roster_version rv
            ON rv.tenant_id = v_tenant
           AND rv.period_id = p.id
           AND rv.version = p.published_version
          LEFT JOIN solve_input si
            ON si.tenant_id = v_tenant
           AND si.id = rv.input_id
         WHERE p.tenant_id = v_tenant
           AND p.published_version IS NOT NULL
           AND p.start_date <= p_range_end
           AND p.end_date >= p_range_start
           AND p.ward_id IN (SELECT DISTINCT ms_w.source_ward_id FROM matched_staff ms_w)
    ),
    raw_items AS (
        SELECT ms.target_staff_code AS staff_code,
               coalesce(
                   nullif(a->>'assignment_id', ''),
                   'legacy:' || left(replace(pr.period_id::text, '-', ''), 12)
                       || ':' || left(ms.source_staff_code, 35)
                       || ':' || to_char((a->>'date')::date, 'YYYYMMDD')
               ) AS assignment_id,
               (a->>'date')::date AS work_date,
               a->>'shift_code' AS shift_code,
               coalesce(nullif(a->>'slot', ''), 'primary') AS slot,
               a->'segments' AS item_segments,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem
          FROM pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND a->>'staff' = ms.source_staff_code
           AND (a->>'date')::date BETWEEN p_range_start AND p_range_end
           AND coalesce(a->>'shift_code', '') <> ''

        UNION ALL

        SELECT ms.target_staff_code AS staff_code,
               'legacy:' || left(replace(pr.period_id::text, '-', ''), 12)
                   || ':' || left(ms.source_staff_code, 35)
                   || ':' || to_char((pr.start_date + (ord.idx - 1)::integer), 'YYYYMMDD')
                   AS assignment_id,
               (pr.start_date + (ord.idx - 1)::integer) AS work_date,
               ord.code AS shift_code,
               'primary'::text AS slot,
               NULL::jsonb AS item_segments,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem
          FROM pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL jsonb_array_elements_text(
             coalesce(pr.cells -> ms.source_staff_code, '[]'::jsonb)
         ) WITH ORDINALITY AS ord(code, idx)
         WHERE pr.assignments IS NULL
           AND pr.cells ? ms.source_staff_code
           AND ord.code <> ''
           AND (pr.start_date + (ord.idx - 1)::integer) BETWEEN p_range_start AND p_range_end
    ),
    resolved AS (
        SELECT ri.staff_code,
               ri.assignment_id,
               ri.work_date,
               ri.shift_code,
               ri.slot,
               CASE
                   WHEN jsonb_typeof(ri.item_segments) = 'array'
                        AND jsonb_array_length(ri.item_segments) > 0
                   THEN ri.item_segments
                   WHEN jsonb_typeof(si_st.elem->'segments') = 'array'
                        AND jsonb_array_length(si_st.elem->'segments') > 0
                   THEN si_st.elem->'segments'
                   WHEN jsonb_typeof(st.segments) = 'array'
                   THEN st.segments
                   ELSE '[]'::jsonb
               END AS segments,
               ri.source_ward_id,
               ri.source_period_id,
               ri.source_version,
               CASE
                   WHEN st.id IS NOT NULL AND st.archived_at IS NULL
                   THEN (st.is_night OR 'night' = ANY(st.tags))
                   WHEN si_st.elem IS NOT NULL
                   THEN (
                       coalesce((si_st.elem->>'is_night')::boolean, false)
                       OR EXISTS (
                           SELECT 1
                             FROM jsonb_array_elements_text(
                                 coalesce(si_st.elem->'tags', '[]'::jsonb)
                             ) AS t(tag)
                            WHERE t.tag = 'night'
                       )
                   )
                   WHEN st.id IS NOT NULL
                   THEN (st.is_night OR 'night' = ANY(st.tags))
                   ELSE false
               END AS is_night_shift
          FROM raw_items ri
          LEFT JOIN LATERAL (
              SELECT st_in.id, st_in.is_night, st_in.tags, st_in.segments, st_in.archived_at
                FROM shift_type st_in
               WHERE st_in.tenant_id = v_tenant
                 AND st_in.ward_id = ri.source_ward_id
                 AND st_in.code = ri.shift_code
               ORDER BY (st_in.archived_at IS NULL) DESC, st_in.version DESC
               LIMIT 1
          ) st ON true
          LEFT JOIN LATERAL (
              SELECT elem
                FROM jsonb_array_elements(
                    coalesce(ri.solve_problem->'shift_types', '[]'::jsonb)
                ) AS elem
               WHERE elem->>'code' = ri.shift_code
               LIMIT 1
          ) si_st ON true
    )
    SELECT DISTINCT ON (r.staff_code, r.assignment_id)
           r.staff_code::text,
           r.assignment_id::text,
           r.work_date,
           r.shift_code::text,
           r.slot::text,
           r.segments,
           r.source_ward_id,
           r.source_period_id,
           r.source_version
      FROM resolved r
     WHERE r.is_night_shift
     ORDER BY r.staff_code, r.assignment_id, r.work_date;
END;
$$;
REVOKE ALL ON FUNCTION published_external_night_assignments(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION published_external_night_assignments(uuid, date, date) TO nsched_app;
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(FUNCTIONS_0018)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE joint_solve_job, joint_solve_job_ward, roster_version, roster_approval
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (
                   SELECT 1 FROM joint_solve_job WHERE split_mode = 'fortnight_split'
               )
               OR EXISTS (
                   SELECT 1 FROM joint_solve_job_ward WHERE week_index = 2
               )
               OR EXISTS (
                   SELECT 1 FROM roster_version WHERE depends_on_period_id IS NOT NULL
               )
               OR EXISTS (
                   SELECT 1 FROM roster_approval WHERE depends_on_period_id IS NOT NULL
               )
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0018->0017 while fortnight split data exists';
            END IF;
        END $$;
    """)

    op.execute(FUNCTIONS_0017_RESTORE)

    op.execute("""
        DROP INDEX IF EXISTS roster_approval_depends_on_period_active_idx;
        ALTER TABLE roster_approval
            DROP CONSTRAINT IF EXISTS roster_approval_depends_on_period_fkey,
            DROP CONSTRAINT IF EXISTS roster_approval_depends_on_pub_check,
            DROP CONSTRAINT IF EXISTS roster_approval_depends_on_pair_check,
            DROP COLUMN IF EXISTS depends_on_published_version,
            DROP COLUMN IF EXISTS depends_on_version,
            DROP COLUMN IF EXISTS depends_on_period_id;

        DROP INDEX IF EXISTS roster_version_depends_on_period_idx;
        ALTER TABLE roster_version
            DROP CONSTRAINT IF EXISTS roster_version_depends_on_period_fkey,
            DROP CONSTRAINT IF EXISTS roster_version_depends_on_pub_check,
            DROP CONSTRAINT IF EXISTS roster_version_depends_on_pair_check,
            DROP COLUMN IF EXISTS depends_on_fingerprint,
            DROP COLUMN IF EXISTS depends_on_published_version,
            DROP COLUMN IF EXISTS depends_on_version,
            DROP COLUMN IF EXISTS depends_on_period_id;

        ALTER TABLE joint_solve_job_ward
            DROP CONSTRAINT IF EXISTS joint_solve_job_ward_job_ward_week_key;
        ALTER TABLE joint_solve_job_ward
            ADD CONSTRAINT joint_solve_job_ward_joint_job_id_ward_id_key
                UNIQUE (joint_job_id, ward_id);
        ALTER TABLE joint_solve_job_ward
            DROP COLUMN IF EXISTS week_index;

        ALTER TABLE joint_solve_job
            DROP COLUMN IF EXISTS split_mode;
    """)
