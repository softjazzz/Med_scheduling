"""Codex Round-3 final closure (R3-A + R3-B): forward-only schema, RLS & function hardening.

Moves R3-A's SQL function updates out of 0023 (preserving 0023-0026 immutability) and closes
all remaining R3-B database-layer defects:
1. Carries forward R3-A's `published_external_night_assignments` and
   `external_support_staff_profiles` (adding `restriction_windows jsonb`).
2. Tightens `user_org_scope` RLS write policies strictly to `nursing_dept` (S27 AC-02).
3. Separates explicit department data scopes (`app_department_data_read_ids` /
   `app_department_data_write_ids`) from org-tree ancestor navigation (`app_read_department_ids`)
   and wires integration/rejected-row/performance-push RLS policies to department data scopes.
4. Backfills legacy department/campus scheduling delegations held by `dept_head_nurse` or
   recorded by `specialist.grant` audit events, and updates `user_org_scope_active_uniq` to
   include `grant_kind` so `org_assignment` and `specialist_delegation` coexist cleanly.
5. Hardens `guard_settled_work_hour_immutability()` to lock and check BOTH host `ward_id` and
   home `staff_ward_id` in deterministic ascending order (deadlock-free), and adds narrow
   `SECURITY DEFINER` helper `sync_external_support_published_hours` so external-support shifts
   for a nurse whose home ward month is settled route exact net billing deltas into the home
   ward's next unsettled month without mutating settled sources.

Revision ID: 0027
Revises: 0026
"""

from __future__ import annotations

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

SCHEMA_AND_HELPERS_UP = """
-- 1. Allow org_assignment & specialist_delegation coexistence on (user, scope_level, scope_id)
DROP INDEX IF EXISTS public.user_org_scope_active_uniq;
CREATE UNIQUE INDEX user_org_scope_active_uniq
    ON public.user_org_scope (user_id, scope_level, scope_id, grant_kind)
    WHERE revoked_at IS NULL;

-- 2. Backfill legacy department/campus scheduling delegations missed by 0024
UPDATE public.user_org_scope s
   SET grant_kind = 'specialist_delegation'
  FROM public.app_user u
 WHERE u.id = s.user_id
   AND u.tenant_id = s.tenant_id
   AND s.grant_kind = 'org_assignment'
   AND (
       (
           u.role = 'dept_head_nurse'
           AND s.scope_level IN ('campus', 'tenant')
       )
       OR (
           u.role = 'dept_head_nurse'
           AND s.scope_level = 'department'
           AND s.granted_by IS NOT NULL
           AND s.allow_cross_ward_copy IS TRUE
       )
       OR (
           s.granted_by IS NOT NULL
           AND EXISTS (
               SELECT 1
                 FROM public.audit_event ae
                WHERE ae.tenant_id = s.tenant_id
                  AND ae.action = 'specialist.grant'
                  AND ae.target_type = 'user'
                  AND ae.target_id = s.user_id::text
                  AND coalesce(ae.detail->'grant_ids', '[]'::jsonb) ? s.id::text
           )
       )
   );

-- 3. Explicit department-level data scopes (strictly tenant/campus/department grants,
--    never ancestor departments inferred from single-ward grants for org-tree navigation).
CREATE FUNCTION public.app_department_data_read_ids() RETURNS uuid[]
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.app_uuid_list('app.department_data_read_ids');
$$;
REVOKE ALL ON FUNCTION public.app_department_data_read_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_department_data_read_ids() TO nsched_app;

CREATE FUNCTION public.app_department_data_write_ids() RETURNS uuid[]
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.app_uuid_list('app.department_data_write_ids');
$$;
REVOKE ALL ON FUNCTION public.app_department_data_write_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_department_data_write_ids() TO nsched_app;

-- 4. Explicit attribution-date marker on work_hour_entry: distinguishes attributed-date
--    actual_attendance rows (gate punches + post-0027 manual actual_attendance) from legacy
--    pre-0027 start-date-keyed manual actual_attendance rows without fragile adjacency guessing.
ALTER TABLE public.work_hour_entry
    ADD COLUMN IF NOT EXISTS work_date_attributed boolean NOT NULL DEFAULT false;

ALTER TABLE public.work_hour_entry
    DISABLE TRIGGER trg_guard_settled_work_hour_immutability;
UPDATE public.work_hour_entry w
   SET work_date_attributed = true
 WHERE w.source_kind = 'actual_attendance'
   AND (
       w.idempotency_key LIKE 'att:%'
       OR EXISTS (
           SELECT 1
             FROM public.attendance_punch_record apr
            WHERE apr.tenant_id = w.tenant_id
              AND apr.work_hour_entry_id = w.id
       )
       OR (
           w.is_cross_midnight IS TRUE
           AND w.idempotency_key LIKE ('%:' || pg_catalog.to_char(w.work_date - 1, 'YYYY-MM-DD'))
       )
   );
ALTER TABLE public.work_hour_entry
    ENABLE TRIGGER trg_guard_settled_work_hour_immutability;
"""

