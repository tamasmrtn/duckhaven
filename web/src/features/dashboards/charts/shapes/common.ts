/**
 * What the charts drawn from shapes share: what each is given, what each
 * returns, and how a mark is coloured and worded.
 */
import type { EChartsCoreOption } from "echarts/core";
import type { ReactNode } from "react";
import type { Cell, ChartMeasure, ChartSpec } from "@/types/dashboard";
import { formatValue, toNumber } from "../../format";
import { colourOf, matches, slotColour } from "../style";
import type { ChartTheme } from "../theme";
import type { Stretch } from "../options/shapes";

/** What one kind of chart makes of the rows. */
export interface Drawing {
  option: EChartsCoreOption;
  /** Its text alternative, after the widget's title. */
  summary: string;
  /** Each mark in words, which the arrow keys step through, and where it is. */
  items: { text: string; series: number; data: number }[];
  /** What the legend lists; `fixed` entries name colours and hide nothing. */
  legend?: { items: { label: string; color: string }[]; fixed?: boolean };
  /** Text laid over the canvas, such as a donut's total. */
  overlay?: ReactNode;
  /** Said beside the plot, such as a target. */
  note?: string;
  /** The values run across, so the two axis titles trade places. */
  sideways?: boolean;
  /** The colours values read as, shown under the plot. */
  scale?: { gradient: string; min: string; max: string };
  /** The plot's height where the file asks for none. */
  height?: number;
  /** The names down to the part stepped into, as the breadcrumb writes them. */
  crumbs?: string[];
  /** The path a mark steps into, or null where it holds nothing further. */
  opens?: (dataIndex: number) => string[] | null;
}

export interface Context {
  chart: ChartSpec;
  theme: ChartTheme;
  dark: boolean;
  /** A column's cell in a row; undefined where the result has no such column. */
  cell: (row: Cell[], name: string | null | undefined) => Cell | undefined;
  rows: Cell[][];
  hidden: Set<string>;
  view: { x: Stretch; y: Stretch } | null;
  /** The part of a treemap or sunburst stepped into, outermost name first. */
  path: string[];
}

export const number = (cell: Cell | undefined) => toNumber(cell ?? null);
export const text = (cell: Cell | undefined) =>
  cell === null || cell === undefined ? "" : String(cell);
export const named = (name: string) => name || "(none)";

export const written = (value: number | null, measure: ChartMeasure) =>
  formatValue(value, measure);
export const short = (value: number | null, measure: ChartMeasure) =>
  formatValue(value, measure, { compact: true, trim: true });
export const percent = (part: number) =>
  formatValue(part, { format: "percent" });

/** The first rule a row meets, as its colour, painted as a mark unless told. */
export function ruled(
  ctx: Context,
  row: Cell[],
  paint = colourOf,
): string | null {
  for (const rule of ctx.chart.color_rules ?? []) {
    const cell = ctx.cell(row, rule.when.column) ?? null;
    if (matches(rule.when, cell)) return paint(rule.color, ctx.dark);
  }
  return null;
}

/** A series or category's colour: named, else its slot's. */
export function keyColour(
  ctx: Context,
  key: string,
  fallback: number | null,
): string {
  const own = ctx.chart.styles?.[key]?.color ?? ctx.chart.points?.[key]?.color;
  return own
    ? colourOf(own, ctx.dark)
    : slotColour(
        ctx.chart.colors[key] ?? fallback,
        ctx.chart.palette,
        ctx.dark,
      );
}

export const showTooltip = (ctx: Context) => ctx.chart.tooltip?.mode !== "none";

/** Further columns a tooltip lists, as the file asks. */
export function extras(
  ctx: Context,
  row: Cell[],
  columns: Map<string, ChartMeasure>,
) {
  return (ctx.chart.tooltip?.columns ?? []).map((name) => ({
    label: columns.get(name)?.label ?? name,
    value: formatValue(ctx.cell(row, name) ?? null, columns.get(name)),
  }));
}
