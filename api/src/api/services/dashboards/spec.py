"""The dashboard file format.

A dashboard is one YAML document: a version, a name, a few parameters, and rows
of widgets. These models are the format's only definition. The loader validates
against them, ``GET /dashboard-schema`` publishes the JSON Schema generated from
them, and every author (a person, the CLI, the assistant, an MCP client) is held
to the same rules.

Two kinds of rule live here:

- **Shape**, on the models: unknown keys are refused rather than ignored, types
  are strict (``yes`` is not a boolean, ``"5"`` is not a number), and each widget
  type accepts only the query shapes it can draw.
- **References**, in :func:`check`: a ``$name`` names a declared parameter of the
  right kind, widget ids are unique, the dashboard stays within its size limits.
  These need the whole document, and they report the exact path they fault.

Whether a model, metric or dimension exists is a question for the semantic layer,
answered when the dashboard is compiled; nothing here touches the database.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StringConstraints,
    Tag,
    field_validator,
    model_validator,
)

from api.schemas.semantic import (
    DimensionFilterIn,
    MetricQueryIn,
    OrderTermIn,
    TimeRangeIn,
)
from api.services.semantic.model import presentation_problem
from api.services.sql_params import in_list_placeholders

#: The version this server writes and documents.
SPEC_VERSION = 1
#: The versions this server reads. The policy is the current version and the one
#: before it: a file one version behind is upgraded in memory as it is read, and
#: the stored source text is never rewritten. Anything else is refused with
#: ``unsupported_spec_version``, so a file written for a newer server never half
#: loads on an older one.
SUPPORTED_SPEC_VERSIONS = (1,)

GRID_COLUMNS = 12
MAX_ROWS = 20
MAX_WIDGETS_PER_ROW = 8
MAX_WIDGETS = 40
#: Every widget runs when the dashboard is opened; past this many, opening it
#: gets slow enough to say so.
WIDGET_WARNING = 16
MAX_PARAMETERS = 8
MAX_LABELS = 20
MAX_SQL_LENGTH = 20_000
MAX_MARKDOWN_LENGTH = 4_000
BAR_LIMIT = 50
TABLE_LIMIT = 1_000
#: A line reads more than a table shows: 22 stores over 71 weeks is 1,562
#: points. The semantic compiler caps a query at the same number.
LINE_LIMIT = 5_000
#: The palette's distinct colours, and so the series a line draws by default.
SERIES_COLOURS = 8
#: The most series a line draws: past SERIES_COLOURS, the rest are grey.
SERIES_LIMIT = 24
#: The most panels a faceted line draws; the table view has the rest.
MAX_PANELS = 24
#: The most values a list parameter holds, and the longest a text value may be.
MAX_VALUES = 100
MAX_VALUE_LENGTH = 200
#: The most choices a control lists; a longer list says it is cut.
MAX_OPTIONS = 1_000

#: Named time windows a parameter can default to, in the semantic layer's terms.
TIME_PRESETS: dict[str, TimeRangeIn] = {
    "today": TimeRangeIn(kind="to_date", grain="day"),
    "last_7_days": TimeRangeIn(kind="trailing", grain="day", n=7),
    "last_30_days": TimeRangeIn(kind="trailing", grain="day", n=30),
    "last_90_days": TimeRangeIn(kind="trailing", grain="day", n=90),
    "last_12_months": TimeRangeIn(kind="last_complete", grain="month", n=12),
    "week_to_date": TimeRangeIn(kind="to_date", grain="week"),
    "month_to_date": TimeRangeIn(kind="to_date", grain="month"),
    "quarter_to_date": TimeRangeIn(kind="to_date", grain="quarter"),
    "year_to_date": TimeRangeIn(kind="to_date", grain="year"),
    "last_week": TimeRangeIn(kind="last_complete", grain="week", n=1),
    "last_month": TimeRangeIn(kind="last_complete", grain="month", n=1),
    "last_quarter": TimeRangeIn(kind="last_complete", grain="quarter", n=1),
    "last_year": TimeRangeIn(kind="last_complete", grain="year", n=1),
}

TimePreset = Literal[
    "today",
    "last_7_days",
    "last_30_days",
    "last_90_days",
    "last_12_months",
    "week_to_date",
    "month_to_date",
    "quarter_to_date",
    "year_to_date",
    "last_week",
    "last_month",
    "last_quarter",
    "last_year",
]

NAME_PATTERN = r"^[a-z][a-z0-9_-]*$"
IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_]*$"
PARAM_REF_PATTERN = r"^\$[a-z][a-z0-9_]*$"
BINDING_PATTERN = r"^\$[a-z][a-z0-9_]*(\.(start|end|min|max))?$"

#: The dashboard's name: its address in the workspace and its file name.
Name = Annotated[str, StringConstraints(pattern=NAME_PATTERN, max_length=64)]
#: A widget id or parameter name. Both appear in URLs and in ``$name`` references.
Identifier = Annotated[str, StringConstraints(pattern=IDENTIFIER_PATTERN, max_length=64)]
#: ``$name``: a dashboard parameter, used where a query takes a time range.
ParamRef = Annotated[str, StringConstraints(pattern=PARAM_REF_PATTERN, max_length=65)]
#: ``$name``, ``$name.start`` or ``$name.end``: what an SQL placeholder is bound to.
Binding = Annotated[str, StringConstraints(pattern=BINDING_PATTERN, max_length=71)]
Label = Annotated[str, StringConstraints(min_length=1, max_length=40)]
Scalar = str | int | float | bool | None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


# ── Queries ───────────────────────────────────────────────────────────────────
# The semantic layer's own request models, made strict. A widget's query is the
# same object the compile endpoint takes, so it means the same thing here.


class DashboardTimeRange(TimeRangeIn):
    model_config = ConfigDict(extra="forbid", strict=True)

    # Dates arrive as text in JSON; strict mode would refuse every one of them.
    start: date | None = Field(default=None, strict=False)
    end: date | None = Field(default=None, strict=False)

    @model_validator(mode="after")
    def _ordered(self) -> DashboardTimeRange:
        if self.start is not None and self.end is not None and self.end <= self.start:
            raise ValueError(
                f"The window ends ({self.end}) on or before it starts ({self.start}); "
                "end is exclusive, so it must be later."
            )
        return self


class DashboardFilter(DimensionFilterIn):
    model_config = ConfigDict(extra="forbid", strict=True)


class DashboardOrder(OrderTermIn):
    model_config = ConfigDict(extra="forbid", strict=True)


def _by_value_type(text_tag: str):
    def pick(value: object) -> str:
        return text_tag if isinstance(value, str) else "window"

    return Discriminator(pick)


TimeRangeOrRef = Annotated[
    Annotated[DashboardTimeRange, Tag("window")] | Annotated[ParamRef, Tag("ref")],
    _by_value_type("ref"),
]


class DashboardQuery(MetricQueryIn):
    """A metric query whose time range may be a dashboard parameter."""

    model_config = ConfigDict(extra="forbid", strict=True)

    time_range: TimeRangeOrRef | None = Field(
        default=None,
        description="A window, or $name to use a time_range parameter.",
    )
    filters: list[DashboardFilter] = Field(default_factory=list, max_length=20)
    order_by: list[DashboardOrder] = Field(default_factory=list, max_length=5)


# ── Widgets ───────────────────────────────────────────────────────────────────


class KpiColumns(_Strict):
    value: str = Field(description="The result column holding the number.")


class LineColumns(_Strict):
    x: str = Field(
        description="The x column: a time, a number such as a week, or a category, read from "
        "its type."
    )
    y: list[str] = Field(min_length=1, max_length=10, description="One line per column.")
    series: str | None = Field(
        default=None, description="Split one y column into a line per value of this column."
    )
    color: str | None = Field(
        default=None,
        description="A column holding each series' colour, as #rrggbb. Needs series.",
    )
    dash: str | None = Field(
        default=None,
        description="A column holding each series' line style: solid or dotted. Needs series.",
    )


class BarColumns(_Strict):
    x: str = Field(description="The category column.")
    y: list[str] = Field(min_length=1, max_length=10, description="One bar per column.")


class _Axis(_Strict):
    title: str | None = Field(
        default=None, min_length=1, max_length=60, description="Shown beside the axis."
    )


class LineXAxis(_Axis):
    tick_interval: float | None = Field(
        default=None,
        gt=0,
        description="The step between ticks on a number axis, such as 5 for every fifth week.",
    )


class LineYAxis(_Axis):
    tick_interval: float | None = Field(default=None, gt=0, description="The step between ticks.")
    min: float | None = Field(
        default=None, description="Where the axis starts; a point below it is cut off."
    )
    max: float | None = Field(
        default=None, description="Where the axis ends; a point above it is cut off."
    )

    @model_validator(mode="after")
    def _check_range(self) -> LineYAxis:
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError(f"y_axis min ({self.min:g}) must be below its max ({self.max:g}).")
        return self


class BarXAxis(_Axis):
    """The category axis, whichever way the bars run."""


class BarYAxis(_Axis):
    """The value axis, whichever way the bars run."""

    tick_interval: float | None = Field(default=None, gt=0, description="The step between ticks.")
    max: float | None = Field(
        default=None, gt=0, description="Where the axis ends; a bar past it is cut short."
    )

    @model_validator(mode="before")
    @classmethod
    def _no_min(cls, data: object) -> object:
        if isinstance(data, dict) and "min" in data:
            raise ValueError(
                "A bar starts at zero, since its length is its value, so its y_axis takes no min."
            )
        return data


class ColumnFormat(_Strict):
    """How one result column reads: the display rules a metric has, for SQL."""

    label: str | None = Field(
        default=None,
        min_length=1,
        max_length=60,
        description="What headers, legends and tooltips call the column.",
    )
    format: Literal["number", "percent", "currency", "duration", "bytes"] | None = Field(
        default=None,
        description="A percent is a ratio (0.25 reads 25%), a duration is in seconds.",
    )
    unit: str | None = Field(default=None, description="A plain number's unit, such as weeks.")
    currency: str | None = Field(
        default=None, description="An ISO 4217 code, such as EUR, for format: currency."
    )
    decimals: int | None = Field(
        default=None,
        ge=0,
        le=6,
        description="Digits after the point. On a clock, the digits of a second's fraction.",
    )
    style: Literal["units", "clock"] | None = Field(
        default=None,
        description="How a duration reads: units, 1m 21s, or clock, 1:21.346.",
    )

    @model_validator(mode="after")
    def _check(self) -> ColumnFormat:
        problem = presentation_problem(self.format, self.unit, self.currency, None, noun="column")
        if problem is not None:
            raise ValueError(problem)
        if self.style is not None and self.format != "duration":
            raise ValueError(
                "style says how a duration reads, so the column needs format: duration."
            )
        if self.decimals is not None and self.format == "bytes":
            raise ValueError("Bytes pick their own unit and decimals; leave decimals out.")
        if self.decimals is not None and self.format == "duration" and self.style != "clock":
            raise ValueError(
                "decimals sets a clock's fraction of a second; add style: clock, or leave "
                "decimals out."
            )
        return self


class _Widget(_Strict):
    id: Identifier = Field(description="Unique in the dashboard. Links and filters refer to it.")
    title: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    width: int | None = Field(
        default=None,
        ge=1,
        le=GRID_COLUMNS,
        description="Columns of the 12-column row. Omitted widths share what is left.",
    )


class _DataWidget(_Widget):
    query: DashboardQuery | None = Field(default=None, description="A metric query.")
    sql: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_SQL_LENGTH,
        description="Inline SQL. Use $name placeholders for the values params binds.",
    )
    params: dict[Identifier, Binding] = Field(
        default_factory=dict,
        max_length=20,
        description="SQL placeholders and the parameters they take: $region, $period.start.",
    )
    ignore: list[Identifier] = Field(
        default_factory=list,
        max_length=MAX_PARAMETERS,
        description="Dimension parameters this widget does not apply.",
    )
    formats: dict[str, ColumnFormat] = Field(
        default_factory=dict,
        max_length=20,
        description="How result columns read, by name, such as "
        "{wait_time: {format: duration, style: clock, decimals: 3}}. SQL widgets only.",
    )

    @model_validator(mode="after")
    def _check_source(self) -> _DataWidget:
        if (self.query is None) == (self.sql is None):
            raise ValueError("A widget reads from exactly one of query (a metric query) or sql.")
        if self.query is not None:
            if self.params:
                raise ValueError(
                    "params binds SQL placeholders; a query widget takes the dashboard's "
                    "parameters without it."
                )
            if getattr(self, "columns", None) is not None:
                raise ValueError(
                    "columns is for SQL widgets; a query widget's chart follows from its query."
                )
            if self.formats:
                raise ValueError(
                    "formats is for SQL widgets; a query widget's columns follow their metrics."
                )
            if self.query.compare is not None:
                if self.type != "kpi":
                    raise ValueError("compare is available on kpi widgets only.")
                if self.query.time_range is None:
                    raise ValueError("compare needs a time_range to compare against.")
            self._check_query(self.query)
        else:
            if self.ignore:
                raise ValueError(
                    "ignore is for query widgets; an SQL widget uses only the parameters "
                    "its params binds."
                )
            self._check_sql()
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        pass

    def _check_sql(self) -> None:
        pass


class KpiWidget(_DataWidget):
    """One number, optionally beside the same number for an earlier window."""

    type: Literal["kpi"]
    columns: KpiColumns | None = None

    def _check_query(self, query: DashboardQuery) -> None:
        if len(query.metrics) != 1:
            raise ValueError(f"A kpi shows one metric; this one asks for {len(query.metrics)}.")
        if query.dimensions:
            raise ValueError(
                "A kpi shows one number, so it takes no dimensions; use a bar or a table "
                "to break it down."
            )
        if query.grain is not None:
            raise ValueError("A kpi takes no grain; use a line to show it over time.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL kpi names its number: columns: {value: <column>}.")


class PointMarker(_Strict):
    """Marks the points of a line where a result column is true, such as a promotion."""

    when: str = Field(description="A BOOLEAN column: a point is marked where it is true.")
    label: str | None = Field(
        default=None,
        min_length=1,
        max_length=40,
        description="What a mark means, in the tooltip and the legend. Defaults to the column.",
    )
    size: str | None = Field(
        default=None, description="A number column: a larger value draws a larger mark."
    )
    tooltip: list[str] = Field(
        default_factory=list, max_length=5, description="Columns the tooltip lists at a mark."
    )


class EndLabel(_Strict):
    """Names each line at its last point, in place of a legend."""

    at: Literal["last"] = Field(description="Where the label goes: the line's last point.")
    label: str = Field(description="The column holding each series' label, such as a name.")


def _marker_kind(value: object) -> str:
    return (
        "end"
        if isinstance(value, EndLabel) or (isinstance(value, dict) and "at" in value)
        else "point"
    )


Marker = Annotated[
    Annotated[PointMarker, Tag("point")] | Annotated[EndLabel, Tag("end")],
    Discriminator(_marker_kind),
]


class Facet(_Strict):
    """Small multiples: a panel per value of a result column, on shared axes."""

    by: str = Field(description="The column whose values each get a panel, such as a region.")
    per_row: int = Field(default=3, ge=1, le=6, description="Panels side by side on a wide page.")


class LineWidget(_DataWidget):
    """Metrics over time: one line per metric, or per value of one dimension."""

    type: Literal["line"]
    columns: LineColumns | None = None
    series_limit: int = Field(
        default=SERIES_COLOURS,
        ge=1,
        le=SERIES_LIMIT,
        description=f"The most series the line draws, the largest first. Past "
        f"{SERIES_COLOURS}, the rest draw grey.",
    )
    markers: list[Marker] = Field(
        default_factory=list,
        max_length=4,
        description="Points to mark where a column is true, and at most one label at each "
        "line's last point. SQL lines only.",
    )
    x_axis: LineXAxis | None = None
    y_axis: LineYAxis | None = Field(
        default=None, description="A title, a tick step, and ends that override the fit."
    )
    facet: Facet | None = Field(
        default=None,
        description=f"One panel per value of a column, at most {MAX_PANELS}, on shared axes; "
        "each draws the other panels' lines in grey. SQL lines only.",
    )

    def _check_query(self, query: DashboardQuery) -> None:
        if query.grain is None:
            raise ValueError("A line plots over time, so it needs a grain: day, week, month...")
        if self.facet is not None:
            raise ValueError("facet splits by a result column, so it is for SQL lines.")
        if len(query.dimensions) > 1:
            raise ValueError("A line splits by at most one dimension.")
        if query.dimensions and len(query.metrics) > 1:
            raise ValueError("A line splits by a dimension only when it plots one metric.")
        if self.markers:
            raise ValueError("markers name result columns, so they are for SQL lines.")
        if self.x_axis is not None and self.x_axis.tick_interval is not None:
            raise ValueError("x_axis.tick_interval spaces a number axis; a query line's x is time.")
        if "series_limit" in self.model_fields_set and not query.dimensions:
            raise ValueError(
                "series_limit caps the lines a dimension splits into, so the line needs a "
                "dimension."
            )

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL line names its columns: columns: {x: <time>, y: [<value>]}.")
        if self.columns.series is not None and len(self.columns.y) > 1:
            raise ValueError("A line splits by series only when it plots one y column.")
        for key, what in (("color", "colour"), ("dash", "line style")):
            if getattr(self.columns, key) is not None and self.columns.series is None:
                raise ValueError(
                    f"{key} names each series' {what}, so the line needs a series column."
                )
        ends = [m for m in self.markers if isinstance(m, EndLabel)]
        if len(ends) > 1:
            raise ValueError("A line has one at: last label; this one has more.")
        if ends and self.columns.series is None:
            raise ValueError("at: last labels each series, so the line needs a series column.")
        if "series_limit" in self.model_fields_set and self.columns.series is None:
            raise ValueError(
                "series_limit caps the lines a series column splits into, so the line needs "
                "columns.series."
            )


class BarWidget(_DataWidget):
    """Metrics compared across the values of one dimension."""

    type: Literal["bar"]
    columns: BarColumns | None = None
    x_axis: BarXAxis | None = Field(
        default=None, description="The category axis, whichever way the bars run."
    )
    y_axis: BarYAxis | None = Field(
        default=None, description="The value axis, whichever way the bars run."
    )

    def _check_query(self, query: DashboardQuery) -> None:
        if query.grain is not None:
            raise ValueError("A bar compares categories and takes no grain; use a line for time.")
        if len(query.dimensions) != 1:
            raise ValueError(
                f"A bar has one bar group per value of exactly one dimension; this one "
                f"has {len(query.dimensions)}."
            )
        if query.limit is not None and query.limit > BAR_LIMIT:
            raise ValueError(
                f"A bar shows at most {BAR_LIMIT} bars; set limit to {BAR_LIMIT} or less."
            )

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError(
                "An SQL bar names its columns: columns: {x: <category>, y: [<value>]}."
            )


class TableWidget(_DataWidget):
    """Rows as they come: dimensions first, then metrics."""

    type: Literal["table"]

    def _check_query(self, query: DashboardQuery) -> None:
        if query.limit is not None and query.limit > TABLE_LIMIT:
            raise ValueError(
                f"A table shows at most {TABLE_LIMIT} rows; set limit to {TABLE_LIMIT} or less."
            )


# Links may leave the dashboard only over https, or stay inside DuckHaven.
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_IMAGE = re.compile(r"!\[")
_AUTOLINK = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]*:[^>\s]*)>")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")
_INLINE_LINK = re.compile(r"\]\(\s*<?([^)\s>]*)")
_REFERENCE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)", re.MULTILINE)
_BARE = re.compile(r"(?<![\w(<])(?:http://|www\.)\S+", re.IGNORECASE)


def _allowed_link(target: str) -> bool:
    if target.lower().startswith("https://"):
        return True
    return target.startswith("/") and not target.startswith("//")


def markdown_problem(text: str) -> str | None:
    """Why a text widget's Markdown is refused, or None.

    The page renders a safe subset regardless. Refusing here tells the author at
    save time instead of leaving them to wonder why an image never appears.
    """
    prose = _CODE.sub("", text)
    if _IMAGE.search(prose):
        return "Text widgets show no images; link to the image instead."
    autolinks = _AUTOLINK.findall(prose)
    if _HTML.search(_AUTOLINK.sub("", prose)):
        return "Text widgets take Markdown, not HTML."
    for target in [*autolinks, *_INLINE_LINK.findall(prose), *_REFERENCE.findall(prose)]:
        if not _allowed_link(target):
            return (
                f"Link {target!r} is refused: links go to https:// addresses or to a "
                "DuckHaven page such as /my-workspace/catalog."
            )
    bare = _BARE.search(prose)
    if bare:
        return f"Link {bare.group(0)!r} is refused: write it as an https:// address."
    return None


class TextWidget(_Strict):
    """A heading or a short note, in Markdown."""

    id: Identifier
    type: Literal["text"]
    title: str | None = Field(default=None, max_length=120)
    width: int | None = Field(default=None, ge=1, le=GRID_COLUMNS)
    markdown: str = Field(min_length=1, max_length=MAX_MARKDOWN_LENGTH)

    @field_validator("markdown")
    @classmethod
    def _safe(cls, value: str) -> str:
        problem = markdown_problem(value)
        if problem:
            raise ValueError(problem)
        return value


Widget = Annotated[
    KpiWidget | LineWidget | BarWidget | TableWidget | TextWidget,
    Field(discriminator="type"),
]
DataWidget = KpiWidget | LineWidget | BarWidget | TableWidget


class Row(_Strict):
    widgets: list[Widget] = Field(min_length=1, max_length=MAX_WIDGETS_PER_ROW)

    @model_validator(mode="after")
    def _fits(self) -> Row:
        fixed = sum(w.width for w in self.widgets if w.width is not None)
        open_ = sum(1 for w in self.widgets if w.width is None)
        if fixed + open_ > GRID_COLUMNS:
            share = (
                f", and {open_} widget{'s' if open_ > 1 else ''} without a width "
                "need at least one column each"
                if open_
                else ""
            )
            raise ValueError(
                f"This row's widths add up to {fixed} of {GRID_COLUMNS} columns{share}."
            )
        return self


# ── Parameters ────────────────────────────────────────────────────────────────


TimeDefault = Annotated[
    Annotated[DashboardTimeRange, Tag("window")] | Annotated[TimePreset, Tag("preset")],
    _by_value_type("preset"),
]


class TimeRangeParameter(_Strict):
    """A window that widgets opt into by writing ``time_range: $name``."""

    type: Literal["time_range"]
    label: str | None = Field(default=None, max_length=80)
    default: TimeDefault | None = Field(
        default=None, description="A preset such as last_30_days, or a window. Omitted: all time."
    )


class DimensionParameter(_Strict):
    """Values of a dimension, applied to every query widget that can use them."""

    type: Literal["dimension"]
    label: str | None = Field(default=None, max_length=80)
    model: Identifier = Field(description="The semantic model the dimension belongs to.")
    dimension: str = Field(min_length=1, max_length=255)
    default: Scalar | list[Scalar] = Field(
        default=None,
        description="One value, or with multiple: true a list of them. Omitted: every value.",
    )
    multiple: bool = Field(
        default=False,
        description=f"Hold up to {MAX_VALUES} values; a widget keeps the rows matching any.",
    )

    @model_validator(mode="after")
    def _check_default(self) -> DimensionParameter:
        _list_default(self.default, self.multiple)
        return self


def _list_default(default: object, multiple: bool) -> None:
    if not isinstance(default, list):
        return
    if not multiple:
        raise ValueError("A list default needs multiple: true.")
    if len(default) > MAX_VALUES:
        raise ValueError(
            f"A default holds at most {MAX_VALUES} values; this one has {len(default)}."
        )
    if any(v is None for v in default):
        raise ValueError("A list default holds values, not null; leave it out for every value.")


class SqlSource(_Strict):
    """A query the dashboard runs as the viewer, with the view, to fill a control."""

    sql: str = Field(min_length=1, max_length=MAX_SQL_LENGTH, description="One SELECT.")
    params: dict[Identifier, Binding] = Field(
        default_factory=dict,
        max_length=20,
        description="Its placeholders, each bound to another parameter, whose value it waits for.",
    )


class RangeParameter(_Strict):
    """Two numbers, both inclusive, that an SQL widget binds as $name.min and $name.max."""

    type: Literal["range"]
    label: str | None = Field(default=None, max_length=80)
    min: float = Field(description="The lowest value the viewer can pick.")
    max: float = Field(description="The highest value the viewer can pick.")
    step: float = Field(default=1, gt=0, description="How far one notch of the slider moves.")
    default: list[float] | None = Field(
        default=None,
        min_length=2,
        max_length=2,
        description="[low, high], both inclusive. Omitted: the whole range.",
    )
    bounds: SqlSource | None = Field(
        default=None,
        description="A query whose first row's min and max columns narrow the slider for "
        "the view, such as the weeks of the season chosen. Inside min and max.",
    )

    @model_validator(mode="after")
    def _check_range(self) -> RangeParameter:
        if self.min >= self.max:
            raise ValueError(f"A range's min ({self.min:g}) must be below its max ({self.max:g}).")
        if self.default is not None:
            lo, hi = self.default
            if lo > hi:
                raise ValueError(
                    f"A range's default runs low to high; [{lo:g}, {hi:g}] runs backwards."
                )
            if lo < self.min or hi > self.max:
                raise ValueError(
                    f"A range's default lies between its min ({self.min:g}) and max "
                    f"({self.max:g}); [{lo:g}, {hi:g}] does not."
                )
        return self

    @property
    def whole(self) -> bool:
        """Whether the range counts in whole numbers, such as weeks."""
        return all(float(n).is_integer() for n in (self.min, self.max, self.step))


class BooleanParameter(_Strict):
    """A switch, true or false, that an SQL widget binds as $name."""

    type: Literal["boolean"]
    label: str | None = Field(default=None, max_length=80)
    default: bool = False


class SelectParameter(_Strict):
    """One value, or several, from the rows of a query; an SQL widget binds it as $name."""

    type: Literal["select"]
    label: str | None = Field(default=None, max_length=80)
    options: SqlSource = Field(
        description="A query of the choices: a value column, and a label column to show in "
        f"its place. Listed in the query's order, up to {MAX_OPTIONS}."
    )
    multiple: bool = Field(
        default=False, description=f"Hold up to {MAX_VALUES} values, bound as a VARCHAR[] list."
    )
    default: Scalar | list[Scalar] = Field(
        default=None,
        description="One value, or with multiple: true a list of them. Omitted: none.",
    )
    required: bool = Field(
        default=False,
        description="Never empty: with no value chosen, the view takes the first option.",
    )

    @model_validator(mode="after")
    def _check_default(self) -> SelectParameter:
        _list_default(self.default, self.multiple)
        if self.required and self.multiple:
            raise ValueError(
                "A select that holds several values can hold none, so it cannot be required."
            )
        return self


Parameter = Annotated[
    TimeRangeParameter | DimensionParameter | RangeParameter | BooleanParameter | SelectParameter,
    Field(discriminator="type"),
]


# ── The dashboard ─────────────────────────────────────────────────────────────


class DashboardSpec(_Strict):
    """A dashboard, as written in its file."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        title="DuckHaven dashboard",
        json_schema_extra={"$schema": "https://json-schema.org/draft/2020-12/schema"},
    )

    version: Literal[1] = Field(description="The format version this file is written for.")
    name: Name = Field(description="Unique in the workspace; the file is <name>.dashboard.yml.")
    title: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    labels: list[Label] = Field(default_factory=list, max_length=MAX_LABELS)
    parameters: dict[Identifier, Parameter] = Field(default_factory=dict, max_length=MAX_PARAMETERS)
    rows: list[Row] = Field(min_length=1, max_length=MAX_ROWS)

    def widgets(self) -> list[tuple[str, Widget]]:
        """Every widget with its path, in reading order."""
        return [
            (f"rows[{r}].widgets[{w}]", widget)
            for r, row in enumerate(self.rows)
            for w, widget in enumerate(row.widgets)
        ]

    def written_sql(self, widgets: Collection[str] | None = None) -> list[str]:
        """The SQL written in the file: its parameters' and its widgets', or some widgets'."""
        sources = [
            getattr(param, key, None)
            for param in self.parameters.values()
            for key in ("options", "bounds")
        ]
        chosen = [w for _, w in self.widgets() if widgets is None or w.id in widgets]
        return [s.sql for s in sources if s is not None] + [
            w.sql for w in chosen if getattr(w, "sql", None)
        ]


