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
            IF EXISTS (
                SELECT 1
                  FROM roster_version rv
                 WHERE rv.has_multi_assignments
                    OR (
                        rv.assignments IS NOT NULL
                        AND jsonb_typeof(rv.assignments) = 'array'
                        AND EXISTS (
                            SELECT 1
                              FROM jsonb_array_elements(rv.assignments) AS a
                             WHERE coalesce(a->>'slot', 'primary') <> 'primary'
                                OR coalesce((a->>'is_external_support')::boolean, false)
                                OR (
                                    a ? 'service_scope'
                                    AND (
                                        coalesce(a->'service_scope'->>'level', 'ward') <> 'ward'
                                        OR (
                                            coalesce(a->'service_scope'->>'id', '') <> ''
                                            AND (a->'service_scope'->>'id') <> rv.ward_id::text
                                        )
                                    )
                                )
                                OR coalesce(a->>'staff', '') = ''
                                OR coalesce(a->>'date', '') = ''
                                OR (
                                    coalesce(a->>'assignment_id', '') <> ''
                                    AND (a->>'assignment_id') IS DISTINCT FROM (
                                        'legacy:'
                                        || coalesce(a->>'staff', '')
                                        || ':'
                                        || coalesce(a->>'date', '')
                                        || ':'
                                        || 'primary'
                                    )
                                )
                        )
                    )
                    OR (
                        rv.locks IS NOT NULL
                        AND jsonb_typeof(rv.locks) = 'array'
                        AND EXISTS (
                            SELECT 1
                              FROM jsonb_array_elements(rv.locks) AS l
                             WHERE coalesce(l->>'assignment_id', '') <> ''
                        )
                    )
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade 0012->0011: multi-assignment or persistent '
                    'native assignment_id records exist; restore a compatible backup instead';
            END IF;
        END $$;
        ALTER TABLE roster_version
            DROP COLUMN has_multi_assignments,
            DROP COLUMN assignments;
    """)
