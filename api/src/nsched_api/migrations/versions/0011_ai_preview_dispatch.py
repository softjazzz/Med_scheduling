"""Persist preview send claims without holding a connection during transport.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE ai_message_preview
            ADD COLUMN send_started_at timestamptz,
            ADD COLUMN dispatch_payload jsonb,
            ADD COLUMN claim_token uuid,
            ADD COLUMN claim_until timestamptz,
            ADD CONSTRAINT ai_preview_dispatch_snapshot CHECK (
                (send_started_at IS NULL) = (dispatch_payload IS NULL)),
            ADD CONSTRAINT ai_preview_dispatch_claim CHECK (
                (claim_token IS NULL) = (claim_until IS NULL)
                AND (claim_token IS NULL OR send_started_at IS NOT NULL));
    """)


def downgrade() -> None:
    # A reservation in idempotency_record is not proof of a bridge receipt.
    # Old code must never replay it as a successful send after a rollback.
    op.execute("""
        LOCK TABLE ai_message_preview IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM ai_message_preview WHERE send_started_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Preview dispatches exist; restore a compatible backup instead';
            END IF;
        END $$;
        ALTER TABLE ai_message_preview
            DROP CONSTRAINT ai_preview_dispatch_claim,
            DROP CONSTRAINT ai_preview_dispatch_snapshot,
            DROP COLUMN claim_until,
            DROP COLUMN claim_token,
            DROP COLUMN dispatch_payload,
            DROP COLUMN send_started_at;
    """)
