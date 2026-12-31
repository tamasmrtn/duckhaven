import type { ReactNode } from "react";
import { cn } from "@/utils";
import type { Cell } from "@/types/dashboard";
import { clickHint, type Selection } from "../crossFilter";

/**
 * A dimension's value in a table: a button that filters by it, where the
 * widget's selection takes that column, and the value alone elsewhere.
 */
export function Pickable({
  selection,
  column,
  value,
  children,
}: {
  selection?: Selection;
  column: string;
  value: Cell | undefined;
  children: ReactNode;
}) {
  if (
    !selection?.targets[column] ||
    value === null ||
    value === undefined ||
    value === ""
  ) {
    return <>{children}</>;
  }
  const on = selection.chosen[column]?.has(String(value)) ?? false;
  return (
    <button
      type="button"
      aria-pressed={on}
      title={clickHint(selection, { [column]: value })}
      onClick={(e) =>
        selection.onPick([{ [column]: value }], e.ctrlKey || e.metaKey)
      }
      className={cn(
        "max-w-full truncate rounded-sm align-middle hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)]",
        on && "font-semibold underline underline-offset-2",
      )}
    >
      {children}
    </button>
  );
}
