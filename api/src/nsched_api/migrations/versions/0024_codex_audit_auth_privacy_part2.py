"""Codex independent audit Batch 1B: auth, privacy, RLS, and SECURITY DEFINER hardening.

Closes P1-01, P1-02, P1-04, P1-05, P1-06, and P2-06 at the PostgreSQL layer:
- Separates pregnancy read/write ward scopes from specialist delegation scopes
  (user_org_scope.grant_kind + app_pregnancy_read_ward_ids / app_pregnancy_write_ward_ids).
- Strictly distinguishes tenant-level nursing_dept authority from localized campus/dept/ward
  grants (app_has_tenant_read_scope / app_has_tenant_write_scope) across finance configs,
  delivery batches, and performance_push_batch.covered_ward_ids.
- Tightens hr_sync_record and attendance_punch_record RLS so rejected rows (ward_id IS NULL)
  inherit parent integration_delivery_batch scope and never leak across campuses.
- Hardens nurse self-binding (app_user.trusted_employee_no / one-time binding_code_hash)
  inside bind_self_staff.
- Hardens ALL pre-0023 SECURITY DEFINER functions with SET search_path = pg_catalog, public,
  explicit schema qualification, and whitelist + IS NOT TRUE authorization guards.
- Adds BEFORE UPDATE column-immutability trigger on bcc_notification (read_at only for recipients).

Revision ID: 0024
Revises: 0023
"""

from __future__ import annotations

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

SCHEMA_AND_HELPERS_UP = """
-- 1. Distinguish org assignments from specialist scheduling delegations (P1-01)
ALTER TABLE public.user_org_scope
    ADD COLUMN grant_kind text NOT NULL DEFAULT 'org_assignment'
        CHECK (grant_kind IN ('org_assignment', 'specialist_delegation'));

-- Backfill legacy scheduling delegations so upgrading from <=0022 never grants
-- pregnancy read access to managers who only held delegated ward scheduling scopes.
UPDATE public.user_org_scope s
   SET grant_kind = 'specialist_delegation'
  FROM public.app_user u
 WHERE u.id = s.user_id
   AND u.tenant_id = s.tenant_id
   AND (
       u.role = 'scheduler_specialist'
       OR (
           s.scope_level = 'ward'
           AND s.granted_by IS NOT NULL
           AND NOT EXISTS (
               SELECT 1
                 FROM public.user_ward uw
                WHERE uw.tenant_id = s.tenant_id
                  AND uw.user_id = s.user_id
                  AND uw.ward_id = s.scope_id
           )
       )
       OR (
           u.role = 'head_nurse'
           AND s.granted_by IS NOT NULL
           AND NOT (
               s.scope_level = 'ward'
               AND EXISTS (
                   SELECT 1
                     FROM public.user_ward uw
                    WHERE uw.tenant_id = s.tenant_id
                      AND uw.user_id = s.user_id
                      AND uw.ward_id = s.scope_id
               )
           )
       )
   );

-- 2. Solidify covered ward set on performance_push_batch (P1-02)
ALTER TABLE public.performance_push_batch
    ADD COLUMN covered_ward_ids uuid[] NOT NULL DEFAULT '{}'::uuid[];

UPDATE public.performance_push_batch b
   SET covered_ward_ids = coalesce(
       (
           SELECT pg_catalog.array_agg(DISTINCT wid ORDER BY wid)
             FROM (
                 SELECT i.ward_id AS wid
                   FROM public.performance_push_item i
                  WHERE i.tenant_id = b.tenant_id
                    AND i.push_batch_id = b.id
                 UNION
                 SELECT b.ward_id AS wid
                  WHERE b.scope_level = 'ward' AND b.ward_id IS NOT NULL
                 UNION
                 SELECT w.id AS wid
                   FROM public.ward w
                  WHERE b.scope_level = 'department'
                    AND w.tenant_id = b.tenant_id
                    AND w.department_id = b.department_id
                 UNION
                 SELECT w.id AS wid
                   FROM public.ward w
                  WHERE b.scope_level = 'campus'
                    AND w.tenant_id = b.tenant_id
                    AND (
                        EXISTS (
                            SELECT 1 FROM public.ward_site ws
                             WHERE ws.tenant_id = b.tenant_id
                               AND ws.ward_id = w.id
                               AND ws.site_id = b.campus_id
                        )
                        OR EXISTS (
                            SELECT 1 FROM public.department d
                             WHERE d.tenant_id = b.tenant_id
                               AND d.id = w.department_id
                               AND d.campus_id = b.campus_id
                        )
                    )
                 UNION
                 SELECT w.id AS wid
                   FROM public.ward w
                  WHERE b.scope_level = 'tenant'
                    AND w.tenant_id = b.tenant_id
             ) s
            WHERE wid IS NOT NULL
       ),
       '{}'::uuid[]
   );

-- 3. Trusted nurse identity binding credentials on app_user (P1-04)
ALTER TABLE public.app_user
    ADD COLUMN trusted_employee_no text,
    ADD COLUMN binding_code_hash text,
    ADD COLUMN binding_code_staff_id uuid,
    ADD COLUMN binding_code_expires_at timestamptz,
    ADD COLUMN binding_code_used_at timestamptz,
    ADD CONSTRAINT app_user_tenant_binding_code_staff_fkey
        FOREIGN KEY (tenant_id, binding_code_staff_id)
        REFERENCES public.staff (tenant_id, id);

-- 4. Dedicated GUC helper functions for pregnancy privacy, tenant & campus data scopes
CREATE FUNCTION public.app_pregnancy_read_ward_ids() RETURNS uuid[]
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.app_uuid_list('app.pregnancy_read_ward_ids');
$$;
REVOKE ALL ON FUNCTION public.app_pregnancy_read_ward_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_pregnancy_read_ward_ids() TO nsched_app;

CREATE FUNCTION public.app_pregnancy_write_ward_ids() RETURNS uuid[]
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.app_uuid_list('app.pregnancy_write_ward_ids');
$$;
REVOKE ALL ON FUNCTION public.app_pregnancy_write_ward_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_pregnancy_write_ward_ids() TO nsched_app;

CREATE FUNCTION public.app_has_tenant_read_scope() RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT coalesce(
        nullif(pg_catalog.current_setting('app.has_tenant_read_scope', true), ''),
        'false'
    ) = 'true';
$$;
REVOKE ALL ON FUNCTION public.app_has_tenant_read_scope() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_has_tenant_read_scope() TO nsched_app;

CREATE FUNCTION public.app_has_tenant_write_scope() RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT coalesce(
        nullif(pg_catalog.current_setting('app.has_tenant_write_scope', true), ''),
        'false'
    ) = 'true';
$$;
REVOKE ALL ON FUNCTION public.app_has_tenant_write_scope() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_has_tenant_write_scope() TO nsched_app;

-- Explicit campus-level data scopes (strictly scope_level IN ('tenant', 'campus'),
-- never ancestor campuses inferred for org-tree navigation from ward/dept grants) (P1-06).
CREATE FUNCTION public.app_campus_data_read_ids() RETURNS uuid[]
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.app_uuid_list('app.campus_data_read_ids');
$$;
REVOKE ALL ON FUNCTION public.app_campus_data_read_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_campus_data_read_ids() TO nsched_app;

CREATE FUNCTION public.app_campus_data_write_ids() RETURNS uuid[]
LANGUAGE sql STABLE SET search_path = pg_catalog, public AS $$
    SELECT public.app_uuid_list('app.campus_data_write_ids');
$$;
REVOKE ALL ON FUNCTION public.app_campus_data_write_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.app_campus_data_write_ids() TO nsched_app;
"""

