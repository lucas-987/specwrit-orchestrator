"""What the configuration says about each project that the milestone read needs."""

from dataclasses import dataclass

from orchestrator.config.model import Config
from orchestrator.config.tracker_check import tracker_mapping
from orchestrator.core.model.workflow import TrackerMapping

AUTO = "auto"


@dataclass(frozen=True)
class ProjectScope:
    """`milestones` is `AUTO` or the identifiers of the listed milestones."""

    mapping: TrackerMapping
    milestones: str | frozenset[str]


def project_scopes(config: Config) -> dict[str, ProjectScope]:
    """The scope of each enabled project, by tracker project key."""
    return {
        project.tracker_key: ProjectScope(
            mapping=tracker_mapping(config, project_id),
            milestones=(
                AUTO if isinstance(project.milestones, str) else frozenset(project.milestones)
            ),
        )
        for project_id, project in config.projects.items()
        if project.enabled
    }
