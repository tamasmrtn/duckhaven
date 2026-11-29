import { describe, expect, it } from "vitest";
import {
  chartData,
  facetData,
  formatPeriod,
  toCsv,
} from "@/features/dashboards/chartData";
import type { ChartSpec, RunColumn } from "@/types/dashboard";

const REVENUE = {
  field: "revenue",
  label: "Revenue",
  format: "currency" as const,
  currency: "EUR",
};

function spec(changes: Partial<ChartSpec>): ChartSpec {
  return {
    type: "line",
    x: { field: "week", kind: "time", grain: "week" },
    y: [REVENUE],
    series: null,
    stack: false,
    orientation: null,
    colors: {},
    limits: { rows: null, series: 8 },
    ...changes,
  };
}

const COLUMNS: RunColumn[] = [
  { name: "channel", type: "VARCHAR", role: "dimension" },
  { name: "week", type: "TIMESTAMP", role: "time" },
  { name: "revenue", type: "DECIMAL(38,2)", role: "measure" },
];

describe("chartData", () => {
  it("draws one series per key, in the slot the server gave it, oldest first", () => {
    const { data, series } = chartData(
      spec({
        series: { field: "channel", keys: ["Partner", "Web"] },
        colors: { Partner: 1, Web: 6 },
      }),
      COLUMNS,
      [
        ["Web", "2026-05-25T00:00:00", "120.50"],
        ["Partner", "2026-05-18T00:00:00", "80"],
        ["Web", "2026-05-18T00:00:00", "100"],
        // A series past the eighth was left out of the keys; so is its row.
        ["Retail", "2026-05-18T00:00:00", "999"],
      ],
    );

    expect(series.map((s) => [s.label, s.slot])).toEqual([
      ["Partner", 1],
      ["Web", 6],
    ]);
    expect(data).toEqual([
      { x: "2026-05-18T00:00:00", s0: 80, s1: 100 },
      // Partner has no value that week, which draws as a gap, not a zero.
      { x: "2026-05-25T00:00:00", s0: null, s1: 120.5 },
    ]);
  });

  it("draws a key the server gave no slot in the neutral colour", () => {
    const { series } = chartData(
      spec({
        series: { field: "channel", keys: ["Partner", "Web"] },
        colors: { Partner: 1 },
      }),
      COLUMNS,
      [
        ["Web", "2026-05-18T00:00:00", "100"],
        ["Partner", "2026-05-18T00:00:00", "80"],
      ],
    );

    expect(series.map((s) => [s.label, s.slot])).toEqual([
      ["Partner", 1],
      ["Web", null],
    ]);
  });

  it("draws a series in the colour and line style its rows gave", () => {
    const { series } = chartData(
      spec({
        series: { field: "channel", keys: ["Partner", "Web"] },
        colors: { Web: 3 },
        styles: { Partner: { color: "#3671c6", dash: "dotted" } },
      }),
      COLUMNS,
      [
        ["Web", "2026-05-18T00:00:00", "100"],
        ["Partner", "2026-05-18T00:00:00", "80"],
      ],
    );

    expect(series.map((s) => [s.label, s.slot, s.color, s.dash])).toEqual([
      ["Partner", null, "#3671c6", "dotted"],
      ["Web", 3, null, "solid"],
    ]);
  });

  it("marks the points a marker column picks, sized by another", () => {
    const { marks, series } = chartData(
      spec({
        x: { field: "week", kind: "number" },
        series: { field: "store", keys: ["MAD", "ROM"] },
        markers: [
          {
            type: "point",
            when: "promo",
            label: "Promotion",
            size: "discount",
            tooltip: ["discount"],
          },
          { type: "end", label: "code" },
        ],
      }),
      [
        { name: "week", type: "BIGINT", role: "dimension" },
        { name: "store", type: "VARCHAR", role: "dimension" },
        { name: "revenue", type: "DOUBLE", role: "measure" },
        { name: "promo", type: "BOOLEAN", role: null },
        { name: "discount", type: "DOUBLE", role: null },
        { name: "code", type: "VARCHAR", role: null },
      ],
      [
        ["1", "ROM", 80, false, null, null],
        ["2", "ROM", 99, true, 2, "ROM"],
        ["2", "MAD", 98, true, 4, "MAD"],
      ],
    );

    expect(series.map((s) => s.endLabel)).toEqual(["MAD", "ROM"]);
    expect(marks.get("s1")?.get("2")).toEqual([
      {
        layer: 0,
        label: "Promotion",
        r: 3,
        details: [
          {
            name: "discount",
            value: 2,
            format: { name: "discount", type: "DOUBLE", role: null },
          },
        ],
      },
    ]);
    expect(marks.get("s0")?.get("2")?.[0].r).toBe(6);
    expect(marks.get("s1")?.has("1")).toBe(false);
  });

  it("draws a period the window cuts dashed, from the whole period beside it", () => {
    const { data, partial } = chartData(
      spec({
        x: {
          field: "week",
          kind: "time",
          grain: "week",
          partial: ["2026-08-17T00:00:00", "2026-11-09T00:00:00"],
        },
      }),
      COLUMNS,
      [
        ["Web", "2026-11-09T00:00:00", "40"],
        ["Web", "2026-08-17T00:00:00", "50"],
        ["Web", "2026-08-24T00:00:00", "100"],
        ["Web", "2026-08-31T00:00:00", "110"],
        ["Web", "2026-11-02T00:00:00", "120"],
      ],
    );

    expect(partial).toEqual(
      new Set(["2026-08-17T00:00:00", "2026-11-09T00:00:00"]),
    );
    // The value stays where the tooltip and the table read it.
    expect(data.map((d) => d.s0)).toEqual([50, 100, 110, 120, 40]);
    expect(data.map((d) => d.s0Whole)).toEqual([null, 100, 110, 120, null]);
    expect(data.map((d) => d.s0Partial)).toEqual([50, 100, null, 120, 40]);
  });

  it("draws every period whole when the window cuts none", () => {
    const { data, partial } = chartData(spec({}), COLUMNS, [
      ["Web", "2026-08-17T00:00:00", "50"],
    ]);

    expect(partial.size).toBe(0);
    expect(data).toEqual([{ x: "2026-08-17T00:00:00", s0: 50 }]);
  });

  it("draws a number axis smallest first, as numbers", () => {
    const { data } = chartData(
      spec({ x: { field: "week", kind: "number" } }),
      [
        { name: "week", type: "BIGINT", role: "dimension" },
        { name: "revenue", type: "DOUBLE", role: "measure" },
      ],
      [
        ["9", 81.2],
        ["10", 80.9],
        [null, 99],
        ["2", 82.4],
      ],
    );

    // As text, "10" sorts before "9". A row with no week has no place on the
    // axis, and the table view keeps it.
    expect(data.map((d) => d.xn)).toEqual([2, 9, 10]);
    expect(data.map((d) => d.x)).toEqual(["2", "9", "10"]);
  });

  it("keeps a category axis in the query's order", () => {
    const { data } = chartData(
      spec({ x: { field: "week", kind: "category" } }),
      [
        { name: "week", type: "VARCHAR", role: "dimension" },
        { name: "revenue", type: "DOUBLE", role: "measure" },
      ],
      [
        ["Opening week", 95],
        ["Regular week", 80],
        ["Closing week", 99],
      ],
    );

    expect(data.map((d) => d.x)).toEqual(["Opening week", "Regular week", "Closing week"]);
  });

  it("draws one series per measure when nothing splits the chart", () => {
    const { data, series } = chartData(
      spec({
        type: "bar",
        x: { field: "country", kind: "category" },
        y: [REVENUE, { field: "orders", label: "Orders" }],
      }),
      [
        { name: "country", type: "VARCHAR", role: "dimension" },
        { name: "revenue", type: "DECIMAL(38,2)", role: "measure" },
        { name: "orders", type: "BIGINT", role: "measure" },
      ],
      [
        ["NL", "300", "4"],
        ["DE", "500", "6"],
      ],
    );

    expect(series.map((s) => [s.label, s.slot])).toEqual([
      ["Revenue", 0],
      ["Orders", 1],
    ]);
    // Categories keep the query's order.
    expect(data.map((d) => d.x)).toEqual(["NL", "DE"]);
    expect(data[1]).toEqual({ x: "DE", s0: 500, s1: 6 });
  });
});

