"""S37 (4D): work hours three-caliber ledger, three comp-leave modes, night allowance
standards/claims/freeze triggers, settled-month correction deltas, dual-layer RLS,
narrow SECURITY DEFINER oncall handover sync, and stateful downgrade guard.

Revision ID: 0021
Revises: 0020
"""

from __future__ import annotations

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

SCHEMA_UP = """
ALTER TABLE bcc_notification
    DROP CONSTRAINT IF EXISTS bcc_notification_event_type_check;
ALTER TABLE bcc_notification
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

-- 1. Hierarchical hours & comp-leave rule configuration
CREATE TABLE hours_comp_rule_config (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward')),
    scope_id uuid NOT NULL,
    campus_id uuid,
    department_id uuid,
    ward_id uuid,
    auto_generate_shift_hours boolean NOT NULL DEFAULT true,
    winter_summer_enabled boolean NOT NULL DEFAULT true,
    overtime_to_comp_enabled boolean NOT NULL DEFAULT true,
    roster_modify_lock_after_publish boolean NOT NULL DEFAULT true,
    roster_modify_requires_approval boolean NOT NULL DEFAULT true,
    night_claim_workflow_mode text NOT NULL DEFAULT 'ward_submit_nursing_approve' CHECK (
        night_claim_workflow_mode IN ('ward_submit_nursing_approve', 'dept_review_nursing_approve')
    ),
    standard_day_minutes integer NOT NULL DEFAULT 480
        CHECK (standard_day_minutes BETWEEN 240 AND 720),
    comp_mode text NOT NULL DEFAULT 'standard_hours'
        CHECK (comp_mode IN ('tiered_custom', 'standard_hours', 'monthly_fixed')),
    comp_mode_params jsonb NOT NULL DEFAULT '{}'::jsonb,
    comp_rounding_unit_minutes integer NOT NULL DEFAULT 240
        CHECK (comp_rounding_unit_minutes IN (30, 60, 240, 480)),
    comp_rounding_mode text NOT NULL DEFAULT 'floor'
        CHECK (comp_rounding_mode IN ('floor', 'half_up', 'ceil')),
    comp_expiry_days integer CHECK (comp_expiry_days IS NULL OR comp_expiry_days >= 1),
    cross_midnight_attribution text NOT NULL DEFAULT 'shift_start_date'
        CHECK (cross_midnight_attribution IN ('shift_start_date', 'shift_end_date')),
    ward_overridable_keys text[] NOT NULL DEFAULT '{}'::text[],
    version integer NOT NULL DEFAULT 1,
    updated_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, scope_level, scope_id),
    CHECK (
        (scope_level = 'tenant' AND scope_id = tenant_id
         AND campus_id IS NULL AND department_id IS NULL AND ward_id IS NULL)
        OR (scope_level = 'campus' AND campus_id = scope_id
            AND department_id IS NULL AND ward_id IS NULL)
        OR (scope_level = 'department' AND department_id = scope_id
            AND campus_id IS NULL AND ward_id IS NULL)
        OR (scope_level = 'ward' AND ward_id = scope_id
            AND campus_id IS NULL AND department_id IS NULL)
    ),
    FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)
);

-- 2. Three-caliber work hours ledger with source provenance & dual-metric columns
CREATE TABLE work_hour_entry (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    work_date date NOT NULL,
    settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    caliber text NOT NULL CHECK (caliber IN ('plan', 'adjusted', 'actual')),
    source_kind text NOT NULL CHECK (
        source_kind IN (
            'published_plan',
            'approved_adjustment',
            'actual_attendance',
            'oncall_actual',
            'manual_supplement'
        )
    ),
    source_entity_id text NOT NULL,
    source_version integer NOT NULL DEFAULT 1 CHECK (source_version >= 1),
    idempotency_key text NOT NULL,
    shift_code text,
    shift_template_id uuid,
    shift_template_version integer
        CHECK (shift_template_version IS NULL OR shift_template_version >= 1),
    workload_minutes integer NOT NULL,
    performance_minutes integer NOT NULL,
    is_night boolean NOT NULL DEFAULT false,
    night_allowance_eligible boolean NOT NULL DEFAULT false,
    overtime_eligible boolean NOT NULL DEFAULT false,
    perf_eligible boolean NOT NULL DEFAULT true,
    is_cross_midnight boolean NOT NULL DEFAULT false,
    is_superseded boolean NOT NULL DEFAULT false,
    superseded_by_entry_id uuid,
    note text NOT NULL DEFAULT '',
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, ward_id, id),
    UNIQUE (tenant_id, ward_id, idempotency_key),
    CHECK (
        (caliber = 'plan' AND source_kind = 'published_plan')
        OR (caliber = 'adjusted' AND source_kind IN ('approved_adjustment', 'manual_supplement'))
        OR (caliber = 'actual'
            AND source_kind IN ('actual_attendance', 'oncall_actual', 'manual_supplement'))
    ),
    CHECK (perf_eligible OR performance_minutes = 0),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, shift_template_id) REFERENCES hospital_shift_template (tenant_id, id),
    FOREIGN KEY (tenant_id, superseded_by_entry_id) REFERENCES work_hour_entry (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX work_hour_entry_ward_month_idx
    ON work_hour_entry (tenant_id, ward_id, settlement_month, caliber, staff_id);

CREATE INDEX work_hour_entry_staff_month_idx
    ON work_hour_entry (tenant_id, staff_id, settlement_month, work_date);

-- 3. Append-only comp-leave balance ledger
CREATE TABLE comp_leave_ledger (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    entry_type text NOT NULL CHECK (
        entry_type IN ('accrual', 'redeem', 'expire', 'reversal', 'manual_adjust')
    ),
    comp_mode text NOT NULL CHECK (
        comp_mode IN ('tiered_custom', 'standard_hours', 'monthly_fixed')
    ),
    delta_minutes integer NOT NULL CHECK (delta_minutes <> 0),
    delta_days numeric(6,2) NOT NULL,
    standard_day_minutes_snapshot integer NOT NULL
        CHECK (standard_day_minutes_snapshot BETWEEN 240 AND 720),
    source_work_hour_entry_id uuid,
    source_change_request_id uuid,
    expires_at date,
    calc_trace jsonb NOT NULL DEFAULT '{}'::jsonb,
    idempotency_key text NOT NULL,
    note text NOT NULL DEFAULT '',
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, ward_id, idempotency_key),
    CHECK (
        (entry_type = 'accrual' AND delta_minutes > 0)
        OR (entry_type IN ('redeem', 'expire') AND delta_minutes < 0)
        OR (entry_type IN ('reversal', 'manual_adjust'))
    ),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, source_work_hour_entry_id) REFERENCES work_hour_entry (tenant_id, id),
    FOREIGN KEY (tenant_id, source_change_request_id)
        REFERENCES schedule_change_request (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX comp_leave_ledger_staff_idx
    ON comp_leave_ledger (tenant_id, staff_id, created_at DESC);

CREATE INDEX comp_leave_ledger_expiry_idx
    ON comp_leave_ledger (tenant_id, ward_id, expires_at)
    WHERE entry_type = 'accrual' AND expires_at IS NOT NULL;

-- 4. Versioned night allowance standards (integer cents)
CREATE TABLE night_allowance_standard (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department')),
    scope_id uuid NOT NULL,
    campus_id uuid,
    department_id uuid,
    shift_code text NOT NULL,
    staff_level text NOT NULL DEFAULT '*',
    unit_amount_cents integer NOT NULL CHECK (unit_amount_cents >= 0),
    summer_multiplier numeric(5,2) NOT NULL DEFAULT 1.00 CHECK (summer_multiplier > 0),
    holiday_multiplier numeric(5,2) NOT NULL DEFAULT 1.00 CHECK (holiday_multiplier > 0),
    effective_from date NOT NULL,
    effective_to date CHECK (effective_to IS NULL OR effective_to >= effective_from),
    active boolean NOT NULL DEFAULT true,
    version integer NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    updated_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    CHECK (
        (scope_level = 'tenant' AND scope_id = tenant_id
         AND campus_id IS NULL AND department_id IS NULL)
        OR (scope_level = 'campus' AND campus_id = scope_id AND department_id IS NULL)
        OR (scope_level = 'department' AND department_id = scope_id AND campus_id IS NULL)
    ),
    FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, updated_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX night_allowance_std_active_uniq
    ON night_allowance_standard (
        tenant_id, scope_level, scope_id, shift_code, staff_level, effective_from
    )
    WHERE active;

-- 5. Monthly ward night allowance claim & settlement freeze record
CREATE TABLE night_allowance_claim (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'submitted', 'approved', 'rejected', 'settled')),
    total_night_count integer NOT NULL DEFAULT 0,
    total_base_amount_cents bigint NOT NULL DEFAULT 0,
    total_delta_amount_cents bigint NOT NULL DEFAULT 0,
    total_payable_amount_cents bigint NOT NULL DEFAULT 0,
    standard_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
    submitted_by uuid,
    submitted_at timestamptz,
    reviewed_by uuid,
    reviewed_at timestamptz,
    review_note text,
    settled_by uuid,
    settled_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, ward_id, settlement_month),
    UNIQUE (tenant_id, ward_id, settlement_month, id),
    CHECK (
        (status = 'settled' AND settled_by IS NOT NULL AND settled_at IS NOT NULL)
        OR (status <> 'settled')
    ),
    CHECK (total_payable_amount_cents = total_base_amount_cents + total_delta_amount_cents),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, submitted_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, reviewed_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, settled_by) REFERENCES app_user (tenant_id, id)
);

-- 6. Night allowance claim line items (monthly snapshot)
CREATE TABLE night_allowance_claim_item (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    claim_id uuid NOT NULL,
    settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    duty_date date NOT NULL,
    shift_code text NOT NULL,
    work_hour_entry_id uuid NOT NULL,
    standard_id uuid NOT NULL,
    standard_version integer NOT NULL,
    unit_amount_cents integer NOT NULL CHECK (unit_amount_cents >= 0),
    applied_multiplier numeric(5,2) NOT NULL DEFAULT 1.00,
    amount_cents integer NOT NULL CHECK (amount_cents >= 0),
    is_cross_midnight boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, claim_id, work_hour_entry_id),
    FOREIGN KEY (tenant_id, ward_id, settlement_month, claim_id)
        REFERENCES night_allowance_claim (tenant_id, ward_id, settlement_month, id),
    FOREIGN KEY (tenant_id, ward_id, work_hour_entry_id)
        REFERENCES work_hour_entry (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, standard_id) REFERENCES night_allowance_standard (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)
);

-- 7. Settled-month correction delta records (deduplicated by correction_key)
CREATE TABLE settlement_delta_record (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    original_month char(7) NOT NULL CHECK (original_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    target_month char(7) NOT NULL CHECK (target_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    target_claim_id uuid,
    original_record_id uuid NOT NULL,
    original_record_kind text NOT NULL CHECK (
        original_record_kind IN (
            'work_hour_entry',
            'night_allowance_item',
            'oncall_event',
            'change_request'
        )
    ),
    correction_key text NOT NULL,
    delta_kind text NOT NULL CHECK (
        delta_kind IN ('hours_and_allowance', 'night_allowance', 'work_hours', 'comp_leave')
    ),
    delta_workload_minutes integer NOT NULL DEFAULT 0,
    delta_performance_minutes integer NOT NULL DEFAULT 0,
    delta_night_count integer NOT NULL DEFAULT 0,
    delta_amount_cents integer NOT NULL DEFAULT 0,
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'included_in_claim', 'settled')),
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, ward_id, correction_key),
    CHECK (target_month > original_month),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, ward_id, target_month, target_claim_id)
        REFERENCES night_allowance_claim (tenant_id, ward_id, settlement_month, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX settlement_delta_target_idx
    ON settlement_delta_record (tenant_id, ward_id, target_month, status);

CREATE INDEX settlement_delta_original_idx
    ON settlement_delta_record (tenant_id, ward_id, original_month);
"""

