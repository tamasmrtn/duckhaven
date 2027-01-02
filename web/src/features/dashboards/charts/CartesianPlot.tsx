import type { EChartsCoreOption } from "echarts/core";
import { useRef, useState, type KeyboardEvent } from "react";
import { legible } from "@/components/charts/chartColors";
import {
  release,
  selection as dragged,
  useZoom,
} from "@/components/charts/useZoom";
import { cn } from "@/utils";
import type { Datum } from "../chartData";
import { placeLabels } from "../widgets/endLabels";
import { isMenuKey } from "./keys";
import { BrushLayer } from "./BrushLayer";
import {
  EChart,
  type ChartInstance,
  type Item,
  type PointerAt,
} from "./EChart";
import type { PlotGrid } from "./options/cartesian";

/** Pixels between two end labels, one 11px line of text apart. */
const LABEL_GAP = 12;
/**
 * How far right of the plot a leader runs before its label: wide enough that
 * leaders fanning out from lines ending close together can each be followed.
 */
export const LEADER = 16;
/** A zoom spans at least this many steps between points, three points. */
const ZOOM_MIN = 2;

/** A line's name at its last value, `y`. */
export interface End {
  key: string;
  y: number;
  text: string;
  /** The whole name, where `text` is cut short to fit. */
  name?: string;
  color: string;
}

const GRID = { gridIndex: 0 };

/** The index of the point nearest a pixel along the position axis. */
function indexAt(
  chart: ChartInstance,
  at: PointerAt,
  data: Datum[],
  numeric: boolean,
  horizontal: boolean,
): number | null {
  const found = chart.convertFromPixel(GRID, [at.offsetX, at.offsetY]);
  const raw = found?.[horizontal ? 1 : 0];
  if (raw === undefined || !Number.isFinite(raw) || data.length === 0) {
    return null;
  }
  if (!numeric) {
    return Math.min(data.length - 1, Math.max(0, Math.round(raw)));
  }
  return data.reduce(
    (best, d, i) =>
      Math.abs(d.xn! - raw) < Math.abs(data[best].xn! - raw) ? i : best,
    0,
  );
}

/**
 * What a zoomed chart shows: the points nearest its ends, and where the
 * position axis ends. A wheel or a pan stops between points, and keeping that
 * as it is lets a pan move by less than a point.
 */
export interface Zoom {
  view: [number, number];
  window: [number, number];
}

/** The zoom a wheel, pinch or drag has left the chart at. */
function zoomOf(
  chart: ChartInstance,
  data: Datum[],
  numeric: boolean,
): Zoom | null {
  const zoom = (
    chart.getOption() as {
      dataZoom?: { startValue?: number; endValue?: number }[];
    }
  ).dataZoom?.[0];
  if (zoom?.startValue === undefined || zoom.endValue === undefined) {
    return null;
  }
  const window: [number, number] = [zoom.startValue, zoom.endValue];
  const nearest = (value: number) =>
    numeric
      ? data.reduce(
          (best, d, i) =>
            Math.abs(d.xn! - value) < Math.abs(data[best].xn! - value)
              ? i
              : best,
          0,
        )
      : Math.round(value);
  return { view: [nearest(window[0]), nearest(window[1])], window };
}

/**
 * Each line's name at its last value, in the margin right of the plot, nudged
 * apart so none overlap. A short leader joins each to its line's level, and
 * the name takes its line's colour, deepened where it would not read.
 * Pointing at a name picks its line out of the rest.
 */
function EndLabels({
  items,
  domain,
  grid,
  height,
  dark,
  onPoint,
}: {
  items: End[];
  domain: [number, number];
  grid: PlotGrid;
  height: number;
  dark: boolean;
  onPoint: (key: string | null) => void;
}) {
  const [lo, hi] = domain;
  const bottom = height - grid.bottom;
  const wanted = items.map((item) =>
    hi > lo
      ? grid.top + ((hi - item.y) / (hi - lo)) * (bottom - grid.top)
      : grid.top,
  );
  const placed = placeLabels(wanted, LABEL_GAP, [grid.top, bottom]);
  if (!placed) return null;
  return (
    <svg
      aria-hidden
      className="absolute top-0 right-0 overflow-visible"
      width={grid.right}
      height={height}
    >
      <g aria-hidden onMouseLeave={() => onPoint(null)}>
        {items.map((item, i) => (
          <g key={`${item.text}-${i}`} onMouseEnter={() => onPoint(item.key)}>
            {item.name && <title>{item.name}</title>}
            <polyline
              points={`0,${wanted[i]} 4,${wanted[i]} ${LEADER},${placed[i]}`}
              fill="none"
              stroke={item.color}
              strokeWidth={1}
            />
            <text
              x={LEADER + 3}
              y={placed[i]}
              dy="0.35em"
              fontSize={11}
              fill={legible(item.color, dark)}
            >
              {item.text}
            </text>
          </g>
        ))}
      </g>
    </svg>
  );
}

