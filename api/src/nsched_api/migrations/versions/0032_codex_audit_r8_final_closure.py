"""Codex Round-8 final closure (R8-B): third-ward night preservation in published night
audits, NULL-granted_by read-only restoration, frozen on-duty state + 3-day multi-segment
lookback in check_staff_oncall_duty_conflict, pre-upgrade 0030 same-price swap backfill from
latest published roster_version, cross-month reattribution dual entries (billed_state PK
includes original_month), effective payable amount uniqueness (summer/holiday multipliers),
and honest 0032->0031 lossy-downgrade guards.

Preserves migrations 0023-0031 untouched and closes all R8-B database-layer defects:
1. [P0-3 SQL] Recreates `public.published_external_night_audit(uuid, date, date)` and
   `public.published_support_staff_night_audit(uuid, date, date)` (exact signatures,
   `SECURITY DEFINER`, `SET search_path = pg_catalog, public`, and `nsched_app` ACLs) to
   deduplicate ONLY proven cross-ward mirrors matching `(staff, work_date, slot,
   eff_service_scope_id, shift_code, night_status, norm_segs)` when `norm_segs IS NOT NULL`,
   preserving independent third-ward shifts (`wc != wb`), mismatched segments, and missing segments.
2. [P1-3a] Restores `access_mode = coalesce(v_audit_mode, 'read')` on corroborated
   `granted_by IS NULL` `0028`-copied `dept_head_nurse` `org_assignment` rows that `0031` preserved
   with elevated `'write'` access.
3. [P1-3b] Updates `public.check_staff_oncall_duty_conflict(uuid, timestamptz, uuid)` to prefer
   frozen on-duty evidence (`item_state`, `solve_input.shift_types`, non-empty `item_segments` /
   `item_paid_minutes > 0`) over live `shift_type.state` AND widens Step 2 lookback to 3 days
   (`v_local_date - 3`) for `day_offset >= 1` multi-segment shifts extending to `work_date + 2`.
4. [P1-4] Refreshes `public.external_support_billed_state` from the latest actually-published
   `roster_version` (`schedule_period.published_version`) so pre-upgrade (`0030`) zero-delta
   same-price swaps (`E(¥80) -> N(¥80)`) are recorded with `had_zero_delta_transition = true`.
5. [P1-5] Alters `public.external_support_billed_state` PK to include `original_month` and scopes
   all lookups/upserts in `public.sync_external_support_published_hours` by `original_month` so
   cross-month reattribution (e.g. Aug 31 `2026-08` -> `2026-09`) emits both reversal and addition.
6. [P1-6] Applies `summer_multiplier` + `holiday_multiplier` effective payable amount uniqueness in
   `0032` (removing any unverified mutable `ext_plan_0031_adj` guess and emitting idempotent
   `ext_plan_0032_adj:<orig_id>` only when effective payable amount is strictly unique).
7. [Downgrade Guard] Refuses lossy `0032 -> 0031` downgrade when `ext_plan_0032_adj:%` rows or
   multi-`original_month` rows for the same 6-tuple exist in `external_support_billed_state`.

Revision ID: 0032
Revises: 0031
"""

from __future__ import annotations

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

SCHEMA_UP = """
-- [P1-5] Include original_month in public.external_support_billed_state primary key so
-- cross-month reattribution (e.g., Aug 31 2026-08 -> 2026-09) can maintain distinct entries.
DO $$
DECLARE
    v_pk_name text;
BEGIN
    SELECT con.conname
      INTO v_pk_name
      FROM pg_catalog.pg_constraint con
      JOIN pg_catalog.pg_class rel ON rel.oid = con.conrelid
      JOIN pg_catalog.pg_namespace nsp ON nsp.oid = rel.relnamespace
     WHERE nsp.nspname = 'public'
       AND rel.relname = 'external_support_billed_state'
       AND con.contype = 'p'
     LIMIT 1;
    IF v_pk_name IS NOT NULL THEN
        EXECUTE format(
            'ALTER TABLE public.external_support_billed_state DROP CONSTRAINT %I',
            v_pk_name
        );
    END IF;
    ALTER TABLE public.external_support_billed_state
        ADD CONSTRAINT external_support_billed_state_pkey PRIMARY KEY (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id,
            work_date, original_month
        );
END $$;
"""

