import { describe, expect, it } from "vitest";
import {
  hasParameters,
  parseDashboardSearch,
  pruned,
  runParams,
  type Listed,
  sameChoice,
  SKIP_REASONS,
  valueText,
  withoutParameters,
  withParameter,
  withSelection,
} from "@/features/dashboards/params";
import type { ParameterSpec, RunParameter, RunStart } from "@/types/dashboard";

describe("dashboard search", () => {
  it("keeps only the parameters, as plain values", () => {
    const search = parseDashboardSearch({
      "p.period": "last_7_days",
      "p.country": null,
      "p.store": 12,
      "p.": "nameless",
      "p.nested": { a: 1 },
      tab: "x",
    });
    expect(search).toEqual({
      "p.period": "last_7_days",
      "p.country": null,
      "p.store": 12,
    });
    expect(runParams(search)).toEqual({
      period: "last_7_days",
      country: null,
      store: 12,
    });
  });

  it("keeps present mode and a refresh it offers, apart from the parameters", () => {
    const search = parseDashboardSearch({
      "p.country": "NL",
      present: true,
      refresh: 15,
    });
    expect(search).toEqual({ "p.country": "NL", present: true, refresh: 15 });
    expect(runParams(search)).toEqual({ country: "NL" });
    expect(withoutParameters(search)).toEqual({ present: true, refresh: 15 });
    expect(hasParameters(withoutParameters(search))).toBe(false);

    // Only what the app writes: no other interval, and present only as true.
    expect(parseDashboardSearch({ present: "yes", refresh: 1 })).toEqual({});
  });

  it("sets a parameter, or takes it out of the URL", () => {
    const search = { "p.country": "NL", present: true };
    expect(withParameter(search, "country", "DE")).toEqual({
      "p.country": "DE",
      present: true,
    });
    expect(withParameter(search, "country", undefined)).toEqual({
      present: true,
    });
    expect(withParameter(search, "country", null)).toEqual({
      "p.country": null,
      present: true,
    });
  });
});

describe("list values", () => {
  it("keeps a list of plain values, up to a hundred, and drops anything else", () => {
    const search = parseDashboardSearch({
      "p.teams": ["Ferrari", "McLaren"],
      "p.laps": [20, 40],
      "p.nested": [["a"]],
      "p.nulls": ["a", null],
      "p.many": Array.from({ length: 101 }, (_, i) => `t${i}`),
    });
    expect(search).toEqual({
      "p.teams": ["Ferrari", "McLaren"],
      "p.laps": [20, 40],
    });
    expect(runParams(search)).toEqual({
      teams: ["Ferrari", "McLaren"],
      laps: [20, 40],
    });
  });

  it("compares lists as sets, and one value as a list of one", () => {
    expect(sameChoice(["a", "b"], ["b", "a"])).toBe(true);
    expect(sameChoice(["a"], "a")).toBe(true);
    expect(sameChoice([], null)).toBe(true);
    expect(sameChoice(["a"], ["a", "b"])).toBe(false);
    expect(sameChoice([2], ["2"])).toBe(true);
    expect(sameChoice("a", "b")).toBe(false);
  });

  it("leaves the URL when a click chooses what the file sets", () => {
    const parameters: Record<string, ParameterSpec> = {
      teams: {
        type: "dimension",
        model: "f1",
        dimension: "team",
        multiple: true,
        default: ["Ferrari", "McLaren"],
      },
    };
    expect(
      withSelection({ "p.teams": ["Ferrari"] }, parameters, "teams", [
        "McLaren",
        "Ferrari",
      ]),
    ).toEqual({});
    expect(withSelection({}, parameters, "teams", ["Ferrari"])).toEqual({
      "p.teams": ["Ferrari"],
    });
    expect(withSelection({}, parameters, "teams", null)).toEqual({
      "p.teams": null,
    });
  });

  it("reads a list, a range and a switch as text", () => {
    expect(valueText("dimension", ["a", "b"])).toBe("a, b");
    expect(valueText("dimension", ["a", "b", "c", "d", "e"])).toBe(
      "a, b, c and 2 more",
    );
    expect(valueText("dimension", "NL")).toBe("NL");
    expect(valueText("range", [20, 40])).toBe("20–40");
    expect(valueText("boolean", true)).toBe("on");
    expect(valueText("boolean", false)).toBe("off");
  });

  it("says why a query widget is not filtered by a range or a switch", () => {
    expect(SKIP_REASONS.sql_only).toBe("only an SQL widget can use it");
  });
});

