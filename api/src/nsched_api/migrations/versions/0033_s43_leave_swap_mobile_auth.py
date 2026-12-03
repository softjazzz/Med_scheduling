"""S43: nurse self-service leave requests, shift-swap peer consent & auto-approve,
username/password authentication via SECURITY DEFINER functions, two-level support-ward
requests, and strict monotonic rule governance.

Revision ID: 0033
Revises: 0032
"""

from __future__ import annotations

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

SCHEMA_UP = """
-- 1. app_user: formal username/password auth fields (nsched_app retains 0 table write privileges)
ALTER TABLE public.app_user
    ADD COLUMN username text,
    ADD COLUMN password_hash text,
    ADD COLUMN password_updated_at timestamptz,
    ADD COLUMN failed_login_count integer NOT NULL DEFAULT 0
        CHECK (failed_login_count >= 0),
    ADD COLUMN locked_until timestamptz;

CREATE UNIQUE INDEX app_user_username_lower_uniq
    ON public.app_user (lower(username))
    WHERE username IS NOT NULL;

-- 2. ward: ward-level compliant shift-swap auto-approve toggle (default false)
ALTER TABLE public.ward
    ADD COLUMN swap_auto_approve_enabled boolean NOT NULL DEFAULT false;

-- 3. schedule_change_request: peer consent and auto-approval fields
ALTER TABLE public.schedule_change_request
    DROP CONSTRAINT IF EXISTS schedule_change_request_status_check;
ALTER TABLE public.schedule_change_request
    ADD CONSTRAINT schedule_change_request_status_check CHECK (
        status IN (
            'pending_peer', 'peer_declined', 'pending', 'approved', 'rejected', 'withdrawn'
        )
    );

ALTER TABLE public.schedule_change_request
    ADD COLUMN peer_responded_by uuid,
    ADD COLUMN peer_responded_at timestamptz,
    ADD COLUMN peer_note text,
    ADD COLUMN auto_approved boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT schedule_change_request_peer_responder_fkey
        FOREIGN KEY (tenant_id, peer_responded_by) REFERENCES public.app_user (tenant_id, id);

-- 4. rule_governance_switch: non-delegatable strict monotonic tightening toggle
ALTER TABLE public.rule_governance_switch
    ADD COLUMN enforce_strict_monotonic boolean;

-- 5. staff_support_ward: allow cross-department grants approved by nursing_dept
DO $$
DECLARE
    v_conname text;
BEGIN
    SELECT con.conname
      INTO v_conname
      FROM pg_catalog.pg_constraint con
      JOIN pg_catalog.pg_class rel ON rel.oid = con.conrelid
      JOIN pg_catalog.pg_namespace nsp ON nsp.oid = rel.relnamespace
     WHERE nsp.nspname = 'public'
       AND rel.relname = 'staff_support_ward'
       AND con.contype = 'f'
       AND con.confrelid = 'public.ward'::regclass
       AND (
           SELECT pg_catalog.array_agg(a.attname::text ORDER BY u.ord)
             FROM pg_catalog.unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
             JOIN pg_catalog.pg_attribute a
               ON a.attrelid = con.conrelid
              AND a.attnum = u.attnum
       ) = ARRAY['tenant_id', 'department_id', 'support_ward_id']::text[]
     LIMIT 1;
    IF v_conname IS NOT NULL THEN
        EXECUTE pg_catalog.format(
            'ALTER TABLE public.staff_support_ward DROP CONSTRAINT %I',
            v_conname
        );
    END IF;
END $$;

ALTER TABLE public.staff_support_ward
    ADD CONSTRAINT staff_support_ward_tenant_support_ward_fkey
        FOREIGN KEY (tenant_id, support_ward_id) REFERENCES public.ward (tenant_id, id);

-- 6. bcc_notification: extend event_type check for S43 private notifications
ALTER TABLE public.bcc_notification
    DROP CONSTRAINT IF EXISTS bcc_notification_event_type_check;
ALTER TABLE public.bcc_notification
    ADD CONSTRAINT bcc_notification_event_type_check CHECK (
        event_type IN (
            'roster_published',
            'change_request_approved',
            'change_request_rejected',
            'open_shift_approved',
            'open_shift_closed',
            'manual_bcc',
            'oncall_published',
            'oncall_called',
            'oncall_arrived',
            'oncall_handed_over',
            'night_claim_approved',
            'night_claim_rejected',
            'night_claim_settled',
            'leave_request_approved',
            'leave_request_rejected',
            'swap_peer_requested',
            'swap_peer_accepted',
            'swap_peer_declined',
            'swap_auto_approved',
            'support_request_approved',
            'support_request_rejected'
        )
    );

-- 7. leave_request: nurse self-service leave approval workflow with RLS-isolated attachment
CREATE TABLE public.leave_request (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenant (id),
    ward_id uuid NOT NULL,
    period_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    leave_type text NOT NULL DEFAULT 'annual'
        CHECK (leave_type IN ('annual', 'sick', 'personal', 'maternity', 'other')),
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    note text,
    attachment_filename text,
    attachment_content_type text CHECK (
        attachment_content_type IS NULL
        OR attachment_content_type IN ('image/png', 'image/jpeg', 'application/pdf')
    ),
    attachment_size_bytes integer CHECK (
        attachment_size_bytes IS NULL
        OR (attachment_size_bytes > 0 AND attachment_size_bytes <= 2097152)
    ),
    attachment_sha256 text,
    attachment_bytes bytea,
    status text NOT NULL DEFAULT 'pending_approval'
        CHECK (status IN ('pending_approval', 'approved', 'rejected', 'withdrawn')),
    submitted_by uuid NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    decided_by uuid,
    decided_at timestamptz,
    decision_note text,
    period_request_id uuid REFERENCES public.period_request (id),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, id),
    CHECK (
        (attachment_bytes IS NULL AND attachment_filename IS NULL
         AND attachment_content_type IS NULL AND attachment_size_bytes IS NULL)
        OR (attachment_bytes IS NOT NULL AND attachment_filename IS NOT NULL
            AND attachment_content_type IS NOT NULL AND attachment_size_bytes IS NOT NULL)
    ),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES public.ward (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id, period_id)
        REFERENCES public.schedule_period (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, ward_id, staff_id) REFERENCES public.staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, submitted_by) REFERENCES public.app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES public.app_user (tenant_id, id)
);

CREATE INDEX leave_request_period_status_idx
    ON public.leave_request (tenant_id, ward_id, period_id, status, submitted_at DESC);
CREATE INDEX leave_request_staff_idx
    ON public.leave_request (tenant_id, staff_id, submitted_at DESC);

-- 8. support_ward_request: two-level cross-ward support request & approval workflow
CREATE TABLE public.support_ward_request (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenant (id),
    staff_id uuid NOT NULL,
    home_ward_id uuid NOT NULL,
    home_department_id uuid NOT NULL,
    support_ward_id uuid NOT NULL,
    support_department_id uuid NOT NULL,
    approval_level text NOT NULL CHECK (approval_level IN ('department', 'nursing_dept')),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'withdrawn')),
    note text,
    requested_by uuid NOT NULL,
    requested_at timestamptz NOT NULL DEFAULT now(),
    decided_by uuid,
    decided_at timestamptz,
    decision_note text,
    grant_id uuid REFERENCES public.staff_support_ward (id),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, id),
    CHECK (home_ward_id <> support_ward_id),
    CHECK (
        (approval_level = 'department' AND home_department_id = support_department_id)
        OR (approval_level = 'nursing_dept' AND home_department_id <> support_department_id)
    ),
    FOREIGN KEY (tenant_id, home_ward_id, staff_id)
        REFERENCES public.staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, home_department_id, home_ward_id)
        REFERENCES public.ward (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, support_department_id, support_ward_id)
        REFERENCES public.ward (tenant_id, department_id, id),
    FOREIGN KEY (tenant_id, requested_by) REFERENCES public.app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES public.app_user (tenant_id, id)
);

CREATE UNIQUE INDEX support_ward_request_active_pending_uniq
    ON public.support_ward_request (tenant_id, staff_id, support_ward_id)
    WHERE status = 'pending';
CREATE INDEX support_ward_request_filter_idx
    ON public.support_ward_request (tenant_id, status, approval_level, requested_at DESC);
"""

