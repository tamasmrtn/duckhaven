import { describe, expect, it } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen } from "@tests/utils";
import { chartIn, svgOf, type FakeChart } from "@tests/charts";
import { SERIES } from "@/components/charts/chartColors";
import { shownRows, toCsv } from "@/features/dashboards/chartData";
import { colorScale, inkOn } from "@/features/dashboards/charts/colorScale";
import { THEMES } from "@/features/dashboards/charts/theme";
import { ShapeWidget } from "@/features/dashboards/widgets/ShapeWidget";
import type { Cell, ChartSpec, RunColumn, RunWidget } from "@/types/dashboard";

const column = (
  name: string,
  role: RunColumn["role"] = "measure",
): RunColumn => ({
  name,
  type: role === "measure" ? "DOUBLE" : "VARCHAR",
  role,
});
const columns = (...names: string[]) => names.map((n) => column(n));
const measure = (field: string, label = field) => ({ field, label });
/** A list column's cell, which arrives as an array. */
const list = (...values: number[]) => values as unknown as Cell;

function event(
  spec: Partial<ChartSpec> & Pick<ChartSpec, "type">,
  held: RunColumn[],
  data: Cell[][],
): RunWidget {
  return {
    type: "widget",
    id: "w",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: { columns: held, data, truncated: false, query_id: "q" },
    chart: {
      x: null,
      y: [measure("v", "Value")],
      series: null,
      stack: false,
      orientation: null,
      colors: {},
      limits: { rows: 100, series: 8 },
      ...spec,
    },
  };
}

function draw(widget: RunWidget): FakeChart {
  render(<ShapeWidget event={widget} label="W" />);
  return chartIn(screen.getByTestId("widget-chart"));
}

const named = () =>
  screen.getByTestId("widget-chart").getAttribute("aria-label");

/** The words ECharts draws for an option. */
const words = (chart: FakeChart, height = 256) =>
  [...svgOf(chart.option, 400, height).querySelectorAll("text")].map(
    (t) => t.textContent,
  );

describe("histogram", () => {
  const widget = (spec: Partial<ChartSpec> = {}) =>
    event(
      {
        type: "histogram",
        x: { field: "bin_start", kind: "number" },
        x_measure: measure("spend", "Spend"),
        y: [measure("count", "Count")],
        ...spec,
      },
      columns("bin_start", "bin_end", "count"),
      [
        [0, 10, 3],
        [10, 20, 1],
      ],
    );

  it("draws a bar over each range and says it in words", () => {
    const chart = draw(widget());

    expect(chart.series("bins").data).toEqual([
      [0, 10, 3],
      [10, 20, 1],
    ]);
    expect([chart.option.xAxis.min, chart.option.xAxis.max]).toEqual([0, 20]);
    expect(named()).toBe(
      "W. A histogram of Spend: 0 to 10: 3 count; 10 to 20: 1 count.",
    );
    // ECharts draws it, not only the fake.
    expect(words(chart)).toContain("20");
  });

  it("colours a bin by rule and draws a line at a value", () => {
    const chart = draw(
      widget({
        color_rules: [
          { when: { column: "count", op: "gt", value: 2 }, color: "#000000" },
        ],
        reference_lines: [{ axis: "x", value: 15, dash: "dashed" }],
      }),
    );

    expect(chart.series("overlays-y").markLine.data[0].xAxis).toBe(15);
    expect(words(chart)).toContain("15");
  });

  it("reads a bin in its tooltip", () => {
    const chart = draw(widget());

    const tip = chart.option.tooltip.formatter({ dataIndex: 0 });

    expect(tip).toHaveTextContent("0 to 10");
    expect(tip).toHaveTextContent("Count 3");
  });
});

