"""S04: imported history periods and pattern decisions.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

APP = "nsched_app"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE schedule_period ADD COLUMN origin text NOT NULL DEFAULT 'planned'
            CHECK (origin IN ('planned', 'imported'));

        ALTER TABLE roster_version DROP CONSTRAINT roster_version_source_check;
        ALTER TABLE roster_version ADD CONSTRAINT roster_version_source_check
            CHECK (source IN ('solve', 'manual', 'repair', 'swap', 'import'));

        ALTER TABLE roster_publication DROP CONSTRAINT roster_publication_kind_check;
        ALTER TABLE roster_publication ADD CONSTRAINT roster_publication_kind_check
            CHECK (kind IN ('publish', 'repair', 'swap', 'change', 'import'));

        CREATE TABLE pattern_decision (
            tenant_id uuid NOT NULL REFERENCES tenant (id),
            ward_id uuid NOT NULL REFERENCES ward (id),
            hypothesis_key text NOT NULL,
            kind text NOT NULL,
            decision text NOT NULL CHECK (decision IN ('accepted', 'rejected')),
            decided_by uuid NOT NULL REFERENCES app_user (id),
            decided_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (ward_id, hypothesis_key)
        );
        ALTER TABLE pattern_decision ENABLE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON pattern_decision
            USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
        """
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON pattern_decision TO {APP}")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pattern_decision")
    op.execute("ALTER TABLE schedule_period DROP COLUMN IF EXISTS origin")