RLS_UP = """
-- 1. leave_request fail-closed RLS
ALTER TABLE public.leave_request ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON public.leave_request TO nsched_app;

CREATE POLICY org_leave_request_select ON public.leave_request FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() IN (
                    'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                )
                AND ward_id = ANY(public.app_read_ward_ids())
            )
            OR (
                public.app_actor_role() = 'nurse'
                AND ward_id = ANY(public.app_read_ward_ids())
                AND public.app_actor_staff_id() IS NOT NULL
                AND staff_id = public.app_actor_staff_id()
            )
        )
    );

CREATE POLICY org_leave_request_nurse_insert ON public.leave_request FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_staff_id() IS NOT NULL
        AND staff_id = public.app_actor_staff_id()
        AND submitted_by = public.app_actor_user_id()
        AND status = 'pending_approval'
        AND period_request_id IS NULL
    );

CREATE POLICY org_leave_request_nurse_withdraw ON public.leave_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_staff_id() IS NOT NULL
        AND staff_id = public.app_actor_staff_id()
        AND status = 'pending_approval'
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_staff_id() IS NOT NULL
        AND staff_id = public.app_actor_staff_id()
        AND status = 'withdrawn'
    );

CREATE POLICY org_leave_request_manager_update ON public.leave_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(public.app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(public.app_write_ward_ids())
    );

-- 2. support_ward_request fail-closed RLS
ALTER TABLE public.support_ward_request ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON public.support_ward_request TO nsched_app;

CREATE POLICY org_support_ward_request_select ON public.support_ward_request FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND (
            home_ward_id = ANY(public.app_read_ward_ids())
            OR support_ward_id = ANY(public.app_read_ward_ids())
        )
    );

CREATE POLICY org_support_ward_request_insert ON public.support_ward_request FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND (
            home_ward_id = ANY(public.app_write_ward_ids())
            OR support_ward_id = ANY(public.app_write_ward_ids())
        )
        AND requested_by = public.app_actor_user_id()
        AND status = 'pending'
        AND grant_id IS NULL
    );

CREATE POLICY org_support_ward_request_withdraw ON public.support_ward_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND requested_by = public.app_actor_user_id()
        AND status = 'pending'
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND requested_by = public.app_actor_user_id()
        AND status = 'withdrawn'
    );

CREATE POLICY org_support_ward_request_dept_decide ON public.support_ward_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND approval_level = 'department'
        AND public.app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
        AND home_department_id = ANY(public.app_write_department_ids())
        AND home_ward_id = ANY(public.app_write_ward_ids())
        AND support_ward_id = ANY(public.app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND approval_level = 'department'
        AND public.app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
        AND home_department_id = ANY(public.app_write_department_ids())
        AND home_ward_id = ANY(public.app_write_ward_ids())
        AND support_ward_id = ANY(public.app_write_ward_ids())
    );

CREATE POLICY org_support_ward_request_nursing_decide ON public.support_ward_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND approval_level = 'nursing_dept'
        AND public.app_actor_role() = 'nursing_dept'
        AND home_ward_id = ANY(public.app_write_ward_ids())
        AND support_ward_id = ANY(public.app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND approval_level = 'nursing_dept'
        AND public.app_actor_role() = 'nursing_dept'
        AND home_ward_id = ANY(public.app_write_ward_ids())
        AND support_ward_id = ANY(public.app_write_ward_ids())
    );

-- 3. schedule_change_request incremental RLS for peer consent & controlled worker auto-approve
DROP POLICY IF EXISTS org_change_request_select ON public.schedule_change_request;
CREATE POLICY org_change_request_select ON public.schedule_change_request FOR SELECT
    USING (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() IN (
                    'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept',
                    'worker'
                )
                AND ward_id = ANY(public.app_read_ward_ids())
            )
            OR (
                public.app_actor_role() = 'nurse'
                AND ward_id = ANY(public.app_read_ward_ids())
                AND public.app_actor_staff_id() IS NOT NULL
                AND (
                    requester_staff_id = public.app_actor_staff_id()
                    OR target_staff_id = public.app_actor_staff_id()
                )
            )
        )
    );

DROP POLICY IF EXISTS org_change_request_insert ON public.schedule_change_request;
CREATE POLICY org_change_request_insert ON public.schedule_change_request FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND (
            (
                public.app_actor_role() IN (
                    'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                )
                AND ward_id = ANY(public.app_write_ward_ids())
                AND status IN ('pending', 'pending_peer')
            )
            OR (
                public.app_actor_role() = 'nurse'
                AND ward_id = ANY(public.app_read_ward_ids())
                AND public.app_actor_staff_id() IS NOT NULL
                AND requester_staff_id = public.app_actor_staff_id()
                AND submitted_by = public.app_actor_user_id()
                AND status IN ('pending', 'pending_peer')
            )
        )
    );

DROP POLICY IF EXISTS org_change_request_nurse_withdraw ON public.schedule_change_request;
CREATE POLICY org_change_request_nurse_withdraw ON public.schedule_change_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_staff_id() IS NOT NULL
        AND status IN ('pending', 'pending_peer')
        AND requester_staff_id = public.app_actor_staff_id()
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_staff_id() IS NOT NULL
        AND status = 'withdrawn'
        AND requester_staff_id = public.app_actor_staff_id()
    );

CREATE POLICY org_change_request_nurse_peer_respond ON public.schedule_change_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_staff_id() IS NOT NULL
        AND status = 'pending_peer'
        AND target_staff_id = public.app_actor_staff_id()
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_staff_id() IS NOT NULL
        AND status IN ('pending', 'peer_declined')
        AND target_staff_id = public.app_actor_staff_id()
        AND peer_responded_by = public.app_actor_user_id()
        AND peer_responded_at IS NOT NULL
    );

CREATE POLICY org_change_request_worker_update ON public.schedule_change_request FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
        AND status = 'pending'
        AND peer_responded_by IS NOT NULL
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
        AND status = 'approved'
        AND auto_approved IS TRUE
    );

-- 4. Narrow worker policies on work_hour_entry / settlement_delta_record for auto-approve sync
CREATE POLICY org_work_hour_entry_worker_insert ON public.work_hour_entry FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
    );

CREATE POLICY org_work_hour_entry_worker_update ON public.work_hour_entry FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
    );

CREATE POLICY org_settlement_delta_worker_insert ON public.settlement_delta_record FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
    );

CREATE POLICY org_settlement_delta_worker_update ON public.settlement_delta_record FOR UPDATE
    USING (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'worker'
        AND ward_id = ANY(public.app_write_ward_ids())
    );

-- 5. bcc_notification: allow nurse swap peer notifications for own ward
CREATE POLICY org_bcc_insert_s43_nurse_swap ON public.bcc_notification FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND public.app_actor_role() = 'nurse'
        AND ward_id = ANY(public.app_read_ward_ids())
        AND public.app_actor_user_id() IS NOT NULL
        AND public.app_actor_staff_id() IS NOT NULL
        AND created_by = public.app_actor_user_id()
        AND event_type IN (
            'swap_peer_requested',
            'swap_peer_accepted',
            'swap_peer_declined',
            'swap_auto_approved'
        )
    );

-- 6. audit_event: allow self-service auth / support-request tenant-scoped audit inserts
CREATE POLICY org_audit_s43_self_insert ON public.audit_event FOR INSERT
    WITH CHECK (
        tenant_id = public.app_current_tenant()
        AND ward_id IS NULL
        AND public.app_actor_user_id() IS NOT NULL
        AND actor_user_id = public.app_actor_user_id()
        AND action IN (
            'auth.change_password',
            'auth.admin_set_credentials',
            'support_ward_request.create',
            'support_ward_request.withdraw',
            'support_ward_request.approve',
            'support_ward_request.reject'
        )
    );
"""

