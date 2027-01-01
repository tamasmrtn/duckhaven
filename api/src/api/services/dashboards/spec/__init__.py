"""The dashboard file format.

A dashboard is one YAML document: a version, a name, a few parameters, and rows
of widgets. These models are the format's only definition. The loader validates
against them, ``GET /dashboard-schema`` publishes the JSON Schema generated from
them, and every author (a person, the CLI, the assistant, an MCP client) is held
to the same rules.

Two kinds of rule live here:

- **Shape**, on the models: unknown keys are refused rather than ignored, types
  are strict (``yes`` is not a boolean, ``"5"`` is not a number), and each widget
  type accepts only the query shapes it can draw.
- **References**, in :func:`check`: a ``$name`` names a declared parameter of the
  right kind, widget ids are unique, the dashboard stays within its size limits.
  These need the whole document, and they report the exact path they fault.

Whether a model, metric or dimension exists is a question for the semantic layer,
answered when the dashboard is compiled; nothing here touches the database.
"""

from __future__ import annotations

from .base import (
    BAR_LIMIT,
    BINDING_PATTERN,
    GRID_COLUMNS,
    IDENTIFIER_PATTERN,
    LINE_LIMIT,
    MAX_LABELS,
    MAX_MARKDOWN_LENGTH,
    MAX_OPTIONS,
    MAX_PANELS,
    MAX_PARAMETERS,
    MAX_ROWS,
    MAX_SQL_LENGTH,
    MAX_VALUE_LENGTH,
    MAX_VALUES,
    MAX_WIDGETS,
    MAX_WIDGETS_PER_ROW,
    NAME_PATTERN,
    PARAM_REF_PATTERN,
    SERIES_COLOURS,
    SERIES_LIMIT,
    SPEC_VERSION,
    SUPPORTED_SPEC_VERSIONS,
    TABLE_LIMIT,
    TIME_PRESETS,
    WIDGET_WARNING,
    Binding,
    Identifier,
    Label,
    Name,
    ParamRef,
    Scalar,
    TimePreset,
)
from .dashboard import (
    DashboardSpec,
    json_schema,
)
from .options import (
    BarColumns,
    BarXAxis,
    BarYAxis,
    ColumnFormat,
    EndLabel,
    Facet,
    KpiColumns,
    LineColumns,
    LineXAxis,
    LineYAxis,
    Marker,
    PointMarker,
)
from .parameters import (
    BooleanParameter,
    DimensionParameter,
    Parameter,
    RangeParameter,
    SelectParameter,
    SqlSource,
    TimeDefault,
    TimeRangeParameter,
)
from .query import (
    DashboardFilter,
    DashboardOrder,
    DashboardQuery,
    DashboardTimeRange,
    TimeRangeOrRef,
)
from .references import (
    TEXT_PARAMETER,
    Problem,
    check,
    text_parameters,
)
from .widgets import (
    BarWidget,
    DataWidget,
    KpiWidget,
    LineWidget,
    Row,
    TableWidget,
    TextWidget,
    Widget,
    markdown_problem,
)

__all__ = [
    "BAR_LIMIT",
    "BINDING_PATTERN",
    "BarColumns",
    "BarWidget",
    "BarXAxis",
    "BarYAxis",
    "Binding",
    "BooleanParameter",
    "ColumnFormat",
    "DashboardFilter",
    "DashboardOrder",
    "DashboardQuery",
    "DashboardSpec",
    "DashboardTimeRange",
    "DataWidget",
    "DimensionParameter",
    "EndLabel",
    "Facet",
    "GRID_COLUMNS",
    "IDENTIFIER_PATTERN",
    "Identifier",
    "KpiColumns",
    "KpiWidget",
    "LINE_LIMIT",
    "Label",
    "LineColumns",
    "LineWidget",
    "LineXAxis",
    "LineYAxis",
    "MAX_LABELS",
    "MAX_MARKDOWN_LENGTH",
    "MAX_OPTIONS",
    "MAX_PANELS",
    "MAX_PARAMETERS",
    "MAX_ROWS",
    "MAX_SQL_LENGTH",
    "MAX_VALUES",
    "MAX_VALUE_LENGTH",
    "MAX_WIDGETS",
    "MAX_WIDGETS_PER_ROW",
    "Marker",
    "NAME_PATTERN",
    "Name",
    "PARAM_REF_PATTERN",
    "ParamRef",
    "Parameter",
    "PointMarker",
    "Problem",
    "RangeParameter",
    "Row",
    "SERIES_COLOURS",
    "SERIES_LIMIT",
    "SPEC_VERSION",
    "SUPPORTED_SPEC_VERSIONS",
    "Scalar",
    "SelectParameter",
    "SqlSource",
    "TABLE_LIMIT",
    "TEXT_PARAMETER",
    "TIME_PRESETS",
    "TableWidget",
    "TextWidget",
    "TimeDefault",
    "TimePreset",
    "TimeRangeOrRef",
    "TimeRangeParameter",
    "WIDGET_WARNING",
    "Widget",
    "check",
    "json_schema",
    "markdown_problem",
    "text_parameters",
]
