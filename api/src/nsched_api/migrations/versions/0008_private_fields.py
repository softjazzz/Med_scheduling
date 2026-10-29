"""S19: private envelopes beside public business projections.

Revision ID: 0008
Revises: 0007

Only storage structure is added. Existing plaintext requires an explicit,
separately authorized maintenance conversion; upgrades never invent consent
or rewrite immutable business history.
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE rule_set_version ADD COLUMN private_fields jsonb, "
        "ADD COLUMN public_note boolean NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE proposal ADD COLUMN private_fields jsonb, "
        "ADD COLUMN private_version integer NOT NULL DEFAULT 1 CHECK (private_version >= 1), "
        "ADD COLUMN resolved_entry jsonb, ADD COLUMN resolved_preview jsonb"
    )


def downgrade() -> None:
    # Dropping the only copy of private data is not a safe schema rollback.
    # Lock before inspecting: a writer waiting to commit must be visible to the check.
    op.execute("LOCK TABLE rule_set_version, proposal IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM rule_set_version WHERE private_fields IS NOT NULL)
               OR EXISTS (SELECT 1 FROM proposal WHERE private_fields IS NOT NULL
                          OR resolved_entry IS NOT NULL OR resolved_preview IS NOT NULL)
            THEN
                RAISE EXCEPTION 'Private data exists; restore a compatible backup instead';
            END IF;
        END $$;
    """)
    op.execute(
        "ALTER TABLE proposal DROP COLUMN resolved_preview, DROP COLUMN resolved_entry, "
        "DROP COLUMN private_version, DROP COLUMN private_fields"
    )
    op.execute("ALTER TABLE rule_set_version DROP COLUMN private_fields, DROP COLUMN public_note")
