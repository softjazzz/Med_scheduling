"""S36 (4C): tiered on-call definitions, rotation, schedules, event ledger, dual-layer RLS,
nurse anti-tampering trigger, and cross-tier/cross-ward conflict check.

Revision ID: 0020
Revises: 0019
"""

from __future__ import annotations

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

SCHEMA_UP = """
CREATE FUNCTION app_write_campus_ids() RETURNS uuid[]
LANGUAGE sql STABLE AS $$
    SELECT app_uuid_list('app.write_campus_ids');
$$;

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

CREATE TABLE oncall_definition (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    tier text NOT NULL CHECK (tier IN ('standby', 'oncall_tier2', 'oncall_tier3')),
    scope_level text NOT NULL CHECK (scope_level IN ('ward', 'department', 'campus')),
    scope_id uuid NOT NULL,
    ward_id uuid,
    department_id uuid,
    campus_id uuid,
    name text NOT NULL,
    description text NOT NULL DEFAULT '',
    group_name text NOT NULL DEFAULT '默认分组',
    shift_code text NOT NULL,
    default_segments jsonb NOT NULL DEFAULT '[]'::jsonb,
    rotation_enabled boolean NOT NULL DEFAULT true,
    active boolean NOT NULL DEFAULT true,
    version integer NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, tier, scope_level, scope_id, id),
    CHECK (
        (tier = 'standby' AND scope_level = 'ward'
         AND ward_id = scope_id AND department_id IS NULL AND campus_id IS NULL)
        OR (tier = 'oncall_tier2' AND scope_level = 'department'
            AND department_id = scope_id AND ward_id IS NULL AND campus_id IS NULL)
        OR (tier = 'oncall_tier3' AND scope_level = 'campus'
            AND campus_id = scope_id AND ward_id IS NULL AND department_id IS NULL)
    ),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX oncall_definition_active_name_uniq
    ON oncall_definition (tenant_id, tier, scope_level, scope_id, name)
    WHERE active;

CREATE INDEX oncall_definition_scope_idx
    ON oncall_definition (tenant_id, scope_level, scope_id, tier);

CREATE TABLE oncall_rotation_member (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    definition_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    group_name text NOT NULL DEFAULT '默认分组',
    sort_order integer NOT NULL CHECK (sort_order >= 0),
    qualified boolean NOT NULL DEFAULT true,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (definition_id, staff_id),
    FOREIGN KEY (tenant_id, definition_id) REFERENCES oncall_definition (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)
);

CREATE INDEX oncall_rotation_member_order_idx
    ON oncall_rotation_member (tenant_id, definition_id, sort_order, id);

CREATE TABLE oncall_schedule_entry (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    definition_id uuid NOT NULL,
    tier text NOT NULL CHECK (tier IN ('oncall_tier2', 'oncall_tier3')),
    scope_level text NOT NULL CHECK (scope_level IN ('department', 'campus')),
    scope_id uuid NOT NULL,
    department_id uuid,
    campus_id uuid,
    duty_date date NOT NULL,
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    shift_code text NOT NULL,
    segments jsonb NOT NULL DEFAULT '[]'::jsonb,
    shift_start_at timestamptz NOT NULL,
    shift_end_at timestamptz NOT NULL CHECK (shift_end_at > shift_start_at),
    status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'superseded')),
    published_version integer CHECK (published_version IS NULL OR published_version >= 1),
    published_by uuid,
    published_at timestamptz,
    note text,
    version integer NOT NULL DEFAULT 1,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    CHECK (
        (tier = 'oncall_tier2' AND scope_level = 'department'
         AND department_id = scope_id AND campus_id IS NULL)
        OR (tier = 'oncall_tier3' AND scope_level = 'campus'
            AND campus_id = scope_id AND department_id IS NULL)
    ),
    CHECK (
        (status = 'published' AND published_version IS NOT NULL AND published_at IS NOT NULL)
        OR (status <> 'published')
    ),
    FOREIGN KEY (tenant_id, tier, scope_level, scope_id, definition_id)
        REFERENCES oncall_definition (tenant_id, tier, scope_level, scope_id, id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, published_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX oncall_schedule_active_entry_uniq
    ON oncall_schedule_entry (tenant_id, definition_id, duty_date, staff_id)
    WHERE status IN ('draft', 'published');

CREATE INDEX oncall_schedule_scope_date_idx
    ON oncall_schedule_entry (tenant_id, scope_level, scope_id, duty_date, status);

CREATE TABLE oncall_event (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    tier text NOT NULL CHECK (tier IN ('standby', 'oncall_tier2', 'oncall_tier3')),
    scope_level text NOT NULL CHECK (scope_level IN ('ward', 'department', 'campus')),
    scope_id uuid NOT NULL,
    ward_id uuid,
    department_id uuid,
    campus_id uuid,
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    duty_date date NOT NULL,
    source_kind text NOT NULL CHECK (
        source_kind IN ('ward_roster_assignment', 'tiered_oncall_schedule')
    ),
    source_ward_id uuid,
    source_period_id uuid,
    source_roster_version integer CHECK (
        source_roster_version IS NULL OR source_roster_version >= 1
    ),
    source_assignment_id text,
    source_schedule_entry_id uuid,
    shift_code text NOT NULL,
    shift_start_at timestamptz NOT NULL,
    shift_end_at timestamptz NOT NULL CHECK (shift_end_at > shift_start_at),
    status text NOT NULL DEFAULT 'called' CHECK (
        status IN ('called', 'arrived', 'handed_over', 'cancelled')
    ),
    call_reason text NOT NULL DEFAULT '',
    called_by uuid NOT NULL,
    called_at timestamptz NOT NULL,
    arrived_by uuid,
    arrived_at timestamptz,
    arrival_note text,
    handed_over_by uuid,
    handed_over_at timestamptz,
    handover_note text,
    actual_on_duty_minutes integer CHECK (
        actual_on_duty_minutes IS NULL OR actual_on_duty_minutes >= 0
    ),
    cancelled_by uuid,
    cancelled_at timestamptz,
    cancel_reason text,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    CHECK (
        (tier = 'standby' AND scope_level = 'ward'
         AND ward_id = scope_id AND department_id IS NULL AND campus_id IS NULL)
        OR (tier = 'oncall_tier2' AND scope_level = 'department'
            AND department_id = scope_id AND ward_id IS NULL AND campus_id IS NULL)
        OR (tier = 'oncall_tier3' AND scope_level = 'campus'
            AND campus_id = scope_id AND ward_id IS NULL AND department_id IS NULL)
    ),
    CHECK (
        (source_kind = 'ward_roster_assignment'
         AND source_ward_id IS NOT NULL
         AND source_period_id IS NOT NULL
         AND source_roster_version IS NOT NULL
         AND source_assignment_id IS NOT NULL
         AND source_schedule_entry_id IS NULL)
        OR (source_kind = 'tiered_oncall_schedule'
            AND source_schedule_entry_id IS NOT NULL
            AND source_ward_id IS NULL
            AND source_period_id IS NULL
            AND source_roster_version IS NULL
            AND source_assignment_id IS NULL)
    ),
    CHECK (tier <> 'standby' OR source_ward_id = ward_id),
    CHECK (arrived_at IS NULL OR arrived_at >= called_at),
    CHECK (
        handed_over_at IS NULL
        OR (arrived_at IS NOT NULL AND handed_over_at >= arrived_at)
    ),
    CHECK (
        (status = 'handed_over'
         AND arrived_at IS NOT NULL
         AND handed_over_at IS NOT NULL
         AND actual_on_duty_minutes
             = floor(extract(epoch FROM (handed_over_at - arrived_at)) / 60)::integer)
        OR (status <> 'handed_over' AND actual_on_duty_minutes IS NULL)
    ),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, source_ward_id, source_period_id)
        REFERENCES schedule_period (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, source_period_id, source_roster_version)
        REFERENCES roster_version (tenant_id, period_id, version),
    FOREIGN KEY (tenant_id, source_schedule_entry_id)
        REFERENCES oncall_schedule_entry (tenant_id, id),
    FOREIGN KEY (tenant_id, called_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, arrived_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, handed_over_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, cancelled_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX oncall_event_staff_active_arrived_uniq
    ON oncall_event (tenant_id, staff_id)
    WHERE status = 'arrived';

CREATE INDEX oncall_event_scope_date_idx
    ON oncall_event (tenant_id, scope_level, scope_id, duty_date DESC, called_at DESC);

CREATE INDEX oncall_event_staff_date_idx
    ON oncall_event (tenant_id, staff_id, duty_date DESC);
"""

