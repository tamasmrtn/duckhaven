"""What a widget says about how it draws: columns, axes, formats, marks and panels."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Discriminator, Field, Tag, field_validator, model_validator

from api.schemas.semantic import TimeGrain
from api.services.semantic.model import presentation_problem

from .base import (
    BINDING_PATTERN,
    MAX_PARAMETERS,
    MAX_SQL_LENGTH,
    Identifier,
    Name,
    _allowed_link,
    _Strict,
)
from .style import ColorScale, Colour


class KpiColumns(_Strict):
    value: str = Field(description="The result column holding the number.")
    target: str | None = Field(
        default=None, description="The column holding what the number is measured against."
    )
    sparkline: str | None = Field(
        default=None,
        description="A column holding the number's history as a list, oldest first, such as "
        "list(revenue ORDER BY month).",
    )


class Sparkline(_Strict):
    """A small chart of a kpi's history under its number."""

    grain: TimeGrain | None = Field(
        default=None,
        description="The period of each point. A query widget only, over its time_range.",
    )
    type: Literal["line", "bar"] = "line"


class GaugeColumns(_Strict):
    value: str = Field(description="The result column holding the number.")


class GaugeBand(_Strict):
    """A coloured zone on a gauge's scale."""

    start: float
    end: float
    color: Colour

    @model_validator(mode="after")
    def _order(self) -> GaugeBand:
        if self.start >= self.end:
            raise ValueError(f"A band's start ({self.start:g}) is below its end ({self.end:g}).")
        return self


class PieColumns(_Strict):
    label: str = Field(description="The column naming each slice.")
    value: str = Field(description="The column holding each slice's size.")


class ScatterColumns(_Strict):
    x: str = Field(description="The column across: a number or a time.")
    y: str = Field(description="The number column up.")
    size: str | None = Field(
        default=None, description="A number column: a larger value draws a larger point."
    )
    series: str | None = Field(default=None, description="The column whose values colour points.")
    label: str | None = Field(default=None, description="The column naming each point.")


class FunnelColumns(_Strict):
    stage: str = Field(description="The column naming each stage, in the order of the rows.")
    value: str = Field(description="The column holding each stage's count.")


class WaterfallColumns(_Strict):
    x: str = Field(description="The column naming each step, in the order of the rows.")
    y: str = Field(description="The column holding each step's change.")


class RadarColumns(_Strict):
    axis: str = Field(description="The column whose values are the radar's axes.")
    y: list[str] = Field(min_length=1, max_length=10, description="One shape per column.")
    series: str | None = Field(
        default=None, description="Split one y column into a shape per value of this column."
    )


class HistogramColumns(_Strict):
    value: str = Field(description="The number column whose values are counted into bins.")


class BoxplotColumns(_Strict):
    value: str = Field(description="The number column each box summarises, a row each value.")
    category: str | None = Field(default=None, description="One box per value of this column.")


class HeatmapColumns(_Strict):
    x: str = Field(description="The column across, or a calendar's date.")
    y: str | None = Field(default=None, description="The column down. A calendar takes none.")
    value: str = Field(description="The number column that colours each cell.")


class HierarchyColumns(_Strict):
    levels: list[str] = Field(
        min_length=1, max_length=3, description="The columns, the outermost level first."
    )
    value: str = Field(description="The number column that sizes each leaf.")


class SankeyColumns(_Strict):
    source: str | None = Field(default=None, description="Where each flow starts.")
    target: str | None = Field(default=None, description="Where each flow ends.")
    levels: list[str] | None = Field(
        default=None,
        min_length=2,
        max_length=4,
        description="The stages in order, in place of source and target.",
    )
    value: str = Field(description="The number column that sets each flow's width.")

    @model_validator(mode="after")
    def _form(self) -> SankeyColumns:
        pair = self.source is not None and self.target is not None
        half = self.source is not None or self.target is not None
        if (self.levels is None and not pair) or (self.levels is not None and half):
            raise ValueError("A sankey takes source and target, or levels.")
        return self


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
    series: str | None = Field(
        default=None, description="Split one y column into a bar per value of this column."
    )


class ComboColumns(_Strict):
    x: str = Field(description="The x column: a time, a number or a category.")
    y: list[str] = Field(min_length=1, max_length=10, description="The columns measured.")


class ComboMeasure(_Strict):
    """How a combo chart draws one of its measures."""

    type: Literal["bar", "line", "area"] | None = Field(
        default=None, description="Defaults to bar for the first measure and line for the rest."
    )
    axis: Literal["left", "right"] = "left"
    dash: Literal["solid", "dotted"] = "solid"
    curve: Literal["linear", "smooth", "step"] = "linear"


