"""The dashboard itself, and the JSON Schema generated from it."""

from __future__ import annotations

from collections.abc import Collection
from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from .base import (
    MAX_LABELS,
    MAX_PARAMETERS,
    MAX_ROWS,
    MAX_TABS,
    Identifier,
    Label,
    Name,
    _Strict,
)
from .parameters import Parameter
from .style import DashboardStyle
from .widgets import Row, Widget

# ── The dashboard ─────────────────────────────────────────────────────────────


class Tab(_Strict):
    """One page of a dashboard. Its widgets run when it is opened."""

    id: Identifier = Field(description="Unique in the file; the address holds it as ?tab=<id>.")
    title: str = Field(min_length=1, max_length=60)
    rows: list[Row] = Field(min_length=1, max_length=MAX_ROWS)


class DashboardSpec(_Strict):
    """A dashboard, as written in its file."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        title="DuckHaven dashboard",
        json_schema_extra={"$schema": "https://json-schema.org/draft/2020-12/schema"},
    )

    version: Literal[1] = Field(description="The format version this file is written for.")
    name: Name = Field(description="Unique in the workspace; the file is <name>.dashboard.yml.")
    title: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    labels: list[Label] = Field(default_factory=list, max_length=MAX_LABELS)
    parameters: dict[Identifier, Parameter] = Field(default_factory=dict, max_length=MAX_PARAMETERS)
    style: DashboardStyle | None = None
    rows: list[Row] = Field(
        default_factory=list,
        max_length=MAX_ROWS,
        description="The widgets, row by row. A file writes rows or tabs.",
    )
    tabs: list[Tab] = Field(
        default_factory=list,
        max_length=MAX_TABS,
        description="Pages of rows, in place of rows. A file writes rows or tabs.",
    )

    @model_validator(mode="after")
    def _laid_out(self) -> DashboardSpec:
        if bool(self.rows) == bool(self.tabs):
            raise ValueError("A dashboard has rows, or tabs that hold rows: write one of the two.")
        return self

    def layout(self) -> list[tuple[str, list[Row]]]:
        """Each list of rows with its path: the file's own, or one a tab."""
        if self.tabs:
            return [(f"tabs[{t}].rows", tab.rows) for t, tab in enumerate(self.tabs)]
        return [("rows", self.rows)]

    def widgets(self) -> list[tuple[str, Widget]]:
        """Every widget with its path, in reading order."""
        return [
            (f"{path}[{r}].widgets[{w}]", widget)
            for path, rows in self.layout()
            for r, row in enumerate(rows)
            for w, widget in enumerate(row.widgets)
        ]

    def written_sql(self, widgets: Collection[str] | None = None) -> list[str]:
        """The SQL written in the file: its parameters' and its widgets', or some widgets'."""
        sources = [
            getattr(param, key, None)
            for param in self.parameters.values()
            for key in ("options", "bounds")
        ]
        chosen = [w for _, w in self.widgets() if widgets is None or w.id in widgets]
        through = [getattr(w, "drill_through", None) for w in chosen]
        return (
            [s.sql for s in sources if s is not None]
            + [w.sql for w in chosen if getattr(w, "sql", None)]
            + [t.sql for t in through if t is not None and t.sql]
        )


def json_schema() -> dict:
    """The JSON Schema for the current version."""
    return DashboardSpec.model_json_schema()
