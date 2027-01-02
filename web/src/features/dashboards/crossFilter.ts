import {
  CARTESIAN_TYPES,
  SHAPE_TYPES,
  type Cell,
  type ChartSpec,
  type CrossFilter,
  type ParameterSpec,
  type ParameterType,
  type RunColumn,
  type RunDrill,
  type RunWidget,
  type WidgetSpec,
} from "@/types/dashboard";
import {
  MAX_VALUES,
  withCrossFilter,
  withSelection,
  type DashboardSearch,
} from "./params";

/** A parameter as far as a click needs it. */
export interface Selectable {
  label: string;
  type: ParameterType;
  value: unknown;
  model?: string;
  dimension?: string;
  /** Holds several values, so a click can add one to the others. */
  multiple?: boolean;
}

/** What one mark or cell stands for: its value in each column it breaks down by. */
export type Mark = Record<string, Cell>;

/** What a click on one column's values filters by. */
export interface Target {
  /** The parameter it sets, or null for a filter of its own on a dimension. */
  parameter: string | null;
  model?: string;
  dimension?: string;
  label: string;
  multiple: boolean;
  /** What it is filtered to now: one value, a list of them, or null. */
  value: unknown;
}

/** By result column. */
export type Targets = Record<string, Target>;

/** What a widget does with a click on its marks. */
export interface Selection {
  targets: Targets;
  /** The values each column is filtered to, as a chart keys them. */
  chosen: Record<string, Set<string>>;
  /** Acts on marks: one from a click, several from a brush. A table gives the
   * row its mark stands in. */
  onPick: (marks: Mark[], add: boolean, row?: Mark) => void;
  /** Asks what to do with one mark, as a right-click does. */
  onAsk: (mark: Mark, row?: Mark) => void;
  /** Where a mark has records or links behind it. */
  through?: {
    takes: (mark: Mark, row?: Mark) => boolean;
    /** The columns a table makes buttons of, so that their menu can be opened. */
    columns: Set<string>;
  };
  /**
   * The column whose values can be drilled into, the level below, and what the
   * file says a click does.
   */
  drill?: {
    column: string;
    label: string | null;
    click: "filter" | "drill" | "none";
  };
}

/** Whether a click or a right-click on any of these marks does anything. */
export function actionable(selection: Selection, mark: Mark): boolean {
  return (
    pickable(selection.targets, [mark]).length > 0 ||
    (!!selection.drill && selection.drill.column in mark) ||
    !!selection.through?.takes(mark)
  );
}

/** Whether a value names what was summed into one rest, which no row holds. */
export const summed = (value: unknown) =>
  typeof value === "string" && /^Other( \(rest\))?$/.test(value);

/** A dimension as a result column names it, without its model or dataset. */
export const bare = (name: string) => name.slice(name.lastIndexOf(".") + 1);

/**
 * What a click on each of a widget's columns filters by.
 *
 * A query widget filters by the dimensions it breaks down by: through the
 * parameter over that model and dimension where the file declares one, else by
 * a filter of its own. The server never filters a widget by a dimension it
 * draws, so it keeps every value while the rest of the dashboard narrows. An
 * SQL widget sets only what its `interactions.set` names.
 */
export function clickTargets(
  spec: WidgetSpec,
  parameters: Record<string, Selectable>,
  filters: CrossFilter[],
): Targets {
  const out: Targets = {};
  if (spec.interactions?.click === "none") return out;
  const through = (name: string, p: Selectable): Target => ({
    parameter: name,
    label: p.label,
    multiple: p.multiple ?? false,
    value: p.value ?? null,
  });
  const query = spec.query;
  if (!query) {
    for (const [name, column] of Object.entries(spec.interactions?.set ?? {})) {
      const p = parameters[name];
      if (p) out[column] = through(name, p);
    }
    return out;
  }
  if (!query.model) return out;
  for (const dimension of query.dimensions ?? []) {
    const declared = Object.entries(parameters).find(
      ([, p]) =>
        p.type === "dimension" &&
        p.model === query.model &&
        p.dimension === dimension,
    );
    const filter = filters.find(
      (f) => f.model === query.model && f.dimension === dimension,
    );
    out[bare(dimension)] = declared
      ? through(...declared)
      : {
          parameter: null,
          model: query.model,
          dimension,
          label: bare(dimension),
          multiple: true,
          value: filter?.values ?? null,
        };
  }
  return out;
}

