"""The recorded sessions of the Claude Code CLI and the golden form of what the parser reads
from them."""

import json
import re
from pathlib import Path
from typing import Any

from orchestrator.core.model.output import ParsedOutput

FOLDER = Path(__file__).resolve().parent.parent / "fixtures" / "claude"
NAMES = ["delivered", "resumed", "killed", "usage-limit", "background-agents"]
# What the project's metrics.build_patterns would hold for the recorded project.
BUILD_PATTERNS = [re.compile(r"\bpytest\b"), re.compile(r"\bruff check\b")]


def recording(name: str) -> list[str]:
    return (FOLDER / f"{name}.log").read_text(encoding="utf-8").splitlines()


def golden(name: str) -> Any:
    return json.loads((FOLDER / f"{name}.expected.json").read_text(encoding="utf-8"))


def as_golden(parsed: ParsedOutput) -> dict[str, Any]:
    """Every field of `ParsedOutput`, written as the expected files hold it."""
    limit = parsed.usage_limit
    return {
        "final_message": parsed.final_message,
        "usage_limit": None
        if limit is None
        else {
            "message": limit.message,
            "reset_at": None if limit.reset_at is None else limit.reset_at.isoformat(),
        },
        "usage": {
            "input_tokens": parsed.usage.input_tokens,
            "output_tokens": parsed.usage.output_tokens,
            "cache_read_tokens": parsed.usage.cache_read_tokens,
            "cache_creation_tokens": parsed.usage.cache_creation_tokens,
            "turns": parsed.usage.turns,
            "cost": parsed.usage.cost,
        },
        "api_time_s": parsed.api_time_s,
        "tool_calls": dict(parsed.tool_calls),
        "builds": None if parsed.builds is None else [
            {
                "command": build.command,
                "started_at": build.started_at.isoformat(),
                "duration_s": build.duration_s,
                "succeeded": build.succeeded,
            }
            for build in parsed.builds
        ],
        "usage_windows": {
            window_name: {
                "utilization": window.utilization,
                "resets_at": window.resets_at.isoformat(),
            }
            for window_name, window in parsed.usage_windows.items()
        },
        "partial": parsed.partial,
        "skipped_lines": parsed.skipped_lines,
    }
