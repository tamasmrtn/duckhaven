import type { EChartsCoreOption } from "echarts/core";
import { useMemo, useState, type CSSProperties } from "react";
import {
  ChevronLeft,
  ChevronRight,
  RotateCcw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  NEUTRAL,
  resolve,
  SERIES,
  visible,
} from "@/components/charts/chartColors";
import { Legend } from "@/components/charts/ChartFrame";
import { Button } from "@/components/ui/button";
import { useIsDark } from "@/hooks/useIsDark";
import type { Cell, ChartSpec, RunWidget } from "@/types/dashboard";
import {
  chartData,
  facetData,
  formatPeriod,
  type ChartSeries,
  type Datum,
  type Panel,
} from "../chartData";
import {
  CartesianPlot,
  LEADER,
  type End,
  type Zoom,
} from "../charts/CartesianPlot";
import {
  cartesianOption,
  categoryLabel,
  type PlotGrid,
  type ValueAxis,
} from "../charts/options/cartesian";
import { chartTheme } from "../charts/theme";
import { seriesTooltip } from "../charts/tooltip";
import { categoryValues } from "../crossFilter";
import { formatValue, type ValueFormat } from "../format";
import { niceDomain, pinnedAxis, stepTicks } from "../scale";
import { TICK_GUTTER, textWidth } from "./textWidth";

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

/** The plot's height when nothing asks for more: `h-56`. */
const CHART_HEIGHT = 224;
/** A facet panel: small enough that three fit a row and a few rows a screen. */
const PANEL_HEIGHT = 160;
/** A line of more than this many points zooms. */
const ZOOM_POINTS = 10;
/** A zoom spans at least this many steps between points, three points. */
const ZOOM_MIN = 2;
/** Room for the labels under a plot. */
const BELOW = 24;

/** Bars with this many or fewer carry their value at the tip. */
const LABELLED_BARS = 12;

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

/** A zoom button, in the chart's header beside its legend. */
function ZoomButton({
  label,
  icon: Icon,
  disabled,
  onClick,
}: {
  label: string;
  icon: typeof ZoomIn;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <Button
      variant="outline"
      size="sm"
      className="size-6 p-0"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
    >
      <Icon className="size-3" aria-hidden />
    </Button>
  );
}