describe("pruning what a narrowed list no longer offers", () => {
  const PARAMS: Record<string, ParameterSpec> = {
    teams: {
      type: "dimension",
      model: "f1",
      dimension: "team",
      multiple: true,
    },
    drivers: {
      type: "dimension",
      model: "f1",
      dimension: "driver",
      multiple: true,
    },
    race: {
      type: "select",
      required: true,
      options: { sql: "SELECT key AS value FROM races" },
    },
    lap: {
      type: "select",
      options: {
        sql: "SELECT lap AS value FROM laps WHERE race = $r",
        params: { r: "$race" },
      },
    },
  };
  const offered = (
    name: string,
    values: (string | number)[],
    more: Partial<RunParameter> = {},
  ): RunParameter => ({
    type: "parameter",
    name,
    state: "ok",
    options: values.map((value) => ({ value })),
    bounds: null,
    truncated: false,
    ...more,
  });
  const run = (
    values: Record<string, unknown>,
    ...lists: RunParameter[]
  ): Listed => ({
    start: {
      parameters: Object.entries(values).map(([name, value]) => ({
        name,
        type: "dimension",
        value,
        window: null,
      })),
    } as RunStart,
    parameters: Object.fromEntries(lists.map((l) => [l.name, l])),
    listed: lists.map((l) => l.name),
  });

  it("takes out the drivers of a team no longer chosen", () => {
    const search = { "p.teams": ["T2"], "p.drivers": ["VER", "HAM"] };
    const listed = run({ teams: ["T2"] }, offered("drivers", ["HAM", "RUS"]));
    expect(pruned(search, PARAMS, listed)).toEqual({
      "p.teams": ["T2"],
      "p.drivers": ["HAM"],
    });
    // None left filters nothing, as the file's default does.
    expect(
      pruned(
        { ...search, "p.drivers": ["VER"] },
        PARAMS,
        run({ teams: ["T2"] }, offered("drivers", ["HAM"])),
      ),
    ).toEqual({ "p.teams": ["T2"] });
  });

  it("takes out a select's value its parent's options lack", () => {
    const search = { "p.race": 1, "p.lap": 70 };
    expect(pruned(search, PARAMS, run({}, offered("lap", [1, 2])))).toEqual({
      "p.race": 1,
    });
  });

  it("leaves what nothing narrows, a cut list and one it could not read", () => {
    // No team is chosen, so the drivers list is every driver.
    const drivers = { "p.drivers": ["VER"] };
    expect(
      pruned(drivers, PARAMS, run({}, offered("drivers", ["HAM"]))),
    ).toBeNull();
    // A race the list lacks stays: nothing else narrows the races.
    expect(
      pruned({ "p.race": 9 }, PARAMS, run({}, offered("race", [1]))),
    ).toBeNull();
    const narrowed = { teams: ["T2"] };
    expect(
      pruned(
        drivers,
        PARAMS,
        run(narrowed, offered("drivers", ["HAM"], { truncated: true })),
      ),
    ).toBeNull();
    expect(
      pruned(
        drivers,
        PARAMS,
        run(
          narrowed,
          offered("drivers", [], { state: "no_access", options: null }),
        ),
      ),
    ).toBeNull();
    // A list the run has not sent yet says nothing either.
    expect(
      pruned(drivers, PARAMS, { ...run(narrowed), parameters: {} }),
    ).toBeNull();
  });
});
