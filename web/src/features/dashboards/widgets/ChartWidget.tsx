import { useMemo, useState, type CSSProperties, type MouseEvent } from "react";
import {
  Bar,
  BarChart,
  Brush,
  CartesianGrid,
  LabelList,
  Line,
  LineChart,
  Rectangle,
  ResponsiveContainer,
  Tooltip,
  usePlotArea,
  useYAxisScale,
  XAxis,
  YAxis,
  type BarShapeProps,
} from "recharts";
import { NEUTRAL, resolve, SERIES } from "@/components/charts/chartColors";
import {
  GRID_PROPS,
  Legend,
  LineSwatch,
  TOOLTIP_PROPS,
  X_AXIS_PROPS,
  Y_AXIS_PROPS,
} from "@/components/charts/ChartFrame";
import { useIsDark } from "@/hooks/useIsDark";
import type { Cell, ChartSpec, RunWidget } from "@/types/dashboard";
import {
  chartData,
  facetData,
  formatPeriod,
  type ChartSeries,
  type Datum,
  type Mark,
  type Panel,
} from "../chartData";
import { categoryValues } from "../crossFilter";
import { formatValue, type ValueFormat } from "../format";
import { niceDomain, pinnedAxis, stepTicks, ticksWithin } from "../scale";
import { placeLabels } from "./endLabels";

/** The dimension parameter a click on a bar sets, and its value in this run. */
export interface ChartSelection {
  label: string;
  /** One value, a list of them, or null. */
  value: unknown;
  /** Holds several values, so a Ctrl or Cmd click adds a bar to the others. */
  multiple?: boolean;
  /** Sets the parameter, or clears it with null. */
  onSelect: (value: Cell | Exclude<Cell, null>[]) => void;
}

/** The values a selection holds, as the chart keys its categories. */
function chosenKeys(selection: ChartSelection | undefined): Set<string> {
  const value = selection?.value;
  if (value == null) return new Set();
  return new Set((Array.isArray(value) ? value : [value]).map(String));
}

