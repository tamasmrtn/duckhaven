"""A metric request in, deterministic SQL out.

This module is the reason the semantic layer is worth building rather than being
a pile of descriptions. The language model chooses *which* metric and *which*
dimensions; it never writes the aggregation, the join or the time filter. So the
class of failure where a plausible-looking ``SUM`` lands on the wrong column, or
a join quietly doubles every total, is not something the model can do well or
badly — it is something it cannot express.

Everything the caller supplies is structured. Metric and dimension names are
looked up in the model; filter values arrive as data and are emitted as
``sqlglot`` literals; time windows arrive as a kind and a count. The only SQL
text in the system is the ``expr`` and ``filter`` an author wrote, and that is
parsed — never interpolated — so a malformed expression fails here rather than
becoming part of a statement.

The output is fully qualified ``catalog.schema.table``, which matters more than it
looks: it means the compiled statement goes through ``POST /queries`` and meets
``sql_guard.assert_allowed`` and ``grants.assert_query_access`` exactly like
hand-written SQL. The semantic layer adds no authorization path of its own, so
there is none to get wrong.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date

import sqlglot
from sqlglot import exp

from api.services.semantic.errors import SemanticError
from api.services.semantic.joins import merge_paths, reachable, resolve_path
from api.services.semantic.model import LoadedModel, Metric
from api.services.semantic.timespec import TimeRange, compare_window
from api.services.semantic.timespec import resolve as resolve_window

# Comparison operators a caller may use. Restricted rather than open so a filter
# is always a comparison against bound values — there is no shape of input here
# that becomes SQL text.
FILTER_OPS = (
    "eq",
    "ne",
    "in",
    "not_in",
    "gt",
    "gte",
    "lt",
    "lte",
    "contains",
    "is_null",
    "is_not_null",
)

# A hard ceiling on rows returned, independent of what the caller asks for. The
# result is a sample for a language model to reason over, not an export.
MAX_LIMIT = 5000
DEFAULT_LIMIT = 500

_AGG_NODES = {
    "sum": exp.Sum,
    "avg": exp.Avg,
    "min": exp.Min,
    "max": exp.Max,
}


@dataclass(frozen=True)
class DimensionFilter:
    """A structured predicate on a dimension. Values are data, never SQL."""

    dimension: str
    op: str
    values: tuple = ()


@dataclass(frozen=True)
class OrderTerm:
    field: str
    descending: bool = False


@dataclass(frozen=True)
class MetricQuery:
    """What was asked, in the semantic layer's own vocabulary."""

    metrics: tuple[str, ...]
    dimensions: tuple[str, ...] = ()
    grain: str | None = None
    time_range: TimeRange | None = None
    filters: tuple[DimensionFilter, ...] = ()
    order_by: tuple[OrderTerm, ...] = ()
    limit: int | None = None
    #: previous_period or previous_year; needs a time_range to move.
    compare: str | None = None


@dataclass
class CompiledQuery:
    """The statement, plus everything needed to explain where it came from."""

    sql: str
    definitions_used: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: The same question over the comparison window: its kind, start, end and sql.
    compare: dict | None = None
    #: In a detail query, the column that holds each row's time.
    time_column: str | None = None


def _scalar(sql: str, *, alias: str, what: str) -> exp.Expression:
    """Parse an author-written scalar expression and qualify its bare columns.

    Qualifying is what lets an author write ``total_amount`` and have it stay
    unambiguous once the query joins another table that also has that column —
    the classic way a definition starts silently reading the wrong column the day
    a join is added.
    """
    try:
        statements = sqlglot.parse(sql, read="duckdb")
    except Exception as exc:  # sqlglot.errors.ParseError et al
        raise SemanticError(f"{what} is not valid SQL: {exc}") from exc

    if len(statements) != 1 or statements[0] is None:
        raise SemanticError(f"{what} must be a single expression.")

    tree = statements[0]
    if isinstance(tree, exp.Select | exp.Union | exp.Subquery):
        raise SemanticError(f"{what} must be a scalar expression, not a query.")
    if tree.find(exp.Select) is not None:
        raise SemanticError(f"{what} must not contain a subquery.")

    for column in tree.find_all(exp.Column):
        if not column.table:
            column.set("table", exp.to_identifier(alias))
    return tree


