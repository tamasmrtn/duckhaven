import type { Cell } from "@/types/dashboard";
import { TICK_GUTTER, textWidth } from "../../widgets/textWidth";
import { overlaySeries, references } from "../options/overlays";
import { boxplotOption } from "../options/distributions";
import { colourOf, formatDate, slotColour } from "../style";
import { itemTooltip } from "../tooltip";
import {
  named,
  number,
  ruled,
  shade,
  short,
  standsFor,
  showTooltip,
  text,
  written,
  type Context,
  type Drawing,
} from "./common";

const FIVE = ["low", "q1", "median", "q3", "high"] as const;

/** A list column's numbers. */
const list = (cell: Cell | undefined): number[] =>
  Array.isArray(cell) ? (cell as unknown[]).map(Number) : [];

/** The middle and spread of values, a box for each category. */
export function boxplot(ctx: Context): Drawing {
  const { chart, theme } = ctx;
  const measure = chart.y[0];
  const horizontal = chart.orientation === "horizontal";
  const boxes = ctx.rows.map((row) => {
    const key = chart.x ? text(ctx.cell(row, chart.x.field)) : "";
    const at = list(ctx.cell(row, "density_at"));
    return {
      row,
      stands: standsFor(ctx, row, [chart.x?.field]),
      name: chart.x
        ? chart.x.date_format
          ? formatDate(key, chart.x.date_format)
          : named(key)
        : measure.label,
      five: FIVE.map((column) => number(ctx.cell(row, column))),
      outliers: list(ctx.cell(row, "outliers")),
      color:
        ruled(ctx, row) ??
        (chart.points?.[key]?.color
          ? colourOf(chart.points[key].color!, ctx.dark)
          : chart.color
            ? colourOf(chart.color, ctx.dark)
            : slotColour(0, chart.palette, ctx.dark)),
      outline: at.length
        ? { at, density: list(ctx.cell(row, "density")) }
        : null,
    };
  });
  const stat = (row: Cell[], name: string) =>
    written(number(ctx.cell(row, name)), measure);
  const count = (row: Cell[], name: string) =>
    (number(ctx.cell(row, name)) ?? 0).toLocaleString();
  const words = boxes.map((b) => {
    const past = number(ctx.cell(b.row, "outlier_count")) ?? 0;
    return (
      `${b.name}: median ${stat(b.row, "median")}, half between ` +
      `${stat(b.row, "q1")} and ${stat(b.row, "q3")}, from ${stat(b.row, "min")} ` +
      `to ${stat(b.row, "max")}, ${count(b.row, "count")} values` +
      (past ? `, ${past} of them outliers` : "")
    );
  });
  const lines = references(chart, [], []);
  const pin = chart.y_axis ?? {};
  const tick = (value: number) => short(value, measure);
  const widestName = Math.min(
    120,
    Math.max(0, ...boxes.map((b) => textWidth(b.name))),
  );
  const widestValue = Math.max(
    24,
    ...boxes.flatMap((b) =>
      [...b.five, ...b.outliers].map((v) =>
        v === null ? 0 : textWidth(tick(v)),
      ),
    ),
  );
  const rotate = chart.x?.rotate ?? 0;
  const violin = boxes.some((b) => b.outline);
  // The series a tooltip points into: the boxes, then the points past them.
  const boxSeries = violin ? 1 : 0;
  return {
    option: boxplotOption({
      boxes: boxes.map((b) => ({
        ...b,
        color: shade(ctx, b.color, b.stands),
      })),
      theme,
      horizontal,
      rotate,
      grid: {
        left: horizontal
          ? widestName + TICK_GUTTER
          : Math.min(80, widestValue + TICK_GUTTER),
        right: Math.max(
          16,
          ...(horizontal ? [] : lines.map((l) => textWidth(l.text) + 8)),
        ),
        // Room over the plot for an upright line's name.
        top: horizontal ? 16 : lines.some((l) => l.axis === "x") ? 18 : 8,
        bottom: rotate ? 56 : 28,
      },
      values: {
        log: pin.scale === "log",
        min: pin.min,
        max: pin.max,
        interval: pin.tick_interval,
        grid: pin.grid ?? true,
        tick,
      },
      tooltip: showTooltip(ctx)
        ? (p) => {
            if (p.seriesIndex !== boxSeries) {
              const at = boxes.flatMap((b) =>
                b.outliers.map((v) => ({ box: b, v })),
              )[p.dataIndex];
              return itemTooltip({
                title: at.box.name,
                color: at.box.color,
                lines: [{ label: "Outlier", value: written(at.v, measure) }],
              });
            }
            const { row, name, color, stands } = boxes[p.dataIndex];
            return itemTooltip({
              hint: ctx.hint?.(stands),
              title: name,
              color,
              lines: [
                { label: "Maximum", value: stat(row, "max") },
                { label: "Upper quartile", value: stat(row, "q3") },
                { label: "Median", value: stat(row, "median") },
                { label: "Lower quartile", value: stat(row, "q1") },
                { label: "Minimum", value: stat(row, "min") },
                { label: "Values", value: count(row, "count") },
                ...(chart.outliers
                  ? [{ label: "Outliers", value: count(row, "outlier_count") }]
                  : []),
              ],
            });
          }
        : null,
      overlays: overlaySeries({
        chart,
        lines,
        data: [],
        numeric: false,
        horizontal,
        side: "y",
        theme,
        colour: (c) => (c ? colourOf(c, ctx.dark) : theme.textTertiary),
        outside: !horizontal,
      }),
    }),
    summary: `A box plot of ${measure.label}: ${words.join("; ")}.`,
    note: chart.y_axis?.title ?? undefined,
    sideways: horizontal,
    items: words.map((w, i) => ({ text: w, series: boxSeries, data: i })),
    pick: (i, item) =>
      (item.seriesId === "outliers"
        ? boxes.flatMap((b) => b.outliers.map(() => b))[i]
        : boxes[i]
      )?.stands ?? null,
  };
}
