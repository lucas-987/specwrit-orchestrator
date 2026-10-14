"""Command-line entry point: `orchestrator config check --config <path>`."""

import argparse
import sys
from collections.abc import Sequence

from orchestrator.config import ConfigError, Kind, load

EXIT_VALID = 0
EXIT_INVALID = 1
EXIT_USAGE = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orchestrator")
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="work with the configuration file")
    actions = config.add_subparsers(dest="action", required=True)
    check = actions.add_parser("check", help="validate a configuration file")
    check.add_argument("--config", required=True, metavar="PATH", help="file to validate")
    return parser


def _check(path: str) -> int:
    try:
        load(path)
    except ConfigError as error:
        for problem in error.problems:
            print(problem, file=sys.stderr)
        # An unreadable file is the operator's mistake of invocation, not a faulty file.
        unreadable = any(problem.kind is Kind.UNREADABLE for problem in error.problems)
        return EXIT_USAGE if unreadable else EXIT_INVALID
    print("valid")
    return EXIT_VALID


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return _check(args.config)
