"""The `plain` output format: nothing is read from the output but a usage-limit message."""

import re
from collections.abc import Iterable, Sequence

from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice
from orchestrator.parsers.timestamps import split_timestamp


def parse_plain(lines: Iterable[str], usage_limit_patterns: Sequence[str]) -> ParsedOutput:
    """The first line matching one of the patterns is a usage limit without reset time. A plain
    output has no final result by design, so it is never partial."""
    patterns = [re.compile(pattern) for pattern in usage_limit_patterns]
    for line in lines:
        split = split_timestamp(line)
        content = line if split is None else split[1]
        if any(pattern.search(content) for pattern in patterns):
            return ParsedOutput(usage_limit=UsageLimitNotice(message=content))
    return ParsedOutput()
