"""What a widget draws, described without naming a chart library.

The web app draws with Recharts, the assistant describes a chart in words, and a
later renderer could draw images; all of them read this spec. The encoding is
decided once, here, from the widget's type and the shape of its query. The one
styling a file can ask for is an SQL line's series colour and line style, which
its rows give in result columns.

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
    BarWidget,
    ColumnFormat,
    DataWidget,
    EndLabel,
    KpiWidget,
    LineWidget,
    PointMarker,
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


class ValueAxis(BaseModel):
    """The axis values are read against: a line's y, or a bar's length."""

    title: str | None = None
    tick_interval: float | None = None
    min: float | None = Field(default=None, description="Pinned start; otherwise fitted.")
    max: float | None = Field(default=None, description="Pinned end; otherwise fitted.")


class Series(BaseModel):
    field: str
    keys: list[str] = Field(default_factory=list, description="Filled when the widget runs.")


class SeriesStyle(BaseModel):
    color: str | None = Field(default=None, description="#rrggbb, drawn as given.")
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


class Limits(BaseModel):
    rows: int | None = Field(description="Rows the widget reads; None leaves it to the compiler.")
    series: int = MAX_SERIES


class ChartSpec(BaseModel):
    type: Literal["kpi", "line", "bar", "table"]
    x: Axis | None = None
    y: list[Measure]
    series: Series | None = None
    stack: bool = False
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
    facet: ChartFacet | None = None
    limits: Limits


def chart_spec(widget: DataWidget, metrics: Mapping[str, Metric] | None = None) -> ChartSpec:
    """The chart for ``widget``. ``metrics`` are its query's metric definitions."""
    if widget.query is not None:
        chart = _from_query(widget, metrics or {})
    else:
        chart = _from_columns(widget)
    x_axis = getattr(widget, "x_axis", None)
    if x_axis is not None and chart.x is not None:
        chart.x.title = x_axis.title
        chart.x.tick_interval = getattr(x_axis, "tick_interval", None)
    y_axis = getattr(widget, "y_axis", None)
    if y_axis is not None:
        chart.y_axis = ValueAxis(**y_axis.model_dump())
    return chart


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


def _measure(name: str, metric: Metric | None) -> Measure:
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
    y = [_measure(name, metrics.get(name)) for name in query.metrics]

    if isinstance(widget, KpiWidget):
        return ChartSpec(type="kpi", y=y, limits=Limits(rows=1))

    if isinstance(widget, LineWidget):
        return ChartSpec(
            type="line",
            x=Axis(field=query.grain, kind="time", grain=query.grain),
            y=y,
            series=Series(field=_field(query.dimensions[0])) if query.dimensions else None,
            limits=Limits(rows=query.limit or LINE_LIMIT, series=widget.series_limit),
        )

    if isinstance(widget, BarWidget):
        category = _field(query.dimensions[0])
        defined = [metrics.get(name) for name in query.metrics]
        # Stacked only when the bars are parts of one total: additive, and in
        # one format and unit, so the stack's height means something.
        stack = (
            len(defined) > 1
            and all(m is not None and m.agg in STACKABLE for m in defined)
            and len({(m.format, m.unit, m.currency) for m in defined}) == 1
        )
        # Ranked bars read best horizontal, largest first. A bar ordered by its own
        # category keeps that order, left to right.
        first = query.order_by[0].field if query.order_by else None
        natural = first in (category, query.dimensions[0])
        return ChartSpec(
            type="bar",
            x=Axis(field=category, kind="category"),
            y=y,
            stack=stack,
            orientation="vertical" if natural else "horizontal",
            limits=Limits(rows=query.limit or BAR_LIMIT),
        )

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
    if isinstance(widget, LineWidget):
        return ChartSpec(
            type="line",
            x=Axis(field=columns.x, kind="time"),
            y=[_column(name, formats.get(name)) for name in columns.y],
            series=Series(field=columns.series) if columns.series else None,
            markers=[_marker(m) for m in widget.markers],
            facet=(
                ChartFacet(field=widget.facet.by, per_row=widget.facet.per_row)
                if widget.facet
                else None
            ),
            limits=Limits(rows=LINE_LIMIT, series=widget.series_limit),
        )
    if isinstance(widget, BarWidget):
        return ChartSpec(
            type="bar",
            x=Axis(field=columns.x, kind="category"),
            y=[_column(name, formats.get(name)) for name in columns.y],
            orientation="horizontal",
            limits=Limits(rows=BAR_LIMIT),
        )
    return ChartSpec(type="table", y=[], limits=Limits(rows=TABLE_LIMIT))
