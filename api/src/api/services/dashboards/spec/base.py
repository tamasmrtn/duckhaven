"""Limits, named windows and the value types every part of a file shares."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

from api.schemas.semantic import TimeRangeIn

#: The version this server writes and documents.
SPEC_VERSION = 1
#: The versions this server reads. The policy is the current version and the one
#: before it: a file one version behind is upgraded in memory as it is read, and
#: the stored source text is never rewritten. Anything else is refused with
#: ``unsupported_spec_version``, so a file written for a newer server never half
#: loads on an older one.
SUPPORTED_SPEC_VERSIONS = (1,)

GRID_COLUMNS = 12
MAX_ROWS = 20
MAX_WIDGETS_PER_ROW = 8
#: The most widgets a tab holds, or a dashboard without tabs.
MAX_WIDGETS = 40
MAX_TABS = 10
#: The most widgets across a dashboard's tabs.
MAX_FILE_WIDGETS = 100
#: Every widget on screen runs when it is opened; past this many, opening it
#: gets slow enough to say so.
WIDGET_WARNING = 16
MAX_PARAMETERS = 8
#: Levels one widget can be drilled down.
MAX_DRILL = 5
#: The rows of one page of the records behind a mark.
RECORDS_PAGE = 100
MAX_LABELS = 20
MAX_SQL_LENGTH = 20_000
MAX_MARKDOWN_LENGTH = 4_000
BAR_LIMIT = 50
TABLE_LIMIT = 1_000
#: A line reads more than a table shows: 22 stores over 71 weeks is 1,562
#: points. The semantic compiler caps a query at the same number.
LINE_LIMIT = 5_000
#: The most points an SQL scatter draws; a metric query stops at LINE_LIMIT.
SCATTER_LIMIT = 10_000
#: The palette's distinct colours, and so the series a line draws by default.
SERIES_COLOURS = 8
#: The most series a line draws: past SERIES_COLOURS, the rest are grey.
SERIES_LIMIT = 24
#: The most axes a radar draws; the table view has the rest.
MAX_AXES = 24
#: The most value columns a pivot draws across, and the most value cells in all.
PIVOT_COLUMNS = 200
PIVOT_CELLS = 20_000
#: The most cells a heatmap draws, leaves a treemap or sunburst, and links a sankey.
CELL_LIMIT = 10_000
NODE_LIMIT = 2_000
LINK_LIMIT = 500
#: The most bins a histogram draws, when its file fixes their width.
MAX_HISTOGRAM_BINS = 200
#: The most boxes a boxplot draws.
MAX_BOXES = 50
#: The most panels a faceted line draws; the table view has the rest.
MAX_PANELS = 24
#: The most values a list parameter holds, and the longest a text value may be.
MAX_VALUES = 100
MAX_VALUE_LENGTH = 200
#: The most choices a control lists; a longer list says it is cut.
MAX_OPTIONS = 1_000

#: Named time windows a parameter can default to, in the semantic layer's terms.
TIME_PRESETS: dict[str, TimeRangeIn] = {
    "today": TimeRangeIn(kind="to_date", grain="day"),
    "last_7_days": TimeRangeIn(kind="trailing", grain="day", n=7),
    "last_30_days": TimeRangeIn(kind="trailing", grain="day", n=30),
    "last_90_days": TimeRangeIn(kind="trailing", grain="day", n=90),
    "last_12_months": TimeRangeIn(kind="last_complete", grain="month", n=12),
    "week_to_date": TimeRangeIn(kind="to_date", grain="week"),
    "month_to_date": TimeRangeIn(kind="to_date", grain="month"),
    "quarter_to_date": TimeRangeIn(kind="to_date", grain="quarter"),
    "year_to_date": TimeRangeIn(kind="to_date", grain="year"),
    "last_week": TimeRangeIn(kind="last_complete", grain="week", n=1),
    "last_month": TimeRangeIn(kind="last_complete", grain="month", n=1),
    "last_quarter": TimeRangeIn(kind="last_complete", grain="quarter", n=1),
    "last_year": TimeRangeIn(kind="last_complete", grain="year", n=1),
}

TimePreset = Literal[
    "today",
    "last_7_days",
    "last_30_days",
    "last_90_days",
    "last_12_months",
    "week_to_date",
    "month_to_date",
    "quarter_to_date",
    "year_to_date",
    "last_week",
    "last_month",
    "last_quarter",
    "last_year",
]

NAME_PATTERN = r"^[a-z][a-z0-9_-]*$"
IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_]*$"
PARAM_REF_PATTERN = r"^\$[a-z][a-z0-9_]*$"
BINDING_PATTERN = r"^\$[a-z][a-z0-9_]*(\.(start|end|min|max))?$"

#: The dashboard's name: its address in the workspace and its file name.
Name = Annotated[str, StringConstraints(pattern=NAME_PATTERN, max_length=64)]
#: A widget id or parameter name. Both appear in URLs and in ``$name`` references.
Identifier = Annotated[str, StringConstraints(pattern=IDENTIFIER_PATTERN, max_length=64)]
#: ``$name``: a dashboard parameter, used where a query takes a time range.
ParamRef = Annotated[str, StringConstraints(pattern=PARAM_REF_PATTERN, max_length=65)]
#: ``$name``, ``$name.start`` or ``$name.end``: what an SQL placeholder is bound to.
Binding = Annotated[str, StringConstraints(pattern=BINDING_PATTERN, max_length=71)]
Label = Annotated[str, StringConstraints(min_length=1, max_length=40)]
Scalar = str | int | float | bool | None


#: A result column a link's address takes a value from: {customer}.
LINK_COLUMN = re.compile(r"\{([^{}]+)\}")


def _allowed_link(target: str) -> bool:
    if target.lower().startswith("https://"):
        return True
    return target.startswith("/") and not target.startswith("//")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