/** A widget as a drill left it: what it breaks down by now. */
export function drilledSpec(spec: WidgetSpec, drill?: RunDrill): WidgetSpec {
  if (!drill?.trail.length || !spec.query) return spec;
  return {
    ...spec,
    query: {
      ...spec.query,
      dimensions: drill.dimensions,
      grain: drill.grain ?? undefined,
    },
  };
}

/** Why an active filter of its own does not narrow a widget, or null where it does. */
export function whyNot(
  spec: WidgetSpec,
  filter: CrossFilter,
): "not_bound" | "other_model" | "own_dimension" | null {
  if (!spec.query) return "not_bound";
  if (spec.query.model !== filter.model) return "other_model";
  return spec.query.dimensions?.includes(filter.dimension)
    ? "own_dimension"
    : null;
}

/**
 * The columns whose chosen values a widget shows, by fading the rest of a
 * drawing or underlining a table's cells. A widget can break down by a column
 * it does not show, as a histogram does by what it takes a value each of.
 */
export function markedColumns(
  spec: WidgetSpec,
  event: RunWidget,
  asTable: boolean,
): string[] {
  if (event.state !== "ok") return [];
  const chart = event.chart;
  const drawings: readonly string[] = [...CARTESIAN_TYPES, ...SHAPE_TYPES];
  const named = (() => {
    if (asTable || !chart || !drawings.includes(chart.type)) {
      return (event.rows?.columns ?? [])
        .filter((c) => !c.hidden && !spec.column_options?.[c.name]?.hidden)
        .map((c) => c.name);
    }
    switch (chart.type) {
      // Each shape is a series; no point of the axis is a mark.
      case "radar":
        return [chart.series?.field];
      case "histogram":
        return [];
      case "treemap":
      case "sunburst":
        return chart.levels ?? [];
      // A query's sankey stages through its dimensions, whatever the two
      // columns it draws from are called.
      case "sankey":
        return spec.query?.dimensions?.map(bare) ?? chart.levels ?? [];
      case "heatmap":
        return [chart.x?.field, chart.y_category];
      default:
        return [
          chart.x?.field,
          chart.series?.field,
          chart.label,
          chart.facet?.field,
        ];
    }
  })();
  return named.filter((column): column is string => !!column);
}

const held = (value: unknown): Cell[] =>
  value === null || value === undefined
    ? []
    : ((Array.isArray(value) ? value : [value]) as Cell[]);

/** A value a filter can hold: a missing one names nothing. */
const names = (value: Cell | undefined) =>
  value !== null && value !== undefined && value !== "";

export function chosenOf(targets: Targets): Record<string, Set<string>> {
  return Object.fromEntries(
    Object.entries(targets).map(([column, t]) => [
      column,
      new Set(held(t.value).map(String)),
    ]),
  );
}

/** The columns of these marks that a click filters by. */
export function pickable(targets: Targets, marks: Mark[]): string[] {
  return Object.keys(targets).filter((column) =>
    marks.some((mark) => names(mark[column])),
  );
}

/** Whether a mark is outside what is chosen on one of its columns. */
export function isFaded(
  chosen: Record<string, Set<string>> | undefined,
  mark: Mark,
): boolean {
  return Object.entries(mark).some(([column, value]) => {
    const set = chosen?.[column];
    return !!set?.size && !set.has(String(value));
  });
}

/** What a click on a mark would do, for its tooltip, or undefined for nothing. */
export function clickHint(
  selection: Selection | undefined,
  mark: Mark,
): string | undefined {
  if (!selection) return undefined;
  const columns = pickable(selection.targets, [mark]);
  const { drill } = selection;
  const deeper = !!drill && mark[drill.column] !== undefined;
  const behind = !!selection.through?.takes(mark);
  if (deeper && drill.click === "drill" && drill.label) {
    return `Click to drill down to ${drill.label}`;
  }
  if (columns.length === 0) {
    if (!deeper) return behind ? "Click to see what is behind it" : undefined;
    return drill.click === "none"
      ? "Right-click to drill"
      : "Click to drill into it";
  }
  const label = columns.map((c) => selection.targets[c].label).join(" and ");
  const on = (column: string) =>
    selection.chosen[column]?.has(String(mark[column]));
  const only = columns.every((c) => on(c) && selection.chosen[c].size === 1);
  const click = only
    ? `Click to stop filtering by ${label}`
    : `Click to filter by ${label}`;
  const more = deeper
    ? "; right-click to drill"
    : behind
      ? "; right-click for more"
      : "";
  if (!columns.some((c) => selection.targets[c].multiple)) return click + more;
  return `${click}; Ctrl- or ⌘-click to ${columns.every(on) ? "take it out" : "add it"}${more}`;
}

