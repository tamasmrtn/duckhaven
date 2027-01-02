"""Running a dashboard for one viewer, as a stream of events.

A view is planned while the request can still be refused: the viewer's parameter
values are resolved (``resolve.py``), each metric query is compiled against the
models the viewer can see, and widgets that ask the same question of the same
model share one statement, which is then fanned back out to each of them. Then
the view runs:

1. Every statement is submitted as the viewer through the path a worksheet's run
   takes (``query_submit``), with ``origin="dashboard"``, so the viewer's grants
   apply to each one. A cache hit is answered at once and never starts compute; a
   statement with no compute up parks until an agent takes it.
2. The misses bound for a connected agent go out together. Where the agent runs
   batches (``query.dispatch_batch``) they go in as few as
   ``dashboard_batch_max_queries`` allows, since each batch opens a connection
   and loading its extensions costs the agent far more CPU than a small read.
   Up to ``dashboard_max_inflight`` lanes per agent run side by side: a lane runs
   its batches, or where the agent runs no batches its single queries, one after
   another.
3. Each widget is sent as soon as its statements finish.

What fills the filters runs with the view, as the viewer, after the widgets: a
select's options, a range's bounds, and the values a dimension parameter takes.
Each is sent as a ``parameter`` event when it finishes. A required select with no
value takes its first option: what binds it waits for that, then runs in the same
stream.

Closing the stream cancels every statement still queued or running.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.config import settings
from api.metrics import record_dashboard_run, record_dashboard_widget
from api.models.agent import Agent
from api.models.catalog import Catalog
from api.models.query import Query
from api.models.user import User
from api.models.workspace import Workspace
from api.schemas.dashboard import RecordsIn, WidgetViewIn
from api.schemas.query import QueryCreate, RowsPageOut
from api.services import delegation, query_submit
from api.services import query as query_service
from api.services.agent_capabilities import agent_supports_feature
from api.services.dashboards import drill, shape
from api.services.dashboards.chart_spec import (
    MAX_SERIES,
    SHAPED_TYPES,
    Axis,
    ChartFacet,
    ChartSpec,
    EndLabels,
    Measure,
    PointLayer,
    SeriesStyle,
    ValueAxis,
    chart_spec,
    unaddable,
)
from api.services.dashboards.contrast import colour_problems, few
from api.services.dashboards.resolve import (
    CrossFilter,
    ParameterError,
    Resolved,
    ResolvedParameter,
    ResolvedWidget,
    Window,
    bind,
    resolve,
)
from api.services.dashboards.spec import (
    CELL_LIMIT,
    LINE_LIMIT,
    LINK_LIMIT,
    MAX_AXES,
    MAX_OPTIONS,
    MAX_PANELS,
    NODE_LIMIT,
    PIVOT_COLUMNS,
    RECORDS_PAGE,
    SCATTER_LIMIT,
    TABLE_LIMIT,
    DashboardSpec,
    DashboardStyle,
    DataWidget,
    DimensionParameter,
    PivotWidget,
    RangeParameter,
    SelectParameter,
    SqlSource,
    TableWidget,
    TextWidget,
)
from api.services.dashboards.spec.base import MAX_BOXES, MAX_HISTOGRAM_BINS
from api.services.dashboards.validate import sql_problem
from api.services.grants import GrantDenied
from api.services.runtimes import BATCH_DISPATCH
from api.services.semantic import store as semantic_store
from api.services.semantic.compile import (
    CompiledQuery,
    DimensionFilter,
    compile_detail_query,
    compile_dimension_values,
    compile_metric_query,
    legal_dimensions,
    time_grains,
)
from api.services.semantic.errors import SemanticError
from api.services.semantic.model import LoadedModel, load_model
from api.services.semantic.timespec import period_of
from api.services.sql_sessions.service import await_query_done

logger = logging.getLogger(__name__)

__all__ = ["ParameterError", "Plan", "UnknownWidget", "plan", "stream"]

#: How often an idle stream says it is still there, so proxies keep it open.
PING_S = 15.0
#: How long past its own timeout a widget's query is waited for: time for
#: stopped compute to start.
WAIT_MARGIN_S = 300.0
#: What a viewer is told about data they may not read. It names nothing.
NO_ACCESS = "You don't have access to the data this widget reads."

_TERMINAL = ("done", "failed", "cancelled")


class UnknownWidget(ValueError):
    """The request names a widget the dashboard does not have."""


# ── Planning ──────────────────────────────────────────────────────────────────


@dataclass(eq=False)
class _Statement:
    """One query the view sends, and the widgets it answers."""

    sql: str
    parameters: Mapping[str, object] | None
    limit: int
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    widgets: list[str] = field(default_factory=list)
    #: The parameters whose control it fills.
    sources: list[str] = field(default_factory=list)
    #: The agent it is to be sent to, once submitted and not yet sent.
    agent_id: uuid.UUID | None = None
    #: Copied from its run when it ends: a session's rollback expires the row.
    cache: str | None = None
    duration_ms: int | None = None
    row_count: int = 0
    page: RowsPageOut | None = None
    error: str | None = None
    no_access: bool = False
    finished: bool = False


@dataclass(eq=False)
class _Widget:
    widget: DataWidget
    resolved: ResolvedWidget
    chart: ChartSpec | None = None
    compiled: CompiledQuery | None = None
    current: _Statement | None = None
    previous: _Statement | None = None
    #: A kpi's history, asked on its own.
    spark_compiled: CompiledQuery | None = None
    spark: _Statement | None = None
    #: A table's row of totals, asked on its own.
    totals_compiled: CompiledQuery | None = None
    totals: _Statement | None = None
    #: The order, search and page the viewer chose for a table.
    view: WidgetViewIn | None = None
    #: Known before anything runs: ``error`` or ``no_access``.
    state: str | None = None
    error: str | None = None
    sent: bool = False
    #: Binds a required select whose first option is not in yet.
    waiting: bool = False

    @property
    def id(self) -> str:
        return self.widget.id

    @property
    def records(self) -> RecordsIn | None:
        """Set when the widget is answered with the rows behind a mark."""
        return self.view.records if self.view else None

    def statements(self) -> list[_Statement]:
        every = (self.current, self.previous, self.spark, self.totals)
        return [s for s in every if s is not None]


@dataclass(eq=False)
class _Source:
    """What fills a parameter's control: a select's ``options``, a range's ``bounds``,
    or the ``values`` a dimension takes."""

    name: str
    kind: str
    query: SqlSource | None = None
    limit: int = MAX_OPTIONS + 1
    current: _Statement | None = None
    #: Known before anything runs: ``error`` or ``no_access``.
    state: str | None = None
    error: str | None = None
    sent: bool = False
    #: Its query binds a required select whose first option is not in yet.
    waiting: bool = False


@dataclass
class Plan:
    run_id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    delegation: delegation.Delegation | None
    dashboard: dict[str, object]
    today: date
    timezone: str
    resolved: Resolved
    widgets: list[_Widget]
    statements: list[_Statement]
    use_cache: bool
    client: tuple[str | None, str | None]
    spec: DashboardSpec | None = None
    sources: list[_Source] = field(default_factory=list)
    # What a required select's first option is planned with, once it is in.
    values: Mapping[str, object] = field(default_factory=dict)
    compare: str | None = None
    filters: tuple[CrossFilter, ...] = ()
    records: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    models: dict[str, LoadedModel] = field(default_factory=dict)
    unpublished: dict[str, str] = field(default_factory=dict)
    #: The required selects still waiting for their first option, and what each took.
    pending: set[str] = field(default_factory=set)
    chosen: dict[str, object] = field(default_factory=dict)
    #: Each widget as it reads with nothing chosen, worked out once if a target asks.
    defaults: Resolved | None = None

    @property
    def unpublished_file(self) -> bool:
        """Whether it runs a preview or a draft, which publishing has not checked."""
        return bool(self.dashboard.get("preview") or self.dashboard.get("draft"))


async def plan(
    db: AsyncSession,
    *,
    workspace: Workspace,
    catalogs: list[Catalog],
    user: User,
    spec: DashboardSpec,
    dashboard: Mapping[str, object],
    today: date,
    values: Mapping[str, object],
    widget_ids: list[str] | None = None,
    list_parameters: bool | None = None,
    view: Mapping[str, WidgetViewIn] | None = None,
    use_cache: bool = True,
    client: tuple[str | None, str | None] = (None, None),
    compare: str | None = None,
    filters: Sequence[CrossFilter] = (),
) -> Plan:
    """Everything a view of ``spec`` will run, as ``user``. Nothing is run yet.

    ``widget_ids`` runs some widgets only, and ``list_parameters`` says whether
    to read what fills the filters too, which is the default for a whole view.

    Raises :class:`ParameterError` for a value that does not fit its parameter,
    and :class:`UnknownWidget` for an id in ``widget_ids`` the dashboard lacks."""
    data = [w for _, w in spec.widgets() if not isinstance(w, TextWidget)]
    if widget_ids is not None:
        missing = sorted(set(widget_ids) - {w.id for w in data})
        if missing:
            raise UnknownWidget(f"This dashboard has no data widget {missing[0]!r}.")
        data = [w for w in data if w.id in widget_ids]

    models, unpublished = await _models(db, spec, workspace, catalogs, user)
    viewed = view or {}
    records = {i: v.records.values for i, v in viewed.items() if v.records is not None}
    resolved = resolve(
        spec,
        values,
        today=today,
        reachable=_reachable(models),
        compare=compare,
        filters=filters,
        drills={
            widget_id: [drill.DrillStep(value=s.value, by=s.by) for s in v.drill]
            for widget_id, v in viewed.items()
            if v.drill
        },
        grains=_grains(models),
        records=records,
    )
    pending = {name for name, p in resolved.parameters.items() if p.pending}
    widgets = [
        _Widget(
            # A drilled widget reads, and is drawn, as the steps left it.
            widget=resolved.widgets[w.id].drilled or w,
            resolved=resolved.widgets[w.id],
            view=viewed[w.id] if w.id in records else _table_view(w, viewed.get(w.id)),
        )
        for w in data
    ]
    for w in widgets:
        w.waiting = bool(_binds(_bindings(w)) & pending)
        _compile(w, models, unpublished, today, spec.style)
    statements = _share(widgets, models, today)
    sources = _sources(spec, resolved, models, unpublished, pending)
    if not (widget_ids is None if list_parameters is None else list_parameters):
        # A view of some widgets, as a refresh asks, leaves the filters as they
        # are, but still needs a required select's first option.
        sources = [s for s in sources if s.name in pending]
    statements += [s.current for s in sources if s.current is not None]
    return Plan(
        run_id=uuid.uuid4(),
        workspace_id=workspace.id,
        user_id=user.id,
        delegation=delegation.bound(db),
        dashboard=dict(dashboard),
        today=today,
        timezone=workspace.timezone,
        resolved=resolved,
        widgets=widgets,
        statements=statements,
        use_cache=use_cache,
        client=client,
        spec=spec,
        sources=sources,
        values=dict(values),
        compare=compare,
        filters=tuple(filters),
        records=records,
        models=models,
        unpublished=unpublished,
        pending=pending,
    )


def _reachable(models: dict[str, LoadedModel]) -> Callable[[str, str], list[str]]:
    def reachable(slug: str, metric: str) -> list[str]:
        try:
            return legal_dimensions(models[slug], metric) if slug in models else []
        except SemanticError:
            return []

    return reachable


def _grains(models: dict[str, LoadedModel]) -> drill.Grains:
    def grains(slug: str, metrics: Sequence[str]) -> tuple[str, ...]:
        return time_grains(models[slug], metrics) if slug in models else ()

    return grains


def _table_view(widget: DataWidget, view: WidgetViewIn | None) -> WidgetViewIn | None:
    """What a viewer chose for a table's rows. A drill alone chooses nothing there."""
    if view is None or not isinstance(widget, TableWidget):
        return None
    if view.drill and view.sort is None and not view.search and view.page == 1:
        return None
    return view


