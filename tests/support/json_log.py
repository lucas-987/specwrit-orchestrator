"""What the tests of the JSON log share: the schema, a reader that validates, a reset."""

import io
import json
import logging
from pathlib import Path
from typing import Any

import jsonschema

import orchestrator.logs
from orchestrator.logs.json_lines import JsonLinesHandler

SCHEMA_PATH = Path(orchestrator.logs.__file__).parent / "log-event.schema.json"
SCHEMA: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())

CREATED = 1_700_000_000.5
CREATED_TS = "2023-11-14T22:13:20.500Z"


def written(stream: io.StringIO) -> list[dict[str, Any]]:
    """The lines written to `stream`, each one a JSON object that validates against the schema."""
    text = stream.getvalue()
    assert text == "" or text.endswith("\n")
    lines: list[dict[str, Any]] = []
    for line in text.splitlines():
        document = json.loads(line)
        VALIDATOR.validate(document)
        lines.append(document)
    return lines


def emit(
    logger: logging.Logger,
    level: int,
    msg: object,
    *,
    args: Any = (),
    extra: dict[str, Any] | None = None,
    exc_info: Any = None,
) -> None:
    """Hands a record created at `CREATED` to `logger`, as `logger.log` would."""
    if not logger.isEnabledFor(level):
        return
    record = logger.makeRecord(logger.name, level, __file__, 0, msg, args, exc_info, extra=extra)
    record.created = CREATED
    record.msecs = (CREATED % 1) * 1000
    logger.handle(record)


def remove_json_logging() -> None:
    logger = logging.getLogger("orchestrator")
    logger.handlers[:] = [h for h in logger.handlers if not isinstance(h, JsonLinesHandler)]
    logger.setLevel(logging.NOTSET)
