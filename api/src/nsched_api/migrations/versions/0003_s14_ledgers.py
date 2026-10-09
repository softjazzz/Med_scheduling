"""S14: ledger window setting and opening balances.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

APP = "nsched_app"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE ward ADD COLUMN ledger_window text NOT NULL DEFAULT 'year'
            CHECK (ledger_window IN ('year', 'rolling_12m'));

        CREATE TABLE ledger_opening (
            tenant_id uuid NOT NULL REFERENCES tenant (id),
            ward_id uuid NOT NULL REFERENCES ward (id),
            ledger_key text NOT NULL,
            staff_code text NOT NULL,
            count integer NOT NULL CHECK (count >= 0),
            as_of date NOT NULL,
            PRIMARY KEY (ward_id, ledger_key, staff_code)
        );
        ALTER TABLE ledger_opening ENABLE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON ledger_opening
            USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
        """
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ledger_opening TO {APP}")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ledger_opening")
    op.execute("ALTER TABLE ward DROP COLUMN IF EXISTS ledger_window")