describe("formatPeriod", () => {
  it("names a point on a time axis by its period", () => {
    expect(formatPeriod("2026-05-18T00:00:00", "week")).toBe("18 May");
    expect(formatPeriod("2026-05-18T00:00:00", "week", true)).toBe(
      "Week of 18 May 2026",
    );
    expect(formatPeriod("2026-06-01", "month")).toBe("Jun 2026");
    expect(formatPeriod("2026-04-01", "quarter")).toBe("Q2 2026");
    expect(formatPeriod("2026-01-01", "year")).toBe("2026");
    expect(formatPeriod("2026-05-18 09:30:00", null, true)).toBe(
      "18 May 2026 09:30",
    );
    expect(formatPeriod("not a date", "day")).toBe("not a date");
  });
});

describe("toCsv", () => {
  it("quotes what needs quoting and never hands a spreadsheet a formula", () => {
    const csv = toCsv(
      [
        { name: "name", type: "VARCHAR", role: null },
        { name: "amount", type: "DECIMAL(10,2)", role: null },
      ],
      [
        ['Acme, "Ltd"', "-12.50"],
        ["=HYPERLINK(1)", null],
      ],
    );
    expect(csv).toBe(
      'name,amount\r\n"Acme, ""Ltd""",-12.50\r\n\'=HYPERLINK(1),\r\n',
    );
  });
});

describe("facetData", () => {
  const columns: RunColumn[] = [
    { name: "week", type: "DATE", role: "time" },
    { name: "channel", type: "VARCHAR", role: "dimension" },
    { name: "revenue", type: "DECIMAL(38,2)", role: "measure" },
    { name: "region", type: "VARCHAR", role: null },
  ];

  it("gives each panel its own lines on one shared set of x values", () => {
    const { data, series, panels } = facetData(
      spec({
        series: { field: "channel", keys: ["Partner", "Web"] },
        colors: { Partner: 0, Web: 1 },
        facet: { field: "region", per_row: 2, keys: ["EU", "US"] },
      }),
      columns,
      [
        ["2026-09-07", "Web", "10", "EU"],
        ["2026-09-14", "Web", "12", "EU"],
        ["2026-09-14", "Web", "30", "US"],
        ["2026-09-07", "Partner", "5", "US"],
        ["2026-09-07", "Web", "99", "APAC"],
      ],
    );

    // Web runs through both panels, so it is a line in each, in one colour.
    expect(panels.map((p) => [p.label, p.series.map((s) => s.key)])).toEqual([
      ["EU", ["f0s1"]],
      ["US", ["f1s0", "f1s1"]],
    ]);
    expect(series.map((s) => [s.label, s.slot])).toEqual([
      ["Web", 1],
      ["Partner", 0],
      ["Web", 1],
    ]);
    // APAC, a panel the server did not keep, is left out.
    expect(data).toEqual([
      { x: "2026-09-07", f0s1: 10, f1s0: 5, f1s1: null },
      { x: "2026-09-14", f0s1: 12, f1s0: null, f1s1: 30 },
    ]);
  });
});
