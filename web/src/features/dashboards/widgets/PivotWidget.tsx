import { useMemo } from "react";
import { useIsDark } from "@/hooks/useIsDark";
import { cn } from "@/utils";
import type {
  Cell,
  ColorRule,
  ColorScale,
  PivotGrid,
  PivotLine,
  RunColumn,
} from "@/types/dashboard";
import { colorScale, type Scale } from "../charts/colorScale";
import { formatPeriod } from "../chartData";
import { toNumber } from "../format";
import type { Selection } from "../crossFilter";
import { display, fill } from "./cells";
import { Pickable } from "./Pickable";

const HEAD =
  "border-b border-[var(--border-subtle)] px-2 py-1.5 font-medium text-text-secondary whitespace-nowrap";
const CELL = "px-2 whitespace-nowrap text-text-primary text-right tabular-nums";
/** The first row column stays at the left while the values scroll under it. */
const STUCK = "sticky left-0 bg-[var(--bg-surface)]";

/** A row or column heading; a period reads as its grain does, "Oct 2026". */
function heading(value: Cell | undefined, column: RunColumn): string {
  return column.role === "time" && typeof value === "string"
    ? formatPeriod(value, column.name, true)
    : display(value, column);
}

/**
 * A pivot's grid: a row for each set of row values, a column for each value
 * across, with the totals and subtotals the server computed.
 */
