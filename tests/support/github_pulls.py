"""Pull requests as the list endpoint of the GitHub REST API shows them, reduced to the fields
that matter to the adapter."""

from typing import Any

OWNER = "example-org"
BRANCH = "milestone-m2"


def pull(
    number: int,
    *,
    state: str = "open",
    merged_at: str | None = None,
    created_at: str = "2026-10-01T08:00:00Z",
    ref: str = BRANCH,
    head_repo: str | None = f"{OWNER}/alpha",
) -> dict[str, Any]:
    owner = head_repo.split("/")[0] if head_repo else "ghost"
    repo = {"full_name": head_repo, "fork": head_repo != f"{OWNER}/alpha"} if head_repo else None
    return {
        "url": f"https://api.github.com/repos/{OWNER}/alpha/pulls/{number}",
        "html_url": f"https://github.com/{OWNER}/alpha/pull/{number}",
        "number": number,
        "state": state,
        "title": f"Milestone work {number}",
        "created_at": created_at,
        "updated_at": created_at,
        "closed_at": None if state == "open" else created_at,
        "merged_at": merged_at,
        "head": {"label": f"{owner}:{ref}", "ref": ref, "repo": repo},
        "base": {"label": f"{OWNER}:main", "ref": "main", "repo": {"full_name": f"{OWNER}/alpha"}},
    }
