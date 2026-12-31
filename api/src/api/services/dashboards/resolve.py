"""Turn a dashboard and the viewer's parameter values into what each widget runs.

Pure: no database and no clock. The caller passes ``today`` in the workspace's
time zone, and ``reachable(model, metric)``, the dimensions the semantic layer
says that metric can be sliced by. The same inputs always give the same queries,
which is what lets a run be cached, replayed and explained.

The rules, per widget:

- A **time_range parameter** applies where the widget's query says
  ``time_range: $name``, and nowhere else. A six-month trend can sit beside a
  month-to-date number.
- A **dimension parameter** filters every query widget over the same model, with
  no YAML, unless the widget lists it under ``ignore``, plots that dimension
  itself (a bar chart of regions keeps every bar when a region is picked), or
  holds a metric that cannot reach the dimension.
- An **SQL widget** takes exactly the parameters its ``params`` binds.

Each widget records which parameters it applied and which it did not, and why,
so the page can say "not filtered by region" rather than leave the viewer to
assume it was.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

from pydantic import ValidationError

from api.schemas.query import TypedParameter
from api.schemas.semantic import TimeRangeIn
from api.services.dashboards import drill
from api.services.dashboards.spec import (
    BAR_LIMIT,
    LINE_LIMIT,
    MAX_VALUE_LENGTH,
    MAX_VALUES,
    TABLE_LIMIT,
    TIME_PRESETS,
    AreaWidget,
    BarWidget,
    BooleanParameter,
    ComboWidget,
    DashboardSpec,
    DashboardTimeRange,
    DataWidget,
    DimensionParameter,
    FunnelWidget,
    HeatmapWidget,
    KpiWidget,
    LineWidget,
    PieWidget,
    RadarWidget,
    RangeParameter,
    ScatterWidget,
    SelectParameter,
    TableWidget,
    TextWidget,
    TimeRangeParameter,
    WaterfallWidget,
)
from api.services.semantic.compile import DimensionFilter, MetricQuery, OrderTerm
from api.services.semantic.errors import SemanticError
from api.services.semantic.timespec import TimeRange, compare_window
from api.services.semantic.timespec import resolve as resolve_window

#: Why a set dimension parameter did not filter a widget.
IGNORED = "ignored"  # the widget lists it under ignore
OWN_DIMENSION = "own_dimension"  # the widget plots that dimension itself
OTHER_MODEL = "other_model"  # the widget reads a different model
UNREACHABLE = "unreachable"  # a metric of the widget cannot reach the dimension
NOT_BOUND = "not_bound"  # an SQL widget whose params does not bind it
SQL_ONLY = "sql_only"  # a query widget, and a range or a switch only SQL can bind

Reachable = Callable[[str, str], Collection[str]]

#: A window a viewer picks by its dates, both of them in it.
_DATES = re.compile(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})")

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class ParameterError(ValueError):
    """A parameter value the viewer sent does not fit its parameter."""

    def __init__(self, name: str, message: str):
        self.name = name
        super().__init__(message)


@dataclass(frozen=True)
class Window:
    """A resolved window, half-open: ``end`` is the first day not included."""

    start: date
    end: date
    label: str

    @property
    def text(self) -> str:
        """How the page names it: "Last 30 days: 14 Oct – 12 Nov 2026"."""
        span = _span(self.start, self.end)
        return f"{self.label}: {span}" if self.label else span


@dataclass(frozen=True)
class ResolvedParameter:
    name: str
    type: str
    #: What the viewer chose, or the default: a preset name, a window, a value, or None.
    value: object
    window: Window | None = None
    #: The window as requested, before resolution, for a time_range parameter.
    requested: TimeRangeIn | None = None
    #: Whether it narrows what a widget shows. A range or a switch at its default
    #: is left unsaid, so a widget that cannot bind it raises no note.
    active: bool = False
    #: What became of the value on its way in, such as a range clamped to its ends.
    note: str | None = None
    #: A required select with no value yet: the view takes its first option, and
    #: what binds it waits for that.
    pending: bool = False


@dataclass(frozen=True)
class Skipped:
    parameter: str
    reason: str


@dataclass(frozen=True)
class CrossFilter:
    """Values chosen on a dimension that no parameter filters, such as by a click on
    a chart. It narrows the query widgets of its model, as a dimension parameter does."""

    model: str
    dimension: str
    values: tuple

    @property
    def name(self) -> str:
        """What a widget's scope calls it; no parameter's name holds a dot."""
        return f"x.{self.model}.{self.dimension}"


@dataclass(frozen=True)
class ResolvedWidget:
    id: str
    #: Set for a query widget: the request to compile against ``model``.
    query: MetricQuery | None = None
    model: str | None = None
    #: A kpi's history, for its sparkline.
    spark: MetricQuery | None = None
    #: Set for an SQL widget: the statement and its placeholder values.
    sql: str | None = None
    sql_params: Mapping[str, object] | None = None
    window: Window | None = None
    compare: Window | None = None
    applied: tuple[str, ...] = ()
    skipped: tuple[Skipped, ...] = ()
    #: The widget cannot run with these values; the rest of the dashboard can.
    error: str | None = None
    #: A drilled widget as it now reads, and the steps that took it there.
    drilled: DataWidget | None = None
    trail: tuple[drill.Crumb, ...] = ()


@dataclass(frozen=True)
class Resolved:
    today: date
    parameters: dict[str, ResolvedParameter]
    #: Every widget that runs a query, by id. Text widgets run nothing.
    widgets: dict[str, ResolvedWidget]


def resolve(
    spec: DashboardSpec,
    values: Mapping[str, object],
    *,
    today: date,
    reachable: Reachable,
    compare: str | None = None,
    filters: Sequence[CrossFilter] = (),
    drills: Mapping[str, Sequence[drill.DrillStep]] | None = None,
    grains: drill.Grains = lambda model, metrics: (),
    records: Mapping[str, Mapping[str, object]] | None = None,
) -> Resolved:
    """Resolve every data widget of ``spec`` for one view.

    ``compare``, when set, is the comparison every number (kpi) widget makes in
    place of the one its file sets. ``drills`` breaks widgets down further, by
    id, and ``grains`` says which time grains a model offers for some metrics.
    ``records`` asks for the rows behind one mark of a widget instead of what it
    draws: the mark's value by result column, by widget id."""
    unknown = sorted(set(values) - set(spec.parameters))
    if unknown:
        raise ParameterError(
            unknown[0],
            f"This dashboard has no parameter {unknown[0]!r}; "
            f"it has {', '.join(sorted(spec.parameters)) or 'none'}.",
        )
    parameters = {
        name: _parameter(name, param, values.get(name, _DEFAULT), today)
        for name, param in spec.parameters.items()
    }
    widgets = {}
    for _, widget in spec.widgets():
        if isinstance(widget, TextWidget):
            continue
        mark = (records or {}).get(widget.id)
        through = widget.drill_through
        if widget.query is not None:
            drilled = drill.apply(widget, (drills or {}).get(widget.id, ()), reachable, grains)
            if mark is not None:
                drilled = drill.picked(drilled, mark)
                if through is not None and not through.records:
                    drilled = replace(drilled, error=NO_RECORDS)
            resolved = _query_widget(spec, drilled, parameters, today, reachable, compare, filters)
        elif mark is not None:
            resolved = _sql_records(spec, widget, parameters, mark)
        else:
            resolved = _sql_widget(spec, widget, parameters)
        widgets[widget.id] = resolved
    return Resolved(today=today, parameters=parameters, widgets=widgets)


