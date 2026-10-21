CREATE TABLE ticket_hold (
    ticket text PRIMARY KEY,
    project text NOT NULL,
    reason text NOT NULL CHECK (
        reason IN ('budget_exhausted', 'timed_out', 'cancelled', 'orphan', 'publish_failed')
    ),
    held_at text NOT NULL,
    held_state_entered_at text NOT NULL
);

CREATE TABLE project_pause (
    project text PRIMARY KEY,
    cause text NOT NULL CHECK (cause IN ('manual', 'usage_limit')),
    since text NOT NULL,
    until text,
    reason text,
    CHECK ((cause = 'manual') = (until IS NULL))
);

CREATE TABLE flag (
    name text PRIMARY KEY,
    value_json text NOT NULL CHECK (json_valid(value_json)),
    updated_at text NOT NULL
);
