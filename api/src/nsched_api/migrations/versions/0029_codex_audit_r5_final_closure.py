"""Codex Round-5 final closure (R5-A + R5-B): strict frozen-evidence night audit,
verified HR transfer lineage, safe org_assignment restoration, rate/actual-precedence
external-support delta sync, 0027 zero-amount delta compensation, and 0022 attribution repair.

Preserves migrations 0023-0028 untouched and closes R5-A + R5-B database-layer defects:
1. [R5-A P0-3] Updates `published_external_night_audit(uuid, date, date)` and
   `published_support_staff_night_audit(uuid, date, date)` (plus rebinds
   `published_external_night_assignments(uuid, date, date)`) so missing frozen `solve_input`
   (`input_id IS NULL`) or a shift code absent from frozen `solve_input` NEVER falls back to live
   `shift_type.is_night` / `tags` / `state`. Classification uses strictly frozen evidence only
   (explicit assignment `night_status` / `is_night`, frozen `solve_input` shift/rules, frozen
   non-work state / empty unpaid rest segments, or frozen overnight primary segments), returning
   `'unknown'` otherwise.
2. [R5-A P0-2] Also includes external-support mirror rows (`is_external_support = true`) in
   `published_external_night_audit` with `DISTINCT ON (staff_code, work_date, slot)` ordered by
   `src_priority` after filtering to `night_status IN ('true', 'unknown')`, so a Home Ward
   published `OFF` cell never masks an authoritative external-support night on the same day.
3. [R5-B P1-1] Cleans up uncorroborated 0028-copied `dept_head_nurse` department
   `org_assignment` rows lacking trusted primary-assignment evidence and restores `access_mode`
   without permanently elevating merged temporary `write` delegations.
4. [R5-B P1-2] Adds `staff.previous_staff_id` (populated by `transfer_staff_continuations` and
   backfilled from `hr_sync_record` `action='transfer'`) and restricts cross-ward night audit
   staff matching strictly to exact `staff.id` + verified HR transfer lineage (never bare
   `staff.code` or `staff.employee_no`).
5. [R5-B P1-4] Hardens `sync_external_support_published_hours` so unchanged settled shifts emit
   zero delta on later rate-table edits, reversals use exact previously booked amounts, and
   settled months governed by higher-precedence `actual_attendance` / `adjusted` entries do not
   emit bogus `published_plan` night-count or amount deltas.
6. [R5-B P1-5] Extends `settlement_delta_record.original_record_kind` with
   `'settlement_delta_record'` and idempotently compensates pre-existing `0027` zero-amount
   `ext_plan:*` deltas (in-place for pending/draft/rejected; traceable compensating delta for
   settled/submitted/approved).
7. [R5-B P1-6] Reverts false `0028` `work_date_attributed = true` on proven pre-0026 (`<=0025`)
   manual `actual_attendance` rows without disturbing `0026 (fede21b)` rows.

Revision ID: 0029
Revises: 0028
"""

from __future__ import annotations

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

