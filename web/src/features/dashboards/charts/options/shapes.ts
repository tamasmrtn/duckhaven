/**
 * Pie, funnel, waterfall, scatter, gauge and radar charts as ECharts options:
 * pure functions of marks already coloured and worded by whoever draws them.
 */
import type { EChartsCoreOption } from "echarts/core";
import type { ChartSpec } from "@/types/dashboard";
import { textWidth } from "../../widgets/textWidth";
import type { ChartTheme } from "../theme";

/** The mark under the pointer, as ECharts names it. */
export interface Pointed {
  dataIndex: number;
  seriesIndex: number;
  /** A sankey says whether it is a node or a flow. */
  dataType?: string;
}

/** A tooltip that floats over the page, built from DOM nodes. */
export function floating(
  show: boolean,
  formatter: (p: Pointed) => HTMLElement,
) {
  return {
    show,
    trigger: "item",
    appendTo: "body",
    confine: true,
    transitionDuration: 0,
    backgroundColor: "transparent",
    borderWidth: 0,
    padding: 0,
    extraCssText: "box-shadow: none; z-index: 60;",
    formatter,
  };
}

export function base(theme: ChartTheme) {
  return { animation: false, textStyle: { fontFamily: theme.font } };
}

function ink(theme: ChartTheme) {
  return {
    fontSize: 11,
    fontFamily: theme.font,
    color: theme.textSecondary,
    textBorderColor: theme.surface,
    textBorderWidth: 2,
  };
}

/** A slice of a pie, or a stage of a funnel. */
export interface Part {
  name: string;
  /** Null or below zero draws nothing. */
  value: number | null;
  color: string;
}

const size = (value: number | null) => Math.max(0, value ?? 0);

export function pieOption({
  parts,
  theme,
  donut,
  position,
  text,
  tooltip,
}: {
  parts: Part[];
  theme: ChartTheme;
  donut: boolean;
  position: NonNullable<ChartSpec["labels"]>["position"] | undefined;
  /** What each slice's label says, or null for no labels. */
  text: ((i: number) => string) | null;
  tooltip: ((i: number) => HTMLElement) | null;
}): EChartsCoreOption {
  const inside = position === "inside";
  return {
    ...base(theme),
    tooltip: floating(!!tooltip, (p) => tooltip!(p.dataIndex)),
    series: [
      {
        id: "slices",
        type: "pie",
        radius: donut
          ? ["46%", text && !inside ? "66%" : "90%"]
          : [0, text && !inside ? "66%" : "90%"],
        center: ["50%", "50%"],
        avoidLabelOverlap: true,
        label: {
          ...ink(theme),
          ...(inside ? { color: "#ffffff", textBorderWidth: 0 } : {}),
          show: !!text,
          position: inside ? "inside" : "outside",
          formatter: (p: { dataIndex: number }) => text?.(p.dataIndex) ?? "",
          bleedMargin: 2,
        },
        labelLine: { show: !!text && !inside, length: 6, length2: 4 },
        data: parts.map((part) => ({
          name: part.name,
          value: size(part.value),
          itemStyle: {
            color: part.color,
            borderColor: theme.surface,
            borderWidth: 2,
          },
        })),
      },
    ],
  };
}

export function funnelOption({
  stages,
  theme,
  horizontal,
  text,
  tooltip,
}: {
  stages: Part[];
  theme: ChartTheme;
  horizontal: boolean;
  text: ((i: number) => string) | null;
  tooltip: ((i: number) => HTMLElement) | null;
}): EChartsCoreOption {
  return {
    ...base(theme),
    tooltip: floating(!!tooltip, (p) => tooltip!(p.dataIndex)),
    series: [
      {
        id: "stages",
        type: "funnel",
        // Stages keep their order, which need not be their size.
        sort: "none",
        orient: horizontal ? "horizontal" : "vertical",
        min: 0,
        max: Math.max(1, ...stages.map((s) => size(s.value))),
        minSize: "2%",
        gap: 2,
        ...(horizontal
          ? { left: 8, right: 8, top: 8, height: "68%" }
          : { left: 8, top: 8, bottom: 8, width: "58%" }),
        label: {
          ...ink(theme),
          show: !!text,
          position: horizontal ? "bottom" : "right",
          formatter: (p: { dataIndex: number }) => text?.(p.dataIndex) ?? "",
        },
        // A column beside the funnel, or a row under it: beside each stage's own
        // edge, a label runs into the slant of the stage.
        labelLine: { show: false },
        labelLayout: horizontal
          ? { y: "77%", verticalAlign: "top", hideOverlap: true }
          : { x: "63%", align: "left", hideOverlap: true },
        data: stages.map((stage) => ({
          name: stage.name,
          value: size(stage.value),
          itemStyle: { color: stage.color, borderWidth: 0 },
        })),
      },
    ],
  };
}

