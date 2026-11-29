import type {
  Cell,
  ParameterSpec,
  ParameterType,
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
 * with its refresh interval in minutes as `?refresh=15`. A list, of several
 * values or a range's two ends, is written as JSON: `?p.weeks=[20,40]`.
 */
export type DashboardSearch = Record<string, ParameterValue>;

const PREFIX = "p.";
/** The most values a list parameter holds, as the server takes them. */
export const MAX_VALUES = 100;

function isScalar(value: unknown): value is Scalar {
  return (
    typeof value === "string" ||
    typeof value === "number" ||
    typeof value === "boolean"
  );
}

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
    if (!key.startsWith(PREFIX) || key.length === PREFIX.length) continue;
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

export function searchKey(name: string): string {
  return `${PREFIX}${name}`;
}

/** Whether the URL sets any parameter. */
export function hasParameters(search: DashboardSearch): boolean {
  return Object.keys(search).some((key) => key.startsWith(PREFIX));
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

/** How many of a list's values a line of text names before counting the rest. */
const NAMED = 3;

/**
 * A parameter's value as a line of text reads it: a list as its first values
 * and how many more, a range as its two ends, a switch as on or off.
 */
export function valueText(type: ParameterType, value: unknown): string {
  if (type === "boolean") return value ? "on" : "off";
  if (type === "range" && Array.isArray(value) && value.length === 2) {
    return `${value[0]}–${value[1]}`;
  }
  if (Array.isArray(value)) {
    const shown = value.slice(0, NAMED).map(String).join(", ");
    return value.length > NAMED
      ? `${shown} and ${value.length - NAMED} more`
      : shown;
  }
  return String(value);
}

/** The search without its parameters; present mode and its refresh stay. */
export function withoutParameters(search: DashboardSearch): DashboardSearch {
  return Object.fromEntries(
    Object.entries(search).filter(([key]) => !key.startsWith(PREFIX)),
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
