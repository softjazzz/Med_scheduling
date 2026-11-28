"""Codex independent audit Batch 3 (P2-04): partial unique index for attendance_punch_record.

Replaces the full UNIQUE (tenant_id, external_punch_id) constraint on
`public.attendance_punch_record` with a partial unique index covering only non-rejected rows
(`WHERE routing_mode <> 'rejected'`). This allows gate attendance punches that were initially
rejected (e.g., before HR master sync created the staff record) to be resubmitted under their
original `external_punch_id` and successfully booked once HR master data is present, while
strictly preventing duplicate active/claimed punches.

Provides a lossless `0026 -> 0025` downgrade (with a safety guard if duplicate
`(tenant_id, external_punch_id)` rows exist).

Revision ID: 0026
Revises: 0025
"""

from __future__ import annotations

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE public.attendance_punch_record
            DROP CONSTRAINT IF EXISTS attendance_punch_record_tenant_id_external_punch_id_key;

        CREATE UNIQUE INDEX attendance_punch_record_active_external_punch_uidx
            ON public.attendance_punch_record (tenant_id, external_punch_id)
            WHERE routing_mode <> 'rejected';
    """)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE public.attendance_punch_record IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1
                  FROM public.attendance_punch_record
                 GROUP BY tenant_id, external_punch_id
                HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0026->0025: duplicate (tenant_id, external_punch_id) '
                    'rows exist in attendance_punch_record';
            END IF;
        END $$;

        DROP INDEX IF EXISTS public.attendance_punch_record_active_external_punch_uidx;

        ALTER TABLE public.attendance_punch_record
            ADD CONSTRAINT attendance_punch_record_tenant_id_external_punch_id_key
            UNIQUE (tenant_id, external_punch_id);
    """)