R8B_DATA_FIX_SQL = """
-- 1. [P1-3a] Downgrade corroborated granted_by IS NULL 0028-copied dept_head_nurse org_assignment
--    rows that 0031 preserved (home link or org_assignment audit) from elevated 'write' back to
--    coalesce(v_audit_mode, 'read').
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
           AND oa.granted_by IS NULL
           AND oa.access_mode = 'write'
           AND substring(oa.id::text FROM 15 FOR 1) = '4'
           AND EXISTS (
               SELECT 1
                 FROM public.user_org_scope sd
                WHERE sd.tenant_id = oa.tenant_id
                  AND sd.user_id = oa.user_id
                  AND sd.scope_level = 'department'
                  AND sd.scope_id = oa.scope_id
                  AND sd.grant_kind = 'specialist_delegation'
                  AND (
                      (sd.granted_by IS NULL AND sd.granted_at = oa.granted_at)
                      OR (
                          sd.granted_at > oa.granted_at
                          AND EXISTS (
                              SELECT 1
                                FROM public.audit_event ae
                               WHERE ae.tenant_id = oa.tenant_id
                                 AND ae.action = 'specialist.grant'
                                 AND (
                                     (
                                         ae.target_type = 'user'
                                         AND ae.target_id = oa.user_id::text
                                         AND coalesce(ae.detail->'grant_ids', '[]'::jsonb)
                                             ? sd.id::text
                                     )
                                     OR ae.target_id = sd.id::text
                                 )
                          )
                      )
                  )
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
               CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
                   CASE
                       WHEN pg_catalog.jsonb_typeof(ae.detail->'scopes') = 'array'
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

        IF v_has_home_link OR v_audit_mode IS NOT NULL THEN
            v_restored_mode := coalesce(v_audit_mode, 'read');
            IF v_restored_mode <> 'write' THEN
                UPDATE public.user_org_scope
                   SET access_mode = v_restored_mode
                 WHERE id = v_rec.oa_id
                   AND tenant_id = v_rec.tenant_id;
            END IF;
        END IF;
    END LOOP;
END $$;

-- 2. [P1-4 + P1-5] Refresh/backfill public.external_support_billed_state scoped by original_month,
--    including pre-upgrade (0030) zero-delta same-price swaps from the latest actually-published
--    roster_version (schedule_period.published_version).
DO $$
DECLARE
    v_k record;
    v_whe_workload integer;
    v_whe_perf integer;
    v_whe_night integer;
    v_whe_ver integer;
    v_whe_codes text[];
    v_delta_workload integer;
    v_delta_perf integer;
    v_delta_night integer;
    v_delta_ver integer;
    v_last_orig_id uuid;
    v_last_kind text;
    v_last_ver integer;
    v_last_rv_id uuid;
    v_staff_code text;
    v_eff_ver integer;
    v_eff_workload integer;
    v_eff_perf integer;
    v_eff_night integer;
    v_eff_codes text[];
    v_key_prefix text;
    v_pub_ver integer;
    v_pub_rv_id uuid;
    v_host_settled boolean;
    v_home_dept_id uuid;
    v_home_campuses uuid[];
    v_cross_attr text;
    v_overridable text[];
    v_rule_row record;
    v_pub_night integer;
    v_pub_codes text[];
    v_zero_delta_swap boolean;
BEGIN
    FOR v_k IN
        SELECT DISTINCT
               tenant_id,
               home_ward_id,
               staff_id,
               source_ward_id,
               source_period_id,
               work_date,
               original_month
          FROM (
              SELECT w.tenant_id,
                     w.staff_ward_id AS home_ward_id,
                     w.staff_id,
                     w.ward_id AS source_ward_id,
                     w.source_entity_id::uuid AS source_period_id,
                     w.work_date,
                     pg_catalog.btrim(w.settlement_month) AS original_month
                FROM public.work_hour_entry w
               WHERE w.ward_id <> w.staff_ward_id
                 AND w.caliber = 'plan'
                 AND w.source_kind = 'published_plan'
                 AND NOT w.is_superseded
                 AND w.source_entity_id
                     ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
              UNION
              SELECT d.tenant_id,
                     d.ward_id AS home_ward_id,
                     d.staff_id,
                     split_part(d.correction_key, ':', 2)::uuid AS source_ward_id,
                     split_part(d.correction_key, ':', 3)::uuid AS source_period_id,
                     split_part(d.correction_key, ':', 5)::date AS work_date,
                     pg_catalog.btrim(d.original_month) AS original_month
                FROM public.settlement_delta_record d
               WHERE d.original_record_kind IN ('work_hour_entry', 'roster_version')
                 AND d.correction_key LIKE 'ext_plan:%'
                 AND split_part(d.correction_key, ':', 2)
                     ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                 AND split_part(d.correction_key, ':', 3)
                     ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                 AND split_part(d.correction_key, ':', 5) ~ '^\\d{4}-\\d{2}-\\d{2}$'
              UNION
              SELECT bs.tenant_id,
                     bs.home_ward_id,
                     bs.staff_id,
                     bs.source_ward_id,
                     bs.source_period_id,
                     bs.work_date,
                     pg_catalog.btrim(bs.original_month) AS original_month
                FROM public.external_support_billed_state bs
          ) src
    LOOP
        v_key_prefix := 'ext_plan:'
                        || v_k.source_ward_id::text || ':'
                        || v_k.source_period_id::text || ':'
                        || v_k.staff_id::text || ':'
                        || pg_catalog.to_char(v_k.work_date, 'YYYY-MM-DD') || ':'
                        || v_k.original_month || ':';

        SELECT coalesce(sum(coalesce(w.workload_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(w.performance_minutes, 0)), 0)::integer,
               coalesce(sum(CASE WHEN coalesce(w.night_allowance_eligible, false)
                                 THEN 1 ELSE 0 END), 0)::integer,
               coalesce(max(w.source_version), 0)::integer,
               coalesce(
                   pg_catalog.array_agg(
                       coalesce(w.shift_code, '')
                       ORDER BY coalesce(w.shift_code, '')
                   ) FILTER (WHERE coalesce(w.night_allowance_eligible, false)),
                   '{}'::text[]
               )
          INTO v_whe_workload, v_whe_perf, v_whe_night, v_whe_ver, v_whe_codes
          FROM public.work_hour_entry w
         WHERE w.tenant_id = v_k.tenant_id
           AND w.ward_id = v_k.source_ward_id
           AND w.staff_id = v_k.staff_id
           AND w.staff_ward_id = v_k.home_ward_id
           AND w.work_date = v_k.work_date
           AND pg_catalog.btrim(w.settlement_month) = v_k.original_month
           AND w.caliber = 'plan'
           AND w.source_kind = 'published_plan'
           AND w.source_entity_id = v_k.source_period_id::text
           AND NOT w.is_superseded;

        SELECT coalesce(sum(coalesce(d.delta_workload_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_performance_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(d.delta_night_count, 0)), 0)::integer,
               coalesce(
                   max(
                       CASE
                           WHEN split_part(d.correction_key, ':', 7) ~ '^v\\d+$'
                           THEN substring(split_part(d.correction_key, ':', 7) FROM 2)::integer
                           ELSE 0
                       END
                   ),
                   0
               )::integer
          INTO v_delta_workload, v_delta_perf, v_delta_night, v_delta_ver
          FROM public.settlement_delta_record d
         WHERE d.tenant_id = v_k.tenant_id
           AND d.ward_id = v_k.home_ward_id
           AND d.staff_id = v_k.staff_id
           AND pg_catalog.btrim(d.original_month) = v_k.original_month
           AND d.original_record_kind IN ('work_hour_entry', 'roster_version')
           AND d.correction_key LIKE (v_key_prefix || 'v%');

        v_eff_ver := GREATEST(coalesce(v_whe_ver, 0), coalesce(v_delta_ver, 0), 1);
        v_eff_workload := coalesce(v_whe_workload, 0) + coalesce(v_delta_workload, 0);
        v_eff_perf := coalesce(v_whe_perf, 0) + coalesce(v_delta_perf, 0);
        v_eff_night := coalesce(v_whe_night, 0) + coalesce(v_delta_night, 0);
        v_zero_delta_swap := false;

        SELECT s.code
          INTO v_staff_code
          FROM public.staff s
         WHERE s.tenant_id = v_k.tenant_id
           AND s.ward_id = v_k.home_ward_id
           AND s.id = v_k.staff_id;

        IF v_eff_night <= 0 THEN
            v_eff_codes := '{}'::text[];
        ELSE
            v_last_orig_id := NULL;
            v_last_kind := NULL;
            v_last_ver := NULL;
            SELECT d.original_record_id,
                   d.original_record_kind,
                   CASE
                       WHEN split_part(d.correction_key, ':', 7) ~ '^v\\d+$'
                       THEN substring(split_part(d.correction_key, ':', 7) FROM 2)::integer
                       ELSE NULL
                   END
              INTO v_last_orig_id, v_last_kind, v_last_ver
              FROM public.settlement_delta_record d
             WHERE d.tenant_id = v_k.tenant_id
               AND d.ward_id = v_k.home_ward_id
               AND d.staff_id = v_k.staff_id
               AND pg_catalog.btrim(d.original_month) = v_k.original_month
               AND d.original_record_kind IN ('work_hour_entry', 'roster_version')
               AND d.correction_key LIKE (v_key_prefix || 'v%')
             ORDER BY
               CASE
                   WHEN split_part(d.correction_key, ':', 7) ~ '^v\\d+$'
                   THEN substring(split_part(d.correction_key, ':', 7) FROM 2)::integer
                   ELSE 0
               END DESC,
               d.created_at DESC,
               d.id DESC
             LIMIT 1;

            v_eff_codes := v_whe_codes;
            IF v_last_orig_id IS NOT NULL THEN
                v_last_rv_id := NULL;
                SELECT rv.id
                  INTO v_last_rv_id
                  FROM public.roster_version rv
                 WHERE rv.tenant_id = v_k.tenant_id
                   AND rv.ward_id = v_k.source_ward_id
                   AND rv.period_id = v_k.source_period_id
                   AND (
                       (v_last_kind = 'roster_version' AND rv.id = v_last_orig_id)
                       OR (v_last_ver IS NOT NULL AND rv.version = v_last_ver)
                   )
                 ORDER BY (v_last_kind = 'roster_version' AND rv.id = v_last_orig_id) DESC,
                          rv.version DESC
                 LIMIT 1;

                IF v_last_rv_id IS NOT NULL THEN
                    SELECT coalesce(
                               pg_catalog.array_agg(
                                   coalesce(a->>'shift_code', '')
                                   ORDER BY coalesce(a->>'shift_code', '')
                               ),
                               '{}'::text[]
                           )
                      INTO v_eff_codes
                      FROM public.roster_version rv
                     CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
                         coalesce(rv.assignments, '[]'::jsonb)
                     ) AS a
                     WHERE rv.tenant_id = v_k.tenant_id
                       AND rv.id = v_last_rv_id
                       AND coalesce((a->>'is_external_support')::boolean, false) IS TRUE
                       AND (a->>'date')::date = v_k.work_date
                       AND coalesce(nullif(a->>'slot', ''), 'primary') = 'primary'
                       AND (
                           (nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                            AND (a->>'staff_id')::uuid = v_k.staff_id)
                           OR (
                               nullif(coalesce(a->>'staff_id', ''), '') IS NULL
                               AND (a->>'home_ward_id') = v_k.home_ward_id::text
                               AND v_staff_code IS NOT NULL
                               AND (a->>'staff') = v_staff_code
                           )
                       )
                       AND (
                           EXISTS (
                               SELECT 1
                                 FROM public.shift_type st_chk
                                WHERE st_chk.tenant_id = v_k.tenant_id
                                  AND st_chk.ward_id = v_k.source_ward_id
                                  AND st_chk.code = coalesce(a->>'shift_code', '')
                                  AND st_chk.state = 'work'
                                  AND st_chk.night_allowance_eligible IS TRUE
                           )
                           OR (
                               NOT EXISTS (
                                   SELECT 1
                                     FROM public.shift_type st_any
                                    WHERE st_any.tenant_id = v_k.tenant_id
                                      AND st_any.ward_id = v_k.source_ward_id
                                      AND st_any.code = coalesce(a->>'shift_code', '')
                               )
                               AND coalesce((a->>'is_night')::boolean, false) IS TRUE
                           )
                       );
                END IF;
            END IF;
        END IF;

        -- [P1-4] Check the LATEST actually-published roster_version (sp.published_version)
        -- to capture any pre-upgrade (0030) zero-delta same-price swap (e.g. E80 -> N80)!
        v_pub_ver := NULL;
        v_pub_rv_id := NULL;
        SELECT sp.published_version, rv.id
          INTO v_pub_ver, v_pub_rv_id
          FROM public.schedule_period sp
          JOIN public.roster_version rv
            ON rv.tenant_id = sp.tenant_id
           AND rv.ward_id = sp.ward_id
           AND rv.period_id = sp.id
           AND rv.version = sp.published_version
         WHERE sp.tenant_id = v_k.tenant_id
           AND sp.ward_id = v_k.source_ward_id
           AND sp.id = v_k.source_period_id
           AND sp.published_version IS NOT NULL;

        IF v_pub_rv_id IS NOT NULL AND v_pub_ver > v_eff_ver THEN
            SELECT EXISTS (
                SELECT 1
                  FROM public.night_allowance_claim c
                 WHERE c.tenant_id = v_k.tenant_id
                   AND c.ward_id = v_k.source_ward_id
                   AND pg_catalog.btrim(c.settlement_month) = v_k.original_month
                   AND c.status = 'settled'
            ) INTO v_host_settled;

            IF NOT v_host_settled THEN
                -- Resolve Home Ward A cross_midnight_attribution so attributed month matches
                SELECT w.department_id
                  INTO v_home_dept_id
                  FROM public.ward w
                 WHERE w.tenant_id = v_k.tenant_id
                   AND w.id = v_k.home_ward_id;

                SELECT coalesce(pg_catalog.array_agg(DISTINCT cid ORDER BY cid), '{}'::uuid[])
                  INTO v_home_campuses
                  FROM (
                      SELECT dep.campus_id AS cid
                        FROM public.department dep
                       WHERE dep.tenant_id = v_k.tenant_id
                         AND dep.id = v_home_dept_id
                         AND dep.campus_id IS NOT NULL
                      UNION
                      SELECT ws.site_id AS cid
                        FROM public.ward_site ws
                       WHERE ws.tenant_id = v_k.tenant_id
                         AND ws.ward_id = v_k.home_ward_id
                  ) cids;

                v_cross_attr := 'shift_start_date';
                v_overridable := '{}'::text[];
                FOR v_rule_row IN
                    SELECT r.scope_level,
                           r.cross_midnight_attribution,
                           r.ward_overridable_keys
                      FROM public.hours_comp_rule_config r
                     WHERE r.tenant_id = v_k.tenant_id
                       AND (
                           (r.scope_level = 'tenant' AND r.scope_id = v_k.tenant_id)
                           OR (r.scope_level = 'campus' AND r.scope_id = ANY(v_home_campuses))
                           OR (v_home_dept_id IS NOT NULL
                               AND r.scope_level = 'department'
                               AND r.scope_id = v_home_dept_id)
                           OR (r.scope_level = 'ward' AND r.scope_id = v_k.home_ward_id)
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
                        v_cross_attr := coalesce(
                            nullif(v_rule_row.cross_midnight_attribution, ''),
                            'shift_start_date'
                        );
                        v_overridable := coalesce(v_rule_row.ward_overridable_keys, '{}'::text[]);
                    ELSIF coalesce(cardinality(v_overridable), 0) = 0
                          OR 'cross_midnight_attribution' = ANY(v_overridable)
                    THEN
                        v_cross_attr := coalesce(
                            nullif(v_rule_row.cross_midnight_attribution, ''),
                            v_cross_attr
                        );
                    END IF;
                END LOOP;

                SELECT count(*)::integer,
                       coalesce(
                           pg_catalog.array_agg(
                               shift_code ORDER BY shift_code
                           ),
                           '{}'::text[]
                       )
                  INTO v_pub_night, v_pub_codes
                  FROM (
                      SELECT coalesce(a->>'shift_code', '') AS shift_code,
                             CASE
                                 WHEN v_cross_attr = 'shift_end_date'
                                      AND EXISTS (
                                          SELECT 1
                                            FROM pg_catalog.jsonb_array_elements(
                                                CASE
                                                    WHEN pg_catalog.jsonb_typeof(a->'segments')
                                                         = 'array'
                                                         AND pg_catalog.jsonb_array_length(
                                                             a->'segments'
                                                         ) > 0
                                                    THEN a->'segments'
                                                    WHEN st_m.segments IS NOT NULL
                                                         AND pg_catalog.jsonb_typeof(
                                                             st_m.segments
                                                         ) = 'array'
                                                    THEN st_m.segments
                                                    ELSE '[]'::jsonb
                                                END
                                            ) AS seg
                                           WHERE nullif(seg->>'start', '') IS NOT NULL
                                             AND nullif(seg->>'end', '') IS NOT NULL
                                             AND (
                                                 (seg->>'end') <= (seg->>'start')
                                                 OR coalesce((seg->>'day_offset')::integer, 0) > 0
                                             )
                                      )
                                 THEN pg_catalog.to_char(v_k.work_date + 1, 'YYYY-MM')
                                 ELSE pg_catalog.to_char(v_k.work_date, 'YYYY-MM')
                             END AS attr_month
                        FROM public.roster_version rv
                       CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
                           coalesce(rv.assignments, '[]'::jsonb)
                       ) AS a
                        LEFT JOIN LATERAL (
                            SELECT st_in.state, st_in.night_allowance_eligible, st_in.segments
                              FROM public.shift_type st_in
                             WHERE st_in.tenant_id = v_k.tenant_id
                               AND st_in.ward_id = v_k.source_ward_id
                               AND st_in.code = coalesce(a->>'shift_code', '')
                             ORDER BY (st_in.archived_at IS NULL) DESC, st_in.version DESC
                             LIMIT 1
                        ) st_m ON true
                       WHERE rv.tenant_id = v_k.tenant_id
                         AND rv.id = v_pub_rv_id
                         AND coalesce((a->>'is_external_support')::boolean, false) IS TRUE
                         AND (a->>'date')::date = v_k.work_date
                         AND coalesce(nullif(a->>'slot', ''), 'primary') = 'primary'
                         AND (
                             (nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                              AND (a->>'staff_id')::uuid = v_k.staff_id)
                             OR (
                                 nullif(coalesce(a->>'staff_id', ''), '') IS NULL
                                 AND (a->>'home_ward_id') = v_k.home_ward_id::text
                                 AND v_staff_code IS NOT NULL
                                 AND (a->>'staff') = v_staff_code
                             )
                         )
                         AND (
                             (st_m.state = 'work' AND st_m.night_allowance_eligible IS TRUE)
                             OR (
                                 st_m.state IS NULL
                                 AND coalesce((a->>'is_night')::boolean, false) IS TRUE
                             )
                         )
                  ) pub_nights
                 WHERE pub_nights.attr_month = v_k.original_month;

                IF v_pub_night = v_eff_night THEN
                    IF v_eff_night > 0 AND v_pub_codes IS DISTINCT FROM v_eff_codes THEN
                        v_zero_delta_swap := true;
                        v_eff_codes := v_pub_codes;
                    END IF;
                    v_eff_ver := v_pub_ver;
                END IF;
            END IF;
        END IF;

        INSERT INTO public.external_support_billed_state (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, work_date,
            original_month, effective_source_version, effective_shift_code, effective_is_night,
            effective_workload_minutes, effective_performance_minutes, had_zero_delta_transition,
            updated_at
        ) VALUES (
            v_k.tenant_id,
            v_k.home_ward_id,
            v_k.staff_id,
            v_k.source_ward_id,
            v_k.source_period_id,
            v_k.work_date,
            v_k.original_month,
            v_eff_ver,
            CASE
                WHEN v_eff_night > 0 THEN pg_catalog.array_to_string(v_eff_codes, ',')
                ELSE ''
            END,
            (v_eff_night > 0),
            v_eff_workload,
            v_eff_perf,
            v_zero_delta_swap,
            now()
        )
        ON CONFLICT (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id,
            work_date, original_month
        ) DO UPDATE SET
            effective_source_version = EXCLUDED.effective_source_version,
            effective_shift_code = EXCLUDED.effective_shift_code,
            effective_is_night = EXCLUDED.effective_is_night,
            effective_workload_minutes = EXCLUDED.effective_workload_minutes,
            effective_performance_minutes = EXCLUDED.effective_performance_minutes,
            had_zero_delta_transition = (
                public.external_support_billed_state.had_zero_delta_transition
                OR EXCLUDED.had_zero_delta_transition
            ),
            updated_at = now()
         WHERE public.external_support_billed_state.effective_source_version
               < EXCLUDED.effective_source_version
            OR (
                public.external_support_billed_state.effective_source_version
                    = EXCLUDED.effective_source_version
                AND EXCLUDED.had_zero_delta_transition IS TRUE
                AND public.external_support_billed_state.had_zero_delta_transition IS FALSE
            );
    END LOOP;
END $$;

-- 3. [P1-6] Effective payable amount uniqueness (with summer_multiplier & holiday_multiplier)
--    for still-uncompensated 0027/0029 deltas:
--    - Removes any unverified mutable ext_plan_0031_adj row that 0031 wrongly guessed by comparing
--      bare unit_amount_cents without multipliers when effective payable amounts are not unique.
--    - Emits ONE idempotent ext_plan_0032_adj:<orig_id> row when effective payable amount IS
--      strictly unique (or proven by published provenance) and remaining diff <> 0.
DO $$
DECLARE
    v_d record;
    v_host_ward_id uuid;
    v_period_id uuid;
    v_work_date date;
    v_pub_ver integer;
    v_staff_code text;
    v_shift_code text;
    v_settled_item_cents integer;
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
    v_cand_code record;
    v_cand_amt integer;
    v_seen_rates integer[];
    v_orig_claim_status text;
    v_target_month_settled boolean;
    v_d_mutable boolean;
    v_expected_cents integer;
    v_existing_adj_cents integer;
    v_diff_cents integer;
    v_adj_key text;
    v_target_date date;
    v_target_month text;
    v_iter integer;
    v_draft_claim_id uuid;
    v_draft_base_cents bigint;
    v_new_delta_sum bigint;
    v_init_status text;
    v_comp_id uuid;
    v_bad_adj record;
    v_bad_claim_status text;
    v_bad_target_settled boolean;
    v_bad_claim_base bigint;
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
               d.delta_amount_cents,
               d.status,
               d.created_by
          FROM public.settlement_delta_record d
         WHERE d.correction_key LIKE 'ext_plan:%'
           AND d.original_record_kind = 'work_hour_entry'
           AND d.delta_night_count <> 0
           AND d.delta_amount_cents <> 0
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

        v_orig_claim_status := NULL;
        IF v_d.target_claim_id IS NOT NULL THEN
            SELECT c.status
              INTO v_orig_claim_status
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
        v_d_mutable := (
            NOT v_target_month_settled
            AND (
                v_d.status = 'pending'
                OR (
                    v_d.status = 'included_in_claim'
                    AND v_orig_claim_status IN ('draft', 'rejected')
                )
            )
        );
        IF v_d_mutable THEN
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

        -- Strictly published / settled provenance resolution
        v_shift_code := NULL;
        v_settled_item_cents := NULL;
        SELECT nci.shift_code, nci.amount_cents
          INTO v_shift_code, v_settled_item_cents
          FROM public.night_allowance_claim c
          JOIN public.night_allowance_claim_item nci
            ON nci.tenant_id = c.tenant_id
           AND nci.claim_id = c.id
          JOIN public.work_hour_entry w
            ON w.tenant_id = nci.tenant_id
           AND w.id = nci.work_hour_entry_id
         WHERE c.tenant_id = v_d.tenant_id
           AND c.ward_id = v_d.ward_id
           AND pg_catalog.btrim(c.settlement_month) = v_d.orig_month
           AND c.status = 'settled'
           AND w.ward_id = v_host_ward_id
           AND w.staff_id = v_d.staff_id
           AND w.staff_ward_id = v_d.ward_id
           AND w.work_date = v_work_date
           AND w.source_kind = 'published_plan'
           AND w.source_entity_id = v_period_id::text
           AND nullif(coalesce(nci.shift_code, ''), '') IS NOT NULL
         ORDER BY nci.created_at DESC, nci.id DESC
         LIMIT 1;

        IF v_shift_code IS NULL THEN
            SELECT a->>'shift_code'
              INTO v_shift_code
              FROM public.roster_version rv
             CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
                 coalesce(rv.assignments, '[]'::jsonb)
             ) AS a
             WHERE rv.tenant_id = v_d.tenant_id
               AND rv.ward_id = v_host_ward_id
               AND rv.period_id = v_period_id
               AND rv.version <= v_pub_ver
               AND (
                   EXISTS (
                       SELECT 1
                         FROM public.roster_publication rp
                        WHERE rp.tenant_id = rv.tenant_id
                          AND rp.ward_id = rv.ward_id
                          AND rp.period_id = rv.period_id
                          AND rp.version = rv.version
                   )
                   OR EXISTS (
                       SELECT 1
                         FROM public.schedule_period sp
                        WHERE sp.tenant_id = rv.tenant_id
                          AND sp.ward_id = rv.ward_id
                          AND sp.id = rv.period_id
                          AND sp.published_version = rv.version
                   )
                   OR EXISTS (
                       SELECT 1
                         FROM public.audit_event ae
                        WHERE ae.tenant_id = rv.tenant_id
                          AND ae.action = 'roster.publish'
                          AND ae.target_type = 'roster_version'
                          AND ae.target_id = (rv.period_id::text || ':' || rv.version::text)
                   )
               )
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
        END IF;

        IF v_shift_code IS NULL THEN
            SELECT w.shift_code
              INTO v_shift_code
              FROM public.work_hour_entry w
             WHERE w.tenant_id = v_d.tenant_id
               AND w.ward_id = v_host_ward_id
               AND w.staff_id = v_d.staff_id
               AND w.staff_ward_id = v_d.ward_id
               AND w.work_date = v_work_date
               AND w.source_kind = 'published_plan'
               AND w.source_entity_id = v_period_id::text
               AND w.night_allowance_eligible IS TRUE
               AND nullif(coalesce(w.shift_code, ''), '') IS NOT NULL
             ORDER BY (NOT w.is_superseded) DESC, w.source_version DESC, w.created_at DESC
             LIMIT 1;
        END IF;

        -- Only rows without published provenance could have been mis-handled by 0031 bare rate
        IF v_settled_item_cents IS NOT NULL OR v_shift_code IS NOT NULL THEN
            CONTINUE;
        END IF;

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

        -- Compute effective payable amount on v_work_date (with summer & holiday multipliers!)
        v_seen_rates := '{}'::integer[];
        FOR v_cand_code IN
            SELECT DISTINCT code
              FROM (
                  SELECT st_h.code
                    FROM public.shift_type st_h
                   WHERE st_h.tenant_id = v_d.tenant_id
                     AND st_h.ward_id = v_d.ward_id
                     AND st_h.archived_at IS NULL
                     AND (st_h.night_allowance_eligible IS TRUE OR st_h.is_night IS TRUE)
                  UNION
                  SELECT nas.shift_code AS code
                    FROM public.night_allowance_standard nas
                   WHERE nas.tenant_id = v_d.tenant_id
                     AND nas.active IS TRUE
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
              ) cand_codes
        LOOP
            v_cand_amt := 0;
            SELECT nas.unit_amount_cents, nas.summer_multiplier, nas.holiday_multiplier
              INTO v_std_rec
              FROM public.night_allowance_standard nas
             WHERE nas.tenant_id = v_d.tenant_id
               AND nas.active IS TRUE
               AND nas.shift_code = v_cand_code.code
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
                SELECT st_h.tags, st_h.winter_summer_schedule,
                       st_h.summer_segments, st_h.segments
                  INTO v_home_st
                  FROM public.shift_type st_h
                 WHERE st_h.tenant_id = v_d.tenant_id
                   AND st_h.ward_id = v_d.ward_id
                   AND st_h.code = v_cand_code.code
                 ORDER BY (st_h.archived_at IS NULL) DESC, st_h.version DESC
                 LIMIT 1;
                IF FOUND THEN
                    v_is_summer := false;
                    IF v_ws_enabled
                       AND pg_catalog.jsonb_typeof(v_home_st.winter_summer_schedule) = 'object'
                       AND coalesce(
                           (v_home_st.winter_summer_schedule->>'enabled')::boolean, false
                       )
                       AND pg_catalog.jsonb_typeof(v_home_st.summer_segments) = 'array'
                       AND pg_catalog.jsonb_array_length(v_home_st.summer_segments) > 0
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
                v_cand_amt := pg_catalog.round(
                    v_std_rec.unit_amount_cents::numeric * v_mult
                )::integer;
            END IF;
            IF NOT (v_cand_amt = ANY(v_seen_rates)) THEN
                v_seen_rates := pg_catalog.array_append(v_seen_rates, v_cand_amt);
            END IF;
        END LOOP;

        IF coalesce(cardinality(v_seen_rates), 0) <> 1 OR v_seen_rates[1] <= 0 THEN
            -- Ambiguous effective payable amount -> remove any unverified mutable 0031 guess
            -- so upgrade_preflight blocks honestly!
            FOR v_bad_adj IN
                SELECT adj.id, adj.target_claim_id, pg_catalog.btrim(adj.target_month) AS adj_tgt,
                       adj.status
                  FROM public.settlement_delta_record adj
                 WHERE adj.tenant_id = v_d.tenant_id
                   AND adj.ward_id = v_d.ward_id
                   AND adj.original_record_id = v_d.id
                   AND adj.original_record_kind = 'settlement_delta_record'
                   AND adj.correction_key = ('ext_plan_0031_adj:' || v_d.id::text)
            LOOP
                v_bad_claim_status := NULL;
                v_bad_claim_base := 0;
                IF v_bad_adj.target_claim_id IS NOT NULL THEN
                    SELECT c.status, c.total_base_amount_cents
                      INTO v_bad_claim_status, v_bad_claim_base
                      FROM public.night_allowance_claim c
                     WHERE c.tenant_id = v_d.tenant_id
                       AND c.id = v_bad_adj.target_claim_id;
                END IF;
                SELECT EXISTS (
                    SELECT 1
                      FROM public.night_allowance_claim c
                     WHERE c.tenant_id = v_d.tenant_id
                       AND c.ward_id = v_d.ward_id
                       AND c.settlement_month = v_bad_adj.adj_tgt
                       AND c.status = 'settled'
                ) INTO v_bad_target_settled;

                IF NOT v_bad_target_settled
                   AND (
                       v_bad_adj.status = 'pending'
                       OR (
                           v_bad_adj.status = 'included_in_claim'
                           AND v_bad_claim_status IN ('draft', 'rejected')
                       )
                   )
                THEN
                    DELETE FROM public.settlement_delta_record
                     WHERE id = v_bad_adj.id
                       AND tenant_id = v_d.tenant_id;
                    IF v_bad_adj.target_claim_id IS NOT NULL THEN
                        SELECT coalesce(sum(dr.delta_amount_cents), 0)::bigint
                          INTO v_new_delta_sum
                          FROM public.settlement_delta_record dr
                         WHERE dr.tenant_id = v_d.tenant_id
                           AND dr.target_claim_id = v_bad_adj.target_claim_id;
                        UPDATE public.night_allowance_claim
                           SET total_delta_amount_cents = v_new_delta_sum,
                               total_payable_amount_cents = v_bad_claim_base + v_new_delta_sum,
                               version = version + 1,
                               updated_at = now()
                         WHERE id = v_bad_adj.target_claim_id
                           AND tenant_id = v_d.tenant_id;
                    END IF;
                END IF;
            END LOOP;
            CONTINUE;
        END IF;

        -- Strictly 1 unique effective payable amount WITH multipliers!
        v_unit_amt := v_seen_rates[1];
        v_adj_key := 'ext_plan_0032_adj:' || v_d.id::text;
        IF EXISTS (
            SELECT 1
              FROM public.settlement_delta_record adj
             WHERE adj.tenant_id = v_d.tenant_id
               AND adj.ward_id = v_d.ward_id
               AND adj.correction_key = v_adj_key
        ) THEN
            CONTINUE;
        END IF;

        v_expected_cents := v_d.delta_night_count * v_unit_amt;
        SELECT coalesce(sum(adj.delta_amount_cents), 0)::integer
          INTO v_existing_adj_cents
          FROM public.settlement_delta_record adj
         WHERE adj.tenant_id = v_d.tenant_id
           AND adj.ward_id = v_d.ward_id
           AND adj.original_record_id = v_d.id
           AND adj.original_record_kind = 'settlement_delta_record'
           AND (
               adj.correction_key LIKE 'ext_plan_0030_adj:%'
               OR adj.correction_key LIKE 'ext_plan_0031_adj:%'
               OR adj.correction_key LIKE 'ext_plan_0032_adj:%'
           );

        v_diff_cents := v_expected_cents - (v_d.delta_amount_cents + v_existing_adj_cents);
        IF v_diff_cents = 0 THEN
            CONTINUE;
        END IF;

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
                    'No unsettled month available within 36 months for 0032 delta compensation';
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
            v_adj_key,
            'night_allowance',
            0,
            0,
            0,
            v_diff_cents,
            '0032 已结算历史外援夜班差额按实际系数单价纠偏（原差额月 '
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
    END LOOP;
END $$;
"""

