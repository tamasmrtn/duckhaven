/**
 * A line or bar chart as an ECharts option: a pure function of what the server
 * said to draw, the pivoted rows, and what the reader has done with it.
 */
import type { EChartsCoreOption } from "echarts/core";
import type { ChartSpec } from "@/types/dashboard";
import type { ChartSeries, Datum, Mark } from "../../chartData";
import { formatPeriod } from "../../chartData";
import { formatValue } from "../../format";
import { ticksWithin } from "../../scale";
import type { ChartTheme } from "../theme";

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
  /** The integer column behind a number axis, whose ticks take no separators. */
  whole: boolean;
  grid: PlotGrid;
  /** Each bar carries its value, and the value axis is left out. */
  labelledBars: boolean;
  /** A click on a bar filters by it. */
  selectable: boolean;
  chosen: Set<string>;
  /** The series whose name the pointer is on. */
  pointed: string | null;
  faded: Set<string>;
  tooltip: (datum: Datum) => HTMLElement;
}

/** A category's name on its axis, cut where it would take the plot's room. */
export function categoryLabel(x: string): string {
  const text = x || "(none)";
  return text.length > 18 ? `${text.slice(0, 17)}…` : text;
}

function value(d: Datum, key: string): number | null {
  const v = d[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

export function cartesianOption(input: CartesianInput): EChartsCoreOption {
  const { chart, theme, data, view, grid, zoomable, zoomed } = input;
  const line = chart.type === "line";
  const horizontal = !line && chart.orientation === "horizontal";
  const numeric = chart.x?.kind === "number";
  const grain = chart.x?.kind === "time" ? (chart.x.grain ?? null) : null;
  const shown = data.slice(view[0], view[1] + 1);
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

  const ticks = input.valueAxis?.ticks;
  const valueAxis = {
    type: "value" as const,
    min: input.valueAxis?.domain[0],
    max: input.valueAxis?.domain[1],
    axisLine: { show: false },
    axisTick: { show: false, customValues: ticks },
    axisLabel: {
      ...label,
      show: !input.labelledBars,
      customValues: ticks,
      formatter: (v: number) => input.tick(v),
    },
    splitLine: { ...splitLine, show: !input.labelledBars },
  };

  let xTicks: number[] | undefined;
  if (numeric && shown.length > 0) {
    xTicks = ticksWithin(shown[0].xn!, shown[shown.length - 1].xn!, {
      whole: input.whole,
      step: chart.x?.tick_interval,
    });
  }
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
          customValues: xTicks,
          hideOverlap: true,
          formatter: (v: number) =>
            formatValue(v, {}, { grouping: !input.whole, trim: true }),
        },
        splitLine: { show: false },
      }
    : {
        type: "category" as const,
        data: data.map((d) => d.x),
        boundaryGap: !line,
        // Bars running sideways read from the top down.
        inverse: horizontal,
        axisLine: horizontal ? { show: false } : axisLine,
        axisTick: { show: false },
        axisLabel: {
          ...label,
          interval: horizontal ? 0 : "auto",
          hideOverlap: !horizontal,
          formatter: (x: string) =>
            line ? formatPeriod(x, grain) : categoryLabel(x),
        },
      };

  const at = (d: Datum, key: string) =>
    numeric ? [d.xn!, value(d, key)] : [d.x, value(d, key)];
  const symbol = (color: string) => ({
    symbol: "circle",
    symbolSize: 8,
    itemStyle: { color, borderColor: theme.surface, borderWidth: 2 },
  });

  const series: object[] = [];
  if (line) {
    for (const s of input.context) {
      series.push({
        id: `context-${s.key}`,
        type: "line",
        data: data.map((d) => at(d, s.key)),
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
    for (const s of input.series) {
      const color = input.colors.get(s.key)!;
      const opacity = input.faded.has(s.key) ? FADED_OPACITY : 1;
      const width = input.pointed === s.key ? 3 : 2;
      const z = input.pointed === s.key ? 4 : 3;
      const stroke = {
        color,
        width,
        opacity,
        cap: "round",
        join: "round",
      };
      // A period the window cuts is a dashed piece under the solid line,
      // joined to the whole period beside it.
      if (input.partial.size > 0) {
        series.push({
          id: `${s.key}Partial`,
          name: s.label,
          type: "line",
          data: data.map((d) => at(d, `${s.key}Partial`)),
          showSymbol: false,
          ...symbol(color),
          z: z - 1,
          lineStyle: { ...stroke, type: [4, 4] },
          emphasis: { scale: false, lineStyle: { width } },
        });
        series.push({
          id: `${s.key}Cut`,
          type: "scatter",
          silent: true,
          z: 5,
          symbolSize: 8,
          data: data
            .filter((d) => input.partial.has(d.x))
            .map((d) => at(d, s.key)),
          itemStyle: {
            color: theme.surface,
            borderColor: color,
            borderWidth: 2,
            opacity,
          },
        });
      }
      series.push({
        id: s.key,
        name: s.label,
        type: "line",
        data: data.map((d) =>
          at(d, input.partial.size > 0 ? `${s.key}Whole` : s.key),
        ),
        // Draws no more points than the plot has pixels for.
        sampling: "lttb",
        showSymbol: false,
        ...symbol(color),
        z,
        // Round dots, unlike the dashes of a partial period.
        lineStyle: {
          ...stroke,
          type: s.dash === "dotted" ? [0.1, 4] : "solid",
        },
        emphasis: { scale: false, lineStyle: { width } },
      });
      // A value with no neighbour has no line to draw, so it shows as a dot.
      const lone = data.filter(
        (d, i) =>
          !input.partial.has(d.x) &&
          value(d, s.key) !== null &&
          (i === 0 || value(data[i - 1], s.key) === null) &&
          (i === data.length - 1 || value(data[i + 1], s.key) === null),
      );
      if (lone.length > 0) {
        series.push({
          id: `${s.key}Lone`,
          type: "scatter",
          silent: true,
          z: 5,
          symbolSize: 8,
          data: lone.map((d) => at(d, s.key)),
          itemStyle: {
            color,
            borderColor: theme.surface,
            borderWidth: 2,
            opacity,
          },
        });
      }
      const marked = input.marks.get(s.key);
      if (marked) {
        series.push({
          id: `${s.key}Marks`,
          type: "scatter",
          silent: true,
          z: 6,
          // A dot in its line's colour inside a thin ink ring, which keeps a
          // pale colour seen, or for a second layer, a hollow ink ring.
          data: data.flatMap((d) =>
            (marked.get(d.x) ?? [])
              .filter(() => value(d, s.key) !== null)
              .map((mark) => ({
                value: at(d, s.key),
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
    }
  } else {
    const last = input.series.length - 1;
    input.series.forEach((s, i) => {
      // The data end is rounded and the baseline square; in a stack only the
      // top segment has a data end.
      const end = !chart.stack || i === last;
      series.push({
        id: s.key,
        name: s.label,
        type: "bar",
        barMaxWidth: 24,
        barGap: "8%",
        stack: chart.stack ? "stack" : undefined,
        cursor: input.selectable ? "pointer" : "default",
        data: data.map((d) => {
          const v = value(d, s.key);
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
          return {
            value: v,
            itemStyle: {
              borderRadius: radius,
              // The chosen bar keeps its colour; the others recede.
              opacity:
                input.chosen.size === 0 || input.chosen.has(d.x)
                  ? 1
                  : UNCHOSEN_OPACITY,
            },
            label: {
              position: horizontal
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
          ...(chart.stack
            ? { borderColor: theme.surface, borderWidth: 1 }
            : {}),
        },
        label: {
          show: input.labelledBars,
          color: theme.textSecondary,
          fontSize: 11,
          fontFamily: theme.font,
          formatter: (p: { value: unknown }) => input.tick(p.value),
        },
        emphasis: { disabled: true },
      });
    });
  }

  return {
    animation: false,
    textStyle: { fontFamily: theme.font },
    // A line's grid is exact, as names and a drag are placed by it. A bar's
    // gives way to an axis label that would not fit.
    grid: line
      ? { ...grid, outerBoundsMode: "none" }
      : { ...grid, outerBoundsContain: "axisLabel" },
    xAxis: horizontal ? valueAxis : positionAxis,
    yAxis: horizontal ? positionAxis : valueAxis,
    tooltip: {
      trigger: "axis",
      appendTo: "body",
      confine: true,
      transitionDuration: 0,
      backgroundColor: "transparent",
      borderWidth: 0,
      padding: 0,
      extraCssText: "box-shadow: none; z-index: 60;",
      axisPointer: line
        ? {
            type: "line",
            snap: true,
            lineStyle: { color: theme.borderStrong, width: 1, type: "solid" },
          }
        : {
            type: "shadow",
            shadowStyle: { color: theme.borderSubtle, opacity: 0.4 },
          },
      formatter: (params: unknown) => {
        const first = (Array.isArray(params) ? params[0] : params) as
          { axisValue?: unknown; name?: string } | undefined;
        const datum = byKey.get(String(first?.axisValue ?? first?.name ?? ""));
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
