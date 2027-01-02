import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import {
  Link,
  useNavigate,
  useParams,
  useRouter,
  useSearch,
} from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowLeft,
  GitBranch,
  Info,
  LayoutDashboard,
  Loader2,
  PenLine,
  Presentation,
  RefreshCw,
  X,
} from "lucide-react";
import { ApiError } from "@/api/client";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Tabs, TabsContent } from "@/components/ui/tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { useAssistant } from "@/features/assistant/AssistantContext";
import { useDashboard } from "@/queries/dashboards";
import type { DashboardPageContext } from "@/types/assistant";
import type {
  Cell,
  DrillStep,
  CrossFilter,
  Dashboard,
  DashboardRunRequest,
  ParameterSpec,
  RowSpec,
  WidgetSpec,
} from "@/types/dashboard";
import { plural } from "@/utils";
import { DashboardBadges } from "./DashboardBadges";
import { DashboardFilters } from "./DashboardFilters";
import { TabStrip } from "./TabStrip";
import { filled, interpolate, parameterText, PENDING } from "./interpolate";
import { allWidgets, dataWidgetIds, openTab, rowLayout } from "./layout";
import { applyMarks, type Mark, type Targets } from "./crossFilter";
import {
  pruned,
  runDrills,
  runFilters,
  runParams,
  withDrill,
  withSelection,
  type DashboardSearch,
} from "./params";
import {
  enterFullscreen,
  exitFullscreen,
  RefreshEvery,
  useAutoRefresh,
} from "./present";
import {
  useDashboardRun,
  useTableViews,
  useViews,
  type PreviewTarget,
  type RunView,
} from "./useDashboardRun";
import { McpDraftBanner } from "./McpDraftBanner";
import { useIsOwner } from "./useIsOwner";
import type { Way } from "./through";
import type { RecordsAsk, WidgetContext } from "./widgets/WidgetChrome";
import { WidgetCard } from "./widgets/WidgetCard";

/** The records panel loads with the first one asked for, not with the page. */
const RecordsSheet = lazy(() =>
  import("./widgets/RecordsSheet").then((m) => ({ default: m.RecordsSheet })),
);

/**
 * The records asked for on a page, and the panel that shows them. The context
 * gains `records`, which opens it.
 */
export function useRecords(
  context: WidgetContext,
  widgets: WidgetSpec[],
  target: string | PreviewTarget | null,
  request: DashboardRunRequest,
  filters: CrossFilter[],
) {
  const [asked, setAsked] = useState<{
    widget: string;
    ask: RecordsAsk;
  } | null>(null);
  const records = useCallback(
    (widget: string, ask: RecordsAsk) => setAsked({ widget, ask }),
    [],
  );
  const withRecords = useMemo(
    () => ({ ...context, records }),
    [context, records],
  );
  const spec = asked && widgets.find((w) => w.id === asked.widget);
  const sheet = spec && target && (
    <Suspense fallback={null}>
      <RecordsSheet
        ws={context.ws}
        target={target}
        request={{ ...request, ...(filters.length > 0 && { filters }) }}
        widget={spec.id}
        title={filled(spec.title ?? spec.id, context.texts)}
        ask={asked.ask}
        drill={context.drill?.steps[spec.id]}
        openable={!!spec.query}
        onClose={() => setAsked(null)}
      />
    </Suspense>
  );
  return [withRecords, sheet] as const;
}