RLS_UP = """
-- 1. hours_comp_rule_config
ALTER TABLE hours_comp_rule_config ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON hours_comp_rule_config TO nsched_app;

CREATE POLICY org_hours_comp_rule_select ON hours_comp_rule_config FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() <> 'nurse'
        AND (
            scope_level = 'tenant'
            OR (scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_read_department_ids()))
            OR (scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))
        )
    );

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

-- 2. work_hour_entry
ALTER TABLE work_hour_entry ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON work_hour_entry TO nsched_app;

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

CREATE POLICY org_work_hour_entry_insert ON work_hour_entry FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_work_hour_entry_update ON work_hour_entry FOR UPDATE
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

-- 3. comp_leave_ledger
ALTER TABLE comp_leave_ledger ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON comp_leave_ledger TO nsched_app;

CREATE POLICY org_comp_leave_ledger_select ON comp_leave_ledger FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (app_actor_role() <> 'nurse' AND ward_id = ANY(app_read_ward_ids()))
            OR (app_actor_role() = 'nurse'
                AND app_actor_staff_id() IS NOT NULL
                AND staff_id = app_actor_staff_id())
        )
    );

CREATE POLICY org_comp_leave_ledger_insert ON comp_leave_ledger FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_comp_leave_ledger_update ON comp_leave_ledger FOR UPDATE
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

-- 4. night_allowance_standard (nurse: strictly 0 rows)
ALTER TABLE night_allowance_standard ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON night_allowance_standard TO nsched_app;

CREATE POLICY org_night_std_select ON night_allowance_standard FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() <> 'nurse'
        AND (
            scope_level = 'tenant'
            OR (scope_level = 'campus' AND campus_id = ANY(app_read_campus_ids()))
            OR (scope_level = 'department' AND department_id = ANY(app_read_department_ids()))
        )
    );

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

-- 5. night_allowance_claim (nurse: 0 rows; scheduler_specialist: read-only)
ALTER TABLE night_allowance_claim ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON night_allowance_claim TO nsched_app;

CREATE POLICY org_night_claim_select ON night_allowance_claim FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() <> 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
    );

CREATE POLICY org_night_claim_insert ON night_allowance_claim FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_night_claim_update ON night_allowance_claim FOR UPDATE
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

-- 6. night_allowance_claim_item (nurse: 0 rows; scheduler_specialist: read-only;
--    DELETE allowed for non-settled draft refresh, blocked by trigger when settled)
ALTER TABLE night_allowance_claim_item ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE, DELETE ON night_allowance_claim_item TO nsched_app;

CREATE POLICY org_night_claim_item_select ON night_allowance_claim_item FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() <> 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
    );

CREATE POLICY org_night_claim_item_insert ON night_allowance_claim_item FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_night_claim_item_update ON night_allowance_claim_item FOR UPDATE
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

CREATE POLICY org_night_claim_item_delete ON night_allowance_claim_item FOR DELETE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    );

-- 7. settlement_delta_record (nurse: 0 rows; scheduler_specialist: read-only)
ALTER TABLE settlement_delta_record ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON settlement_delta_record TO nsched_app;

CREATE POLICY org_settlement_delta_select ON settlement_delta_record FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() <> 'nurse'
        AND ward_id = ANY(app_read_ward_ids())
    );

CREATE POLICY org_settlement_delta_insert ON settlement_delta_record FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN ('head_nurse', 'dept_head_nurse', 'nursing_dept')
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_settlement_delta_update ON settlement_delta_record FOR UPDATE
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
"""