def json_schema() -> dict:
    """The JSON Schema for the current version."""
    return DashboardSpec.model_json_schema()


# ── References ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Problem:
    """A reference fault found by :func:`check`, at a dotted path into the file."""

    path: str
    message: str
    warning: bool = False


def check(spec: DashboardSpec) -> list[Problem]:
    """Faults that need the whole document: references, uniqueness and size."""
    problems: list[Problem] = []
    widgets = spec.widgets()

    if len(widgets) > MAX_WIDGETS:
        problems.append(
            Problem(
                "rows",
                f"A dashboard holds at most {MAX_WIDGETS} widgets; this one has {len(widgets)}.",
            )
        )
    elif len(widgets) > WIDGET_WARNING:
        problems.append(
            Problem(
                "rows",
                f"{len(widgets)} widgets all run when the dashboard opens; above "
                f"{WIDGET_WARNING} it opens slowly. Consider a second dashboard.",
                warning=True,
            )
        )

    seen: dict[str, str] = {}
    for path, widget in widgets:
        if widget.id in seen:
            problems.append(
                Problem(
                    f"{path}.id", f"Widget id {widget.id!r} is already used at {seen[widget.id]}."
                )
            )
        else:
            seen[widget.id] = path

    used: set[str] = set()
    for name, param in spec.parameters.items():
        source = _source_of(param)
        if source is not None:
            problems += _check_sql_source(spec.parameters, _source_path(name, param), source, used)
    problems += _loops(spec)
    problems += _text_problems(spec, widgets)

    for path, widget in widgets:
        if isinstance(widget, TextWidget):
            continue
        problems += _check_widget(spec, path, widget, used)

    for name, param in spec.parameters.items():
        if name in used:
            continue
        if isinstance(param, TimeRangeParameter):
            message = f"No widget uses ${name}; write time_range: ${name} in a widget's query."
        elif not isinstance(param, DimensionParameter):
            # A range, a switch or a select reaches only the SQL that binds it.
            message = f"No widget binds ${name}; bind it in an SQL widget's params."
        elif any(
            not isinstance(w, TextWidget) and w.query is not None and w.query.model == param.model
            for _, w in widgets
        ):
            continue
        else:
            message = f"No widget reads model {param.model!r}, so ${name} filters nothing."
        problems.append(Problem(f"parameters.{name}", message, warning=True))
    return problems


