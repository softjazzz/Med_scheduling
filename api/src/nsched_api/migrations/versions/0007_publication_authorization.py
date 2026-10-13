"""S19: immutable authorization for changes to published roster cells.

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Do not invent authorization for existing immutable versions.
    op.execute("ALTER TABLE roster_version ADD COLUMN change_authorization jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE roster_version DROP COLUMN change_authorization")