RLS_POLICIES_UP = """
-- 1. S27 AC-02: Direct INSERT/UPDATE on user_org_scope strictly restricted to nursing_dept
--    (non-nursing_dept roles including dept_head_nurse MUST be denied at RLS layer).
DROP POLICY IF EXISTS org_user_scope_insert ON public.user_org_scope;
DROP POLICY IF EXISTS org_user_scope_update ON public.user_org_scope;

CREATE POLICY org_user_scope_insert ON public.user_org_scope FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND scope_id = public.app_current_tenant()
             AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_campus_data_write_ids())))
            OR (scope_level = 'department'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_department_data_write_ids())))
            OR (scope_level = 'ward'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_write_ward_ids())))
        )
    );

CREATE POLICY org_user_scope_update ON public.user_org_scope FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND scope_id = public.app_current_tenant()
             AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_campus_data_write_ids())))
            OR (scope_level = 'department'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_department_data_write_ids())))
            OR (scope_level = 'ward'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_write_ward_ids())))
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND scope_id = public.app_current_tenant()
             AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_campus_data_write_ids())))
            OR (scope_level = 'department'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_department_data_write_ids())))
            OR (scope_level = 'ward'
                AND (public.app_has_tenant_write_scope()
                     OR scope_id = ANY(public.app_write_ward_ids())))
        )
    );

-- 2. Wire department-level data RLS policies to explicit app_department_data_*_ids()
--    (never ancestor departments inferred from a single-ward grant).
DROP POLICY IF EXISTS org_integration_batch_select ON public.integration_delivery_batch;
DROP POLICY IF EXISTS org_integration_batch_insert ON public.integration_delivery_batch;
DROP POLICY IF EXISTS org_integration_batch_update ON public.integration_delivery_batch;

CREATE POLICY org_integration_batch_select ON public.integration_delivery_batch FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (scope_level = 'tenant'
             AND public.app_actor_role() = 'nursing_dept'
             AND public.app_has_tenant_read_scope())
            OR (scope_level = 'campus'
                AND public.app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(public.app_campus_data_read_ids()))
            OR (scope_level = 'department'
                AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                AND department_id = ANY(public.app_department_data_read_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(public.app_read_ward_ids()))
        )
    );

CREATE POLICY org_integration_batch_insert ON public.integration_delivery_batch FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (public.app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
                 OR (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                 OR (scope_level = 'department'
                     AND department_id = ANY(public.app_department_data_write_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    );

CREATE POLICY org_integration_batch_update ON public.integration_delivery_batch FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (public.app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
                 OR (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                 OR (scope_level = 'department'
                     AND department_id = ANY(public.app_department_data_write_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (public.app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
                 OR (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                 OR (scope_level = 'department'
                     AND department_id = ANY(public.app_department_data_write_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    );

DROP POLICY IF EXISTS org_hr_sync_record_select ON public.hr_sync_record;
DROP POLICY IF EXISTS org_hr_sync_record_insert ON public.hr_sync_record;

CREATE POLICY org_hr_sync_record_select ON public.hr_sync_record FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (target_ward_id IS NOT NULL AND target_ward_id = ANY(public.app_read_ward_ids()))
            OR (
                target_ward_id IS NULL
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = hr_sync_record.tenant_id
                       AND b.id = hr_sync_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_read_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_read_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_department_data_read_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_read_ward_ids()))
                       )
                )
            )
        )
    );

CREATE POLICY org_hr_sync_record_insert ON public.hr_sync_record FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (target_ward_id IS NOT NULL AND target_ward_id = ANY(public.app_write_ward_ids()))
            OR (
                target_ward_id IS NULL
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = hr_sync_record.tenant_id
                       AND b.id = hr_sync_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_write_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_write_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_department_data_write_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_write_ward_ids()))
                       )
                )
            )
        )
    );

DROP POLICY IF EXISTS org_attendance_punch_select ON public.attendance_punch_record;
DROP POLICY IF EXISTS org_attendance_punch_insert ON public.attendance_punch_record;

CREATE POLICY org_attendance_punch_select ON public.attendance_punch_record FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN (
            'nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist'
        )
        AND (
            (ward_id IS NOT NULL AND ward_id = ANY(public.app_read_ward_ids()))
            OR (
                ward_id IS NULL
                AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = attendance_punch_record.tenant_id
                       AND b.id = attendance_punch_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_read_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_read_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_department_data_read_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_read_ward_ids()))
                       )
                )
            )
        )
    );

CREATE POLICY org_attendance_punch_insert ON public.attendance_punch_record FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (ward_id IS NOT NULL AND ward_id = ANY(public.app_write_ward_ids()))
            OR (
                ward_id IS NULL
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = attendance_punch_record.tenant_id
                       AND b.id = attendance_punch_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_write_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_write_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_department_data_write_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_write_ward_ids()))
                       )
                )
            )
        )
    );

DROP POLICY IF EXISTS org_perf_push_batch_select ON public.performance_push_batch;
DROP POLICY IF EXISTS org_perf_push_batch_insert ON public.performance_push_batch;
DROP POLICY IF EXISTS org_perf_push_batch_update ON public.performance_push_batch;

CREATE POLICY org_perf_push_batch_select ON public.performance_push_batch FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_read_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_read_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_read_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_department_data_read_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_read_ward_ids()))
                )
            )
        )
    );

CREATE POLICY org_perf_push_batch_insert ON public.performance_push_batch FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_write_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_write_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_department_data_write_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
                )
            )
        )
    );

CREATE POLICY org_perf_push_batch_update ON public.performance_push_batch FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_write_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_write_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_department_data_write_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
                )
            )
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_write_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_write_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_department_data_write_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
                )
            )
        )
    );
"""

