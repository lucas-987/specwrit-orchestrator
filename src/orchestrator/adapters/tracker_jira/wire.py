"""The Jira answers and request bodies the adapter uses, as models.

A model lists only the fields the adapter reads: Jira's answers hold many more, which are left
out. An answer is validated once, where it is received, so the rest of the adapter never indexes
into a dictionary.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from orchestrator.adapters.validation import Instant, Wire


def dump(body: BaseModel | None) -> JsonValue:
    return None if body is None else body.model_dump(mode="json", by_alias=True, exclude_none=True)


# Answers


class Named(Wire):
    name: str


class Keyed(Wire):
    key: str


class Project(Wire):
    id: str


class ProjectWithIssueTypes(Project):
    issue_types: list[Named] = Field(alias="issueTypes")


class IssueTypeStatuses(Wire):
    statuses: list[Named]


class LinkTypes(Wire):
    issue_link_types: list[Named] = Field(alias="issueLinkTypes")


class WorkflowScheme(Wire):
    # Both are optional and may be null: a scheme may map only some issue types.
    default_workflow: str | None = Field(None, alias="defaultWorkflow")
    issue_type_mappings: dict[str, str | None] = Field(
        default_factory=dict, alias="issueTypeMappings"
    )


class SchemeOfProject(Wire):
    workflow_scheme: WorkflowScheme = Field(alias="workflowScheme")


class SchemesOfProject(Wire):
    values: list[SchemeOfProject]


class WorkflowStatus(Wire):
    status_reference: str = Field(alias="statusReference")


class NamedWorkflowStatus(WorkflowStatus):
    name: str


class WorkflowLink(Wire):
    from_status_reference: str = Field(alias="fromStatusReference")


class WorkflowTransition(Wire):
    name: str
    type: str
    to_status_reference: str = Field(alias="toStatusReference")
    links: list[WorkflowLink] = Field(default_factory=list)


class Workflow(Wire):
    name: str
    statuses: list[WorkflowStatus]
    transitions: list[WorkflowTransition]


class Workflows(Wire):
    statuses: list[NamedWorkflowStatus]
    workflows: list[Workflow]


class FieldSchema(Wire):
    custom: str | None = None


class SiteField(Wire):
    id: str
    schema_: FieldSchema | None = Field(None, alias="schema")


class OfferedTransition(Wire):
    id: str
    name: str


class OfferedTransitions(Wire):
    transitions: list[OfferedTransition]


class HistoryItem(Wire):
    field: str
    from_string: str | None = Field(None, alias="fromString")
    to_string: str | None = Field(None, alias="toString")


class History(Wire):
    created: Instant
    items: list[HistoryItem]


class ChangelogPage(Wire):
    values: list[History]


class IssueChangelog(Wire):
    histories: list[History]
    total: int


class StateFields(Wire):
    status: Named
    created: Instant


class StateIssue(Wire):
    fields: StateFields
    changelog: IssueChangelog


class EpicFields(Wire):
    labels: list[str]


class Epic(Wire):
    key: str
    fields: EpicFields


class LinkedIssue(Wire):
    key: str


class IssueLink(Wire):
    type: Named
    inward_issue: LinkedIssue | None = Field(None, alias="inwardIssue")


class TaskFields(Wire):
    """The rank is in a custom field whose name depends on the site: it is kept with the other
    fields that are not listed here, and read by name."""

    model_config = ConfigDict(strict=True, frozen=True, extra="allow")

    status: Named
    parent: Keyed
    created: Instant
    issuelinks: list[IssueLink]


class Task(Wire):
    key: str
    fields: TaskFields
    changelog: IssueChangelog


class BlockerFields(Wire):
    status: Named | None = None
    parent: Keyed | None = None


class Blocker(Wire):
    key: str
    fields: BlockerFields


class SearchPage(Wire):
    next_page_token: str | None = Field(None, alias="nextPageToken")


class EpicPage(SearchPage):
    issues: list[Epic]


class TaskPage(SearchPage):
    issues: list[Task]


class BlockerPage(SearchPage):
    issues: list[Blocker]


# Requests


class SearchRequest(Wire):
    jql: str
    fields: list[str]
    max_results: int = Field(alias="maxResults")
    expand: str | None = None
    next_page_token: str | None = Field(None, alias="nextPageToken")


class WorkflowsRequest(Wire):
    workflow_names: list[str] = Field(alias="workflowNames")


class TransitionId(Wire):
    id: str


class TransitionRequest(Wire):
    transition: TransitionId


class Text(Wire):
    type: Literal["text"] = "text"
    text: str


class HardBreak(Wire):
    type: Literal["hardBreak"] = "hardBreak"


class Paragraph(Wire):
    type: Literal["paragraph"] = "paragraph"
    content: list[Text | HardBreak] | None = None


class Document(Wire):
    type: Literal["doc"] = "doc"
    version: Literal[1] = 1
    content: list[Paragraph]


class CommentRequest(Wire):
    body: Document
