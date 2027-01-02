"""Checking a dashboard against the semantic layer, as the person asking.

The loader checks a file's shape and its references to its own parameters. This
checks what only the workspace can answer: that each model is published and
visible to the caller, each dimension parameter names a real dimension, each
query widget compiles with the parameters' defaults, and each SQL widget is one
read-only statement. A draft may fail these; publishing may not.

It runs as the caller, so a model they cannot see reads as missing, exactly as
it would on the page. SQL widgets are not checked against grants here: each
viewer's grants apply when the widget runs.
"""

from __future__ import annotations

import uuid
from datetime import date
from functools import lru_cache

import duckdb
from sqlalchemy.ext.asyncio import AsyncSession

from api.models.catalog import Catalog
from api.models.semantic import NATIVE_PROVIDER
from api.services import sql_guard
from api.services.dashboards.chart_spec import unaddable
from api.services.dashboards.drill import DrillStep
from api.services.dashboards.loader import Diagnostic, Loaded
from api.services.dashboards.resolve import Reachable, resolve
from api.services.dashboards.spec import DimensionParameter, TextWidget
from api.services.duckdb_parser import extract_statements, statement_type
from api.services.grants import GrantDenied, extract_table_refs
from api.services.semantic import store as semantic_store
from api.services.semantic.compile import compile_metric_query, legal_dimensions
from api.services.semantic.errors import SemanticError
from api.services.semantic.model import LoadedModel, load_model


async def problems(
    db: AsyncSession,
    loaded: Loaded,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    catalogs: list[Catalog],
    today: date,
) -> list[Diagnostic]:
    """Every fault the workspace finds in ``loaded``, in file order. Empty when it can publish."""
    spec = loaded.spec
    widgets = [(path, w) for path, w in spec.widgets() if not isinstance(w, TextWidget)]
    slugs = {p.model for p in spec.parameters.values() if isinstance(p, DimensionParameter)}
    slugs |= {w.query.model for _, w in widgets if w.query is not None}

    models: dict[str, LoadedModel] = {}
    # A message, and a hint where one helps, for each model a dashboard cannot read.
    missing: dict[str, tuple[str, str | None]] = {}
    for slug in sorted(slugs):
        try:
            row = await semantic_store.get_model(
                db, workspace_id=workspace_id, slug=slug, user_id=user_id, catalogs=catalogs
            )
        except semantic_store.SemanticNotFound:
            missing[slug] = (f"There is no semantic model {slug!r}.", None)
            continue
        if row.status == "draft" and row.provider != NATIVE_PROVIDER:
            missing[slug] = (
                f"Semantic model {slug!r} was imported from {row.provider} and is still a "
                "draft; dashboards read published models only.",
                "An import arrives as a draft. A workspace owner publishes it under Semantic "
                f"models, or with `dh semantic publish {slug}`.",
            )
            continue
        if row.status != "published":
            missing[slug] = (
                f"Semantic model {slug!r} is {row.status}; dashboards read published models only.",
                None,
            )
            continue
        models[slug] = await load_model(db, row)

    found: list[Diagnostic] = []
    for name, param in spec.parameters.items():
        for key in ("options", "bounds"):
            source = getattr(param, key, None)
            message = source and sql_problem(source.sql)
            if message:
                found.append(loaded.at(f"parameters.{name}.{key}.sql", message))
        if not isinstance(param, DimensionParameter):
            continue
        if param.model in missing:
            found.append(loaded.at(f"parameters.{name}.model", *missing[param.model]))
            continue
        model = models[param.model]
        if param.dimension not in model.dimensions:
            found.append(
                loaded.at(
                    f"parameters.{name}.dimension",
                    model.why_missing("dimension", param.dimension)
                    or str(
                        SemanticError(
                            f"{param.model!r} has no dimension {param.dimension!r}.",
                            alternatives=sorted(model.dimensions),
                        )
                    ),
                )
            )

    def reachable(slug: str, metric: str) -> list[str]:
        try:
            return legal_dimensions(models[slug], metric) if slug in models else []
        except SemanticError:
            return []  # the widget's own compile names the metric

    resolved = resolve(spec, {}, today=today, reachable=reachable)
    for path, widget in widgets:
        run = resolved.widgets[widget.id]
        if run.error:
            found.append(loaded.at(path, run.error))
        elif widget.query is not None:
            if widget.query.model in missing:
                found.append(loaded.at(f"{path}.query.model", *missing[widget.query.model]))
                continue
            model = models[widget.query.model]
            problem = unaddable(widget, model.metrics)
            if problem:
                found.append(loaded.at(f"{path}.query.metrics", problem))
                continue
            unknown = [d for d in getattr(widget, "drill_down", ()) if d not in model.dimensions]
            if unknown:
                found.append(
                    loaded.at(
                        f"{path}.drill_down",
                        model.why_missing("dimension", unknown[0])
                        or str(
                            SemanticError(
                                f"{widget.query.model!r} has no dimension {unknown[0]!r}.",
                                alternatives=sorted(model.dimensions),
                            )
                        ),
                    )
                )
                continue
            try:
                compile_metric_query(model, run.query, today=today, bounded=False)
                if run.spark is not None:
                    compile_metric_query(model, run.spark, today=today)
            except SemanticError as exc:
                found.append(loaded.at(f"{path}.query", str(exc)))
        else:
            message = sql_problem(widget.sql)
            if message:
                found.append(loaded.at(f"{path}.sql", message))
    found.extend(_drill_problems(loaded, models, today, reachable, {f.path for f in found}))
    for path, widget in widgets:
        through = widget.drill_through
        message = through and through.sql and sql_problem(through.sql)
        if message:
            found.append(loaded.at(f"{path}.drill_through.sql", message))
    return found


