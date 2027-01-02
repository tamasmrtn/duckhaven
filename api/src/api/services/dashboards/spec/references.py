"""The faults that need the whole document: references, uniqueness and size."""

from __future__ import annotations

import re
from dataclasses import dataclass

from api.services.sql_params import in_list_placeholders

from .base import MAX_FILE_WIDGETS, MAX_WIDGETS, WIDGET_WARNING
from .dashboard import DashboardSpec
from .parameters import DimensionParameter, SelectParameter, SqlSource, TimeRangeParameter
from .widgets import DataWidget, TextWidget, Widget

# ── References ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Problem:
    """A reference fault found by :func:`check`, at a dotted path into the file."""

    path: str
    message: str
    warning: bool = False


def check(spec: DashboardSpec) -> list[Problem]:
    """Faults that need the whole document: references, uniqueness and size."""
    problems: list[Problem] = []
    widgets = spec.widgets()
    problems += _sizes(spec, len(widgets))
    problems += _repeated_tabs(spec)

    seen: dict[str, str] = {}
    for path, widget in widgets:
        if widget.id in seen:
            problems.append(
                Problem(
                    f"{path}.id", f"Widget id {widget.id!r} is already used at {seen[widget.id]}."
                )
            )
        else:
            seen[widget.id] = path

    used: set[str] = set()
    for name, param in spec.parameters.items():
        source = _source_of(param)
        if source is not None:
            problems += _check_sql_source(spec.parameters, _source_path(name, param), source, used)
    problems += _loops(spec)
    problems += _text_problems(spec, widgets)

    for path, widget in widgets:
        if isinstance(widget, TextWidget):
            continue
        problems += _check_widget(spec, path, widget, used)

    for name, param in spec.parameters.items():
        if name in used:
            continue
        if isinstance(param, TimeRangeParameter):
            message = f"No widget uses ${name}; write time_range: ${name} in a widget's query."
        elif not isinstance(param, DimensionParameter):
            # A range, a switch or a select reaches only the SQL that binds it.
            message = f"No widget binds ${name}; bind it in an SQL widget's params."
        elif any(
            not isinstance(w, TextWidget) and w.query is not None and w.query.model == param.model
            for _, w in widgets
        ):
            continue
        else:
            message = f"No widget reads model {param.model!r}, so ${name} filters nothing."
        problems.append(Problem(f"parameters.{name}", message, warning=True))
    return problems


def _sizes(spec: DashboardSpec, total: int) -> list[Problem]:
    """Too many widgets in the file, on a tab, or for one view to open quickly."""
    problems: list[Problem] = []
    if spec.tabs and total > MAX_FILE_WIDGETS:
        problems.append(
            Problem(
                "tabs",
                f"A dashboard holds at most {MAX_FILE_WIDGETS} widgets; this one has {total}.",
            )
        )
    for path, rows in spec.layout():
        count = sum(len(row.widgets) for row in rows)
        holder = "A tab" if spec.tabs else "A dashboard"
        if count > MAX_WIDGETS:
            more = "" if spec.tabs else " Split it into tabs."
            problems.append(
                Problem(
                    path,
                    f"{holder} holds at most {MAX_WIDGETS} widgets; this one has {count}.{more}",
                )
            )
        elif count > WIDGET_WARNING:
            opened, other = (
                ("its tab opens", "tab")
                if spec.tabs
                else ("the dashboard opens", "tab or dashboard")
            )
            problems.append(
                Problem(
                    path,
                    f"{count} widgets all run when {opened}; above {WIDGET_WARNING} it opens "
                    f"slowly. Consider a second {other}.",
                    warning=True,
                )
            )
    return problems


def _repeated_tabs(spec: DashboardSpec) -> list[Problem]:
    first: dict[str, int] = {}
    problems: list[Problem] = []
    for t, tab in enumerate(spec.tabs):
        if tab.id in first:
            problems.append(
                Problem(
                    f"tabs[{t}].id", f"Tab id {tab.id!r} is already used at tabs[{first[tab.id]}]."
                )
            )
        else:
            first[tab.id] = t
    return problems


