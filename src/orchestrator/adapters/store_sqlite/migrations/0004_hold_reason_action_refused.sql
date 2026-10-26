CREATE TABLE ticket_hold_widened (
    ticket text PRIMARY KEY,
    project text NOT NULL,
    reason text NOT NULL CONSTRAINT hold_reason_known CHECK (
        reason IN (
            'budget_exhausted', 'timed_out', 'cancelled', 'orphan', 'publish_failed',
            'action_refused'
        )
    ),
    held_at text NOT NULL,
    held_state_entered_at text NOT NULL
);

INSERT INTO ticket_hold_widened SELECT ticket, project, reason, held_at, held_state_entered_at
FROM ticket_hold;

DROP TABLE ticket_hold;

ALTER TABLE ticket_hold_widened RENAME TO ticket_hold;
