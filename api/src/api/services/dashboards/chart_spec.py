"""What a widget draws, described without naming a chart library.

The web app draws with ECharts, the assistant describes a chart in words, and a
later renderer could draw images; all of them read this spec. The encoding is
decided once, here, from the widget's type, the shape of its query and the
options its file sets.

How numbers look comes from the metric in the semantic layer (format, unit,
currency, polarity), so revenue reads the same on every dashboard. An SQL
widget's columns have no metric, so its file's formats say how they read. Series keys,
their colour slots and their styles depend on the rows a run returns, so they
are filled in when the widget runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, Field

from api.services.dashboards.spec import (
    BAR_LIMIT,
    LINE_LIMIT,
    SERIES_COLOURS,
    TABLE_LIMIT,
    Annotation,
    AreaWidget,
    BarWidget,
    ChartWidget,
    ColorRule,
    Colour,
    ColumnFormat,
    ComboMeasure,
    ComboWidget,
    DashboardStyle,
    DataWidget,
    EndLabel,
    KpiWidget,
    Labels,
    Legend,
    LineWidget,
    PointMarker,
    ReferenceBand,
    ReferenceLine,
    Tooltip,
    Trend,
)
from api.services.semantic.model import Metric

#: Categorical colour slots. A ninth series has no colour of its own.
MAX_SERIES = SERIES_COLOURS
#: Only quantities that add up can be stacked into a meaningful total.
STACKABLE = frozenset({"sum", "count"})


class Axis(BaseModel):
    field: str
    kind: Literal["time", "number", "category"] = Field(
        description="time: oldest first. number: smallest first, drawn to scale. category: "
        "the query's order. An SQL line's kind follows its x column's type."
    )
    grain: str | None = None
    title: str | None = None
    tick_interval: float | None = Field(
        default=None, description="The step between ticks, on a number axis only."
    )
    rotate: int | None = None
    grid: bool = False
    date_format: str | None = None
    partial: list[str] = Field(
        default_factory=list,
        description="Time values whose period the window holds only in part, filled when the "
        "widget runs.",
    )


class Measure(BaseModel):
    field: str
    label: str
    format: str | None = None
    unit: str | None = None
    currency: str | None = None
    polarity: str | None = None
    decimals: int | None = Field(default=None, description="Digits after the point, when fixed.")
    style: Literal["units", "clock"] | None = Field(
        default=None, description="How a duration reads: 1m 21s, or 1:21.346 as a clock."
    )
    mark: Literal["bar", "line", "area"] | None = Field(
        default=None, description="How a combo chart draws this measure."
    )
    axis: Literal["left", "right"] | None = Field(
        default=None, description="The combo axis it reads against; left when unset."
    )
    dash: Literal["solid", "dotted"] | None = None
    curve: Literal["linear", "smooth", "step"] | None = None


class ValueAxis(BaseModel):
    """An axis values are read against: a line's y, or a bar's length."""

    title: str | None = None
    tick_interval: float | None = None
    min: float | None = Field(default=None, description="Pinned start; otherwise fitted.")
    max: float | None = Field(default=None, description="Pinned end; otherwise fitted.")
    scale: Literal["linear", "log"] = "linear"
    grid: bool = True


class Series(BaseModel):
    field: str
    keys: list[str] = Field(default_factory=list, description="Filled when the widget runs.")


class SeriesStyle(BaseModel):
    color: Colour | None = Field(
        default=None,
        description="#rrggbb, drawn as given, lifted to be seen on the dark theme; or a "
        "colour for each theme.",
    )
    dash: Literal["solid", "dotted"] | None = None


class PointLayer(BaseModel):
    type: Literal["point"] = "point"
    when: str = Field(description="The BOOLEAN column marking a point where it is true.")
    label: str
    size: str | None = Field(default=None, description="A number column the mark's size follows.")
    tooltip: list[str] = Field(default_factory=list)


class EndLabels(BaseModel):
    type: Literal["end"] = "end"
    label: str = Field(description="The column naming each series at its last point.")


class ChartFacet(BaseModel):
    field: str
    per_row: int = 3
    keys: list[str] = Field(
        default_factory=list,
        description="Filled when the widget runs: a panel per key, in name order, a missing "
        "value last.",
    )


class Top(BaseModel):
    n: int
    other: bool = Field(description="The rest are summed into one Other category.")


class Limits(BaseModel):
    rows: int | None = Field(description="Rows the widget reads; None leaves it to the compiler.")
    series: int = MAX_SERIES


class ChartSpec(BaseModel):
    type: Literal["kpi", "line", "area", "bar", "combo", "table"]
    x: Axis | None = None
    y: list[Measure]
    series: Series | None = None
    stack: bool = False
    percent: bool = Field(default=False, description="Stacks show shares of each x.")
    orientation: Literal["vertical", "horizontal"] | None = None
    colors: dict[str, int] = Field(
        default_factory=dict,
        description="Series key to colour slot, filled when the widget runs. A key with a "
        "colour of its own in styles, or past the palette, has none.",
    )
    styles: dict[str, SeriesStyle] = Field(
        default_factory=dict,
        description="Series key to the colour and line style its rows give, filled when the "
        "widget runs.",
    )
    markers: list[PointLayer | EndLabels] = Field(
        default_factory=list,
        description="Marked points and end labels, read from result columns. A layer whose "
        "columns the result lacks is left out when the widget runs.",
    )
    y_axis: ValueAxis | None = None
    y2_axis: ValueAxis | None = None
    facet: ChartFacet | None = None
    palette: list[Colour] | None = Field(
        default=None, description="The colours slots name, in place of the built-in eight."
    )
    points: dict[str, SeriesStyle] = Field(
        default_factory=dict,
        description="A single bar series' categories that have a colour of their own, filled "
        "when the widget runs.",
    )
    color_rules: list[ColorRule] = Field(default_factory=list)
    legend: Legend | None = None
    labels: Labels | None = None
    tooltip: Tooltip | None = None
    reference_lines: list[ReferenceLine] = Field(default_factory=list)
    reference_bands: list[ReferenceBand] = Field(default_factory=list)
    annotations: list[Annotation] = Field(default_factory=list)
    trend: Trend | None = None
    curve: Literal["linear", "smooth", "step"] = "linear"
    show_points: bool = False
    missing: Literal["gap", "zero", "connect"] = "gap"
    opacity: float | None = None
    height: int | None = None
    zoom: bool | None = None
    top: Top | None = None
    sort: Literal["value_desc", "value_asc", "category_asc", "category_desc"] | None = None
    limits: Limits
    #: The dashboard's colours by name, which the run applies to what it draws.
    defaults: dict[str, Colour] = Field(default_factory=dict, exclude=True)


def chart_spec(
    widget: DataWidget,
    metrics: Mapping[str, Metric] | None = None,
    style: DashboardStyle | None = None,
) -> ChartSpec:
    """The chart for ``widget``. ``metrics`` are its query's metric definitions, and
    ``style`` its dashboard's colours."""
    if widget.query is not None:
        chart = _from_query(widget, metrics or {})
    else:
        chart = _from_columns(widget)
    if isinstance(widget, ChartWidget):
        _options(chart, widget)
        if style is not None:
            chart.palette = chart.palette or style.palette
            chart.defaults = dict(style.colors)
    return chart