FUNCTIONS_AND_TRIGGERS_UP = """
-- 1. Anti-tampering trigger for nurse updates on leave_request
CREATE OR REPLACE FUNCTION public.guard_leave_request_nurse_columns()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF public.app_actor_role() <> 'nurse' THEN
        RETURN NEW;
    END IF;

    IF NEW.status <> 'withdrawn'
       OR OLD.status <> 'pending_approval'
       OR NEW.version IS DISTINCT FROM (OLD.version + 1)
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.ward_id IS DISTINCT FROM OLD.ward_id
       OR NEW.period_id IS DISTINCT FROM OLD.period_id
       OR NEW.staff_id IS DISTINCT FROM OLD.staff_id
       OR NEW.leave_type IS DISTINCT FROM OLD.leave_type
       OR NEW.start_date IS DISTINCT FROM OLD.start_date
       OR NEW.end_date IS DISTINCT FROM OLD.end_date
       OR NEW.note IS DISTINCT FROM OLD.note
       OR NEW.attachment_filename IS DISTINCT FROM OLD.attachment_filename
       OR NEW.attachment_content_type IS DISTINCT FROM OLD.attachment_content_type
       OR NEW.attachment_size_bytes IS DISTINCT FROM OLD.attachment_size_bytes
       OR NEW.attachment_sha256 IS DISTINCT FROM OLD.attachment_sha256
       OR NEW.attachment_bytes IS DISTINCT FROM OLD.attachment_bytes
       OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
       OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
       OR NEW.decided_by IS DISTINCT FROM OLD.decided_by
       OR NEW.decided_at IS DISTINCT FROM OLD.decided_at
       OR NEW.decision_note IS DISTINCT FROM OLD.decision_note
       OR NEW.period_request_id IS DISTINCT FROM OLD.period_request_id
    THEN
        RAISE EXCEPTION 'Nurse may only withdraw own pending leave_request'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_leave_request_nurse_guard
    BEFORE UPDATE ON public.leave_request
    FOR EACH ROW EXECUTE FUNCTION public.guard_leave_request_nurse_columns();

-- 2. Anti-tampering trigger for nurse updates on schedule_change_request
CREATE OR REPLACE FUNCTION public.guard_change_request_nurse_columns()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF public.app_actor_role() <> 'nurse' THEN
        RETURN NEW;
    END IF;

    IF NEW.version IS DISTINCT FROM (OLD.version + 1)
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.ward_id IS DISTINCT FROM OLD.ward_id
       OR NEW.period_id IS DISTINCT FROM OLD.period_id
       OR NEW.request_type IS DISTINCT FROM OLD.request_type
       OR NEW.requester_staff_id IS DISTINCT FROM OLD.requester_staff_id
       OR NEW.target_staff_id IS DISTINCT FROM OLD.target_staff_id
       OR NEW.target_date IS DISTINCT FROM OLD.target_date
       OR NEW.end_date IS DISTINCT FROM OLD.end_date
       OR NEW.base_roster_version IS DISTINCT FROM OLD.base_roster_version
       OR NEW.payload IS DISTINCT FROM OLD.payload
       OR NEW.note IS DISTINCT FROM OLD.note
       OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by
       OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
       OR NEW.decided_by IS DISTINCT FROM OLD.decided_by
       OR NEW.decided_at IS DISTINCT FROM OLD.decided_at
       OR NEW.decision_note IS DISTINCT FROM OLD.decision_note
       OR NEW.applied_roster_version IS DISTINCT FROM OLD.applied_roster_version
       OR NEW.auto_approved IS DISTINCT FROM OLD.auto_approved
       OR NEW.status NOT IN ('withdrawn', 'pending', 'peer_declined')
    THEN
        RAISE EXCEPTION 'Nurse may not alter immutable change_request fields or forge approval'
            USING ERRCODE = '42501';
    END IF;

    IF NEW.status = 'withdrawn' THEN
        IF NEW.peer_responded_by IS DISTINCT FROM OLD.peer_responded_by
           OR NEW.peer_responded_at IS DISTINCT FROM OLD.peer_responded_at
           OR NEW.peer_note IS DISTINCT FROM OLD.peer_note
        THEN
            RAISE EXCEPTION 'Nurse withdraw may not alter peer response fields'
                USING ERRCODE = '42501';
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_change_request_nurse_guard
    BEFORE UPDATE ON public.schedule_change_request
    FOR EACH ROW EXECUTE FUNCTION public.guard_change_request_nurse_columns();

-- 3. Pre-auth SECURITY DEFINER functions (nsched_app keeps 0 writes on app_user/api_token)

-- 3a. auth_record_login_failure
CREATE OR REPLACE FUNCTION public.auth_record_login_failure(
    p_user_id uuid,
    p_max_attempts integer,
    p_lock_minutes integer
)
RETURNS TABLE (failed_login_count integer, locked_until timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_count integer;
    v_locked timestamptz;
BEGIN
    IF p_user_id IS NULL OR p_max_attempts IS NULL OR p_max_attempts < 1
       OR p_lock_minutes IS NULL OR p_lock_minutes < 1
    THEN
        RAISE EXCEPTION 'Invalid login failure parameters'
            USING ERRCODE = '22023';
    END IF;

    UPDATE public.app_user u
       SET failed_login_count = CASE
               WHEN u.locked_until IS NOT NULL AND u.locked_until <= now() THEN 1
               ELSE u.failed_login_count + 1
           END,
           locked_until = CASE
               WHEN (
                   CASE
                       WHEN u.locked_until IS NOT NULL AND u.locked_until <= now() THEN 1
                       ELSE u.failed_login_count + 1
                   END
               ) >= p_max_attempts
               THEN now() + pg_catalog.make_interval(mins => p_lock_minutes)
               ELSE NULL
           END
     WHERE u.id = p_user_id
       AND u.active
    RETURNING u.failed_login_count, u.locked_until
      INTO v_count, v_locked;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    failed_login_count := v_count;
    locked_until := v_locked;
    RETURN NEXT;
END;
$$;
REVOKE ALL ON FUNCTION public.auth_record_login_failure(uuid, integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auth_record_login_failure(uuid, integer, integer) TO nsched_app;

-- 3b. auth_complete_login
CREATE OR REPLACE FUNCTION public.auth_complete_login(
    p_user_id uuid,
    p_token_hash text,
    p_expires_at timestamptz
)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid;
BEGIN
    IF p_user_id IS NULL OR p_token_hash IS NULL OR pg_catalog.btrim(p_token_hash) = ''
       OR p_expires_at IS NULL
    THEN
        RAISE EXCEPTION 'Invalid login completion parameters'
            USING ERRCODE = '22023';
    END IF;

    SELECT u.tenant_id
      INTO v_tenant
      FROM public.app_user u
     WHERE u.id = p_user_id
       AND u.active
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Active user not found'
            USING ERRCODE = '42501';
    END IF;

    UPDATE public.app_user
       SET failed_login_count = 0,
           locked_until = NULL
     WHERE id = p_user_id
       AND tenant_id = v_tenant;

    INSERT INTO public.api_token (token_hash, tenant_id, user_id, expires_at)
    VALUES (p_token_hash, v_tenant, p_user_id, p_expires_at);
END;
$$;
REVOKE ALL ON FUNCTION public.auth_complete_login(uuid, text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auth_complete_login(uuid, text, timestamptz) TO nsched_app;

-- 3c. auth_revoke_token
CREATE OR REPLACE FUNCTION public.auth_revoke_token(p_token_hash text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_actor uuid := public.app_actor_user_id();
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL
       OR p_token_hash IS NULL OR pg_catalog.btrim(p_token_hash) = ''
    THEN
        RAISE EXCEPTION 'Missing actor context for token revocation'
            USING ERRCODE = '42501';
    END IF;

    UPDATE public.api_token
       SET revoked_at = now()
     WHERE token_hash = p_token_hash
       AND tenant_id = v_tenant
       AND user_id = v_actor
       AND revoked_at IS NULL;

    RETURN FOUND;
END;
$$;
REVOKE ALL ON FUNCTION public.auth_revoke_token(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auth_revoke_token(text) TO nsched_app;

-- 3d. auth_set_own_password
CREATE OR REPLACE FUNCTION public.auth_set_own_password(p_password_hash text)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_actor uuid := public.app_actor_user_id();
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL
       OR p_password_hash IS NULL OR pg_catalog.btrim(p_password_hash) = ''
    THEN
        RAISE EXCEPTION 'Missing actor context for password update'
            USING ERRCODE = '42501';
    END IF;

    UPDATE public.app_user
       SET password_hash = p_password_hash,
           password_updated_at = now(),
           failed_login_count = 0,
           locked_until = NULL
     WHERE id = v_actor
       AND tenant_id = v_tenant
       AND active;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Active user not found for password update'
            USING ERRCODE = '42501';
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION public.auth_set_own_password(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auth_set_own_password(text) TO nsched_app;

-- 3e. auth_admin_set_credentials
CREATE OR REPLACE FUNCTION public.auth_admin_set_credentials(
    p_target_user_id uuid,
    p_username text,
    p_password_hash text
)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_actor uuid := public.app_actor_user_id();
    v_role text := public.app_actor_role();
    v_target_role text;
    v_target_staff_id uuid;
    v_write_wards uuid[] := public.app_write_ward_ids();
    v_clean_username text;
    v_in_scope boolean := false;
BEGIN
    IF v_tenant IS NULL OR v_actor IS NULL OR p_target_user_id IS NULL
       OR (v_role IN ('nursing_dept', 'dept_head_nurse', 'head_nurse')) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'ROLE_FORBIDDEN'
            USING ERRCODE = '42501';
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM public.app_user u
         WHERE u.id = v_actor
           AND u.tenant_id = v_tenant
           AND u.active
           AND u.role = v_role
    ) THEN
        RAISE EXCEPTION 'ROLE_FORBIDDEN'
            USING ERRCODE = '42501';
    END IF;

    SELECT u.role, u.staff_id
      INTO v_target_role, v_target_staff_id
      FROM public.app_user u
     WHERE u.id = p_target_user_id
       AND u.tenant_id = v_tenant
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'USER_NOT_FOUND'
            USING ERRCODE = 'P0002';
    END IF;

    IF v_role = 'head_nurse' THEN
        IF v_target_role <> 'nurse' THEN
            RAISE EXCEPTION 'ROLE_FORBIDDEN'
                USING ERRCODE = '42501';
        END IF;
        v_in_scope := EXISTS (
            SELECT 1 FROM public.user_ward uw
             WHERE uw.tenant_id = v_tenant
               AND uw.user_id = p_target_user_id
               AND uw.ward_id = ANY(v_write_wards)
        ) OR (
            v_target_staff_id IS NOT NULL AND EXISTS (
                SELECT 1 FROM public.staff st
                 WHERE st.tenant_id = v_tenant
                   AND st.id = v_target_staff_id
                   AND st.ward_id = ANY(v_write_wards)
            )
        );
        IF v_in_scope IS NOT TRUE THEN
            RAISE EXCEPTION 'WARD_FORBIDDEN'
                USING ERRCODE = '42501';
        END IF;
    ELSIF v_role = 'dept_head_nurse' THEN
        IF v_target_role NOT IN ('head_nurse', 'scheduler_specialist', 'nurse') THEN
            RAISE EXCEPTION 'ROLE_FORBIDDEN'
                USING ERRCODE = '42501';
        END IF;
        v_in_scope := EXISTS (
            SELECT 1 FROM public.user_ward uw
             WHERE uw.tenant_id = v_tenant
               AND uw.user_id = p_target_user_id
               AND uw.ward_id = ANY(v_write_wards)
        ) OR (
            v_target_staff_id IS NOT NULL AND EXISTS (
                SELECT 1 FROM public.staff st
                 WHERE st.tenant_id = v_tenant
                   AND st.id = v_target_staff_id
                   AND st.ward_id = ANY(v_write_wards)
            )
        ) OR EXISTS (
            SELECT 1 FROM public.user_org_scope uos
             WHERE uos.tenant_id = v_tenant
               AND uos.user_id = p_target_user_id
               AND uos.revoked_at IS NULL
               AND uos.scope_level = 'ward'
               AND uos.scope_id = ANY(v_write_wards)
        );
        IF v_in_scope IS NOT TRUE THEN
            RAISE EXCEPTION 'WARD_FORBIDDEN'
                USING ERRCODE = '42501';
        END IF;
    ELSIF v_role = 'nursing_dept' THEN
        IF public.app_has_tenant_write_scope() IS NOT TRUE THEN
            IF v_target_role = 'nursing_dept' AND p_target_user_id <> v_actor THEN
                RAISE EXCEPTION 'ROLE_FORBIDDEN'
                    USING ERRCODE = '42501';
            END IF;
            v_in_scope := (p_target_user_id = v_actor) OR EXISTS (
                SELECT 1 FROM public.user_ward uw
                 WHERE uw.tenant_id = v_tenant
                   AND uw.user_id = p_target_user_id
                   AND uw.ward_id = ANY(v_write_wards)
            ) OR (
                v_target_staff_id IS NOT NULL AND EXISTS (
                    SELECT 1 FROM public.staff st
                     WHERE st.tenant_id = v_tenant
                       AND st.id = v_target_staff_id
                       AND st.ward_id = ANY(v_write_wards)
                )
            ) OR EXISTS (
                SELECT 1 FROM public.user_org_scope uos
                 WHERE uos.tenant_id = v_tenant
                   AND uos.user_id = p_target_user_id
                   AND uos.revoked_at IS NULL
                   AND (
                       (uos.scope_level = 'ward' AND uos.scope_id = ANY(v_write_wards))
                       OR (uos.scope_level = 'department'
                           AND uos.scope_id = ANY(public.app_write_department_ids()))
                       OR (uos.scope_level = 'campus'
                           AND uos.scope_id = ANY(public.app_write_campus_ids()))
                   )
            );
            IF v_in_scope IS NOT TRUE THEN
                RAISE EXCEPTION 'WARD_FORBIDDEN'
                    USING ERRCODE = '42501';
            END IF;
        END IF;
    END IF;

    v_clean_username := NULL;
    IF p_username IS NOT NULL THEN
        v_clean_username := pg_catalog.btrim(p_username);
        IF v_clean_username = '' THEN
            RAISE EXCEPTION 'INVALID_USERNAME'
                USING ERRCODE = '22023';
        END IF;
        IF EXISTS (
            SELECT 1
              FROM public.app_user u
             WHERE lower(u.username) = lower(v_clean_username)
               AND u.id <> p_target_user_id
        ) THEN
            RAISE EXCEPTION 'USERNAME_TAKEN'
                USING ERRCODE = '23505';
        END IF;
    END IF;

    UPDATE public.app_user
       SET username = coalesce(v_clean_username, username),
           password_hash = coalesce(p_password_hash, password_hash),
           password_updated_at = CASE
               WHEN p_password_hash IS NOT NULL THEN now()
               ELSE password_updated_at
           END,
           failed_login_count = CASE
               WHEN p_password_hash IS NOT NULL THEN 0
               ELSE failed_login_count
           END,
           locked_until = CASE
               WHEN p_password_hash IS NOT NULL THEN NULL
               ELSE locked_until
           END
     WHERE id = p_target_user_id
       AND tenant_id = v_tenant;
END;
$$;
REVOKE ALL ON FUNCTION public.auth_admin_set_credentials(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auth_admin_set_credentials(uuid, text, text) TO nsched_app;

-- 4. Read-only same-tenant ward directory for manager support-ward request creation & display
CREATE OR REPLACE FUNCTION public.tenant_ward_directory()
RETURNS TABLE (
    ward_id uuid,
    ward_code text,
    ward_name text,
    department_id uuid,
    department_code text,
    department_name text
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    v_tenant uuid := public.app_current_tenant();
    v_role text := public.app_actor_role();
BEGIN
    IF v_tenant IS NULL
       OR (v_role IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')) IS NOT TRUE
    THEN
        RETURN;
    END IF;

    RETURN QUERY
    SELECT w.id AS ward_id,
           w.code::text AS ward_code,
           w.name::text AS ward_name,
           w.department_id,
           d.code::text AS department_code,
           d.name::text AS department_name
      FROM public.ward w
      LEFT JOIN public.department d
        ON d.id = w.department_id
       AND d.tenant_id = w.tenant_id
     WHERE w.tenant_id = v_tenant
     ORDER BY d.code NULLS LAST, w.code;
END;
$$;
REVOKE ALL ON FUNCTION public.tenant_ward_directory() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.tenant_ward_directory() TO nsched_app;
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)
    op.execute(FUNCTIONS_AND_TRIGGERS_UP)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE public.leave_request,
                   public.support_ward_request,
                   public.app_user,
                   public.ward,
                   public.schedule_change_request,
                   public.rule_governance_switch,
                   public.staff_support_ward,
                   public.bcc_notification
            IN ACCESS EXCLUSIVE MODE;

        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM public.leave_request)
               OR EXISTS (SELECT 1 FROM public.support_ward_request)
               OR EXISTS (
                   SELECT 1 FROM public.app_user
                    WHERE username IS NOT NULL
                       OR password_hash IS NOT NULL
                       OR password_updated_at IS NOT NULL
                       OR failed_login_count > 0
                       OR locked_until IS NOT NULL
               )
               OR EXISTS (
                   SELECT 1 FROM public.ward
                    WHERE swap_auto_approve_enabled IS TRUE
               )
               OR EXISTS (
                   SELECT 1 FROM public.schedule_change_request
                    WHERE status IN ('pending_peer', 'peer_declined')
                       OR peer_responded_by IS NOT NULL
                       OR peer_responded_at IS NOT NULL
                       OR peer_note IS NOT NULL
                       OR auto_approved IS TRUE
               )
               OR EXISTS (
                   SELECT 1 FROM public.rule_governance_switch
                    WHERE enforce_strict_monotonic IS NOT NULL
               )
               OR EXISTS (
                   SELECT 1
                     FROM public.staff_support_ward ssw
                     JOIN public.ward sw
                       ON sw.id = ssw.support_ward_id
                      AND sw.tenant_id = ssw.tenant_id
                    WHERE sw.department_id IS DISTINCT FROM ssw.department_id
               )
               OR EXISTS (
                   SELECT 1 FROM public.bcc_notification
                    WHERE event_type IN (
                        'leave_request_approved',
                        'leave_request_rejected',
                        'swap_peer_requested',
                        'swap_peer_accepted',
                        'swap_peer_declined',
                        'swap_auto_approved',
                        'support_request_approved',
                        'support_request_rejected'
                    )
               )
            THEN
                RAISE EXCEPTION 'Cannot downgrade 0033->0032 while S43 data exists';
            END IF;
        END $$;
    """)

    op.execute("""
        -- Drop triggers and functions
        DROP TRIGGER IF EXISTS trg_leave_request_nurse_guard ON public.leave_request;
        DROP FUNCTION IF EXISTS public.guard_leave_request_nurse_columns();
        DROP TRIGGER IF EXISTS trg_change_request_nurse_guard ON public.schedule_change_request;
        DROP FUNCTION IF EXISTS public.guard_change_request_nurse_columns();

        DROP FUNCTION IF EXISTS public.tenant_ward_directory();
        DROP FUNCTION IF EXISTS public.auth_admin_set_credentials(uuid, text, text);
        DROP FUNCTION IF EXISTS public.auth_set_own_password(text);
        DROP FUNCTION IF EXISTS public.auth_revoke_token(text);
        DROP FUNCTION IF EXISTS public.auth_complete_login(uuid, text, timestamptz);
        DROP FUNCTION IF EXISTS public.auth_record_login_failure(uuid, integer, integer);

        -- Drop new policies on existing tables and restore 0032 policies
        DROP POLICY IF EXISTS org_audit_s43_self_insert ON public.audit_event;
        DROP POLICY IF EXISTS org_bcc_insert_s43_nurse_swap ON public.bcc_notification;
        DROP POLICY IF EXISTS org_settlement_delta_worker_update ON public.settlement_delta_record;
        DROP POLICY IF EXISTS org_settlement_delta_worker_insert ON public.settlement_delta_record;
        DROP POLICY IF EXISTS org_work_hour_entry_worker_update ON public.work_hour_entry;
        DROP POLICY IF EXISTS org_work_hour_entry_worker_insert ON public.work_hour_entry;

        DROP POLICY IF EXISTS org_change_request_worker_update ON public.schedule_change_request;
        DROP POLICY IF EXISTS org_change_request_nurse_peer_respond
            ON public.schedule_change_request;
        DROP POLICY IF EXISTS org_change_request_nurse_withdraw ON public.schedule_change_request;
        DROP POLICY IF EXISTS org_change_request_insert ON public.schedule_change_request;
        DROP POLICY IF EXISTS org_change_request_select ON public.schedule_change_request;

        CREATE POLICY org_change_request_select ON public.schedule_change_request FOR SELECT
            USING (
                tenant_id = public.app_current_tenant()
                AND (
                    (
                        public.app_actor_role() IN (
                            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                        )
                        AND ward_id = ANY(public.app_read_ward_ids())
                    )
                    OR (
                        public.app_actor_role() = 'nurse'
                        AND ward_id = ANY(public.app_read_ward_ids())
                        AND public.app_actor_staff_id() IS NOT NULL
                        AND (
                            requester_staff_id = public.app_actor_staff_id()
                            OR target_staff_id = public.app_actor_staff_id()
                        )
                    )
                )
            );

        CREATE POLICY org_change_request_insert ON public.schedule_change_request FOR INSERT
            WITH CHECK (
                tenant_id = public.app_current_tenant()
                AND (
                    (
                        public.app_actor_role() IN (
                            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                        )
                        AND ward_id = ANY(public.app_write_ward_ids())
                    )
                    OR (
                        public.app_actor_role() = 'nurse'
                        AND ward_id = ANY(public.app_read_ward_ids())
                        AND public.app_actor_staff_id() IS NOT NULL
                        AND requester_staff_id = public.app_actor_staff_id()
                        AND submitted_by = public.app_actor_user_id()
                        AND status = 'pending'
                    )
                )
            );

        CREATE POLICY org_change_request_nurse_withdraw ON public.schedule_change_request FOR UPDATE
            USING (
                tenant_id = public.app_current_tenant()
                AND public.app_actor_role() = 'nurse'
                AND ward_id = ANY(public.app_read_ward_ids())
                AND public.app_actor_staff_id() IS NOT NULL
                AND status = 'pending'
                AND requester_staff_id = public.app_actor_staff_id()
            )
            WITH CHECK (
                tenant_id = public.app_current_tenant()
                AND public.app_actor_role() = 'nurse'
                AND ward_id = ANY(public.app_read_ward_ids())
                AND public.app_actor_staff_id() IS NOT NULL
                AND status = 'withdrawn'
                AND requester_staff_id = public.app_actor_staff_id()
            );

        -- Drop new tables
        DROP TABLE IF EXISTS public.support_ward_request;
        DROP TABLE IF EXISTS public.leave_request;

        -- Restore bcc_notification constraint
        ALTER TABLE public.bcc_notification
            DROP CONSTRAINT IF EXISTS bcc_notification_event_type_check;
        ALTER TABLE public.bcc_notification
            ADD CONSTRAINT bcc_notification_event_type_check CHECK (
                event_type IN (
                    'roster_published',
                    'change_request_approved',
                    'change_request_rejected',
                    'open_shift_approved',
                    'open_shift_closed',
                    'manual_bcc',
                    'oncall_published',
                    'oncall_called',
                    'oncall_arrived',
                    'oncall_handed_over',
                    'night_claim_approved',
                    'night_claim_rejected',
                    'night_claim_settled'
                )
            );

        -- Restore staff_support_ward same-department FK
        ALTER TABLE public.staff_support_ward
            DROP CONSTRAINT IF EXISTS staff_support_ward_tenant_support_ward_fkey;
        ALTER TABLE public.staff_support_ward
            ADD CONSTRAINT staff_support_ward_tenant_id_department_id_support_ward_id_fkey
                FOREIGN KEY (tenant_id, department_id, support_ward_id)
                REFERENCES public.ward (tenant_id, department_id, id);

        -- Drop new columns on existing tables
        ALTER TABLE public.rule_governance_switch
            DROP COLUMN IF EXISTS enforce_strict_monotonic;

        ALTER TABLE public.schedule_change_request
            DROP CONSTRAINT IF EXISTS schedule_change_request_peer_responder_fkey,
            DROP COLUMN IF EXISTS auto_approved,
            DROP COLUMN IF EXISTS peer_note,
            DROP COLUMN IF EXISTS peer_responded_at,
            DROP COLUMN IF EXISTS peer_responded_by;
        ALTER TABLE public.schedule_change_request
            DROP CONSTRAINT IF EXISTS schedule_change_request_status_check;
        ALTER TABLE public.schedule_change_request
            ADD CONSTRAINT schedule_change_request_status_check CHECK (
                status IN ('pending', 'approved', 'rejected', 'withdrawn')
            );

        ALTER TABLE public.ward
            DROP COLUMN IF EXISTS swap_auto_approve_enabled;

        DROP INDEX IF EXISTS public.app_user_username_lower_uniq;
        ALTER TABLE public.app_user
            DROP COLUMN IF EXISTS locked_until,
            DROP COLUMN IF EXISTS failed_login_count,
            DROP COLUMN IF EXISTS password_updated_at,
            DROP COLUMN IF EXISTS password_hash,
            DROP COLUMN IF EXISTS username;
    """)