class _Axis(_Strict):
    title: str | None = Field(
        default=None, min_length=1, max_length=60, description="Shown beside the axis."
    )


class _PositionAxis(_Axis):
    """The axis the x values sit on."""

    rotate: int | None = Field(
        default=None, ge=-90, le=90, description="Degrees the labels turn, such as 45."
    )
    grid: bool = Field(default=False, description="Draw grid lines at its labels.")
    date_format: str | None = Field(
        default=None,
        min_length=1,
        max_length=40,
        description="How a time reads on the axis, in DuckDB's strftime letters: "
        "%Y %y %m %d %-d %b %B %H %M.",
    )


class LineXAxis(_PositionAxis):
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
    scale: Literal["linear", "log"] = Field(
        default="linear", description="log spaces powers of ten evenly; it has no zero."
    )
    grid: bool = Field(default=True, description="Draw grid lines at its ticks.")

    @model_validator(mode="after")
    def _check_range(self) -> LineYAxis:
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError(f"y_axis min ({self.min:g}) must be below its max ({self.max:g}).")
        if self.scale == "log":
            if any(end is not None and end <= 0 for end in (self.min, self.max)):
                raise ValueError("A log axis has no zero, so its min and max are above 0.")
            if self.tick_interval is not None:
                raise ValueError("A log axis spaces its own ticks; leave tick_interval out.")
        return self


class ScatterXAxis(LineXAxis):
    min: float | None = Field(default=None, description="Where a number axis starts.")
    max: float | None = Field(default=None, description="Where a number axis ends.")
    scale: Literal["linear", "log"] = Field(
        default="linear", description="log spaces powers of ten evenly; it has no zero."
    )

    @model_validator(mode="after")
    def _check_range(self) -> ScatterXAxis:
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError(f"x_axis min ({self.min:g}) must be below its max ({self.max:g}).")
        if self.scale == "log":
            if any(end is not None and end <= 0 for end in (self.min, self.max)):
                raise ValueError("A log axis has no zero, so its min and max are above 0.")
            if self.tick_interval is not None:
                raise ValueError("A log axis spaces its own ticks; leave tick_interval out.")
        return self


class BarXAxis(_PositionAxis):
    """The category axis, whichever way the bars run."""


class BarYAxis(_Axis):
    """The value axis, whichever way the bars run."""

    tick_interval: float | None = Field(default=None, gt=0, description="The step between ticks.")
    max: float | None = Field(
        default=None, gt=0, description="Where the axis ends; a bar past it is cut short."
    )
    grid: bool = Field(default=True, description="Draw grid lines at its ticks.")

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


#: How an SQL widget's column adds up, in a pivot's cells and in totals.
Aggregation = Literal["sum", "avg", "min", "max", "count"]

Totals = Annotated[
    Annotated[bool, Tag("bool")] | Annotated[dict[str, Aggregation], Tag("map")],
    Discriminator(lambda value: "map" if isinstance(value, dict) else "bool"),
]


class ColumnOption(_Strict):
    """How a table shows one result column, beyond what formats says."""

    width: int | None = Field(default=None, ge=40, le=600, description="The width in pixels.")
    align: Literal["left", "center", "right"] | None = Field(
        default=None, description="Left out, numbers sit at the right and the rest at the left."
    )
    pin: bool = Field(
        default=False, description="Keep the column at the left while the others scroll."
    )
    hidden: bool = Field(
        default=False,
        description="Leave the column out of the table. Links and colour rules still read it.",
    )
    bar: bool = Field(
        default=False,
        description="Draw a bar behind each number, as long as its share of the largest.",
    )
    color_scale: ColorScale | None = Field(
        default=None, description="Shade each cell by its value."
    )
    sparkline: bool = Field(
        default=False,
        description="Draw a column holding a list of numbers, such as "
        "list(revenue ORDER BY month), as a small line.",
    )
    link: str | None = Field(
        default=None,
        max_length=500,
        description="Make each cell a link: an https address or a DuckHaven path, where "
        "{column} stands for the row's value of that column.",
    )

    @field_validator("link")
    @classmethod
    def _safe(cls, link: str | None) -> str | None:
        if link is None:
            return None
        # A value may fill the path or the query, never the scheme or the host.
        rest = link[8:] if link.lower().startswith("https://") else ""
        if (
            not _allowed_link(link)
            or "\\" in link
            or any(c.isspace() or not c.isprintable() for c in link)
            or "{" in re.split(r"[/?#]", rest, maxsplit=1)[0]
        ):
            raise ValueError(
                "A link is an https address or a DuckHaven path, with no spaces, and "
                "{column} only after the host."
            )
        return link

    @model_validator(mode="after")
    def _sparkline_alone(self) -> ColumnOption:
        if self.sparkline and (self.bar or self.color_scale is not None or self.link):
            raise ValueError("A sparkline draws a list, so it takes no bar, color_scale or link.")
        return self


