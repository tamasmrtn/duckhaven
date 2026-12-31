import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from api.schemas.dashboard import MAX_CROSS_FILTERS, CrossFilterIn, DrillStepIn
from api.services.dashboards.spec import (
    IDENTIFIER_PATTERN,
    MAX_DRILL,
    MAX_FILE_WIDGETS,
    MAX_PARAMETERS,
    MAX_VALUE_LENGTH,
    MAX_VALUES,
)
from api.services.dashboards.spec import NAME_PATTERN as DASHBOARD_NAME_PATTERN
from api.services.text_safety import clean

# Text the person typed that goes on to Postgres and the model provider. NUL and
# lone surrogates cannot reach either, so they are replaced on the way in rather
# than failing the request, or worse, the turn, once the answer is already written.
# Runs before the field's own constraints, so a length limit counts what is kept.
_CLEAN = BeforeValidator(lambda v: clean(v) if isinstance(v, str) else v)
CleanStr = Annotated[str, _CLEAN]

#: The ``title`` column's width.
TITLE_MAX_LENGTH = 255


class AssistantStatusOut(BaseModel):
    # Whether the assistant is enabled in this deployment. Reported even when
    # disabled so the UI can show a clear "turned off" state.
    enabled: bool
    # Whether the assistant can actually be used here, and if not, why. The account
    # is created with no access at all, so a fresh deployment reports
    # "no_workspace_access" until an admin grants some. Reported so the UI can name
    # the fix up front, rather than letting a turn spend a model run discovering
    # every tool call is denied. Always "disabled" when the feature is off.
    availability: Literal["disabled", "account_unavailable", "no_workspace_access", "ok"] = (
        "disabled"
    )


class ConversationCreate(BaseModel):
    # Optional opening message; when present the created conversation is returned
    # and the client immediately opens the streaming turn endpoint.
    title: Annotated[str, Field(max_length=TITLE_MAX_LENGTH), _CLEAN] | None = None


class ConversationUpdate(BaseModel):
    title: Annotated[str, Field(min_length=1, max_length=TITLE_MAX_LENGTH), _CLEAN]


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    title: str
    total_input_tokens: int
    total_output_tokens: int
    created_at: datetime
    updated_at: datetime


class TableRefOut(BaseModel):
    catalog: str
    schema_name: str
    table: str


class ToolCallOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tool: str
    args: dict[str, Any] | None
    status: str
    detail: str | None
    query_id: uuid.UUID | None
    latency_ms: int | None
    tables: list[TableRefOut] | None
    created_at: datetime


class DocSource(BaseModel):
    """A documentation page an answer was drawn from."""

    path: str
    title: str
    # Points at the version this build shipped, not at the latest published docs,
    # so the link says what the assistant actually read.
    url: str | None = None


class ChatChart(BaseModel):
    """A chart the assistant drew in the chat, as its ``chart`` frame streamed it."""

    type: Literal["chart"] = "chart"
    # The show_chart call that drew it.
    tool_call_id: str
    # A complete dashboard widget, with the SQL of the query it draws.
    widget: dict[str, Any]
    # What a dashboard run sends for a widget: its rows, chart and warnings.
    event: dict[str, Any]
    # A digest of the rows drawn.
    result_hash: str


class ChatProposal(BaseModel):
    """Changes the assistant proposed to a dashboard, as its ``dashboard_proposal`` frame
    streamed them. The chat reads the proposal's state by its id."""

    type: Literal["dashboard_proposal"] = "dashboard_proposal"
    # The propose_dashboard_changes call that made it.
    tool_call_id: str
    # The proposal's id, dashboard, title, summary, changes, managed and expires_at.
    proposal: dict[str, Any]


