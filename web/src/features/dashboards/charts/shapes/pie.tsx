import { pieOption } from "../options/shapes";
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
import type { ChartMeasure } from "@/types/dashboard";

/** A slice per category, each its share of the whole. */
export function pie(ctx: Context, columns: Map<string, ChartMeasure>): Drawing {
  const { chart } = ctx;
  const measure = chart.y[0];
  const slices = ctx.rows.map((row) => {
    const key = text(ctx.cell(row, chart.x!.field));
    return {
      row,
      mark: standsFor(ctx, row, [chart.x!.field]),
      name: named(key),
      value: number(ctx.cell(row, measure.field)),
      color: ruled(ctx, row) ?? keyColour(ctx, key, null),
    };
  });
  const drawn = slices.filter((s) => !ctx.hidden.has(s.name));
  const whole = drawn.reduce((sum, s) => sum + Math.max(0, s.value ?? 0), 0);
  const share = (value: number | null) =>
    whole > 0 ? percent(Math.max(0, value ?? 0) / whole) : "—";
  const words = drawn.map(
    (s) => `${s.name} ${written(s.value, measure)}, ${share(s.value)}`,
  );
  const labels = chart.labels;
  // Past a few slices the labels crowd, so the legend and tooltip name them.
  const labelled = labels ? labels.show : drawn.length <= 8;
  const label = (i: number) => {
    const s = drawn[i];
    const content = labels?.content ?? "percent";
    if (content === "name") return s.name;
    return content === "value" ? short(s.value, measure) : share(s.value);
  };
  return {
    option: pieOption({
      parts: drawn.map((s) => ({ ...s, color: shade(ctx, s.color, s.mark) })),
      theme: ctx.theme,
      donut: !!chart.donut,
      position: labels?.position,
      text: labelled ? label : null,
      tooltip: showTooltip(ctx)
        ? (i) =>
            itemTooltip({
              title: drawn[i].name,
              color: drawn[i].color,
              lines: [
                {
                  label: measure.label,
                  value: written(drawn[i].value, measure),
                },
                { label: "Share", value: share(drawn[i].value) },
                ...extras(ctx, drawn[i].row, columns),
              ],
              hint: ctx.hint?.(drawn[i].mark),
            })
        : null,
    }),
    summary: `A ${chart.donut ? "donut" : "pie"} chart of ${measure.label} by ${chart.x!.field}: ${words.join("; ")}.`,
    items: words.map((w, i) => ({ text: w, series: 0, data: i })),
    pick: (i) => drawn[i]?.mark ?? null,
    legend: { items: slices.map((s) => ({ label: s.name, color: s.color })) },
    overlay: chart.total ? (
      <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-lg font-semibold text-text-primary">
          {short(whole, measure)}
        </span>
        <span className="text-2xs text-text-tertiary">Total</span>
      </div>
    ) : undefined,
  };
}
