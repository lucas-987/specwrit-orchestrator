ALTER TABLE attempt_metrics ADD COLUMN builds_known integer NOT NULL DEFAULT 1
    CHECK (builds_known IN (0, 1));

UPDATE attempt_metrics SET builds_known = 0
WHERE NOT EXISTS (SELECT 1 FROM build_run WHERE build_run.attempt_id = attempt_metrics.attempt_id);