describe("boxplot", () => {
  const held = [
    column("c", "dimension"),
    ...columns(
      "count",
      "min",
      "q1",
      "median",
      "q3",
      "max",
      "low",
      "high",
      "outliers",
      "outlier_count",
    ),
  ];
  const row = ["a", 5, 1, 2, 3, 4, 100, 1, 4, list(100), 1] as Cell[];
  const widget = (spec: Partial<ChartSpec> = {}) =>
    event(
      {
        type: "boxplot",
        x: { field: "c", kind: "category" },
        outliers: true,
        ...spec,
      },
      held,
      [row],
    );

  it("draws the five numbers and a dot for each outlier", () => {
    const chart = draw(widget());

    expect(chart.series("boxes").data[0].value).toEqual([1, 2, 3, 4, 4]);
    expect(chart.series("outliers").data[0].value).toEqual([0, 100]);
    expect(chart.series("violins")).toBeUndefined();
    expect(named()).toBe(
      "W. A box plot of Value: a: median 3, half between 2 and 4, from 1 to 100, 5 values, 1 of them outliers.",
    );
    const box = chart.option.tooltip.formatter({
      seriesIndex: 0,
      dataIndex: 0,
    });
    expect(box).toHaveTextContent("Median 3");
    const dot = chart.option.tooltip.formatter({
      seriesIndex: 1,
      dataIndex: 0,
    });
    expect(dot).toHaveTextContent("Outlier 100");
  });

  it("leaves room over the boxes for an upright line's name", () => {
    const chart = draw(
      widget({
        reference_lines: [{ axis: "x", value: "a", dash: "dashed" }],
      }),
    );

    expect(chart.option.grid.top).toBeGreaterThanOrEqual(18);
  });

  it("names each axis where it lies when on its side", () => {
    draw(
      widget({
        orientation: "horizontal",
        x: { field: "c", kind: "category", title: "Status" },
        y_axis: { title: "Amount" },
      }),
    );

    // The categories stand at the side, so their title heads the widget.
    expect(
      screen
        .getByText("Status")
        .compareDocumentPosition(screen.getByText("Amount")),
    ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it("outlines a violin and lies on its side when asked", () => {
    const violin = widget({ violin: true, orientation: "horizontal" });
    violin.rows!.columns = [...held, ...columns("density_at", "density")];
    violin.rows!.data = [[...row, list(1, 50, 100), list(0.5, 0.1, 0.02)]];

    const chart = draw(violin);

    expect(chart.option.yAxis.data).toEqual(["a"]);
    expect(chart.series("violins").data).toEqual([[0, 1, 100]]);
    expect(chart.series("outliers").data[0].value).toEqual([100, 0]);
    expect(svgOf(chart.option).querySelectorAll("path").length).toBeGreaterThan(
      2,
    );
  });
});

describe("heatmap", () => {
  const grid = (spec: Partial<ChartSpec> = {}) =>
    event(
      {
        type: "heatmap",
        x: { field: "month", kind: "time", grain: "month" },
        y_category: "region",
        layout: "grid",
        ...spec,
      },
      [column("month", "time"), column("region", "dimension"), column("v")],
      [
        ["2026-02-01", "north", 10],
        ["2026-01-01", "north", 0],
        ["2026-01-01", "south", 5],
      ],
    );

  it("fills a cell with the pale colour a rule gives it, as written", () => {
    const chart = draw(
      grid({
        color_rules: [
          { when: { column: "v", op: "gt", value: 7 }, color: "#fde68a" },
        ],
      }),
    );

    expect(svgOf(chart.option).innerHTML).toContain("#fde68a");
  });

  it("lays time across oldest first, and names down as the rows give them", () => {
    const chart = draw(grid());

    expect(chart.option.xAxis.data).toEqual(["Jan 2026", "Feb 2026"]);
    expect(chart.option.yAxis.data).toEqual(["north", "south"]);
    expect(chart.series("cells").data).toEqual([
      [1, 0, 10],
      [0, 0, 0],
      [0, 1, 5],
    ]);
    expect(named()).toContain("over 3 cells, from 0 to 10.");
    expect(words(chart)).toContain("10");
    // The scale's ends, under the plot.
    expect(screen.getByText("10")).toBeInTheDocument();
  });

  it("hides its scale when the file says so", () => {
    draw(grid({ color_scale: { type: "sequential", show: false } }));

    expect(screen.queryByText("10")).not.toBeInTheDocument();
  });

  it("lays days out in a calendar for each year", () => {
    const chart = draw(
      event(
        {
          type: "heatmap",
          x: { field: "d", kind: "time" },
          layout: "calendar",
        },
        [column("d", "time"), column("v")],
        [
          ["2025-12-31", 1],
          ["2026-03-02", 2],
        ],
      ),
    );

    expect(chart.option.calendar).toHaveLength(2);
    // Stacked years take their whole length, so their cells line up.
    expect(
      chart.option.calendar.map((c: { range: string[] }) => c.range),
    ).toEqual([
      ["2025-01-01", "2025-12-31"],
      ["2026-01-01", "2026-12-31"],
    ]);
    expect(chart.series("year-1").data).toEqual([["2026-03-02"]]);
    expect(words(chart, 284)).toContain("2026");
  });
});

describe("treemap and sunburst", () => {
  const widget = (
    type: "treemap" | "sunburst",
    spec: Partial<ChartSpec> = {},
  ) =>
    event(
      {
        type,
        levels: ["region", "city"],
        colors: { north: 0, south: 1 },
        ...spec,
      },
      [column("region", "dimension"), column("city", "dimension"), column("v")],
      [
        ["south", "s", 10],
        ["north", "a", 30],
        ["north", null, 10],
        ["Other", null, 50],
      ],
    );

  it("nests parts, the largest first, a hue to each outermost one", () => {
    const chart = draw(widget("treemap"));

    const [other, north, south] = chart.series("parts").data;
    expect([other.name, other.value, other.children]).toEqual([
      "Other",
      50,
      undefined,
    ]);
    expect([north.name, north.value, south.name]).toEqual([
      "north",
      40,
      "south",
    ]);
    expect(north.itemStyle.color).toBe(SERIES[0].light);
    expect(north.children.map((c: { name: string }) => c.name)).toEqual([
      "a",
      "(none)",
    ]);
    expect(named()).toContain("north: 40, 40% of the whole");
    // The tooltip numbers parts as ECharts does: the root, then depth first.
    const tip = chart.option.tooltip.formatter({ dataIndex: 3 });
    expect(tip).toHaveTextContent("north › a");
    expect(tip).toHaveTextContent("Share 30%");
    expect(words(chart).join(" ")).toContain("north");
  });

  it("pads a single short year to half its length", () => {
    const chart = draw(
      event(
        {
          type: "heatmap",
          x: { field: "d", kind: "time" },
          layout: "calendar",
        },
        [column("d", "time"), column("v")],
        [
          ["2026-03-02", 2],
          ["2026-03-09", 4],
        ],
      ),
    );

    expect(chart.option.calendar[0].range).toEqual([
      "2026-03-02",
      "2026-08-31",
    ]);
  });

  it("colours by value on a scale, in place of a hue", () => {
    const chart = draw(
      widget("sunburst", {
        colors: {},
        color_scale: {
          type: "sequential",
          colors: ["#000000", "#ffffff"],
          show: true,
        },
      }),
    );

    const [other, north] = chart.series("parts").data;
    expect(other.itemStyle.color).toBe("#ffffff");
    expect(north.itemStyle.color).toBe(THEMES.light.borderStrong);
  });

  it("steps into a part on a click, and back with the breadcrumb", async () => {
    const chart = draw(widget("treemap"));
    const names = () =>
      chart.series("parts").data.map((p: { name: string }) => p.name);
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();

    // A leaf opens the part holding it: "a", third after Other and north.
    chart.clickItem(3);

    expect(names()).toEqual(["a", "(none)"]);
    expect(chart.series("parts").data[0].itemStyle.color).toBe(SERIES[0].light);
    expect(named()).toContain("A treemap of Value within north, 40 in all");
    // Nothing lies further in.
    chart.clickItem(1);
    expect(names()).toEqual(["a", "(none)"]);

    await userEvent.setup().click(screen.getByRole("button", { name: "All" }));

    expect(names()).toEqual(["Other", "north", "south"]);
  });

  it("steps in with Enter and out with Escape", async () => {
    const chart = draw(widget("sunburst"));
    const user = userEvent.setup();
    screen.getByRole("application", { name: /arrow keys/ }).focus();

    await user.keyboard("{ArrowRight}{ArrowRight}{Enter}");

    expect(chart.series("parts").data).toHaveLength(2);
    // So that in present mode the first Escape steps out instead of leaving.
    expect(
      screen.getByRole("application", { name: /arrow keys/ }),
    ).toHaveAttribute("data-reading");
    await user.keyboard("{Escape}");
    expect(chart.series("parts").data).toHaveLength(3);
  });
});

describe("sankey", () => {
  const widget = (spec: Partial<ChartSpec> = {}) =>
    event(
      {
        type: "sankey",
        levels: ["source", "target"],
        layered: true,
        colors: { ad: 0, trial: 1, paid: 2 },
        ...spec,
      },
      [
        column("depth"),
        column("source", "dimension"),
        column("target", "dimension"),
        column("v"),
      ],
      [
        [0, "ad", "trial", 8],
        [1, "trial", "paid", 5],
        [1, "trial", "ad", 3],
      ],
    );

  it("links each stage to the next, one name in two stages being two nodes", () => {
    const chart = draw(widget());

    const series = chart.series("flows");
    expect(series.data.map((n: { name: string }) => n.name)).toEqual([
      "0:ad",
      "1:trial",
      "2:paid",
      "2:ad",
    ]);
    expect(series.links[0]).toEqual({
      source: "0:ad",
      target: "1:trial",
      value: 8,
    });
    expect(series.data[0].itemStyle.color).toBe(SERIES[0].light);
    expect(series.lineStyle.color).toBe("gradient");
    expect(words(chart, 288)).toContain("paid");
    const flow = chart.option.tooltip.formatter({
      dataType: "edge",
      dataIndex: 1,
    });
    expect(flow).toHaveTextContent("trial → paid");
    expect(flow).toHaveTextContent("Of trial 62.5%");
  });

  it("reads each node and where it flows with the arrow keys", async () => {
    const chart = draw(widget({ orientation: "vertical" }));
    screen.getByRole("application", { name: /arrow keys/ }).focus();

    await userEvent.setup().keyboard("{ArrowRight}");

    expect(chart.dispatchAction).toHaveBeenCalledWith({
      type: "showTip",
      seriesIndex: 0,
      dataIndex: 0,
    });
    expect(screen.getByText("ad: out 8; to trial 8")).toBeInTheDocument();
    // The tooltip the keys open says the same.
    const node = chart.option.tooltip.formatter({
      dataType: "node",
      dataIndex: 1,
    });
    expect(node).toHaveTextContent("In 8");
    expect(node).toHaveTextContent("To paid 5");
    expect(chart.series("flows").orient).toBe("vertical");
  });
});

describe("a colour scale", () => {
  it("runs both ways from the middle, the same distance reading as strong", () => {
    const scale = colorScale(
      {
        type: "diverging",
        colors: ["#ff0000", "#808080", "#0000ff"],
        show: true,
      },
      [-2, 10],
      false,
    );

    expect([scale.min, scale.max]).toEqual([-10, 10]);
    expect(scale.at(0)).toBe("#808080");
    expect(scale.at(10)).toBe("#0000ff");
    expect(scale.at(-99)).toBe("#ff0000");
  });

  it("keeps the ends the file fixes and picks a readable ink", () => {
    const scale = colorScale(
      { type: "sequential", min: 0, max: 100, show: true },
      [20, 30],
      true,
    );

    expect([scale.min, scale.max]).toEqual([0, 100]);
    expect(inkOn("#0e3d7e")).toBe("#ffffff");
    expect(inkOn("#cce3fd")).toBe("#0f172a");
  });
});

describe("a chart's working columns", () => {
  it("stay out of the table and the CSV, and a list is one cell", () => {
    const held = [
      column("c", "dimension"),
      { ...column("density"), hidden: true },
      column("outliers"),
    ];

    const shown = shownRows(held, [["a", list(1, 2), list(3, 4)]]);

    expect(shown.columns.map((c) => c.name)).toEqual(["c", "outliers"]);
    expect(toCsv(shown.columns, shown.rows)).toBe(
      'c,outliers\r\na,"[3,4]"\r\n',
    );
  });
});
