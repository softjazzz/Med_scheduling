"""S38 (4E): multi-dimensional org reports & hospital interface contracts (HR master sync,
gate attendance punches, performance push/delta replay, Excel temp supplement), dual-layer
fail-closed RLS, settlement_delta_record attendance_punch extension, and stateful downgrade guard.

Revision ID: 0022
Revises: 0021
"""

from __future__ import annotations

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

SCHEMA_UP = """
ALTER TABLE settlement_delta_record
    DROP CONSTRAINT IF EXISTS settlement_delta_record_original_record_kind_check;
ALTER TABLE settlement_delta_record
    ADD CONSTRAINT settlement_delta_record_original_record_kind_check CHECK (
        original_record_kind IN (
            'work_hour_entry',
            'night_allowance_item',
            'oncall_event',
            'change_request',
            'attendance_punch'
        )
    );

-- 1. Unified hospital integration & Excel supplement delivery batch ledger
CREATE TABLE integration_delivery_batch (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    interface_kind text NOT NULL CHECK (
        interface_kind IN (
            'hr_master_sync',
            'attendance_punch_sync',
            'performance_push',
            'excel_temp_supplement'
        )
    ),
    direction text NOT NULL CHECK (direction IN ('inbound', 'outbound', 'manual_excel')),
    contract_mode text NOT NULL DEFAULT 'synthetic_contract'
        CHECK (contract_mode IN ('synthetic_contract', 'hospital_live')),
    delivery_id text NOT NULL,
    payload_sha256 char(64) NOT NULL,
    scope_level text NOT NULL DEFAULT 'tenant'
        CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward')),
    scope_id uuid NOT NULL,
    campus_id uuid,
    department_id uuid,
    ward_id uuid,
    status text NOT NULL CHECK (
        status IN ('dry_run', 'completed', 'partial_rejected', 'rejected', 'replayed')
    ),
    total_records integer NOT NULL DEFAULT 0 CHECK (total_records >= 0),
    accepted_records integer NOT NULL DEFAULT 0 CHECK (accepted_records >= 0),
    deduplicated_records integer NOT NULL DEFAULT 0 CHECK (deduplicated_records >= 0),
    delta_routed_records integer NOT NULL DEFAULT 0 CHECK (delta_routed_records >= 0),
    rejected_records integer NOT NULL DEFAULT 0 CHECK (rejected_records >= 0),
    replayed_from_batch_id uuid,
    summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, interface_kind, delivery_id),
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
    FOREIGN KEY (tenant_id, replayed_from_batch_id)
        REFERENCES integration_delivery_batch (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX integration_delivery_batch_kind_idx
    ON integration_delivery_batch (tenant_id, interface_kind, created_at DESC);

-- 2. HR master sync row-level audit & incremental change records
CREATE TABLE hr_sync_record (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    batch_id uuid NOT NULL,
    row_no integer NOT NULL CHECK (row_no >= 1),
    external_emp_no text NOT NULL,
    staff_code text,
    target_ward_id uuid,
    target_ward_code text NOT NULL,
    staff_id uuid,
    staff_ward_id uuid,
    action text NOT NULL CHECK (
        action IN ('create', 'update', 'transfer', 'unchanged', 'rejected')
    ),
    changed_fields text[] NOT NULL DEFAULT '{}'::text[],
    before_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
    after_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
    reject_code text,
    reject_reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, batch_id, row_no),
    FOREIGN KEY (tenant_id, batch_id) REFERENCES integration_delivery_batch (tenant_id, id),
    FOREIGN KEY (tenant_id, target_ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)
);

CREATE INDEX hr_sync_record_batch_idx
    ON hr_sync_record (tenant_id, batch_id, row_no);

CREATE INDEX hr_sync_record_emp_idx
    ON hr_sync_record (tenant_id, external_emp_no, created_at DESC);

-- 3. Gate attendance actual punch records & ledger/delta routing
CREATE TABLE attendance_punch_record (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    batch_id uuid NOT NULL,
    external_punch_id text NOT NULL,
    source_channel text NOT NULL DEFAULT 'gate_api'
        CHECK (source_channel IN ('gate_api', 'excel_supplement')),
    external_emp_no text,
    staff_code text,
    staff_id uuid,
    staff_ward_id uuid,
    ward_id uuid,
    gate_device_id text NOT NULL DEFAULT '',
    punch_type text NOT NULL DEFAULT 'work' CHECK (punch_type IN ('work', 'leave', 'overtime')),
    shift_code text,
    clock_in_at timestamptz NOT NULL,
    clock_out_at timestamptz NOT NULL,
    worked_minutes integer NOT NULL CHECK (worked_minutes >= 0),
    is_cross_midnight boolean NOT NULL DEFAULT false,
    attributed_work_date date NOT NULL,
    settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    payload_sha256 char(64) NOT NULL,
    routing_mode text NOT NULL CHECK (
        routing_mode IN ('work_hour_entry', 'settled_month_delta', 'leave_only', 'rejected')
    ),
    work_hour_entry_id uuid,
    settlement_delta_id uuid,
    reject_code text,
    reject_reason text,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, external_punch_id),
    CHECK (clock_out_at > clock_in_at OR routing_mode = 'rejected'),
    FOREIGN KEY (tenant_id, batch_id) REFERENCES integration_delivery_batch (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, work_hour_entry_id) REFERENCES work_hour_entry (tenant_id, id),
    FOREIGN KEY (tenant_id, settlement_delta_id)
        REFERENCES settlement_delta_record (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX attendance_punch_ward_month_idx
    ON attendance_punch_record (tenant_id, ward_id, settlement_month, staff_id);

CREATE INDEX attendance_punch_batch_idx
    ON attendance_punch_record (tenant_id, batch_id);

-- 4. Performance system push/pull export batch & replay ledger
CREATE TABLE performance_push_batch (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    delivery_batch_id uuid NOT NULL,
    batch_key text NOT NULL,
    contract_mode text NOT NULL DEFAULT 'synthetic_contract'
        CHECK (contract_mode IN ('synthetic_contract', 'hospital_live')),
    scope_level text NOT NULL CHECK (scope_level IN ('tenant', 'campus', 'department', 'ward')),
    scope_id uuid NOT NULL,
    campus_id uuid,
    department_id uuid,
    ward_id uuid,
    settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    caliber text NOT NULL CHECK (
        caliber IN ('published_plan', 'approved_adjusted', 'actual_attendance')
    ),
    push_mode text NOT NULL DEFAULT 'incremental_delta'
        CHECK (push_mode IN ('full_snapshot', 'incremental_delta')),
    status text NOT NULL DEFAULT 'pushed'
        CHECK (status IN ('pushed', 'replayed', 'empty_no_delta')),
    item_count integer NOT NULL DEFAULT 0 CHECK (item_count >= 0),
    skipped_already_pushed_count integer NOT NULL DEFAULT 0
        CHECK (skipped_already_pushed_count >= 0),
    total_workload_minutes bigint NOT NULL DEFAULT 0,
    total_performance_minutes bigint NOT NULL DEFAULT 0,
    total_allowance_cents bigint NOT NULL DEFAULT 0,
    total_delta_cents bigint NOT NULL DEFAULT 0,
    payload_sha256 char(64) NOT NULL,
    payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    replay_count integer NOT NULL DEFAULT 0 CHECK (replay_count >= 0),
    last_replayed_at timestamptz,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, batch_key),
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
    FOREIGN KEY (tenant_id, delivery_batch_id)
        REFERENCES integration_delivery_batch (tenant_id, id),
    FOREIGN KEY (tenant_id, campus_id) REFERENCES site (tenant_id, id),
    FOREIGN KEY (tenant_id, department_id) REFERENCES department (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id)
);

CREATE INDEX performance_push_batch_month_idx
    ON performance_push_batch (tenant_id, settlement_month, created_at DESC);

-- 5. Performance push record-level deduplication & incremental delta fingerprints
CREATE TABLE performance_push_item (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    push_batch_id uuid NOT NULL,
    ward_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    staff_ward_id uuid NOT NULL,
    settlement_month char(7) NOT NULL CHECK (settlement_month ~ '^\\d{4}-(0[1-9]|1[0-2])$'),
    item_kind text NOT NULL CHECK (
        item_kind IN ('roster_summary', 'work_hours', 'night_allowance_item', 'settlement_delta')
    ),
    source_record_id text NOT NULL,
    record_fingerprint char(64) NOT NULL,
    payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, item_kind, source_record_id, record_fingerprint),
    FOREIGN KEY (tenant_id, push_batch_id) REFERENCES performance_push_batch (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, staff_ward_id, staff_id) REFERENCES staff (tenant_id, ward_id, id)
);

CREATE INDEX performance_push_item_batch_idx
    ON performance_push_item (tenant_id, push_batch_id, item_kind);
"""

