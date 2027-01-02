import { gaugeOption } from "../options/shapes";
import { colourOf, slotColour } from "../style";
import { number, short, written, type Context, type Drawing } from "./common";

/** One number on a scale, with its bands and target. */
export function gauge(ctx: Context): Drawing {
  const { chart, theme } = ctx;
  const measure = chart.y[0];
  const value = number(ctx.cell(ctx.rows[0] ?? [], measure.field));
  const min = chart.minimum ?? 0;
  const max = chart.maximum ?? 100;
  const target = chart.target ?? null;
  const tick = (v: number) => short(v, measure);
  const words = `${measure.label} ${written(value, measure)} on a scale of ${written(min, measure)} to ${written(max, measure)}`;
  const goal = target === null ? null : `Target ${written(target, measure)}`;
  return {
    option: gaugeOption({
      value,
      min,
      max,
      target,
      bands: (chart.bands ?? []).map((b) => ({
        start: b.start,
        end: b.end,
        color: colourOf(b.color, ctx.dark),
      })),
      color: chart.color
        ? colourOf(chart.color, ctx.dark)
        : slotColour(0, chart.palette, ctx.dark),
      theme,
      text: short(value, measure),
      tick,
    }),
    summary: `A gauge: ${words}.${goal ? ` ${goal}.` : ""}`,
    items: [],
    note: goal ?? undefined,
  };
}
