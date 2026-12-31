/**
 * What a chart draws over its series: reference lines and bands, annotations
 * and trend lines.
 */
import type { ChartSpec, Colour } from "@/types/dashboard";
import type { ChartSeries, Datum } from "../../chartData";
import { formatValue, type ValueFormat } from "../../format";
import type { ChartTheme } from "../theme";

/** The number a series holds at a point, or null. */
export function valueAt(d: Datum, key: string): number | null {
  const v = d[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

/** A reference line across the plot, its value worked out. */
export interface Reference {
  /** The value axis, or `x` for a line at a position. */
  axis: "x" | "y" | "y2";
  value: number | string;
  text: string;
  color?: Colour | null;
  dash: "solid" | "dashed" | "dotted";
}

function statistic(values: number[], stat: "avg" | "median" | "min" | "max") {
  if (stat === "min") return Math.min(...values);
  if (stat === "max") return Math.max(...values);
  if (stat === "avg") {
    return values.reduce((sum, v) => sum + v, 0) / values.length;
  }
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2
    ? sorted[middle]
    : (sorted[middle - 1] + sorted[middle]) / 2;
}

const STATS = {
  avg: "Average",
  median: "Median",
  min: "Lowest",
  max: "Highest",
};

/**
 * The chart's reference lines, each at its value: a fixed one, or a statistic
 * of the series drawn, so hiding a series moves it.
 */
export function references(
  chart: ChartSpec,
  data: Datum[],
  series: ChartSeries[],
): Reference[] {
  return (chart.reference_lines ?? []).flatMap((line): Reference[] => {
    let value = line.value ?? null;
    let format: ValueFormat = {};
    if (line.stat) {
      const own = series.filter(
        (s) =>
          (s.measure.axis ?? "left") ===
            (line.axis === "y2" ? "right" : "left") &&
          (!line.of || s.measure.field === line.of),
      );
      const values = own.flatMap((s) =>
        data.flatMap((d) => valueAt(d, s.key) ?? []),
      );
      if (values.length === 0) return [];
      value = statistic(values, line.stat);
      format = own[0].measure;
    }
    if (value === null) return [];
    const shown =
      line.axis === "x" ? String(value) : formatValue(value, format);
    const name = line.label ?? (line.stat ? STATS[line.stat] : null);
    return [
      {
        axis: line.axis,
        value,
        text: name ? `${name}: ${shown}` : shown,
        color: line.color,
        dash: line.dash,
      },
    ];
  });
}

/**
 * Where a position the file names sits on the x axis: a number axis's value,
 * else the point whose text it is or starts, such as `2026-03-01` for that
 * day's midnight. Null when the chart holds no such point.
 */
export function positionOf(
  value: number | string,
  data: Datum[],
  numeric: boolean,
): number | string | null {
  if (numeric) {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  const text = String(value);
  return (
    data.find((d) => d.x === text)?.x ??
    data.find((d) => d.x.startsWith(text))?.x ??
    null
  );
}

/** Each series' trend: a least squares line, or a moving average. */
export function trendOf(
  trend: NonNullable<ChartSpec["trend"]>,
  data: Datum[],
  key: string,
  numeric: boolean,
): (number | null)[] {
  const values = data.map((d) => valueAt(d, key));
  if (trend.type === "moving_average") {
    const window = trend.window ?? 2;
    return values.map((_, i) => {
      if (i < window - 1) return null;
      const held = values
        .slice(i - window + 1, i + 1)
        .filter((v): v is number => v !== null);
      return held.length === 0
        ? null
        : held.reduce((sum, v) => sum + v, 0) / held.length;
    });
  }
  const points = values.flatMap((y, i) =>
    y === null ? [] : [{ x: numeric ? data[i].xn! : i, y }],
  );
  if (points.length < 2) return values.map(() => null);
  const mean = (pick: (p: { x: number; y: number }) => number) =>
    points.reduce((sum, p) => sum + pick(p), 0) / points.length;
  const mx = mean((p) => p.x);
  const my = mean((p) => p.y);
  const spread = points.reduce((sum, p) => sum + (p.x - mx) ** 2, 0);
  const slope =
    spread === 0
      ? 0
      : points.reduce((sum, p) => sum + (p.x - mx) * (p.y - my), 0) / spread;
  return data.map((d, i) => my + slope * ((numeric ? d.xn! : i) - mx));
}

/**
 * The series that carries the lines, bands and labelled points of one value
 * axis. It draws nothing itself, so hiding a series never takes them along.
 */
export function overlaySeries({
  chart,
  lines,
  data,
  numeric,
  horizontal,
  side,
  theme,
  colour,
  outside = false,
}: {
  chart: ChartSpec;
  lines: Reference[];
  data: Datum[];
  numeric: boolean;
  horizontal: boolean;
  /** Which value axis the carrier sits on; positions go with the left. */
  side: "y" | "y2";
  theme: ChartTheme;
  colour: (chosen: Colour | null | undefined) => string;
  /** Name a line across the plot past its end, clear of labels inside. */
  outside?: boolean;
}): object | null {
  const position = horizontal ? "yAxis" : "xAxis";
  const value = horizontal ? "xAxis" : "yAxis";
  const here = (axis: "x" | "y" | "y2") =>
    axis === side || (axis === "x" && side === "y");
  const label = {
    fontSize: 10,
    fontFamily: theme.font,
    color: theme.textSecondary,
    // A halo keeps a name read where it lies over a fill.
    textBorderColor: theme.surface,
    textBorderWidth: 2,
  };
  const at = (v: number | string) => positionOf(v, data, numeric);
  // A line lying across the plot names itself above its far end, inside the
  // plot; one standing upright names itself over its top, which is where it
  // starts on sideways bars, whose names read downwards.
  const placed = (along: boolean) => ({
    ...label,
    position:
      along === horizontal && !outside
        ? "insideEndTop"
        : horizontal && !along
          ? "start"
          : "end",
  });

  const markLines: object[] = lines
    .filter((line) => here(line.axis))
    .flatMap((line) => {
      const where = line.axis === "x" ? at(line.value) : line.value;
      if (where === null) return [];
      return [
        {
          [line.axis === "x" ? position : value]: where,
          lineStyle: { color: colour(line.color), type: line.dash, width: 1 },
          label: {
            ...placed(line.axis === "x"),
            formatter: () => line.text,
          },
        },
      ];
    });
  const markPoints: object[] = [];
  if (side === "y") {
    for (const note of chart.annotations ?? []) {
      const x = at(note.x);
      if (x === null) continue;
      if (note.y == null) {
        markLines.push({
          [position]: x,
          lineStyle: { color: colour(note.color), type: "dotted", width: 1 },
          label: { ...placed(true), formatter: () => note.label },
        });
        continue;
      }
      markPoints.push({
        coord: horizontal ? [note.y, x] : [x, note.y],
        symbol: "circle",
        symbolSize: 7,
        itemStyle: { color: colour(note.color) },
        label: {
          ...label,
          show: true,
          position: "top",
          formatter: () => note.label,
        },
      });
    }
  }
  const areas = (chart.reference_bands ?? [])
    .filter((band) => here(band.axis))
    .flatMap((band) => {
      const along = band.axis === "x" ? position : value;
      const [start, end] =
        band.axis === "x"
          ? [at(band.start), at(band.end)]
          : [band.start, band.end];
      if (start === null || end === null) return [];
      return [
        [
          {
            [along]: start,
            name: band.label ?? "",
            itemStyle: { color: colour(band.color), opacity: 0.12 },
          },
          { [along]: end },
        ],
      ];
    });
  if (markLines.length + markPoints.length + areas.length === 0) return null;
  return {
    id: `overlays-${side}`,
    type: "line",
    data: [],
    silent: true,
    z: 2,
    ...(side === "y2"
      ? horizontal
        ? { xAxisIndex: 1 }
        : { yAxisIndex: 1 }
      : {}),
    markLine: {
      silent: true,
      symbol: "none",
      animation: false,
      data: markLines,
    },
    markPoint: { silent: true, animation: false, data: markPoints },
    markArea: {
      silent: true,
      animation: false,
      label: { ...label, position: "insideTop" },
      data: areas,
    },
  };
}