class Interactions(_Strict):
    """What a click on one of a widget's marks or cells does."""

    click: Literal["filter", "drill", "none"] = Field(
        default="filter",
        description="filter narrows the dashboard to what was clicked; drill breaks the "
        "widget down to its next level; none does nothing.",
    )
    set: dict[Identifier, str] = Field(
        default_factory=dict,
        max_length=MAX_PARAMETERS,
        description="On an SQL widget, the dimension or select parameters a click sets, each "
        "from the clicked result column: {store: store_name}.",
    )


class DrillLink(_Strict):
    """A way from one mark to another dashboard, or to an address."""

    label: str = Field(min_length=1, max_length=60, description="What the menu calls it.")
    dashboard: Name | None = Field(default=None, description="The dashboard it opens.")
    params: dict[Identifier, str] = Field(
        default_factory=dict,
        max_length=MAX_PARAMETERS,
        description="That dashboard's parameters, each from a result column or a $parameter "
        "of this one: {country: country, period: $period}.",
    )
    url: str | None = Field(
        default=None,
        min_length=1,
        max_length=500,
        description="An https:// address or a DuckHaven path, with {column} where a value goes.",
    )

    @model_validator(mode="after")
    def _one_way(self) -> DrillLink:
        if (self.dashboard is None) == (self.url is None):
            raise ValueError("A link goes to a dashboard or to a url: write one of the two.")
        if self.url is not None:
            if self.params:
                raise ValueError("params belongs to a link to a dashboard.")
            if not _allowed_link(self.url) or "\\" in self.url:
                raise ValueError(
                    f"Link {self.url!r} is refused: links go to https:// addresses or to a "
                    "DuckHaven page such as /my-workspace/catalog."
                )
        return self


class DrillThrough(_Strict):
    """What lies behind a widget's marks: the rows that add up to one, and links."""

    records: bool = Field(
        default=True,
        description="On a query widget, whether the rows behind a mark can be read.",
    )
    columns: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="On a query widget, the columns of the metrics' table those rows show, "
        "in order; every column if left out.",
    )
    sql: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_SQL_LENGTH,
        description="On an SQL widget, the query for the rows behind a mark.",
    )
    params: dict[Identifier, str] = Field(
        default_factory=dict,
        max_length=20,
        description="The placeholders in sql, each from a result column or a $parameter.",
    )
    links: list[DrillLink] = Field(
        default_factory=list, max_length=5, description="Where a mark can lead."
    )

    @model_validator(mode="after")
    def _bound(self) -> DrillThrough:
        if self.params and self.sql is None:
            raise ValueError("params binds the placeholders in drill_through.sql.")
        for placeholder, source in self.params.items():
            if source.startswith("$") and not re.fullmatch(BINDING_PATTERN, source):
                raise ValueError(f"params.{placeholder}: {source!r} names no parameter.")
        return self


class PivotColumns(_Strict):
    """What an SQL pivot's columns are for."""

    rows: list[str] = Field(
        min_length=1, max_length=4, description="The columns whose values label each row."
    )
    across: list[str] = Field(
        min_length=1, max_length=2, description="The columns whose values head the columns."
    )
    values: dict[str, Aggregation] = Field(
        min_length=1,
        max_length=10,
        description="The columns filling the cells, each with how it adds up.",
    )

    @model_validator(mode="after")
    def _distinct(self) -> PivotColumns:
        names = [*self.rows, *self.across, *self.values]
        if len(set(names)) < len(names):
            raise ValueError("A column is one of rows, across or values, once.")
        return self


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


class HistogramXAxis(_Axis):
    """The axis of the values counted."""

    rotate: int | None = Field(
        default=None, ge=-90, le=90, description="Degrees the labels turn, such as 45."
    )
    grid: bool = Field(default=False, description="Draw grid lines at the bins' edges.")


class TitledAxis(_Axis):
    """A heatmap's y axis."""
