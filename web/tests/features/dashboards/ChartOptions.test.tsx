import { describe, expect, it } from "vitest";
import { render, screen } from "@tests/utils";
import { chartIn, svgOf, type FakeChart, type Option } from "@tests/charts";
import { SERIES } from "@/components/charts/chartColors";
import { formatDate, matches } from "@/features/dashboards/charts/style";
import { ChartWidget } from "@/features/dashboards/widgets/ChartWidget";
import type { Cell, ChartSpec, RunWidget } from "@/types/dashboard";

const MONTHS = ["2026-01-01", "2026-02-01", "2026-03-01"];

/** Two regions over three months, split into series, with a margin column. */
const ROWS: Cell[][] = [
  [MONTHS[0], "north", 10, "a"],
  [MONTHS[0], "south", 30, "b"],
  [MONTHS[1], "north", 20, "c"],
  [MONTHS[1], "south", 20, "d"],
  [MONTHS[2], "north", 30, "e"],
  [MONTHS[2], "south", null, "f"],
];

function widget(
  spec: Partial<ChartSpec> = {},
  rows: Cell[][] = ROWS,
): RunWidget {
  return {
    type: "widget",
    id: "w",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: {
      columns: [
        { name: "month", type: "DATE", role: "time" },
        { name: "region", type: "VARCHAR", role: "dimension" },
        { name: "revenue", type: "DOUBLE", role: "measure", label: "Revenue" },
        { name: "code", type: "VARCHAR", role: null, label: "Code" },
      ],
      data: rows,
      truncated: false,
      query_id: "q",
    },
    chart: {
      type: "line",
      x: { field: "month", kind: "time", grain: "month" },
      y: [{ field: "revenue", label: "Revenue" }],
      series: { field: "region", keys: ["north", "south"] },
      stack: false,
      orientation: null,
      colors: { north: 0, south: 1 },
      limits: { rows: 5000, series: 8 },
      ...spec,
    },
  };
}

/** A combo of two measures, revenue as bars and orders as a line on the right. */
function combo(spec: Partial<ChartSpec> = {}): RunWidget {
  const event = widget({
    type: "combo",
    series: null,
    colors: {},
    y: [
      { field: "revenue", label: "Revenue", mark: "bar" },
      { field: "orders", label: "Orders", mark: "line", axis: "right" },
    ],
    ...spec,
  });
  event.rows!.columns = [
    { name: "month", type: "DATE", role: "time" },
    { name: "revenue", type: "DOUBLE", role: "measure" },
    { name: "orders", type: "BIGINT", role: "measure" },
  ];
  event.rows!.data = [
    [MONTHS[0], 100, 4],
    [MONTHS[1], 300, 9],
  ];
  return event;
}

function draw(event: RunWidget): FakeChart {
  render(<ChartWidget event={event} label="W" />);
  return chartIn(screen.getByTestId("widget-chart"));
}

const values = (series: Option) =>
  series.data.map((d: Option) => (Array.isArray(d) ? d[1] : d.value));

