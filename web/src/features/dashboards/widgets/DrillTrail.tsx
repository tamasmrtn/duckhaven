import { Button } from "@/components/ui/button";
import type { RunDrill } from "@/types/dashboard";
import { formatPeriod } from "../chartData";

/** How one step reads: the value picked, a period as its grain writes it. */
function stepText(drill: RunDrill, i: number): string {
  const { value, name } = drill.trail[i];
  if (value === null || value === "") return "(none)";
  return drill.kind === "time"
    ? formatPeriod(String(value), name, true)
    : String(value);
}

/**
 * The way back up out of a drill: each step, back to the whole. A widget that
 * could not be answered keeps it, so a step that no longer works can be undone.
 */
export function DrillTrail({
  title,
  drill,
  onBack,
}: {
  title: string;
  drill?: RunDrill;
  /** Keeps only the first `steps` steps. */
  onBack: (steps: number) => void;
}) {
  const names = [
    "All",
    ...(drill?.trail ?? []).map((_, i) => stepText(drill!, i)),
  ];
  return (
    <nav aria-label={`Drilled into ${title}`}>
      <ol className="flex flex-wrap items-center gap-1 text-2xs text-text-tertiary">
        {names.map((name, i) => (
          <li key={i} className="flex min-w-0 items-center gap-1">
            {i > 0 && <span aria-hidden>›</span>}
            {i > 0 && i === names.length - 1 ? (
              <span aria-current="location" className="text-text-primary">
                {name}
              </span>
            ) : (
              <Button
                variant="outline"
                size="sm"
                className="h-6 px-2 text-2xs"
                onClick={() => onBack(i)}
              >
                {name}
              </Button>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}
