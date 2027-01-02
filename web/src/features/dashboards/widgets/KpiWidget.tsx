import { lazy, Suspense } from "react";
import { AlertTriangle, ArrowDown, ArrowUp, Check, Minus } from "lucide-react";
import { useIsDark } from "@/hooks/useIsDark";
import { cn } from "@/utils";
import type { Cell, RunColumn, RunWidget } from "@/types/dashboard";
import { colourOf, matches, slotColour } from "../charts/style";
import { formatChange, formatDelta, formatValue, toNumber } from "../format";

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
export function KpiWidget({
  event,
  window,
}: {
  event: RunWidget;
  /** The window to name, where the filter bar does not already. */
  window?: string | null;
}) {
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

  // "Previous period: 1 – 30 Nov 2026" compares with its dates.
  const against = compare?.window_text?.split(": ").pop();

  return (
    // Fills the card, so that the histories of a row of cards end on one line.
    <div className="flex h-full flex-col gap-1">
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
            "relative flex flex-wrap items-center gap-x-1 text-xs font-medium",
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
              {formatDelta(compare.delta, value, column)}
              {compare.delta_pct != null ? ")" : ""}
            </span>
          )}
          {delta == null && <span>No earlier value to compare with</span>}
          {delta != null && against && (
            <span
              className="font-normal text-text-tertiary"
              title={compare.window_text!}
            >
              vs {against}
            </span>
          )}
        </p>
      )}
      {event.target && column && (
        <Target
          target={event.target}
          column={column}
          down={measure?.polarity === "down_good"}
        />
      )}
      {((event.sparkline && column) || window) && (
        <div className="mt-auto flex flex-col gap-1">
          {event.sparkline && column && (
            <Suspense fallback={<div className="h-9" />}>
              <Sparkline
                history={event.sparkline}
                column={column}
                bars={event.chart?.sparkline === "bar"}
              />
            </Suspense>
          )}
          {window && <p className="text-2xs text-text-tertiary">{window}</p>}
        </div>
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
  if (target.applies === false) {
    return (
      <p className="text-2xs text-text-secondary" data-testid="kpi-target">
        Target {goal} applies to the unfiltered view
      </p>
    );
  }
  const share =
    target.share === null
      ? null
      : formatValue(target.share, { format: "percent" });
  const reached = (target.share ?? 0) >= 1;
  const Icon = down ? AlertTriangle : Check;
  const text = share ? `${share} of target ${goal}` : `Target ${goal}`;
  // The bar runs to the larger of the number and its target, and a mark stands
  // at the target, so that past it still reads as how far past.
  const scale = Math.max(1, target.share ?? 0);
  const filled = (Math.max(0, target.share ?? 0) / scale) * 100;
  return (
    <div className="flex flex-col gap-1" data-testid="kpi-target">
      <p className="flex items-center gap-1 text-2xs text-text-secondary">
        {reached && (
          <Icon
            className={cn("size-3 shrink-0", down ? TONE.bad : TONE.good)}
            aria-hidden
          />
        )}
        {text}
      </p>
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
          className="relative h-1.5 rounded-full bg-[var(--border-subtle)]"
        >
          <div
            className="h-full rounded-full"
            style={{
              width: `${filled}%`,
              backgroundColor: !reached
                ? slotColour(0, null, dark)
                : down
                  ? "var(--status-failed)"
                  : "var(--status-success)",
            }}
          />
          {/* Taller than the bar, and inside it at its far end. */}
          <div
            className="absolute -inset-y-0.5 w-0.5 -translate-x-full bg-text-primary"
            style={{ left: `${100 / scale}%` }}
            data-testid="kpi-target-mark"
          />
        </div>
      )}
    </div>
  );
}