/**
 * The search after marks are picked.
 *
 * A click filters by the mark's values, and on what is already the only choice
 * clears them. A Ctrl or Cmd click adds a value to those chosen, or takes it
 * out, where several can be held. A brush, with several marks, filters by all
 * of their values; a parameter that holds one value takes none of several.
 */
export function applyMarks(
  search: DashboardSearch,
  parameters: Record<string, ParameterSpec> | undefined,
  targets: Targets,
  marks: Mark[],
  add: boolean,
): DashboardSearch {
  const columns = pickable(targets, marks);
  const one = marks.length === 1 ? marks[0] : null;
  const same =
    !!one &&
    columns.every((column) => {
      const now = held(targets[column].value);
      return now.length === 1 && String(now[0]) === String(one[column]);
    });
  let next = search;
  for (const column of columns) {
    const target = targets[column];
    const picked = [
      ...new Map(
        marks
          .map((m) => m[column])
          .filter(names)
          .map((v) => [String(v), v]),
      ).values(),
    ];
    let values: Cell[];
    if (one && add && target.multiple) {
      const now = held(target.value);
      values = now.some((v) => String(v) === String(picked[0]))
        ? now.filter((v) => String(v) !== String(picked[0]))
        : [...now, picked[0]];
    } else if (same) values = [];
    else if (picked.length > 1 && !target.multiple) continue;
    else values = picked;
    if (values.length > MAX_VALUES) continue;
    const scalars = values as Exclude<Cell, null>[];
    next = target.parameter
      ? withSelection(
          next,
          parameters,
          target.parameter,
          values.length === 0 ? null : target.multiple ? scalars : scalars[0],
        )
      : withCrossFilter(
          next,
          target.model!,
          target.dimension!,
          scalars as (string | number | boolean)[],
        );
  }
  return next;
}

/**
 * Each value of a column as its rows carry it, by the text a chart keys it by,
 * so a click sends 12 rather than "12".
 */
export function cellsOf(
  field: string | undefined,
  columns: RunColumn[],
  rows: Cell[][],
): Map<string, Cell> {
  const at = columns.findIndex((c) => c.name === field);
  const out = new Map<string, Cell>();
  if (at < 0) return out;
  for (const row of rows) {
    const cell = row[at] ?? null;
    if (cell !== null) out.set(String(cell), cell);
  }
  return out;
}

/** The x column's values, as `cellsOf` reads them. */
export function categoryValues(
  chart: ChartSpec,
  columns: RunColumn[],
  rows: Cell[][],
): Map<string, Cell> {
  return cellsOf(chart.x?.field, columns, rows);
}

/**
 * The window from one period's first day to another's last, as a time range
 * parameter takes it, or null where either is no date.
 */
export function periodDates(
  first: string,
  last: string,
  grain?: string | null,
): string | null {
  const start = first.slice(0, 10);
  const end = new Date(`${last.slice(0, 10)}T00:00:00Z`);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || Number.isNaN(end.getTime())) {
    return null;
  }
  // Day zero of a month is the last day of the one before.
  if (grain === "week") end.setUTCDate(end.getUTCDate() + 6);
  if (grain === "month") end.setUTCMonth(end.getUTCMonth() + 1, 0);
  if (grain === "quarter") end.setUTCMonth(end.getUTCMonth() + 3, 0);
  if (grain === "year") end.setUTCMonth(12, 0);
  return `${start}..${end.toISOString().slice(0, 10)}`;
}

/** The time range parameter a widget reads its window from, or null. */
export function periodParameter(
  spec: WidgetSpec,
  parameters: Record<string, Selectable>,
): string | null {
  const bound = spec.query
    ? [spec.query.time_range]
    : Object.values(spec.params ?? {});
  for (const binding of bound) {
    if (typeof binding !== "string") continue;
    const name = binding.slice(1).split(".")[0];
    if (parameters[name]?.type === "time_range") return name;
  }
  return null;
}