def _check_widget(
    spec: DashboardSpec, path: str, widget: DataWidget, used: set[str]
) -> list[Problem]:
    problems: list[Problem] = []
    declared = spec.parameters

    def kind_of(name: str) -> str | None:
        param = declared.get(name)
        return None if param is None else param.type

    if widget.query is not None and isinstance(widget.query.time_range, str):
        name = widget.query.time_range[1:]
        used.add(name)
        if kind_of(name) != "time_range":
            problems.append(
                Problem(f"{path}.query.time_range", _not_a(name, "time_range", declared))
            )

    for i, name in enumerate(widget.ignore):
        if kind_of(name) != "dimension":
            problems.append(Problem(f"{path}.ignore[{i}]", _not_a(name, "dimension", declared)))

    for name in widget.interactions.set if widget.interactions else ():
        if kind_of(name) not in ("dimension", "select"):
            problems.append(
                Problem(
                    f"{path}.interactions.set.{name}",
                    _not_a(name, "dimension or select", declared),
                )
            )

    if widget.sql is not None:
        problems += _check_sql_source(declared, path, widget, used)
    if widget.drill_through is not None:
        problems += _check_drill_through(declared, f"{path}.drill_through", widget, used)
    return problems


def _check_drill_through(
    declared: dict, path: str, widget: DataWidget, used: set[str]
) -> list[Problem]:
    """The parameters a widget's records and links name."""
    through = widget.drill_through
    problems: list[Problem] = []
    if through.sql is not None:
        bound = {k: v for k, v in through.params.items() if v.startswith("$")}
        source = SqlSource(sql=through.sql, params=bound)
        problems += _check_sql_source(declared, path, source, used)
    for i, link in enumerate(through.links):
        for target, value in link.params.items():
            if value.startswith("$") and value[1:] not in declared:
                where = f"{path}.links[{i}].params.{target}"
                problems.append(Problem(where, _not_a(value[1:], None, declared)))
    return problems


#: A parameter named in text, which shows its value: `$season`. `$$` is a dollar sign.
TEXT_PARAMETER = re.compile(r"\$\$|\$([a-z][a-z0-9_]*)")
#: What in Markdown is never text to fill: code, and where a link goes.
_NOT_TEXT = re.compile(
    r"(`{3,}|~{3,}).*?\1|`[^`\n]*`|\]\([^)]*\)|<[a-z][a-z0-9+.-]*:[^>\s]*>", re.S
)


def text_parameters(text: str, *, markdown: bool = False) -> list[str]:
    """The parameters ``text`` names, in order, each once. In Markdown, code spans,
    code blocks and link targets show as written."""
    if markdown:
        text = _NOT_TEXT.sub(" ", text)
    return list(dict.fromkeys(m[1] for m in TEXT_PARAMETER.finditer(text) if m[1]))


def _text_problems(spec: DashboardSpec, widgets: list[tuple[str, Widget]]) -> list[Problem]:
    """A title, a description or a note can show a parameter's value as `$name`; a
    name the file does not declare shows as written, which is worth a warning."""
    texts: list[tuple[str, str | None, bool]] = [
        ("title", spec.title, False),
        ("description", spec.description, False),
    ]
    texts += [(f"tabs[{t}].title", tab.title, False) for t, tab in enumerate(spec.tabs)]
    for path, widget in widgets:
        texts.append((f"{path}.title", widget.title, False))
        if isinstance(widget, TextWidget):
            texts.append((f"{path}.markdown", widget.markdown, True))
        else:
            texts.append((f"{path}.description", widget.description, False))
    problems: list[Problem] = []
    for path, text, markdown in texts:
        for name in text_parameters(text or "", markdown=markdown):
            if name not in spec.parameters:
                message = f"{_not_a(name, None, spec.parameters)} It shows as written; "
                problems.append(
                    Problem(path, message + "write $$ for a dollar sign.", warning=True)
                )
    return problems