/** A row of widgets. `arrange` adds controls above each, as the editor does. */
export function Row({
  row,
  run,
  context,
  arrange,
}: {
  row: RowSpec;
  run: RunView;
  context: WidgetContext;
  arrange?: (spec: WidgetSpec, index: number) => ReactNode;
}) {
  const { widths, rest } = rowLayout(row.widgets);
  return (
    // Side by side, each widget taking its share of 12 columns, for as long as
    // every widget keeps 14rem; a widget that would be narrower wraps onto a
    // line of its own. Its own row's width decides, not the window's: beside
    // the navigation, the assistant or the editor, a 768px window leaves three
    // tiles too narrow for their figures. On a phone every widget wraps.
    <div className="flex flex-wrap gap-4">
      {row.widgets.map((spec, i) => (
        <div
          key={spec.id}
          // A column, so controls above the card leave it the rest of the height.
          className="flex min-w-[min(100%,14rem)] flex-col [flex:var(--share)_1_0%]"
          style={{ "--share": widths[i] } as CSSProperties}
        >
          {arrange?.(spec, i)}
          <div className="min-h-0 flex-1">
            <WidgetCard
              spec={spec}
              slot={run.widgets[spec.id]}
              context={context}
              failed={!!run.error}
            />
          </div>
        </div>
      ))}
      {rest > 0 && (
        <div
          aria-hidden
          className="min-w-0 [flex:var(--share)_1_0%]"
          style={{ "--share": rest } as CSSProperties}
        />
      )}
    </div>
  );
}

export function RunStatus({ run }: { run: RunView }) {
  if (run.running) {
    return (
      <span className="inline-flex items-center gap-1.5">
        <Loader2 className="size-3 animate-spin" aria-hidden />
        Running as you
      </span>
    );
  }
  if (!run.done) return null;
  const answered = Object.values(run.done.widgets).reduce(
    (a, b) => a + (b ?? 0),
    0,
  );
  // A run that only listed the filters answered nothing worth counting.
  if (answered === 0) return null;
  const seconds = (run.done.elapsed_ms / 1000).toFixed(1);
  const { cache_hits: hits, statements } = run.done;
  const cached =
    hits > 0 ? `; ${hits} of ${statements} queries from the cache` : "";
  return (
    <span>
      {plural(answered, "widget")} answered in {seconds} s{cached}
    </span>
  );
}

/** What the widgets need to know about the page, from the file and the run. */
export function useWidgetContext(
  ws: string,
  dashboard: string,
  parameters: Record<string, ParameterSpec> | undefined,
  run: RunView,
  select?: (parameter: string, value: Cell | Exclude<Cell, null>[]) => void,
  ask?: (widget: string, title: string) => void,
  views?: WidgetContext["views"],
  onView?: WidgetContext["onView"],
  filters?: CrossFilter[],
  pick?: WidgetContext["pick"],
  drill?: WidgetContext["drill"],
): WidgetContext {
  const lists = run.parameters;
  // Between a run's start and the next one's, titles keep the values they
  // show rather than blinking.
  const [shown, setShown] = useState(run.start);
  if (run.start && run.start !== shown) setShown(run.start);
  const start = run.start ?? shown;
  return useMemo<WidgetContext>(() => {
    const started = new Map((start?.parameters ?? []).map((p) => [p.name, p]));
    const values = new Map(
      (start?.parameters ?? []).map((p) => [
        p.name,
        // A required select with no value takes its first option once it is in.
        p.value ?? lists[p.name]?.value ?? p.value,
      ]),
    );
    return {
      ws,
      dashboard,
      texts: Object.fromEntries(
        Object.entries(parameters ?? {}).map(([name, p]) => {
          const s = started.get(name);
          const text = s
            ? parameterText(
                {
                  type: p.type,
                  value: values.get(name),
                  required: p.type === "select" && !!p.required,
                  window: s.window,
                },
                lists[name],
              )
            : PENDING;
          return [name, text];
        }),
      ),
      parameters: Object.fromEntries(
        Object.entries(parameters ?? {}).map(([name, p]) => [
          name,
          {
            label: p.label ?? name,
            type: p.type,
            value: values.get(name),
            window: started.get(name)?.window,
            ...(p.type === "dimension"
              ? {
                  model: p.model,
                  dimension: p.dimension,
                  multiple: p.multiple ?? false,
                }
              : {}),
          },
        ]),
      ),
      select,
      ask,
      views,
      onView,
      filters,
      pick,
      drill,
    };
  }, [
    ws,
    dashboard,
    parameters,
    start,
    lists,
    select,
    ask,
    views,
    onView,
    filters,
    pick,
    drill,
  ]);
}

