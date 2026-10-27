CREATE TABLE attempt_metrics (
    attempt_id text NOT NULL PRIMARY KEY REFERENCES attempt (id),
    partial integer NOT NULL CONSTRAINT metrics_partial_is_boolean CHECK (partial IN (0, 1)),
    queue_wait_s real CONSTRAINT metrics_queue_wait_not_negative CHECK (queue_wait_s >= 0),
    prepare_duration_s real CONSTRAINT metrics_prepare_duration_not_negative CHECK (prepare_duration_s >= 0),
    sidecar_ready_duration_s real CONSTRAINT metrics_sidecar_ready_duration_not_negative CHECK (sidecar_ready_duration_s >= 0),
    wall_time_s real CONSTRAINT metrics_wall_time_not_negative CHECK (wall_time_s >= 0),
    api_time_s real CONSTRAINT metrics_api_time_not_negative CHECK (api_time_s >= 0),
    input_tokens integer CONSTRAINT metrics_input_tokens_not_negative CHECK (input_tokens >= 0),
    output_tokens integer CONSTRAINT metrics_output_tokens_not_negative CHECK (output_tokens >= 0),
    cache_read_tokens integer CONSTRAINT metrics_cache_read_tokens_not_negative CHECK (cache_read_tokens >= 0),
    cache_creation_tokens integer CONSTRAINT metrics_cache_creation_tokens_not_negative CHECK (cache_creation_tokens >= 0),
    turns integer CONSTRAINT metrics_turns_not_negative CHECK (turns >= 0),
    cost real CONSTRAINT metrics_cost_not_negative CHECK (cost >= 0),
    tool_calls_json text NOT NULL DEFAULT '{}' CONSTRAINT metrics_tool_calls_is_object CHECK (
        CASE WHEN json_valid(tool_calls_json) THEN json_type(tool_calls_json) = 'object' ELSE 0 END
    ),
    usage_windows_json text NOT NULL DEFAULT '{}' CONSTRAINT metrics_usage_windows_is_object CHECK (
        CASE WHEN json_valid(usage_windows_json) THEN json_type(usage_windows_json) = 'object' ELSE 0 END
    ),
    skipped_lines integer NOT NULL DEFAULT 0
        CONSTRAINT metrics_skipped_lines_not_negative CHECK (skipped_lines >= 0)
);

CREATE TABLE build_run (
    attempt_id text NOT NULL REFERENCES attempt (id),
    seq integer NOT NULL CONSTRAINT build_seq_from_one CHECK (seq >= 1),
    command text NOT NULL,
    started_at text NOT NULL,
    duration_s real CONSTRAINT build_duration_not_negative CHECK (duration_s >= 0),
    succeeded integer CONSTRAINT build_succeeded_is_boolean CHECK (succeeded IN (0, 1)),
    PRIMARY KEY (attempt_id, seq)
);