RLS_UP = """
ALTER TABLE oncall_definition ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON oncall_definition TO nsched_app;

CREATE POLICY org_oncall_definition_select ON oncall_definition FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_read_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_read_campus_ids()))
        )
    );

CREATE POLICY org_oncall_definition_insert ON oncall_definition FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'ward'
             AND app_actor_role() IN (
                 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
             )
             AND ward_id = ANY(app_write_ward_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    );

CREATE POLICY org_oncall_definition_update ON oncall_definition FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'ward'
             AND app_actor_role() IN (
                 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
             )
             AND ward_id = ANY(app_write_ward_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'ward'
             AND app_actor_role() IN (
                 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
             )
             AND ward_id = ANY(app_write_ward_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    );

ALTER TABLE oncall_rotation_member ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE, DELETE ON oncall_rotation_member TO nsched_app;

CREATE POLICY org_oncall_rotation_select ON oncall_rotation_member FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM oncall_definition d
             WHERE d.id = oncall_rotation_member.definition_id
               AND d.tenant_id = oncall_rotation_member.tenant_id
               AND (
                   (d.scope_level = 'ward' AND d.ward_id = ANY(app_read_ward_ids()))
                   OR (d.scope_level = 'department'
                       AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                       AND d.department_id = ANY(app_read_department_ids()))
                   OR (d.scope_level = 'campus'
                       AND app_actor_role() = 'nursing_dept'
                       AND d.campus_id = ANY(app_read_campus_ids()))
               )
        )
    );

CREATE POLICY org_oncall_rotation_insert ON oncall_rotation_member FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM oncall_definition d
             WHERE d.id = oncall_rotation_member.definition_id
               AND d.tenant_id = oncall_rotation_member.tenant_id
               AND (
                   (d.scope_level = 'ward'
                    AND app_actor_role() IN (
                        'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                    )
                    AND d.ward_id = ANY(app_write_ward_ids()))
                   OR (d.scope_level = 'department'
                       AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                       AND d.department_id = ANY(app_write_department_ids()))
                   OR (d.scope_level = 'campus'
                       AND app_actor_role() = 'nursing_dept'
                       AND d.campus_id = ANY(app_write_campus_ids()))
               )
        )
    );

CREATE POLICY org_oncall_rotation_update ON oncall_rotation_member FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM oncall_definition d
             WHERE d.id = oncall_rotation_member.definition_id
               AND d.tenant_id = oncall_rotation_member.tenant_id
               AND (
                   (d.scope_level = 'ward'
                    AND app_actor_role() IN (
                        'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                    )
                    AND d.ward_id = ANY(app_write_ward_ids()))
                   OR (d.scope_level = 'department'
                       AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                       AND d.department_id = ANY(app_write_department_ids()))
                   OR (d.scope_level = 'campus'
                       AND app_actor_role() = 'nursing_dept'
                       AND d.campus_id = ANY(app_write_campus_ids()))
               )
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM oncall_definition d
             WHERE d.id = oncall_rotation_member.definition_id
               AND d.tenant_id = oncall_rotation_member.tenant_id
               AND (
                   (d.scope_level = 'ward'
                    AND app_actor_role() IN (
                        'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                    )
                    AND d.ward_id = ANY(app_write_ward_ids()))
                   OR (d.scope_level = 'department'
                       AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                       AND d.department_id = ANY(app_write_department_ids()))
                   OR (d.scope_level = 'campus'
                       AND app_actor_role() = 'nursing_dept'
                       AND d.campus_id = ANY(app_write_campus_ids()))
               )
        )
    );

CREATE POLICY org_oncall_rotation_delete ON oncall_rotation_member FOR DELETE
    USING (
        tenant_id = app_current_tenant()
        AND EXISTS (
            SELECT 1 FROM oncall_definition d
             WHERE d.id = oncall_rotation_member.definition_id
               AND d.tenant_id = oncall_rotation_member.tenant_id
               AND (
                   (d.scope_level = 'ward'
                    AND app_actor_role() IN (
                        'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                    )
                    AND d.ward_id = ANY(app_write_ward_ids()))
                   OR (d.scope_level = 'department'
                       AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                       AND d.department_id = ANY(app_write_department_ids()))
                   OR (d.scope_level = 'campus'
                       AND app_actor_role() = 'nursing_dept'
                       AND d.campus_id = ANY(app_write_campus_ids()))
               )
        )
    );

ALTER TABLE oncall_schedule_entry ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON oncall_schedule_entry TO nsched_app;

CREATE POLICY org_oncall_schedule_select ON oncall_schedule_entry FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'department'
             AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
             AND department_id = ANY(app_read_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_read_campus_ids()))
            OR (app_actor_staff_id() IS NOT NULL
                AND staff_id = app_actor_staff_id()
                AND status = 'published')
        )
    );

CREATE POLICY org_oncall_schedule_insert ON oncall_schedule_entry FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'department'
             AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
             AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    );

CREATE POLICY org_oncall_schedule_update ON oncall_schedule_entry FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'department'
             AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
             AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'department'
             AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
             AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    );

ALTER TABLE oncall_event ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON oncall_event TO nsched_app;

CREATE POLICY org_oncall_event_select ON oncall_event FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND (
            (
                app_actor_role() <> 'nurse'
                AND (
                    (scope_level = 'ward' AND ward_id = ANY(app_read_ward_ids()))
                    OR (scope_level = 'department'
                        AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                        AND department_id = ANY(app_read_department_ids()))
                    OR (scope_level = 'campus'
                        AND app_actor_role() = 'nursing_dept'
                        AND campus_id = ANY(app_read_campus_ids()))
                )
            )
            OR (app_actor_staff_id() IS NOT NULL AND staff_id = app_actor_staff_id())
        )
    );

CREATE POLICY org_oncall_event_manager_insert ON oncall_event FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'ward'
             AND app_actor_role() IN (
                 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
             )
             AND ward_id = ANY(app_write_ward_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    );

CREATE POLICY org_oncall_event_manager_update ON oncall_event FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'ward'
             AND app_actor_role() IN (
                 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
             )
             AND ward_id = ANY(app_write_ward_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND (
            (scope_level = 'ward'
             AND app_actor_role() IN (
                 'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
             )
             AND ward_id = ANY(app_write_ward_ids()))
            OR (scope_level = 'department'
                AND app_actor_role() IN ('dept_head_nurse', 'nursing_dept')
                AND department_id = ANY(app_write_department_ids()))
            OR (scope_level = 'campus'
                AND app_actor_role() = 'nursing_dept'
                AND campus_id = ANY(app_write_campus_ids()))
        )
    );

CREATE POLICY org_oncall_event_nurse_arrive ON oncall_event FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND app_actor_staff_id() IS NOT NULL
        AND staff_id = app_actor_staff_id()
        AND status = 'called'
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND app_actor_staff_id() IS NOT NULL
        AND staff_id = app_actor_staff_id()
        AND status = 'arrived'
        AND arrived_by = app_actor_user_id()
        AND arrived_at IS NOT NULL
    );

CREATE POLICY org_oncall_event_nurse_handover ON oncall_event FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND app_actor_staff_id() IS NOT NULL
        AND staff_id = app_actor_staff_id()
        AND status = 'arrived'
    )
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND app_actor_staff_id() IS NOT NULL
        AND staff_id = app_actor_staff_id()
        AND status = 'handed_over'
        AND handed_over_by = app_actor_user_id()
        AND handed_over_at IS NOT NULL
        AND actual_on_duty_minutes IS NOT NULL
    );

CREATE POLICY org_bcc_insert_oncall_nurse_self ON bcc_notification FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nurse'
        AND app_actor_user_id() IS NOT NULL
        AND app_actor_staff_id() IS NOT NULL
        AND recipient_user_id = app_actor_user_id()
        AND recipient_staff_id = app_actor_staff_id()
        AND created_by = app_actor_user_id()
        AND event_type IN ('oncall_arrived', 'oncall_handed_over')
    );

CREATE POLICY org_audit_dept_insert ON audit_event FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND ward_id IS NULL
        AND app_actor_role() = 'dept_head_nurse'
        AND actor_user_id = app_actor_user_id()
    );

CREATE POLICY org_audit_dept_select ON audit_event FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND ward_id IS NULL
        AND app_actor_role() = 'dept_head_nurse'
        AND actor_user_id = app_actor_user_id()
    );
"""