/**
 * Takes out of the search the values a narrowed list stops offering, once the
 * run lists what it offers: stores of a region no longer chosen.
 */
export function usePruning(
  search: DashboardSearch,
  parameters: Record<string, ParameterSpec> | undefined,
  run: RunView,
  setSearch: (next: DashboardSearch) => void,
) {
  const { start, parameters: lists, listed } = run;
  useEffect(() => {
    const next = pruned(search, parameters ?? {}, {
      start,
      parameters: lists,
      listed,
    });
    if (next) setSearch(next);
  }, [search, parameters, start, lists, listed, setSearch]);
}

/**
 * The dashboard as a turn of the assistant sends it: its name and version,
 * the parameters the address sets and the widget asked about. Only the file's
 * own parameters go, and only values short enough for the server to take.
 */
export function pageContext(
  dashboard: Dashboard,
  search: DashboardSearch,
  widget: string | null,
): DashboardPageContext {
  const declared = Object.keys(dashboard.spec.parameters ?? {});
  const fits = (value: unknown) =>
    typeof value !== "string" || value.length <= 200;
  const params = Object.fromEntries(
    Object.entries(runParams(search)).filter(
      ([name, value]) =>
        declared.includes(name) &&
        (Array.isArray(value) ? value.every(fits) : fits(value)),
    ),
  ) as DashboardPageContext["params"];
  const drilled = Object.fromEntries(
    Object.entries(runDrills(search)).filter(([, steps]) =>
      steps.every((s) => fits(s.value)),
    ),
  );
  // As the server takes them: ten at most.
  const filters = runFilters(search)
    .filter((f) => f.values.every(fits))
    .slice(0, 10);
  return {
    page: "dashboard",
    name: dashboard.name,
    version: dashboard.version,
    params,
    ...(filters.length > 0 && { filters }),
    ...(Object.keys(drilled).length > 0 && { drill: drilled }),
    widget,
  };
}

/** Compute starting, and a run that could not go on, with a way to try again. */
export function RunBanners({
  run,
}: {
  run: RunView & { refresh: () => void };
}) {
  const notes = (run.start?.parameters ?? []).filter((p) => p.note);
  return (
    <>
      {notes.map((p) => (
        <Banner key={p.name}>
          <Info className="size-3.5 shrink-0" aria-hidden />
          <span>{p.note}</span>
        </Banner>
      ))}
      {run.running && run.waiting.length > 0 && (
        <Banner>
          <Loader2 className="size-3.5 shrink-0 animate-spin" aria-hidden />
          <span>
            Compute is starting. {plural(run.waiting.length, "widget")}{" "}
            {run.waiting.length === 1 ? "waits" : "wait"} for it.
          </span>
        </Banner>
      )}
      {run.error && (
        <div
          role="alert"
          className="flex items-center gap-2 rounded-md border border-[var(--status-failed)]/40 bg-[var(--status-failed)]/10 px-3 py-2 text-xs text-text-secondary"
        >
          <AlertTriangle
            className="size-3.5 shrink-0 text-[var(--status-failed)]"
            aria-hidden
          />
          <span className="min-w-0 flex-1">{run.error.message}</span>
          <Button
            variant="outline"
            size="sm"
            className="h-7 shrink-0 text-xs"
            onClick={run.refresh}
          >
            Try again
          </Button>
        </div>
      )}
    </>
  );
}

