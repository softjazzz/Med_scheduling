"""Codex independent audit Batch 2: finance conservation, concurrency locks, and FIFO comp-leave.

Closes P1-13, P1-14, and P1-15(b) at the PostgreSQL layer:
- Adds `comp_leave_ledger.remaining_minutes` (accrual-batch FIFO remainder tracking) with
  deterministic backfill from existing accrual/expire/redeem ledger rows so expired batches
  never absorb later redemptions and balances can never be expired below zero (P1-15b).
- Unifies the transaction-scoped ward+month advisory lock
  (`tenant_id:ward_id:month` via `pg_advisory_xact_lock` + `hashtextextended`)
  inside `guard_settled_work_hour_immutability`, `guard_settled_delta_immutability`, and
  `sync_oncall_handover_work_hours` so concurrent writes serialize against settlement (P1-14).
- Hardens `sync_oncall_handover_work_hours` to check whether an `oncall_event` has already been
  recorded in `work_hour_entry` before entering the settled-month delta branch: identical minutes
  return idempotent `no_op` (zero new hours/deltas), while real minute changes route only the net
  difference, attaching to any mutable draft/rejected claim in the target month (P1-13 & P1-14).
- Preserves `SET search_path = pg_catalog, public`, explicit `public.`/`pg_catalog.` qualification,
  and whitelist + `IS NOT TRUE` authorization guards across all SECURITY DEFINER functions.
- Provides a lossless `0025 -> 0024` downgrade restoring exact `0024` function bodies and schema.

Revision ID: 0025
Revises: 0024
"""

from __future__ import annotations

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