def _aggregate(metric: Metric, alias: str) -> exp.Expression:
    """Build the metric's aggregate call, filter included."""
    if metric.agg == "count":
        inner: exp.Expression = (
            exp.Star()
            if not metric.expr
            else _scalar(metric.expr, alias=alias, what=f"metric {metric.name!r} expression")
        )
        agg: exp.Expression = exp.Count(this=inner)
    elif metric.agg == "count_distinct":
        if not metric.expr:
            raise SemanticError(
                f"Metric {metric.name!r} counts distinct values but names no expression."
            )
        target = _scalar(metric.expr, alias=alias, what=f"metric {metric.name!r} expression")
        agg = exp.Count(this=exp.Distinct(expressions=[target]))
    else:
        node = _AGG_NODES.get(metric.agg)
        if node is None:
            raise SemanticError(
                f"Metric {metric.name!r} uses unsupported aggregation {metric.agg!r}."
            )
        if not metric.expr:
            raise SemanticError(
                f"Metric {metric.name!r} aggregates with {metric.agg} but names no expression."
            )
        agg = node(
            this=_scalar(metric.expr, alias=alias, what=f"metric {metric.name!r} expression")
        )

    if metric.filter:
        condition = _scalar(metric.filter, alias=alias, what=f"metric {metric.name!r} filter")
        agg = exp.Filter(this=agg, expression=exp.Where(this=condition))
    return agg


def _literal(value) -> exp.Expression:
    """A caller-supplied value, as a bound literal.

    Everything arrives as data and leaves as a literal node. There is no path by
    which a value becomes part of the statement's syntax.
    """
    if value is None:
        return exp.null()
    if isinstance(value, bool):
        return exp.true() if value else exp.false()
    if isinstance(value, int | float):
        return exp.Literal.number(value)
    return exp.Literal.string(str(value))


def _predicate(dim_expr: exp.Expression, filt: DimensionFilter) -> exp.Expression:
    op = filt.op
    if op == "is_null":
        return exp.Is(this=dim_expr, expression=exp.null())
    if op == "is_not_null":
        return exp.Not(this=exp.Is(this=dim_expr, expression=exp.null()))

    if op in ("in", "not_in"):
        if not filt.values:
            raise SemanticError(
                f"Filter on {filt.dimension!r} with {op!r} needs at least one value."
            )
        node: exp.Expression = exp.In(this=dim_expr, expressions=[_literal(v) for v in filt.values])
        return exp.Not(this=node) if op == "not_in" else node

    if not filt.values:
        raise SemanticError(f"Filter on {filt.dimension!r} with {op!r} needs a value.")
    value = _literal(filt.values[0])

    if op == "contains":
        # LIKE with the wildcards added here rather than by the caller, so a value
        # containing % or _ cannot silently widen its own match.
        #
        # The ESCAPE clause is not optional. DuckDB has no default escape
        # character, so escaping `_` without declaring `\` leaves a pattern that
        # matches *nothing* — "contains new_york" would return zero rows and
        # report no error, which is worse than the widening this guards against.
        escaped = str(filt.values[0]).replace("%", r"\%").replace("_", r"\_")
        return exp.Escape(
            this=exp.Like(this=dim_expr, expression=exp.Literal.string(f"%{escaped}%")),
            expression=exp.Literal.string("\\"),
        )

    mapping = {
        "eq": exp.EQ,
        "ne": exp.NEQ,
        "gt": exp.GT,
        "gte": exp.GTE,
        "lt": exp.LT,
        "lte": exp.LTE,
    }
    node_type = mapping.get(op)
    if node_type is None:
        raise SemanticError(f"Unsupported filter operator {op!r}.", alternatives=list(FILTER_OPS))
    return node_type(this=dim_expr, expression=value)


def _table(model: LoadedModel, dataset_name: str) -> exp.Expression:
    ds = model.datasets[dataset_name]
    return exp.Table(
        this=exp.to_identifier(ds.table_name),
        db=exp.to_identifier(ds.schema_name),
        catalog=exp.to_identifier(ds.catalog_slug),
        alias=exp.TableAlias(this=exp.to_identifier(ds.name)),
    )


