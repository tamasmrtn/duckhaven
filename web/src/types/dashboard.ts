import type { MetricFormat, Polarity } from "./semantic";

// Mirrors api/schemas/dashboard.py and the events of
// api/services/dashboards/run.py. A dashboard file is described here only as
// far as the page reads it: its layout, titles and parameters. What a widget
// computes arrives in its run event, worked out by the server.

export type DashboardStatus = "draft" | "published";
export type DashboardSource = "ui" | "git";

export interface DashboardSummary {
  id: string;
  name: string;
  title: string;
  description: string | null;
  labels: string[];
  /** `draft` until the first publish. */
  status: DashboardStatus;
  /** Whether there are unpublished changes. */
  has_draft: boolean;
  source: DashboardSource;
  source_id: string | null;
  /** Managed in git: changed only by applying its file. */
  managed: boolean;
  version: number;
  created_at: string;
  updated_at: string;
  updated_by: string | null;
  updated_via: "ui" | "rest" | "cli" | "assistant" | "mcp";
  published_at: string | null;
}

/** The widgets drawn by the chart component: series along an x. */
export const CARTESIAN_TYPES = ["line", "area", "bar", "combo"] as const;
/** The widgets drawn as points, slices or a shape of their own. */
export const SHAPE_TYPES = [
  "scatter",
  "pie",
  "funnel",
  "waterfall",
  "gauge",
  "radar",
  "histogram",
  "boxplot",
  "heatmap",
  "treemap",
  "sunburst",
  "sankey",
] as const;

export type WidgetType =
  | "kpi"
  | (typeof CARTESIAN_TYPES)[number]
  | (typeof SHAPE_TYPES)[number]
  | "table"
  | "pivot"
  | "text";

/** One widget of a file, as far as the page lays it out. */
export interface WidgetSpec {
  id: string;
  type: WidgetType;
  title?: string | null;
  description?: string | null;
  /** Columns of the 12-column row; omitted widths share what is left. */
  width?: number | null;
  /** A text widget's content. */
  markdown?: string;
  /** A metric widget's query, as far as the page reads it. */
  query?: {
    model: string;
    metrics?: string[];
    dimensions?: string[];
    grain?: string;
    /** `$name`, or a window of its own, which the page does not read. */
    time_range?: unknown;
    compare?: string | null;
  } | null;
  /** A chart's plot height in pixels, where the file sets one. */
  height?: number | null;
  /** A heatmap's layout. */
  layout?: "grid" | "calendar" | null;
  /** A kpi's target and history, as far as its placeholder needs them. */
  target?: number | null;
  columns?: { target?: string | null } | null;
  sparkline?: object | null;
  /** An SQL widget's placeholders and the parameters they take. */
  params?: Record<string, string>;
  /** What a click on its marks does. */
  interactions?: {
    click?: "filter" | "drill" | "none";
    set?: Record<string, string>;
  } | null;
  /** The dimensions a query widget's first one breaks down into, in order. */
  drill_down?: string[];
  /** What lies behind a widget's marks: its records and links. */
  drill_through?: {
    records?: boolean;
    columns?: string[];
    sql?: string | null;
    params?: Record<string, string>;
    links?: DrillLink[];
  } | null;
  /** How a table's columns show, by name. */
  column_options?: Record<string, ColumnOption>;
  /** A table's rows to a page. */
  page_size?: number | null;
}

/** How a table shows one column. */
export interface ColumnOption {
  width?: number | null;
  align?: "left" | "center" | "right" | null;
  pin?: boolean;
  hidden?: boolean;
  bar?: boolean;
  color_scale?: ColorScale | null;
  sparkline?: boolean;
  link?: string | null;
}

/** The order, search and page a viewer chose for a table. */
/** One step into a widget: what was picked, and what to break it down by. */
/** A way from one mark to another dashboard or to an address. */
export interface DrillLink {
  label: string;
  dashboard?: string | null;
  /** The other dashboard's parameters, each from a column or a `$parameter`. */
  params?: Record<string, string>;
  /** An https address or a DuckHaven path, with `{column}` where a value goes. */
  url?: string | null;
}

