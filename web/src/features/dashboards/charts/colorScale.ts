/**
 * A value as a colour: a heatmap's cells, and a treemap or sunburst coloured by
 * value. Colours are worked out here, so a cell's label can pick its own ink and
 * the scale beside the chart shows the same ramp.
 */
import { contrast } from "@/components/charts/chartColors";
import type { ColorScale, Colour } from "@/types/dashboard";

/** One hue from little to much. On dark, little is the end nearest the surface. */
const SEQUENTIAL = {
  light: ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"],
  dark: ["#0e3d7e", "#1757ac", "#2370cd", "#6aabf1", "#cce3fd"],
};
/** Two hues about a grey that reads as neither. */
const DIVERGING = {
  light: ["#e34948", "#efefef", "#2370cd"],
  dark: ["#e66767", "#383838", "#3987e5"],
};

export interface Scale {
  /** A value's colour; values past either end take that end's. */
  at: (value: number) => string;
  min: number;
  max: number;
  /** The ramp's colours, and how far along it each sits, from 0 to 1. */
  stops: { color: string; offset: number }[];
}

function mix(a: string, b: string, t: number): string {
  const channel = (hex: string, i: number) => parseInt(hex.slice(i, i + 2), 16);
  return `#${[1, 3, 5]
    .map((i) =>
      Math.round(channel(a, i) + (channel(b, i) - channel(a, i)) * t)
        .toString(16)
        .padStart(2, "0"),
    )
    .join("")}`;
}

/**
 * A file's colour as written, for a fill: moving a scale's stop to be seen
 * would bend the ramp, and a cell's text picks its ink to read on any fill.
 */
export const own = (colour: Colour, dark: boolean) =>
  typeof colour === "string" ? colour : dark ? colour.dark : colour.light;

export function colorScale(
  spec: ColorScale | null | undefined,
  values: number[],
  dark: boolean,
): Scale {
  const diverging = spec?.type === "diverging";
  const colors =
    spec?.colors?.map((c) => own(c, dark)) ??
    (diverging ? DIVERGING : SEQUENTIAL)[dark ? "dark" : "light"];
  let low = values.length ? Math.min(...values) : 0;
  let high = values.length ? Math.max(...values) : 0;
  const mid = spec?.mid ?? 0;
  if (diverging && spec?.min == null && spec?.max == null) {
    // The same distance either side of the middle reads equally strong.
    const reach = Math.max(Math.abs(low - mid), Math.abs(high - mid));
    [low, high] = [mid - reach, mid + reach];
  }
  const min = spec?.min ?? (diverging ? Math.min(low, mid) : low);
  const max = spec?.max ?? (diverging ? Math.max(high, mid) : high);
  const along = (value: number, from: number, to: number) =>
    to > from ? Math.min(1, Math.max(0, (value - from) / (to - from))) : 1;
  // A diverging scale's middle colour stands for `mid`, wherever that lies.
  const middle = along(mid, min, max);
  const half = (colors.length - 1) / 2;
  const stops = colors.map((color, i) => ({
    color,
    offset: !diverging
      ? i / (colors.length - 1)
      : i <= half
        ? (i / half) * middle
        : middle + ((i - half) / half) * (1 - middle),
  }));
  const at = (value: number) => {
    const t = along(value, min, max);
    const next = stops.findIndex((s) => s.offset >= t);
    if (next <= 0) return stops[next === 0 ? 0 : stops.length - 1].color;
    const before = stops[next - 1];
    const span = stops[next].offset - before.offset;
    return mix(
      before.color,
      stops[next].color,
      span ? (t - before.offset) / span : 1,
    );
  };
  return { at, min, max, stops };
}

/** White or near-black, whichever reads better on a fill. */
export function inkOn(fill: string): string {
  return contrast(fill, "#ffffff") >= contrast(fill, "#0f172a")
    ? "#ffffff"
    : "#0f172a";
}