def _time_dimension(model: LoadedModel, metrics: list[Metric], base: str):
    """The time axis for this query, or a refusal explaining why there isn't one.

    A metric's own binding wins. Where several metrics are asked for together they
    must agree, because two metrics measured on different dates cannot share one
    period column without one of them being wrong.
    """
    named = {m.time_dimension for m in metrics if m.time_dimension}
    if len(named) > 1:
        raise SemanticError(
            "These metrics are measured on different dates ("
            + ", ".join(sorted(named))
            + "), so they cannot share one time axis. Ask for them separately."
        )
    if named:
        return model.dimensions.get(next(iter(named)))

    # A metric that *lost* its axis must not quietly inherit the dataset's
    # default one. Somebody decided this metric is counted by `order_date`; if
    # that dimension is gone, answering on `created_at` produces a different
    # number and reports nothing, which is the single failure this whole
    # subsystem exists to prevent. Never bound is a different situation, and
    # falls through to the default below.
    orphaned = sorted(m.name for m in metrics if m.time_axis_lost)
    if orphaned:
        raise SemanticError(
            "The time axis for "
            + ", ".join(orphaned)
            + " no longer exists, so this cannot be filtered or grouped by time "
            "without measuring it on a column it was not meant to be measured on. "
            "Rebind the metric to a time dimension, or ask without a time window."
        )

    return model.default_time_dimension(base)


def time_grains(model: LoadedModel, metric_names: Sequence[str]) -> tuple[str, ...]:
    """The grains the time axis of these metrics offers; none where they have no axis.

    Raises :class:`SemanticError` where the metrics cannot share one.
    """
    metrics = [model.metrics[n] for n in metric_names if n in model.metrics]
    if not metrics:
        return ()
    time_dim = _time_dimension(model, metrics, metrics[0].dataset)
    return tuple(time_dim.time_grains) if time_dim is not None else ()


def _metrics(model: LoadedModel, names: Sequence[str]) -> tuple[list[Metric], str]:
    """The metrics ``names`` asks for, and the one dataset they are defined on."""
    if not names:
        raise SemanticError("No metric was requested.", alternatives=sorted(model.metrics))
    metrics: list[Metric] = []
    for name in names:
        metric = model.metrics.get(name)
        if metric is None:
            broken = model.why_missing("metric", name)
            if broken:
                raise SemanticError(broken)
            raise SemanticError(
                f"{model.slug!r} has no metric called {name!r}.",
                alternatives=sorted(model.metrics),
            )
        if metric.status == "deprecated":
            raise SemanticError(
                f"Metric {name!r} is deprecated and must not be used for new answers"
                + (f": {metric.description}" if metric.description else ".")
            )
        metrics.append(metric)

    bases = {m.dataset for m in metrics}
    if len(bases) > 1:
        raise SemanticError(
            "These metrics are defined on different datasets ("
            + ", ".join(sorted(bases))
            + "), so combining them in one query would change what each one counts. "
            "Ask for them separately."
        )
    return metrics, next(iter(bases))


def _within(time_expr: exp.Expression, start: date, end: date) -> list[exp.Expression]:
    """``time_expr`` from ``start``, up to and not including ``end``."""
    day = lambda d: exp.cast(exp.Literal.string(d.isoformat()), "DATE")  # noqa: E731
    return [
        exp.GTE(this=time_expr.copy(), expression=day(start)),
        exp.LT(this=time_expr.copy(), expression=day(end)),
    ]


def _filtered(model: LoadedModel, base: str, filt: DimensionFilter, paths: list) -> exp.Expression:
    """The condition ``filt`` puts on the rows, adding the joins it needs to ``paths``."""
    dim = model.dimensions.get(filt.dimension)
    if dim is None:
        broken = model.why_missing("dimension", filt.dimension)
        if broken:
            raise SemanticError(broken)
        raise SemanticError(
            f"{model.slug!r} has no dimension called {filt.dimension!r} to filter on.",
            alternatives=sorted(model.dimensions),
        )
    paths.append(resolve_path(model, base, dim.dataset))
    node = _scalar(dim.expr, alias=dim.dataset, what=f"dimension {dim.name!r} expression")
    return _predicate(node, filt)