FUNCTIONS_UP = """
-- 1. [P0-3 SQL] published_external_night_audit: deduplicate ONLY proven cross-ward mirrors
--    sharing (staff_code, work_date, slot, eff_service_scope_id, shift_code, night_status,
--    non-empty norm_segs); preserve independent third-ward shifts, mismatched/missing segments.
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
                   WHEN pg_catalog.jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
               CASE
                   WHEN coalesce(nullif(a->'service_scope'->>'level', ''), 'ward') = 'ward'
                        AND (a->'service_scope'->>'id')
                            ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                   THEN (a->'service_scope'->>'id')::uuid
                   ELSE pr.source_ward_id
               END AS eff_service_scope_id,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               0 AS src_priority
          FROM all_pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(pr.assignments) AS a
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
               pr.source_ward_id AS eff_service_scope_id,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               0 AS src_priority
          FROM all_pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements_text(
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
                   WHEN pg_catalog.jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
               pr.source_ward_id AS eff_service_scope_id,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               1 AS src_priority
          FROM all_pub_rosters pr
         CROSS JOIN matched_staff ms
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(pr.assignments) AS a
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
                   WHEN pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
                        AND pg_catalog.jsonb_array_length(ri.item_segments) > 0
                   THEN ri.item_segments
                   WHEN pg_catalog.jsonb_typeof(si_st.elem->'segments') = 'array'
                        AND pg_catalog.jsonb_array_length(si_st.elem->'segments') > 0
                   THEN si_st.elem->'segments'
                   ELSE '[]'::jsonb
               END AS segments,
               ri.eff_service_scope_id,
               ri.source_ward_id,
               ri.source_period_id,
               ri.source_version,
               ri.src_priority,
               CASE
                   WHEN ri.item_night_status = 'unknown'
                   THEN 'unknown'::text
                   WHEN pg_catalog.jsonb_typeof(ri.item_is_night) = 'boolean'
                   THEN CASE WHEN (ri.item_is_night)::boolean THEN 'true' ELSE 'false' END
                   WHEN ri.item_night_status IN ('true', 'false')
                   THEN ri.item_night_status
                   WHEN si_st.elem IS NOT NULL
                   THEN (
                       CASE
                           WHEN pg_catalog.jsonb_typeof(si_st.elem->'is_night') = 'boolean'
                           THEN CASE
                                    WHEN (si_st.elem->>'is_night')::boolean THEN 'true'
                                    ELSE 'false'
                                END
                           WHEN coalesce(si_st.elem->>'state', 'work') <> 'work'
                           THEN 'false'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM pg_catalog.jsonb_array_elements_text(
                                     coalesce(si_st.elem->'tags', '[]'::jsonb)
                                 ) AS t(tag)
                                WHERE t.tag = 'night'
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM pg_catalog.jsonb_array_elements(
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
                                        FROM pg_catalog.jsonb_array_elements_text(
                                            coalesce(r->'params'->'shifts'->'codes', '[]'::jsonb)
                                        ) AS c(code)
                                       WHERE c.code = ri.shift_code
                                  )
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM pg_catalog.jsonb_array_elements_text(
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
                                      FROM pg_catalog.jsonb_array_elements(
                                          CASE
                                              WHEN pg_catalog.jsonb_typeof(ri.item_segments)
                                                   = 'array'
                                                   AND pg_catalog.jsonb_array_length(
                                                       ri.item_segments
                                                   ) > 0
                                              THEN ri.item_segments
                                              WHEN pg_catalog.jsonb_typeof(si_st.elem->'segments')
                                                   = 'array'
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
                        AND pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
                        AND pg_catalog.jsonb_array_length(ri.item_segments) = 0
                        AND coalesce(ri.item_paid_minutes, 0) = 0
                   THEN 'false'
                   WHEN coalesce(ri.slot, 'primary') = 'primary'
                        AND EXISTS (
                            SELECT 1
                              FROM pg_catalog.jsonb_array_elements(
                                  CASE
                                      WHEN pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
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
                FROM pg_catalog.jsonb_array_elements(
                    coalesce(ri.solve_problem->'shift_types', '[]'::jsonb)
                ) AS elem
               WHERE elem->>'code' = ri.shift_code
               LIMIT 1
          ) si_st ON true
    ),
    resolved_sig AS (
        SELECT r.*,
               CASE
                   WHEN pg_catalog.jsonb_typeof(r.segments) = 'array'
                        AND pg_catalog.jsonb_array_length(r.segments) > 0
                        AND NOT EXISTS (
                            SELECT 1
                              FROM pg_catalog.jsonb_array_elements(r.segments) AS seg
                             WHERE nullif(pg_catalog.btrim(coalesce(seg->>'start', '')), '') IS NULL
                                OR nullif(pg_catalog.btrim(coalesce(seg->>'end', '')), '') IS NULL
                        )
                   THEN (
                       SELECT pg_catalog.string_agg(
                                  pg_catalog.btrim(seg->>'start')
                                  || '|' || pg_catalog.btrim(seg->>'end')
                                  || '|' || (
                                      CASE
                                          WHEN coalesce(seg->>'day_offset', '') ~ '^-?[0-9]+$'
                                          THEN (seg->>'day_offset')::integer
                                          ELSE 0
                                      END
                                  )::text,
                                  ','
                                  ORDER BY ord
                              )
                         FROM pg_catalog.jsonb_array_elements(r.segments)
                              WITH ORDINALITY AS t(seg, ord)
                   )
                   ELSE NULL::text
               END AS norm_segs
          FROM resolved r
         WHERE r.night_status IN ('true', 'unknown')
    )
    SELECT DISTINCT ON (
               r.staff_code,
               r.work_date,
               r.slot,
               r.eff_service_scope_id,
               r.shift_code,
               r.night_status,
               CASE
                   WHEN r.norm_segs IS NOT NULL THEN 'S:' || r.norm_segs
                   ELSE 'A:' || r.source_ward_id::text || ':' || r.assignment_id
               END
           )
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
      FROM resolved_sig r
     ORDER BY r.staff_code,
              r.work_date,
              r.slot,
              r.eff_service_scope_id,
              r.shift_code,
              r.night_status,
              CASE
                  WHEN r.norm_segs IS NOT NULL THEN 'S:' || r.norm_segs
                  ELSE 'A:' || r.source_ward_id::text || ':' || r.assignment_id
              END,
              r.src_priority ASC,
              r.source_ward_id,
              r.assignment_id;
END;
$$;
REVOKE ALL ON FUNCTION public.published_external_night_audit(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.published_external_night_audit(uuid, date, date) TO nsched_app;

-- 2. [P0-3 SQL] published_support_staff_night_audit: deduplicate ONLY proven cross-ward mirrors
--    sharing (staff_id, work_date, slot, service_scope_id, shift_code, night_status,
--    non-empty norm_segs); preserve independent third-ward shifts, mismatched/missing segments.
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
                   WHEN pg_catalog.jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
               CASE
                   WHEN coalesce(nullif(a->'service_scope'->>'level', ''), 'ward') = 'ward'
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
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(pr.assignments) AS a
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
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements_text(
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
                   WHEN pg_catalog.jsonb_typeof(a->'paid_minutes') = 'number'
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
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(pr.assignments) AS a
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
                   WHEN pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
                        AND pg_catalog.jsonb_array_length(ri.item_segments) > 0
                   THEN ri.item_segments
                   WHEN pg_catalog.jsonb_typeof(si_st.elem->'segments') = 'array'
                        AND pg_catalog.jsonb_array_length(si_st.elem->'segments') > 0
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
                   WHEN pg_catalog.jsonb_typeof(ri.item_is_night) = 'boolean'
                   THEN CASE WHEN (ri.item_is_night)::boolean THEN 'true' ELSE 'false' END
                   WHEN ri.item_night_status IN ('true', 'false')
                   THEN ri.item_night_status
                   WHEN si_st.elem IS NOT NULL
                   THEN (
                       CASE
                           WHEN pg_catalog.jsonb_typeof(si_st.elem->'is_night') = 'boolean'
                           THEN CASE
                                    WHEN (si_st.elem->>'is_night')::boolean THEN 'true'
                                    ELSE 'false'
                                END
                           WHEN coalesce(si_st.elem->>'state', 'work') <> 'work'
                           THEN 'false'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM pg_catalog.jsonb_array_elements_text(
                                     coalesce(si_st.elem->'tags', '[]'::jsonb)
                                 ) AS t(tag)
                                WHERE t.tag = 'night'
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM pg_catalog.jsonb_array_elements(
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
                                        FROM pg_catalog.jsonb_array_elements_text(
                                            coalesce(r->'params'->'shifts'->'codes', '[]'::jsonb)
                                        ) AS c(code)
                                       WHERE c.code = ri.shift_code
                                  )
                           )
                           THEN 'true'
                           WHEN EXISTS (
                               SELECT 1
                                 FROM pg_catalog.jsonb_array_elements_text(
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
                                      FROM pg_catalog.jsonb_array_elements(
                                          CASE
                                              WHEN pg_catalog.jsonb_typeof(ri.item_segments)
                                                   = 'array'
                                                   AND pg_catalog.jsonb_array_length(
                                                       ri.item_segments
                                                   ) > 0
                                              THEN ri.item_segments
                                              WHEN pg_catalog.jsonb_typeof(si_st.elem->'segments')
                                                   = 'array'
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
                        AND pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
                        AND pg_catalog.jsonb_array_length(ri.item_segments) = 0
                        AND coalesce(ri.item_paid_minutes, 0) = 0
                   THEN 'false'
                   WHEN coalesce(ri.slot, 'primary') = 'primary'
                        AND EXISTS (
                            SELECT 1
                              FROM pg_catalog.jsonb_array_elements(
                                  CASE
                                      WHEN pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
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
                FROM pg_catalog.jsonb_array_elements(
                    coalesce(ri.solve_problem->'shift_types', '[]'::jsonb)
                ) AS elem
               WHERE elem->>'code' = ri.shift_code
               LIMIT 1
          ) si_st ON true
    ),
    resolved_sig AS (
        SELECT r.*,
               CASE
                   WHEN pg_catalog.jsonb_typeof(r.segments) = 'array'
                        AND pg_catalog.jsonb_array_length(r.segments) > 0
                        AND NOT EXISTS (
                            SELECT 1
                              FROM pg_catalog.jsonb_array_elements(r.segments) AS seg
                             WHERE nullif(pg_catalog.btrim(coalesce(seg->>'start', '')), '') IS NULL
                                OR nullif(pg_catalog.btrim(coalesce(seg->>'end', '')), '') IS NULL
                        )
                   THEN (
                       SELECT pg_catalog.string_agg(
                                  pg_catalog.btrim(seg->>'start')
                                  || '|' || pg_catalog.btrim(seg->>'end')
                                  || '|' || (
                                      CASE
                                          WHEN coalesce(seg->>'day_offset', '') ~ '^-?[0-9]+$'
                                          THEN (seg->>'day_offset')::integer
                                          ELSE 0
                                      END
                                  )::text,
                                  ','
                                  ORDER BY ord
                              )
                         FROM pg_catalog.jsonb_array_elements(r.segments)
                              WITH ORDINALITY AS t(seg, ord)
                   )
                   ELSE NULL::text
               END AS norm_segs
          FROM resolved r
         WHERE r.night_status IN ('true', 'unknown')
    )
    SELECT DISTINCT ON (
               r.staff_id,
               r.work_date,
               r.slot,
               r.service_scope_id,
               r.shift_code,
               r.night_status,
               CASE
                   WHEN r.norm_segs IS NOT NULL THEN 'S:' || r.norm_segs
                   ELSE 'A:' || r.source_ward_id::text || ':' || r.assignment_id
               END
           )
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
      FROM resolved_sig r
     ORDER BY r.staff_id,
              r.work_date,
              r.slot,
              r.service_scope_id,
              r.shift_code,
              r.night_status,
              CASE
                  WHEN r.norm_segs IS NOT NULL THEN 'S:' || r.norm_segs
                  ELSE 'A:' || r.source_ward_id::text || ':' || r.assignment_id
              END,
              r.src_priority ASC,
              r.source_ward_id,
              r.assignment_id;
END;
$$;
REVOKE ALL ON FUNCTION public.published_support_staff_night_audit(uuid, date, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.published_support_staff_night_audit(uuid, date, date)
    TO nsched_app;

-- 3. [P1-3b] check_staff_oncall_duty_conflict: frozen on-duty state precedence + 3-day lookback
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

    -- 1. Cross-tier active or overlapping handed_over oncall_event across BIDIRECTIONAL lineage
    WITH RECURSIVE staff_lineage(source_staff_id) AS (
        SELECT s.id
          FROM public.staff s
         WHERE s.tenant_id = v_tenant
           AND s.id = p_staff_id
        UNION
        SELECT nxt.id
          FROM staff_lineage sl
          JOIN public.staff cur
            ON cur.tenant_id = v_tenant
           AND cur.id = sl.source_staff_id
          JOIN public.staff nxt
            ON nxt.tenant_id = v_tenant
           AND (nxt.id = cur.previous_staff_id OR nxt.previous_staff_id = cur.id)
    )
    SELECT e.id, e.tier, e.duty_date, e.arrived_at, e.handed_over_at, e.staff_ward_id, e.ward_id
      INTO v_ev
      FROM public.oncall_event e
     WHERE e.tenant_id = v_tenant
       AND e.staff_id IN (SELECT sl.source_staff_id FROM staff_lineage sl)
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
        v_result := pg_catalog.jsonb_build_object(
            'conflict_kind', 'active_oncall_event',
            'tier', v_ev.tier,
            'duty_date', pg_catalog.to_char(v_ev.duty_date, 'YYYY-MM-DD'),
            'arrived_at', pg_catalog.to_char(
                v_ev.arrived_at AT TIME ZONE 'Asia/Shanghai',
                'YYYY-MM-DD"T"HH24:MI:SS"+08:00"'
            )
        );
        IF (
            (v_role = 'nurse' AND v_actor_staff IS NOT NULL AND v_actor_staff = p_staff_id)
            OR (
                v_ev.staff_ward_id = ANY(public.app_read_ward_ids())
                AND (v_ev.ward_id IS NULL OR v_ev.ward_id = ANY(public.app_read_ward_ids()))
            )
        ) THEN
            v_result := v_result || pg_catalog.jsonb_build_object(
                'conflict_event_id', v_ev.id::text
            );
        END IF;
        RETURN v_result;
    END IF;

    -- 2. Cross-ward published primary work shifts via BIDIRECTIONAL staff_lineage + incoming
    --    external support primary work shifts (frozen state first, 3-day lookback)
    v_local_date := (p_check_at AT TIME ZONE 'Asia/Shanghai')::date;

    WITH RECURSIVE staff_lineage AS (
        SELECT s.id AS source_staff_id,
               s.ward_id AS source_ward_id,
               s.code AS source_staff_code
          FROM public.staff s
         WHERE s.tenant_id = v_tenant
           AND s.id = p_staff_id
        UNION
        SELECT nxt.id AS source_staff_id,
               nxt.ward_id AS source_ward_id,
               nxt.code AS source_staff_code
          FROM staff_lineage sl
          JOIN public.staff cur
            ON cur.tenant_id = v_tenant
           AND cur.id = sl.source_staff_id
          JOIN public.staff nxt
            ON nxt.tenant_id = v_tenant
           AND (nxt.id = cur.previous_staff_id OR nxt.previous_staff_id = cur.id)
    ),
    matched_staff AS (
        SELECT DISTINCT
               sl.source_staff_id,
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
           AND p.end_date >= (v_local_date - 3)
    ),
    raw_items AS (
        -- 2a. Home-ward published assignments (non-external)
        SELECT (a->>'date')::date AS work_date,
               a->>'shift_code' AS shift_code,
               coalesce(nullif(a->>'slot', ''), 'primary') AS slot,
               a->'segments' AS item_segments,
               nullif(a->>'state', '') AS item_state,
               CASE
                   WHEN pg_catalog.jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               false AS is_ext_support
          FROM pub_rosters pr
          JOIN matched_staff ms
            ON ms.source_ward_id = pr.source_ward_id
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND a->>'staff' = ms.source_staff_code
           AND (a->>'date')::date BETWEEN (v_local_date - 3) AND (v_local_date + 1)
           AND coalesce(a->>'shift_code', '') <> ''
           AND coalesce((a->>'is_external_support')::boolean, false) = false

        UNION ALL

        -- 2b. Home-ward legacy cells (assignments IS NULL)
        SELECT (pr.start_date + (ord.idx - 1)::integer) AS work_date,
               ord.code AS shift_code,
               'primary'::text AS slot,
               NULL::jsonb AS item_segments,
               NULL::text AS item_state,
               NULL::integer AS item_paid_minutes,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               false AS is_ext_support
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
               BETWEEN (v_local_date - 3) AND (v_local_date + 1)

        UNION ALL

        -- 2c. Incoming external support primary shifts published in Host Wards
        SELECT (a->>'date')::date AS work_date,
               a->>'shift_code' AS shift_code,
               coalesce(nullif(a->>'slot', ''), 'primary') AS slot,
               a->'segments' AS item_segments,
               nullif(a->>'state', '') AS item_state,
               CASE
                   WHEN pg_catalog.jsonb_typeof(a->'paid_minutes') = 'number'
                   THEN (a->>'paid_minutes')::integer
                   ELSE NULL::integer
               END AS item_paid_minutes,
               pr.source_ward_id,
               pr.period_id AS source_period_id,
               pr.source_version,
               pr.solve_problem,
               true AS is_ext_support
          FROM pub_rosters pr
         CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND coalesce((a->>'is_external_support')::boolean, false) IS TRUE
           AND (a->>'date')::date BETWEEN (v_local_date - 3) AND (v_local_date + 1)
           AND coalesce(a->>'shift_code', '') <> ''
           AND EXISTS (
               SELECT 1
                 FROM matched_staff ms
                WHERE (
                    nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                    AND a->>'staff_id' = ms.source_staff_id::text
                ) OR (
                    a->>'home_ward_id' = ms.source_ward_id::text
                    AND a->>'staff' = ms.source_staff_code
                )
           )
    ),
    resolved AS (
        SELECT ri.work_date,
               ri.shift_code,
               ri.source_ward_id,
               ri.source_period_id,
               ri.source_version,
               ri.is_ext_support,
               CASE
                   WHEN ri.item_state IS NOT NULL THEN ri.item_state
                   WHEN si_st.elem IS NOT NULL THEN coalesce(si_st.elem->>'state', 'work')
                   WHEN (
                       pg_catalog.jsonb_typeof(ri.item_segments) = 'array'
                       AND pg_catalog.jsonb_array_length(ri.item_segments) > 0
                   ) OR coalesce(ri.item_paid_minutes, 0) > 0
                   THEN 'work'
                   WHEN st.id IS NOT NULL AND st.archived_at IS NULL THEN st.state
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
               r.is_ext_support,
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
           e.is_ext_support,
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
            )
        );
        IF (
            (v_role = 'nurse' AND v_actor_staff IS NOT NULL AND v_actor_staff = p_staff_id)
            OR v_shift.source_ward_id = ANY(public.app_read_ward_ids())
        ) THEN
            v_result := v_result || pg_catalog.jsonb_build_object(
                'source_ward_id', v_shift.source_ward_id::text,
                'source_period_id', v_shift.source_period_id::text,
                'source_version', v_shift.source_version
            );
        END IF;
        RETURN v_result;
    END IF;

    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION public.check_staff_oncall_duty_conflict(uuid, timestamptz, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.check_staff_oncall_duty_conflict(uuid, timestamptz, uuid)
    TO nsched_app;

-- 4. [P1-5 + P1-6] sync_external_support_published_hours: scope external_support_billed_state
--    by original_month (7-column PK) & include ext_plan_0032_adj:% in v_booked_delta_amount.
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
    v_desired_night_codes text[];
    v_whe_night_codes text[];
    v_booked_night_codes text[];
    v_night_codes_changed boolean;
    v_billed_rec record;
    v_has_billed_state boolean;
    v_last_delta_orig_id uuid;
    v_last_delta_kind text;
    v_last_delta_ver integer;
    v_last_delta_rv_id uuid;
    v_key_staff_code text;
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
       OR pg_catalog.jsonb_typeof(v_entries) <> 'array'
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
    IF pg_catalog.jsonb_typeof(v_rv_assignments) <> 'array' THEN
        RAISE EXCEPTION 'Invalid published roster assignments payload'
            USING ERRCODE = '42501';
    END IF;

    -- Pre-validate every incoming entry against schedule_period bounds, support grant history,
    -- published roster_version.assignments, and host ward shift_type definitions.
    FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(v_entries)
    LOOP
        IF pg_catalog.jsonb_typeof(v_item) <> 'object'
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
          FROM pg_catalog.jsonb_array_elements(v_rv_assignments) AS a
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
                WHEN pg_catalog.jsonb_typeof(v_matched_assign->'segments') = 'array'
                     AND pg_catalog.jsonb_array_length(v_matched_assign->'segments') > 0
                THEN v_matched_assign->'segments'
                WHEN v_st.segments IS NOT NULL
                     AND pg_catalog.jsonb_typeof(v_st.segments) = 'array'
                     AND pg_catalog.jsonb_array_length(v_st.segments) > 0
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
                    FROM pg_catalog.jsonb_array_elements(v_segs) AS seg
                   WHERE nullif(seg->>'start', '') IS NOT NULL
                     AND nullif(seg->>'end', '') IS NOT NULL
              ) parsed_segs;

            v_expected_workload := CASE
                WHEN v_seg_minutes > 0 THEN v_seg_minutes
                ELSE v_expected_paid
            END;

            v_alt_workload := v_expected_workload;
            v_alt_cross := v_seg_cross;
            IF (pg_catalog.jsonb_typeof(v_matched_assign->'segments') IS DISTINCT FROM 'array'
                OR pg_catalog.jsonb_array_length(v_matched_assign->'segments') = 0)
               AND v_st.summer_segments IS NOT NULL
               AND pg_catalog.jsonb_typeof(v_st.summer_segments) = 'array'
               AND pg_catalog.jsonb_array_length(v_st.summer_segments) > 0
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
                        FROM pg_catalog.jsonb_array_elements(v_st.summer_segments) AS seg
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
          FROM pg_catalog.jsonb_array_elements(v_entries) AS e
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
              FROM pg_catalog.jsonb_array_elements(v_rv_assignments) AS a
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
              FROM pg_catalog.jsonb_array_elements(v_entries) AS e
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
                FROM pg_catalog.jsonb_array_elements(v_entries) AS e
              UNION
              SELECT v_tenant::text || ':' || (e->>'home_ward_id')::uuid::text || ':'
                     || pg_catalog.btrim(e->>'settlement_month') AS k
                FROM pg_catalog.jsonb_array_elements(v_entries) AS e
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
              UNION
              SELECT v_tenant::text || ':' || p_host_ward_id::text || ':'
                     || pg_catalog.btrim(bs.original_month) AS k
                FROM public.external_support_billed_state bs
               WHERE bs.tenant_id = v_tenant
                 AND bs.source_ward_id = p_host_ward_id
                 AND bs.source_period_id = p_period_id
              UNION
              SELECT v_tenant::text || ':' || bs.home_ward_id::text || ':'
                     || pg_catalog.btrim(bs.original_month) AS k
                FROM public.external_support_billed_state bs
               WHERE bs.tenant_id = v_tenant
                 AND bs.source_ward_id = p_host_ward_id
                 AND bs.source_period_id = p_period_id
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

    FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(v_entries)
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

    -- Persist effective billed state for open-month keys (scoped by original_month)
    FOR v_key IN
        SELECT DISTINCT staff_id, home_ward_id, work_date, s_month
          FROM (
              SELECT (e->>'staff_id')::uuid AS staff_id,
                     (e->>'home_ward_id')::uuid AS home_ward_id,
                     (e->>'work_date')::date AS work_date,
                     pg_catalog.btrim(e->>'settlement_month') AS s_month
                FROM pg_catalog.jsonb_array_elements(v_entries) AS e
              UNION
              SELECT bs.staff_id,
                     bs.home_ward_id,
                     bs.work_date,
                     pg_catalog.btrim(bs.original_month) AS s_month
                FROM public.external_support_billed_state bs
               WHERE bs.tenant_id = v_tenant
                 AND bs.source_ward_id = p_host_ward_id
                 AND bs.source_period_id = p_period_id
          ) open_keys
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
        IF v_home_settled THEN
            CONTINUE;
        END IF;

        SELECT coalesce(sum(coalesce((e->>'workload_minutes')::integer, 0)), 0)::integer,
               coalesce(sum(coalesce((e->>'performance_minutes')::integer, 0)), 0)::integer,
               coalesce(sum(CASE WHEN coalesce((e->>'night_allowance_eligible')::boolean, false)
                                 THEN 1 ELSE 0 END), 0)::integer,
               coalesce(
                   pg_catalog.array_agg(
                       coalesce(e->>'shift_code', '')
                       ORDER BY coalesce(e->>'shift_code', '')
                   ) FILTER (WHERE coalesce((e->>'night_allowance_eligible')::boolean, false)),
                   '{}'::text[]
               )
          INTO v_desired_workload, v_desired_perf, v_desired_night, v_desired_night_codes
          FROM pg_catalog.jsonb_array_elements(v_entries) AS e
         WHERE (e->>'staff_id')::uuid = v_key.staff_id
           AND (e->>'home_ward_id')::uuid = v_key.home_ward_id
           AND (e->>'work_date')::date = v_key.work_date
           AND pg_catalog.btrim(e->>'settlement_month') = v_key.s_month;

        INSERT INTO public.external_support_billed_state (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, work_date,
            original_month, effective_source_version, effective_shift_code, effective_is_night,
            effective_workload_minutes, effective_performance_minutes, had_zero_delta_transition,
            updated_at
        ) VALUES (
            v_tenant,
            v_key.home_ward_id,
            v_key.staff_id,
            p_host_ward_id,
            p_period_id,
            v_key.work_date,
            v_key.s_month,
            p_pub_ver,
            CASE
                WHEN v_desired_night > 0 THEN pg_catalog.array_to_string(v_desired_night_codes, ',')
                ELSE ''
            END,
            (v_desired_night > 0),
            v_desired_workload,
            v_desired_perf,
            false,
            now()
        )
        ON CONFLICT (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id,
            work_date, original_month
        ) DO UPDATE SET
            effective_source_version = EXCLUDED.effective_source_version,
            effective_shift_code = EXCLUDED.effective_shift_code,
            effective_is_night = EXCLUDED.effective_is_night,
            effective_workload_minutes = EXCLUDED.effective_workload_minutes,
            effective_performance_minutes = EXCLUDED.effective_performance_minutes,
            had_zero_delta_transition = (
                public.external_support_billed_state.had_zero_delta_transition
                OR EXCLUDED.had_zero_delta_transition
            ),
            updated_at = now()
         WHERE public.external_support_billed_state.effective_source_version
               < EXCLUDED.effective_source_version;
    END LOOP;

    -- Step 2: Settled-home-ward multi-republish delta accounting (scoped by original_month!)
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
              SELECT bs.staff_id,
                     bs.home_ward_id,
                     bs.work_date,
                     pg_catalog.btrim(bs.original_month) AS s_month
                FROM public.external_support_billed_state bs
               WHERE bs.tenant_id = v_tenant
                 AND bs.source_ward_id = p_host_ward_id
                 AND bs.source_period_id = p_period_id
              UNION
              SELECT (e->>'staff_id')::uuid AS staff_id,
                     (e->>'home_ward_id')::uuid AS home_ward_id,
                     (e->>'work_date')::date AS work_date,
                     pg_catalog.btrim(e->>'settlement_month') AS s_month
                FROM pg_catalog.jsonb_array_elements(v_entries) AS e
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

        -- Read persistent effective billed-shift state scoped by original_month (P1-5!)
        SELECT bs.effective_source_version,
               bs.effective_shift_code,
               bs.effective_is_night,
               bs.effective_workload_minutes,
               bs.effective_performance_minutes
          INTO v_billed_rec
          FROM public.external_support_billed_state bs
         WHERE bs.tenant_id = v_tenant
           AND bs.home_ward_id = v_key.home_ward_id
           AND bs.staff_id = v_key.staff_id
           AND bs.source_ward_id = p_host_ward_id
           AND bs.source_period_id = p_period_id
           AND bs.work_date = v_key.work_date
           AND bs.original_month = v_key.s_month;
        v_has_billed_state := FOUND;

        -- Never allow a replay (=) or stale older version (<) to overwrite newer state or re-bill!
        IF v_has_billed_state AND p_pub_ver <= v_billed_rec.effective_source_version THEN
            v_skipped_settled_count := v_skipped_settled_count + 1;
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

        SELECT s.code,
               coalesce(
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
          INTO v_key_staff_code, v_staff_level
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
                                 THEN 1 ELSE 0 END), 0)::integer,
               coalesce(
                   pg_catalog.array_agg(
                       coalesce(e->>'shift_code', '')
                       ORDER BY coalesce(e->>'shift_code', '')
                   ) FILTER (WHERE coalesce((e->>'night_allowance_eligible')::boolean, false)),
                   '{}'::text[]
               )
          INTO v_desired_workload, v_desired_perf, v_desired_night, v_desired_night_codes
          FROM pg_catalog.jsonb_array_elements(v_entries) AS e
         WHERE (e->>'staff_id')::uuid = v_key.staff_id
           AND (e->>'home_ward_id')::uuid = v_key.home_ward_id
           AND (e->>'work_date')::date = v_key.work_date
           AND pg_catalog.btrim(e->>'settlement_month') = v_key.s_month;

        SELECT coalesce(sum(coalesce(w.workload_minutes, 0)), 0)::integer,
               coalesce(sum(coalesce(w.performance_minutes, 0)), 0)::integer,
               coalesce(sum(CASE WHEN coalesce(w.night_allowance_eligible, false)
                                 THEN 1 ELSE 0 END), 0)::integer,
               coalesce(
                   pg_catalog.array_agg(
                       coalesce(w.shift_code, '')
                       ORDER BY coalesce(w.shift_code, '')
                   ) FILTER (WHERE coalesce(w.night_allowance_eligible, false)),
                   '{}'::text[]
               )
          INTO v_booked_whe_workload, v_booked_whe_perf, v_booked_whe_night, v_whe_night_codes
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
                   AND (d.correction_key LIKE 'ext_plan_0027_comp:%'
                        OR d.correction_key LIKE 'ext_plan_0030_adj:%'
                        OR d.correction_key LIKE 'ext_plan_0031_adj:%'
                        OR d.correction_key LIKE 'ext_plan_0032_adj:%')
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

        -- Resolve previously booked night shift code multiset:
        IF v_has_billed_state THEN
            IF v_billed_rec.effective_is_night IS TRUE
               AND nullif(v_billed_rec.effective_shift_code, '') IS NOT NULL
            THEN
                v_booked_night_codes := pg_catalog.string_to_array(
                    v_billed_rec.effective_shift_code, ','
                );
            ELSE
                v_booked_night_codes := '{}'::text[];
            END IF;
        ELSIF v_booked_night <= 0 THEN
            v_booked_night_codes := '{}'::text[];
        ELSE
            v_last_delta_orig_id := NULL;
            v_last_delta_kind := NULL;
            v_last_delta_ver := NULL;
            SELECT d.original_record_id,
                   d.original_record_kind,
                   CASE
                       WHEN split_part(d.correction_key, ':', 7) ~ '^v\\d+$'
                       THEN substring(split_part(d.correction_key, ':', 7) FROM 2)::integer
                       ELSE NULL
                   END
              INTO v_last_delta_orig_id, v_last_delta_kind, v_last_delta_ver
              FROM public.settlement_delta_record d
             WHERE d.tenant_id = v_tenant
               AND d.ward_id = v_key.home_ward_id
               AND d.staff_id = v_key.staff_id
               AND pg_catalog.btrim(d.original_month) = v_key.s_month
               AND d.original_record_kind IN ('work_hour_entry', 'roster_version')
               AND d.correction_key LIKE (v_key_prefix || 'v%')
             ORDER BY
               CASE
                   WHEN split_part(d.correction_key, ':', 7) ~ '^v\\d+$'
                   THEN substring(split_part(d.correction_key, ':', 7) FROM 2)::integer
                   ELSE 0
               END DESC,
               d.created_at DESC,
               d.id DESC
             LIMIT 1;

            IF v_last_delta_orig_id IS NOT NULL THEN
                v_last_delta_rv_id := NULL;
                SELECT rv.id
                  INTO v_last_delta_rv_id
                  FROM public.roster_version rv
                 WHERE rv.tenant_id = v_tenant
                   AND rv.ward_id = p_host_ward_id
                   AND rv.period_id = p_period_id
                   AND (
                       (v_last_delta_kind = 'roster_version' AND rv.id = v_last_delta_orig_id)
                       OR (v_last_delta_ver IS NOT NULL AND rv.version = v_last_delta_ver)
                   )
                 ORDER BY (
                              v_last_delta_kind = 'roster_version'
                              AND rv.id = v_last_delta_orig_id
                          ) DESC,
                          rv.version DESC
                 LIMIT 1;

                IF v_last_delta_rv_id IS NOT NULL THEN
                    SELECT coalesce(
                               pg_catalog.array_agg(
                                   coalesce(a->>'shift_code', '')
                                   ORDER BY coalesce(a->>'shift_code', '')
                               ),
                               '{}'::text[]
                           )
                      INTO v_booked_night_codes
                      FROM public.roster_version rv
                     CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
                         coalesce(rv.assignments, '[]'::jsonb)
                     ) AS a
                     WHERE rv.tenant_id = v_tenant
                       AND rv.id = v_last_delta_rv_id
                       AND coalesce((a->>'is_external_support')::boolean, false) IS TRUE
                       AND (a->>'date')::date = v_key.work_date
                       AND coalesce(nullif(a->>'slot', ''), 'primary') = 'primary'
                       AND (
                           (nullif(coalesce(a->>'staff_id', ''), '') IS NOT NULL
                            AND (a->>'staff_id')::uuid = v_key.staff_id)
                           OR (
                               nullif(coalesce(a->>'staff_id', ''), '') IS NULL
                               AND (a->>'home_ward_id') = v_key.home_ward_id::text
                               AND v_key_staff_code IS NOT NULL
                               AND (a->>'staff') = v_key_staff_code
                           )
                       )
                       AND (
                           EXISTS (
                               SELECT 1
                                 FROM public.shift_type st_chk
                                WHERE st_chk.tenant_id = v_tenant
                                  AND st_chk.ward_id = p_host_ward_id
                                  AND st_chk.code = coalesce(a->>'shift_code', '')
                                  AND st_chk.state = 'work'
                                  AND st_chk.night_allowance_eligible IS TRUE
                           )
                           OR (
                               NOT EXISTS (
                                   SELECT 1
                                     FROM public.shift_type st_any
                                    WHERE st_any.tenant_id = v_tenant
                                      AND st_any.ward_id = p_host_ward_id
                                      AND st_any.code = coalesce(a->>'shift_code', '')
                               )
                               AND coalesce((a->>'is_night')::boolean, false) IS TRUE
                           )
                       );
                ELSE
                    v_booked_night_codes := v_whe_night_codes;
                END IF;
            ELSE
                v_booked_night_codes := v_whe_night_codes;
            END IF;
        END IF;

        v_night_codes_changed := (v_desired_night_codes IS DISTINCT FROM v_booked_night_codes);

        -- Gate delta emission strictly on actual schedule/hours/night OR night-shift-code change
        IF v_delta_workload = 0
           AND v_delta_perf = 0
           AND v_delta_night = 0
           AND NOT v_night_codes_changed
        THEN
            INSERT INTO public.external_support_billed_state (
                tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, work_date,
                original_month, effective_source_version, effective_shift_code,
                effective_is_night, effective_workload_minutes, effective_performance_minutes,
                had_zero_delta_transition, updated_at
            ) VALUES (
                v_tenant,
                v_key.home_ward_id,
                v_key.staff_id,
                p_host_ward_id,
                p_period_id,
                v_key.work_date,
                v_key.s_month,
                p_pub_ver,
                CASE
                    WHEN v_desired_night > 0
                    THEN pg_catalog.array_to_string(v_desired_night_codes, ',')
                    ELSE ''
                END,
                (v_desired_night > 0),
                v_desired_workload,
                v_desired_perf,
                false,
                now()
            )
            ON CONFLICT (
                tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id,
                work_date, original_month
            ) DO UPDATE SET
                effective_source_version = EXCLUDED.effective_source_version,
                effective_shift_code = EXCLUDED.effective_shift_code,
                effective_is_night = EXCLUDED.effective_is_night,
                effective_workload_minutes = EXCLUDED.effective_workload_minutes,
                effective_performance_minutes = EXCLUDED.effective_performance_minutes,
                had_zero_delta_transition = (
                    public.external_support_billed_state.had_zero_delta_transition
                    OR EXCLUDED.had_zero_delta_transition
                ),
                updated_at = now()
             WHERE public.external_support_billed_state.effective_source_version
                   < EXCLUDED.effective_source_version;

            IF v_desired_workload <> 0
               OR v_desired_perf <> 0
               OR v_desired_night <> 0
            THEN
                v_skipped_settled_count := v_skipped_settled_count + 1;
            END IF;
            CONTINUE;
        END IF;

        v_delta_amount := 0;
        v_superseded_by_higher_caliber := false;
        IF v_delta_night <> 0 OR v_night_codes_changed THEN
            SELECT EXISTS (
                SELECT 1
                  FROM pg_catalog.jsonb_array_elements(v_entries) AS e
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
                                   AND pg_catalog.jsonb_typeof(v_home_st.winter_summer_schedule)
                                       = 'object'
                                   AND coalesce(
                                       (v_home_st.winter_summer_schedule->>'enabled')::boolean,
                                       false
                                   )
                                   AND pg_catalog.jsonb_typeof(v_home_st.summer_segments) = 'array'
                                   AND pg_catalog.jsonb_array_length(v_home_st.summer_segments) > 0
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
                    IF v_delta_night = 0
                       AND v_desired_night_codes = v_whe_night_codes
                    THEN
                        v_desired_amount := v_booked_whe_amount;
                    ELSE
                        v_desired_amount := 0;
                        FOR v_duty_rec IN
                            SELECT coalesce(e->>'shift_code', '') AS shift_code
                              FROM pg_catalog.jsonb_array_elements(v_entries) AS e
                             WHERE (e->>'staff_id')::uuid = v_key.staff_id
                               AND (e->>'home_ward_id')::uuid = v_key.home_ward_id
                               AND (e->>'work_date')::date = v_key.work_date
                               AND pg_catalog.btrim(e->>'settlement_month') = v_key.s_month
                               AND coalesce(
                                   (e->>'night_allowance_eligible')::boolean, false
                               ) IS TRUE
                        LOOP
                            v_duty_amt := 0;
                            SELECT nas.unit_amount_cents, nas.summer_multiplier,
                                   nas.holiday_multiplier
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
                                       AND pg_catalog.jsonb_typeof(
                                           v_home_st.winter_summer_schedule
                                       ) = 'object'
                                       AND coalesce(
                                           (v_home_st.winter_summer_schedule->>'enabled')::boolean,
                                           false
                                       )
                                       AND pg_catalog.jsonb_typeof(v_home_st.summer_segments)
                                           = 'array'
                                       AND pg_catalog.jsonb_array_length(
                                           v_home_st.summer_segments
                                       ) > 0
                                       AND coalesce(
                                           v_home_st.winter_summer_schedule
                                               ->>'summer_start_mmdd',
                                           ''
                                       ) ~ '^\\d{2}-\\d{2}$'
                                       AND coalesce(
                                           v_home_st.winter_summer_schedule
                                               ->>'summer_end_mmdd',
                                           ''
                                       ) ~ '^\\d{2}-\\d{2}$'
                                    THEN
                                        v_start_md :=
                                            split_part(
                                                v_home_st.winter_summer_schedule
                                                    ->>'summer_start_mmdd',
                                                '-', 1
                                            )::integer * 100
                                            + split_part(
                                                v_home_st.winter_summer_schedule
                                                    ->>'summer_start_mmdd',
                                                '-', 2
                                            )::integer;
                                        v_end_md :=
                                            split_part(
                                                v_home_st.winter_summer_schedule
                                                    ->>'summer_end_mmdd',
                                                '-', 1
                                            )::integer * 100
                                            + split_part(
                                                v_home_st.winter_summer_schedule
                                                    ->>'summer_end_mmdd',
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
                    END IF;

                    IF v_delta_night = 0 OR v_booked_night = 0 THEN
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
            INSERT INTO public.external_support_billed_state (
                tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, work_date,
                original_month, effective_source_version, effective_shift_code,
                effective_is_night, effective_workload_minutes, effective_performance_minutes,
                had_zero_delta_transition, updated_at
            ) VALUES (
                v_tenant,
                v_key.home_ward_id,
                v_key.staff_id,
                p_host_ward_id,
                p_period_id,
                v_key.work_date,
                v_key.s_month,
                p_pub_ver,
                CASE
                    WHEN v_desired_night > 0
                    THEN pg_catalog.array_to_string(v_desired_night_codes, ',')
                    ELSE ''
                END,
                (v_desired_night > 0),
                v_desired_workload,
                v_desired_perf,
                (v_night_codes_changed AND NOT v_superseded_by_higher_caliber),
                now()
            )
            ON CONFLICT (
                tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id,
                work_date, original_month
            ) DO UPDATE SET
                effective_source_version = EXCLUDED.effective_source_version,
                effective_shift_code = EXCLUDED.effective_shift_code,
                effective_is_night = EXCLUDED.effective_is_night,
                effective_workload_minutes = EXCLUDED.effective_workload_minutes,
                effective_performance_minutes = EXCLUDED.effective_performance_minutes,
                had_zero_delta_transition = (
                    public.external_support_billed_state.had_zero_delta_transition
                    OR EXCLUDED.had_zero_delta_transition
                ),
                updated_at = now()
             WHERE public.external_support_billed_state.effective_source_version
                   < EXCLUDED.effective_source_version;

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

        -- Update persistent effective billed-shift state in the exact same transaction
        INSERT INTO public.external_support_billed_state (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, work_date,
            original_month, effective_source_version, effective_shift_code,
            effective_is_night, effective_workload_minutes, effective_performance_minutes,
            had_zero_delta_transition, updated_at
        ) VALUES (
            v_tenant,
            v_key.home_ward_id,
            v_key.staff_id,
            p_host_ward_id,
            p_period_id,
            v_key.work_date,
            v_key.s_month,
            p_pub_ver,
            CASE
                WHEN v_desired_night > 0
                THEN pg_catalog.array_to_string(v_desired_night_codes, ',')
                ELSE ''
            END,
            (v_desired_night > 0),
            v_desired_workload,
            v_desired_perf,
            false,
            now()
        )
        ON CONFLICT (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id,
            work_date, original_month
        ) DO UPDATE SET
            effective_source_version = EXCLUDED.effective_source_version,
            effective_shift_code = EXCLUDED.effective_shift_code,
            effective_is_night = EXCLUDED.effective_is_night,
            effective_workload_minutes = EXCLUDED.effective_workload_minutes,
            effective_performance_minutes = EXCLUDED.effective_performance_minutes,
            had_zero_delta_transition = (
                public.external_support_billed_state.had_zero_delta_transition
                OR EXCLUDED.had_zero_delta_transition
            ),
            updated_at = now()
         WHERE public.external_support_billed_state.effective_source_version
               < EXCLUDED.effective_source_version;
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

DOWNGRADE_GUARD_AND_SCHEMA_DOWN = """
DO $$
DECLARE
    v_pk_name text;
