import uuid
from typing import Literal

from pydantic import BaseModel


class SearchResultOut(BaseModel):
    """A single command-palette (⌘K) result.

    Deliberately minimal — just enough for the palette to show disambiguating
    parent-path context and build its destination route without a second
    round-trip. Catalog/schema/table results are name-addressed (they have no
    separate routable id; a catalog result carries its slug in both `name` and
    `catalog`); saved queries carry their real id plus
    enough to seed a worksheet tab the same way SavedQueriesPage does.
    Dashboards and semantic models carry the key their page is addressed by in
    `name` (a dashboard's name, a model's slug) and the label to show in `title`.
    """

    type: Literal["catalog", "schema", "table", "saved_query", "dashboard", "semantic_model"]
    name: str
    title: str | None = None
    catalog: str | None = None
    schema_name: str | None = None
    # For a table result: `VIEW` when it is a view.
    table_type: str | None = None
    id: uuid.UUID | None = None
    sql: str | None = None
    default_agent_id: uuid.UUID | None = None


class SearchResultsOut(BaseModel):
    """A search report.

    Deliberately not the collection page envelope: search is truncated by
    `limit`, not walked with a cursor. `has_more` says the result set was cut, so
    the palette can tell the user to narrow rather than offering a next page that
    does not exist.
    """

    items: list[SearchResultOut]
    has_more: bool = False
