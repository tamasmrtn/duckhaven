"""The options every chart type shares: colour, legend, labels, tooltip and overlays.

Each only says how something already queried is drawn. None of them changes a
widget's SQL.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Discriminator, Field, StringConstraints, Tag, field_validator, model_validator

from .base import Scalar, _Strict

#: The most values one widget, or a dashboard, colours by name.
MAX_COLOURS = 200
#: The most colours a palette holds: the most series a chart draws.
MAX_PALETTE = 24

HexColour = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]


class ThemeColour(_Strict):
    """A colour of its own on each theme."""

    light: HexColour = Field(description="#rrggbb on the light theme.")
    dark: HexColour = Field(description="#rrggbb on the dark theme.")


def _colour_kind(value: object) -> str:
    return "theme" if isinstance(value, dict | ThemeColour) else "hex"


Colour = Annotated[
    Annotated[HexColour, Tag("hex")] | Annotated[ThemeColour, Tag("theme")],
    Discriminator(_colour_kind),
]


def _text_keys(value: object) -> object:
    """A YAML key such as 2024 or true names a series by its text."""
    if not isinstance(value, dict):
        return value
    return {
        str(key).lower() if isinstance(key, bool) else str(key): item for key, item in value.items()
    }


Palette = Annotated[list[Colour], Field(min_length=1, max_length=MAX_PALETTE)]


class DashboardStyle(_Strict):
    """Colours every chart on the dashboard starts from, so one value keeps one colour."""

    palette: Palette | None = Field(
        default=None, description="The colours series take, in place of the built-in eight."
    )
    colors: dict[str, Colour] = Field(
        default_factory=dict,
        max_length=MAX_COLOURS,
        description="A colour for a series, category or metric, by name, such as "
        "{EMEA: '#2563eb'}.",
    )

    _keys = field_validator("colors", mode="before")(_text_keys)


Operator = Literal["eq", "ne", "gt", "gte", "lt", "lte", "between", "in"]


class Condition(_Strict):
    column: str = Field(description="The result column to test.")
    op: Operator
    value: Scalar | list[Scalar] = Field(
        description="What to test against: two values for between, a list for in."
    )

    @model_validator(mode="after")
    def _shape(self) -> Condition:
        listed = isinstance(self.value, list)
        if self.op == "between" and (not listed or len(self.value) != 2):
            raise ValueError("between takes two values: [low, high].")
        if self.op == "in" and (not listed or not self.value):
            raise ValueError("in takes a list of values.")
        if self.op not in ("between", "in") and listed:
            raise ValueError(f"{self.op} takes one value; use in for a list.")
        return self


class ColorRule(_Strict):
    """Colours what a row draws when its column meets a condition."""

    when: Condition
    color: Colour


class ColorScale(_Strict):
    """How a value reads as a colour, on a heatmap, a treemap or a sunburst."""

    type: Literal["sequential", "diverging"] = Field(
        default="sequential",
        description="sequential runs from little to much, diverging both ways from mid.",
    )
    colors: list[Colour] | None = Field(
        default=None,
        min_length=2,
        max_length=7,
        description="The stops from the lowest value to the highest. By default one hue, "
        "or two about a grey middle.",
    )
    min: float | None = Field(default=None, description="The value the first colour stands for.")
    max: float | None = Field(default=None, description="The value the last colour stands for.")
    mid: float | None = Field(
        default=None, description="The value a diverging scale's middle stands for; 0 if left out."
    )
    show: bool = Field(default=True, description="Draw the scale beside the chart.")

    @model_validator(mode="after")
    def _ends(self) -> ColorScale:
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError(f"color_scale min ({self.min:g}) must be below max ({self.max:g}).")
        if self.mid is not None:
            if self.type != "diverging":
                raise ValueError("mid is the middle of a diverging scale; set type: diverging.")
            if (self.min is not None and self.mid <= self.min) or (
                self.max is not None and self.mid >= self.max
            ):
                raise ValueError("color_scale mid sits between min and max.")
        if self.type == "diverging" and self.colors is not None and len(self.colors) < 3:
            raise ValueError("A diverging scale takes a low, a middle and a high colour.")
        return self


class Legend(_Strict):
    show: bool = True
    position: Literal["top", "bottom", "right"] = "top"
    hidden: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Series that start hidden; a click on the legend shows them.",
    )


class Labels(_Strict):
    """Values written on the chart itself."""

    show: bool = True
    position: Literal["auto", "inside", "outside"] = "auto"
    content: Literal["value", "percent", "name"] = Field(
        default="value",
        description="percent is the value's share of its x, or of the whole.",
    )
    totals: bool = Field(default=False, description="Write the total past each stack of bars.")


class Tooltip(_Strict):
    mode: Literal["axis", "item", "none"] = Field(
        default="axis",
        description="axis lists every series at the point, item the one under the pointer.",
    )
    columns: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="Further result columns the tooltip lists.",
    )
    sort: Literal["value", "series"] | None = Field(
        default=None,
        description="value lists the largest first; series keeps the legend's order. Lines "
        "and areas default to value.",
    )


Dash = Literal["solid", "dashed", "dotted"]


class ReferenceLine(_Strict):
    """A line across the chart at a fixed value, or at a statistic of the values drawn."""

    value: float | str | None = Field(
        default=None,
        description="Where the line runs: a number on a value axis, or an x value on axis: x.",
    )
    stat: Literal["avg", "median", "min", "max"] | None = Field(
        default=None, description="A statistic of the values drawn, in place of value."
    )
    of: str | None = Field(
        default=None,
        description="The y column or metric stat reads. By default every series on that axis.",
    )
    axis: Literal["x", "y", "y2"] = "y"
    label: str | None = Field(default=None, min_length=1, max_length=60)
    color: Colour | None = None
    dash: Dash = "dashed"

    @model_validator(mode="after")
    def _place(self) -> ReferenceLine:
        if (self.value is None) == (self.stat is None):
            raise ValueError("A reference line takes value or stat, one of the two.")
        if self.axis == "x" and self.stat is not None:
            raise ValueError("stat reads the values drawn, so it goes on a y axis.")
        if self.axis != "x" and isinstance(self.value, str):
            raise ValueError("A y axis holds numbers, so value is a number.")
        if self.of is not None and self.stat is None:
            raise ValueError("of names the column stat reads, so it needs stat.")
        return self


class ReferenceBand(_Strict):
    """A shaded stretch of an axis, such as a target range or a season."""

    start: float | str = Field(description="Where the band starts.")
    end: float | str = Field(description="Where the band ends.")
    axis: Literal["x", "y", "y2"] = "y"
    label: str | None = Field(default=None, min_length=1, max_length=60)
    color: Colour | None = None

    @model_validator(mode="after")
    def _place(self) -> ReferenceBand:
        if self.axis != "x" and (isinstance(self.start, str) or isinstance(self.end, str)):
            raise ValueError("A y axis holds numbers, so start and end are numbers.")
        return self


class Annotation(_Strict):
    """A note on one x value, such as a launch."""

    x: float | str = Field(description="The x value the note is on.")
    y: float | None = Field(
        default=None, description="Pin the note at this value; otherwise a line marks the x."
    )
    label: str = Field(min_length=1, max_length=60)
    color: Colour | None = None


class Trend(_Strict):
    """A fitted line drawn over each series."""

    type: Literal["linear", "moving_average"]
    window: int | None = Field(
        default=None, ge=2, le=100, description="Points a moving average covers."
    )

    @model_validator(mode="after")
    def _window(self) -> Trend:
        if (self.type == "moving_average") != (self.window is not None):
            raise ValueError("A moving_average takes a window; a linear trend takes none.")
        return self