FUNCTIONS_UP = """
-- 1. Carry forward R3-A published_external_night_assignments update (0023 remains immutable)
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

-- 2. Carry forward R3-A external_support_staff_profiles update (adds restriction_windows jsonb)
DROP FUNCTION IF EXISTS public.external_support_staff_profiles(uuid);
CREATE FUNCTION public.external_support_staff_profiles(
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

-- 3. Update resolve_user_org_scopes to expose explicit department_data_read_ids / write_ids
DROP FUNCTION IF EXISTS public.resolve_user_org_scopes(uuid);
CREATE FUNCTION public.resolve_user_org_scopes(p_user_id uuid)
RETURNS TABLE (
    read_ward_ids uuid[],
    write_ward_ids uuid[],
    read_department_ids uuid[],
    write_department_ids uuid[],
    read_campus_ids uuid[],
    write_campus_ids uuid[],
    cross_ward_copy_ward_ids uuid[],
    pregnancy_read_ward_ids uuid[],
    pregnancy_write_ward_ids uuid[],
    has_tenant_read_scope boolean,
    has_tenant_write_scope boolean,
    campus_data_read_ids uuid[],
    campus_data_write_ids uuid[],
    department_data_read_ids uuid[],
    department_data_write_ids uuid[]
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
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
    v_preg_read_wards uuid[] := '{}';
    v_preg_write_wards uuid[] := '{}';
    v_has_tenant_read boolean := false;
    v_has_tenant_write boolean := false;
    v_campus_data_read uuid[] := '{}';
    v_campus_data_write uuid[] := '{}';
    v_dept_data_read uuid[] := '{}';
    v_dept_data_write uuid[] := '{}';
BEGIN
    IF p_user_id IS NULL THEN
        RETURN;
    END IF;

    SELECT u.tenant_id, u.role, u.active
      INTO v_tenant_id, v_role, v_active
      FROM public.app_user u
     WHERE u.id = p_user_id;

    IF NOT FOUND OR (v_active IS NOT TRUE) THEN
        RETURN;
    END IF;

    IF v_role = 'nurse' THEN
        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
          INTO v_read_wards
          FROM public.user_ward uw
          JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
         WHERE uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.department_id), '{}')
          INTO v_read_depts
          FROM public.ward w
         WHERE w.tenant_id = v_tenant_id AND w.id = ANY(v_read_wards)
           AND w.department_id IS NOT NULL;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT cid), '{}')
          INTO v_read_campuses
          FROM (
              SELECT ws.site_id AS cid
                FROM public.ward_site ws
               WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = ANY(v_read_wards)
              UNION
              SELECT d.campus_id AS cid
                FROM public.department d
               WHERE d.tenant_id = v_tenant_id AND d.id = ANY(v_read_depts)
                 AND d.campus_id IS NOT NULL
          ) c;

        RETURN QUERY SELECT
            v_read_wards, '{}'::uuid[], v_read_depts, '{}'::uuid[],
            v_read_campuses, '{}'::uuid[], '{}'::uuid[],
            '{}'::uuid[], '{}'::uuid[], false, false,
            '{}'::uuid[], '{}'::uuid[], '{}'::uuid[], '{}'::uuid[];
        RETURN;
    END IF;

    -- Explicit active user_org_scope write expansion (downward only, never upward).
    SELECT coalesce(pg_catalog.array_agg(DISTINCT cid), '{}')
      INTO v_write_campuses
      FROM (
          SELECT st.id AS cid
            FROM public.user_org_scope s
            JOIN public.site st ON st.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'campus' AND s.scope_id = st.id)
             )
      ) wc;

    SELECT coalesce(pg_catalog.array_agg(DISTINCT did), '{}')
      INTO v_write_depts
      FROM (
          SELECT d.id AS did
            FROM public.user_org_scope s
            JOIN public.department d ON d.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'campus' AND d.campus_id = s.scope_id)
                 OR (s.scope_level = 'department' AND d.id = s.scope_id)
             )
      ) wd;

    SELECT coalesce(pg_catalog.array_agg(DISTINCT wid), '{}')
      INTO v_write_wards
      FROM (
          SELECT w.id AS wid
            FROM public.user_org_scope s
            JOIN public.ward w ON w.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                 OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                 OR (s.scope_level = 'campus' AND (
                     EXISTS (
                         SELECT 1 FROM public.ward_site ws
                          WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                            AND ws.site_id = s.scope_id
                     )
                     OR EXISTS (
                         SELECT 1 FROM public.department d
                          WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                            AND d.campus_id = s.scope_id
                     )
                 ))
             )
          UNION
          SELECT w.id AS wid
            FROM public.user_ward uw
            JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
           WHERE v_role = 'head_nurse'
             AND uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id
      ) ww;

    SELECT coalesce(pg_catalog.array_agg(DISTINCT wid), '{}')
      INTO v_copy_wards
      FROM (
          SELECT w.id AS wid
            FROM public.user_org_scope s
            JOIN public.ward w ON w.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND s.allow_cross_ward_copy
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                 OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                 OR (s.scope_level = 'campus' AND (
                     EXISTS (
                         SELECT 1 FROM public.ward_site ws
                          WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                            AND ws.site_id = s.scope_id
                     )
                     OR EXISTS (
                         SELECT 1 FROM public.department d
                          WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                            AND d.campus_id = s.scope_id
                     )
                 ))
             )
      ) cw;

    IF v_role = 'nursing_dept' THEN
        SELECT EXISTS (
            SELECT 1 FROM public.user_org_scope s
             WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
               AND s.revoked_at IS NULL
               AND s.scope_level = 'tenant' AND s.scope_id = v_tenant_id
               AND s.access_mode = 'write'
        ) INTO v_has_tenant_write;

        SELECT EXISTS (
            SELECT 1 FROM public.user_org_scope s
             WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
               AND s.revoked_at IS NULL
               AND s.scope_level = 'tenant' AND s.scope_id = v_tenant_id
        ) INTO v_has_tenant_read;

        IF (v_has_tenant_read IS NOT TRUE)
           AND NOT EXISTS (
               SELECT 1 FROM public.user_org_scope s
                WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
           )
        THEN
            v_has_tenant_read := true;
        END IF;
    END IF;

    IF v_role = 'nursing_dept' AND v_has_tenant_read IS TRUE THEN
        SELECT coalesce(pg_catalog.array_agg(st.id), '{}') INTO v_read_campuses
          FROM public.site st WHERE st.tenant_id = v_tenant_id;
        SELECT coalesce(pg_catalog.array_agg(d.id), '{}') INTO v_read_depts
          FROM public.department d WHERE d.tenant_id = v_tenant_id;
        SELECT coalesce(pg_catalog.array_agg(w.id), '{}') INTO v_read_wards
          FROM public.ward w WHERE w.tenant_id = v_tenant_id;
        v_campus_data_read := v_read_campuses;
        v_dept_data_read := v_read_depts;
    ELSE
        SELECT coalesce(pg_catalog.array_agg(DISTINCT wid), '{}')
          INTO v_read_wards
          FROM (
              SELECT w.id AS wid
                FROM public.user_org_scope s
                JOIN public.ward w ON w.tenant_id = v_tenant_id
               WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
                 AND s.revoked_at IS NULL
                 AND (
                     (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                     OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                     OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                     OR (s.scope_level = 'campus' AND (
                         EXISTS (
                             SELECT 1 FROM public.ward_site ws
                              WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                                AND ws.site_id = s.scope_id
                         )
                         OR EXISTS (
                             SELECT 1 FROM public.department d
                              WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                                AND d.campus_id = s.scope_id
                         )
                     ))
                 )
              UNION
              SELECT w.id AS wid
                FROM public.user_ward uw
                JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
               WHERE v_role = 'head_nurse'
                 AND uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id
          ) rw;

        -- Explicit department-level data read scope (strictly tenant/campus/department grants,
        -- NEVER ancestor departments inferred from single-ward grants).
        SELECT coalesce(pg_catalog.array_agg(DISTINCT d.id), '{}')
          INTO v_dept_data_read
          FROM public.user_org_scope s
          JOIN public.department d ON d.tenant_id = v_tenant_id
         WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
           AND s.revoked_at IS NULL
           AND (
               (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
               OR (s.scope_level = 'campus' AND d.campus_id = s.scope_id)
               OR (s.scope_level = 'department' AND d.id = s.scope_id)
           );

        -- Org-tree navigation departments (explicit grants UNION ancestor depts of readable wards).
        SELECT coalesce(pg_catalog.array_agg(DISTINCT did), '{}')
          INTO v_read_depts
          FROM (
              SELECT pg_catalog.unnest(v_dept_data_read) AS did
              UNION
              SELECT w.department_id AS did
                FROM public.ward w
               WHERE w.tenant_id = v_tenant_id AND w.id = ANY(v_read_wards)
                 AND w.department_id IS NOT NULL
          ) rd;

        -- Explicit campus-level data read scope (strictly tenant/campus grants, never ancestors).
        SELECT coalesce(pg_catalog.array_agg(DISTINCT st.id), '{}')
          INTO v_campus_data_read
          FROM public.user_org_scope s
          JOIN public.site st ON st.tenant_id = v_tenant_id
         WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
           AND s.revoked_at IS NULL
           AND (
               (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
               OR (s.scope_level = 'campus' AND st.id = s.scope_id)
           );

        -- Org-tree navigation campuses (explicit grants UNION ancestor campuses of readable wards).
        SELECT coalesce(pg_catalog.array_agg(DISTINCT cid), '{}')
          INTO v_read_campuses
          FROM (
              SELECT pg_catalog.unnest(v_campus_data_read) AS cid
              UNION
              SELECT ws.site_id AS cid
                FROM public.ward_site ws
               WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = ANY(v_read_wards)
              UNION
              SELECT d.campus_id AS cid
                FROM public.department d
               WHERE d.tenant_id = v_tenant_id AND d.id = ANY(v_read_depts)
                 AND d.campus_id IS NOT NULL
          ) rc;
    END IF;

    v_campus_data_write := v_write_campuses;
    v_dept_data_write := v_write_depts;

    IF v_role = 'head_nurse' THEN
        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
          INTO v_preg_read_wards
          FROM public.user_ward uw
          JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
         WHERE uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id;
        v_preg_write_wards := v_preg_read_wards;
    ELSIF v_role = 'dept_head_nurse' THEN
        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
          INTO v_preg_read_wards
          FROM public.user_org_scope s
          JOIN public.ward w ON w.tenant_id = v_tenant_id
         WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
           AND s.revoked_at IS NULL
           AND s.grant_kind = 'org_assignment'
           AND (
               (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
               OR (s.scope_level = 'ward' AND w.id = s.scope_id)
               OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
               OR (s.scope_level = 'campus' AND (
                   EXISTS (
                       SELECT 1 FROM public.ward_site ws
                        WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                          AND ws.site_id = s.scope_id
                   )
                   OR EXISTS (
                       SELECT 1 FROM public.department d
                        WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                          AND d.campus_id = s.scope_id
                   )
               ))
           );
        v_preg_write_wards := '{}'::uuid[];
    ELSIF v_role = 'nursing_dept' THEN
        IF v_has_tenant_read IS TRUE THEN
            v_preg_read_wards := v_read_wards;
        ELSE
            SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
              INTO v_preg_read_wards
              FROM public.user_org_scope s
              JOIN public.ward w ON w.tenant_id = v_tenant_id
             WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
               AND s.revoked_at IS NULL
               AND s.grant_kind = 'org_assignment'
               AND (
                   (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                   OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                   OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                   OR (s.scope_level = 'campus' AND (
                       EXISTS (
                           SELECT 1 FROM public.ward_site ws
                            WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                              AND ws.site_id = s.scope_id
                       )
                       OR EXISTS (
                           SELECT 1 FROM public.department d
                            WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                              AND d.campus_id = s.scope_id
                       )
                   ))
               );
        END IF;
        v_preg_write_wards := '{}'::uuid[];
    END IF;

    RETURN QUERY SELECT
        v_read_wards,
        v_write_wards,
        v_read_depts,
        v_write_depts,
        v_read_campuses,
        v_write_campuses,
        v_copy_wards,
        v_preg_read_wards,
        v_preg_write_wards,
        v_has_tenant_read,
        v_has_tenant_write,
        v_campus_data_read,
        v_campus_data_write,
        v_dept_data_read,
        v_dept_data_write;
END;
$$;
REVOKE ALL ON FUNCTION public.resolve_user_org_scopes(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.resolve_user_org_scopes(uuid) TO nsched_app;

-- 4. External support freeze lock: lock & check BOTH host ward_id AND home staff_ward_id
--    in deterministic ascending order so an open host ward B can NEVER mutate settled home ward A.
CREATE OR REPLACE FUNCTION public.guard_settled_work_hour_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_keys text[] := '{}'::text[];
    v_lock_key text;
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        v_keys := v_keys || (
            OLD.tenant_id::text || ':' || OLD.ward_id::text || ':'
            || pg_catalog.btrim(OLD.settlement_month)
        );
        IF OLD.staff_ward_id IS DISTINCT FROM OLD.ward_id THEN
            v_keys := v_keys || (
                OLD.tenant_id::text || ':' || OLD.staff_ward_id::text || ':'
                || pg_catalog.btrim(OLD.settlement_month)
            );
        END IF;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        v_keys := v_keys || (
            NEW.tenant_id::text || ':' || NEW.ward_id::text || ':'
            || pg_catalog.btrim(NEW.settlement_month)
        );
        IF NEW.staff_ward_id IS DISTINCT FROM NEW.ward_id THEN
            v_keys := v_keys || (
                NEW.tenant_id::text || ':' || NEW.staff_ward_id::text || ':'
                || pg_catalog.btrim(NEW.settlement_month)
            );
        END IF;
    END IF;

    FOR v_lock_key IN
        SELECT DISTINCT k
          FROM pg_catalog.unnest(v_keys) AS k
         ORDER BY k ASC
    LOOP
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_lock_key, 0));
    END LOOP;

    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        IF EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = OLD.tenant_id
               AND c.ward_id IN (OLD.ward_id, OLD.staff_ward_id)
               AND c.settlement_month = OLD.settlement_month
               AND c.status = 'settled'
        ) THEN
            RAISE EXCEPTION 'Cannot mutate work_hour_entry in a settled month'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        IF EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = NEW.tenant_id
               AND c.ward_id IN (NEW.ward_id, NEW.staff_ward_id)
               AND c.settlement_month = NEW.settlement_month
               AND c.status = 'settled'
        ) THEN
            RAISE EXCEPTION 'Cannot mutate work_hour_entry in a settled month'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_settled_work_hour_immutability() FROM PUBLIC;

-- 5. Narrow SECURITY DEFINER helper to sync external-support published plan work hours:
--    locks host ward B + every home ward A in deterministic ascending order; inserts into
--    work_hour_entry when both B and A are open; protects A's settled source and routes exact
--    net billing deltas into A's next unsettled month via settlement_delta_record when settled.
CREATE FUNCTION public.sync_external_support_published_hours(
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

    -- Pre-validate every incoming entry against schedule_period bounds, active support grant,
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

    -- Uniqueness & exact multiplicity check: reject duplicate idempotency_keys AND enforce exact
    -- 1-to-1 per-(staff_id, home_ward_id, work_date, shift_code) cardinality against the published
    -- roster_version so a caller can neither amplify deltas via duplicate entries nor omit entries
    -- to forge spurious reversals. Includes historical revoked grants for resync parity.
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

    -- Acquire advisory locks across host ward + all involved home wards & months in strict
    -- ascending order (deadlock-free with guard_settled_work_hour_immutability & settlement).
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

    -- Step 1: Open-month path — supersede prior published_plan external entries and insert new
    -- work_hour_entry rows ONLY when both host ward and home ward are unsettled for that month.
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

    -- Step 2: Settled-home-ward multi-republish delta accounting.
    -- Union ALL (staff_id, home_ward_id, work_date, s_month) keys across:
    --   (a) active non-superseded work_hour_entry rows for this host ward + period,
    --   (b) prior ext_plan settlement_delta_record rows for this host ward + period,
    --   (c) incoming desired entries for p_pub_ver.
    -- Emit ONE exact delta = desired - (booked_work_hour_entry + booked_prior_deltas) ONLY
    -- when delta is non-zero.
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

DOWN_SQL = """
-- 1. Drop new 0027 external-support sync helper & work_date_attributed marker column
DROP FUNCTION IF EXISTS public.sync_external_support_published_hours(uuid, uuid, integer, jsonb);
ALTER TABLE public.work_hour_entry
    DROP COLUMN IF EXISTS work_date_attributed;