RLS_UP = """
-- 1. integration_delivery_batch
ALTER TABLE integration_delivery_batch ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON integration_delivery_batch TO nsched_app;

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

-- 2. hr_sync_record
ALTER TABLE hr_sync_record ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT ON hr_sync_record TO nsched_app;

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

-- 3. attendance_punch_record
ALTER TABLE attendance_punch_record ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT ON attendance_punch_record TO nsched_app;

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

-- 4. performance_push_batch
ALTER TABLE performance_push_batch ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON performance_push_batch TO nsched_app;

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

-- 5. performance_push_item
ALTER TABLE performance_push_item ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT ON performance_push_item TO nsched_app;

CREATE POLICY org_perf_push_item_select ON performance_push_item FOR SELECT
    USING (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND ward_id = ANY(app_read_ward_ids())
    );

CREATE POLICY org_perf_push_item_insert ON performance_push_item FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() = 'nursing_dept'
        AND ward_id = ANY(app_write_ward_ids())
    );
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE performance_push_item, performance_push_batch, attendance_punch_record,
                   hr_sync_record, integration_delivery_batch, settlement_delta_record
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM performance_push_item)
               OR EXISTS (SELECT 1 FROM performance_push_batch)
               OR EXISTS (SELECT 1 FROM attendance_punch_record)
               OR EXISTS (SELECT 1 FROM hr_sync_record)
               OR EXISTS (SELECT 1 FROM integration_delivery_batch)
               OR EXISTS (
                   SELECT 1 FROM settlement_delta_record
                    WHERE original_record_kind = 'attendance_punch'
               )
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0022->0021 while S38 org reports '
                    '/ hospital interface data exists';
            END IF;
        END $$;
    """)

    op.execute("""
        DROP TABLE IF EXISTS performance_push_item;
        DROP TABLE IF EXISTS performance_push_batch;
        DROP TABLE IF EXISTS attendance_punch_record;
        DROP TABLE IF EXISTS hr_sync_record;
        DROP TABLE IF EXISTS integration_delivery_batch;

        ALTER TABLE settlement_delta_record
            DROP CONSTRAINT IF EXISTS settlement_delta_record_original_record_kind_check;
        ALTER TABLE settlement_delta_record
            ADD CONSTRAINT settlement_delta_record_original_record_kind_check CHECK (
                original_record_kind IN (
                    'work_hour_entry',
                    'night_allowance_item',
                    'oncall_event',
                    'change_request'
                )
            );
    """)