def _binds(params: Mapping[str, str]) -> set[str]:
    """The parameters ``params`` binds, without the part: store of $store, weeks of $weeks.min."""
    return {binding[1:].partition(".")[0] for binding in params.values()}


def _bindings(w: _Widget) -> Mapping[str, str]:
    """What the SQL a widget runs binds: its own, or its records'."""
    if w.records is None:
        return w.widget.params
    through = w.widget.drill_through
    named = through.params if through and through.sql else {}
    return {k: v for k, v in named.items() if v.startswith("$")}


def _released(run: Plan, name: str, value: object) -> list[_Statement]:
    """``name`` took ``value`` as its first option: what waited for it and waits
    for nothing else now, planned with it."""
    run.pending.discard(name)
    run.chosen[name] = value
    resolved = resolve(
        run.spec,
        {**run.values, **run.chosen},
        today=run.today,
        reachable=_reachable(run.models),
        compare=run.compare,
        filters=run.filters,
        records=run.records,
    )
    ready = [w for w in run.widgets if w.waiting and not _binds(_bindings(w)) & run.pending]
    for w in ready:
        w.waiting = False
        w.resolved = resolved.widgets[w.id]
        _compile(w, run.models, run.unpublished, run.today, run.spec.style)
    statements = _share(ready, run.models, run.today)
    for source in run.sources:
        if source.waiting and not _binds(source.query.params) & run.pending:
            source.waiting = False
            source.current = _source_statement(run.spec, source, resolved)
            statements.append(source.current)
    run.statements += statements
    return statements


async def _models(
    db: AsyncSession, spec: DashboardSpec, workspace: Workspace, catalogs: list[Catalog], user
) -> tuple[dict[str, LoadedModel], dict[str, str]]:
    """The published models the file reads that ``user`` can see, and why each
    other visible one cannot be read. A model the viewer cannot see is in neither."""
    slugs = {p.model for p in spec.parameters.values() if isinstance(p, DimensionParameter)}
    slugs |= {w.query.model for _, w in spec.widgets() if getattr(w, "query", None)}
    models: dict[str, LoadedModel] = {}
    unpublished: dict[str, str] = {}
    for slug in sorted(slugs):
        try:
            row = await semantic_store.get_model(
                db, workspace_id=workspace.id, slug=slug, user_id=user.id, catalogs=catalogs
            )
        except semantic_store.SemanticNotFound:
            continue
        if row.status != "published":
            unpublished[slug] = (
                f"Semantic model {slug!r} is {row.status}; dashboards read published models only."
            )
            continue
        models[slug] = await load_model(db, row)
    return models, unpublished


def _compile(
    w: _Widget,
    models: dict[str, LoadedModel],
    unpublished: dict[str, str],
    today: date,
    style: DashboardStyle | None,
) -> None:
    if w.records is not None:
        _compile_records(w, models, unpublished, today)
        return
    query = w.widget.query
    if w.resolved.error:
        w.state, w.error = "error", w.resolved.error
    elif query is None:
        w.chart = chart_spec(w.widget, style=style)
    elif query.model in unpublished:
        w.state, w.error = "error", unpublished[query.model]
    elif query.model not in models:
        w.state, w.error = "no_access", NO_ACCESS
    else:
        model = models[query.model]
        w.chart = chart_spec(w.widget, model.metrics, style)
        problem = unaddable(w.widget, model.metrics)
        if problem:
            w.state, w.error = "error", problem
            return
        try:
            # Shaping reads every group, so a shaped statement takes no limit of its
            # own, unless it is a table's, which pages within the limit its file set.
            table = w.chart.type == "table"
            sets = None
            if isinstance(w.widget, PivotWidget):
                sets = _pivot_sets(w.widget)
            w.compiled = compile_metric_query(
                model,
                w.resolved.query,
                today=today,
                bounded=not _shaped(w) or (table and w.widget.query.limit is not None),
                grouping_sets=sets,
            )
            if table and w.widget.totals:
                # The metrics over everything, each by its own definition.
                w.totals_compiled = compile_metric_query(
                    model,
                    replace(w.resolved.query, dimensions=(), grain=None, order_by=(), limit=None),
                    today=today,
                )
            if w.resolved.spark is not None:
                w.spark_compiled = compile_metric_query(model, w.resolved.spark, today=today)
        except SemanticError as exc:
            w.state, w.error = "error", str(exc)


def _compile_records(
    w: _Widget, models: dict[str, LoadedModel], unpublished: dict[str, str], today: date
) -> None:
    """The query for the rows behind a mark. An SQL widget's is the one its file wrote."""
    query = w.widget.query
    if w.resolved.error:
        w.state, w.error = "error", w.resolved.error
    elif query is None:
        return
    elif query.model in unpublished:
        w.state, w.error = "error", unpublished[query.model]
    elif query.model not in models:
        w.state, w.error = "no_access", NO_ACCESS
    else:
        question = w.resolved.query
        if w.records.metric in question.metrics:
            question = replace(question, metrics=(w.records.metric,))
        through = w.widget.drill_through
        try:
            w.compiled = compile_detail_query(
                models[query.model],
                question,
                columns=through.columns if through else (),
                today=today,
            )
        except SemanticError as exc:
            w.state, w.error = "error", str(exc)


def _share(widgets: list[_Widget], models: dict[str, LoadedModel], today: date) -> list[_Statement]:
    """The statements ``widgets`` need, each once.

    Query widgets that differ only in their metrics, on one model's dataset, are
    asked as one query with all of their metrics. Identical SQL is sent once."""
    by_sql: dict[str, _Statement] = {}

    def statement(sql: str, parameters, limit: int, owner: _Widget) -> _Statement:
        key = json.dumps([sql, parameters], default=_jsonable, sort_keys=True)
        found = by_sql.get(key)
        if found is None:
            found = by_sql[key] = _Statement(sql=sql, parameters=parameters, limit=limit)
        found.limit = max(found.limit, limit)
        found.widgets.append(owner.id)
        return found

    # The records behind a mark are their widget's own two statements.
    for w in widgets:
        if w.records is None or w.state is not None or w.waiting:
            continue
        written = w.compiled is None
        sql = w.resolved.sql if written else w.compiled.sql
        time_column = None if written else w.compiled.time_column
        bound = _bound(w, dict(w.resolved.sql_params or {}))
        if written:
            bound = bound or {}
        sort = w.view.sort
        page = shape.records(
            sql,
            time_column=time_column,
            sort=(sort.column, sort.descending) if sort else None,
            search=bool(w.view.search),
            limit=RECORDS_PAGE,
            offset=(w.view.page - 1) * RECORDS_PAGE,
        )
        count = shape.records_count(sql, time_column=time_column, search=bool(w.view.search))
        w.current = statement(page, bound, RECORDS_PAGE, w)
        w.totals = statement(count, bound, 1, w)
    widgets = [w for w in widgets if w.records is None]

    groups: dict[object, list[_Widget]] = {}
    for w in widgets:
        if w.state is None and w.compiled is not None and not _shaped(w):
            model = models[w.widget.query.model]
            dataset = model.metrics[w.resolved.query.metrics[0]].dataset
            question = replace(w.resolved.query, metrics=())
            groups.setdefault((model.slug, dataset, question), []).append(w)

    for (slug, _, question), group in groups.items():
        compiled = group[0].compiled
        if len(group) > 1:
            metrics = tuple(dict.fromkeys(m for w in group for m in w.resolved.query.metrics))
            try:
                compiled = compile_metric_query(
                    models[slug], replace(question, metrics=metrics), today=today
                )
            except SemanticError:
                compiled = None  # each asks on its own, as compiled
        for w in group:
            asked = compiled or w.compiled
            limit = _limit(w)
            w.current = statement(asked.sql, None, limit, w)
            if asked.compare is not None:
                w.previous = statement(asked.compare["sql"], None, limit, w)

    for w in widgets:
        if w.state is None and w.widget.sql is not None and not w.waiting:
            sql = _shape(w, w.resolved.sql)
            bound = _bound(w, dict(w.resolved.sql_params or {}))
            w.current = statement(sql, bound or {}, _limit(w), w)
        elif w.state is None and w.compiled is not None and _shaped(w):
            # A shaped widget's statement is its own.
            w.current = statement(_shape(w, w.compiled.sql), _bound(w, {}), _limit(w), w)
    for w in widgets:
        if w.state is None and w.spark_compiled is not None:
            w.spark = statement(w.spark_compiled.sql, None, LINE_LIMIT, w)
        if w.state is not None or w.waiting or not isinstance(w.widget, TableWidget):
            continue
        if w.totals_compiled is not None:
            w.totals = statement(w.totals_compiled.sql, None, 1, w)
        elif w.widget.sql is not None and w.widget.totals:
            sql = shape.totals(w.resolved.sql, w.widget.totals)
            w.totals = statement(sql, dict(w.resolved.sql_params or {}), 1, w)
    return list(by_sql.values())


def _shaped(w: _Widget) -> bool:
    chart = w.chart
    return chart is not None and (
        chart.top is not None or chart.type in (*SHAPED_TYPES, "pivot") or _paged(w)
    )


def _paged(w: _Widget) -> bool:
    """Whether a table's statement counts its rows and takes one page of them: one
    the viewer sorted or searched, a query with no limit of its own, or one whose
    bars and shades compare every row."""
    widget = w.widget
    if not isinstance(widget, TableWidget):
        return False
    every = widget.query is not None and widget.query.limit is None
    return w.view is not None or every or bool(_ranged(widget))


def _ranged(widget: TableWidget) -> list[str]:
    """The columns a table reads against their lowest and highest value."""
    return [
        name
        for name, option in widget.column_options.items()
        if option.bar or option.color_scale is not None
    ]


def _page_size(w: _Widget) -> int:
    """The rows of one page. Before the viewer touches the table it holds up to
    TABLE_LIMIT, so that the browser can page a whole result on its own."""
    if w.view is None:
        return TABLE_LIMIT
    return w.widget.page_size or TABLE_LIMIT


def _bound(w: _Widget, params: dict) -> dict | None:
    """``params`` with the text a table is searched for, which is never written
    into the statement. None when there is nothing to bind."""
    if w.view is not None and w.view.search:
        params = {**params, "_dh_search": w.view.search}
    return params or None


def _pivot_sets(widget: PivotWidget) -> list[tuple[str, ...]]:
    rows, across, _ = widget.layout()
    return shape.pivot_sets(
        rows,
        across,
        row_totals=widget.row_totals,
        column_totals=widget.column_totals,
        subtotals=widget.subtotals,
    )


def _shape(w: _Widget, sql: str) -> str:
    if not _shaped(w):
        return sql
    chart = w.chart
    if chart.type == "table":
        widget, view = w.widget, w.view
        size = _page_size(w)
        return shape.page(
            sql,
            sort=(view.sort.column, view.sort.descending) if view and view.sort else None,
            search=bool(view and view.search),
            hidden=[name for name, option in widget.column_options.items() if option.hidden],
            ranged=_ranged(widget),
            limit=size,
            offset=((view.page if view else 1) - 1) * size,
        )
    if chart.type == "pivot":
        rows, across, values = w.widget.layout()
        if w.widget.sql is not None:
            sql = shape.rollup(sql, _pivot_sets(w.widget), w.widget.columns.values)
        return shape.pivot(sql, rows=rows, across=across, values=len(values))
    if chart.type == "histogram":
        return shape.histogram(
            sql,
            # A metric widget's column carries the metric's name.
            value=chart.x_measure.field,
            bins=w.widget.bins,
            width=w.widget.bin_width,
        )
    if chart.type == "boxplot":
        return shape.boxplot(
            sql,
            value=chart.y[0].field,
            category=chart.x.field if chart.x else None,
            outliers=chart.outliers,
            violin=chart.violin,
            sort=chart.sort,
        )
    if chart.type == "heatmap":
        return shape.capped(sql, n=CELL_LIMIT)
    if chart.type in ("treemap", "sunburst"):
        return shape.leaves(sql, levels=chart.levels, value=chart.y[0].field, n=NODE_LIMIT)
    if chart.type == "sankey":
        return shape.links(
            sql,
            levels=chart.levels,
            value=chart.y[0].field,
            n=LINK_LIMIT,
            layered=chart.layered,
        )
    return shape.top_categories(
        sql,
        category=chart.x.field,
        measures=[m.field for m in chart.y],
        series=chart.series.field if chart.series else None,
        n=chart.top.n,
        other=chart.top.other,
    )