/**
 * A line or bar widget, drawn from the chart spec the server sent with its
 * rows. The server decided the encoding (axes, series, stacking, orientation
 * and each series' colour slot); this only draws it.
 *
 * The chart is a picture with a text alternative, and the arrow keys read it
 * point by point. Every value it shows is also in the widget's table view, so
 * nothing depends on hovering. A period the window holds only in part is drawn
 * dashed, with a hollow point, as its value is not comparable with the whole
 * periods beside it.
 *
 * With a `selection`, a click on a bar filters the rest of the dashboard by
 * that bar's category, and a click on the chosen bar clears the filter. For a
 * parameter that holds several values, a Ctrl or Cmd click adds a bar to the
 * chosen ones, or takes it out. The filter bar sets the same parameter, for
 * anyone not using a pointer.
 *
 * A long line zooms: drag across it, or use the buttons, Ctrl or Cmd with the
 * wheel, or a pinch; zoomed, a drag pans. The legend hides and shows series.
 * Both are the reader's own and stay out of the address.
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
  const line = chart.type === "line";
  const faceted = line && !!chart.facet;
  const { data, series, partial, marks, panels } = useMemo(
    () =>
      faceted
        ? facetData(chart, rows.columns, rows.data)
        : { ...chartData(chart, rows.columns, rows.data), panels: null },
    [chart, rows, faceted],
  );

  // Every panel of a faceted line zooms together. The zoom resets when the
  // rows change.
  const zoomable = line && data.length > ZOOM_POINTS;
  const [zoom, setZoom] = useState<Zoom | null>(null);
  const [zoomed, setZoomed] = useState(data);
  if (zoomed !== data) {
    setZoomed(data);
    setZoom(null);
  }
  const last = Math.max(0, data.length - 1);
  const numeric = chart.x?.kind === "number";
  /** Where a point sits on the position axis. */
  const position = (i: number) => (numeric ? (data[i]?.xn ?? 0) : i);
  const from = zoomable && zoom ? Math.min(zoom.view[0], last) : 0;
  const to = zoomable && zoom ? Math.min(zoom.view[1], last) : last;
  const view = useMemo<[number, number]>(() => [from, to], [from, to]);
  const axisStart = zoomable && zoom ? zoom.window[0] : position(0);
  const axisEnd = zoomable && zoom ? zoom.window[1] : position(last);
  // A window that reaches both ends is no zoom.
  const zoomTo = (next: Zoom) =>
    setZoom(
      next.window[0] <= position(0) && next.window[1] >= position(last)
        ? null
        : next,
    );
  const setView = ([a, b]: [number, number]) => {
    const held: [number, number] = [Math.max(0, a), Math.min(last, b)];
    zoomTo({ view: held, window: [position(held[0]), position(held[1])] });
  };
  /** The stretch in view made `by` times as long, about its middle. */
  const scaleView = (by: number) => {
    const span = Math.max(ZOOM_MIN, Math.round((to - from) * by));
    const start = Math.max(
      0,
      Math.min(last - span, Math.round((from + to - span) / 2)),
    );
    setView([start, start + span]);
  };
  const panView = (direction: 1 | -1) => {
    const step = Math.max(1, Math.round((to - from) / 4));
    const start = Math.max(
      0,
      Math.min(last - (to - from), from + direction * step),
    );
    setView([start, start + (to - from)]);
  };

  // The series whose legend entry the reader turned off.
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  // Panels share one legend, a line per label, unless each names its own.
  const keyed = useMemo(
    () =>
      panels ? [...new Map(series.map((s) => [s.label, s])).values()] : series,
    [panels, series],
  );
  const toggle = (name: string, only: boolean) =>
    setHidden((held) => {
      const others = keyed.map((s) => s.label).filter((l) => l !== name);
      if (only) {
        const alone =
          !held.has(name) && others.every((other) => held.has(other));
        return new Set(alone ? [] : others);
      }
      const next = new Set(held);
      if (!next.delete(name)) next.add(name);
      return next;
    });
  const seen = useMemo(
    () => series.filter((s) => !hidden.has(s.label)),
    [series, hidden],
  );

  // The line whose name the pointer is on, drawn over the rest.
  const [pointed, setPointed] = useState<string | null>(null);
  // While a name is pointed at, the other lines of its panel fade, marks too.
  const faded = useMemo(() => {
    if (pointed === null) return new Set<string>();
    const peers =
      panels?.find((p) => p.series.some((s) => s.key === pointed))?.series ??
      series;
    return new Set(peers.filter((s) => s.key !== pointed).map((s) => s.key));
  }, [pointed, panels, series]);
  const cells = useMemo(
    () => categoryValues(chart, rows.columns, rows.data),
    [chart, rows],
  );
  const chosen = useMemo(() => chosenKeys(selection), [selection]);
  const pick = (d: Datum, add: boolean) => {
    // A row without a category names nothing a filter could hold.
    if (!selection || d.x === "") return;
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
    if (add) {
      const next = chosen.has(key)
        ? held.filter((v) => String(v) !== key)
        : [...held, cell as Exclude<Cell, null>];
      selection.onSelect(next.length > 0 ? next : null);
    } else {
      const only = chosen.size === 1 && chosen.has(key);
      selection.onSelect(only ? null : [cell as Exclude<Cell, null>]);
    }
  };
  const colors = useMemo(
    () =>
      new Map(
        series.map((s) => [
          s.key,
          (s.color && visible(s.color, dark)) ||
            resolve(
              s.slot === null ? NEUTRAL : SERIES[s.slot % SERIES.length],
              dark,
            ),
        ]),
      ),
    [series, dark],
  );

  // Every line named at its end takes the legend's place, and the plot grows
  // until the names fit a line apart. A facet panel names its own lines.
  const shown = data.slice(from, to + 1);
  const endsOf = (own: ChartSeries[]): End[] | null => {
    if (!line || own.length === 0 || !own.every((s) => s.endLabel !== null)) {
      return null;
    }
    const drawn = own.filter((s) => !hidden.has(s.label));
    return lastValues(shown, drawn).flatMap((y, i) =>
      y === null
        ? []
        : [
            {
              key: drawn[i].key,
              y,
              text: drawn[i].endLabel!,
              color: colors.get(drawn[i].key)!,
            },
          ],
    );
  };
  const ends = panels ? null : endsOf(series);
  const panelEnds = panels?.map((p) => endsOf(p.series)) ?? [];
  const named = [...(ends ?? []), ...panelEnds.flatMap((e) => e ?? [])];
  const labelled = named.length > 0;
  const tallest = Math.max(
    ends?.length ?? 0,
    ...panelEnds.map((e) => e?.length ?? 0),
  );
  const base = panels ? PANEL_HEIGHT : CHART_HEIGHT;
  const height = labelled ? Math.max(base, 12 * (tallest - 1) + 48) : base;
  const labelWidth = labelled
    ? Math.max(0, ...named.map((e) => textWidth(e.text))) + LEADER + 6
    : 0;

  const format = sharedFormat(series);
  const extreme = data.reduce(
    (most, d) =>
      series.reduce((held, s) => {
        const v = d[s.key];
        return typeof v === "number" && Math.abs(v) > Math.abs(held) ? v : held;
      }, most),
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
  const fit = fitted(shown, seen, {
    clock,
    bar: !line,
    stacked: chart.stack,
  });
  // The file may pin an end or the step. A pinned end cuts off what lies
  // past it; the run says how many values that is.
  const pin = chart.y_axis ?? {};
  const pinned =
    pin.min != null || pin.max != null || pin.tick_interval != null;
  const valueAxis: ValueAxis | null = !fit
    ? null
    : pinned
      ? pinnedAxis(fit, pin, clock)
      : { domain: fit.domain, ticks: stepTicks(fit.domain, fit.step) };
  const valueWidth = Math.min(
    80,
    Math.max(
      32,
      ...(valueAxis?.ticks ?? [extreme]).map(
        (v) => textWidth(tick(v)) + TICK_GUTTER,
      ),
    ),
  );

  const grain = chart.x?.kind === "time" ? (chart.x.grain ?? null) : null;
  // A week or a year names a thing, and 2,024 would read as an amount.
  const whole = /INT/i.test(
    rows.columns.find((c) => c.name === chart.x?.field)?.type ?? "",
  );
  const xLabel = (x: string) =>
    chart.x?.kind === "time"
      ? formatPeriod(x, grain, true)
      : numeric
        ? formatValue(x, {}, { grouping: !whole })
        : x || "(none)";
  const cut = data.filter((d) => partial.has(d.x)).map((d) => xLabel(d.x));

  const horizontal = !line && chart.orientation === "horizontal";
  // A single series of a few bars carries each value at its tip, so the value
  // axis has nothing left to say and is dropped, unless the file pins it.
  const labelledBars =
    !line && series.length === 1 && data.length <= LABELLED_BARS && !pinned;
  const categoryWidth = Math.min(
    120,
    Math.max(
      32,
      ...data.map((d) => textWidth(categoryLabel(d.x)) + TICK_GUTTER),
    ),
  );
  // The last label of a line sits centred on the plot's right edge.
  const lastLabel =
    line && !numeric && data[to] ? formatPeriod(data[to].x, grain) : "";
  const overhang = Math.ceil(textWidth(lastLabel) / 2) + 2;
  const grid: PlotGrid = line
    ? {
        left: valueWidth,
        right: Math.max(12, overhang) + labelWidth,
        top: 8,
        bottom: BELOW,
      }
    : horizontal
      ? {
          left: categoryWidth,
          right: labelledBars ? valueWidth : 12,
          top: 8,
          bottom: labelledBars ? 8 : BELOW,
        }
      : {
          left: labelledBars ? 8 : valueWidth,
          right: 12,
          top: labelledBars ? 18 : 8,
          bottom: BELOW,
        };

  // A number names what it counts: Week 44, not 44.
  const title = (x: string) => {
    const name =
      numeric && chart.x?.title ? `${chart.x.title} ${xLabel(x)}` : xLabel(x);
    return partial.has(x) ? `${name} (partial)` : name;
  };
  const hint = (d: Datum) => {
    if (!selection || d.x === "") {
      if (!zoomable) return undefined;
      return zoom
        ? "Drag to pan; double-click to show it all"
        : "Drag across the chart to zoom";
    }
    const key = String(d.x);
    const only = chosen.has(key) && (chosen.size === 1 || !selection.multiple);
    const click = only
      ? `Click to stop filtering by ${selection.label}`
      : `Click to filter by ${selection.label}`;
    if (!selection.multiple) return click;
    return `${click}; Ctrl- or ⌘-click to ${chosen.has(key) ? "take it out" : "add it"}`;
  };

  const context = resolve(NEUTRAL, dark);
  // The options are built again only when what they draw changes: a new
  // option redraws the chart, which would drop the tooltip under the pointer.
  // The selection is a new object on every run event, so it counts by value.
  const chosenText = [...chosen].join("\u0000");
  const selectable = !!selection;
  const zoomedIn = !!zoom;
  const plots = useMemo(
    () => {
      const build = (own: ChartSeries[], others: ChartSeries[]) => {
        const visibleOwn = own.filter((s) => !hidden.has(s.label));
        return cartesianOption({
          chart,
          theme: chartTheme(dark),
          data,
          series: visibleOwn,
          context: others.filter((s) => !hidden.has(s.label)),
          contextColor: context,
          colors,
          partial,
          marks,
          view,
          window: [axisStart, axisEnd],
          zoomable,
          zoomed: zoomedIn,
          valueAxis,
          tick,
          whole,
          grid,
          labelledBars,
          selectable,
          chosen,
          pointed,
          faded,
          tooltip: (d) =>
            seriesTooltip({
              datum: d,
              series: visibleOwn,
              colors: visibleOwn.map((s) => colors.get(s.key)!),
              title: title(d.x),
              hint: hint(d),
              marks,
              stacked: line,
            }),
        });
      };
      if (!panels) return [build(series, [])];
      return panels.map((panel) => {
        const own = new Set(panel.series.map((s) => s.key));
        return build(
          panel.series,
          series.filter((s) => !own.has(s.key)),
        );
      });
    },
    // Everything else these read follows from the values listed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      chart,
      rows,
      dark,
      from,
      to,
      // The ends of the axis, by value: a new pair is a new chart.
      axisStart,
      axisEnd,
      zoomedIn,
      hidden,
      pointed,
      chosenText,
      selectable,
      selection?.label,
      labelWidth,
      label,
    ],
  );

  const read = (own: ChartSeries[]) => (d: Datum) =>
    `${title(d.x)}: ${own
      .filter((s) => !hidden.has(s.label))
      .map(
        (s) =>
          `${own.length > 1 ? `${s.label} ` : ""}${formatValue(d[s.key] ?? null, s.measure)}`,
      )
      .join(", ")}`;
  const plot = (
    option: EChartsCoreOption,
    own: ChartSeries[],
    plotEnds: End[] | null,
    name: string,
  ) => (
    <CartesianPlot
      // A chart of another shape starts on a fresh canvas.
      key={`${chart.type}-${chart.x?.kind}-${horizontal}`}
      option={option}
      height={height}
      label={name}
      data={data}
      view={view}
      numeric={numeric}
      horizontal={horizontal}
      zoomable={zoomable}
      zoomed={!!zoom}
      onView={setView}
      onZoomed={zoomTo}
      grid={grid}
      domain={valueAxis?.domain ?? null}
      ends={plotEnds}
      dark={dark}
      onPoint={setPointed}
      onPick={selection ? pick : undefined}
      read={read(own)}
    />
  );

  const legend =
    keyed.length > 1 && !labelled ? (
      <Legend
        mark={line ? "line" : "square"}
        hidden={hidden}
        onToggle={toggle}
        items={keyed.map((s) => ({
          label: s.label,
          color: colors.get(s.key)!,
          dash: s.dash,
        }))}
      />
    ) : null;

  // A bar's x is its category axis and its y its values, whichever way it
  // runs; each title sits by the axis it names.
  const xTitle = chart.x?.title ?? null;
  const yTitle = pin.title ?? null;
  const [sideTitle, baseTitle] = horizontal
    ? [xTitle, yTitle]
    : [yTitle, xTitle];
  // A line's value axis fits its data, so it may start well above zero. Say
  // where, beside the axis title, so a small difference is not read as a big one.
  const startsAt =
    line && valueAxis && valueAxis.domain[0] > 0
      ? `axis starts at ${tick(valueAxis.domain[0])}`
      : null;
  const axisTitle = horizontal ? null : sideTitle;
  const span =
    zoom &&
    `${chart.x?.title ?? chart.x?.field ?? ""} ${xLabel(data[from].x)}–${xLabel(data[to].x)}`.trim();

  return (
    <div className="flex flex-col gap-2">
      {(legend || sideTitle || startsAt || zoomable) && (
        // As tall as the zoom buttons, so the plot stays put when more show.
        <div
          className={
            zoomable
              ? "flex min-h-6 flex-wrap items-end justify-between gap-x-3 gap-y-1"
              : "flex items-end justify-between gap-3"
          }
        >
          {horizontal ? (
            sideTitle ? (
              <p className="shrink-0 text-2xs text-text-tertiary">
                {sideTitle}
              </p>
            ) : (
              <span />
            )
          ) : axisTitle || startsAt ? (
            <p className="flex min-w-0 gap-1 text-2xs text-text-tertiary">
              {axisTitle && <span>{axisTitle}</span>}
              {axisTitle && startsAt && <span aria-hidden>·</span>}
              {startsAt && (
                <span
                  className={axisTitle ? undefined : "first-letter:uppercase"}
                >
                  {startsAt}
                </span>
              )}
            </p>
          ) : (
            <span />
          )}
          <div className="flex min-w-0 flex-wrap items-center justify-end gap-x-3 gap-y-1">
            {legend}
            {zoomable && (
              <span className="flex shrink-0 items-center gap-1 text-2xs text-text-secondary">
                {span && (
                  <span aria-live="polite" className="mr-1">
                    Zoomed to {span}
                  </span>
                )}
                <ZoomButton
                  label="Zoom in"
                  icon={ZoomIn}
                  disabled={to - from <= ZOOM_MIN}
                  onClick={() => scaleView(0.5)}
                />
                {zoom && (
                  <>
                    <ZoomButton
                      label="Zoom out"
                      icon={ZoomOut}
                      onClick={() => scaleView(2)}
                    />
                    <ZoomButton
                      label="Earlier"
                      icon={ChevronLeft}
                      disabled={from <= 0}
                      onClick={() => panView(-1)}
                    />
                    <ZoomButton
                      label="Later"
                      icon={ChevronRight}
                      disabled={to >= last}
                      onClick={() => panView(1)}
                    />
                    <Button
                      variant="outline"
                      size="sm"
                      className="h-6 gap-1 px-2 text-2xs"
                      onClick={() => setZoom(null)}
                    >
                      <RotateCcw className="size-3" aria-hidden />
                      Reset zoom
                    </Button>
                  </>
                )}
              </span>
            )}
          </div>
        </div>
      )}
      {/* The label and description are the chart's text alternative, and the
          table view lists every value. A figure, not an image, so the plot's
          keyboard reading of each point stays reachable inside it. */}
      <div
        role="figure"
        aria-label={`${label}. ${describe(chart, series, chosen, cut, panels)}`}
        data-testid="widget-chart"
      >
        {panels ? (
          <div
            className="grid grid-cols-1 gap-3 sm:[grid-template-columns:repeat(var(--per-row),minmax(0,1fr))]"
            style={{ "--per-row": chart.facet!.per_row } as CSSProperties}
          >
            {panels.map((panel, k) => (
              <div
                key={panel.key}
                className="min-w-0"
                data-testid="facet-panel"
              >
                <p className="truncate text-2xs font-medium text-text-secondary">
                  {panel.label}
                </p>
                {plot(
                  plots[k],
                  panel.series,
                  panelEnds[k],
                  `${label}, ${panel.label}`,
                )}
              </div>
            ))}
          </div>
        ) : (
          plot(plots[0], series, ends, label)
        )}
      </div>
      {baseTitle && (
        <p className="text-center text-2xs text-text-tertiary">{baseTitle}</p>
      )}
    </div>
  );
}
