"""Loading of the configuration file: read, validate, parse units, check ranges, apply defaults."""

import dataclasses
import os
import tomllib
import types
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any, get_args, get_origin, get_type_hints

from orchestrator.config.errors import ConfigError, Kind, Problem
from orchestrator.config.model import RANGE, Config, Situation
from orchestrator.config.rules import rule_problems
from orchestrator.config.schema_errors import schema_problems
from orchestrator.config.tracker_check import mapping_problems
from orchestrator.config.units import Size, parse_duration, parse_size

_BAD: Any = object()

type Bounds = tuple[str, str]


def load(path: str | os.PathLike[str]) -> Config:
    document, problems = _read(Path(path))
    if document is None:
        raise ConfigError(problems)
    return from_mapping(document)


def from_mapping(document: dict[str, Any]) -> Config:
    problems = schema_problems(document)
    builder = _Builder(problems)
    config = builder.build(Config, document, "")  # pragma: no mutate
    problems.extend(rule_problems(document))
    if isinstance(config, Config):
        problems.extend(mapping_problems(config))
    if problems:
        raise ConfigError(_distinct(problems))
    if not isinstance(config, Config):
        raise ConfigError(
            [Problem("", Kind.INVALID_FORMAT, "the configuration could not be built")]
        )
    return _inherit_globals(dataclasses.replace(config, declared=frozenset(builder.declared)))


def _read(path: Path) -> tuple[dict[str, Any] | None, list[Problem]]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, [Problem("", Kind.UNREADABLE, f"cannot read {path}: {exc.strerror}")]
    try:
        return tomllib.loads(raw.decode("utf-8")), []  # pragma: no mutate
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return None, [Problem("", Kind.SYNTAX_ERROR, f"{path}: {exc}")]


def _distinct(problems: list[Problem]) -> list[Problem]:
    first: dict[tuple[str, Kind], Problem] = {}
    for problem in problems:
        first.setdefault((problem.path, problem.kind), problem)
    return sorted(first.values(), key=lambda problem: (problem.path, problem.kind.value))


def _inherit_globals(config: Config) -> Config:
    if config.preconditions.disk_path is not None:
        return config
    preconditions = dataclasses.replace(config.preconditions, disk_path=config.runner.workspace)
    return dataclasses.replace(config, preconditions=preconditions)


class _Builder:
    """Builds the typed model from a parsed document, reporting what the schema cannot check.

    A value of the wrong shape yields `_BAD` without a problem: the schema reported it.
    """

    def __init__(self, problems: list[Problem]) -> None:
        self._problems = problems
        self.declared: set[str] = set()

    def build(self, cls: type, data: Mapping[str, Any], path: str) -> Any:
        hints = get_type_hints(cls)
        kwargs: dict[str, Any] = {}
        failed = False
        for field in dataclasses.fields(cls):
            if field.name not in data:
                failed |= (
                    field.default is dataclasses.MISSING
                    and field.default_factory is dataclasses.MISSING
                )
                continue
            where = f"{path}.{field.name}" if path else field.name
            self.declared.add(where)
            bounds = field.metadata.get(RANGE)
            value = self._convert(hints[field.name], data[field.name], where, bounds)
            failed |= value is _BAD
            kwargs[field.name] = value
        return _BAD if failed else cls(**kwargs)

    def _convert(self, tp: Any, value: Any, path: str, bounds: Bounds | None) -> Any:
        origin = get_origin(tp)
        if origin is types.UnionType:
            members = [arg for arg in get_args(tp) if arg is not type(None)]
            if len(members) > 1 and isinstance(value, str):
                return value
            return self._convert(members[-1], value, path, bounds)
        if origin is tuple:
            return self._tuple(get_args(tp)[0], value, path)  # pragma: no mutate
        if origin is Mapping:
            return self._mapping(get_args(tp)[1], value, path)
        if dataclasses.is_dataclass(tp) and isinstance(tp, type):
            if tp is Situation and isinstance(value, str):
                value = {"profile": value}
            return self.build(tp, value, path) if isinstance(value, dict) else _BAD
        if tp is timedelta:
            return self._duration(value, path, bounds)
        if tp is Size:
            return self._size(value, path)
        if tp is Path:
            return Path(value) if isinstance(value, str) else _BAD
        return value if type(value) is tp else _BAD  # pragma: no mutate

    def _tuple(self, item: Any, value: Any, path: str) -> Any:
        if not isinstance(value, list):
            return _BAD
        items = []
        for i, v in enumerate(value):
            items.append(self._convert(item, v, f"{path}.{i}", None))  # pragma: no mutate
        return _BAD if any(v is _BAD for v in items) else tuple(items)  # pragma: no mutate

    def _mapping(self, item: Any, value: Any, path: str) -> Any:
        if not isinstance(value, dict):
            return _BAD
        self.declared.update(f"{path}.{key}" for key in value)
        items = {k: self._convert(item, v, f"{path}.{k}", None) for k, v in value.items()}
        return _BAD if any(v is _BAD for v in items.values()) else types.MappingProxyType(items)

    def _duration(self, value: Any, path: str, bounds: Bounds | None) -> Any:
        if not isinstance(value, str):
            return _BAD
        try:
            parsed = parse_duration(value)
        except ValueError as exc:
            self._problems.append(Problem(path, Kind.INVALID_FORMAT, str(exc)))
            return _BAD
        if bounds is not None:
            low, high = bounds
            if not parse_duration(low) <= parsed <= parse_duration(high):
                message = f"{value} is outside the range {low} to {high}"
                self._problems.append(Problem(path, Kind.OUT_OF_RANGE, message))
                return _BAD
        return parsed

    def _size(self, value: Any, path: str) -> Any:
        if not isinstance(value, str):
            return _BAD
        try:
            return Size(parse_size(value))
        except ValueError as exc:
            self._problems.append(Problem(path, Kind.INVALID_FORMAT, str(exc)))  # pragma: no mutate
            return _BAD
