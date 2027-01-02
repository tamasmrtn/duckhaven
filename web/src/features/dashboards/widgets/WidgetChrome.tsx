import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { AlertTriangle, Info, MoreHorizontal } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useOpenInWorksheet } from "@/features/worksheet/openInWorksheet";
import {
  CARTESIAN_TYPES,
  SHAPE_TYPES,
  type Cell,
  type CrossFilter,
  type DrillStep,
  type ParameterType,
  type RecordsMark,
  type RunWidget,
  type RunWindow,
  type SkipReason,
  type WidgetSpec,
  TableView,
} from "@/types/dashboard";
import { shownRows, toCsv } from "../chartData";
import { filled } from "../interpolate";
import { SKIP_REASONS } from "../params";
import { bare, whyNot, type Mark, type Targets } from "../crossFilter";
import { waysFor, widgetRecords, type Way } from "../through";

/** The records asked for: a mark, and how the page names it. */
export interface RecordsAsk {
  mark: RecordsMark;
  /** The values that were picked, or empty for every row of the widget. */
  summary: string;
}

/** What a widget needs to know about the page it is on. */
export interface WidgetContext {
  ws: string;
  dashboard: string;
  /**
   * Each parameter's label, kind and value in this run, by name, a time
   * range's window, and what a dimension parameter filters on.
   */
  parameters: Record<
    string,
    {
      label: string;
      type: ParameterType;
      value: unknown;
      window?: RunWindow | null;
      model?: string;
      dimension?: string;
      multiple?: boolean;
    }
  >;
  /**
   * Each parameter's value as text, by name, for the `$name` a title or a note
   * shows. Absent where text shows as written, as in the chat.
   */
  texts?: Record<string, string>;
  /**
   * Sets one parameter, to a value or a list, or clears it with null. Absent
   * where the page has no filter bar of its own.
   */
  select?: (parameter: string, value: Cell | Exclude<Cell, null>[]) => void;
  /** The filters of their own, made by clicking or brushing. */
  filters?: CrossFilter[];
  /**
   * How far each widget is drilled into, and drilling it. Absent where the page
   * cannot run a widget again.
   */
  drill?: {
    steps: Record<string, DrillStep[]>;
    set: (widget: string, steps: DrillStep[]) => void;
  };
  /** Shows the records behind a mark. Absent where the page cannot ask. */
  records?: (widget: string, ask: RecordsAsk) => void;
  /** Follows a link out of a widget. Absent where the page cannot leave. */
  follow?: (way: Way) => void;
  /** Filters by clicked or brushed marks. Absent where a click filters nothing. */
  pick?: (targets: Targets, marks: Mark[], add: boolean) => void;
  /** The order, search and page the viewer chose for each table, by widget id. */
  views?: Record<string, TableView>;
  /** Asks for a table ordered, searched or paged over all of its rows. */
  onView?: (widget: string, view: TableView) => void;
  /** Asks the assistant about a widget. Absent where there is no assistant to ask. */
  ask?: (widget: string, title: string) => void;
  /** Off for a chart in the chat, which has no page of its own to link to. */
  linkable?: boolean;
}

/** A widget's own window of time, where it differs from the filter bar's. */
export function ownWindow(
  spec: WidgetSpec,
  event: RunWidget,
  context: WidgetContext,
): string | null {
  // The window the filter bar shows needs no repeating.
  const pageWindows = new Set(
    Object.values(context.parameters).flatMap((p) => p.window?.text ?? []),
  );
  const window = event.scope.window?.text;
  if (window) return pageWindows.has(window) ? null : window;
  // A metric's number with no window reads all time, whatever the bar says.
  return spec.type === "kpi" && spec.query && pageWindows.size > 0
    ? "All time"
    : null;
}