-- 2. Restore 0025 guard_settled_work_hour_immutability
CREATE OR REPLACE FUNCTION public.guard_settled_work_hour_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_old_key text;
    v_new_key text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_old_key := OLD.tenant_id::text || ':' || OLD.ward_id::text || ':'
            || pg_catalog.btrim(OLD.settlement_month);
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_old_key, 0));
    ELSIF TG_OP = 'INSERT' THEN
        v_new_key := NEW.tenant_id::text || ':' || NEW.ward_id::text || ':'
            || pg_catalog.btrim(NEW.settlement_month);
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_new_key, 0));
    ELSIF TG_OP = 'UPDATE' THEN
        v_old_key := OLD.tenant_id::text || ':' || OLD.ward_id::text || ':'
            || pg_catalog.btrim(OLD.settlement_month);
        v_new_key := NEW.tenant_id::text || ':' || NEW.ward_id::text || ':'
            || pg_catalog.btrim(NEW.settlement_month);
        IF v_old_key = v_new_key THEN
            PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_old_key, 0));
        ELSIF v_old_key < v_new_key THEN
            PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_old_key, 0));
            PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_new_key, 0));
        ELSE
            PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_new_key, 0));
            PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_old_key, 0));
        END IF;
    END IF;

    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        IF EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = OLD.tenant_id
               AND c.ward_id = OLD.ward_id
               AND c.settlement_month = OLD.settlement_month
               AND c.status = 'settled'
        ) THEN
            RAISE EXCEPTION 'Cannot mutate work_hour_entry in a settled month'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        IF EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = NEW.tenant_id
               AND c.ward_id = NEW.ward_id
               AND c.settlement_month = NEW.settlement_month
               AND c.status = 'settled'
        ) THEN
            RAISE EXCEPTION 'Cannot mutate work_hour_entry in a settled month'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_settled_work_hour_immutability() FROM PUBLIC;

