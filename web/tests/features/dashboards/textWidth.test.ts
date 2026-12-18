import { describe, expect, it } from "vitest";
import {
  TICK_GUTTER,
  textWidth,
} from "@/features/dashboards/widgets/textWidth";

// Widths of 11px Inter measured in Chromium, which the estimate must not fall
// short of, or an axis cuts the first character of its widest tick.
const MEASURED: [string, number][] = [
  ["$40K", 28],
  ["$100K", 35],
  ["8,000", 31],
  ["600 ms", 40],
  ["1:24.000", 45],
  ["Enterprise", 54],
  ["Segment 10", 61],
];

describe("textWidth", () => {
  it.each(MEASURED)("holds %s whole", (text, measured) => {
    expect(textWidth(text)).toBeGreaterThanOrEqual(measured);
  });

  it("does not run far past what is measured, which would waste the plot's room", () => {
    for (const [text, measured] of MEASURED) {
      expect(textWidth(text)).toBeLessThanOrEqual(measured * 1.25);
    }
  });

  it("counts a currency sign as wide as a digit", () => {
    expect(textWidth("$4")).toBe(textWidth("44"));
  });

  it("leaves a gutter past the widest tick for the tick margin", () => {
    expect(textWidth("$40K") + TICK_GUTTER).toBeGreaterThanOrEqual(28 + 7);
  });
});
