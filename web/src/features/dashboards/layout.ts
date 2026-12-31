import type {
  DashboardFile,
  RowSpec,
  TabSpec,
  WidgetSpec,
} from "@/types/dashboard";

/** Every list of rows the file holds: its own, or one a tab. */
export function allRows(spec: Pick<DashboardFile, "rows" | "tabs">): RowSpec[] {
  return spec.tabs?.flatMap((t) => t.rows) ?? spec.rows ?? [];
}

/** The ids of the widgets in `rows` that a run answers: all but text. */
export function dataWidgetIds(rows: RowSpec[]): string[] {
  return rows.flatMap((r) =>
    r.widgets.filter((w) => w.type !== "text").map((w) => w.id),
  );
}

/** Every widget of a file, on its tabs or its rows. */
export function allWidgets(spec: {
  rows?: RowSpec[];
  tabs?: { rows: RowSpec[] }[];
}): WidgetSpec[] {
  return (spec.tabs?.flatMap((t) => t.rows) ?? spec.rows ?? []).flatMap(
    (r) => r.widgets,
  );
}

/**
 * The tab to show: the one asked for, else the one holding a linked widget,
 * else the first. Null for a dashboard without tabs.
 */
export function openTab(
  tabs: TabSpec[] | undefined,
  wanted?: unknown,
  linked?: string,
): TabSpec | null {
  if (!tabs?.length) return null;
  return (
    tabs.find((t) => t.id === wanted) ??
    tabs.find((t) =>
      t.rows.some((r) => r.widgets.some((w) => w.id === linked)),
    ) ??
    tabs[0]
  );
}

/** A row is 12 columns wide. */
export const GRID_COLUMNS = 12;

/**
 * Each widget's share of its row, in columns, and the columns left empty.
 *
 * Widgets without a width split what the others leave, equally; when every
 * widget has one and they add up to less than 12, the rest of the row stays
 * empty rather than stretching them.
 */
export function rowLayout(widgets: WidgetSpec[]): {
  widths: number[];
  rest: number;
} {
  const fixed = widgets.reduce((sum, w) => sum + (w.width ?? 0), 0);
  const open = widgets.filter((w) => w.width == null).length;
  const share = open ? (GRID_COLUMNS - fixed) / open : 0;
  return {
    widths: widgets.map((w) => w.width ?? share),
    rest: open ? 0 : Math.max(0, GRID_COLUMNS - fixed),
  };
}
