# specwrit-orchestrator

Runs an agent delivery pipeline unattended: a human writes tickets and reviews pull
requests; agents implement the tickets in disposable containers; the orchestrator decides
what runs, when, and whether it worked.

The [maintenance API reference](https://lucas-987.github.io/specwrit-orchestrator/) is published for each release.

## Repository

Part of **specwrit-orchestrator**. Specification, milestones and design decisions:
[specwrit-orchestrator-spec](https://github.com/lucas-987/specwrit-orchestrator-spec).

| | |
|---|---|
| Role | The orchestrator daemon, its CLI, its service unit and its install script. |
| Stack | Python 3.12+ package and asyncio daemon |
| Related repositories | none |

Run `pip install -e ".[dev]"` before the verify command (`ruff check . && mypy --strict . && pytest`).

## Recorded fixtures

The tests of the Jira and GitHub adapters replay answers recorded from throwaway targets,
sanitised, in `tests/fixtures/jira` and `tests/fixtures/github`. A fixture says whether it was
`recorded` (with its date) or `handwritten` (with the reason it could not be recorded). To record
them again, read the head of `scripts/record_fixtures.py` for the state the targets must be in,
then:

```
export SWO_RECORD_JIRA_SITE=...  SWO_RECORD_JIRA_EMAIL=...  SWO_RECORD_JIRA_TOKEN=...
export SWO_RECORD_GITHUB_TOKEN=...  SWO_RECORD_GITHUB_REPOSITORY=owner/name
python scripts/record_fixtures.py --raw <folder outside the repository>
```

The raw answers stay in `--raw`; only sanitised fixtures are written, and nothing is written when
a real value is left in one.

Reading the workflow scheme and the workflow definition needs a Jira administrator. The script
tries both reads with the account it is given and records what comes: `workflowscheme-project-test`
and `workflows-test` (200) when the account administers Jira, `workflowscheme-project-test-forbidden`
and `workflows-test-forbidden` (403) when it does not. To record the two successful answers again,
run the script with the credentials of a Jira administrator; the 403 ones are recorded again with
the service account's. The names of the workflows and of their scheme are replaced by
`SWO workflow` and `SWO workflow scheme` (numbered when there are several), and the identifiers of
workflows, versions and rules by numbered placeholders. The only fixture left handwritten is
`comment-test-6-forbidden`, a refused comment that the throwaway project cannot provoke.

`--resanitise` rebuilds the fixtures from the raw answers with no request, to apply a changed
sanitising rule or to turn a handwritten fixture into a recording from a raw answer that carries
its `note` and `recorded_on`.