_DEFAULT = object()

NO_RECORDS = "This widget has no records to read."


def _parameter(name: str, param, value: object, today: date) -> ResolvedParameter:
    if isinstance(param, DimensionParameter | SelectParameter):
        if value is _DEFAULT:
            value = param.default
        if param.multiple:
            value = _values(name, param, value)
        elif isinstance(value, list | dict):
            raise ParameterError(name, f"{name!r} holds one {_value_of(param)}.")
        pending = isinstance(param, SelectParameter) and param.required and value is None
        return ResolvedParameter(
            name=name,
            type=param.type,
            value=value,
            # Pending, it will hold a value by the time the widgets that bind it run.
            active=value is not None or pending,
            pending=pending,
        )
    if isinstance(param, RangeParameter):
        return _range(name, param, value)
    if isinstance(param, BooleanParameter):
        if value is _DEFAULT:
            value = param.default
        if value is None:
            value = False
        if not isinstance(value, bool):
            raise ParameterError(name, f"{name!r} is true or false, not {value!r}.")
        return ResolvedParameter(
            name=name, type=param.type, value=value, active=value != param.default
        )

    if value is _DEFAULT:
        value = param.default
    if value is None:
        return ResolvedParameter(name=name, type=param.type, value=None)
    if isinstance(value, str) and (days := _DATES.fullmatch(value)):
        window_in = _between(name, *days.groups())
    elif isinstance(value, str):
        if value not in TIME_PRESETS:
            raise ParameterError(
                name,
                f"{value!r} is not a window; use one of {', '.join(TIME_PRESETS)}, or two "
                "dates such as 2026-01-01..2026-01-31.",
            )
        window_in = TIME_PRESETS[value]
    elif isinstance(value, TimeRangeIn):
        window_in = value
    else:
        try:
            window_in = DashboardTimeRange.model_validate(value)
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"].removeprefix("Value error, ")
            raise ParameterError(name, f"{name!r} is not a valid window: {reason}") from exc
    return ResolvedParameter(
        name=name,
        type=param.type,
        value=value,
        window=_window(window_in, today),
        requested=window_in,
        active=True,
    )