COMP_LEAVE_UP = """
ALTER TABLE public.comp_leave_ledger
    ADD COLUMN remaining_minutes integer;

-- Deterministic backfill of remaining_minutes for existing accrual batches:
-- 1) Initialize every accrual row to its original granted delta_minutes.
-- 2) Apply existing explicit expire rows to their corresponding accrual rows.
-- 3) Allocate existing redeem / negative adjustment rows FIFO across remaining positive accruals.
DO $$
DECLARE
    v_staff record;
    v_exp record;
    v_acc record;
    v_acc_id uuid;
    v_rem_consume integer;
    v_take integer;
BEGIN
    UPDATE public.comp_leave_ledger
       SET remaining_minutes = delta_minutes
     WHERE entry_type = 'accrual';

    -- Apply already-recorded expire entries to their target accrual batches first
    FOR v_exp IN
        SELECT id, tenant_id, ward_id, staff_id, delta_minutes, idempotency_key, calc_trace
          FROM public.comp_leave_ledger
         WHERE entry_type = 'expire'
         ORDER BY created_at ASC, id ASC
    LOOP
        v_acc_id := NULL;
        IF v_exp.calc_trace ? 'expired_accrual_id' THEN
            BEGIN
                v_acc_id := (v_exp.calc_trace->>'expired_accrual_id')::uuid;
            EXCEPTION WHEN invalid_text_representation THEN
                v_acc_id := NULL;
            END;
        END IF;
        IF v_acc_id IS NULL AND v_exp.idempotency_key LIKE 'expire:%' THEN
            BEGIN
                v_acc_id := pg_catalog.substr(v_exp.idempotency_key, 8)::uuid;
            EXCEPTION WHEN invalid_text_representation THEN
                v_acc_id := NULL;
            END;
        END IF;
        IF v_acc_id IS NOT NULL THEN
            UPDATE public.comp_leave_ledger
               SET remaining_minutes = GREATEST(
                   0, coalesce(remaining_minutes, 0) + v_exp.delta_minutes
               )
             WHERE id = v_acc_id
               AND tenant_id = v_exp.tenant_id
               AND entry_type = 'accrual';
        END IF;
    END LOOP;

    -- Allocate redeem and negative manual/reversal entries FIFO across accruals with remaining > 0
    FOR v_staff IN
        SELECT tenant_id, ward_id, staff_id,
               coalesce(pg_catalog.sum(-delta_minutes), 0)::integer AS consumed_minutes
          FROM public.comp_leave_ledger
         WHERE entry_type = 'redeem'
            OR (entry_type IN ('reversal', 'manual_adjust') AND delta_minutes < 0)
         GROUP BY tenant_id, ward_id, staff_id
    LOOP
        v_rem_consume := v_staff.consumed_minutes;
        IF v_rem_consume <= 0 THEN
            CONTINUE;
        END IF;
        FOR v_acc IN
            SELECT id, remaining_minutes
              FROM public.comp_leave_ledger
             WHERE tenant_id = v_staff.tenant_id
               AND ward_id = v_staff.ward_id
               AND staff_id = v_staff.staff_id
               AND entry_type = 'accrual'
               AND coalesce(remaining_minutes, 0) > 0
             ORDER BY (expires_at IS NULL) ASC, expires_at ASC, created_at ASC, id ASC
        LOOP
            EXIT WHEN v_rem_consume <= 0;
            v_take := LEAST(v_acc.remaining_minutes, v_rem_consume);
            UPDATE public.comp_leave_ledger
               SET remaining_minutes = remaining_minutes - v_take
             WHERE id = v_acc.id;
            v_rem_consume := v_rem_consume - v_take;
        END LOOP;
    END LOOP;
END;
$$;

ALTER TABLE public.comp_leave_ledger
    ADD CONSTRAINT comp_leave_ledger_remaining_minutes_check CHECK (
        (entry_type = 'accrual'
         AND remaining_minutes IS NOT NULL
         AND remaining_minutes >= 0
         AND remaining_minutes <= delta_minutes)
        OR (entry_type <> 'accrual' AND remaining_minutes IS NULL)
    );

-- Default remaining_minutes = delta_minutes on accrual inserts that omit remaining_minutes
CREATE OR REPLACE FUNCTION public.init_comp_leave_remaining_minutes() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF NEW.entry_type = 'accrual' AND NEW.remaining_minutes IS NULL THEN
        NEW.remaining_minutes := NEW.delta_minutes;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_init_comp_leave_remaining_minutes
    BEFORE INSERT ON public.comp_leave_ledger
    FOR EACH ROW EXECUTE FUNCTION public.init_comp_leave_remaining_minutes();

-- External-support night allowance attribution (R2-B #10a):
-- Allow a nurse's home ward claim to reference her external-support work_hour_entry
-- (where work_hour_entry.ward_id is the receiving ward and staff_ward_id is her home ward),
-- while keeping a strict 3-column composite FK on (tenant_id, staff_ward_id, work_hour_entry_id).
ALTER TABLE public.work_hour_entry
    ADD CONSTRAINT work_hour_entry_tenant_id_staff_ward_id_id_key
    UNIQUE (tenant_id, staff_ward_id, id);

DO $$
DECLARE
    v_conname text;
BEGIN
    SELECT c.conname
      INTO v_conname
      FROM pg_catalog.pg_constraint c
      JOIN pg_catalog.pg_class rel ON rel.oid = c.conrelid
      JOIN pg_catalog.pg_namespace nsp ON nsp.oid = rel.relnamespace
      JOIN pg_catalog.pg_class refrel ON refrel.oid = c.confrelid
     WHERE nsp.nspname = 'public'
       AND rel.relname = 'night_allowance_claim_item'
       AND refrel.relname = 'work_hour_entry'
       AND c.contype = 'f'
     LIMIT 1;
    IF v_conname IS NOT NULL THEN
        EXECUTE pg_catalog.format(
            'ALTER TABLE public.night_allowance_claim_item DROP CONSTRAINT %I',
            v_conname
        );
    END IF;
END;
$$;

ALTER TABLE public.night_allowance_claim_item
    ADD CONSTRAINT night_allowance_claim_item_tenant_staff_ward_whe_fkey
    FOREIGN KEY (tenant_id, staff_ward_id, work_hour_entry_id)
    REFERENCES public.work_hour_entry (tenant_id, staff_ward_id, id);

-- Allow home-ward managers to read their own staff's external-support work_hour_entry rows
-- so home-ward monthly night allowance settlement captures external-support night shifts.
DROP POLICY IF EXISTS org_work_hour_entry_select ON public.work_hour_entry;
CREATE POLICY org_work_hour_entry_select ON public.work_hour_entry FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() <> 'nurse'
                AND (
                    ward_id = ANY(public.app_read_ward_ids())
                    OR staff_ward_id = ANY(public.app_read_ward_ids())
                )
            )
            OR (
                public.app_actor_role() = 'nurse'
                AND public.app_actor_staff_id() IS NOT NULL
                AND staff_id = public.app_actor_staff_id()
            )
        )
    );
"""

