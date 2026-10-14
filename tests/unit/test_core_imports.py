import ast
import sys
from pathlib import Path

import orchestrator.core

CORE = Path(orchestrator.core.__file__).parent


def test_core_imports_only_the_standard_library_and_core() -> None:
    allowed = set(sys.stdlib_module_names) | {"orchestrator.core"}
    foreign: list[str] = []
    for source in CORE.glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                if top not in allowed and not module.startswith("orchestrator.core"):
                    foreign.append(f"{source.name}: {module}")

    assert foreign == []
