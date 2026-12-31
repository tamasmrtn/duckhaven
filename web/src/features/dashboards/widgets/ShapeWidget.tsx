import { useRef, useState, type KeyboardEvent } from "react";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  RotateCcw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { Legend } from "@/components/charts/ChartFrame";
import { Button } from "@/components/ui/button";
import { useIsDark } from "@/hooks/useIsDark";
import type { ChartMeasure, RunWidget } from "@/types/dashboard";
import { EChart, type ChartInstance } from "../charts/EChart";
import type { Stretch } from "../charts/options/shapes";
import type { Context } from "../charts/shapes/common";
import { funnel } from "../charts/shapes/funnel";
import { gauge } from "../charts/shapes/gauge";
import { pie } from "../charts/shapes/pie";
import { radar } from "../charts/shapes/radar";
import { scatter } from "../charts/shapes/scatter";
import { waterfall } from "../charts/shapes/waterfall";
import { chartTheme } from "../charts/theme";

/** The plot's height when the file asks for none: `h-56`. */
const CHART_HEIGHT = 224;
/** A scatter of more than this many points zooms. */
const ZOOM_POINTS = 10;
/** A zoom spans at least this many percent of an axis. */
const ZOOM_MIN = 5;
const WHOLE: Stretch = [0, 100];

/** A zoom or pan button, in the chart's header. */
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

/** A stretch made `by` times as long about its middle, inside the axis. */
function scaled([from, to]: Stretch, by: number): Stretch {
  const span = Math.min(100, Math.max(ZOOM_MIN, (to - from) * by));
  const start = Math.max(0, Math.min(100 - span, (from + to - span) / 2));
  return [start, start + span];
}

/** A stretch moved a quarter of its length. */
function moved([from, to]: Stretch, direction: 1 | -1): Stretch {
  const span = to - from;
  const start = Math.max(
    0,
    Math.min(100 - span, from + (direction * span) / 4),
  );
  return [start, start + span];
}

/**
 * A pie, funnel, waterfall, scatter, gauge or radar widget, drawn from the chart
 * spec and rows the server sent.
 *
 * The chart is a picture with a text alternative, and the arrow keys read it
 * mark by mark. Every value is also in the widget's table view. The legend
 * hides and shows slices, series and shapes; a scatter zooms with its buttons,
 * Ctrl or Cmd with the wheel, or a pinch, and pans by drag.
 */
