import type { Cell, ChartMeasure } from "@/types/dashboard";
import { formatPeriod } from "../../chartData";
import { formatTime } from "../../format";
import { TICK_GUTTER, textWidth } from "../../widgets/textWidth";
import { colorScale, inkOn, own, type Scale } from "../colorScale";
import {
  calendarOption,
  heatmapOption,
  YEAR_HEIGHT,
  type Year,
} from "../options/distributions";
import { formatDate } from "../style";
import type { Mark } from "../../crossFilter";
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

/** Up to this many cells, each says its value unless the file asks otherwise. */
const LABELLED = 100;
/** A row of cells, and the most height the grid grows to for its rows. */
const ROW = 24;
const TALLEST = 640;
/** A calendar draws its latest years only. */
const YEARS = 5;
/** A year with little in it still spans this many days, or its cells swell. */
const SPAN = 182;
const DAY_MS = 86_400_000;

interface Held {
  row: Cell[];
  x: string;
  y: string;
  value: number;
  color: string;
  stands: Mark;
}

/** The scale as a bar under the chart, its ends in the measure's words. */
export function ramp(scale: Scale, measure: ChartMeasure) {
  const stops = scale.stops
    .map((s) => `${s.color} ${Math.round(s.offset * 100)}%`)
    .join(", ");
  return {
    gradient: `linear-gradient(to right, ${stops})`,
    min: short(scale.min, measure),
    max: short(scale.max, measure),
  };
}

/** Numbers and times read smallest first; other names keep the rows' order. */
function ordered(keys: string[], sort: boolean): string[] {
  const unique = [...new Set(keys)];
  if (unique.every((k) => k !== "" && !Number.isNaN(Number(k)))) {
    return unique.sort((a, b) => Number(a) - Number(b));
  }
  return sort ? unique.sort() : unique;
}

/** A value in each cell of a grid, or each day of a calendar, as a colour. */
export function heatmap(
  ctx: Context,
  columns: Map<string, ChartMeasure>,
): Drawing {
  const { chart, theme } = ctx;
  const measure = chart.y[0];
  const calendar = chart.layout === "calendar";
  const timed = chart.x!.kind === "time";
  const found = ctx.rows.flatMap((row) => {
    const value = number(ctx.cell(row, measure.field));
    return value === null ? [] : [{ row, value }];
  });
  const scale = colorScale(
    chart.color_scale,
    found.map((f) => f.value),
    ctx.dark,
  );
  const held: Held[] = found.map(({ row, value }) => ({
    row,
    value,
    x: text(ctx.cell(row, chart.x!.field)),
    y: chart.y_category ? text(ctx.cell(row, chart.y_category)) : "",
    color: ruled(ctx, row, own) ?? scale.at(value),
    stands: standsFor(ctx, row, [chart.x!.field, chart.y_category]),
  }));
  const across = (key: string) =>
    chart.x!.date_format
      ? formatDate(key, chart.x!.date_format)
      : timed
        ? chart.x!.grain
          ? formatPeriod(key, chart.x!.grain)
          : formatTime(key)
        : named(key);
  const name = (cell: Held) =>
    calendar ? cell.x.slice(0, 10) : `${across(cell.x)}, ${named(cell.y)}`;
  const labelled = chart.labels?.show ?? held.length <= LABELLED;
  const mark = (cell: Held) => ({
    color: shade(ctx, cell.color, cell.stands),
    ink: inkOn(cell.color),
    label: labelled ? short(cell.value, measure) : null,
  });
  const tooltip = (at: Held) =>
    itemTooltip({
      hint: ctx.hint?.(at.stands),
      title: name(at),
      color: at.color,
      lines: [
        { label: measure.label, value: written(at.value, measure) },
        ...extras(ctx, at.row, columns),
      ],
    });
  const words = (cell: Held) =>
    `${name(cell)}: ${written(cell.value, measure)}`;
  const legend =
    (chart.color_scale?.show ?? true) && held.length
      ? ramp(scale, measure)
      : undefined;
  const summary = `A heatmap of ${measure.label} over ${held.length.toLocaleString()} ${
    calendar ? "days" : "cells"
  }, from ${written(scale.min, measure)} to ${written(scale.max, measure)}.`;

  if (calendar) {
    const days = held
      .map((cell) => ({ ...cell, x: cell.x.slice(0, 10) }))
      .sort((a, b) => a.x.localeCompare(b.x));
    const all = [...new Set(days.map((d) => d.x.slice(0, 4)))];
    const shown = all.slice(-YEARS);
    const inYear = shown.map((year) =>
      days.filter((d) => d.x.startsWith(year)),
    );
    const years: Year[] = inYear.map((own, i) => {
      // Years stacked take their whole length, so their cells line up.
      if (shown.length > 1) {
        return {
          range: [`${shown[i]}-01-01`, `${shown[i]}-12-31`],
          days: own.map((d) => ({ date: d.x, ...mark(d) })),
        };
      }
      // A short stretch of one year is padded, staying inside the year.
      const jan = Date.parse(`${shown[i]}-01-01`);
      const dec = Date.parse(`${shown[i]}-12-31`);
      const first = Date.parse(own[0].x);
      const end = Math.min(
        dec,
        Math.max(Date.parse(own[own.length - 1].x), first + SPAN * DAY_MS),
      );
      const start = Math.max(jan, Math.min(first, end - SPAN * DAY_MS));
      const day = (ms: number) => new Date(ms).toISOString().slice(0, 10);
      return {
        range: [day(start), day(end)],
        days: own.map((d) => ({ date: d.x, ...mark(d) })),
      };
    });
    return {
      option: calendarOption({
        years,
        theme,
        fits: textWidth,
        tooltip: showTooltip(ctx)
          ? (p) => tooltip(inYear[p.seriesIndex][p.dataIndex])
          : null,
      }),
      summary,
      height: 24 + Math.max(1, years.length) * YEAR_HEIGHT,
      scale: legend,
      note:
        all.length > YEARS
          ? `Showing the last ${YEARS} of ${all.length} years.`
          : undefined,
      pick: (i, item) => inYear[item.seriesIndex ?? 0]?.[i]?.stands ?? null,
      items: inYear.flatMap((own, series) =>
        own.map((d, data) => ({ text: words(d), series, data })),
      ),
    };
  }

  const xs = ordered(
    held.map((h) => h.x),
    timed,
  );
  const ys = ordered(
    held.map((h) => h.y),
    false,
  );
  const xAt = new Map(xs.map((k, i) => [k, i]));
  const yAt = new Map(ys.map((k, i) => [k, i]));
  const rotate = chart.x!.rotate ?? 0;
  const widest = Math.max(0, ...ys.map((k) => textWidth(named(k))));
  return {
    option: heatmapOption({
      cells: held.map((cell) => ({
        x: xAt.get(cell.x)!,
        y: yAt.get(cell.y)!,
        value: cell.value,
        ...mark(cell),
      })),
      across: xs.map(across),
      down: ys.map(named),
      theme,
      rotate,
      grid: {
        left: Math.min(120, widest + TICK_GUTTER),
        right: 8,
        top: 8,
        bottom: rotate ? 56 : 24,
      },
      fits: textWidth,
      tooltip: showTooltip(ctx) ? (p) => tooltip(held[p.dataIndex]) : null,
    }),
    summary,
    height: Math.min(TALLEST, Math.max(224, ys.length * ROW + 48)),
    scale: legend,
    note: chart.y_axis?.title ?? undefined,
    items: held.map((cell, data) => ({ text: words(cell), series: 0, data })),
    pick: (i) => held[i]?.stands ?? null,
  };
}