/** The mark whose records are asked for. */
export interface RecordsMark {
  values: Record<string, string | number | boolean | null>;
  metric?: string;
}

export interface DrillStep {
  value: string | number | boolean | null;
  by?: string;
}

/** A dimension or a time grain a widget can be broken down by. */
export interface DrillLevel {
  name: string;
  label: string;
}

/** How far a widget is drilled into, and where it can go next. */
export interface RunDrill {
  kind: "category" | "time";
  /** The result column whose values are drilled into. */
  column: string;
  /** The dimensions and grain the widget reads now. */
  dimensions: string[];
  grain: string | null;
  trail: (DrillLevel & { value: Cell })[];
  next: DrillLevel | null;
  by: DrillLevel[];
}

export interface TableView {
  drill?: DrillStep[];
  records?: RecordsMark;
  sort?: { column: string; descending: boolean } | null;
  search?: string;
  page?: number;
}

/** What a table says beyond the rows it was given. */
export interface TablePage {
  /** The rows that match the search, all of them without one. */
  matched: number;
  total: number;
  page: number;
  page_size: number;
  /** A view's sort, search or page shaped these rows. */
  viewed: boolean;
  totals: Record<string, Cell> | null;
  /** The lowest and highest value of each column with bars or shades. */
  stats: Record<string, [Cell, Cell]>;
}

/** One line of a pivot's grid: a row, a group's subtotal or the totals. */
export interface PivotLine {
  /** The row's values; fewer than the row columns on a subtotal. */
  keys: Cell[];
  /** By column across, then by value column; null where there is no data. */
  cells: (Cell[] | null)[];
  total: Cell[] | null;
}

export interface PivotGrid {
  rows: string[];
  across: string[];
  values: string[];
  /** Each column across, by its value in each of `across`. */
  columns: Cell[][];
  lines: PivotLine[];
  totals: { cells: (Cell[] | null)[]; total: Cell[] | null } | null;
}

export interface RowSpec {
  widgets: WidgetSpec[];
}

/** One page of a dashboard. Its widgets run when it is opened. */
export interface TabSpec {
  id: string;
  title: string;
  rows: RowSpec[];
}

export interface TimeRangeParameterSpec {
  type: "time_range";
  label?: string | null;
  default?: unknown;
}

export interface DimensionParameterSpec {
  type: "dimension";
  label?: string | null;
  model: string;
  dimension: string;
  /** One value, or with `multiple` a list of them. */
  default?: string | number | boolean | (string | number | boolean)[] | null;
  /** Holds a list of values; a widget keeps the rows matching any. */
  multiple?: boolean;
}

/** A query a dashboard runs as its viewer, with the view, to fill a control. */
export interface SqlSourceSpec {
  sql: string;
  params?: Record<string, string>;
}

/** Two numbers between `min` and `max`, both ends inclusive. */
export interface RangeParameterSpec {
  type: "range";
  label?: string | null;
  min: number;
  max: number;
  step?: number;
  default?: [number, number] | null;
  /** A query whose min and max narrow the slider for the view. */
  bounds?: SqlSourceSpec | null;
}

/** One value, or several, from the rows of the author's query. */
export interface SelectParameterSpec {
  type: "select";
  label?: string | null;
  options: SqlSourceSpec;
  multiple?: boolean;
  default?: string | number | boolean | (string | number | boolean)[] | null;
  /** Never empty: with no value chosen, the view takes the first option. */
  required?: boolean;
}

/** A switch, true or false. */
export interface BooleanParameterSpec {
  type: "boolean";
  label?: string | null;
  default?: boolean;
}

export type ParameterSpec =
  | TimeRangeParameterSpec
  | DimensionParameterSpec
  | RangeParameterSpec
  | BooleanParameterSpec
  | SelectParameterSpec;

