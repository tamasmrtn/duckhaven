"""The widget types, and the rows that lay them out."""

from __future__ import annotations

import re
from typing import Annotated, ClassVar, Literal

from pydantic import Field, field_validator, model_validator

from .base import (
    BAR_LIMIT,
    GRID_COLUMNS,
    LINK_COLUMN,
    MAX_DRILL,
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
    _allowed_link,
    _Strict,
)
from .options import (
    BarColumns,
    BarXAxis,
    BarYAxis,
    BoxplotColumns,
    ColumnFormat,
    ColumnOption,
    ComboColumns,
    ComboMeasure,
    DrillThrough,
    EndLabel,
    Facet,
    FunnelColumns,
    GaugeBand,
    GaugeColumns,
    HeatmapColumns,
    HierarchyColumns,
    HistogramColumns,
    HistogramXAxis,
    Interactions,
    KpiColumns,
    LineColumns,
    LineXAxis,
    LineYAxis,
    Marker,
    PieColumns,
    PivotColumns,
    RadarColumns,
    SankeyColumns,
    ScatterColumns,
    ScatterXAxis,
    Sparkline,
    TitledAxis,
    Totals,
    WaterfallColumns,
)
from .query import DashboardQuery
from .style import (
    MAX_COLOURS,
    Annotation,
    ColorRule,
    ColorScale,
    Colour,
    Labels,
    Legend,
    Palette,
    ReferenceBand,
    ReferenceLine,
    Tooltip,
    Trend,
    _text_keys,
)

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
        "{wait_time: {format: duration, style: clock, decimals: 3}}. On a query widget, "
        "in place of the metric's own format.",
    )
    interactions: Interactions | None = Field(
        default=None, description="What a click on the widget's marks does."
    )
    drill_through: DrillThrough | None = Field(
        default=None, description="What lies behind the widget's marks: rows and links."
    )

    @model_validator(mode="after")
    def _check_source(self) -> _DataWidget:
        if (self.query is None) == (self.sql is None):
            raise ValueError("A widget reads from exactly one of query (a metric query) or sql.")
        if self.interactions is not None:
            if self.type in ("kpi", "gauge", "histogram"):
                raise ValueError(
                    f"A {self.type} has nothing to click, so it takes no interactions."
                )
            if self.query is not None and self.interactions.set:
                raise ValueError(
                    "interactions.set is for SQL widgets; a query widget's clicks filter the "
                    "dimensions it breaks down by."
                )
        if self.interactions is not None and self.interactions.click == "drill":
            timed = self.query is not None and self.query.grain is not None
            if not (timed or getattr(self, "drill_down", None)):
                raise ValueError("click: drill needs drill_down, or a grain to break down.")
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
        self._check_drill_through()
        return self

    def _check_drill_through(self) -> None:
        through = self.drill_through
        if through is None:
            return
        if self.query is None:
            if through.columns or "records" in through.model_fields_set:
                raise ValueError(
                    "drill_through.records and columns are for query widgets; an SQL widget's "
                    "records come from drill_through.sql."
                )
            return
        if through.sql is not None or through.params:
            raise ValueError(
                "drill_through.sql is for SQL widgets; a query widget's records come from its "
                "model."
            )
        query = self.query
        columns = {d.rsplit(".", 1)[-1] for d in query.dimensions}
        columns |= {d.rsplit(".", 1)[-1] for d in getattr(self, "drill_down", ())}
        columns |= set(query.metrics) | ({query.grain} if query.grain else set())
        for link in through.links:
            named = LINK_COLUMN.findall(link.url or "")
            named += [v for v in link.params.values() if not v.startswith("$")]
            unknown = [n for n in named if n not in columns]
            if unknown:
                raise ValueError(
                    f"Link {link.label!r} names {unknown[0]!r}, which is not a column of this "
                    f"widget ({', '.join(sorted(columns)) or 'none'})."
                )

    def _check_query(self, query: DashboardQuery) -> None:
        pass

    def _check_sql(self) -> None:
        pass


class _Drillable(_Strict):
    """A widget whose categories can be broken down further."""

    drill_down: list[str] = Field(
        default_factory=list,
        max_length=MAX_DRILL,
        description="On a query widget, the dimensions its first one breaks down into, "
        "in order: [country, city].",
    )

    @model_validator(mode="after")
    def _check_drill(self) -> _Drillable:
        if not self.drill_down:
            return self
        if self.query is None:
            raise ValueError("drill_down is for query widgets.")
        if not self.query.dimensions:
            raise ValueError("drill_down starts from the dimension the widget breaks down by.")
        named = [*self.query.dimensions, *self.drill_down]
        if len(set(named)) < len(named):
            raise ValueError("Each drill_down level is a dimension the widget does not use yet.")
        return self


