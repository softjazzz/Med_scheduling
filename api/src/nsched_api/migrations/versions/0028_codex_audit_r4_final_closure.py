"""Codex Round-4 final closure (R4-A + R4-B): forward-only schema, privacy & finance hardening.

Preserves migrations 0023-0027 untouched and closes all R4-A and R4-B database-layer defects:
1. [R4-A P0-1/P0-3] Adds `published_external_night_audit(ward_id, range_start, range_end)` and
   `published_support_staff_night_audit(target_ward_id, range_start, range_end)` returning
   explicit 3-state `night_status` (`'true'`, `'false'`, `'unknown'`), and rebinds
   `published_external_night_assignments` to `night_status = 'true'`.
2. [R4-B P1-1] Extends `settlement_delta_record.original_record_kind` to allow `'roster_version'`
   and updates `sync_external_support_published_hours` to compute real Home-Ward authoritative
   `delta_amount_cents` (matching `night_allowance.py`), record `(rv.id, 'roster_version')`
   provenance, and keep attached draft/rejected claim totals synchronized.
3. [R4-B P1-2] Backfills `work_hour_entry.work_date_attributed = true` for pre-0027 (`fede21b` /
   0026) custom-key manual `actual_attendance` cross-midnight rows matching a `work_date - 1`
   cross-midnight non-actual shift in the same settlement month.
4. [R4-B P1-3] Restores underlying `org_assignment` rows alongside `specialist_delegation` for
   legacy merged same-scope delegations converted by 0027 without leaking foreign scopes.
5. [R4-B P1-4] Gates `external_support_staff_profiles(uuid).restriction_windows` strictly by
   `bool_or(sw.revoked_at IS NULL AND s.archived_at IS NULL)` so revoked support wards never see
   pregnancy/lactation restriction windows while keeping historical identity rows.

Revision ID: 0028
Revises: 0027
"""

from __future__ import annotations

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

FUNCTIONS_UP = """
-- 1. 3-state historical night audit for a ward's home staff (matches by staff_id or employee_no)
CREATE OR REPLACE FUNCTION public.published_external_night_audit(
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
    source_version integer,
    night_status text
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
               nullif(a->>'night_status', '') AS item_night_status,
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
               NULL::text AS item_night_status,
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
                   WHEN ri.item_night_status = 'unknown'
                   THEN 'unknown'::text
                   WHEN jsonb_typeof(ri.item_is_night) = 'boolean'
                   THEN CASE WHEN (ri.item_is_night)::boolean THEN 'true' ELSE 'false' END
                   WHEN si_st.elem IS NOT NULL
                   THEN (
                       CASE
                           WHEN jsonb_typeof(si_st.elem->'is_night') = 'boolean'
                           THEN CASE
                                    WHEN (si_st.elem->>'is_night')::boolean THEN 'true'
                                    ELSE 'false'
                                END
                           WHEN coalesce(si_st.elem->>'state', 'work') <> 'work'
                           THEN 'false'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements_text(
                                     coalesce(si_st.elem->'tags', '[]'::jsonb)
                                 ) AS t(tag)
                                WHERE t.tag = 'night'
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements(
                                     coalesce(ri.solve_problem->'rules', '[]'::jsonb)
                                 ) AS r
                                WHERE (
                                    r->>'id' IN (
                                        'gov-night-interval',
                                        'gov-monthly-night-max',
                                        'gov-consecutive-night-max'
                                    )
                                    OR r->>'id' LIKE ('%' || chr(58) || 'gov-night-interval%')
                                    OR r->>'id' LIKE ('%' || chr(58) || 'gov-monthly-night-max%')
                                    OR r->>'id' LIKE (
                                        '%' || chr(58) || 'gov-consecutive-night-max%'
                                    )
                                )
                                  AND EXISTS (
                                      SELECT 1
                                        FROM jsonb_array_elements_text(
                                            coalesce(r->'params'->'shifts'->'codes', '[]'::jsonb)
                                        ) AS c(code)
                                       WHERE c.code = ri.shift_code
                                  )
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements_text(
                                     coalesce(si_st.elem->'tags', '[]'::jsonb)
                                 ) AS t(tag)
                                WHERE t.tag IN ('day', 'rest', 'off', 'leave')
                           )
                           THEN 'false'
                           WHEN coalesce(
                                    ri.slot,
                                    coalesce(si_st.elem->>'slot', 'primary')
                                ) = 'primary'
                                AND EXISTS (
                                    SELECT 1
                                      FROM jsonb_array_elements(
                                          CASE
                                              WHEN jsonb_typeof(ri.item_segments) = 'array'
                                                   AND jsonb_array_length(ri.item_segments) > 0
                                              THEN ri.item_segments
                                              WHEN jsonb_typeof(si_st.elem->'segments') = 'array'
                                              THEN si_st.elem->'segments'
                                              ELSE '[]'::jsonb
                                          END
                                      ) AS seg
                                     WHERE (seg->>'start') IS NOT NULL
                                       AND (seg->>'end') IS NOT NULL
                                       AND (seg->>'end') <= (seg->>'start')
                                )
                           THEN 'true'
                           ELSE 'unknown'
                       END
                   )
                   WHEN st.id IS NOT NULL
                   THEN CASE
                            WHEN st.state <> 'work' THEN 'false'
                            WHEN (st.is_night OR 'night' = ANY(st.tags)) THEN 'true'
                            ELSE 'false'
                        END
                   WHEN coalesce(ri.slot, 'primary') = 'primary'
                        AND EXISTS (
                            SELECT 1
                              FROM jsonb_array_elements(
                                  CASE
                                      WHEN jsonb_typeof(ri.item_segments) = 'array'
                                      THEN ri.item_segments
                                      ELSE '[]'::jsonb
                                  END
                              ) AS seg
                             WHERE (seg->>'start') IS NOT NULL
                               AND (seg->>'end') IS NOT NULL
                               AND (seg->>'end') <= (seg->>'start')
                        )
                   THEN 'true'
                   ELSE 'unknown'
               END AS night_status
          FROM raw_items ri
          LEFT JOIN LATERAL (
              SELECT st_in.id, st_in.state, st_in.is_night, st_in.tags,
                     st_in.segments, st_in.archived_at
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
           r.source_version,
           r.night_status::text
      FROM resolved r
     WHERE r.night_status IN ('true', 'unknown')
     ORDER BY r.staff_code, r.assignment_id, r.work_date;
END;
$$;
REVOKE ALL ON FUNCTION public.published_external_night_audit(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.published_external_night_audit(uuid, date, date) TO nsched_app;

-- 2. Rebind published_external_night_assignments (exact 9-column signature & ACLs) to proven nights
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
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    SELECT a.staff_code,
           a.assignment_id,
           a.work_date,
           a.shift_code,
           a.slot,
           a.segments,
           a.source_ward_id,
           a.source_period_id,
           a.source_version
      FROM public.published_external_night_audit(p_ward_id, p_range_start, p_range_end) a
     WHERE a.night_status = 'true';
$$;
REVOKE ALL ON FUNCTION public.published_external_night_assignments(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.published_external_night_assignments(uuid, date, date)
    TO nsched_app;

-- 3. 3-state historical night audit for external supporters granted to p_target_ward_id
CREATE OR REPLACE FUNCTION public.published_support_staff_night_audit(
    p_target_ward_id uuid,
    p_range_start date,
    p_range_end date
)
RETURNS TABLE (
    staff_id uuid,
    home_ward_id uuid,
    staff_code text,
    assignment_id text,
    work_date date,
    shift_code text,
    slot text,
    segments jsonb,
    service_scope_id uuid,
    source_ward_id uuid,
    source_period_id uuid,
    source_version integer,
    night_status text
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
BEGIN
    IF v_tenant IS NULL
       OR p_target_ward_id IS NULL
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
       OR (p_target_ward_id = ANY(public.app_read_ward_ids())) IS NOT TRUE
       OR NOT EXISTS (
           SELECT 1 FROM public.ward w
            WHERE w.id = p_target_ward_id AND w.tenant_id = v_tenant
       )
    THEN
        RETURN;
    END IF;

    RETURN QUERY
    WITH target_staff AS (
        SELECT DISTINCT
               s.id AS target_staff_id,
               s.ward_id AS target_home_ward_id,
               s.code AS target_staff_code,
               nullif(trim(coalesce(s.employee_no, '')), '') AS emp_no
          FROM public.staff_support_ward sw
          JOIN public.staff s
            ON s.id = sw.staff_id
           AND s.tenant_id = sw.tenant_id
           AND s.ward_id = sw.home_ward_id
         WHERE sw.tenant_id = v_tenant
           AND sw.support_ward_id = p_target_ward_id
           AND sw.revoked_at IS NULL
           AND s.archived_at IS NULL
    ),
    matched_staff AS (
        SELECT DISTINCT
               ts.target_staff_id,
               ts.target_home_ward_id,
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
    all_pub_rosters AS (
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
    ),
    home_raw AS (
        SELECT ms.target_staff_id,
               ms.target_home_ward_id,
               ms.target_staff_code AS staff_code,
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
               nullif(a->>'night_status', '') AS item_night_status,
               CASE
                   WHEN (a->'service_scope'->>'level') = 'ward'
                        AND (a->'service_scope'->>'id')
                            ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                   THEN (a->'service_scope'->>'id')::uuid
                   ELSE pr.source_ward_id
               END AS service_scope_id,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               0 AS src_priority
          FROM all_pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND a->>'staff' = ms.source_staff_code
           AND (a->>'date')::date BETWEEN p_range_start AND p_range_end
           AND coalesce(a->>'shift_code', '') <> ''
           AND coalesce((a->>'is_external_support')::boolean, false) = false

        UNION ALL

        SELECT ms.target_staff_id,
               ms.target_home_ward_id,
               ms.target_staff_code AS staff_code,
               'legacy:' || left(replace(pr.period_id::text, '-', ''), 12)
                   || ':' || left(ms.source_staff_code, 35)
                   || ':' || to_char((pr.start_date + (ord.idx - 1)::integer), 'YYYYMMDD')
                   AS assignment_id,
               (pr.start_date + (ord.idx - 1)::integer) AS work_date,
               ord.code AS shift_code,
               'primary'::text AS slot,
               NULL::jsonb AS item_segments,
               NULL::jsonb AS item_is_night,
               NULL::text AS item_night_status,
               pr.source_ward_id AS service_scope_id,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               0 AS src_priority
          FROM all_pub_rosters pr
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
    ext_mirror_raw AS (
        SELECT ts.target_staff_id,
               ts.target_home_ward_id,
               ts.target_staff_code AS staff_code,
               coalesce(
                   nullif(a->>'assignment_id', ''),
                   'ext:' || left(replace(pr.period_id::text, '-', ''), 12)
                       || ':' || left(ts.target_staff_code, 35)
                       || ':' || to_char((a->>'date')::date, 'YYYYMMDD')
               ) AS assignment_id,
               (a->>'date')::date AS work_date,
               a->>'shift_code' AS shift_code,
               coalesce(nullif(a->>'slot', ''), 'primary') AS slot,
               a->'segments' AS item_segments,
               a->'is_night' AS item_is_night,
               nullif(a->>'night_status', '') AS item_night_status,
               pr.source_ward_id AS service_scope_id,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               1 AS src_priority
          FROM all_pub_rosters pr
          CROSS JOIN target_staff ts
          CROSS JOIN LATERAL jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND coalesce((a->>'is_external_support')::boolean, false) = true
           AND (
               (a->>'staff_id') = ts.target_staff_id::text
               OR (
                   (a->>'home_ward_id') = ts.target_home_ward_id::text
                   AND (a->>'staff') = ts.target_staff_code
               )
           )
           AND (a->>'date')::date BETWEEN p_range_start AND p_range_end
           AND coalesce(a->>'shift_code', '') <> ''
    ),
    raw_items AS (
        SELECT * FROM home_raw
        UNION ALL
        SELECT * FROM ext_mirror_raw
    ),
    resolved AS (
        SELECT ri.target_staff_id AS staff_id,
               ri.target_home_ward_id AS home_ward_id,
               ri.staff_code,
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
               ri.service_scope_id,
               ri.source_ward_id,
               ri.source_period_id,
               ri.source_version,
               ri.src_priority,
               CASE
                   WHEN ri.item_night_status = 'unknown'
                   THEN 'unknown'::text
                   WHEN jsonb_typeof(ri.item_is_night) = 'boolean'
                   THEN CASE WHEN (ri.item_is_night)::boolean THEN 'true' ELSE 'false' END
                   WHEN si_st.elem IS NOT NULL
                   THEN (
                       CASE
                           WHEN jsonb_typeof(si_st.elem->'is_night') = 'boolean'
                           THEN CASE
                                    WHEN (si_st.elem->>'is_night')::boolean THEN 'true'
                                    ELSE 'false'
                                END
                           WHEN coalesce(si_st.elem->>'state', 'work') <> 'work'
                           THEN 'false'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements_text(
                                     coalesce(si_st.elem->'tags', '[]'::jsonb)
                                 ) AS t(tag)
                                WHERE t.tag = 'night'
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements(
                                     coalesce(ri.solve_problem->'rules', '[]'::jsonb)
                                 ) AS r
                                WHERE (
                                    r->>'id' IN (
                                        'gov-night-interval',
                                        'gov-monthly-night-max',
                                        'gov-consecutive-night-max'
                                    )
                                    OR r->>'id' LIKE ('%' || chr(58) || 'gov-night-interval%')
                                    OR r->>'id' LIKE ('%' || chr(58) || 'gov-monthly-night-max%')
                                    OR r->>'id' LIKE (
                                        '%' || chr(58) || 'gov-consecutive-night-max%'
                                    )
                                )
                                  AND EXISTS (
                                      SELECT 1
                                        FROM jsonb_array_elements_text(
                                            coalesce(r->'params'->'shifts'->'codes', '[]'::jsonb)
                                        ) AS c(code)
                                       WHERE c.code = ri.shift_code
                                  )
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements_text(
                                     coalesce(si_st.elem->'tags', '[]'::jsonb)
                                 ) AS t(tag)
                                WHERE t.tag IN ('day', 'rest', 'off', 'leave')
                           )
                           THEN 'false'
                           WHEN coalesce(
                                    ri.slot,
                                    coalesce(si_st.elem->>'slot', 'primary')
                                ) = 'primary'
                                AND EXISTS (
                                    SELECT 1
                                      FROM jsonb_array_elements(
                                          CASE
                                              WHEN jsonb_typeof(ri.item_segments) = 'array'
                                                   AND jsonb_array_length(ri.item_segments) > 0
                                              THEN ri.item_segments
                                              WHEN jsonb_typeof(si_st.elem->'segments') = 'array'
                                              THEN si_st.elem->'segments'
                                              ELSE '[]'::jsonb
                                          END
                                      ) AS seg
                                     WHERE (seg->>'start') IS NOT NULL
                                       AND (seg->>'end') IS NOT NULL
                                       AND (seg->>'end') <= (seg->>'start')
                                )
                           THEN 'true'
                           ELSE 'unknown'
                       END
                   )
                   WHEN st.id IS NOT NULL
                   THEN CASE
                            WHEN st.state <> 'work' THEN 'false'
                            WHEN (st.is_night OR 'night' = ANY(st.tags)) THEN 'true'
                            ELSE 'false'
                        END
                   WHEN coalesce(ri.slot, 'primary') = 'primary'
                        AND EXISTS (
                            SELECT 1
                              FROM jsonb_array_elements(
                                  CASE
                                      WHEN jsonb_typeof(ri.item_segments) = 'array'
                                      THEN ri.item_segments
                                      ELSE '[]'::jsonb
                                  END
                              ) AS seg
                             WHERE (seg->>'start') IS NOT NULL
                               AND (seg->>'end') IS NOT NULL
                               AND (seg->>'end') <= (seg->>'start')
                        )
                   THEN 'true'
                   ELSE 'unknown'
               END AS night_status
          FROM raw_items ri
          LEFT JOIN LATERAL (
              SELECT st_in.id, st_in.state, st_in.is_night, st_in.tags,
                     st_in.segments, st_in.archived_at
                FROM public.shift_type st_in
               WHERE st_in.tenant_id = v_tenant
                 AND st_in.ward_id = ri.service_scope_id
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
    SELECT DISTINCT ON (r.staff_id, r.work_date, r.slot)
           r.staff_id,
           r.home_ward_id,
           r.staff_code::text,
           r.assignment_id::text,
           r.work_date,
           r.shift_code::text,
           r.slot::text,
           r.segments,
           r.service_scope_id,
           r.source_ward_id,
           r.source_period_id,
           r.source_version,
           r.night_status::text
      FROM resolved r
     WHERE r.night_status IN ('true', 'unknown')
     ORDER BY r.staff_id, r.work_date, r.slot, r.src_priority ASC, r.source_ward_id,
              r.assignment_id;
END;
$$;
REVOKE ALL ON FUNCTION public.published_support_staff_night_audit(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.published_support_staff_night_audit(uuid, date, date)
    TO nsched_app;

-- 4. Privacy-safe target-ward night governance helper for home-ward float-out validation under RLS
CREATE OR REPLACE FUNCTION public.float_out_target_ward_night_governance(
    p_home_ward_id uuid,
    p_target_ward_id uuid
)
RETURNS TABLE (
    has_gov_config boolean,
    night_interval_hours integer,
    monthly_night_max integer,
    consecutive_night_max integer
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_dept_id uuid;
    v_dept_campus_id uuid;
    v_has_gov boolean := false;
    v_night_interval integer := 48;
    v_monthly_max integer := 8;
    v_consec_max integer := 3;
    v_rec record;
BEGIN
    IF v_tenant IS NULL
       OR p_home_ward_id IS NULL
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
       OR (p_home_ward_id = ANY(public.app_read_ward_ids())) IS NOT TRUE
       OR NOT EXISTS (
           SELECT 1 FROM public.ward w
            WHERE w.id = p_home_ward_id AND w.tenant_id = v_tenant
       )
       OR NOT EXISTS (
           SELECT 1 FROM public.ward w
            WHERE w.id = p_target_ward_id AND w.tenant_id = v_tenant
       )
       OR NOT EXISTS (
           SELECT 1
             FROM public.staff_support_ward sw
             JOIN public.staff s
               ON s.id = sw.staff_id
              AND s.tenant_id = sw.tenant_id
              AND s.ward_id = sw.home_ward_id
            WHERE sw.tenant_id = v_tenant
              AND sw.home_ward_id = p_home_ward_id
              AND sw.support_ward_id = p_target_ward_id
              AND sw.revoked_at IS NULL
              AND s.archived_at IS NULL
       )
    THEN
        RETURN;
    END IF;

    SELECT w.department_id, d.campus_id
      INTO v_dept_id, v_dept_campus_id
      FROM public.ward w
      LEFT JOIN public.department d
        ON d.id = w.department_id
       AND d.tenant_id = w.tenant_id
     WHERE w.id = p_target_ward_id
       AND w.tenant_id = v_tenant;

    FOR v_rec IN
        WITH chain AS (
            SELECT 1 AS ord_group,
                   ''::text AS ord_tie,
                   'tenant'::text AS scope_level,
                   v_tenant AS scope_id
            UNION ALL
            SELECT 2 AS ord_group,
                   ws.site_id::text AS ord_tie,
                   'campus'::text AS scope_level,
                   ws.site_id AS scope_id
              FROM public.ward_site ws
             WHERE ws.tenant_id = v_tenant
               AND ws.ward_id = p_target_ward_id
               AND (v_dept_campus_id IS NULL OR ws.site_id <> v_dept_campus_id)
            UNION ALL
            SELECT 3 AS ord_group,
                   v_dept_campus_id::text AS ord_tie,
                   'campus'::text AS scope_level,
                   v_dept_campus_id AS scope_id
             WHERE v_dept_campus_id IS NOT NULL
            UNION ALL
            SELECT 4 AS ord_group,
                   v_dept_id::text AS ord_tie,
                   'department'::text AS scope_level,
                   v_dept_id AS scope_id
             WHERE v_dept_id IS NOT NULL
            UNION ALL
            SELECT 5 AS ord_group,
                   p_target_ward_id::text AS ord_tie,
                   'ward'::text AS scope_level,
                   p_target_ward_id AS scope_id
        )
        SELECT r.night_interval_hours,
               r.monthly_night_max,
               r.consecutive_night_max
          FROM chain c
          JOIN public.rule_governance_switch r
            ON r.tenant_id = v_tenant
           AND r.scope_level = c.scope_level
           AND r.scope_id = c.scope_id
         ORDER BY c.ord_group ASC, c.ord_tie ASC
    LOOP
        v_has_gov := true;
        IF v_rec.night_interval_hours IS NOT NULL THEN
            v_night_interval := v_rec.night_interval_hours;
        END IF;
        IF v_rec.monthly_night_max IS NOT NULL THEN
            v_monthly_max := v_rec.monthly_night_max;
        END IF;
        IF v_rec.consecutive_night_max IS NOT NULL THEN
            v_consec_max := v_rec.consecutive_night_max;
        END IF;
    END LOOP;

    RETURN QUERY
    SELECT v_has_gov, v_night_interval, v_monthly_max, v_consec_max;
END;
$$;
REVOKE ALL ON FUNCTION public.float_out_target_ward_night_governance(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.float_out_target_ward_night_governance(uuid, uuid)
    TO nsched_app;
"""

