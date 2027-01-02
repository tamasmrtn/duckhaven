import type { ReactNode } from "react";
import { cn } from "@/utils";
import type { Cell } from "@/types/dashboard";
import { clickHint, pickable, type Mark, type Selection } from "../crossFilter";

/**
 * A dimension's value in a table: a button that filters by it, where the
 * widget's selection takes that column, and the value alone elsewhere.
 */
export function Pickable({
  selection,
  column,
  value,
  row,
  children,
}: {
  selection?: Selection;
  column: string;
  value: Cell | undefined;
  /** The value of every column in this one's row, in a table. */
  row?: Mark;
  children: ReactNode;
}) {
  if (!selection || value === undefined) return <>{children}</>;
  const mark = { [column]: value };
  const drills = selection.drill?.column === column;
  const behind =
    !!selection.through?.columns.has(column) &&
    selection.through.takes(mark, row);
  // A missing value names nothing to filter by, but has something behind it.
  const filters = pickable(selection.targets, [mark]).length > 0;
  if (!filters && !drills && !behind) return <>{children}</>;
  const on = selection.chosen[column]?.has(String(value)) ?? false;
  // The row matters only to what lies behind it.
  const beside: [Mark?] = selection.through ? [row] : [];
  return (
    <button
      type="button"
      aria-pressed={selection.targets[column] ? on : undefined}
      title={clickHint(selection, mark)}
      onClick={(e) =>
        selection.onPick([mark], e.ctrlKey || e.metaKey, ...beside)
      }
      onContextMenu={(e) => {
        e.preventDefault();
        selection.onAsk(mark, ...beside);
      }}
      className={cn(
        "max-w-full truncate rounded-sm align-middle hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)]",
        on && "font-semibold underline underline-offset-2",
      )}
    >
      {children}
    </button>
  );
}
