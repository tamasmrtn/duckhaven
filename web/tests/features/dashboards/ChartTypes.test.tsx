import { describe, expect, it } from "vitest";
import userEvent from "@testing-library/user-event";
import { createWrapper, render, screen, waitFor } from "@tests/utils";
import { chartIn, svgOf, type FakeChart } from "@tests/charts";
import { SERIES } from "@/components/charts/chartColors";
import { THEMES } from "@/features/dashboards/charts/theme";
import { KpiWidget } from "@/features/dashboards/widgets/KpiWidget";
import { ShapeWidget } from "@/features/dashboards/widgets/ShapeWidget";
import { WidgetCard } from "@/features/dashboards/widgets/WidgetCard";
import {
  ownWindow,
  type WidgetContext,
} from "@/features/dashboards/widgets/WidgetChrome";
import type {
  Cell,
  ChartSpec,
  RunColumn,
  RunWidget,
  WidgetSpec,
} from "@/types/dashboard";

const column = (name: string, role: RunColumn["role"]): RunColumn => ({
  name,
  type: role === "measure" ? "DOUBLE" : "VARCHAR",
  role,
});

const measure = (field: string, label = field) => ({ field, label });

function event(
  spec: Partial<ChartSpec> & Pick<ChartSpec, "type">,
  columns: RunColumn[],
  data: Cell[][],
  extra: Partial<RunWidget> = {},
): RunWidget {
  return {
    type: "widget",
    id: "w",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: { columns, data, truncated: false, query_id: "q" },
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
    ...extra,
  };
}

function draw(widget: RunWidget): FakeChart {
  render(<ShapeWidget event={widget} label="W" />);
  return chartIn(screen.getByTestId("widget-chart"));
}

const figure = () => screen.getByTestId("widget-chart");
const named = () => figure().getAttribute("aria-label");

const CATEGORY = { field: "c", kind: "category" as const };
const PARTS = [column("c", "dimension"), column("v", "measure")];

const pie = (spec: Partial<ChartSpec> = {}) =>
  event({ type: "pie", x: CATEGORY, colors: { a: 0, b: 1 }, ...spec }, PARTS, [
    ["a", 30],
    ["b", 10],
  ]);

describe("pie", () => {
  it("draws a slice per category in its own colour, with shares in words", () => {
    const chart = draw(pie());

    const [a, b] = chart.series("slices").data;
    expect([a.name, a.value, a.itemStyle.color]).toEqual([
      "a",
      30,
      SERIES[0].light,
    ]);
    expect([b.name, b.itemStyle.color]).toEqual(["b", SERIES[1].light]);
    expect(named()).toBe("W. A pie chart of Value by c: a 30, 75%; b 10, 25%.");
  });

  it("writes the total in a donut and hides a slice from the legend", async () => {
    const chart = draw(
      pie({
        donut: true,
        total: true,
        points: { a: { color: "#000000" } },
        legend: { show: true, position: "bottom", hidden: [] },
      }),
    );
    // A donut has a hole; a pie starts at its middle.
    expect(chart.series("slices").radius[0]).not.toBe(0);
    expect(chart.series("slices").data[0].itemStyle.color).not.toBe(
      SERIES[0].light,
    );
    expect(screen.getByText("40")).toBeInTheDocument();

    await userEvent.setup().click(screen.getByRole("button", { name: "b" }));

    expect(chart.series("slices").data).toHaveLength(1);
    expect(screen.queryByText("40")).not.toBeInTheDocument();
    expect(named()).toContain("a 30, 100%.");
  });

  it("colours by rule and lists further columns in its tooltip", () => {
    const widget = pie({
      color_rules: [
        { when: { column: "v", op: "lt", value: 20 }, color: "#000000" },
      ],
      tooltip: { mode: "item", columns: ["n"] },
    });
    widget.rows!.columns = [...PARTS, column("n", null)];
    widget.rows!.data = [
      ["a", 30, "first"],
      ["b", 10, "second"],
    ];
    const chart = draw(widget);
    const tip = chart.option.tooltip.formatter({ dataIndex: 1 });
    expect(tip.textContent).toContain("second");
    expect(tip.textContent).toContain("25%");
    expect(chart.series("slices").data[1].itemStyle.color).not.toBe(
      SERIES[1].light,
    );
  });

  it("steps through its slices with the arrow keys", async () => {
    const chart = draw(pie());
    const user = userEvent.setup();
    screen
      .getByRole("application", { name: "W: read with the arrow keys" })
      .focus();

    await user.keyboard("{ArrowRight}{ArrowRight}");

    expect(screen.getByText("b 10, 25%")).toBeInTheDocument();
    expect(chart.dispatchAction).toHaveBeenLastCalledWith({
      type: "showTip",
      seriesIndex: 0,
      dataIndex: 1,
    });
  });

  it("is drawn by ECharts with its labels", () => {
    const chart = draw(pie());
    expect(svgOf(chart.option).textContent).toContain("75%");
  });
});