def _between(name: str, first: str, last: str) -> TimeRangeIn:
    """The window holding the days from ``first`` to ``last``."""
    try:
        start, end = date.fromisoformat(first), date.fromisoformat(last) + timedelta(days=1)
    except (ValueError, OverflowError) as exc:
        raise ParameterError(name, f"{first}..{last} is not two dates.") from exc
    if end <= start:
        raise ParameterError(name, f"{first}..{last} runs backwards.")
    return TimeRangeIn(kind="absolute", start=start, end=end)


def _range(name: str, param: RangeParameter, value: object) -> ResolvedParameter:
    """A range's two ends, inside the file's min and max. A whole-number range keeps
    whole numbers: an end between two is moved inward, since both ends are inclusive."""
    default = tuple(param.default or (param.min, param.max))
    if value is _DEFAULT:
        lo, hi = default
    elif value is None:
        lo, hi = param.min, param.max
    else:
        if not (
            isinstance(value, list)
            and len(value) == 2
            and all(isinstance(v, int | float) and not isinstance(v, bool) for v in value)
        ):
            raise ParameterError(name, f"{name!r} is a range: two numbers, [low, high].")
        lo, hi = value
        if lo > hi:
            raise ParameterError(
                name, f"{name!r} runs low to high; [{lo:g}, {hi:g}] runs backwards."
            )
    moved = []
    for end, before in (("low", lo), ("high", hi)):
        after = min(max(before, param.min), param.max)
        if after != before:
            moved.append(f"its {end} end {before:g} became {after:g}")
    lo, hi = (min(max(n, param.min), param.max) for n in (lo, hi))
    if param.whole:
        lo, hi = math.ceil(lo), math.floor(hi)
    note = None
    if moved:
        note = (
            f"{param.label or name} runs from {param.min:g} to {param.max:g}, so "
            f"{' and '.join(moved)}."
        )
    ends = (lo, hi)
    return ResolvedParameter(
        name=name,
        type=param.type,
        value=list(ends),
        active=ends != default,
        note=note,
    )


def _value_of(param: DimensionParameter | SelectParameter) -> str:
    return f"value of {param.dimension}" if isinstance(param, DimensionParameter) else "value"


def _values(name: str, param: DimensionParameter | SelectParameter, value: object) -> tuple | None:
    """A list parameter's values, each once and in one order, so two views choosing
    the same values share a statement; None for every value. One value counts as a
    list of one."""
    if value is None:
        return None
    items = value if isinstance(value, list) else [value]
    if len(items) > MAX_VALUES:
        raise ParameterError(
            name, f"{name!r} holds at most {MAX_VALUES} values; this has {len(items)}."
        )
    unique: dict[str, object] = {}
    for item in items:
        if item is None or isinstance(item, list | dict):
            raise ParameterError(name, f"{name!r} holds {_value_of(param)}s, not {item!r}.")
        if isinstance(item, str) and len(item) > MAX_VALUE_LENGTH:
            raise ParameterError(
                name, f"A value of {name!r} is at most {MAX_VALUE_LENGTH} characters."
            )
        unique.setdefault(str(item), item)
    return tuple(unique[key] for key in sorted(unique)) or None