export type ParameterType = ParameterSpec["type"];

export interface DashboardFile {
  version: number;
  name: string;
  title: string;
  description?: string | null;
  labels?: string[];
  parameters?: Record<string, ParameterSpec>;
  /** A file has `rows`, or `tabs` that hold rows. */
  rows?: RowSpec[];
  tabs?: TabSpec[];
}

export interface Diagnostic {
  path: string;
  line: number | null;
  col: number | null;
  message: string;
  hint?: string | null;
}

export interface DashboardRef {
  kind: "model" | "metric" | "dimension" | "table";
  model: string | null;
  name: string;
}

export interface Dashboard extends DashboardSummary {
  /** Whether `spec` is the draft rather than the published file. */
  draft: boolean;
  spec: DashboardFile;
  source_text: string | null;
  spec_hash: string;
  spec_version: number;
  source_ref: string | null;
  client: string | null;
  /** The name of the person who made the last change. */
  updated_by_name: string | null;
  created_by: string | null;
  published_by: string | null;
  refs: DashboardRef[];
  warnings: Diagnostic[];
}

// ── Editing ──────────────────────────────────────────────────────────────────

/** One publish, as the revision list shows it. */
export interface DashboardRevisionSummary {
  number: number;
  spec_hash: string;
  message: string | null;
  published_by: string | null;
  published_at: string;
}

export interface DashboardRevision extends DashboardRevisionSummary {
  spec: DashboardFile;
  source_text: string | null;
}

/** One thing a change to a dashboard's file changes. */
export interface DashboardChange {
  /** A top-level key such as `title`, `parameters.<name>`, `widgets.<id>`, or `layout`. */
  path: string;
  change: "added" | "removed" | "changed";
}

/**
 * Where a proposal stands. `stale` when the dashboard changed after it was
 * made, `expired` a day after it was made; neither can be accepted.
 */
export type DashboardProposalStatus =
  "pending" | "accepted" | "discarded" | "stale" | "expired";

/** Changes the assistant proposed to a dashboard, for its person to accept or discard. */
export interface DashboardProposal {
  id: string;
  /** The dashboard's name. */
  dashboard: string;
  /** The dashboard's title, as the proposal leaves it. */
  title: string;
  status: DashboardProposalStatus;
  summary: string;
  operations: Record<string, unknown>[];
  changes: DashboardChange[];
  base_version: number;
  base_hash: string;
  /** The file accepting it saves as the draft, and that file as canonical YAML. */
  result_spec: DashboardFile;
  result_source: string;
  result_hash: string;
  /** Managed in git: the file goes into the repository instead of being accepted here. */
  managed: boolean;
  warnings: Diagnostic[];
  created_at: string;
  expires_at: string;
  decided_at: string | null;
}

/** A file held on the server to try out, without saving it as a dashboard. */
export interface DashboardPreview {
  id: string;
  spec: DashboardFile;
  source_text: string | null;
  spec_hash: string;
  created_at: string;
  updated_at: string;
  expires_at: string;
  warnings: Diagnostic[];
}

/** A file checked the way publishing checks it. */
export interface DashboardValidation {
  valid: boolean;
  errors: Diagnostic[];
  warnings: Diagnostic[];
  refs: DashboardRef[];
}

// ── A run ────────────────────────────────────────────────────────────────────

/** Values chosen on a dimension that no parameter filters, such as by a click. */
export interface CrossFilter {
  model: string;
  dimension: string;
  values: (string | number | boolean)[];
}

/** What a request asks a run for. Every field may be left out. */
export interface DashboardRunRequest {
  params?: Record<string, unknown>;
  widgets?: string[];
  /** Whether a run of named widgets also reads what fills the filters. */
  list_parameters?: boolean;
  /** How the viewer looks at each table, by widget id. */
  view?: Record<string, TableView>;
  filters?: CrossFilter[];
  use_cache?: boolean;
}

