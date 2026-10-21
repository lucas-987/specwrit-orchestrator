CREATE TABLE decision (
    id text PRIMARY KEY,
    project text NOT NULL,
    at text NOT NULL,
    dry_run integer NOT NULL CHECK (dry_run IN (0, 1)),
    snapshot_digest text NOT NULL,
    phases_json text NOT NULL CHECK (
        CASE WHEN json_valid(phases_json) THEN json_type(phases_json) = 'object' ELSE 0 END
    ),
    actions_json text NOT NULL CHECK (
        CASE WHEN json_valid(actions_json) THEN json_type(actions_json) = 'array' ELSE 0 END
    )
);

CREATE TABLE notification_outbox (
    id integer PRIMARY KEY,
    event text NOT NULL,
    subject text NOT NULL,
    severity text NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    payload_json text NOT NULL CHECK (
        CASE WHEN json_valid(payload_json) THEN json_type(payload_json) = 'object' ELSE 0 END
    ),
    created_at text NOT NULL,
    sent_at text,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error text,
    UNIQUE (event, subject, created_at)
);

CREATE TABLE audit (
    id integer PRIMARY KEY,
    at text NOT NULL,
    peer_uid integer,
    method text NOT NULL,
    path text,
    body_json text CHECK (json_valid(body_json)),
    status integer,
    result text
);