def _check_widget(
    spec: DashboardSpec, path: str, widget: DataWidget, used: set[str]
) -> list[Problem]:
    problems: list[Problem] = []
    declared = spec.parameters

    def kind_of(name: str) -> str | None:
        param = declared.get(name)
        return None if param is None else param.type

    if widget.query is not None and isinstance(widget.query.time_range, str):
        name = widget.query.time_range[1:]
        used.add(name)
        if kind_of(name) != "time_range":
            problems.append(
                Problem(f"{path}.query.time_range", _not_a(name, "time_range", declared))
            )

    for i, name in enumerate(widget.ignore):
        if kind_of(name) != "dimension":
            problems.append(Problem(f"{path}.ignore[{i}]", _not_a(name, "dimension", declared)))

    if widget.sql is not None:
        problems += _check_sql_source(declared, path, widget, used)
    return problems


#: A parameter named in text, which shows its value: `$season`. `$$` is a dollar sign.
TEXT_PARAMETER = re.compile(r"\$\$|\$([a-z][a-z0-9_]*)")
#: What in Markdown is never text to fill: code, and where a link goes.
_NOT_TEXT = re.compile(
    r"(`{3,}|~{3,}).*?\1|`[^`\n]*`|\]\([^)]*\)|<[a-z][a-z0-9+.-]*:[^>\s]*>", re.S
)


