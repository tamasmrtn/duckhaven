"""What a widget says about how it draws: columns, axes, formats, marks and panels."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Discriminator, Field, Tag, model_validator

from api.services.semantic.model import presentation_problem

from .base import _Strict


class KpiColumns(_Strict):
    value: str = Field(description="The result column holding the number.")


class LineColumns(_Strict):
    x: str = Field(
        description="The x column: a time, a number such as a week, or a category, read from "
        "its type."
    )
    y: list[str] = Field(min_length=1, max_length=10, description="One line per column.")
    series: str | None = Field(
        default=None, description="Split one y column into a line per value of this column."
    )
    color: str | None = Field(
        default=None,
        description="A column holding each series' colour, as #rrggbb. Needs series.",
    )
    dash: str | None = Field(
        default=None,
        description="A column holding each series' line style: solid or dotted. Needs series.",
    )


class BarColumns(_Strict):
    x: str = Field(description="The category column.")
    y: list[str] = Field(min_length=1, max_length=10, description="One bar per column.")


class _Axis(_Strict):
    title: str | None = Field(
        default=None, min_length=1, max_length=60, description="Shown beside the axis."
    )


class LineXAxis(_Axis):
    tick_interval: float | None = Field(
        default=None,
        gt=0,
        description="The step between ticks on a number axis, such as 5 for every fifth week.",
    )


class LineYAxis(_Axis):
    tick_interval: float | None = Field(default=None, gt=0, description="The step between ticks.")
    min: float | None = Field(
        default=None, description="Where the axis starts; a point below it is cut off."
    )
    max: float | None = Field(
        default=None, description="Where the axis ends; a point above it is cut off."
    )

    @model_validator(mode="after")
    def _check_range(self) -> LineYAxis:
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError(f"y_axis min ({self.min:g}) must be below its max ({self.max:g}).")
        return self


class BarXAxis(_Axis):
    """The category axis, whichever way the bars run."""


class BarYAxis(_Axis):
    """The value axis, whichever way the bars run."""

    tick_interval: float | None = Field(default=None, gt=0, description="The step between ticks.")
    max: float | None = Field(
        default=None, gt=0, description="Where the axis ends; a bar past it is cut short."
    )

    @model_validator(mode="before")
    @classmethod
    def _no_min(cls, data: object) -> object:
        if isinstance(data, dict) and "min" in data:
            raise ValueError(
                "A bar starts at zero, since its length is its value, so its y_axis takes no min."
            )
        return data


class ColumnFormat(_Strict):
    """How one result column reads: the display rules a metric has, for SQL."""

    label: str | None = Field(
        default=None,
        min_length=1,
        max_length=60,
        description="What headers, legends and tooltips call the column.",
    )
    format: Literal["number", "percent", "currency", "duration", "bytes"] | None = Field(
        default=None,
        description="A percent is a ratio (0.25 reads 25%), a duration is in seconds.",
    )
    unit: str | None = Field(default=None, description="A plain number's unit, such as weeks.")
    currency: str | None = Field(
        default=None, description="An ISO 4217 code, such as EUR, for format: currency."
    )
    decimals: int | None = Field(
        default=None,
        ge=0,
        le=6,
        description="Digits after the point. On a clock, the digits of a second's fraction.",
    )
    style: Literal["units", "clock"] | None = Field(
        default=None,
        description="How a duration reads: units, 1m 21s, or clock, 1:21.346.",
    )

    @model_validator(mode="after")
    def _check(self) -> ColumnFormat:
        problem = presentation_problem(self.format, self.unit, self.currency, None, noun="column")
        if problem is not None:
            raise ValueError(problem)
        if self.style is not None and self.format != "duration":
            raise ValueError(
                "style says how a duration reads, so the column needs format: duration."
            )
        if self.decimals is not None and self.format == "bytes":
            raise ValueError("Bytes pick their own unit and decimals; leave decimals out.")
        if self.decimals is not None and self.format == "duration" and self.style != "clock":
            raise ValueError(
                "decimals sets a clock's fraction of a second; add style: clock, or leave "
                "decimals out."
            )
        return self


class PointMarker(_Strict):
    """Marks the points of a line where a result column is true, such as a promotion."""

    when: str = Field(description="A BOOLEAN column: a point is marked where it is true.")
    label: str | None = Field(
        default=None,
        min_length=1,
        max_length=40,
        description="What a mark means, in the tooltip and the legend. Defaults to the column.",
    )
    size: str | None = Field(
        default=None, description="A number column: a larger value draws a larger mark."
    )
    tooltip: list[str] = Field(
        default_factory=list, max_length=5, description="Columns the tooltip lists at a mark."
    )


class EndLabel(_Strict):
    """Names each line at its last point, in place of a legend."""

    at: Literal["last"] = Field(description="Where the label goes: the line's last point.")
    label: str = Field(description="The column holding each series' label, such as a name.")


def _marker_kind(value: object) -> str:
    return (
        "end"
        if isinstance(value, EndLabel) or (isinstance(value, dict) and "at" in value)
        else "point"
    )


Marker = Annotated[
    Annotated[PointMarker, Tag("point")] | Annotated[EndLabel, Tag("end")],
    Discriminator(_marker_kind),
]


class Facet(_Strict):
    """Small multiples: a panel per value of a result column, on shared axes."""

    by: str = Field(description="The column whose values each get a panel, such as a region.")
    per_row: int = Field(default=3, ge=1, le=6, description="Panels side by side on a wide page.")