/** A resolved window. `end` is the first day not included. */
export interface RunWindow {
  start: string | null;
  end: string | null;
  text: string;
}

export interface RunStart {
  type: "start";
  run_id: string;
  dashboard: {
    name: string;
    version: number | null;
    spec_hash: string;
    draft: boolean;
    preview: string | null;
  };
  today: string;
  timezone: string;
  parameters: {
    name: string;
    type: ParameterType;
    value: unknown;
    window: RunWindow | null;
    /** What became of the value on its way in, such as a range clamped to its ends. */
    note?: string;
  }[];
  /** The widgets this run will answer, in file order. */
  widgets: string[];
}

/** A choice a filter lists: a value, and maybe the text to show for it. */
export interface RunOption {
  value: string | number | boolean;
  label?: string;
}

/** What fills a filter, once its query has run as the viewer. */
export interface RunParameter {
  type: "parameter";
  name: string;
  state: "ok" | "error" | "no_access";
  /** A list's choices, in order; null for a range, or a list that could not be read. */
  options: RunOption[] | null;
  /** A range's ends for this view, inside its min and max. */
  bounds: { min: number; max: number } | null;
  /** More choices than the 1,000 listed. */
  truncated: boolean;
  /** The first option, which a required select with no value took. */
  value?: string | number | boolean | null;
  error?: string;
}

export interface RunCompute {
  type: "compute";
  state: "starting";
  /** The widgets waiting for compute to start. */
  widgets: string[];
}

export type SkipReason =
  | "ignored"
  | "own_dimension"
  | "other_model"
  | "unreachable"
  | "not_bound"
  | "sql_only";

export interface WidgetScope {
  window: RunWindow | null;
  compare_window: RunWindow | null;
  applied: string[];
  skipped: { parameter: string; reason: SkipReason }[];
}

export type ColumnRole = "time" | "dimension" | "measure";

export interface RunColumn {
  name: string;
  /** The DuckDB type, when the agent reported one. */
  type: string | null;
  role: ColumnRole | null;
  label?: string;
  format?: MetricFormat | null;
  unit?: string | null;
  currency?: string | null;
  /** Digits after the point, from an SQL widget's formats. */
  decimals?: number | null;
  /** How a duration reads, from an SQL widget's formats. */
  style?: "units" | "clock" | null;
  /** Read by the chart, and left out of a table of the rows. */
  hidden?: boolean;
}

/** A cell as JSON carries it. DECIMAL and wide integers arrive as strings. */
export type Cell = string | number | boolean | null;

export interface ChartMeasure {
  field: string;
  label: string;
  format?: MetricFormat | null;
  unit?: string | null;
  currency?: string | null;
  polarity?: Polarity | null;
  decimals?: number | null;
  style?: "units" | "clock" | null;
  /** How a combo chart draws this measure. */
  mark?: "bar" | "line" | "area" | null;
  /** The combo axis it reads against; left when unset. */
  axis?: "left" | "right" | null;
  dash?: "solid" | "dotted" | null;
  curve?: Curve | null;
}

export type Curve = "linear" | "smooth" | "step";

/** A colour a file chose: one for both themes, or one each. */
export type Colour = string | { light: string; dark: string };

export interface ColorRule {
  when: {
    column: string;
    op: "eq" | "ne" | "gt" | "gte" | "lt" | "lte" | "between" | "in";
    value: Cell | Cell[];
  };
  color: Colour;
}

export interface ReferenceLine {
  value?: number | string | null;
  stat?: "avg" | "median" | "min" | "max" | null;
  /** The measure the stat is taken over; all drawn series when unset. */
  of?: string | null;
  axis: "x" | "y" | "y2";
  label?: string | null;
  color?: Colour | null;
  dash: "solid" | "dashed" | "dotted";
}

export interface ReferenceBand {
  start: number | string;
  end: number | string;
  axis: "x" | "y" | "y2";
  label?: string | null;
  color?: Colour | null;
}