def _window(window_in: TimeRangeIn, today: date) -> Window:
    start, end = resolve_window(_time_range(window_in), today=today)
    return Window(start=start, end=end, label=_label(window_in))


def _time_range(window_in: TimeRangeIn) -> TimeRange:
    return TimeRange(
        kind=window_in.kind,
        grain=window_in.grain,
        n=window_in.n,
        start=window_in.start,
        end=window_in.end,
    )


def _query_widget(
    spec: DashboardSpec,
    drilled: drill.Drilled,
    parameters: dict[str, ResolvedParameter],
    today: date,
    reachable: Reachable,
    compare_to: str | None = None,
    crossed: Sequence[CrossFilter] = (),
) -> ResolvedWidget:
    widget = drilled.widget
    query = widget.query
    kind = compare_to if compare_to is not None and isinstance(widget, KpiWidget) else query.compare
    applied: list[str] = []
    skipped: list[Skipped] = []

    window: Window | None = None
    window_in: TimeRangeIn | None = None
    if isinstance(query.time_range, str):
        name = query.time_range[1:]
        param = parameters[name]
        if param.window is not None:
            window, window_in = param.window, param.requested
            applied.append(name)
    elif query.time_range is not None:
        window_in = query.time_range
        window = _window(window_in, today)

    outside = None
    if drilled.periods:
        # The periods picked, inside what the widget read before the drill.
        start = max(p[0] for p in drilled.periods)
        end = min(p[1] for p in drilled.periods)
        if window is not None:
            start, end = max(start, window.start), min(end, window.end)
        if start < end:
            window_in = TimeRangeIn(kind="absolute", start=start, end=end)
            window = Window(start=start, end=end, label="")
        else:
            outside = "The period drilled into is outside what this widget reads now."

    filters = [
        DimensionFilter(dimension=f.dimension, op=f.op, values=tuple(f.values))
        for f in query.filters
    ]
    filters.extend(drilled.filters)
    for name, spec_param in spec.parameters.items():
        if isinstance(spec_param, RangeParameter | BooleanParameter | SelectParameter):
            if parameters[name].active:
                skipped.append(Skipped(parameter=name, reason=SQL_ONLY))
            continue
        if not isinstance(spec_param, DimensionParameter) or parameters[name].value is None:
            continue
        reason = _why_not(widget, spec_param, name, reachable)
        if reason:
            skipped.append(Skipped(parameter=name, reason=reason))
            continue
        value = parameters[name].value
        filters.append(
            DimensionFilter(dimension=spec_param.dimension, op="in", values=value)
            if spec_param.multiple
            else DimensionFilter(dimension=spec_param.dimension, op="eq", values=(value,))
        )
        applied.append(name)

    for chosen in crossed:
        if chosen.model != query.model:
            continue
        if chosen.dimension in query.dimensions:
            skipped.append(Skipped(parameter=chosen.name, reason=OWN_DIMENSION))
        elif any(chosen.dimension not in reachable(query.model, m) for m in query.metrics):
            skipped.append(Skipped(parameter=chosen.name, reason=UNREACHABLE))
        else:
            # Each value once and in one order, so that two views share a statement.
            unique = {str(v): v for v in chosen.values}
            values = tuple(unique[key] for key in sorted(unique))
            filters.append(DimensionFilter(dimension=chosen.dimension, op="in", values=values))
            applied.append(chosen.name)

    compare: Window | None = None
    error: str | None = drilled.error or outside
    if kind is not None and window_in is not None:
        try:
            start, end = compare_window(_time_range(window_in), kind, today=today)
        except SemanticError as exc:
            error = str(exc)
        else:
            label = "Previous period" if kind == "previous_period" else "Same dates a year earlier"
            compare = Window(start=start, end=end, label=label)

    order_by = tuple(OrderTerm(field=o.field, descending=o.descending) for o in query.order_by)
    limit = query.limit

    def largest_first(metric: str) -> tuple[OrderTerm, ...]:
        return order_by or (OrderTerm(field=metric, descending=True),)

    if isinstance(widget, PieWidget):
        limit = TABLE_LIMIT
        order_by = largest_first(query.metrics[0])
    elif isinstance(widget, ScatterWidget):
        limit = limit or LINE_LIMIT
        # A cut keeps the largest by y.
        order_by = largest_first(query.metrics[1])
    elif isinstance(widget, FunnelWidget):
        limit = limit or BAR_LIMIT
        if query.dimensions:
            order_by = largest_first(query.metrics[0])
    elif isinstance(widget, RadarWidget):
        limit = limit or TABLE_LIMIT
        order_by = order_by or (OrderTerm(field=query.dimensions[0].rsplit(".", 1)[-1]),)
    elif isinstance(widget, HeatmapWidget):
        # A cut keeps the latest periods; otherwise cells come in their names' order.
        names = tuple(OrderTerm(field=d.rsplit(".", 1)[-1]) for d in query.dimensions)
        newest = (OrderTerm(field=query.grain, descending=True),) if query.grain else ()
        order_by = order_by or (*newest, *names)
    elif isinstance(widget, WaterfallWidget):
        limit = limit or (TABLE_LIMIT if query.grain else BAR_LIMIT)
        order_by = order_by or (
            (OrderTerm(field=query.grain, descending=True),)
            if query.grain
            else (OrderTerm(field=query.dimensions[0].rsplit(".", 1)[-1]),)
        )
    elif isinstance(widget, BarWidget):
        # A split bar has a row per category and series, and top reads them all.
        limit = limit or (TABLE_LIMIT if len(query.dimensions) > 1 or widget.top else BAR_LIMIT)
        # Ranked bars read best largest first.
        order_by = order_by or (OrderTerm(field=query.metrics[0], descending=True),)
    elif isinstance(widget, TableWidget):
        limit = limit or TABLE_LIMIT
    elif isinstance(widget, ComboWidget) and query.grain is None:
        limit = limit or BAR_LIMIT
        order_by = order_by or (OrderTerm(field=query.metrics[0], descending=True),)
    elif isinstance(widget, LineWidget | AreaWidget | ComboWidget):
        limit = limit or LINE_LIMIT
        # Without an order, a limit keeps any rows at all. Newest first, a cut
        # leaves out the oldest periods; the run draws them oldest first.
        order_by = order_by or (OrderTerm(field=query.grain, descending=True),)

    compiled = MetricQuery(
        metrics=tuple(query.metrics),
        dimensions=tuple(query.dimensions),
        grain=query.grain,
        time_range=None if window_in is None else _time_range(window_in),
        filters=tuple(filters),
        order_by=order_by,
        limit=limit,
        compare=kind if compare is not None else None,
    )
    spark: MetricQuery | None = None
    if isinstance(widget, KpiWidget) and widget.sparkline is not None:
        grain = widget.sparkline.grain
        # Newest first, so a long history keeps its latest periods.
        spark = replace(
            compiled,
            grain=grain,
            order_by=(OrderTerm(field=grain, descending=True),),
            limit=LINE_LIMIT,
            compare=None,
        )
    return ResolvedWidget(
        id=widget.id,
        query=None if error else compiled,
        spark=None if error else spark,
        model=query.model,
        window=window,
        compare=compare,
        applied=tuple(applied),
        skipped=tuple(skipped),
        error=error,
        drilled=widget if drilled.trail else None,
        trail=drilled.trail,
    )


