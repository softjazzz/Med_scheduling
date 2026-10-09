"""S05: AI sessions, rule-change proposals and wake-up events.

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

APP = "nsched_app"

RLS_TABLES = {
    "ai_session": "SELECT, INSERT, UPDATE",
    "proposal": "SELECT, INSERT, UPDATE",
    "ai_event": "SELECT, INSERT, UPDATE",
}

SCHEMA = """
-- One DSH session per conversation; identity of tool calls comes from here (S05-Q3).
CREATE TABLE ai_session (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    user_id uuid NOT NULL REFERENCES app_user (id),
    dsh_session_id text NOT NULL UNIQUE,
    title text,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_user_message_at timestamptz
);
CREATE INDEX ai_session_user ON ai_session (user_id, ward_id, created_at DESC);

CREATE TABLE proposal (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ward_id uuid NOT NULL REFERENCES ward (id),
    ai_session_id uuid NOT NULL REFERENCES ai_session (id),
    kind text NOT NULL CHECK (kind IN ('rule.create', 'rule.update', 'rule.disable')),
    target_rule_id text NOT NULL,
    origin text NOT NULL CHECK (origin IN
        ('interview', 'history_pattern', 'change_followup', 'nurse_request')),
    quote text NOT NULL,
    draft jsonb,
    -- the target rule as it was when proposed; a different rule now means stale (S05-Q7)
    base_entry jsonb,
    base_version integer NOT NULL,
    preview jsonb NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN
        ('pending', 'accepted', 'accepted_modified', 'rejected', 'stale', 'expired')),
    decision_reason text,
    decided_by uuid REFERENCES app_user (id),
    decided_at timestamptz,
    result_version integer,
    tool_call_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CHECK ((kind = 'rule.disable') = (draft IS NULL)),
    CHECK ((kind = 'rule.create') = (base_entry IS NULL))
);
CREATE INDEX proposal_ward ON proposal (ward_id, status, created_at DESC);
CREATE INDEX proposal_session ON proposal (ai_session_id, created_at);
-- A retried tool call does not create a second proposal.
CREATE UNIQUE INDEX proposal_tool_call ON proposal (ai_session_id, tool_call_id)
    WHERE tool_call_id IS NOT NULL;

-- Outbox of wake-up prompts to deliver to the DSH session (S05-Q8, AC-08).
CREATE TABLE ai_event (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenant (id),
    ai_session_id uuid NOT NULL REFERENCES ai_session (id),
    proposal_id uuid NOT NULL REFERENCES proposal (id),
    status text NOT NULL,
    request_id text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    delivered_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    last_error text
);
CREATE INDEX ai_event_due ON ai_event (next_attempt_at) WHERE delivered_at IS NULL;

-- The internal tool endpoint knows only the DSH session id; this is the one step
-- that crosses tenants. Everything after it runs under the returned tenant.
CREATE FUNCTION resolve_ai_session(p_dsh_session_id text)
RETURNS TABLE (ai_session_id uuid, tenant_id uuid, ward_id uuid, user_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT s.id, s.tenant_id, s.ward_id, s.user_id
      FROM ai_session s WHERE s.dsh_session_id = p_dsh_session_id;
$$;
REVOKE ALL ON FUNCTION resolve_ai_session(text) FROM PUBLIC;

-- Workers pick due, undelivered events across tenants and push them back by
-- p_retry_seconds so a crashed delivery is retried later, not twice at once.
CREATE FUNCTION claim_ai_events(p_limit integer, p_retry_seconds integer)
RETURNS TABLE (event_id uuid, tenant_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
    RETURN QUERY
    UPDATE ai_event e
       SET attempts = e.attempts + 1,
           next_attempt_at = now() + make_interval(secs => p_retry_seconds)
     WHERE e.id IN (
         SELECT c.id FROM ai_event c
          WHERE c.delivered_at IS NULL AND c.next_attempt_at <= now() AND c.attempts < 10
          ORDER BY c.next_attempt_at
          FOR UPDATE SKIP LOCKED
          LIMIT p_limit)
    RETURNING e.id, e.tenant_id;
END;
$$;
REVOKE ALL ON FUNCTION claim_ai_events(integer, integer) FROM PUBLIC;
"""


def upgrade() -> None:
    op.execute(SCHEMA)
    op.execute(f"GRANT EXECUTE ON FUNCTION resolve_ai_session(text) TO {APP}")
    op.execute(f"GRANT EXECUTE ON FUNCTION claim_ai_events(integer, integer) TO {APP}")
    for table, privileges in RLS_TABLES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            "WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )
        op.execute(f"GRANT {privileges} ON {table} TO {APP}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS claim_ai_events(integer, integer)")
    op.execute("DROP FUNCTION IF EXISTS resolve_ai_session(text)")
    for table in reversed(list(RLS_TABLES)):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