RLS_POLICIES_UP = """
-- P1-01: staff_pregnancy_lactation strictly uses pregnancy-specific ward scopes
DROP POLICY IF EXISTS org_pregnancy_select ON public.staff_pregnancy_lactation;
DROP POLICY IF EXISTS org_pregnancy_insert ON public.staff_pregnancy_lactation;
DROP POLICY IF EXISTS org_pregnancy_update ON public.staff_pregnancy_lactation;

CREATE POLICY org_pregnancy_select ON public.staff_pregnancy_lactation FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (public.app_actor_staff_id() IS NOT NULL AND staff_id = public.app_actor_staff_id())
            OR (
                public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(public.app_pregnancy_read_ward_ids())
            )
        )
    );

CREATE POLICY org_pregnancy_insert ON public.staff_pregnancy_lactation FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'head_nurse'
        AND ward_id = ANY(public.app_pregnancy_write_ward_ids())
    );

CREATE POLICY org_pregnancy_update ON public.staff_pregnancy_lactation FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'head_nurse'
        AND ward_id = ANY(public.app_pregnancy_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'head_nurse'
        AND ward_id = ANY(public.app_pregnancy_write_ward_ids())
    );

-- P1-02(a): hours_comp_rule_config tenant write requires app_has_tenant_write_scope()
DROP POLICY IF EXISTS org_hours_comp_rule_insert ON public.hours_comp_rule_config;
DROP POLICY IF EXISTS org_hours_comp_rule_update ON public.hours_comp_rule_config;

CREATE POLICY org_hours_comp_rule_insert ON public.hours_comp_rule_config FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (scope_level = 'tenant'
             AND public.app_actor_role() = 'nursing_dept'
             AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus'
                AND public.app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(public.app_write_campus_ids()))
            OR (scope_level = 'department'
                AND public.app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(public.app_write_department_ids()))
            OR (scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    );

CREATE POLICY org_hours_comp_rule_update ON public.hours_comp_rule_config FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (scope_level = 'tenant'
             AND public.app_actor_role() = 'nursing_dept'
             AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus'
                AND public.app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(public.app_write_campus_ids()))
            OR (scope_level = 'department'
                AND public.app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(public.app_write_department_ids()))
            OR (scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (scope_level = 'tenant'
             AND public.app_actor_role() = 'nursing_dept'
             AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus'
                AND public.app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(public.app_write_campus_ids()))
            OR (scope_level = 'department'
                AND public.app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(public.app_write_department_ids()))
            OR (scope_level = 'ward'
                AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(public.app_write_ward_ids()))
        )
    );

-- P1-02(a): night_allowance_standard tenant write requires app_has_tenant_write_scope()
DROP POLICY IF EXISTS org_night_std_insert ON public.night_allowance_standard;
DROP POLICY IF EXISTS org_night_std_update ON public.night_allowance_standard;

CREATE POLICY org_night_std_insert ON public.night_allowance_standard FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus' AND campus_id = ANY(public.app_write_campus_ids()))
            OR (scope_level = 'department'
                AND department_id = ANY(public.app_write_department_ids()))
        )
    );

CREATE POLICY org_night_std_update ON public.night_allowance_standard FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus' AND campus_id = ANY(public.app_write_campus_ids()))
            OR (scope_level = 'department'
                AND department_id = ANY(public.app_write_department_ids()))
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant' AND public.app_has_tenant_write_scope())
            OR (scope_level = 'campus' AND campus_id = ANY(public.app_write_campus_ids()))
            OR (scope_level = 'department'
                AND department_id = ANY(public.app_write_department_ids()))
        )
    );

-- P1-02 & P1-06: integration_delivery_batch tenant rows require tenant scope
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

-- P1-06: hr_sync_record rejected rows (target_ward_id IS NULL) inherit parent batch scope
-- using explicit campus data scopes (never org-tree ancestor campuses).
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

-- P1-06: attendance_punch_record rejected rows (ward_id IS NULL) inherit parent batch scope
-- using explicit campus data scopes (never org-tree ancestor campuses).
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

-- P1-02(b): performance_push_batch strictly gated by tenant scope OR covered_ward_ids subset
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

-- P1-02: rule_governance_switch (localized nursing_dept restricted to own write scopes)
DROP POLICY IF EXISTS org_rule_governance_select ON public.rule_governance_switch;
DROP POLICY IF EXISTS org_rule_governance_insert ON public.rule_governance_switch;
DROP POLICY IF EXISTS org_rule_governance_update ON public.rule_governance_switch;

CREATE POLICY org_rule_governance_select ON public.rule_governance_switch FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() = 'nursing_dept'
                AND public.app_has_tenant_read_scope() IS TRUE
            )
            OR scope_level = 'tenant'
            OR (scope_level = 'campus' AND scope_id = ANY(public.app_read_campus_ids()))
            OR (scope_level = 'department' AND scope_id = ANY(public.app_read_department_ids()))
            OR (scope_level = 'ward' AND scope_id = ANY(public.app_read_ward_ids()))
        )
    );

CREATE POLICY org_rule_governance_insert ON public.rule_governance_switch FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() = 'nursing_dept'
                AND (
                    public.app_has_tenant_read_scope() IS TRUE
                    OR (scope_level = 'campus' AND scope_id = ANY(public.app_write_campus_ids()))
                    OR (scope_level = 'department'
                        AND scope_id = ANY(public.app_write_department_ids()))
                    OR (scope_level = 'ward' AND scope_id = ANY(public.app_write_ward_ids()))
                )
            )
            OR (
                public.app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(public.app_write_ward_ids())
            )
        )
    );

CREATE POLICY org_rule_governance_update ON public.rule_governance_switch FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() = 'nursing_dept'
                AND (
                    public.app_has_tenant_read_scope() IS TRUE
                    OR (scope_level = 'campus' AND scope_id = ANY(public.app_write_campus_ids()))
                    OR (scope_level = 'department'
                        AND scope_id = ANY(public.app_write_department_ids()))
                    OR (scope_level = 'ward' AND scope_id = ANY(public.app_write_ward_ids()))
                )
            )
            OR (
                public.app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(public.app_write_ward_ids())
            )
        )
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() = 'nursing_dept'
                AND (
                    public.app_has_tenant_read_scope() IS TRUE
                    OR (scope_level = 'campus' AND scope_id = ANY(public.app_write_campus_ids()))
                    OR (scope_level = 'department'
                        AND scope_id = ANY(public.app_write_department_ids()))
                    OR (scope_level = 'ward' AND scope_id = ANY(public.app_write_ward_ids()))
                )
            )
            OR (
                public.app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(public.app_write_ward_ids())
            )
        )
    );

-- P1-02 (R2-B #3a): user_org_scope write policies strictly require caller's own active
-- write scope to cover the target (scope_level, scope_id); localized nursing_dept cannot
-- grant tenant or cross-campus scopes, and dept_head_nurse may only manage wards in own dept.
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

-- P1-02 (R2-B #3b): hospital_shift_template writes require tenant-level write scope
DROP POLICY IF EXISTS org_hospital_shift_template_insert ON public.hospital_shift_template;
DROP POLICY IF EXISTS org_hospital_shift_template_update ON public.hospital_shift_template;

CREATE POLICY org_hospital_shift_template_insert ON public.hospital_shift_template FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND public.app_has_tenant_write_scope()
    );

CREATE POLICY org_hospital_shift_template_update ON public.hospital_shift_template FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND public.app_has_tenant_write_scope()
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nursing_dept'
        AND public.app_has_tenant_write_scope()
    );
"""