describe("series marks and stacking", () => {
  it("fills an area from zero and stacks its series", () => {
    const chart = draw(widget({ type: "area", stack: true }));

    const [north, south] = chart.lines();
    expect(north.areaStyle).toBeDefined();
    expect([north.stack, south.stack]).toEqual(["area", "area"]);
    expect(chart.option.yAxis.min).toBe(0);
  });

  it("leaves a line unfilled and fitted to its values", () => {
    const chart = draw(widget({}, [ROWS[2], ROWS[4]]));

    expect(chart.lines()[0].areaStyle).toBeUndefined();
    expect(chart.option.yAxis.min).toBeGreaterThan(0);
  });

  it("draws shares of each x, and says both in the tooltip", () => {
    const chart = draw(widget({ type: "area", stack: true, percent: true }));

    const [north, south] = chart.lines();
    expect(values(north)).toEqual([0.25, 0.5, 1]);
    expect(values(south)).toEqual([0.75, 0.5, null]);
    expect([chart.option.yAxis.min, chart.option.yAxis.max]).toEqual([0, 1]);
    const text = chart.tooltip(MONTHS[0]).textContent;
    expect(text).toContain("10");
    expect(text).toContain("25%");
  });

  it.each([
    ["gap", [30, 20, null], false],
    ["zero", [30, 20, 0], false],
    ["connect", [30, 20, null], true],
  ] as const)("shows a missing value as %s", (missing, drawn, connect) => {
    const south = draw(widget({ missing })).lines()[1];

    expect(values(south)).toEqual(drawn);
    expect(south.connectNulls).toBe(connect);
  });

  it("joins points smoothly or in steps, and dots them when asked", () => {
    const smooth = draw(widget({ curve: "smooth", show_points: true }));
    expect(smooth.lines()[0]).toMatchObject({
      smooth: true,
      showSymbol: true,
    });
  });

  it("steps each value until the next", () => {
    expect(draw(widget({ curve: "step" })).lines()[0].step).toBe("end");
  });

  it("draws each combo measure its own way, on its own axis", () => {
    const chart = draw(
      combo({ y2_axis: { title: "Count", max: 12 }, y_axis: {} }),
    );

    expect(chart.bars().map((s) => s.name)).toEqual(["Revenue"]);
    expect(chart.lines().map((s) => s.name)).toEqual(["Orders"]);
    const [left, right] = chart.option.yAxis;
    expect(left.min).toBe(0);
    expect(right).toMatchObject({ position: "right", max: 12 });
    expect(chart.series("s1").yAxisIndex).toBe(1);
    expect(chart.option.xAxis.boundaryGap).toBe(true);
    expect(screen.getByText("Right axis: Count")).toBeInTheDocument();
    expect(screen.getByTestId("widget-chart")).toHaveAccessibleName(
      /A combo chart of Revenue and Orders by month/,
    );
  });
});

describe("colour", () => {
  it("takes named colours, then the file's palette by slot", () => {
    const chart = draw(
      widget({
        palette: [{ light: "#1d4ed8", dark: "#93c5fd" }],
        styles: { south: { color: "#b91c1c" } },
        colors: { north: 0 },
      }),
    );

    const [north, south] = chart.lines();
    expect(north.lineStyle.color).toBe("#1d4ed8");
    expect(south.lineStyle.color).toBe("#b91c1c");
  });

  it("keeps the built-in slots where a file chooses nothing", () => {
    expect(draw(widget()).lines()[1].lineStyle.color).toBe(SERIES[1].light);
  });

  it("colours a named measure and a named category", () => {
    const chart = draw(
      widget({
        type: "bar",
        x: { field: "region", kind: "category" },
        series: null,
        colors: {},
        orientation: "vertical",
        styles: { revenue: { color: "#b91c1c" } },
        points: { south: { color: "#15803d" } },
      }),
    );

    const [bars] = chart.bars();
    expect(bars.itemStyle.color).toBe("#b91c1c");
    expect(bars.data.map((d: Option) => d.itemStyle.color)).toEqual([
      undefined,
      "#15803d",
    ]);
  });

  it("colours the points a rule holds for, on bars and on lines", () => {
    const rules: ChartSpec["color_rules"] = [
      { when: { column: "revenue", op: "gte", value: 30 }, color: "#b91c1c" },
      {
        when: { column: "code", op: "in", value: ["a", "c"] },
        color: "#15803d",
      },
    ];
    const bars = draw(
      widget({ type: "bar", color_rules: rules, orientation: "vertical" }),
    );

    const [north] = bars.bars();
    expect(north.data.map((d: Option) => d.itemStyle.color)).toEqual([
      "#15803d",
      "#15803d",
      "#b91c1c",
    ]);
  });

  it("marks a line's ruled points over the line", () => {
    const chart = draw(
      widget({
        color_rules: [
          {
            when: { column: "revenue", op: "lt", value: 15 },
            color: "#b91c1c",
          },
        ],
      }),
    );

    expect(chart.series("s0Rules").data).toHaveLength(1);
    expect(chart.series("s1Rules")).toBeUndefined();
  });
});

