import type { Cell, ChartMeasure, ChartSpec } from "@/types/dashboard";
import type { ChartSeries, Datum } from "../../chartData";
import { formatValue } from "../../format";
import { TICK_GUTTER, textWidth } from "../../widgets/textWidth";
import { overlaySeries, references, trendOf } from "../options/overlays";
import {
  scatterOption,
  type Cloud,
  type ScatterScale,
} from "../options/shapes";
import { isFaded, type Mark } from "../../crossFilter";
import { colourOf, formatDate } from "../style";
import { itemTooltip } from "../tooltip";
import {
  extras,
  keyColour,
  named,
  number,
  ruled,
  shade,
  showTooltip,
  standsFor,
  text,
  written,
  type Context,
  type Drawing,
} from "./common";

/** A point per row, placed by two numbers. */
export function scatter(
  ctx: Context,
  columns: Map<string, ChartMeasure>,
): Drawing {
  const { chart, theme } = ctx;
  const across = chart.x_measure!;
  const up = chart.y[0];
  const kind = chart.x!.kind;
  const xScale = chart.x_axis ?? {};
  const yScale = chart.y_axis ?? {};
  const categories =
    kind === "category"
      ? [...new Set(ctx.rows.map((r) => text(ctx.cell(r, chart.x!.field))))]
      : [];
  const place = (cell: Cell | undefined): number | null => {
    if (kind === "category") return categories.indexOf(text(cell));
    if (kind === "time") {
      const at = Date.parse(text(cell));
      return Number.isNaN(at) ? null : at;
    }
    const n = number(cell);
    return xScale.scale === "log" && n !== null && n <= 0 ? null : n;
  };
  const sizes = chart.size
    ? ctx.rows.map((r) => number(ctx.cell(r, chart.size!.field)) ?? 0)
    : [];
  const largest = Math.max(1, ...sizes);
  // A point's area, not its width, follows the value.
  const width = (row: Cell[]) =>
    chart.size
      ? 6 +
        22 *
          Math.sqrt(
            Math.max(0, number(ctx.cell(row, chart.size.field)) ?? 0) / largest,
          )
      : 8;
  const keys = chart.series?.keys ?? [""];
  const clouds: (Cloud & { rows: Cell[][]; marks: Mark[] })[] = keys.map(
    (key) => {
      const own = ctx.rows.filter(
        (row) =>
          !chart.series || text(ctx.cell(row, chart.series.field)) === key,
      );
      const placed = own.flatMap((row) => {
        const x = place(ctx.cell(row, chart.x!.field));
        const y = number(ctx.cell(row, up.field));
        if (x === null || y === null) return [];
        if (yScale.scale === "log" && y <= 0) return [];
        const mark = standsFor(ctx, row, [
          chart.x!.field,
          chart.series?.field,
          chart.label,
        ]);
        return [{ row, x, y, mark }];
      });
      const name = chart.series ? named(key) : up.label;
      return {
        key: chart.series ? `s${keys.indexOf(key)}` : "points",
        name,
        color: chart.series
          ? keyColour(ctx, key, null)
          : keyColour(ctx, up.field, 0),
        rows: placed.map((p) => p.row),
        marks: placed.map((p) => p.mark),
        points: placed.map((p) => ({
          x: p.x,
          y: p.y,
          size: width(p.row),
          color: ruled(ctx, p.row),
          name: chart.label ? named(text(ctx.cell(p.row, chart.label))) : "",
        })),
        trend: null,
      };
    },
  );
  const drawn = clouds.filter((c) => !ctx.hidden.has(c.name));
  if (chart.trend && kind !== "category") {
    for (const cloud of drawn) {
      const sorted = [...cloud.points].sort((a, b) => a.x - b.x);
      const data: Datum[] = sorted.map((p) => ({
        x: String(p.x),
        xn: p.x,
        v: p.y,
      }));
      const fitted = trendOf(chart.trend, data, "v", true);
      cloud.trend = sorted.flatMap((p, i) =>
        fitted[i] === null ? [] : [[p.x, fitted[i]!] as [number, number]],
      );
    }
  }
  const dated = chart.x!.date_format;
  const day = (value: number) => {
    const iso = new Date(value).toISOString();
    return dated ? formatDate(iso, dated) : iso.slice(0, 10);
  };
  const xLabel = (value: number) =>
    kind === "time"
      ? day(value)
      : kind === "category"
        ? categories[value]
        : written(value, across);
  const tickOf = (measure: ChartMeasure) => (value: number) =>
    formatValue(value, measure, { compact: true, trim: true });
  const axis = (
    pin: NonNullable<ChartSpec["x_axis"]>,
    measure: ChartMeasure,
    grid: boolean,
  ): ScatterScale => ({
    type: pin.scale === "log" ? "log" : "value",
    min: pin.min ?? undefined,
    max: pin.max ?? undefined,
    interval: pin.tick_interval ?? undefined,
    grid,
    tick: tickOf(measure),
  });
  const x: ScatterScale =
    kind === "number"
      ? axis(xScale, across, xScale.grid ?? false)
      : {
          type: kind,
          grid: chart.x!.grid ?? false,
          ...(kind === "time" && dated ? { tick: day } : {}),
          ...(kind === "category" ? { data: categories } : {}),
        };
  x.rotate = chart.x!.rotate ?? 0;
  const y = axis(yScale, up, yScale.grid ?? true);

  // The points, as the data reference lines and annotations read.
  const all = drawn.flatMap((c) => c.points);
  const data: Datum[] = drawn.flatMap((c) =>
    c.rows.map((row, i) => ({
      x: text(ctx.cell(row, chart.x!.field)),
      xn: c.points[i].x,
      y: c.points[i].y,
    })),
  );
  const series = [{ key: "y", label: up.label, measure: up } as ChartSeries];
  const lines = references(chart, data, series);
  const tick = tickOf(up);
  const widest = Math.max(24, ...all.map((p) => textWidth(tick(p.y))));
  const tip = (c: number, i: number) => {
    const cloud = drawn[c];
    const row = cloud.rows[i];
    const point = cloud.points[i];
    return itemTooltip({
      hint: ctx.hint?.(cloud.marks[i]),
      title: point.name || cloud.name,
      color: point.color ?? cloud.color,
      lines: [
        ...(point.name && chart.series
          ? [{ label: chart.series.field, value: cloud.name }]
          : []),
        { label: across.label, value: xLabel(point.x) },
        { label: up.label, value: written(point.y, up) },
        ...(chart.size
          ? [
              {
                label: chart.size.label,
                value: written(
                  number(ctx.cell(row, chart.size.field)),
                  chart.size,
                ),
              },
            ]
          : []),
        ...extras(ctx, row, columns),
      ],
    });
  };
  const items = drawn.flatMap((cloud, c) =>
    cloud.points.map((p, i) => ({
      text: `${p.name || cloud.name}: ${across.label} ${xLabel(p.x)}, ${up.label} ${written(p.y, up)}`,
      series: c,
      data: i,
    })),
  );
  const split = chart.series
    ? `, one colour per ${chart.series.field}: ${clouds.map((c) => c.name).join(", ")}`
    : "";
  return {
    option: scatterOption({
      clouds: drawn.map((c) => ({
        ...c,
        points: c.points.map((p, i) => ({
          ...p,
          color: isFaded(ctx.chosen, c.marks[i])
            ? shade(ctx, p.color ?? c.color, c.marks[i])
            : p.color,
        })),
      })),
      theme,
      grid: {
        left: Math.min(80, widest + TICK_GUTTER),
        right: 16,
        // Room over the plot for point labels, and for an upright line's name.
        top:
          chart.labels?.show ||
          chart.annotations?.length ||
          lines.some((l) => l.axis === "x")
            ? 18
            : 8,
        bottom:
          24 + Math.round(40 * Math.sin((Math.abs(x.rotate) * Math.PI) / 180)),
      },
      x,
      y,
      labels: !!chart.labels?.show && !!chart.label,
      tooltip: showTooltip(ctx) ? tip : null,
      overlays: overlaySeries({
        chart,
        lines,
        data,
        numeric: kind === "number",
        horizontal: false,
        side: "y",
        theme,
        colour: (c) => (c ? colourOf(c, ctx.dark) : theme.textTertiary),
      }),
      view: ctx.view,
    }),
    summary: `A scatter chart of ${up.label} by ${across.label}, ${all.length} ${all.length === 1 ? "point" : "points"}${split}.`,
    note: yScale.title ?? undefined,
    items,
    pick: (i, item) => {
      const cloud = item.seriesId
        ? drawn.find((c) => c.key === item.seriesId)
        : drawn[item.seriesIndex ?? 0];
      return cloud?.marks[i] ?? null;
    },
    // A series turned off keeps its entry, even as the only one left.
    legend:
      clouds.length > 1 || clouds.some((s) => ctx.hidden.has(s.name))
        ? { items: clouds.map((c) => ({ label: c.name, color: c.color })) }
        : undefined,
  };
}