FUNCTIONS_UP = """
-- 1. resolve_user_org_scopes (P1-01, P1-02, P1-05, P1-06)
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

    -- Tenant-level nursing_dept flags:
    -- 1. Active scope_level='tenant' grants full-tenant read (and write if 'write').
    -- 2. Legacy nursing_dept with zero user_org_scope rows ever gets read-only tenant scope.
    -- 3. Localized nursing_dept (campus/dept/ward only) NEVER gets tenant-wide read/write.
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
        -- Readable wards from explicit scopes (+ user_ward for head_nurse only).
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

    -- Explicit campus-level data write scope (already strictly tenant/campus write grants).
    v_campus_data_write := v_write_campuses;

    -- P1-01: Pregnancy privacy read/write ward scopes strictly exclude specialist delegations.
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

-- 2. resolve_ai_session (P1-05)
CREATE OR REPLACE FUNCTION public.resolve_ai_session(p_dsh_session_id text)
RETURNS TABLE (ai_session_id uuid, tenant_id uuid, ward_id uuid, user_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    SELECT s.id, s.tenant_id, s.ward_id, s.user_id
      FROM public.ai_session s
     WHERE s.dsh_session_id = p_dsh_session_id;
$$;
REVOKE ALL ON FUNCTION public.resolve_ai_session(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.resolve_ai_session(text) TO nsched_app;

-- 3. claim_ai_events (P1-05)
CREATE OR REPLACE FUNCTION public.claim_ai_events(p_limit integer, p_retry_seconds integer)
RETURNS TABLE (event_id uuid, tenant_id uuid, ward_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    RETURN QUERY
    UPDATE public.ai_event e
       SET attempts = e.attempts + 1,
           next_attempt_at = pg_catalog.now() + pg_catalog.make_interval(secs => p_retry_seconds)
      FROM public.ai_session s
     WHERE s.id = e.ai_session_id
       AND e.id IN (
           SELECT c.id FROM public.ai_event c
            WHERE c.delivered_at IS NULL AND c.next_attempt_at <= pg_catalog.now()
              AND c.attempts < 10 AND c.suppressed_at IS NULL
            ORDER BY c.next_attempt_at
            FOR UPDATE SKIP LOCKED
            LIMIT p_limit)
    RETURNING e.id, e.tenant_id, s.ward_id;
END;
$$;
REVOKE ALL ON FUNCTION public.claim_ai_events(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.claim_ai_events(integer, integer) TO nsched_app;

-- 4. claim_solve_job (P1-05)
CREATE OR REPLACE FUNCTION public.claim_solve_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid, ward_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_reaped uuid[];
BEGIN
    WITH cancelled AS (
        UPDATE public.solve_job j
           SET status = 'cancelled', finished_at = pg_catalog.now(), lease_until = NULL
         WHERE j.status = 'running' AND j.lease_until < pg_catalog.now() AND j.cancel_requested
        RETURNING j.id
    ),
    failed AS (
        UPDATE public.solve_job j
           SET status = 'failed', finished_at = pg_catalog.now(), lease_until = NULL,
               error = '求解进程多次中断，作业已停止，请重新生成'
         WHERE j.status = 'running' AND j.lease_until < pg_catalog.now()
           AND NOT j.cancel_requested AND j.attempts >= j.max_attempts
        RETURNING j.id
    )
    SELECT coalesce(pg_catalog.array_agg(id), '{}'::uuid[])
      INTO v_reaped
      FROM (SELECT id FROM cancelled UNION ALL SELECT id FROM failed) r;

    IF pg_catalog.array_length(v_reaped, 1) IS NOT NULL THEN
        DELETE FROM public.solve_period_lock
         WHERE owner_kind = 'single' AND owner_job_id = ANY(v_reaped);
    END IF;

    RETURN QUERY
    UPDATE public.solve_job j
       SET status = 'running', worker_id = p_worker, attempts = j.attempts + 1,
           lease_until = pg_catalog.now() + pg_catalog.make_interval(secs => p_lease_seconds),
           started_at = coalesce(j.started_at, pg_catalog.now())
     WHERE j.id = (
         SELECT c.id FROM public.solve_job c
          WHERE (c.status = 'queued' AND NOT c.cancel_requested)
             OR (
                 c.status = 'running'
                 AND c.lease_until < pg_catalog.now()
                 AND NOT c.cancel_requested
                 AND c.attempts < c.max_attempts
             )
          ORDER BY c.created_at
          FOR UPDATE SKIP LOCKED
          LIMIT 1)
    RETURNING j.id, j.tenant_id, j.ward_id;
END;
$$;
REVOKE ALL ON FUNCTION public.claim_solve_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.claim_solve_job(text, integer) TO nsched_app;

-- 5. claim_joint_solve_job (P1-05)
CREATE OR REPLACE FUNCTION public.claim_joint_solve_job(p_worker text, p_lease_seconds integer)
RETURNS TABLE (job_id uuid, tenant_id uuid, department_id uuid, ward_ids uuid[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_reaped uuid[];
BEGIN
    WITH cancelled AS (
        UPDATE public.joint_solve_job j
           SET status = 'cancelled', finished_at = pg_catalog.now(), lease_until = NULL
         WHERE j.status = 'running' AND j.lease_until < pg_catalog.now() AND j.cancel_requested
        RETURNING j.id
    ),
    failed AS (
        UPDATE public.joint_solve_job j
           SET status = 'failed', finished_at = pg_catalog.now(), lease_until = NULL,
               error = '联合求解进程多次中断，作业已停止，请重新生成'
         WHERE j.status = 'running' AND j.lease_until < pg_catalog.now()
           AND NOT j.cancel_requested AND j.attempts >= j.max_attempts
        RETURNING j.id
    )
    SELECT coalesce(pg_catalog.array_agg(id), '{}'::uuid[])
      INTO v_reaped
      FROM (SELECT id FROM cancelled UNION ALL SELECT id FROM failed) r;

    IF pg_catalog.array_length(v_reaped, 1) IS NOT NULL THEN
        DELETE FROM public.solve_period_lock
         WHERE owner_kind = 'joint' AND owner_job_id = ANY(v_reaped);
    END IF;

    RETURN QUERY
    UPDATE public.joint_solve_job j
       SET status = 'running', worker_id = p_worker, attempts = j.attempts + 1,
           lease_until = pg_catalog.now() + pg_catalog.make_interval(secs => p_lease_seconds),
           started_at = coalesce(j.started_at, pg_catalog.now())
     WHERE j.id = (
         SELECT c.id FROM public.joint_solve_job c
          WHERE (c.status = 'queued' AND NOT c.cancel_requested)
             OR (
                 c.status = 'running'
                 AND c.lease_until < pg_catalog.now()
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
            (SELECT pg_catalog.array_agg(DISTINCT w.ward_id ORDER BY w.ward_id)
               FROM public.joint_solve_job_ward w
              WHERE w.joint_job_id = j.id),
            '{}'::uuid[]
        );
END;
$$;
REVOKE ALL ON FUNCTION public.claim_joint_solve_job(text, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.claim_joint_solve_job(text, integer) TO nsched_app;

-- 6. promote_specialist_role (P1-05)
CREATE OR REPLACE FUNCTION public.promote_specialist_role(p_target_user_id uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_actor uuid := public.app_actor_user_id();
    v_target_role text;
BEGIN
    IF v_tenant IS NULL
       OR v_actor IS NULL
       OR p_target_user_id IS NULL
       OR (public.app_actor_role() = 'nursing_dept') IS NOT TRUE
       OR (
           public.app_has_tenant_write_scope()
           OR pg_catalog.cardinality(public.app_write_ward_ids()) > 0
           OR pg_catalog.cardinality(public.app_write_department_ids()) > 0
           OR pg_catalog.cardinality(public.app_campus_data_write_ids()) > 0
       ) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Missing actor context for specialist promotion'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.app_user
         WHERE id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'
    ) THEN
        RAISE EXCEPTION 'Only active nursing_dept may promote specialists'
            USING ERRCODE = '42501';
    END IF;
    SELECT role INTO v_target_role
      FROM public.app_user
     WHERE id = p_target_user_id AND tenant_id = v_tenant AND active
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Target user not found in current tenant'
            USING ERRCODE = '42501';
    END IF;
    IF v_target_role = 'nurse' THEN
        UPDATE public.app_user SET role = 'scheduler_specialist'
         WHERE id = p_target_user_id AND tenant_id = v_tenant;
        RETURN true;
    END IF;
    RETURN false;
END;
$$;
REVOKE ALL ON FUNCTION public.promote_specialist_role(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.promote_specialist_role(uuid) TO nsched_app;

-- 7. demote_specialist_if_no_grants (P1-05)
CREATE OR REPLACE FUNCTION public.demote_specialist_if_no_grants(p_target_user_id uuid)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_actor uuid := public.app_actor_user_id();
    v_target_role text;
BEGIN
    IF v_tenant IS NULL
       OR v_actor IS NULL
       OR p_target_user_id IS NULL
       OR (public.app_actor_role() = 'nursing_dept') IS NOT TRUE
       OR (
           public.app_has_tenant_write_scope()
           OR pg_catalog.cardinality(public.app_write_ward_ids()) > 0
           OR pg_catalog.cardinality(public.app_write_department_ids()) > 0
           OR pg_catalog.cardinality(public.app_campus_data_write_ids()) > 0
       ) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Missing actor context for specialist demotion'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.app_user
         WHERE id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'
    ) THEN
        RAISE EXCEPTION 'Only active nursing_dept may demote specialists'
            USING ERRCODE = '42501';
    END IF;
    SELECT role INTO v_target_role
      FROM public.app_user
     WHERE id = p_target_user_id AND tenant_id = v_tenant
       FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Target user not found in current tenant'
            USING ERRCODE = '42501';
    END IF;
    IF v_target_role = 'scheduler_specialist'
       AND NOT EXISTS (
           SELECT 1 FROM public.user_org_scope
            WHERE tenant_id = v_tenant AND user_id = p_target_user_id AND revoked_at IS NULL
       )
       AND EXISTS (
           SELECT 1 FROM public.user_ward
            WHERE tenant_id = v_tenant AND user_id = p_target_user_id
       )
    THEN
        UPDATE public.app_user SET role = 'nurse'
         WHERE id = p_target_user_id AND tenant_id = v_tenant;
        RETURN true;
    END IF;
    RETURN false;
END;
$$;
REVOKE ALL ON FUNCTION public.demote_specialist_if_no_grants(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.demote_specialist_if_no_grants(uuid) TO nsched_app;

-- 8. sync_hospital_shift_template_to_wards (P1-02, P1-05)
CREATE OR REPLACE FUNCTION public.sync_hospital_shift_template_to_wards(
    p_template_id uuid,
    p_ward_ids uuid[] DEFAULT NULL
)
RETURNS TABLE (ward_id uuid, action text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_actor uuid := public.app_actor_user_id();
    v_has_tenant_scope boolean := (public.app_has_tenant_write_scope() IS TRUE);
    v_write_wards uuid[] := public.app_write_ward_ids();
    v_tmpl public.hospital_shift_template%ROWTYPE;
    v_wid uuid;
    v_existing_id uuid;
BEGIN
    IF v_tenant IS NULL
       OR v_actor IS NULL
       OR p_template_id IS NULL
       OR (public.app_actor_role() = 'nursing_dept') IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Missing actor context for shift template sync'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.app_user
         WHERE id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'
    ) THEN
        RAISE EXCEPTION 'Only active nursing_dept may sync shift templates'
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_tmpl
      FROM public.hospital_shift_template
     WHERE id = p_template_id AND tenant_id = v_tenant;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'TEMPLATE_NOT_FOUND'
            USING ERRCODE = 'P0002';
    END IF;

    IF p_ward_ids IS NOT NULL THEN
        IF EXISTS (
            SELECT 1 FROM pg_catalog.unnest(p_ward_ids) AS req_wid
             WHERE NOT EXISTS (
                 SELECT 1 FROM public.ward w
                  WHERE w.id = req_wid AND w.tenant_id = v_tenant
             )
        ) THEN
            RAISE EXCEPTION 'WARD_OUT_OF_TENANT'
                USING ERRCODE = '42501';
        END IF;
        IF v_has_tenant_scope IS NOT TRUE THEN
            IF EXISTS (
                SELECT 1 FROM pg_catalog.unnest(p_ward_ids) AS req_wid
                 WHERE (req_wid = ANY(v_write_wards)) IS NOT TRUE
            ) THEN
                RAISE EXCEPTION 'WARD_OUT_OF_WRITE_SCOPE'
                    USING ERRCODE = '42501';
            END IF;
        END IF;

        FOR v_wid IN
            SELECT w.id
              FROM public.ward w
             WHERE w.tenant_id = v_tenant AND w.id = ANY(p_ward_ids)
             ORDER BY w.id
               FOR UPDATE
        LOOP
            SELECT st.id INTO v_existing_id
              FROM public.shift_type st
             WHERE st.tenant_id = v_tenant
               AND st.ward_id = v_wid
               AND st.template_id = p_template_id
               AND st.archived_at IS NULL
             LIMIT 1;

            IF v_existing_id IS NOT NULL THEN
                UPDATE public.shift_type
                   SET state = v_tmpl.state,
                       segments = v_tmpl.segments,
                       summer_segments = v_tmpl.summer_segments,
                       winter_summer_schedule = v_tmpl.winter_summer_schedule,
                       paid_minutes = v_tmpl.paid_minutes,
                       tags = v_tmpl.tags,
                       counts_as_rest_day = v_tmpl.counts_as_rest_day,
                       counts_as_work_day = v_tmpl.counts_as_work_day,
                       is_night = v_tmpl.is_night,
                       night_allowance_eligible = v_tmpl.night_allowance_eligible,
                       overtime_eligible = v_tmpl.overtime_eligible,
                       perf_eligible = v_tmpl.perf_eligible,
                       perf_group = v_tmpl.perf_group,
                       template_version = v_tmpl.version,
                       version = version + 1,
                       updated_at = pg_catalog.now()
                 WHERE id = v_existing_id AND tenant_id = v_tenant;

                UPDATE public.ward
                   SET config_version = config_version + 1
                 WHERE id = v_wid AND tenant_id = v_tenant;

                ward_id := v_wid;
                action := 'updated';
                RETURN NEXT;
            ELSE
                IF EXISTS (
                    SELECT 1 FROM public.shift_type st
                     WHERE st.tenant_id = v_tenant
                       AND st.ward_id = v_wid
                       AND st.code = v_tmpl.code
                       AND st.archived_at IS NULL
                ) THEN
                    RAISE EXCEPTION 'SHIFT_CODE_CONFLICT:%', v_wid
                        USING ERRCODE = '23505';
                END IF;

                INSERT INTO public.shift_type (
                    id, tenant_id, ward_id, code, display_name, color, state, segments,
                    summer_segments, winter_summer_schedule, paid_minutes, tags,
                    counts_as_rest_day, counts_as_work_day, is_night,
                    night_allowance_eligible, overtime_eligible, perf_eligible, perf_group,
                    note, sort_order, template_id, template_version
                )
                VALUES (
                    pg_catalog.gen_random_uuid(), v_tenant, v_wid, v_tmpl.code,
                    v_tmpl.display_name, v_tmpl.color, v_tmpl.state, v_tmpl.segments,
                    v_tmpl.summer_segments, v_tmpl.winter_summer_schedule, v_tmpl.paid_minutes,
                    v_tmpl.tags, v_tmpl.counts_as_rest_day, v_tmpl.counts_as_work_day,
                    v_tmpl.is_night, v_tmpl.night_allowance_eligible, v_tmpl.overtime_eligible,
                    v_tmpl.perf_eligible, v_tmpl.perf_group, v_tmpl.note, v_tmpl.sort_order,
                    v_tmpl.id, v_tmpl.version
                );

                UPDATE public.ward
                   SET config_version = config_version + 1
                 WHERE id = v_wid AND tenant_id = v_tenant;

                ward_id := v_wid;
                action := 'created';
                RETURN NEXT;
            END IF;
        END LOOP;
    ELSE
        IF v_has_tenant_scope IS NOT TRUE THEN
            IF coalesce(pg_catalog.array_length(v_write_wards, 1), 0) = 0 THEN
                RAISE EXCEPTION 'WARD_OUT_OF_WRITE_SCOPE'
                    USING ERRCODE = '42501';
            END IF;
        END IF;

        FOR v_wid IN
            SELECT w.id
              FROM public.ward w
             WHERE w.tenant_id = v_tenant
               AND (v_has_tenant_scope IS TRUE OR (w.id = ANY(v_write_wards)) IS TRUE)
               AND EXISTS (
                   SELECT 1 FROM public.shift_type st
                    WHERE st.tenant_id = v_tenant
                      AND st.ward_id = w.id
                      AND st.template_id = p_template_id
                      AND st.archived_at IS NULL
               )
             ORDER BY w.id
               FOR UPDATE
        LOOP
            UPDATE public.shift_type st
               SET state = v_tmpl.state,
                   segments = v_tmpl.segments,
                   summer_segments = v_tmpl.summer_segments,
                   winter_summer_schedule = v_tmpl.winter_summer_schedule,
                   paid_minutes = v_tmpl.paid_minutes,
                   tags = v_tmpl.tags,
                   counts_as_rest_day = v_tmpl.counts_as_rest_day,
                   counts_as_work_day = v_tmpl.counts_as_work_day,
                   is_night = v_tmpl.is_night,
                   night_allowance_eligible = v_tmpl.night_allowance_eligible,
                   overtime_eligible = v_tmpl.overtime_eligible,
                   perf_eligible = v_tmpl.perf_eligible,
                   perf_group = v_tmpl.perf_group,
                   template_version = v_tmpl.version,
                   version = st.version + 1,
                   updated_at = pg_catalog.now()
             WHERE st.tenant_id = v_tenant
               AND st.ward_id = v_wid
               AND st.template_id = p_template_id
               AND st.archived_at IS NULL;

            UPDATE public.ward
               SET config_version = config_version + 1
             WHERE id = v_wid AND tenant_id = v_tenant;

            ward_id := v_wid;
            action := 'updated';
            RETURN NEXT;
        END LOOP;
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION public.sync_hospital_shift_template_to_wards(uuid, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.sync_hospital_shift_template_to_wards(uuid, uuid[]) TO nsched_app;

-- 9. effective_ward_restriction_windows (P1-05: whitelist + IS NOT TRUE + explicit schema)
CREATE OR REPLACE FUNCTION public.effective_ward_restriction_windows(
    p_ward_id uuid,
    p_start date,
    p_end date
)
RETURNS TABLE (
    staff_code text,
    start_date date,
    end_date date
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
BEGIN
    IF v_tenant IS NULL
       OR p_ward_id IS NULL
       OR p_start IS NULL
       OR p_end IS NULL
       OR p_start > p_end
       OR (public.app_actor_role() IN (
           'nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist', 'worker'
       )) IS NOT TRUE
       OR (p_ward_id = ANY(public.app_read_ward_ids())) IS NOT TRUE
       OR NOT EXISTS (
           SELECT 1 FROM public.ward w
            WHERE w.id = p_ward_id AND w.tenant_id = v_tenant
       )
    THEN
        RETURN;
    END IF;

    RETURN QUERY
    SELECT s.code::text AS staff_code,
           pl.start_date,
           pl.end_date
      FROM public.staff_pregnancy_lactation pl
      JOIN public.staff s
        ON s.id = pl.staff_id
       AND s.tenant_id = pl.tenant_id
       AND s.ward_id = pl.ward_id
     WHERE pl.tenant_id = v_tenant
       AND pl.ward_id = p_ward_id
       AND pl.terminated_at IS NULL
       AND pl.start_date <= p_end
       AND pl.end_date >= p_start
       AND s.archived_at IS NULL
     ORDER BY s.code, pl.start_date, pl.end_date;
END;
$$;
REVOKE ALL ON FUNCTION public.effective_ward_restriction_windows(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.effective_ward_restriction_windows(uuid, date, date) TO nsched_app;

-- 10. bump_period_requests_version (P1-05)
CREATE OR REPLACE FUNCTION public.bump_period_requests_version(p_period_id uuid)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_role text := public.app_actor_role();
BEGIN
    IF v_tenant IS NULL
       OR p_period_id IS NULL
       OR (v_role IN (
           'nurse', 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
       )) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Actor not authorized to bump requests_version'
            USING ERRCODE = '42501';
    END IF;

    IF v_role = 'nurse' THEN
        IF public.app_actor_staff_id() IS NULL THEN
            RAISE EXCEPTION 'Unbound nurse cannot bump requests_version'
                USING ERRCODE = '42501';
        END IF;
        UPDATE public.schedule_period
           SET requests_version = requests_version + 1
         WHERE id = p_period_id
           AND tenant_id = v_tenant
           AND (ward_id = ANY(public.app_read_ward_ids())) IS TRUE;
    ELSE
        UPDATE public.schedule_period
           SET requests_version = requests_version + 1
         WHERE id = p_period_id
           AND tenant_id = v_tenant
           AND (ward_id = ANY(public.app_write_ward_ids())) IS TRUE;
    END IF;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Period not accessible for requests_version bump'
            USING ERRCODE = '42501';
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION public.bump_period_requests_version(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.bump_period_requests_version(uuid) TO nsched_app;

-- 11. bind_self_staff (P1-04 + P1-05: trusted_employee_no OR one-time binding_code_hash)
DROP FUNCTION IF EXISTS public.bind_self_staff(uuid, text, text);
CREATE FUNCTION public.bind_self_staff(
    p_ward_id uuid,
    p_employee_no text,
    p_name text,
    p_binding_code_hash text DEFAULT NULL
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_actor uuid := public.app_actor_user_id();
    v_user_role text;
    v_existing_staff uuid;
    v_trusted_emp_no text;
    v_stored_code_hash text;
    v_code_staff_id uuid;
    v_code_expires_at timestamptz;
    v_code_used_at timestamptz;
    v_req_emp_no text;
    v_req_name text;
    v_req_code_hash text;
    v_trusted_ok boolean := false;
    v_code_ok boolean := false;
    v_staff_id uuid;
BEGIN
    IF v_tenant IS NULL
       OR v_actor IS NULL
       OR p_ward_id IS NULL
       OR (public.app_actor_role() = 'nurse') IS NOT TRUE
       OR (p_ward_id = ANY(public.app_read_ward_ids())) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'Missing or unauthorized actor context for bind_self_staff'
            USING ERRCODE = '42501';
    END IF;

    SELECT role,
           staff_id,
           nullif(pg_catalog.btrim(coalesce(trusted_employee_no, '')), ''),
           nullif(pg_catalog.btrim(coalesce(binding_code_hash, '')), ''),
           binding_code_staff_id,
           binding_code_expires_at,
           binding_code_used_at
      INTO v_user_role,
           v_existing_staff,
           v_trusted_emp_no,
           v_stored_code_hash,
           v_code_staff_id,
           v_code_expires_at,
           v_code_used_at
      FROM public.app_user
     WHERE id = v_actor
       AND tenant_id = v_tenant
       AND active
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Actor user not found'
            USING ERRCODE = '42501';
    END IF;

    IF (v_user_role = 'nurse') IS NOT TRUE OR v_existing_staff IS NOT NULL THEN
        RAISE EXCEPTION 'STAFF_ALREADY_BOUND'
            USING ERRCODE = 'P0002';
    END IF;

    v_req_emp_no := nullif(pg_catalog.btrim(coalesce(p_employee_no, '')), '');
    v_req_name := nullif(pg_catalog.btrim(coalesce(p_name, '')), '');
    v_req_code_hash := nullif(
        pg_catalog.btrim(coalesce(p_binding_code_hash, '')), ''
    );

    IF v_req_emp_no IS NULL OR v_req_name IS NULL THEN
        RAISE EXCEPTION 'STAFF_IDENTITY_MISMATCH'
            USING ERRCODE = 'P0003';
    END IF;

    -- If hospital pre-provisioned trusted_employee_no, target employee_no MUST match it.
    IF v_trusted_emp_no IS NOT NULL THEN
        IF v_trusted_emp_no <> v_req_emp_no THEN
            RAISE EXCEPTION 'STAFF_BINDING_UNVERIFIED'
                USING ERRCODE = '42501';
        END IF;
        v_trusted_ok := true;
    END IF;

    -- Otherwise require a valid, unused, unexpired hospital-issued one-time binding code
    -- bound to an explicit target staff_id (verified against v_staff_id below).
    IF v_stored_code_hash IS NOT NULL
       AND v_code_staff_id IS NOT NULL
       AND v_req_code_hash IS NOT NULL
       AND v_code_used_at IS NULL
       AND (v_code_expires_at IS NULL OR v_code_expires_at > pg_catalog.now())
       AND v_stored_code_hash = v_req_code_hash
    THEN
        v_code_ok := true;
    END IF;

    IF (v_trusted_ok OR v_code_ok) IS NOT TRUE THEN
        RAISE EXCEPTION 'STAFF_BINDING_UNVERIFIED'
            USING ERRCODE = '42501';
    END IF;

    SELECT id
      INTO v_staff_id
      FROM public.staff
     WHERE tenant_id = v_tenant
       AND ward_id = p_ward_id
       AND archived_at IS NULL
       AND nullif(pg_catalog.btrim(coalesce(employee_no, '')), '')
           = v_req_emp_no
       AND pg_catalog.btrim(name) = v_req_name
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'STAFF_IDENTITY_MISMATCH'
            USING ERRCODE = 'P0003';
    END IF;

    -- Enforce exact target staff_id match when binding via one-time binding code (P1-04).
    IF (v_trusted_ok IS NOT TRUE) AND (v_code_staff_id IS DISTINCT FROM v_staff_id) THEN
        RAISE EXCEPTION 'STAFF_BINDING_UNVERIFIED'
            USING ERRCODE = '42501';
    END IF;

    IF EXISTS (
        SELECT 1 FROM public.app_user
         WHERE tenant_id = v_tenant
           AND staff_id = v_staff_id
    ) THEN
        RAISE EXCEPTION 'STAFF_ALREADY_BOUND'
            USING ERRCODE = 'P0002';
    END IF;

    UPDATE public.app_user
       SET staff_id = v_staff_id,
           binding_code_hash = CASE WHEN v_code_ok THEN NULL ELSE binding_code_hash END,
           binding_code_staff_id = CASE WHEN v_code_ok THEN NULL ELSE binding_code_staff_id END,
           binding_code_used_at = CASE
               WHEN v_code_ok THEN pg_catalog.now()
               ELSE binding_code_used_at
           END
     WHERE id = v_actor
       AND tenant_id = v_tenant
       AND staff_id IS NULL;

    RETURN v_staff_id;
END;
$$;
REVOKE ALL ON FUNCTION public.bind_self_staff(uuid, text, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.bind_self_staff(uuid, text, text, text) TO nsched_app;

-- 12. check_staff_oncall_duty_conflict (P1-05: fixes NULL actor_staff_id bypass!)
CREATE OR REPLACE FUNCTION public.check_staff_oncall_duty_conflict(
    p_staff_id uuid,
    p_check_at timestamptz,
    p_exclude_event_id uuid DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_role text := public.app_actor_role();
    v_actor_staff uuid := public.app_actor_staff_id();
    v_staff_ward_id uuid;
    v_emp_no text;
    v_ev record;
    v_local_date date;
    v_shift record;
    v_result jsonb;
BEGIN
    IF v_tenant IS NULL OR p_staff_id IS NULL OR p_check_at IS NULL THEN
        RAISE EXCEPTION 'Unauthorized conflict check' USING ERRCODE = '42501';
    END IF;

    SELECT s.ward_id, nullif(pg_catalog.btrim(coalesce(s.employee_no, '')), '')
      INTO v_staff_ward_id, v_emp_no
      FROM public.staff s
     WHERE s.id = p_staff_id
       AND s.tenant_id = v_tenant;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unauthorized conflict check' USING ERRCODE = '42501';
    END IF;

    IF (
        (v_role = 'nurse' AND v_actor_staff IS NOT NULL AND v_actor_staff = p_staff_id)
        OR (
            v_role IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')
            AND (
                v_staff_ward_id = ANY(public.app_write_ward_ids())
                OR v_staff_ward_id = ANY(public.app_read_ward_ids())
            )
        )
    ) IS NOT TRUE THEN
        RAISE EXCEPTION 'Unauthorized conflict check' USING ERRCODE = '42501';
    END IF;

    -- 1. Cross-tier active or overlapping handed_over oncall_event
    SELECT e.id, e.tier, e.duty_date, e.arrived_at, e.handed_over_at
      INTO v_ev
      FROM public.oncall_event e
     WHERE e.tenant_id = v_tenant
       AND e.staff_id = p_staff_id
       AND e.id IS DISTINCT FROM p_exclude_event_id
       AND (
           e.status = 'arrived'
           OR (
               e.status = 'handed_over'
               AND e.arrived_at IS NOT NULL
               AND e.handed_over_at IS NOT NULL
               AND e.arrived_at <= p_check_at
               AND p_check_at < e.handed_over_at
           )
       )
     ORDER BY e.arrived_at DESC NULLS LAST, e.created_at DESC
     LIMIT 1;

    IF FOUND THEN
        RETURN pg_catalog.jsonb_build_object(
            'conflict_kind', 'active_oncall_event',
            'conflict_event_id', v_ev.id::text,
            'tier', v_ev.tier,
            'duty_date', pg_catalog.to_char(v_ev.duty_date, 'YYYY-MM-DD'),
            'arrived_at', pg_catalog.to_char(
                v_ev.arrived_at AT TIME ZONE 'Asia/Shanghai',
                'YYYY-MM-DD"T"HH24:MI:SS"+08:00"'
            )
        );
    END IF;

    -- 2. Cross-ward published primary work shifts covering [local_date - 1, local_date + 1]
    v_local_date := (p_check_at AT TIME ZONE 'Asia/Shanghai')::date;

    WITH matched_staff AS (
        SELECT DISTINCT ms.ward_id AS source_ward_id, ms.code AS source_staff_code
          FROM public.staff ms
         WHERE ms.tenant_id = v_tenant
           AND (
               ms.id = p_staff_id
               OR (
                   v_emp_no IS NOT NULL
                   AND nullif(pg_catalog.btrim(coalesce(ms.employee_no, '')), '')
                       = v_emp_no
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
           AND p.start_date <= (v_local_date + 1)
           AND p.end_date >= (v_local_date - 1)
           AND p.ward_id IN (SELECT DISTINCT ms_w.source_ward_id FROM matched_staff ms_w)
    ),
    raw_items AS (
        SELECT (a->>'date')::date AS work_date,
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
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND a->>'staff' = ms.source_staff_code
           AND (a->>'date')::date BETWEEN (v_local_date - 1) AND (v_local_date + 1)
           AND coalesce(a->>'shift_code', '') <> ''
           AND coalesce((a->>'is_external_support')::boolean, false) = false

        UNION ALL

        SELECT (pr.start_date + (ord.idx - 1)::integer) AS work_date,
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
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements_text(
             coalesce(pr.cells -> ms.source_staff_code, '[]'::jsonb)
         ) WITH ORDINALITY AS ord(code, idx)
         WHERE pr.assignments IS NULL
           AND pr.cells ? ms.source_staff_code
           AND ord.code <> ''
           AND (pr.start_date + (ord.idx - 1)::integer)
               BETWEEN (v_local_date - 1) AND (v_local_date + 1)
    ),
    resolved AS (
        SELECT ri.work_date,
               ri.shift_code,
               ri.source_ward_id,
               ri.source_period_id,
               ri.source_version,
               CASE
                   WHEN st.id IS NOT NULL AND st.archived_at IS NULL THEN st.state
                   WHEN si_st.elem IS NOT NULL THEN coalesce(si_st.elem->>'state', 'work')
                   WHEN st.id IS NOT NULL THEN st.state
                   ELSE 'work'
               END AS shift_state,
               CASE
                   WHEN pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
                        AND pg_catalog.jsonb_array_length(ri.item_segments) > 0
                   THEN ri.item_segments
                   WHEN pg_catalog.jsonb_typeof(si_st.elem->'segments') = 'array'
                        AND pg_catalog.jsonb_array_length(si_st.elem->'segments') > 0
                   THEN si_st.elem->'segments'
                   WHEN pg_catalog.jsonb_typeof(st.segments) = 'array'
                   THEN st.segments
                   ELSE '[]'::jsonb
               END AS segments
          FROM raw_items ri
          LEFT JOIN LATERAL (
              SELECT st_in.id, st_in.state, st_in.segments, st_in.archived_at
                FROM public.shift_type st_in
               WHERE st_in.tenant_id = v_tenant
                 AND st_in.ward_id = ri.source_ward_id
                 AND st_in.code = ri.shift_code
               ORDER BY (st_in.archived_at IS NULL) DESC, st_in.version DESC
               LIMIT 1
          ) st ON true
          LEFT JOIN LATERAL (
              SELECT elem
                FROM pg_catalog.jsonb_array_elements(
                    coalesce(ri.solve_problem->'shift_types', '[]'::jsonb)
                ) AS elem
               WHERE elem->>'code' = ri.shift_code
               LIMIT 1
          ) si_st ON true
         WHERE ri.slot = 'primary'
    ),
    expanded AS (
        SELECT r.work_date,
               r.shift_code,
               r.source_ward_id,
               r.source_period_id,
               r.source_version,
               (
                   (r.work_date + coalesce((seg->>'day_offset')::integer, 0))
                   + (seg->>'start')::time
               ) AT TIME ZONE 'Asia/Shanghai' AS seg_start,
               (
                   (
                       r.work_date
                       + coalesce((seg->>'day_offset')::integer, 0)
                       + CASE
                             WHEN (seg->>'end')::time <= (seg->>'start')::time THEN 1
                             ELSE 0
                         END
                   )
                   + (seg->>'end')::time
               ) AT TIME ZONE 'Asia/Shanghai' AS seg_end
          FROM resolved r
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(r.segments) AS seg
         WHERE pg_catalog.lower(coalesce(r.shift_state, '')) = 'work'
           AND seg ? 'start'
           AND seg ? 'end'
    )
    SELECT e.work_date,
           e.shift_code,
           e.source_ward_id,
           e.source_period_id,
           e.source_version,
           e.seg_start,
           e.seg_end
      INTO v_shift
      FROM expanded e
     WHERE e.seg_start <= p_check_at
       AND p_check_at < e.seg_end
     ORDER BY e.seg_start ASC
     LIMIT 1;

    IF FOUND THEN
        v_result := pg_catalog.jsonb_build_object(
            'conflict_kind', 'published_primary_shift',
            'date', pg_catalog.to_char(v_shift.work_date, 'YYYY-MM-DD'),
            'shift_code', v_shift.shift_code,
            'segment_start', pg_catalog.to_char(
                v_shift.seg_start AT TIME ZONE 'Asia/Shanghai',
                'YYYY-MM-DD"T"HH24:MI:SS"+08:00"'
            ),
            'segment_end', pg_catalog.to_char(
                v_shift.seg_end AT TIME ZONE 'Asia/Shanghai',
                'YYYY-MM-DD"T"HH24:MI:SS"+08:00"'
            ),
            'source_ward_id', v_shift.source_ward_id::text,
            'source_period_id', v_shift.source_period_id::text,
            'source_version', v_shift.source_version
        );
        RETURN v_result;
    END IF;

    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION public.check_staff_oncall_duty_conflict(uuid, timestamptz, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.check_staff_oncall_duty_conflict(uuid, timestamptz, uuid)
    TO nsched_app;

-- 13-16. Settled-month immutability triggers (P1-05: pg_catalog, public + explicit public.)
CREATE OR REPLACE FUNCTION public.guard_settled_claim_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    IF OLD.status = 'settled' THEN
        RAISE EXCEPTION 'Settled night_allowance_claim is immutable'
            USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_settled_claim_immutability() FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.guard_settled_claim_item_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_claim_id uuid;
    v_status text;
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        SELECT status INTO v_status
          FROM public.night_allowance_claim
         WHERE id = OLD.claim_id AND tenant_id = OLD.tenant_id;
        IF v_status = 'settled' THEN
            RAISE EXCEPTION 'Cannot mutate items of a settled claim'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        v_claim_id := NEW.claim_id;
        SELECT status INTO v_status
          FROM public.night_allowance_claim
         WHERE id = v_claim_id AND tenant_id = NEW.tenant_id;
        IF v_status = 'settled' THEN
            RAISE EXCEPTION 'Cannot mutate items of a settled claim'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_settled_claim_item_immutability() FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.guard_settled_work_hour_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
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

CREATE OR REPLACE FUNCTION public.guard_settled_delta_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') AND OLD.status = 'settled' THEN
        RAISE EXCEPTION 'Settled delta record or target month is immutable'
            USING ERRCODE = '42501';
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        IF EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = NEW.tenant_id
               AND c.ward_id = NEW.ward_id
               AND c.settlement_month = NEW.target_month
               AND c.status = 'settled'
        ) THEN
            RAISE EXCEPTION 'Settled delta record or target month is immutable'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION public.guard_settled_delta_immutability() FROM PUBLIC;

-- 17. sync_oncall_handover_work_hours (P1-05: whitelist + IS NOT TRUE + explicit schema)
CREATE OR REPLACE FUNCTION public.sync_oncall_handover_work_hours(p_event_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_role text := public.app_actor_role();
    v_actor_user uuid := public.app_actor_user_id();
    v_actor_staff uuid := public.app_actor_staff_id();
    v_ev record;
    v_minutes integer;
    v_month char(7);
    v_is_settled boolean;
    v_entry_id uuid;
    v_delta_id uuid;
    v_target_date date;
    v_target_month char(7);
    v_created_by uuid;
    v_iter integer := 0;
BEGIN
    IF v_tenant IS NULL OR p_event_id IS NULL THEN
        RAISE EXCEPTION 'Tenant context required' USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_ev
      FROM public.oncall_event
     WHERE id = p_event_id AND tenant_id = v_tenant;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Oncall event not found in tenant' USING ERRCODE = '42501';
    END IF;

    IF v_role = 'nurse' THEN
        IF (v_actor_staff IS NOT NULL AND v_actor_staff = v_ev.staff_id) IS NOT TRUE THEN
            RAISE EXCEPTION 'Nurse may only sync own oncall handover work hours'
                USING ERRCODE = '42501';
        END IF;
    ELSIF v_role IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept') THEN
        IF (
            v_ev.staff_ward_id = ANY(public.app_write_ward_ids())
            OR (v_ev.ward_id IS NOT NULL AND v_ev.ward_id = ANY(public.app_write_ward_ids()))
            OR (v_ev.department_id IS NOT NULL
                AND v_ev.department_id = ANY(public.app_write_department_ids()))
            OR (v_ev.campus_id IS NOT NULL AND v_ev.campus_id = ANY(public.app_write_campus_ids()))
        ) IS NOT TRUE THEN
            RAISE EXCEPTION 'No write scope for oncall handover sync'
                USING ERRCODE = '42501';
        END IF;
    ELSE
        RAISE EXCEPTION 'Role forbidden from syncing oncall handover work hours'
            USING ERRCODE = '42501';
    END IF;

    IF v_ev.status <> 'handed_over' THEN
        RETURN pg_catalog.jsonb_build_object('action', 'skipped', 'reason', 'not_handed_over');
    END IF;

    v_minutes := coalesce(v_ev.actual_on_duty_minutes, 0);
    v_month := pg_catalog.to_char(v_ev.duty_date, 'YYYY-MM');
    v_created_by := coalesce(v_actor_user, v_ev.handed_over_by, v_ev.called_by);

    SELECT EXISTS (
        SELECT 1 FROM public.night_allowance_claim c
         WHERE c.tenant_id = v_tenant
           AND c.ward_id = v_ev.staff_ward_id
           AND c.settlement_month = v_month
           AND c.status = 'settled'
    ) INTO v_is_settled;

    IF NOT v_is_settled THEN
        INSERT INTO public.work_hour_entry (
            id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
            caliber, source_kind, source_entity_id, source_version, idempotency_key,
            shift_code, workload_minutes, performance_minutes, is_night,
            night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight,
            note, created_by
        )
        VALUES (
            pg_catalog.gen_random_uuid(), v_tenant, v_ev.staff_ward_id, v_ev.staff_id,
            v_ev.staff_ward_id, v_ev.duty_date, v_month, 'actual', 'oncall_actual',
            v_ev.id::text, v_ev.version, 'oncall:' || v_ev.id::text, v_ev.shift_code,
            v_minutes, v_minutes, false, false, true, true, false,
            '4C 听班实到自动落账', v_created_by
        )
        ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
        RETURNING id INTO v_entry_id;

        IF v_entry_id IS NULL THEN
            SELECT id INTO v_entry_id
              FROM public.work_hour_entry
             WHERE tenant_id = v_tenant
               AND ward_id = v_ev.staff_ward_id
               AND idempotency_key = 'oncall:' || v_ev.id::text;
            RETURN pg_catalog.jsonb_build_object(
                'action', 'existing_entry',
                'entry_id', v_entry_id::text,
                'settlement_month', v_month,
                'minutes', v_minutes
            );
        END IF;

        RETURN pg_catalog.jsonb_build_object(
            'action', 'created_entry',
            'entry_id', v_entry_id::text,
            'settlement_month', v_month,
            'minutes', v_minutes
        );
    END IF;

    -- Month is settled: find first unsettled target_month > v_month and write delta record
    v_target_date := (pg_catalog.date_trunc('month', v_ev.duty_date) + interval '1 month')::date;
    LOOP
        v_iter := v_iter + 1;
        IF v_iter > 36 THEN
            RAISE EXCEPTION 'No unsettled target month found within 36 months'
                USING ERRCODE = '42501';
        END IF;
        v_target_month := pg_catalog.to_char(v_target_date, 'YYYY-MM');
        EXIT WHEN NOT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_ev.staff_ward_id
               AND c.settlement_month = v_target_month
               AND c.status = 'settled'
        );
        v_target_date := (v_target_date + interval '1 month')::date;
    END LOOP;

    INSERT INTO public.settlement_delta_record (
        id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month,
        original_record_id, original_record_kind, correction_key, delta_kind,
        delta_workload_minutes, delta_performance_minutes, delta_night_count,
        delta_amount_cents, reason, status, created_by
    )
    VALUES (
        pg_catalog.gen_random_uuid(), v_tenant, v_ev.staff_ward_id, v_ev.staff_id,
        v_ev.staff_ward_id, v_month, v_target_month, v_ev.id, 'oncall_event',
        'oncall_late:' || v_ev.id::text, 'work_hours', v_minutes, v_minutes, 0, 0,
        '4C 听班延迟交接自动顺延差额', 'pending', v_created_by
    )
    ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
    RETURNING id INTO v_delta_id;

    IF v_delta_id IS NULL THEN
        SELECT id INTO v_delta_id
          FROM public.settlement_delta_record
         WHERE tenant_id = v_tenant
           AND ward_id = v_ev.staff_ward_id
           AND correction_key = 'oncall_late:' || v_ev.id::text;
        RETURN pg_catalog.jsonb_build_object(
            'action', 'existing_delta',
            'delta_id', v_delta_id::text,
            'original_month', v_month,
            'target_month', v_target_month,
            'minutes', v_minutes
        );
    END IF;

    RETURN pg_catalog.jsonb_build_object(
        'action', 'created_delta',
        'delta_id', v_delta_id::text,
        'original_month', v_month,
        'target_month', v_target_month,
        'minutes', v_minutes
    );
END;
$$;
REVOKE ALL ON FUNCTION public.sync_oncall_handover_work_hours(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.sync_oncall_handover_work_hours(uuid) TO nsched_app;

-- 18. P2-06: bcc_notification column-immutability BEFORE UPDATE trigger (only read_at mutable)
CREATE OR REPLACE FUNCTION public.guard_bcc_notification_immutable_columns()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.ward_id IS DISTINCT FROM OLD.ward_id
       OR NEW.recipient_user_id IS DISTINCT FROM OLD.recipient_user_id
       OR NEW.recipient_staff_id IS DISTINCT FROM OLD.recipient_staff_id
       OR NEW.event_type IS DISTINCT FROM OLD.event_type
       OR NEW.ref_type IS DISTINCT FROM OLD.ref_type
       OR NEW.ref_id IS DISTINCT FROM OLD.ref_id
       OR NEW.title IS DISTINCT FROM OLD.title
       OR NEW.body IS DISTINCT FROM OLD.body
       OR NEW.payload IS DISTINCT FROM OLD.payload
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'Only read_at may be updated on bcc_notification'
            USING ERRCODE = '42501';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_guard_bcc_notification_immutable_columns
    BEFORE UPDATE ON public.bcc_notification
    FOR EACH ROW
    EXECUTE FUNCTION public.guard_bcc_notification_immutable_columns();
"""