-- 3. Restore 0023 published_external_night_assignments & external_support_staff_profiles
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

DROP FUNCTION IF EXISTS public.external_support_staff_profiles(uuid);
CREATE FUNCTION public.external_support_staff_profiles(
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

-- 4. Restore 0024 RLS policies (removing app_department_data_*_ids references before dropping them)
DROP POLICY IF EXISTS org_user_scope_insert ON public.user_org_scope;
DROP POLICY IF EXISTS org_user_scope_update ON public.user_org_scope;

CREATE POLICY org_user_scope_insert ON public.user_org_scope FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() = 'nursing_dept'
                AND (
                    (scope_level = 'tenant'
                     AND scope_id = public.app_current_tenant()
                     AND public.app_has_tenant_write_scope())
                    OR (scope_level = 'campus'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_campus_data_write_ids())))
                    OR (scope_level = 'department'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_write_department_ids())))
                    OR (scope_level = 'ward'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_write_ward_ids())))
                )
            )
            OR (
                public.app_actor_role() = 'dept_head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(public.app_write_ward_ids())
                AND EXISTS (
                    SELECT 1
                      FROM public.ward w
                     WHERE w.tenant_id = public.app_current_tenant()
                       AND w.id = user_org_scope.scope_id
                       AND w.department_id = ANY(public.app_write_department_ids())
                )
            )
        )
    );

CREATE POLICY org_user_scope_update ON public.user_org_scope FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() = 'nursing_dept'
                AND (
                    (scope_level = 'tenant'
                     AND scope_id = public.app_current_tenant()
                     AND public.app_has_tenant_write_scope())
                    OR (scope_level = 'campus'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_campus_data_write_ids())))
                    OR (scope_level = 'department'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_write_department_ids())))
                    OR (scope_level = 'ward'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_write_ward_ids())))
                )
            )
            OR (
                public.app_actor_role() = 'dept_head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(public.app_write_ward_ids())
                AND EXISTS (
                    SELECT 1
                      FROM public.ward w
                     WHERE w.tenant_id = public.app_current_tenant()
                       AND w.id = user_org_scope.scope_id
                       AND w.department_id = ANY(public.app_write_department_ids())
                )
            )
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() = 'nursing_dept'
                AND (
                    (scope_level = 'tenant'
                     AND scope_id = public.app_current_tenant()
                     AND public.app_has_tenant_write_scope())
                    OR (scope_level = 'campus'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_campus_data_write_ids())))
                    OR (scope_level = 'department'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_write_department_ids())))
                    OR (scope_level = 'ward'
                        AND (public.app_has_tenant_write_scope()
                             OR scope_id = ANY(public.app_write_ward_ids())))
                )
            )
            OR (
                public.app_actor_role() = 'dept_head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(public.app_write_ward_ids())
                AND EXISTS (
                    SELECT 1
                      FROM public.ward w
                     WHERE w.tenant_id = public.app_current_tenant()
                       AND w.id = user_org_scope.scope_id
                       AND w.department_id = ANY(public.app_write_department_ids())
                )
            )
        )
    );