/** "A", "A and B", or "A, B and C". */
function listed(items: string[]): string {
  return items.length < 2
    ? items.join("")
    : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** How strongly the bars that are not chosen still show. */
const UNCHOSEN_OPACITY = 0.35;

/** Pixels between two end labels, one 11px line of text apart. */
const LABEL_GAP = 12;
/**
 * How far right of the plot a leader runs before its label: wide enough that
 * leaders fanning out from lines ending close together can each be followed.
 */
const LEADER = 16;
/** The plot's height when nothing asks for more: `h-56`. */
const CHART_HEIGHT = 224;
/** A facet panel: small enough that three fit a row and a few rows a screen. */
const PANEL_HEIGHT = 160;
/** The zoom brush under a number axis, for a line of more than ZOOM_POINTS. */
const BRUSH_HEIGHT = 24;
const ZOOM_POINTS = 10;

/** Bars with this many or fewer carry their value at the tip. */
const LABELLED_BARS = 12;
/** Roughly how wide a character of 11px tick text is. */
const CHAR_PX = 6.5;

function textWidth(text: string): number {
  return Math.ceil(text.length * CHAR_PX);
}

/** One measure's format when every series shares it, so the axis can say so. */
function sharedFormat(series: ChartSeries[]): ValueFormat {
  const [first] = series;
  if (!first) return {};
  const same = series.every(
    (s) =>
      s.measure.format === first.measure.format &&
      s.measure.unit === first.measure.unit &&
      s.measure.currency === first.measure.currency &&
      s.measure.decimals === first.measure.decimals &&
      s.measure.style === first.measure.style,
  );
  return same ? first.measure : {};
}

function ChartTooltip({
  datum,
  series,
  colors,
  title,
  hint,
  marks,
}: {
  datum: Datum | undefined;
  series: ChartSeries[];
  colors: string[];
  title: string;
  /** What a click on this point does. */
  hint?: string;
  marks?: Map<string, Map<string, Mark[]>>;
}) {
  if (!datum) return null;
  const marked = series.flatMap((s) =>
    (marks?.get(s.key)?.get(datum.x) ?? []).map((mark) => ({ s, mark })),
  );
  return (
    <div
      className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 py-2 text-xs shadow-[var(--shadow-e2)]"
      style={{ fontSize: 12 }}
    >
      <p className="mb-1 text-text-secondary">{title}</p>
      {/* Every series at this x, so the pointer never has to find a line. */}
      <ul className="space-y-0.5">
        {series.map((s, i) => (
          <li key={s.key} className="flex items-center gap-2">
            <LineSwatch color={colors[i]} dash={s.dash} />
            <span className="font-medium tabular-nums text-text-primary">
              {formatValue(datum[s.key] ?? null, s.measure)}
            </span>
            {series.length > 1 && (
              <span className="text-text-secondary">{s.label}</span>
            )}
          </li>
        ))}
      </ul>
      {marked.length > 0 && (
        <ul className="mt-1.5 space-y-0.5 border-t border-[var(--border-subtle)] pt-1.5">
          {marked.map(({ s, mark }) => (
            <li key={`${s.key}-${mark.layer}`} className="text-text-secondary">
              <span className="font-medium text-text-primary">
                {mark.label}
              </span>
              {series.length > 1 && ` · ${s.label}`}
              {mark.details.map((d) => (
                <span key={d.name}>
                  {" · "}
                  {d.name}{" "}
                  <span className="tabular-nums text-text-primary">
                    {formatValue(d.value, d.format)}
                  </span>
                </span>
              ))}
            </li>
          ))}
        </ul>
      )}
      {hint && <p className="mt-1.5 text-2xs text-text-tertiary">{hint}</p>}
    </div>
  );
}

/**
 * Each line's name at its last value, in the margin right of the plot, nudged
 * apart so none overlap. A short leader joins each to its line's level.
 */
function EndLabels({
  items,
}: {
  items: { y: number; text: string; color: string }[];
}) {
  const yScale = useYAxisScale();
  const area = usePlotArea();
  if (!yScale || !area) return null;
  const wanted = items.map((item) => yScale(item.y) ?? area.y);
  const placed = placeLabels(wanted, LABEL_GAP, [area.y, area.y + area.height]);
  if (!placed) return null;
  const edge = area.x + area.width;
  return (
    <g aria-hidden>
      {items.map((item, i) => (
        <g key={`${item.text}-${i}`}>
          <polyline
            points={`${edge},${wanted[i]} ${edge + 4},${wanted[i]} ${edge + LEADER},${placed[i]}`}
            fill="none"
            stroke={item.color}
            strokeWidth={1}
          />
          <text
            x={edge + LEADER + 3}
            y={placed[i]}
            dy="0.35em"
            fontSize={11}
            fill="var(--text-secondary)"
          >
            {item.text}
          </text>
        </g>
      ))}
    </g>
  );
}

/** Each series' last value on the line, where its end label sits. */
function lastValues(data: Datum[], series: ChartSeries[]) {
  return series.map((s) => {
    for (let i = data.length - 1; i >= 0; i--) {
      const v = data[i][s.key];
      if (typeof v === "number" && Number.isFinite(v)) return v;
    }
    return null;
  });
}

/**
 * The value range a chart draws, on round steps: a line's lowest to highest
 * value, and a bar's from zero, to the top of its stack when stacked.
 */
function fitted(
  data: Datum[],
  series: ChartSeries[],
  { clock = false, bar = false, stacked = false } = {},
) {
  let lo = bar ? 0 : Infinity;
  let hi = bar ? 0 : -Infinity;
  for (const d of data) {
    let up = 0;
    let down = 0;
    for (const s of series) {
      const v = d[s.key];
      if (typeof v !== "number" || !Number.isFinite(v)) continue;
      if (v > 0) up += v;
      else down += v;
      lo = Math.min(lo, v);
      hi = Math.max(hi, v);
    }
    if (stacked) {
      lo = Math.min(lo, down);
      hi = Math.max(hi, up);
    }
  }
  return lo <= hi ? niceDomain(lo, hi, { clock }) : null;
}

function describe(
  chart: ChartSpec,
  series: ChartSeries[],
  chosen: Set<string>,
  partial: string[],
  panels: Panel[] | null,
): string {
  const measures =
    chart.y_axis?.title ??
    [...new Set(chart.y.map((m) => m.label))].join(" and ");
  const by =
    chart.x?.title ??
    (chart.x?.kind === "time" && chart.x.grain
      ? chart.x.grain
      : (chart.x?.field ?? ""));
  const split =
    chart.series && series.length > 1
      ? `, one ${chart.type === "line" ? "line" : "bar"} per ${chart.series.field}: ${[...new Set(series.map((s) => s.label))].join(", ")}`
      : "";
  const faceted = panels
    ? ` In ${panels.length} panels, one per ${chart.facet!.field}: ${panels.map((p) => p.label).join(", ")}.`
    : "";
  const marked =
    chosen.size === 0
      ? ""
      : ` ${listed([...chosen])} ${chosen.size === 1 ? "is" : "are"} selected.`;
  const cut =
    partial.length === 0
      ? ""
      : ` The window holds only part of ${partial.join(" and ")}.`;
  return `A ${chart.type} chart of ${measures} by ${by}${split}.${faceted}${marked}${cut}`;
}

/**
 * A line or bar widget, drawn from the chart spec the server sent with its
 * rows. The server decided the encoding (axes, series, stacking, orientation
 * and each series' colour slot); this only draws it.
 *
 * The chart is a picture with a text alternative. Every value it shows is
 * also in the widget's table view, so nothing depends on hovering. A period
 * the window holds only in part is drawn dashed, with a hollow point, as its
 * value is not comparable with the whole periods beside it.
 *
 * With a `selection`, a click on a bar filters the rest of the dashboard by
 * that bar's category, and a click on the chosen bar clears the filter. For a
 * parameter that holds several values, a Ctrl or Cmd click adds a bar to the
 * chosen ones, or takes it out. The filter bar sets the same parameter, for
 * anyone not using a pointer.
 */
export function ChartWidget({
  event,
  label,
  selection,
}: {
  event: RunWidget;
  label: string;
  selection?: ChartSelection;
}) {
  const dark = useIsDark();
  const chart = event.chart!;
  const rows = event.rows!;
  const faceted = chart.type === "line" && !!chart.facet;
  const { data, series, partial, marks, panels } = useMemo(
    () =>
      faceted
        ? facetData(chart, rows.columns, rows.data)
        : { ...chartData(chart, rows.columns, rows.data), panels: null },
    [chart, rows, faceted],
  );
  // A line over numbers, such as weeks, zooms with a brush under its axis.
  // The zoom is the reader's own: it resets when the rows change and stays
  // out of the address.
  const brushable =
    chart.type === "line" &&
    chart.x?.kind === "number" &&
    !faceted &&
    data.length > ZOOM_POINTS;
  const [zoom, setZoom] = useState<[number, number] | null>(null);
  const [zoomed, setZoomed] = useState(data);
  if (zoomed !== data) {
    setZoomed(data);
    setZoom(null);
  }
  const shown = brushable && zoom ? data.slice(zoom[0], zoom[1] + 1) : data;
  const cells = useMemo(
    () => categoryValues(chart, rows.columns, rows.data),
    [chart, rows],
  );
  const chosen = chosenKeys(selection);
  const pick = (d: Datum | undefined, toggle: boolean) => {
    // A row without a category names nothing a filter could hold.
    if (!selection || !d || d.x === "") return;
    const key = String(d.x);
    const cell = cells.get(key) ?? d.x;
    if (!selection.multiple) {
      selection.onSelect(chosen.has(key) ? null : cell);
      return;
    }
    const held = (
      Array.isArray(selection.value)
        ? selection.value
        : selection.value == null
          ? []
          : [selection.value]
    ) as Exclude<Cell, null>[];
    if (toggle) {
      const next = chosen.has(key)
        ? held.filter((v) => String(v) !== key)
        : [...held, cell as Exclude<Cell, null>];
      selection.onSelect(next.length > 0 ? next : null);
    } else {
      const only = chosen.size === 1 && chosen.has(key);
      selection.onSelect(only ? null : [cell as Exclude<Cell, null>]);
    }
  };
  const hint = (d: Datum | undefined) => {
    if (!selection || !d || d.x === "") return undefined;
    const key = String(d.x);
    const only = chosen.has(key) && (chosen.size === 1 || !selection.multiple);
    const click = only
      ? `Click to stop filtering by ${selection.label}`
      : `Click to filter by ${selection.label}`;
    if (!selection.multiple) return click;
    return `${click}; Ctrl- or ⌘-click to ${chosen.has(key) ? "take it out" : "add it"}`;
  };
  const colors = useMemo(
    () =>
      series.map(
        (s) =>
          s.color ??
          resolve(
            s.slot === null ? NEUTRAL : SERIES[s.slot % SERIES.length],
            dark,
          ),
      ),
    [series, dark],
  );
  const colorOf = new Map(series.map((s, i) => [s.key, colors[i]]));
  // A marked point: an ink dot ringed in its line's colour, or for a second
  // layer, a hollow ink ring. A function per line, made once per draw.
  const markDots = useMemo(
    () =>
      new Map(
        series.map((s, i) => {
          const byX = marks.get(s.key);
          if (!byX) return [s.key, null];
          const MarkDot = (props: {
            cx?: number;
            cy?: number;
            index: number;
            payload: Datum;
          }) => {
            const here = byX.get(props.payload.x);
            if (!here || props.cx == null || props.cy == null) {
              return <g key={props.index} />;
            }
            return (
              <g key={props.index}>
                {here.map((mark) => (
                  <circle
                    key={mark.layer}
                    cx={props.cx}
                    cy={props.cy}
                    r={mark.r}
                    fill={
                      mark.layer % 2
                        ? "var(--bg-surface)"
                        : "var(--text-primary)"
                    }
                    stroke={mark.layer % 2 ? "var(--text-primary)" : colors[i]}
                    strokeWidth={1.5}
                  />
                ))}
              </g>
            );
          };
          return [s.key, MarkDot];
        }),
      ),
    [series, marks, colors],
  );
  // Every line named at its end takes the legend's place, and the plot grows
  // until the names fit a line apart. A facet panel names its own lines.
  const endsOf = (own: ChartSeries[]) =>
    chart.type === "line" &&
    own.length > 0 &&
    own.every((s) => s.endLabel !== null)
      ? lastValues(shown, own).flatMap((y, i) =>
          y === null
            ? []
            : [{ y, text: own[i].endLabel!, color: colorOf.get(own[i].key)! }],
        )
      : null;
  const ends = panels ? null : endsOf(series);
  const panelEnds = panels?.map((p) => endsOf(p.series)) ?? [];
  const named = [...(ends ?? []), ...panelEnds.flatMap((e) => e ?? [])];
  const labelled = named.length > 0;
  const tallest = Math.max(
    ends?.length ?? 0,
    ...panelEnds.map((e) => e?.length ?? 0),
  );
  const base = panels ? PANEL_HEIGHT : CHART_HEIGHT;
  const height =
    (labelled ? Math.max(base, LABEL_GAP * (tallest - 1) + 48) : base) +
    (brushable ? BRUSH_HEIGHT + 8 : 0);
  const labelWidth = labelled
    ? Math.max(0, ...named.map((e) => textWidth(e.text))) + LEADER + 6
    : 0;
  const format = sharedFormat(series);
  const values = data.flatMap((d) =>
    series.map((s) =>
      typeof d[s.key] === "number" ? (d[s.key] as number) : 0,
    ),
  );
  const extreme = values.reduce(
    (a, b) => (Math.abs(b) > Math.abs(a) ? b : a),
    0,
  );
  // One style per axis: compact throughout once it reaches 10,000.
  const compact = Math.abs(extreme) >= 10_000 ? ("always" as const) : false;
  const tick = (value: unknown) =>
    formatValue(typeof value === "number" ? value : null, format, {
      compact,
      trim: true,
    });
  // A line's value axis fits its data: wait times near 80 seconds drawn from
  // zero would be flat lines. A bar's length is its value, so bars keep zero.
  // Wait times read as a clock step in seconds and minutes, never 25 s.
  const clock = format.format === "duration" && format.style === "clock";
  const fit =
    chart.type === "line" || chart.type === "bar"
      ? fitted(shown, series, {
          clock,
          bar: chart.type === "bar",
          stacked: chart.stack,
        })
      : null;
  // The file may pin an end or the step. A pinned end cuts off what lies
  // past it; the run says how many values that is.
  const pin = chart.y_axis ?? {};
  const pinned =
    pin.min != null || pin.max != null || pin.tick_interval != null;
  const overflow = pin.min != null || pin.max != null;
  const valueAxis = !fit
    ? null
    : pinned
      ? pinnedAxis(fit, pin, clock)
      : chart.type === "line"
        ? { domain: fit.domain, ticks: stepTicks(fit.domain, fit.step) }
        : null;
  const valueProps = valueAxis && {
    domain: valueAxis.domain,
    ticks: valueAxis.ticks,
    interval: 0,
    allowDataOverflow: overflow,
  };
  const valueTicks = valueAxis ? valueAxis.ticks : [extreme];
  const valueWidth = Math.min(
    80,
    Math.max(32, ...valueTicks.map((v) => textWidth(tick(v)) + 8)),
  );
  const grain = chart.x?.kind === "time" ? (chart.x.grain ?? null) : null;
  const numeric = chart.x?.kind === "number";
  // A week or a year names a thing, and 2,024 would read as an amount.
  const whole = /INT/i.test(
    rows.columns.find((c) => c.name === chart.x?.field)?.type ?? "",
  );
  const numberTick = (value: unknown) =>
    formatValue(
      typeof value === "number" ? value : null,
      {},
      { grouping: !whole, trim: true },
    );
  const xLabel = (x: string) =>
    chart.x?.kind === "time"
      ? formatPeriod(x, grain, true)
      : numeric
        ? formatValue(x, {}, { grouping: !whole })
        : x || "(none)";
  const cut = data.filter((d) => partial.has(d.x)).map((d) => xLabel(d.x));
  // Panels share one legend, a line per label, unless each names its own.
  const keyed = panels
    ? [...new Map(series.map((s) => [s.label, s])).values()]
    : series;
  const legend =
    keyed.length > 1 && !labelled ? (
      <Legend
        mark={chart.type === "line" ? "line" : "square"}
        items={keyed.map((s) => ({
          label: s.label,
          color: colorOf.get(s.key)!,
          dash: s.dash,
        }))}
      />
    ) : null;
  const tooltipTitle = (x: string) =>
    partial.has(x) ? `${xLabel(x)} (partial)` : xLabel(x);
  const tooltip = (own: ChartSeries[]) => (
    <Tooltip
      {...TOOLTIP_PROPS}
      cursor={
        chart.type === "line"
          ? { stroke: "var(--border-strong)", strokeWidth: 1 }
          : TOOLTIP_PROPS.cursor
      }
      content={({ active, payload }) =>
        active ? (
          <ChartTooltip
            datum={payload?.[0]?.payload as Datum | undefined}
            series={own}
            colors={own.map((s) => colorOf.get(s.key)!)}
            title={tooltipTitle(
              String((payload?.[0]?.payload as Datum)?.x ?? ""),
            )}
            hint={hint(payload?.[0]?.payload as Datum | undefined)}
            marks={marks}
          />
        ) : null
      }
    />
  );

  // One point has no line to draw, so it shows as a dot.
  const dots = data.length === 1;
  const context = resolve(NEUTRAL, dark);
  // A line chart of `own` series, over `others` drawn thin and grey for
  // context: the rest of a faceted line's panels.
  const linePlot = (
    own: ChartSeries[],
    others: ChartSeries[],
    plotEnds: typeof ends,
  ) => (
    <LineChart
      data={data}
      margin={{ top: 8, right: 12 + labelWidth, bottom: 0, left: 0 }}
    >
      <CartesianGrid {...GRID_PROPS} />
      {/* A number axis draws each point at its value, so a week missing
            from the data leaves a gap of its own width. */}
      <XAxis
        {...X_AXIS_PROPS}
        {...(numeric
          ? {
              dataKey: "xn",
              type: "number" as const,
              domain: ["dataMin", "dataMax"],
              ticks:
                shown.length > 0
                  ? ticksWithin(shown[0].xn!, shown[shown.length - 1].xn!, {
                      whole,
                      step: chart.x?.tick_interval,
                    })
                  : undefined,
              tickFormatter: numberTick,
            }
          : {
              dataKey: "x",
              tickFormatter: (x: string) => formatPeriod(x, grain),
            })}
        minTickGap={24}
      />
      <YAxis
        {...Y_AXIS_PROPS}
        allowDecimals
        width={valueWidth}
        tickFormatter={tick}
        {...valueProps}
      />
      {tooltip(own)}
      {others.map((s) => (
        <Line
          key={s.key}
          dataKey={s.key}
          stroke={context}
          strokeWidth={1}
          dot={false}
          activeDot={false}
          tooltipType="none"
          isAnimationActive={false}
        />
      ))}
      {/* A period the window cuts is a dashed piece under the solid line,
            joined to the whole period beside it. */}
      {partial.size > 0 &&
        own.map((s) => (
          <Line
            key={`${s.key}Partial`}
            dataKey={`${s.key}Partial`}
            name={s.label}
            type="linear"
            stroke={colorOf.get(s.key)}
            strokeWidth={2}
            strokeDasharray="4 4"
            strokeLinecap="round"
            dot={(props: {
              cx?: number;
              cy?: number;
              index: number;
              payload: Datum;
            }) =>
              partial.has(props.payload.x) &&
              props.cx != null &&
              props.cy != null ? (
                <circle
                  key={props.index}
                  cx={props.cx}
                  cy={props.cy}
                  r={4}
                  fill="var(--bg-surface)"
                  stroke={colorOf.get(s.key)}
                  strokeWidth={2}
                />
              ) : (
                <g key={props.index} />
              )
            }
            activeDot={{
              r: 4,
              fill: colorOf.get(s.key),
              stroke: "var(--bg-surface)",
              strokeWidth: 2,
            }}
            isAnimationActive={false}
          />
        ))}
      {own.map((s) => (
        <Line
          key={s.key}
          dataKey={partial.size > 0 ? `${s.key}Whole` : s.key}
          name={s.label}
          type="linear"
          stroke={colorOf.get(s.key)}
          strokeWidth={2}
          // Round dots, unlike the dashes of a partial period.
          strokeDasharray={s.dash === "dotted" ? "0 4" : undefined}
          strokeLinejoin="round"
          strokeLinecap="round"
          dot={
            markDots.get(s.key) ??
            (dots
              ? {
                  r: 4,
                  fill: colorOf.get(s.key),
                  stroke: "var(--bg-surface)",
                  strokeWidth: 2,
                }
              : false)
          }
          activeDot={{
            r: 4,
            fill: colorOf.get(s.key),
            stroke: "var(--bg-surface)",
            strokeWidth: 2,
          }}
          isAnimationActive={false}
        />
      ))}
      {plotEnds && <EndLabels items={plotEnds} />}
      {brushable && (
        <Brush
          dataKey="xn"
          height={BRUSH_HEIGHT}
          travellerWidth={8}
          stroke="var(--border-strong)"
          fill="var(--bg-surface)"
          // The axis ticks and the handles' name say the span; text beside
          // a handle at the edge would be cut off.
          tickFormatter={() => ""}
          startIndex={zoom?.[0] ?? 0}
          endIndex={zoom?.[1] ?? data.length - 1}
          onChange={({ startIndex, endIndex }) =>
            setZoom(
              startIndex === 0 && endIndex === data.length - 1
                ? null
                : [startIndex, endIndex],
            )
          }
          // Both handles take this name: what they zoom, and the span shown.
          ariaLabel={`Zoom ${chart.x?.title ?? chart.x?.field}, ${numberTick(shown[0]?.xn)} to ${numberTick(shown[shown.length - 1]?.xn)}`}
        />
      )}
    </LineChart>
  );

  let plot;
  if (chart.type === "line") {
    plot = panels ? (
      <div
        className="grid grid-cols-1 gap-3 sm:[grid-template-columns:repeat(var(--per-row),minmax(0,1fr))]"
        style={{ "--per-row": chart.facet!.per_row } as CSSProperties}
      >
        {panels.map((panel, k) => {
          const own = new Set(panel.series.map((s) => s.key));
          return (
            <div key={panel.key} className="min-w-0" data-testid="facet-panel">
              <p className="truncate text-2xs font-medium text-text-secondary">
                {panel.label}
              </p>
              <div style={{ height }}>
                <ResponsiveContainer width="100%" height="100%">
                  {linePlot(
                    panel.series,
                    series.filter((s) => !own.has(s.key)),
                    panelEnds[k],
                  )}
                </ResponsiveContainer>
              </div>
            </div>
          );
        })}
      </div>
    ) : (
      linePlot(series, [], ends)
    );
  } else {
    const horizontal = chart.orientation === "horizontal";
    // A single series of a few bars carries each value at its tip, so the value
    // axis has nothing left to say and is dropped, unless the file pins it.
    const labelled =
      series.length === 1 && data.length <= LABELLED_BARS && !pinned;
    const longest = data.reduce(
      (n, d) => Math.max(n, (d.x || "(none)").length),
      0,
    );
    const categoryWidth = Math.min(
      120,
      Math.max(32, Math.min(longest, 18) * CHAR_PX + 8),
    );
    const category = (x: string) => {
      const text = x || "(none)";
      return text.length > 18 ? `${text.slice(0, 17)}…` : text;
    };
    const last = series.length - 1;
    plot = (
      <BarChart
        data={data}
        layout={horizontal ? "vertical" : "horizontal"}
        barGap={2}
        margin={{
          top: labelled && !horizontal ? 18 : 8,
          right: labelled && horizontal ? valueWidth : 12,
          bottom: 0,
          left: 0,
        }}
      >
        {/* Gridlines read against a value axis; labelled bars have none. */}
        {!labelled && (
          <CartesianGrid
            {...GRID_PROPS}
            vertical={horizontal}
            horizontal={!horizontal}
          />
        )}
        {horizontal ? (
          <>
            <XAxis
              type="number"
              {...X_AXIS_PROPS}
              tickFormatter={tick}
              hide={labelled}
              {...valueProps}
            />
            <YAxis
              type="category"
              dataKey="x"
              {...Y_AXIS_PROPS}
              allowDecimals
              width={categoryWidth}
              tickFormatter={category}
              interval={0}
            />
          </>
        ) : (
          <>
            <XAxis
              dataKey="x"
              {...X_AXIS_PROPS}
              tickFormatter={category}
              minTickGap={8}
            />
            <YAxis
              {...Y_AXIS_PROPS}
              allowDecimals
              width={valueWidth}
              tickFormatter={tick}
              hide={labelled}
              {...valueProps}
            />
          </>
        )}
        {tooltip(series)}
        {series.map((s, i) => {
          // The data end is rounded and the baseline square; in a stack only the
          // top segment has a data end.
          const end = !chart.stack || i === last;
          const radius = end
            ? horizontal
              ? ([0, 4, 4, 0] as [number, number, number, number])
              : ([4, 4, 0, 0] as [number, number, number, number])
            : 0;
          return (
            <Bar
              key={s.key}
              dataKey={s.key}
              name={s.label}
              fill={colors[i]}
              maxBarSize={24}
              radius={radius}
              stackId={chart.stack ? "stack" : undefined}
              // A 2px gap in the surface colour between stacked segments.
              stroke={chart.stack ? "var(--bg-surface)" : undefined}
              strokeWidth={chart.stack ? 2 : 0}
              isAnimationActive={false}
              {...(selection
                ? {
                    // The whole band answers a click, not only the thin bar.
                    background: { fill: "transparent" },
                    className: "cursor-pointer",
                    onClick: (_: unknown, index: number, e: MouseEvent) =>
                      pick(data[index], e.ctrlKey || e.metaKey),
                  }
                : {})}
              // The chosen bar keeps its colour; the others recede.
              shape={
                chosen.size === 0
                  ? undefined
                  : (props: BarShapeProps) => (
                      <Rectangle
                        {...props}
                        fillOpacity={
                          chosen.has(String((props.payload as Datum).x))
                            ? 1
                            : UNCHOSEN_OPACITY
                        }
                      />
                    )
              }
            >
              {labelled && (
                <LabelList
                  dataKey={s.key}
                  position={horizontal ? "right" : "top"}
                  formatter={(v) => tick(v)}
                  // A click on the value lands on the bar's band beneath it.
                  style={{
                    fontSize: 11,
                    fill: "var(--text-secondary)",
                    pointerEvents: "none",
                  }}
                />
              )}
            </Bar>
          );
        })}
      </BarChart>
    );
  }

  // A bar's x is its category axis and its y its values, whichever way it
  // runs; each title sits by the axis it names.
  const sideways = chart.type === "bar" && chart.orientation === "horizontal";
  const xTitle = chart.x?.title ?? null;
  const yTitle = pin.title ?? null;
  const [sideTitle, baseTitle] = sideways ? [xTitle, yTitle] : [yTitle, xTitle];

  return (
    <div className="flex flex-col gap-2">
      {(legend || sideTitle) && (
        <div className="flex items-end justify-between gap-3">
          {sideTitle ? (
            <p className="shrink-0 text-2xs text-text-tertiary">{sideTitle}</p>
          ) : (
            <span />
          )}
          {legend}
        </div>
      )}
      {/* The plot is a picture; the label and description are its text
          alternative, and the table view lists every value. */}
      <div
        className="[&_*:focus:not(:focus-visible)]:outline-none"
        style={panels ? undefined : { height }}
        role="img"
        aria-label={`${label}. ${describe(chart, series, chosen, cut, panels)}`}
        data-testid="widget-chart"
      >
        {panels ? (
          plot
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            {plot}
          </ResponsiveContainer>
        )}
      </div>
      {baseTitle && (
        <p className="text-center text-2xs text-text-tertiary">{baseTitle}</p>
      )}
    </div>
  );
}
