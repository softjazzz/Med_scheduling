"""S19: encrypted, explicitly confirmed message previews.

Revision ID: 0009
Revises: 0008
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE ai_session ADD COLUMN privacy_version integer NOT NULL DEFAULT 0
            CHECK (privacy_version IN (0, 1));
        CREATE TABLE ai_message_preview (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES tenant (id),
            ward_id uuid NOT NULL REFERENCES ward (id),
            user_id uuid NOT NULL REFERENCES app_user (id),
            ai_session_id uuid NOT NULL REFERENCES ai_session (id),
            payload jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            confirmed_at timestamptz
        );
        CREATE INDEX ai_message_preview_session ON ai_message_preview (ai_session_id);
        ALTER TABLE ai_message_preview ENABLE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON ai_message_preview
            USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
        GRANT SELECT, INSERT, UPDATE ON ai_message_preview TO nsched_app;
    """)


def downgrade() -> None:
    # Never silently drop the only copy of a locally retained private note.
    op.execute("""
        LOCK TABLE ai_session, ai_message_preview IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM ai_message_preview) THEN
                RAISE EXCEPTION 'Private previews exist; restore a compatible backup instead';
            END IF;
        END $$;
        DROP TABLE ai_message_preview;
        ALTER TABLE ai_session DROP COLUMN privacy_version;
    """)