def text_parameters(text: str, *, markdown: bool = False) -> list[str]:
    """The parameters ``text`` names, in order, each once. In Markdown, code spans,
    code blocks and link targets show as written."""
    if markdown:
        text = _NOT_TEXT.sub(" ", text)
    return list(dict.fromkeys(m[1] for m in TEXT_PARAMETER.finditer(text) if m[1]))


def _text_problems(spec: DashboardSpec, widgets: list[tuple[str, Widget]]) -> list[Problem]:
    """A title, a description or a note can show a parameter's value as `$name`; a
    name the file does not declare shows as written, which is worth a warning."""
    texts: list[tuple[str, str | None, bool]] = [
        ("title", spec.title, False),
        ("description", spec.description, False),
    ]
    for path, widget in widgets:
        texts.append((f"{path}.title", widget.title, False))
        if isinstance(widget, TextWidget):
            texts.append((f"{path}.markdown", widget.markdown, True))
        else:
            texts.append((f"{path}.description", widget.description, False))
    problems: list[Problem] = []
    for path, text, markdown in texts:
        for name in text_parameters(text or "", markdown=markdown):
            if name not in spec.parameters:
                message = f"{_not_a(name, None, spec.parameters)} It shows as written; "
                problems.append(
                    Problem(path, message + "write $$ for a dollar sign.", warning=True)
                )
    return problems


