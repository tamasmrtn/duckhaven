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
      "p.regions": ["Central", "East"],
      "p.weeks": [20, 40],
      "p.nested": [["a"]],
      "p.nulls": ["a", null],
      "p.many": Array.from({ length: 101 }, (_, i) => `t${i}`),
    });
    expect(search).toEqual({
      "p.regions": ["Central", "East"],
      "p.weeks": [20, 40],
    });
    expect(runParams(search)).toEqual({
      regions: ["Central", "East"],
      weeks: [20, 40],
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
      regions: {
        type: "dimension",
        model: "stores",
        dimension: "region",
        multiple: true,
        default: ["Central", "East"],
      },
    };
    expect(
      withSelection({ "p.regions": ["Central"] }, parameters, "regions", [
        "East",
        "Central",
      ]),
    ).toEqual({});
    expect(withSelection({}, parameters, "regions", ["Central"])).toEqual({
      "p.regions": ["Central"],
    });
    expect(withSelection({}, parameters, "regions", null)).toEqual({
      "p.regions": null,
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
    regions: {
      type: "dimension",
      model: "stores",
      dimension: "region",
      multiple: true,
    },
    stores: {
      type: "dimension",
      model: "stores",
      dimension: "store",
      multiple: true,
    },
    season: {
      type: "select",
      required: true,
      options: { sql: "SELECT key AS value FROM seasons" },
    },
    week: {
      type: "select",
      options: {
        sql: "SELECT week AS value FROM weeks WHERE season = $r",
        params: { r: "$season" },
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

  it("takes out the stores of a region no longer chosen", () => {
    const search = { "p.regions": ["T2"], "p.stores": ["ROM", "DUB"] };
    const listed = run({ regions: ["T2"] }, offered("stores", ["DUB", "OSL"]));
    expect(pruned(search, PARAMS, listed)).toEqual({
      "p.regions": ["T2"],
      "p.stores": ["DUB"],
    });
    // None left filters nothing, as the file's default does.
    expect(
      pruned(
        { ...search, "p.stores": ["ROM"] },
        PARAMS,
        run({ regions: ["T2"] }, offered("stores", ["DUB"])),
      ),
    ).toEqual({ "p.regions": ["T2"] });
  });

  it("takes out a select's value its parent's options lack", () => {
    const search = { "p.season": 1, "p.week": 70 };
    expect(pruned(search, PARAMS, run({}, offered("week", [1, 2])))).toEqual({
      "p.season": 1,
    });
  });

  it("leaves what nothing narrows, a cut list and one it could not read", () => {
    // No region is chosen, so the stores list is every store.
    const stores = { "p.stores": ["ROM"] };
    expect(
      pruned(stores, PARAMS, run({}, offered("stores", ["DUB"]))),
    ).toBeNull();
    // A season the list lacks stays: nothing else narrows the seasons.
    expect(
      pruned({ "p.season": 9 }, PARAMS, run({}, offered("season", [1]))),
    ).toBeNull();
    const narrowed = { regions: ["T2"] };
    expect(
      pruned(
        stores,
        PARAMS,
        run(narrowed, offered("stores", ["DUB"], { truncated: true })),
      ),
    ).toBeNull();
    expect(
      pruned(
        stores,
        PARAMS,
        run(
          narrowed,
          offered("stores", [], { state: "no_access", options: null }),
        ),
      ),
    ).toBeNull();
    // A list the run has not sent yet says nothing either.
    expect(
      pruned(stores, PARAMS, { ...run(narrowed), parameters: {} }),
    ).toBeNull();
  });
});