RLS_POLICIES_DOWN = """
-- Restore 0013 staff_pregnancy_lactation policies
DROP POLICY IF EXISTS org_pregnancy_select ON public.staff_pregnancy_lactation;
DROP POLICY IF EXISTS org_pregnancy_insert ON public.staff_pregnancy_lactation;
DROP POLICY IF EXISTS org_pregnancy_update ON public.staff_pregnancy_lactation;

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

-- Restore 0021 hours_comp_rule_config & night_allowance_standard policies
DROP POLICY IF EXISTS org_hours_comp_rule_insert ON public.hours_comp_rule_config;
DROP POLICY IF EXISTS org_hours_comp_rule_update ON public.hours_comp_rule_config;

CREATE POLICY org_hours_comp_rule_insert ON hours_comp_rule_config FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'tenant'
             AND app_actor_role() = 'nursing_dept'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'ward'
                AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(app_write_ward_ids()))
        )
    );

CREATE POLICY org_hours_comp_rule_update ON hours_comp_rule_config FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'tenant'
             AND app_actor_role() = 'nursing_dept'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'ward'
                AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(app_write_ward_ids()))
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'tenant'
             AND app_actor_role() = 'nursing_dept'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'ward'
                AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
                AND ward_id = ANY(app_write_ward_ids()))
        )
    );

DROP POLICY IF EXISTS org_night_std_insert ON public.night_allowance_standard;
DROP POLICY IF EXISTS org_night_std_update ON public.night_allowance_standard;

CREATE POLICY org_night_std_insert ON night_allowance_standard FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
        )
    );

CREATE POLICY org_night_std_update ON night_allowance_standard FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
        )
    );

-- Restore 0022 integration/HR/attendance/performance policies
DROP POLICY IF EXISTS org_integration_batch_select ON public.integration_delivery_batch;
DROP POLICY IF EXISTS org_integration_batch_insert ON public.integration_delivery_batch;
DROP POLICY IF EXISTS org_integration_batch_update ON public.integration_delivery_batch;

CREATE POLICY org_integration_batch_select ON integration_delivery_batch FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (scope_level = 'tenant'
             AND app_actor_role() = 'nursing_dept'
             AND (
                 cardinality(app_read_ward_ids()) > 0
                 OR cardinality(app_read_department_ids()) > 0
                 OR cardinality(app_read_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_read_department_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))
        )
    );

CREATE POLICY org_integration_batch_insert ON integration_delivery_batch FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant'
                  AND (
                      cardinality(app_write_ward_ids()) > 0
                      OR cardinality(app_write_department_ids()) > 0
                      OR cardinality(app_write_campus_ids()) > 0
                  ))
                 OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
                 OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(app_write_ward_ids()))
        )
    );

CREATE POLICY org_integration_batch_update ON integration_delivery_batch FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant'
                  AND (
                      cardinality(app_write_ward_ids()) > 0
                      OR cardinality(app_write_department_ids()) > 0
                      OR cardinality(app_write_campus_ids()) > 0
                  ))
                 OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
                 OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(app_write_ward_ids()))
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_role() = 'nursing_dept'
             AND (
                 (scope_level = 'tenant'
                  AND (
                      cardinality(app_write_ward_ids()) > 0
                      OR cardinality(app_write_department_ids()) > 0
                      OR cardinality(app_write_campus_ids()) > 0
                  ))
                 OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
                 OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
                 OR (scope_level = 'ward' AND ward_id = ANY(app_write_ward_ids()))
             ))
            OR (interface_kind = 'excel_temp_supplement'
                AND scope_level = 'ward'
                AND app_actor_role() IN ('head_nurse', 'dept_head_nurse')
                AND ward_id = ANY(app_write_ward_ids()))
        )
    );

DROP POLICY IF EXISTS org_hr_sync_record_select ON public.hr_sync_record;
DROP POLICY IF EXISTS org_hr_sync_record_insert ON public.hr_sync_record;

CREATE POLICY org_hr_sync_record_select ON hr_sync_record FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
        AND (
            (target_ward_id IS NOT NULL AND target_ward_id = ANY(app_read_ward_ids()))
            OR (target_ward_id IS NULL
                AND app_actor_role() = 'nursing_dept'
                AND (
                    cardinality(app_read_ward_ids()) > 0
                    OR cardinality(app_read_department_ids()) > 0
                    OR cardinality(app_read_campus_ids()) > 0
                ))
        )
    );

CREATE POLICY org_hr_sync_record_insert ON hr_sync_record FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
             AND target_ward_id IS NOT NULL
             AND target_ward_id = ANY(app_write_ward_ids()))
            OR (app_actor_role() = 'nursing_dept'
                AND target_ward_id IS NULL
                AND (
                    cardinality(app_write_ward_ids()) > 0
                    OR cardinality(app_write_department_ids()) > 0
                    OR cardinality(app_write_campus_ids()) > 0
                ))
        )
    );

DROP POLICY IF EXISTS org_attendance_punch_select ON public.attendance_punch_record;
DROP POLICY IF EXISTS org_attendance_punch_insert ON public.attendance_punch_record;

CREATE POLICY org_attendance_punch_select ON attendance_punch_record FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'nursing_dept', 'dept_head_nurse', 'head_nurse', 'scheduler_specialist'
        )
        AND (
            (ward_id IS NOT NULL AND ward_id = ANY(app_read_ward_ids()))
            OR (ward_id IS NULL
                AND app_actor_role() = 'nursing_dept'
                AND (
                    cardinality(app_read_ward_ids()) > 0
                    OR cardinality(app_read_department_ids()) > 0
                    OR cardinality(app_read_campus_ids()) > 0
                ))
        )
    );

CREATE POLICY org_attendance_punch_insert ON attendance_punch_record FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_role() IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')
             AND ward_id IS NOT NULL
             AND ward_id = ANY(app_write_ward_ids()))
            OR (app_actor_role() = 'nursing_dept'
                AND ward_id IS NULL
                AND (
                    cardinality(app_write_ward_ids()) > 0
                    OR cardinality(app_write_department_ids()) > 0
                    OR cardinality(app_write_campus_ids()) > 0
                ))
        )
    );

DROP POLICY IF EXISTS org_perf_push_batch_select ON public.performance_push_batch;
DROP POLICY IF EXISTS org_perf_push_batch_insert ON public.performance_push_batch;
DROP POLICY IF EXISTS org_perf_push_batch_update ON public.performance_push_batch;

CREATE POLICY org_perf_push_batch_select ON performance_push_batch FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND (
                 cardinality(app_read_ward_ids()) > 0
                 OR cardinality(app_read_department_ids()) > 0
                 OR cardinality(app_read_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_read_department_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))
        )
    );

CREATE POLICY org_perf_push_batch_insert ON performance_push_batch FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(app_write_ward_ids()))
        )
    );

CREATE POLICY org_perf_push_batch_update ON performance_push_batch FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(app_write_ward_ids()))
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND (
            (scope_level = 'tenant'
             AND (
                 cardinality(app_write_ward_ids()) > 0
                 OR cardinality(app_write_department_ids()) > 0
                 OR cardinality(app_write_campus_ids()) > 0
             ))
            OR (scope_level = 'campus' AND campus_id = ANY(app_write_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(app_write_ward_ids()))
        )
    );

-- Restore 0014 rule_governance_switch policies
DROP POLICY IF EXISTS org_rule_governance_select ON public.rule_governance_switch;
DROP POLICY IF EXISTS org_rule_governance_insert ON public.rule_governance_switch;
DROP POLICY IF EXISTS org_rule_governance_update ON public.rule_governance_switch;

CREATE POLICY org_rule_governance_select ON rule_governance_switch FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR scope_level = 'tenant'
            OR (scope_level = 'campus' AND scope_id = ANY(app_read_campus_ids()))
            OR (scope_level = 'department' AND scope_id = ANY(app_read_department_ids()))
            OR (scope_level = 'ward' AND scope_id = ANY(app_read_ward_ids()))
        )
    );

CREATE POLICY org_rule_governance_insert ON rule_governance_switch FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR (
                app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(app_write_ward_ids())
            )
        )
    );

CREATE POLICY org_rule_governance_update ON rule_governance_switch FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR (
                app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(app_write_ward_ids())
            )
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            app_actor_role() = 'nursing_dept'
            OR (
                app_actor_role() = 'head_nurse'
                AND scope_level = 'ward'
                AND scope_id = ANY(app_write_ward_ids())
            )
        )
    );

-- Restore 0013 user_org_scope write policies
DROP POLICY IF EXISTS org_user_scope_insert ON public.user_org_scope;
DROP POLICY IF EXISTS org_user_scope_update ON public.user_org_scope;

CREATE POLICY org_user_scope_insert ON user_org_scope FOR INSERT
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');
CREATE POLICY org_user_scope_update ON user_org_scope FOR UPDATE
    USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept')
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');

-- Restore 0014 hospital_shift_template write policies
DROP POLICY IF EXISTS org_hospital_shift_template_insert ON public.hospital_shift_template;
DROP POLICY IF EXISTS org_hospital_shift_template_update ON public.hospital_shift_template;

CREATE POLICY org_hospital_shift_template_insert ON hospital_shift_template FOR INSERT
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');
CREATE POLICY org_hospital_shift_template_update ON hospital_shift_template FOR UPDATE
    USING (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept')
    WITH CHECK (tenant_id = app_current_tenant() AND app_actor_role() = 'nursing_dept');
"""

