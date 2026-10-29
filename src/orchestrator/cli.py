"""Command line entry point: `orchestrator config check`, `reconcile-once` and `run`."""

import argparse
import asyncio
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from orchestrator.adapters.store_sqlite import StoreError
from orchestrator.api.server import ApiStartupError
from orchestrator.config import Config, ConfigError, Kind, load
from orchestrator.daemon.daemon import Daemon
from orchestrator.daemon.service import ServiceManager, system_service, watchdog_interval
from orchestrator.exit_codes import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from orchestrator.logs import configure_logging
from orchestrator.reconcile.adoption import AdoptionFailed
from orchestrator.reconcile.command import reconcile_once
from orchestrator.runtime.shell import Shell, system_shell


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orchestrator")
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="work with the configuration file")
    actions = config.add_subparsers(dest="action", required=True)
    check = actions.add_parser("check", help="validate a configuration file")
    check.add_argument("--config", required=True, metavar="PATH", help="file to validate")
    once = commands.add_parser("reconcile-once", help="run one reconcile of a project")
    once.add_argument("--project", required=True, help="project to reconcile")
    once.add_argument(
        "--dry-run",
        action="store_true",
        help="decide and journal the decision, act on nothing",
    )
    once.add_argument(
        "--config",
        metavar="PATH",
        help="configuration file (default: $XDG_CONFIG_HOME/orchestrator/config.toml)",
    )
    run = commands.add_parser("run", help="run the daemon")
    run.add_argument(
        "--config",
        metavar="PATH",
        help="configuration file (default: $XDG_CONFIG_HOME/orchestrator/config.toml)",
    )
    return parser


def _default_config(environ: Mapping[str, str]) -> Path:
    configured = Path(environ.get("XDG_CONFIG_HOME", ""))
    base = configured if configured.is_absolute() else Path.home() / ".config"
    return base / "orchestrator" / "config.toml"


def _load(path: str | Path) -> tuple[Config | None, int]:
    try:
        return load(path), EXIT_OK
    except ConfigError as error:
        for problem in error.problems:
            print(problem, file=sys.stderr)
        # An unreadable file is the operator's mistake of invocation, not a faulty file.
        unreadable = any(problem.kind is Kind.UNREADABLE for problem in error.problems)
        return None, EXIT_USAGE if unreadable else EXIT_FAILED


def _run(args: argparse.Namespace, shell: Shell, service: ServiceManager | None) -> int:
    path = Path(args.config or _default_config(shell.environ))
    config, code = _load(path)
    if config is None:
        return code
    configure_logging(config, shell.environ)
    daemon = Daemon(
        config=config,
        path=path,
        shell=shell,
        service=service or system_service(),
        watchdog_interval=watchdog_interval(shell.environ),
    )
    try:
        return asyncio.run(daemon.run())
    except (StoreError, AdoptionFailed, ApiStartupError) as error:
        print(error, file=sys.stderr)
        return EXIT_FAILED


def main(
    argv: Sequence[str] | None = None,
    shell: Shell | None = None,
    service: ServiceManager | None = None,
) -> int:
    args = _parser().parse_args(argv)
    if args.command == "config":
        config, code = _load(args.config)
        if config is not None:
            print("valid")
        return code
    shell = shell or system_shell()
    if args.command == "run":
        return _run(args, shell, service)
    config, code = _load(args.config or _default_config(shell.environ))
    if config is None:
        return code
    configure_logging(config, shell.environ)
    return reconcile_once(config, args.project, dry_run=args.dry_run, shell=shell)