function Banners({
  ws,
  dashboard,
  run,
}: {
  ws: string;
  dashboard: Dashboard;
  run: RunView & { refresh: () => void };
}) {
  const isOwner = useIsOwner(ws);
  return (
    <>
      {isOwner && dashboard.status === "published" && dashboard.has_draft && (
        <Banner>
          <PenLine className="size-3.5 shrink-0" aria-hidden />
          <span>
            Unpublished changes wait in a draft.{" "}
            <Link
              to="/$ws/dashboards/$dashboard/edit"
              params={{ ws, dashboard: dashboard.name }}
              className="text-[var(--link)] underline"
            >
              Review and publish them
            </Link>
          </span>
        </Banner>
      )}
      {dashboard.managed && (
        <Banner>
          <GitBranch className="size-3.5 shrink-0" aria-hidden />
          <span>
            Managed in git
            {dashboard.source_id && (
              <>
                {" "}
                as <span className="font-mono">{dashboard.source_id}</span>
              </>
            )}
            . Change it by changing its file there and applying it.
          </span>
        </Banner>
      )}
      {dashboard.draft && (
        <Banner>
          <span>
            <strong className="font-semibold">Draft.</strong> Nobody has
            published this dashboard, so only writers can see it.
          </span>
        </Banner>
      )}
      {(dashboard.draft || isOwner) && <McpDraftBanner dashboard={dashboard} />}
      <RunBanners run={run} />
    </>
  );
}

