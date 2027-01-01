"""The widget types, and the rows that lay them out."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from .base import (
    BAR_LIMIT,
    GRID_COLUMNS,
    MAX_MARKDOWN_LENGTH,
    MAX_PANELS,
    MAX_PARAMETERS,
    MAX_SQL_LENGTH,
    MAX_WIDGETS_PER_ROW,
    SERIES_COLOURS,
    SERIES_LIMIT,
    TABLE_LIMIT,
    Binding,
    Identifier,
    _Strict,
)
from .options import (
    BarColumns,
    BarXAxis,
    BarYAxis,
    ColumnFormat,
    EndLabel,
    Facet,
    KpiColumns,
    LineColumns,
    LineXAxis,
    LineYAxis,
    Marker,
)
from .query import DashboardQuery

# ── Widgets ───────────────────────────────────────────────────────────────────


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