/** ``ownWindow`` under a title. A KPI names its window itself, below its number. */
export function WindowLine({
  spec,
  event,
  context,
}: {
  spec: WidgetSpec;
  event: RunWidget;
  context: WidgetContext;
}) {
  const window = spec.type === "kpi" ? null : ownWindow(spec, event, context);
  if (!window) return null;
  return (
    <p className="text-2xs text-text-tertiary" data-testid="widget-window">
      {window}
    </p>
  );
}

/**
 * Each filter set on the page that a widget was not given, with why. It belongs
 * under the answer: above it, a click that filters would move the mark clicked.
 * Nothing is said of a dimension whose chosen values the widget marks.
 */
export function ScopeLine({
  spec,
  event,
  context,
  marked,
}: {
  spec: WidgetSpec;
  event: RunWidget;
  context: WidgetContext;
  /** The columns whose chosen values the widget shows. */
  marked: string[];
}) {
  // A filter nobody set has nothing to explain.
  const skipped = event.scope.skipped.filter(
    (s) => context.parameters[s.parameter]?.value != null,
  );
  // A filter of its own says nothing in the answer of a widget it was not
  // sent for, so the page works out why from the widget.
  const passed = (context.filters ?? []).flatMap((f) => {
    const key = `x.${f.model}.${f.dimension}`;
    const reason: SkipReason | null =
      whyNot(spec, f) ??
      (event.scope.skipped.some(
        (s) => s.parameter === key && s.reason === "unreachable",
      )
        ? "unreachable"
        : null);
    return reason ? [{ parameter: key, reason }] : [];
  });
  const said = [...skipped, ...passed].filter((s) => {
    const dimension = s.parameter.startsWith("x.")
      ? s.parameter
      : (context.parameters[s.parameter]?.dimension ?? "");
    return !(s.reason === "own_dimension" && marked.includes(bare(dimension)));
  });
  if (said.length === 0) return null;
  const labelOf = (name: string) =>
    context.parameters[name]?.label ??
    (name.startsWith("x.") ? bare(name) : name);
  return (
    <div className="text-2xs text-text-tertiary" data-testid="widget-scope">
      {said.map((s) => (
        <p key={s.parameter}>
          Not filtered by {labelOf(s.parameter)}:{" "}
          {SKIP_REASONS[s.reason] ?? s.reason}.
        </p>
      ))}
    </div>
  );
}

/** How the metrics and dimensions a widget reads are defined. */
export function Definitions({
  title,
  event,
  ws,
}: {
  title: string;
  event: RunWidget;
  ws: string;
}) {
  const defs = (event.definitions ?? []).filter(
    (d) => d.kind === "metric" || d.kind === "dimension",
  );
  if (defs.length === 0) return null;
  const models = [...new Set(defs.map((d) => d.model))];
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className="size-6 p-0 text-text-tertiary"
          aria-label={`How ${title} is defined`}
        >
          <Info className="size-3.5" aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-80 space-y-3 p-3 text-xs" align="end">
        {defs.map((d) => (
          <div key={`${d.kind}:${d.model}.${d.name}`} className="space-y-1">
            <p className="font-medium text-text-primary">
              {d.label ?? d.name}{" "}
              <span className="font-normal text-text-tertiary">{d.kind}</span>
            </p>
            {d.description && (
              <p className="text-text-secondary">{d.description}</p>
            )}
            {d.expression && (
              <code className="block break-words rounded bg-[var(--bg-surface)] px-1.5 py-1 font-mono text-2xs text-text-primary">
                {d.expression}
              </code>
            )}
            {d.caveat && (
              <p className="flex items-start gap-1 text-text-secondary">
                <AlertTriangle
                  className="mt-0.5 size-3 shrink-0 text-text-tertiary"
                  aria-hidden
                />
                {d.caveat}
              </p>
            )}
          </div>
        ))}
        <p className="border-t border-[var(--border-subtle)] pt-2 text-2xs text-text-tertiary">
          Defined in the semantic layer:{" "}
          {models.map((model, i) => (
            <span key={model}>
              {i > 0 && ", "}
              <Link
                to="/$ws/semantic/$model"
                params={{ ws, model }}
                className="text-[var(--link)] underline"
              >
                {model}
              </Link>
            </span>
          ))}
        </p>
      </PopoverContent>
    </Popover>
  );
}

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

