import { niceDomain, stepTicks } from "../../scale";
import { TICK_GUTTER, textWidth } from "../../widgets/textWidth";
import { overlaySeries, references } from "../options/overlays";
import { histogramOption } from "../options/distributions";
import { colourOf, slotColour } from "../style";
import { itemTooltip } from "../tooltip";
import {
  number,
  ruled,
  short,
  showTooltip,
  written,
  type Context,
  type Drawing,
} from "./common";

/** How many of the bins' edges are written under the plot. */
const EDGES = 6;

/** How often values of each size occur, a bar over each range of them. */
export function histogram(ctx: Context): Drawing {
  const { chart, theme } = ctx;
  const across = chart.x_measure!;
  const up = chart.y[0];
  const fill = chart.color
    ? colourOf(chart.color, ctx.dark)
    : slotColour(0, chart.palette, ctx.dark);
  const bins = ctx.rows.map((row) => ({
    start: number(ctx.cell(row, "bin_start")) ?? 0,
    end: number(ctx.cell(row, "bin_end")) ?? 0,
    value: number(ctx.cell(row, up.field)) ?? 0,
    color: ruled(ctx, row) ?? fill,
  }));
  const range = (i: number) =>
    `${written(bins[i].start, across)} to ${written(bins[i].end, across)}`;
  const words = bins.map(
    (b, i) => `${range(i)}: ${written(b.value, up)} ${up.label.toLowerCase()}`,
  );
  const lines = references(chart, [], []);
  const highest = Math.max(
    0,
    ...bins.map((b) => b.value),
    ...lines.flatMap((l) => (l.axis === "y" ? [Number(l.value)] : [])),
  );
  const pin = chart.y_axis ?? {};
  const fit = niceDomain(0, highest);
  const max = pin.max ?? fit.domain[1];
  const tick = (value: number) => short(value, up);
  const widest = Math.max(
    24,
    ...stepTicks([0, max], pin.tick_interval ?? fit.step).map((t) =>
      textWidth(tick(t)),
    ),
  );
  const labelled = chart.labels?.show ?? false;
  const first = bins[0]?.start ?? 0;
  const last = bins.length ? bins[bins.length - 1].end : 1;
  const width = bins.length ? bins[0].end - bins[0].start : 1;
  const rotate = chart.x?.rotate ?? 0;
  return {
    option: histogramOption({
      bins,
      theme,
      grid: {
        left: Math.min(80, widest + TICK_GUTTER),
        right: Math.max(16, ...lines.map((l) => textWidth(l.text) + 8)),
        // A line at a value names itself over the plot.
        top: labelled || lines.some((l) => l.axis === "x") ? 20 : 8,
        bottom: rotate ? 56 : 28,
      },
      x: {
        min: first,
        max: last,
        // Ticks fall on the bins' edges.
        interval: width * Math.max(1, Math.ceil(bins.length / EDGES)),
        grid: chart.x?.grid ?? false,
        tick: (v) => short(v, across),
      },
      y: {
        max,
        interval: pin.tick_interval ?? fit.step,
        grid: pin.grid ?? true,
        tick,
      },
      label: labelled ? (i) => short(bins[i].value, up) : null,
      tooltip: showTooltip(ctx)
        ? (p) =>
            itemTooltip({
              title: range(p.dataIndex),
              color: bins[p.dataIndex].color,
              lines: [
                {
                  label: up.label,
                  value: written(bins[p.dataIndex].value, up),
                },
              ],
            })
        : null,
      overlays: overlaySeries({
        chart,
        lines,
        data: [],
        numeric: true,
        horizontal: false,
        side: "y",
        theme,
        colour: (c) => (c ? colourOf(c, ctx.dark) : theme.textTertiary),
      }),
    }),
    summary: `A histogram of ${across.label}: ${words.join("; ")}.`,
    note: chart.y_axis?.title ?? undefined,
    items: words.map((w, i) => ({ text: w, series: 0, data: i })),
  };
}