export interface Annotation {
  x: number | string;
  y?: number | null;
  label: string;
  color?: Colour | null;
}

/** Marked points, or a label at each line's last point, read from result columns. */
export type ChartMarker =
  | {
      type: "point";
      when: string;
      label: string;
      size?: string | null;
      tooltip?: string[];
    }
  | { type: "end"; label: string };

export interface SeriesStyle {
  color?: Colour | null;
  dash?: "solid" | "dotted" | null;
}

/** What to draw, decided by the server and naming no chart library. */
/** How a value reads as a colour. */
export interface ColorScale {
  type: "sequential" | "diverging";
  colors?: Colour[] | null;
  min?: number | null;
  max?: number | null;
  mid?: number | null;
  show: boolean;
}

export interface ChartSpec {
  type: Exclude<WidgetType, "text">;
  x: {
    field: string;
    /**
     * time: oldest first. number: smallest first, drawn to scale. category:
     * the query's order.
     */
    kind: "time" | "number" | "category";
    grain?: string | null;
    title?: string | null;
    /** The step between ticks, on a number axis only. */
    tick_interval?: number | null;
    /** Degrees the axis labels turn. */
    rotate?: number | null;
    grid?: boolean;
    /** How a time reads on the axis, in strftime letters. */
    date_format?: string | null;
    /** Time values whose period the window holds only in part. */
    partial?: string[];
  } | null;
  y: ChartMeasure[];
  series: { field: string; keys: string[] } | null;
  stack: boolean;
  /** Stacks show each value's share of its x. */
  percent?: boolean;
  orientation: "vertical" | "horizontal" | null;
  /**
   * Series key to colour slot, 0 to 7. A key with a colour of its own in
   * `styles` has none; a key with neither draws in a neutral grey.
   */
  colors: Record<string, number>;
  /** Series key to the colour (#rrggbb) and line style its rows give. */
  styles?: Record<string, SeriesStyle>;
  markers?: ChartMarker[];
  /** An axis values are read against: a line's y, or a bar's length. */
  y_axis?: AxisPin | null;
  /** A combo chart's right axis. */
  y2_axis?: AxisPin | null;
  /** Small multiples: a panel per key of a column, on shared axes. */
  facet?: ChartFacet | null;
  /** The colours slots name, in place of the built-in eight. */
  palette?: Colour[] | null;
  /** A single bar series' categories with a colour of their own. */
  points?: Record<string, SeriesStyle>;
  color_rules?: ColorRule[];
  legend?: {
    show: boolean;
    position: "top" | "bottom" | "right";
    hidden: string[];
  } | null;
  labels?: {
    show: boolean;
    position: "auto" | "inside" | "outside";
    content: "value" | "percent" | "name";
    totals: boolean;
  } | null;
  tooltip?: {
    mode: "axis" | "item" | "none";
    columns: string[];
    sort?: "value" | "series" | null;
  } | null;
  reference_lines?: ReferenceLine[];
  reference_bands?: ReferenceBand[];
  annotations?: Annotation[];
  trend?: { type: "linear" | "moving_average"; window?: number | null } | null;
  curve?: Curve;
  show_points?: boolean;
  missing?: "gap" | "zero" | "connect";
  opacity?: number | null;
  height?: number | null;
  zoom?: boolean | null;
  top?: { n: number; other: boolean } | null;
  /** How a scatter's x reads, and its axis. */
  x_measure?: ChartMeasure | null;
  x_axis?: AxisPin | null;
  /** What a scatter's point sizes show, and the column naming its points. */
  size?: ChartMeasure | null;
  label?: string | null;
  donut?: boolean;
  /** A pie's total in its hole, or a waterfall's last bar. */
  total?: boolean;
  /** The waterfall steps that are levels rather than changes. */
  totals?: string[];
  total_label?: string | null;
  percent_of?: "first" | "previous" | null;
  /** A gauge's scale; `maximum` also ends every radar axis. */
  minimum?: number | null;
  maximum?: number | null;
  axis_max?: Record<string, number>;
  fill?: boolean;
  target?: number | null;
  bands?: { start: number; end: number; color: Colour }[];
  /** The colour of a gauge's arc. */
  color?: Colour | null;
  sparkline?: "line" | "bar" | null;
  /** A histogram's running total. */
  cumulative?: boolean;
  /** A boxplot's spread outlines, and whether it draws outliers. */
  violin?: boolean;
  outliers?: boolean;
  layout?: "grid" | "calendar" | null;
  /** A heatmap's column down. */
  y_category?: string | null;
  color_scale?: ColorScale | null;
  /** What a treemap or sunburst nests, or a sankey's two ends. */
  levels?: string[];
  /** A sankey's levels are stages, so one name in two of them is two nodes. */
  layered?: boolean;
  align?: "justify" | "left" | "right" | null;
  link_color?: "source" | "target" | "gradient" | null;
  sort?: "value_desc" | "value_asc" | "category_asc" | "category_desc" | null;
  limits: { rows: number | null; series: number };
}