def _why_not(
    widget: DataWidget, param: DimensionParameter, name: str, reachable: Reachable
) -> str | None:
    query = widget.query
    if name in widget.ignore:
        return IGNORED
    if query.model != param.model:
        return OTHER_MODEL
    if param.dimension in query.dimensions:
        return OWN_DIMENSION
    if any(param.dimension not in reachable(query.model, metric) for metric in query.metrics):
        return UNREACHABLE
    return None


def _sql_widget(
    spec: DashboardSpec, widget: DataWidget, parameters: dict[str, ResolvedParameter]
) -> ResolvedWidget:
    bound, applied = bind(spec, widget.params, parameters)
    named = {binding[1:].partition(".")[0] for binding in widget.params.values()}
    skipped = tuple(
        Skipped(parameter=name, reason=NOT_BOUND)
        for name in spec.parameters
        if name not in named and parameters[name].active
    )
    windows = [
        parameters[name].window
        for name in named
        if isinstance(spec.parameters[name], TimeRangeParameter) and parameters[name].window
    ]
    return ResolvedWidget(
        id=widget.id,
        sql=widget.sql,
        sql_params=bound,
        window=windows[0] if len(windows) == 1 else None,
        applied=tuple(applied),
        skipped=skipped,
    )


def _sql_records(
    spec: DashboardSpec,
    widget: DataWidget,
    parameters: dict[str, ResolvedParameter],
    mark: Mapping[str, object],
) -> ResolvedWidget:
    """An SQL widget's ``drill_through.sql``, bound to one mark."""
    through = widget.drill_through
    resolved = _sql_widget(spec, widget, parameters)
    if through is None or through.sql is None:
        return replace(resolved, sql=None, sql_params=None, error=NO_RECORDS)
    named = {k: v for k, v in through.params.items() if v.startswith("$")}
    bound, _ = bind(spec, named, parameters)
    error = None
    for placeholder, column in through.params.items():
        if column.startswith("$"):
            continue
        if column not in mark:
            error = f"Nothing was picked for {column!r}, which these records need."
        bound[placeholder] = mark.get(column)
    return replace(resolved, sql=through.sql, sql_params=bound, error=error)


