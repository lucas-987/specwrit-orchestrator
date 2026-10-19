"""Every rule name the core emits is asserted by a test: the decision journal and the
operator's reading of it depend on these names."""

import re
from pathlib import Path

CORE = Path(__file__).parents[2] / "src" / "orchestrator" / "core"
TESTS = Path(__file__).parents[1]
# `_attempt_notice` builds its rule as `ticket.<outcome>`; these are the outcomes it names.
OUTCOME_RULES = {"ticket.delivered", "ticket.handed_to_human"}
RULE = re.compile(r'"((?:attempt|milestone|project|review|session|ticket|tracker)\.[a-z_]+)"')


def test_every_rule_name_of_the_core_appears_in_a_test() -> None:
    emitted = {
        name for path in CORE.rglob("*.py") for name in RULE.findall(path.read_text())
    } | OUTCOME_RULES
    written = "\n".join(
        path.read_text() for path in TESTS.rglob("test_*.py") if path.name != "test_rule_names.py"
    )

    assert emitted
    assert sorted(name for name in emitted if f'"{name}"' not in written) == []