/**
 * A widget's actions: switch between its chart and its rows, see or open the
 * SQL it ran, download its rows, copy a link to it, and ask the assistant
 * about it.
 */
export function WidgetMenu({
  spec,
  event,
  context,
  asTable,
  onToggleTable,
}: {
  spec: WidgetSpec;
  event: RunWidget | undefined;
  context: WidgetContext;
  asTable: boolean;
  onToggleTable: () => void;
}) {
  const [sqlOpen, setSqlOpen] = useState(false);
  const openInWorksheet = useOpenInWorksheet(context.ws);
  const title = filled(spec.title ?? spec.id, context.texts);
  const charts: readonly string[] = [...CARTESIAN_TYPES, ...SHAPE_TYPES];
  const chartable =
    (charts.includes(spec.type) || spec.type === "pivot") && !!event?.rows;
  const sql = event?.sql;
  const rows = event?.rows;

  function copyLink() {
    const url = new URL(window.location.href);
    url.hash = `widget-${spec.id}`;
    navigator.clipboard.writeText(url.toString()).then(
      () => toast.success("Link copied"),
      () => toast.error("The link could not be copied."),
    );
  }

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="sm"
            className="size-6 p-0 text-text-tertiary"
            aria-label={`Actions for ${title}`}
          >
            <MoreHorizontal className="size-3.5" aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-44 text-xs">
          {chartable && (
            <DropdownMenuItem onSelect={onToggleTable}>
              {asTable ? "View as chart" : "View as table"}
            </DropdownMenuItem>
          )}
          {event && context.records && widgetRecords(spec, event) && (
            <DropdownMenuItem
              onSelect={() =>
                context.records?.(spec.id, {
                  mark: widgetRecords(spec, event)!,
                  summary: "",
                })
              }
            >
              View records
            </DropdownMenuItem>
          )}
          {context.follow &&
            waysFor(spec.drill_through?.links, {}, context.parameters).map(
              (way) => (
                <DropdownMenuItem
                  key={way.label}
                  onSelect={() => context.follow?.(way)}
                >
                  {way.label}
                </DropdownMenuItem>
              ),
            )}
          {sql && (
            <DropdownMenuItem onSelect={() => setSqlOpen(true)}>
              View SQL
            </DropdownMenuItem>
          )}
          {sql && (
            <DropdownMenuItem
              onSelect={() => void openInWorksheet({ sql, title })}
            >
              Open in worksheet
            </DropdownMenuItem>
          )}
          {rows && (
            <DropdownMenuItem
              onSelect={() => {
                const shown = shownRows(rows.columns, rows.data);
                download(
                  `${context.dashboard}-${spec.id}.csv`,
                  toCsv(shown.columns, shown.rows),
                );
              }}
            >
              {rows.truncated ? "Download shown rows" : "Download CSV"}
            </DropdownMenuItem>
          )}
          {context.linkable !== false && (
            <DropdownMenuItem onSelect={copyLink}>Copy link</DropdownMenuItem>
          )}
          {context.ask && (
            <DropdownMenuItem onSelect={() => context.ask?.(spec.id, title)}>
              Ask about this widget
            </DropdownMenuItem>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {sql && (
        <Dialog open={sqlOpen} onOpenChange={setSqlOpen}>
          <DialogContent className="max-w-2xl">
            <DialogHeader>
              <DialogTitle>SQL for {title}</DialogTitle>
              <DialogDescription>
                {context.linkable === false
                  ? "The query the assistant ran for this chart."
                  : "The query this widget ran, as you, for this view."}
              </DialogDescription>
            </DialogHeader>
            <pre className="max-h-96 overflow-auto rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 font-mono text-xs">
              {sql}
            </pre>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
