"""Proposed changes to a dashboard: operations on its file, applied without saving.

The assistant does not write a dashboard. It proposes operations against the
dashboard's newest file, the draft when there is one, and a person accepts the
result as the draft or discards it. An operation names what it changes, a widget
or a tab by its ``id`` or a parameter by its name, so a reviewer reads the proposal as a
list of changes rather than as a whole new file to compare.

:func:`apply` works on the file as a plain dict and leaves checking the result
to :func:`~api.services.dashboards.loader.parse`, so a proposal is held to the
same rules as any other file. What it checks itself is what only the operations
can get wrong, such as a widget that is not on the dashboard.
"""

from __future__ import annotations

import copy
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

#: A proposal changes a dashboard by at most this many operations.
MAX_OPERATIONS = 40
_TAB = "The tab's id, on a dashboard with tabs."


class ProposalInvalid(ValueError):
    """An operation that cannot apply to the file, with its position in the list."""

    def __init__(self, index: int, message: str) -> None:
        super().__init__(f"Operation {index + 1}: {message}")
        self.index = index


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetMetadata(_Op):
    """Change the dashboard's title, description or labels. Omitted fields stay."""

    op: Literal["set_metadata"]
    title: str | None = None
    description: str | None = None
    labels: list[str] | None = None


class AddWidget(_Op):
    """Add a widget, at the end of row ``row``, or before ``position`` in it.

    Without ``row``, or with the row after the last, the widget gets a row of its
    own at the end. On a dashboard with tabs, ``tab`` names the tab, and rows are
    counted within it.
    """

    op: Literal["add_widget"]
    widget: dict
    tab: str | None = Field(default=None, description=_TAB)
    row: int | None = Field(default=None, ge=0, description="The row's index, from 0.")
    position: int | None = Field(default=None, ge=0, description="Its index in the row.")


class UpdateWidget(_Op):
    """Replace widget ``id`` with ``widget``, which keeps the same id."""

    op: Literal["update_widget"]
    id: str
    widget: dict


class MoveWidget(_Op):
    """Move widget ``id`` to row ``row``, or to a row of its own at the end.

    The row after the last is a row of its own at the end too. ``tab`` moves it to
    another tab; left out, it stays on its own.
    """

    op: Literal["move_widget"]
    id: str
    tab: str | None = Field(default=None, description=_TAB)
    row: int | None = Field(default=None, ge=0)
    position: int | None = Field(default=None, ge=0)


class RemoveWidget(_Op):
    op: Literal["remove_widget"]
    id: str


class AddTab(_Op):
    """Add an empty tab, at the end or before the tab at ``position``; fill it with
    ``add_widget`` or ``move_widget``.

    A dashboard without tabs moves its rows into a first tab, called
    ``existing_title``.
    """

    op: Literal["add_tab"]
    id: str
    title: str
    position: int | None = Field(default=None, ge=0, description="Its index among the tabs.")
    existing_title: str | None = Field(
        default=None, description="On a dashboard without tabs, the title for what it holds."
    )


class UpdateTab(_Op):
    """Rename tab ``id``."""

    op: Literal["update_tab"]
    id: str
    title: str


class MoveTab(_Op):
    """Move tab ``id`` to index ``position`` among the tabs."""

    op: Literal["move_tab"]
    id: str
    position: int = Field(ge=0)


class RemoveTab(_Op):
    """Remove tab ``id`` and the widgets on it."""

    op: Literal["remove_tab"]
    id: str


class AddParameter(_Op):
    op: Literal["add_parameter"]
    name: str
    parameter: dict


class UpdateParameter(_Op):
    """Replace parameter ``name`` with ``parameter``."""

    op: Literal["update_parameter"]
    name: str
    parameter: dict


class RemoveParameter(_Op):
    op: Literal["remove_parameter"]
    name: str


Operation = Annotated[
    SetMetadata
    | AddWidget
    | UpdateWidget
    | MoveWidget
    | RemoveWidget
    | AddTab
    | UpdateTab
    | MoveTab
    | RemoveTab
    | AddParameter
    | UpdateParameter
    | RemoveParameter,
    Field(discriminator="op"),
]


def apply(data: dict, operations: list[Operation]) -> dict:
    """The file ``data`` with ``operations`` applied in order. ``data`` is left as it is.

    A row or a tab left empty by a move or a removal is dropped. Raises
    :class:`ProposalInvalid` for an operation that names something the file
    does not have, or adds something it already has.
    """
    out = copy.deepcopy(data)
    out.setdefault("parameters", {})
    if not out.get("tabs"):
        out.setdefault("rows", [])
    for index, op in enumerate(operations):
        filled = {tab.get("id") for tab in out.get("tabs", []) if tab.get("rows")}
        try:
            _apply(out, op)
        except _Refused as exc:
            raise ProposalInvalid(index, str(exc)) from None
        for rows in _row_lists(out):
            rows[:] = [row for row in rows if row.get("widgets")]
        if "tabs" in out:
            out["tabs"] = [
                tab for tab in out["tabs"] if tab.get("rows") or tab.get("id") not in filled
            ]
    for key in ("parameters", "rows", "tabs"):
        if not out.get(key):
            out.pop(key, None)
    return out