FUNCTIONS_AND_SCHEMA_DOWN = """
DROP TRIGGER IF EXISTS trg_guard_bcc_notification_immutable_columns ON public.bcc_notification;
DROP FUNCTION IF EXISTS public.guard_bcc_notification_immutable_columns();

DROP FUNCTION IF EXISTS public.resolve_user_org_scopes(uuid);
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

DROP FUNCTION IF EXISTS public.bind_self_staff(uuid, text, text, text);
CREATE FUNCTION bind_self_staff(
    p_ward_id uuid,
    p_employee_no text,
    p_name text
)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
    v_actor uuid := app_actor_user_id();
    v_user_role text;
    v_existing_staff uuid;
    v_staff_id uuid;
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL THEN
        RAISE EXCEPTION 'Missing actor context for bind_self_staff'
            USING ERRCODE = '42501';
    END IF;

    IF NOT (p_ward_id = ANY(app_read_ward_ids())) THEN
        RAISE EXCEPTION 'Ward not accessible for bind_self_staff'
            USING ERRCODE = '42501';
    END IF;

    SELECT role, staff_id
      INTO v_user_role, v_existing_staff
      FROM app_user
     WHERE id = v_actor
       AND tenant_id = v_tenant
       AND active
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Actor user not found'
            USING ERRCODE = '42501';
    END IF;

    IF v_user_role <> 'nurse' OR v_existing_staff IS NOT NULL THEN
        RAISE EXCEPTION 'STAFF_ALREADY_BOUND'
            USING ERRCODE = 'P0002';
    END IF;

    SELECT id
      INTO v_staff_id
      FROM staff
     WHERE tenant_id = v_tenant
       AND ward_id = p_ward_id
       AND archived_at IS NULL
       AND nullif(trim(coalesce(employee_no, '')), '')
           = nullif(trim(coalesce(p_employee_no, '')), '')
       AND trim(name) = trim(coalesce(p_name, ''))
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'STAFF_IDENTITY_MISMATCH'
            USING ERRCODE = 'P0003';
    END IF;

    IF EXISTS (
        SELECT 1 FROM app_user
         WHERE tenant_id = v_tenant
           AND staff_id = v_staff_id
    ) THEN
        RAISE EXCEPTION 'STAFF_ALREADY_BOUND'
            USING ERRCODE = 'P0002';
    END IF;

    UPDATE app_user
       SET staff_id = v_staff_id
     WHERE id = v_actor
       AND tenant_id = v_tenant
       AND staff_id IS NULL;

    RETURN v_staff_id;
END;
$$;
REVOKE ALL ON FUNCTION bind_self_staff(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION bind_self_staff(uuid, text, text) TO nsched_app;

-- Restore exact 0014 sync_hospital_shift_template_to_wards (no app_has_tenant_*_scope())
CREATE OR REPLACE FUNCTION sync_hospital_shift_template_to_wards(
    p_template_id uuid,
    p_ward_ids uuid[] DEFAULT NULL
)
RETURNS TABLE (ward_id uuid, action text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
    v_actor uuid := app_actor_user_id();
    v_tmpl hospital_shift_template%ROWTYPE;
    v_wid uuid;
    v_existing_id uuid;
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL THEN
        RAISE EXCEPTION 'Missing actor context for shift template sync'
            USING ERRCODE = '42501';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM app_user
         WHERE id = v_actor AND tenant_id = v_tenant AND active AND role = 'nursing_dept'
    ) THEN
        RAISE EXCEPTION 'Only active nursing_dept may sync shift templates'
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_tmpl
      FROM hospital_shift_template
     WHERE id = p_template_id AND tenant_id = v_tenant;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'TEMPLATE_NOT_FOUND'
            USING ERRCODE = 'P0002';
    END IF;

    IF p_ward_ids IS NOT NULL THEN
        IF EXISTS (
            SELECT 1 FROM unnest(p_ward_ids) AS req_wid
             WHERE NOT EXISTS (
                 SELECT 1 FROM ward w
                  WHERE w.id = req_wid AND w.tenant_id = v_tenant
             )
        ) THEN
            RAISE EXCEPTION 'WARD_OUT_OF_TENANT'
                USING ERRCODE = '42501';
        END IF;

        FOR v_wid IN
            SELECT w.id
              FROM ward w
             WHERE w.tenant_id = v_tenant AND w.id = ANY(p_ward_ids)
             ORDER BY w.id
               FOR UPDATE
        LOOP
            SELECT st.id INTO v_existing_id
              FROM shift_type st
             WHERE st.tenant_id = v_tenant
               AND st.ward_id = v_wid
               AND st.template_id = p_template_id
               AND st.archived_at IS NULL
             LIMIT 1;

            IF v_existing_id IS NOT NULL THEN
                UPDATE shift_type
                   SET state = v_tmpl.state,
                       segments = v_tmpl.segments,
                       summer_segments = v_tmpl.summer_segments,
                       winter_summer_schedule = v_tmpl.winter_summer_schedule,
                       paid_minutes = v_tmpl.paid_minutes,
                       tags = v_tmpl.tags,
                       counts_as_rest_day = v_tmpl.counts_as_rest_day,
                       counts_as_work_day = v_tmpl.counts_as_work_day,
                       is_night = v_tmpl.is_night,
                       night_allowance_eligible = v_tmpl.night_allowance_eligible,
                       overtime_eligible = v_tmpl.overtime_eligible,
                       perf_eligible = v_tmpl.perf_eligible,
                       perf_group = v_tmpl.perf_group,
                       template_version = v_tmpl.version,
                       version = version + 1,
                       updated_at = now()
                 WHERE id = v_existing_id AND tenant_id = v_tenant;

                UPDATE ward
                   SET config_version = config_version + 1
                 WHERE id = v_wid AND tenant_id = v_tenant;

                ward_id := v_wid;
                action := 'updated';
                RETURN NEXT;
            ELSE
                IF EXISTS (
                    SELECT 1 FROM shift_type st
                     WHERE st.tenant_id = v_tenant
                       AND st.ward_id = v_wid
                       AND st.code = v_tmpl.code
                       AND st.archived_at IS NULL
                ) THEN
                    RAISE EXCEPTION 'SHIFT_CODE_CONFLICT:%', v_wid
                        USING ERRCODE = '23505';
                END IF;

                INSERT INTO shift_type (
                    id, tenant_id, ward_id, code, display_name, color, state, segments,
                    summer_segments, winter_summer_schedule, paid_minutes, tags,
                    counts_as_rest_day, counts_as_work_day, is_night,
                    night_allowance_eligible, overtime_eligible, perf_eligible, perf_group,
                    note, sort_order, template_id, template_version
                )
                VALUES (
                    gen_random_uuid(), v_tenant, v_wid, v_tmpl.code, v_tmpl.display_name,
                    v_tmpl.color, v_tmpl.state, v_tmpl.segments, v_tmpl.summer_segments,
                    v_tmpl.winter_summer_schedule, v_tmpl.paid_minutes, v_tmpl.tags,
                    v_tmpl.counts_as_rest_day, v_tmpl.counts_as_work_day, v_tmpl.is_night,
                    v_tmpl.night_allowance_eligible, v_tmpl.overtime_eligible,
                    v_tmpl.perf_eligible, v_tmpl.perf_group, v_tmpl.note, v_tmpl.sort_order,
                    v_tmpl.id, v_tmpl.version
                );

                UPDATE ward
                   SET config_version = config_version + 1
                 WHERE id = v_wid AND tenant_id = v_tenant;

                ward_id := v_wid;
                action := 'created';
                RETURN NEXT;
            END IF;
        END LOOP;
    ELSE
        FOR v_wid IN
            SELECT w.id
              FROM ward w
             WHERE w.tenant_id = v_tenant
               AND EXISTS (
                   SELECT 1 FROM shift_type st
                    WHERE st.tenant_id = v_tenant
                      AND st.ward_id = w.id
                      AND st.template_id = p_template_id
                      AND st.archived_at IS NULL
               )
             ORDER BY w.id
               FOR UPDATE
        LOOP
            UPDATE shift_type st
               SET state = v_tmpl.state,
                   segments = v_tmpl.segments,
                   summer_segments = v_tmpl.summer_segments,
                   winter_summer_schedule = v_tmpl.winter_summer_schedule,
                   paid_minutes = v_tmpl.paid_minutes,
                   tags = v_tmpl.tags,
                   counts_as_rest_day = v_tmpl.counts_as_rest_day,
                   counts_as_work_day = v_tmpl.counts_as_work_day,
                   is_night = v_tmpl.is_night,
                   night_allowance_eligible = v_tmpl.night_allowance_eligible,
                   overtime_eligible = v_tmpl.overtime_eligible,
                   perf_eligible = v_tmpl.perf_eligible,
                   perf_group = v_tmpl.perf_group,
                   template_version = v_tmpl.version,
                   version = st.version + 1,
                   updated_at = now()
             WHERE st.tenant_id = v_tenant
               AND st.ward_id = v_wid
               AND st.template_id = p_template_id
               AND st.archived_at IS NULL;

            UPDATE ward
               SET config_version = config_version + 1
             WHERE id = v_wid AND tenant_id = v_tenant;

            ward_id := v_wid;
            action := 'updated';
            RETURN NEXT;
        END LOOP;
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION sync_hospital_shift_template_to_wards(uuid, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION sync_hospital_shift_template_to_wards(uuid, uuid[]) TO nsched_app;

-- Restore 0013 promote_specialist_role & demote_specialist_if_no_grants (no 0024 helper calls)
CREATE OR REPLACE FUNCTION promote_specialist_role(p_target_user_id uuid) RETURNS boolean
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

CREATE OR REPLACE FUNCTION demote_specialist_if_no_grants(p_target_user_id uuid) RETURNS boolean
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

DROP FUNCTION IF EXISTS public.app_campus_data_write_ids();
DROP FUNCTION IF EXISTS public.app_campus_data_read_ids();
DROP FUNCTION IF EXISTS public.app_has_tenant_write_scope();
DROP FUNCTION IF EXISTS public.app_has_tenant_read_scope();
DROP FUNCTION IF EXISTS public.app_pregnancy_write_ward_ids();
DROP FUNCTION IF EXISTS public.app_pregnancy_read_ward_ids();

ALTER TABLE public.app_user
    DROP CONSTRAINT IF EXISTS app_user_tenant_binding_code_staff_fkey,
    DROP COLUMN IF EXISTS binding_code_used_at,
    DROP COLUMN IF EXISTS binding_code_expires_at,
    DROP COLUMN IF EXISTS binding_code_staff_id,
    DROP COLUMN IF EXISTS binding_code_hash,
    DROP COLUMN IF EXISTS trusted_employee_no;

ALTER TABLE public.performance_push_batch
    DROP COLUMN IF EXISTS covered_ward_ids;

ALTER TABLE public.user_org_scope
    DROP COLUMN IF EXISTS grant_kind;
"""