FUNCTIONS_UP = """
-- Freeze-month immutability trigger 1: night_allowance_claim
CREATE FUNCTION guard_settled_claim_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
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

CREATE TRIGGER trg_guard_settled_claim_immutability
    BEFORE UPDATE OR DELETE ON night_allowance_claim
    FOR EACH ROW EXECUTE FUNCTION guard_settled_claim_immutability();

-- Freeze-month immutability trigger 2: night_allowance_claim_item
CREATE FUNCTION guard_settled_claim_item_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_claim_id uuid;
    v_status text;
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        SELECT status INTO v_status
          FROM night_allowance_claim
         WHERE id = OLD.claim_id AND tenant_id = OLD.tenant_id;
        IF v_status = 'settled' THEN
            RAISE EXCEPTION 'Cannot mutate items of a settled claim'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        v_claim_id := NEW.claim_id;
        SELECT status INTO v_status
          FROM night_allowance_claim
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

CREATE TRIGGER trg_guard_settled_claim_item_immutability
    BEFORE INSERT OR UPDATE OR DELETE ON night_allowance_claim_item
    FOR EACH ROW EXECUTE FUNCTION guard_settled_claim_item_immutability();

-- Freeze-month immutability trigger 3: work_hour_entry
CREATE FUNCTION guard_settled_work_hour_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        IF EXISTS (
            SELECT 1 FROM night_allowance_claim c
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
            SELECT 1 FROM night_allowance_claim c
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

CREATE TRIGGER trg_guard_settled_work_hour_immutability
    BEFORE INSERT OR UPDATE OR DELETE ON work_hour_entry
    FOR EACH ROW EXECUTE FUNCTION guard_settled_work_hour_immutability();

-- Freeze-month immutability trigger 4: settlement_delta_record
CREATE FUNCTION guard_settled_delta_immutability() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') AND OLD.status = 'settled' THEN
        RAISE EXCEPTION 'Settled delta record or target month is immutable'
            USING ERRCODE = '42501';
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        IF EXISTS (
            SELECT 1 FROM night_allowance_claim c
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

CREATE TRIGGER trg_guard_settled_delta_immutability
    BEFORE INSERT OR UPDATE OR DELETE ON settlement_delta_record
    FOR EACH ROW EXECUTE FUNCTION guard_settled_delta_immutability();

-- Narrow SECURITY DEFINER function for 4C oncall handover work-hours sync
-- Supports nurse self-handover and automatically routes settled months to delta records.
CREATE FUNCTION sync_oncall_handover_work_hours(p_event_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
    v_role text := app_actor_role();
    v_actor_user uuid := app_actor_user_id();
    v_actor_staff uuid := app_actor_staff_id();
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
    IF v_tenant IS NULL THEN
        RAISE EXCEPTION 'Tenant context required' USING ERRCODE = '42501';
    END IF;

    SELECT * INTO v_ev
      FROM oncall_event
     WHERE id = p_event_id AND tenant_id = v_tenant;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Oncall event not found in tenant' USING ERRCODE = '42501';
    END IF;

    IF v_role = 'nurse' THEN
        IF v_actor_staff IS NULL OR v_actor_staff <> v_ev.staff_id THEN
            RAISE EXCEPTION 'Nurse may only sync own oncall handover work hours'
                USING ERRCODE = '42501';
        END IF;
    ELSIF v_role IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept') THEN
        IF NOT (
            v_ev.staff_ward_id = ANY(app_write_ward_ids())
            OR (v_ev.ward_id IS NOT NULL AND v_ev.ward_id = ANY(app_write_ward_ids()))
            OR (v_ev.department_id IS NOT NULL
                AND v_ev.department_id = ANY(app_write_department_ids()))
            OR (v_ev.campus_id IS NOT NULL AND v_ev.campus_id = ANY(app_write_campus_ids()))
        ) THEN
            RAISE EXCEPTION 'No write scope for oncall handover sync'
                USING ERRCODE = '42501';
        END IF;
    ELSE
        RAISE EXCEPTION 'Role forbidden from syncing oncall handover work hours'
            USING ERRCODE = '42501';
    END IF;

    IF v_ev.status <> 'handed_over' THEN
        RETURN jsonb_build_object('action', 'skipped', 'reason', 'not_handed_over');
    END IF;

    v_minutes := coalesce(v_ev.actual_on_duty_minutes, 0);
    v_month := to_char(v_ev.duty_date, 'YYYY-MM');
    v_created_by := coalesce(v_actor_user, v_ev.handed_over_by, v_ev.called_by);

    SELECT EXISTS (
        SELECT 1 FROM night_allowance_claim c
         WHERE c.tenant_id = v_tenant
           AND c.ward_id = v_ev.staff_ward_id
           AND c.settlement_month = v_month
           AND c.status = 'settled'
    ) INTO v_is_settled;

    IF NOT v_is_settled THEN
        INSERT INTO work_hour_entry (
            id, tenant_id, ward_id, staff_id, staff_ward_id, work_date, settlement_month,
            caliber, source_kind, source_entity_id, source_version, idempotency_key,
            shift_code, workload_minutes, performance_minutes, is_night,
            night_allowance_eligible, overtime_eligible, perf_eligible, is_cross_midnight,
            note, created_by
        )
        VALUES (
            gen_random_uuid(), v_tenant, v_ev.staff_ward_id, v_ev.staff_id, v_ev.staff_ward_id,
            v_ev.duty_date, v_month, 'actual', 'oncall_actual', v_ev.id::text, v_ev.version,
            'oncall:' || v_ev.id::text, v_ev.shift_code, v_minutes, v_minutes,
            false, false, true, true, false,
            '4C 听班实到自动落账', v_created_by
        )
        ON CONFLICT (tenant_id, ward_id, idempotency_key) DO NOTHING
        RETURNING id INTO v_entry_id;

        IF v_entry_id IS NULL THEN
            SELECT id INTO v_entry_id
              FROM work_hour_entry
             WHERE tenant_id = v_tenant
               AND ward_id = v_ev.staff_ward_id
               AND idempotency_key = 'oncall:' || v_ev.id::text;
            RETURN jsonb_build_object(
                'action', 'existing_entry',
                'entry_id', v_entry_id::text,
                'settlement_month', v_month,
                'minutes', v_minutes
            );
        END IF;

        RETURN jsonb_build_object(
            'action', 'created_entry',
            'entry_id', v_entry_id::text,
            'settlement_month', v_month,
            'minutes', v_minutes
        );
    END IF;

    -- Month is settled: find first unsettled target_month > v_month and write delta record
    v_target_date := (date_trunc('month', v_ev.duty_date) + interval '1 month')::date;
    LOOP
        v_iter := v_iter + 1;
        IF v_iter > 36 THEN
            RAISE EXCEPTION 'No unsettled target month found within 36 months'
                USING ERRCODE = '42501';
        END IF;
        v_target_month := to_char(v_target_date, 'YYYY-MM');
        EXIT WHEN NOT EXISTS (
            SELECT 1 FROM night_allowance_claim c
             WHERE c.tenant_id = v_tenant
               AND c.ward_id = v_ev.staff_ward_id
               AND c.settlement_month = v_target_month
               AND c.status = 'settled'
        );
        v_target_date := (v_target_date + interval '1 month')::date;
    END LOOP;

    INSERT INTO settlement_delta_record (
        id, tenant_id, ward_id, staff_id, staff_ward_id, original_month, target_month,
        original_record_id, original_record_kind, correction_key, delta_kind,
        delta_workload_minutes, delta_performance_minutes, delta_night_count,
        delta_amount_cents, reason, status, created_by
    )
    VALUES (
        gen_random_uuid(), v_tenant, v_ev.staff_ward_id, v_ev.staff_id, v_ev.staff_ward_id,
        v_month, v_target_month, v_ev.id, 'oncall_event', 'oncall_late:' || v_ev.id::text,
        'work_hours', v_minutes, v_minutes, 0, 0,
        '4C 听班延迟交接自动顺延差额', 'pending', v_created_by
    )
    ON CONFLICT (tenant_id, ward_id, correction_key) DO NOTHING
    RETURNING id INTO v_delta_id;

    IF v_delta_id IS NULL THEN
        SELECT id INTO v_delta_id
          FROM settlement_delta_record
         WHERE tenant_id = v_tenant
           AND ward_id = v_ev.staff_ward_id
           AND correction_key = 'oncall_late:' || v_ev.id::text;
        RETURN jsonb_build_object(
            'action', 'existing_delta',
            'delta_id', v_delta_id::text,
            'original_month', v_month,
            'target_month', v_target_month,
            'minutes', v_minutes
        );
    END IF;

    RETURN jsonb_build_object(
        'action', 'created_delta',
        'delta_id', v_delta_id::text,
        'original_month', v_month,
        'target_month', v_target_month,
        'minutes', v_minutes
    );
END;
$$;
REVOKE ALL ON FUNCTION sync_oncall_handover_work_hours(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION sync_oncall_handover_work_hours(uuid) TO nsched_app;
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE settlement_delta_record, night_allowance_claim_item, night_allowance_claim,
                   night_allowance_standard, comp_leave_ledger, work_hour_entry,
                   hours_comp_rule_config, bcc_notification
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM settlement_delta_record)
               OR EXISTS (SELECT 1 FROM night_allowance_claim_item)
               OR EXISTS (SELECT 1 FROM night_allowance_claim)
               OR EXISTS (SELECT 1 FROM night_allowance_standard)
               OR EXISTS (SELECT 1 FROM comp_leave_ledger)
               OR EXISTS (SELECT 1 FROM work_hour_entry)
               OR EXISTS (SELECT 1 FROM hours_comp_rule_config)
               OR EXISTS (
                   SELECT 1 FROM bcc_notification
                    WHERE event_type IN (
                        'night_claim_approved',
                        'night_claim_rejected',
                        'night_claim_settled'
                    )
               )
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0021->0020 while S37 hours/payroll data exists';
            END IF;
        END $$;
    """)

    op.execute("""
        DROP FUNCTION IF EXISTS sync_oncall_handover_work_hours(uuid);

        DROP TRIGGER IF EXISTS trg_guard_settled_delta_immutability ON settlement_delta_record;
        DROP FUNCTION IF EXISTS guard_settled_delta_immutability();

        DROP TRIGGER IF EXISTS trg_guard_settled_work_hour_immutability ON work_hour_entry;
        DROP FUNCTION IF EXISTS guard_settled_work_hour_immutability();

        DROP TRIGGER IF EXISTS trg_guard_settled_claim_item_immutability
            ON night_allowance_claim_item;
        DROP FUNCTION IF EXISTS guard_settled_claim_item_immutability();

        DROP TRIGGER IF EXISTS trg_guard_settled_claim_immutability ON night_allowance_claim;
        DROP FUNCTION IF EXISTS guard_settled_claim_immutability();

        DROP TABLE IF EXISTS settlement_delta_record;
        DROP TABLE IF EXISTS night_allowance_claim_item;
        DROP TABLE IF EXISTS night_allowance_claim;
        DROP TABLE IF EXISTS night_allowance_standard;
        DROP TABLE IF EXISTS comp_leave_ledger;
        DROP TABLE IF EXISTS work_hour_entry;
        DROP TABLE IF EXISTS hours_comp_rule_config;

        ALTER TABLE bcc_notification
            DROP CONSTRAINT IF EXISTS bcc_notification_event_type_check;
        ALTER TABLE bcc_notification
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
                    'oncall_handed_over'
                )
            );
    """)