class _Refused(Exception):
    pass


def _apply(out: dict, op: _Op) -> None:
    if isinstance(op, SetMetadata):
        for key in ("title", "description", "labels"):
            value = getattr(op, key)
            if value is not None:
                out[key] = value
    elif isinstance(op, AddWidget):
        widget_id = op.widget.get("id")
        if widget_id in _ids(out):
            raise _Refused(f"The dashboard already has a widget {widget_id!r}.")
        _place(_rows_of(out, op.tab), op.widget, op.row, op.position)
    elif isinstance(op, UpdateWidget):
        if op.widget.get("id", op.id) != op.id:
            raise _Refused("update_widget keeps the widget's id; use a new widget to rename it.")
        _, row, at = _find(out, op.id)
        row["widgets"][at] = {**op.widget, "id": op.id}
    elif isinstance(op, MoveWidget):
        rows, row, at = _find(out, op.id)
        if op.tab is not None:
            rows = _rows_of(out, op.tab)
        widget = row["widgets"].pop(at)
        _place(rows, widget, op.row, op.position)
    elif isinstance(op, RemoveWidget):
        _, row, at = _find(out, op.id)
        row["widgets"].pop(at)
    elif isinstance(op, AddTab):
        _add_tab(out, op)
    elif isinstance(op, UpdateTab):
        _tab(out, op.id)["title"] = op.title
    elif isinstance(op, MoveTab):
        tab = _tab(out, op.id)
        out["tabs"].remove(tab)
        out["tabs"].insert(op.position, tab)
    elif isinstance(op, RemoveTab):
        out["tabs"].remove(_tab(out, op.id))
    elif isinstance(op, AddParameter):
        if op.name in out["parameters"]:
            raise _Refused(f"The dashboard already has a parameter {op.name!r}.")
        out["parameters"][op.name] = op.parameter
    elif isinstance(op, UpdateParameter):
        _parameter(out, op.name)
        out["parameters"][op.name] = op.parameter
    elif isinstance(op, RemoveParameter):
        _parameter(out, op.name)
        del out["parameters"][op.name]


def _row_lists(out: dict) -> list[list[dict]]:
    """The file's lists of rows: its own, or one a tab."""
    if out.get("tabs"):
        return [tab.setdefault("rows", []) for tab in out["tabs"]]
    return [out.get("rows", [])]


def _ids(out: dict) -> set[str]:
    return {w.get("id") for rows in _row_lists(out) for row in rows for w in row.get("widgets", [])}


def _find(out: dict, widget_id: str) -> tuple[list[dict], dict, int]:
    """The widget's list of rows, its row and its index there."""
    for rows in _row_lists(out):
        for row in rows:
            for at, widget in enumerate(row.get("widgets", [])):
                if widget.get("id") == widget_id:
                    return rows, row, at
    raise _Refused(f"The dashboard has no widget {widget_id!r}.")


def _rows_of(out: dict, tab: str | None) -> list[dict]:
    """The rows an operation adds to: the file's, or those of the tab it names."""
    if out.get("tabs"):
        if tab is None:
            ids = ", ".join(str(t.get("id")) for t in out["tabs"])
            raise _Refused(f"This dashboard has tabs; say which with `tab`: {ids}.")
        return _tab(out, tab).setdefault("rows", [])
    if tab is not None:
        raise _Refused("This dashboard has no tabs; leave `tab` out, or add one with add_tab.")
    return out["rows"]


def _tab(out: dict, tab_id: str) -> dict:
    for tab in out.get("tabs", []):
        if tab.get("id") == tab_id:
            return tab
    raise _Refused(f"The dashboard has no tab {tab_id!r}.")


def _add_tab(out: dict, op: AddTab) -> None:
    if any(tab.get("id") == op.id for tab in out.get("tabs", [])):
        raise _Refused(f"The dashboard already has a tab {op.id!r}.")
    if not out.get("tabs"):
        rows = out.pop("rows", [])
        first = "main" if op.id == "overview" else "overview"
        out["tabs"] = (
            [{"id": first, "title": op.existing_title or "Overview", "rows": rows}] if rows else []
        )
    tabs = out["tabs"]
    tabs.insert(
        len(tabs) if op.position is None else op.position,
        {"id": op.id, "title": op.title, "rows": []},
    )


def _parameter(out: dict, name: str) -> None:
    if name not in out["parameters"]:
        raise _Refused(f"The dashboard has no parameter {name!r}.")


def _place(rows: list[dict], widget: dict, row: int | None, position: int | None) -> None:
    if row is None or row == len(rows):
        rows.append({"widgets": [widget]})
        return
    if row > len(rows):
        raise _Refused(
            f"There is no row {row}; rows count from 0, and row {len(rows)} is a new one "
            "at the end."
        )
    widgets = rows[row]["widgets"]
    widgets.insert(len(widgets) if position is None else position, widget)
