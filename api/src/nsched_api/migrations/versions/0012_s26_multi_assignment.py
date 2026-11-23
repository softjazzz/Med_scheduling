"""Add multi-assignment storage columns to roster_version (S26 / 1B).

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE roster_version
            ADD COLUMN assignments jsonb,
            ADD COLUMN has_multi_assignments boolean NOT NULL DEFAULT false;
    """)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE roster_version IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM roster_version WHERE has_multi_assignments) THEN
                RAISE EXCEPTION
                    'Multi-assignment rosters exist; restore a compatible backup instead';
            END IF;
        END $$;
        ALTER TABLE roster_version
            DROP COLUMN has_multi_assignments,
            DROP COLUMN assignments;
    """)