R5B_SCHEMA_AND_BACKFILL_UP = """
-- 1. [R5-B P1-2] Explicit verified HR transfer lineage column on staff
ALTER TABLE public.staff
    ADD COLUMN IF NOT EXISTS previous_staff_id uuid;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_constraint
         WHERE conname = 'staff_tenant_previous_staff_fkey'
           AND conrelid = 'public.staff'::regclass
    ) THEN
        ALTER TABLE public.staff
            ADD CONSTRAINT staff_tenant_previous_staff_fkey
            FOREIGN KEY (tenant_id, previous_staff_id)
            REFERENCES public.staff (tenant_id, id);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS staff_tenant_previous_staff_idx
    ON public.staff (tenant_id, previous_staff_id)
    WHERE previous_staff_id IS NOT NULL;

UPDATE public.staff ns
   SET previous_staff_id = matched_old.old_staff_id
  FROM (
      SELECT DISTINCT ON (hr.staff_id)
             hr.tenant_id,
             hr.staff_id AS new_staff_id,
             os.id AS old_staff_id
        FROM public.hr_sync_record hr
        JOIN public.ward ow
          ON ow.tenant_id = hr.tenant_id
         AND ow.code = hr.before_snapshot->>'ward_code'
        JOIN public.staff os
          ON os.tenant_id = hr.tenant_id
         AND os.ward_id = ow.id
         AND os.code = hr.before_snapshot->>'staff_code'
         AND os.id <> hr.staff_id
         AND os.archived_at IS NOT NULL
       WHERE hr.action = 'transfer'
         AND hr.staff_id IS NOT NULL
         AND hr.before_snapshot IS NOT NULL
         AND nullif(hr.before_snapshot->>'ward_code', '') IS NOT NULL
         AND nullif(hr.before_snapshot->>'staff_code', '') IS NOT NULL
       ORDER BY hr.staff_id, hr.created_at DESC, hr.id DESC
  ) matched_old
 WHERE ns.tenant_id = matched_old.tenant_id
   AND ns.id = matched_old.new_staff_id
   AND ns.previous_staff_id IS NULL;

-- 2. [R5-B P1-1] Remove uncorroborated 0028-copied dept_head_nurse department org_assignment
--    rows and restore least-privilege / audit-evidenced access_mode on corroborated rows.
DO $$
DECLARE
    v_rec record;
    v_has_home_link boolean;
    v_audit_mode text;
    v_restored_mode text;
BEGIN
    FOR v_rec IN
        SELECT oa.id AS oa_id,
               oa.tenant_id,
               oa.user_id,
               oa.scope_id,
               oa.access_mode,
               u.staff_id
          FROM public.user_org_scope oa
          JOIN public.app_user u
            ON u.id = oa.user_id
           AND u.tenant_id = oa.tenant_id
         WHERE u.role = 'dept_head_nurse'
           AND oa.scope_level = 'department'
           AND oa.grant_kind = 'org_assignment'
           AND oa.allow_cross_ward_copy IS FALSE
           AND oa.revoked_at IS NULL
           AND oa.granted_by IS NOT NULL
           AND EXISTS (
               SELECT 1
                 FROM public.user_org_scope sd
                WHERE sd.tenant_id = oa.tenant_id
                  AND sd.user_id = oa.user_id
                  AND sd.scope_level = 'department'
                  AND sd.scope_id = oa.scope_id
                  AND sd.grant_kind = 'specialist_delegation'
                  AND sd.granted_by = oa.granted_by
                  AND sd.granted_at = oa.granted_at
           )
    LOOP
        v_has_home_link := (
            (
                v_rec.staff_id IS NOT NULL
                AND EXISTS (
                    SELECT 1
                      FROM public.staff st
                      JOIN public.ward w
                        ON w.id = st.ward_id
                       AND w.tenant_id = st.tenant_id
                     WHERE st.id = v_rec.staff_id
                       AND st.tenant_id = v_rec.tenant_id
                       AND w.department_id = v_rec.scope_id
                )
            )
            OR EXISTS (
                SELECT 1
                  FROM public.user_ward uw
                  JOIN public.ward w
                    ON w.id = uw.ward_id
                   AND w.tenant_id = uw.tenant_id
                 WHERE uw.user_id = v_rec.user_id
                   AND uw.tenant_id = v_rec.tenant_id
                   AND w.department_id = v_rec.scope_id
            )
        );

        v_audit_mode := NULL;
        SELECT mode_val
          INTO v_audit_mode
          FROM (
              SELECT ae.at AS event_at,
                     ae.id AS event_id,
                     ae.detail->>'access_mode' AS mode_val
                FROM public.audit_event ae
               WHERE ae.tenant_id = v_rec.tenant_id
                 AND ae.action IN (
                     'org_assignment.grant',
                     'user_org_scope.grant',
                     'org_scope.grant',
                     'org.scope.grant'
                 )
                 AND coalesce(ae.detail->>'grant_kind', 'org_assignment') = 'org_assignment'
                 AND (
                     (ae.target_type = 'user' AND ae.target_id = v_rec.user_id::text)
                     OR (ae.detail->>'user_id') = v_rec.user_id::text
                 )
                 AND ae.detail->>'scope_level' = 'department'
                 AND ae.detail->>'scope_id' = v_rec.scope_id::text
                 AND ae.detail->>'access_mode' IN ('read', 'write')
              UNION ALL
              SELECT ae.at AS event_at,
                     ae.id AS event_id,
                     sc->>'access_mode' AS mode_val
                FROM public.audit_event ae
               CROSS JOIN LATERAL jsonb_array_elements(
                   CASE
                       WHEN jsonb_typeof(ae.detail->'scopes') = 'array'
                       THEN ae.detail->'scopes'
                       ELSE '[]'::jsonb
                   END
               ) AS sc
               WHERE ae.tenant_id = v_rec.tenant_id
                 AND ae.action IN (
                     'org_assignment.grant',
                     'user_org_scope.grant',
                     'org_scope.grant',
                     'org.scope.grant'
                 )
                 AND coalesce(
                     sc->>'grant_kind',
                     coalesce(ae.detail->>'grant_kind', 'org_assignment')
                 ) = 'org_assignment'
                 AND (
                     (ae.target_type = 'user' AND ae.target_id = v_rec.user_id::text)
                     OR (ae.detail->>'user_id') = v_rec.user_id::text
                 )
                 AND sc->>'scope_level' = 'department'
                 AND sc->>'scope_id' = v_rec.scope_id::text
                 AND sc->>'access_mode' IN ('read', 'write')
          ) evs
         ORDER BY event_at DESC, event_id DESC
         LIMIT 1;

        IF NOT v_has_home_link AND v_audit_mode IS NULL THEN
            DELETE FROM public.user_org_scope
             WHERE id = v_rec.oa_id
               AND tenant_id = v_rec.tenant_id;
        ELSE
            v_restored_mode := CASE
                WHEN v_audit_mode IN ('read', 'write') THEN v_audit_mode
                ELSE 'read'
            END;
            IF v_rec.access_mode IS DISTINCT FROM v_restored_mode THEN
                UPDATE public.user_org_scope
                   SET access_mode = v_restored_mode
                 WHERE id = v_rec.oa_id
                   AND tenant_id = v_rec.tenant_id;
            END IF;
        END IF;
    END LOOP;

    -- Also ensure any dept_head_nurse department specialist_delegation that HAS an explicit
    -- non-delegation org_assignment audit record (even if 0028 didn't copy it because another
    -- foreign delegation had an earlier granted_at) has its org_assignment restored cleanly.
    FOR v_rec IN
        SELECT sd.tenant_id,
               sd.user_id,
               sd.scope_id,
               sd.granted_by,
               sd.granted_at
          FROM public.user_org_scope sd
          JOIN public.app_user u
            ON u.id = sd.user_id
           AND u.tenant_id = sd.tenant_id
         WHERE u.role = 'dept_head_nurse'
           AND sd.scope_level = 'department'
           AND sd.grant_kind = 'specialist_delegation'
           AND sd.revoked_at IS NULL
           AND NOT EXISTS (
               SELECT 1
                 FROM public.user_org_scope oa
                WHERE oa.tenant_id = sd.tenant_id
                  AND oa.user_id = sd.user_id
                  AND oa.scope_level = 'department'
                  AND oa.scope_id = sd.scope_id
                  AND oa.grant_kind = 'org_assignment'
                  AND oa.revoked_at IS NULL
           )
    LOOP
        v_audit_mode := NULL;
        SELECT mode_val
          INTO v_audit_mode
          FROM (
              SELECT ae.at AS event_at,
                     ae.id AS event_id,
                     ae.detail->>'access_mode' AS mode_val
                FROM public.audit_event ae
               WHERE ae.tenant_id = v_rec.tenant_id
                 AND ae.action IN (
                     'org_assignment.grant',
                     'user_org_scope.grant',
                     'org_scope.grant',
                     'org.scope.grant'
                 )
                 AND coalesce(ae.detail->>'grant_kind', 'org_assignment') = 'org_assignment'
                 AND (
                     (ae.target_type = 'user' AND ae.target_id = v_rec.user_id::text)
                     OR (ae.detail->>'user_id') = v_rec.user_id::text
                 )
                 AND ae.detail->>'scope_level' = 'department'
                 AND ae.detail->>'scope_id' = v_rec.scope_id::text
                 AND ae.detail->>'access_mode' IN ('read', 'write')
              UNION ALL
              SELECT ae.at AS event_at,
                     ae.id AS event_id,
                     sc->>'access_mode' AS mode_val
                FROM public.audit_event ae
               CROSS JOIN LATERAL jsonb_array_elements(
                   CASE
                       WHEN jsonb_typeof(ae.detail->'scopes') = 'array'
                       THEN ae.detail->'scopes'
                       ELSE '[]'::jsonb
                   END
               ) AS sc
               WHERE ae.tenant_id = v_rec.tenant_id
                 AND ae.action IN (
                     'org_assignment.grant',
                     'user_org_scope.grant',
                     'org_scope.grant',
                     'org.scope.grant'
                 )
                 AND coalesce(
                     sc->>'grant_kind',
                     coalesce(ae.detail->>'grant_kind', 'org_assignment')
                 ) = 'org_assignment'
                 AND (
                     (ae.target_type = 'user' AND ae.target_id = v_rec.user_id::text)
                     OR (ae.detail->>'user_id') = v_rec.user_id::text
                 )
                 AND sc->>'scope_level' = 'department'
                 AND sc->>'scope_id' = v_rec.scope_id::text
                 AND sc->>'access_mode' IN ('read', 'write')
          ) evs
         ORDER BY event_at DESC, event_id DESC
         LIMIT 1;

        IF v_audit_mode IN ('read', 'write') THEN
            INSERT INTO public.user_org_scope (
                id, tenant_id, user_id, scope_level, scope_id,
                access_mode, allow_cross_ward_copy, grant_kind, granted_by, granted_at
            ) VALUES (
                pg_catalog.gen_random_uuid(),
                v_rec.tenant_id,
                v_rec.user_id,
                'department',
                v_rec.scope_id,
                v_audit_mode,
                false,
                'org_assignment',
                v_rec.granted_by,
                v_rec.granted_at
            )
            ON CONFLICT DO NOTHING;
        END IF;
    END LOOP;
END $$;

-- 3. [R5-B P1-6] Revert false work_date_attributed=true set by 0028:1250 on proven pre-0026
--    (<=0025) manual actual_attendance rows while preserving 0026 (fede21b) & gate/Excel rows.
ALTER TABLE public.work_hour_entry
    DISABLE TRIGGER trg_guard_settled_work_hour_immutability;
UPDATE public.work_hour_entry w
   SET work_date_attributed = false
 WHERE w.source_kind = 'actual_attendance'
   AND w.is_cross_midnight IS TRUE
   AND w.work_date_attributed IS TRUE
   AND NOT w.is_superseded
   AND w.idempotency_key NOT LIKE 'att:%'
   AND w.idempotency_key NOT LIKE ('%:' || pg_catalog.to_char(w.work_date - 1, 'YYYY-MM-DD'))
   AND NOT EXISTS (
       SELECT 1
         FROM public.attendance_punch_record apr
        WHERE apr.tenant_id = w.tenant_id
          AND apr.work_hour_entry_id = w.id
   )
   AND EXISTS (
       SELECT 1
         FROM pg_catalog.pg_class c
         JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         JOIN pg_catalog.pg_index i ON i.indexrelid = c.oid
         JOIN pg_catalog.pg_class tbl
           ON tbl.oid = 'public.work_hour_entry'::regclass
         JOIN pg_catalog.pg_class idx_cat
           ON idx_cat.oid = 'pg_catalog.pg_index'::regclass
        WHERE n.nspname = 'public'
          AND c.relname = 'attendance_punch_record_active_external_punch_uidx'
          AND i.xmin::text <> '2'
          AND w.xmin::text <> '2'
          AND pg_catalog.age(w.xmin) <= pg_catalog.age(tbl.relfrozenxid)
          AND pg_catalog.age(i.xmin) <= pg_catalog.age(idx_cat.relfrozenxid)
          AND pg_catalog.age(i.xmin) <= pg_catalog.age(w.xmin)
   );
ALTER TABLE public.work_hour_entry
    ENABLE TRIGGER trg_guard_settled_work_hour_immutability;

-- 4. [R5-B P1-5] Allow 'settlement_delta_record' as a traceable compensating delta source
--    and idempotently compensate pre-existing 0027 zero-amount ext_plan:* deltas.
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
            'roster_version',
            'settlement_delta_record'
        )
    );

DO $$
DECLARE
    v_d record;
    v_host_ward_id uuid;
    v_period_id uuid;
    v_work_date date;
    v_pub_ver integer;
    v_staff_code text;
    v_shift_code text;
    v_home_dept_id uuid;
    v_home_campuses uuid[];
    v_staff_level text;
    v_ws_enabled boolean;
    v_overridable text[];
    v_rule_row record;
    v_std_rec record;
    v_home_st record;
    v_mult numeric;
    v_is_summer boolean;
    v_start_md integer;
    v_end_md integer;
    v_cur_md integer;
    v_unit_amt integer;
    v_comp_amount integer;
    v_orig_claim_status text;
    v_target_month_settled boolean;
    v_new_delta_sum bigint;
    v_claim_base_cents bigint;
    v_comp_key text;
    v_target_date date;
    v_target_month text;
    v_iter integer;
    v_draft_claim_id uuid;
    v_draft_base_cents bigint;
    v_init_status text;
    v_comp_id uuid;
BEGIN
    FOR v_d IN
        SELECT d.id,
               d.tenant_id,
               d.ward_id,
               d.staff_id,
               d.staff_ward_id,
               pg_catalog.btrim(d.original_month) AS orig_month,
               pg_catalog.btrim(d.target_month) AS tgt_month,
               d.target_claim_id,
               d.correction_key,
               d.delta_night_count,
               d.status,
               d.created_by
          FROM public.settlement_delta_record d
         WHERE d.correction_key LIKE 'ext_plan:%'
           AND d.delta_night_count <> 0
           AND d.delta_amount_cents = 0
           AND NOT EXISTS (
               SELECT 1
                 FROM public.settlement_delta_record comp
                WHERE comp.tenant_id = d.tenant_id
                  AND comp.ward_id = d.ward_id
                  AND comp.correction_key = ('ext_plan_0027_comp:' || d.id::text)
           )
         ORDER BY d.original_month ASC, d.created_at ASC, d.id ASC
    LOOP
        IF split_part(v_d.correction_key, ':', 2)
               !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
           OR split_part(v_d.correction_key, ':', 3)
               !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
           OR split_part(v_d.correction_key, ':', 5) !~ '^\\d{4}-\\d{2}-\\d{2}$'
           OR split_part(v_d.correction_key, ':', 7) !~ '^v\\d+$'
        THEN
            CONTINUE;
        END IF;

        v_host_ward_id := split_part(v_d.correction_key, ':', 2)::uuid;
        v_period_id := split_part(v_d.correction_key, ':', 3)::uuid;
        v_work_date := split_part(v_d.correction_key, ':', 5)::date;
        v_pub_ver := substring(split_part(v_d.correction_key, ':', 7) FROM 2)::integer;

        SELECT s.code
          INTO v_staff_code
          FROM public.staff s
         WHERE s.tenant_id = v_d.tenant_id
           AND s.ward_id = v_d.ward_id
           AND s.id = v_d.staff_id;

        v_shift_code := NULL;
        SELECT a->>'shift_code'
          INTO v_shift_code
          FROM public.roster_version rv
         CROSS JOIN LATERAL jsonb_array_elements(coalesce(rv.assignments, '[]'::jsonb)) AS a
         WHERE rv.tenant_id = v_d.tenant_id
           AND rv.ward_id = v_host_ward_id
           AND rv.period_id = v_period_id
           AND rv.version <= v_pub_ver
           AND coalesce((a->>'is_external_support')::boolean, false) IS TRUE
           AND (a->>'date')::date = v_work_date
           AND coalesce(a->>'shift_code', '') <> ''
           AND (
               (a->>'staff_id') = v_d.staff_id::text
               OR (
                   (a->>'home_ward_id') = v_d.ward_id::text
                   AND v_staff_code IS NOT NULL
                   AND (a->>'staff') = v_staff_code
               )
           )
           AND (
               coalesce((a->>'is_night')::boolean, false) IS TRUE
               OR EXISTS (
                   SELECT 1
                     FROM public.shift_type st_chk
                    WHERE st_chk.tenant_id = v_d.tenant_id
                      AND st_chk.ward_id = v_host_ward_id
                      AND st_chk.code = a->>'shift_code'
                      AND (st_chk.night_allowance_eligible IS TRUE OR st_chk.is_night IS TRUE)
               )
           )
         ORDER BY (rv.version = v_pub_ver) DESC, rv.version DESC
         LIMIT 1;

        IF v_shift_code IS NULL THEN
            SELECT w.shift_code
              INTO v_shift_code
              FROM public.work_hour_entry w
             WHERE w.tenant_id = v_d.tenant_id
               AND w.ward_id = v_host_ward_id
               AND w.staff_id = v_d.staff_id
               AND w.staff_ward_id = v_d.ward_id
               AND w.work_date = v_work_date
               AND w.night_allowance_eligible IS TRUE
               AND nullif(coalesce(w.shift_code, ''), '') IS NOT NULL
             ORDER BY (NOT w.is_superseded) DESC, w.source_version DESC, w.created_at DESC
             LIMIT 1;
        END IF;

        IF v_shift_code IS NULL THEN
            SELECT st_h.code
              INTO v_shift_code
              FROM public.shift_type st_h
             WHERE st_h.tenant_id = v_d.tenant_id
               AND st_h.ward_id = v_d.ward_id
               AND st_h.archived_at IS NULL
               AND (st_h.night_allowance_eligible IS TRUE OR st_h.is_night IS TRUE)
             ORDER BY st_h.sort_order ASC, st_h.code ASC
             LIMIT 1;
        END IF;

        IF v_shift_code IS NULL THEN
            CONTINUE;
        END IF;

        -- Resolve Home Ward org parents, staff level, and effective winter_summer_enabled
        SELECT w.department_id
          INTO v_home_dept_id
          FROM public.ward w
         WHERE w.tenant_id = v_d.tenant_id
           AND w.id = v_d.ward_id;

        SELECT coalesce(pg_catalog.array_agg(DISTINCT cid ORDER BY cid), '{}'::uuid[])
          INTO v_home_campuses
          FROM (
              SELECT dep.campus_id AS cid
                FROM public.department dep
               WHERE dep.tenant_id = v_d.tenant_id
                 AND dep.id = v_home_dept_id
                 AND dep.campus_id IS NOT NULL
              UNION
              SELECT ws.site_id AS cid
                FROM public.ward_site ws
               WHERE ws.tenant_id = v_d.tenant_id
                 AND ws.ward_id = v_d.ward_id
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
         WHERE s.tenant_id = v_d.tenant_id
           AND s.ward_id = v_d.ward_id
           AND s.id = v_d.staff_id;
        v_staff_level := coalesce(v_staff_level, '*');

        v_ws_enabled := true;
        v_overridable := '{}'::text[];
        FOR v_rule_row IN
            SELECT r.scope_level, r.winter_summer_enabled, r.ward_overridable_keys
              FROM public.hours_comp_rule_config r
             WHERE r.tenant_id = v_d.tenant_id
               AND (
                   (r.scope_level = 'tenant' AND r.scope_id = v_d.tenant_id)
                   OR (r.scope_level = 'campus' AND r.scope_id = ANY(v_home_campuses))
                   OR (v_home_dept_id IS NOT NULL
                       AND r.scope_level = 'department'
                       AND r.scope_id = v_home_dept_id)
                   OR (r.scope_level = 'ward' AND r.scope_id = v_d.ward_id)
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

        v_unit_amt := 0;
        SELECT nas.unit_amount_cents, nas.summer_multiplier, nas.holiday_multiplier
          INTO v_std_rec
          FROM public.night_allowance_standard nas
         WHERE nas.tenant_id = v_d.tenant_id
           AND nas.active IS TRUE
           AND nas.shift_code = v_shift_code
           AND nas.effective_from <= v_work_date
           AND (nas.effective_to IS NULL OR v_work_date <= nas.effective_to)
           AND (
               (v_home_dept_id IS NOT NULL
                AND nas.scope_level = 'department'
                AND nas.scope_id = v_home_dept_id)
               OR (nas.scope_level = 'campus' AND nas.scope_id = ANY(v_home_campuses))
               OR (nas.scope_level = 'tenant' AND nas.scope_id = v_d.tenant_id)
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
             WHERE st_h.tenant_id = v_d.tenant_id
               AND st_h.ward_id = v_d.ward_id
               AND st_h.code = v_shift_code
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
                        EXTRACT(MONTH FROM v_work_date)::integer * 100
                        + EXTRACT(DAY FROM v_work_date)::integer;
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
            v_unit_amt := pg_catalog.round(v_std_rec.unit_amount_cents::numeric * v_mult)::integer;
        END IF;

        v_comp_amount := v_d.delta_night_count * v_unit_amt;
        IF v_comp_amount = 0 THEN
            CONTINUE;
        END IF;

        v_orig_claim_status := NULL;
        v_claim_base_cents := 0;
        IF v_d.target_claim_id IS NOT NULL THEN
            SELECT c.status, c.total_base_amount_cents
              INTO v_orig_claim_status, v_claim_base_cents
              FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_d.tenant_id
               AND c.id = v_d.target_claim_id;
        END IF;

        SELECT EXISTS (
            SELECT 1
              FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_d.tenant_id
               AND c.ward_id = v_d.ward_id
               AND c.settlement_month = v_d.tgt_month
               AND c.status = 'settled'
        ) INTO v_target_month_settled;

        IF NOT v_target_month_settled
           AND (
               v_d.status = 'pending'
               OR (
                   v_d.status = 'included_in_claim'
                   AND v_orig_claim_status IN ('draft', 'rejected')
               )
           )
        THEN
            -- Case A: repair mutable pending / draft / rejected delta in-place
            UPDATE public.settlement_delta_record
               SET delta_amount_cents = v_comp_amount
             WHERE id = v_d.id
               AND tenant_id = v_d.tenant_id;

            IF v_d.target_claim_id IS NOT NULL
               AND v_orig_claim_status IN ('draft', 'rejected')
            THEN
                SELECT coalesce(sum(dr.delta_amount_cents), 0)::bigint
                  INTO v_new_delta_sum
                  FROM public.settlement_delta_record dr
                 WHERE dr.tenant_id = v_d.tenant_id
                   AND dr.target_claim_id = v_d.target_claim_id;
                UPDATE public.night_allowance_claim
                   SET total_delta_amount_cents = v_new_delta_sum,
                       total_payable_amount_cents = v_claim_base_cents + v_new_delta_sum,
                       version = version + 1,
                       updated_at = now()
                 WHERE id = v_d.target_claim_id
                   AND tenant_id = v_d.tenant_id;
            END IF;
        ELSE
            -- Case B: settled / submitted / approved delta stays immutable; emit ONE idempotent
            -- compensating delta targeting the next open/draft/rejected unsettled month.
            v_comp_key := 'ext_plan_0027_comp:' || v_d.id::text;
            v_target_date := (
                GREATEST(
                    pg_catalog.to_date(v_d.orig_month || '-01', 'YYYY-MM-DD'),
                    pg_catalog.to_date(v_d.tgt_month || '-01', 'YYYY-MM-DD')
                ) + interval '1 month'
            )::date;
            v_iter := 0;
            LOOP
                v_iter := v_iter + 1;
                IF v_iter > 36 THEN
                    RAISE EXCEPTION
                        'No unsettled month available within 36 months for 0027 delta compensation';
                END IF;
                v_target_month := pg_catalog.to_char(v_target_date, 'YYYY-MM');
                IF NOT EXISTS (
                    SELECT 1
                      FROM public.night_allowance_claim c
                     WHERE c.tenant_id = v_d.tenant_id
                       AND c.ward_id = v_d.ward_id
                       AND c.settlement_month = v_target_month
                       AND c.status IN ('submitted', 'approved', 'settled')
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
             WHERE c.tenant_id = v_d.tenant_id
               AND c.ward_id = v_d.ward_id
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
                pg_catalog.gen_random_uuid(),
                v_d.tenant_id,
                v_d.ward_id,
                v_d.staff_id,
                v_d.staff_ward_id,
                v_d.orig_month,
                v_target_month,
                v_draft_claim_id,
                v_d.id,
                'settlement_delta_record',
                v_comp_key,
                'night_allowance',
                0,
                0,
                0,
                v_comp_amount,
                '0027 历史零金额外援夜班差额补偿（原差额月 '
                    || v_d.orig_month
                    || ' 顺延至 '
                    || v_target_month
                    || '）',
                v_init_status,
                v_d.created_by
            )
            ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
            RETURNING id INTO v_comp_id;

            IF v_comp_id IS NOT NULL AND v_draft_claim_id IS NOT NULL THEN
                SELECT coalesce(sum(dr.delta_amount_cents), 0)::bigint
                  INTO v_new_delta_sum
                  FROM public.settlement_delta_record dr
                 WHERE dr.tenant_id = v_d.tenant_id
                   AND dr.target_claim_id = v_draft_claim_id;
                UPDATE public.night_allowance_claim
                   SET total_delta_amount_cents = v_new_delta_sum,
                       total_payable_amount_cents = v_draft_base_cents + v_new_delta_sum,
                       version = version + 1,
                       updated_at = now()
                 WHERE id = v_draft_claim_id
                   AND tenant_id = v_d.tenant_id;
            END IF;
        END IF;
    END LOOP;
END $$;
"""

