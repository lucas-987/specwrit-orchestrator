"""Builders of the lines a `claude-stream-json` session prints, with their container timestamps."""

import json
from typing import Any

DAY = "2026-10-27"


def stamped(content: str, at: str = "10:00:00") -> str:
    return f"{DAY}T{at}.000000000Z {content}"


def line(body: dict[str, Any], at: str = "10:00:00") -> str:
    return stamped(json.dumps(body), at)


def result_body(**fields: Any) -> dict[str, Any]:
    return {"type": "result", "result": "DONE: ALPHA-10 In Review", **fields}


def result(at: str = "10:00:00", **fields: Any) -> str:
    return line(result_body(**fields), at)


def tool_call(id: str, name: str, command: str | None = None, at: str = "10:00:00") -> str:
    tool_input = {} if command is None else {"command": command}
    block = {"type": "tool_use", "id": id, "name": name, "input": tool_input}
    return line({"type": "assistant", "message": {"content": [block]}}, at)


def tool_result(id: str, is_error: bool | None = None, at: str = "10:00:00") -> str:
    block: dict[str, Any] = {"type": "tool_result", "tool_use_id": id}
    if is_error is not None:
        block["is_error"] = is_error
    return line({"type": "user", "message": {"content": [block]}}, at)


def rate_limit(
    status: str,
    resets_at: float | None = None,
    windows: dict[str, dict[str, Any]] | None = None,
    limit_type: str | None = None,
    at: str = "10:00:00",
) -> str:
    info: dict[str, Any] = {"status": status}
    if resets_at is not None:
        info["resetsAt"] = resets_at
    if windows is not None:
        info["unifiedWindows"] = windows
    if limit_type is not None:
        info["rateLimitType"] = limit_type
    return line({"type": "rate_limit_event", "rate_limit_info": info}, at)
