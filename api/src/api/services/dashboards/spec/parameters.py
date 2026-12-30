"""The dashboard's parameters: the filters a viewer sets."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, Tag, model_validator

from .base import (
    MAX_OPTIONS,
    MAX_SQL_LENGTH,
    MAX_VALUES,
    Binding,
    Identifier,
    Scalar,
    TimePreset,
    _Strict,
)
from .query import DashboardTimeRange, _by_value_type

# ── Parameters ────────────────────────────────────────────────────────────────


TimeDefault = Annotated[
    Annotated[DashboardTimeRange, Tag("window")] | Annotated[TimePreset, Tag("preset")],
    _by_value_type("preset"),
]


class TimeRangeParameter(_Strict):
    """A window that widgets opt into by writing ``time_range: $name``."""

    type: Literal["time_range"]
    label: str | None = Field(default=None, max_length=80)
    default: TimeDefault | None = Field(
        default=None, description="A preset such as last_30_days, or a window. Omitted: all time."
    )


class DimensionParameter(_Strict):
    """Values of a dimension, applied to every query widget that can use them."""

    type: Literal["dimension"]
    label: str | None = Field(default=None, max_length=80)
    model: Identifier = Field(description="The semantic model the dimension belongs to.")
    dimension: str = Field(min_length=1, max_length=255)
    default: Scalar | list[Scalar] = Field(
        default=None,
        description="One value, or with multiple: true a list of them. Omitted: every value.",
    )
    multiple: bool = Field(
        default=False,
        description=f"Hold up to {MAX_VALUES} values; a widget keeps the rows matching any.",
    )

    @model_validator(mode="after")
    def _check_default(self) -> DimensionParameter:
        _list_default(self.default, self.multiple)
        return self


def _list_default(default: object, multiple: bool) -> None:
    if not isinstance(default, list):
        return
    if not multiple:
        raise ValueError("A list default needs multiple: true.")
    if len(default) > MAX_VALUES:
        raise ValueError(
            f"A default holds at most {MAX_VALUES} values; this one has {len(default)}."
        )
    if any(v is None for v in default):
        raise ValueError("A list default holds values, not null; leave it out for every value.")


class SqlSource(_Strict):
    """A query the dashboard runs as the viewer, with the view, to fill a control."""

    sql: str = Field(min_length=1, max_length=MAX_SQL_LENGTH, description="One SELECT.")
    params: dict[Identifier, Binding] = Field(
        default_factory=dict,
        max_length=20,
        description="Its placeholders, each bound to another parameter, whose value it waits for.",
    )


class RangeParameter(_Strict):
    """Two numbers, both inclusive, that an SQL widget binds as $name.min and $name.max."""

    type: Literal["range"]
    label: str | None = Field(default=None, max_length=80)
    min: float = Field(description="The lowest value the viewer can pick.")
    max: float = Field(description="The highest value the viewer can pick.")
    step: float = Field(default=1, gt=0, description="How far one notch of the slider moves.")
    default: list[float] | None = Field(
        default=None,
        min_length=2,
        max_length=2,
        description="[low, high], both inclusive. Omitted: the whole range.",
    )
    bounds: SqlSource | None = Field(
        default=None,
        description="A query whose first row's min and max columns narrow the slider for "
        "the view, such as the weeks of the season chosen. Inside min and max.",
    )

    @model_validator(mode="after")
    def _check_range(self) -> RangeParameter:
        if self.min >= self.max:
            raise ValueError(f"A range's min ({self.min:g}) must be below its max ({self.max:g}).")
        if self.default is not None:
            lo, hi = self.default
            if lo > hi:
                raise ValueError(
                    f"A range's default runs low to high; [{lo:g}, {hi:g}] runs backwards."
                )
            if lo < self.min or hi > self.max:
                raise ValueError(
                    f"A range's default lies between its min ({self.min:g}) and max "
                    f"({self.max:g}); [{lo:g}, {hi:g}] does not."
                )
        return self

    @property
    def whole(self) -> bool:
        """Whether the range counts in whole numbers, such as weeks."""
        return all(float(n).is_integer() for n in (self.min, self.max, self.step))


class BooleanParameter(_Strict):
    """A switch, true or false, that an SQL widget binds as $name."""

    type: Literal["boolean"]
    label: str | None = Field(default=None, max_length=80)
    default: bool = False


class SelectParameter(_Strict):
    """One value, or several, from the rows of a query; an SQL widget binds it as $name."""

    type: Literal["select"]
    label: str | None = Field(default=None, max_length=80)
    options: SqlSource = Field(
        description="A query of the choices: a value column, and a label column to show in "
        f"its place. Listed in the query's order, up to {MAX_OPTIONS}."
    )
    multiple: bool = Field(
        default=False, description=f"Hold up to {MAX_VALUES} values, bound as a VARCHAR[] list."
    )
    default: Scalar | list[Scalar] = Field(
        default=None,
        description="One value, or with multiple: true a list of them. Omitted: none.",
    )
    required: bool = Field(
        default=False,
        description="Never empty: with no value chosen, the view takes the first option.",
    )

    @model_validator(mode="after")
    def _check_default(self) -> SelectParameter:
        _list_default(self.default, self.multiple)
        if self.required and self.multiple:
            raise ValueError(
                "A select that holds several values can hold none, so it cannot be required."
            )
        return self


Parameter = Annotated[
    TimeRangeParameter | DimensionParameter | RangeParameter | BooleanParameter | SelectParameter,
    Field(discriminator="type"),
]