FUNCTIONS_DOWN = """
-- Restore 0027 definition of published_external_night_assignments verbatim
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
                           WHEN EXISTS (
                               SELECT 1
                                 FROM jsonb_array_elements(
                                     coalesce(ri.solve_problem->'rules', '[]'::jsonb)
                                 ) AS r
                                WHERE (
                                    r->>'id' IN (
                                        'gov-night-interval',
                                        'gov-monthly-night-max',
                                        'gov-consecutive-night-max'
                                    )
                                    OR r->>'id' LIKE ('%' || chr(58) || 'gov-night-interval%')
                                    OR r->>'id' LIKE ('%' || chr(58) || 'gov-monthly-night-max%')
                                    OR r->>'id' LIKE (
                                        '%' || chr(58) || 'gov-consecutive-night-max%'
                                    )
                                )
                                  AND EXISTS (
                                      SELECT 1
                                        FROM jsonb_array_elements_text(
                                            coalesce(r->'params'->'shifts'->'codes', '[]'::jsonb)
                                        ) AS c(code)
                                       WHERE c.code = ri.shift_code
                                  )
                           )
                           THEN true
                           WHEN coalesce(si_st.elem->>'state', 'work') = 'work'
                                AND coalesce(si_st.elem->>'slot', 'primary') = 'primary'
                                AND NOT EXISTS (
                                    SELECT 1
                                      FROM jsonb_array_elements_text(
                                          coalesce(si_st.elem->'tags', '[]'::jsonb)
                                      ) AS t(tag)
                                     WHERE t.tag = 'day'
                                )
                                AND EXISTS (
                                    SELECT 1
                                      FROM jsonb_array_elements(
                                          CASE
                                              WHEN jsonb_typeof(ri.item_segments) = 'array'
                                                   AND jsonb_array_length(ri.item_segments) > 0
                                              THEN ri.item_segments
                                              WHEN jsonb_typeof(si_st.elem->'segments') = 'array'
                                              THEN si_st.elem->'segments'
                                              ELSE '[]'::jsonb
                                          END
                                      ) AS seg
                                     WHERE (seg->>'start') IS NOT NULL
                                       AND (seg->>'end') IS NOT NULL
                                       AND (seg->>'end') <= (seg->>'start')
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

DROP FUNCTION IF EXISTS public.float_out_target_ward_night_governance(uuid, uuid);
DROP FUNCTION IF EXISTS public.published_support_staff_night_audit(uuid, date, date);
DROP FUNCTION IF EXISTS public.published_external_night_audit(uuid, date, date);
"""

R4B_SCHEMA_AND_BACKFILL_UP = """
-- 1. [P1-1] Allow 'roster_version' as a traceable settlement_delta_record source entity
ALTER TABLE public.settlement_delta_record
    DROP CONSTRAINT IF EXISTS settlement_delta_record_original_record_kind_check;
ALTER TABLE public.settlement_delta_record
    ADD CONSTRAINT settlement_delta_record_original_record_kind_check CHECK (
        original_record_kind IN (
            'work_hour_entry',
            'night_allowance_item',
            'oncall_event',
            'change_request',
            'attendance_punch',
            'roster_version'
        )
    );

-- 2. [P1-2] Backfill work_date_attributed=true for pre-0027 (fede21b / 0026) custom-key manual
--    actual_attendance cross-midnight rows whose work_date already stores shift_end_date:
--    (a) Causal era check: row created strictly after migration 0026's partial unique index
--        (pg_index.xmin is never rewritten by ANALYZE/VACUUM, distinguishing 0026->0028 rows
--        from pre-0026 / 0022 rows even for consecutive unplanned + planned nights).
--    (b) Structural fallback (safe after pg_dump/pg_restore or VACUUM FREEZE): matches a
--        non-actual cross-midnight shift at work_date - 1 in the same settlement_month when
--        either no non-actual shift starts on work_date OR no actual_attendance occupies
--        work_date - 1 (covering both single and consecutive planned nights).
ALTER TABLE public.work_hour_entry
    DISABLE TRIGGER trg_guard_settled_work_hour_immutability;
UPDATE public.work_hour_entry w
   SET work_date_attributed = true
 WHERE w.source_kind = 'actual_attendance'
   AND w.is_cross_midnight IS TRUE
   AND w.work_date_attributed IS FALSE
   AND NOT w.is_superseded
   AND pg_catalog.to_char(w.work_date, 'YYYY-MM') = pg_catalog.btrim(w.settlement_month)
   AND (
       EXISTS (
           SELECT 1
             FROM pg_catalog.pg_class c
             JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
            WHERE n.nspname = 'public'
              AND c.relname = 'attendance_punch_record_active_external_punch_uidx'
              AND pg_catalog.age(i.xmin) > pg_catalog.age(w.xmin)
       )
       OR (
           EXISTS (
               SELECT 1
                 FROM public.work_hour_entry p
                WHERE p.tenant_id = w.tenant_id
                  AND p.staff_id = w.staff_id
                  AND p.settlement_month = w.settlement_month
                  AND NOT p.is_superseded
                  AND p.is_cross_midnight IS TRUE
                  AND p.source_kind <> 'actual_attendance'
                  AND p.work_date = w.work_date - 1
           )
           AND (
               NOT EXISTS (
                   SELECT 1
                     FROM public.work_hour_entry p2
                    WHERE p2.tenant_id = w.tenant_id
                      AND p2.staff_id = w.staff_id
                      AND p2.settlement_month = w.settlement_month
                      AND NOT p2.is_superseded
                      AND p2.is_cross_midnight IS TRUE
                      AND p2.source_kind <> 'actual_attendance'
                      AND p2.work_date = w.work_date
               )
               OR NOT EXISTS (
                   SELECT 1
                     FROM public.work_hour_entry a_prev
                    WHERE a_prev.tenant_id = w.tenant_id
                      AND a_prev.staff_id = w.staff_id
                      AND a_prev.settlement_month = w.settlement_month
                      AND NOT a_prev.is_superseded
                      AND a_prev.is_cross_midnight IS TRUE
                      AND a_prev.source_kind = 'actual_attendance'
                      AND a_prev.work_date = w.work_date - 1
               )
           )
       )
   );
ALTER TABLE public.work_hour_entry
    ENABLE TRIGGER trg_guard_settled_work_hour_immutability;

-- 3. [P1-3] Restore underlying org_assignment rows alongside specialist_delegation for legacy
--    merged same-scope delegations converted by 0027 without granting org_assignment on foreign
--    delegated scopes.
-- 3a. head_nurse home wards backed by user_ward
INSERT INTO public.user_org_scope (
    id, tenant_id, user_id, scope_level, scope_id,
    access_mode, allow_cross_ward_copy, grant_kind, granted_by, granted_at
)
SELECT pg_catalog.gen_random_uuid(), s.tenant_id, s.user_id, 'ward', s.scope_id,
       'write', false, 'org_assignment', s.granted_by, s.granted_at
  FROM public.user_org_scope s
  JOIN public.app_user u
    ON u.id = s.user_id
   AND u.tenant_id = s.tenant_id
 WHERE u.role = 'head_nurse'
   AND s.scope_level = 'ward'
   AND s.grant_kind = 'specialist_delegation'
   AND s.revoked_at IS NULL
   AND EXISTS (
       SELECT 1
         FROM public.user_ward uw
        WHERE uw.tenant_id = s.tenant_id
          AND uw.user_id = s.user_id
          AND uw.ward_id = s.scope_id
   )
   AND NOT EXISTS (
       SELECT 1
         FROM public.user_org_scope oa
        WHERE oa.tenant_id = s.tenant_id
          AND oa.user_id = s.user_id
          AND oa.scope_level = 'ward'
          AND oa.scope_id = s.scope_id
          AND oa.grant_kind = 'org_assignment'
          AND oa.revoked_at IS NULL
   );

-- 3b. dept_head_nurse home department whose single org_assignment row was merged & flipped by 0027
WITH dh_candidates AS (
    SELECT s.id,
           s.tenant_id,
           s.user_id,
           s.scope_id,
           s.access_mode,
           s.granted_by,
           s.granted_at,
           (
               (
                   u.staff_id IS NOT NULL
                   AND EXISTS (
                       SELECT 1
                         FROM public.staff st
                         JOIN public.ward w
                           ON w.id = st.ward_id
                          AND w.tenant_id = st.tenant_id
                        WHERE st.id = u.staff_id
                          AND st.tenant_id = u.tenant_id
                          AND w.department_id = s.scope_id
                   )
               )
               OR EXISTS (
                   SELECT 1
                     FROM public.user_ward uw
                     JOIN public.ward w
                       ON w.id = uw.ward_id
                      AND w.tenant_id = uw.tenant_id
                    WHERE uw.user_id = u.id
                      AND uw.tenant_id = u.tenant_id
                      AND w.department_id = s.scope_id
               )
           ) AS matches_home_link,
           row_number() OVER (
               PARTITION BY s.tenant_id, s.user_id
               ORDER BY s.granted_at ASC, s.id ASC
           ) AS rn
      FROM public.user_org_scope s
      JOIN public.app_user u
        ON u.id = s.user_id
       AND u.tenant_id = s.tenant_id
     WHERE u.role = 'dept_head_nurse'
       AND s.scope_level = 'department'
       AND s.grant_kind = 'specialist_delegation'
       AND s.revoked_at IS NULL
       AND NOT EXISTS (
           SELECT 1
             FROM public.user_org_scope oa
            WHERE oa.tenant_id = s.tenant_id
              AND oa.user_id = s.user_id
              AND oa.scope_level = 'department'
              AND oa.scope_id = s.scope_id
              AND oa.grant_kind = 'org_assignment'
              AND oa.revoked_at IS NULL
       )
)
INSERT INTO public.user_org_scope (
    id, tenant_id, user_id, scope_level, scope_id,
    access_mode, allow_cross_ward_copy, grant_kind, granted_by, granted_at
)
SELECT pg_catalog.gen_random_uuid(), c.tenant_id, c.user_id, 'department', c.scope_id,
       c.access_mode, false, 'org_assignment', c.granted_by, c.granted_at
  FROM dh_candidates c
 WHERE c.matches_home_link
    OR (
        c.rn = 1
        AND NOT EXISTS (
            SELECT 1
              FROM public.user_org_scope oa_any
             WHERE oa_any.tenant_id = c.tenant_id
               AND oa_any.user_id = c.user_id
               AND oa_any.scope_level = 'department'
               AND oa_any.grant_kind = 'org_assignment'
               AND oa_any.revoked_at IS NULL
        )
        AND NOT EXISTS (
            SELECT 1
              FROM dh_candidates c2
             WHERE c2.tenant_id = c.tenant_id
               AND c2.user_id = c.user_id
               AND c2.matches_home_link
        )
    );
"""

