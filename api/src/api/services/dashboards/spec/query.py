"""A widget's metric query, in the semantic layer's own request models made strict."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from pydantic import ConfigDict, Discriminator, Field, Tag, model_validator

from api.schemas.semantic import DimensionFilterIn, MetricQueryIn, OrderTermIn, TimeRangeIn

from .base import ParamRef

# ── Queries ───────────────────────────────────────────────────────────────────
# The semantic layer's own request models, made strict. A widget's query is the
# same object the compile endpoint takes, so it means the same thing here.


class DashboardTimeRange(TimeRangeIn):
    model_config = ConfigDict(extra="forbid", strict=True)

    # Dates arrive as text in JSON; strict mode would refuse every one of them.
    start: date | None = Field(default=None, strict=False)
    end: date | None = Field(default=None, strict=False)

    @model_validator(mode="after")
    def _ordered(self) -> DashboardTimeRange:
        if self.start is not None and self.end is not None and self.end <= self.start:
            raise ValueError(
                f"The window ends ({self.end}) on or before it starts ({self.start}); "
                "end is exclusive, so it must be later."
            )
        return self


class DashboardFilter(DimensionFilterIn):
    model_config = ConfigDict(extra="forbid", strict=True)


class DashboardOrder(OrderTermIn):
    model_config = ConfigDict(extra="forbid", strict=True)


def _by_value_type(text_tag: str):
    def pick(value: object) -> str:
        return text_tag if isinstance(value, str) else "window"

    return Discriminator(pick)


TimeRangeOrRef = Annotated[
    Annotated[DashboardTimeRange, Tag("window")] | Annotated[ParamRef, Tag("ref")],
    _by_value_type("ref"),
]


class DashboardQuery(MetricQueryIn):
    """A metric query whose time range may be a dashboard parameter."""

    model_config = ConfigDict(extra="forbid", strict=True)

    time_range: TimeRangeOrRef | None = Field(
        default=None,
        description="A window, or $name to use a time_range parameter.",
    )
    filters: list[DashboardFilter] = Field(default_factory=list, max_length=20)
    order_by: list[DashboardOrder] = Field(default_factory=list, max_length=5)