DROP POLICY IF EXISTS org_integration_batch_select ON public.integration_delivery_batch;
DROP POLICY IF EXISTS org_integration_batch_insert ON public.integration_delivery_batch;
DROP POLICY IF EXISTS org_integration_batch_update ON public.integration_delivery_batch;

CREATE POLICY org_integration_batch_select ON public.integration_delivery_batch FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (scope_level = 'tenant'
             AND public.app_actor_role() = 'nursing_dept'
             AND public.app_has_tenant_read_scope())
            OR (scope_level = 'campus'
                AND public.app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(public.app_campus_data_read_ids()))
            OR (scope_level = 'department'
                AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                AND department_id = ANY(public.app_read_department_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(public.app_read_ward_ids()))
        )
    );

CREATE POLICY org_integration_batch_insert ON public.integration_delivery_batch FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (public.app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
                 OR (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                 OR (scope_level = 'department'
                     AND department_id = ANY(public.app_write_department_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    );

CREATE POLICY org_integration_batch_update ON public.integration_delivery_batch FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (public.app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
                 OR (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                 OR (scope_level = 'department'
                     AND department_id = ANY(public.app_write_department_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (public.app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
                 OR (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                 OR (scope_level = 'department'
                     AND department_id = ANY(public.app_write_department_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    );

DROP POLICY IF EXISTS org_hr_sync_record_select ON public.hr_sync_record;
DROP POLICY IF EXISTS org_hr_sync_record_insert ON public.hr_sync_record;

CREATE POLICY org_hr_sync_record_select ON public.hr_sync_record FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (target_ward_id IS NOT NULL AND target_ward_id = ANY(public.app_read_ward_ids()))
            OR (
                target_ward_id IS NULL
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = hr_sync_record.tenant_id
                       AND b.id = hr_sync_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_read_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_read_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_read_department_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_read_ward_ids()))
                       )
                )
            )
        )
    );

CREATE POLICY org_hr_sync_record_insert ON public.hr_sync_record FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (target_ward_id IS NOT NULL AND target_ward_id = ANY(public.app_write_ward_ids()))
            OR (
                target_ward_id IS NULL
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = hr_sync_record.tenant_id
                       AND b.id = hr_sync_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_write_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_write_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_write_department_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_write_ward_ids()))
                       )
                )
            )
        )
    );

DROP POLICY IF EXISTS org_attendance_punch_select ON public.attendance_punch_record;
DROP POLICY IF EXISTS org_attendance_punch_insert ON public.attendance_punch_record;

CREATE POLICY org_attendance_punch_select ON public.attendance_punch_record FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN (
            'nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist'
        )
        AND (
            (ward_id IS NOT NULL AND ward_id = ANY(public.app_read_ward_ids()))
            OR (
                ward_id IS NULL
                AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = attendance_punch_record.tenant_id
                       AND b.id = attendance_punch_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_read_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_read_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_read_department_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_read_ward_ids()))
                       )
                )
            )
        )
    );

CREATE POLICY org_attendance_punch_insert ON public.attendance_punch_record FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (ward_id IS NOT NULL AND ward_id = ANY(public.app_write_ward_ids()))
            OR (
                ward_id IS NULL
                AND EXISTS (
                    SELECT 1
                      FROM public.integration_delivery_batch b
                     WHERE b.tenant_id = attendance_punch_record.tenant_id
                       AND b.id = attendance_punch_record.batch_id
                       AND (
                           (b.scope_level = 'tenant'
                            AND public.app_actor_role() = 'nursing_dept'
                            AND public.app_has_tenant_write_scope())
                           OR (b.scope_level = 'campus'
                               AND public.app_actor_role() = 'nursing_dept'
                               AND b.campus_id = ANY(public.app_campus_data_write_ids()))
                           OR (b.scope_level = 'department'
                               AND public.app_actor_role() IN ('nursing_dept', 'dept_head_nurse')
                               AND b.department_id = ANY(public.app_write_department_ids()))
                           OR (b.scope_level = 'ward'
                               AND b.ward_id = ANY(public.app_write_ward_ids()))
                       )
                )
            )
        )
    );

DROP POLICY IF EXISTS org_perf_push_batch_select ON public.performance_push_batch;
DROP POLICY IF EXISTS org_perf_push_batch_insert ON public.performance_push_batch;
DROP POLICY IF EXISTS org_perf_push_batch_update ON public.performance_push_batch;

CREATE POLICY org_perf_push_batch_select ON public.performance_push_batch FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_read_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_read_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_read_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_read_department_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_read_ward_ids()))
                )
            )
        )
    );

CREATE POLICY org_perf_push_batch_insert ON public.performance_push_batch FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_write_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_write_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_write_department_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
                )
            )
        )
    );

CREATE POLICY org_perf_push_batch_update ON public.performance_push_batch FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_write_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_write_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_write_department_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
                )
            )
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            public.app_has_tenant_write_scope()
            OR (
                pg_catalog.cardinality(covered_ward_ids) > 0
                AND covered_ward_ids <@ public.app_write_ward_ids()
                AND (
                    (scope_level = 'campus'
                     AND campus_id = ANY(public.app_campus_data_write_ids()))
                    OR (scope_level = 'department'
                        AND department_id = ANY(public.app_write_department_ids()))
                    OR (scope_level = 'ward' AND ward_id = ANY(public.app_write_ward_ids()))
                )
            )
        )
    );