export interface ChartFacet {
  field: string;
  /** Panels side by side on a wide page. */
  per_row: number;
  /** One panel per key, in name order; "" stands for a missing value. */
  keys: string[];
}

/** What a file fixes about a value axis; anything unset is fitted to the data. */
export interface AxisPin {
  title?: string | null;
  tick_interval?: number | null;
  min?: number | null;
  max?: number | null;
  scale?: "linear" | "log";
  grid?: boolean;
}

export interface WidgetCompare {
  current: Cell;
  previous: Cell;
  delta: Cell;
  delta_pct: number | null;
  /** Whether the change is good news; null when neutral or nothing changed. */
  good: boolean | null;
  window_text: string | null;
}

/** A metric or dimension a widget's query read, as the semantic layer defines it. */
export interface WidgetDefinition {
  kind: "metric" | "dimension" | "time_range";
  model: string;
  name: string;
  label?: string;
  description?: string | null;
  expression?: string | null;
  caveat?: string | null;
}

export type WidgetState = "ok" | "empty" | "error" | "no_access";

export interface RunWidget {
  drill?: RunDrill;
  /** The records behind a mark can be asked for, or the rows here are them. */
  records?: boolean;
  type: "widget";
  id: string;
  state: WidgetState;
  scope: WidgetScope;
  /** Why an `error` or `no_access` widget has no rows. */
  error?: string | null;
  rows?: {
    columns: RunColumn[];
    data: Cell[][];
    /** The query returned more rows than the widget reads. */
    truncated: boolean;
    query_id: string;
  };
  chart?: ChartSpec;
  /** A table's counts, totals and ranges. */
  table?: TablePage;
  /** A pivot's grid. */
  pivot?: PivotGrid;
  compare?: WidgetCompare;
  /** What a kpi is measured against, and how far it is there. `applies` is false,
   *  and `share` null, where the target does not measure this view. A chart a chat
   *  kept may lack it. */
  target?: { value: number; share: number | null; applies?: boolean };
  /** A kpi's history, oldest first; `x` is empty where no period is known. */
  sparkline?: { grain: string | null; x: string[]; y: (number | null)[] };
  definitions?: WidgetDefinition[];
  cache?: "hit" | "miss" | "bypass" | "ineligible" | null;
  sql?: string;
  warnings?: string[];
  timing?: { elapsed_ms: number; query_ms?: number };
}

export interface RunDone {
  type: "done";
  elapsed_ms: number;
  widgets: Partial<Record<WidgetState, number>>;
  statements: number;
  cache_hits: number;
  batch: { used: boolean; batches: number };
}

export interface RunError {
  type: "error";
  message: string;
}

export type RunEvent =
  RunStart | RunCompute | RunParameter | RunWidget | RunDone | RunError;