/**
 * One plot of a line or bar chart, with what a canvas cannot do on its own:
 * a drag that picks a stretch to zoom to, names at the ends of lines, and the
 * arrow keys reading one point after another.
 */
export function CartesianPlot({
  option,
  height,
  label,
  data,
  view,
  numeric,
  horizontal,
  zoomable,
  zoomed,
  onView,
  onZoomed,
  grid,
  domain,
  ends,
  dark,
  onPoint,
  onPick,
  onAsk,
  onBrush,
  read,
}: {
  option: EChartsCoreOption;
  height: number;
  label: string;
  data: Datum[];
  view: [number, number];
  numeric: boolean;
  horizontal: boolean;
  zoomable: boolean;
  zoomed: boolean;
  /** A stretch of points picked by a drag or a double-click. */
  onView: (view: [number, number]) => void;
  /** Where a wheel, pinch or pan has taken the chart. */
  onZoomed: (zoom: Zoom) => void;
  grid: PlotGrid;
  domain: [number, number] | null;
  ends: End[] | null;
  dark: boolean;
  onPoint: (key: string | null) => void;
  /**
   * A click on a point's band, or Enter on it, with the series whose own mark
   * was clicked where one was.
   */
  onPick?: (datum: Datum, toggle: boolean, series?: string) => void;
  /** Asks what to do with a point, from a right-click or the menu key. */
  onAsk?: (datum: Datum, series?: string) => void;
  /** Set while selecting: takes the first and last point a drag covers. */
  onBrush?: (from: number, to: number) => void;
  /** A point as words, for the arrow keys. */
  read: (datum: Datum) => string;
}) {
  const chart = useRef<ChartInstance | null>(null);
  const [drawn, setDrawn] = useState(false);
  const quieted = useRef(false);
  const [drag, dispatch] = useZoom();
  // Where a drag began and is now, in pixels, to shade between.
  const [shade, setShade] = useState<[number, number] | null>(null);
  const [active, setActive] = useState<number | null>(null);
  // The series of the mark this click landed on, where it landed on one.
  const hit = useRef<string | undefined>(undefined);
  const shownActive =
    active === null || active < view[0] || active > view[1] ? null : active;

  const pixelOf = (i: number) =>
    chart.current?.convertToPixel(
      horizontal ? { yAxisIndex: 0 } : { xAxisIndex: 0 },
      numeric ? data[i].xn! : i,
    ) as number | undefined;

  // The tooltip stands aside during a drag, so it does not cover the stretch.
  const quiet = (on: boolean) => {
    quieted.current = on;
    chart.current?.setOption({ tooltip: { showContent: !on } });
    if (on) chart.current?.dispatchAction({ type: "hideTip" });
  };
  const end = () => {
    if (quieted.current) quiet(false);
    dispatch({ type: "cancel" });
    setShade(null);
  };
  const events = {
    onItem: (_: number, item: Item) => {
      // A partial period and a mark on a line are pieces of its series.
      hit.current = item.seriesId?.replace(
        /(Partial|Cut|Rules|Marks|Chosen)$/,
        "",
      );
    },
    onDown: (at: PointerAt, instance: ChartInstance) => {
      // A finger dragging across the chart scrolls the page instead.
      if (!zoomable || zoomed || at.touch) return;
      const i = indexAt(instance, at, data, numeric, horizontal);
      if (i !== null) dispatch({ type: "down", at: i });
    },
    onMove: (at: PointerAt, instance: ChartInstance) => {
      if (drag.anchor === null) return;
      const i = indexAt(instance, at, data, numeric, horizontal);
      if (i === null) return;
      dispatch({ type: "move", at: i });
      // Once: each call draws the whole chart again.
      if (i !== drag.anchor && !quieted.current) quiet(true);
      const [from, to] = [pixelOf(drag.anchor), pixelOf(i)];
      if (from !== undefined && to !== undefined) {
        setShade([Math.min(from, to), Math.max(from, to)]);
      }
    },
    onUp: () => {
      const outcome = release(drag, null, ZOOM_MIN);
      end();
      if (outcome.kind === "zoom") onView([outcome.from, outcome.to]);
    },
    onLeave: () => {
      end();
      onPoint(null);
    },
    onClick: onPick
      ? (at: PointerAt, instance: ChartInstance) => {
          // ECharts names the mark's series in an event of its own, raised
          // after this one: forget the last, and read it once both have run.
          hit.current = undefined;
          if (!instance.containPixel(GRID, [at.offsetX, at.offsetY])) return;
          const i = indexAt(instance, at, data, numeric, horizontal);
          if (i === null) return;
          queueMicrotask(() => {
            if (at.menu) onAsk?.(data[i], hit.current);
            else onPick(data[i], at.toggle, hit.current);
          });
        }
      : undefined,
    onZoom: (instance: ChartInstance) => {
      const next = zoomOf(instance, data, numeric);
      if (next) onZoomed(next);
    },
  };

  // A thinned line has no tooltip for a point it left out, so while the keys
  // read one, every point is drawn.
  const thin = (on: boolean) => {
    const lines = (option.series as { id: string; sampling?: string }[]).filter(
      (s) => s.sampling,
    );
    if (lines.length === 0) return;
    chart.current?.setOption({
      series: lines.map(({ id, sampling }) => ({
        id,
        sampling: on ? sampling : false,
      })),
    });
  };

  const show = (i: number | null) => {
    setActive(i);
    const instance = chart.current;
    if (!instance) return;
    thin(i === null);
    if (i === null) {
      instance.dispatchAction({ type: "hideTip" });
      return;
    }
    const along = pixelOf(i);
    instance.dispatchAction({
      type: "showTip",
      x: horizontal ? instance.getWidth() / 2 : along,
      y: horizontal ? along : height / 2,
    });
  };
  const onKeyDown = (e: KeyboardEvent) => {
    const step = {
      ArrowRight: 1,
      ArrowDown: 1,
      ArrowLeft: -1,
      ArrowUp: -1,
    }[e.key];
    let next: number | null;
    if (step !== undefined) {
      next =
        shownActive === null
          ? step > 0
            ? view[0]
            : view[1]
          : Math.min(view[1], Math.max(view[0], shownActive + step));
    } else if (e.key === "Home") next = view[0];
    else if (e.key === "End") next = view[1];
    else if (e.key === "Escape") next = null;
    else if ((e.key === "Enter" || e.key === " " || isMenuKey(e)) && onPick) {
      if (shownActive !== null) {
        e.preventDefault();
        if (isMenuKey(e)) onAsk?.(data[shownActive]);
        else onPick(data[shownActive], e.ctrlKey || e.metaKey);
      }
      return;
    } else return;
    e.preventDefault();
    show(next);
  };

  return (
    <div
      className={cn(
        "focus-visible:ring-ring relative rounded-sm focus-visible:ring-2 focus-visible:outline-none",
        zoomable && !zoomed && "cursor-crosshair select-none",
      )}
      style={{ height }}
      tabIndex={0}
      // An application, so a screen reader passes the arrow keys on.
      role="application"
      aria-roledescription="chart"
      aria-label={`${label}: arrow keys read each point`}
      data-reading={shownActive !== null || undefined}
      onKeyDown={onKeyDown}
      onBlur={() => show(null)}
      // Where a right-click asks about a mark, the browser's own menu stays shut.
      onContextMenu={onPick ? (e) => e.preventDefault() : undefined}
      onDoubleClick={zoomed ? () => onView([0, data.length - 1]) : undefined}
    >
      <EChart
        option={option}
        events={events}
        onReady={(instance) => {
          chart.current = instance;
          setDrawn(!!instance);
        }}
      />
      {onBrush && (
        <BrushLayer
          along={horizontal ? "y" : "x"}
          onBrush={(rect) => {
            const instance = chart.current;
            if (!instance) return;
            const ends = [
              [rect.left, rect.top],
              [rect.right, rect.bottom],
            ].map(([offsetX, offsetY]) =>
              indexAt(
                instance,
                { offsetX, offsetY, toggle: false, touch: false },
                data,
                numeric,
                horizontal,
              ),
            );
            const [a, b] = ends;
            if (a === null || b === null) return;
            onBrush(Math.min(a, b), Math.max(a, b));
          }}
        />
      )}
      {shade && dragged(drag) && (
        <div
          aria-hidden
          data-testid="zoom-shade"
          className={cn(
            "pointer-events-none absolute border-[var(--text-tertiary)]/50 bg-[var(--text-tertiary)]/10",
            horizontal ? "border-y" : "border-x",
          )}
          style={
            horizontal
              ? {
                  top: shade[0],
                  height: shade[1] - shade[0],
                  left: grid.left,
                  right: grid.right,
                }
              : {
                  left: shade[0],
                  width: shade[1] - shade[0],
                  top: grid.top,
                  bottom: grid.bottom,
                }
          }
        />
      )}
      {drawn && ends && domain && (
        <EndLabels
          items={ends}
          domain={domain}
          grid={grid}
          height={height}
          dark={dark}
          onPoint={onPoint}
        />
      )}
      <p className="sr-only" aria-live="polite">
        {shownActive === null ? "" : read(data[shownActive])}
      </p>
    </div>
  );
}
