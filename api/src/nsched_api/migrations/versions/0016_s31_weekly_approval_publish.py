"""S31 (2C): weekly approval workflow, approval_required flag, publication link, and dual-layer RLS.

Revision ID: 0016
Revises: 0015
"""

from __future__ import annotations

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

SCHEMA_UP = """
ALTER TABLE schedule_period
    ADD CONSTRAINT schedule_period_tenant_ward_id_key UNIQUE (tenant_id, ward_id, id),
    ADD COLUMN approval_required boolean NOT NULL DEFAULT false;

ALTER TABLE roster_version
    ADD CONSTRAINT roster_version_tenant_period_ver_key UNIQUE (tenant_id, period_id, version);

CREATE TABLE roster_approval (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL,
    period_id uuid NOT NULL,
    roster_version integer NOT NULL CHECK (roster_version >= 1),
    rule_set_version integer NOT NULL,
    config_version integer NOT NULL,
    requests_version integer NOT NULL,
    status text NOT NULL CHECK (
        status IN ('pending_approval', 'approved', 'rejected', 'withdrawn', 'invalidated')
    ),
    submitted_by uuid NOT NULL,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    submit_note text,
    decided_by uuid,
    decided_at timestamptz,
    decision_note text,
    invalidated_reason text,
    invalidated_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id) REFERENCES ward (tenant_id, id),
    FOREIGN KEY (tenant_id, ward_id, period_id) REFERENCES schedule_period (tenant_id, ward_id, id),
    FOREIGN KEY (tenant_id, period_id, roster_version)
        REFERENCES roster_version (tenant_id, period_id, version),
    FOREIGN KEY (tenant_id, submitted_by) REFERENCES app_user (tenant_id, id),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES app_user (tenant_id, id)
);

CREATE UNIQUE INDEX roster_approval_one_active_per_period
    ON roster_approval (period_id)
    WHERE status IN ('pending_approval', 'approved');

CREATE INDEX roster_approval_filter_idx
    ON roster_approval (tenant_id, ward_id, status, submitted_at DESC);

CREATE INDEX roster_approval_period_idx
    ON roster_approval (tenant_id, period_id, submitted_at DESC);

CREATE INDEX roster_approval_decided_by_idx
    ON roster_approval (tenant_id, decided_by, status)
    WHERE decided_by IS NOT NULL;

ALTER TABLE roster_publication
    ADD COLUMN approval_id uuid,
    ADD CONSTRAINT roster_publication_tenant_approval_fkey
        FOREIGN KEY (tenant_id, approval_id) REFERENCES roster_approval (tenant_id, id);
"""

RLS_UP = """
ALTER TABLE roster_approval ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE ON roster_approval TO nsched_app;

CREATE POLICY org_roster_approval_select ON roster_approval FOR SELECT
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
                app_actor_role() = 'worker'
                AND ward_id = ANY(app_read_ward_ids())
            )
        )
    );

CREATE POLICY org_roster_approval_insert ON roster_approval FOR INSERT
    WITH CHECK (
        tenant_id = app_current_tenant()
        AND app_actor_role() IN (
            'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
        )
        AND ward_id = ANY(app_write_ward_ids())
    );

CREATE POLICY org_roster_approval_update ON roster_approval FOR UPDATE
    USING (
        tenant_id = app_current_tenant()
        AND (
            (
                app_actor_role() IN (
                    'head_nurse', 'scheduler_specialist', 'dept_head_nurse', 'nursing_dept'
                )
                AND ward_id = ANY(app_write_ward_ids())
            )
            OR (
                app_actor_role() = 'worker'
                AND ward_id = ANY(app_write_ward_ids())
                AND status IN ('pending_approval', 'approved')
            )
        )
    )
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
                app_actor_role() = 'worker'
                AND ward_id = ANY(app_write_ward_ids())
                AND status = 'invalidated'
            )
        )
    );
"""


def upgrade() -> None:
    op.execute(SCHEMA_UP)
    op.execute(RLS_UP)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE roster_approval, roster_publication, schedule_period, roster_version
            IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM roster_approval)
               OR EXISTS (SELECT 1 FROM schedule_period WHERE approval_required)
               OR EXISTS (SELECT 1 FROM roster_publication WHERE approval_id IS NOT NULL)
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0016->0015 while weekly approval data exists';
            END IF;
        END $$;
    """)

    op.execute("""
        ALTER TABLE roster_publication
            DROP CONSTRAINT IF EXISTS roster_publication_tenant_approval_fkey,
            DROP COLUMN IF EXISTS approval_id;

        DROP POLICY IF EXISTS org_roster_approval_select ON roster_approval;
        DROP POLICY IF EXISTS org_roster_approval_insert ON roster_approval;
        DROP POLICY IF EXISTS org_roster_approval_update ON roster_approval;
        DROP TABLE IF EXISTS roster_approval;

        ALTER TABLE roster_version
            DROP CONSTRAINT IF EXISTS roster_version_tenant_period_ver_key;

        ALTER TABLE schedule_period
            DROP COLUMN IF EXISTS approval_required,
            DROP CONSTRAINT IF EXISTS schedule_period_tenant_ward_id_key;
    """)
