import ast
import sys
from collections.abc import Iterator
from pathlib import Path

import orchestrator.core

CORE = Path(orchestrator.core.__file__).parent

# What each package of the core may import from the others: the model is the vocabulary
# everything else is written in, and only the rules use the session's parsing and templates.
LAYERS = {
    "metrics": {"model", "metrics"},
    "model": {"model"},
    "ports": {"model", "ports"},
    "session": {"model", "session"},
    "rules": {"model", "session", "rules"},
}


def _imports(source: Path) -> Iterator[str]:
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module


def test_core_imports_only_the_standard_library_and_core() -> None:
    allowed = set(sys.stdlib_module_names) | {"orchestrator.core"}
    foreign = [
        f"{source.relative_to(CORE)}: {module}"
        for source in CORE.rglob("*.py")
        for module in _imports(source)
        if module.split(".")[0] not in allowed and not module.startswith("orchestrator.core")
    ]

    assert foreign == []


def test_every_module_of_the_core_is_in_a_package_of_the_layers() -> None:
    packages = {
        source.relative_to(CORE).parts[0] for source in CORE.rglob("*.py") if source.parent != CORE
    }
    loose = [source.name for source in CORE.glob("*.py") if source.name != "__init__.py"]

    assert (packages, loose) == (set(LAYERS), [])


def test_each_package_of_the_core_imports_only_the_packages_it_may() -> None:
    forbidden = [
        f"{source.relative_to(CORE)}: {module}"
        for package, allowed in LAYERS.items()
        for source in (CORE / package).rglob("*.py")
        for module in _imports(source)
        if module.startswith("orchestrator.core.") and module.split(".")[2] not in allowed
    ]

    assert forbidden == []
