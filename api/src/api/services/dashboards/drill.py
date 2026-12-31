"""Breaking one widget down further, for one viewer.

A drill is a list of steps, each a value the viewer picked. A step keeps the rows
under that value and groups them by the next thing down: the next dimension of
the widget's ``drill_down``, one the viewer picked instead, or for a widget over
time the next finer grain. The result is an ordinary query widget, so filters,
scope notes and the chart follow from it as they do from a file.

Pure, like :mod:`resolve`: what a metric can be sliced by and which grains a
model has are passed in.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

from api.services.dashboards.spec import (
    AreaWidget,
    BarWidget,
    ComboWidget,
    DataWidget,
    FunnelWidget,
    LineWidget,
    PieWidget,
    RadarWidget,
    TableWidget,
    WaterfallWidget,
)
from api.services.semantic.compile import DimensionFilter
from api.services.semantic.errors import SemanticError
from api.services.semantic.timespec import period_of

CATEGORY = "category"
TIME = "time"

#: Coarsest first. A week belongs to no month, so it drills straight to its days.
_FINER = {"year": ("quarter", "month", "day"), "quarter": ("month", "day"), "month": ("day",)}

Reachable = Callable[[str, str], Collection[str]]
#: The grains a model's time axis offers for these metrics.
Grains = Callable[[str, Sequence[str]], Collection[str]]


@dataclass(frozen=True)
class DrillStep:
    #: What was picked: a category, None for a missing one, or a period's first day.
    value: object
    #: The dimension to break down by instead of the next ``drill_down`` level.
    by: str | None = None


@dataclass(frozen=True)
class Crumb:
    """One step taken: what was picked and on what, a dimension's name or a grain."""

    on: str
    value: object


@dataclass(frozen=True)
class Drilled:
    widget: DataWidget
    filters: tuple[DimensionFilter, ...] = ()
    #: The periods picked, half-open, each inside the one before it.
    periods: tuple[tuple[date, date], ...] = ()
    trail: tuple[Crumb, ...] = ()
    #: Why a step could not be taken. The steps before it stand.
    error: str | None = None


def axis(widget: DataWidget) -> str | None:
    """What a drill on ``widget`` breaks down, or None for a widget with no drill."""
    query = widget.query
    if query is None:
        return None
    if isinstance(widget, LineWidget | AreaWidget):
        return TIME
    if isinstance(widget, ComboWidget | WaterfallWidget):
        return TIME if query.grain else CATEGORY
    if isinstance(widget, BarWidget | PieWidget | RadarWidget | FunnelWidget):
        return CATEGORY if query.dimensions else None
    if isinstance(widget, TableWidget):
        if query.dimensions:
            return CATEGORY
        return TIME if query.grain else None
    return None


def finer(grain: str, offered: Collection[str]) -> str | None:
    """The next grain down that the time axis offers."""
    finest = _FINER.get(grain, ("day",) if grain == "week" else ())
    return next((g for g in finest if g in offered), None)


def used(widget: DataWidget, trail: Sequence[Crumb]) -> set[str]:
    """The dimensions a drilled widget breaks down by, or has been drilled through."""
    return set(widget.query.dimensions) | {crumb.on for crumb in trail}


def following(widget: DataWidget, taken: Collection[str]) -> str | None:
    """The next ``drill_down`` level not used yet."""
    levels = getattr(widget, "drill_down", ())
    return next((d for d in levels if d not in taken), None)


def apply(
    widget: DataWidget, steps: Sequence[DrillStep], reachable: Reachable, grains: Grains
) -> Drilled:
    """``widget`` after ``steps``."""
    kind = axis(widget)
    if not steps:
        return Drilled(widget=widget)
    if kind is None:
        return Drilled(widget=widget, error="This widget cannot be drilled into.")
    filters: list[DimensionFilter] = []
    periods: list[tuple[date, date]] = []
    trail: list[Crumb] = []

    def done(error: str | None = None) -> Drilled:
        return Drilled(widget, tuple(filters), tuple(periods), tuple(trail), error)

    for step in steps:
        query = widget.query
        if kind == TIME:
            grain = query.grain
            try:
                day = date.fromisoformat(str(step.value)[:10])
                offered = grains(query.model, query.metrics)
                down = finer(grain, offered)
                if down is None:
                    return done(f"There is no grain finer than {grain} to drill into.")
                periods.append(period_of(day, grain))
            except ValueError, OverflowError:
                return done(f"{step.value!r} is not a {grain}.")
            except SemanticError as exc:
                return done(str(exc))
            trail.append(Crumb(on=grain, value=day.isoformat()))
            widget = _regrouped(widget, grain, down, {"grain": down})
            continue

        current = query.dimensions[0]
        taken = used(widget, trail)
        by = step.by or following(widget, taken)
        if by is None:
            return done(f"There is nothing below {current!r} to drill into.")
        if by in taken:
            return done(f"This widget already breaks down by {by!r}.")
        if any(by not in reachable(query.model, metric) for metric in query.metrics):
            return done(f"This widget's metrics cannot be broken down by {by!r}.")
        filters.append(_is(current, step.value))
        trail.append(Crumb(on=current, value=step.value))
        widget = _regrouped(widget, current, by, {"dimensions": [by, *query.dimensions[1:]]})
    return done()


def picked(drilled: Drilled, values: Mapping[str, object]) -> Drilled:
    """``drilled`` narrowed to what one mark stands for: its value in each result
    column it breaks down by, a dimension's or the grain."""
    query = drilled.widget.query
    dimensions = {d.rsplit(".", 1)[-1]: d for d in query.dimensions}
    filters, periods = list(drilled.filters), list(drilled.periods)
    error = drilled.error
    for column, value in values.items():
        if column == query.grain:
            try:
                periods.append(period_of(date.fromisoformat(str(value)[:10]), query.grain))
            except ValueError, OverflowError:
                error = error or f"{value!r} is not a {query.grain}."
        elif column in dimensions:
            filters.append(_is(dimensions[column], value))
        else:
            error = error or f"{column!r} is not a column this widget breaks down by."
    return replace(drilled, filters=tuple(filters), periods=tuple(periods), error=error)


def _is(dimension: str, value: object) -> DimensionFilter:
    """Keeps the rows whose ``dimension`` is ``value``, or is missing."""
    if value is None:
        return DimensionFilter(dimension=dimension, op="is_null")
    return DimensionFilter(dimension=dimension, op="eq", values=(value,))


def _regrouped(widget: DataWidget, old: str, new: str, changes: dict) -> DataWidget:
    """``widget`` grouped by ``new`` in place of ``old``. What the file says about
    the old axis, its order, title and date format, does not carry over."""
    names = {old, old.rsplit(".", 1)[-1]}
    order_by = [
        o.model_copy(update={"field": new.rsplit(".", 1)[-1]}) if o.field in names else o
        for o in widget.query.order_by
    ]
    update: dict[str, object] = {
        "query": widget.query.model_copy(update={**changes, "order_by": order_by})
    }
    x_axis = getattr(widget, "x_axis", None)
    if x_axis is not None:
        cleared = {k: None for k in ("title", "date_format") if k in type(x_axis).model_fields}
        update["x_axis"] = x_axis.model_copy(update=cleared)
    return widget.model_copy(update=update)