class KpiWidget(_DataWidget):
    """One number, optionally beside the same number for an earlier window, a target
    and its history."""

    type: Literal["kpi"]
    columns: KpiColumns | None = None
    target: float | None = Field(
        default=None, description="What the number is measured against, such as a goal."
    )
    sparkline: Sparkline | None = Field(
        default=None, description="A small chart of the number's history."
    )
    color_rules: list[ColorRule] = Field(
        default_factory=list,
        max_length=10,
        description="Colour the number by a condition on a column; the first that holds wins.",
    )

    @model_validator(mode="after")
    def _check_extras(self) -> KpiWidget:
        columns = self.columns
        if self.target is not None and columns is not None and columns.target is not None:
            raise ValueError("Give the target as a number or a column, not both.")
        if self.sparkline is not None:
            if self.query is not None and self.sparkline.grain is None:
                raise ValueError("A sparkline needs a grain: day, week, month...")
            if self.sql is not None and self.sparkline.grain is not None:
                raise ValueError(
                    "An SQL kpi's history is the list in columns.sparkline, so its sparkline "
                    "takes no grain."
                )
            if self.sql is not None and (columns is None or columns.sparkline is None):
                raise ValueError("An SQL kpi's sparkline reads columns: {sparkline: <list>}.")
        return self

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


class _GraphicWidget(_DataWidget):
    """What every widget drawn with series or slices takes."""

    colors: dict[str, Colour] = Field(
        default_factory=dict,
        max_length=MAX_COLOURS,
        description="A colour by name, for a series, a metric or y column, or a category, "
        "such as {EMEA: '#2563eb', APAC: {light: '#9a3412', dark: '#fdba74'}}.",
    )
    palette: Palette | None = Field(
        default=None, description="The colours series take, in place of the dashboard's."
    )
    legend: Legend | None = None
    labels: Labels | None = Field(default=None, description="Write values on the chart.")
    tooltip: Tooltip | None = None
    height: int | None = Field(default=None, ge=160, le=800, description="The plot's pixels.")

    _colour_keys = field_validator("colors", mode="before")(_text_keys)


_ColorRules = Annotated[
    list[ColorRule],
    Field(
        default_factory=list,
        max_length=10,
        description="Colour marks by a condition on a column; the first that holds wins.",
    ),
]


class _ChartWidget(_GraphicWidget):
    """What every chart with an x and a y takes."""

    color_rules: _ColorRules
    reference_lines: list[ReferenceLine] = Field(default_factory=list, max_length=10)
    reference_bands: list[ReferenceBand] = Field(default_factory=list, max_length=5)
    annotations: list[Annotation] = Field(default_factory=list, max_length=20)
    zoom: bool | None = Field(
        default=None,
        description="Whether the reader can zoom. By default a line or area of more than "
        "10 points can.",
    )

    @model_validator(mode="after")
    def _check_overlays(self) -> _ChartWidget:
        measured = self._measured()
        for line in self.reference_lines:
            if line.of is not None and measured and line.of not in measured:
                raise ValueError(
                    f"reference_lines: of names {line.of!r}, which the widget does not "
                    f"measure; it measures {', '.join(measured)}."
                )
        axes = [o.axis for o in (*self.reference_lines, *self.reference_bands)]
        if "y2" in axes and self.type != "combo":
            raise ValueError("axis: y2 is the right axis of a combo chart.")
        return self

    def _measured(self) -> list[str]:
        """The metrics or y columns the chart draws."""
        if self.query is not None:
            return list(self.query.metrics)
        columns = getattr(self, "columns", None)
        if columns is None:
            return []
        return [columns.y] if isinstance(columns.y, str) else list(columns.y)


class _SeriesWidget(_ChartWidget):
    """A line or an area: values joined along x."""

    columns: LineColumns | None = None
    series_limit: int = Field(
        default=SERIES_COLOURS,
        ge=1,
        le=SERIES_LIMIT,
        description=f"The most series drawn, the largest first. Past {SERIES_COLOURS}, the "
        "rest draw grey unless a colour is named for them.",
    )
    markers: list[Marker] = Field(
        default_factory=list,
        max_length=4,
        description="Points to mark where a column is true, and at most one label at each "
        "line's last point. SQL widgets only.",
    )
    x_axis: LineXAxis | None = None
    y_axis: LineYAxis | None = Field(
        default=None, description="A title, a tick step, a scale, and ends that override the fit."
    )
    facet: Facet | None = Field(
        default=None,
        description=f"One panel per value of a column, at most {MAX_PANELS}, on shared axes; "
        "each draws the other panels' lines in grey. A query widget facets by one of its "
        "dimensions.",
    )
    curve: Literal["linear", "smooth", "step"] = Field(
        default="linear", description="How points are joined."
    )
    points: bool = Field(default=False, description="Draw a dot at every point.")
    missing: Literal["gap", "zero", "connect"] = Field(
        default="gap",
        description="What an x with no value shows: a break, zero, or a line across it.",
    )
    trend: Trend | None = None

    def _check_query(self, query: DashboardQuery) -> None:
        if query.grain is None:
            raise ValueError(
                f"A {self.type} plots over time, so it needs a grain: day, week, month..."
            )
        dimensions = list(query.dimensions)
        if self.facet is not None:
            split = next(
                (d for d in dimensions if self.facet.by in (d, d.rsplit(".", 1)[-1])), None
            )
            if split is None:
                raise ValueError(
                    "facet.by names a result column, so a query widget facets by one of its "
                    "dimensions; add it to query.dimensions."
                )
            dimensions.remove(split)
        if len(dimensions) > 1:
            raise ValueError(f"A {self.type} splits by at most one dimension.")
        if dimensions and len(query.metrics) > 1:
            raise ValueError(f"A {self.type} splits by a dimension only when it plots one metric.")
        if self.markers:
            raise ValueError(f"markers name result columns, so they are for SQL {self.type}s.")
        if self.x_axis is not None and self.x_axis.tick_interval is not None:
            raise ValueError(
                f"x_axis.tick_interval spaces a number axis; a query {self.type}'s x is time."
            )
        if "series_limit" in self.model_fields_set and not dimensions:
            raise ValueError(
                f"series_limit caps the lines a dimension splits into, so the {self.type} "
                "needs a dimension."
            )

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError(
                f"An SQL {self.type} names its columns: columns: {{x: <time>, y: [<value>]}}."
            )
        if self.columns.series is not None and len(self.columns.y) > 1:
            raise ValueError(f"A {self.type} splits by series only when it plots one y column.")
        for key, what in (("color", "colour"), ("dash", "line style")):
            if getattr(self.columns, key) is not None and self.columns.series is None:
                raise ValueError(
                    f"{key} names each series' {what}, so the {self.type} needs a series column."
                )
        ends = [m for m in self.markers if isinstance(m, EndLabel)]
        if len(ends) > 1:
            raise ValueError(f"A {self.type} has one at: last label; this one has more.")
        if ends and self.columns.series is None:
            raise ValueError(
                f"at: last labels each series, so the {self.type} needs a series column."
            )
        if "series_limit" in self.model_fields_set and self.columns.series is None:
            raise ValueError(
                f"series_limit caps the lines a series column splits into, so the {self.type} "
                "needs columns.series."
            )


