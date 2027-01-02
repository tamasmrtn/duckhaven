/**
 * Drill through: what lies behind a mark, as its widget's `drill_through` and
 * the run say. Links are made here; records are asked of the server.
 */

import type {
  Cell,
  DrillLink,
  RecordsMark,
  RunWidget,
  WidgetSpec,
} from "@/types/dashboard";
import { bare, periodDates, type Mark } from "./crossFilter";
import type { WidgetContext } from "./widgets/WidgetChrome";

/** A link filled in for one mark: an address, or a dashboard and its search. */
export type Way =
  | { label: string; href: string; search?: undefined; dashboard?: undefined }
  | {
      label: string;
      href?: undefined;
      dashboard: string;
      search: Record<string, unknown>;
    };

const COLUMN = /\{([^{}]+)\}/g;

const text = (value: Cell) =>
  typeof value === "object" ? JSON.stringify(value) : String(value);

/** An address with each `{column}` filled, or null where it cannot be. */
export function filledUrl(template: string, known: Mark): string | null {
  let missing = false;
  const href = template.replace(COLUMN, (_, name: string) => {
    const value = known[name];
    if (value === null || value === undefined) {
      missing = true;
      return "";
    }
    return encodeURIComponent(text(value));
  });
  // Only over https, or inside DuckHaven; a filled value must not change that.
  const safe = /^https:\/\//i.test(href) || /^\/(?![/\\])/.test(href);
  return !missing && safe ? href : null;
}

/** The day before a window's end, which is the first day outside it. */
function lastDay(end: string): string {
  const day = new Date(`${end.slice(0, 10)}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() - 1);
  return day.toISOString().slice(0, 10);
}

/** What a `$parameter` holds, as the address of a dashboard takes it. */
function parameterValue(
  parameters: WidgetContext["parameters"],
  name: string,
): unknown {
  const parameter = parameters[name];
  const window = parameter?.window;
  if (window?.start && window.end) {
    return `${window.start.slice(0, 10)}..${lastDay(window.end)}`;
  }
  return parameter?.value ?? undefined;
}

/**
 * A widget's links that can be filled for a mark: those naming only columns the
 * mark, or the row behind it, holds.
 */
export function waysFor(
  links: DrillLink[] | undefined,
  known: Mark,
  parameters: WidgetContext["parameters"],
  grain?: string | null,
): Way[] {
  return (links ?? []).flatMap((link): Way[] => {
    if (link.url) {
      const href = filledUrl(link.url, known);
      return href ? [{ label: link.label, href }] : [];
    }
    const search: Record<string, unknown> = {};
    for (const [target, source] of Object.entries(link.params ?? {})) {
      let value: unknown;
      if (source.startsWith("$")) {
        value = parameterValue(parameters, source.slice(1));
        // Unset is the other dashboard's own default.
        if (value === undefined) continue;
      } else {
        const cell = known[source];
        if (cell === null || cell === undefined) return [];
        // A period goes as its first and last day, which a time range takes.
        value =
          source === grain
            ? periodDates(String(cell), String(cell), grain)
            : cell;
        if (value === null) return [];
      }
      search[`p.${target}`] = value;
    }
    return [{ label: link.label, dashboard: link.dashboard!, search }];
  });
}

/**
 * The records to ask for behind a mark, or null where it does not say which.
 * `spec` is the widget as its drill left it.
 */
export function recordsMark(
  spec: WidgetSpec,
  event: RunWidget,
  mark: Mark,
  known: Mark,
): RecordsMark | null {
  if (!event.records) return null;
  const query = spec.query;
  const columns = query
    ? [
        ...(query.dimensions ?? []).map(bare),
        ...(query.grain ? [query.grain] : []),
      ]
    : Object.values(spec.drill_through?.params ?? {}).filter(
        (source) => !source.startsWith("$"),
      );
  const values: RecordsMark["values"] = {};
  for (const column of columns) {
    const value = known[column];
    if (value === undefined) continue;
    values[column] = value as string | number | boolean | null;
  }
  if (!query) {
    return columns.every((c) => c in values) ? { values } : null;
  }
  const x = event.chart?.x?.field;
  // A mark that names nothing, or lacks its own place on the axis, stands for
  // rows summed into one rest: their records cannot be told apart.
  if (columns.length > 0 && Object.keys(values).length === 0) return null;
  if (x && columns.includes(x) && !(x in mark)) return null;
  const metric = query.metrics?.length
    ? query.metrics.find((m) => m === mark[METRIC])
    : undefined;
  return { values, ...(metric && { metric }) };
}

/** The records behind a whole widget, or null where only a mark has them. */
export function widgetRecords(
  spec: WidgetSpec,
  event: RunWidget,
): RecordsMark | null {
  if (!event.records) return null;
  const needs = Object.values(spec.drill_through?.params ?? {}).some(
    (source) => !source.startsWith("$"),
  );
  return !spec.query && needs ? null : { values: {} };
}

/** Where a chart says which metric's mark was asked about; no column is this. */
export const METRIC = "\u0000metric";
