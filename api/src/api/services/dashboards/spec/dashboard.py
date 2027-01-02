"""The dashboard itself, and the JSON Schema generated from it."""

from __future__ import annotations

from collections.abc import Collection
from typing import Literal

from pydantic import ConfigDict, Field

from .base import MAX_LABELS, MAX_PARAMETERS, MAX_ROWS, Identifier, Label, Name, _Strict
from .parameters import Parameter
from .style import DashboardStyle
from .widgets import Row, Widget

# ── The dashboard ─────────────────────────────────────────────────────────────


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
    rows: list[Row] = Field(min_length=1, max_length=MAX_ROWS)

    def widgets(self) -> list[tuple[str, Widget]]:
        """Every widget with its path, in reading order."""
        return [
            (f"rows[{r}].widgets[{w}]", widget)
            for r, row in enumerate(self.rows)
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
        return [s.sql for s in sources if s is not None] + [
            w.sql for w in chosen if getattr(w, "sql", None)
        ]


def json_schema() -> dict:
    """The JSON Schema for the current version."""
    return DashboardSpec.model_json_schema()
