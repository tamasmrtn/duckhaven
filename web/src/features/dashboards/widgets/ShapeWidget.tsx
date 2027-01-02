import { useMemo, useRef, useState, type KeyboardEvent } from "react";
import { Legend } from "@/components/charts/ChartFrame";
import { Button } from "@/components/ui/button";
import { useIsDark } from "@/hooks/useIsDark";
import type { ChartMeasure, RunWidget } from "@/types/dashboard";
import { BrushButton } from "../charts/BrushButton";
import { BrushLayer, type Rect } from "../charts/BrushLayer";
import { ZoomControls } from "../charts/ZoomControls";
import { EChart, type ChartInstance, type Item } from "../charts/EChart";
import type { Stretch } from "../charts/options/shapes";
import { boxplot } from "../charts/shapes/boxplot";
import { isMenuKey } from "../charts/keys";
import type { Context, Drawing } from "../charts/shapes/common";
import { clickHint, type Selection } from "../crossFilter";
import { funnel } from "../charts/shapes/funnel";
import { gauge } from "../charts/shapes/gauge";
import { heatmap } from "../charts/shapes/heatmap";
import { hierarchy } from "../charts/shapes/hierarchy";
import { histogram } from "../charts/shapes/histogram";
import { pie } from "../charts/shapes/pie";
import { radar } from "../charts/shapes/radar";
import { sankey } from "../charts/shapes/sankey";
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

/** The drawing each type makes of its rows. */
const DRAW: Record<
  string,
  (ctx: Context, columns: Map<string, ChartMeasure>) => Drawing
> = {
  pie,
  funnel,
  waterfall,
  scatter,
  gauge,
  radar,
  histogram,
  boxplot,
  heatmap,
  treemap: hierarchy,
  sunburst: hierarchy,
  sankey,
};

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
 * A widget drawn as points, slices or a shape of its own, from the chart spec
 * and rows the server sent.
 *
 * The chart is a picture with a text alternative, and the arrow keys read it
 * mark by mark. Every value is also in the widget's table view. The legend
 * hides and shows slices, series and shapes; a scatter zooms with its buttons,
 * Ctrl or Cmd with the wheel, or a pinch, and pans by drag. A click on a part
 * of a treemap or sunburst, or Enter, steps into it, and Escape steps out.
 */
