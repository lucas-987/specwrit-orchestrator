# Recorded sessions of the Claude Code CLI

Output of `claude -p … --output-format stream-json --verbose`, one JSON line per line, each
prefixed with a container timestamp as the engine writes it. The tests in
`tests/unit/test_parser_claude_recordings.py` run the `claude-stream-json` parser on each
recording and compare every field of `ParsedOutput` with `<name>.expected.json` (reviewed by
hand against the recording; build patterns `\bpytest\b` and `\bruff check\b`).

Every recording comes from Claude Code **2.1.292**. Only the lines that start a session
(`system` / `init`) carry the version; the `resumed` recording holds none, being the second part
of a session.

## Sanitising

Every line is a line the CLI printed. Only values are changed:

- e-mails, tokens, home and private paths, the tracker site, private project and user names are
  replaced consistently;
- a Markdown file name is written with the extension `.markdown`, since the repository holds no
  such document;
- a text that quotes the private configuration of the workspace the sessions ran in (the file
  that holds it, its boundary rules, the attribution rules) is replaced whole by
  `[redacted: private workspace content]`, and the names of the private skills of the session
  by `extra:skill-<n>`;
- any other text longer than a hundred characters is cut and ends with `[truncated]` (a `Bash`
  command and the `result` text are kept up to a larger size, as the parser reads them).

A scan test checks that no secret, private path or private configuration shape is left.

## Golden files

A golden file is the parser's reading of its recording, reviewed against the raw lines: the
figures of the `result` line, the tool counts, the reset time. A regenerated golden file must
be reviewed again the same way, never accepted as it comes.

## Timestamps

The CLI prints no timestamp in front of its lines. The engine's prefix is rebuilt from the
`timestamp` field that some lines carry; a line without one takes the timestamp of the line
before it, the first lines the start of the follow. A build duration is therefore the time
between two stamped lines, not a measure of the build.

## The five recordings

All are cut or joined from two genuine logs of the orchestrator (one session that delivered a
ticket, one session of another ticket that was stopped) and from usage-limit lines saved by
the CLI on another day. No field is invented; lines are only selected and joined in order.

| Recording | What it is |
|---|---|
| `delivered` | a whole session that delivered its ticket: one `result` line, `success`, with background agents running during it |
| `resumed` | the second part of the delivered session, from the middle to its `result` line: no start, tool results whose calls were printed before |
| `killed` | the first part of a session of another ticket that was stopped by a kill (its own log ends with tool results `Exit code 137` and no `result`); cut while a build is still running |
| `usage-limit` | the start of the delivered session, then the lines the CLI printed when a session reached its limit: a rejected `rate_limit_event`, the synthetic assistant message, the failed task and a `result` with `api_error: usage_limit_reached` and `api_error_status: 429`. The `result` line is of another session than the event, so its text gives another reset time than the event's `resetsAt`; the parser reads the event |
| `background-agents` | the first part of the delivered session, then a `result` line printed when a background agent notified a session, then the final `result` of the delivered session: two `result` lines, the last one is the session's |