def _drill_problems(
    loaded: Loaded,
    models: dict[str, LoadedModel],
    today: date,
    reachable: Reachable,
    faulted: set[str],
) -> list[Diagnostic]:
    """Every ``drill_down`` level that would not compile, a level at a time."""
    widgets = {
        w.id: (path, w)
        for path, w in loaded.spec.widgets()
        if getattr(w, "drill_down", None)
        and w.query.model in models
        # A widget already at fault would fail at every level for that reason.
        and not any(f == path or f.startswith(f"{path}.") for f in faulted)
    }
    found: list[Diagnostic] = []
    for depth in range(1, max((len(w.drill_down) for _, w in widgets.values()), default=0) + 1):
        steps = [DrillStep(value=None)] * depth
        deep = {i: steps for i, (_, w) in widgets.items() if len(w.drill_down) >= depth}
        resolved = resolve(loaded.spec, {}, today=today, reachable=reachable, drills=deep)
        for widget_id in list(deep):
            path, widget = widgets[widget_id]
            run = resolved.widgets[widget_id]
            problem = run.error
            if problem is None:
                try:
                    model = models[widget.query.model]
                    compile_metric_query(model, run.query, today=today, bounded=False)
                except SemanticError as exc:
                    problem = str(exc)
            if problem:
                found.append(loaded.at(f"{path}.drill_down[{depth - 1}]", problem))
                del widgets[widget_id]
    return found


@lru_cache(maxsize=256)
def sql_problem(sql: str) -> str | None:
    """Why a dashboard may not run ``sql``, or None. Kept by text: an editor runs a file often."""
    try:
        statements = extract_statements(sql)
    except Exception as exc:  # DuckDB's parser errors share no base class worth naming
        return f"SQL parse error: {exc}"
    if len(statements) != 1 or statement_type(statements[0]) != duckdb.StatementType.SELECT:
        return "This SQL runs one SELECT statement."
    try:
        sql_guard.assert_allowed(sql)
        extract_table_refs(sql)
    except (sql_guard.SQLNotAllowed, GrantDenied) as exc:
        return str(exc)
    return None
