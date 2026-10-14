"""Translation of the errors of the JSON Schema validation into configuration problems."""

import json
from collections.abc import Iterator
from functools import cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from orchestrator.config.errors import Kind, Problem

_RANGE_KEYWORDS = {
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "enum",
    "const",
    "minItems",
    "maxItems",
}
_MESSAGE_LIMIT = 200


@cache
def _validator() -> Draft202012Validator:
    text = resources.files("orchestrator.config").joinpath("config.schema.json").read_text("utf-8")
    return Draft202012Validator(
        json.loads(text), format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def schema_problems(document: dict[str, Any]) -> list[Problem]:
    return [
        problem for error in _validator().iter_errors(document) for problem in _translate(error)
    ]


def _dotted(path: list[str]) -> str:
    return ".".join(path)


def _translate(error: ValidationError) -> Iterator[Problem]:
    path = [str(part) for part in error.absolute_path]
    keyword = str(error.validator)
    instance: Any = error.instance
    schema: Any = error.schema
    required: Any = error.validator_value
    if "propertyNames" in error.schema_path:
        kind = Kind.UNKNOWN_KEY if keyword == "enum" else Kind.INVALID_FORMAT
        yield Problem(_dotted([*path, str(instance)]), kind, f"the name {instance!r} is not valid")
    elif keyword == "required":
        for key in required:
            if key not in instance:
                yield Problem(_dotted([*path, key]), Kind.MISSING, "the key is required")
    elif keyword == "additionalProperties":
        known = schema.get("properties", {})  # pragma: no mutate
        for key in sorted(key for key in instance if key not in known):
            yield Problem(_dotted([*path, key]), Kind.UNKNOWN_KEY, "the key is not known here")
    elif keyword == "oneOf" and error.context:  # pragma: no mutate
        yield from _translate_alternatives(error, path)
    elif keyword == "type":
        found = type(instance).__name__
        yield Problem(
            _dotted(path), Kind.WRONG_TYPE, f"expected {error.validator_value}, got {found}"
        )
    else:
        kind = Kind.OUT_OF_RANGE if keyword in _RANGE_KEYWORDS else Kind.INVALID_FORMAT
        yield Problem(_dotted(path), kind, error.message[:_MESSAGE_LIMIT])


def _translate_alternatives(error: ValidationError, path: list[str]) -> Iterator[Problem]:
    rejected_by_type = {
        sub.schema_path[0]
        for sub in error.context or ()
        if not sub.relative_path and sub.validator == "type"
    }
    retained = [sub for sub in error.context or () if sub.schema_path[0] not in rejected_by_type]
    if not retained:
        found = type(error.instance).__name__
        yield Problem(_dotted(path), Kind.WRONG_TYPE, f"no accepted type matches, got {found}")
    for sub in retained:
        yield from _translate(sub)
