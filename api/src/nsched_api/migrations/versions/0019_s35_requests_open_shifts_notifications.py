"""S35 (4B): change requests, leave coverage rules, open shifts, BCC notifications, and nurse RLS.

Revision ID: 0019
Revises: 0018
"""

from __future__ import annotations

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

SCHEMA_UP = """
ALTER TABLE schedule_period
    ADD COLUMN preference_deadline_at timestamptz;

CREATE TABLE schedule_change_request (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    period_id uuid NOT NULL,
    request_type text NOT NULL CHECK (
        request_type IN (
            'roster_change', 'overtime_comp', 'shift_swap', 'oncall_swap', 'standalone_oncall'
        )
    ),
    requester_staff_id uuid NOT NULL,
    target_staff_id uuid,
    target_date date NOT NULL,
    end_date date CHECK (end_date IS NULL OR end_date >= target_date),
    base_roster_version integer NOT NULL CHECK (base_roster_version >= 1),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    note text,
    status text NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'approved', 'rejected', 'withdrawn')
    ),
    submitted_by uuid NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    decided_by uuid,
    decided_at timestamptz,
    decision_note text,
    applied_roster_version integer CHECK (
        applied_roster_version IS NULL OR applied_roster_version >= 1
    ),
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id, period_id) REFERENCES schedule_period (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, ward_id, requester_staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, ward_id, target_staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, submitted_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX schedule_change_request_filter_idx
    ON schedule_change_request (tenant_id, ward_id, status, request_type, submitted_at DESC);
CREATE INDEX schedule_change_request_period_idx
    ON schedule_change_request (tenant_id, period_id, submitted_at DESC);
CREATE INDEX schedule_change_request_requester_idx
    ON schedule_change_request (tenant_id, requester_staff_id, submitted_at DESC);

CREATE TABLE ward_leave_coverage_rule (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    rule_kind text NOT NULL CHECK (rule_kind IN ('embargo', 'min_on_duty')),
    name text NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL CHECK (end_date >= start_date),
    min_total_on_duty integer CHECK (min_total_on_duty IS NULL OR min_total_on_duty >= 0),
    min_senior_n3 integer CHECK (min_senior_n3 IS NULL OR min_senior_n3 >= 0),
    min_mentor_count integer CHECK (min_mentor_count IS NULL OR min_mentor_count >= 0),
    active boolean NOT NULL DEFAULT true,
    version integer NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    CHECK (
        (rule_kind = 'embargo')
        OR (coalesce(min_total_on_duty, min_senior_n3, min_mentor_count) IS NOT NULL)
    ),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX ward_leave_coverage_rule_active_idx
    ON ward_leave_coverage_rule (tenant_id, ward_id, start_date, end_date)
    WHERE active;

CREATE TABLE open_shift (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    period_id uuid NOT NULL,
    work_date date NOT NULL,
    shift_code text NOT NULL,
    slot text NOT NULL DEFAULT 'primary' CHECK (
        slot IN ('primary', 'standby', 'oncall_tier2', 'oncall_tier3')
    ),
    source_staff_id uuid,
    base_roster_version integer NOT NULL CHECK (base_roster_version >= 1),
    note text,
    status text NOT NULL DEFAULT 'open' CHECK (
        status IN ('open', 'claimed', 'approved', 'closed')
    ),
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    claimed_by_staff_id uuid,
    claimed_by_user_id uuid,
    claimed_at timestamptz,
    approved_by uuid,
    approved_at timestamptz,
    applied_roster_version integer CHECK (
        applied_roster_version IS NULL OR applied_roster_version >= 1
    ),
    closed_by uuid,
    closed_at timestamptz,
    close_reason text,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id, period_id) REFERENCES schedule_period (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, ward_id, source_staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, ward_id, claimed_by_staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, claimed_by_user_id) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, approved_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, closed_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX open_shift_active_slot_uniq
    ON open_shift (
        period_id,
        work_date,
        shift_code,
        slot,
        coalesce(source_staff_id, '00000000-0000-0000-0000-000000000000'::uuid)
    )
    WHERE status IN ('open', 'claimed');

CREATE INDEX open_shift_period_status_idx
    ON open_shift (tenant_id, period_id, status, work_date);

CREATE TABLE bcc_notification (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    recipient_user_id uuid NOT NULL,
    recipient_staff_id uuid,
    event_type text NOT NULL CHECK (
        event_type IN (
            'roster_published',
            'change_request_approved',
            'change_request_rejected',
            'open_shift_approved',
            'open_shift_closed',
            'manual_bcc'
        )
    ),
    ref_type text NOT NULL,
    ref_id text NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    read_at timestamptz,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, recipient_user_id) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id, recipient_staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX bcc_notification_recipient_idx
    ON bcc_notification (tenant_id, recipient_user_id, created_at DESC);
CREATE INDEX bcc_notification_unread_idx
    ON bcc_notification (tenant_id, recipient_user_id)
    WHERE read_at IS NULL;
"""

