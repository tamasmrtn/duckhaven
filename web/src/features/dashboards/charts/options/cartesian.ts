/**
 * A line, area, bar or combo chart as an ECharts option: a pure function of
 * what the server said to draw, the pivoted rows, and what the reader has done
 * with it.
 */
import type { EChartsCoreOption } from "echarts/core";
import type { ChartSpec, Colour, Curve } from "@/types/dashboard";
import type { ChartSeries, Datum, Mark } from "../../chartData";
import { formatPeriod } from "../../chartData";
import { formatValue } from "../../format";
import { ticksWithin } from "../../scale";
import { formatDate } from "../style";
import type { ChartTheme } from "../theme";
import {
  overlaySeries,
  trendOf,
  valueAt as value,
  type Reference,
} from "./overlays";

/** How strongly the bars that are not chosen still show. */
const UNCHOSEN_OPACITY = 0.35;
/** How strongly the other lines still show while a name is pointed at. */
export const FADED_OPACITY = 0.15;
/** How strongly another panel's line shows behind a panel's own. */
export const CONTEXT_OPACITY = 0.4;

/** The plot's box inside the chart, in pixels from each side. */
export interface PlotGrid {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

/** A value axis's ends and the values it names. */
export interface ValueAxis {
  domain: [number, number];
  ticks: number[];
}

export interface CartesianInput {
  chart: ChartSpec;
  theme: ChartTheme;
  /** Every x value, whatever is zoomed into. */
  data: Datum[];
  /** The series drawn: those the reader has not hidden. */
  series: ChartSeries[];
  /** Lines of other panels, drawn thin and grey behind. */
  context: ChartSeries[];
  contextColor: string;
  colors: Map<string, string>;
  partial: Set<string>;
  marks: Map<string, Map<string, Mark[]>>;
  /** The stretch of `data` in view, first and last index. */
  view: [number, number];
  /** Where the position axis ends: a number axis's values, else indices. */
  window: [number, number];
  zoomable: boolean;
  zoomed: boolean;
  /** Null when no number is drawn, which leaves the axis to the chart. */
  valueAxis: ValueAxis | null;
  tick: (value: unknown) => string;
  /** A combo chart's right axis, when a measure reads against it. */
  right?: { axis: ValueAxis | null; tick: (value: unknown) => string } | null;
  /** The integer column behind a number axis, whose ticks take no separators. */
  whole: boolean;
  grid: PlotGrid;
  /** Each bar carries its value, and the value axis is left out. */
  labelledBars: boolean;
  /** The words a series writes at a point. */
  text: (series: ChartSeries, datum: Datum) => string;
  /** The words for a stack's total at a point, or null for no totals. */
  total?: ((datum: Datum) => string) | null;
  /** A point's own colour, from a rule or a named category. */
  pointColor?: (series: ChartSeries, datum: Datum) => string | null;
  references?: Reference[];
  /** A colour a file chose for something drawn over the series. */
  overlayColor?: (chosen: Colour | null | undefined) => string;
  /** A click on a mark filters by it. */
  selectable: boolean;
  /** The x values filtered to. */
  chosen: Set<string>;
  /** Series filtered out by a split or a panel, which recede. */
  unchosen: Set<string>;
  /** The series whose name the pointer is on. */
  pointed: string | null;
  faded: Set<string>;
  /** `series` names the one pointed at, when the tooltip is per item. */
  tooltip: (datum: Datum, series?: string) => HTMLElement;
}

/** A category's name on its axis, cut where it would take the plot's room. */
export function categoryLabel(x: string): string {
  const text = x || "(none)";
  return text.length > 18 ? `${text.slice(0, 17)}…` : text;
}

/** How a series draws: the chart's own mark, or a combo measure's. */
export function markOf(
  chart: ChartSpec,
  series: ChartSeries,
): "line" | "area" | "bar" {
  if (chart.type === "combo") return series.measure.mark ?? "bar";
  return chart.type === "bar" || chart.type === "area" ? chart.type : "line";
}

const SMOOTH: Record<Curve, object> = {
  linear: {},
  smooth: { smooth: true, smoothMonotone: "x" },
  step: { step: "end" },
};

export function cartesianOption(input: CartesianInput): EChartsCoreOption {
  const { chart, theme, data, view, grid, zoomable, zoomed } = input;
  const marks = input.series.map((one) => markOf(chart, one));
  // Bars stand in a band of their own; lines alone run edge to edge.
  const banded =
    chart.type === "bar" || (chart.type === "combo" && marks.includes("bar"));
  const horizontal = chart.type === "bar" && chart.orientation === "horizontal";
  // A combo's numbers sit in bands like categories, so its bars keep a width.
  const numeric = chart.type !== "combo" && chart.x?.kind === "number";
  const time = chart.x?.kind === "time";
  const grain = time ? (chart.x?.grain ?? null) : null;
  const shown = data.slice(view[0], view[1] + 1);
  const log = chart.y_axis?.scale === "log";
  const mode = chart.tooltip?.mode ?? "axis";
  const labels = chart.labels?.show ?? false;
  const xOf = (d: Datum): string | number => (numeric ? d.xn! : d.x);
  const byKey = new Map(data.map((d) => [String(xOf(d)), d]));
  // The narrowest stretch holding three points, which a zoom stops at.
  let minSpan = 2;
  if (numeric && data.length > 2) {
    minSpan = Infinity;
    for (let i = 2; i < data.length; i++) {
      minSpan = Math.min(minSpan, data[i].xn! - data[i - 2].xn!);
    }
  }

  const label = {
    fontSize: 11,
    color: theme.textTertiary,
    fontFamily: theme.font,
  };
  const axisLine = { lineStyle: { color: theme.borderSubtle } };
  const splitLine = { lineStyle: { color: theme.borderSubtle } };

  const valueAxisOf = (
    fitted: ValueAxis | null,
    tick: (v: unknown) => string,
    pin: ChartSpec["y_axis"],
  ) => {
    // A log axis spaces its own ticks between the ends the file pins.
    const ticks = log ? undefined : fitted?.ticks;
    return {
      type: log ? ("log" as const) : ("value" as const),
      min: log ? (pin?.min ?? undefined) : fitted?.domain[0],
      max: log ? (pin?.max ?? undefined) : fitted?.domain[1],
      axisLine: { show: false },
      axisTick: { show: false, customValues: ticks },
      axisLabel: {
        ...label,
        show: !input.labelledBars,
        customValues: ticks,
        formatter: (v: number) => tick(v),
      },
      splitLine: {
        ...splitLine,
        show: !input.labelledBars && (pin?.grid ?? true),
      },
    };
  };
  const valueAxis = valueAxisOf(input.valueAxis, input.tick, chart.y_axis);
  // The right axis draws no grid, which would cross the left one's.
  const rightAxis = input.right && {
    ...valueAxisOf(input.right.axis, input.right.tick, chart.y2_axis),
    position: "right" as const,
    splitLine: { show: false },
  };

  let xTicks: number[] | undefined;
  if (numeric && shown.length > 0) {
    xTicks = ticksWithin(shown[0].xn!, shown[shown.length - 1].xn!, {
      whole: input.whole,
      step: chart.x?.tick_interval,
    });
  }
  const dateFormat = time ? chart.x?.date_format : null;
  const rotate = chart.x?.rotate ?? 0;
  const xGrid = { ...splitLine, show: chart.x?.grid ?? false };
  // A number axis draws each point at its value, so a week missing from the
  // data leaves a gap of its own width.
  const positionAxis = numeric
    ? {
        type: "value" as const,
        min: "dataMin",
        max: "dataMax",
        axisLine,
        axisTick: { show: false, customValues: xTicks },
        axisLabel: {
          ...label,
          rotate,
          customValues: xTicks,
          hideOverlap: true,
          formatter: (v: number) =>
            formatValue(v, {}, { grouping: !input.whole, trim: true }),
        },
        splitLine: xGrid,
      }
    : {
        type: "category" as const,
        data: data.map((d) => d.x),
        boundaryGap: banded,
        // Bars running sideways read from the top down.
        inverse: horizontal,
        axisLine: horizontal ? { show: false } : axisLine,
        axisTick: { show: false },
        axisLabel: {
          ...label,
          rotate,
          interval: horizontal ? 0 : "auto",
          hideOverlap: !horizontal,
          formatter: (x: string) =>
            dateFormat
              ? formatDate(x, dateFormat)
              : time || !banded
                ? formatPeriod(x, grain)
                : categoryLabel(x),
        },
        splitLine: xGrid,
      };

  const side = (s: ChartSeries) => (s.measure.axis === "right" ? 1 : 0);
  const onSide = (s: ChartSeries) =>
    rightAxis ? (horizontal ? {} : { yAxisIndex: side(s) }) : {};
  /** What a series plots at a point, from the field holding it. */
  const plotted = (s: ChartSeries, d: Datum, field = s.key): number | null => {
    let v = value(d, field);
    if (
      v === null &&
      chart.missing === "zero" &&
      value(d, s.key) === null &&
      (field === s.key || !input.partial.has(d.x))
    ) {
      v = 0;
    }
    if (v === null) return null;
    if (chart.percent) {
      const total = input.series.reduce(
        (sum, one) => sum + Math.abs(value(d, one.key) ?? 0),
        0,
      );
      return total === 0 ? 0 : v / total;
    }
    return log && v <= 0 ? null : v;
  };
  const at = (s: ChartSeries, d: Datum, field = s.key) =>
    numeric ? [d.xn!, plotted(s, d, field)] : [d.x, plotted(s, d, field)];
  const symbol = (color: string) => ({
    symbol: "circle",
    symbolSize: chart.show_points ? 6 : 8,
    itemStyle: { color, borderColor: theme.surface, borderWidth: 2 },
  });
  const written = (s: ChartSeries, inside: boolean) => ({
    show: true,
    // Left unset inside a fill, the ink is picked to read against it.
    ...(inside ? {} : { color: theme.textSecondary }),
    fontSize: 11,
    fontFamily: theme.font,
    formatter: (p: { dataIndex: number }) => input.text(s, data[p.dataIndex]),
  });
  const opacityOf = (s: ChartSeries) =>
    input.faded.has(s.key)
      ? FADED_OPACITY
      : input.unchosen.has(s.key)
        ? UNCHOSEN_OPACITY
        : 1;

  const series: object[] = [];

  const drawLine = (s: ChartSeries, area: boolean) => {
    const color = input.colors.get(s.key)!;
    const opacity = opacityOf(s);
    const width = input.pointed === s.key ? 3 : 2;
    const z = input.pointed === s.key ? 4 : 3;
    const curve = SMOOTH[s.measure.curve ?? chart.curve ?? "linear"];
    const connectNulls = chart.missing === "connect";
    const stroke = { color, width, opacity, cap: "round", join: "round" };
    const fill = area
      ? {
          areaStyle: {
            color,
            opacity: (chart.opacity ?? (chart.stack ? 0.8 : 0.18)) * opacity,
          },
          stack: chart.stack ? "area" : undefined,
        }
      : {};
    // A period the window cuts is a dashed piece under the solid line,
    // joined to the whole period beside it.
    const cut = chart.type === "line" && input.partial.size > 0;
    if (cut) {
      series.push({
        id: `${s.key}Partial`,
        name: s.label,
        type: "line",
        ...onSide(s),
        ...curve,
        connectNulls,
        data: data.map((d) => at(s, d, `${s.key}Partial`)),
        showSymbol: false,
        ...symbol(color),
        z: z - 1,
        lineStyle: { ...stroke, type: [4, 4] },
        emphasis: { scale: false, lineStyle: { width } },
      });
      series.push({
        id: `${s.key}Cut`,
        type: "scatter",
        ...onSide(s),
        silent: true,
        z: 5,
        symbolSize: 8,
        data: data.filter((d) => input.partial.has(d.x)).map((d) => at(s, d)),
        itemStyle: {
          color: theme.surface,
          borderColor: color,
          borderWidth: 2,
          opacity,
        },
      });
    }
    // A label and an item tooltip both need a point to sit on.
    const dotted = chart.show_points || labels || mode === "item";
    const stacked = area && chart.stack;
    // A value with no neighbour has no line to draw, so it shows as a dot.
    const values = data.map((d) => plotted(s, d));
    const lone = values.flatMap((v, i) =>
      !dotted &&
      v !== null &&
      !input.partial.has(data[i].x) &&
      (connectNulls
        ? values.every((other, j) => j === i || other === null)
        : (values[i - 1] ?? null) === null && (values[i + 1] ?? null) === null)
        ? [i]
        : [],
    );
    // A stacked dot sits on the stack, which only the series itself knows.
    const onStack = stacked && lone.length > 0;
    series.push({
      id: s.key,
      name: s.label,
      type: "line",
      ...onSide(s),
      ...curve,
      ...fill,
      connectNulls,
      data: data.map((d) => at(s, d, cut ? `${s.key}Whole` : s.key)),
      // Draws no more points than the plot has pixels for, unless each is
      // shown, or stacked fills must meet.
      ...(dotted || stacked ? {} : { sampling: "lttb" }),
      showSymbol: dotted || onStack,
      ...symbol(color),
      ...(onStack
        ? {
            symbolSize: (_: unknown, at: { dataIndex: number }) =>
              lone.includes(at.dataIndex) ? 8 : 0,
          }
        : {}),
      z,
      // Round dots, unlike the dashes of a partial period.
      lineStyle: {
        ...stroke,
        type: s.dash === "dotted" ? [0.1, 4] : "solid",
      },
      ...(labels
        ? {
            label: {
              ...written(s, false),
              position: chart.labels?.position === "inside" ? "inside" : "top",
            },
            labelLayout: { hideOverlap: true },
          }
        : {}),
      emphasis: { scale: false, lineStyle: { width } },
    });
    if (lone.length > 0 && !stacked) {
      series.push({
        id: `${s.key}Lone`,
        type: "scatter",
        ...onSide(s),
        silent: true,
        z: 5,
        symbolSize: 8,
        data: lone.map((i) => at(s, data[i])),
        itemStyle: {
          color,
          borderColor: theme.surface,
          borderWidth: 2,
          opacity,
        },
      });
    }
    // A line marks the x values filtered to, as a bar keeps its colour.
    const picked = data.filter(
      (d) => input.chosen.has(d.x) && plotted(s, d) !== null,
    );
    if (picked.length > 0) {
      series.push({
        id: `${s.key}Chosen`,
        type: "scatter",
        ...onSide(s),
        z: 6,
        symbolSize: 10,
        data: picked.map((d) => at(s, d)),
        itemStyle: {
          color,
          borderColor: theme.textPrimary,
          borderWidth: 1.5,
          opacity,
        },
      });
    }
    const ruled = data.flatMap((d) => {
      const own = input.pointColor?.(s, d);
      return own && plotted(s, d) !== null
        ? [{ value: at(s, d), itemStyle: { color: own, opacity } }]
        : [];
    });
    if (ruled.length > 0) {
      series.push({
        id: `${s.key}Rules`,
        type: "scatter",
        ...onSide(s),
        silent: true,
        z: 5,
        symbolSize: 8,
        data: ruled,
      });
    }
    const marked = input.marks.get(s.key);
    if (marked) {
      series.push({
        id: `${s.key}Marks`,
        type: "scatter",
        ...onSide(s),
        silent: true,
        z: 6,
        // A dot in its line's colour inside a thin ink ring, which keeps a
        // pale colour seen, or for a second layer, a hollow ink ring.
        data: data.flatMap((d) =>
          (marked.get(d.x) ?? [])
            .filter(() => value(d, s.key) !== null)
            .map((mark) => ({
              value: at(s, d),
              symbolSize: mark.r * 2,
              itemStyle: {
                color: mark.layer % 2 ? theme.surface : color,
                borderColor: theme.textPrimary,
                borderWidth: mark.layer % 2 ? 1.5 : 1,
                opacity,
              },
            })),
        ),
      });
    }
  };

  const bars = input.series.filter((_, i) => marks[i] === "bar");
  const drawBar = (s: ChartSeries) => {
    // The data end is rounded and the baseline square; in a stack only the
    // top segment has a data end.
    const end = !chart.stack || s === bars[bars.length - 1];
    const inside =
      chart.labels?.position === "inside" ||
      (chart.labels?.position !== "outside" && chart.stack);
    series.push({
      id: s.key,
      name: s.label,
      type: "bar",
      ...onSide(s),
      // A label inside a bar needs a bar wide enough to hold it.
      barMaxWidth: labels && inside ? 56 : 24,
      barGap: "8%",
      z: 2,
      stack: chart.stack ? "stack" : undefined,
      cursor: input.selectable ? "pointer" : "default",
      data: data.map((d) => {
        const v = plotted(s, d);
        const below = v !== null && v < 0;
        const radius = !end
          ? 0
          : horizontal
            ? below
              ? [4, 0, 0, 4]
              : [0, 4, 4, 0]
            : below
              ? [0, 0, 4, 4]
              : [4, 4, 0, 0];
        const own = input.pointColor?.(s, d);
        return {
          value: v,
          itemStyle: {
            borderRadius: radius,
            ...(own ? { color: own } : {}),
            // The chosen bar keeps its colour; the others recede.
            opacity:
              (input.chosen.size === 0 || input.chosen.has(d.x)) &&
              !input.unchosen.has(s.key)
                ? 1
                : UNCHOSEN_OPACITY,
          },
          label: {
            position:
              labels && inside
                ? "inside"
                : horizontal
                  ? below
                    ? "left"
                    : "right"
                  : below
                    ? "bottom"
                    : "top",
          },
        };
      }),
      itemStyle: {
        color: input.colors.get(s.key),
        // A 2px gap in the surface colour between stacked segments.
        ...(chart.stack ? { borderColor: theme.surface, borderWidth: 1 } : {}),
      },
      label:
        input.labelledBars || labels
          ? written(s, labels && inside)
          : { show: false },
      ...(labels ? { labelLayout: { hideOverlap: true } } : {}),
      emphasis: { disabled: true },
    });
  };

  for (const s of input.context) {
    series.push({
      id: `context-${s.key}`,
      type: "line",
      data: data.map((d) => at(s, d)),
      silent: true,
      sampling: "lttb",
      showSymbol: false,
      symbol: "none",
      z: 1,
      lineStyle: {
        color: input.contextColor,
        width: 1,
        opacity: CONTEXT_OPACITY,
      },
      emphasis: { disabled: true },
    });
  }
  input.series.forEach((s, i) => {
    if (marks[i] === "bar") drawBar(s);
    else drawLine(s, marks[i] === "area");
  });

  if (chart.trend) {
    for (const s of input.series) {
      const fitted = trendOf(chart.trend, data, s.key, numeric);
      series.push({
        id: `${s.key}Trend`,
        type: "line",
        ...onSide(s),
        silent: true,
        showSymbol: false,
        symbol: "none",
        z: 4,
        data: data.map((d, i) =>
          numeric ? [d.xn!, fitted[i]] : [d.x, fitted[i]],
        ),
        lineStyle: {
          color: input.colors.get(s.key),
          width: 1.5,
          type: [6, 4],
          opacity: opacityOf(s),
        },
        emphasis: { disabled: true },
      });
    }
  }

  if (input.total) {
    series.push({
      id: "totals",
      type: "scatter",
      silent: true,
      symbolSize: 0,
      z: 5,
      // Each total sits past the end of its stack's positive side.
      data: data.map((d) => {
        const top = input.series.reduce(
          (sum, s) => sum + Math.max(0, plotted(s, d) ?? 0),
          0,
        );
        return horizontal ? [top, d.x] : [xOf(d), top];
      }),
      label: {
        show: true,
        position: horizontal ? "right" : "top",
        color: theme.textPrimary,
        fontSize: 11,
        fontFamily: theme.font,
        formatter: (p: { dataIndex: number }) =>
          input.total!(data[p.dataIndex]),
      },
    });
  }

  for (const axis of rightAxis ? (["y", "y2"] as const) : (["y"] as const)) {
    const carrier = overlaySeries({
      chart,
      lines: input.references ?? [],
      data,
      numeric,
      horizontal,
      side: axis,
      theme,
      colour: (chosen) => input.overlayColor?.(chosen) ?? theme.textTertiary,
    });
    if (carrier) series.push(carrier);
  }

  const datumOf = (raw: unknown) => {
    const first = (Array.isArray(raw) ? raw[0] : raw) as
      { axisValue?: unknown; name?: string } | undefined;
    return byKey.get(String(first?.axisValue ?? first?.name ?? ""));
  };

  return {
    animation: false,
    textStyle: { fontFamily: theme.font },
    // A line's grid is exact, as names and a drag are placed by it. Bars'
    // gives way to an axis label that would not fit.
    grid:
      bars.length > 0
        ? { ...grid, outerBoundsContain: "axisLabel" }
        : { ...grid, outerBoundsMode: "none" },
    xAxis: horizontal ? valueAxis : positionAxis,
    yAxis: horizontal
      ? positionAxis
      : rightAxis
        ? [valueAxis, rightAxis]
        : valueAxis,
    tooltip: {
      show: mode !== "none",
      trigger: mode === "item" ? "item" : "axis",
      appendTo: "body",
      confine: true,
      transitionDuration: 0,
      backgroundColor: "transparent",
      borderWidth: 0,
      padding: 0,
      extraCssText: "box-shadow: none; z-index: 60;",
      axisPointer: banded
        ? {
            type: "shadow",
            shadowStyle: { color: theme.borderSubtle, opacity: 0.4 },
          }
        : {
            type: "line",
            snap: true,
            lineStyle: { color: theme.borderStrong, width: 1, type: "solid" },
          },
      formatter: (params: unknown) => {
        if (mode === "item") {
          const item = params as { seriesId?: string; dataIndex?: number };
          const datum = data[item.dataIndex ?? -1];
          return datum && input.series.some((s) => s.key === item.seriesId)
            ? input.tooltip(datum, item.seriesId)
            : "";
        }
        const datum = datumOf(params);
        return datum ? input.tooltip(datum) : "";
      },
    },
    // A wheel and a pinch zoom, and once zoomed a drag pans. EChart lets only
    // a Ctrl or Cmd wheel through, so the wheel alone scrolls the page.
    dataZoom: [
      {
        id: "zoom",
        type: "inside",
        ...(horizontal ? { yAxisIndex: 0 } : { xAxisIndex: 0 }),
        disabled: !zoomable,
        zoomOnMouseWheel: true,
        moveOnMouseWheel: false,
        // Until zoomed, a drag picks a stretch and moves nothing.
        cursorGrab: zoomed ? "grab" : "crosshair",
        cursorGrabbing: zoomed ? "grabbing" : "crosshair",
        // A pan redraws as it goes, at most this often, in milliseconds.
        throttle: 50,
        moveOnMouseMove: zoomed,
        preventDefaultMouseMove: zoomed,
        minValueSpan: minSpan,
        ...(zoomable
          ? { startValue: input.window[0], endValue: input.window[1] }
          : {}),
      },
    ],
    series,
  };
}