FUNCTIONS_UP = """
-- 1. Strict frozen-evidence 3-state historical night audit for a ward's home staff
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
    WITH RECURSIVE target_staff AS (
        SELECT s.id AS target_staff_id,
               s.ward_id AS target_ward_id,
               s.code AS target_staff_code
          FROM public.staff s
         WHERE s.tenant_id = v_tenant
           AND s.ward_id = p_ward_id
           AND s.archived_at IS NULL
    ),
    staff_lineage AS (
        SELECT ts.target_staff_id,
               ts.target_staff_code,
               ts.target_staff_id AS source_staff_id,
               ts.target_ward_id AS source_ward_id,
               ts.target_staff_code AS source_staff_code
          FROM target_staff ts
        UNION
        SELECT sl.target_staff_id,
               sl.target_staff_code,
               prev.id AS source_staff_id,
               prev.ward_id AS source_ward_id,
               prev.code AS source_staff_code
          FROM staff_lineage sl
          JOIN public.staff cur
            ON cur.tenant_id = v_tenant
           AND cur.id = sl.source_staff_id
          JOIN public.staff prev
            ON prev.tenant_id = v_tenant
           AND prev.id = cur.previous_staff_id
    ),
    matched_staff AS (
        SELECT DISTINCT
               sl.target_staff_id,
               sl.target_staff_code,
               sl.source_staff_id,
               sl.source_ward_id,
               sl.source_staff_code
          FROM staff_lineage sl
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
               nullif(a->>'state', '') AS item_state,
               CASE
                   WHEN jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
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
               NULL::text AS item_state,
               NULL::integer AS item_paid_minutes,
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
        SELECT ms.target_staff_code AS staff_code,
               coalesce(
                   nullif(a->>'assignment_id', ''),
                   'ext:' || left(replace(pr.period_id::text, '-', ''), 12)
                       || ':' || left(ms.target_staff_code, 35)
                       || ':' || to_char((a->>'date')::date, 'YYYYMMDD')
               ) AS assignment_id,
               (a->>'date')::date AS work_date,
               a->>'shift_code' AS shift_code,
               coalesce(nullif(a->>'slot', ''), 'primary') AS slot,
               a->'segments' AS item_segments,
               a->'is_night' AS item_is_night,
               nullif(a->>'night_status', '') AS item_night_status,
               nullif(a->>'state', '') AS item_state,
               CASE
                   WHEN jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               1 AS src_priority
          FROM all_pub_rosters pr
         CROSS JOIN matched_staff ms
         CROSS JOIN LATERAL jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND coalesce((a->>'is_external_support')::boolean, false) = true
           AND (
               (a->>'staff_id') = ms.source_staff_id::text
               OR (
                   (a->>'home_ward_id') = ms.source_ward_id::text
                   AND (a->>'staff') = ms.source_staff_code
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
                   ELSE '[]'::jsonb
               END AS segments,
               ri.source_ward_id,
               ri.source_period_id,
               ri.source_version,
               ri.src_priority,
               CASE
                   WHEN ri.item_night_status = 'unknown'
                   THEN 'unknown'::text
                   WHEN jsonb_typeof(ri.item_is_night) = 'boolean'
                   THEN CASE WHEN (ri.item_is_night)::boolean THEN 'true' ELSE 'false' END
                   WHEN ri.item_night_status IN ('true', 'false')
                   THEN ri.item_night_status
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
                   WHEN ri.item_state IS NOT NULL AND ri.item_state <> 'work'
                   THEN 'false'
                   WHEN coalesce(ri.slot, 'primary') = 'primary'
                        AND jsonb_typeof(ri.item_segments) = 'array'
                        AND jsonb_array_length(ri.item_segments) = 0
                        AND coalesce(ri.item_paid_minutes, 0) = 0
                   THEN 'false'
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
              SELECT elem
                FROM jsonb_array_elements(
                    coalesce(ri.solve_problem->'shift_types', '[]'::jsonb)
                ) AS elem
               WHERE elem->>'code' = ri.shift_code
               LIMIT 1
          ) si_st ON true
    )
    SELECT DISTINCT ON (r.staff_code, r.work_date, r.slot)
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
     ORDER BY r.staff_code, r.work_date, r.slot, r.src_priority ASC, r.source_ward_id,
              r.assignment_id;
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

-- 3. Strict frozen-evidence 3-state historical night audit for external supporters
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
    WITH RECURSIVE target_staff AS (
        SELECT DISTINCT
               s.id AS target_staff_id,
               s.ward_id AS target_home_ward_id,
               s.code AS target_staff_code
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
    staff_lineage AS (
        SELECT ts.target_staff_id,
               ts.target_home_ward_id,
               ts.target_staff_code,
               ts.target_staff_id AS source_staff_id,
               ts.target_home_ward_id AS source_ward_id,
               ts.target_staff_code AS source_staff_code
          FROM target_staff ts
        UNION
        SELECT sl.target_staff_id,
               sl.target_home_ward_id,
               sl.target_staff_code,
               prev.id AS source_staff_id,
               prev.ward_id AS source_ward_id,
               prev.code AS source_staff_code
          FROM staff_lineage sl
          JOIN public.staff cur
            ON cur.tenant_id = v_tenant
           AND cur.id = sl.source_staff_id
          JOIN public.staff prev
            ON prev.tenant_id = v_tenant
           AND prev.id = cur.previous_staff_id
    ),
    matched_staff AS (
        SELECT DISTINCT
               sl.target_staff_id,
               sl.target_home_ward_id,
               sl.target_staff_code,
               sl.source_staff_id,
               sl.source_ward_id,
               sl.source_staff_code
          FROM staff_lineage sl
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
               nullif(a->>'state', '') AS item_state,
               CASE
                   WHEN jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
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
               NULL::text AS item_state,
               NULL::integer AS item_paid_minutes,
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
        SELECT ms.target_staff_id,
               ms.target_home_ward_id,
               ms.target_staff_code AS staff_code,
               coalesce(
                   nullif(a->>'assignment_id', ''),
                   'ext:' || left(replace(pr.period_id::text, '-', ''), 12)
                       || ':' || left(ms.target_staff_code, 35)
                       || ':' || to_char((a->>'date')::date, 'YYYYMMDD')
               ) AS assignment_id,
               (a->>'date')::date AS work_date,
               a->>'shift_code' AS shift_code,
               coalesce(nullif(a->>'slot', ''), 'primary') AS slot,
               a->'segments' AS item_segments,
               a->'is_night' AS item_is_night,
               nullif(a->>'night_status', '') AS item_night_status,
               nullif(a->>'state', '') AS item_state,
               CASE
                   WHEN jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
               pr.source_ward_id AS service_scope_id,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               1 AS src_priority
          FROM all_pub_rosters pr
          CROSS JOIN matched_staff ms
          CROSS JOIN LATERAL jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND coalesce((a->>'is_external_support')::boolean, false) = true
           AND (
               (a->>'staff_id') = ms.source_staff_id::text
               OR (
                   (a->>'home_ward_id') = ms.source_ward_id::text
                   AND (a->>'staff') = ms.source_staff_code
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
                   WHEN ri.item_night_status IN ('true', 'false')
                   THEN ri.item_night_status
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
                   WHEN ri.item_state IS NOT NULL AND ri.item_state <> 'work'
                   THEN 'false'
                   WHEN coalesce(ri.slot, 'primary') = 'primary'
                        AND jsonb_typeof(ri.item_segments) = 'array'
                        AND jsonb_array_length(ri.item_segments) = 0
                        AND coalesce(ri.item_paid_minutes, 0) = 0
                   THEN 'false'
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
"""