function Loaded({ ws, dashboard }: { ws: string; dashboard: Dashboard }) {
  const search = useSearch({ from: "/$ws/dashboards/$dashboard" });
  const navigate = useNavigate();
  // Present mode is not part of the request, so entering it runs nothing.
  const request = useMemo(() => ({ params: runParams(search) }), [search]);
  const spec = dashboard.spec;
  // A link to one widget opens its tab; choosing a tab then puts it in the address.
  const [linked] = useState(() =>
    window.location.hash.replace(/^#widget-/, ""),
  );
  const tab = openTab(spec.tabs, search.tab, linked);
  const visible = useMemo(() => (tab ? dataWidgetIds(tab.rows) : null), [tab]);
  const filters = useMemo(() => runFilters(search), [search]);
  const widgets = useMemo(() => allWidgets(spec), [spec]);
  const drills = useMemo(() => runDrills(search), [search]);
  const [views, onView] = useTableViews(JSON.stringify([request, filters]));
  const viewed = useViews(views, drills);
  const run = useDashboardRun(
    ws,
    dashboard.name,
    request,
    true,
    visible,
    viewed,
    { filters, widgets },
  );
  const present = search.present === true;
  const minutes =
    typeof search.refresh === "number" ? search.refresh : undefined;
  useAutoRefresh(present ? minutes : undefined, run.refresh);

  const setSearch = useCallback(
    (next: DashboardSearch, replace = true) => {
      void navigate({
        to: "/$ws/dashboards/$dashboard",
        params: { ws, dashboard: dashboard.name },
        search: next,
        replace,
      });
    },
    [navigate, ws, dashboard.name],
  );
  usePruning(search, spec.parameters, run, setSearch);

  // A click or a brush sets parameters and filters. Choosing what the file
  // sets leaves the URL, as the filter bar does.
  const pick = useCallback(
    (targets: Targets, marks: Mark[], add: boolean) =>
      setSearch(applyMarks(search, spec.parameters, targets, marks, add)),
    [spec.parameters, search, setSearch],
  );
  const select = useCallback(
    (name: string, value: Cell | Exclude<Cell, null>[]) =>
      setSearch(withSelection(search, spec.parameters, name, value)),
    [spec.parameters, search, setSearch],
  );
  const drill = useMemo(
    () => ({
      steps: drills,
      set: (widget: string, steps: DrillStep[]) => {
        // Another level has other columns, so a table's order goes.
        onView(widget, null);
        setSearch(withDrill(search, widget, steps));
      },
    }),
    [drills, search, setSearch, onView],
  );
  // The assistant reads which dashboard this is, with its filters, from the
  // page as each turn starts; a widget asked about stays picked until the
  // panel closes.
  const { dashboardRef, openPanel, open: assistantOpen } = useAssistant();
  const [asked, setAsked] = useState<string | null>(null);
  if (asked && !assistantOpen) setAsked(null);
  const assistantContext = useMemo(
    () => pageContext(dashboard, search, asked),
    [dashboard, search, asked],
  );
  useEffect(() => {
    dashboardRef.current = () => assistantContext;
    return () => {
      dashboardRef.current = null;
    };
  }, [dashboardRef, assistantContext]);
  const ask = useCallback(
    (widget: string, title: string) => {
      setAsked(widget);
      openPanel(`About “${title}”: `);
    },
    [openPanel],
  );

  // A link out of a widget. Another dashboard is told where it was come from,
  // by this one's title as it reads now.
  const router = useRouter();
  const named = useRef(spec.title);
  const [came] = useState(
    () => router.state.location.state as { from?: string },
  );
  const follow = useCallback(
    (way: Way) => {
      const state = { from: named.current };
      if (way.dashboard !== undefined) {
        void navigate({
          to: "/$ws/dashboards/$dashboard",
          params: { ws, dashboard: way.dashboard },
          search: way.search as DashboardSearch,
          state: state as never,
        });
      } else if (way.href.startsWith("/")) {
        router.history.push(way.href, state);
      } else {
        window.open(way.href, "_blank", "noopener,noreferrer");
      }
    },
    [navigate, router, ws],
  );
  const base = useWidgetContext(
    ws,
    dashboard.name,
    spec.parameters,
    run,
    select,
    ask,
    views,
    onView,
    filters,
    pick,
    drill,
  );
  const linking = useMemo(() => ({ ...base, follow }), [base, follow]);
  const [context, sheet] = useRecords(
    linking,
    widgets,
    dashboard.name,
    request,
    filters,
  );
  const title = interpolate(spec.title, context.texts ?? {});
  useEffect(() => {
    named.current = title;
  }, [title]);

  // A copied link to one widget lands on it.
  useEffect(() => {
    const id = window.location.hash.slice(1);
    if (id.startsWith("widget-")) document.getElementById(id)?.scrollIntoView();
  }, []);

  // Leaving present mode, by its button, Escape or Back, leaves full screen.
  useEffect(() => {
    if (!present) exitFullscreen();
  }, [present]);

  function enterPresent() {
    enterFullscreen();
    // Pushed, so Back leaves present mode.
    setSearch({ ...search, present: true }, false);
  }

  function leavePresent() {
    const next = { ...search };
    delete next.present;
    delete next.refresh;
    setSearch(next);
  }

  function setRefresh(minutes: number | undefined) {
    const next = { ...search };
    if (minutes) next.refresh = minutes;
    else delete next.refresh;
    setSearch(next);
  }

  const banners = present ? (
    <RunBanners run={run} />
  ) : (
    <Banners ws={ws} dashboard={dashboard} run={run} />
  );
  const content = (rows: RowSpec[]) => (
    <div className="flex flex-col gap-4 p-4 md:p-6">
      {banners}
      {rows.map((row, i) => (
        <Row key={i} row={row} run={run} context={context} />
      ))}
    </div>
  );

  const page = (
    <div className="flex h-full flex-col">
      <PageHeader
        title={title}
        description={
          spec.description
            ? interpolate(spec.description, context.texts ?? {})
            : undefined
        }
        // Present mode is for an audience: whether a draft waits, or where the
        // file lives, is for the people who edit it.
        badge={present ? undefined : <DashboardBadges dashboard={dashboard} />}
        actions={
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-2xs text-text-tertiary">
            {/* A line of its own on a phone: beside three buttons it was
                squeezed to a word per line. */}
            <span className="basis-full sm:basis-auto">
              <RunStatus run={run} />
            </span>
            {came.from && (
              <Button
                variant="outline"
                size="sm"
                className="h-7 max-w-64 gap-1.5 text-xs"
                onClick={() => router.history.back()}
              >
                <ArrowLeft className="size-3.5 shrink-0" aria-hidden />
                <span className="truncate">Back to {came.from}</span>
              </Button>
            )}
            {!present && !dashboard.managed && (
              <Button
                asChild
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
              >
                <Link
                  to="/$ws/dashboards/$dashboard/edit"
                  params={{ ws, dashboard: dashboard.name }}
                >
                  <PenLine className="size-3.5" aria-hidden />
                  Edit
                </Link>
              </Button>
            )}
            {present && (
              <RefreshEvery minutes={minutes} onChange={setRefresh} />
            )}
            <Button
              variant="outline"
              size="sm"
              className="h-7 gap-1.5 text-xs"
              onClick={run.refresh}
              disabled={run.running}
            >
              <RefreshCw className="size-3.5" aria-hidden />
              Refresh
            </Button>
            {present ? (
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={leavePresent}
                aria-label="Exit present mode"
              >
                <X className="size-3.5" aria-hidden />
                Exit
              </Button>
            ) : (
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                onClick={enterPresent}
              >
                <Presentation className="size-3.5" aria-hidden />
                Present
              </Button>
            )}
          </div>
        }
      />
      <DashboardFilters
        ws={ws}
        parameters={spec.parameters ?? {}}
        lists={run.parameters}
        search={search}
        onChange={setSearch}
      />
      {tab ? (
        <Tabs
          value={tab.id}
          // Opening a tab runs its queries, so arrows move focus and Enter opens.
          activationMode="manual"
          onValueChange={(id) => setSearch({ ...search, tab: id })}
          className="flex min-h-0 flex-1 flex-col"
        >
          <TabStrip tabs={spec.tabs!} open={tab.id} texts={context.texts} />
          {spec.tabs!.map((t) => (
            <TabsContent
              key={t.id}
              value={t.id}
              className="mt-0 min-h-0 flex-1 overflow-auto focus-visible:ring-inset focus-visible:ring-offset-0"
            >
              {content(t.rows)}
            </TabsContent>
          ))}
        </Tabs>
      ) : (
        <div className="min-h-0 flex-1 overflow-auto">
          {content(spec.rows ?? [])}
        </div>
      )}
      {sheet}
    </div>
  );

  if (!present) return page;
  // Present mode: the dashboard alone, over the whole window. A modal keeps
  // focus inside and Escape leaves it.
  return (
    <DialogPrimitive.Root
      open
      onOpenChange={(open) => {
        if (!open) leavePresent();
      }}
    >
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          className="fixed inset-0 z-40 bg-[var(--bg-canvas)] focus:outline-none"
          aria-describedby={undefined}
          onEscapeKeyDown={(e) => {
            // Escape first puts away what a chart is reading out.
            if ((e.target as Element).closest?.("[data-reading]")) {
              e.preventDefault();
            }
          }}
        >
          <DialogPrimitive.Title className="sr-only">
            {title}, presented
          </DialogPrimitive.Title>
          {page}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

/** One dashboard, run as the person viewing it. */
export function DashboardPage() {
  const { ws, dashboard: name } = useParams({
    from: "/$ws/dashboards/$dashboard",
  });
  const { data, isLoading, error } = useDashboard(ws, name);

  if (isLoading) {
    return (
      <div className="space-y-4 p-6">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  }
  if (!data) {
    const missing = error instanceof ApiError && error.status === 404;
    return (
      <EmptyState
        icon={LayoutDashboard}
        title={
          missing
            ? `No dashboard called ${name}`
            : "This dashboard could not be read"
        }
        description={
          missing
            ? "It may have been deleted, or not published yet."
            : error instanceof Error
              ? error.message
              : undefined
        }
        action={
          <Link
            to="/$ws/dashboards"
            params={{ ws }}
            className="text-xs text-[var(--link)] underline"
          >
            Every dashboard
          </Link>
        }
      />
    );
  }
  // Keyed by name, so following a link to another dashboard starts afresh.
  return <Loaded key={data.name} ws={ws} dashboard={data} />;
}