export function ShapeWidget({
  event,
  label,
  selection,
  levels,
}: {
  event: RunWidget;
  label: string;
  selection?: Selection;
  /** The dimensions a query breaks down by, in order, for a sankey's stages. */
  levels?: string[];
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
  // The part of a treemap or sunburst stepped into.
  const [path, setPath] = useState<string[]>([]);
  // New rows start unzoomed, with nothing pointed at.
  const [from, setFrom] = useState(rows);
  const [active, setActive] = useState<number | null>(null);
  if (from !== rows) {
    setFrom(rows);
    setStretch({ x: WHOLE, y: WHOLE });
    setActive(null);
    setPath([]);
  }
  const zoomable =
    chart.type === "scatter" && (chart.zoom ?? rows.data.length > ZOOM_POINTS);
  const zoomed =
    stretch.x[0] > 0 ||
    stretch.x[1] < 100 ||
    stretch.y[0] > 0 ||
    stretch.y[1] < 100;

  // What is filtered to, by value: a new selection object is not a new chart.
  const chosenText = JSON.stringify(
    Object.entries(selection?.chosen ?? {}).map(([c, set]) => [c, ...set]),
  );
  const selectable = !!selection;
  const staged = levels?.join("\u0000");
  // Made once for its rows: an option set again would step a treemap back out.
  const drawing = useMemo(() => {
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
      path,
      chosen: selection?.chosen,
      levels,
      hint: (mark) => clickHint(selection, mark),
    };
    return DRAW[chart.type](context, columns);
    // The selection and the levels are read by the values listed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    chart,
    rows,
    dark,
    hidden,
    zoomable,
    stretch,
    path,
    chosenText,
    selectable,
    staged,
  ]);
  const height = chart.height ?? drawing.height ?? CHART_HEIGHT;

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
  const step = (to: string[]) => {
    show(null);
    setPath(to);
  };
  // A mark that holds parts opens; any other filters by what it stands for.
  const act = (dataIndex: number, item: Item) => {
    const to = item.menu ? undefined : drawing.opens?.(dataIndex);
    if (to) return step(to);
    const mark = drawing.pick?.(dataIndex, item);
    if (!mark) return;
    if (item.menu) selection?.onAsk(mark);
    else selection?.onPick([mark], !!item.toggle);
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if ((e.key === "Enter" || isMenuKey(e)) && shownActive !== null) {
      e.preventDefault();
      const item = drawing.items[shownActive];
      act(item.data, {
        seriesIndex: item.series,
        toggle: e.ctrlKey || e.metaKey,
        menu: isMenuKey(e),
      });
      return;
    }
    if (e.key === "Escape" && shownActive === null && path.length) {
      e.preventDefault();
      step(path.slice(0, -1));
      return;
    }
    const by = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[
      e.key
    ];
    const last = drawing.items.length - 1;
    if (last < 0) return;
    let next: number | null;
    if (by !== undefined) {
      next =
        shownActive === null
          ? by > 0
            ? 0
            : last
          : Math.min(last, Math.max(0, shownActive + by));
    } else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = last;
    else if (e.key === "Escape") next = null;
    else return;
    e.preventDefault();
    show(next);
  };

  const [brushing, setBrushing] = useState(false);
  const canBrush =
    chart.type === "scatter" &&
    Object.values(selection?.targets ?? {}).some((t) => t.multiple);
  const brush = (rect: Rect) => {
    const made = instance.current;
    const points = (drawing.option as { series: { data?: unknown[] }[] })
      .series;
    if (!made) return;
    // A press that did not move takes the points near it.
    const near = 4;
    const marks = drawing.items.flatMap((item) => {
      const value = points[item.series]?.data?.[item.data];
      const at = made.convertToPixel(
        { seriesIndex: item.series },
        (value as { value: number[] }).value,
      ) as unknown as number[];
      const inside =
        at[0] >= rect.left - near &&
        at[0] <= rect.right + near &&
        at[1] >= rect.top - near &&
        at[1] <= rect.bottom + near;
      const mark = inside
        ? drawing.pick?.(item.data, { seriesIndex: item.series })
        : null;
      return mark ? [mark] : [];
    });
    if (marks.length) selection!.onPick(marks, false);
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
  // Each title sits by the axis it names, as on sideways bars.
  const [sideTitle, baseTitle] = drawing.sideways
    ? [chart.x?.title, drawing.note]
    : [drawing.note, chart.x?.title];

  return (
    <div className="flex flex-col gap-2">
      {((legend && legendAt === "top") ||
        sideTitle ||
        zoomable ||
        canBrush) && (
        <div className="flex min-h-6 flex-wrap items-end justify-between gap-x-3 gap-y-1">
          <p className="text-2xs text-text-tertiary">{sideTitle}</p>
          <div className="ml-auto flex max-w-full min-w-0 flex-wrap items-center justify-end gap-x-3 gap-y-1">
            {legendAt === "top" && legend}
            {canBrush && (
              <BrushButton
                on={brushing}
                onToggle={() => setBrushing((on) => !on)}
              />
            )}
            {zoomable && (
              <ZoomControls
                name={label}
                range={zoomed ? "" : null}
                finest={stretch.x[1] - stretch.x[0] <= ZOOM_MIN}
                first={stretch.x[0] <= 0}
                last={stretch.x[1] >= 100}
                onIn={() => both((v) => scaled(v, 0.5))}
                onOut={() => both((v) => scaled(v, 2))}
                onEarlier={() =>
                  setStretch((v) => ({ ...v, x: moved(v.x, -1) }))
                }
                onLater={() => setStretch((v) => ({ ...v, x: moved(v.x, 1) }))}
                onReset={() => setStretch({ x: WHOLE, y: WHOLE })}
                panNames={["Pan left", "Pan right"]}
                vertical={{
                  top: stretch.y[1] >= 100,
                  bottom: stretch.y[0] <= 0,
                  onUp: () => setStretch((v) => ({ ...v, y: moved(v.y, 1) })),
                  onDown: () =>
                    setStretch((v) => ({ ...v, y: moved(v.y, -1) })),
                }}
              />
            )}
          </div>
        </div>
      )}
      {!!drawing.crumbs?.length && (
        <nav aria-label={`Where in ${label}`}>
          <ol className="flex flex-wrap items-center gap-1 text-2xs text-text-tertiary">
            {["All", ...drawing.crumbs].map((name, i, all) => (
              <li key={i} className="flex items-center gap-1">
                {i > 0 && <span aria-hidden>›</span>}
                {i === all.length - 1 ? (
                  <span aria-current="location" className="text-text-primary">
                    {name}
                  </span>
                ) : (
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-6 px-2 text-2xs"
                    onClick={() => step(path.slice(0, i))}
                  >
                    {name}
                  </Button>
                )}
              </li>
            ))}
          </ol>
        </nav>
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
                  // An application, so a screen reader passes the arrow keys on.
                  role: "application",
                  "aria-roledescription": "chart",
                  // Escape has something to do here before it leaves present mode.
                  "data-reading":
                    shownActive !== null || path.length > 0 || undefined,
                  "aria-label": `${label}: read with the arrow keys`,
                  onKeyDown,
                  onBlur: () => show(null),
                }
              : {})}
            onContextMenu={selection ? (e) => e.preventDefault() : undefined}
          >
            <EChart
              // A chart of another shape starts on a fresh canvas.
              key={`${chart.type}-${chart.x?.kind}-${chart.orientation}`}
              option={drawing.option}
              onReady={(made) => (instance.current = made)}
              events={{
                onItem: act,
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
            {brushing && canBrush && <BrushLayer onBrush={brush} />}
            <p className="sr-only" aria-live="polite">
              {shownActive === null ? "" : drawing.items[shownActive].text}
            </p>
          </div>
        </div>
        {legendAt === "right" && legend && (
          <div className="shrink-0 sm:w-28">{legend}</div>
        )}
      </div>
      {drawing.scale && (
        <p className="flex items-center justify-center gap-2 text-2xs text-text-tertiary">
          <span>{drawing.scale.min}</span>
          <span
            aria-hidden
            className="h-2 w-32 rounded-[2px]"
            style={{ background: drawing.scale.gradient }}
          />
          <span>{drawing.scale.max}</span>
        </p>
      )}
      {baseTitle && (
        <p className="text-center text-2xs text-text-tertiary">{baseTitle}</p>
      )}
      {legendAt === "bottom" && legend}
    </div>
  );
}