def _options(chart: ChartSpec, widget: ChartWidget) -> None:
    """Carry over what the file says about how the chart draws."""
    chart.palette = widget.palette
    for name in (
        "color_rules",
        "legend",
        "labels",
        "tooltip",
        "reference_lines",
        "reference_bands",
        "annotations",
        "height",
        "zoom",
    ):
        setattr(chart, name, getattr(widget, name))
    x_axis = getattr(widget, "x_axis", None)
    if x_axis is not None and chart.x is not None:
        chart.x.title = x_axis.title
        chart.x.tick_interval = getattr(x_axis, "tick_interval", None)
        chart.x.rotate = x_axis.rotate
        chart.x.grid = x_axis.grid
        chart.x.date_format = x_axis.date_format
    for name in ("y_axis", "y2_axis"):
        axis = getattr(widget, name, None)
        if axis is not None:
            setattr(chart, name, ValueAxis(**axis.model_dump()))
    if isinstance(widget, LineWidget | AreaWidget):
        chart.curve = widget.curve
        chart.show_points = widget.points
        chart.missing = widget.missing
    if isinstance(widget, LineWidget | AreaWidget | ComboWidget):
        chart.trend = widget.trend
    if isinstance(widget, AreaWidget):
        chart.opacity = widget.opacity
    if isinstance(widget, ComboWidget):
        for i, measure in enumerate(chart.y):
            how = widget.measures.get(measure.field) or ComboMeasure()
            measure.mark = how.type or ("bar" if i == 0 else "line")
            measure.axis = how.axis
            measure.dash = how.dash
            measure.curve = how.curve
    if isinstance(widget, BarWidget):
        chart.sort = widget.sort
        if widget.orientation != "auto":
            chart.orientation = widget.orientation
        elif widget.sort is not None:
            chart.orientation = "vertical" if widget.sort.startswith("category") else "horizontal"


