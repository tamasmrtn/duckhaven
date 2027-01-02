import { describe, expect, it } from "vitest";
import {
  applyMarks,
  categoryValues,
  chosenOf,
  clickHint,
  clickTargets,
  markedColumns,
  periodParameter,
  whyNot,
  type Selectable,
} from "@/features/dashboards/crossFilter";
import {
  parseDashboardSearch,
  runFilters,
  withoutParameters,
} from "@/features/dashboards/params";
import type { ChartSpec, RunWidget, WidgetSpec } from "@/types/dashboard";

const PARAMETERS: Record<string, Selectable> = {
  period: { label: "Period", type: "time_range", value: "last_30_days" },
  region: {
    label: "Region",
    type: "dimension",
    model: "sales",
    dimension: "region",
    value: null,
  },
  stores: {
    label: "Store",
    type: "select",
    multiple: true,
    value: ["North"],
  },
};

function chart(overrides: Partial<ChartSpec> = {}): ChartSpec {
  return {
    type: "bar",
    x: { field: "country", kind: "category" },
    y: [{ field: "revenue", label: "Revenue" }],
    series: null,
    stack: false,
    orientation: "horizontal",
    colors: {},
    limits: { rows: 10, series: 8 },
    ...overrides,
  };
}

const BY_REGION: WidgetSpec = {
  id: "by_region",
  type: "bar",
  query: { model: "sales", dimensions: ["region", "stores.country"] },
};
const BY_STORE: WidgetSpec = {
  id: "by_store",
  type: "table",
  interactions: { set: { stores: "store_name", missing: "x" } },
};
const NO_FILTERS = parseDashboardSearch({});

describe("clickTargets", () => {
  it("sets the parameter over a dimension, and filters the others itself", () => {
    const targets = clickTargets(BY_REGION, PARAMETERS, [
      { model: "sales", dimension: "stores.country", values: ["NL"] },
    ]);

    expect(targets.region).toMatchObject({
      parameter: "region",
      label: "Region",
      multiple: false,
    });
    expect(targets.country).toMatchObject({
      parameter: null,
      model: "sales",
      dimension: "stores.country",
      multiple: true,
      value: ["NL"],
    });
  });

  it("takes an SQL widget's columns from its interactions alone", () => {
    expect(clickTargets(BY_STORE, PARAMETERS, [])).toEqual({
      store_name: {
        parameter: "stores",
        label: "Store",
        multiple: true,
        value: ["North"],
      },
    });
    expect(clickTargets({ id: "s", type: "table" }, PARAMETERS, [])).toEqual(
      {},
    );
  });

  it("takes nothing where the file turns clicks off", () => {
    const off = { ...BY_REGION, interactions: { click: "none" as const } };
    expect(clickTargets(off, PARAMETERS, [])).toEqual({});
  });
});

describe("applyMarks", () => {
  const targets = clickTargets(BY_REGION, PARAMETERS, []);

  it("filters by every dimension of a mark at once", () => {
    const next = applyMarks(
      NO_FILTERS,
      {},
      targets,
      [{ region: "West", country: "NL", revenue: 5 }],
      false,
    );

    expect(next).toEqual({
      "p.region": "West",
      "x.sales.stores.country": "NL",
    });
    expect(runFilters(next)).toEqual([
      { model: "sales", dimension: "stores.country", values: ["NL"] },
    ]);
    expect(withoutParameters({ ...next, tab: "a" })).toEqual({ tab: "a" });
  });

  it("clears a filter clicked again, and adds or takes one with Ctrl", () => {
    const search = { "x.sales.stores.country": "NL" };
    const held = () => clickTargets(BY_REGION, PARAMETERS, runFilters(search));
    const click = (country: string, add: boolean) =>
      applyMarks(search, {}, held(), [{ country }], add);

    expect(click("NL", false)).toEqual({});
    expect(click("DE", false)).toEqual({ "x.sales.stores.country": "DE" });
    expect(click("DE", true)).toEqual({
      "x.sales.stores.country": ["NL", "DE"],
    });
    expect(click("NL", true)).toEqual({});
  });

  it("filters by all the values brushed, where the target holds several", () => {
    const next = applyMarks(
      NO_FILTERS,
      {},
      targets,
      [
        { country: "NL", region: "West" },
        { country: "DE", region: "East" },
        { country: "NL", region: "East" },
      ],
      false,
    );

    // The region parameter holds one value, so two brushed set none.
    expect(next).toEqual({ "x.sales.stores.country": ["NL", "DE"] });
  });

  it("keeps a number a number, and names nothing by a missing value", () => {
    expect(
      applyMarks(NO_FILTERS, {}, targets, [{ country: 12 }], false),
    ).toEqual({ "x.sales.stores.country": 12 });
    expect(
      applyMarks(NO_FILTERS, {}, targets, [{ country: null }], false),
    ).toEqual(NO_FILTERS);
  });
});

