import { lazy, Suspense } from "react";
import { ArrowDown, ArrowUp, Minus } from "lucide-react";
import { useIsDark } from "@/hooks/useIsDark";
import { cn } from "@/utils";
import type { Cell, RunColumn, RunWidget } from "@/types/dashboard";
import { colourOf, matches, slotColour } from "../charts/style";
import { formatChange, formatValue, toNumber } from "../format";

const TONE = {
  good: "text-[var(--status-success)]",
  bad: "text-[var(--status-failed)]",
  neutral: "text-text-secondary",
};

// Drawn by the chart engine, so it loads with the first history, not with the page.
const Sparkline = lazy(() =>
  import("./Sparkline").then((m) => ({ default: m.Sparkline })),
);

/**
 * One headline number, with how it moved against the period it is compared
 * with. The change is coloured by whether it is good news for this metric, as
 * its polarity says, and always carries an arrow and words as well.
 *
 * With a target, a bar shows how far the number is towards it. With a history,
 * a small chart shows its shape. A colour rule colours the number.
 */
export function KpiWidget({ event }: { event: RunWidget }) {
  const rows = event.rows!;
  const measure = event.chart?.y[0];
  const at = rows.columns.findIndex((c) => c.name === measure?.field);
  const column = rows.columns[at];
  const value = at >= 0 ? (rows.data[0]?.[at] ?? null) : null;
  const compare = event.compare;
  const delta = compare ? toNumber(compare.delta) : null;
  const tone =
    compare?.good === true
      ? "good"
      : compare?.good === false
        ? "bad"
        : "neutral";
  const Arrow =
    delta == null || delta === 0 ? Minus : delta > 0 ? ArrowUp : ArrowDown;
  const direction =
    delta == null || delta === 0 ? "No change" : delta > 0 ? "Up" : "Down";
  const verdict = tone === "good" ? ", good" : tone === "bad" ? ", bad" : "";
  const dark = useIsDark();
  const cellOf = (name: string): Cell =>
    rows.data[0]?.[rows.columns.findIndex((c) => c.name === name)] ?? null;
  const rule = (event.chart?.color_rules ?? []).find((r) =>
    matches(r.when, cellOf(r.when.column)),
  );

  return (
    <div className="flex flex-col gap-1">
      <p
        className="text-2xl font-semibold leading-tight text-text-primary"
        title={formatValue(value, column)}
        style={rule ? { color: colourOf(rule.color, dark) } : undefined}
        data-testid="kpi-value"
      >
        {formatValue(value, column, { compact: true })}
      </p>
      {compare && (
        <p
          className={cn(
            // Positioned, so the screen-reader words stay inside the card
            // rather than stretching the page past a scrolled container.
            "relative flex items-center gap-1 text-xs font-medium",
            TONE[tone],
          )}
          data-testid="kpi-delta"
        >
          {/* Never squeezed: the arrow says the direction without colour. */}
          <Arrow className="size-3.5 shrink-0" aria-hidden />
          <span className="sr-only">
            {direction}
            {verdict}:
          </span>
          {compare.delta_pct != null && (
            <span>{formatChange(compare.delta_pct)}</span>
          )}
          {delta != null && (
            <span
              className={compare.delta_pct != null ? "text-text-tertiary" : ""}
            >
              {compare.delta_pct != null ? "(" : ""}
              {formatValue(compare.delta, column, {
                compact: true,
                signed: true,
              })}
              {compare.delta_pct != null ? ")" : ""}
            </span>
          )}
          {delta == null && <span>No earlier value to compare with</span>}
        </p>
      )}
      {event.target && column && (
        <Target
          target={event.target}
          column={column}
          down={measure?.polarity === "down_good"}
        />
      )}
      {event.sparkline && column && (
        <Suspense fallback={<div className="h-9" />}>
          <Sparkline
            history={event.sparkline}
            column={column}
            bars={event.chart?.sparkline === "bar"}
          />
        </Suspense>
      )}
      <p className="text-2xs text-text-tertiary">
        {event.scope.window?.text ?? "All time"}
      </p>
      {compare?.window_text && (
        <p className="-mt-1 text-2xs text-text-tertiary">
          Compared with {lowerFirst(compare.window_text)}
        </p>
      )}
    </div>
  );
}

/** How far the number is towards what it is measured against. */
function Target({
  target,
  column,
  down,
}: {
  target: NonNullable<RunWidget["target"]>;
  column: RunColumn;
  /** Less is better, so passing the target is bad news. */
  down: boolean;
}) {
  const dark = useIsDark();
  const goal = formatValue(target.value, column, { compact: true });
  const share =
    target.share === null
      ? null
      : formatValue(target.share, { format: "percent" });
  const reached = (target.share ?? 0) >= 1;
  const text = share ? `${share} of target ${goal}` : `Target ${goal}`;
  return (
    <div className="flex flex-col gap-1" data-testid="kpi-target">
      <p className="text-2xs text-text-secondary">{text}</p>
      {target.share !== null && (
        <div
          role="progressbar"
          aria-label="Progress to target"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(
            Math.min(1, Math.max(0, target.share)) * 100,
          )}
          aria-valuetext={text}
          className="h-1.5 overflow-hidden rounded-full bg-[var(--border-subtle)]"
        >
          <div
            className="h-full rounded-full"
            style={{
              width: `${Math.min(1, Math.max(0, target.share)) * 100}%`,
              backgroundColor: !reached
                ? slotColour(0, null, dark)
                : down
                  ? "var(--status-failed)"
                  : "var(--status-success)",
            }}
          />
        </div>
      )}
    </div>
  );
}

function lowerFirst(text: string): string {
  return text.charAt(0).toLowerCase() + text.slice(1);
}
