"""S19: permanently isolate wake-up events for retained legacy conversations.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _claim_function(*, exclude_suppressed: bool) -> None:
    suppression = "AND c.suppressed_at IS NULL" if exclude_suppressed else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION claim_ai_events(p_limit integer, p_retry_seconds integer)
        RETURNS TABLE (event_id uuid, tenant_id uuid)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
        BEGIN
            RETURN QUERY
            UPDATE ai_event e
               SET attempts = e.attempts + 1,
                   next_attempt_at = now() + make_interval(secs => p_retry_seconds)
             WHERE e.id IN (
                 SELECT c.id FROM ai_event c
                  WHERE c.delivered_at IS NULL AND c.next_attempt_at <= now()
                    AND c.attempts < 10 {suppression}
                  ORDER BY c.next_attempt_at
                  FOR UPDATE SKIP LOCKED
                  LIMIT p_limit)
            RETURNING e.id, e.tenant_id;
        END;
        $$;
        REVOKE ALL ON FUNCTION claim_ai_events(integer, integer) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION claim_ai_events(integer, integer) TO nsched_app;
    """)


def upgrade() -> None:
    op.execute("ALTER TABLE ai_event ADD COLUMN suppressed_at timestamptz")
    _claim_function(exclude_suppressed=True)


def downgrade() -> None:
    # Check under the same lock as DROP: a concurrent suppression must not be lost.
    op.execute("""
        LOCK TABLE ai_event IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM ai_event WHERE suppressed_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Suppressed AI events exist; restore a compatible backup instead';
            END IF;
        END $$;
    """)
    _claim_function(exclude_suppressed=False)
    op.execute("ALTER TABLE ai_event DROP COLUMN suppressed_at")
