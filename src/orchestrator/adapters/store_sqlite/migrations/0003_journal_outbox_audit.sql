CREATE TABLE decision (
    id text PRIMARY KEY,
    project text NOT NULL,
    at text NOT NULL,
    dry_run integer NOT NULL CONSTRAINT decision_dry_run_is_boolean CHECK (dry_run IN (0, 1)),
    snapshot_digest text NOT NULL,
    phases_json text NOT NULL CONSTRAINT decision_phases_is_object CHECK (
        CASE WHEN json_valid(phases_json) THEN json_type(phases_json) = 'object' ELSE 0 END
    ),
    actions_json text NOT NULL CONSTRAINT decision_actions_is_array CHECK (
        CASE WHEN json_valid(actions_json) THEN json_type(actions_json) = 'array' ELSE 0 END
    )
);

CREATE TABLE notification_outbox (
    id integer PRIMARY KEY,
    event text NOT NULL,
    subject text NOT NULL,
    severity text NOT NULL CONSTRAINT outbox_severity_known CHECK (severity IN ('info', 'warning', 'critical')),
    payload_json text NOT NULL CONSTRAINT outbox_payload_is_object CHECK (
        CASE WHEN json_valid(payload_json) THEN json_type(payload_json) = 'object' ELSE 0 END
    ),
    created_at text NOT NULL,
    sent_at text,
    attempts integer NOT NULL DEFAULT 0
        CONSTRAINT outbox_attempts_not_negative CHECK (attempts >= 0),
    last_error text,
    CONSTRAINT outbox_event_subject_time_unique UNIQUE (event, subject, created_at)
);

CREATE TABLE audit (
    id integer PRIMARY KEY,
    at text NOT NULL,
    peer_uid integer,
    method text NOT NULL,
    path text,
    -- The NULL test is explicit: some SQLite versions answer 0 for json_valid(NULL).
    body_json text CONSTRAINT audit_body_is_json CHECK (body_json IS NULL OR json_valid(body_json)),
    status integer,
    result text
);