R4B_FUNCTIONS_UP = """
-- 1. [P1-4] Gate external_support_staff_profiles.restriction_windows strictly by active grant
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
    has_active_grant boolean,
    restriction_windows jsonb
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
           bool_or(sw.revoked_at IS NULL AND s.archived_at IS NULL) AS has_active_grant,
           CASE
               WHEN bool_or(sw.revoked_at IS NULL AND s.archived_at IS NULL)
               THEN coalesce(
                   (
                       SELECT jsonb_agg(
                                  jsonb_build_object(
                                      'start', pl.start_date,
                                      'end', pl.end_date
                                  )
                                  ORDER BY pl.start_date, pl.end_date
                              )
                         FROM public.staff_pregnancy_lactation pl
                        WHERE pl.tenant_id = v_tenant
                          AND pl.ward_id = s.ward_id
                          AND pl.staff_id = s.id
                          AND pl.terminated_at IS NULL
                   ),
                   '[]'::jsonb
               )
               ELSE '[]'::jsonb
           END AS restriction_windows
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

-- 2. [P1-1] Compute real Home-Ward authoritative delta_amount_cents, link traceable
--    (rv.id, 'roster_version'), and keep attached draft/rejected claim totals synchronized.
CREATE OR REPLACE FUNCTION public.sync_external_support_published_hours(
    p_host_ward_id uuid,
    p_period_id uuid,
    p_pub_ver integer,
    p_entries jsonb
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_role text := public.app_actor_role();
    v_actor uuid := public.app_actor_user_id();
    v_period_start date;
    v_period_end date;
    v_cur_pub_ver integer;
    v_rv_id uuid;
    v_rv_assignments jsonb;
    v_lock_key text;
    v_old record;
    v_key record;
    v_item jsonb;
    v_matched_assign jsonb;
    v_st record;
    v_slot text;
    v_state text;
    v_segs jsonb;
    v_seg_minutes integer;
    v_seg_cross boolean;
    v_alt_workload integer;
    v_alt_cross boolean;
    v_expected_paid integer;
    v_expected_workload integer;
    v_expected_perf integer;
    v_expected_night_elig boolean;
    v_staff_id uuid;
    v_staff_code text;
    v_home_ward_id uuid;
    v_work_date date;
    v_month text;
    v_idem_key text;
    v_shift_code text;
    v_tmpl_id uuid;
    v_tmpl_ver integer;
    v_workload integer;
    v_perf integer;
    v_is_night boolean;
    v_night_elig boolean;
    v_ot_elig boolean;
    v_perf_elig boolean;
    v_is_cross boolean;
    v_note text;
    v_host_settled boolean;
    v_home_settled boolean;
    v_entry_id uuid;
    v_desired_workload integer;
    v_desired_perf integer;
    v_desired_night integer;
    v_desired_amount integer;
    v_booked_whe_workload integer;
    v_booked_whe_perf integer;
    v_booked_whe_night integer;
    v_booked_whe_amount integer;
    v_booked_delta_workload integer;
    v_booked_delta_perf integer;
    v_booked_delta_night integer;
    v_booked_delta_amount integer;
    v_delta_workload integer;
    v_delta_perf integer;
    v_delta_night integer;
    v_delta_amount integer;
    v_home_dept_id uuid;
    v_home_campuses uuid[];
    v_staff_level text;
    v_ws_enabled boolean;
    v_overridable text[];
    v_rule_row record;
    v_duty_rec record;
    v_std_rec record;
    v_home_st record;
    v_mult numeric;
    v_is_summer boolean;
    v_start_md integer;
    v_end_md integer;
    v_cur_md integer;
    v_duty_amt integer;
    v_target_date date;
    v_target_month text;
    v_iter integer;
    v_draft_claim_id uuid;
    v_draft_base_cents bigint;
    v_new_delta_sum bigint;
    v_init_status text;
    v_key_prefix text;
    v_corr_key text;
    v_delta_id uuid;
    v_created_count integer := 0;
    v_existing_count integer := 0;
    v_skipped_settled_count integer := 0;
    v_created_delta_count integer := 0;
    v_existing_delta_count integer := 0;
    v_entries jsonb := coalesce(p_entries, '[]'::jsonb);
    v_period_delta_prefix text;
BEGIN
    IF v_tenant IS NULL
       OR v_actor IS NULL
       OR p_host_ward_id IS NULL
       OR p_period_id IS NULL
       OR p_pub_ver IS NULL
       OR jsonb_typeof(v_entries) <> 'array'
       OR (v_role IN ('head_nurse', 'dept_head_nurse', 'nursing_dept', 'scheduler_specialist'))
          IS NOT TRUE
       OR (p_host_ward_id = ANY(public.app_write_ward_ids())) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Unauthorized external support published hours sync'
            USING ERRCODE = '42501';
    END IF;

    SELECT sp.start_date, sp.end_date, sp.published_version, rv.id, rv.assignments
      INTO v_period_start, v_period_end, v_cur_pub_ver, v_rv_id, v_rv_assignments
      FROM public.schedule_period sp
      JOIN public.roster_version rv
        ON rv.tenant_id = sp.tenant_id
       AND rv.period_id = sp.id
       AND rv.version = sp.published_version
     WHERE sp.tenant_id = v_tenant
       AND sp.ward_id = p_host_ward_id
       AND sp.id = p_period_id;

    IF NOT FOUND
       OR v_cur_pub_ver IS DISTINCT FROM p_pub_ver
    THEN
        RAISE EXCEPTION 'Unauthorized external support published hours sync'
            USING ERRCODE = '42501';
    END IF;

    v_rv_assignments := coalesce(v_rv_assignments, '[]'::jsonb);
    IF jsonb_typeof(v_rv_assignments) <> 'array' THEN
        RAISE EXCEPTION 'Invalid published roster assignments payload'
            USING ERRCODE = '42501';
    END IF;

    -- Pre-validate every incoming entry against schedule_period bounds, support grant history,
    -- published roster_version.assignments, and host ward shift_type definitions.
    FOR v_item IN SELECT value FROM jsonb_array_elements(v_entries)
    LOOP
        IF jsonb_typeof(v_item) <> 'object'
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'staff_id', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'home_ward_id', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'work_date', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'settlement_month', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'idempotency_key', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'shift_code', '')), '') IS NULL
        THEN
            RAISE EXCEPTION 'Invalid external support entry payload'
                USING ERRCODE = '42501';
        END IF;

        v_staff_id := (v_item->>'staff_id')::uuid;
        v_home_ward_id := (v_item->>'home_ward_id')::uuid;
        v_work_date := (v_item->>'work_date')::date;
        v_month := pg_catalog.btrim(v_item->>'settlement_month');
        v_shift_code := v_item->>'shift_code';
        v_workload := coalesce((v_item->>'workload_minutes')::integer, 0);
        v_perf := coalesce((v_item->>'performance_minutes')::integer, 0);
        v_is_night := coalesce((v_item->>'is_night')::boolean, false);
        v_night_elig := coalesce((v_item->>'night_allowance_eligible')::boolean, false);
        v_is_cross := coalesce((v_item->>'is_cross_midnight')::boolean, false);

        IF v_home_ward_id = p_host_ward_id
           OR v_work_date < v_period_start
           OR v_work_date > v_period_end
           OR v_month NOT IN (
               pg_catalog.to_char(v_work_date, 'YYYY-MM'),
               pg_catalog.to_char(v_work_date + 1, 'YYYY-MM')
           )
           OR (NOT v_is_cross AND v_month <> pg_catalog.to_char(v_work_date, 'YYYY-MM'))
        THEN
            RAISE EXCEPTION 'External support entry date or month out of bounds'
                USING ERRCODE = '42501';
        END IF;

        v_staff_code := NULL;
        SELECT s.code
          INTO v_staff_code
          FROM public.staff_support_ward sw
          JOIN public.staff s
            ON s.id = sw.staff_id
           AND s.tenant_id = sw.tenant_id
           AND s.ward_id = sw.home_ward_id
         WHERE sw.tenant_id = v_tenant
           AND sw.staff_id = v_staff_id
           AND sw.home_ward_id = v_home_ward_id
           AND sw.support_ward_id = p_host_ward_id
         ORDER BY (sw.revoked_at IS NULL) DESC, sw.created_at DESC
         LIMIT 1;
        IF v_staff_code IS NULL THEN
            RAISE EXCEPTION 'Invalid external support staff mapping'
                USING ERRCODE = '42501';
        END IF;

        v_matched_assign := NULL;
        SELECT a
          INTO v_matched_assign
          FROM jsonb_array_elements(v_rv_assignments) AS a
         WHERE coalesce((a->>'is_external_support')::boolean, false) IS TRUE
           AND (a->>'date')::date = v_work_date
           AND coalesce(a->>'shift_code', '') = v_shift_code
           AND (
               (nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                AND (a->>'staff_id')::uuid = v_staff_id)
               OR (nullif(coalesce(a->>'staff_id', ''), '') IS NULL
                   AND nullif(coalesce(a->>'home_ward_id', ''), '') IS NOT NULL
                   AND (a->>'home_ward_id')::uuid = v_home_ward_id
                   AND coalesce(a->>'staff', '') = v_staff_code)
           )
           AND (
               nullif(coalesce(a->>'home_ward_id', ''), '') IS NULL
               OR (a->>'home_ward_id')::uuid = v_home_ward_id
           )
         LIMIT 1;
        IF v_matched_assign IS NULL THEN
            RAISE EXCEPTION 'External support entry does not match published roster_version'
                USING ERRCODE = '42501';
        END IF;

        SELECT st.state, st.paid_minutes, st.perf_eligible,
               st.night_allowance_eligible, st.segments, st.summer_segments
          INTO v_st
          FROM public.shift_type st
         WHERE st.tenant_id = v_tenant
           AND st.ward_id = p_host_ward_id
           AND st.code = v_shift_code
         LIMIT 1;

        v_slot := coalesce(nullif(v_matched_assign->>'slot', ''), 'primary');
        v_state := coalesce(v_st.state, 'work');
        IF v_slot <> 'primary' OR v_state <> 'work' THEN
            IF v_workload <> 0 OR v_perf <> 0 OR v_night_elig IS TRUE OR v_is_night IS TRUE THEN
                RAISE EXCEPTION 'External support non-work/non-primary entry values mismatch'
                    USING ERRCODE = '42501';
            END IF;
        ELSE
            v_expected_paid := coalesce(
                (v_matched_assign->>'paid_minutes')::integer,
                v_st.paid_minutes,
                0
            );
            v_expected_perf := CASE
                WHEN coalesce(v_st.perf_eligible, true) THEN v_expected_paid
                ELSE 0
            END;
            v_expected_night_elig := coalesce(v_st.night_allowance_eligible, false);

            v_segs := CASE
                WHEN jsonb_typeof(v_matched_assign->'segments') = 'array'
                     AND jsonb_array_length(v_matched_assign->'segments') > 0
                THEN v_matched_assign->'segments'
                WHEN v_st.segments IS NOT NULL
                     AND jsonb_typeof(v_st.segments) = 'array'
                     AND jsonb_array_length(v_st.segments) > 0
                THEN v_st.segments
                ELSE '[]'::jsonb
            END;

            SELECT coalesce(sum(
                       CASE
                           WHEN end_m <= start_m THEN end_m + 1440 - start_m
                           ELSE end_m - start_m
                       END
                   ), 0)::integer,
                   coalesce(bool_or(end_m <= start_m OR day_off > 0), false)
              INTO v_seg_minutes, v_seg_cross
              FROM (
                  SELECT split_part(seg->>'start', ':', 1)::integer * 60
                         + split_part(seg->>'start', ':', 2)::integer AS start_m,
                         split_part(seg->>'end', ':', 1)::integer * 60
                         + split_part(seg->>'end', ':', 2)::integer AS end_m,
                         coalesce((seg->>'day_offset')::integer, 0) AS day_off
                    FROM jsonb_array_elements(v_segs) AS seg
                   WHERE nullif(seg->>'start', '') IS NOT NULL
                     AND nullif(seg->>'end', '') IS NOT NULL
              ) parsed_segs;

            v_expected_workload := CASE
                WHEN v_seg_minutes > 0 THEN v_seg_minutes
                ELSE v_expected_paid
            END;

            v_alt_workload := v_expected_workload;
            v_alt_cross := v_seg_cross;
            IF (jsonb_typeof(v_matched_assign->'segments') IS DISTINCT FROM 'array'
                OR jsonb_array_length(v_matched_assign->'segments') = 0)
               AND v_st.summer_segments IS NOT NULL
               AND jsonb_typeof(v_st.summer_segments) = 'array'
               AND jsonb_array_length(v_st.summer_segments) > 0
            THEN
                SELECT coalesce(sum(
                           CASE
                               WHEN end_m <= start_m THEN end_m + 1440 - start_m
                               ELSE end_m - start_m
                           END
                       ), 0)::integer,
                       coalesce(bool_or(end_m <= start_m OR day_off > 0), false)
                  INTO v_alt_workload, v_alt_cross
                  FROM (
                      SELECT split_part(seg->>'start', ':', 1)::integer * 60
                             + split_part(seg->>'start', ':', 2)::integer AS start_m,
                             split_part(seg->>'end', ':', 1)::integer * 60
                             + split_part(seg->>'end', ':', 2)::integer AS end_m,
                             coalesce((seg->>'day_offset')::integer, 0) AS day_off
                        FROM jsonb_array_elements(v_st.summer_segments) AS seg
                       WHERE nullif(seg->>'start', '') IS NOT NULL
                         AND nullif(seg->>'end', '') IS NOT NULL
                  ) parsed_summer_segs;
                IF v_alt_workload <= 0 THEN
                    v_alt_workload := v_expected_paid;
                END IF;
            END IF;

            IF v_perf IS DISTINCT FROM v_expected_perf
               OR v_night_elig IS DISTINCT FROM v_expected_night_elig
               OR (v_workload IS DISTINCT FROM v_expected_workload
                   AND v_workload IS DISTINCT FROM v_alt_workload)
               OR (v_is_cross IS DISTINCT FROM v_seg_cross
                   AND v_is_cross IS DISTINCT FROM v_alt_cross)
            THEN
                RAISE EXCEPTION 'External support entry figures mismatch published roster_version'
                    USING ERRCODE = '42501';
            END IF;
        END IF;
    END LOOP;

    -- Uniqueness & exact multiplicity check against published roster_version
    IF EXISTS (
        SELECT 1
          FROM jsonb_array_elements(v_entries) AS e
         GROUP BY pg_catalog.btrim(coalesce(e->>'idempotency_key', ''))
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION 'Duplicate idempotency_key in external support entries'
            USING ERRCODE = '42501';
    END IF;

    IF EXISTS (
        WITH rv_ext AS (
            SELECT sw_match.staff_id,
                   sw_match.home_ward_id,
                   (a->>'date')::date AS work_date,
                   coalesce(a->>'shift_code', '') AS shift_code,
                   count(*)::integer AS cnt
              FROM jsonb_array_elements(v_rv_assignments) AS a
              JOIN LATERAL (
                  SELECT sw.staff_id, sw.home_ward_id
                    FROM public.staff_support_ward sw
                    JOIN public.staff s
                      ON s.id = sw.staff_id
                     AND s.tenant_id = sw.tenant_id
                     AND s.ward_id = sw.home_ward_id
                   WHERE sw.tenant_id = v_tenant
                     AND sw.support_ward_id = p_host_ward_id
                     AND (
                         (nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                          AND (a->>'staff_id')::uuid = sw.staff_id
                          AND (nullif(coalesce(a->>'home_ward_id', ''), '') IS NULL
                               OR (a->>'home_ward_id')::uuid = sw.home_ward_id))
                         OR (nullif(coalesce(a->>'staff_id', ''), '') IS NULL
                             AND nullif(coalesce(a->>'home_ward_id', ''), '') IS NOT NULL
                             AND (a->>'home_ward_id')::uuid = sw.home_ward_id
                             AND coalesce(a->>'staff', '') = s.code)
                     )
                   ORDER BY (sw.revoked_at IS NULL) DESC, sw.created_at DESC
                   LIMIT 1
              ) AS sw_match ON true
             WHERE coalesce((a->>'is_external_support')::boolean, false) IS TRUE
             GROUP BY sw_match.staff_id, sw_match.home_ward_id,
                      (a->>'date')::date, coalesce(a->>'shift_code', '')
        ),
        in_ext AS (
            SELECT (e->>'staff_id')::uuid AS staff_id,
                   (e->>'home_ward_id')::uuid AS home_ward_id,
                   (e->>'work_date')::date AS work_date,
                   coalesce(e->>'shift_code', '') AS shift_code,
                   count(*)::integer AS cnt
              FROM jsonb_array_elements(v_entries) AS e
             GROUP BY (e->>'staff_id')::uuid, (e->>'home_ward_id')::uuid,
                      (e->>'work_date')::date, coalesce(e->>'shift_code', '')
        )
        SELECT 1
          FROM rv_ext r
          FULL OUTER JOIN in_ext i
            ON i.staff_id = r.staff_id
           AND i.home_ward_id = r.home_ward_id
           AND i.work_date = r.work_date
           AND i.shift_code = r.shift_code
         WHERE coalesce(r.cnt, 0) <> coalesce(i.cnt, 0)
    ) THEN
        RAISE EXCEPTION 'External support entry multiplicity mismatches published roster_version'
            USING ERRCODE = '42501';
    END IF;

    v_period_delta_prefix := 'ext_plan:' || p_host_ward_id::text || ':' || p_period_id::text || ':';

    -- Acquire advisory locks across host ward + all involved home wards & months in ascending order
    FOR v_lock_key IN
        SELECT DISTINCT k
          FROM (
              SELECT v_tenant::text || ':' || p_host_ward_id::text || ':'
                     || pg_catalog.btrim(e->>'settlement_month') AS k
                FROM jsonb_array_elements(v_entries) AS e
              UNION
              SELECT v_tenant::text || ':' || (e->>'home_ward_id')::uuid::text || ':'
                     || pg_catalog.btrim(e->>'settlement_month') AS k
                FROM jsonb_array_elements(v_entries) AS e
              UNION
              SELECT v_tenant::text || ':' || p_host_ward_id::text || ':'
                     || pg_catalog.btrim(w.settlement_month) AS k
                FROM public.work_hour_entry w
               WHERE w.tenant_id = v_tenant
                 AND w.ward_id = p_host_ward_id
                 AND w.staff_ward_id <> p_host_ward_id
                 AND w.caliber = 'plan'
                 AND w.source_kind = 'published_plan'
                 AND w.source_entity_id = p_period_id::text
                 AND NOT w.is_superseded
              UNION
              SELECT v_tenant::text || ':' || w.staff_ward_id::text || ':'
                     || pg_catalog.btrim(w.settlement_month) AS k
                FROM public.work_hour_entry w
               WHERE w.tenant_id = v_tenant
                 AND w.ward_id = p_host_ward_id
                 AND w.staff_ward_id <> p_host_ward_id
                 AND w.caliber = 'plan'
                 AND w.source_kind = 'published_plan'
                 AND w.source_entity_id = p_period_id::text
                 AND NOT w.is_superseded
              UNION
              SELECT v_tenant::text || ':' || p_host_ward_id::text || ':'
                     || pg_catalog.btrim(d.original_month) AS k
                FROM public.settlement_delta_record d
               WHERE d.tenant_id = v_tenant
                 AND d.original_record_kind IN ('work_hour_entry', 'roster_version')
                 AND d.correction_key LIKE (v_period_delta_prefix || '%')
              UNION
              SELECT v_tenant::text || ':' || d.ward_id::text || ':'
                     || pg_catalog.btrim(d.original_month) AS k
                FROM public.settlement_delta_record d
               WHERE d.tenant_id = v_tenant
                 AND d.original_record_kind IN ('work_hour_entry', 'roster_version')
                 AND d.correction_key LIKE (v_period_delta_prefix || '%')
          ) keys
         ORDER BY k ASC
    LOOP
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_lock_key, 0));
    END LOOP;

    -- Step 1: Open-month path
    FOR v_old IN
        SELECT w.id, w.staff_ward_id, pg_catalog.btrim(w.settlement_month) AS s_month
          FROM public.work_hour_entry w
         WHERE w.tenant_id = v_tenant
           AND w.ward_id = p_host_ward_id
           AND w.staff_ward_id <> p_host_ward_id
           AND w.caliber = 'plan'
           AND w.source_kind = 'published_plan'
           AND w.source_entity_id = p_period_id::text
           AND w.source_version < p_pub_ver
           AND NOT w.is_superseded
         ORDER BY w.work_date ASC, w.staff_id ASC, w.id ASC
    LOOP
        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = p_host_ward_id
               AND c.settlement_month = v_old.s_month
               AND c.status = 'settled'
        ) INTO v_host_settled;
        IF v_host_settled THEN
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_old.staff_ward_id
               AND c.settlement_month = v_old.s_month
               AND c.status = 'settled'
        ) INTO v_home_settled;
        IF NOT v_home_settled THEN
            UPDATE public.work_hour_entry
               SET is_superseded = true
             WHERE id = v_old.id AND tenant_id = v_tenant;
        END IF;
    END LOOP;

    FOR v_item IN SELECT value FROM jsonb_array_elements(v_entries)
    LOOP
        v_staff_id := (v_item->>'staff_id')::uuid;
        v_home_ward_id := (v_item->>'home_ward_id')::uuid;
        v_work_date := (v_item->>'work_date')::date;
        v_month := pg_catalog.btrim(v_item->>'settlement_month');
        v_idem_key := v_item->>'idempotency_key';
        v_shift_code := v_item->>'shift_code';
        v_tmpl_id := CASE
            WHEN nullif(coalesce(v_item->>'shift_template_id', ''), '') IS NOT NULL
            THEN (v_item->>'shift_template_id')::uuid
            ELSE NULL
        END;
        v_tmpl_ver := CASE
            WHEN nullif(coalesce(v_item->>'shift_template_version', ''), '') IS NOT NULL
            THEN (v_item->>'shift_template_version')::integer
            ELSE NULL
        END;
        v_workload := coalesce((v_item->>'workload_minutes')::integer, 0);
        v_perf := coalesce((v_item->>'performance_minutes')::integer, 0);
        v_is_night := coalesce((v_item->>'is_night')::boolean, false);
        v_night_elig := coalesce((v_item->>'night_allowance_eligible')::boolean, false);
        v_ot_elig := coalesce((v_item->>'overtime_eligible')::boolean, false);
        v_perf_elig := coalesce((v_item->>'perf_eligible')::boolean, true);
        v_is_cross := coalesce((v_item->>'is_cross_midnight')::boolean, false);
        v_note := coalesce(v_item->>'note', '');

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = p_host_ward_id
               AND c.settlement_month = v_month
               AND c.status = 'settled'
        ) INTO v_host_settled;
        IF v_host_settled THEN
            v_skipped_settled_count := v_skipped_settled_count + 1;
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_home_ward_id
               AND c.settlement_month = v_month
               AND c.status = 'settled'
        ) INTO v_home_settled;

        IF NOT v_home_settled THEN
            INSERT INTO public.work_hour_entry (
                id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
                caliber, source_kind, source_entity_id, source_version, idempotency_key,
                shift_code, shift_template_id, shift_template_version,
                workload_minutes, performance_minutes, is_night, night_allowance_eligible,
                overtime_eligible, perf_eligible, is_cross_midnight, note, created_by
            ) VALUES (
                pg_catalog.gen_random_uuid(), v_tenant, p_host_ward_id, v_staff_id,
                v_home_ward_id, v_work_date, v_month,
                'plan', 'published_plan', p_period_id::text, p_pub_ver, v_idem_key,
                v_shift_code, v_tmpl_id, v_tmpl_ver,
                v_workload, v_perf, v_is_night, v_night_elig,
                v_ot_elig, v_perf_elig, v_is_cross, v_note, v_actor
            )
            ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
            RETURNING id INTO v_entry_id;

            IF v_entry_id IS NOT NULL THEN
                v_created_count := v_created_count + 1;
            ELSE
                v_existing_count := v_existing_count + 1;
            END IF;
        END IF;
    END LOOP;

    -- Step 2: Settled-home-ward multi-republish delta accounting with real authoritative amounts
    FOR v_key IN
        SELECT DISTINCT staff_id, home_ward_id, work_date, s_month
          FROM (
              SELECT w.staff_id,
                     w.staff_ward_id AS home_ward_id,
                     w.work_date,
                     pg_catalog.btrim(w.settlement_month) AS s_month
                FROM public.work_hour_entry w
               WHERE w.tenant_id = v_tenant
                 AND w.ward_id = p_host_ward_id
                 AND w.staff_ward_id <> p_host_ward_id
                 AND w.caliber = 'plan'
                 AND w.source_kind = 'published_plan'
                 AND w.source_entity_id = p_period_id::text
                 AND NOT w.is_superseded
              UNION
              SELECT d.staff_id,
                     d.ward_id AS home_ward_id,
                     split_part(d.correction_key, ':', 5)::date AS work_date,
                     pg_catalog.btrim(d.original_month) AS s_month
                FROM public.settlement_delta_record d
               WHERE d.tenant_id = v_tenant
                 AND d.original_record_kind IN ('work_hour_entry', 'roster_version')
                 AND d.correction_key LIKE (v_period_delta_prefix || '%')
                 AND split_part(d.correction_key, ':', 5) ~ '^\\d{4}-\\d{2}-\\d{2}$'
              UNION
              SELECT (e->>'staff_id')::uuid AS staff_id,
                     (e->>'home_ward_id')::uuid AS home_ward_id,
                     (e->>'work_date')::date AS work_date,
                     pg_catalog.btrim(e->>'settlement_month') AS s_month
                FROM jsonb_array_elements(v_entries) AS e
          ) all_keys
         ORDER BY s_month ASC, home_ward_id ASC, work_date ASC, staff_id ASC
    LOOP
        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = p_host_ward_id
               AND c.settlement_month = v_key.s_month
               AND c.status = 'settled'
        ) INTO v_host_settled;
        IF v_host_settled THEN
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_key.home_ward_id
               AND c.settlement_month = v_key.s_month
               AND c.status = 'settled'
        ) INTO v_home_settled;
        IF NOT v_home_settled THEN
            CONTINUE;
        END IF;

        v_key_prefix := v_period_delta_prefix
                        || v_key.staff_id::text || ':'
                        || pg_catalog.to_char(v_key.work_date, 'YYYY-MM-DD') || ':'
                        || v_key.s_month || ':';
        v_corr_key := v_key_prefix || 'v' || p_pub_ver::text;

        SELECT d.id INTO v_delta_id
          FROM public.settlement_delta_record d
         WHERE d.tenant_id = v_tenant
           AND d.ward_id = v_key.home_ward_id
           AND d.correction_key = v_corr_key
         LIMIT 1;
        IF v_delta_id IS NOT NULL THEN
            v_existing_delta_count := v_existing_delta_count + 1;
            CONTINUE;
        END IF;

        -- Resolve Home Ward A org parents, staff level, and effective winter_summer_enabled
        SELECT w.department_id
          INTO v_home_dept_id
          FROM public.ward w
         WHERE w.tenant_id = v_tenant
           AND w.id = v_key.home_ward_id;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT cid ORDER BY cid), '{}'::uuid[])
          INTO v_home_campuses
          FROM (
              SELECT d.campus_id AS cid
                FROM public.department d
               WHERE d.tenant_id = v_tenant
                 AND d.id = v_home_dept_id
                 AND d.campus_id IS NOT NULL
              UNION
              SELECT ws.site_id AS cid
                FROM public.ward_site ws
               WHERE ws.tenant_id = v_tenant
                 AND ws.ward_id = v_key.home_ward_id
          ) cids;

        SELECT coalesce(
                   (
                       SELECT pg_catalog.upper(pg_catalog.btrim(lbl))
                         FROM unnest(coalesce(s.labels, '{}'::text[]))
                              WITH ORDINALITY AS t(lbl, ord)
                        WHERE pg_catalog.upper(pg_catalog.btrim(lbl))
                              IN ('N0', 'N1', 'N2', 'N3', 'N4')
                        ORDER BY ord ASC
                        LIMIT 1
                   ),
                   '*'
               )
          INTO v_staff_level
          FROM public.staff s
         WHERE s.tenant_id = v_tenant
           AND s.ward_id = v_key.home_ward_id
           AND s.id = v_key.staff_id;
        v_staff_level := coalesce(v_staff_level, '*');

        v_ws_enabled := true;
        v_overridable := '{}'::text[];
        FOR v_rule_row IN
            SELECT r.scope_level, r.winter_summer_enabled, r.ward_overridable_keys
              FROM public.hours_comp_rule_config r
             WHERE r.tenant_id = v_tenant
               AND (
                   (r.scope_level = 'tenant' AND r.scope_id = v_tenant)
                   OR (r.scope_level = 'campus' AND r.scope_id = ANY(v_home_campuses))
                   OR (v_home_dept_id IS NOT NULL
                       AND r.scope_level = 'department'
                       AND r.scope_id = v_home_dept_id)
                   OR (r.scope_level = 'ward' AND r.scope_id = v_key.home_ward_id)
               )
             ORDER BY
               CASE r.scope_level
                   WHEN 'tenant' THEN 1
                   WHEN 'campus' THEN 2
                   WHEN 'department' THEN 3
                   ELSE 4
               END ASC,
               r.scope_id::text ASC
        LOOP
            IF v_rule_row.scope_level <> 'ward' THEN
                v_ws_enabled := coalesce(v_rule_row.winter_summer_enabled, true);
                v_overridable := coalesce(v_rule_row.ward_overridable_keys, '{}'::text[]);
            ELSIF coalesce(cardinality(v_overridable), 0) = 0
                  OR 'winter_summer_enabled' = ANY(v_overridable)
            THEN
                v_ws_enabled := coalesce(v_rule_row.winter_summer_enabled, true);
            END IF;
        END LOOP;

        SELECT coalesce(sum(coalesce((e->>'workload_minutes')::integer, 0)), 0)::integer,
               coalesce(sum(coalesce((e->>'performance_minutes')::integer, 0)), 0)::integer,
               coalesce(sum(CASE WHEN coalesce((e->>'night_allowance_eligible')::boolean, false)
                                 THEN 1 ELSE 0 END), 0)::integer
          INTO v_desired_workload, v_desired_perf, v_desired_night
          FROM jsonb_array_elements(v_entries) AS e
         WHERE (e->>'staff_id')::uuid = v_key.staff_id
           AND (e->>'home_ward_id')::uuid = v_key.home_ward_id
           AND (e->>'work_date')::date = v_key.work_date
           AND pg_catalog.btrim(e->>'settlement_month') = v_key.s_month;

        v_desired_amount := 0;
        FOR v_duty_rec IN
            SELECT coalesce(e->>'shift_code', '') AS shift_code
              FROM jsonb_array_elements(v_entries) AS e
             WHERE (e->>'staff_id')::uuid = v_key.staff_id
               AND (e->>'home_ward_id')::uuid = v_key.home_ward_id
               AND (e->>'work_date')::date = v_key.work_date
               AND pg_catalog.btrim(e->>'settlement_month') = v_key.s_month
               AND coalesce((e->>'night_allowance_eligible')::boolean, false) IS TRUE
        LOOP
            v_duty_amt := 0;
            SELECT nas.unit_amount_cents, nas.summer_multiplier, nas.holiday_multiplier
              INTO v_std_rec
              FROM public.night_allowance_standard nas
             WHERE nas.tenant_id = v_tenant
               AND nas.active IS TRUE
               AND nas.shift_code = v_duty_rec.shift_code
               AND nas.effective_from <= v_key.work_date
               AND (nas.effective_to IS NULL OR v_key.work_date <= nas.effective_to)
               AND (
                   (v_home_dept_id IS NOT NULL
                    AND nas.scope_level = 'department'
                    AND nas.scope_id = v_home_dept_id)
                   OR (nas.scope_level = 'campus' AND nas.scope_id = ANY(v_home_campuses))
                   OR (nas.scope_level = 'tenant' AND nas.scope_id = v_tenant)
               )
               AND (nas.staff_level = v_staff_level OR nas.staff_level = '*')
             ORDER BY
               CASE nas.scope_level
                   WHEN 'department' THEN 1
                   WHEN 'campus' THEN 2
                   ELSE 3
               END ASC,
               nas.scope_id::text ASC,
               CASE WHEN nas.staff_level = v_staff_level AND v_staff_level <> '*'
                    THEN 0 ELSE 1 END ASC,
               nas.effective_from DESC,
               nas.version DESC
             LIMIT 1;

            IF FOUND THEN
                v_mult := 1.00::numeric;
                SELECT st_h.tags, st_h.winter_summer_schedule, st_h.summer_segments, st_h.segments
                  INTO v_home_st
                  FROM public.shift_type st_h
                 WHERE st_h.tenant_id = v_tenant
                   AND st_h.ward_id = v_key.home_ward_id
                   AND st_h.code = v_duty_rec.shift_code
                 ORDER BY (st_h.archived_at IS NULL) DESC, st_h.version DESC
                 LIMIT 1;

                IF FOUND THEN
                    v_is_summer := false;
                    IF v_ws_enabled
                       AND jsonb_typeof(v_home_st.winter_summer_schedule) = 'object'
                       AND coalesce((v_home_st.winter_summer_schedule->>'enabled')::boolean, false)
                       AND jsonb_typeof(v_home_st.summer_segments) = 'array'
                       AND jsonb_array_length(v_home_st.summer_segments) > 0
                       AND coalesce(v_home_st.winter_summer_schedule->>'summer_start_mmdd', '')
                           ~ '^\\d{2}-\\d{2}$'
                       AND coalesce(v_home_st.winter_summer_schedule->>'summer_end_mmdd', '')
                           ~ '^\\d{2}-\\d{2}$'
                    THEN
                        v_start_md :=
                            split_part(
                                v_home_st.winter_summer_schedule->>'summer_start_mmdd', '-', 1
                            )::integer * 100
                            + split_part(
                                v_home_st.winter_summer_schedule->>'summer_start_mmdd', '-', 2
                            )::integer;
                        v_end_md :=
                            split_part(
                                v_home_st.winter_summer_schedule->>'summer_end_mmdd', '-', 1
                            )::integer * 100
                            + split_part(
                                v_home_st.winter_summer_schedule->>'summer_end_mmdd', '-', 2
                            )::integer;
                        v_cur_md :=
                            EXTRACT(MONTH FROM v_key.work_date)::integer * 100
                            + EXTRACT(DAY FROM v_key.work_date)::integer;
                        IF (
                            v_start_md <= v_end_md
                            AND v_cur_md >= v_start_md
                            AND v_cur_md <= v_end_md
                        ) OR (
                            v_start_md > v_end_md
                            AND (v_cur_md >= v_start_md OR v_cur_md <= v_end_md)
                        ) THEN
                            v_is_summer := true;
                        END IF;
                    END IF;
                    IF v_is_summer THEN
                        v_mult := v_mult * v_std_rec.summer_multiplier;
                    END IF;
                    IF 'holiday' = ANY(coalesce(v_home_st.tags, '{}'::text[])) THEN
                        v_mult := v_mult * v_std_rec.holiday_multiplier;
                    END IF;
                END IF;

                v_mult := pg_catalog.round(v_mult, 2);
                v_duty_amt :=
                    pg_catalog.round(v_std_rec.unit_amount_cents::numeric * v_mult)::integer;
            END IF;

            v_desired_amount := v_desired_amount + v_duty_amt;
        END LOOP;

        SELECT coalesce(sum(coalesce(w.workload_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(w.performance_minutes, 0)), 0)::integer,
               coalesce(sum(CASE WHEN coalesce(w.night_allowance_eligible, false)
                                 THEN 1 ELSE 0 END), 0)::integer
          INTO v_booked_whe_workload, v_booked_whe_perf, v_booked_whe_night
          FROM public.work_hour_entry w
         WHERE w.tenant_id = v_tenant
           AND w.ward_id = p_host_ward_id
           AND w.staff_id = v_key.staff_id
           AND w.staff_ward_id = v_key.home_ward_id
           AND w.work_date = v_key.work_date
           AND pg_catalog.btrim(w.settlement_month) = v_key.s_month
           AND w.caliber = 'plan'
           AND w.source_kind = 'published_plan'
           AND w.source_entity_id = p_period_id::text
           AND NOT w.is_superseded;

        v_booked_whe_amount := 0;
        FOR v_duty_rec IN
            SELECT w.id AS whe_id,
                   coalesce(w.shift_code, '') AS shift_code,
                   nci.amount_cents AS settled_item_cents
              FROM public.work_hour_entry w
              LEFT JOIN public.night_allowance_claim c
                ON c.tenant_id = v_tenant
               AND c.ward_id = v_key.home_ward_id
               AND c.settlement_month = v_key.s_month
               AND c.status = 'settled'
              LEFT JOIN public.night_allowance_claim_item nci
                ON nci.tenant_id = v_tenant
               AND nci.claim_id = c.id
               AND nci.work_hour_entry_id = w.id
             WHERE w.tenant_id = v_tenant
               AND w.ward_id = p_host_ward_id
               AND w.staff_id = v_key.staff_id
               AND w.staff_ward_id = v_key.home_ward_id
               AND w.work_date = v_key.work_date
               AND pg_catalog.btrim(w.settlement_month) = v_key.s_month
               AND w.caliber = 'plan'
               AND w.source_kind = 'published_plan'
               AND w.source_entity_id = p_period_id::text
               AND NOT w.is_superseded
               AND coalesce(w.night_allowance_eligible, false) IS TRUE
        LOOP
            IF v_duty_rec.settled_item_cents IS NOT NULL THEN
                v_booked_whe_amount := v_booked_whe_amount + v_duty_rec.settled_item_cents;
            ELSE
                v_duty_amt := 0;
                SELECT nas.unit_amount_cents, nas.summer_multiplier, nas.holiday_multiplier
                  INTO v_std_rec
                  FROM public.night_allowance_standard nas
                 WHERE nas.tenant_id = v_tenant
                   AND nas.active IS TRUE
                   AND nas.shift_code = v_duty_rec.shift_code
                   AND nas.effective_from <= v_key.work_date
                   AND (nas.effective_to IS NULL OR v_key.work_date <= nas.effective_to)
                   AND (
                       (v_home_dept_id IS NOT NULL
                        AND nas.scope_level = 'department'
                        AND nas.scope_id = v_home_dept_id)
                       OR (nas.scope_level = 'campus' AND nas.scope_id = ANY(v_home_campuses))
                       OR (nas.scope_level = 'tenant' AND nas.scope_id = v_tenant)
                   )
                   AND (nas.staff_level = v_staff_level OR nas.staff_level = '*')
                 ORDER BY
                   CASE nas.scope_level
                       WHEN 'department' THEN 1
                       WHEN 'campus' THEN 2
                       ELSE 3
                   END ASC,
                   nas.scope_id::text ASC,
                   CASE WHEN nas.staff_level = v_staff_level AND v_staff_level <> '*'
                        THEN 0 ELSE 1 END ASC,
                   nas.effective_from DESC,
                   nas.version DESC
                 LIMIT 1;
                IF FOUND THEN
                    v_mult := 1.00::numeric;
                    SELECT st_h.tags, st_h.winter_summer_schedule,
                           st_h.summer_segments, st_h.segments
                      INTO v_home_st
                      FROM public.shift_type st_h
                     WHERE st_h.tenant_id = v_tenant
                       AND st_h.ward_id = v_key.home_ward_id
                       AND st_h.code = v_duty_rec.shift_code
                     ORDER BY (st_h.archived_at IS NULL) DESC, st_h.version DESC
                     LIMIT 1;
                    IF FOUND THEN
                        v_is_summer := false;
                        IF v_ws_enabled
                           AND jsonb_typeof(v_home_st.winter_summer_schedule) = 'object'
                           AND coalesce(
                               (v_home_st.winter_summer_schedule->>'enabled')::boolean, false
                           )
                           AND jsonb_typeof(v_home_st.summer_segments) = 'array'
                           AND jsonb_array_length(v_home_st.summer_segments) > 0
                           AND coalesce(v_home_st.winter_summer_schedule->>'summer_start_mmdd', '')
                               ~ '^\\d{2}-\\d{2}$'
                           AND coalesce(v_home_st.winter_summer_schedule->>'summer_end_mmdd', '')
                               ~ '^\\d{2}-\\d{2}$'
                        THEN
                            v_start_md :=
                                split_part(
                                    v_home_st.winter_summer_schedule->>'summer_start_mmdd', '-', 1
                                )::integer * 100
                                + split_part(
                                    v_home_st.winter_summer_schedule->>'summer_start_mmdd', '-', 2
                                )::integer;
                            v_end_md :=
                                split_part(
                                    v_home_st.winter_summer_schedule->>'summer_end_mmdd', '-', 1
                                )::integer * 100
                                + split_part(
                                    v_home_st.winter_summer_schedule->>'summer_end_mmdd', '-', 2
                                )::integer;
                            v_cur_md :=
                                EXTRACT(MONTH FROM v_key.work_date)::integer * 100
                                + EXTRACT(DAY FROM v_key.work_date)::integer;
                            IF (
                                v_start_md <= v_end_md
                                AND v_cur_md >= v_start_md
                                AND v_cur_md <= v_end_md
                            ) OR (
                                v_start_md > v_end_md
                                AND (v_cur_md >= v_start_md OR v_cur_md <= v_end_md)
                            ) THEN
                                v_is_summer := true;
                            END IF;
                        END IF;
                        IF v_is_summer THEN
                            v_mult := v_mult * v_std_rec.summer_multiplier;
                        END IF;
                        IF 'holiday' = ANY(coalesce(v_home_st.tags, '{}'::text[])) THEN
                            v_mult := v_mult * v_std_rec.holiday_multiplier;
                        END IF;
                    END IF;
                    v_mult := pg_catalog.round(v_mult, 2);
                    v_duty_amt :=
                        pg_catalog.round(v_std_rec.unit_amount_cents::numeric * v_mult)::integer;
                END IF;
                v_booked_whe_amount := v_booked_whe_amount + v_duty_amt;
            END IF;
        END LOOP;

        SELECT coalesce(sum(coalesce(d.delta_workload_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_performance_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_night_count, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_amount_cents, 0)), 0)::integer
          INTO v_booked_delta_workload, v_booked_delta_perf,
               v_booked_delta_night, v_booked_delta_amount
          FROM public.settlement_delta_record d
         WHERE d.tenant_id = v_tenant
           AND d.ward_id = v_key.home_ward_id
           AND d.staff_id = v_key.staff_id
           AND pg_catalog.btrim(d.original_month) = v_key.s_month
           AND d.original_record_kind IN ('work_hour_entry', 'roster_version')
           AND d.correction_key LIKE (v_key_prefix || 'v%');

        v_delta_workload := v_desired_workload - (v_booked_whe_workload + v_booked_delta_workload);
        v_delta_perf := v_desired_perf - (v_booked_whe_perf + v_booked_delta_perf);
        v_delta_night := v_desired_night - (v_booked_whe_night + v_booked_delta_night);
        v_delta_amount := v_desired_amount - (v_booked_whe_amount + v_booked_delta_amount);

        IF v_delta_workload = 0
           AND v_delta_perf = 0
           AND v_delta_night = 0
           AND v_delta_amount = 0
        THEN
            IF v_desired_workload <> 0
               OR v_desired_perf <> 0
               OR v_desired_night <> 0
               OR v_desired_amount <> 0
            THEN
                v_skipped_settled_count := v_skipped_settled_count + 1;
            END IF;
            CONTINUE;
        END IF;

        v_target_date := (
            pg_catalog.to_date(v_key.s_month || '-01', 'YYYY-MM-DD') + interval '1 month'
        )::date;
        v_iter := 0;
        LOOP
            v_iter := v_iter + 1;
            IF v_iter > 36 THEN
                RAISE EXCEPTION
                    'No unsettled month available within 36 months for external delta'
                    USING ERRCODE = '42501';
            END IF;
            v_target_month := pg_catalog.to_char(v_target_date, 'YYYY-MM');
            PERFORM pg_catalog.pg_advisory_xact_lock(
                pg_catalog.hashtextextended(
                    v_tenant::text || ':' || v_key.home_ward_id::text || ':' || v_target_month, 0
                )
            );
            IF NOT EXISTS (
                SELECT 1 FROM public.night_allowance_claim c
                 WHERE c.tenant_id = v_tenant
                   AND c.ward_id = v_key.home_ward_id
                   AND c.settlement_month = v_target_month
                   AND c.status = 'settled'
            ) THEN
                EXIT;
            END IF;
            v_target_date := (v_target_date + interval '1 month')::date;
        END LOOP;

        v_draft_claim_id := NULL;
        v_draft_base_cents := 0;
        SELECT c.id, c.total_base_amount_cents
          INTO v_draft_claim_id, v_draft_base_cents
          FROM public.night_allowance_claim c
         WHERE c.tenant_id = v_tenant
           AND c.ward_id = v_key.home_ward_id
           AND c.settlement_month = v_target_month
           AND c.status IN ('draft', 'rejected')
           FOR UPDATE;
        v_init_status := CASE
            WHEN v_draft_claim_id IS NOT NULL THEN 'included_in_claim'
            ELSE 'pending'
        END;

        INSERT INTO public.settlement_delta_record (
            id, tenant_id, ward_id, staff_id, staff_ward_id,
            original_month, target_month, target_claim_id,
            original_record_id, original_record_kind, correction_key, delta_kind,
            delta_workload_minutes, delta_performance_minutes,
            delta_night_count, delta_amount_cents, reason, status, created_by
        ) VALUES (
            pg_catalog.gen_random_uuid(), v_tenant, v_key.home_ward_id,
            v_key.staff_id, v_key.home_ward_id,
            v_key.s_month, v_target_month, v_draft_claim_id,
            v_rv_id, 'roster_version', v_corr_key,
            CASE
                WHEN (v_delta_night <> 0 OR v_delta_amount <> 0)
                     AND (v_delta_workload <> 0 OR v_delta_perf <> 0)
                THEN 'hours_and_allowance'
                WHEN v_delta_night <> 0 OR v_delta_amount <> 0
                THEN 'night_allowance'
                ELSE 'work_hours'
            END,
            v_delta_workload, v_delta_perf, v_delta_night, v_delta_amount,
            '跨病区支援排班变更命中归属病区已结算月 '
                || v_key.s_month
                || ' 自动顺延至 '
                || v_target_month,
            v_init_status, v_actor
        )
        ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
        RETURNING id INTO v_delta_id;

        IF v_delta_id IS NOT NULL THEN
            v_created_delta_count := v_created_delta_count + 1;
            IF v_draft_claim_id IS NOT NULL THEN
                SELECT coalesce(sum(d.delta_amount_cents), 0)::bigint
                  INTO v_new_delta_sum
                  FROM public.settlement_delta_record d
                 WHERE d.tenant_id = v_tenant
                   AND d.target_claim_id = v_draft_claim_id;
                UPDATE public.night_allowance_claim
                   SET total_delta_amount_cents = v_new_delta_sum,
                       total_payable_amount_cents = v_draft_base_cents + v_new_delta_sum,
                       version = version + 1,
                       updated_at = now()
                 WHERE id = v_draft_claim_id
                   AND tenant_id = v_tenant;
            END IF;
        ELSE
            v_existing_delta_count := v_existing_delta_count + 1;
        END IF;
    END LOOP;

    RETURN pg_catalog.jsonb_build_object(
        'created_count', v_created_count,
        'existing_count', v_existing_count,
        'skipped_settled_count', v_skipped_settled_count,
        'created_delta_count', v_created_delta_count,
        'existing_delta_count', v_existing_delta_count
    );
END;
$$;
REVOKE ALL ON FUNCTION public.sync_external_support_published_hours(uuid, uuid, integer, jsonb)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.sync_external_support_published_hours(uuid, uuid, integer, jsonb)
    TO nsched_app;
"""