FUNCTIONS_DOWN_0028 = """
-- Restore exact 0028 definitions of published_external_night_audit,
-- published_external_night_assignments, and published_support_staff_night_audit.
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
"""

R5B_FUNCTIONS_UP = """
-- 1. [R5-B P1-2] Record verified HR transfer lineage (staff.previous_staff_id) atomically
--    inside transfer_staff_continuations (exact 0023 signature, search_path & ACLs).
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

    UPDATE public.staff
       SET previous_staff_id = p_old_staff_id
     WHERE tenant_id = v_tenant
       AND ward_id = p_new_ward_id
       AND id = p_new_staff_id
       AND previous_staff_id IS NULL;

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

-- 2. [R5-B P1-4 + P1-5] Gate external support billing deltas strictly on real schedule/night
--    changes (never re-pricing unchanged settled nights on rate-table edits), reverse at exact
--    previously booked amount (including 0027 compensating deltas), and respect original settled
--    month actual_attendance / adjusted precedence.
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
    v_booked_night integer;
    v_total_booked_amount integer;
    v_delta_workload integer;
    v_delta_perf integer;
    v_delta_night integer;
    v_delta_amount integer;
    v_home_dept_id uuid;
    v_home_campuses uuid[];
    v_staff_level text;
    v_ws_enabled boolean;
    v_cross_attr text;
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
    v_key_is_cross boolean;
    v_attr_date date;
    v_superseded_by_higher_caliber boolean;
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

    -- Step 2: Settled-home-ward multi-republish delta accounting (rate-stable & actual-aware)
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

        -- Resolve Home Ward A org parents, staff level, winter_summer_enabled & cross_midnight_attr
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
        v_cross_attr := 'shift_start_date';
        v_overridable := '{}'::text[];
        FOR v_rule_row IN
            SELECT r.scope_level,
                   r.winter_summer_enabled,
                   r.cross_midnight_attribution,
                   r.ward_overridable_keys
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
                v_cross_attr := coalesce(
                    nullif(v_rule_row.cross_midnight_attribution, ''),
                    'shift_start_date'
                );
                v_overridable := coalesce(v_rule_row.ward_overridable_keys, '{}'::text[]);
            ELSE
                IF coalesce(cardinality(v_overridable), 0) = 0
                   OR 'winter_summer_enabled' = ANY(v_overridable)
                THEN
                    v_ws_enabled := coalesce(v_rule_row.winter_summer_enabled, true);
                END IF;
                IF coalesce(cardinality(v_overridable), 0) = 0
                   OR 'cross_midnight_attribution' = ANY(v_overridable)
                THEN
                    v_cross_attr := coalesce(
                        nullif(v_rule_row.cross_midnight_attribution, ''),
                        v_cross_attr
                    );
                END IF;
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
               coalesce(sum(coalesce(d.delta_night_count, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_amount_cents, 0)), 0)::integer
          INTO v_booked_delta_workload, v_booked_delta_perf,
               v_booked_delta_night, v_booked_delta_amount
          FROM public.settlement_delta_record d
         WHERE d.tenant_id = v_tenant
           AND d.ward_id = v_key.home_ward_id
           AND d.staff_id = v_key.staff_id
           AND pg_catalog.btrim(d.original_month) = v_key.s_month
           AND (
               (d.original_record_kind IN ('work_hour_entry', 'roster_version')
                AND d.correction_key LIKE (v_key_prefix || 'v%'))
               OR (d.original_record_kind = 'settlement_delta_record'
                   AND d.correction_key LIKE 'ext_plan_0027_comp:%'
                   AND EXISTS (
                       SELECT 1
                         FROM public.settlement_delta_record orig
                        WHERE orig.tenant_id = v_tenant
                          AND orig.ward_id = v_key.home_ward_id
                          AND orig.id = d.original_record_id
                          AND orig.correction_key LIKE (v_key_prefix || 'v%')
                   ))
           );

        v_booked_night := v_booked_whe_night + v_booked_delta_night;
        v_delta_workload := v_desired_workload - (v_booked_whe_workload + v_booked_delta_workload);
        v_delta_perf := v_desired_perf - (v_booked_whe_perf + v_booked_delta_perf);
        v_delta_night := v_desired_night - v_booked_night;

        -- R5-B P1-4: Gate delta emission strictly on actual schedule/hours/night change;
        -- NEVER re-price an unchanged settled night shift on a later rate-table edit!
        IF v_delta_workload = 0
           AND v_delta_perf = 0
           AND v_delta_night = 0
        THEN
            IF v_desired_workload <> 0
               OR v_desired_perf <> 0
               OR v_desired_night <> 0
            THEN
                v_skipped_settled_count := v_skipped_settled_count + 1;
            END IF;
            CONTINUE;
        END IF;

        v_delta_amount := 0;
        IF v_delta_night <> 0 THEN
            -- Check if Home Ward A's settled Month M was governed by higher-precedence
            -- actual_attendance or adjusted entry for this nurse + attributed date.
            SELECT EXISTS (
                SELECT 1
                  FROM jsonb_array_elements(v_entries) AS e
                 WHERE (e->>'staff_id')::uuid = v_key.staff_id
                   AND (e->>'home_ward_id')::uuid = v_key.home_ward_id
                   AND (e->>'work_date')::date = v_key.work_date
                   AND pg_catalog.btrim(e->>'settlement_month') = v_key.s_month
                   AND coalesce((e->>'is_cross_midnight')::boolean, false) IS TRUE
            ) OR EXISTS (
                SELECT 1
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
                   AND NOT w.is_superseded
                   AND w.is_cross_midnight IS TRUE
            ) INTO v_key_is_cross;

            v_attr_date := CASE
                WHEN v_cross_attr = 'shift_end_date' AND v_key_is_cross
                THEN v_key.work_date + 1
                ELSE v_key.work_date
            END;

            SELECT EXISTS (
                SELECT 1
                  FROM public.work_hour_entry w2
                 WHERE w2.tenant_id = v_tenant
                   AND w2.staff_id = v_key.staff_id
                   AND w2.staff_ward_id = v_key.home_ward_id
                   AND pg_catalog.btrim(w2.settlement_month) = v_key.s_month
                   AND NOT w2.is_superseded
                   AND coalesce(w2.night_allowance_eligible, false) IS TRUE
                   AND (w2.caliber IN ('actual', 'adjusted')
                        OR w2.source_kind = 'actual_attendance')
                   AND (
                       CASE
                           WHEN w2.is_cross_midnight IS TRUE
                                AND v_cross_attr = 'shift_end_date'
                                AND NOT (
                                    w2.source_kind = 'actual_attendance'
                                    AND (
                                        w2.work_date_attributed IS TRUE
                                        OR w2.idempotency_key LIKE 'att:%'
                                        OR EXISTS (
                                            SELECT 1
                                              FROM public.attendance_punch_record apr
                                             WHERE apr.tenant_id = w2.tenant_id
                                               AND apr.work_hour_entry_id = w2.id
                                        )
                                        OR pg_catalog.to_char(w2.work_date + 1, 'YYYY-MM')
                                           <> v_key.s_month
                                    )
                                )
                           THEN w2.work_date + 1
                           ELSE w2.work_date
                       END
                   ) = v_attr_date
            ) INTO v_superseded_by_higher_caliber;

            IF v_superseded_by_higher_caliber THEN
                v_delta_night := 0;
                v_delta_amount := 0;
            ELSE
                -- Resolve booked work_hour_entry amount from settled claim items (or fallback rate)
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
                               OR (nas.scope_level = 'campus'
                                   AND nas.scope_id = ANY(v_home_campuses))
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
                                       (v_home_st.winter_summer_schedule->>'enabled')::boolean,
                                       false
                                   )
                                   AND jsonb_typeof(v_home_st.summer_segments) = 'array'
                                   AND jsonb_array_length(v_home_st.summer_segments) > 0
                                   AND coalesce(
                                       v_home_st.winter_summer_schedule->>'summer_start_mmdd', ''
                                   ) ~ '^\\d{2}-\\d{2}$'
                                   AND coalesce(
                                       v_home_st.winter_summer_schedule->>'summer_end_mmdd', ''
                                   ) ~ '^\\d{2}-\\d{2}$'
                                THEN
                                    v_start_md :=
                                        split_part(
                                            v_home_st.winter_summer_schedule->>'summer_start_mmdd',
                                            '-', 1
                                        )::integer * 100
                                        + split_part(
                                            v_home_st.winter_summer_schedule->>'summer_start_mmdd',
                                            '-', 2
                                        )::integer;
                                    v_end_md :=
                                        split_part(
                                            v_home_st.winter_summer_schedule->>'summer_end_mmdd',
                                            '-', 1
                                        )::integer * 100
                                        + split_part(
                                            v_home_st.winter_summer_schedule->>'summer_end_mmdd',
                                            '-', 2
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
                            v_duty_amt := pg_catalog.round(
                                v_std_rec.unit_amount_cents::numeric * v_mult
                            )::integer;
                        END IF;
                        v_booked_whe_amount := v_booked_whe_amount + v_duty_amt;
                    END IF;
                END LOOP;

                v_total_booked_amount := v_booked_whe_amount + v_booked_delta_amount;

                IF v_delta_night < 0 THEN
                    -- Reversing settled/booked night shift(s): use exact previously booked amount!
                    IF v_desired_night = 0 THEN
                        v_delta_amount := -v_total_booked_amount;
                    ELSIF v_booked_night > 0 THEN
                        v_delta_amount := -pg_catalog.round(
                            (v_total_booked_amount::numeric * (-v_delta_night)::numeric)
                            / v_booked_night::numeric
                        )::integer;
                    ELSE
                        v_delta_amount := 0;
                    END IF;
                ELSE
                    -- Adding new night shift(s): price ONLY the newly added v_delta_night units!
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
                               OR (nas.scope_level = 'campus'
                                   AND nas.scope_id = ANY(v_home_campuses))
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
                                       (v_home_st.winter_summer_schedule->>'enabled')::boolean,
                                       false
                                   )
                                   AND jsonb_typeof(v_home_st.summer_segments) = 'array'
                                   AND jsonb_array_length(v_home_st.summer_segments) > 0
                                   AND coalesce(
                                       v_home_st.winter_summer_schedule->>'summer_start_mmdd', ''
                                   ) ~ '^\\d{2}-\\d{2}$'
                                   AND coalesce(
                                       v_home_st.winter_summer_schedule->>'summer_end_mmdd', ''
                                   ) ~ '^\\d{2}-\\d{2}$'
                                THEN
                                    v_start_md :=
                                        split_part(
                                            v_home_st.winter_summer_schedule->>'summer_start_mmdd',
                                            '-', 1
                                        )::integer * 100
                                        + split_part(
                                            v_home_st.winter_summer_schedule->>'summer_start_mmdd',
                                            '-', 2
                                        )::integer;
                                    v_end_md :=
                                        split_part(
                                            v_home_st.winter_summer_schedule->>'summer_end_mmdd',
                                            '-', 1
                                        )::integer * 100
                                        + split_part(
                                            v_home_st.winter_summer_schedule->>'summer_end_mmdd',
                                            '-', 2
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
                            v_duty_amt := pg_catalog.round(
                                v_std_rec.unit_amount_cents::numeric * v_mult
                            )::integer;
                        END IF;
                        v_desired_amount := v_desired_amount + v_duty_amt;
                    END LOOP;

                    IF v_booked_night = 0 THEN
                        v_delta_amount := v_desired_amount - v_total_booked_amount;
                    ELSIF v_desired_night > 0 THEN
                        v_delta_amount := pg_catalog.round(
                            (v_desired_amount::numeric * v_delta_night::numeric)
                            / v_desired_night::numeric
                        )::integer;
                    ELSE
                        v_delta_amount := 0;
                    END IF;
                END IF;
            END IF;
        END IF;

        IF v_delta_workload = 0
           AND v_delta_perf = 0
           AND v_delta_night = 0
           AND v_delta_amount = 0
        THEN
            IF v_desired_workload <> 0
               OR v_desired_perf <> 0
               OR v_desired_night <> 0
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

-- 3. [R5 Audit Fix 2] Update check_staff_oncall_duty_conflict to use cycle-safe recursive
--    staff_lineage (staff.previous_staff_id) instead of bare cross-ward employee_no matching.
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
    v_ev record;
    v_local_date date;
    v_shift record;
    v_result jsonb;
BEGIN
    IF v_tenant IS NULL OR p_staff_id IS NULL OR p_check_at IS NULL THEN
        RAISE EXCEPTION 'Unauthorized conflict check' USING ERRCODE = '42501';
    END IF;

    SELECT s.ward_id
      INTO v_staff_ward_id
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

    -- 2. Cross-ward published primary work shifts via verified staff_lineage (previous_staff_id)
    v_local_date := (p_check_at AT TIME ZONE 'Asia/Shanghai')::date;

    WITH RECURSIVE staff_lineage AS (
        SELECT s.id AS source_staff_id,
               s.ward_id AS source_ward_id,
               s.code AS source_staff_code
          FROM public.staff s
         WHERE s.tenant_id = v_tenant
           AND s.id = p_staff_id
        UNION
        SELECT prev.id AS source_staff_id,
               prev.ward_id AS source_ward_id,
               prev.code AS source_staff_code
          FROM staff_lineage sl
          JOIN public.staff cur
            ON cur.tenant_id = v_tenant
           AND cur.id = sl.source_staff_id
          JOIN public.staff prev
            ON prev.tenant_id = v_tenant
           AND prev.id = cur.previous_staff_id
    ),
    matched_staff AS (
        SELECT DISTINCT
               sl.source_ward_id,
               sl.source_staff_code
          FROM staff_lineage sl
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
"""

