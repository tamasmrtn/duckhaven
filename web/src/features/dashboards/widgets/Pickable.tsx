import type { ReactNode } from "react";
import { cn } from "@/utils";
import type { Cell } from "@/types/dashboard";
import { actionable, clickHint, type Selection } from "../crossFilter";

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
    !selection ||
    !actionable(selection, { [column]: value ?? null }) ||
    value === undefined ||
    // A missing value names nothing to filter by, but can be drilled into.
    ((value === null || value === "") && selection.drill?.column !== column)
  ) {
    return <>{children}</>;
  }
  const on = selection.chosen[column]?.has(String(value)) ?? false;
  return (
    <button
      type="button"
      aria-pressed={selection.targets[column] ? on : undefined}
      title={clickHint(selection, { [column]: value })}
      onClick={(e) =>
        selection.onPick([{ [column]: value }], e.ctrlKey || e.metaKey)
      }
      onContextMenu={(e) => {
        e.preventDefault();
        selection.onAsk({ [column]: value });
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