FUNCTIONS_UP = """
-- 1. P1-14: guard_settled_work_hour_immutability acquires shared ward+month advisory lock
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

-- 2. P1-14: guard_settled_delta_immutability acquires shared ward+month advisory lock
CREATE OR REPLACE FUNCTION public.guard_settled_delta_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_old_key text;
    v_new_key text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_old_key := OLD.tenant_id::text || ':' || OLD.ward_id::text || ':'
            || pg_catalog.btrim(OLD.target_month);
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_old_key, 0));
    ELSIF TG_OP = 'INSERT' THEN
        v_new_key := NEW.tenant_id::text || ':' || NEW.ward_id::text || ':'
            || pg_catalog.btrim(NEW.target_month);
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_new_key, 0));
    ELSIF TG_OP = 'UPDATE' THEN
        v_old_key := OLD.tenant_id::text || ':' || OLD.ward_id::text || ':'
            || pg_catalog.btrim(OLD.target_month);
        v_new_key := NEW.tenant_id::text || ':' || NEW.ward_id::text || ':'
            || pg_catalog.btrim(NEW.target_month);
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

-- 3. P1-13 + P1-14: sync_oncall_handover_work_hours
-- Checks existing work_hour_entry before routing to settled-month delta (no_op when unchanged),
-- routes only real net minute differences, acquires shared ward+month advisory locks,
-- and attaches deltas to any mutable draft/rejected claim in target_month.
CREATE OR REPLACE FUNCTION public.sync_oncall_handover_work_hours(p_event_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_role text := public.app_actor_role();
    v_actor_user uuid := public.app_actor_user_id();
    v_actor_staff uuid := public.app_actor_staff_id();
    v_ev record;
    v_minutes integer;
    v_month text;
    v_is_settled boolean;
    v_existing_entry_id uuid;
    v_existing_minutes integer;
    v_net_diff integer;
    v_delta_minutes integer;
    v_entry_id uuid;
    v_delta_id uuid;
    v_existing_delta_month text;
    v_existing_delta_minutes integer;
    v_target_date date;
    v_target_month text;
    v_draft_claim_id uuid;
    v_init_status text;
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

    -- Acquire unified ward+month advisory lock before checking settlement or reading entries
    PERFORM pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtextextended(
            v_tenant::text || ':' || v_ev.staff_ward_id::text || ':' || v_month, 0
        )
    );

    SELECT EXISTS (
        SELECT 1 FROM public.night_allowance_claim c
         WHERE c.tenant_id = v_tenant
           AND c.ward_id = v_ev.staff_ward_id
           AND c.settlement_month = v_month
           AND c.status = 'settled'
    ) INTO v_is_settled;

    -- Check whether this oncall event was already recorded in work_hour_entry (P1-13)
    SELECT e.id, e.workload_minutes
      INTO v_existing_entry_id, v_existing_minutes
      FROM public.work_hour_entry e
     WHERE e.tenant_id = v_tenant
       AND e.ward_id = v_ev.staff_ward_id
       AND e.source_kind = 'oncall_actual'
       AND e.source_entity_id = v_ev.id::text
       AND NOT e.is_superseded
     ORDER BY e.created_at DESC, e.id DESC
     LIMIT 1;

    IF v_existing_entry_id IS NOT NULL THEN
        v_net_diff := v_minutes - coalesce(v_existing_minutes, 0);
        IF v_net_diff = 0 THEN
            IF v_is_settled THEN
                RETURN pg_catalog.jsonb_build_object(
                    'action', 'no_op',
                    'entry_id', v_existing_entry_id::text,
                    'settlement_month', v_month,
                    'minutes', 0
                );
            END IF;
            RETURN pg_catalog.jsonb_build_object(
                'action', 'existing_entry',
                'entry_id', v_existing_entry_id::text,
                'settlement_month', v_month,
                'minutes', v_minutes
            );
        END IF;
        IF NOT v_is_settled THEN
            UPDATE public.work_hour_entry
               SET workload_minutes = v_minutes,
                   performance_minutes = v_minutes,
                   source_version = v_ev.version
             WHERE id = v_existing_entry_id
               AND tenant_id = v_tenant;
            RETURN pg_catalog.jsonb_build_object(
                'action', 'existing_entry',
                'entry_id', v_existing_entry_id::text,
                'settlement_month', v_month,
                'minutes', v_minutes
            );
        END IF;
        -- Settled month with a real net difference: route ONLY the net delta
        v_delta_minutes := v_net_diff;
    ELSE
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
        v_delta_minutes := v_minutes;
    END IF;

    -- Short-circuit if an oncall_late delta already exists (avoid locking future months and
    -- always return the stored target_month / delta_workload_minutes verbatim)
    SELECT d.id, pg_catalog.btrim(d.target_month), d.delta_workload_minutes
      INTO v_delta_id, v_existing_delta_month, v_existing_delta_minutes
      FROM public.settlement_delta_record d
     WHERE d.tenant_id = v_tenant
       AND d.ward_id = v_ev.staff_ward_id
       AND d.correction_key = 'oncall_late:' || v_ev.id::text
     LIMIT 1;

    IF v_delta_id IS NOT NULL THEN
        RETURN pg_catalog.jsonb_build_object(
            'action', 'existing_delta',
            'delta_id', v_delta_id::text,
            'original_month', v_month,
            'target_month', v_existing_delta_month,
            'minutes', v_existing_delta_minutes
        );
    END IF;

    -- Month is settled and event was not yet fully recorded:
    -- find first unsettled target_month > v_month (acquiring ascending month lock!)
    v_target_date := (pg_catalog.date_trunc('month', v_ev.duty_date) + interval '1 month')::date;
    LOOP
        v_iter := v_iter + 1;
        IF v_iter > 36 THEN
            RAISE EXCEPTION 'No unsettled target month found within 36 months'
                USING ERRCODE = '42501';
        END IF;
        v_target_month := pg_catalog.to_char(v_target_date, 'YYYY-MM');
        PERFORM pg_catalog.pg_advisory_xact_lock(
            pg_catalog.hashtextextended(
                v_tenant::text || ':' || v_ev.staff_ward_id::text || ':' || v_target_month, 0
            )
        );
        EXIT WHEN NOT EXISTS (
            SELECT 1 FROM public.night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_ev.staff_ward_id
               AND c.settlement_month = v_target_month
               AND c.status = 'settled'
        );
        v_target_date := (v_target_date + interval '1 month')::date;
    END LOOP;

    -- Attach to mutable draft/rejected claim in target_month if one exists
    SELECT c.id
      INTO v_draft_claim_id
      FROM public.night_allowance_claim c
     WHERE c.tenant_id = v_tenant
       AND c.ward_id = v_ev.staff_ward_id
       AND c.settlement_month = v_target_month
       AND c.status IN ('draft', 'rejected')
       FOR UPDATE;

    v_init_status := CASE
        WHEN v_draft_claim_id IS NOT NULL THEN 'included_in_claim'
        ELSE 'pending'
    END;

    INSERT INTO public.settlement_delta_record (
        id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month,
        target_claim_id, original_record_id, original_record_kind, correction_key, delta_kind,
        delta_workload_minutes, delta_performance_minutes, delta_night_count,
        delta_amount_cents, reason, status, created_by
    )
    VALUES (
        pg_catalog.gen_random_uuid(), v_tenant, v_ev.staff_ward_id, v_ev.staff_id,
        v_ev.staff_ward_id, v_month, v_target_month, v_draft_claim_id,
        v_ev.id, 'oncall_event', 'oncall_late:' || v_ev.id::text,
        'work_hours', v_delta_minutes, v_delta_minutes, 0, 0,
        '4C 听班延迟交接自动顺延差额', v_init_status, v_created_by
    )
    ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
    RETURNING id INTO v_delta_id;

    IF v_delta_id IS NULL THEN
        SELECT id, pg_catalog.btrim(target_month), delta_workload_minutes
          INTO v_delta_id, v_existing_delta_month, v_existing_delta_minutes
          FROM public.settlement_delta_record
         WHERE tenant_id = v_tenant
           AND ward_id = v_ev.staff_ward_id
           AND correction_key = 'oncall_late:' || v_ev.id::text;
        RETURN pg_catalog.jsonb_build_object(
            'action', 'existing_delta',
            'delta_id', v_delta_id::text,
            'original_month', v_month,
            'target_month', v_existing_delta_month,
            'minutes', v_existing_delta_minutes
        );
    END IF;

    RETURN pg_catalog.jsonb_build_object(
        'action', 'created_delta',
        'delta_id', v_delta_id::text,
        'original_month', v_month,
        'target_month', v_target_month,
        'minutes', v_delta_minutes
    );
END;
$$;
REVOKE ALL ON FUNCTION public.sync_oncall_handover_work_hours(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.sync_oncall_handover_work_hours(uuid) TO nsched_app;
"""