describe("clickHint", () => {
  const targets = clickTargets(BY_REGION, PARAMETERS, [
    { model: "sales", dimension: "stores.country", values: ["NL"] },
  ]);
  const selection = {
    targets,
    chosen: chosenOf(targets),
    onPick: () => undefined,
  };

  it("says what a click filters by, or stops filtering by", () => {
    expect(clickHint(selection, { region: "West" })).toBe(
      "Click to filter by Region",
    );
    expect(clickHint(selection, { country: "NL" })).toBe(
      "Click to stop filtering by country; Ctrl- or ⌘-click to take it out",
    );
    expect(clickHint(selection, { revenue: 3 })).toBeUndefined();
  });
});

describe("whyNot", () => {
  const filter = { model: "sales", dimension: "channel", values: ["web"] };

  it("says why a filter of its own leaves a widget alone", () => {
    expect(whyNot(BY_STORE, filter)).toBe("not_bound");
    expect(whyNot({ ...BY_REGION, query: { model: "web" } }, filter)).toBe(
      "other_model",
    );
    expect(whyNot(BY_REGION, { ...filter, dimension: "region" })).toBe(
      "own_dimension",
    );
    expect(whyNot(BY_REGION, filter)).toBeNull();
  });
});

describe("markedColumns", () => {
  const event = (type: string, more: Partial<ChartSpec> = {}): RunWidget =>
    ({
      state: "ok",
      chart: chart({ type: type as ChartSpec["type"], ...more }),
      rows: {
        columns: [{ name: "region" }, { name: "store" }, { name: "points" }],
        data: [],
      },
    }) as unknown as RunWidget;
  const x = { field: "region", kind: "category" } as const;
  const series = { field: "store", keys: [] };

  it("names the columns a drawing marks", () => {
    expect(markedColumns(BY_STORE, event("bar", { x, series }), false)).toEqual(
      ["region", "store"],
    );
    // A radar marks each shape, never a point of its axis.
    expect(
      markedColumns(BY_STORE, event("radar", { x, series }), false),
    ).toEqual(["store"]);
    // A sankey's stages are the query's dimensions, drawn from columns named
    // source and target; an SQL one has only those.
    const flows = event("sankey", { levels: ["source", "target"] });
    const staged = {
      ...BY_STORE,
      query: { model: "sales", dimensions: ["sales.region", "store", "kind"] },
    } as WidgetSpec;
    expect(markedColumns(staged, flows, false)).toEqual([
      "region",
      "store",
      "kind",
    ]);
    const written = { ...BY_STORE, query: undefined } as WidgetSpec;
    expect(markedColumns(written, flows, false)).toEqual(["source", "target"]);
    // A histogram's unit is summarised away.
    expect(markedColumns(BY_STORE, event("histogram", { x }), false)).toEqual(
      [],
    );
  });

  it("names a table's shown columns, and none where nothing is drawn", () => {
    const hidden = {
      ...BY_STORE,
      column_options: { store: { hidden: true } },
    } as WidgetSpec;
    expect(markedColumns(hidden, event("table"), false)).toEqual([
      "region",
      "points",
    ]);
    // A chart viewed as a table underlines the chosen cells.
    expect(markedColumns(BY_STORE, event("histogram"), true)).toEqual([
      "region",
      "store",
      "points",
    ]);
    const empty = { ...event("bar", { x }), state: "empty" } as RunWidget;
    expect(markedColumns(BY_STORE, empty, false)).toEqual([]);
  });
});

describe("periodParameter", () => {
  it("finds the time range a widget's window comes from", () => {
    const query = { model: "sales", time_range: "$period" };
    expect(periodParameter({ ...BY_REGION, query }, PARAMETERS)).toBe("period");
    expect(
      periodParameter(
        { ...BY_STORE, params: { since: "$period.start" } },
        PARAMETERS,
      ),
    ).toBe("period");
    expect(periodParameter(BY_REGION, PARAMETERS)).toBeNull();
  });
});

describe("categoryValues", () => {
  it("keeps each category as its rows carry it, and skips a missing one", () => {
    const values = categoryValues(
      chart({ x: { field: "store", kind: "category" } }),
      [
        { name: "store", type: "INTEGER", role: "dimension" },
        { name: "revenue", type: "DOUBLE", role: "measure" },
      ],
      [
        [12, 10],
        [7, 4],
        [null, 1],
      ],
    );
    expect([...values]).toEqual([
      ["12", 12],
      ["7", 7],
    ]);
  });
});