def _stacking(chart: ChartSpec, stack: str | None, adds_up: bool) -> None:
    """Stacked as the file says, or where the series add up to a total."""
    if stack is None:
        chart.stack = adds_up
    else:
        chart.stack = stack != "none"
        chart.percent = stack == "percent"


def _adds_up(names: list[str], metrics: Mapping[str, Metric]) -> bool:
    """Parts of one total: additive, and in one format and unit, so that a stack's
    height means something."""
    defined = [metrics.get(name) for name in names]
    return (
        bool(defined)
        and all(m is not None and m.agg in STACKABLE for m in defined)
        and len({(m.format, m.unit, m.currency) for m in defined}) == 1
    )


def _marker(marker: PointMarker | EndLabel) -> PointLayer | EndLabels:
    if isinstance(marker, EndLabel):
        return EndLabels(label=marker.label)
    return PointLayer(
        when=marker.when,
        label=marker.label or marker.when,
        size=marker.size,
        tooltip=list(marker.tooltip),
    )


def _field(dimension: str) -> str:
    # The compiler names a dimension's column by its bare name.
    return dimension.rsplit(".", 1)[-1]


def _measure(name: str, metric: Metric | None, override: ColumnFormat | None = None) -> Measure:
    """A metric's column, reading as the metric says unless the widget's formats do."""
    if override is not None:
        measure = _column(name, override)
        if metric is not None:
            measure.label = override.label or metric.label
            measure.polarity = metric.polarity
            if override.format is None:
                measure.format = metric.format
                measure.unit = override.unit or metric.unit
                measure.currency = metric.currency
        return measure
    if metric is None:
        return Measure(field=name, label=name)
    return Measure(
        field=name,
        label=metric.label,
        format=metric.format,
        unit=metric.unit,
        currency=metric.currency,
        polarity=metric.polarity,
    )


