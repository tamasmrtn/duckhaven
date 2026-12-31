import type {
  Cell,
  CrossFilter,
  DrillStep,
  ParameterSpec,
  RunParameter,
  RunStart,
  SkipReason,
} from "@/types/dashboard";

type Scalar = string | number | boolean;

/** A parameter's value: one, a list of them, or null for no filter. */
export type ParameterValue = Scalar | Scalar[] | null;

/**
 * A dashboard's view as the URL holds it, so it can be bookmarked and shared:
 * each parameter as `?p.period=last_7_days`, where a value of null asks for no
 * filter where the file sets a default, and present mode as `?present=true`
 * with its refresh interval in minutes as `?refresh=15`, and the open tab as
 * `?tab=detail`. A list, of several
 * values or a range's two ends, is written as JSON: `?p.weeks=[20,40]`. A
 * filter a click made on a dimension no parameter covers is
 * `?x.sales.country=NL`. How far a widget is drilled into is
 * `?d.<widget>=["NL",""]`: each step's value, then what it was broken down by,
 * empty for the file's next level.
 */
export type DashboardSearch = Record<string, ParameterValue>;

const PREFIX = "p.";
/** A filter of its own, on a model's dimension: `x.<model>.<dimension>`. */
const CROSS = "x.";
const CROSS_KEY = /^x\.([^.]+)\.(.+)$/;
/** A widget's drill: `d.<widget>`. */
const DRILL = "d.";
const DRILL_KEY = /^d\.([a-z][a-z0-9_]*)$/;
/** The most steps into one widget, as the server takes them. */
export const MAX_DRILL = 5;
/** A window picked by its dates, both in it. */
export const DATES = /^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$/;
/** The most values a list parameter holds, as the server takes them. */
export const MAX_VALUES = 100;

function isScalar(value: unknown): value is Scalar {
  return (
    typeof value === "string" ||
    typeof value === "number" ||
    typeof value === "boolean"
  );
}

/** A tab's id, as the file format takes it. */
const TAB_ID = /^[a-z][a-z0-9_]*$/;

/** How often present mode can refresh, in minutes. */
export const REFRESH_MINUTES = [5, 15, 30, 60];

/** The view's entries of a URL's search; anything else is dropped. */
export function parseDashboardSearch(
  search: Record<string, unknown>,
): DashboardSearch {
  const out: DashboardSearch = {};
  for (const [key, value] of Object.entries(search)) {
    if (key === "present") {
      if (value === true) out.present = true;
      continue;
    }
    if (key === "refresh") {
      if (typeof value === "number" && REFRESH_MINUTES.includes(value)) {
        out.refresh = value;
      }
      continue;
    }
    if (key === "tab") {
      if (typeof value === "string" && TAB_ID.test(value)) out.tab = value;
      continue;
    }
    if (DRILL_KEY.test(key)) {
      if (
        Array.isArray(value) &&
        value.length % 2 === 0 &&
        value.length <= MAX_DRILL * 2 &&
        value.every((v, i) =>
          i % 2 ? typeof v === "string" : v === null || isScalar(v),
        )
      ) {
        out[key] = value as Scalar[];
      }
      continue;
    }
    const crossed = CROSS_KEY.test(key);
    if (!crossed && (!key.startsWith(PREFIX) || key.length === PREFIX.length)) {
      continue;
    }
    if (
      crossed &&
      (value === null || (Array.isArray(value) && !value.length))
    ) {
      continue;
    }
    if (value === null || isScalar(value)) {
      out[key] = value;
    } else if (
      Array.isArray(value) &&
      value.length <= MAX_VALUES &&
      value.every(isScalar)
    ) {
      out[key] = value;
    }
  }
  return out;
}

/** The URL's parameters as a run request's `params`. */
export function runParams(search: DashboardSearch): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(search)
      .filter(([key]) => key.startsWith(PREFIX))
      .map(([key, value]) => [key.slice(PREFIX.length), value]),
  );
}

/** The URL's filters as a run request's `filters`. */
export function runFilters(search: DashboardSearch): CrossFilter[] {
  return Object.keys(search)
    .sort()
    .flatMap((key) => {
      const found = CROSS_KEY.exec(key);
      const value = search[key];
      if (!found || value === null || value === undefined) return [];
      const [, model, dimension] = found;
      return [{ model, dimension, values: [value].flat() }];
    });
}

/** The URL's drills as steps, by widget id. */
export function runDrills(
  search: DashboardSearch,
): Record<string, DrillStep[]> {
  const out: Record<string, DrillStep[]> = {};
  for (const [key, value] of Object.entries(search)) {
    const widget = DRILL_KEY.exec(key)?.[1];
    if (!widget || !Array.isArray(value)) continue;
    const steps: DrillStep[] = [];
    for (let i = 0; i + 1 < value.length; i += 2) {
      const by = String(value[i + 1]);
      steps.push({ value: value[i], ...(by && { by }) });
    }
    if (steps.length) out[widget] = steps;
  }
  return out;
}

/** The search with one widget drilled as far as `steps`. */
export function withDrill(
  search: DashboardSearch,
  widget: string,
  steps: DrillStep[],
): DashboardSearch {
  const next = { ...search };
  if (steps.length === 0) delete next[`${DRILL}${widget}`];
  else {
    next[`${DRILL}${widget}`] = steps.flatMap((s) => [
      s.value,
      s.by ?? "",
    ]) as Scalar[];
  }
  return next;
}

/** The search with one dimension filtered to `values`, or not at all. */
export function withCrossFilter(
  search: DashboardSearch,
  model: string,
  dimension: string,
  values: Scalar[],
): DashboardSearch {
  const key = `${CROSS}${model}.${dimension}`;
  const next = { ...search };
  if (values.length === 0) delete next[key];
  else next[key] = values.length === 1 ? values[0] : values;
  return next;
}

