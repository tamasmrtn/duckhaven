import type { EChartsCoreOption } from "echarts/core";
import { useMemo, useState, type CSSProperties } from "react";
import { NEUTRAL, resolve } from "@/components/charts/chartColors";
import { Legend } from "@/components/charts/ChartFrame";
import { Button } from "@/components/ui/button";
import { useIsDark } from "@/hooks/useIsDark";
import { useWidth } from "@/hooks/useWidth";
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
import { BrushButton } from "../charts/BrushButton";
import {
  cartesianOption,
  categoryLabel,
  markOf,
  type PlotGrid,
  type ValueAxis,
} from "../charts/options/cartesian";
import {
  references,
  valueAt,
  type Reference,
} from "../charts/options/overlays";
import { ZoomControls } from "../charts/ZoomControls";
import { colourOf, formatDate, matches, slotColour } from "../charts/style";
import { chartTheme } from "../charts/theme";
import { seriesTooltip } from "../charts/tooltip";
import {
  categoryValues,
  actionable,
  cellsOf,
  clickHint,
  isFaded,
  periodDates,
  summed,
  type Mark,
  type Selection,
} from "../crossFilter";
import { METRIC } from "../through";
import { formatValue, type ValueFormat } from "../format";
import { niceDomain, pinnedAxis, stepTicks } from "../scale";
import { TICK_GUTTER, textWidth } from "./textWidth";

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
const NOTHING = new Set<string>();
/** Room for the labels under a plot. */
const BELOW = 24;
/** The most of a plot's width the names at its lines' ends take. */
const ENDS_SHARE = 0.4;

/** `text` cut to `room` pixels, marked as cut. */
function clipped(text: string, room: number): string {
  if (textWidth(text) <= room) return text;
  let kept = text.length - 1;
  const short = () => `${text.slice(0, kept).trimEnd()}…`;
  while (kept > 1 && textWidth(short()) > room) kept -= 1;
  return short();
}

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
 * value; where marks are filled, from zero, to the top of a stack when
 * stacked. `include` holds the values of reference lines, which would
 * otherwise sit outside the plot.
 */