export function ShapeWidget({
  event,
  label,
}: {
  event: RunWidget;
  label: string;
}) {
  const dark = useIsDark();
  const chart = event.chart!;
  const rows = event.rows!;

  const startHidden = (chart.legend?.hidden ?? []).join("\u0000");
  const initially = () => new Set(chart.legend?.hidden ?? []);
  const [hidden, setHidden] = useState<Set<string>>(initially);
  const [hiddenFrom, setHiddenFrom] = useState(startHidden);
  if (hiddenFrom !== startHidden) {
    setHiddenFrom(startHidden);
    setHidden(initially());
  }

  const [stretch, setStretch] = useState({ x: WHOLE, y: WHOLE });
  // New rows start unzoomed, with nothing pointed at.
  const [from, setFrom] = useState(rows);
  const [active, setActive] = useState<number | null>(null);
  if (from !== rows) {
    setFrom(rows);
    setStretch({ x: WHOLE, y: WHOLE });
    setActive(null);
  }
  const zoomable =
    chart.type === "scatter" && (chart.zoom ?? rows.data.length > ZOOM_POINTS);
  const zoomed =
    stretch.x[0] > 0 ||
    stretch.x[1] < 100 ||
    stretch.y[0] > 0 ||
    stretch.y[1] < 100;

  const columns = new Map<string, ChartMeasure>(
    rows.columns.map((c) => [
      c.name,
      { ...c, field: c.name, label: c.label ?? c.name },
    ]),
  );
  const at = new Map(rows.columns.map((c, i) => [c.name, i]));
  const context: Context = {
    chart,
    theme: chartTheme(dark),
    dark,
    cell: (row, name) => {
      const i = name == null ? undefined : at.get(name);
      return i === undefined ? undefined : row[i];
    },
    rows: rows.data,
    hidden,
    view: zoomable ? stretch : null,
  };
  const height = chart.height ?? CHART_HEIGHT;
  const drawing =
    chart.type === "pie"
      ? pie(context, columns)
      : chart.type === "funnel"
        ? funnel(context, columns)
        : chart.type === "waterfall"
          ? waterfall(context, columns)
          : chart.type === "scatter"
            ? scatter(context, columns)
            : chart.type === "gauge"
              ? gauge(context)
              : radar(context);

  const instance = useRef<ChartInstance | null>(null);
  const shownActive =
    active === null || active >= drawing.items.length ? null : active;
  const show = (i: number | null) => {
    setActive(i);
    const item = i === null ? null : drawing.items[i];
    instance.current?.dispatchAction(
      item
        ? { type: "showTip", seriesIndex: item.series, dataIndex: item.data }
        : { type: "hideTip" },
    );
  };
  const onKeyDown = (e: KeyboardEvent) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[
      e.key
    ];
    const last = drawing.items.length - 1;
    if (last < 0) return;
    let next: number | null;
    if (step !== undefined) {
      next =
        shownActive === null
          ? step > 0
            ? 0
            : last
          : Math.min(last, Math.max(0, shownActive + step));
    } else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = last;
    else if (e.key === "Escape") next = null;
    else return;
    e.preventDefault();
    show(next);
  };

  const toggle = (name: string, only: boolean) =>
    setHidden((held) => {
      const others = drawing
        .legend!.items.map((i) => i.label)
        .filter((l) => l !== name);
      if (only) {
        const alone = !held.has(name) && others.every((o) => held.has(o));
        return new Set(alone ? [] : others);
      }
      const next = new Set(held);
      if (!next.delete(name)) next.add(name);
      return next;
    });
  const legendAt = chart.legend?.position ?? "top";
  const legend =
    drawing.legend && (chart.legend?.show ?? true) ? (
      <Legend
        items={drawing.legend.items}
        hidden={hidden}
        onToggle={drawing.legend.fixed ? undefined : toggle}
      />
    ) : null;
  const both = (by: (s: Stretch) => Stretch) =>
    setStretch((s) => ({ x: by(s.x), y: by(s.y) }));

  return (
    <div className="flex flex-col gap-2">
      {((legend && legendAt === "top") || drawing.note || zoomable) && (
        <div className="flex min-h-6 flex-wrap items-end justify-between gap-x-3 gap-y-1">
          <p className="text-2xs text-text-tertiary">{drawing.note}</p>
          <div className="flex min-w-0 flex-wrap items-center justify-end gap-x-3 gap-y-1">
            {legendAt === "top" && legend}
            {zoomable && (
              <span className="flex shrink-0 items-center gap-1">
                <ZoomButton
                  label="Zoom in"
                  icon={ZoomIn}
                  disabled={stretch.x[1] - stretch.x[0] <= ZOOM_MIN}
                  onClick={() => both((s) => scaled(s, 0.5))}
                />
                {zoomed && (
                  <>
                    <ZoomButton
                      label="Zoom out"
                      icon={ZoomOut}
                      onClick={() => both((s) => scaled(s, 2))}
                    />
                    <ZoomButton
                      label="Pan left"
                      icon={ChevronLeft}
                      disabled={stretch.x[0] <= 0}
                      onClick={() =>
                        setStretch((s) => ({ ...s, x: moved(s.x, -1) }))
                      }
                    />
                    <ZoomButton
                      label="Pan right"
                      icon={ChevronRight}
                      disabled={stretch.x[1] >= 100}
                      onClick={() =>
                        setStretch((s) => ({ ...s, x: moved(s.x, 1) }))
                      }
                    />
                    <ZoomButton
                      label="Pan up"
                      icon={ChevronUp}
                      disabled={stretch.y[1] >= 100}
                      onClick={() =>
                        setStretch((s) => ({ ...s, y: moved(s.y, 1) }))
                      }
                    />
                    <ZoomButton
                      label="Pan down"
                      icon={ChevronDown}
                      disabled={stretch.y[0] <= 0}
                      onClick={() =>
                        setStretch((s) => ({ ...s, y: moved(s.y, -1) }))
                      }
                    />
                    <Button
                      variant="outline"
                      size="sm"
                      className="h-6 gap-1 px-2 text-2xs"
                      onClick={() => setStretch({ x: WHOLE, y: WHOLE })}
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
      <div
        className={
          legend && legendAt === "right"
            ? "flex flex-col gap-2 sm:flex-row sm:items-start"
            : undefined
        }
      >
        <div
          role="figure"
          aria-label={`${label}. ${drawing.summary}`}
          data-testid="widget-chart"
          className="min-w-0 flex-1"
        >
          <div
            className="focus-visible:ring-ring relative rounded-sm focus-visible:ring-2 focus-visible:outline-none"
            style={{ height }}
            onDoubleClick={
              zoomed ? () => setStretch({ x: WHOLE, y: WHOLE }) : undefined
            }
            {...(drawing.items.length
              ? {
                  tabIndex: 0,
                  role: "group",
                  "aria-label": `${label}: read with the arrow keys`,
                  onKeyDown,
                  onBlur: () => show(null),
                }
              : {})}
          >
            <EChart
              // A chart of another shape starts on a fresh canvas.
              key={`${chart.type}-${chart.x?.kind}-${chart.orientation}`}
              option={drawing.option}
              onReady={(made) => (instance.current = made)}
              events={{
                onZoom: (made) => {
                  const zooms = (
                    made.getOption() as {
                      dataZoom?: { start: number; end: number }[];
                    }
                  ).dataZoom;
                  if (!zooms?.length) return;
                  setStretch({
                    x: [zooms[0].start, zooms[0].end],
                    y: [zooms[1].start, zooms[1].end],
                  });
                },
              }}
            />
            {drawing.overlay}
            <p className="sr-only" aria-live="polite">
              {shownActive === null ? "" : drawing.items[shownActive].text}
            </p>
          </div>
        </div>
        {legendAt === "right" && legend && (
          <div className="shrink-0 sm:w-28">{legend}</div>
        )}
      </div>
      {chart.x?.title && (
        <p className="text-center text-2xs text-text-tertiary">
          {chart.x.title}
        </p>
      )}
      {legendAt === "bottom" && legend}
    </div>
  );
}