BEGIN
    IF EXISTS (
        SELECT 1
          FROM public.settlement_delta_record
         WHERE correction_key LIKE 'ext_plan_0032_adj:%'
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0032->0031 while ext_plan_0032_adj compensating delta rows exist';
    END IF;
    IF to_regclass('public.external_support_billed_state') IS NOT NULL
       AND EXISTS (
           SELECT 1
             FROM public.external_support_billed_state
            GROUP BY tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id,
                     work_date
           HAVING count(*) > 1
       ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0032->0031: external_support_billed_state has multiple '
            'original_month entries for the same work_date';
    END IF;

    SELECT con.conname
      INTO v_pk_name
      FROM pg_catalog.pg_constraint con
      JOIN pg_catalog.pg_class rel ON rel.oid = con.conrelid
      JOIN pg_catalog.pg_namespace nsp ON nsp.oid = rel.relnamespace
     WHERE nsp.nspname = 'public'
       AND rel.relname = 'external_support_billed_state'
       AND con.contype = 'p'
     LIMIT 1;
    IF v_pk_name IS NOT NULL THEN
        EXECUTE format(
            'ALTER TABLE public.external_support_billed_state DROP CONSTRAINT %I',
            v_pk_name
        );
    END IF;
    ALTER TABLE public.external_support_billed_state
        ADD CONSTRAINT external_support_billed_state_pkey PRIMARY KEY (
            tenant_id, home_ward_id, staff_id, source_ward_id, source_period_id, work_date
        );
END $$;
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(R8B_DATA_FIX_SQL)
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    import importlib

    mod_0029 = importlib.import_module(
        "nsched_api.migrations.versions.0029_codex_audit_r5_final_closure"
    )
    mod_0031 = importlib.import_module(
        "nsched_api.migrations.versions.0031_codex_audit_r7_final_closure"
    )
    op.execute(DOWNGRADE_GUARD_AND_SCHEMA_DOWN)
    op.execute(mod_0029.FUNCTIONS_UP)
    op.execute(mod_0031.FUNCTIONS_UP)