FUNCTIONS_UP = """
CREATE OR REPLACE FUNCTION guard_oncall_event_nurse_columns()
RETURNS trigger
LANGUAGE plpgsql SET search_path = public AS $$
BEGIN
    IF app_actor_role() <> 'nurse' THEN
        RETURN NEW;
    END IF;

    IF NEW.version IS DISTINCT FROM (OLD.version + 1) THEN
        RAISE EXCEPTION 'Nurse may not modify immutable oncall_event columns'
            USING ERRCODE = '42501';
    END IF;

    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.tier IS DISTINCT FROM OLD.tier
       OR NEW.scope_level IS DISTINCT FROM OLD.scope_level
       OR NEW.scope_id IS DISTINCT FROM OLD.scope_id
       OR NEW.ward_id IS DISTINCT FROM OLD.ward_id
       OR NEW.department_id IS DISTINCT FROM OLD.department_id
       OR NEW.campus_id IS DISTINCT FROM OLD.campus_id
       OR NEW.staff_id IS DISTINCT FROM OLD.staff_id
       OR NEW.staff_ward_id IS DISTINCT FROM OLD.staff_ward_id
       OR NEW.duty_date IS DISTINCT FROM OLD.duty_date
       OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
       OR NEW.source_ward_id IS DISTINCT FROM OLD.source_ward_id
       OR NEW.source_period_id IS DISTINCT FROM OLD.source_period_id
       OR NEW.source_roster_version IS DISTINCT FROM OLD.source_roster_version
       OR NEW.source_assignment_id IS DISTINCT FROM OLD.source_assignment_id
       OR NEW.source_schedule_entry_id IS DISTINCT FROM OLD.source_schedule_entry_id
       OR NEW.shift_code IS DISTINCT FROM OLD.shift_code
       OR NEW.shift_start_at IS DISTINCT FROM OLD.shift_start_at
       OR NEW.shift_end_at IS DISTINCT FROM OLD.shift_end_at
       OR NEW.call_reason IS DISTINCT FROM OLD.call_reason
       OR NEW.called_by IS DISTINCT FROM OLD.called_by
       OR NEW.called_at IS DISTINCT FROM OLD.called_at
       OR NEW.cancelled_by IS DISTINCT FROM OLD.cancelled_by
       OR NEW.cancelled_at IS DISTINCT FROM OLD.cancelled_at
       OR NEW.cancel_reason IS DISTINCT FROM OLD.cancel_reason
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'Nurse may not modify immutable oncall_event columns'
            USING ERRCODE = '42501';
    END IF;

    IF OLD.status = 'called' AND NEW.status = 'arrived' THEN
        IF NEW.handed_over_by IS DISTINCT FROM OLD.handed_over_by
           OR NEW.handed_over_at IS DISTINCT FROM OLD.handed_over_at
           OR NEW.handover_note IS DISTINCT FROM OLD.handover_note
           OR NEW.actual_on_duty_minutes IS DISTINCT FROM OLD.actual_on_duty_minutes
           OR NEW.arrived_by IS DISTINCT FROM app_actor_user_id()
           OR NEW.arrived_at IS NULL
        THEN
            RAISE EXCEPTION 'Nurse may not modify immutable oncall_event columns'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'arrived' AND NEW.status = 'handed_over' THEN
        IF NEW.arrived_by IS DISTINCT FROM OLD.arrived_by
           OR NEW.arrived_at IS DISTINCT FROM OLD.arrived_at
           OR NEW.arrival_note IS DISTINCT FROM OLD.arrival_note
           OR NEW.handed_over_by IS DISTINCT FROM app_actor_user_id()
           OR NEW.handed_over_at IS NULL
           OR NEW.actual_on_duty_minutes IS DISTINCT FROM
              floor(extract(epoch FROM (NEW.handed_over_at - NEW.arrived_at)) / 60)::integer
        THEN
            RAISE EXCEPTION 'Nurse may not modify immutable oncall_event columns'
                USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'Nurse may not modify immutable oncall_event columns'
        USING ERRCODE = '42501';
END;
$$;

CREATE TRIGGER trg_guard_oncall_event_nurse_columns
    BEFORE UPDATE ON oncall_event
    FOR EACH ROW
    EXECUTE FUNCTION guard_oncall_event_nurse_columns();

CREATE OR REPLACE FUNCTION check_staff_oncall_duty_conflict(
    p_staff_id uuid,
    p_check_at timestamptz,
    p_exclude_event_id uuid DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_tenant uuid := app_current_tenant();
    v_role text := app_actor_role();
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

    SELECT s.ward_id, nullif(trim(coalesce(s.employee_no, '')), '')
      INTO v_staff_ward_id, v_emp_no
      FROM staff s
     WHERE s.id = p_staff_id
       AND s.tenant_id = v_tenant;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unauthorized conflict check' USING ERRCODE = '42501';
    END IF;

    IF NOT (
        (v_role = 'nurse' AND app_actor_staff_id() = p_staff_id)
        OR (
            v_role IN ('head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept')
            AND (
                v_staff_ward_id = ANY(app_write_ward_ids())
                OR v_staff_ward_id = ANY(app_read_ward_ids())
            )
        )
    ) THEN
        RAISE EXCEPTION 'Unauthorized conflict check' USING ERRCODE = '42501';
    END IF;

    -- 1. Cross-tier active or overlapping handed_over oncall_event
    SELECT e.id, e.tier, e.duty_date, e.arrived_at, e.handed_over_at
      INTO v_ev
      FROM oncall_event e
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
        RETURN jsonb_build_object(
            'conflict_kind', 'active_oncall_event',
            'conflict_event_id', v_ev.id::text,
            'tier', v_ev.tier,
            'duty_date', to_char(v_ev.duty_date, 'YYYY-MM-DD'),
            'arrived_at', to_char(
                v_ev.arrived_at AT TIME ZONE 'Asia/Shanghai',
                'YYYY-MM-DD"T"HH24:MI:SS"+08:00"'
            )
        );
    END IF;

    -- 2. Cross-ward published primary work shifts covering [local_date - 1, local_date + 1]
    v_local_date := (p_check_at AT TIME ZONE 'Asia/Shanghai')::date;

    WITH matched_staff AS (
        SELECT DISTINCT ms.ward_id AS source_ward_id, ms.code AS source_staff_code
          FROM staff ms
         WHERE ms.tenant_id = v_tenant
           AND (
               ms.id = p_staff_id
               OR (
                   v_emp_no IS NOT NULL
                   AND nullif(trim(coalesce(ms.employee_no, '')), '') = v_emp_no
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
         CROSS JOIN LATERAL jsonb_array_elements(pr.assignments) AS a
         WHERE pr.assignments IS NOT NULL
           AND a->>'staff' = ms.source_staff_code
           AND (a->>'date')::date BETWEEN (v_local_date - 1) AND (v_local_date + 1)
           AND coalesce(a->>'shift_code', '') <> ''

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
         CROSS JOIN LATERAL jsonb_array_elements_text(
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
                   WHEN jsonb_typeof(ri.item_segments) = 'array'
                        AND jsonb_array_length(ri.item_segments) > 0
                   THEN ri.item_segments
                   WHEN jsonb_typeof(si_st.elem->'segments') = 'array'
                        AND jsonb_array_length(si_st.elem->'segments') > 0
                   THEN si_st.elem->'segments'
                   WHEN jsonb_typeof(st.segments) = 'array'
                   THEN st.segments
                   ELSE '[]'::jsonb
               END AS segments
          FROM raw_items ri
          LEFT JOIN LATERAL (
              SELECT st_in.id, st_in.state, st_in.segments, st_in.archived_at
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
         CROSS JOIN LATERAL jsonb_array_elements(r.segments) AS seg
         WHERE lower(coalesce(r.shift_state, '')) = 'work'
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
        v_result := jsonb_build_object(
            'conflict_kind', 'published_primary_shift',
            'date', to_char(v_shift.work_date, 'YYYY-MM-DD'),
            'shift_code', v_shift.shift_code,
            'segment_start', to_char(
                v_shift.seg_start AT TIME ZONE 'Asia/Shanghai',
                'YYYY-MM-DD"T"HH24:MI:SS"+08:00"'
            ),
            'segment_end', to_char(
                v_shift.seg_end AT TIME ZONE 'Asia/Shanghai',
                'YYYY-MM-DD"T"HH24:MI:SS"+08:00"'
            )
        );
        IF v_shift.source_ward_id = ANY(app_read_ward_ids()) THEN
            v_result := v_result || jsonb_build_object(
                'ward_id', v_shift.source_ward_id::text,
                'period_id', v_shift.source_period_id::text,
                'roster_version', v_shift.source_version
            );
        END IF;
        RETURN v_result;
    END IF;

    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION check_staff_oncall_duty_conflict(uuid, timestamptz, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION check_staff_oncall_duty_conflict(uuid, timestamptz, uuid) TO nsched_app;
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)
    op.execute(FUNCTIONS_UP)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE oncall_event, oncall_schedule_entry, oncall_rotation_member,
                   oncall_definition, bcc_notification
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM oncall_event)
               OR EXISTS (SELECT 1 FROM oncall_schedule_entry)
               OR EXISTS (SELECT 1 FROM oncall_rotation_member)
               OR EXISTS (SELECT 1 FROM oncall_definition)
               OR EXISTS (
                   SELECT 1 FROM bcc_notification
                    WHERE event_type IN (
                        'oncall_published',
                        'oncall_called',
                        'oncall_arrived',
                        'oncall_handed_over'
                    )
               )
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0020->0019 while S36 tiered oncall data exists';
            END IF;
        END $$;
    """)

    op.execute("""
        DROP POLICY IF EXISTS org_audit_dept_select ON audit_event;
        DROP POLICY IF EXISTS org_audit_dept_insert ON audit_event;
        DROP POLICY IF EXISTS org_bcc_insert_oncall_nurse_self ON bcc_notification;

        DROP FUNCTION IF EXISTS check_staff_oncall_duty_conflict(uuid, timestamptz, uuid);
        DROP TRIGGER IF EXISTS trg_guard_oncall_event_nurse_columns ON oncall_event;
        DROP FUNCTION IF EXISTS guard_oncall_event_nurse_columns();

        DROP TABLE IF EXISTS oncall_event;
        DROP TABLE IF EXISTS oncall_schedule_entry;
        DROP TABLE IF EXISTS oncall_rotation_member;
        DROP TABLE IF EXISTS oncall_definition;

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
                    'manual_bcc'
                )
            );

        DROP FUNCTION IF EXISTS app_write_campus_ids();
    """)