def compile_detail_query(
    model: LoadedModel,
    query: MetricQuery,
    *,
    columns: Sequence[str] = (),
    today: date | None = None,
) -> CompiledQuery:
    """The rows behind a metric query: its metrics' table, with the query's filters and
    window and the metrics' own filters, so that they add up to the query's numbers.

    ``columns`` are the table's columns to read, all of them when empty. The rows come
    in no order; where they have a time axis it is read as ``time_column``."""
    metrics, base = _metrics(model, query.metrics)
    try:
        time_dim = _time_dimension(model, metrics, base)
    except SemanticError:
        if query.time_range is not None:
            raise
        time_dim = None
    if time_dim is not None and time_dim.kind != "time":
        time_dim = None
    if query.time_range is not None and time_dim is None:
        raise SemanticError(f"No time dimension is defined for {base!r}.")

    selected: list[exp.Expression] = [
        exp.column(name, table=base, quoted=True) for name in columns
    ] or [exp.Column(this=exp.Star(), table=exp.to_identifier(base))]
    paths: list = []
    conditions: list[exp.Expression] = []
    time_column = None
    if time_dim is not None:
        paths.append(resolve_path(model, base, time_dim.dataset))
        time_expr = _scalar(
            time_dim.expr, alias=time_dim.dataset, what=f"dimension {time_dim.name!r} expression"
        )
        time_column = "_dh_time"
        selected.append(exp.alias_(time_expr.copy(), exp.to_identifier(time_column)))
        if query.time_range is not None:
            start, end = resolve_window(query.time_range, today=today or date.today())
            conditions.extend(_within(time_expr, start, end))
    conditions.extend(_filtered(model, base, f, paths) for f in query.filters)

    # A row counts when any of the metrics counts it: all of them must be choosy.
    if all(m.filter for m in metrics):
        counted: dict[str, exp.Expression] = {}
        for metric in metrics:
            condition = _scalar(metric.filter, alias=base, what=f"metric {metric.name!r} filter")
            counted[condition.sql(dialect="duckdb")] = exp.Paren(this=condition)
        either = list(counted.values())
        any_of = either[0]
        for extra in either[1:]:
            any_of = exp.Or(this=any_of, expression=extra)
        conditions.append(exp.Paren(this=any_of))

    statement = exp.Select(expressions=selected).from_(_table(model, base))
    statement = _joined(statement, model, paths)
    if conditions:
        statement = statement.where(_all(conditions))
    return CompiledQuery(sql=statement.sql(dialect="duckdb", pretty=True), time_column=time_column)


