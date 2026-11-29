import { describe, expect, it } from "vitest";
import {
  interpolate,
  parameterText,
  PENDING,
  withLabels,
} from "@/features/dashboards/interpolate";
import type { ParameterSpec, RunParameter } from "@/types/dashboard";

const RACES: RunParameter = {
  type: "parameter",
  name: "race",
  state: "ok",
  options: [
    { value: 3, label: "Melbourne" },
    { value: 2, label: "Jeddah" },
    { value: 1 },
  ],
  bounds: null,
  truncated: false,
};

describe("interpolate", () => {
  const values = { race: "Melbourne", period: "Last 30 days" };

  it("fills each name it holds, and leaves the rest as written", () => {
    expect(interpolate("Laps, $race ($period)", values)).toBe(
      "Laps, Melbourne (Last 30 days)",
    );
    expect(interpolate("$Race, $teams, $5", values)).toBe("$Race, $teams, $5");
  });

  it("reads $$ as a dollar sign", () => {
    expect(interpolate("$$race costs $$5", values)).toBe("$race costs $5");
  });

  it("does not read a name off the object prototype", () => {
    expect(interpolate("$constructor", {})).toBe("$constructor");
  });
});

describe("parameterText", () => {
  it("names a choice by its label, or its value when it has none", () => {
    expect(parameterText({ type: "select", value: "3" }, RACES)).toBe(
      "Melbourne",
    );
    expect(parameterText({ type: "select", value: 1 }, RACES)).toBe("1");
    expect(parameterText({ type: "dimension", value: "NL" })).toBe("NL");
  });

  it("names three of a list and counts the rest", () => {
    expect(parameterText({ type: "select", value: ["3", "2"] }, RACES)).toBe(
      "Melbourne, Jeddah",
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
    const laps: RunParameter = {
      type: "parameter",
      name: "laps",
      state: "ok",
      options: null,
      bounds: { min: 1, max: 71 },
      truncated: false,
    };
    expect(parameterText({ type: "range", value: [1, 100] }, laps)).toBe(
      "1–71",
    );
    expect(parameterText({ type: "range", value: [10, 40] }, laps)).toBe(
      "10–40",
    );
    // Bounds that span nothing leave the range as it is.
    const flat = { ...laps, bounds: { min: 5, max: 5 } };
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
    race: { type: "select", label: "Race", options: { sql: "SELECT 1" } },
    teams: { type: "dimension", model: "f1", dimension: "team" },
  };

  it("names each parameter by its label, or its name", () => {
    expect(withLabels("Laps, $race, $teams, $other", parameters)).toBe(
      "Laps, Race, teams, $other",
    );
  });

  it("uses names where the parameters are not known", () => {
    expect(withLabels("Laps, $race, $$5")).toBe("Laps, race, $5");
  });
});
