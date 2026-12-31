/**
 * Histogram, boxplot, heatmap, treemap, sunburst and sankey charts as ECharts
 * options: pure functions of marks already coloured and worded.
 */
import type { EChartsCoreOption } from "echarts/core";
import type { ChartTheme } from "../theme";
import { base, floating, type Box, type Pointed } from "./shapes";

interface Api {
  coord: (at: unknown[]) => [number, number];
  size: (span: [number, number]) => number[];
}

type Tooltip = ((p: Pointed) => HTMLElement) | null;

const tip = (tooltip: Tooltip) => floating(!!tooltip, (p) => tooltip!(p));

const text = (theme: ChartTheme) => ({
  fontSize: 11,
  fontFamily: theme.font,
  color: theme.textSecondary,
});

const halo = (theme: ChartTheme) => ({
  ...text(theme),
  textBorderColor: theme.surface,
  textBorderWidth: 2,
});

/** A value axis, as every chart here draws one. */
export interface ValueScale {
  log?: boolean;
  min?: number | null;
  max?: number | null;
  interval?: number | null;
  grid: boolean;
  tick: (value: number) => string;
}

function valueAxis(theme: ChartTheme, scale: ValueScale) {
  return {
    type: scale.log ? "log" : "value",
    min: scale.min ?? undefined,
    max: scale.max ?? undefined,
    interval: scale.interval ?? undefined,
    axisLabel: {
      ...text(theme),
      color: theme.textTertiary,
      formatter: scale.tick,
      hideOverlap: true,
    },
    splitLine: {
      show: scale.grid,
      lineStyle: { color: theme.borderSubtle },
    },
  };
}

function categoryAxis(
  theme: ChartTheme,
  names: string[],
  rotate: number,
  inverse: boolean,
) {
  return {
    type: "category",
    data: names,
    inverse,
    axisLabel: {
      ...text(theme),
      color: theme.textTertiary,
      rotate,
      hideOverlap: true,
      width: 110,
      overflow: "truncate",
    },
    axisTick: { show: false },
    axisLine: { lineStyle: { color: theme.borderSubtle } },
    splitLine: { show: false },
  };
}

export interface Bin {
  start: number;
  end: number;
  value: number;
  color: string;
}

export function histogramOption({
  bins,
  theme,
  grid,
  x,
  y,
  label,
  tooltip,
  overlays,
}: {
  bins: Bin[];
  theme: ChartTheme;
  grid: Box;
  x: ValueScale;
  y: ValueScale;
  /** What each bar says, or null for no labels. */
  label: ((i: number) => string) | null;
  tooltip: Tooltip;
  overlays: object | null;
}): EChartsCoreOption {
  const renderItem = (params: { dataIndex: number }, api: Api) => {
    const bin = bins[params.dataIndex];
    const [x0, y1] = api.coord([bin.start, bin.value]);
    const [x1, y0] = api.coord([bin.end, 0]);
    // Two pixels of the surface keep neighbouring bins apart.
    const rect = {
      type: "rect",
      shape: {
        x: x0 + 1,
        y: y1,
        width: Math.max(1, x1 - x0 - 2),
        height: Math.max(0, y0 - y1),
        r: [3, 3, 0, 0],
      },
      style: { fill: bin.color },
    };
    if (!label) return rect;
    return {
      type: "group",
      children: [
        rect,
        {
          type: "text",
          style: {
            text: label(params.dataIndex),
            x: (x0 + x1) / 2,
            y: y1 - 3,
            align: "center",
            verticalAlign: "bottom",
            fill: theme.textSecondary,
            font: `11px ${theme.font}`,
          },
        },
      ],
    };
  };
  return {
    ...base(theme),
    grid,
    xAxis: valueAxis(theme, x),
    yAxis: valueAxis(theme, y),
    tooltip: tip(tooltip),
    series: [
      {
        id: "bins",
        type: "custom",
        renderItem,
        encode: { x: [0, 1], y: 2 },
        data: bins.map((b) => [b.start, b.end, b.value]),
        clip: true,
      },
      ...(overlays ? [overlays] : []),
    ],
  };
}

export interface BoxMark {
  name: string;
  /** Lower whisker, lower quartile, median, upper quartile, upper whisker. */
  five: (number | null)[];
  outliers: number[];
  color: string;
  /** A violin's outline: the density at each of these values. */
  outline: { at: number[]; density: number[] } | null;
}