def _sources(
    spec: DashboardSpec,
    resolved: Resolved,
    models: dict[str, LoadedModel],
    unpublished: dict[str, str],
    pending: set[str],
) -> list[_Source]:
    """A source for each parameter whose control lists or narrows its choices. One
    whose query binds a ``pending`` select waits for its first option."""
    out: list[_Source] = []
    for name, param in spec.parameters.items():
        if isinstance(param, DimensionParameter):
            source = _Source(name=name, kind="values")
            if param.model in unpublished:
                source.state, source.error = "error", unpublished[param.model]
            elif param.model not in models:
                source.state, source.error = "no_access", NO_ACCESS
            else:
                # The other filters on the model narrow the list; its own value never does.
                filters = tuple(
                    _filter(other, resolved.parameters[key])
                    for key, other in spec.parameters.items()
                    if key != name
                    and isinstance(other, DimensionParameter)
                    and other.model == param.model
                    and resolved.parameters[key].value is not None
                )
                try:
                    sql = compile_dimension_values(
                        models[param.model], param.dimension, filters, limit=MAX_OPTIONS + 1
                    )
                except SemanticError as exc:
                    source.state, source.error = "error", str(exc)
                else:
                    source.current = _Statement(
                        sql=sql, parameters=None, limit=MAX_OPTIONS + 1, sources=[name]
                    )
            out.append(source)
            continue
        if isinstance(param, SelectParameter):
            source = _Source(name=name, kind="options", query=param.options)
        elif isinstance(param, RangeParameter) and param.bounds is not None:
            source = _Source(name=name, kind="bounds", query=param.bounds, limit=1)
        else:
            continue
        if _binds(source.query.params) & pending:
            source.waiting = True
        else:
            source.current = _source_statement(spec, source, resolved)
        out.append(source)
    return out


def _source_statement(spec: DashboardSpec, source: _Source, resolved: Resolved) -> _Statement:
    bound, _ = bind(spec, source.query.params, resolved.parameters)
    return _Statement(
        sql=source.query.sql, parameters=bound, limit=source.limit, sources=[source.name]
    )


def _filter(param: DimensionParameter, resolved: ResolvedParameter) -> DimensionFilter:
    if param.multiple:
        return DimensionFilter(dimension=param.dimension, op="in", values=resolved.value)
    return DimensionFilter(dimension=param.dimension, op="eq", values=(resolved.value,))


def _limit(w: _Widget) -> int:
    """The rows ``w`` reads: a chart over time up to LINE_LIMIT, a scatter's points up to
    SCATTER_LIMIT, else up to TABLE_LIMIT."""
    chart = w.chart
    if chart is not None and chart.type in (*SHAPED_TYPES, "pivot"):
        return chart.limits.rows
    if _paged(w):
        return _page_size(w)
    long = chart is not None and (
        chart.type in ("line", "area")
        or (chart.type == "combo" and (chart.x is None or chart.x.kind != "category"))
    )
    cap = LINE_LIMIT if long else TABLE_LIMIT
    if chart is not None and chart.type == "scatter":
        cap = SCATTER_LIMIT
    rows = w.chart.limits.rows if w.chart is not None else None
    return min(rows or cap, cap)