/** One bar of a waterfall: from one level to the next. */
export interface Step {
  name: string;
  from: number;
  to: number;
  color: string;
}

export interface Box {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

/** A waterfall of more steps than this names only those that fit. */
const MAX_STAGGERED = 14;
/** The height of a line of label text. */
const LINE = 13;

export function waterfallOption({
  steps,
  theme,
  horizontal,
  grid,
  domain,
  interval,
  tick,
  category,
  rotate,
  lines,
  text,
  tooltip,
  overlays,
}: {
  steps: Step[];
  theme: ChartTheme;
  horizontal: boolean;
  grid: Box;
  domain: [number, number];
  interval: number | undefined;
  tick: (value: number) => string;
  category: (name: string) => string;
  rotate: number;
  /** Which grid lines draw: at the steps' names, and at the value ticks. */
  lines: { names: boolean; values: boolean };
  /** What each bar says, or null for no labels. */
  text: ((i: number) => string) | null;
  tooltip: ((i: number) => HTMLElement) | null;
  overlays: object | null;
}): EChartsCoreOption {
  const staggered =
    !horizontal && !rotate && steps.length > 4 && steps.length <= MAX_STAGGERED;
  const values = {
    type: "value",
    min: domain[0],
    max: domain[1],
    interval,
    axisLabel: { ...ink(theme), color: theme.textTertiary, formatter: tick },
    splitLine: {
      show: lines.values,
      lineStyle: { color: theme.borderSubtle },
    },
  };
  const names = {
    type: "category",
    data: steps.map((s) => s.name),
    inverse: horizontal,
    axisLabel: {
      ...ink(theme),
      color: theme.textTertiary,
      rotate,
      // Each step's name matters, so a few take turns on two rows rather than
      // every other one going unnamed.
      ...(staggered
        ? {
            interval: 0,
            width: 80,
            overflow: "truncate",
            formatter: (name: string, i: number) =>
              `${i % 2 ? "\n" : ""}${category(name)}`,
          }
        : { hideOverlap: true, formatter: category }),
    },
    axisTick: { show: false },
    axisLine: { lineStyle: { color: theme.borderSubtle } },
    splitLine: {
      show: lines.names,
      lineStyle: { color: theme.borderSubtle },
    },
  };
  // Neighbouring bars end at about the same level, so a label that would run
  // into the one before it sits a line above it.
  const labelY = (
    i: number,
    band: number,
    top: (i: number) => number,
  ): number => {
    const y = top(i) - 3;
    if (i === 0) return y;
    const before = labelY(i - 1, band, top);
    const wide = (textWidth(text!(i)) + textWidth(text!(i - 1))) / 2 > band;
    return wide && Math.abs(y - before) < LINE ? before - LINE : y;
  };
  const renderItem = (
    params: { dataIndex: number },
    api: {
      coord: (at: [number, number]) => [number, number];
      size: (span: [number, number]) => number[];
    },
  ) => {
    const i = params.dataIndex;
    const step = steps[i];
    const point = (at: number, level: number): [number, number] =>
      api.coord(horizontal ? [level, at] : [at, level]);
    const [x0, y0] = point(i, step.from);
    const [x1, y1] = point(i, step.to);
    const band: number = Math.abs(api.size([1, 1])[horizontal ? 1 : 0]);
    const width = Math.min(48, band * 0.6);
    const long = Math.max(1, Math.abs(horizontal ? x1 - x0 : y1 - y0));
    const children: object[] = [
      {
        type: "rect",
        shape: horizontal
          ? {
              x: Math.min(x0, x1),
              y: y0 - width / 2,
              width: long,
              height: width,
            }
          : { x: x0 - width / 2, y: Math.min(y0, y1), width, height: long },
        style: { fill: step.color },
      },
    ];
    // A thin line carries the level on to the next bar.
    if (i < steps.length - 1) {
      children.push({
        type: "line",
        shape: horizontal
          ? { x1, y1: y0 + width / 2, x2: x1, y2: y0 + band - width / 2 }
          : { x1: x0 + width / 2, y1, x2: x0 + band - width / 2, y2: y1 },
        style: { stroke: theme.borderStrong, lineDash: [3, 2], lineWidth: 1 },
      });
    }
    if (text) {
      children.push({
        type: "text",
        style: {
          text: text(i),
          fill: theme.textSecondary,
          stroke: theme.surface,
          lineWidth: 2,
          font: `11px ${theme.font}`,
          ...(horizontal
            ? { x: Math.max(x0, x1) + 4, y: y0, verticalAlign: "middle" }
            : {
                x: x0,
                y: labelY(i, band, (at) =>
                  Math.min(
                    point(at, steps[at].from)[1],
                    point(at, steps[at].to)[1],
                  ),
                ),
                align: "center",
                verticalAlign: "bottom",
              }),
        },
      });
    }
    return { type: "group", children };
  };
  return {
    ...base(theme),
    grid,
    xAxis: horizontal ? values : names,
    yAxis: horizontal ? names : values,
    tooltip: floating(!!tooltip, (p) => tooltip!(p.dataIndex)),
    series: [
      {
        id: "steps",
        type: "custom",
        renderItem,
        encode: horizontal ? { x: [1, 2], y: 0 } : { x: 0, y: [1, 2] },
        data: steps.map((step, i) => [i, step.from, step.to]),
      },
      ...(overlays ? [overlays] : []),
    ],
  };
}

export interface Point {
  x: number;
  y: number;
  /** The mark's width in pixels. */
  size: number;
  /** A colour of its own, from a rule. */
  color: string | null;
  name: string;
}

export interface Cloud {
  key: string;
  name: string;
  color: string;
  points: Point[];
  /** The fitted line's points, oldest or smallest x first. */
  trend: [number, number][] | null;
}

export interface ScatterScale {
  type: "value" | "log" | "time" | "category";
  min?: number;
  max?: number;
  interval?: number;
  grid: boolean;
  /** How a tick reads; a time or category axis words its own without one. */
  tick?: (value: number) => string;
  /** Degrees the tick labels turn. */
  rotate?: number;
  /** The category axis's names, in order. */
  data?: string[];
}

/** A stretch of an axis in view, as percentages of its whole. */
export type Stretch = [number, number];

/** Past this many points, plain marks draw as one path. */
const LARGE = 2000;

export function scatterOption({
  clouds,
  theme,
  grid,
  x,
  y,
  labels,
  tooltip,
  overlays,
  view,
}: {
  clouds: Cloud[];
  theme: ChartTheme;
  grid: Box;
  x: ScatterScale;
  y: ScatterScale;
  /** Whether each point is named beside it. */
  labels: boolean;
  tooltip: ((cloud: number, point: number) => HTMLElement) | null;
  overlays: object | null;
  /** What is zoomed into on each axis, or null where it cannot zoom. */
  view: { x: Stretch; y: Stretch } | null;
}): EChartsCoreOption {
  const axis = (scale: ScatterScale) => ({
    type: scale.type,
    min: scale.min,
    max: scale.max,
    interval: scale.interval,
    ...(scale.data ? { data: scale.data } : {}),
    scale: true,
    axisLabel: {
      ...ink(theme),
      color: theme.textTertiary,
      hideOverlap: true,
      rotate: scale.rotate ?? 0,
      ...(scale.tick ? { formatter: scale.tick } : {}),
    },
    axisLine: { show: false, onZero: false },
    axisTick: { show: false },
    splitLine: {
      show: scale.grid,
      lineStyle: { color: theme.borderSubtle },
    },
  });
  const zoom = (stretch: Stretch, index: object) => ({
    type: "inside",
    ...index,
    start: stretch[0],
    end: stretch[1],
    // EChart lets only a Ctrl or Cmd wheel through.
    zoomOnMouseWheel: true,
    moveOnMouseWheel: false,
    // A point out of view must not move the trend or the other axis.
    filterMode: "none",
  });
  return {
    ...base(theme),
    grid,
    xAxis: axis(x),
    yAxis: axis(y),
    dataZoom: view
      ? [zoom(view.x, { xAxisIndex: 0 }), zoom(view.y, { yAxisIndex: 0 })]
      : [],
    tooltip: floating(!!tooltip, (p) => tooltip!(p.seriesIndex, p.dataIndex)),
    series: [
      ...clouds.map((cloud) => {
        const plain = cloud.points.every(
          (p) => p.color === null && p.size === cloud.points[0]?.size,
        );
        return {
          id: cloud.key,
          name: cloud.name,
          type: "scatter",
          large: plain && !labels && cloud.points.length > LARGE,
          largeThreshold: LARGE,
          symbolSize: cloud.points[0]?.size ?? 8,
          itemStyle: { color: cloud.color, opacity: 0.85 },
          label: {
            ...ink(theme),
            show: labels,
            position: "top",
            formatter: (p: { dataIndex: number }) =>
              cloud.points[p.dataIndex].name,
          },
          labelLayout: { hideOverlap: true },
          data: cloud.points.map((p) => ({
            value: [p.x, p.y],
            symbolSize: p.size,
            ...(p.color ? { itemStyle: { color: p.color } } : {}),
          })),
        };
      }),
      ...clouds.flatMap((cloud) =>
        cloud.trend
          ? [
              {
                id: `${cloud.key}Trend`,
                type: "line",
                data: cloud.trend,
                showSymbol: false,
                silent: true,
                lineStyle: { color: cloud.color, type: "dashed", width: 1.5 },
              },
            ]
          : [],
      ),
      ...(overlays ? [overlays] : []),
    ],
  };
}

export function gaugeOption({
  value,
  min,
  max,
  target,
  bands,
  color,
  theme,
  text,
  tick,
}: {
  value: number | null;
  min: number;
  max: number;
  target: number | null;
  bands: { start: number; end: number; color: string }[];
  color: string;
  theme: ChartTheme;
  /** The value as the middle of the dial writes it. */
  text: string;
  tick: (value: number) => string;
}): EChartsCoreOption {
  const within = (v: number) => Math.min(max, Math.max(min, v));
  const share = (v: number) => (within(v) - min) / (max - min);
  const dial = {
    type: "gauge",
    startAngle: 210,
    endAngle: -30,
    min,
    max,
    center: ["50%", "58%"],
    radius: "92%",
    pointer: { show: false },
    anchor: { show: false },
    axisTick: { show: false },
    splitLine: { show: false },
    axisLabel: { show: false },
    title: { show: false },
    detail: { show: false },
  };
  // The bands, as stretches of a thin ring; between them the ring is clear.
  const ring: [number, string][] = [];
  let reached = 0;
  for (const band of [...bands].sort((a, b) => a.start - b.start)) {
    const [from, to] = [share(band.start), share(band.end)];
    if (from > reached) ring.push([from, "transparent"]);
    ring.push([Math.max(to, reached), band.color]);
    reached = Math.max(to, reached);
  }
  if (bands.length && reached < 1) ring.push([1, "transparent"]);
  return {
    ...base(theme),
    series: [
      {
        ...dial,
        id: "dial",
        splitNumber: 1,
        progress: {
          show: value !== null,
          width: 14,
          itemStyle: { color },
        },
        axisLine: {
          lineStyle: { width: 14, color: [[1, theme.borderSubtle]] },
        },
        axisLabel: {
          ...ink(theme),
          color: theme.textTertiary,
          distance: -34,
          formatter: tick,
        },
        detail: {
          show: true,
          offsetCenter: [0, "0%"],
          fontSize: 24,
          fontWeight: 600,
          fontFamily: theme.font,
          color: theme.textPrimary,
          formatter: () => text,
        },
        data: [{ value: within(value ?? min) }],
      },
      ...(ring.length
        ? [
            {
              ...dial,
              id: "bands",
              silent: true,
              radius: "100%",
              axisLine: { lineStyle: { width: 4, color: ring } },
              data: [],
            },
          ]
        : []),
      ...(target === null
        ? []
        : [
            {
              ...dial,
              id: "target",
              silent: true,
              axisLine: { show: false },
              pointer: {
                show: true,
                icon: "rect",
                width: 3,
                length: "22%",
                offsetCenter: [0, "-80%"],
                itemStyle: { color: theme.textPrimary },
              },
              data: [{ value: within(target) }],
            },
          ]),
    ],
  };
}

export function radarOption({
  axes,
  shapes,
  theme,
  fill,
  labels,
  tooltip,
}: {
  axes: { name: string; max: number }[];
  shapes: {
    name: string;
    color: string;
    dash: "solid" | "dotted";
    values: (number | null)[];
  }[];
  theme: ChartTheme;
  fill: boolean;
  /** What each point says, or null for no labels. */
  labels: ((shape: number, axis: number) => string) | null;
  tooltip: ((shape: number) => HTMLElement) | null;
}): EChartsCoreOption {
  return {
    ...base(theme),
    tooltip: floating(!!tooltip, (p) => tooltip!(p.seriesIndex)),
    radar: {
      indicator: axes.map((a) => ({ name: a.name, max: a.max, min: 0 })),
      radius: "72%",
      splitNumber: 4,
      axisName: { ...ink(theme) },
      splitLine: { lineStyle: { color: theme.borderSubtle } },
      axisLine: { lineStyle: { color: theme.borderSubtle } },
      splitArea: { show: false },
    },
    // A series each, so that the pointer names the one shape it is on.
    series: shapes.map((shape, k) => ({
      id: `shape${k}`,
      type: "radar",
      symbolSize: 5,
      itemStyle: { color: shape.color },
      lineStyle: { color: shape.color, width: 2, type: shape.dash },
      areaStyle: fill ? { color: shape.color, opacity: 0.12 } : undefined,
      data: [
        {
          name: shape.name,
          value: shape.values.map((v) => (v === null ? 0 : Math.max(0, v))),
          label: {
            ...ink(theme),
            show: !!labels,
            formatter: (p: { dimensionIndex: number }) =>
              labels?.(k, p.dimensionIndex) ?? "",
          },
        },
      ],
    })),
  };
}
