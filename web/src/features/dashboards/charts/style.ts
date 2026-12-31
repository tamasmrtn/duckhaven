/**
 * What a file says about colour and time labels, as the chart draws it: pure
 * functions, so each rule is one place.
 */
import {
  NEUTRAL,
  resolve,
  SERIES,
  visible,
} from "@/components/charts/chartColors";
import type { Cell, ColorRule, Colour } from "@/types/dashboard";
import { toNumber } from "../format";

/**
 * A colour a file chose, on this theme. A single value is lifted where it would
 * not be seen; a pair names each theme's own, drawn as given.
 */
export function colourOf(colour: Colour, dark: boolean): string {
  if (typeof colour === "string") return visible(colour, dark) || colour;
  return dark ? colour.dark : colour.light;
}

/** The colour of a palette slot, or the neutral grey for none. */
export function slotColour(
  slot: number | null,
  palette: Colour[] | null | undefined,
  dark: boolean,
): string {
  if (slot === null) return resolve(NEUTRAL, dark);
  if (palette?.length) return colourOf(palette[slot % palette.length], dark);
  return resolve(SERIES[slot % SERIES.length], dark);
}

/** Two cells in order: as numbers where both are numbers, else as text. */
export function compare(a: Cell, b: Cell): number {
  const x = toNumber(a);
  const y = toNumber(b);
  if (x !== null && y !== null) return x - y;
  return String(a).localeCompare(String(b));
}

/** Whether `cell` meets the rule's condition. A missing value meets none. */
export function matches(when: ColorRule["when"], cell: Cell): boolean {
  if (cell === null || cell === undefined) return false;
  const { op, value } = when;
  if (Array.isArray(value)) {
    if (op === "in") return value.some((v) => compare(cell, v) === 0);
    return (
      op === "between" &&
      compare(cell, value[0]) >= 0 &&
      compare(cell, value[1]) <= 0
    );
  }
  const order = compare(cell, value);
  switch (op) {
    case "eq":
      return order === 0;
    case "ne":
      return order !== 0;
    case "gt":
      return order > 0;
    case "gte":
      return order >= 0;
    case "lt":
      return order < 0;
    case "lte":
      return order <= 0;
    default:
      return false;
  }
}

const SHORT = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];
const LONG = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];
const STAMP = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/;

/**
 * A date or timestamp in DuckDB's strftime letters. The text is read as it is,
 * so no time zone moves a midnight to the day before. Anything else passes
 * through, as does a letter this does not know.
 */
export function formatDate(value: string, format: string): string {
  const m = STAMP.exec(value);
  if (!m) return value;
  const [, year, month, day, hour = "00", minute = "00"] = m;
  const parts: Record<string, string> = {
    Y: year,
    y: year.slice(2),
    m: month,
    d: day,
    "-d": String(Number(day)),
    b: SHORT[Number(month) - 1],
    B: LONG[Number(month) - 1],
    H: hour,
    M: minute,
    "%": "%",
  };
  return format.replace(/%(-d|.)/g, (all, key: string) => parts[key] ?? all);
}