-- 5. Restore 0024 resolve_user_org_scopes (13 columns) and drop department data GUC helpers
DROP FUNCTION IF EXISTS public.resolve_user_org_scopes(uuid);
CREATE FUNCTION public.resolve_user_org_scopes(p_user_id uuid)
RETURNS TABLE (
    read_ward_ids uuid[],
    write_ward_ids uuid[],
    read_department_ids uuid[],
    write_department_ids uuid[],
    read_campus_ids uuid[],
    write_campus_ids uuid[],
    cross_ward_copy_ward_ids uuid[],
    pregnancy_read_ward_ids uuid[],
    pregnancy_write_ward_ids uuid[],
    has_tenant_read_scope boolean,
    has_tenant_write_scope boolean,
    campus_data_read_ids uuid[],
    campus_data_write_ids uuid[]
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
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
    v_preg_read_wards uuid[] := '{}';
    v_preg_write_wards uuid[] := '{}';
    v_has_tenant_read boolean := false;
    v_has_tenant_write boolean := false;
    v_campus_data_read uuid[] := '{}';
    v_campus_data_write uuid[] := '{}';
BEGIN
    IF p_user_id IS NULL THEN
        RETURN;
    END IF;

    SELECT u.tenant_id, u.role, u.active
      INTO v_tenant_id, v_role, v_active
      FROM public.app_user u
     WHERE u.id = p_user_id;

    IF NOT FOUND OR (v_active IS NOT TRUE) THEN
        RETURN;
    END IF;

    IF v_role = 'nurse' THEN
        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
          INTO v_read_wards
          FROM public.user_ward uw
          JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
         WHERE uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.department_id), '{}')
          INTO v_read_depts
          FROM public.ward w
         WHERE w.tenant_id = v_tenant_id AND w.id = ANY(v_read_wards)
           AND w.department_id IS NOT NULL;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT cid), '{}')
          INTO v_read_campuses
          FROM (
              SELECT ws.site_id AS cid
                FROM public.ward_site ws
               WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = ANY(v_read_wards)
              UNION
              SELECT d.campus_id AS cid
                FROM public.department d
               WHERE d.tenant_id = v_tenant_id AND d.id = ANY(v_read_depts)
                 AND d.campus_id IS NOT NULL
          ) c;

        RETURN QUERY SELECT
            v_read_wards, '{}'::uuid[], v_read_depts, '{}'::uuid[],
            v_read_campuses, '{}'::uuid[], '{}'::uuid[],
            '{}'::uuid[], '{}'::uuid[], false, false,
            '{}'::uuid[], '{}'::uuid[];
        RETURN;
    END IF;

    SELECT coalesce(pg_catalog.array_agg(DISTINCT cid), '{}')
      INTO v_write_campuses
      FROM (
          SELECT st.id AS cid
            FROM public.user_org_scope s
            JOIN public.site st ON st.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'campus' AND s.scope_id = st.id)
             )
      ) wc;

    SELECT coalesce(pg_catalog.array_agg(DISTINCT did), '{}')
      INTO v_write_depts
      FROM (
          SELECT d.id AS did
            FROM public.user_org_scope s
            JOIN public.department d ON d.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'campus' AND d.campus_id = s.scope_id)
                 OR (s.scope_level = 'department' AND d.id = s.scope_id)
             )
      ) wd;

    SELECT coalesce(pg_catalog.array_agg(DISTINCT wid), '{}')
      INTO v_write_wards
      FROM (
          SELECT w.id AS wid
            FROM public.user_org_scope s
            JOIN public.ward w ON w.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                 OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                 OR (s.scope_level = 'campus' AND (
                     EXISTS (
                         SELECT 1 FROM public.ward_site ws
                          WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                            AND ws.site_id = s.scope_id
                     )
                     OR EXISTS (
                         SELECT 1 FROM public.department d
                          WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                            AND d.campus_id = s.scope_id
                     )
                 ))
             )
          UNION
          SELECT w.id AS wid
            FROM public.user_ward uw
            JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
           WHERE v_role = 'head_nurse'
             AND uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id
      ) ww;

    SELECT coalesce(pg_catalog.array_agg(DISTINCT wid), '{}')
      INTO v_copy_wards
      FROM (
          SELECT w.id AS wid
            FROM public.user_org_scope s
            JOIN public.ward w ON w.tenant_id = v_tenant_id
           WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
             AND s.revoked_at IS NULL AND s.access_mode = 'write'
             AND s.allow_cross_ward_copy
             AND (
                 (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                 OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                 OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                 OR (s.scope_level = 'campus' AND (
                     EXISTS (
                         SELECT 1 FROM public.ward_site ws
                          WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                            AND ws.site_id = s.scope_id
                     )
                     OR EXISTS (
                         SELECT 1 FROM public.department d
                          WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                            AND d.campus_id = s.scope_id
                     )
                 ))
             )
      ) cw;

    IF v_role = 'nursing_dept' THEN
        SELECT EXISTS (
            SELECT 1 FROM public.user_org_scope s
             WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
               AND s.revoked_at IS NULL
               AND s.scope_level = 'tenant' AND s.scope_id = v_tenant_id
               AND s.access_mode = 'write'
        ) INTO v_has_tenant_write;

        SELECT EXISTS (
            SELECT 1 FROM public.user_org_scope s
             WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
               AND s.revoked_at IS NULL
               AND s.scope_level = 'tenant' AND s.scope_id = v_tenant_id
        ) INTO v_has_tenant_read;

        IF (v_has_tenant_read IS NOT TRUE)
           AND NOT EXISTS (
               SELECT 1 FROM public.user_org_scope s
                WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
           )
        THEN
            v_has_tenant_read := true;
        END IF;
    END IF;

    IF v_role = 'nursing_dept' AND v_has_tenant_read IS TRUE THEN
        SELECT coalesce(pg_catalog.array_agg(st.id), '{}') INTO v_read_campuses
          FROM public.site st WHERE st.tenant_id = v_tenant_id;
        SELECT coalesce(pg_catalog.array_agg(d.id), '{}') INTO v_read_depts
          FROM public.department d WHERE d.tenant_id = v_tenant_id;
        SELECT coalesce(pg_catalog.array_agg(w.id), '{}') INTO v_read_wards
          FROM public.ward w WHERE w.tenant_id = v_tenant_id;
        v_campus_data_read := v_read_campuses;
    ELSE
        SELECT coalesce(pg_catalog.array_agg(DISTINCT wid), '{}')
          INTO v_read_wards
          FROM (
              SELECT w.id AS wid
                FROM public.user_org_scope s
                JOIN public.ward w ON w.tenant_id = v_tenant_id
               WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
                 AND s.revoked_at IS NULL
                 AND (
                     (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                     OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                     OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                     OR (s.scope_level = 'campus' AND (
                         EXISTS (
                             SELECT 1 FROM public.ward_site ws
                              WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                                AND ws.site_id = s.scope_id
                         )
                         OR EXISTS (
                             SELECT 1 FROM public.department d
                              WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                                AND d.campus_id = s.scope_id
                         )
                     ))
                 )
              UNION
              SELECT w.id AS wid
                FROM public.user_ward uw
                JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
               WHERE v_role = 'head_nurse'
                 AND uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id
          ) rw;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT did), '{}')
          INTO v_read_depts
          FROM (
              SELECT d.id AS did
                FROM public.user_org_scope s
                JOIN public.department d ON d.tenant_id = v_tenant_id
               WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
                 AND s.revoked_at IS NULL
                 AND (
                     (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                     OR (s.scope_level = 'campus' AND d.campus_id = s.scope_id)
                     OR (s.scope_level = 'department' AND d.id = s.scope_id)
                 )
              UNION
              SELECT w.department_id AS did
                FROM public.ward w
               WHERE w.tenant_id = v_tenant_id AND w.id = ANY(v_read_wards)
                 AND w.department_id IS NOT NULL
          ) rd;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT st.id), '{}')
          INTO v_campus_data_read
          FROM public.user_org_scope s
          JOIN public.site st ON st.tenant_id = v_tenant_id
         WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
           AND s.revoked_at IS NULL
           AND (
               (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
               OR (s.scope_level = 'campus' AND st.id = s.scope_id)
           );

        SELECT coalesce(pg_catalog.array_agg(DISTINCT cid), '{}')
          INTO v_read_campuses
          FROM (
              SELECT pg_catalog.unnest(v_campus_data_read) AS cid
              UNION
              SELECT ws.site_id AS cid
                FROM public.ward_site ws
               WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = ANY(v_read_wards)
              UNION
              SELECT d.campus_id AS cid
                FROM public.department d
               WHERE d.tenant_id = v_tenant_id AND d.id = ANY(v_read_depts)
                 AND d.campus_id IS NOT NULL
          ) rc;
    END IF;

    v_campus_data_write := v_write_campuses;

    IF v_role = 'head_nurse' THEN
        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
          INTO v_preg_read_wards
          FROM public.user_ward uw
          JOIN public.ward w ON w.id = uw.ward_id AND w.tenant_id = v_tenant_id
         WHERE uw.user_id = p_user_id AND uw.tenant_id = v_tenant_id;
        v_preg_write_wards := v_preg_read_wards;
    ELSIF v_role = 'dept_head_nurse' THEN
        SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
          INTO v_preg_read_wards
          FROM public.user_org_scope s
          JOIN public.ward w ON w.tenant_id = v_tenant_id
         WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
           AND s.revoked_at IS NULL
           AND s.grant_kind = 'org_assignment'
           AND (
               (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
               OR (s.scope_level = 'ward' AND w.id = s.scope_id)
               OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
               OR (s.scope_level = 'campus' AND (
                   EXISTS (
                       SELECT 1 FROM public.ward_site ws
                        WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                          AND ws.site_id = s.scope_id
                   )
                   OR EXISTS (
                       SELECT 1 FROM public.department d
                        WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                          AND d.campus_id = s.scope_id
                   )
               ))
           );
        v_preg_write_wards := '{}'::uuid[];
    ELSIF v_role = 'nursing_dept' THEN
        IF v_has_tenant_read IS TRUE THEN
            v_preg_read_wards := v_read_wards;
        ELSE
            SELECT coalesce(pg_catalog.array_agg(DISTINCT w.id), '{}')
              INTO v_preg_read_wards
              FROM public.user_org_scope s
              JOIN public.ward w ON w.tenant_id = v_tenant_id
             WHERE s.tenant_id = v_tenant_id AND s.user_id = p_user_id
               AND s.revoked_at IS NULL
               AND s.grant_kind = 'org_assignment'
               AND (
                   (s.scope_level = 'tenant' AND s.scope_id = v_tenant_id)
                   OR (s.scope_level = 'ward' AND w.id = s.scope_id)
                   OR (s.scope_level = 'department' AND w.department_id = s.scope_id)
                   OR (s.scope_level = 'campus' AND (
                       EXISTS (
                           SELECT 1 FROM public.ward_site ws
                            WHERE ws.tenant_id = v_tenant_id AND ws.ward_id = w.id
                              AND ws.site_id = s.scope_id
                       )
                       OR EXISTS (
                           SELECT 1 FROM public.department d
                            WHERE d.tenant_id = v_tenant_id AND d.id = w.department_id
                              AND d.campus_id = s.scope_id
                       )
                   ))
               );
        END IF;
        v_preg_write_wards := '{}'::uuid[];
    END IF;

    RETURN QUERY SELECT
        v_read_wards,
        v_write_wards,
        v_read_depts,
        v_write_depts,
        v_read_campuses,
        v_write_campuses,
        v_copy_wards,
        v_preg_read_wards,
        v_preg_write_wards,
        v_has_tenant_read,
        v_has_tenant_write,
        v_campus_data_read,
        v_campus_data_write;
END;
$$;
REVOKE ALL ON FUNCTION public.resolve_user_org_scopes(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.resolve_user_org_scopes(uuid) TO nsched_app;

DROP FUNCTION IF EXISTS public.app_department_data_write_ids();
DROP FUNCTION IF EXISTS public.app_department_data_read_ids();

-- 6. Guard and restore 3-column user_org_scope_active_uniq
LOCK TABLE public.user_org_scope IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1
          FROM public.user_org_scope
         WHERE revoked_at IS NULL
         GROUP BY user_id, scope_level, scope_id
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0027->0026: coexisting active org_assignment and '
            'specialist_delegation rows exist in user_org_scope';
    END IF;
END $$;

DROP INDEX IF EXISTS public.user_org_scope_active_uniq;
CREATE UNIQUE INDEX user_org_scope_active_uniq
    ON public.user_org_scope (user_id, scope_level, scope_id)
    WHERE revoked_at IS NULL;
"""


def upgrade() -> None:
    op.execute(SCHEMA_AND_HELPERS_UP)
    op.execute(RLS_POLICIES_UP)
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    op.execute(DOWN_SQL)