def compile_metric_query(
    model: LoadedModel,
    query: MetricQuery,
    *,
    today: date | None = None,
    bounded: bool = True,
    grouping_sets: Sequence[Sequence[str]] | None = None,
) -> CompiledQuery:
    """Compile a semantic request into DuckDB SQL.

    Without ``bounded``, the statement has no row limit, for a caller that wraps
    it in one of its own after reading every group.

    ``grouping_sets`` groups by each of those sets of dimension names and the grain
    instead, the first holding all of them, and adds a column ``_dh_grouping``: the
    GROUPING() of the first set's columns, which says what a row is summed over.

    Raises :class:`SemanticError` rather than producing an approximation. Every
    refusal names what would have worked instead.
    """
    if query.compare is not None and query.time_range is None:
        raise SemanticError(
            "A comparison needs a time range to compare against; add one to the request."
        )
    today = today or date.today()
    metrics, base = _metrics(model, query.metrics)

    select_exprs: list[exp.Expression] = []
    group_exprs: list[exp.Expression] = []
    #: Each group column's expression, by the name the result gives it.
    grouped: dict[str, exp.Expression] = {}
    paths: list = []
    definitions: list[dict] = []
    warnings: list[str] = []

    # ── Dimensions ────────────────────────────────────────────────────────────
    for name in query.dimensions:
        dim = model.dimensions.get(name)
        if dim is None:
            broken = model.why_missing("dimension", name)
            if broken:
                raise SemanticError(broken)
            raise SemanticError(
                f"{model.slug!r} has no dimension called {name!r}.",
                alternatives=sorted(model.dimensions),
            )
        path = resolve_path(model, base, dim.dataset)
        paths.append(path)
        node = _scalar(dim.expr, alias=dim.dataset, what=f"dimension {dim.name!r} expression")
        group_exprs.append(node.copy())
        grouped[dim.name] = node.copy()
        select_exprs.append(exp.alias_(node, exp.to_identifier(dim.name)))
        definitions.append(
            {
                "kind": "dimension",
                "model": model.slug,
                "name": dim.name,
                "label": dim.label,
                "description": dim.description,
                "dataset": dim.dataset,
            }
        )

    # ── Time axis ─────────────────────────────────────────────────────────────
    time_dim = None
    if query.grain or query.time_range:
        time_dim = _time_dimension(model, metrics, base)
        if time_dim is None:
            raise SemanticError(
                f"No time dimension is defined for {base!r}, so this query cannot be "
                "filtered or grouped by time. Define one, or ask without a time window.",
                alternatives=sorted(d.name for d in model.dimensions.values() if d.kind == "time"),
            )
        if time_dim.kind != "time":
            raise SemanticError(f"{time_dim.name!r} is not a time dimension.")
        paths.append(resolve_path(model, base, time_dim.dataset))

    time_expr = None
    if time_dim is not None:
        time_expr = _scalar(
            time_dim.expr, alias=time_dim.dataset, what=f"dimension {time_dim.name!r} expression"
        )

    if query.grain:
        if query.grain not in time_dim.time_grains:
            raise SemanticError(
                f"{time_dim.name!r} does not support a {query.grain!r} grain.",
                alternatives=list(time_dim.time_grains),
            )
        truncated = exp.func("DATE_TRUNC", exp.Literal.string(query.grain), time_expr.copy())
        group_exprs.append(truncated.copy())
        grouped[query.grain] = truncated.copy()
        select_exprs.append(exp.alias_(truncated, exp.to_identifier(query.grain)))

    # ── Metrics ───────────────────────────────────────────────────────────────
    for metric in metrics:
        select_exprs.append(exp.alias_(_aggregate(metric, base), exp.to_identifier(metric.name)))
        definitions.append(
            {
                "kind": "metric",
                "model": model.slug,
                "name": metric.name,
                "label": metric.label,
                "description": metric.description,
                "expression": metric.render(),
                "dataset": metric.dataset,
                "time_dimension": metric.time_dimension,
                "caveat": metric.caveat,
                "status": metric.status,
                "format": metric.format,
                "unit": metric.unit,
                "currency": metric.currency,
                "polarity": metric.polarity,
            }
        )
        if metric.caveat:
            warnings.append(f"{metric.label}: {metric.caveat}")

    # ── Predicates ────────────────────────────────────────────────────────────
    conditions: list[exp.Expression] = []

    if query.time_range is not None:
        start, end = resolve_window(query.time_range, today=today)
        conditions.extend(_within(time_expr, start, end))
        definitions.append(
            {
                "kind": "time_range",
                "model": model.slug,
                "name": time_dim.name,
                "start": start.isoformat(),
                "end": end.isoformat(),
            }
        )

    conditions.extend(_filtered(model, base, f, paths) for f in query.filters)

    if grouping_sets is not None:
        keys = [grouped[name].copy() for name in grouping_sets[0]]
        select_exprs.append(
            exp.alias_(
                exp.Anonymous(this="GROUPING", expressions=keys),
                exp.to_identifier("_dh_grouping"),
            )
        )

    # ── Assemble ──────────────────────────────────────────────────────────────
    statement = exp.Select(expressions=select_exprs).from_(_table(model, base))
    statement = _joined(statement, model, paths)

    if conditions:
        statement = statement.where(_all(conditions))

    if grouping_sets is not None:
        sets = [
            exp.Tuple(expressions=[grouped[name].copy() for name in names])
            for names in grouping_sets
        ]
        statement.set("group", exp.Group(expressions=[exp.GroupingSets(expressions=sets)]))
    elif group_exprs:
        statement = statement.group_by(*group_exprs)

    selected = {e.alias for e in select_exprs if isinstance(e, exp.Alias)}
    for term in query.order_by:
        if term.field not in selected:
            raise SemanticError(
                f"Cannot order by {term.field!r} because it is not in the result.",
                alternatives=sorted(selected),
            )
        statement = statement.order_by(
            exp.Ordered(this=exp.column(term.field), desc=term.descending)
        )

    if bounded:
        limit = query.limit if query.limit is not None else DEFAULT_LIMIT
        if limit < 1:
            raise SemanticError("A row limit must be at least 1.")
        if limit > MAX_LIMIT:
            warnings.append(f"Row limit reduced from {limit} to {MAX_LIMIT}.")
            limit = MAX_LIMIT
        statement = statement.limit(limit)

    compared = None
    if query.compare is not None:
        # The same question with only the window moved, compiled as its own
        # statement so each side is a plain query anyone can read and re-run.
        prev_start, prev_end = compare_window(query.time_range, query.compare, today=today)
        earlier = compile_metric_query(
            model,
            replace(
                query,
                time_range=TimeRange(kind="absolute", start=prev_start, end=prev_end),
                compare=None,
            ),
            today=today,
        )
        compared = {
            "kind": query.compare,
            "start": prev_start.isoformat(),
            "end": prev_end.isoformat(),
            "sql": earlier.sql,
        }

    return CompiledQuery(
        sql=statement.sql(dialect="duckdb", pretty=True),
        definitions_used=definitions,
        warnings=warnings,
        compare=compared,
    )