function fitted(
  data: Datum[],
  series: ChartSeries[],
  {
    clock = false,
    zero = false,
    stacked = false,
    include = [] as number[],
  } = {},
) {
  let lo = zero ? 0 : Infinity;
  let hi = zero ? 0 : -Infinity;
  for (const d of data) {
    let up = 0;
    let down = 0;
    for (const s of series) {
      const v = valueAt(d, s.key);
      if (v === null) continue;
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
  for (const v of include) {
    lo = Math.min(lo, v);
    hi = Math.max(hi, v);
  }
  return lo <= hi ? niceDomain(lo, hi, { clock }) : null;
}

function describe(
  chart: ChartSpec,
  series: ChartSeries[],
  chosen: string[],
  partial: string[],
  panels: Panel[] | null,
  lines: Reference[],
): string {
  const measures =
    (!chart.y2_axis && chart.y_axis?.title) ||
    [...new Set(chart.y.map((m) => m.label))].join(" and ");
  const by =
    chart.x?.title ??
    (chart.x?.kind === "time" && chart.x.grain
      ? chart.x.grain
      : (chart.x?.field ?? ""));
  const mark = chart.type === "bar" ? "bar" : chart.type;
  const split =
    chart.series && series.length > 1
      ? `, one ${mark} per ${chart.series.field}: ${[...new Set(series.map((s) => s.label))].join(", ")}`
      : "";
  const shares = chart.percent ? ", as shares of each " + by : "";
  const faceted = panels
    ? ` In ${panels.length} panels, one per ${chart.facet!.field}: ${panels.map((p) => p.label).join(", ")}.`
    : "";
  const marked =
    chosen.length === 0
      ? ""
      : ` ${listed(chosen)} ${chosen.length === 1 ? "is" : "are"} selected.`;
  const cut =
    partial.length === 0
      ? ""
      : ` The window holds only part of ${partial.join(" and ")}.`;
  const article = chart.type === "area" ? "An" : "A";
  const drawn = lines.map((line) => line.text);
  const referred =
    drawn.length === 0 ? "" : ` Reference lines: ${drawn.join(", ")}.`;
  const noted = (chart.annotations ?? []).map((n) => `${n.label} at ${n.x}`);
  const notes = noted.length === 0 ? "" : ` Notes: ${noted.join(", ")}.`;
  return `${article} ${chart.type} chart of ${measures} by ${by}${split}${shares}.${faceted}${referred}${notes}${marked}${cut}`;
}

/**
 * A line, area, bar or combo widget, drawn from the chart spec the server sent
 * with its rows. The server decided the encoding (axes, series, stacking,
 * orientation and each series' colour slot); this draws it, with what the file
 * says about colour, overlays, the legend and the tooltip.
 *
 * The chart is a picture with a text alternative, and the arrow keys read it
 * point by point. Every value it shows is also in the widget's table view, so
 * nothing depends on hovering. A period the window holds only in part is drawn
 * dashed, with a hollow point, as its value is not comparable with the whole
 * periods beside it.
 *
 * With a `selection`, a click on a mark filters the rest of the dashboard by
 * what it stands for: its x value, and its series or panel where one mark was
 * clicked. A click on the only chosen mark clears the filter, and a Ctrl or
 * Cmd click adds a mark to the chosen ones, or takes it out. Enter does the
 * same for the point the arrow keys are on.
 *
 * A long line or area zooms: drag across it, or use the buttons, Ctrl or Cmd with the
 * wheel, or a pinch; zoomed, a drag pans. The legend hides and shows series.
 * Both are the reader's own and stay out of the address.
 */
export function ChartWidget({
  event,
  label,
  selection,
  onPeriod,
}: {
  event: RunWidget;
  label: string;
  selection?: Selection;
  /** Sets the time range this widget reads, from a drag over time. */
  onPeriod?: (dates: string) => void;
}) {
  const dark = useIsDark();
  const chart = event.chart!;
  const rows = event.rows!;
  const bar = chart.type === "bar";
  // A line or an area joins its points along x.
  const line = chart.type === "line" || chart.type === "area";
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
  const zoomable =
    data.length > 2 &&
    (chart.zoom ??
      (!bar && data.length > ZOOM_POINTS && chart.x?.kind !== "category"));
  const [zoom, setZoom] = useState<Zoom | null>(null);
  const [zoomed, setZoomed] = useState(data);
  if (zoomed !== data) {
    setZoomed(data);
    setZoom(null);
  }
  const last = Math.max(0, data.length - 1);
  // A combo's numbers sit in bands like categories.
  const numeric = chart.type !== "combo" && chart.x?.kind === "number";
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

  // The series whose legend entry is off: those the file starts hidden, then
  // as the reader leaves them.
  const startHidden = (chart.legend?.hidden ?? []).join("\u0000");
  const initially = () => {
    const names = new Set(chart.legend?.hidden ?? []);
    return new Set(
      series
        .filter(
          (s) =>
            names.has(s.label) || (!chart.series && names.has(s.measure.field)),
        )
        .map((s) => s.label),
    );
  };
  const [hidden, setHidden] = useState<Set<string>>(initially);
  const [hiddenFrom, setHiddenFrom] = useState(startHidden);
  if (hiddenFrom !== startHidden) {
    setHiddenFrom(startHidden);
    setHidden(initially());
  }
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
  const xField = chart.x?.field ?? "";
  const splitField = chart.series?.field;
  const facetField = chart.facet?.field;
  const chosen = selection?.chosen[xField] ?? NOTHING;
  const splitCells = useMemo(
    () => cellsOf(splitField, rows.columns, rows.data),
    [splitField, rows],
  );
  const facetCells = useMemo(
    () => cellsOf(facetField, rows.columns, rows.data),
    [facetField, rows],
  );
  /** What a series stands for, beside its x. */
  const standsFor = (s: ChartSeries): Mark => {
    const mark: Mark = {};
    // A faceted series is keyed `f<panel>s<series>`.
    const panel = /^f(\d+)s/.exec(s.key)?.[1];
    if (facetField && panel !== undefined) {
      const key = chart.facet!.keys[Number(panel)];
      mark[facetField] = facetCells.get(key) ?? null;
    }
    if (splitField) mark[splitField] = splitCells.get(s.label) ?? null;
    return mark;
  };
  /** A click's mark: the x value, and the series clicked, or else the panel. */
  const markAt = (d: Datum, own: ChartSeries[], clicked?: string): Mark => {
    const hit = own.find((s) => s.key === clicked);
    const panel = panels ? own[0] : undefined;
    const mark = hit ? standsFor(hit) : panel ? standsFor(panel) : {};
    if (!hit && splitField) delete mark[splitField];
    // Which metric's mark it is, for the records behind it.
    if (hit && chart.y.length > 1) mark[METRIC] = hit.measure.field;
    if (xField) mark[xField] = d.x === "" ? null : (cells.get(d.x) ?? d.x);
    if (chart.top?.other) {
      for (const [column, value] of Object.entries(mark)) {
        // The rest summed into one holds no row, and is not a missing value.
        if (summed(value)) delete mark[column];
      }
    }
    return mark;
  };
  // Selecting by dragging: over time for a window, over categories for marks.
  const [brushing, setBrushing] = useState(false);
  const [brushed, setBrushed] = useState<[number, number] | null>(null);
  const [brushedOf, setBrushedOf] = useState(data);
  if (brushedOf !== data) {
    setBrushedOf(data);
    setBrushed(null);
  }
  const overTime = chart.x?.kind === "time";
  // A parameter that holds one value can take nothing a drag selects.
  const several = !!selection?.targets[xField]?.multiple;
  const canBrush = data.length > 1 && (overTime ? !!onPeriod : several);
  const brush = (own: ChartSeries[]) => (first: number, end: number) => {
    if (overTime) return setBrushed([first, end]);
    selection!.onPick(
      data.slice(first, end + 1).map((d) => markAt(d, own)),
      false,
    );
  };
  const unchosen = new Set(
    series
      .filter((s) => isFaded(selection?.chosen, standsFor(s)))
      .map((s) => s.key),
  );
  const selected = [
    ...new Set(
      [xField, splitField, facetField].flatMap((field) => [
        ...(selection?.chosen[field ?? ""] ?? []),
      ]),
    ),
  ];
  const colors = useMemo(
    () =>
      new Map(
        series.map((s) => [
          s.key,
          s.color
            ? colourOf(s.color, dark)
            : slotColour(s.slot, chart.palette, dark),
        ]),
      ),
    [series, chart.palette, dark],
  );
  // The row behind each point, for a rule's column and the tooltip's extras.
  const rowAt = useMemo(() => {
    const at = (name?: string) =>
      rows.columns.findIndex((c) => c.name === name);
    const [facet, split, x] = [
      at(chart.facet?.field),
      at(chart.series?.field),
      at(chart.x?.field),
    ];
    const text = (cell: Cell | undefined) =>
      cell === null || cell === undefined ? "" : String(cell);
    const found = new Map<string, Cell[]>();
    for (const row of rows.data) {
      found.set(
        JSON.stringify([text(row[facet]), text(row[split]), text(row[x])]),
        row,
      );
    }
    return (s: ChartSeries, d: Datum) => {
      // A faceted series is keyed `f<panel>s<series>`.
      const panel = /^f(\d+)s/.exec(s.key)?.[1];
      return found.get(
        JSON.stringify([
          panel === undefined ? "" : chart.facet!.keys[Number(panel)],
          chart.series && s.label !== "(none)" ? s.label : "",
          d.x,
        ]),
      );
    };
  }, [chart, rows]);
  const columnAt = (name: string) =>
    rows.columns.findIndex((c) => c.name === name);
  /** A rule's colour for this point, else the colour named for its category. */
  const pointColor = (s: ChartSeries, d: Datum): string | null => {
    for (const rule of chart.color_rules ?? []) {
      const at = columnAt(rule.when.column);
      const cell =
        rule.when.column === s.measure.field
          ? valueAt(d, s.key)
          : at < 0
            ? null
            : (rowAt(s, d)?.[at] ?? null);
      if (matches(rule.when, cell)) return colourOf(rule.color, dark);
    }
    const own = chart.points?.[d.x]?.color;
    return own ? colourOf(own, dark) : null;
  };

  // Every line named at its end takes the legend's place, and the plot grows
  // until the names fit a line apart. A facet panel names its own lines.
  const shown = data.slice(from, to + 1);
  const endsOf = (own: ChartSeries[]): End[] | null => {
    // A stacked area's lines sit above their values, so they take the legend.
    if (
      !line ||
      chart.stack ||
      chart.y_axis?.scale === "log" ||
      own.length === 0 ||
      !own.every((s) => s.endLabel !== null)
    ) {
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
  const allEnds = panels ? null : endsOf(series);
  const allPanelEnds = panels?.map((p) => endsOf(p.series)) ?? [];
  const named = [...(allEnds ?? []), ...allPanelEnds.flatMap((e) => e ?? [])];
  const labelled = named.length > 0;
  const tallest = Math.max(
    allEnds?.length ?? 0,
    ...allPanelEnds.map((e) => e?.length ?? 0),
  );
  // One plot's width: the chart's, or a facet panel's.
  const [measure, plotWidth] = useWidth();
  const base = chart.height ?? (panels ? PANEL_HEIGHT : CHART_HEIGHT);
  const wantedWidth = labelled
    ? Math.max(0, ...named.map((e) => textWidth(e.text))) + LEADER + 6
    : 0;
  // In a narrow card the names are cut short, so they stay on it beside a plot.
  const labelWidth =
    plotWidth > 0
      ? Math.min(wantedWidth, Math.floor(plotWidth * ENDS_SHARE))
      : wantedWidth;
  const fitting = (own: End[] | null) =>
    own?.map((e) => {
      const text = clipped(e.text, labelWidth - LEADER - 6);
      return text === e.text ? e : { ...e, text, name: e.text };
    }) ?? null;
  const ends = fitting(allEnds);
  const panelEnds = allPanelEnds.map(fitting);

  const log = chart.y_axis?.scale === "log";
  const refs = references(chart, shown, seen);
  /** One value axis: its range, ticks, labels and width. */
  const axisFor = (side: "left" | "right") => {
    const own = series.filter((s) => (s.measure.axis ?? "left") === side);
    const drawn = seen.filter((s) => (s.measure.axis ?? "left") === side);
    const format = chart.percent
      ? { format: "percent" as const }
      : sharedFormat(own);
    const extreme = chart.percent
      ? 1
      : data.reduce(
          (most, d) =>
            own.reduce((held, s) => {
              const v = valueAt(d, s.key);
              return v !== null && Math.abs(v) > Math.abs(held) ? v : held;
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
    // zero would be flat lines. A bar's length and an area's fill are their
    // values, so those keep zero. Wait times read as a clock step in seconds
    // and minutes, never 25 s.
    const clock = format.format === "duration" && format.style === "clock";
    const lines = refs.flatMap((r) =>
      r.axis === (side === "right" ? "y2" : "y") && typeof r.value === "number"
        ? [r.value]
        : [],
    );
    const fit = chart.percent
      ? { domain: [0, 1] as [number, number], step: 0.25 }
      : fitted(shown, drawn, {
          clock,
          zero: own.some((s) => markOf(chart, s) !== "line"),
          stacked: chart.stack,
          include: lines,
        });
    // The file may pin an end or the step. A pinned end cuts off what lies
    // past it; the run says how many values that is.
    const pin = (side === "right" ? chart.y2_axis : chart.y_axis) ?? {};
    const pinned =
      pin.min != null || pin.max != null || pin.tick_interval != null;
    const axis: ValueAxis | null = !fit
      ? null
      : pinned
        ? pinnedAxis(fit, pin, clock)
        : { domain: fit.domain, ticks: stepTicks(fit.domain, fit.step) };
    const width = Math.min(
      80,
      Math.max(
        32,
        // A log axis runs to the next power of ten.
        ...(log
          ? [10 ** Math.ceil(Math.log10(Math.max(1, Math.abs(extreme))))]
          : (axis?.ticks ?? [extreme])
        ).map((v) => textWidth(tick(v)) + TICK_GUTTER),
      ),
    );
    return { axis, tick, width, pin, pinned, format };
  };
  const left = axisFor("left");
  const right = series.some((s) => s.measure.axis === "right")
    ? axisFor("right")
    : null;
  const valueAxis = left.axis;
  const valueWidth = left.width;
  const pin = left.pin;
  const tick = left.tick;
  const labels = chart.labels?.show ?? false;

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

  const horizontal = bar && chart.orientation === "horizontal";
  // A single series of a few bars carries each value at its tip, so the value
  // axis has nothing left to say and is dropped, unless the file pins it or
  // says what the bars carry.
  const labelledBars =
    bar &&
    chart.labels == null &&
    !chart.percent &&
    !log &&
    series.length === 1 &&
    data.length <= LABELLED_BARS &&
    !left.pinned;
  const totals = bar && chart.stack && !chart.percent && !!chart.labels?.totals;
  /** A measure as a label writes it: short, to sit on its mark. */
  const worth = (s: ChartSeries, d: Datum) =>
    formatValue(d[s.key] ?? null, s.measure, { compact: true, trim: true });
  /** A value's share: of its x where series split it, else of the whole series. */
  const share = (s: ChartSeries, d: Datum) => {
    const v = valueAt(d, s.key);
    const whole =
      seen.length > 1
        ? seen.reduce((sum, one) => sum + Math.abs(valueAt(d, one.key) ?? 0), 0)
        : data.reduce(
            (sum, one) => sum + Math.abs(valueAt(one, s.key) ?? 0),
            0,
          );
    return v === null || whole === 0
      ? null
      : formatValue(v / whole, { format: "percent" });
  };
  const written = (s: ChartSeries, d: Datum) => {
    // Bars labelled of their own accord read as the axis they replace.
    if (!chart.labels) return tick(valueAt(d, s.key));
    if (chart.labels.content === "name") return s.label;
    if (chart.labels.content === "percent") return share(s, d) ?? "";
    return valueAt(d, s.key) === null ? "" : worth(s, d);
  };
  const stackTotal = (d: Datum) =>
    formatValue(
      seen.reduce((sum, s) => sum + (valueAt(d, s.key) ?? 0), 0),
      left.format,
      { compact: true, trim: true },
    );
  const rotate = chart.x?.rotate ?? 0;
  /** A position as its axis names it. */
  const along = (x: string) =>
    chart.x?.kind !== "time"
      ? categoryLabel(x)
      : chart.x.date_format
        ? formatDate(x, chart.x.date_format)
        : formatPeriod(x, grain);
  const widestCategory = Math.max(
    0,
    ...data.map((d) => textWidth(numeric ? d.x : along(d.x))),
  );
  const turned = (Math.abs(rotate) * Math.PI) / 180;
  const categoryWidth = Math.min(
    120,
    Math.max(32, widestCategory + TICK_GUTTER),
  );
  // Turned labels reach further down, and the first of them further left.
  const below =
    BELOW + Math.round(Math.min(100, widestCategory * Math.sin(turned)));
  const reach =
    rotate > 0
      ? Math.min(100, Math.round(widestCategory * Math.cos(turned)))
      : 0;
  // The last label of a line sits centred on the plot's right edge.
  const lastLabel =
    line && !numeric && !rotate && data[to] ? along(data[to].x) : "";
  const overhang = Math.ceil(textWidth(lastLabel) / 2) + 2;
  // Room over the plot for point labels, and for the names of upright lines.
  const upright =
    !!chart.annotations?.length ||
    refs.some((r) => (r.axis === "x") !== horizontal);
  const headroom = labels || totals || upright ? 18 : 8;
  const grid: PlotGrid = line
    ? {
        left: Math.max(valueWidth, reach),
        right: Math.max(12, overhang) + labelWidth,
        top: headroom,
        bottom: below,
      }
    : horizontal
      ? {
          left: categoryWidth,
          right:
            labelledBars || labels || totals ? Math.max(48, valueWidth) : 12,
          top: upright ? 18 : 8,
          bottom: labelledBars && !upright ? 8 : BELOW,
        }
      : {
          left: Math.max(labelledBars ? 8 : valueWidth, reach),
          right: right ? right.width : 12,
          top: labelledBars ? 18 : headroom,
          bottom: below,
        };
  const height =
    (labelled ? Math.max(base, 12 * (tallest - 1) + 48) : base) +
    (below - BELOW);

  // A number names what it counts: Week 44, not 44.
  const title = (x: string) => {
    const name =
      numeric && chart.x?.title ? `${chart.x.title} ${xLabel(x)}` : xLabel(x);
    return partial.has(x) ? `${name} (partial)` : name;
  };
  const hint = (d: Datum) => {
    const click = clickHint(selection, { [xField]: d.x === "" ? null : d.x });
    if (click) return click;
    if (!zoomable) return undefined;
    return zoom
      ? "Drag to pan; double-click to show it all"
      : "Drag across the chart to zoom";
  };

  const context = resolve(NEUTRAL, dark);
  /** The tooltip over one point: every series there, or the one pointed at. */
  const tooltip = (own: ChartSeries[]) => (d: Datum, only?: string) => {
    const listed = only ? own.filter((s) => s.key === only) : own;
    const extras = chart.tooltip?.columns ?? [];
    return seriesTooltip({
      datum: d,
      series: listed,
      colors: listed.map((s) => colors.get(s.key)!),
      title: title(d.x),
      hint: hint(d),
      marks,
      stacked: chart.tooltip?.sort ? chart.tooltip.sort === "value" : line,
      share: chart.percent ? (s) => share(s, d) : undefined,
      extra: (s) =>
        extras.flatMap((name) => {
          const at = columnAt(name);
          if (at < 0) return [];
          const column = rows.columns[at];
          return [
            {
              name: column.label ?? name,
              value: formatValue(rowAt(s, d)?.[at] ?? null, column),
            },
          ];
        }),
    });
  };
  // The options are built again only when what they draw changes: a new
  // option redraws the chart, which would drop the tooltip under the pointer.
  // The selection is a new object on every run event, so it counts by value.
  const chosenText = selected.join("\u0000");
  const selectable =
    !!selection &&
    actionable(selection, {
      [xField]: "x",
      [splitField ?? ""]: "x",
      [facetField ?? ""]: "x",
    });
  const zoomedIn = !!zoom;
  const plots = useMemo(
    () => {
      const build = (own: ChartSeries[], others: ChartSeries[]) => {
        const visibleOwn = own.filter((s) => !hidden.has(s.label));
        return cartesianOption({
          chart,
          theme: chartTheme(dark),
          right: right && { axis: right.axis, tick: right.tick },
          text: written,
          total: totals ? stackTotal : null,
          pointColor,
          references: refs,
          overlayColor: (chosenColour) =>
            chosenColour
              ? colourOf(chosenColour, dark)
              : chartTheme(dark).textTertiary,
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
          unchosen,
          pointed,
          faded,
          tooltip: tooltip(visibleOwn),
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
      key={`${chart.type}-${chart.x?.kind}-${horizontal}-${!!right}`}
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
      onBrush={brushing && canBrush ? brush(own) : undefined}
      onPick={
        selectable
          ? (d, add, clicked) =>
              selection!.onPick([markAt(d, own, clicked)], add)
          : undefined
      }
      onAsk={(d, clicked) => selection?.onAsk(markAt(d, own, clicked))}
      read={read(own)}
    />
  );

  const legendAt = chart.legend?.position ?? "top";
  // A series turned off keeps its entry, even as the only one left: it is the
  // way to turn it back on.
  const legend =
    (keyed.length > 1 || keyed.some((s) => hidden.has(s.label))) &&
    !labelled &&
    (chart.legend?.show ?? true) ? (
      <Legend
        mark={chart.type === "line" ? "line" : "square"}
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
  const rightTitle = right?.pin.title ?? null;
  const [sideTitle, baseTitle] = horizontal
    ? [xTitle, yTitle]
    : [yTitle, xTitle];
  // A line's value axis fits its data, so it may start well above zero. Say
  // where, beside the axis title, so a small difference is not read as a big one.
  const startsAt =
    line && !log && valueAxis && valueAxis.domain[0] > 0
      ? `axis starts at ${tick(valueAxis.domain[0])}`
      : null;
  const axisTitle = horizontal ? null : sideTitle;
  const span =
    zoom &&
    `${chart.x?.title ?? chart.x?.field ?? ""} ${xLabel(data[from].x)}–${xLabel(data[to].x)}`.trim();

  return (
    <div className="flex flex-col gap-2">
      {((legend && legendAt === "top") ||
        sideTitle ||
        rightTitle ||
        startsAt ||
        zoomable ||
        canBrush) && (
        // As tall as the zoom buttons, so the plot stays put when more show.
        <div
          className={
            zoomable || canBrush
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
          <div className="ml-auto flex max-w-full min-w-0 flex-wrap items-center justify-end gap-x-3 gap-y-1">
            {legendAt === "top" && legend}
            {rightTitle && (
              <span className="text-2xs text-text-tertiary">
                Right axis: {rightTitle}
              </span>
            )}
            {canBrush && (
              <BrushButton
                on={brushing}
                onToggle={() => {
                  setBrushing((on) => !on);
                  setBrushed(null);
                }}
              />
            )}
            {zoomable && (
              <ZoomControls
                name={label}
                range={span || null}
                finest={to - from <= ZOOM_MIN}
                first={from <= 0}
                last={to >= last}
                onIn={() => scaleView(0.5)}
                onOut={() => scaleView(2)}
                onEarlier={() => panView(-1)}
                onLater={() => panView(1)}
                onReset={() => setZoom(null)}
              />
            )}
          </div>
        </div>
      )}
      {brushed && onPeriod && data[brushed[1]] && (
        <div
          role="group"
          aria-label="Selected period"
          className="flex flex-wrap items-center gap-1 text-2xs text-text-secondary"
        >
          <span className="mr-1">
            {xLabel(data[brushed[0]].x)}
            {brushed[1] > brushed[0] && `–${xLabel(data[brushed[1]].x)}`}
          </span>
          {zoomable && brushed[1] - brushed[0] >= ZOOM_MIN && (
            <Button
              variant="outline"
              size="sm"
              className="h-6 px-2 text-2xs"
              onClick={() => {
                setView(brushed);
                setBrushed(null);
              }}
            >
              Zoom here
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            className="h-6 px-2 text-2xs"
            onClick={() => {
              const dates = periodDates(
                data[brushed[0]].x,
                data[brushed[1]].x,
                grain,
              );
              if (dates) onPeriod(dates);
              setBrushed(null);
            }}
          >
            Filter to this period
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-2xs"
            onClick={() => setBrushed(null)}
          >
            Cancel
          </Button>
        </div>
      )}
      {/* The label and description are the chart's text alternative, and the
          table view lists every value. A figure, not an image, so the plot's
          keyboard reading of each point stays reachable inside it. */}
      <div
        className={
          legend && legendAt === "right"
            ? "flex flex-col gap-2 sm:flex-row sm:items-start"
            : undefined
        }
      >
        <div
          ref={panels ? undefined : measure}
          role="figure"
          aria-label={`${label}. ${describe(chart, series, selected, cut, panels, refs)}`}
          data-testid="widget-chart"
          className="min-w-0 flex-1"
        >
          {panels ? (
            <div
              className="grid grid-cols-1 gap-3 sm:[grid-template-columns:repeat(var(--per-row),minmax(0,1fr))]"
              style={{ "--per-row": chart.facet!.per_row } as CSSProperties}
            >
              {panels.map((panel, k) => (
                <div
                  key={panel.key}
                  ref={k === 0 ? measure : undefined}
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
        {legendAt === "right" && legend && (
          <div className="shrink-0 sm:w-40">{legend}</div>
        )}
      </div>
      {baseTitle && (
        <p className="text-center text-2xs text-text-tertiary">{baseTitle}</p>
      )}
      {legendAt === "bottom" && legend}
    </div>
  );
}
