import { lazy, Suspense, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  Inbox,
  Info,
  Lock,
  MousePointerClick,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/utils";
import {
  CARTESIAN_TYPES,
  SHAPE_TYPES,
  type RunWidget,
  type WidgetSpec,
} from "@/types/dashboard";
import {
  bare,
  markedColumns,
  periodParameter,
  type Selection,
} from "../crossFilter";
import { filled } from "../interpolate";
import { DrillTrail } from "./DrillTrail";
import { useMarkActions } from "./useMarkActions";
import type { WidgetSlot } from "../useDashboardRun";
import { KpiWidget } from "./KpiWidget";
import { shownRows } from "../chartData";
import { TextWidget } from "./TextWidget";
import {
  Definitions,
  ScopeLine,
  WidgetMenu,
  WindowLine,
  ownWindow,
  type WidgetContext,
} from "./WidgetChrome";

/** Charts and tables load with the first widget that draws one, not with the app. */
const ChartWidget = lazy(() =>
  import("./ChartWidget").then((m) => ({ default: m.ChartWidget })),
);
const ShapeWidget = lazy(() =>
  import("./ShapeWidget").then((m) => ({ default: m.ShapeWidget })),
);
const PivotWidget = lazy(() =>
  import("./PivotWidget").then((m) => ({ default: m.PivotWidget })),
);
const TableWidget = lazy(() =>
  import("./TableWidget").then((m) => ({ default: m.TableWidget })),
);

const drawnAs = (types: readonly string[], type: string | undefined) =>
  types.includes(type ?? "");

function Message({
  icon: Icon,
  tone,
  children,
}: {
  icon: typeof Lock;
  tone?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex items-start gap-2 py-2 text-xs text-text-secondary">
      <Icon className={cn("mt-0.5 size-4 shrink-0", tone)} aria-hidden />
      <p>{children}</p>
    </div>
  );
}

/** A widget's answer: its chart, number or rows, or why there are none. */
export function Answer({
  spec,
  event,
  asTable,
  context,
  selection,
}: {
  spec: WidgetSpec;
  event: RunWidget;
  asTable: boolean;
  context: WidgetContext;
  /** What a click on a mark does. Absent where it does nothing. */
  selection?: Selection;
}) {
  switch (event.state) {
    case "no_access":
      return (
        <Message icon={Lock}>
          {event.error ??
            "You don't have access to the data this widget reads."}
        </Message>
      );
    case "error":
      return (
        <Message icon={AlertTriangle} tone="text-[var(--status-failed)]">
          {event.error ?? "This widget could not be answered."}
        </Message>
      );
    case "empty":
      return (
        <Message icon={Inbox}>
          No rows for this window and these filters.
        </Message>
      );
  }
  if (spec.type === "kpi") {
    return <KpiWidget event={event} window={ownWindow(spec, event, context)} />;
  }
  if (!asTable && drawnAs(SHAPE_TYPES, event.chart?.type)) {
    return (
      <Suspense fallback={<Loading spec={spec} />}>
        <ShapeWidget
          event={event}
          label={filled(spec.title ?? spec.id, context.texts)}
          selection={selection}
          levels={spec.query?.dimensions?.map(bare)}
        />
      </Suspense>
    );
  }
  if (!asTable && drawnAs(CARTESIAN_TYPES, event.chart?.type)) {
    const { select } = context;
    const timed = periodParameter(spec, context.parameters);
    return (
      <Suspense fallback={<Loading spec={spec} />}>
        <ChartWidget
          event={event}
          label={filled(spec.title ?? spec.id, context.texts)}
          selection={selection}
          onPeriod={
            select && timed ? (dates) => select(timed, dates) : undefined
          }
        />
      </Suspense>
    );
  }
  if (!asTable && event.pivot) {
    return (
      <Suspense fallback={<Loading spec={spec} />}>
        <PivotWidget
          grid={event.pivot}
          columns={event.rows!.columns}
          label={filled(spec.title ?? spec.id, context.texts)}
          scale={event.chart?.color_scale}
          rules={event.chart?.color_rules}
          selection={selection}
        />
      </Suspense>
    );
  }
  const shown = shownRows(event.rows!.columns, event.rows!.data);
  // A table's own view: its columns as its file shows them, its pages and totals.
  const own = spec.type === "table";
  const { onView } = context;
  return (
    <Suspense fallback={<Loading spec={spec} />}>
      <TableWidget
        columns={shown.columns}
        data={shown.rows}
        truncated={event.rows!.truncated}
        label={filled(spec.title ?? spec.id, context.texts)}
        options={own ? spec.column_options : undefined}
        rules={own ? event.chart?.color_rules : undefined}
        pageSize={own ? spec.page_size : undefined}
        table={event.table}
        view={own ? context.views?.[spec.id] : undefined}
        onView={own && onView ? (view) => onView(spec.id, view) : undefined}
        selection={selection}
      />
    </Suspense>
  );
}

/** The plot's height when the file asks for none, as the chart widgets draw it. */
const PLOT_PX = 224;
/** A table or a pivot as tall as its view: its rows are not known yet. */
const GRID_PX = 320;
const CALENDAR_PX = 177;
/** What a type draws around its plot: its legend and tools, or its scale. */
const AROUND_PX: Partial<Record<WidgetSpec["type"], number>> = {
  line: 32,
  area: 32,
  combo: 32,
  scatter: 32,
  pie: 32,
  radar: 32,
  waterfall: 32,
  gauge: 32,
  histogram: 55,
  heatmap: 23,
};

/**
 * About how tall the answer will be, as far as the file says, so the page does
 * not move as answers arrive. A table's rows and a chart's panels are known
 * only from the answer.
 */
function placeholderHeight(spec: WidgetSpec): number {
  if (spec.type === "kpi") {
    // The number, then what the file asks for below it.
    return (
      40 +
      (spec.query?.compare ? 21 : 0) +
      (spec.target != null || spec.columns?.target ? 29 : 0) +
      (spec.sparkline ? 40 : 0)
    );
  }
  if (spec.type === "table" || spec.type === "pivot") return GRID_PX;
  if (spec.layout === "calendar") return CALENDAR_PX;
  // A bar of a metric has a button to select by dragging.
  const tools = spec.type === "bar" && spec.query ? 32 : 0;
  return (spec.height ?? PLOT_PX) + (AROUND_PX[spec.type] ?? tools);
}

function Loading({ spec }: { spec: WidgetSpec }) {
  return (
    <div
      className="flex flex-col gap-2"
      style={{ height: placeholderHeight(spec) }}
      data-testid="widget-loading"
      aria-hidden
    >
      {spec.type === "kpi" ? (
        <>
          <Skeleton className="h-8 w-28" />
          <Skeleton className="h-3 w-40" />
        </>
      ) : (
        <Skeleton className="min-h-0 flex-1" />
      )}
    </div>
  );
}

/**
 * One widget on the page: its title, and whatever the run has said about it.
 *
 * Before its answer arrives it shows a placeholder. While a later run is under
 * way it keeps the last answer, dimmed and marked as updating, so refreshing
 * never blanks the page.
 */
export function WidgetCard({
  spec,
  slot,
  context,
  failed = false,
}: {
  spec: WidgetSpec;
  /** Undefined for a text widget, which runs nothing. */
  slot?: WidgetSlot;
  context: WidgetContext;
  /** The run stopped, so a widget with no answer is not waiting for one. */
  failed?: boolean;
}) {
  const [asTable, setAsTable] = useState(false);
  const marks = useMarkActions(
    spec,
    slot?.event ?? undefined,
    !!slot?.pending,
    context,
  );
  const { shown } = marks;
  const heading = `widget-${spec.id}-title`;
  const stale = !!slot?.pending && !!slot.event;
  const event = slot?.event ?? undefined;
  const title = filled(spec.title ?? spec.id, context.texts);
  const marked = event
    ? markedColumns(shown, event, asTable).filter(
        (column) => !!marks.selection?.chosen[column]?.size,
      )
    : [];
  let body: ReactNode;
  if (spec.type === "text") {
    body = <TextWidget markdown={spec.markdown ?? ""} texts={context.texts} />;
  } else if (slot ? !slot.event && slot.pending : !failed) {
    body = <Loading spec={spec} />;
  } else if (!slot?.event) {
    body = (
      <Message icon={AlertTriangle} tone="text-[var(--status-failed)]">
        This widget was not answered.
      </Message>
    );
  } else {
    body = (
      <Answer
        spec={shown}
        event={slot.event}
        asTable={asTable}
        context={context}
        selection={marks.selection}
      />
    );
  }

  return (
    <section
      id={`widget-${spec.id}`}
      aria-labelledby={spec.title ? heading : undefined}
      aria-label={spec.title ? undefined : spec.id}
      aria-busy={slot?.pending || undefined}
      data-state={slot?.event?.state ?? (slot?.pending ? "loading" : undefined)}
      className="flex h-full min-w-0 flex-col gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3"
      {...marks.track}
    >
      {(spec.title || spec.type !== "text") && (
        <header className="flex items-start justify-between gap-2">
          <div className="min-w-0 space-y-0.5">
            {spec.title && (
              <h2
                id={heading}
                className="truncate text-xs font-medium text-text-secondary"
              >
                {title}
              </h2>
            )}
            {spec.description && (
              <p className="text-2xs text-text-tertiary">
                {filled(spec.description, context.texts)}
              </p>
            )}
            {event && (
              <WindowLine spec={shown} event={event} context={context} />
            )}
            {marks.trail && (
              <DrillTrail
                title={title}
                drill={event?.drill}
                onBack={marks.trail.back}
              />
            )}
          </div>
          {spec.type !== "text" && (
            <div className="-mr-1.5 -mt-0.5 flex shrink-0 items-center">
              {stale && (
                <span className="mr-1 text-2xs text-text-tertiary">
                  Updating…
                </span>
              )}
              {marks.ask && !asTable && (
                <Button
                  variant={marks.ask.on ? "default" : "ghost"}
                  size="sm"
                  className={cn(
                    "size-6 p-0",
                    !marks.ask.on && "text-text-tertiary",
                  )}
                  aria-label={`Choose what a click does on ${title}`}
                  title="Choose what a click does"
                  aria-pressed={marks.ask.on}
                  onClick={marks.ask.toggle}
                >
                  <MousePointerClick className="size-3.5" aria-hidden />
                </Button>
              )}
              {event && (
                <Definitions title={title} event={event} ws={context.ws} />
              )}
              <WidgetMenu
                spec={spec}
                event={event}
                context={context}
                asTable={asTable}
                onToggleTable={() => setAsTable((v) => !v)}
              />
            </div>
          )}
        </header>
      )}
      <div className={cn("min-h-0 flex-1", stale && "opacity-60")}>{body}</div>
      {event && (
        <ScopeLine
          spec={shown}
          event={event}
          context={context}
          marked={marked}
        />
      )}
      {event?.warnings?.map((warning) => (
        <p
          key={warning}
          className="flex items-start gap-1 text-2xs text-text-tertiary"
        >
          <Info className="mt-px size-3 shrink-0" aria-hidden />
          {warning}
        </p>
      ))}
      {marks.menu}
    </section>
  );
}
