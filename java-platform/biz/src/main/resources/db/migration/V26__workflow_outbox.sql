-- Business writes enqueue in the caller's transaction. A timed lease covers publication only.
CREATE TABLE workflow_outbox (
    id uuid PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES design_sessions(id) ON DELETE CASCADE,
    stage text NOT NULL CHECK (stage IN ('A1','A2','A3','A4','A5')),
    input_id uuid NOT NULL,
    ir2_id uuid,
    review_id uuid,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempts integer NOT NULL DEFAULT 0,
    last_error text,
    sent_at timestamptz,
    CHECK (stage <> 'A4' OR ir2_id IS NOT NULL)
);
CREATE INDEX workflow_outbox_pending ON workflow_outbox(next_attempt_at,created_at) WHERE sent_at IS NULL;
CREATE INDEX workflow_outbox_session ON workflow_outbox(session_id,created_at DESC);