describe("funnel", () => {
  const STAGES = [column("s", "dimension"), column("v", "measure")];
  const rows: Cell[][] = [
    ["Visit", 200],
    ["Signup", 50],
    ["Paid", 10],
  ];
  const funnel = (spec: Partial<ChartSpec> = {}) =>
    event(
      {
        type: "funnel",
        x: { field: "s", kind: "category" },
        percent_of: "first",
        orientation: "vertical",
        ...spec,
      },
      STAGES,
      rows,
    );

  it("keeps the rows' order and gives each stage's share of the first", () => {
    const chart = draw(funnel());
    const series = chart.series("stages");
    expect(series.sort).toBe("none");
    expect(series.data.map((d: { value: number }) => d.value)).toEqual([
      200, 50, 10,
    ]);
    expect(named()).toContain("Paid 10, 5% of the first");
    expect(svgOf(chart.option).textContent).toContain("Signup");
  });

  it("shares of the stage before, running sideways", () => {
    const chart = draw(
      funnel({ percent_of: "previous", orientation: "horizontal" }),
    );
    expect(chart.series("stages").orient).toBe("horizontal");
    expect(named()).toContain("Paid 10, 20% of the one before");
  });

  it("takes several measures of one row as its stages", () => {
    const widget = event(
      { type: "funnel", y: [measure("a", "Visits"), measure("b", "Orders")] },
      [column("a", "measure"), column("b", "measure")],
      [[80, 20]],
    );
    const chart = draw(widget);
    expect(
      chart.series("stages").data.map((d: { name: string }) => d.name),
    ).toEqual(["Visits", "Orders"]);
    expect(named()).toContain("Orders 20, 25% of the first");
  });
});