DOWNGRADE_GUARD = """
LOCK TABLE public.app_user, public.user_org_scope, public.performance_push_batch
    IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1
          FROM public.app_user
         WHERE trusted_employee_no IS NOT NULL
            OR binding_code_hash IS NOT NULL
            OR binding_code_staff_id IS NOT NULL
            OR binding_code_expires_at IS NOT NULL
            OR binding_code_used_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0024->0023: trusted_employee_no or one-time binding_code '
            'credentials exist on app_user; restore a compatible backup instead';
    END IF;

    IF EXISTS (
        SELECT 1
          FROM public.user_org_scope
         WHERE grant_kind = 'specialist_delegation'
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0024->0023: specialist_delegation rows exist in user_org_scope '
            'and cannot be losslessly distinguished in 0023; restore a compatible backup instead';
    END IF;

    IF EXISTS (
        SELECT 1
          FROM public.performance_push_batch b
         WHERE coalesce(
             (SELECT pg_catalog.array_agg(DISTINCT x ORDER BY x)
                FROM pg_catalog.unnest(b.covered_ward_ids) AS x),
             '{}'::uuid[]
         ) IS DISTINCT FROM coalesce(
             (
                 SELECT pg_catalog.array_agg(DISTINCT wid ORDER BY wid)
                   FROM (
                       SELECT i.ward_id AS wid
                         FROM public.performance_push_item i
                        WHERE i.tenant_id = b.tenant_id
                          AND i.push_batch_id = b.id
                       UNION
                       SELECT b.ward_id AS wid
                        WHERE b.scope_level = 'ward' AND b.ward_id IS NOT NULL
                       UNION
                       SELECT w.id AS wid
                         FROM public.ward w
                        WHERE b.scope_level = 'department'
                          AND w.tenant_id = b.tenant_id
                          AND w.department_id = b.department_id
                       UNION
                       SELECT w.id AS wid
                         FROM public.ward w
                        WHERE b.scope_level = 'campus'
                          AND w.tenant_id = b.tenant_id
                          AND (
                              EXISTS (
                                  SELECT 1 FROM public.ward_site ws
                                   WHERE ws.tenant_id = b.tenant_id
                                     AND ws.ward_id = w.id
                                     AND ws.site_id = b.campus_id
                              )
                              OR EXISTS (
                                  SELECT 1 FROM public.department d
                                   WHERE d.tenant_id = b.tenant_id
                                     AND d.id = w.department_id
                                     AND d.campus_id = b.campus_id
                              )
                          )
                       UNION
                       SELECT w.id AS wid
                         FROM public.ward w
                        WHERE b.scope_level = 'tenant'
                          AND w.tenant_id = b.tenant_id
                   ) s
                  WHERE wid IS NOT NULL
             ),
             '{}'::uuid[]
         )
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0024->0023: performance_push_batch.covered_ward_ids diverges '
            'from 0023 reconstructible scope wards; restore a compatible backup instead';
    END IF;
END $$;
"""


def upgrade() -> None:
    op.execute(SCHEMA_AND_HELPERS_UP)
    op.execute(RLS_POLICIES_UP)
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    op.execute(DOWNGRADE_GUARD)
    op.execute(RLS_POLICIES_DOWN)
    op.execute(FUNCTIONS_AND_SCHEMA_DOWN)