def _joined(statement: exp.Select, model: LoadedModel, paths: list) -> exp.Select:
    for rel in merge_paths(paths):
        if not rel.join_columns:
            raise SemanticError(
                f"Relationship {rel.name!r} declares no join columns, so it cannot be used."
            )
        on = None
        for left_col, right_col in rel.join_columns:
            eq = exp.EQ(
                this=exp.column(left_col, table=rel.left),
                expression=exp.column(right_col, table=rel.right),
            )
            on = eq if on is None else exp.And(this=on, expression=eq)
        # LEFT, always: an INNER join here would silently drop fact rows whose
        # lookup is missing, turning a data-quality problem into a wrong total.
        statement = statement.join(_table(model, rel.right), on=on, join_type="LEFT")
    return statement


def _all(conditions: list[exp.Expression]) -> exp.Expression:
    where = conditions[0]
    for extra in conditions[1:]:
        where = exp.And(this=where, expression=extra)
    return where


def compile_dimension_values(
    model: LoadedModel,
    dimension: str,
    filters: tuple[DimensionFilter, ...] = (),
    *,
    limit: int,
) -> str:
    """The distinct values ``dimension`` takes, sorted, as a column ``value``: the
    choices a filter lists.

    ``filters`` narrow it, so a store list holds the stores of the regions chosen.
    A filter on a dimension the list's own dataset cannot reach is left out: a list
    too long is better than none."""
    dim = model.dimensions.get(dimension)
    if dim is None:
        broken = model.why_missing("dimension", dimension)
        if broken:
            raise SemanticError(broken)
        raise SemanticError(
            f"{model.slug!r} has no dimension called {dimension!r}.",
            alternatives=sorted(model.dimensions),
        )
    node = _scalar(dim.expr, alias=dim.dataset, what=f"dimension {dim.name!r} expression")
    conditions: list[exp.Expression] = [
        exp.Not(this=exp.Is(this=node.copy(), expression=exp.null()))
    ]
    paths = []
    for filt in filters:
        other = model.dimensions.get(filt.dimension)
        if other is None:
            continue
        try:
            paths.append(resolve_path(model, dim.dataset, other.dataset))
        except SemanticError:
            continue
        expr = _scalar(other.expr, alias=other.dataset, what=f"dimension {other.name!r} expression")
        conditions.append(_predicate(expr, filt))

    statement = (
        exp.Select(expressions=[exp.alias_(node, exp.to_identifier("value"))])
        .distinct()
        .from_(_table(model, dim.dataset))
    )
    statement = _joined(statement, model, paths).where(_all(conditions))
    return statement.order_by(exp.column("value")).limit(limit).sql(dialect="duckdb", pretty=True)


def legal_dimensions(model: LoadedModel, metric_name: str) -> list[str]:
    """The dimensions a given metric can actually be sliced by.

    The answer to "which combinations are valid?", which turns the assistant's
    dimension choice into a lookup rather than a gamble. That is most of the
    value of declaring relationships at all — and it is what lets a UI offer only
    the combinations that will compile, instead of letting somebody build a query
    the compiler then refuses.
    """
    metric = model.metrics.get(metric_name)
    if metric is None:
        broken = model.why_missing("metric", metric_name)
        if broken:
            raise SemanticError(broken)
        raise SemanticError(
            f"{model.slug!r} has no metric called {metric_name!r}.",
            alternatives=sorted(model.metrics),
        )
    allowed = {metric.dataset} | set(reachable(model, metric.dataset))
    return sorted(d.name for d in model.dimensions.values() if d.dataset in allowed)