R5B_DOWN_SQL = """
-- 1. Lossy downgrade guard for 0029 compensating settlement_delta_record rows
LOCK TABLE public.settlement_delta_record IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1
          FROM public.settlement_delta_record
         WHERE original_record_kind = 'settlement_delta_record'
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0029->0028 while settlement_delta_record compensating rows exist';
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
            'attendance_punch',
            'roster_version'
        )
    );

-- 2. Restore 0023 transfer_staff_continuations (without previous_staff_id write)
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

-- 3. Restore 0024 check_staff_oncall_duty_conflict (before dropping staff.previous_staff_id)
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

-- 4. Drop staff.previous_staff_id index, FK constraint, and column
DROP INDEX IF EXISTS public.staff_tenant_previous_staff_idx;
ALTER TABLE public.staff
    DROP CONSTRAINT IF EXISTS staff_tenant_previous_staff_fkey;
ALTER TABLE public.staff
    DROP COLUMN IF EXISTS previous_staff_id;
"""


def _restore_0028_r4b_functions() -> None:
    import importlib  # noqa: PLC0415

    mod_0028 = importlib.import_module(
        "nsched_api.migrations.versions.0028_codex_audit_r4_final_closure"
    )
    op.execute(mod_0028.R4B_FUNCTIONS_UP)


def upgrade() -> None:
    op.execute(R5B_SCHEMA_AND_BACKFILL_UP)
    op.execute(FUNCTIONS_UP)
    op.execute(R5B_FUNCTIONS_UP)


def downgrade() -> None:
    op.execute(R5B_DOWN_SQL)
    op.execute(FUNCTIONS_DOWN_0028)
    _restore_0028_r4b_functions()
