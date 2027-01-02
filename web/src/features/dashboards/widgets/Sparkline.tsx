import { useIsDark } from "@/hooks/useIsDark";
import type { RunColumn, RunWidget } from "@/types/dashboard";
import { formatPeriod } from "../chartData";
import { EChart } from "../charts/EChart";
import { sparklineOption } from "../charts/options/sparkline";
import { slotColour } from "../charts/style";
import { chartTheme } from "../charts/theme";
import { itemTooltip } from "../charts/tooltip";
import { formatValue } from "../format";

/** The number's history, as a picture with its ends and range said in words. */
export function Sparkline({
  history,
  column,
  bars,
}: {
  history: NonNullable<RunWidget["sparkline"]>;
  column: RunColumn;
  bars: boolean;
}) {
  const dark = useIsDark();
  const values = history.y;
  const known = values.filter((v): v is number => v !== null);
  if (known.length === 0) return null;
  const read = (v: number | null) => formatValue(v, column, { compact: true });
  const at = (i: number) =>
    history.x[i]
      ? formatPeriod(history.x[i], history.grain ?? "day", true)
      : `Point ${i + 1}`;
  const summary = `History of ${values.length} points, from ${read(known[0])} to ${read(known[known.length - 1])}, between ${read(Math.min(...known))} and ${read(Math.max(...known))}.`;
  return (
    <div role="img" aria-label={summary} className="h-9">
      <EChart
        option={sparklineOption({
          values,
          bars,
          color: slotColour(0, null, dark),
          theme: chartTheme(dark),
          tooltip: (i) =>
            itemTooltip({ title: at(i), lines: [{ value: read(values[i]) }] }),
        })}
      />
    </div>
  );
}