def _source_of(param) -> SqlSource | None:
    """A select's options or a range's bounds: the query that fills its control."""
    return getattr(param, "options", None) or getattr(param, "bounds", None)


def _source_path(name: str, param) -> str:
    return f"parameters.{name}.{'options' if isinstance(param, SelectParameter) else 'bounds'}"


def _loops(spec: DashboardSpec) -> list[Problem]:
    """A parameter's query may bind any other parameter, in whatever order the file
    lists them (a stored file does not keep its keys' order), but never wait on its
    own value, directly or through the queries of others."""
    waits = {}
    for name, param in spec.parameters.items():
        source = _source_of(param)
        bound = {b[1:].partition(".")[0] for b in source.params.values()} if source else set()
        waits[name] = sorted(bound & set(spec.parameters))
    problems: list[Problem] = []
    for name, param in spec.parameters.items():
        loop = _loop(name, waits)
        if loop is None:
            continue
        if len(loop) == 2:
            message = f"${name}'s query binds ${name} itself, a value it is there to fill."
        else:
            through = ", which binds ".join(f"${n}" for n in loop[1:])
            message = f"${name}'s query binds {through}: a query cannot wait on its own value."
        problems.append(Problem(f"{_source_path(name, param)}.params", message))
    return problems


def _loop(start: str, waits: dict[str, list[str]]) -> list[str] | None:
    """The path from ``start`` back to itself through ``waits``, if there is one."""
    stack, seen = [(start, [start])], {start}
    while stack:
        node, path = stack.pop()
        for nxt in waits.get(node, ()):
            if nxt == start:
                return [*path, start]
            if nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, [*path, nxt]))
    return None


def _check_sql_source(declared: dict, path: str, source, used: set[str]) -> list[Problem]:
    """``source``'s SQL and bindings: a widget's, or a parameter's options or bounds."""
    problems: list[Problem] = []
    for placeholder in dict.fromkeys(in_list_placeholders(source.sql)):
        binding = source.params.get(placeholder, "")
        param = declared.get(binding[1:])
        if getattr(param, "multiple", False):
            problems.append(
                Problem(
                    f"{path}.sql",
                    f"IN ${placeholder} compares with a list, which DuckDB refuses; write "
                    f"(${placeholder} IS NULL OR list_contains(${placeholder}, <column>)).",
                )
            )

    for placeholder, binding in source.params.items():
        name, _, part = binding[1:].partition(".")
        used.add(name)
        kind = None if name not in declared else declared[name].type
        where = f"{path}.params.{placeholder}"
        if kind is None:
            problems.append(Problem(where, _not_a(name, None, declared)))
        elif kind == "time_range" and part not in ("start", "end"):
            problems.append(
                Problem(where, f"${name} is a window; bind ${name}.start or ${name}.end.")
            )
        elif kind == "range" and part not in ("min", "max"):
            problems.append(
                Problem(
                    where, f"${name} is a range; bind ${name}.min or ${name}.max, both inclusive."
                )
            )
        elif kind in ("dimension", "boolean", "select") and part:
            what = (
                "true or false"
                if kind == "boolean"
                else "a list of values"
                if declared[name].multiple
                else "one value"
            )
            problems.append(Problem(where, f"${name} is {what}; bind ${name}, without .{part}."))
    return problems


def _not_a(name: str, kind: str | None, declared: dict) -> str:
    param = declared.get(name)
    if param is None:
        names = ", ".join(f"${n}" for n in declared) or "none"
        return f"${name} is not a parameter of this dashboard (declared: {names})."
    return f"${name} is a {param.type} parameter; this needs a {kind} parameter."
