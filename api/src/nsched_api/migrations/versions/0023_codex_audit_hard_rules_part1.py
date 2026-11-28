"""Codex audit Batch 1A: frozen night helper priority, HR transfer continuations,
and read-only external support staff profiles (zero table/column changes; lossless downgrade).

Revision ID: 0023
Revises: 0022
"""

from __future__ import annotations

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

FUNCTIONS_UP = """
CREATE OR REPLACE FUNCTION public.published_external_night_assignments(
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
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
BEGIN
    IF v_tenant IS NULL
       OR p_ward_id IS NULL
       OR p_range_start IS NULL
       OR p_range_end IS NULL
       OR p_range_start > p_range_end
       OR (
           public.app_actor_role() IN (
               'nursing_dept',
               'dept_head_nurse',
               'head_nurse',
               'scheduler_specialist',
               'worker'
           )
       ) IS NOT TRUE
       OR (p_ward_id = ANY(public.app_read_ward_ids())) IS NOT TRUE
       OR NOT EXISTS (
           SELECT 1 FROM public.ward w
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
          FROM public.staff s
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
          JOIN public.staff ms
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
          FROM public.schedule_period p
          JOIN public.roster_version rv
            ON rv.tenant_id = v_tenant
           AND rv.period_id = p.id
           AND rv.version = p.published_version
          LEFT JOIN public.solve_input si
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
               a->'is_night' AS item_is_night,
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
               NULL::jsonb AS item_is_night,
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
                   WHEN jsonb_typeof(ri.item_is_night) = 'boolean'
                   THEN (ri.item_is_night)::boolean
                   WHEN si_st.elem IS NOT NULL
                   THEN (
                       CASE
                           WHEN si_st.elem ? 'is_night'
                           THEN coalesce((si_st.elem->>'is_night')::boolean, false)
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements_text(
                                     coalesce(si_st.elem->'tags', '[]'::jsonb)
                                 ) AS t(tag)
                                WHERE t.tag = 'night'
                           )
                           THEN true
                           WHEN st.id IS NOT NULL
                                AND st.is_night
                                AND NOT ('night' = ANY(st.tags))
                                AND NOT EXISTS (
                                    SELECT 1
                                      FROM jsonb_array_elements_text(
                                          coalesce(si_st.elem->'tags', '[]'::jsonb)
                                      ) AS t(tag)
                                     WHERE t.tag = 'day'
                                )
                                AND (
                                    jsonb_typeof(si_st.elem->'segments') <> 'array'
                                    OR jsonb_typeof(st.segments) <> 'array'
                                    OR si_st.elem->'segments' = st.segments
                                )
                           THEN true
                           ELSE false
                       END
                   )
                   WHEN st.id IS NOT NULL
                   THEN (st.is_night OR 'night' = ANY(st.tags))
                   ELSE false
               END AS is_night_shift
          FROM raw_items ri
          LEFT JOIN LATERAL (
              SELECT st_in.id, st_in.is_night, st_in.tags, st_in.segments, st_in.archived_at
                FROM public.shift_type st_in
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
REVOKE ALL ON FUNCTION public.published_external_night_assignments(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.published_external_night_assignments(uuid, date, date)
    TO nsched_app;

CREATE OR REPLACE FUNCTION public.transfer_staff_continuations(
    p_old_ward_id uuid,
    p_old_staff_id uuid,
    p_new_ward_id uuid,
    p_new_staff_id uuid
)
RETURNS TABLE (
    copied_restrictions integer,
    rebound_users integer
)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_tz text;
    v_today date;
    v_copied integer := 0;
    v_rebound integer := 0;
    v_user record;
BEGIN
    IF v_tenant IS NULL
       OR (public.app_actor_role() = 'nursing_dept') IS NOT TRUE
       OR p_old_ward_id IS NULL
       OR p_old_staff_id IS NULL
       OR p_new_ward_id IS NULL
       OR p_new_staff_id IS NULL
       OR p_old_ward_id = p_new_ward_id
       OR p_old_staff_id = p_new_staff_id
       OR (p_old_ward_id = ANY(public.app_write_ward_ids())) IS NOT TRUE
       OR (p_new_ward_id = ANY(public.app_write_ward_ids())) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Actor not authorized for transfer_staff_continuations'
            USING ERRCODE = '42501';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM public.staff s
         WHERE s.tenant_id = v_tenant
           AND s.ward_id = p_old_ward_id
           AND s.id = p_old_staff_id
    ) OR NOT EXISTS (
        SELECT 1 FROM public.staff s
         WHERE s.tenant_id = v_tenant
           AND s.ward_id = p_new_ward_id
           AND s.id = p_new_staff_id
           AND s.archived_at IS NULL
    ) THEN
        RAISE EXCEPTION 'Transfer staff records not found in authorized wards'
            USING ERRCODE = 'P0003';
    END IF;

    SELECT coalesce(w.timezone, 'Asia/Shanghai')
      INTO v_tz
      FROM public.ward w
     WHERE w.tenant_id = v_tenant AND w.id = p_new_ward_id;

    v_today := (pg_catalog.now() AT TIME ZONE coalesce(v_tz, 'Asia/Shanghai'))::date;

    WITH inserted AS (
        INSERT INTO public.staff_pregnancy_lactation (
            id, tenant_id, ward_id, staff_id, status_type, start_date, end_date, recorded_by
        )
        SELECT pg_catalog.gen_random_uuid(),
               v_tenant,
               p_new_ward_id,
               p_new_staff_id,
               pl.status_type,
               pl.start_date,
               pl.end_date,
               pl.recorded_by
          FROM public.staff_pregnancy_lactation pl
         WHERE pl.tenant_id = v_tenant
           AND pl.ward_id = p_old_ward_id
           AND pl.staff_id = p_old_staff_id
           AND pl.terminated_at IS NULL
           AND pl.end_date >= v_today
        RETURNING id
    )
    SELECT count(*)::integer INTO v_copied FROM inserted;

    UPDATE public.staff_support_ward
       SET revoked_at = pg_catalog.now()
     WHERE tenant_id = v_tenant
       AND staff_id = p_old_staff_id
       AND revoked_at IS NULL;

    FOR v_user IN
        UPDATE public.app_user
           SET staff_id = p_new_staff_id
         WHERE tenant_id = v_tenant
           AND staff_id = p_old_staff_id
        RETURNING id, role
    LOOP
        v_rebound := v_rebound + 1;
        IF v_user.role = 'nurse' THEN
            INSERT INTO public.user_ward (tenant_id, user_id, ward_id)
            VALUES (v_tenant, v_user.id, p_new_ward_id)
            ON CONFLICT (user_id, ward_id) DO NOTHING;

            DELETE FROM public.user_ward
             WHERE tenant_id = v_tenant
               AND user_id = v_user.id
               AND ward_id = p_old_ward_id
               AND p_old_ward_id IS DISTINCT FROM p_new_ward_id;
        END IF;
    END LOOP;

    RETURN QUERY SELECT v_copied, v_rebound;
END;
$$;
REVOKE ALL ON FUNCTION public.transfer_staff_continuations(uuid, uuid, uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.transfer_staff_continuations(uuid, uuid, uuid, uuid) TO nsched_app;

CREATE OR REPLACE FUNCTION public.external_support_staff_profiles(
    p_target_ward_id uuid
)
RETURNS TABLE (
    staff_id uuid,
    home_ward_id uuid,
    staff_code text,
    labels text[],
    pools text[],
    mentor_qualified boolean,
    archived_at timestamptz,
    has_active_grant boolean
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
BEGIN
    IF v_tenant IS NULL
       OR p_target_ward_id IS NULL
       OR (
           public.app_actor_role() IN (
               'nursing_dept',
               'dept_head_nurse',
               'head_nurse',
               'scheduler_specialist',
               'worker'
           )
       ) IS NOT TRUE
       OR (p_target_ward_id = ANY(public.app_read_ward_ids())) IS NOT TRUE
       OR NOT EXISTS (
           SELECT 1 FROM public.ward w
            WHERE w.id = p_target_ward_id AND w.tenant_id = v_tenant
       )
    THEN
        RETURN;
    END IF;

    RETURN QUERY
    SELECT s.id AS staff_id,
           s.ward_id AS home_ward_id,
           s.code::text AS staff_code,
           s.labels,
           s.pools,
           s.mentor_qualified,
           s.archived_at,
           bool_or(sw.revoked_at IS NULL AND s.archived_at IS NULL) AS has_active_grant
      FROM public.staff_support_ward sw
      JOIN public.staff s
        ON s.id = sw.staff_id
       AND s.tenant_id = sw.tenant_id
       AND s.ward_id = sw.home_ward_id
     WHERE sw.tenant_id = v_tenant
       AND sw.support_ward_id = p_target_ward_id
     GROUP BY s.id, s.ward_id, s.code, s.labels, s.pools, s.mentor_qualified, s.archived_at
     ORDER BY s.ward_id, s.code, s.id;
END;
$$;
REVOKE ALL ON FUNCTION public.external_support_staff_profiles(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.external_support_staff_profiles(uuid) TO nsched_app;
"""

FUNCTIONS_0018_RESTORE = """
DROP FUNCTION IF EXISTS external_support_staff_profiles(uuid);
DROP FUNCTION IF EXISTS transfer_staff_continuations(uuid, uuid, uuid, uuid);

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


def upgrade() -> None:
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    op.execute(FUNCTIONS_0018_RESTORE)