def _jsonable(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    raise TypeError(f"{type(value).__name__} is not JSON")


# ── Running ───────────────────────────────────────────────────────────────────


async def stream(
    run: Plan, factory: async_sessionmaker[AsyncSession], polaris: Any
) -> AsyncIterator[str]:
    """The view as server-sent events. Closing it cancels what is still running."""
    events: asyncio.Queue[dict | None] = asyncio.Queue()
    task = asyncio.create_task(_Runner(run, factory, polaris, events.put_nowait).run())
    try:
        while True:
            try:
                event = await asyncio.wait_for(events.get(), PING_S)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            if event is None:
                break
            yield f"data: {json.dumps(event, default=_jsonable)}\n\n"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class _Runner:
    def __init__(
        self,
        run: Plan,
        factory: async_sessionmaker[AsyncSession],
        polaris: Any,
        emit: Callable[[dict | None], None],
    ) -> None:
        self.plan = run
        self.factory = factory
        self.polaris = polaris
        self.emit = emit
        self.started = time.monotonic()
        self.batches = 0
        self.parked: list[_Statement] = []
        # Looked up once for the view, by _execute, rather than for each statement.
        self.workspace: Workspace | None = None
        self.user: User | None = None
        self.prepared: query_submit.Prepared | None = None
        self.rounds: asyncio.TaskGroup | None = None

    @contextlib.asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """A session of the run's own, holding the viewer's delegation if any."""
        async with self.factory() as db:
            delegation.bind(db, self.plan.delegation)
            yield db

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    async def run(self) -> None:
        outcome = "failed"
        try:
            self.emit(_start(self.plan))
            for w in self.plan.widgets:
                if w.state is not None:
                    self._send(w)
            for source in self.plan.sources:
                if source.state is not None:
                    self._send_source(source)
            # A round for what the view plans now, and one more for whatever waits
            # for a required select's first option, once it is in.
            async with asyncio.TaskGroup() as self.rounds:
                self.rounds.create_task(self._execute(list(self.plan.statements)))
            outcome = "done"
            self.emit(self._done())
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            logger.exception("Dashboard run %s failed", self.plan.run_id)
            self.emit({"type": "error", "message": "The dashboard could not be run."})
        finally:
            await asyncio.shield(self._cancel_unfinished())
            record_dashboard_run(outcome, time.monotonic() - self.started)
            self.emit(None)

    async def _execute(self, statements: list[_Statement]) -> None:
        if statements and self.prepared is None:
            async with self.session() as db:
                self.workspace = await db.get(Workspace, self.plan.workspace_id)
                self.user = await db.get(User, self.plan.user_id)
                self.prepared = await query_submit.prepare(db, self.workspace, self.user)
        limit = asyncio.Semaphore(max(1, settings.dashboard_max_inflight))

        async def submit(statement: _Statement) -> None:
            async with limit:
                await self._submit(statement)

        async with asyncio.TaskGroup() as group:
            for statement in statements:
                group.create_task(submit(statement))

        parked = [s for s in statements if s in self.parked]
        if parked:
            waiting = sorted({w for s in parked for w in s.widgets})
            self.emit({"type": "compute", "state": "starting", "widgets": waiting})

        sending: dict[uuid.UUID, list[_Statement]] = {}
        for statement in statements:
            if statement.agent_id is not None:
                sending.setdefault(statement.agent_id, []).append(statement)
        async with asyncio.TaskGroup() as group:
            for agent_id, waiting in sending.items():
                group.create_task(self._send_to(agent_id, waiting))
            for statement in parked:
                group.create_task(self._await_parked(statement))

    async def _submit(self, statement: _Statement) -> None:
        # Publishing checks a file's SQL. A preview or a draft is run before that. SQL
        # compiled from a model carries no parameters and needs no check.
        if self.plan.unpublished_file and statement.parameters is not None:
            if problem := sql_problem(statement.sql):
                self._fail(statement, problem)
                return
        tags = {"dashboard": str(self.plan.dashboard["name"])}
        if statement.widgets:
            tags["widget"] = ",".join(statement.widgets)[:256]
        if statement.sources:
            tags["dashboard.parameter"] = ",".join(statement.sources)[:256]
        tags["dashboard.run"] = str(self.plan.run_id)
        if self.plan.dashboard.get("preview"):
            # Not which one: a preview is its maker's, and History is the workspace's.
            tags["dashboard.preview"] = "true"
        body = QueryCreate(
            id=statement.id,
            sql=statement.sql,
            parameters=statement.parameters or None,
            use_cache=self.plan.use_cache,
            tags=tags,
        )
        async with self.session() as db:
            # Into this session without loading them again.
            workspace = await db.merge(self.workspace, load=False)
            user = await db.merge(self.user, load=False)
            try:
                query = await query_submit.submit_query(
                    db,
                    workspace,
                    body,
                    user,
                    self.polaris,
                    origin="dashboard",
                    client=self.plan.client,
                    dispatch=False,
                    prepared=self.prepared,
                )
            except HTTPException as exc:
                self._fail(statement, _refusal(exc))
                return
            if query.status == "done":
                await self._read(db, statement, None)
            elif query.agent_id is None:
                self.parked.append(statement)
            else:
                statement.agent_id = query.agent_id

    async def _send_to(self, agent_id: uuid.UUID, statements: list[_Statement]) -> None:
        async with self.session() as db:
            agent = await db.get(Agent, agent_id)
            batched = agent is not None and agent_supports_feature(
                agent.capabilities, BATCH_DISPATCH
            )
        lanes = max(1, settings.dashboard_max_inflight)
        if batched:
            # As few batches as the limit allows: each opens a connection, a new
            # database that verifies every extension it loads (~0.5 s of CPU on a
            # 2-vCPU agent), and a dashboard's reads are mostly far cheaper than
            # that. Each read still runs on all of the connection's threads.
            most = min(settings.dashboard_batch_max_queries, query_service.BATCH_MAX_QUERIES)
            groups = _deal(statements, math.ceil(len(statements) / max(1, most)))
        else:
            groups = [[s] for s in statements]
        async with asyncio.TaskGroup() as group:
            for lane in _deal(groups, min(lanes, len(groups))):
                group.create_task(self._lane(lane, batched))

    async def _lane(self, groups: list[list[_Statement]], batched: bool) -> None:
        """Send each group once the one before it has finished: a group is one
        batch where the agent runs batches, otherwise one query."""
        async with self.session() as db:
            for group in groups:
                queries = [await db.get(Query, s.id) for s in group]
                # Read now: each wait rolls the session back, which expires the rows.
                waits = [_wait_s(q) for q in queries]
                with contextlib.ExitStack() as stack:
                    waiters = [
                        stack.enter_context(query_service.completion_waiter(q.id)) for q in queries
                    ]
                    outcomes = await query_service.dispatch_batch(db, queries)
                    if batched:
                        self.batches += 1
                    aborted: list[_Statement] = []
                    for statement, query, outcome, waiter, wait in zip(
                        group, queries, outcomes, waiters, waits, strict=True
                    ):
                        if outcome is not None:
                            await self._refuse(db, statement, query, outcome)
                            continue
                        await await_query_done(db, query, wait, done=waiter)
                        if batched and await _aborted(db, statement):
                            aborted.append(statement)
                            continue
                        await self._read(db, statement, waiter.result_parquet)
                for statement in aborted:
                    await self._again(db, statement)

    async def _again(self, db: AsyncSession, statement: _Statement) -> None:
        """Send a read its batch never ran once more, on its own.

        A batch stops when one of its reads leaves the connection unusable, and
        the agent fails the reads after it with ``batch_aborted`` without running
        them. Each goes again as a new query, so History keeps the aborted run as
        it ended. A second failure is the widget's error.
        """
        statement.id, statement.agent_id = uuid.uuid4(), None
        await self._submit(statement)
        if statement.finished:
            return
        if statement in self.parked:
            await self._await_parked(statement)
            return
        query = await db.get(Query, statement.id)
        wait = _wait_s(query)
        with query_service.completion_waiter(query.id) as waiter:
            try:
                await query_service.dispatch_query(db, query)
            except ValueError as exc:
                await self._refuse(db, statement, query, exc)
                return
            await await_query_done(db, query, wait, done=waiter)
            await self._read(db, statement, waiter.result_parquet)

    async def _await_parked(self, statement: _Statement) -> None:
        async with self.session() as db:
            query = await db.get(Query, statement.id)
            await await_query_done(db, query, _wait_s(query))
            await self._read(db, statement, None)

    async def _refuse(
        self, db: AsyncSession, statement: _Statement, query: Query, refusal: ValueError
    ) -> None:
        """Record a run its dispatch refused, as the REST path records one."""
        query.status, query.error = "failed", str(refusal)
        query.finished_at = datetime.now(UTC)
        await db.commit()
        self._fail(statement, None if isinstance(refusal, GrantDenied) else str(refusal))

    async def _read(self, db: AsyncSession, statement: _Statement, inline: bytes | None) -> None:
        query = await db.get(Query, statement.id)
        statement.cache, statement.duration_ms = query.cache_status, query.duration_ms
        statement.row_count = query.row_count or 0
        if query.status == "done":
            try:
                if inline is not None:
                    statement.page = await query_service.page_from_parquet(
                        query, inline, limit=statement.limit
                    )
                else:
                    statement.page = await query_service.fetch_result_page(
                        db, query, limit=statement.limit
                    )
            except HTTPException as exc:
                self._fail(statement, _refusal(exc))
                return
            self._finish(statement)
        elif query.status == "failed":
            self._fail(statement, query.error or "The query failed.")
        elif query.status == "cancelled":
            self._fail(statement, "The query was cancelled.")
        else:
            await query_service.cancel_query(db, query)
            self._fail(statement, "The query did not finish in time.")

    def _fail(self, statement: _Statement, message: str | None) -> None:
        """``message`` None: the viewer may not read what it reads."""
        statement.error = message or NO_ACCESS
        statement.no_access = message is None
        self._finish(statement)

    def _finish(self, statement: _Statement) -> None:
        statement.finished = True
        for w in self.plan.widgets:
            if not w.sent and statement in w.statements():
                if all(s.finished for s in w.statements()):
                    self._send(w)
        for source in self.plan.sources:
            if not source.sent and source.current is statement:
                self._send_source(source)

    def _send_source(self, source: _Source) -> None:
        source.sent = True
        event = _parameter_event(source, self.plan)
        if source.name not in self.plan.pending:
            self.emit(event)
            return
        # A required select with no value takes its first option, or none at all.
        first = (event["options"] or [{}])[0].get("value")
        event["value"] = first if isinstance(first, str | int | float | bool) else None
        self.emit(event)
        statements = _released(self.plan, source.name, event["value"])
        for w in self.plan.widgets:
            if not w.sent and not w.waiting and w.state is not None:
                self._send(w)
        if statements:
            self.rounds.create_task(self._execute(statements))

    def _send(self, w: _Widget) -> None:
        w.sent = True
        event = _widget_event(w, self.plan)
        event["timing"] = {"elapsed_ms": self.elapsed_ms()}
        if w.current is not None and w.current.duration_ms is not None:
            event["timing"]["query_ms"] = w.current.duration_ms
        record_dashboard_widget(event["state"], event.get("cache"))
        self.emit(event)

    def _done(self) -> dict:
        states: dict[str, int] = {}
        for w in self.plan.widgets:
            state = w.state or _state_of(w)
            states[state] = states.get(state, 0) + 1
        hits = sum(1 for s in self.plan.statements if s.cache == "hit")
        return {
            "type": "done",
            "elapsed_ms": self.elapsed_ms(),
            "widgets": states,
            "statements": len(self.plan.statements),
            "cache_hits": hits,
            "batch": {"used": self.batches > 0, "batches": self.batches},
        }

    async def _cancel_unfinished(self) -> None:
        unfinished = [s for s in self.plan.statements if not s.finished]
        if not unfinished:
            return
        try:
            async with self.session() as db:
                for statement in unfinished:
                    query = await db.get(Query, statement.id)
                    if query is not None and query.status not in _TERMINAL:
                        await query_service.cancel_query(db, query)
        except Exception:
            logger.exception("Could not cancel the queries of dashboard run %s", self.plan.run_id)


def _deal(items: list, count: int) -> list[list]:
    """``items`` dealt in turn into ``count`` parts, so the top of the page comes
    first in every part."""
    return [items[i::count] for i in range(count)]


async def _aborted(db: AsyncSession, statement: _Statement) -> bool:
    """Whether the agent skipped this read because its batch broke."""
    query = await db.get(Query, statement.id)
    return query.status == "failed" and query.error == query_service.BATCH_ABORTED


def _wait_s(query: Query) -> float:
    return (query.timeout_s or QueryCreate.model_fields["timeout_s"].default) + WAIT_MARGIN_S


def _refusal(exc: HTTPException) -> str | None:
    """What to tell the viewer about a refused run; None when it is a grant."""
    detail = exc.detail
    if isinstance(detail, dict):
        if detail.get("error") == "grant_denied":
            return None
        return str(detail.get("detail") or detail.get("error"))
    return str(detail)


# ── Events ────────────────────────────────────────────────────────────────────


def _window(window: Window | None) -> dict | None:
    if window is None:
        return None
    return {"start": window.start, "end": window.end, "text": window.text}


def _start(run: Plan) -> dict:
    return {
        "type": "start",
        "run_id": run.run_id,
        "dashboard": run.dashboard,
        "today": run.today,
        "timezone": run.timezone,
        "parameters": [
            {
                "name": p.name,
                "type": p.type,
                "value": p.value,
                "window": _window(p.window),
                **({"note": p.note} if p.note else {}),
            }
            for p in run.resolved.parameters.values()
        ],
        "widgets": [w.id for w in run.widgets],
    }


def _parameter_event(source: _Source, run: Plan) -> dict:
    """A parameter's choices: its ``options``, each a ``value`` and maybe a ``label``,
    or a range's ``bounds``."""
    event: dict = {
        "type": "parameter",
        "name": source.name,
        "state": "ok",
        "options": None,
        "bounds": None,
        "truncated": False,
    }
    statement = source.current
    error = source.error or (statement.error if statement is not None else None)
    if error is not None:
        no_access = source.state == "no_access" or (statement is not None and statement.no_access)
        return {**event, "state": "no_access" if no_access else "error", "error": error}
    rows = statement.page.rows if statement.page is not None else []
    columns = statement.page.columns if statement.page is not None else []
    if source.kind == "bounds":
        return _bounds(event, run.spec.parameters[source.name], rows, columns)
    if "value" not in columns:
        return {
            **event,
            "state": "error",
            "error": "The options query has no value column; name the column of choices value.",
        }
    options = []
    for row in rows[:MAX_OPTIONS]:
        if row["value"] is None:
            continue
        option = {"value": row["value"]}
        if row.get("label") is not None:
            option["label"] = str(row["label"])
        options.append(option)
    return {**event, "options": options, "truncated": statement.row_count > MAX_OPTIONS}


def _bounds(event: dict, param: RangeParameter, rows: list[dict], columns: list[str]) -> dict:
    """A range's narrowed ends, inside the file's own min and max."""
    if "min" not in columns or "max" not in columns:
        return {
            **event,
            "state": "error",
            "error": "The bounds query needs a min and a max column.",
        }
    ends = [_number(rows[0][c]) if rows else None for c in ("min", "max")]
    if None in ends:
        return {**event, "state": "error", "error": "The bounds query returned no min and max."}
    lo, hi = max(float(ends[0]), param.min), min(float(ends[1]), param.max)
    if param.whole:
        lo, hi = math.ceil(lo), math.floor(hi)
    if lo > hi:
        return {
            **event,
            "state": "error",
            "error": f"The bounds {_plain(float(ends[0]))} to {_plain(float(ends[1]))} lie "
            f"outside the range's {_plain(param.min)} to {_plain(param.max)}.",
        }
    return {**event, "bounds": {"min": lo, "max": hi}}


def _state_of(w: _Widget) -> str:
    current = w.current
    if current is None or any(s.no_access for s in w.statements()):
        return "no_access"
    if current.error or (w.records is not None and w.totals.error):
        return "error"
    if w.records is not None:
        # No rows still shows the table and its search box.
        return "ok"
    if w.view is not None and current.page is not None:
        # A search that matches nothing still shows the table and its search box.
        return "ok"
    return "ok" if current.page is not None and current.page.rows else "empty"


def _widget_event(w: _Widget, run: Plan) -> dict:
    resolved = w.resolved
    event: dict[str, Any] = {
        "type": "widget",
        "id": w.id,
        "state": w.state or _state_of(w),
        "scope": {
            "window": _window(resolved.window),
            "compare_window": _window(resolved.compare),
            "applied": list(resolved.applied),
            "skipped": [{"parameter": s.parameter, "reason": s.reason} for s in resolved.skipped],
        },
    }
    drilling = None if w.records is not None else _drill_of(w, run)
    if drilling is not None:
        event["drill"] = drilling
    if event["state"] in ("error", "no_access"):
        event["error"] = w.error or next((s.error for s in w.statements() if s.error), None)
        return event
    if w.records is not None:
        return {**event, **_records_rows(w)}
    if _has_records(w.widget):
        event["records"] = True

    current = w.current
    page = current.page
    limit = _limit(w)
    if len(page.rows) > limit:
        # A statement shared with a widget that reads more, a table with a line.
        page = page.model_copy(update={"rows": page.rows[:limit]})
    records = page.rows
    if w.chart.type == "pivot":
        # The rows are its cells; the totals around them only the grid shows.
        leaves = [r for r in records if int(r[shape.GROUPING]) == 0]
        page = page.model_copy(update={"rows": leaves})
    authoring = run.unpublished_file
    columns, data, chart, left_out = drawn(w.widget, w.chart, page, authoring=authoring)
    names = [c["name"] for c in columns]
    warnings = list(w.compiled.warnings) if w.compiled else []
    warnings.extend(left_out)
    warnings.extend(_cut(w, current.row_count, len(page.rows)))
    if w.widget.query is not None and resolved.window is not None and chart.type != "waterfall":
        warnings.extend(_partial(chart, names, data, resolved.window))
    event.update(
        rows={
            "columns": columns,
            "data": data,
            "truncated": current.row_count > len(page.rows),
            "query_id": current.id,
        },
        chart=chart.model_dump(mode="json"),
        cache=current.cache,
        sql=current.sql,
        warnings=warnings,
    )
    if w.compiled is not None:
        event["definitions"] = w.compiled.definitions_used
    if chart.type == "table":
        event["table"] = _table_extras(w, records, names, warnings)
        event["rows"]["truncated"] = event["table"]["matched"] > len(data)
    elif chart.type == "pivot":
        event["pivot"], cut = _grid(w.widget, records)
        event["rows"]["truncated"] = bool(cut)
        warnings.extend(cut)
    if chart.type == "kpi":
        holds = chart.target is None or _target_holds(w, run)
        event.update(kpi_extras(w.widget, chart, names, data, warnings, w.spark, holds))
    if w.previous is not None:
        if w.previous.page is None:
            warnings.append(f"The comparison could not be read: {w.previous.error}")
        else:
            event["compare"] = _compare(w, data, names, w.previous.page)
    return event


def _has_records(widget: DataWidget) -> bool:
    """Whether the rows behind one of the widget's marks can be asked for."""
    through = widget.drill_through
    if widget.query is not None:
        return through is None or through.records
    return through is not None and through.sql is not None


def _records_rows(w: _Widget) -> dict:
    """One page of the rows behind a mark, as a table, and how many there are."""
    page, counted = w.current.page, w.totals.page.rows
    names = [c for c in page.columns if not c.startswith(shape.HIDDEN)]
    types = {c.name: c.type for c in page.column_schema or []}
    # Counts are BIGINT, which a result page may send as text.
    total, matched = (
        int(counted[0][key]) if counted else 0 for key in (shape.TOTAL, shape.MATCHED)
    )
    return {
        "records": True,
        "rows": {
            "columns": [{"name": n, "type": types.get(n), "role": None} for n in names],
            "data": [[row.get(n) for n in names] for row in page.rows],
            "truncated": matched > len(page.rows),
            "query_id": w.current.id,
        },
        "table": {
            "matched": matched,
            "total": total,
            "page": w.view.page,
            "page_size": RECORDS_PAGE,
            "viewed": True,
            "totals": None,
            "stats": {},
        },
        "cache": w.current.cache,
        # Without the paging, so that it can be opened and run on.
        "sql": w.compiled.sql if w.compiled else w.resolved.sql,
        "warnings": [],
    }


def _drill_of(w: _Widget, run: Plan) -> dict | None:
    """Where a widget's drill stands and where it can go next, or None for a widget
    that cannot be drilled into."""
    kind = drill.axis(w.widget)
    model = run.models.get(w.widget.query.model) if kind else None
    if model is None:
        return None
    query = w.widget.query
    trail = w.resolved.trail

    def labelled(name: str) -> dict:
        dimension = model.dimensions.get(name)
        return {"name": name, "label": (dimension and dimension.label) or name}

    def grained(grain: str) -> dict:
        return {"name": grain, "label": grain.capitalize()}

    by: list[dict] = []
    if kind == drill.TIME:
        column = query.grain
        try:
            down = drill.finer(query.grain, time_grains(model, query.metrics))
        except SemanticError:
            down = None
        following = grained(down) if down else None
    else:
        column = query.dimensions[0]
        taken = drill.used(w.widget, trail)
        level = drill.following(w.widget, taken)
        following = labelled(level) if level else None
        legal = None
        for metric in query.metrics:
            offered = set(_reachable(run.models)(query.model, metric))
            legal = offered if legal is None else legal & offered
        by = sorted(
            (
                labelled(name)
                for name in (legal or set()) - taken
                if model.dimensions[name].kind != "time"
            ),
            key=lambda d: d["label"].lower(),
        )
    if not (trail or following or by):
        return None
    return {
        "kind": kind,
        "column": column,
        "dimensions": list(query.dimensions),
        "grain": query.grain,
        "trail": [
            {
                **(grained(c.on) if kind == drill.TIME else labelled(c.on)),
                "value": c.value,
            }
            for c in trail
        ],
        "next": following,
        "by": by,
    }


def _table_extras(w: _Widget, records: list, names: list[str], warnings: list[str]) -> dict:
    """What a table says beyond the rows it was given: how many there are and match,
    which page this is, its totals, and each ranged column's lowest and highest."""
    paged = _paged(w)
    first = records[0] if records else {}
    # Counts are BIGINT, which a result page may send as text.
    matched = int(first.get(shape.MATCHED, 0)) if paged else w.current.row_count
    total = int(first[shape.TOTAL]) if paged and first else None
    stats = {}
    if paged:
        for i, name in enumerate(_ranged(w.widget)):
            low, high = first.get(f"_dh_lo_{i}"), first.get(f"_dh_hi_{i}")
            if low is not None and high is not None:
                stats[name] = [low, high]
    totals = None
    if w.totals is not None:
        if w.totals.page is None:
            warnings.append(f"The totals could not be read: {w.totals.error}")
        elif w.totals.page.rows:
            row = w.totals.page.rows[0]
            totals = {name: row[name] for name in names if name in row}
    return {
        "matched": matched,
        "total": total if paged else w.current.row_count,
        "page": w.view.page if w.view else 1,
        "page_size": w.widget.page_size or TABLE_LIMIT,
        "viewed": w.view is not None,
        "totals": totals,
        "stats": stats,
    }


def _grid(widget: PivotWidget, records: list) -> tuple[dict, list[str]]:
    """A pivot's grid, and what did not fit on it."""
    rows, across, values = widget.layout()
    grid = shape.lay_out(records, rows=rows, across=across, values=values)
    notes: list[str] = []
    first = records[0] if records else {}
    columns, lines = int(first.get("_dh_col_count", 0)), int(first.get("_dh_line_count", 0))
    if columns > len(grid["columns"]):
        notes.append(
            f"Showing the first {len(grid['columns']):,} of {columns:,} columns across; a pivot "
            f"draws at most {PIVOT_COLUMNS} cells to a row."
        )
    drawn_lines = sum(1 for line in grid["lines"] if len(line["keys"]) == len(rows))
    if lines > drawn_lines:
        notes.append(f"Showing the first {drawn_lines:,} of {lines:,} rows.")
    return grid, notes


#: The most points a sparkline draws.
SPARK_POINTS = 200


#: Aggregations whose result does not grow with the rows read.
_ANY_SLICE = frozenset({"avg", "min", "max"})


def _target_holds(w: _Widget, run: Plan) -> bool:
    """Whether the number a file gives as a kpi's target measures this view.

    An average, a lowest or a highest value means the same over any rows. A sum or
    a count grows with them, so its target holds only where the widget reads what
    it reads before anything is chosen. An SQL widget's number is taken to grow too.
    """
    query = w.widget.query
    if query is not None:
        metric = run.models[query.model].metrics.get(query.metrics[0])
        if metric is not None and metric.agg in _ANY_SLICE:
            return True
    if run.defaults is None:
        run.defaults = resolve(
            run.spec, run.chosen, today=run.today, reachable=_reachable(run.models)
        )
    return _reads(w.resolved) == _reads(run.defaults.widgets[w.id])


def _reads(resolved: ResolvedWidget) -> tuple:
    """The choices that decide which rows a widget reads."""
    window = resolved.window
    return (
        resolved.query.filters if resolved.query else None,
        (window.start, window.end) if window else None,
        dict(resolved.sql_params or {}),
    )


def kpi_extras(
    widget: DataWidget,
    chart: ChartSpec,
    names: list[str],
    data: list[list],
    warnings: list[str],
    spark: _Statement | None = None,
    holds: bool = True,
) -> dict:
    """A kpi's target and its history, where its file asks for them. ``spark`` is the
    history of a query widget, asked on its own; ``holds`` is false where the file's
    target does not measure this view. A target column is read with the number, so it
    always does."""
    columns = getattr(widget, "columns", None)
    out: dict[str, Any] = {}

    def cell(name: str | None) -> object:
        return data[0][names.index(name)] if data and name in names else None

    target = chart.target
    column = getattr(columns, "target", None)
    if column is not None:
        if column not in names:
            warnings.append(f"The target column {column} is not in the result.")
        target = cell(column)
    goal = _number(target)
    if goal is not None:
        value = _number(cell(chart.y[0].field))
        applies = holds or column is not None
        share = None
        if applies and value is not None and goal != 0:
            share = round(float(value / goal), 6)
        out["target"] = {"value": float(goal), "share": share, "applies": applies}

    if chart.sparkline is None:
        return out
    x: list[object] = []
    y: list[object] = []
    grain: str | None = None
    column = getattr(columns, "sparkline", None)
    if column is not None:
        history = cell(column)
        if column not in names:
            warnings.append(f"The sparkline column {column} is not in the result.")
        elif history is not None and not isinstance(history, list):
            warnings.append(f"{column} is not a list, so it draws no sparkline.")
        else:
            y = list(history or [])
    elif spark is not None:
        if spark.page is None:
            warnings.append(f"The sparkline could not be read: {spark.error}")
        else:
            grain, measure = widget.sparkline.grain, chart.y[0].field
            rows = list(reversed(spark.page.rows))
            x = [row.get(grain) for row in rows]
            y = [row.get(measure) for row in rows]
    if len(y) > 1:
        out["sparkline"] = {
            "grain": grain,
            "x": x[-SPARK_POINTS:],
            "y": [None if _number(v) is None else float(_number(v)) for v in y[-SPARK_POINTS:]],
        }
    return out


def _cut(w: _Widget, row_count: int, read: int) -> list[str]:
    """Why a chart may not draw every row: what its SQL returned past the rows
    read, or a query that stopped at the limit its file did not set."""
    if w.chart is None or w.chart.type in ("kpi", "gauge", "table", "pivot"):
        return []
    if w.widget.sql is not None or _shaped(w):
        if row_count > read:
            return [f"Showing the first {read:,} of {row_count:,} rows; the chart is incomplete."]
        return []
    query = w.resolved.query
    if w.widget.query.limit is None and query is not None and row_count >= (query.limit or 0):
        return [
            f"The query stopped at its {query.limit:,}-row limit, so the chart may be "
            "incomplete; a coarser grain or a filter reads fewer rows."
        ]
    return []


def drawn(
    widget: DataWidget, chart: ChartSpec, page: RowsPageOut, *, authoring: bool = False
) -> tuple[list[dict], list[list], ChartSpec, list[str]]:
    """A widget's columns, rows and chart as a view sends them, and what was left out.

    The chart comes back as a copy holding the series drawn and their colours. A
    time axis's rows come oldest first: a metric query has no order of its own,
    and whatever reads the rows, the table view or a model's first few, reads
    them in time order. A number axis's rows come smallest first. Other rows keep
    the query's order.

    An SQL line's axis kind follows its column's type, which only the result
    knows: a week number draws as numbers, a date as time, a name as categories.

    While ``authoring``, a preview or a draft, it also says which of the series'
    own colours are hard to see or to tell apart."""
    chart = chart.model_copy(deep=True)
    typed = ("line", "area", "combo", "scatter", "heatmap")
    if widget.sql is not None and chart.type in typed and chart.x:
        types = {c.name: c.type for c in page.column_schema or []}
        values = (row.get(chart.x.field) for row in page.rows)
        chart.x.kind = _x_kind(types.get(chart.x.field), values)
    columns = (
        _shaped_columns(widget, chart, page)
        if chart.type in SHAPED_TYPES
        else _columns(widget, chart, page)
    )
    names = [c["name"] for c in columns]
    data = [[row.get(name) for name in names] for row in page.rows]
    left_out: list[str] = []
    if chart.top is not None:
        note = _cut_categories(chart, page)
        if note:
            left_out.append(note)
    known = set(names)
    # A histogram and a boxplot summarise their value column, which the statistics
    # read their format from.
    if chart.type == "histogram":
        known.add(chart.x_measure.field)
    elif chart.type == "boxplot":
        known.add(chart.y[0].field)
    unknown = [name for name in widget.formats if name not in known]
    if unknown:
        left_out.append(f"formats names {few(unknown)}, which the result does not have.")
    if isinstance(widget, TableWidget):
        named = [*widget.column_options, *(rule.when.column for rule in widget.color_rules)]
        if missing := [name for name in dict.fromkeys(named) if name not in known]:
            left_out.append(
                f"column_options or color_rules name {few(missing)}, which the result does "
                "not have."
            )
    if widget.interactions is not None:
        clicked = widget.interactions.set.values()
        if missing := [name for name in dict.fromkeys(clicked) if name not in known]:
            left_out.append(
                f"interactions.set names {few(missing)}, which the result does not have."
            )
    if chart.markers:
        types = {c.name: c.type for c in page.column_schema or []}
        chart.markers, notes = _markers(chart.markers, names, types)
        left_out.extend(notes)
    if chart.facet is not None:
        chart.facet, note = _panels(chart.facet, names, data)
        if note:
            left_out.append(note)
    if chart.series is not None:
        ranked = _ranked(chart, names, data)
        chart.series.keys, dropped = _series(ranked, chart.limits.series)
        chart.styles, notes = _styles(widget, chart, names, data)
        _named_colours(widget, chart, chart.series.keys)
        # The palette's colours go to the largest series without a colour of their
        # own; the rest draw grey.
        size = len(chart.palette) if chart.palette else MAX_SERIES
        own = {k for k, style in chart.styles.items() if style.color}
        plain = [k for k in ranked[: chart.limits.series] if k not in own]
        coloured = plain[:size]
        chart.colors = _colors(chart.series.field, coloured, size)
        if dropped:
            left_out.append(
                f"Showing the {len(chart.series.keys)} largest of {len(ranked)} series; "
                "the table view has them all."
            )
        left_out.extend(notes)
        if len(plain) > len(coloured):
            column = getattr(getattr(widget, "columns", None), "color", None)
            if column:
                left_out.append(
                    f"Colours go to the {len(coloured)} largest of the {len(plain)} series "
                    f"{column} gives no colour; the rest are grey."
                )
            else:
                line = chart.type in ("line", "area") and widget.sql is not None
                left_out.append(
                    f"Colours go to the {len(coloured)} largest of {len(plain)} series; the "
                    "rest are grey." + (" A color column colours them all." if line else "")
                )
    elif chart.type == "pie":
        note = _slice_colours(widget, chart, names, data)
        if note:
            left_out.append(note)
    elif chart.type == "waterfall":
        _named_colours(widget, chart, ["increase", "decrease", "total"])
    elif chart.type in SHAPED_TYPES:
        if chart.type == "sankey" and shape.UNUSED in page.columns:
            # Shaping made a row per flow, whatever the levels were called.
            chart.levels = ["source", "target"]
        note = _shaped_colours(widget, chart, names, data)
        if note:
            left_out.append(note)
        left_out.extend(_shaped_notes(chart, names, data, page))
    elif chart.type not in ("kpi", "gauge", "table"):
        _named_colours(widget, chart, [m.field for m in chart.y])
        single = chart.type in ("bar", "funnel") and len(chart.y) == 1
        if single and chart.x is not None and chart.x.field in names:
            _point_colours(widget, chart, names, data)
    if authoring:
        styles = {**chart.points, **chart.styles}
        left_out.extend(
            colour_problems(
                {k: (st.color, st.dash or "solid") for k, st in styles.items() if st.color}
            )
        )
    if chart.x is not None and chart.x.kind != "category" and chart.x.field in names:
        at = names.index(chart.x.field)
        order = _in_time if chart.x.kind == "time" else _in_number
        data.sort(key=lambda row: order(row[at]))
    elif chart.type in ("bar", "pie") and chart.x is not None and chart.x.field in names:
        _sort_categories(widget, chart, names, data)
    left_out.extend(_axis_notes(chart, names, data))
    left_out.extend(_shape_notes(widget, chart, names, data, authoring))
    return columns, data, chart, left_out


def _label(value: object) -> str:
    return "" if value is None else str(value)


def _slice_colours(
    widget: DataWidget, chart: ChartSpec, names: list[str], data: list[list]
) -> str | None:
    """A colour slot per slice, chosen by its name, and the colours named for any.
    The Other slice takes neither, so it draws neutral."""
    if chart.x.field not in names:
        return None
    at = names.index(chart.x.field)
    # Before the file's sort, the rows are largest first.
    labels = list(dict.fromkeys(_label(row[at]) for row in data))
    rolled = chart.top is not None and chart.top.other and labels
    if rolled and labels[-1] in ("Other", "Other (rest)"):
        labels = labels[:-1]
    _point_colours(widget, chart, names, data)
    plain = [label for label in labels if label not in chart.points]
    size = len(chart.palette) if chart.palette else MAX_SERIES
    chart.colors = _colors(chart.x.field, plain[:size], size)
    if len(plain) > size:
        return f"Colours go to the {size} largest of {len(plain)} slices; the rest are grey."
    return None


def _shape_notes(
    widget: DataWidget,
    chart: ChartSpec,
    names: list[str],
    data: list[list],
    authoring: bool,
) -> list[str]:
    """What a pie, funnel, waterfall, gauge or radar cannot show of these rows."""
    if chart.type not in ("pie", "funnel", "waterfall", "gauge", "radar") or not data:
        return []
    notes: list[str] = []
    ys = [names.index(m.field) for m in chart.y if m.field in names]
    values = [_number(row[j]) for row in data for j in ys]
    negative = sum(1 for v in values if v is not None and v < 0)
    at = names.index(chart.x.field) if chart.x is not None and chart.x.field in names else None
    if chart.type in ("pie", "funnel") and negative:
        what = "slice" if chart.type == "pie" else "stage"
        below = f"{what}s are" if negative > 1 else f"{what} is"
        notes.append(f"{negative} {below} below 0, which a {chart.type} does not draw.")
    if chart.type == "pie":
        if at is not None and len({row[at] for row in data}) < len(data):
            notes.append(f"{chart.x.field} repeats, so some slices share a name.")
        summed = chart.top is None or chart.top.other
        if authoring and widget.query is not None and widget.other is None and not summed:
            notes.append(
                f"A pie shows shares of a whole, and {chart.y[0].label} does not add up "
                "across categories."
            )
    if chart.type == "waterfall":
        missing = sum(1 for v in values if v is None)
        if missing:
            have = "steps have" if missing > 1 else "step has"
            notes.append(f"{missing} {have} no value and count as 0.")
        if at is not None:
            steps = {_label(row[at]) for row in data}
            unknown = [name for name in chart.totals if name not in steps]
            if unknown:
                notes.append(f"totals names {few(unknown)}, which is not a step.")
    if chart.type == "gauge" and values and values[0] is not None:
        value = float(values[0])
        for end, past, limit in (
            ("max", value > chart.maximum, chart.maximum),
            ("min", value < chart.minimum, chart.minimum),
        ):
            if past:
                notes.append(f"{_plain(value)} is past the gauge's {end} of {_plain(limit)}.")
    if chart.type == "radar":
        axes = len({row[at] for row in data}) if at is not None else 0
        if axes < 3:
            notes.append("A radar needs three axes or more to make a shape.")
        elif axes > MAX_AXES:
            notes.append(f"Showing {MAX_AXES} of {axes} axes; the table view has them all.")
        if negative:
            notes.append("Values below 0 draw at the centre of the radar.")
    return notes


def _cut_categories(chart: ChartSpec, page: RowsPageOut) -> str | None:
    """What top left out, from the category count the shaped statement gave."""
    counts = [row.get(shape.CATEGORIES) for row in page.rows]
    total = next((int(c) for c in counts if c is not None), 0)
    if total <= chart.top.n:
        return None
    rest = "are summed into Other" if chart.top.other else "are left out"
    return f"Showing the {chart.top.n} largest of {total:,} categories; the rest {rest}."


def _named_colours(widget: DataWidget, chart: ChartSpec, keys: list[str]) -> None:
    """A colour named for a series or a measure: the widget's over the colour
    column's, and the dashboard's where neither gives one."""
    own = getattr(widget, "colors", {})
    for key in keys:
        style = chart.styles.get(key)
        colour = own.get(key)
        if colour is None and (style is None or style.color is None):
            colour = chart.defaults.get(key)
        if colour is not None:
            chart.styles[key] = (style or SeriesStyle()).model_copy(update={"color": colour})


def _point_colours(
    widget: DataWidget, chart: ChartSpec, names: list[str], data: list[list]
) -> None:
    """The categories of a single bar series that have a colour named for them."""
    named = {**chart.defaults, **getattr(widget, "colors", {})}
    if not named:
        return
    at = names.index(chart.x.field)
    for row in data:
        key = "" if row[at] is None else str(row[at])
        if key in named:
            chart.points[key] = SeriesStyle(color=named[key])


def _sort_categories(
    widget: DataWidget, chart: ChartSpec, names: list[str], data: list[list]
) -> None:
    """A bar's categories in the order its file asks, with Other last.

    A split bar with no order of its own ranks them by their totals, since the
    query's order ranks single cells. Otherwise the rows keep the query's order."""
    order = chart.sort
    query = widget.query
    if order is None and chart.series is not None and query is not None and not query.order_by:
        order = "value_desc"
    if order is None:
        return
    at = names.index(chart.x.field)
    ys = [names.index(m.field) for m in chart.y if m.field in names]
    totals: dict[object, Decimal] = {}
    for row in data:
        value = sum((_number(row[j]) or Decimal(0) for j in ys), Decimal(0))
        totals[row[at]] = totals.get(row[at], Decimal(0)) + value
    if order.startswith("category"):
        numbers = all(_number(k) is not None for k in totals if k is not None)
        keys = sorted(
            totals,
            key=lambda k: _in_number(k) if numbers else (k is None, str(k)),
            reverse=order == "category_desc",
        )
    else:
        keys = sorted(totals, key=totals.get, reverse=order == "value_desc")
    rank = {key: i for i, key in enumerate(keys)}
    last = len(rank) if chart.top is not None and chart.top.other else None
    data.sort(
        key=lambda row: last if last and row[at] in ("Other", "Other (rest)") else rank[row[at]]
    )


#: DuckDB's spellings of the types an axis reads as numbers.
_NUMBER_TYPE = re.compile(
    r"^(U?(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)|FLOAT|DOUBLE|REAL|DECIMAL(\(.*\))?)$"
)
#: Text that reads as a date or a timestamp, as a date written in SQL often is.
_ISO_TEXT = re.compile(r"^\d{4}-\d{2}(-\d{2})?([T ]\d{2}:\d{2}.*)?$")


def _x_kind(type_name: str | None, values: Iterable[object]) -> str:
    """How an SQL line's x column reads: as time, as numbers, or as categories.

    A column whose type the agent did not report stays a time axis, as before
    types were known."""
    if type_name is None:
        return "time"
    name = type_name.upper()
    if name == "DATE" or name.startswith("TIMESTAMP"):
        return "time"
    if _NUMBER_TYPE.match(name):
        return "number"
    if name == "VARCHAR" and all(_ISO_TEXT.match(str(v)) for v in values if v is not None):
        return "time"
    return "category"


def _in_number(value: object) -> tuple:
    """Where a number axis value falls, smallest first, with a missing one last.

    Wide integers and decimals arrive as text, which would sort 10 before 9."""
    number = _number(value)
    if number is None or number.is_nan():
        return (1, Decimal(0))
    return (0, number)


def _partial(chart: ChartSpec, names: list[str], data: list[list], window: Window) -> list[str]:
    """Mark the periods on a time axis that ``window`` holds only in part, and say which.

    A weekly line over the last 90 days starts mid-week, and a sum over its first
    week reads as a dip though nothing fell. Only a metric query's axis is
    marked: its periods are DATE_TRUNC's, which an SQL widget's need not be."""
    axis = chart.x
    if axis is None or axis.kind != "time" or axis.grain in (None, "day"):
        return []
    if axis.field not in names:
        return []
    at = names.index(axis.field)
    notes: list[str] = []
    for value in dict.fromkeys(row[at] for row in data if row[at] is not None):
        try:
            day = date.fromisoformat(str(value)[:10])
        except ValueError:
            continue
        start, end = period_of(day, axis.grain)
        held = (min(end, window.end) - max(start, window.start)).days
        days = (end - start).days
        if held < days:
            axis.partial.append(str(value))
            period = Window(start=start, end=end, label="").text
            notes.append(
                f"The {axis.grain} {period} is partial: the window holds {held} of its {days} days."
            )
    return notes


def _in_time(value: object) -> tuple:
    """Where a time axis value falls, oldest first, with a missing one last.

    Dates and timestamps arrive as ISO text, which sorts as time does; an SQL
    widget's axis can also be a number, such as a year."""
    if value is None:
        return (2, 0, "")
    if isinstance(value, int | float | Decimal) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


def _columns(widget: DataWidget, chart: ChartSpec, page: RowsPageOut) -> list[dict]:
    """The result columns the widget reads, with what each is for and its format."""
    types = {c.name: c.type for c in page.column_schema or []}
    measures = {m.field: m for m in (*chart.y, chart.x_measure, chart.size) if m is not None}
    roles: dict[str, str] = {}
    query = widget.query
    if query is not None:
        if query.grain:
            roles[query.grain] = "time"
        for dimension in query.dimensions:
            roles[dimension.rsplit(".", 1)[-1]] = "dimension"
        for metric in query.metrics:
            roles[metric] = "measure"
        names = [c for c in page.columns if c in roles]
    else:
        names = [c for c in page.columns if not c.startswith(shape.HIDDEN)]
        if isinstance(widget, PivotWidget):
            across = [*widget.columns.rows, *widget.columns.across]
            roles.update(dict.fromkeys(across, "dimension"))
        if chart.x is not None:
            roles[chart.x.field] = "time" if chart.x.kind == "time" else "dimension"
        if chart.series is not None:
            roles[chart.series.field] = "dimension"
        if chart.label is not None:
            roles[chart.label] = "dimension"
        for field_name, measure in measures.items():
            if chart.x is None or field_name != chart.x.field or chart.x.kind == "number":
                roles[measure.field] = "measure"
    out = []
    for name in names:
        column: dict[str, Any] = {"name": name, "type": types.get(name), "role": roles.get(name)}
        measure = measures.get(name)
        if measure is not None:
            column.update(
                label=measure.label,
                format=measure.format,
                unit=measure.unit,
                currency=measure.currency,
            )
            # Only an SQL widget's formats fix these, so a metric's column keeps its shape.
            fixed = {"decimals": measure.decimals, "style": measure.style}
            column.update({k: v for k, v in fixed.items() if v is not None})
        elif name in widget.formats:
            # A column with no measure behind it, such as a dimension, reads as its
            # format says.
            column.update(widget.formats[name].model_dump(exclude_none=True))
        out.append(column)
    return out


#: What a histogram's and a boxplot's columns are called.
_STATISTICS = {
    "bin_start": "From",
    "bin_end": "To",
    "count": "Count",
    "share": "Share",
    "cumulative": "Cumulative count",
    "cumulative_share": "Cumulative share",
    "min": "Minimum",
    "q1": "Lower quartile",
    "median": "Median",
    "q3": "Upper quartile",
    "max": "Maximum",
    "low": "Lower whisker",
    "high": "Upper whisker",
    "outliers": "Outliers",
    "outlier_count": "Outlier count",
}
#: Columns a chart reads and a table of its rows leaves out.
_WORKINGS = ("density_at", "density", "depth")


def _shaped_columns(widget: DataWidget, chart: ChartSpec, page: RowsPageOut) -> list[dict]:
    """The columns of a shaped statement, with what each is for and its format."""
    types = {c.name: c.type for c in page.column_schema or []}
    # The column whose format the values and their statistics read in.
    value = chart.x_measure if chart.type == "histogram" else chart.y[0]
    dimensions = {chart.y_category, "source", "target", *chart.levels}
    if chart.x is not None and chart.type in ("boxplot", "heatmap"):
        dimensions.add(chart.x.field)
    out = []
    for name in page.columns:
        if name.startswith(shape.HIDDEN):
            continue
        column: dict[str, Any] = {"name": name, "type": types.get(name), "role": None}
        statistic = chart.type in ("histogram", "boxplot") and name in _STATISTICS
        if chart.type == "heatmap" and chart.x is not None and name == chart.x.field:
            column["role"] = "time" if chart.x.kind == "time" else "dimension"
        elif statistic:
            column.update(label=_STATISTICS[name], role="measure")
            if name in ("share", "cumulative_share"):
                column["format"] = "percent"
            elif name in ("count", "cumulative", "outlier_count"):
                column["format"] = "number"
            else:
                column.update(_format_of(value))
        elif name == chart.y[0].field:
            column.update(role="measure", label=value.label, **_format_of(value))
        elif name in dimensions:
            column["role"] = "dimension"
        if name in _WORKINGS:
            column["hidden"] = True
        elif name in widget.formats and "format" not in column:
            column.update(widget.formats[name].model_dump(exclude_none=True))
        out.append(column)
    return out


def _format_of(measure: Measure) -> dict[str, Any]:
    """How a column holding this measure's values reads."""
    read = {
        "format": measure.format,
        "unit": measure.unit,
        "currency": measure.currency,
        "decimals": measure.decimals,
        "style": measure.style,
    }
    return {k: v for k, v in read.items() if v is not None}


def _shaped_colours(
    widget: DataWidget, chart: ChartSpec, names: list[str], data: list[list]
) -> str | None:
    """Colours by name: a boxplot's categories, the outermost parts of a treemap
    or sunburst, a sankey's nodes. Their slots go to the largest first, which is
    the order of the rows."""
    if chart.type == "boxplot":
        if chart.x is not None and chart.x.field in names:
            _point_colours(widget, chart, names, data)
        return None
    if chart.type in ("treemap", "sunburst"):
        fields = chart.levels[:1]
    elif chart.type == "sankey":
        fields = chart.levels[:2]
    else:
        return None
    if chart.color_scale is not None or not all(f in names for f in fields):
        return None
    labels = list(dict.fromkeys(_label(row[names.index(f)]) for row in data for f in fields))
    named = {**chart.defaults, **getattr(widget, "colors", {})}
    for label in labels:
        if label in named:
            chart.points[label] = SeriesStyle(color=named[label])
    # What was summed away is no one thing, so it draws grey.
    plain = [n for n in labels if n not in chart.points and n not in ("Other", "Other (rest)", "")]
    size = len(chart.palette) if chart.palette else MAX_SERIES
    chart.colors = _colors(fields[0], plain[:size], size)
    if len(plain) > size:
        return f"Colours go to the {size} largest of {len(plain)} parts; the rest are grey."
    return None


def _shaped_notes(
    chart: ChartSpec, names: list[str], data: list[list], page: RowsPageOut
) -> list[str]:
    """What shaping left out, from the columns the statement added to say so. Drops
    the flows of a sankey that would loop back."""

    def said(column: str) -> int:
        return next((int(r[column]) for r in page.rows if r.get(column) is not None), 0)

    notes: list[str] = []
    total, unused = said(shape.CATEGORIES), said(shape.UNUSED)
    if chart.type == "histogram":
        if unused:
            are = "values are" if unused > 1 else "value is"
            notes.append(f"{unused:,} {are} missing or infinite, and not counted.")
        if any(row.get(shape.WIDENED) for row in page.rows):
            notes.append(
                f"bin_width would need more than {MAX_HISTOGRAM_BINS} bins, so they are wider."
            )
    elif chart.type == "boxplot":
        if total > MAX_BOXES:
            notes.append(f"Showing {MAX_BOXES} of {total:,} boxes.")
        if unused:
            are = "values are" if unused > 1 else "value is"
            notes.append(f"{unused:,} {are} missing or infinite, and left out.")
    elif chart.type == "heatmap":
        if total > CELL_LIMIT:
            notes.append(f"Showing {CELL_LIMIT:,} of {total:,} cells.")
        keys = [c for c in (chart.x.field, chart.y_category) if c in names]
        places = [tuple(_label(row[names.index(c)]) for c in keys) for row in data]
        if keys and len(set(places)) < len(places):
            notes.append(f"{' and '.join(keys)} repeat, so some cells are drawn over.")
    elif chart.type in ("treemap", "sunburst"):
        if total > NODE_LIMIT:
            notes.append(
                f"Showing the {NODE_LIMIT - 1:,} largest of {total:,} parts; the rest are "
                "summed into Other."
            )
        if unused:
            are = "parts are" if unused > 1 else "part is"
            notes.append(f"{unused:,} {are} at or below 0, which takes no area.")
    elif chart.type == "sankey":
        if total > LINK_LIMIT:
            notes.append(f"Showing the {LINK_LIMIT} largest of {total:,} flows.")
        if unused:
            are = "flows are" if unused > 1 else "flow is"
            notes.append(f"{unused:,} {are} at or below 0, and not drawn.")
        if not chart.layered:
            looped = _drop_loops(names, data, chart.levels)
            if looped:
                loop = "flows loop" if looped > 1 else "flow loops"
                notes.append(f"{looped:,} {loop} back, which a sankey cannot draw.")
    return notes


def _drop_loops(names: list[str], data: list[list], ends: list[str]) -> int:
    """Take out of ``data`` each flow that would close a circle, keeping the larger
    ones, which come first. Returns how many went."""
    if not all(end in names for end in ends):
        return 0
    source, target = (names.index(end) for end in ends)
    onward: dict[str, set[str]] = {}

    def reaches(start: str, goal: str) -> bool:
        seen, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node == goal:
                return True
            if node not in seen:
                seen.add(node)
                stack.extend(onward.get(node, ()))
        return False

    kept = []
    for row in data:
        a, b = _label(row[source]), _label(row[target])
        if reaches(b, a):
            continue
        onward.setdefault(a, set()).add(b)
        kept.append(row)
    dropped = len(data) - len(kept)
    data[:] = kept
    return dropped


def _number(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _ranked(chart: ChartSpec, names: list[str], data: list[list]) -> list[str]:
    """The series keys, the largest total first, ties in name order with a missing value last."""
    at = names.index(chart.series.field) if chart.series.field in names else None
    if at is None:
        return []
    measure = names.index(chart.y[0].field) if chart.y and chart.y[0].field in names else None
    totals: dict[str, Decimal] = {}
    for row in data:
        key = "" if row[at] is None else str(row[at])
        value = _number(row[measure]) if measure is not None else None
        totals[key] = totals.get(key, Decimal(0)) + (value or 0)
    return sorted(totals, key=lambda k: (-totals[k], k == "", k))


def _panels(
    facet: ChartFacet, names: list[str], data: list[list]
) -> tuple[ChartFacet | None, str | None]:
    """The panels a faceted line draws, a value of its column each, in name order with
    a missing value last, at most MAX_PANELS; and what was left out."""
    if facet.field not in names:
        return (
            None,
            f"The facet column {facet.field} is not in the result; the line is drawn whole.",
        )
    at = names.index(facet.field)
    keys = sorted(
        {"" if row[at] is None else str(row[at]) for row in data}, key=lambda k: (k == "", k)
    )
    facet.keys = keys[:MAX_PANELS]
    if len(keys) > MAX_PANELS:
        return facet, f"Showing {MAX_PANELS} of {len(keys)} panels; the table view has them all."
    return facet, None


def _series(ranked: list[str], limit: int) -> tuple[list[str], int]:
    """The series drawn, the largest ``limit``, and how many were left out.

    They come in name order, with a missing value last, so a legend keeps its order
    when a filter changes which value the rows hold first."""
    keys = sorted(ranked[:limit], key=lambda k: (k == "", k))
    return keys, len(ranked) - len(keys)


#: The most ticks a tick_interval may put on an axis; a finer one gives way to round steps.
MAX_TICKS = 50


def _plain(n: float) -> str:
    """A number as a file would write it: 80, 0.125, 1,000,000."""
    return f"{n:,.6f}".rstrip("0").rstrip(".")


def _axis_notes(chart: ChartSpec, names: list[str], data: list[list]) -> list[str]:
    """What the file's axis settings cannot do with these rows, clearing what is left out.

    A tick_interval needs a number axis and at most :data:`MAX_TICKS` ticks; a pinned
    end cuts off the values past it, which the reader is told about."""
    notes: list[str] = []
    x = chart.x
    if x is not None and x.tick_interval is not None:
        if x.kind != "number":
            drawn_as = "time" if x.kind == "time" else "categories"
            notes.append(
                f"x_axis.tick_interval spaces a number axis; {x.field} draws as {drawn_as}, "
                "so it is left out."
            )
            x.tick_interval = None
        elif x.field in names:
            at = names.index(x.field)
            xs = [float(n) for row in data if (n := _number(row[at])) is not None]
            if xs and (max(xs) - min(xs)) / x.tick_interval > MAX_TICKS:
                notes.append(_too_fine("x_axis", x.tick_interval, max(xs) - min(xs)))
                x.tick_interval = None
    for key, axis in (("y_axis", chart.y_axis), ("y2_axis", chart.y2_axis)):
        if axis is not None:
            notes.extend(_value_axis_notes(chart, key, axis, names, data))
    if chart.x_axis is not None and x is not None:
        notes.extend(_x_axis_notes(x, chart.x_axis, names, data))
    return notes


def _x_axis_notes(x: Axis, axis: ValueAxis, names: list[str], data: list[list]) -> list[str]:
    """What a scatter's x pins and scale cannot do with these rows."""
    pinned = axis.min is not None or axis.max is not None or axis.scale == "log"
    if not pinned or x.field not in names:
        return []
    if x.kind != "number":
        axis.min, axis.max, axis.scale = None, None, "linear"
        drawn_as = "time" if x.kind == "time" else "categories"
        return [
            f"x_axis min, max and scale set a number axis; {x.field} draws as {drawn_as}, "
            "so they are left out."
        ]
    at = names.index(x.field)
    xs = [float(n) for row in data if (n := _number(row[at])) is not None]
    notes: list[str] = []
    if axis.scale == "log":
        hidden = sum(1 for v in xs if v <= 0)
        if hidden:
            have = "points are" if hidden > 1 else "point is"
            notes.append(f"{hidden} {have} at 0 or below on x, which a log axis does not show.")
    lo = axis.min if axis.min is not None else float("-inf")
    hi = axis.max if axis.max is not None else float("inf")
    out = sum(1 for v in xs if v < lo or v > hi)
    if out:
        fall = "points fall" if out > 1 else "point falls"
        notes.append(f"{out} {fall} outside the x axis and {'are' if out > 1 else 'is'} cut off.")
    return notes


def _value_axis_notes(
    chart: ChartSpec, key: str, axis: ValueAxis, names: list[str], data: list[list]
) -> list[str]:
    notes: list[str] = []
    side = "right" if key == "y2_axis" else "left"
    values = _drawn_values(chart, names, data, side)
    name = "right y axis" if side == "right" else "y axis"
    if axis.scale == "log":
        hidden = sum(1 for v in values if v <= 0)
        if hidden:
            notes.append(
                f"{hidden} value{'s are' if hidden > 1 else ' is'} 0 or below, which a log "
                "axis does not show."
            )
    if axis.min is not None or axis.max is not None:
        lo = axis.min if axis.min is not None else float("-inf")
        hi = axis.max if axis.max is not None else float("inf")
        out = sum(1 for v in values if v < lo or v > hi)
        if out and chart.type in ("bar", "waterfall"):
            notes.append(
                f"{out} bar{'s run' if out > 1 else ' runs'} past the {name}'s max of "
                f"{_plain(hi)} and {'are' if out > 1 else 'is'} cut short."
            )
        elif out:
            span = (
                f"{_plain(lo)} to {_plain(hi)}"
                if axis.min is not None and axis.max is not None
                else f"from {_plain(lo)}"
                if axis.min is not None
                else f"up to {_plain(hi)}"
            )
            notes.append(
                f"{out} point{'s fall' if out > 1 else ' falls'} outside the {name} ({span}) "
                f"and {'are' if out > 1 else 'is'} cut off."
            )
    if axis.tick_interval is not None and values:
        bottom = axis.min if axis.min is not None else min(values)
        top = axis.max if axis.max is not None else max(values)
        if chart.type in ("bar", "waterfall"):
            bottom, top = min(bottom, 0.0), max(top, 0.0)
        if (top - bottom) / axis.tick_interval > MAX_TICKS:
            notes.append(_too_fine(key, axis.tick_interval, top - bottom))
            axis.tick_interval = None
    return notes


def _too_fine(key: str, step: float, span: float) -> str:
    return (
        f"{key}.tick_interval {_plain(step)} would put {round(span / step):,} ticks on the axis; "
        f"past {MAX_TICKS} it is left out."
    )


def _drawn_values(chart: ChartSpec, names: list[str], data: list[list], side: str) -> list[float]:
    """Every value the chart draws against one axis: its measures, in the series it
    draws, or a waterfall's running levels."""
    if chart.type == "boxplot":
        # What is drawn is each box's whiskers and the points past them.
        ends = [names.index(n) for n in ("low", "high") if n in names]
        past = names.index("outliers") if "outliers" in names else None
        cells = [row[j] for row in data for j in ends]
        cells += [v for row in data for v in (row[past] or [])] if past is not None else []
        return [float(n) for v in cells if (n := _number(v)) is not None]
    ys = [names.index(m.field) for m in chart.y if m.field in names and (m.axis or "left") == side]
    if chart.type == "waterfall" and ys and chart.x is not None and chart.x.field in names:
        at, level, levels = names.index(chart.x.field), 0.0, []
        for row in data:
            value = float(_number(row[ys[0]]) or 0)
            level = value if _label(row[at]) in chart.totals else level + value
            levels.append(level)
        return levels
    rows = data
    if chart.series is not None and chart.series.field in names:
        at = names.index(chart.series.field)
        keys = set(chart.series.keys)
        rows = [row for row in data if ("" if row[at] is None else str(row[at])) in keys]
    return [float(n) for row in rows for j in ys if (n := _number(row[j])) is not None]


def _markers(
    markers: list[PointLayer | EndLabels], names: list[str], types: Mapping[str, str]
) -> tuple[list[PointLayer | EndLabels], list[str]]:
    """The marker layers the result can draw, and why any were left out or cut.

    A type the agent did not report is taken on trust."""
    kept: list[PointLayer | EndLabels] = []
    notes: list[str] = []
    for marker in markers:
        if isinstance(marker, EndLabels):
            if marker.label in names:
                kept.append(marker)
            else:
                notes.append(f"The label column {marker.label} is not in the result.")
            continue
        when_type = types.get(marker.when)
        if marker.when not in names:
            notes.append(f"The marker column {marker.when} is not in the result.")
            continue
        if when_type is not None and when_type.upper() != "BOOLEAN":
            notes.append(f"A marker needs {marker.when} to be BOOLEAN; it is {when_type}.")
            continue
        size = marker.size
        if size is not None and size not in names:
            notes.append(f"The size column {size} is not in the result; its marks keep one size.")
            size = None
        elif size is not None and size in types and not _NUMBER_TYPE.match(types[size].upper()):
            notes.append(f"A marker's size needs {size} to be a number; it is {types[size]}.")
            size = None
        missing = [c for c in marker.tooltip if c not in names]
        if missing:
            plural = len(missing) > 1
            notes.append(
                f"The tooltip column{'s' if plural else ''} {few(missing)} "
                f"{'are' if plural else 'is'} not in the result."
            )
        kept.append(
            marker.model_copy(
                update={"size": size, "tooltip": [c for c in marker.tooltip if c in names]}
            )
        )
    return kept, notes


#: A colour as a result column may give it: #rrggbb or #rgb, the # optional.
_HEX = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
_DASHES = ("solid", "dotted")


def _hex(value: object) -> str | None:
    """``value`` as lowercase #rrggbb, or None when it is not a colour."""
    found = _HEX.match(str(value).strip())
    if found is None:
        return None
    digits = found.group(1).lower()
    return "#" + (digits if len(digits) == 6 else "".join(d * 2 for d in digits))


def _styles(
    widget: DataWidget, chart: ChartSpec, names: list[str], data: list[list]
) -> tuple[dict[str, SeriesStyle], list[str]]:
    """Each drawn series' colour and line style from an SQL line's color and dash
    columns, and what could not be read. A series' first value is the one it draws."""
    columns = getattr(widget, "columns", None)
    fields = {"color": getattr(columns, "color", None), "dash": getattr(columns, "dash", None)}
    fields = {kind: column for kind, column in fields.items() if column}
    if not fields or chart.series.field not in names:
        return {}, []
    notes = [
        f"The {kind} column {column} is not in the result."
        for kind, column in fields.items()
        if column not in names
    ]
    fields = {kind: column for kind, column in fields.items() if column in names}
    at = names.index(chart.series.field)
    drawn_keys = set(chart.series.keys)
    first: dict[str, dict[str, object]] = {kind: {} for kind in fields}
    varies: dict[str, list[str]] = {kind: [] for kind in fields}
    for row in data:
        key = "" if row[at] is None else str(row[at])
        if key not in drawn_keys:
            continue
        for kind, column in fields.items():
            value = row[names.index(column)]
            if value is None:
                continue
            if first[kind].setdefault(key, value) != value and key not in varies[kind]:
                varies[kind].append(key)

    styles: dict[str, SeriesStyle] = {}
    bad_color: list[str] = []
    dashed: list[str] = []
    bad_dash: list[str] = []
    for key in chart.series.keys:
        style: dict[str, str] = {}
        if key in first.get("color", {}):
            color = _hex(first["color"][key])
            if color is None:
                bad_color.append(key)
            else:
                style["color"] = color
        if key in first.get("dash", {}):
            dash = str(first["dash"][key]).strip().lower()
            if dash in _DASHES:
                style["dash"] = dash
            elif dash == "dashed":
                dashed.append(key)
            else:
                bad_dash.append(key)
        if style:
            styles[key] = SeriesStyle(**style)

    for kind, what in (("color", "colour"), ("dash", "line style")):
        if varies.get(kind):
            notes.append(
                f"{few(varies[kind])} take more than one {what} from {fields[kind]}; "
                "each draws in its first."
            )
    if bad_color:
        notes.append(
            f"{fields['color']} gives {few(bad_color)} a colour that is not #rrggbb, so they "
            "keep a palette colour."
        )
    if dashed:
        notes.append(f"dashed is reserved; use solid or dotted. {few(dashed)} draw solid.")
    if bad_dash:
        notes.append(
            f"{fields['dash']} gives {few(bad_dash)} a line style other than solid or "
            "dotted, so they draw solid."
        )
    return styles, notes


def _colors(field_name: str, keys: list[str], size: int = MAX_SERIES) -> dict[str, int]:
    """A colour slot per series key, chosen by the key itself rather than its rank,
    so a filter that removes some series leaves the others' colours alone. Two
    keys whose slots collide take the next free one, in key order. Once every slot
    is taken, the keys left get none and draw in a neutral colour."""
    taken: set[int] = set()
    slots: dict[str, int] = {}
    for key in sorted(keys):
        if len(taken) == size:
            break
        digest = hashlib.sha256(f"{field_name}\0{key}".encode()).digest()
        slot = int.from_bytes(digest[:4], "big") % size
        while slot in taken:
            slot = (slot + 1) % size
        taken.add(slot)
        slots[key] = slot
    return slots


def _compare(w: _Widget, data: list[list], names: list[str], previous: RowsPageOut) -> dict:
    measure = w.chart.y[0]
    at = names.index(measure.field)
    current = data[0][at] if data else None
    before = previous.rows[0].get(measure.field) if previous.rows else None
    now, then = _number(current), _number(before)
    delta = delta_pct = good = None
    if now is not None and then is not None:
        exact = now - then
        if isinstance(current, str) or isinstance(before, str):
            delta = format(exact, "f")
        elif isinstance(current, int) and isinstance(before, int):
            delta = int(exact)
        else:
            delta = float(exact)
        if then != 0:
            delta_pct = round(float(exact / abs(then)), 6)
        if exact != 0 and measure.polarity in ("up_good", "down_good"):
            good = (exact > 0) == (measure.polarity == "up_good")
    return {
        "current": current,
        "previous": before,
        "delta": delta,
        "delta_pct": delta_pct,
        "good": good,
        "window_text": w.resolved.compare.text if w.resolved.compare else None,
    }