RLS_UP = """
ALTER TABLE schedule_change_request ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON schedule_change_request TO nsched_app;

CREATE POLICY org_change_request_select ON schedule_change_request FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (
                app_actor_role() IN (
                    'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                )
                AND ward_id = ANY(app_read_ward_ids())
            )
            OR (
                app_actor_role() = 'nurse'
                AND ward_id = ANY(app_read_ward_ids())
                AND app_actor_staff_id() IS NOT NULL
                AND (
                    requester_staff_id = app_actor_staff_id()
                    OR target_staff_id = app_actor_staff_id()
                )
            )
        )
    );

CREATE POLICY org_change_request_insert ON schedule_change_request FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (
                app_actor_role() IN (
                    'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                )
                AND ward_id = ANY(app_write_ward_ids())
            )
            OR (
                app_actor_role() = 'nurse'
                AND ward_id = ANY(app_read_ward_ids())
                AND app_actor_staff_id() IS NOT NULL
                AND requester_staff_id = app_actor_staff_id()
                AND submitted_by = app_actor_user_id()
                AND status = 'pending'
            )
        )
    );

CREATE POLICY org_change_request_manager_update ON schedule_change_request FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_change_request_nurse_withdraw ON schedule_change_request FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND status = 'pending'
        AND requester_staff_id = app_actor_staff_id()
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND status = 'withdrawn'
        AND requester_staff_id = app_actor_staff_id()
    );

ALTER TABLE ward_leave_coverage_rule ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON ward_leave_coverage_rule TO nsched_app;

CREATE POLICY org_leave_coverage_select ON ward_leave_coverage_rule FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND ward_id = ANY(app_read_ward_ids())
    );

CREATE POLICY org_leave_coverage_insert ON ward_leave_coverage_rule FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_leave_coverage_update ON ward_leave_coverage_rule FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    );

ALTER TABLE open_shift ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON open_shift TO nsched_app;

CREATE POLICY org_open_shift_select ON open_shift FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND ward_id = ANY(app_read_ward_ids())
    );

CREATE POLICY org_open_shift_insert ON open_shift FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_open_shift_manager_update ON open_shift FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_open_shift_nurse_claim ON open_shift FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND status = 'open'
        AND claimed_by_staff_id IS NULL
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND status = 'claimed'
        AND claimed_by_staff_id = app_actor_staff_id()
        AND claimed_by_user_id = app_actor_user_id()
    );

CREATE POLICY org_open_shift_nurse_withdraw ON open_shift FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND status = 'claimed'
        AND claimed_by_staff_id = app_actor_staff_id()
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND status = 'open'
        AND claimed_by_staff_id IS NULL
        AND claimed_by_user_id IS NULL
        AND claimed_at IS NULL
    );

ALTER TABLE bcc_notification ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON bcc_notification TO nsched_app;

CREATE POLICY org_bcc_select ON bcc_notification FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND recipient_user_id = app_actor_user_id()
    );

CREATE POLICY org_bcc_insert ON bcc_notification FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept', 'worker'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_bcc_update ON bcc_notification FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND recipient_user_id = app_actor_user_id()
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND recipient_user_id = app_actor_user_id()
    );

-- period_request: add nurse self-wish INSERT / UPDATE policies (keep existing 0013 policies intact)
CREATE POLICY org_period_request_nurse_self_insert ON period_request FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND staff_id = app_actor_staff_id()
        AND kind = 'wish'
    );

CREATE POLICY org_period_request_nurse_self_update ON period_request FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND staff_id = app_actor_staff_id()
        AND kind = 'wish'
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
        AND app_actor_staff_id() IS NOT NULL
        AND staff_id = app_actor_staff_id()
        AND kind = 'wish'
    );
"""