def _from_query(widget: DataWidget, metrics: Mapping[str, Metric]) -> ChartSpec:
    query = widget.query
    y = [_measure(name, metrics.get(name), widget.formats.get(name)) for name in query.metrics]

    if isinstance(widget, KpiWidget):
        return ChartSpec(type="kpi", y=y, limits=Limits(rows=1))

    if isinstance(widget, LineWidget | AreaWidget):
        facet = widget.facet
        split = [
            d
            for d in query.dimensions
            if facet is None or facet.by not in (d, d.rsplit(".", 1)[-1])
        ]
        chart = ChartSpec(
            type=widget.type,
            x=Axis(field=query.grain, kind="time", grain=query.grain),
            y=y,
            series=Series(field=_field(split[0])) if split else None,
            facet=ChartFacet(field=_field(facet.by), per_row=facet.per_row) if facet else None,
            limits=Limits(rows=query.limit or LINE_LIMIT, series=widget.series_limit),
        )
        if isinstance(widget, AreaWidget):
            several = bool(split) or len(y) > 1
            _stacking(chart, widget.stack, several and _adds_up(query.metrics, metrics))
        return chart

    if isinstance(widget, BarWidget):
        category = _field(query.dimensions[0])
        split = query.dimensions[1:]
        # Ranked bars read best horizontal, largest first. A bar ordered by its own
        # category keeps that order, left to right.
        first = query.order_by[0].field if query.order_by else None
        natural = first in (category, query.dimensions[0])
        adds_up = _adds_up(query.metrics, metrics)
        other = widget.other if widget.other is not None else adds_up
        chart = ChartSpec(
            type="bar",
            x=Axis(field=category, kind="category"),
            y=y,
            series=Series(field=_field(split[0])) if split else None,
            orientation="vertical" if natural else "horizontal",
            top=Top(n=widget.top, other=other) if widget.top else None,
            limits=Limits(
                rows=query.limit or (TABLE_LIMIT if split or widget.top else BAR_LIMIT),
                series=widget.series_limit,
            ),
        )
        _stacking(chart, widget.stack, (bool(split) or len(y) > 1) and adds_up)
        return chart

    if isinstance(widget, ComboWidget):
        if query.grain is not None:
            x = Axis(field=query.grain, kind="time", grain=query.grain)
            limit = query.limit or LINE_LIMIT
        else:
            x = Axis(field=_field(query.dimensions[0]), kind="category")
            limit = query.limit or BAR_LIMIT
        return ChartSpec(type="combo", x=x, y=y, limits=Limits(rows=limit))

    return ChartSpec(type="table", y=y, limits=Limits(rows=query.limit or TABLE_LIMIT))


def _column(name: str, fmt: ColumnFormat | None) -> Measure:
    if fmt is None:
        return Measure(field=name, label=name)
    return Measure(
        field=name,
        label=fmt.label or name,
        format=fmt.format,
        unit=fmt.unit,
        currency=fmt.currency,
        decimals=fmt.decimals,
        style=fmt.style,
    )


def _from_columns(widget: DataWidget) -> ChartSpec:
    columns = getattr(widget, "columns", None)
    formats = widget.formats
    if isinstance(widget, KpiWidget):
        return ChartSpec(
            type="kpi",
            y=[_column(columns.value, formats.get(columns.value))],
            limits=Limits(rows=1),
        )
    if not isinstance(widget, ChartWidget):
        return ChartSpec(type="table", y=[], limits=Limits(rows=TABLE_LIMIT))

    y = [_column(name, formats.get(name)) for name in columns.y]
    if isinstance(widget, ComboWidget):
        return ChartSpec(
            type="combo", x=Axis(field=columns.x, kind="time"), y=y, limits=Limits(rows=LINE_LIMIT)
        )
    series = Series(field=columns.series) if columns.series else None
    if isinstance(widget, BarWidget):
        chart = ChartSpec(
            type="bar",
            x=Axis(field=columns.x, kind="category"),
            y=y,
            series=series,
            orientation="horizontal",
            top=Top(n=widget.top, other=bool(widget.other)) if widget.top else None,
            limits=Limits(
                rows=TABLE_LIMIT if series or widget.top else BAR_LIMIT,
                series=widget.series_limit,
            ),
        )
        _stacking(chart, widget.stack, series is not None)
        return chart
    chart = ChartSpec(
        type=widget.type,
        x=Axis(field=columns.x, kind="time"),
        y=y,
        series=series,
        markers=[_marker(m) for m in widget.markers],
        facet=(
            ChartFacet(field=widget.facet.by, per_row=widget.facet.per_row)
            if widget.facet
            else None
        ),
        limits=Limits(rows=LINE_LIMIT, series=widget.series_limit),
    )
    if isinstance(widget, AreaWidget):
        _stacking(chart, widget.stack, series is not None)
    return chart
