import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useIsDark } from "@/hooks/useIsDark";
import { cn } from "@/utils";
import type {
  Cell,
  ColorRule,
  ColumnOption,
  RunColumn,
  TablePage,
  TableView,
} from "@/types/dashboard";
import { colorScale, type Scale } from "../charts/colorScale";
import { slotColour } from "../charts/style";
import { toNumber } from "../format";
import type { Selection } from "../crossFilter";
import { display, fill, numeric } from "./cells";
import { Pickable } from "./Pickable";

/** Every row is this tall, so only the rows in view need to be drawn. */
const ROW_PX = 28;
const VIEW_PX = 320;
const OVERSCAN = 8;
/** A table shorter than this needs no search box. */
const SEARCH_FROM = 10;
/** A pinned column's width where its file gives none. */
const PINNED_PX = 140;
const SEARCH_DELAY_MS = 300;

/**
 * A widget's rows as a table, with sorting, search and pages.
 *
 * A whole result is sorted and searched here. One that came cut short asks the
 * server instead, through `onView`, since the rows here are not all of them.
 * Only the rows scrolled into view are in the page; the rest are spacers.
 */
export function TableWidget({
  columns,
  data,
  truncated,
  label,
  options,
  rules,
  pageSize,
  table,
  view,
  onView,
  selection,
  height = VIEW_PX,
}: {
  /** How tall the rows may grow before they scroll. */
  height?: number;
  columns: RunColumn[];
  data: Cell[][];
  truncated: boolean;
  label: string;
  options?: Record<string, ColumnOption>;
  rules?: ColorRule[];
  pageSize?: number | null;
  table?: TablePage;
  view?: TableView;
  onView?: (view: TableView) => void;
  /** Makes each value of a column it takes a button that filters by it. */
  selection?: Selection;
}) {
  const dark = useIsDark();
  const scroller = useRef<HTMLDivElement>(null);
  const [top, setTop] = useState(0);
  const [local, setLocal] = useState<TableView>({});
  // Once the server has shaped the rows, only it can shape them again.
  const remote = !!onView && (truncated || !!view || !!table?.viewed);
  const current = (remote ? view : local) ?? {};
  const change = (next: TableView) => {
    if (scroller.current) scroller.current.scrollTop = 0;
    setTop(0);
    if (remote) onView(next);
    else setLocal(next);
  };

  // What is typed, which reaches the server once the typing pauses.
  const [draft, setDraft] = useState(view?.search ?? "");
  const searched = current.search ?? "";
  // A page past the end, which the rows shrank under, goes back to the first.
  const emptied =
    remote &&
    data.length === 0 &&
    (view?.page ?? 1) > 1 &&
    table?.page === view?.page;
  const send = useRef({
    search: (_: string) => {},
    first: () => {},
  });
  useEffect(() => {
    send.current = {
      search: (search) => change({ ...current, search, page: 1 }),
      first: () => change({ ...current, page: 1 }),
    };
  });
  useEffect(() => {
    if (draft === searched) return;
    const timer = setTimeout(
      () => send.current.search(draft),
      remote ? SEARCH_DELAY_MS : 0,
    );
    return () => clearTimeout(timer);
  }, [draft, searched, remote]);
  useEffect(() => {
    if (emptied) send.current.first();
  }, [emptied]);

  // Pinned columns come first, so that they can stay at the left.
  const shown = useMemo(() => {
    const at = columns
      .map((column, j) => ({ column, j, option: options?.[column.name] }))
      .filter((c) => !c.option?.hidden);
    const pinned = at.filter((c) => c.option?.pin);
    let left = 0;
    return [...pinned, ...at.filter((c) => !c.option?.pin)].map((c) => {
      const width = c.option?.width ?? (c.option?.pin ? PINNED_PX : undefined);
      const offset = c.option?.pin ? left : undefined;
      if (c.option?.pin) left += width!;
      return { ...c, width, offset };
    });
  }, [columns, options]);

  const rows = useMemo(() => {
    if (remote) return data;
    const needle = (local.search ?? "").toLowerCase();
    let out = data;
    if (needle)
      out = out.filter((row) =>
        shown.some((c) => text(row[c.j]).toLowerCase().includes(needle)),
      );
    const sort = local.sort;
    const by = sort && shown.find((c) => c.column.name === sort.column);
    if (sort && by) {
      const number = numeric(by.column);
      out = [...out].sort((a, b) =>
        order(a[by.j], b[by.j], number, sort.descending),
      );
    }
    return out;
  }, [remote, data, local, shown]);

  // What bars and shades are measured against: every row, which the server says
  // where the rows here are only some of them.
  const ranges = useMemo(() => {
    const out: Record<
      string,
      { low: number; high: number; scale: Scale | null }
    > = {};
    for (const { column, j, option } of shown) {
      if (!option?.bar && !option?.color_scale) continue;
      const stat = table?.stats?.[column.name];
      const values = (stat ?? data.map((row) => row[j]))
        .map((v) => toNumber(v ?? null))
        .filter((v): v is number => v !== null);
      if (values.length === 0) continue;
      const low = values.reduce((a, b) => Math.min(a, b));
      const high = values.reduce((a, b) => Math.max(a, b));
      out[column.name] = {
        low,
        high,
        scale: option.color_scale
          ? colorScale(option.color_scale, [low, high], dark)
          : null,
      };
    }
    return out;
  }, [shown, data, table, dark]);

  const matched = remote ? (table?.matched ?? data.length) : rows.length;
  const total = table?.total ?? data.length;
  const size = remote ? (table?.page_size ?? pageSize) : pageSize;
  const pages = size ? Math.max(1, Math.ceil(matched / size)) : 1;
  const page = Math.min(current.page ?? 1, pages);
  const paged = pages > 1;
  const onPage = !size
    ? rows
    : remote
      ? rows.slice(0, size)
      : rows.slice((page - 1) * size, page * size);

  const first = Math.max(0, Math.floor(top / ROW_PX) - OVERSCAN);
  const count = Math.ceil(height / ROW_PX) + 2 * OVERSCAN;
  const drawn = onPage.slice(first, first + count);
  const after = Math.max(0, onPage.length - first - drawn.length);
  const totals = table?.totals;
  const searching = draft !== "" || searched !== "";
  const labelled = totals && shown.find((c) => !(c.column.name in totals));

  const toggle = (column: string) => {
    const sort = current.sort?.column === column ? current.sort : null;
    change({
      ...current,
      sort: !sort
        ? { column, descending: false }
        : sort.descending
          ? null
          : { column, descending: true },
      page: 1,
    });
  };

  const pinned = (offset: number | undefined) =>
    offset === undefined ? undefined : "sticky bg-[var(--bg-surface)]";
  const sized = (width: number | undefined, offset: number | undefined) => ({
    ...(width && { width, minWidth: width, maxWidth: width }),
    ...(offset !== undefined && { left: offset }),
  });
  const aligned = (column: RunColumn, option?: ColumnOption) => {
    const align = option?.align ?? (numeric(column) ? "right" : "left");
    return align === "right"
      ? "text-right tabular-nums"
      : align === "center"
        ? "text-center"
        : "text-left";
  };

  return (
    <div className="flex min-h-0 flex-col gap-1">
      {(total > SEARCH_FROM || searching) && (
        <Input
          type="search"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Search"
          aria-label={`Search ${label}`}
          maxLength={200}
          className="h-7 max-w-56 text-xs"
        />
      )}
      <div
        ref={scroller}
        className="overflow-auto rounded border border-[var(--border-subtle)]"
        // The totals take a row of their own, not one of the rows'.
        style={{ maxHeight: height + (totals ? ROW_PX : 0) }}
        onScroll={(e) => setTop(e.currentTarget.scrollTop)}
        role="region"
        aria-label={`Rows of ${label}`}
        tabIndex={0}
      >
        <table
          className="w-full border-collapse text-xs"
          aria-rowcount={onPage.length + 1 + (totals ? 1 : 0)}
        >
          <thead className="sticky top-0 z-20 bg-[var(--bg-surface)]">
            <tr aria-rowindex={1}>
              {shown.map(({ column, option, width, offset }) => {
                const sort =
                  current.sort?.column === column.name ? current.sort : null;
                const Arrow = sort?.descending ? ArrowDown : ArrowUp;
                return (
                  <th
                    key={column.name}
                    scope="col"
                    aria-sort={
                      !sort
                        ? undefined
                        : sort.descending
                          ? "descending"
                          : "ascending"
                    }
                    className={cn(
                      "border-b border-[var(--border-subtle)] px-2 py-1.5 font-medium text-text-secondary whitespace-nowrap",
                      aligned(column, option),
                      pinned(offset),
                      offset !== undefined && "z-10",
                    )}
                    style={sized(width, offset)}
                  >
                    <button
                      type="button"
                      onClick={() => toggle(column.name)}
                      className="inline-flex max-w-full items-center gap-1 rounded-sm font-medium hover:text-text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
                    >
                      <span className="truncate">
                        {column.label ?? column.name}
                      </span>
                      {sort && (
                        <Arrow className="size-3 shrink-0" aria-hidden />
                      )}
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {first > 0 && <tr aria-hidden style={{ height: first * ROW_PX }} />}
            {drawn.map((row, i) => (
              <tr
                key={first + i}
                aria-rowindex={first + i + 2}
                style={{ height: ROW_PX }}
                className="border-b border-[var(--border-subtle)] last:border-0"
              >
                {shown.map(({ column, j, option, width, offset }) => {
                  const value = row[j];
                  const range = ranges[column.name];
                  const number = toNumber(value ?? null);
                  const read = display(value, column);
                  const href = option?.link
                    ? linkFor(option.link, row, columns)
                    : null;
                  const content = option?.sparkline ? (
                    <Spark value={value} column={column} dark={dark} />
                  ) : href ? (
                    <a
                      href={href}
                      className="text-[var(--accent)] underline underline-offset-2"
                      {...(href.startsWith("/")
                        ? {}
                        : { target: "_blank", rel: "noopener noreferrer" })}
                    >
                      {read}
                    </a>
                  ) : (
                    <Pickable
                      selection={selection}
                      column={column.name}
                      value={value}
                      row={Object.fromEntries(
                        columns.map((c, k) => [c.name, row[k] ?? null]),
                      )}
                    >
                      {read}
                    </Pickable>
                  );
                  return (
                    <td
                      key={column.name}
                      className={cn(
                        "px-2 whitespace-nowrap text-text-primary",
                        aligned(column, option),
                        pinned(offset),
                        width && "truncate",
                      )}
                      style={{
                        ...sized(width, offset),
                        ...fill(
                          column.name,
                          value,
                          rules,
                          range?.scale ?? null,
                          number,
                          dark,
                        ),
                      }}
                      title={width ? read : undefined}
                    >
                      {option?.bar && range && number !== null ? (
                        <span className="relative block">
                          <span
                            aria-hidden
                            data-testid="bar"
                            className="absolute inset-y-0 left-0 rounded-sm opacity-25"
                            style={{
                              width: share(number, range.low, range.high),
                              backgroundColor: slotColour(0, null, dark),
                            }}
                          />
                          <span className="relative">{content}</span>
                        </span>
                      ) : (
                        content
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
            {after > 0 && <tr aria-hidden style={{ height: after * ROW_PX }} />}
          </tbody>
          {totals && (
            <tfoot className="sticky bottom-0 z-20 bg-[var(--bg-surface)]">
              <tr
                aria-rowindex={onPage.length + 2}
                style={{ height: ROW_PX }}
                className="border-t border-[var(--border-default)] font-semibold"
              >
                {shown.map(({ column, option, width, offset }) => (
                  <td
                    key={column.name}
                    className={cn(
                      "px-2 whitespace-nowrap text-text-primary",
                      aligned(column, option),
                      pinned(offset),
                    )}
                    style={sized(width, offset)}
                  >
                    {column.name in totals
                      ? display(totals[column.name], column)
                      : column === labelled?.column
                        ? searching
                          ? "Total of all rows"
                          : "Total"
                        : null}
                  </td>
                ))}
              </tr>
            </tfoot>
          )}
        </table>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-2xs text-text-tertiary" aria-live="polite">
          {matched === 0
            ? searching
              ? "No rows match."
              : "0 rows"
            : paged
              ? `Rows ${number((page - 1) * size! + 1)}–${number(Math.min(page * size!, matched))} of ${number(matched)}`
              : matched === total
                ? matched === 1
                  ? "1 row"
                  : `${number(matched)} rows`
                : `${number(matched)} of ${number(total)} rows`}
          {truncated && !onView && ", the first the query returned"}
        </p>
        {paged && (
          <div className="flex items-center gap-1">
            <Button
              variant="ghost"
              size="sm"
              className="size-6 p-0"
              aria-label="Previous page"
              disabled={page <= 1}
              onClick={() => change({ ...current, page: page - 1 })}
            >
              <ChevronLeft className="size-3.5" aria-hidden />
            </Button>
            <span className="text-2xs text-text-tertiary tabular-nums">
              Page {number(page)} of {number(pages)}
            </span>
            <Button
              variant="ghost"
              size="sm"
              className="size-6 p-0"
              aria-label="Next page"
              disabled={page >= pages}
              onClick={() => change({ ...current, page: page + 1 })}
            >
              <ChevronRight className="size-3.5" aria-hidden />
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

const number = (n: number) => n.toLocaleString();

function text(value: Cell | undefined): string {
  if (value === null || value === undefined) return "";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

const INTEGER = /^-?\d+$/;

/**
 * Two cells in the order the server sorts them: numbers by size, text by its
 * characters, and missing values last whichever way it goes.
 */
function order(
  a: Cell | undefined,
  b: Cell | undefined,
  numbers: boolean,
  descending: boolean,
): number {
  const x = text(a);
  const y = text(b);
  if (a === null || a === undefined || b === null || b === undefined)
    return x === y ? 0 : x === "" ? 1 : -1;
  let found: number;
  if (numbers && INTEGER.test(x) && INTEGER.test(y)) {
    // Wide integers arrive as text, past what a number holds exactly.
    found = BigInt(x) < BigInt(y) ? -1 : BigInt(x) > BigInt(y) ? 1 : 0;
  } else if (numbers) {
    found = Number(x) - Number(y);
  } else {
    found = x < y ? -1 : x > y ? 1 : 0;
  }
  return descending ? -found : found;
}

/** A bar's length: the value against the largest there is, either side of zero. */
function share(value: number, low: number, high: number): string {
  const reach = Math.max(Math.abs(low), Math.abs(high));
  return `${reach ? (Math.abs(value) / reach) * 100 : 0}%`;
}

/** A link with each `{column}` filled from the row, or null where it cannot be. */
function linkFor(
  template: string,
  row: Cell[],
  columns: RunColumn[],
): string | null {
  let missing = false;
  const href = template.replace(/\{([^{}]+)\}/g, (_, name: string) => {
    const j = columns.findIndex((c) => c.name === name);
    const value = j < 0 ? null : row[j];
    if (value === null || value === undefined) {
      missing = true;
      return "";
    }
    return encodeURIComponent(text(value));
  });
  const safe =
    /^https:\/\//i.test(href) ||
    (href.startsWith("/") && !href.startsWith("//"));
  return !missing && safe ? href : null;
}

/** A list of numbers as a small line, said in words for those who cannot see it. */
function Spark({
  value,
  column,
  dark,
}: {
  value: Cell | undefined;
  column: RunColumn;
  dark: boolean;
}) {
  const values = (Array.isArray(value) ? value : [])
    .map((v) => toNumber(v as Cell))
    .filter((v): v is number => v !== null);
  if (values.length < 2) return <>—</>;
  const low = values.reduce((a, b) => Math.min(a, b));
  const high = values.reduce((a, b) => Math.max(a, b));
  const points = values
    .map((v, i) => {
      const x = (i / (values.length - 1)) * 78 + 1;
      const y = high === low ? 8 : 15 - ((v - low) / (high - low)) * 14;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
  const read = (v: number) => display(v, { ...column, role: "measure" });
  return (
    <svg
      role="img"
      aria-label={`${values.length} points from ${read(values[0])} to ${read(values[values.length - 1])}, between ${read(low)} and ${read(high)}`}
      width={80}
      height={16}
      className="inline-block align-middle"
    >
      <polyline
        points={points}
        fill="none"
        stroke={slotColour(0, null, dark)}
        strokeWidth={1.5}
      />
    </svg>
  );
}
