"""The orchestrator's log: one redacted JSON object per line on standard output."""

import json
import logging
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, TextIO

from structlog.processors import JSONRenderer, format_exc_info
from structlog.stdlib import ProcessorFormatter
from structlog.typing import EventDict, Processor, WrappedLogger

from orchestrator.config import Config
from orchestrator.redaction import RedactionFilter, Redactor

DEFAULT_EVENT = "log"

_RECORD_ATTRIBUTES = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class JsonLinesHandler(logging.StreamHandler[TextIO]):
    pass


def configure_logging(
    config: Config, environ: Mapping[str, str], stream: TextIO | None = None
) -> None:
    """Writes every record of an `orchestrator` logger to `stream` (standard output by default)."""
    redactor = Redactor.from_config(config, environ)
    handler = JsonLinesHandler(stream or sys.stdout)
    handler.addFilter(RedactionFilter(redactor))
    handler.setFormatter(
        ProcessorFormatter(
            processors=[format_exc_info, _line(redactor), JSONRenderer()],
            use_get_message=False,
            pass_foreign_args=True,
        )
    )
    logger = logging.getLogger("orchestrator")
    logger.handlers[:] = [h for h in logger.handlers if not isinstance(h, JsonLinesHandler)]
    logger.addHandler(handler)
    logger.setLevel(config.logs.level.upper())


def _line(redactor: Redactor) -> Processor:
    def shape(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
        record: logging.LogRecord = event_dict["_record"]
        extra = {k: v for k, v in record.__dict__.items() if k not in _RECORD_ATTRIBUTES}
        line: dict[str, Any] = {
            "ts": _rfc3339(record.created),
            "level": record.levelname.lower(),
            "event": extra.pop("event", DEFAULT_EVENT),
            "msg": event_dict["event"],
        }
        for key, value in extra.items():
            line.setdefault(key, value)
        if event_dict["positional_args"]:
            line["args"] = event_dict["positional_args"]
        for key in ("exception", "stack_info"):
            if key in event_dict:
                line[key] = event_dict[key]
        # `msg` was redacted by the handler's filter: a second pass would touch the placeholder.
        # `event` is a name the schema constrains: a pattern must not rewrite it.
        shaped: dict[str, Any] = {}
        for key, value in line.items():
            keep = key in ("msg", "event")
            shaped.setdefault(redactor.redact_value(key), value if keep else _redacted(value))
        return shaped

    def _redacted(value: Any) -> Any:
        return redactor.redact_value(_plain(value))

    return shape


def _rfc3339(created: float) -> str:
    return datetime.fromtimestamp(created, UTC).isoformat(timespec="milliseconds")[:-6] + "Z"


def _plain(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, default=str, allow_nan=False))
    except (TypeError, ValueError):
        return str(value)