describe("waterfall", () => {
  const steps = (spec: Partial<ChartSpec> = {}) =>
    event(
      {
        type: "waterfall",
        x: CATEGORY,
        totals: ["Open"],
        total: true,
        total_label: "Close",
        ...spec,
      },
      PARTS,
      [
        ["Open", 100],
        ["Sales", 40],
        ["Costs", -30],
      ],
    );

  it("draws each change from the level before it, and totals from zero", () => {
    const chart = draw(steps());
    expect(chart.series("steps").data).toEqual([
      [0, 0, 100],
      [1, 100, 140],
      [2, 140, 110],
      [3, 0, 110],
    ]);
    expect(named()).toBe(
      "W. A waterfall chart of Value, step by step: Open 100; Sales +40, to 140; Costs -30, to 110; Close 110.",
    );
    const svg = svgOf(chart.option);
    expect(svg.textContent).toContain("+40");
    expect(svg.textContent).toContain("Close");
  });

  it("colours a rise and a fall, the other way round where less is better", () => {
    draw(steps());
    const swatch = (name: string) =>
      screen.getByText(name).previousElementSibling as HTMLElement;
    expect(swatch("Increase").style.backgroundColor).toBe("rgb(21, 128, 61)");
    expect(THEMES.light.success).toBe("#15803d");
  });

  it("takes named colours and, for a cost, red for a rise", () => {
    draw(
      steps({
        y: [{ field: "v", label: "Value", polarity: "down_good" }],
        styles: { total: { color: "#000000" } },
      }),
    );
    const swatch = (name: string) =>
      screen.getByText(name).previousElementSibling as HTMLElement;
    expect(swatch("Increase").style.backgroundColor).toBe("rgb(220, 38, 38)");
    expect(swatch("Total").style.backgroundColor).not.toBe("");
  });

  it("takes the axis titles and grid lines the file asks for", () => {
    const chart = draw(
      steps({
        x: { field: "c", kind: "category", title: "Step", grid: true },
        y_axis: { title: "Cash", grid: false },
      }),
    );
    expect(chart.option.xAxis.splitLine.show).toBe(true);
    expect(chart.option.yAxis.splitLine.show).toBe(false);
    expect(screen.getByText("Step")).toBeInTheDocument();
    expect(screen.getByText("Cash")).toBeInTheDocument();
  });

  it("names each axis where it lies when running sideways", () => {
    draw(
      steps({
        orientation: "horizontal",
        x: { field: "c", kind: "category", title: "Step" },
        y_axis: { title: "Cash" },
      }),
    );

    // The categories stand at the side, so their title heads the widget.
    expect(
      screen
        .getByText("Step")
        .compareDocumentPosition(screen.getByText("Cash")),
    ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it("draws reference lines over its levels, running sideways", () => {
    const chart = draw(
      steps({
        orientation: "horizontal",
        reference_lines: [
          { value: 150, axis: "y", dash: "dashed", label: "Goal" },
        ],
      }),
    );
    expect(chart.series("overlays-y").markLine.data[0].xAxis).toBe(150);
    expect(chart.option.xAxis.max).toBeGreaterThanOrEqual(150);
    expect(chart.option.grid.top).toBeGreaterThanOrEqual(18);
  });
});

describe("scatter", () => {
  const COLUMNS = [
    column("a", "measure"),
    column("b", "measure"),
    column("g", "dimension"),
    column("n", "measure"),
    column("l", "dimension"),
  ];
  const rows: Cell[][] = [
    [1, 10, "p", 4, "one"],
    [2, 20, "q", 1, "two"],
    [3, 30, "p", 1, "three"],
  ];
  const scatter = (spec: Partial<ChartSpec> = {}, data = rows) =>
    event(
      {
        type: "scatter",
        x: { field: "a", kind: "number" },
        x_measure: measure("a", "Across"),
        y: [measure("b", "Up")],
        series: { field: "g", keys: ["p", "q"] },
        colors: { p: 0, q: 1 },
        size: measure("n", "Count"),
        label: "l",
        ...spec,
      },
      COLUMNS,
      data,
    );

  it("places a point per row, sized by area and coloured by series", () => {
    const chart = draw(scatter());
    const p = chart.series("s0");
    expect(p.data.map((d: { value: number[] }) => d.value)).toEqual([
      [1, 10],
      [3, 30],
    ]);
    // Four times the value is twice the width past the smallest mark.
    expect(p.data[0].symbolSize).toBe(28);
    expect(p.data[1].symbolSize).toBe(17);
    expect(chart.series("s1").itemStyle.color).toBe(SERIES[1].light);
    expect(named()).toBe(
      "W. A scatter chart of Up by Across, 3 points, one colour per g: p, q.",
    );
    expect(
      chart.option.tooltip.formatter({ seriesIndex: 0, dataIndex: 1 })
        .textContent,
    ).toContain("three");
  });

  it("fits a trend line and draws its reference lines", () => {
    const chart = draw(
      scatter({
        series: null,
        colors: {},
        size: null,
        trend: { type: "linear" },
        reference_lines: [{ stat: "avg", axis: "y", dash: "dashed" }],
        x_axis: { min: 0, max: 5, scale: "linear" },
      }),
    );
    expect(chart.series("pointsTrend").data).toEqual([
      [1, 10],
      [2, 20],
      [3, 30],
    ]);
    expect(chart.series("overlays-y").markLine.data[0].yAxis).toBe(20);
    expect([chart.option.xAxis.min, chart.option.xAxis.max]).toEqual([0, 5]);
  });

  it("draws time across, and leaves out what a log axis cannot show", () => {
    const chart = draw(
      scatter(
        {
          x: { field: "a", kind: "time" },
          series: null,
          y_axis: { scale: "log" },
        },
        [
          ["2026-01-01", 5, "p", 1, "one"],
          ["2026-01-02", 0, "p", 1, "two"],
        ],
      ),
    );
    expect(chart.option.xAxis.type).toBe("time");
    expect(chart.option.yAxis.type).toBe("log");
    expect(chart.series("points").data).toHaveLength(1);
  });

  it("writes a time axis in the file's date format, turned", () => {
    const chart = draw(
      scatter(
        {
          x: { field: "a", kind: "time", date_format: "%d/%m", rotate: 45 },
          series: null,
        },
        [["2026-01-05", 5, "p", 1, "one"]],
      ),
    );
    expect(chart.option.xAxis.axisLabel.rotate).toBe(45);
    expect(
      chart.option.xAxis.axisLabel.formatter(Date.parse("2026-01-05")),
    ).toBe("05/01");
    expect(
      chart.option.tooltip.formatter({ seriesIndex: 0, dataIndex: 0 })
        .textContent,
    ).toContain("05/01");
  });

  it("zooms and pans with buttons once it has many points", async () => {
    const many: Cell[][] = Array.from({ length: 12 }, (_, i) => [
      i,
      i,
      "p",
      1,
      "x",
    ]);
    const chart = draw(scatter({ series: null }, many));
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(chart.option.dataZoom[0]).toMatchObject({ start: 25, end: 75 });

    await user.click(screen.getByRole("button", { name: "Pan right" }));
    expect(chart.option.dataZoom[0]).toMatchObject({ start: 37.5, end: 87.5 });
    expect(chart.option.dataZoom[1]).toMatchObject({ start: 25, end: 75 });

    await user.click(screen.getByRole("button", { name: "Reset zoom" }));
    expect(chart.option.dataZoom[0]).toMatchObject({ start: 0, end: 100 });

    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    await user.dblClick(
      screen.getByRole("application", { name: "W: read with the arrow keys" }),
    );
    expect(chart.option.dataZoom[0]).toMatchObject({ start: 0, end: 100 });
  });

  it("is drawn by ECharts", () => {
    const chart = draw(
      scatter({
        labels: {
          show: true,
          position: "auto",
          content: "value",
          totals: false,
        },
      }),
    );
    expect(svgOf(chart.option).textContent).toContain("one");
  });
});

describe("gauge", () => {
  const gauge = (spec: Partial<ChartSpec> = {}, value: Cell = 72) =>
    event(
      { type: "gauge", minimum: 0, maximum: 100, ...spec },
      [column("v", "measure")],
      [[value]],
    );

  it("draws the value on its scale, with the target and bands", () => {
    const chart = draw(
      gauge({
        target: 80,
        color: "#000000",
        bands: [{ start: 50, end: 75, color: "#dc2626" }],
      }),
    );
    expect(chart.series("dial").data).toEqual([{ value: 72 }]);
    expect(chart.series("target").data).toEqual([{ value: 80 }]);
    const ring = chart.series("bands").axisLine.lineStyle.color;
    expect(ring.map((stop: [number, string]) => stop[0])).toEqual([
      0.5, 0.75, 1,
    ]);
    expect(named()).toBe(
      "W. A gauge: Value 72 on a scale of 0 to 100. Target 80.",
    );
    expect(screen.getByText("Target 80")).toBeInTheDocument();
    expect(svgOf(chart.option).textContent).toContain("72");
  });

  it("holds a value past the scale at its end, and still says it", () => {
    const chart = draw(gauge({}, 140));
    expect(chart.series("dial").data).toEqual([{ value: 100 }]);
    expect(named()).toContain("Value 140");
  });
});

describe("radar", () => {
  const AXES = [column("a", "dimension"), column("v", "measure")];
  const radar = (spec: Partial<ChartSpec> = {}) =>
    event(
      { type: "radar", x: { field: "a", kind: "category" }, ...spec },
      AXES,
      [
        ["speed", 4],
        ["range", 8],
        ["cost", 2],
      ],
    );

  it("ends every axis at one round number unless the file says", () => {
    const chart = draw(radar({ fill: true }));
    expect(chart.option.radar.indicator).toEqual([
      { name: "speed", max: 8, min: 0 },
      { name: "range", max: 8, min: 0 },
      { name: "cost", max: 8, min: 0 },
    ]);
    expect(chart.series("shape0").data[0].value).toEqual([4, 8, 2]);
    expect(named()).toContain("across speed, range, cost: speed 4");
  });

  it("takes each axis's own end, and a shape per series", () => {
    const widget = event(
      {
        type: "radar",
        x: { field: "a", kind: "category" },
        series: { field: "s", keys: ["one", "two"] },
        colors: { one: 0, two: 1 },
        maximum: 10,
        axis_max: { cost: 100 },
        fill: false,
      },
      [...AXES, column("s", "dimension")],
      [
        ["speed", 4, "one"],
        ["cost", 40, "two"],
      ],
    );
    const chart = draw(widget);
    expect(
      chart.option.radar.indicator.map((i: { max: number }) => i.max),
    ).toEqual([10, 100]);
    expect(chart.series("shape1").data[0].value).toEqual([0, 40]);
    expect(chart.series("shape1").areaStyle).toBeUndefined();
    expect(screen.getByRole("button", { name: "two" })).toBeInTheDocument();
    expect(svgOf(chart.option).textContent).toContain("speed");
  });
});

describe("kpi", () => {
  const kpi = (extra: Partial<RunWidget>, spec: Partial<ChartSpec> = {}) =>
    event({ type: "kpi", ...spec }, [column("v", "measure")], [[82]], extra);

  const target = (share: number | null, applies = true) =>
    kpi({ target: { value: 100, share, applies } });

  it("says how far it is towards its target", () => {
    render(<KpiWidget event={target(0.82)} />);
    expect(screen.getByText("82% of target 100")).toBeInTheDocument();
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "82");
    // Short of it, the target is the end of the bar.
    expect(bar.firstElementChild).toHaveStyle({ width: "82%" });
    expect(screen.getByTestId("kpi-target-mark")).toHaveStyle({ left: "100%" });
  });

  it("marks where the target was once the number is past it", () => {
    render(<KpiWidget event={target(1.25)} />);
    expect(screen.getByText("125% of target 100")).toBeInTheDocument();
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "100");
    expect(bar.firstElementChild).toHaveStyle({ width: "100%" });
    expect(screen.getByTestId("kpi-target-mark")).toHaveStyle({ left: "80%" });
  });

  it("measures a target in a chart a chat kept before it said it applies", () => {
    render(<KpiWidget event={kpi({ target: { value: 100, share: 0.82 } })} />);
    expect(screen.getByRole("progressbar")).toBeInTheDocument();
  });

  it("draws no bar for a target that does not measure this view", () => {
    render(<KpiWidget event={target(null, false)} />);
    expect(
      screen.getByText("Target 100 applies to the unfiltered view"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("rounds a change like the number beside it", () => {
    render(
      <KpiWidget
        event={event({ type: "kpi" }, [column("v", "measure")], [[12600]], {
          compare: {
            current: 12600,
            previous: 10147.47,
            delta: 2452.53,
            delta_pct: 0.2417,
            good: true,
            window_text: "Previous period: 1 – 30 Nov 2026",
          },
        })}
      />,
    );
    const change = screen.getByTestId("kpi-delta");
    expect(change).toHaveTextContent("(+2.5K)");
    expect(change).toHaveTextContent("vs 1 – 30 Nov 2026");
  });

  it("draws its history and says its range", async () => {
    render(
      <KpiWidget
        event={kpi(
          {
            sparkline: {
              grain: "month",
              x: ["2026-01-01", "2026-02-01"],
              y: [3, 9],
            },
          },
          { sparkline: "bar" },
        )}
      />,
    );
    const picture = await screen.findByRole("img", {
      name: "History of 2 points, from 3 to 9, between 3 and 9.",
    });
    const chart = chartIn(picture);
    // The chart takes its option an effect after it is made.
    await waitFor(() => expect(chart.series("history").type).toBe("bar"));
    expect(
      chart.option.tooltip.formatter([{ dataIndex: 1 }]).textContent,
    ).toContain("Feb 2026");
  });

  it("colours the number by the first rule that holds", () => {
    render(
      <KpiWidget
        event={kpi(
          {},
          {
            color_rules: [
              { when: { column: "v", op: "gt", value: 90 }, color: "#000000" },
              { when: { column: "v", op: "gt", value: 50 }, color: "#15803d" },
            ],
          },
        )}
      />,
    );
    expect(screen.getByTestId("kpi-value").style.color).toBe(
      "rgb(21, 128, 61)",
    );
  });
});

describe("the window a widget names", () => {
  const page = "Last 30 days: 15 Oct – 13 Nov 2026";
  const context = {
    parameters: { period: { window: { text: page } } },
  } as unknown as WidgetContext;
  const named = (text: string | null, spec: Partial<WidgetSpec> = {}) =>
    ownWindow(
      { id: "w", type: "kpi", query: { model: "sales" }, ...spec },
      event({ type: "kpi" }, [column("v", "measure")], [[1]], {
        scope: {
          window: text ? { start: "", end: "", text } : null,
          compare_window: null,
          applied: [],
          skipped: [],
        },
      }),
      context,
    );

  it("is only one the filter bar does not already show", () => {
    expect(named(page)).toBeNull();
    expect(named("Month to date: 1 – 13 Nov 2026")).toBe(
      "Month to date: 1 – 13 Nov 2026",
    );
  });

  it("is all time for a metric's number the period does not reach", () => {
    expect(named(null)).toBe("All time");
    expect(named(null, { query: undefined })).toBeNull();
    expect(named(null, { type: "bar" })).toBeNull();
  });
});

describe("the widget menu", () => {
  it.each(["area", "combo", "pie", "gauge", "radar"] as const)(
    "offers the rows of a %s widget as a table",
    async (type) => {
      render(
        <WidgetCard
          spec={{ id: "w", type, title: "W" }}
          slot={{
            event: event({ type, x: CATEGORY }, PARTS, [["a", 1]]),
            pending: false,
          }}
          context={{
            ws: "main",
            dashboard: "d",
            parameters: {},
            texts: {},
          }}
        />,
        { wrapper: createWrapper().wrapper },
      );
      const user = userEvent.setup();

      await user.click(screen.getByRole("button", { name: "Actions for W" }));
      await user.click(screen.getByRole("menuitem", { name: "View as table" }));

      expect(await screen.findByRole("table")).toBeInTheDocument();
    },
  );
});

describe("ShapeWidget's edges", () => {
  const points = () =>
    event(
      {
        type: "scatter",
        x: { field: "x", kind: "number" },
        x_measure: measure("x", "Across"),
        y: [measure("y", "Up")],
      },
      [column("x", "dimension"), column("y", "measure")],
      Array.from({ length: 20 }, (_, i) => [i, (i * 7) % 20]),
    );

  it("keeps the focus on a scatter's zoom controls, and lets only Ctrl or Cmd wheel zoom", async () => {
    const user = userEvent.setup();
    const chart = draw(points());
    const button = (name: string) => screen.getByRole("button", { name });
    expect(
      chart.option.dataZoom.map(
        (z: { zoomOnMouseWheel: unknown }) => z.zoomOnMouseWheel,
      ),
    ).toEqual([true, true]);

    await user.click(button("Zoom in"));
    expect(button("Pan up")).toBeInTheDocument();
    await user.click(button("Reset zoom"));

    expect(button("Zoom in")).toHaveFocus();
  });

  it("leaves room over a scatter for an upright line's name", () => {
    const widget = points();
    widget.chart!.reference_lines = [{ value: 5, axis: "x", dash: "dashed" }];

    const chart = draw(widget);

    expect(chart.option.grid.top).toBeGreaterThanOrEqual(18);
  });

  it("keeps the legend when only the series turned off is left", async () => {
    const both = (keys: string[]) =>
      event(
        {
          type: "radar",
          x: CATEGORY,
          series: { field: "g", keys },
          colors: { p: 0, q: 1 },
        },
        [...PARTS, column("g", "dimension")],
        keys.flatMap((g) => [
          ["a", 3, g],
          ["b", 5, g],
          ["c", 4, g],
        ]),
      );
    const { rerender } = render(
      <ShapeWidget event={both(["p", "q"])} label="W" />,
    );
    await userEvent.click(screen.getByRole("button", { name: "q" }));

    rerender(<ShapeWidget event={both(["q"])} label="W" />);

    expect(screen.getByRole("button", { name: "q" })).toBeInTheDocument();
  });
});
