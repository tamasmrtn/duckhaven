import type { Cell, ChartMeasure } from "@/types/dashboard";
import { formatPeriod, type ChartSeries, type Datum } from "../../chartData";
import { formatValue } from "../../format";
import { niceDomain, pinnedAxis, stepTicks } from "../../scale";
import { TICK_GUTTER, textWidth } from "../../widgets/textWidth";
import { overlaySeries, references } from "../options/overlays";
import { waterfallOption, type Step } from "../options/shapes";
import { colourOf, formatDate, slotColour } from "../style";
import { itemTooltip } from "../tooltip";
import {
  extras,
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

/** How a total is reached: a bar from each level to the next. */
export function waterfall(
  ctx: Context,
  columns: Map<string, ChartMeasure>,
): Drawing {
  const { chart, theme } = ctx;
  const measure = chart.y[0];
  const grain = chart.x!.kind === "time" ? (chart.x!.grain ?? null) : null;
  const along = (name: string) =>
    chart.x!.date_format
      ? formatDate(name, chart.x!.date_format)
      : grain
        ? formatPeriod(name, grain)
        : named(name);
  const totals = new Set(chart.totals ?? []);
  const down = measure.polarity === "down_good";
  const tone = (kind: "increase" | "decrease" | "total") => {
    const own = chart.styles?.[kind]?.color;
    if (own) return colourOf(own, ctx.dark);
    if (kind === "total") return slotColour(0, chart.palette, ctx.dark);
    return (kind === "increase") !== down ? theme.success : theme.failed;
  };
  let level = 0;
  const steps: (Step & {
    change: number;
    total: boolean;
    row: Cell[];
  })[] = ctx.rows.map((row) => {
    const key = text(ctx.cell(row, chart.x!.field));
    const value = number(ctx.cell(row, measure.field)) ?? 0;
    const total = totals.has(key);
    const from = total ? 0 : level;
    level = total ? value : level + value;
    return {
      row,
      name: key,
      from,
      to: level,
      change: value,
      total,
      color:
        ruled(ctx, row) ??
        tone(total ? "total" : value < 0 ? "decrease" : "increase"),
    };
  });
  if (chart.total) {
    steps.push({
      row: [],
      name: chart.total_label ?? "Total",
      from: 0,
      to: level,
      change: level,
      total: true,
      color: tone("total"),
    });
  }
  // The total added past the rows stands for none of them.
  const marks = steps.map((s) => standsFor(ctx, s.row, [chart.x!.field]));
  const says = (i: number) => {
    const s = steps[i];
    return s.total
      ? short(s.to, measure)
      : formatValue(s.change, measure, {
          compact: true,
          trim: true,
          signed: true,
        });
  };
  const words = steps.map((s, i) =>
    s.total
      ? `${along(s.name)} ${written(s.to, measure)}`
      : `${along(s.name)} ${says(i)}, to ${written(s.to, measure)}`,
  );

  // The levels drawn, as the data the overlays and the axis read.
  const data: Datum[] = steps.map((s) => ({ x: s.name, level: s.to }));
  const series = [
    { key: "level", label: measure.label, measure } as ChartSeries,
  ];
  const lines = references(chart, data, series);
  const levels = steps.flatMap((s) => [s.from, s.to]);
  const fixed = lines.flatMap((l) =>
    l.axis === "y" && typeof l.value === "number" ? [l.value] : [],
  );
  const fit = niceDomain(
    Math.min(0, ...levels, ...fixed),
    Math.max(0, ...levels, ...fixed),
  );
  const pin = chart.y_axis ?? {};
  const pinned = pin.max != null || pin.tick_interval != null;
  const axis = pinned
    ? pinnedAxis(fit, pin)
    : { domain: fit.domain, ticks: stepTicks(fit.domain, fit.step) };
  const tick = (value: number) =>
    formatValue(value, measure, { compact: true, trim: true });
  const horizontal = chart.orientation === "horizontal";
  const rotate = chart.x!.rotate ?? 0;
  const widestName = Math.max(0, ...steps.map((s) => textWidth(along(s.name))));
  const widestTick = Math.max(32, ...axis.ticks.map((t) => textWidth(tick(t))));
  const labelled = chart.labels?.show ?? steps.length <= 16;
  const widestLabel = Math.max(0, ...steps.map((_, i) => textWidth(says(i))));
  const grid = horizontal
    ? {
        left: Math.min(120, widestName + TICK_GUTTER),
        right: labelled ? widestLabel + 8 : 12,
        // Sideways, a line across the values stands upright, named over the plot.
        top: lines.some((l) => l.axis !== "x") ? 18 : 8,
        bottom: 24,
      }
    : {
        left: Math.min(80, widestTick + TICK_GUTTER),
        // A target often sits level with the total, whose bar and value are at
        // the far end, so a line's name goes past the plot rather than over them.
        right: Math.max(12, ...lines.map((l) => textWidth(l.text) + 8)),
        // Room for a label set a line higher than its neighbour.
        top: labelled
          ? 28
          : chart.annotations?.length || lines.some((l) => l.axis === "x")
            ? 18
            : 8,
        bottom:
          36 +
          Math.round(
            Math.min(
              100,
              widestName * Math.sin((Math.abs(rotate) * Math.PI) / 180),
            ),
          ),
      };
  return {
    option: waterfallOption({
      steps: steps.map((s, i) => ({
        ...s,
        color: shade(ctx, s.color, marks[i]),
      })),
      theme,
      horizontal,
      grid,
      domain: axis.domain,
      interval: pin.tick_interval ?? fit.step,
      tick,
      category: along,
      rotate,
      lines: { names: chart.x!.grid ?? false, values: pin.grid ?? true },
      text: labelled ? says : null,
      tooltip: showTooltip(ctx)
        ? (i) =>
            itemTooltip({
              hint: ctx.hint?.(marks[i]),
              title: along(steps[i].name),
              color: steps[i].color,
              lines: steps[i].total
                ? [
                    {
                      label: measure.label,
                      value: written(steps[i].to, measure),
                    },
                  ]
                : [
                    {
                      label: "Change",
                      value: formatValue(steps[i].change, measure, {
                        signed: true,
                      }),
                    },
                    { label: "Level", value: written(steps[i].to, measure) },
                    ...extras(ctx, steps[i].row, columns),
                  ],
            })
        : null,
      overlays: overlaySeries({
        chart,
        lines,
        data,
        numeric: false,
        horizontal,
        side: "y",
        theme,
        colour: (c) => (c ? colourOf(c, ctx.dark) : theme.textTertiary),
        outside: !horizontal,
      }),
    }),
    summary: `A waterfall chart of ${measure.label}, step by step: ${words.join("; ")}.`,
    note: chart.y_axis?.title ?? undefined,
    sideways: horizontal,
    items: words.map((w, i) => ({ text: w, series: 0, data: i })),
    pick: (i) => marks[i] ?? null,
    legend: {
      fixed: true,
      items: [
        { label: "Increase", color: tone("increase") },
        { label: "Decrease", color: tone("decrease") },
        ...(chart.total || totals.size
          ? [{ label: "Total", color: tone("total") }]
          : []),
      ],
    },
  };
}
