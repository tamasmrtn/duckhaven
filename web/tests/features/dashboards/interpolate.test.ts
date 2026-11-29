import { describe, expect, it } from "vitest";
import {
  interpolate,
  parameterText,
  PENDING,
  withLabels,
} from "@/features/dashboards/interpolate";
import type { ParameterSpec, RunParameter } from "@/types/dashboard";

const SEASONS: RunParameter = {
  type: "parameter",
  name: "season",
  state: "ok",
  options: [
    { value: 3, label: "Summer" },
    { value: 2, label: "Spring" },
    { value: 1 },
  ],
  bounds: null,
  truncated: false,
};

describe("interpolate", () => {
  const values = { season: "Summer", period: "Last 30 days" };

  it("fills each name it holds, and leaves the rest as written", () => {
    expect(interpolate("Weeks, $season ($period)", values)).toBe(
      "Weeks, Summer (Last 30 days)",
    );
    expect(interpolate("$Season, $regions, $5", values)).toBe("$Season, $regions, $5");
  });

  it("reads $$ as a dollar sign", () => {
    expect(interpolate("$$season costs $$5", values)).toBe("$season costs $5");
  });

  it("does not read a name off the object prototype", () => {
    expect(interpolate("$constructor", {})).toBe("$constructor");
  });
});

describe("parameterText", () => {
  it("names a choice by its label, or its value when it has none", () => {
    expect(parameterText({ type: "select", value: "3" }, SEASONS)).toBe(
      "Summer",
    );
    expect(parameterText({ type: "select", value: 1 }, SEASONS)).toBe("1");
    expect(parameterText({ type: "dimension", value: "NL" })).toBe("NL");
  });

  it("names three of a list and counts the rest", () => {
    expect(parameterText({ type: "select", value: ["3", "2"] }, SEASONS)).toBe(
      "Summer, Spring",
    );
    expect(
      parameterText({ type: "dimension", value: ["a", "b", "c", "d", "e"] }),
    ).toBe("a, b, c and 2 more");
  });

  it("says All while nothing is chosen, except of a required select", () => {
    expect(parameterText({ type: "dimension", value: null })).toBe("All");
    expect(parameterText({ type: "select", value: [] })).toBe("All");
    expect(parameterText({ type: "select", value: null, required: true })).toBe(
      PENDING,
    );
  });

  it("writes a range as its ends, a switch as On or Off, a window as its text", () => {
    expect(parameterText({ type: "range", value: [20, 40] })).toBe("20–40");
    expect(parameterText({ type: "boolean", value: true })).toBe("On");
    expect(parameterText({ type: "boolean", value: false })).toBe("Off");
    expect(
      parameterText({
        type: "time_range",
        value: "last_7_days",
        window: { start: null, end: null, text: "Last 7 days" },
      }),
    ).toBe("Last 7 days");
  });

  it("keeps a range inside what its bounds query says the data spans, as the slider does", () => {
    const weeks: RunParameter = {
      type: "parameter",
      name: "weeks",
      state: "ok",
      options: null,
      bounds: { min: 1, max: 71 },
      truncated: false,
    };
    expect(parameterText({ type: "range", value: [1, 100] }, weeks)).toBe(
      "1–71",
    );
    expect(parameterText({ type: "range", value: [10, 40] }, weeks)).toBe(
      "10–40",
    );
    // Bounds that span nothing leave the range as it is.
    const flat = { ...weeks, bounds: { min: 5, max: 5 } };
    expect(parameterText({ type: "range", value: [1, 100] }, flat)).toBe(
      "1–100",
    );
  });

  it("cuts a long value at 80 characters", () => {
    const text = parameterText({ type: "dimension", value: "x".repeat(200) });
    expect(text).toHaveLength(80);
    expect(text.endsWith("…")).toBe(true);
  });
});

describe("withLabels", () => {
  const parameters: Record<string, ParameterSpec> = {
    season: { type: "select", label: "Season", options: { sql: "SELECT 1" } },
    regions: { type: "dimension", model: "stores", dimension: "region" },
  };

  it("names each parameter by its label, or its name", () => {
    expect(withLabels("Weeks, $season, $regions, $other", parameters)).toBe(
      "Weeks, Season, regions, $other",
    );
  });

  it("uses names where the parameters are not known", () => {
    expect(withLabels("Weeks, $season, $$5")).toBe("Weeks, season, $5");
  });
});