class LineWidget(_SeriesWidget):
    """Metrics over time: one line per metric, or per value of one dimension."""

    type: Literal["line"]


class AreaWidget(_SeriesWidget):
    """A line with the space under it filled, stacked where its parts make a total."""

    type: Literal["area"]
    stack: Literal["none", "stack", "percent"] | None = Field(
        default=None,
        description="stack adds series up, percent shows their shares of each x. By "
        "default, stacked when the series add up: a sum or a count, or SQL series.",
    )
    opacity: float | None = Field(default=None, gt=0, le=1, description="The fill's strength.")

    @model_validator(mode="after")
    def _linear(self) -> AreaWidget:
        if self.y_axis is not None and self.y_axis.scale == "log":
            raise ValueError("An area fills down to zero, which a log axis does not have.")
        return self


class BarWidget(_ChartWidget, _Drillable):
    """Metrics compared across the values of one dimension, or two."""

    type: Literal["bar"]
    columns: BarColumns | None = None
    x_axis: BarXAxis | None = Field(
        default=None, description="The category axis, whichever way the bars run."
    )
    y_axis: BarYAxis | None = Field(
        default=None, description="The value axis, whichever way the bars run."
    )
    stack: Literal["none", "stack", "percent"] | None = Field(
        default=None,
        description="none sets the series side by side, stack adds them up, percent shows "
        "their shares. By default, stacked when the series add up.",
    )
    orientation: Literal["auto", "vertical", "horizontal"] = Field(
        default="auto",
        description="auto runs ranked bars sideways and bars in category order upright.",
    )
    sort: Literal["value_desc", "value_asc", "category_asc", "category_desc"] | None = Field(
        default=None, description="The order of the categories; by default the query's."
    )
    top: int | None = Field(
        default=None, ge=1, le=BAR_LIMIT, description="Keep the largest categories only."
    )
    other: bool | None = Field(
        default=None,
        description="With top, sum the rest into one Other category. By default, where the "
        "values add up.",
    )
    series_limit: int = Field(
        default=SERIES_COLOURS,
        ge=1,
        le=SERIES_LIMIT,
        description="The most series a split bar draws, the largest first.",
    )

    @model_validator(mode="after")
    def _check_top(self) -> BarWidget:
        if self.other is not None and self.top is None:
            raise ValueError("other gathers what top leaves out, so it needs top.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        if query.grain is not None:
            raise ValueError("A bar compares categories and takes no grain; use a line for time.")
        if not 1 <= len(query.dimensions) <= 2:
            raise ValueError(
                f"A bar compares the values of one dimension, split by a second at most; "
                f"this one has {len(query.dimensions)}."
            )
        split = len(query.dimensions) == 2
        if split and len(query.metrics) > 1:
            raise ValueError("A bar splits by a second dimension only when it plots one metric.")
        if "series_limit" in self.model_fields_set and not split:
            raise ValueError(
                "series_limit caps the bars a second dimension splits into, so the bar needs "
                "two dimensions."
            )
        if self.top is not None and query.limit is not None:
            raise ValueError("top keeps the largest categories, so leave query.limit out.")
        most = TABLE_LIMIT if split else BAR_LIMIT
        if query.limit is not None and query.limit > most:
            raise ValueError(f"A bar shows at most {most} bars; set limit to {most} or less.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError(
                "An SQL bar names its columns: columns: {x: <category>, y: [<value>]}."
            )
        if self.columns.series is not None and len(self.columns.y) > 1:
            raise ValueError("A bar splits by series only when it plots one y column.")
        if "series_limit" in self.model_fields_set and self.columns.series is None:
            raise ValueError(
                "series_limit caps the bars a series column splits into, so the bar needs "
                "columns.series."
            )


class ComboWidget(_ChartWidget, _Drillable):
    """Several measures on one x, each as bars, a line or an area, on one axis or two."""

    type: Literal["combo"]
    columns: ComboColumns | None = None
    measures: dict[str, ComboMeasure] = Field(
        default_factory=dict,
        max_length=10,
        description="How each metric or y column draws, by name, such as "
        "{margin: {type: line, axis: right}}.",
    )
    x_axis: LineXAxis | None = None
    y_axis: LineYAxis | None = Field(default=None, description="The left axis.")
    y2_axis: LineYAxis | None = Field(default=None, description="The right axis.")
    trend: Trend | None = None

    @model_validator(mode="after")
    def _check_measures(self) -> ComboWidget:
        measured = self._measured()
        unknown = [name for name in self.measures if name not in measured]
        if unknown:
            raise ValueError(
                f"measures names {unknown[0]!r}, which the widget does not measure; it "
                f"measures {', '.join(measured)}."
            )
        if self.y2_axis is not None and not any(m.axis == "right" for m in self.measures.values()):
            raise ValueError("y2_axis sets the right axis, and no measure is on it.")
        for name, axis in (("y_axis", self.y_axis), ("y2_axis", self.y2_axis)):
            if axis is not None and axis.scale == "log":
                raise ValueError(f"{name}: a combo chart's bars need zero, so it takes no log.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        if query.grain is not None:
            if query.dimensions:
                raise ValueError("A combo over time takes a grain and no dimensions.")
        elif len(query.dimensions) != 1:
            raise ValueError("A combo's x is a grain or exactly one dimension.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL combo names its columns: columns: {x: <x>, y: [<value>]}.")


def _one_value(kind: str, query: DashboardQuery) -> None:
    """A widget that shows a single number asks for just that."""
    if len(query.metrics) != 1:
        raise ValueError(f"A {kind} shows one metric; this one asks for {len(query.metrics)}.")
    if query.dimensions or query.grain is not None:
        raise ValueError(f"A {kind} shows one number, so it takes no dimensions or grain.")


class PieWidget(_GraphicWidget, _Drillable):
    """Shares of a whole, one slice per category."""

    type: Literal["pie"]
    columns: PieColumns | None = None
    donut: bool = Field(default=False, description="Leave the middle open.")
    total: bool = Field(default=False, description="Write the total in the middle of a donut.")
    top: int | None = Field(
        default=None,
        ge=1,
        le=SERIES_LIMIT,
        description=f"The slices drawn, the largest first; {SERIES_COLOURS} by default.",
    )
    other: bool | None = Field(
        default=None,
        description="Sum the rest into one Other slice. By default, where the values add up.",
    )
    sort: Literal["value_desc", "value_asc", "category_asc", "category_desc"] | None = Field(
        default=None, description="The order of the slices; by default the largest first."
    )
    color_rules: _ColorRules

    @model_validator(mode="after")
    def _centre(self) -> PieWidget:
        if self.total and not self.donut:
            raise ValueError("total is written in the hole of a donut, so it needs donut: true.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        if len(query.metrics) != 1 or len(query.dimensions) != 1 or query.grain is not None:
            raise ValueError("A pie shows one metric split by one dimension, with no grain.")
        if query.limit is not None:
            raise ValueError("top keeps the largest slices, so leave query.limit out.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL pie names its columns: columns: {label: ..., value: ...}.")


class ScatterWidget(_ChartWidget):
    """One point per row, or per value of a dimension, placed by two numbers."""

    type: Literal["scatter"]
    columns: ScatterColumns | None = None
    x_axis: ScatterXAxis | None = None
    y_axis: LineYAxis | None = None
    trend: Trend | None = None
    series_limit: int = Field(
        default=SERIES_COLOURS,
        ge=1,
        le=SERIES_LIMIT,
        description="The most series drawn, the largest by total y first.",
    )

    def _check_query(self, query: DashboardQuery) -> None:
        if len(query.metrics) not in (2, 3):
            raise ValueError(
                "A scatter's metrics are x, then y, then optionally the size of a point."
            )
        if len(query.dimensions) not in (1, 2) or query.grain is not None:
            raise ValueError(
                "A scatter draws a point per value of its first dimension, coloured by a "
                "second at most, with no grain."
            )

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL scatter names its columns: columns: {x: ..., y: ...}.")


class FunnelWidget(_GraphicWidget, _Drillable):
    """How many reach each stage of a process."""

    type: Literal["funnel"]
    columns: FunnelColumns | None = None
    percent_of: Literal["first", "previous"] = Field(
        default="first", description="What each stage's percentage is a share of."
    )
    orientation: Literal["vertical", "horizontal"] = Field(
        default="vertical", description="vertical narrows downwards, horizontal to the right."
    )
    color_rules: _ColorRules

    @model_validator(mode="after")
    def _named(self) -> FunnelWidget:
        if self.legend is not None:
            raise ValueError("A funnel names its stages on the chart, so it takes no legend.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        stages = len(query.metrics) > 1 and not query.dimensions
        split = len(query.metrics) == 1 and len(query.dimensions) == 1
        if query.grain is not None or not (stages or split):
            raise ValueError(
                "A funnel's stages are several metrics, or the values of one dimension with "
                "one metric."
            )
        if query.limit is not None and query.limit > BAR_LIMIT:
            raise ValueError(f"A funnel shows at most {BAR_LIMIT} stages.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL funnel names its columns: columns: {stage: ..., value: ...}.")


#: The names a waterfall's bars are coloured by.
_STEPS = ("increase", "decrease", "total")


class WaterfallWidget(_ChartWidget, _Drillable):
    """How a total is reached, one change after another."""

    type: Literal["waterfall"]
    columns: WaterfallColumns | None = None
    x_axis: BarXAxis | None = Field(default=None, description="The step axis.")
    y_axis: BarYAxis | None = Field(default=None, description="The value axis.")
    totals: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Steps whose value is a level rather than a change, such as an opening "
        "balance or a subtotal. Their bars start at zero.",
    )
    total: bool = Field(default=False, description="Add a last bar with the running total.")
    total_label: str = Field(default="Total", min_length=1, max_length=40)
    orientation: Literal["vertical", "horizontal"] = "vertical"

    @field_validator("totals", mode="before")
    @classmethod
    def _text(cls, value: object) -> object:
        return [str(v) for v in value] if isinstance(value, list) else value

    @model_validator(mode="after")
    def _whole(self) -> WaterfallWidget:
        if self.zoom is not None:
            raise ValueError("A waterfall shows every step, so it takes no zoom.")
        return self

    @model_validator(mode="after")
    def _colour_names(self) -> WaterfallWidget:
        unknown = [name for name in self.colors if name not in _STEPS]
        if unknown:
            raise ValueError(
                f"A waterfall colours increase, decrease and total; {unknown[0]!r} is none."
            )
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        by_time = query.grain is not None and not query.dimensions
        by_category = query.grain is None and len(query.dimensions) == 1
        if len(query.metrics) != 1 or not (by_time or by_category):
            raise ValueError("A waterfall shows one metric over a grain or one dimension.")
        if query.grain is None and query.limit is not None and query.limit > BAR_LIMIT:
            raise ValueError(f"A waterfall shows at most {BAR_LIMIT} steps.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL waterfall names its columns: columns: {x: ..., y: ...}.")


class GaugeWidget(_DataWidget):
    """One number on a scale."""

    type: Literal["gauge"]
    columns: GaugeColumns | None = None
    min: float = Field(default=0, description="Where the scale starts.")
    max: float = Field(description="Where the scale ends.")
    target: float | None = Field(default=None, description="A mark on the scale to reach.")
    bands: list[GaugeBand] = Field(
        default_factory=list, max_length=10, description="Coloured zones on the scale."
    )
    color: Colour | None = Field(default=None, description="The colour of the value's arc.")
    height: int | None = Field(default=None, ge=160, le=800, description="The plot's pixels.")

    @model_validator(mode="after")
    def _scale(self) -> GaugeWidget:
        if self.min >= self.max:
            raise ValueError(f"min ({self.min:g}) must be below max ({self.max:g}).")
        if self.target is not None and not self.min <= self.target <= self.max:
            raise ValueError("target sits on the scale, between min and max.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        _one_value("gauge", query)

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL gauge names its number: columns: {value: <column>}.")


class RadarWidget(_GraphicWidget, _Drillable):
    """Several measures, or several series, around one set of axes."""

    type: Literal["radar"]
    columns: RadarColumns | None = None
    max: float | None = Field(
        default=None, gt=0, description="Where every axis ends; by default the largest value."
    )
    axis_max: dict[str, float] = Field(
        default_factory=dict,
        max_length=24,
        description="Where one axis ends, by its name, when they measure different things.",
    )
    fill: bool = Field(default=True, description="Fill each shape lightly.")
    series_limit: int = Field(
        default=SERIES_COLOURS,
        ge=1,
        le=SERIES_LIMIT,
        description="The most series drawn, the largest first.",
    )

    _axis_keys = field_validator("axis_max", mode="before")(_text_keys)

    @model_validator(mode="after")
    def _every_axis(self) -> RadarWidget:
        if self.tooltip is not None and self.tooltip.columns:
            raise ValueError("A radar's tooltip lists every axis, so it takes no columns.")
        return self

    @model_validator(mode="after")
    def _positive(self) -> RadarWidget:
        if any(end <= 0 for end in self.axis_max.values()):
            raise ValueError("An axis starts at zero, so its axis_max is above 0.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        if query.grain is not None or not 1 <= len(query.dimensions) <= 2:
            raise ValueError(
                "A radar's axes are the values of one dimension, split into shapes by a "
                "second at most."
            )
        if len(query.dimensions) == 2 and len(query.metrics) > 1:
            raise ValueError("A radar splits by a second dimension only when it plots one metric.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL radar names its columns: columns: {axis: ..., y: [...]}.")
        if self.columns.series is not None and len(self.columns.y) > 1:
            raise ValueError("A radar splits by series only when it plots one y column.")


# ── Distributions, grids, hierarchies and flows ───────────────────────────────


class _PlotWidget(_DataWidget):
    """What a chart shaped from its rows takes. Each type adds only the keys it draws."""

    labels: Labels | None = Field(default=None, description="Write values on the chart.")
    tooltip: Tooltip | None = None
    height: int | None = Field(default=None, ge=160, le=800, description="The plot's pixels.")

    #: The keys of labels and tooltip this type reads; the rest would change nothing.
    label_keys: ClassVar[tuple[str, ...]] = ("show",)
    tooltip_keys: ClassVar[tuple[str, ...]] = ("mode",)

    @model_validator(mode="after")
    def _read_keys(self) -> _PlotWidget:
        for name, given, read in (
            ("labels", self.labels, self.label_keys),
            ("tooltip", self.tooltip, self.tooltip_keys),
        ):
            if given is None:
                continue
            if not read:
                raise ValueError(f"A {self.type} writes no values on it, so it takes no {name}.")
            if other := sorted(given.model_fields_set - set(read)):
                raise ValueError(
                    f"A {self.type}'s {name} takes {' and '.join(read)}, not {', '.join(other)}."
                )
        return self


_ReferenceLines = Annotated[list[ReferenceLine], Field(default_factory=list, max_length=10)]
_ReferenceBands = Annotated[list[ReferenceBand], Field(default_factory=list, max_length=5)]


def _fixed_lines(kind: str, lines: list, bands: list) -> None:
    """A line at a value of this chart's axes: a statistic of bins or boxes would not
    be a statistic of the values."""
    if any(line.stat is not None for line in lines):
        raise ValueError(f"A {kind}'s reference line takes a value, not a stat.")
    if any(o.axis == "y2" for o in (*lines, *bands)):
        raise ValueError("axis: y2 is the right axis of a combo chart.")


def _no_cell_lines(kind: str, x_axis: BarXAxis | None) -> None:
    """Boxes and cells draw no grid lines between their names."""
    if x_axis is not None and "grid" in x_axis.model_fields_set:
        raise ValueError(f"A {kind} draws no grid lines between names, so x_axis takes no grid.")


def _unlimited(kind: str, query: DashboardQuery, *, why: str) -> None:
    """A shaped chart reads every group, so a limit or an order would change what it says."""
    if query.limit is not None:
        raise ValueError(f"A {kind} {why}, so it takes no query.limit.")
    if query.order_by:
        raise ValueError(f"A {kind} {why}, so it takes no query.order_by.")


class HistogramWidget(_PlotWidget):
    """How often values of each size occur."""

    type: Literal["histogram"]
    columns: HistogramColumns | None = None
    bins: int | None = Field(
        default=None, ge=1, le=100, description="How many bins, from the smallest value."
    )
    bin_width: float | None = Field(
        default=None, gt=0, description="How wide each bin is, in place of bins."
    )
    cumulative: bool = Field(default=False, description="Each bar adds those before it.")
    percent: bool = Field(default=False, description="Draw shares of the values, not counts.")
    color: Colour | None = Field(default=None, description="The bars' colour.")
    color_rules: _ColorRules
    reference_lines: _ReferenceLines
    reference_bands: _ReferenceBands
    x_axis: HistogramXAxis | None = None
    y_axis: BarYAxis | None = Field(default=None, description="The count axis.")

    @model_validator(mode="after")
    def _binned(self) -> HistogramWidget:
        if self.bins is not None and self.bin_width is not None:
            raise ValueError("A histogram takes bins or bin_width, one of the two.")
        _fixed_lines("histogram", self.reference_lines, self.reference_bands)
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        if len(query.metrics) != 1 or len(query.dimensions) > 2:
            raise ValueError("A histogram counts the values of one metric.")
        if not query.dimensions and query.grain is None:
            raise ValueError(
                "A histogram needs something to take a value each of: a dimension such as "
                "the customer, or a grain."
            )
        _unlimited("histogram", query, why="counts every value")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL histogram names its column: columns: {value: <column>}.")


class BoxplotWidget(_PlotWidget):
    """The middle, spread and outliers of values, a box for each category."""

    type: Literal["boxplot"]
    label_keys: ClassVar[tuple[str, ...]] = ()
    columns: BoxplotColumns | None = None
    style: Literal["box", "violin"] = Field(
        default="box", description="violin also draws the outline of each spread."
    )
    outliers: bool = Field(
        default=True,
        description="Draw values past 1.5 times the box's height as dots. Without, the "
        "whiskers reach the smallest and largest values.",
    )
    sort: Literal["value_desc", "value_asc", "category_asc", "category_desc"] | None = Field(
        default=None, description="The order of the boxes, value by their medians."
    )
    orientation: Literal["vertical", "horizontal"] = "vertical"
    color: Colour | None = Field(default=None, description="Every box's colour.")
    colors: dict[str, Colour] = Field(
        default_factory=dict, max_length=MAX_COLOURS, description="A colour by category."
    )
    color_rules: _ColorRules
    reference_lines: _ReferenceLines
    reference_bands: _ReferenceBands
    x_axis: BarXAxis | None = Field(default=None, description="The category axis.")
    y_axis: LineYAxis | None = Field(default=None, description="The value axis.")

    _colour_keys = field_validator("colors", mode="before")(_text_keys)

    @model_validator(mode="after")
    def _lines(self) -> BoxplotWidget:
        _fixed_lines("boxplot", self.reference_lines, self.reference_bands)
        if any(o.axis == "x" for o in (*self.reference_lines, *self.reference_bands)):
            raise ValueError("A boxplot's reference lines and bands sit on its value axis, y.")
        _no_cell_lines("boxplot", self.x_axis)
        return self

    def _one_box(self, category: bool) -> None:
        if not category and (self.colors or self.sort or self.x_axis):
            raise ValueError("One box has no categories, so it takes no colors, sort or x_axis.")

    def _check_query(self, query: DashboardQuery) -> None:
        dimensions = len(query.dimensions)
        allowed = dimensions <= 1 if query.grain is not None else 1 <= dimensions <= 2
        if len(query.metrics) != 1 or not allowed:
            raise ValueError(
                "A boxplot takes one metric, and something to take a value each of: a "
                "grain, or the last dimension. A dimension before it makes a box per value."
            )
        _unlimited("boxplot", query, why="summarises every value")
        self._one_box(dimensions > (0 if query.grain is not None else 1))

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL boxplot names its columns: columns: {value: ...}.")
        self._one_box(self.columns.category is not None)


class HeatmapWidget(_PlotWidget):
    """A value in each cell of a grid, or each day of a calendar, as a colour."""

    type: Literal["heatmap"]
    tooltip_keys: ClassVar[tuple[str, ...]] = ("mode", "columns")
    columns: HeatmapColumns | None = None
    layout: Literal["grid", "calendar"] = Field(
        default="grid", description="calendar lays days out in weeks and months."
    )
    color_scale: ColorScale | None = None
    color_rules: _ColorRules
    x_axis: BarXAxis | None = None
    y_axis: TitledAxis | None = None

    @model_validator(mode="after")
    def _layout(self) -> HeatmapWidget:
        _no_cell_lines("heatmap", self.x_axis)
        if self.layout == "calendar":
            if self.x_axis is not None or self.y_axis is not None:
                raise ValueError("A calendar names its own days, so it takes no x_axis or y_axis.")
            if self.columns is not None and self.columns.y is not None:
                raise ValueError("A calendar takes columns: {x: <date>, value: ...}, with no y.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        if self.layout == "calendar":
            good = query.grain == "day" and not query.dimensions
            expected = "A calendar heatmap takes one metric over grain: day, with no dimensions."
        else:
            good = len(query.dimensions) == (1 if query.grain is not None else 2)
            expected = (
                "A heatmap takes one metric over two dimensions, or over a grain and one dimension."
            )
        if len(query.metrics) != 1 or not good:
            raise ValueError(expected)
        if query.limit is not None:
            raise ValueError("A heatmap draws every cell, so it takes no query.limit.")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL heatmap names its columns: columns: {x, y, value}.")
        if self.layout == "grid" and self.columns.y is None:
            raise ValueError("A grid heatmap needs columns.y, the column down.")


class _HierarchyWidget(_PlotWidget):
    """Parts within parts, each as large as its value."""

    label_keys: ClassVar[tuple[str, ...]] = ("show", "content")

    columns: HierarchyColumns | None = None
    colors: dict[str, Colour] = Field(
        default_factory=dict,
        max_length=MAX_COLOURS,
        description="A colour by name, for a part of the outermost level.",
    )
    palette: Palette | None = None
    color_scale: ColorScale | None = Field(
        default=None, description="Colour by value, in place of a colour per outermost part."
    )
    color_rules: _ColorRules

    _colour_keys = field_validator("colors", mode="before")(_text_keys)

    @model_validator(mode="after")
    def _one_colouring(self) -> _HierarchyWidget:
        if self.color_scale is not None and (self.colors or self.palette):
            raise ValueError("color_scale colours by value, so it takes no colors or palette.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        if len(query.metrics) != 1 or not 1 <= len(query.dimensions) <= 3 or query.grain:
            raise ValueError(
                f"A {self.type} takes one metric over 1 to 3 dimensions, the outermost first."
            )
        _unlimited(self.type, query, why="shows the whole")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError(
                f"An SQL {self.type} names its columns: columns: {{levels: [...], value: ...}}."
            )


class TreemapWidget(_HierarchyWidget):
    """Nested rectangles, each as large as its share."""

    type: Literal["treemap"]


class SunburstWidget(_HierarchyWidget):
    """Nested rings, the outermost level in the middle."""

    type: Literal["sunburst"]


class SankeyWidget(_PlotWidget):
    """How much flows from each thing to the next."""

    type: Literal["sankey"]
    columns: SankeyColumns | None = None
    colors: dict[str, Colour] = Field(
        default_factory=dict, max_length=MAX_COLOURS, description="A colour by node name."
    )
    palette: Palette | None = None
    orientation: Literal["horizontal", "vertical"] = Field(
        default="horizontal", description="Which way the flows run."
    )
    align: Literal["justify", "left", "right"] = Field(
        default="justify", description="Where nodes that start or end nothing sit."
    )
    link_color: Literal["source", "target", "gradient"] = Field(
        default="gradient", description="Which end's colour a flow takes."
    )

    _colour_keys = field_validator("colors", mode="before")(_text_keys)

    def _check_query(self, query: DashboardQuery) -> None:
        if len(query.metrics) != 1 or not 2 <= len(query.dimensions) <= 4 or query.grain:
            raise ValueError("A sankey takes one metric over 2 to 4 dimensions, in order.")
        _unlimited("sankey", query, why="adds up every flow")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL sankey names its columns: columns: {source, target, value}.")


def _grouped(query: DashboardQuery) -> list[str]:
    """The result's group columns: its dimensions, then its grain."""
    names = [d.rsplit(".", 1)[-1] for d in query.dimensions]
    return names + ([query.grain] if query.grain is not None else [])


class TableWidget(_DataWidget, _Drillable):
    """Rows as they come: dimensions first, then metrics."""

    type: Literal["table"]
    column_options: dict[str, ColumnOption] = Field(
        default_factory=dict,
        max_length=50,
        description="How columns show, by result column name.",
    )
    color_rules: _ColorRules
    totals: Totals | None = Field(
        default=None,
        description="A row of totals: true on a query widget, or on an SQL widget how each "
        "column adds up, such as {revenue: sum}.",
    )
    page_size: int | None = Field(
        default=None,
        ge=10,
        le=TABLE_LIMIT,
        description="Rows to a page. Left out, the table scrolls, and one holding more than "
        "1,000 rows pages by 1,000.",
    )

    def _check_query(self, query: DashboardQuery) -> None:
        if query.limit is not None and query.limit > TABLE_LIMIT:
            raise ValueError(
                f"A table shows at most {TABLE_LIMIT} rows; set limit to {TABLE_LIMIT} or less."
            )
        if isinstance(self.totals, dict):
            raise ValueError("A query table's totals follow its metrics: write totals: true.")
        columns = [*_grouped(query), *query.metrics]
        named = [*self.column_options, *(rule.when.column for rule in self.color_rules)]
        unknown = [name for name in named if name not in columns]
        if unknown:
            raise ValueError(
                f"{unknown[0]} is not a column of this query; it has {', '.join(columns)}."
            )

    def _check_sql(self) -> None:
        if self.totals is True:
            raise ValueError("An SQL table says how each column adds up: totals: {revenue: sum}.")


class PivotWidget(_DataWidget):
    """Metrics in a grid: rows down, the values of one or two columns across."""

    type: Literal["pivot"]
    columns: PivotColumns | None = None
    across: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=2,
        description="On a query widget, the dimensions, or the grain, whose values head the "
        "columns. The rest label the rows.",
    )
    row_totals: bool = Field(default=False, description="End each row with its total.")
    column_totals: bool = Field(default=False, description="Add a row of each column's total.")
    subtotals: bool = Field(
        default=False,
        description="Total each group of rows, which takes two or more row columns.",
    )
    color_scale: ColorScale | None = Field(
        default=None, description="Shade each cell by its value."
    )
    color_rules: _ColorRules

    def layout(self) -> tuple[list[str], list[str], list[str]]:
        """The row columns, the columns across and the value columns."""
        if self.columns is not None:
            return self.columns.rows, self.columns.across, list(self.columns.values)
        across = self.across or []
        rows = [name for name in _grouped(self.query) if name not in across]
        return rows, across, list(self.query.metrics)

    @model_validator(mode="after")
    def _check_layout(self) -> PivotWidget:
        if self.query is None and self.across is not None:
            raise ValueError("across is for query widgets; an SQL pivot names columns.across.")
        rows, _, values = self.layout()
        if self.subtotals and len(rows) < 2:
            raise ValueError("Subtotals total groups of rows, so they need two row columns.")
        unknown = [r.when.column for r in self.color_rules if r.when.column not in values]
        if unknown:
            raise ValueError(f"A pivot's colour rule tests a value column: {', '.join(values)}.")
        return self

    def _check_query(self, query: DashboardQuery) -> None:
        grouped = _grouped(query)
        across = self.across or []
        if not across:
            raise ValueError("A pivot says which columns run across: across: [month].")
        unknown = [name for name in across if name not in grouped]
        if unknown:
            raise ValueError(
                f"across names {unknown[0]}, which is not a dimension or the grain of the query."
            )
        if len(set(across)) < len(across) or not 1 <= len(grouped) - len(across) <= 4:
            raise ValueError(
                "A pivot takes one or two columns across and one to four down, from the "
                "query's dimensions and grain."
            )
        _unlimited("pivot", query, why="adds up every group")

    def _check_sql(self) -> None:
        if self.columns is None:
            raise ValueError("An SQL pivot names its columns: columns: {rows, across, values}.")


# Links may leave the dashboard only over https, or stay inside DuckHaven.
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_IMAGE = re.compile(r"!\[")
_AUTOLINK = re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]*:[^>\s]*)>")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")
_INLINE_LINK = re.compile(r"\]\(\s*<?([^)\s>]*)")
_REFERENCE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)", re.MULTILINE)
_BARE = re.compile(r"(?<![\w(<])(?:http://|www\.)\S+", re.IGNORECASE)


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


DataWidget = (
    KpiWidget
    | LineWidget
    | AreaWidget
    | BarWidget
    | ComboWidget
    | ScatterWidget
    | PieWidget
    | FunnelWidget
    | WaterfallWidget
    | GaugeWidget
    | RadarWidget
    | HistogramWidget
    | BoxplotWidget
    | HeatmapWidget
    | TreemapWidget
    | SunburstWidget
    | SankeyWidget
    | TableWidget
    | PivotWidget
)
Widget = Annotated[DataWidget | TextWidget, Field(discriminator="type")]
#: The widgets that draw series, points or slices.
GraphicWidget = (
    LineWidget
    | AreaWidget
    | BarWidget
    | ComboWidget
    | ScatterWidget
    | PieWidget
    | FunnelWidget
    | WaterfallWidget
    | RadarWidget
)
#: The widgets whose rows are counted, summarised or linked before they are drawn.
ShapedWidget = (
    HistogramWidget | BoxplotWidget | HeatmapWidget | TreemapWidget | SunburstWidget | SankeyWidget
)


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