class TranscriptItem(BaseModel):
    """One rendered line of the conversation for display."""

    role: Literal["user", "assistant", "chart", "proposal"]
    text: str
    # A `chart` line's chart, drawn where its tool returned.
    chart: ChatChart | None = None
    # A `proposal` line's proposal, shown where its tool returned.
    proposal: ChatProposal | None = None
    # Numbers in an answer that no tool, prompt or page value held, as written.
    # Flagged for the reader, never edited out. None when there are none.
    unsupported_numbers: list[str] | None = None
    # The SQL this turn ran or proposed, if any — attributed by a same-transaction
    # timestamp window (see render_transcript_with_sql), shown inline by default.
    sql: str | None = None
    # Documentation pages this turn opened, attributed by the same window. None
    # when it answered without reading any — most turns.
    sources: list[DocSource] | None = None


class ConversationDetailOut(ConversationOut):
    transcript: list[TranscriptItem]
    tool_calls: list[ToolCallOut]
    # Whether this conversation has more turns than are replayed to the model
    # (assistant_history_turn_cap) — the UI surfaces this so users know the
    # oldest messages are no longer part of the assistant's context.
    history_truncated: bool


class WorksheetContext(BaseModel):
    """The worksheet the person is editing."""

    model_config = ConfigDict(extra="forbid")

    page: Literal["worksheet"]
    # The editor's SQL, so the assistant can read and propose edits to it.
    sql: str | None = Field(default=None, max_length=100_000)
    # The person's text selection, if non-empty, so a proposed edit can be scoped
    # to just that fragment instead of rewriting the whole worksheet.
    selection: str | None = Field(default=None, max_length=100_000)

    @field_validator("selection")
    @classmethod
    def _blank_selection_is_none(cls, v: str | None) -> str | None:
        # Normalize an empty/whitespace-only selection to None at the boundary, so
        # "scoped" (runner: `is not None`) and the selection tool (truthiness) can't
        # disagree about whether the user actually selected anything.
        return None if v is not None and not v.strip() else v


_PageValue = Annotated[str, StringConstraints(max_length=MAX_VALUE_LENGTH)] | int | float | bool


class DashboardContext(BaseModel):
    """The dashboard the person is looking at: where it is, never what it shows.

    The browser sends no file and no rows. The assistant reads those itself, as
    the person, so a page cannot hand it numbers to repeat."""

    model_config = ConfigDict(extra="forbid")

    page: Literal["dashboard"]
    name: str = Field(pattern=DASHBOARD_NAME_PATTERN, max_length=64)
    # The version on screen, so the assistant can tell when it reads another.
    version: int | None = Field(default=None, ge=1)
    # The parameter values in the page's address, by parameter name: one value, or a
    # list of them for a parameter that holds several or a range's two ends.
    params: dict[
        Annotated[str, StringConstraints(pattern=IDENTIFIER_PATTERN, max_length=64)],
        _PageValue | Annotated[list[_PageValue], Field(max_length=MAX_VALUES)] | None,
    ] = Field(default_factory=dict, max_length=MAX_PARAMETERS)
    # The filters the person made by clicking or brushing, on dimensions no
    # parameter covers.
    filters: list[CrossFilterIn] = Field(default_factory=list, max_length=MAX_CROSS_FILTERS)
    # How far the person drilled into each widget, by widget id.
    drill: dict[
        Annotated[str, StringConstraints(pattern=IDENTIFIER_PATTERN, max_length=64)],
        Annotated[list[DrillStepIn], Field(max_length=MAX_DRILL)],
    ] = Field(default_factory=dict, max_length=MAX_FILE_WIDGETS)
    # The widget the person picked, if any.
    widget: str | None = Field(default=None, pattern=IDENTIFIER_PATTERN, max_length=64)


PageContext = Annotated[WorksheetContext | DashboardContext, Field(discriminator="page")]


class TurnRequest(BaseModel):
    prompt: Annotated[str, Field(min_length=1, max_length=16_000), _CLEAN]
    # Active catalog slug for unqualified table names; defaults to the workspace default.
    catalog: CleanStr | None = None
    # The page the person is on, so "this query" or "this number" means something.
    page_context: PageContext | None = None


class ApprovalRequest(BaseModel):
    tool_call_id: CleanStr
    approved: bool
    # Optional message shown to the model when denying.
    reason: CleanStr | None = None
    catalog: CleanStr | None = None
