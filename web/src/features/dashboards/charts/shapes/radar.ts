import type { Cell } from "@/types/dashboard";
import { niceDomain } from "../../scale";
import { radarOption } from "../options/shapes";
import { itemTooltip } from "../tooltip";
import {
  keyColour,
  named,
  number,
  shade,
  short,
  showTooltip,
  standsFor,
  text,
  written,
  type Context,
  type Drawing,
} from "./common";

/** A radar draws this many axes at most; the run's note says of how many. */
const MAX_AXES = 24;

/** A shape per series around one set of axes. */
export function radar(ctx: Context): Drawing {
  const { chart } = ctx;
  const names = [
    ...new Set(ctx.rows.map((r) => text(ctx.cell(r, chart.x!.field)))),
  ].slice(0, MAX_AXES);
  const valueAt = (rows: Cell[][], axis: string, field: string) => {
    const row = rows.find((r) => text(ctx.cell(r, chart.x!.field)) === axis);
    return row ? number(ctx.cell(row, field)) : null;
  };
  const shapes = chart.series
    ? chart.series.keys.map((key, i) => {
        const rows = ctx.rows.filter(
          (r) => text(ctx.cell(r, chart.series!.field)) === key,
        );
        return {
          name: named(key),
          color: keyColour(ctx, key, null),
          dash: chart.styles?.[key]?.dash ?? ("solid" as const),
          measure: chart.y[0],
          values: names.map((n) => valueAt(rows, n, chart.y[0].field)),
          slot: i,
        };
      })
    : chart.y.map((measure, i) => ({
        name: measure.label,
        color: keyColour(ctx, measure.field, i),
        dash: "solid" as const,
        measure,
        values: names.map((n) => valueAt(ctx.rows, n, measure.field)),
        slot: i,
      }));
  const drawn = shapes.filter((s) => !ctx.hidden.has(s.name));
  // A shape per series stands for that series; one per measure, for no value.
  const markOf = (name: string) => {
    const row = chart.series
      ? ctx.rows.find(
          (r) => named(text(ctx.cell(r, chart.series!.field))) === name,
        )
      : undefined;
    return row ? standsFor(ctx, row, [chart.series!.field]) : {};
  };
  const marks = drawn.map((s) => markOf(s.name));
  const largest = niceDomain(
    0,
    Math.max(0, ...shapes.flatMap((s) => s.values.map((v) => v ?? 0))),
  ).domain[1];
  const axes = names.map((name) => ({
    name: named(name),
    max: chart.axis_max?.[name] ?? chart.maximum ?? largest,
  }));
  const words = drawn.flatMap((s) =>
    names.map(
      (n, i) =>
        `${shapes.length > 1 ? `${s.name}, ` : ""}${named(n)} ${written(s.values[i], s.measure)}`,
    ),
  );
  return {
    option: radarOption({
      axes,
      shapes: drawn.map((s, k) => ({
        ...s,
        color: shade(ctx, s.color, marks[k]),
      })),
      theme: ctx.theme,
      fill: chart.fill ?? true,
      labels: chart.labels?.show
        ? (k, i) => short(drawn[k].values[i], drawn[k].measure)
        : null,
      tooltip: showTooltip(ctx)
        ? (k) =>
            itemTooltip({
              hint: ctx.hint?.(marks[k]),
              title: drawn[k].name,
              color: drawn[k].color,
              lines: axes.map((a, i) => ({
                label: a.name,
                value: written(drawn[k].values[i], drawn[k].measure),
              })),
            })
        : null,
    }),
    summary: `A radar chart of ${[...new Set(shapes.map((s) => s.measure.label))].join(" and ")} across ${axes.map((a) => a.name).join(", ")}: ${words.join("; ")}.`,
    // One stop per shape, whose tooltip lists every axis.
    items: drawn.map((s, k) => ({
      text: `${s.name}: ${axes.map((a, i) => `${a.name} ${written(s.values[i], s.measure)}`).join(", ")}`,
      series: k,
      data: 0,
    })),
    pick: (_, item) => marks[item.seriesIndex ?? 0] ?? null,
    // A series turned off keeps its entry, even as the only one left.
    legend:
      shapes.length > 1 || shapes.some((s) => ctx.hidden.has(s.name))
        ? { items: shapes.map((s) => ({ label: s.name, color: s.color })) }
        : undefined,
  };
}