export function boxplotOption({
  boxes,
  theme,
  grid,
  horizontal,
  rotate,
  values,
  tooltip,
  overlays,
}: {
  boxes: BoxMark[];
  theme: ChartTheme;
  grid: Box;
  horizontal: boolean;
  rotate: number;
  values: ValueScale;
  tooltip: Tooltip;
  overlays: object | null;
}): EChartsCoreOption {
  const place = (i: number, value: number) =>
    horizontal ? [value, i] : [i, value];
  const violin = boxes.some((b) => b.outline);
  const densest = Math.max(
    0,
    ...boxes.flatMap((b) => b.outline?.density ?? []),
  );
  const outline = (params: { dataIndex: number }, api: Api) => {
    const box = boxes[params.dataIndex];
    const shape = box.outline;
    if (!shape || !densest) return { type: "group", children: [] };
    const band = Math.abs(api.size([1, 1])[horizontal ? 1 : 0]);
    const half = Math.min(48, band * 0.45);
    const side = (sign: 1 | -1) =>
      shape.at.map((value, j) => {
        const [px, py] = api.coord(place(params.dataIndex, value));
        const off = (sign * half * shape.density[j]) / densest;
        return horizontal ? [px, py + off] : [px + off, py];
      });
    return {
      type: "polygon",
      shape: { points: [...side(1), ...side(-1).reverse()] },
      style: { fill: box.color, stroke: box.color, opacity: 0.25 },
    };
  };
  const names = categoryAxis(
    theme,
    boxes.map((b) => b.name),
    rotate,
    horizontal,
  );
  // A box's height says where values lie, so the axis need not start at zero.
  const scale = { ...valueAxis(theme, values), scale: true };
  return {
    ...base(theme),
    grid,
    xAxis: horizontal ? scale : names,
    yAxis: horizontal ? names : scale,
    tooltip: tip(tooltip),
    series: [
      ...(violin
        ? [
            {
              id: "violins",
              type: "custom",
              silent: true,
              renderItem: outline,
              encode: horizontal ? { x: [1, 2], y: 0 } : { x: 0, y: [1, 2] },
              data: boxes.map((b, i) => [
                i,
                b.outline?.at[0] ?? null,
                b.outline?.at[b.outline.at.length - 1] ?? null,
              ]),
            },
          ]
        : []),
      {
        id: "boxes",
        type: "boxplot",
        boxWidth: violin ? [6, 12] : [8, 40],
        data: boxes.map((b) => ({
          value: b.five,
          itemStyle: {
            color: violin ? theme.surface : `${b.color}2e`,
            borderColor: b.color,
            borderWidth: 1.5,
          },
        })),
      },
      {
        id: "outliers",
        type: "scatter",
        symbolSize: 5,
        data: boxes.flatMap((b, i) =>
          b.outliers.map((v) => ({
            value: place(i, v),
            itemStyle: { color: b.color },
          })),
        ),
      },
      ...(overlays ? [overlays] : []),
    ],
  };
}

export interface GridCell {
  x: number;
  y: number;
  value: number;
  color: string;
  ink: string;
  /** What the cell says, or null for no label. */
  label: string | null;
}

/** A cell, its label only where the cell holds it. */
function tile(
  theme: ChartTheme,
  cell: { color: string; ink: string; label: string | null },
  [cx, cy]: [number, number],
  width: number,
  height: number,
  fits: (label: string) => number,
) {
  const rect = {
    type: "rect",
    shape: {
      x: cx - width / 2 + 1,
      y: cy - height / 2 + 1,
      width: Math.max(1, width - 2),
      height: Math.max(1, height - 2),
      r: 2,
    },
    style: { fill: cell.color },
  };
  if (!cell.label || height < 14 || fits(cell.label) > width - 4) return rect;
  return {
    type: "group",
    children: [
      rect,
      {
        type: "text",
        silent: true,
        style: {
          text: cell.label,
          x: cx,
          y: cy,
          align: "center",
          verticalAlign: "middle",
          fill: cell.ink,
          font: `11px ${theme.font}`,
        },
      },
    ],
  };
}

export function heatmapOption({
  cells,
  across,
  down,
  theme,
  grid,
  rotate,
  fits,
  tooltip,
}: {
  cells: GridCell[];
  across: string[];
  down: string[];
  theme: ChartTheme;
  grid: Box;
  rotate: number;
  /** A label's width in pixels. */
  fits: (label: string) => number;
  tooltip: Tooltip;
}): EChartsCoreOption {
  const renderItem = (params: { dataIndex: number }, api: Api) => {
    const cell = cells[params.dataIndex];
    const [width, height] = api.size([1, 1]).map(Math.abs);
    return tile(theme, cell, api.coord([cell.x, cell.y]), width, height, fits);
  };
  return {
    ...base(theme),
    grid,
    xAxis: categoryAxis(theme, across, rotate, false),
    yAxis: categoryAxis(theme, down, 0, true),
    tooltip: tip(tooltip),
    series: [
      {
        id: "cells",
        type: "custom",
        renderItem,
        encode: { x: 0, y: 1 },
        data: cells.map((c) => [c.x, c.y, c.value]),
      },
    ],
  };
}

/** One year of a calendar: the days it spans, and those that have a value. */
export interface Year {
  range: [string, string];
  days: { date: string; color: string; ink: string; label: string | null }[];
}

/** A calendar row of days is this tall, and a year with its names this much. */
const DAY = 14;
export const YEAR_HEIGHT = 7 * DAY + 32;