export function PivotWidget({
  grid,
  columns,
  label,
  scale,
  rules,
  selection,
}: {
  grid: PivotGrid;
  columns: RunColumn[];
  label: string;
  scale?: ColorScale | null;
  rules?: ColorRule[];
  /** Makes each heading of a column it takes a button that filters by it. */
  selection?: Selection;
}) {
  const dark = useIsDark();
  const named = useMemo(
    () => new Map(columns.map((c) => [c.name, c])),
    [columns],
  );
  const column = (name: string): RunColumn =>
    named.get(name) ?? { name, type: null, role: null };
  const title = (name: string) => column(name).label ?? name;
  const values = grid.values.map(column);
  const many = values.length > 1;
  // Each value column is shaded against its own cells, since their units differ.
  const scales = useMemo(
    () =>
      grid.values.map((_, v): Scale | null => {
        if (!scale) return null;
        const found = grid.lines
          .filter((line) => line.keys.length === grid.rows.length)
          .flatMap((line) => line.cells)
          .map((cell) => toNumber(cell?.[v] ?? null))
          .filter((n): n is number => n !== null);
        return found.length ? colorScale(scale, found, dark) : null;
      }),
    [grid, scale, dark],
  );
  const totalled =
    grid.lines.some((line) => line.total) || !!grid.totals?.total;
  const depth = grid.across.length + (many ? 1 : 0);

  /** The headings of one across column, joined over the columns sharing them. */
  const headings = (level: number) => {
    const out: { key: string; span: number; value: Cell; text: string }[] = [];
    grid.columns.forEach((head) => {
      const key = JSON.stringify(head.slice(0, level + 1));
      const last = out[out.length - 1];
      if (last?.key === key) last.span += values.length;
      else
        out.push({
          key,
          span: values.length,
          value: head[level],
          text: heading(head[level], column(grid.across[level])),
        });
    });
    return out;
  };

  const cells = (
    found: (Cell[] | null)[],
    total: Cell[] | null,
    shaded: boolean,
  ) => (
    <>
      {found.map((cell, i) =>
        values.map((value, v) => {
          const n = toNumber(cell?.[v] ?? null);
          return (
            <td
              key={`${i}.${v}`}
              className={CELL}
              style={
                shaded
                  ? fill(value.name, cell?.[v], rules, scales[v], n, dark)
                  : undefined
              }
            >
              {display(cell?.[v], value)}
            </td>
          );
        }),
      )}
      {totalled &&
        values.map((value, v) => (
          <td
            key={`total.${v}`}
            className={cn(CELL, "border-l border-[var(--border-subtle)]")}
          >
            {display(total?.[v], value)}
          </td>
        ))}
    </>
  );

  const rowHeads = (line: PivotLine, before: PivotLine | undefined) => {
    const subtotal = line.keys.length < grid.rows.length;
    const read = (i: number) => heading(line.keys[i], column(grid.rows[i]));
    const picked = (i: number) => (
      <Pickable
        selection={selection}
        column={grid.rows[i]}
        value={line.keys[i]}
      >
        {read(i)}
      </Pickable>
    );
    return (
      <>
        {line.keys.slice(0, subtotal ? -1 : undefined).map((_, i) => {
          // A value the row above already shows is left for the eye to carry down.
          const repeated =
            !!before &&
            i < line.keys.length - 1 &&
            JSON.stringify(before.keys.slice(0, i + 1)) ===
              JSON.stringify(line.keys.slice(0, i + 1));
          return (
            <th
              key={i}
              scope="row"
              className={cn(
                "px-2 text-left font-normal whitespace-nowrap text-text-primary",
                i === 0 && STUCK,
              )}
            >
              {repeated ? (
                <span className="sr-only">{read(i)}</span>
              ) : (
                picked(i)
              )}
            </th>
          );
        })}
        {subtotal && (
          <th
            scope="row"
            colSpan={grid.rows.length - line.keys.length + 1}
            className={cn(
              "px-2 text-left font-semibold whitespace-nowrap text-text-primary",
              line.keys.length === 1 && "sticky left-0",
              line.keys.length === 1 && "bg-[var(--bg-elevated)]",
            )}
          >
            {read(line.keys.length - 1)} total
          </th>
        )}
      </>
    );
  };

  return (
    <div
      className="max-h-80 overflow-auto rounded border border-[var(--border-subtle)]"
      role="region"
      aria-label={`Rows of ${label}`}
      tabIndex={0}
    >
      <table className="w-full border-collapse text-xs">
        <thead className="sticky top-0 z-10 bg-[var(--bg-surface)]">
          {Array.from({ length: depth }, (_, level) => (
            <tr key={level}>
              {level === 0 &&
                grid.rows.map((name, i) => (
                  <th
                    key={name}
                    scope="col"
                    rowSpan={depth}
                    className={cn(
                      HEAD,
                      "text-left align-bottom",
                      i === 0 && STUCK,
                    )}
                  >
                    {title(name)}
                  </th>
                ))}
              {level < grid.across.length
                ? headings(level).map((head) => (
                    <th
                      key={head.key}
                      scope="colgroup"
                      colSpan={head.span}
                      className={cn(HEAD, "text-right")}
                    >
                      <Pickable
                        selection={selection}
                        column={grid.across[level]}
                        value={head.value}
                      >
                        {head.text}
                      </Pickable>
                    </th>
                  ))
                : grid.columns.flatMap((_, i) =>
                    values.map((value) => (
                      <th
                        key={`${i}.${value.name}`}
                        scope="col"
                        className={cn(HEAD, "text-right")}
                      >
                        {title(value.name)}
                      </th>
                    )),
                  )}
              {totalled && level === 0 && (
                <th
                  scope="colgroup"
                  colSpan={values.length}
                  rowSpan={many ? grid.across.length : depth}
                  className={cn(HEAD, "text-right align-bottom")}
                >
                  Total
                </th>
              )}
              {totalled &&
                many &&
                level === depth - 1 &&
                values.map((value) => (
                  <th
                    key={`total.${value.name}`}
                    scope="col"
                    className={cn(HEAD, "text-right")}
                  >
                    {title(value.name)}
                  </th>
                ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {grid.lines.map((line, i) => {
            const subtotal = line.keys.length < grid.rows.length;
            return (
              <tr
                key={JSON.stringify(line.keys)}
                className={cn(
                  "h-7 border-b border-[var(--border-subtle)] last:border-0",
                  subtotal && "bg-[var(--bg-elevated)] font-semibold",
                )}
              >
                {rowHeads(line, grid.lines[i - 1])}
                {cells(line.cells, line.total, !subtotal)}
              </tr>
            );
          })}
        </tbody>
        {grid.totals && (
          <tfoot className="sticky bottom-0 z-10 bg-[var(--bg-surface)]">
            <tr className="h-7 border-t border-[var(--border-default)] font-semibold">
              <th
                scope="row"
                colSpan={grid.rows.length}
                className={cn(
                  "px-2 text-left font-semibold text-text-primary",
                  STUCK,
                )}
              >
                Total
              </th>
              {cells(grid.totals.cells, grid.totals.total, false)}
            </tr>
          </tfoot>
        )}
      </table>
    </div>
  );
}
