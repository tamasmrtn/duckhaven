import type { Cell, ColorRule, RunColumn } from "@/types/dashboard";
import type { Scale } from "../charts/colorScale";
import { inkOn } from "../charts/colorScale";
import { colourOf, matches } from "../charts/style";
import { formatTime, formatValue } from "../format";

const NUMERIC =
  /^(U?(TINYINT|SMALLINT|INTEGER|INT|BIGINT|HUGEINT)|FLOAT|REAL|DOUBLE|DECIMAL.*|NUMERIC.*)$/i;

const TIME = /^(DATE|TIMESTAMP.*)$/i;

export function numeric(column: RunColumn): boolean {
  return (
    column.role === "measure" || (!!column.type && NUMERIC.test(column.type))
  );
}

/** A value as its column reads it. */
export function display(value: Cell | undefined, column: RunColumn): string {
  if (value === null || value === undefined) return "—";
  if (
    column.role === "measure" ||
    column.format != null ||
    column.decimals != null
  )
    return formatValue(value, column);
  if (column.role === "time" || TIME.test(column.type ?? ""))
    return formatTime(value);
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/**
 * A cell's fill: the first rule its value meets, else its place on the scale.
 * The text takes whichever of white and black reads on it.
 */
export function fill(
  column: string,
  value: Cell | undefined,
  rules: ColorRule[] | undefined,
  scale: Scale | null,
  number: number | null,
  dark: boolean,
): { backgroundColor: string; color: string } | undefined {
  const rule = rules?.find(
    (r) => r.when.column === column && matches(r.when, value ?? null),
  );
  const background = rule
    ? colourOf(rule.color, dark)
    : scale && number !== null
      ? scale.at(number)
      : null;
  return background
    ? { backgroundColor: background, color: inkOn(background) }
    : undefined;
}