export function calendarOption({
  years,
  theme,
  fits,
  tooltip,
}: {
  years: Year[];
  theme: ChartTheme;
  fits: (label: string) => number;
  tooltip: Tooltip;
}): EChartsCoreOption {
  const label = { ...text(theme), fontSize: 10, color: theme.textTertiary };
  return {
    ...base(theme),
    calendar: years.map((year, i) => ({
      top: 24 + i * YEAR_HEIGHT,
      left: years.length > 1 ? 56 : 32,
      right: 8,
      cellSize: ["auto", DAY],
      range: year.range,
      splitLine: { show: false },
      itemStyle: {
        color: "transparent",
        borderColor: theme.borderSubtle,
        borderWidth: 1,
      },
      dayLabel: { ...label, firstDay: 1 },
      monthLabel: label,
      yearLabel: { ...label, show: years.length > 1, margin: 34 },
    })),
    tooltip: tip(tooltip),
    series: years.map((year, i) => ({
      id: `year-${i}`,
      type: "custom",
      coordinateSystem: "calendar",
      calendarIndex: i,
      renderItem: (
        params: {
          dataIndex: number;
          coordSys: { cellWidth: number; cellHeight: number };
        },
        api: Api,
      ) => {
        const day = year.days[params.dataIndex];
        return tile(
          theme,
          day,
          api.coord([day.date]),
          params.coordSys.cellWidth,
          params.coordSys.cellHeight,
          fits,
        );
      },
      data: year.days.map((d) => [d.date]),
    })),
  };
}

/** A part of a treemap or sunburst, and the parts within it. */
export interface Node {
  name: string;
  value: number;
  color: string;
  ink: string;
  label: string;
  children?: Node[];
}

const nodes = (list: Node[]): object[] =>
  list.map((n) => ({
    name: n.name,
    value: n.value,
    itemStyle: { color: n.color },
    label: { color: n.ink, formatter: () => n.label },
    ...(n.children ? { children: nodes(n.children) } : {}),
  }));

export function hierarchyOption({
  kind,
  name,
  parts,
  depth,
  theme,
  labels,
  tooltip,
}: {
  kind: "treemap" | "sunburst";
  /** The whole, which the breadcrumb starts from. */
  name: string;
  parts: Node[];
  depth: number;
  theme: ChartTheme;
  labels: boolean;
  tooltip: Tooltip;
}): EChartsCoreOption {
  const label = { show: labels, fontSize: 11, fontFamily: theme.font };
  const edge = { borderColor: theme.surface, borderWidth: 2 };
  // Stepping into a part draws it anew, so ECharts' own zoom stays off.
  const series =
    kind === "treemap"
      ? {
          type: "treemap",
          left: 0,
          right: 0,
          top: 0,
          bottom: 0,
          roam: false,
          nodeClick: false,
          breadcrumb: { show: false },
          label: { ...label, overflow: "truncate" },
          upperLabel: {
            show: depth > 1 && labels,
            height: 18,
            ...text(theme),
            color: theme.textSecondary,
          },
          itemStyle: { ...edge, gapWidth: 2 },
          levels: [
            {
              itemStyle: { borderWidth: 0, gapWidth: 2 },
              upperLabel: { show: false },
            },
            { itemStyle: { ...edge, gapWidth: 2 } },
            { itemStyle: { ...edge, borderWidth: 1, gapWidth: 1 } },
          ],
        }
      : {
          type: "sunburst",
          radius: [0, "96%"],
          nodeClick: false,
          label: { ...label, rotate: "radial", minAngle: 10, fontSize: 10 },
          itemStyle: edge,
          emphasis: { focus: "ancestor" },
        };
  return {
    ...base(theme),
    tooltip: tip(tooltip),
    series: [{ id: "parts", name, ...series, data: nodes(parts) }],
  };
}

export interface FlowNode {
  id: string;
  label: string;
  color: string;
}

export interface Flow {
  source: string;
  target: string;
  value: number;
}

export function sankeyOption({
  nodes: points,
  links,
  theme,
  vertical,
  align,
  linkColor,
  margin,
  labels,
  tooltip,
}: {
  nodes: FlowNode[];
  links: Flow[];
  theme: ChartTheme;
  vertical: boolean;
  align: "justify" | "left" | "right";
  linkColor: "source" | "target" | "gradient";
  /** The room the last stage's labels take past the plot. */
  margin: number;
  labels: boolean;
  tooltip: Tooltip;
}): EChartsCoreOption {
  const named = new Map(points.map((n) => [n.id, n.label]));
  return {
    ...base(theme),
    tooltip: tip(tooltip),
    series: [
      {
        id: "flows",
        type: "sankey",
        orient: vertical ? "vertical" : "horizontal",
        nodeAlign: align,
        left: 8,
        top: 8,
        right: vertical ? 8 : margin,
        bottom: vertical ? 24 : 8,
        nodeWidth: 12,
        nodeGap: 10,
        draggable: false,
        emphasis: { focus: "adjacency" },
        lineStyle: { color: linkColor, opacity: 0.35, curveness: 0.5 },
        label: {
          ...halo(theme),
          show: labels,
          position: vertical ? "bottom" : "right",
          formatter: (p: { name: string }) => named.get(p.name) ?? p.name,
        },
        data: points.map((n) => ({
          name: n.id,
          itemStyle: { color: n.color, borderWidth: 0 },
        })),
        links,
      },
    ],
  };
}