describe("overlays", () => {
  it("draws reference lines, a band and notes at their values", () => {
    const chart = draw(
      widget({
        reference_lines: [
          { value: 100, label: "Target", axis: "y", dash: "dashed" },
          { stat: "avg", axis: "y", dash: "solid" },
          { value: "2026-02-01", axis: "x", label: "Launch", dash: "dotted" },
        ],
        reference_bands: [{ start: 5, end: 15, axis: "y", label: "Low" }],
        annotations: [
          { x: "2026-03-01", y: 30, label: "Peak" },
          { x: "2026-01", label: "Start" },
          { x: "1999-01-01", label: "Not on the chart" },
        ],
      }),
    );

    const carrier = chart.series("overlays-y");
    expect(
      carrier.markLine.data.map((l: Option) => [
        l.yAxis ?? l.xAxis,
        l.label.formatter(),
      ]),
    ).toEqual([
      [100, "Target: 100"],
      [22, "Average: 22"],
      ["2026-02-01", "Launch: 2026-02-01"],
      ["2026-01-01", "Start"],
    ]);
    expect(carrier.markPoint.data[0].coord).toEqual(["2026-03-01", 30]);
    expect(carrier.markArea.data[0][0]).toMatchObject({
      yAxis: 5,
      name: "Low",
    });
    // The axis reaches the target, which no value does.
    expect(chart.option.yAxis.max).toBeGreaterThanOrEqual(100);
    expect(screen.getByTestId("widget-chart")).toHaveAccessibleName(
      /Reference lines: Target: 100, Average: 22/,
    );
    // ECharts itself draws the labels.
    expect(svgOf(chart.option).textContent).toContain("Target: 100");
  });

  it("turns the axes of a reference line on sideways bars", () => {
    const chart = draw(
      widget({
        type: "bar",
        x: { field: "region", kind: "category" },
        series: null,
        orientation: "horizontal",
        reference_lines: [{ value: 25, axis: "y", dash: "dashed" }],
      }),
    );

    expect(chart.series("overlays-y").markLine.data[0].xAxis).toBe(25);
    // Its name stands over the plot, not among the value axis's labels.
    const drawn = [...svgOf(chart.option).querySelectorAll("text")];
    const height = (words: string) =>
      Number(
        /translate\([-\d.]+[ ,]+([-\d.]+)/.exec(
          drawn
            .find((t) => t.textContent === words)!
            .getAttribute("transform")!,
        )![1],
      );
    expect(height("25")).toBeLessThan(
      height(chart.option.yAxis.data[0] as string),
    );
  });

  it("draws a moving average and a straight trend", () => {
    const moving = draw(
      widget({ trend: { type: "moving_average", window: 2 } }),
    );
    expect(values(moving.series("s0Trend"))).toEqual([null, 15, 25]);
  });

  it("fits a straight line through each series", () => {
    const chart = draw(widget({ trend: { type: "linear" } }));

    expect(values(chart.series("s0Trend"))).toEqual([10, 20, 30]);
  });
});

describe("axes, legend, labels and tooltip", () => {
  it("draws a log axis without what is 0 or below", () => {
    const rows: Cell[][] = [
      [MONTHS[0], "north", 0, "a"],
      [MONTHS[1], "north", 1000, "b"],
    ];
    const chart = draw(
      widget({ y_axis: { scale: "log", grid: false, min: 1 } }, rows),
    );

    expect(chart.option.yAxis).toMatchObject({ type: "log", min: 1 });
    expect(chart.option.yAxis.splitLine.show).toBe(false);
    expect(values(chart.lines()[0])).toEqual([null, 1000]);
  });

  it("turns, rules and formats the x axis", () => {
    const chart = draw(
      widget({
        x: {
          field: "month",
          kind: "time",
          grain: "month",
          rotate: 45,
          grid: true,
          date_format: "%B %y",
        },
      }),
    );

    const { axisLabel, splitLine } = chart.option.xAxis;
    expect(axisLabel.rotate).toBe(45);
    expect(splitLine.show).toBe(true);
    expect(axisLabel.formatter("2026-02-01")).toBe("February 26");
  });

  it("starts with the series the file hides off", () => {
    const chart = draw(
      widget({ legend: { show: true, position: "bottom", hidden: ["south"] } }),
    );

    expect(chart.lines().map((s) => s.name)).toEqual(["north"]);
    expect(screen.getByRole("button", { name: "south" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("leaves out the legend when the file says so", () => {
    draw(widget({ legend: { show: false, position: "top", hidden: [] } }));

    expect(screen.queryByRole("button", { name: "south" })).toBeNull();
  });

  it.each([
    ["value", "30"],
    ["percent", "100%"],
    ["name", "north"],
  ] as const)("writes each point's %s", (content, last) => {
    const chart = draw(
      widget({
        labels: { show: true, position: "auto", content, totals: false },
      }),
    );

    const [north] = chart.lines();
    expect(north.label.formatter({ dataIndex: 2 })).toBe(last);
  });

  it("writes each stack's total past its end", () => {
    const chart = draw(
      widget({
        type: "bar",
        stack: true,
        orientation: "vertical",
        labels: {
          show: true,
          position: "auto",
          content: "value",
          totals: true,
        },
      }),
    );

    const totals = chart.series("totals");
    expect(values(totals)).toEqual([40, 40, 30]);
    expect(totals.label.formatter({ dataIndex: 0 })).toBe("40");
    expect(chart.bars()[0].label.position).toBeUndefined();
    expect(chart.bars()[0].data[0].label.position).toBe("inside");
  });

  it("lists the columns the file asks for, per series", () => {
    const chart = draw(
      widget({
        tooltip: { mode: "axis", columns: ["code", "gone"], sort: "series" },
      }),
    );

    const items = [...chart.tooltip(MONTHS[0]).querySelectorAll("li")].map(
      (li) => li.textContent,
    );
    expect(items).toEqual(["10north", "Code a", "30south", "Code b"]);
  });

  it("shows only the series pointed at, per item", () => {
    const chart = draw(widget({ tooltip: { mode: "item", columns: [] } }));

    expect(chart.option.tooltip.trigger).toBe("item");
    const tip: HTMLElement = chart.option.tooltip.formatter({
      seriesId: "s1",
      dataIndex: 0,
    });
    expect(tip.textContent).toContain("30");
    expect(tip.textContent).not.toContain("north");
  });

  it("can have no tooltip at all", () => {
    const chart = draw(widget({ tooltip: { mode: "none", columns: [] } }));

    expect(chart.option.tooltip.show).toBe(false);
  });

  it("is as tall as the file says, and zooms only if it lets it", () => {
    const tall = draw(widget({ height: 400, zoom: true }));

    expect(tall.host.parentElement!.style.height).toBe("400px");
    expect(screen.getByRole("button", { name: "Zoom in" })).toBeInTheDocument();
  });

  it("does not zoom when the file says no", () => {
    const rows = Array.from({ length: 20 }, (_, i): Cell[] => [
      `2026-01-${String(i + 1).padStart(2, "0")}`,
      "north",
      i,
      "a",
    ]);
    draw(widget({ zoom: false }, rows));

    expect(screen.queryByRole("button", { name: "Zoom in" })).toBeNull();
  });
});

describe("rules and date formats", () => {
  it.each([
    [{ op: "eq", value: 5 }, "5.0", true],
    [{ op: "ne", value: "a" }, "b", true],
    [{ op: "gt", value: 5 }, 5, false],
    [{ op: "lte", value: 5 }, 5, true],
    [{ op: "between", value: [1, 3] }, 2, true],
    [{ op: "in", value: ["a", "b"] }, "c", false],
    [{ op: "ne", value: 1 }, null, false],
  ] as const)("matches %o against %o", (when, cell, expected) => {
    expect(matches({ column: "c", ...when } as never, cell)).toBe(expected);
  });

  it("formats a date by its letters, without moving its day", () => {
    expect(formatDate("2026-03-01 00:00:00", "%-d %b %Y %H:%M")).toBe(
      "1 Mar 2026 00:00",
    );
    expect(formatDate("2026-03-01", "%y/%m/%d %%")).toBe("26/03/01 %");
    expect(formatDate("north", "%Y")).toBe("north");
  });
});
