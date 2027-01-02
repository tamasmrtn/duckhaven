import type { Cell, ChartMeasure } from "@/types/dashboard";
import { funnelOption, type Part } from "../options/shapes";
import { itemTooltip } from "../tooltip";
import {
  extras,
  keyColour,
  named,
  number,
  percent,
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

/** A bar per stage, narrowing with the count that reaches it. */
export function funnel(
  ctx: Context,
  columns: Map<string, ChartMeasure>,
): Drawing {
  const { chart } = ctx;
  // Stages are rows of one measure, or several measures of one row.
  const stages: (Part & { row: Cell[]; measure: ChartMeasure })[] = chart.x
    ? ctx.rows.map((row) => {
        const key = text(ctx.cell(row, chart.x!.field));
        return {
          row,
          measure: chart.y[0],
          name: named(key),
          value: number(ctx.cell(row, chart.y[0].field)),
          color: ruled(ctx, row) ?? keyColour(ctx, key, 0),
        };
      })
    : chart.y.map((measure) => ({
        row: ctx.rows[0] ?? [],
        measure,
        name: measure.label,
        value: number(ctx.cell(ctx.rows[0] ?? [], measure.field)),
        color: keyColour(ctx, measure.field, 0),
      }));
  const share = (i: number) => {
    const from = stages[chart.percent_of === "previous" ? i - 1 : 0];
    const value = stages[i].value;
    if (!from?.value || value === null) return null;
    return percent(value / from.value);
  };
  const of =
    chart.percent_of === "previous" ? "of the one before" : "of the first";
  // Stages of several measures name no value a filter could hold.
  const marks = stages.map((s) => standsFor(ctx, s.row, [chart.x?.field]));
  const words = stages.map((s, i) => {
    const part = share(i);
    return `${s.name} ${written(s.value, s.measure)}${part && i > 0 ? `, ${part} ${of}` : ""}`;
  });
  const labels = chart.labels;
  const label = (i: number) => {
    const s = stages[i];
    const content = labels?.content ?? "value";
    if (content === "name") return s.name;
    const part = share(i) ?? "";
    if (content === "percent") return part;
    return `${s.name}\n${short(s.value, s.measure)}${i > 0 && part ? ` · ${part}` : ""}`;
  };
  return {
    option: funnelOption({
      stages: stages.map((s, i) => ({
        ...s,
        color: shade(ctx, s.color, marks[i]),
      })),
      theme: ctx.theme,
      horizontal: chart.orientation === "horizontal",
      text: (labels?.show ?? true) ? label : null,
      tooltip: showTooltip(ctx)
        ? (i) =>
            itemTooltip({
              title: stages[i].name,
              color: stages[i].color,
              lines: [
                {
                  label: stages[i].measure.label,
                  value: written(stages[i].value, stages[i].measure),
                },
                ...(i > 0 && share(i) ? [{ label: of, value: share(i)! }] : []),
                ...extras(ctx, stages[i].row, columns),
              ],
              hint: ctx.hint?.(marks[i]),
            })
        : null,
    }),
    summary: `A funnel chart: ${words.join("; ")}.`,
    items: words.map((w, i) => ({ text: w, series: 0, data: i })),
    pick: (i) => marks[i] ?? null,
  };
}
