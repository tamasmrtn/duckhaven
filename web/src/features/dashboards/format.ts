import { formatBytes } from "@/utils";
import type { MetricFormat } from "@/types/semantic";
import type { Cell } from "@/types/dashboard";

/**
 * How a value should read: a measure's format from its metric, an SQL column's
 * from the dashboard file, or nothing.
 */
export interface ValueFormat {
  format?: MetricFormat | null;
  unit?: string | null;
  currency?: string | null;
  /** Digits after the point, when the file fixes them. */
  decimals?: number | null;
  /** How a duration reads: `units`, 1m 21s, or `clock`, 1:21.346. */
  style?: "units" | "clock" | null;
}

export interface FormatOptions {
  /**
   * 12.9K rather than 12,890: for a figure read at a glance, such as a KPI.
   * Below 10,000 a number is short enough to read in full. `"always"`
   * compacts whatever the size, so every tick on an axis that reaches
   * 10,000 reads in one style.
   */
  compact?: boolean | "always";
  /**
   * A change rather than a value: always signed, and a change in a percent
   * reads in percentage points, since +0.4% of 3.1% would be a different thing.
   */
  signed?: boolean;
  /** No trailing zero decimals, for an axis tick: €0 and €2.5, not €0.00. */
  trim?: boolean;
  /**
   * Thousands separators, on by default. Off for a count that names a thing
   * rather than an amount, such as a week or a year: 2024, not 2,024.
   */
  grouping?: boolean;
}

const COMPACT_FROM = 10_000;

/** A cell as a number, or null when it is not one. DECIMALs arrive as strings. */
export function toNumber(value: Cell): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "") {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function duration(seconds: number, signed: boolean): string {
  const sign = seconds < 0 ? "−" : signed && seconds > 0 ? "+" : "";
  const s = Math.abs(seconds);
  let text: string;
  if (s < 1) text = `${Math.round(s * 1000)} ms`;
  else if (s < 60) text = `${s.toFixed(s < 10 ? 1 : 0)} s`;
  else if (s < 3600) text = `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  else text = `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
  return sign + text;
}

/**
 * Seconds as a clock reads them: 81.346 is 1:21.346 at three decimals, and an
 * hour or more shows hours, 1:02:03.457. It rounds once, before splitting, so
 * 119.9996 reads 2:00.000 and never 1:60.000. `trim` drops a fraction's
 * trailing zeros, for an axis tick: 1:20, not 1:20.000.
 */
export function clock(
  seconds: number,
  decimals = 0,
  { signed = false, trim = false }: { signed?: boolean; trim?: boolean } = {},
): string {
  const scale = 10 ** decimals;
  const total = Math.round(Math.abs(seconds) * scale);
  const sign =
    total === 0 ? "" : seconds < 0 ? "−" : signed && seconds > 0 ? "+" : "";
  const whole = Math.floor(total / scale);
  let fraction =
    decimals > 0 ? String(total % scale).padStart(decimals, "0") : "";
  if (trim) fraction = fraction.replace(/0+$/, "");
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const ss = String(whole % 60).padStart(2, "0");
  const time =
    h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
  return `${sign}${time}${fraction ? `.${fraction}` : ""}`;
}

/**
 * A value as a reader should see it, following its metric's format: a percent
 * is a ratio (0.25 reads 25%), a duration is in seconds, bytes are bytes. A
 * value that is not a number shows as it came.
 */
export function formatValue(
  value: Cell,
  fmt: ValueFormat = {},
  {
    compact = false,
    signed = false,
    trim = false,
    grouping = true,
  }: FormatOptions = {},
): string {
  if (value === null || value === undefined) return "—";
  const n = toNumber(value);
  if (n === null) return String(value);
  const sign = signed ? ("exceptZero" as const) : ("auto" as const);
  compact = compact === "always" || (compact && Math.abs(n) >= COMPACT_FROM);
  // A tick sits on a round step and a compact figure keeps one decimal, so
  // the file's decimals are for values read in full.
  const fixed =
    fmt.decimals != null && !trim && !compact
      ? {
          minimumFractionDigits: fmt.decimals,
          maximumFractionDigits: fmt.decimals,
        }
      : null;
  switch (fmt.format) {
    case "percent":
      if (signed) {
        const points = new Intl.NumberFormat(undefined, {
          maximumFractionDigits: 1,
          ...fixed,
          signDisplay: sign,
        }).format(n * 100);
        return `${points} pts`;
      }
      return new Intl.NumberFormat(undefined, {
        style: "percent",
        maximumFractionDigits: 1,
        ...fixed,
        signDisplay: sign,
      }).format(n);
    case "currency":
      if (fmt.currency) {
        return new Intl.NumberFormat(undefined, {
          style: "currency",
          currency: fmt.currency,
          notation: compact ? "compact" : "standard",
          maximumFractionDigits: compact ? 1 : 2,
          ...(trim && { minimumFractionDigits: 0 }),
          ...fixed,
          signDisplay: sign,
        }).format(n);
      }
      break;
    case "duration":
      if (fmt.style === "clock") {
        // A tick may fall between whole seconds, so it keeps what it needs.
        const decimals = trim ? Math.max(fmt.decimals ?? 0, 3) : fmt.decimals;
        return clock(n, decimals ?? 0, { signed, trim });
      }
      return duration(n, signed);
    case "bytes": {
      const text = formatBytes(Math.abs(Math.round(n)));
      return n < 0 ? `−${text}` : signed && n > 0 ? `+${text}` : text;
    }
  }
  const text = new Intl.NumberFormat(undefined, {
    notation: compact ? "compact" : "standard",
    maximumFractionDigits: compact ? 1 : 2,
    ...fixed,
    signDisplay: sign,
    useGrouping: grouping,
  }).format(n);
  return fmt.unit ? `${text} ${fmt.unit}` : text;
}

const MIDNIGHT =
  /^(\d{4}-\d{2}-\d{2})[T ]00:00:00(?:\.0+)?(?:Z|[+-]00(?::?00)?)?$/;

/**
 * A time cell as a reader should see it. A week or a month arrives as the
 * timestamp of its first midnight, which is a day, so it reads as that date.
 */
export function formatTime(value: Cell): string {
  if (value === null || value === undefined) return "—";
  const text = String(value);
  return MIDNIGHT.exec(text)?.[1] ?? text;
}

/** A change, rounded like the value beside it: +2.5K beside 12.6K. */
export function formatDelta(
  delta: Cell,
  beside: Cell,
  fmt: ValueFormat,
): string {
  const large = Math.abs(toNumber(beside) ?? 0) >= COMPACT_FROM;
  return formatValue(delta, fmt, {
    signed: true,
    compact: large ? "always" : true,
  });
}

/** A relative change as a signed percent: 0.125 reads +12.5%. */
export function formatChange(ratio: number): string {
  return new Intl.NumberFormat(undefined, {
    style: "percent",
    maximumFractionDigits: 1,
    signDisplay: "exceptZero",
  }).format(ratio);
}
