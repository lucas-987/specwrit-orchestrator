"""What the adapters share to read the answer of a peer: a model is validated where the answer is
received, and what does not fit is described in a line."""

from contextlib import suppress
from datetime import UTC, datetime
from typing import Annotated

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    JsonValue,
    TypeAdapter,
    ValidationError,
)


def _instant(text: object) -> datetime:
    moment: datetime | None = None
    if isinstance(text, str):
        with suppress(ValueError):
            moment = datetime.fromisoformat(text)
    if moment is None or moment.tzinfo is None:
        raise ValueError(f"no valid time in {text!r}")
    return moment.astimezone(UTC)


# A time that carries its zone, in UTC.
Instant = Annotated[datetime, BeforeValidator(_instant)]


class Wire(BaseModel):
    # Strict: a number where the peer documents text is a change of shape, not a value to convert.
    model_config = ConfigDict(strict=True, frozen=True)


def parse[T](shape: type[T], body: JsonValue) -> T:
    return TypeAdapter(shape).validate_python(body)


def describe(error: ValidationError) -> str:
    """What is wrong with the first field that does not fit its model."""
    first = error.errors()[0]
    match first["type"]:
        case "missing":
            return f'no "{first["loc"][-1]}"'
        case "value_error":
            return str(first["ctx"]["error"])
        case _:
            return "unexpected structure"
