"""S10: publication records, repair jobs, new roster sources.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

APP = "nsched_app"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE schedule_period ADD COLUMN published_version integer;

        ALTER TABLE roster_version DROP CONSTRAINT roster_version_source_check;
        ALTER TABLE roster_version ADD CONSTRAINT roster_version_source_check
            CHECK (source IN ('solve', 'manual', 'repair', 'swap'));

        ALTER TABLE solve_job
            ADD COLUMN kind text NOT NULL DEFAULT 'generate'
                CHECK (kind IN ('generate', 'repair')),
            ADD COLUMN repair jsonb;

        CREATE TABLE roster_publication (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenant (id),
            ward_id uuid NOT NULL REFERENCES ward (id),
            period_id uuid NOT NULL REFERENCES schedule_period (id),
            version integer NOT NULL,
            kind text NOT NULL CHECK (kind IN ('publish', 'repair', 'swap', 'change')),
            previous_version integer,
            changes jsonb NOT NULL DEFAULT '[]',
            notify text[] NOT NULL DEFAULT '{}',
            note text,
            published_by uuid NOT NULL REFERENCES app_user (id),
            published_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX roster_publication_period ON roster_publication (period_id, published_at);
        ALTER TABLE roster_publication ENABLE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON roster_publication
            USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
        """
    )
    op.execute(f"GRANT SELECT, INSERT ON roster_publication TO {APP}")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS roster_publication")
    op.execute("ALTER TABLE solve_job DROP COLUMN IF EXISTS repair, DROP COLUMN IF EXISTS kind")
    op.execute("ALTER TABLE schedule_period DROP COLUMN IF EXISTS published_version")
