import {
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import { ApiError } from "@/api/client";
import { dashboardsApi } from "@/api/dashboards";
import type {
  CrossFilter,
  DashboardRunRequest,
  DrillStep,
  RunDone,
  RunEvent,
  RunParameter,
  RunStart,
  RunWidget,
  TableView,
  WidgetSpec,
} from "@/types/dashboard";
import { whyNot } from "./crossFilter";

/** One widget's place on the page: its latest answer, and whether a run is answering it now. */
export interface WidgetSlot {
  event: RunWidget | null;
  /** A run is under way for it. With an `event`, what shows is stale. */
  pending: boolean;
  /** The request whose run answered it. */
  key?: string;
}

export interface RunView {
  running: boolean;
  start: RunStart | null;
  widgets: Record<string, WidgetSlot>;
  /** The widgets waiting for compute to start. */
  waiting: string[];
  /**
   * What fills each filter, by parameter: the latest run's, or until it sends
   * its own, the run's before, so a list does not empty while a run starts.
   */
  parameters: Record<string, RunParameter>;
  /** The parameters this run has listed so far. */
  listed: string[];
  done: RunDone | null;
  /** Why the view could not run, or stopped. */
  error: { message: string; code?: string } | null;
  /**
   * The latest run's request: whether it named its widgets or listed filters,
   * and each table's view as text.
   */
  asked?: {
    key?: string;
    some: boolean;
    lists: boolean;
    views?: Record<string, string>;
  };
  /** The request whose run last listed what fills the filters. */
  listsKey?: string;
}

type Action =
  | {
      kind: "begin";
      key?: string;
      widgets?: string[];
      lists?: boolean;
      views?: Record<string, string>;
    }
  | { kind: "idle" }
  | { kind: "event"; event: RunEvent }
  | { kind: "fail"; message: string; code?: string }
  | { kind: "closed" };

const INITIAL: RunView = {
  running: false,
  start: null,
  widgets: {},
  waiting: [],
  parameters: {},
  listed: [],
  done: null,
  error: null,
};

const NO_VIEWS: Record<string, TableView> = {};

function settle(widgets: Record<string, WidgetSlot>) {
  return Object.fromEntries(
    Object.entries(widgets).map(([id, slot]) => [
      id,
      { ...slot, pending: false },
    ]),
  );
}

export function reduce(view: RunView, action: Action): RunView {
  switch (action.kind) {
    case "begin":
      // What an earlier run answered stays on screen, marked stale while this
      // one is to answer it again.
      return {
        ...INITIAL,
        running: true,
        parameters: view.parameters,
        listsKey: view.listsKey,
        asked: {
          key: action.key,
          some: action.widgets !== undefined,
          lists: action.lists ?? true,
          views: action.views,
        },
        widgets: Object.fromEntries(
          Object.entries(view.widgets).map(([id, slot]) => [
            id,
            { ...slot, pending: action.widgets?.includes(id) ?? true },
          ]),
        ),
      };
    case "idle":
      // Everything on screen is answered already, such as a tab seen before.
      return {
        ...view,
        running: false,
        waiting: [],
        widgets: settle(view.widgets),
        error: null,
      };
    case "event": {
      const event = action.event;
      switch (event.type) {
        case "start": {
          // A run of some widgets, as a tab's is, keeps the others' answers.
          const widgets: Record<string, WidgetSlot> = view.asked?.some
            ? { ...view.widgets }
            : {};
          for (const id of event.widgets) {
            widgets[id] = {
              event: view.widgets[id]?.event ?? null,
              key: view.widgets[id]?.key,
              pending: true,
            };
          }
          // A parameter the file no longer has lists nothing.
          const names = new Set(event.parameters.map((p) => p.name));
          const parameters = Object.fromEntries(
            Object.entries(view.parameters).filter(([name]) => names.has(name)),
          );
          return { ...view, start: event, widgets, parameters };
        }
        case "compute":
          return { ...view, waiting: event.widgets };
        case "parameter":
          return {
            ...view,
            parameters: { ...view.parameters, [event.name]: event },
            listed: [...view.listed, event.name],
          };
        case "widget":
          return {
            ...view,
            widgets: {
              ...view.widgets,
              [event.id]: {
                event,
                pending: false,
                key: slotKey(view.asked?.key, view.asked?.views?.[event.id]),
              },
            },
            waiting: view.waiting.filter((id) => id !== event.id),
          };
        case "done":
          return {
            ...view,
            running: false,
            done: event,
            waiting: [],
            listsKey: view.asked?.lists ? view.asked.key : view.listsKey,
          };
        case "error":
          return {
            ...view,
            running: false,
            waiting: [],
            widgets: settle(view.widgets),
            error: { message: event.message },
          };
      }
      return view;
    }
    case "fail":
      return {
        ...view,
        running: false,
        waiting: [],
        widgets: settle(view.widgets),
        error: { message: action.message, code: action.code },
      };
    case "closed":
      if (!view.running) return view;
      // The stream ended without saying it was done: the connection dropped.
      return {
        ...view,
        running: false,
        waiting: [],
        widgets: settle(view.widgets),
        error: {
          message:
            "The connection closed before every widget was answered. Refresh to try again.",
        },
      };
  }
}

/** The filters of their own that narrow what each widget reads, and so its answer. */
export interface Crossed {
  filters: CrossFilter[];
  widgets: WidgetSpec[];
}

const NOT_CROSSED: Crossed = { filters: [], widgets: [] };

/** Each widget's own filters as text, for those that have any. */
function concerns(
  { filters, widgets }: Crossed,
  views: Record<string, TableView>,
): Record<string, string> {
  return Object.fromEntries(
    widgets.flatMap((spec) => {
      // A drilled widget breaks down by other dimensions than its file says,
      // so any filter of its model may narrow it.
      const drilled = !!views[spec.id]?.drill?.length;
      const own = filters.filter((f) =>
        drilled ? spec.query?.model === f.model : whyNot(spec, f) === null,
      );
      return own.length ? [[spec.id, JSON.stringify(own)]] : [];
    }),
  );
}

/** What an answer is kept under: its run's request, and its widget's own view. */
function slotKey(key: string | undefined, view: string | undefined) {
  return key === undefined ? undefined : key + (view ?? "");
}

/** A preview to run, by id, and the hash of the file it holds. */
export interface PreviewTarget {
  preview: string;
  hash: string;
}

/** Each widget's view, and how far it is drilled into, as one. */
export function useViews(
  tables: Record<string, TableView>,
  drills: Record<string, DrillStep[]>,
): Record<string, TableView> {
  return useMemo(() => {
    const out = { ...tables };
    for (const [id, drill] of Object.entries(drills)) {
      out[id] = { ...out[id], drill };
    }
    return out;
  }, [tables, drills]);
}

/**
 * The order, search and page a viewer chose for each table. Choosing other
 * filters keeps the order and search, and goes back to the first page; a null
 * view forgets the table's.
 */
export function useTableViews(filters: string) {
  const [state, setState] = useState({ filters, views: NO_VIEWS });
  if (state.filters !== filters) {
    setState({
      filters,
      views: Object.fromEntries(
        Object.entries(state.views).map(([id, v]) => [id, { ...v, page: 1 }]),
      ),
    });
  }
  const setView = useCallback(
    (widget: string, view: TableView | null) =>
      setState((s) => {
        const views = { ...s.views };
        if (view) views[widget] = view;
        else delete views[widget];
        return { ...s, views };
      }),
    [],
  );
  return [state.views, setView] as const;
}

/**
 * Run a dashboard, by name, or a preview as the signed-in person and follow
 * its event stream.
 *
 * It runs when the page opens and again whenever `request` changes, or a
 * preview's file does; `refresh` runs it once more. Leaving the page, or
 * starting another run, closes the stream, which cancels the server's queries
 * still running.
 *
 * `visible` names the widgets on screen, for a dashboard with tabs, and null
 * runs them all. Only those not yet answered for this request run, so going
 * back to a tab runs nothing, sorting a table in `views` runs that table, and a
 * filter in `crossed` runs the widgets it narrows.
 */
export function useDashboardRun(
  ws: string,
  target: string | PreviewTarget | null,
  request: DashboardRunRequest,
  enabled = true,
  visible: string[] | null = null,
  views: Record<string, TableView> = NO_VIEWS,
  crossed: Crossed = NOT_CROSSED,
) {
  const [view, dispatch] = useReducer(reduce, INITIAL);
  const [generation, rerun] = useReducer((n: number) => n + 1, 0);
  const body = JSON.stringify(request);
  const name = typeof target === "string" ? target : null;
  const preview = target && typeof target !== "string" ? target.preview : null;
  const hash = target && typeof target !== "string" ? target.hash : null;
  const shown = visible === null ? null : JSON.stringify(visible);
  const viewed = JSON.stringify(views);
  const filtered = JSON.stringify(crossed.filters);
  const concerned = JSON.stringify(concerns(crossed, views));
  // Read by the effect below, which a change of tab runs and an answer must
  // not; this effect comes first, so it holds the view as rendered.
  const held = useRef(view);
  useEffect(() => {
    held.current = view;
  });

  useEffect(() => {
    if (!enabled || !ws || !(name || preview)) return;
    const key = JSON.stringify([ws, name, preview, hash, body, generation]);
    const request = JSON.parse(body) as DashboardRunRequest;
    const chosen = JSON.parse(viewed) as Record<string, TableView>;
    const filters = JSON.parse(filtered) as CrossFilter[];
    if (filters.length > 0) request.filters = filters;
    // A widget's answer depends on its table's view and on the filters that
    // narrow it.
    const texts: Record<string, string> = JSON.parse(concerned);
    for (const [id, v] of Object.entries(chosen)) {
      texts[id] = JSON.stringify(v) + (texts[id] ?? "");
    }
    let widgets: string[] | undefined;
    let lists = true;
    const { widgets: slots, listsKey, asked } = held.current;
    // The widgets an answer may already be held for: those on screen, or all
    // of them when only a table's view or a filter changed.
    const answerable =
      shown !== null
        ? (JSON.parse(shown) as string[])
        : asked?.key === key
          ? Object.keys(slots)
          : null;
    if (answerable !== null) {
      widgets = answerable.filter(
        (id) => slots[id]?.key !== slotKey(key, texts[id]),
      );
      lists = listsKey !== key;
      if (widgets.length === 0 && !lists) {
        dispatch({ kind: "idle" });
        return;
      }
      request.widgets = widgets;
      request.list_parameters = lists;
    }
    const sent = Object.entries(chosen).filter(
      ([id]) => widgets?.includes(id) ?? true,
    );
    if (sent.length > 0) request.view = Object.fromEntries(sent);
    const abort = new AbortController();
    dispatch({ kind: "begin", key, widgets, lists, views: texts });
    void (async () => {
      try {
        for await (const event of preview
          ? dashboardsApi.runPreview(ws, preview, request, abort.signal)
          : dashboardsApi.run(ws, name!, request, abort.signal)) {
          // A stream closed for a newer run may still hand over what it read.
          if (abort.signal.aborted) return;
          dispatch({ kind: "event", event });
        }
        if (!abort.signal.aborted) dispatch({ kind: "closed" });
      } catch (err) {
        if (abort.signal.aborted) return;
        dispatch(
          err instanceof ApiError
            ? { kind: "fail", message: err.message, code: err.code }
            : { kind: "fail", message: "The dashboard could not be run." },
        );
      }
    })();
    return () => abort.abort();
  }, [
    ws,
    name,
    preview,
    hash,
    body,
    enabled,
    generation,
    shown,
    viewed,
    filtered,
    concerned,
  ]);

  const refresh = useCallback(() => rerun(), []);
  return { ...view, refresh };
}