DOWN_SQL = """
-- Restore exact 0024 definitions for guard triggers and sync_oncall_handover_work_hours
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

DROP TRIGGER IF EXISTS trg_init_comp_leave_remaining_minutes ON public.comp_leave_ledger;
DROP FUNCTION IF EXISTS public.init_comp_leave_remaining_minutes();

LOCK TABLE public.night_allowance_claim_item, public.work_hour_entry IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1
          FROM public.night_allowance_claim_item ci
          JOIN public.work_hour_entry whe
            ON whe.tenant_id = ci.tenant_id
           AND whe.id = ci.work_hour_entry_id
         WHERE whe.ward_id <> ci.ward_id
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade 0025->0024: cross-ward external-support night_allowance_claim_item '
            'rows exist; restore a compatible backup instead';
    END IF;
END $$;

DROP POLICY IF EXISTS org_work_hour_entry_select ON public.work_hour_entry;
CREATE POLICY org_work_hour_entry_select ON work_hour_entry FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_role() <> 'nurse' AND ward_id = ANY(app_read_ward_ids()))
            OR (app_actor_role() = 'nurse'
                AND app_actor_staff_id() IS NOT NULL
                AND staff_id = app_actor_staff_id())
        )
    );

ALTER TABLE public.night_allowance_claim_item
    DROP CONSTRAINT IF EXISTS night_allowance_claim_item_tenant_staff_ward_whe_fkey;

ALTER TABLE public.night_allowance_claim_item
    ADD FOREIGN KEY (tenant_id, ward_id, work_hour_entry_id)
    REFERENCES public.work_hour_entry (tenant_id, ward_id, id);

ALTER TABLE public.work_hour_entry
    DROP CONSTRAINT IF EXISTS work_hour_entry_tenant_id_staff_ward_id_id_key;

ALTER TABLE public.comp_leave_ledger
    DROP CONSTRAINT IF EXISTS comp_leave_ledger_remaining_minutes_check;
ALTER TABLE public.comp_leave_ledger
    DROP COLUMN IF EXISTS remaining_minutes;
"""


def upgrade() -> None:
    op.execute(COMP_LEAVE_UP)
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    op.execute(DOWN_SQL)