def _source_of(param) -> SqlSource | None:
    """A select's options or a range's bounds: the query that fills its control."""
    return getattr(param, "options", None) or getattr(param, "bounds", None)


def _source_path(name: str, param) -> str:
    return f"parameters.{name}.{'options' if isinstance(param, SelectParameter) else 'bounds'}"


def _loops(spec: DashboardSpec) -> list[Problem]:
    """A parameter's query may bind any other parameter, in whatever order the file
    lists them (a stored file does not keep its keys' order), but never wait on its
    own value, directly or through the queries of others."""
    waits = {}
    for name, param in spec.parameters.items():
        source = _source_of(param)
        bound = {b[1:].partition(".")[0] for b in source.params.values()} if source else set()
        waits[name] = sorted(bound & set(spec.parameters))
    problems: list[Problem] = []
    for name, param in spec.parameters.items():
        loop = _loop(name, waits)
        if loop is None:
            continue
        if len(loop) == 2:
            message = f"${name}'s query binds ${name} itself, a value it is there to fill."
        else:
            through = ", which binds ".join(f"${n}" for n in loop[1:])
            message = f"${name}'s query binds {through}: a query cannot wait on its own value."
        problems.append(Problem(f"{_source_path(name, param)}.params", message))
    return problems


def _loop(start: str, waits: dict[str, list[str]]) -> list[str] | None:
    """The path from ``start`` back to itself through ``waits``, if there is one."""
    stack, seen = [(start, [start])], {start}
    while stack:
        node, path = stack.pop()
        for nxt in waits.get(node, ()):
            if nxt == start:
                return [*path, start]
            if nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, [*path, nxt]))
    return None