def bind(
    spec: DashboardSpec, params: Mapping[str, str], parameters: dict[str, ResolvedParameter]
) -> tuple[dict[str, object], list[str]]:
    """The values ``params`` binds, by placeholder, and the parameters among them that
    narrow what the SQL returns: a widget's, or a parameter's options or bounds."""
    bound: dict[str, object] = {}
    applied: list[str] = []
    for placeholder, binding in params.items():
        name, _, part = binding[1:].partition(".")
        param = parameters[name]
        if param.type == "time_range":
            day = None if param.window is None else getattr(param.window, part)
            bound[placeholder] = TypedParameter(
                type="DATE", value=None if day is None else day.isoformat()
            )
            if param.window is not None and name not in applied:
                applied.append(name)
        elif param.type == "range":
            whole = spec.parameters[name].whole
            end = param.value[0 if part == "min" else 1]
            bound[placeholder] = TypedParameter(
                type="BIGINT" if whole else "DOUBLE", value=int(end) if whole else float(end)
            )
            if param.active and name not in applied:
                applied.append(name)
        elif param.type == "boolean":
            bound[placeholder] = param.value
            if param.active and name not in applied:
                applied.append(name)
        elif getattr(spec.parameters[name], "multiple", False):
            # A list, so the SQL can ask list_contains($regions, region); NULL for every value.
            values = None if param.value is None else [str(v) for v in param.value]
            bound[placeholder] = TypedParameter(type="VARCHAR[]", value=values)
            if param.value is not None and name not in applied:
                applied.append(name)
        else:
            bound[placeholder] = param.value
            if param.value is not None and name not in applied:
                applied.append(name)
    return bound, applied


def _label(window_in: TimeRangeIn) -> str:
    kind, grain, n = window_in.kind, window_in.grain, window_in.n
    if kind == "absolute":
        return ""
    if kind == "to_date":
        return "Today" if grain == "day" else f"{grain.capitalize()} to date"
    plural = f"{grain}s" if n != 1 else grain
    if kind == "trailing":
        # Relative windows start on a period boundary, so one trailing week is
        # this week so far, not the last seven days.
        if n == 1:
            return "Today" if grain == "day" else f"This {grain}"
        return f"Last {n} {plural}"
    if n == 1:
        return "Yesterday" if grain == "day" else f"Last {grain}"
    return f"Last {n} complete {plural}"


def _day(d: date, *, year: bool) -> str:
    text = f"{d.day} {_MONTHS[d.month - 1]}"
    return f"{text} {d.year}" if year else text


def _span(start: date, end: date) -> str:
    last = end - timedelta(days=1)
    if last == start:
        return _day(start, year=True)
    if (start.year, start.month) == (last.year, last.month):
        return f"{start.day} – {_day(last, year=True)}"
    return f"{_day(start, year=start.year != last.year)} – {_day(last, year=True)}"