export function searchKey(name: string): string {
  return `${PREFIX}${name}`;
}

const filtering = (key: string) =>
  key.startsWith(PREFIX) || key.startsWith(CROSS);

/** Whether the URL sets any parameter or filter. */
export function hasParameters(search: DashboardSearch): boolean {
  return Object.keys(search).some(filtering);
}

/**
 * The search with one parameter set, or taken out of the URL when `value` is
 * undefined, so the file's default applies.
 */
export function withParameter(
  search: DashboardSearch,
  name: string,
  value: ParameterValue | undefined,
): DashboardSearch {
  const next = { ...search };
  if (value === undefined) delete next[searchKey(name)];
  else next[searchKey(name)] = value;
  return next;
}

/**
 * Whether two values of a dimension parameter choose the same rows: a list is
 * a set, so its order does not count, and one value is a list of one.
 */
export function sameChoice(a: unknown, b: unknown): boolean {
  if (!Array.isArray(a) && !Array.isArray(b)) return a === b;
  const set = (v: unknown) =>
    new Set((Array.isArray(v) ? v : v == null ? [] : [v]).map(String));
  const x = set(a);
  const y = set(b);
  return x.size === y.size && [...x].every((v) => y.has(v));
}

/**
 * The search with a dimension parameter set from a click on a bar, to one
 * value or, for a parameter that holds several, a list. Choosing what the file
 * sets leaves the URL, as the filter bar does.
 */
export function withSelection(
  search: DashboardSearch,
  parameters: Record<string, ParameterSpec> | undefined,
  name: string,
  value: Cell | Scalar[],
): DashboardSearch {
  const param = parameters?.[name];
  const fallback = param?.type === "dimension" ? (param.default ?? null) : null;
  return withParameter(
    search,
    name,
    sameChoice(value, fallback) ? undefined : value,
  );
}

/** What a run has listed for its filters, as `useDashboardRun` keeps it. */
export interface Listed {
  start: RunStart | null;
  parameters: Record<string, RunParameter>;
  /** The parameters the run has listed so far. */
  listed: string[];
}

/**
 * Whether another filter narrows a parameter's list: a select whose query
 * binds one, or a dimension beside another set on the same model.
 */
function narrowed(
  name: string,
  parameters: Record<string, ParameterSpec>,
  values: Map<string, unknown>,
): boolean {
  const param = parameters[name];
  if (param?.type === "select") {
    return Object.keys(param.options.params ?? {}).length > 0;
  }
  if (param?.type !== "dimension") return false;
  return Object.entries(parameters).some(
    ([other, p]) =>
      other !== name &&
      p.type === "dimension" &&
      p.model === param.model &&
      values.get(other) != null,
  );
}

/**
 * The search without the values a narrowed list no longer offers, or null
 * when it holds none of them. Choosing another region leaves stores of the
 * last one chosen, which would filter the view to nothing.
 *
 * A list cut at 1,000, or one that could not be read, cannot say what it
 * lacks, so it takes nothing out; nor does a list no other filter narrows,
 * whose value stays as the address gives it.
 */
export function pruned(
  search: DashboardSearch,
  parameters: Record<string, ParameterSpec>,
  run: Listed,
): DashboardSearch | null {
  const values = new Map(
    (run.start?.parameters ?? []).map((p) => [p.name, p.value]),
  );
  let next: DashboardSearch | null = null;
  for (const name of run.listed) {
    const param = parameters[name];
    const list = run.parameters[name];
    const held = search[searchKey(name)];
    if (held == null || !param || !list?.options || list.truncated) continue;
    if (!narrowed(name, parameters, values)) continue;
    const offered = new Set(list.options.map((o) => String(o.value)));
    const all = Array.isArray(held) ? held : [held];
    const kept = all.filter((v) => offered.has(String(v)));
    if (kept.length === all.length) continue;
    const value = Array.isArray(held) && kept.length > 0 ? kept : null;
    const fallback =
      param.type === "dimension" || param.type === "select"
        ? (param.default ?? null)
        : null;
    // A required select left with nothing goes back to its first option.
    const required = param.type === "select" && param.required === true;
    next = withParameter(
      next ?? search,
      name,
      required || sameChoice(value, fallback) ? undefined : value,
    );
  }
  return next;
}

/** The search without its filters; the tab, present mode and its refresh stay. */
export function withoutParameters(search: DashboardSearch): DashboardSearch {
  return Object.fromEntries(
    Object.entries(search).filter(([key]) => !filtering(key)),
  );
}

/** The time windows a time_range parameter offers, in the order they are listed. */
export const TIME_PRESETS: [string, string][] = [
  ["today", "Today"],
  ["last_7_days", "Last 7 days"],
  ["last_30_days", "Last 30 days"],
  ["last_90_days", "Last 90 days"],
  ["last_12_months", "Last 12 months"],
  ["week_to_date", "Week to date"],
  ["month_to_date", "Month to date"],
  ["quarter_to_date", "Quarter to date"],
  ["year_to_date", "Year to date"],
  ["last_week", "Last week"],
  ["last_month", "Last month"],
  ["last_quarter", "Last quarter"],
  ["last_year", "Last year"],
];

/** Why a widget was not filtered by a parameter, completing "Not filtered by X: …". */
export const SKIP_REASONS: Record<SkipReason, string> = {
  ignored: "this widget is set to ignore it",
  own_dimension: "it is what this widget breaks down by",
  other_model: "this widget reads another model",
  unreachable: "this widget's metrics are not linked to it",
  not_bound: "this widget's SQL does not use it",
  sql_only: "only an SQL widget can use it",
};