def _check_sql_source(declared: dict, path: str, source, used: set[str]) -> list[Problem]:
    """``source``'s SQL and bindings: a widget's, or a parameter's options or bounds."""
    problems: list[Problem] = []
    for placeholder in dict.fromkeys(in_list_placeholders(source.sql)):
        binding = source.params.get(placeholder, "")
        param = declared.get(binding[1:])
        if getattr(param, "multiple", False):
            problems.append(
                Problem(
                    f"{path}.sql",
                    f"IN ${placeholder} compares with a list, which DuckDB refuses; write "
                    f"(${placeholder} IS NULL OR list_contains(${placeholder}, <column>)).",
                )
            )

    for placeholder, binding in source.params.items():
        name, _, part = binding[1:].partition(".")
        used.add(name)
        kind = None if name not in declared else declared[name].type
        where = f"{path}.params.{placeholder}"
        if kind is None:
            problems.append(Problem(where, _not_a(name, None, declared)))
        elif kind == "time_range" and part not in ("start", "end"):
            problems.append(
                Problem(where, f"${name} is a window; bind ${name}.start or ${name}.end.")
            )
        elif kind == "range" and part not in ("min", "max"):
            problems.append(
                Problem(
                    where, f"${name} is a range; bind ${name}.min or ${name}.max, both inclusive."
                )
            )
        elif kind in ("dimension", "boolean", "select") and part:
            what = (
                "true or false"
                if kind == "boolean"
                else "a list of values"
                if declared[name].multiple
                else "one value"
            )
            problems.append(Problem(where, f"${name} is {what}; bind ${name}, without .{part}."))
    return problems


def _not_a(name: str, kind: str | None, declared: dict) -> str:
    param = declared.get(name)
    if param is None:
        names = ", ".join(f"${n}" for n in declared) or "none"
        return f"${name} is not a parameter of this dashboard (declared: {names})."
    return f"${name} is a {param.type} parameter; this needs a {kind} parameter."
