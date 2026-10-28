"""A `docker events` line for a container that ended, built from its labels."""

import json


def die_event(labels: dict[str, str], name: str = "runner-ALPHA-10") -> str:
    attributes = {"exitCode": "3", "image": "agent-runner", "name": name, **labels}
    return json.dumps(
        {"Type": "container", "Action": "die", "Actor": {"ID": "abc", "Attributes": attributes}}
    )
