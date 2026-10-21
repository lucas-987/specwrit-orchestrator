CREATE TABLE schema_version (
    version integer NOT NULL CHECK (version >= 0)
);
INSERT INTO schema_version (version) VALUES (0);

CREATE TABLE attempt (
    id text PRIMARY KEY,
    session text NOT NULL,
    attempt integer NOT NULL CHECK (attempt >= 1),
    project text NOT NULL,
    milestone text NOT NULL,
    ticket text,
    situation text NOT NULL CHECK (
        situation IN ('start_ticket', 'resume_ticket', 'address_review', 'publish_milestone')
    ),
    profile text NOT NULL,
    image text NOT NULL,
    argv_json text NOT NULL CHECK (
        CASE WHEN json_valid(argv_json) THEN json_type(argv_json) = 'array' ELSE 0 END
    ),
    state text NOT NULL CHECK (
        state IN (
            'requested', 'preparing', 'starting', 'running', 'collecting', 'delivered',
            'handed_to_human', 'agent_stopped', 'failed', 'timed_out', 'usage_limited',
            'cancelled'
        )
    ),
    outcome_reason text,
    request_state_entered_at text,
    moved_state_entered_at text,
    stop_cause text CHECK (stop_cause IN ('timeout', 'operator')),
    pending_tracker_actions_json text NOT NULL DEFAULT '[]' CHECK (
        CASE
            WHEN json_valid(pending_tracker_actions_json)
            THEN json_type(pending_tracker_actions_json) = 'array'
            ELSE 0
        END
    ),
    counts_against_budget integer NOT NULL DEFAULT 1 CHECK (counts_against_budget IN (0, 1)),
    requested_at text NOT NULL,
    started_at text,
    ended_at text,
    exit_code integer,
    container_id text,
    sidecar_id text,
    final_message text,
    UNIQUE (session, attempt),
    CHECK (ticket IS NOT NULL OR situation = 'publish_milestone'),
    CHECK (request_state_entered_at IS NOT NULL OR situation = 'publish_milestone'),
    CHECK (
        ended_at IS NOT NULL OR state NOT IN (
            'delivered', 'handed_to_human', 'agent_stopped', 'failed', 'timed_out',
            'usage_limited', 'cancelled'
        )
    )
);

CREATE INDEX attempt_project_state ON attempt (project, state);
CREATE INDEX attempt_ticket_request_state_entered_at ON attempt (ticket, request_state_entered_at);

CREATE TABLE attempt_transition (
    attempt_id text NOT NULL REFERENCES attempt (id),
    seq integer NOT NULL CHECK (seq >= 1),
    from_state text,
    to_state text NOT NULL CHECK (
        to_state IN (
            'requested', 'preparing', 'starting', 'running', 'collecting', 'delivered',
            'handed_to_human', 'agent_stopped', 'failed', 'timed_out', 'usage_limited',
            'cancelled'
        )
    ),
    at text NOT NULL,
    reason text,
    PRIMARY KEY (attempt_id, seq),
    CHECK (from_state IS NOT NULL OR seq = 1)
);