FUNCTIONS_UP = """
CREATE OR REPLACE FUNCTION bump_period_requests_version(p_period_id uuid)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
BEGIN
    IF v_tenant IS NULL
       OR app_actor_role() NOT IN (
           'nurse', 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
       )
    THEN
        RAISE EXCEPTION 'Actor not authorized to bump requests_version'
            USING ERRCODE = '42501';
    END IF;

    UPDATE schedule_period
       SET requests_version = requests_version + 1
     WHERE id = p_period_id
       AND tenant_id = v_tenant
       AND ward_id = ANY(app_read_ward_ids());

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Period not accessible for requests_version bump'
            USING ERRCODE = '42501';
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION bump_period_requests_version(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION bump_period_requests_version(uuid) TO nsched_app;

CREATE OR REPLACE FUNCTION bind_self_staff(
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

CREATE OR REPLACE FUNCTION enforce_open_shift_nurse_transition()
RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
BEGIN
    IF app_actor_role() <> 'nurse' THEN
        RETURN NEW;
    END IF;

    IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.ward_id IS DISTINCT FROM OLD.ward_id
       OR NEW.period_id IS DISTINCT FROM OLD.period_id
       OR NEW.work_date IS DISTINCT FROM OLD.work_date
       OR NEW.shift_code IS DISTINCT FROM OLD.shift_code
       OR NEW.slot IS DISTINCT FROM OLD.slot
       OR NEW.source_staff_id IS DISTINCT FROM OLD.source_staff_id
       OR NEW.base_roster_version IS DISTINCT FROM OLD.base_roster_version
       OR NEW.note IS DISTINCT FROM OLD.note
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.approved_by IS DISTINCT FROM OLD.approved_by
       OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
       OR NEW.applied_roster_version IS DISTINCT FROM OLD.applied_roster_version
       OR NEW.closed_by IS DISTINCT FROM OLD.closed_by
       OR NEW.closed_at IS DISTINCT FROM OLD.closed_at
       OR NEW.close_reason IS DISTINCT FROM OLD.close_reason
    THEN
        RAISE EXCEPTION 'Nurse may not modify immutable open_shift columns'
            USING ERRCODE = '42501';
    END IF;

    IF OLD.status = 'open' AND NEW.status = 'claimed'
       AND NEW.claimed_by_staff_id = app_actor_staff_id()
       AND NEW.claimed_by_user_id = app_actor_user_id()
    THEN
        RETURN NEW;
    END IF;

    IF OLD.status = 'claimed' AND NEW.status = 'open'
       AND OLD.claimed_by_staff_id = app_actor_staff_id()
       AND NEW.claimed_by_staff_id IS NULL
       AND NEW.claimed_by_user_id IS NULL
       AND NEW.claimed_at IS NULL
    THEN
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'Invalid open_shift transition for nurse'
        USING ERRCODE = '42501';
END;
$$;

CREATE TRIGGER trg_open_shift_nurse_transition
    BEFORE UPDATE ON open_shift
    FOR EACH ROW
    EXECUTE FUNCTION enforce_open_shift_nurse_transition();
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE schedule_change_request, ward_leave_coverage_rule, open_shift,
                   bcc_notification, schedule_period
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM schedule_change_request)
               OR EXISTS (SELECT 1 FROM ward_leave_coverage_rule)
               OR EXISTS (SELECT 1 FROM open_shift)
               OR EXISTS (SELECT 1 FROM bcc_notification)
               OR EXISTS (
                   SELECT 1 FROM schedule_period WHERE preference_deadline_at IS NOT NULL
               )
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0019->0018 while S35 data exists';
            END IF;
        END $$;
    """)

    op.execute("""
        DROP POLICY IF EXISTS org_period_request_nurse_self_update ON period_request;
        DROP POLICY IF EXISTS org_period_request_nurse_self_insert ON period_request;

        DROP TRIGGER IF EXISTS trg_open_shift_nurse_transition ON open_shift;
        DROP FUNCTION IF EXISTS enforce_open_shift_nurse_transition();
        DROP FUNCTION IF EXISTS bind_self_staff(uuid, text, text);
        DROP FUNCTION IF EXISTS bump_period_requests_version(uuid);

        DROP TABLE IF EXISTS bcc_notification;
        DROP TABLE IF EXISTS open_shift;
        DROP TABLE IF EXISTS ward_leave_coverage_rule;
        DROP TABLE IF EXISTS schedule_change_request;

        ALTER TABLE schedule_period
            DROP COLUMN IF EXISTS preference_deadline_at;
    """)