R4B_DOWN_SQL = """
LOCK TABLE public.settlement_delta_record IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1
          FROM public.settlement_delta_record
         WHERE original_record_kind = 'roster_version'
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0028->0027 while roster_version settlement_delta_record rows exist';
    END IF;
END $$;

ALTER TABLE public.settlement_delta_record
    DROP CONSTRAINT IF EXISTS settlement_delta_record_original_record_kind_check;
ALTER TABLE public.settlement_delta_record
    ADD CONSTRAINT settlement_delta_record_original_record_kind_check CHECK (
        original_record_kind IN (
            'work_hour_entry',
            'night_allowance_item',
            'oncall_event',
            'change_request',
            'attendance_punch'
        )
    );

-- Restore 0027 external_support_staff_profiles verbatim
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
    has_active_grant boolean,
    restriction_windows jsonb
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
           bool_or(sw.revoked_at IS NULL AND s.archived_at IS NULL) AS has_active_grant,
           coalesce(
               (
                   SELECT jsonb_agg(
                              jsonb_build_object(
                                  'start', pl.start_date,
                                  'end', pl.end_date
                              )
                              ORDER BY pl.start_date, pl.end_date
                          )
                     FROM public.staff_pregnancy_lactation pl
                    WHERE pl.tenant_id = v_tenant
                      AND pl.ward_id = s.ward_id
                      AND pl.staff_id = s.id
                      AND pl.terminated_at IS NULL
               ),
               '[]'::jsonb
           ) AS restriction_windows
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

-- Restore 0027 sync_external_support_published_hours verbatim
CREATE OR REPLACE FUNCTION public.sync_external_support_published_hours(
    p_host_ward_id uuid,
    p_period_id uuid,
    p_pub_ver integer,
    p_entries jsonb
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_role text := public.app_actor_role();
    v_actor uuid := public.app_actor_user_id();
    v_period_start date;
    v_period_end date;
    v_cur_pub_ver integer;
    v_rv_assignments jsonb;
    v_lock_key text;
    v_old record;
    v_key record;
    v_item jsonb;
    v_matched_assign jsonb;
    v_st record;
    v_slot text;
    v_state text;
    v_segs jsonb;
    v_seg_minutes integer;
    v_seg_cross boolean;
    v_alt_workload integer;
    v_alt_cross boolean;
    v_expected_paid integer;
    v_expected_workload integer;
    v_expected_perf integer;
    v_expected_night_elig boolean;
    v_staff_id uuid;
    v_staff_code text;
    v_home_ward_id uuid;
    v_work_date date;
    v_month text;
    v_idem_key text;
    v_shift_code text;
    v_tmpl_id uuid;
    v_tmpl_ver integer;
    v_workload integer;
    v_perf integer;
    v_is_night boolean;
    v_night_elig boolean;
    v_ot_elig boolean;
    v_perf_elig boolean;
    v_is_cross boolean;
    v_note text;
    v_host_settled boolean;
    v_home_settled boolean;
    v_entry_id uuid;
    v_desired_workload integer;
    v_desired_perf integer;
    v_desired_night integer;
    v_booked_whe_workload integer;
    v_booked_whe_perf integer;
    v_booked_whe_night integer;
    v_booked_delta_workload integer;
    v_booked_delta_perf integer;
    v_booked_delta_night integer;
    v_delta_workload integer;
    v_delta_perf integer;
    v_delta_night integer;
    v_target_date date;
    v_target_month text;
    v_iter integer;
    v_draft_claim_id uuid;
    v_init_status text;
    v_key_prefix text;
    v_corr_key text;
    v_delta_id uuid;
    v_created_count integer := 0;
    v_existing_count integer := 0;
    v_skipped_settled_count integer := 0;
    v_created_delta_count integer := 0;
    v_existing_delta_count integer := 0;
    v_entries jsonb := coalesce(p_entries, '[]'::jsonb);
    v_period_delta_prefix text;
BEGIN
    IF v_tenant IS NULL
       OR v_actor IS NULL
       OR p_host_ward_id IS NULL
       OR p_period_id IS NULL
       OR p_pub_ver IS NULL
       OR jsonb_typeof(v_entries) <> 'array'
       OR (v_role IN ('head_nurse', 'dept_head_nurse', 'nursing_dept', 'scheduler_specialist'))
          IS NOT TRUE
       OR (p_host_ward_id = ANY(public.app_write_ward_ids())) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Unauthorized external support published hours sync'
            USING ERRCODE = '42501';
    END IF;

    SELECT sp.start_date, sp.end_date, sp.published_version, rv.assignments
      INTO v_period_start, v_period_end, v_cur_pub_ver, v_rv_assignments
      FROM public.schedule_period sp
      JOIN public.roster_version rv
        ON rv.tenant_id = sp.tenant_id
       AND rv.period_id = sp.id
       AND rv.version = sp.published_version
     WHERE sp.tenant_id = v_tenant
       AND sp.ward_id = p_host_ward_id
       AND sp.id = p_period_id;

    IF NOT FOUND
       OR v_cur_pub_ver IS DISTINCT FROM p_pub_ver
    THEN
        RAISE EXCEPTION 'Unauthorized external support published hours sync'
            USING ERRCODE = '42501';
    END IF;

    v_rv_assignments := coalesce(v_rv_assignments, '[]'::jsonb);
    IF jsonb_typeof(v_rv_assignments) <> 'array' THEN
        RAISE EXCEPTION 'Invalid published roster assignments payload'
            USING ERRCODE = '42501';
    END IF;

    FOR v_item IN SELECT value FROM jsonb_array_elements(v_entries)
    LOOP
        IF jsonb_typeof(v_item) <> 'object'
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'staff_id', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'home_ward_id', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'work_date', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'settlement_month', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'idempotency_key', '')), '') IS NULL
           OR nullif(pg_catalog.btrim(coalesce(v_item->>'shift_code', '')), '') IS NULL
        THEN
            RAISE EXCEPTION 'Invalid external support entry payload'
                USING ERRCODE = '42501';
        END IF;

        v_staff_id := (v_item->>'staff_id')::uuid;
        v_home_ward_id := (v_item->>'home_ward_id')::uuid;
        v_work_date := (v_item->>'work_date')::date;
        v_month := pg_catalog.btrim(v_item->>'settlement_month');
        v_shift_code := v_item->>'shift_code';
        v_workload := coalesce((v_item->>'workload_minutes')::integer, 0);
        v_perf := coalesce((v_item->>'performance_minutes')::integer, 0);
        v_is_night := coalesce((v_item->>'is_night')::boolean, false);
        v_night_elig := coalesce((v_item->>'night_allowance_eligible')::boolean, false);
        v_is_cross := coalesce((v_item->>'is_cross_midnight')::boolean, false);

        IF v_home_ward_id = p_host_ward_id
           OR v_work_date < v_period_start
           OR v_work_date > v_period_end
           OR v_month NOT IN (
               pg_catalog.to_char(v_work_date, 'YYYY-MM'),
               pg_catalog.to_char(v_work_date + 1, 'YYYY-MM')
           )
           OR (NOT v_is_cross AND v_month <> pg_catalog.to_char(v_work_date, 'YYYY-MM'))
        THEN
            RAISE EXCEPTION 'External support entry date or month out of bounds'
                USING ERRCODE = '42501';
        END IF;

        v_staff_code := NULL;
        SELECT s.code
          INTO v_staff_code
          FROM public.staff_support_ward sw
          JOIN public.staff s
            ON s.id = sw.staff_id
           AND s.tenant_id = sw.tenant_id
           AND s.ward_id = sw.home_ward_id
         WHERE sw.tenant_id = v_tenant
           AND sw.staff_id = v_staff_id
           AND sw.home_ward_id = v_home_ward_id
           AND sw.support_ward_id = p_host_ward_id
         ORDER BY (sw.revoked_at IS NULL) DESC, sw.created_at DESC
         LIMIT 1;
        IF v_staff_code IS NULL THEN
            RAISE EXCEPTION 'Invalid external support staff mapping'
                USING ERRCODE = '42501';
        END IF;

        v_matched_assign := NULL;
        SELECT a
          INTO v_matched_assign
          FROM jsonb_array_elements(v_rv_assignments) AS a
         WHERE coalesce((a->>'is_external_support')::boolean, false) IS TRUE
           AND (a->>'date')::date = v_work_date
           AND coalesce(a->>'shift_code', '') = v_shift_code
           AND (
               (nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                AND (a->>'staff_id')::uuid = v_staff_id)
               OR (nullif(coalesce(a->>'staff_id', ''), '') IS NULL
                   AND nullif(coalesce(a->>'home_ward_id', ''), '') IS NOT NULL
                   AND (a->>'home_ward_id')::uuid = v_home_ward_id
                   AND coalesce(a->>'staff', '') = v_staff_code)
           )
           AND (
               nullif(coalesce(a->>'home_ward_id', ''), '') IS NULL
               OR (a->>'home_ward_id')::uuid = v_home_ward_id
           )
         LIMIT 1;
        IF v_matched_assign IS NULL THEN
            RAISE EXCEPTION 'External support entry does not match published roster_version'
                USING ERRCODE = '42501';
        END IF;

        SELECT st.state, st.paid_minutes, st.perf_eligible,
               st.night_allowance_eligible, st.segments, st.summer_segments
          INTO v_st
          FROM public.shift_type st
         WHERE st.tenant_id = v_tenant
           AND st.ward_id = p_host_ward_id
           AND st.code = v_shift_code
         LIMIT 1;

        v_slot := coalesce(nullif(v_matched_assign->>'slot', ''), 'primary');
        v_state := coalesce(v_st.state, 'work');
        IF v_slot <> 'primary' OR v_state <> 'work' THEN
            IF v_workload <> 0 OR v_perf <> 0 OR v_night_elig IS TRUE OR v_is_night IS TRUE THEN
                RAISE EXCEPTION 'External support non-work/non-primary entry values mismatch'
                    USING ERRCODE = '42501';
            END IF;
        ELSE
            v_expected_paid := coalesce(
                (v_matched_assign->>'paid_minutes')::integer,
                v_st.paid_minutes,
                0
            );
            v_expected_perf := CASE
                WHEN coalesce(v_st.perf_eligible, true) THEN v_expected_paid
                ELSE 0
            END;
            v_expected_night_elig := coalesce(v_st.night_allowance_eligible, false);

            v_segs := CASE
                WHEN jsonb_typeof(v_matched_assign->'segments') = 'array'
                     AND jsonb_array_length(v_matched_assign->'segments') > 0
                THEN v_matched_assign->'segments'
                WHEN v_st.segments IS NOT NULL
                     AND jsonb_typeof(v_st.segments) = 'array'
                     AND jsonb_array_length(v_st.segments) > 0
                THEN v_st.segments
                ELSE '[]'::jsonb
            END;

            SELECT coalesce(sum(
                       CASE
                           WHEN end_m <= start_m THEN end_m + 1440 - start_m
                           ELSE end_m - start_m
                       END
                   ), 0)::integer,
                   coalesce(bool_or(end_m <= start_m OR day_off > 0), false)
              INTO v_seg_minutes, v_seg_cross
              FROM (
                  SELECT split_part(seg->>'start', ':', 1)::integer * 60
                         + split_part(seg->>'start', ':', 2)::integer AS start_m,
                         split_part(seg->>'end', ':', 1)::integer * 60
                         + split_part(seg->>'end', ':', 2)::integer AS end_m,
                         coalesce((seg->>'day_offset')::integer, 0) AS day_off
                    FROM jsonb_array_elements(v_segs) AS seg
                   WHERE nullif(seg->>'start', '') IS NOT NULL
                     AND nullif(seg->>'end', '') IS NOT NULL
              ) parsed_segs;

            v_expected_workload := CASE
                WHEN v_seg_minutes > 0 THEN v_seg_minutes
                ELSE v_expected_paid
            END;

            v_alt_workload := v_expected_workload;
            v_alt_cross := v_seg_cross;
            IF (jsonb_typeof(v_matched_assign->'segments') IS DISTINCT FROM 'array'
                OR jsonb_array_length(v_matched_assign->'segments') = 0)
               AND v_st.summer_segments IS NOT NULL
               AND jsonb_typeof(v_st.summer_segments) = 'array'
               AND jsonb_array_length(v_st.summer_segments) > 0
            THEN
                SELECT coalesce(sum(
                           CASE
                               WHEN end_m <= start_m THEN end_m + 1440 - start_m
                               ELSE end_m - start_m
                           END
                       ), 0)::integer,
                       coalesce(bool_or(end_m <= start_m OR day_off > 0), false)
                  INTO v_alt_workload, v_alt_cross
                  FROM (
                      SELECT split_part(seg->>'start', ':', 1)::integer * 60
                             + split_part(seg->>'start', ':', 2)::integer AS start_m,
                             split_part(seg->>'end', ':', 1)::integer * 60
                             + split_part(seg->>'end', ':', 2)::integer AS end_m,
                             coalesce((seg->>'day_offset')::integer, 0) AS day_off
                        FROM jsonb_array_elements(v_st.summer_segments) AS seg
                       WHERE nullif(seg->>'start', '') IS NOT NULL
                         AND nullif(seg->>'end', '') IS NOT NULL
                  ) parsed_summer_segs;
                IF v_alt_workload <= 0 THEN
                    v_alt_workload := v_expected_paid;
                END IF;
            END IF;

            IF v_perf IS DISTINCT FROM v_expected_perf
               OR v_night_elig IS DISTINCT FROM v_expected_night_elig
               OR (v_workload IS DISTINCT FROM v_expected_workload
                   AND v_workload IS DISTINCT FROM v_alt_workload)
               OR (v_is_cross IS DISTINCT FROM v_seg_cross
                   AND v_is_cross IS DISTINCT FROM v_alt_cross)
            THEN
                RAISE EXCEPTION 'External support entry figures mismatch published roster_version'
                    USING ERRCODE = '42501';
            END IF;
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1
          FROM jsonb_array_elements(v_entries) AS e
         GROUP BY pg_catalog.btrim(coalesce(e->>'idempotency_key', ''))
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION 'Duplicate idempotency_key in external support entries'
            USING ERRCODE = '42501';
    END IF;

    IF EXISTS (
        WITH rv_ext AS (
            SELECT sw_match.staff_id,
                   sw_match.home_ward_id,
                   (a->>'date')::date AS work_date,
                   coalesce(a->>'shift_code', '') AS shift_code,
                   count(*)::integer AS cnt
              FROM jsonb_array_elements(v_rv_assignments) AS a
              JOIN LATERAL (
                  SELECT sw.staff_id, sw.home_ward_id
                    FROM public.staff_support_ward sw
                    JOIN public.staff s
                      ON s.id = sw.staff_id
                     AND s.tenant_id = sw.tenant_id
                     AND s.ward_id = sw.home_ward_id
                   WHERE sw.tenant_id = v_tenant
                     AND sw.support_ward_id = p_host_ward_id
                     AND (
                         (nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                          AND (a->>'staff_id')::uuid = sw.staff_id
                          AND (nullif(coalesce(a->>'home_ward_id', ''), '') IS NULL
                               OR (a->>'home_ward_id')::uuid = sw.home_ward_id))
                         OR (nullif(coalesce(a->>'staff_id', ''), '') IS NULL
                             AND nullif(coalesce(a->>'home_ward_id', ''), '') IS NOT NULL
                             AND (a->>'home_ward_id')::uuid = sw.home_ward_id
                             AND coalesce(a->>'staff', '') = s.code)
                     )
                   ORDER BY (sw.revoked_at IS NULL) DESC, sw.created_at DESC
                   LIMIT 1
              ) AS sw_match ON true
             WHERE coalesce((a->>'is_external_support')::boolean, false) IS TRUE
             GROUP BY sw_match.staff_id, sw_match.home_ward_id,
                      (a->>'date')::date, coalesce(a->>'shift_code', '')
        ),
        in_ext AS (
            SELECT (e->>'staff_id')::uuid AS staff_id,
                   (e->>'home_ward_id')::uuid AS home_ward_id,
                   (e->>'work_date')::date AS work_date,
                   coalesce(e->>'shift_code', '') AS shift_code,
                   count(*)::integer AS cnt
              FROM jsonb_array_elements(v_entries) AS e
             GROUP BY (e->>'staff_id')::uuid, (e->>'home_ward_id')::uuid,
                      (e->>'work_date')::date, coalesce(e->>'shift_code', '')
        )
        SELECT 1
          FROM rv_ext r
          FULL OUTER JOIN in_ext i
            ON i.staff_id = r.staff_id
           AND i.home_ward_id = r.home_ward_id
           AND i.work_date = r.work_date
           AND i.shift_code = r.shift_code
         WHERE coalesce(r.cnt, 0) <> coalesce(i.cnt, 0)
    ) THEN
        RAISE EXCEPTION 'External support entry multiplicity mismatches published roster_version'
            USING ERRCODE = '42501';
    END IF;

    v_period_delta_prefix := 'ext_plan:' || p_host_ward_id::text || ':' || p_period_id::text || ':';

    FOR v_lock_key IN
        SELECT DISTINCT k
          FROM (
              SELECT v_tenant::text || ':' || p_host_ward_id::text || ':'
                     || pg_catalog.btrim(e->>'settlement_month') AS k
                FROM jsonb_array_elements(v_entries) AS e
              UNION
              SELECT v_tenant::text || ':' || (e->>'home_ward_id')::uuid::text || ':'
                     || pg_catalog.btrim(e->>'settlement_month') AS k
                FROM jsonb_array_elements(v_entries) AS e
              UNION
              SELECT v_tenant::text || ':' || p_host_ward_id::text || ':'
                     || pg_catalog.btrim(w.settlement_month) AS k
                FROM public.work_hour_entry w
               WHERE w.tenant_id = v_tenant
                 AND w.ward_id = p_host_ward_id
                 AND w.staff_ward_id <> p_host_ward_id
                 AND w.caliber = 'plan'
                 AND w.source_kind = 'published_plan'
                 AND w.source_entity_id = p_period_id::text
                 AND NOT w.is_superseded
              UNION
              SELECT v_tenant::text || ':' || w.staff_ward_id::text || ':'
                     || pg_catalog.btrim(w.settlement_month) AS k
                FROM public.work_hour_entry w
               WHERE w.tenant_id = v_tenant
                 AND w.ward_id = p_host_ward_id
                 AND w.staff_ward_id <> p_host_ward_id
                 AND w.caliber = 'plan'
                 AND w.source_kind = 'published_plan'
                 AND w.source_entity_id = p_period_id::text
                 AND NOT w.is_superseded
              UNION
              SELECT v_tenant::text || ':' || p_host_ward_id::text || ':'
                     || pg_catalog.btrim(d.original_month) AS k
                FROM public.settlement_delta_record d
               WHERE d.tenant_id = v_tenant
                 AND d.original_record_kind = 'work_hour_entry'
                 AND d.correction_key LIKE (v_period_delta_prefix || '%')
              UNION
              SELECT v_tenant::text || ':' || d.ward_id::text || ':'
                     || pg_catalog.btrim(d.original_month) AS k
                FROM public.settlement_delta_record d
               WHERE d.tenant_id = v_tenant
                 AND d.original_record_kind = 'work_hour_entry'
                 AND d.correction_key LIKE (v_period_delta_prefix || '%')
          ) keys
         ORDER BY k ASC
    LOOP
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_lock_key, 0));
    END LOOP;

    FOR v_old IN
        SELECT w.id, w.staff_ward_id, pg_catalog.btrim(w.settlement_month) AS s_month
          FROM public.work_hour_entry w
         WHERE w.tenant_id = v_tenant
           AND w.ward_id = p_host_ward_id
           AND w.staff_ward_id <> p_host_ward_id
           AND w.caliber = 'plan'
           AND w.source_kind = 'published_plan'
           AND w.source_entity_id = p_period_id::text
           AND w.source_version < p_pub_ver
           AND NOT w.is_superseded
         ORDER BY w.work_date ASC, w.staff_id ASC, w.id ASC
    LOOP
        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = p_host_ward_id
               AND c.settlement_month = v_old.s_month
               AND c.status = 'settled'
        ) INTO v_host_settled;
        IF v_host_settled THEN
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_old.staff_ward_id
               AND c.settlement_month = v_old.s_month
               AND c.status = 'settled'
        ) INTO v_home_settled;
        IF NOT v_home_settled THEN
            UPDATE public.work_hour_entry
               SET is_superseded = true
             WHERE id = v_old.id AND tenant_id = v_tenant;
        END IF;
    END LOOP;

    FOR v_item IN SELECT value FROM jsonb_array_elements(v_entries)
    LOOP
        v_staff_id := (v_item->>'staff_id')::uuid;
        v_home_ward_id := (v_item->>'home_ward_id')::uuid;
        v_work_date := (v_item->>'work_date')::date;
        v_month := pg_catalog.btrim(v_item->>'settlement_month');
        v_idem_key := v_item->>'idempotency_key';
        v_shift_code := v_item->>'shift_code';
        v_tmpl_id := CASE
            WHEN nullif(coalesce(v_item->>'shift_template_id', ''), '') IS NOT NULL
            THEN (v_item->>'shift_template_id')::uuid
            ELSE NULL
        END;
        v_tmpl_ver := CASE
            WHEN nullif(coalesce(v_item->>'shift_template_version', ''), '') IS NOT NULL
            THEN (v_item->>'shift_template_version')::integer
            ELSE NULL
        END;
        v_workload := coalesce((v_item->>'workload_minutes')::integer, 0);
        v_perf := coalesce((v_item->>'performance_minutes')::integer, 0);
        v_is_night := coalesce((v_item->>'is_night')::boolean, false);
        v_night_elig := coalesce((v_item->>'night_allowance_eligible')::boolean, false);
        v_ot_elig := coalesce((v_item->>'overtime_eligible')::boolean, false);
        v_perf_elig := coalesce((v_item->>'perf_eligible')::boolean, true);
        v_is_cross := coalesce((v_item->>'is_cross_midnight')::boolean, false);
        v_note := coalesce(v_item->>'note', '');

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = p_host_ward_id
               AND c.settlement_month = v_month
               AND c.status = 'settled'
        ) INTO v_host_settled;
        IF v_host_settled THEN
            v_skipped_settled_count := v_skipped_settled_count + 1;
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_home_ward_id
               AND c.settlement_month = v_month
               AND c.status = 'settled'
        ) INTO v_home_settled;

        IF NOT v_home_settled THEN
            INSERT INTO public.work_hour_entry (
                id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
                caliber, source_kind, source_entity_id, source_version, idempotency_key,
                shift_code, shift_template_id, shift_template_version,
                workload_minutes, performance_minutes, is_night, night_allowance_eligible,
                overtime_eligible, perf_eligible, is_cross_midnight, note, created_by
            ) VALUES (
                pg_catalog.gen_random_uuid(), v_tenant, p_host_ward_id, v_staff_id,
                v_home_ward_id, v_work_date, v_month,
                'plan', 'published_plan', p_period_id::text, p_pub_ver, v_idem_key,
                v_shift_code, v_tmpl_id, v_tmpl_ver,
                v_workload, v_perf, v_is_night, v_night_elig,
                v_ot_elig, v_perf_elig, v_is_cross, v_note, v_actor
            )
            ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
            RETURNING id INTO v_entry_id;

            IF v_entry_id IS NOT NULL THEN
                v_created_count := v_created_count + 1;
            ELSE
                v_existing_count := v_existing_count + 1;
            END IF;
        END IF;
    END LOOP;

    FOR v_key IN
        SELECT DISTINCT staff_id, home_ward_id, work_date, s_month
          FROM (
              SELECT w.staff_id,
                     w.staff_ward_id AS home_ward_id,
                     w.work_date,
                     pg_catalog.btrim(w.settlement_month) AS s_month
                FROM public.work_hour_entry w
               WHERE w.tenant_id = v_tenant
                 AND w.ward_id = p_host_ward_id
                 AND w.staff_ward_id <> p_host_ward_id
                 AND w.caliber = 'plan'
                 AND w.source_kind = 'published_plan'
                 AND w.source_entity_id = p_period_id::text
                 AND NOT w.is_superseded
              UNION
              SELECT d.staff_id,
                     d.ward_id AS home_ward_id,
                     split_part(d.correction_key, ':', 5)::date AS work_date,
                     pg_catalog.btrim(d.original_month) AS s_month
                FROM public.settlement_delta_record d
               WHERE d.tenant_id = v_tenant
                 AND d.original_record_kind = 'work_hour_entry'
                 AND d.correction_key LIKE (v_period_delta_prefix || '%')
                 AND split_part(d.correction_key, ':', 5) ~ '^\\d{4}-\\d{2}-\\d{2}$'
              UNION
              SELECT (e->>'staff_id')::uuid AS staff_id,
                     (e->>'home_ward_id')::uuid AS home_ward_id,
                     (e->>'work_date')::date AS work_date,
                     pg_catalog.btrim(e->>'settlement_month') AS s_month
                FROM jsonb_array_elements(v_entries) AS e
          ) all_keys
         ORDER BY s_month ASC, home_ward_id ASC, work_date ASC, staff_id ASC
    LOOP
        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = p_host_ward_id
               AND c.settlement_month = v_key.s_month
               AND c.status = 'settled'
        ) INTO v_host_settled;
        IF v_host_settled THEN
            CONTINUE;
        END IF;

        SELECT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_key.home_ward_id
               AND c.settlement_month = v_key.s_month
               AND c.status = 'settled'
        ) INTO v_home_settled;
        IF NOT v_home_settled THEN
            CONTINUE;
        END IF;

        v_key_prefix := v_period_delta_prefix
                        || v_key.staff_id::text || ':'
                        || pg_catalog.to_char(v_key.work_date, 'YYYY-MM-DD') || ':'
                        || v_key.s_month || ':';
        v_corr_key := v_key_prefix || 'v' || p_pub_ver::text;

        SELECT d.id INTO v_delta_id
          FROM public.settlement_delta_record d
         WHERE d.tenant_id = v_tenant
           AND d.ward_id = v_key.home_ward_id
           AND d.correction_key = v_corr_key
         LIMIT 1;
        IF v_delta_id IS NOT NULL THEN
            v_existing_delta_count := v_existing_delta_count + 1;
            CONTINUE;
        END IF;

        SELECT coalesce(sum(coalesce((e->>'workload_minutes')::integer, 0)), 0)::integer,
               coalesce(sum(coalesce((e->>'performance_minutes')::integer, 0)), 0)::integer,
               coalesce(sum(CASE WHEN coalesce((e->>'night_allowance_eligible')::boolean, false)
                                 THEN 1 ELSE 0 END), 0)::integer
          INTO v_desired_workload, v_desired_perf, v_desired_night
          FROM jsonb_array_elements(v_entries) AS e
         WHERE (e->>'staff_id')::uuid = v_key.staff_id
           AND (e->>'home_ward_id')::uuid = v_key.home_ward_id
           AND (e->>'work_date')::date = v_key.work_date
           AND pg_catalog.btrim(e->>'settlement_month') = v_key.s_month;

        SELECT coalesce(sum(coalesce(w.workload_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(w.performance_minutes, 0)), 0)::integer,
               coalesce(sum(CASE WHEN coalesce(w.night_allowance_eligible, false)
                                 THEN 1 ELSE 0 END), 0)::integer
          INTO v_booked_whe_workload, v_booked_whe_perf, v_booked_whe_night
          FROM public.work_hour_entry w
         WHERE w.tenant_id = v_tenant
           AND w.ward_id = p_host_ward_id
           AND w.staff_id = v_key.staff_id
           AND w.staff_ward_id = v_key.home_ward_id
           AND w.work_date = v_key.work_date
           AND pg_catalog.btrim(w.settlement_month) = v_key.s_month
           AND w.caliber = 'plan'
           AND w.source_kind = 'published_plan'
           AND w.source_entity_id = p_period_id::text
           AND NOT w.is_superseded;

        SELECT coalesce(sum(coalesce(d.delta_workload_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_performance_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_night_count, 0)), 0)::integer
          INTO v_booked_delta_workload, v_booked_delta_perf, v_booked_delta_night
          FROM public.settlement_delta_record d
         WHERE d.tenant_id = v_tenant
           AND d.ward_id = v_key.home_ward_id
           AND d.staff_id = v_key.staff_id
           AND pg_catalog.btrim(d.original_month) = v_key.s_month
           AND d.original_record_kind = 'work_hour_entry'
           AND d.correction_key LIKE (v_key_prefix || 'v%');

        v_delta_workload := v_desired_workload - (v_booked_whe_workload + v_booked_delta_workload);
        v_delta_perf := v_desired_perf - (v_booked_whe_perf + v_booked_delta_perf);
        v_delta_night := v_desired_night - (v_booked_whe_night + v_booked_delta_night);

        IF v_delta_workload = 0 AND v_delta_perf = 0 AND v_delta_night = 0 THEN
            IF v_desired_workload <> 0 OR v_desired_perf <> 0 OR v_desired_night <> 0 THEN
                v_skipped_settled_count := v_skipped_settled_count + 1;
            END IF;
            CONTINUE;
        END IF;

        v_target_date := (
            pg_catalog.to_date(v_key.s_month || '-01', 'YYYY-MM-DD') + interval '1 month'
        )::date;
        v_iter := 0;
        LOOP
            v_iter := v_iter + 1;
            IF v_iter > 36 THEN
                RAISE EXCEPTION
                    'No unsettled month available within 36 months for external delta'
                    USING ERRCODE = '42501';
            END IF;
            v_target_month := pg_catalog.to_char(v_target_date, 'YYYY-MM');
            PERFORM pg_catalog.pg_advisory_xact_lock(
                pg_catalog.hashtextextended(
                    v_tenant::text || ':' || v_key.home_ward_id::text || ':' || v_target_month, 0
                )
            );
            IF NOT EXISTS (
                SELECT 1 FROM public.night_allowance_claim c
                 WHERE c.tenant_id = v_tenant
                   AND c.ward_id = v_key.home_ward_id
                   AND c.settlement_month = v_target_month
                   AND c.status = 'settled'
            ) THEN
                EXIT;
            END IF;
            v_target_date := (v_target_date + interval '1 month')::date;
        END LOOP;

        SELECT c.id INTO v_draft_claim_id
          FROM public.night_allowance_claim c
         WHERE c.tenant_id = v_tenant
           AND c.ward_id = v_key.home_ward_id
           AND c.settlement_month = v_target_month
           AND c.status IN ('draft', 'rejected')
           FOR UPDATE;
        v_init_status := CASE
            WHEN v_draft_claim_id IS NOT NULL THEN 'included_in_claim'
            ELSE 'pending'
        END;

        INSERT INTO public.settlement_delta_record (
            id, tenant_id, ward_id, staff_id, staff_ward_id,
            original_month, target_month, target_claim_id,
            original_record_id, original_record_kind, correction_key, delta_kind,
            delta_workload_minutes, delta_performance_minutes,
            delta_night_count, delta_amount_cents, reason, status, created_by
        ) VALUES (
            pg_catalog.gen_random_uuid(), v_tenant, v_key.home_ward_id,
            v_key.staff_id, v_key.home_ward_id,
            v_key.s_month, v_target_month, v_draft_claim_id,
            p_period_id, 'work_hour_entry', v_corr_key,
            CASE WHEN v_delta_night <> 0 THEN 'hours_and_allowance' ELSE 'work_hours' END,
            v_delta_workload, v_delta_perf, v_delta_night, 0,
            '跨病区支援排班变更命中归属病区已结算月 '
                || v_key.s_month
                || ' 自动顺延至 '
                || v_target_month,
            v_init_status, v_actor
        )
        ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
        RETURNING id INTO v_delta_id;

        IF v_delta_id IS NOT NULL THEN
            v_created_delta_count := v_created_delta_count + 1;
        ELSE
            v_existing_delta_count := v_existing_delta_count + 1;
        END IF;
    END LOOP;

    RETURN pg_catalog.jsonb_build_object(
        'created_count', v_created_count,
        'existing_count', v_existing_count,
        'skipped_settled_count', v_skipped_settled_count,
        'created_delta_count', v_created_delta_count,
        'existing_delta_count', v_existing_delta_count
    );
END;
$$;
REVOKE ALL ON FUNCTION public.sync_external_support_published_hours(uuid, uuid, integer, jsonb)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.sync_external_support_published_hours(uuid, uuid, integer, jsonb)
    TO nsched_app;
"""


def upgrade() -> None:
    op.execute(FUNCTIONS_UP)
    op.execute(R4B_SCHEMA_AND_BACKFILL_UP)
    op.execute(R4B_FUNCTIONS_UP)


def downgrade() -> None:
    op.execute(R4B_DOWN_SQL)
    op.execute(FUNCTIONS_DOWN)
