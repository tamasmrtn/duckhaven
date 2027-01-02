import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, screen, waitFor } from "@tests/utils";
import {
  axisLabels,
  chartIn,
  chartsIn,
  svgOf,
  type FakeChart,
} from "@tests/charts";
import { contrast, legible } from "@/components/charts/chartColors";
import { THEMES } from "@/features/dashboards/charts/theme";
import { ChartWidget } from "@/features/dashboards/widgets/ChartWidget";
import type { Cell, RunWidget } from "@/types/dashboard";

/** The one chart of a widget drawn without panels. */
const chart = () => chartIn(screen.getByTestId("widget-chart"));

/** An SQL line over a number axis: a week, or a year. */
function numbered(type: string, data: Cell[][]): RunWidget {
  return {
    type: "widget",
    id: "weeks",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: {
      columns: [
        { name: "week", type, role: "dimension" },
        { name: "seconds", type: "DOUBLE", role: "measure" },
      ],
      data,
      truncated: false,
      query_id: "",
    },
    chart: {
      type: "line",
      x: { field: "week", kind: "number" },
      y: [{ field: "seconds", label: "seconds" }],
      series: null,
      stack: false,
      orientation: null,
      colors: {},
      limits: { rows: 5000, series: 8 },
    },
  };
}

/** Two stores over weeks, one promotion each, each named at the end of its line. */
function stores(data: Cell[][]): RunWidget {
  const event = numbered("BIGINT", data);
  event.rows!.columns = [
    { name: "week", type: "BIGINT", role: "dimension" },
    { name: "store", type: "VARCHAR", role: "dimension" },
    { name: "seconds", type: "DOUBLE", role: "measure" },
    { name: "promo", type: "BOOLEAN", role: null },
    { name: "discount", type: "DOUBLE", role: null },
    { name: "code", type: "VARCHAR", role: null },
  ];
  event.chart = {
    ...event.chart!,
    series: { field: "store", keys: ["MAD", "ROM"] },
    colors: { MAD: 0 },
    styles: { ROM: { color: "#3671c6" } },
    markers: [
      { type: "point", when: "promo", label: "Promotion", size: "discount" },
      { type: "end", label: "code" },
    ],
  };
  return event;
}

const ticks = (within: Element, side: "bottom" | "left") =>
  axisLabels(chartIn(within).option, side);

const xTicks = (within: Element) => ticks(within, "bottom");

/** Three stores over three weeks, a panel per region. */
function regions(codes = false, weeks = 3): RunWidget {
  const rows: Cell[][] = [];
  for (const [store, region, base] of [
    ["LIS", "Central", 81],
    ["PAR", "Central", 82],
    ["ROM", "South", 80],
  ] as const) {
    for (let week = 1; week <= weeks; week++) {
      rows.push([String(week), store, base + week / 10, region, store]);
    }
  }
  const event = numbered("BIGINT", rows);
  event.rows!.columns = [
    { name: "week", type: "BIGINT", role: "dimension" },
    { name: "store", type: "VARCHAR", role: "dimension" },
    { name: "seconds", type: "DOUBLE", role: "measure" },
    { name: "region", type: "VARCHAR", role: null },
    { name: "code", type: "VARCHAR", role: null },
  ];
  event.chart = {
    ...event.chart!,
    series: { field: "store", keys: ["LIS", "PAR", "ROM"] },
    colors: { LIS: 0, PAR: 1, ROM: 2 },
    markers: codes ? [{ type: "end", label: "code" }] : [],
    facet: { field: "region", per_row: 2, keys: ["Central", "South"] },
  };
  return event;
}

/** Each line a panel draws: its colour and width, context lines first. */
function lines(panel: Element): [string, number][] {
  return chartIn(panel)
    .lines()
    .map((line) => [line.lineStyle.color, line.lineStyle.width]);
}

function weekly(partial: string[]): RunWidget {
  return {
    type: "widget",
    id: "trend",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: {
      columns: [
        { name: "week", type: "DATE", role: "time" },
        { name: "revenue", type: "DECIMAL(38,2)", role: "measure" },
      ],
      data: [
        ["2026-08-17", "50"],
        ["2026-08-24", "100"],
        ["2026-11-09", "40"],
      ],
      truncated: false,
      query_id: "",
    },
    chart: {
      type: "line",
      x: { field: "week", kind: "time", grain: "week", partial },
      y: [{ field: "revenue", label: "Revenue" }],
      series: null,
      stack: false,
      orientation: null,
      colors: {},
      limits: { rows: null, series: 8 },
    },
  };
}

describe("ChartWidget", () => {
  it("draws a number axis to scale, smallest first", () => {
    // Wide integers arrive as text, which would put week 10 before week 9.
    const { container } = render(
      <ChartWidget
        event={numbered("BIGINT", [
          ["9", 81.2],
          ["10", 80.9],
          ["2", 82.4],
        ])}
        label="Wait times"
      />,
    );

    // A tick a week, smallest first, with week 10 after week 9.
    expect(xTicks(container)).toEqual([
      "2",
      "3",
      "4",
      "5",
      "6",
      "7",
      "8",
      "9",
      "10",
    ]);
  });

  it("zooms to the weeks dragged across, and back", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80 + i,
    ]);
    const { container } = render(
      <ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />,
    );
    expect(xTicks(container)[0]).toBe("2");

    // A drag in flight shades the weeks it would zoom to.
    chart().pointer("mousedown", 5);
    chart().pointer("mousemove", 12);
    expect(screen.getByTestId("zoom-shade")).toBeInTheDocument();
    // The tooltip stands aside, so it does not cover the stretch.
    expect(chart().option.tooltip.showContent).toBe(false);
    chart().pointer("mouseup", 12);

    expect(screen.getByText("Zoomed to week 5–12")).toBeVisible();
    expect(screen.queryByTestId("zoom-shade")).toBeNull();
    expect(chart().option.tooltip.showContent).not.toBe(false);
    expect(xTicks(container)[0]).toBe("5");
    // The value axis fits the weeks in view, 84 to 91 seconds, with a step
    // below the lowest so that point does not lie on the axis.
    expect(ticks(container, "left")).toEqual([
      "82",
      "84",
      "86",
      "88",
      "90",
      "92",
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
    expect(screen.queryByText(/Zoomed to/)).toBeNull();
    expect(xTicks(container)[0]).toBe("2");

    // A double-click shows it all too.
    chart().drag(3, 10);
    fireEvent.doubleClick(
      screen.getByRole("application", { name: /^Wait times: arrow keys/ }),
    );
    expect(screen.queryByText(/Zoomed to/)).toBeNull();
  });

  it("zooms and pans by button, so nothing needs a drag", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80 + i,
    ]);
    render(
      <ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />,
    );
    const press = (name: string) =>
      fireEvent.click(screen.getByRole("button", { name }));

    press("Zoom in");
    expect(screen.getByText("Zoomed to week 4–10")).toBeVisible();
    press("Later");
    expect(screen.getByText("Zoomed to week 6–12")).toBeVisible();
    press("Earlier");
    expect(screen.getByText("Zoomed to week 4–10")).toBeVisible();
    press("Zoom out");
    expect(screen.queryByText(/Zoomed to/)).toBeNull();
  });

  it("follows a wheel or pinch zoom, and pans by drag only once zoomed", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80,
    ]);
    render(
      <ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />,
    );
    const zoom = () => chart().option.dataZoom[0];
    // The wheel alone scrolls the page.
    expect(zoom().zoomOnMouseWheel).toBe(true);
    expect(zoom().moveOnMouseMove).toBe(false);

    chart().zoomedTo(2.6, 8.2);

    expect(screen.getByText("Zoomed to week 3–8")).toBeVisible();
    expect(zoom().moveOnMouseMove).toBe(true);
    // Where the gesture stopped is kept, so a pan can move by part of a week.
    expect([zoom().startValue, zoom().endValue]).toEqual([2.6, 8.2]);
    // A drag now pans, and picks no new stretch.
    chart().drag(4, 7);
    expect(screen.getByText("Zoomed to week 3–8")).toBeVisible();
  });

  it("leaves a finger's drag to scroll the page", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80,
    ]);
    render(
      <ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />,
    );

    chart().pointer("mousedown", 2, 0, { type: "touchstart" });
    chart().pointer("mousemove", 9);
    chart().pointer("mouseup", 9);

    expect(screen.queryByText(/Zoomed to/)).toBeNull();
  });

  it("takes a click, or a drag across fewer than three weeks, as no zoom", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80,
    ]);
    render(
      <ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />,
    );

    chart().drag(3, 3);
    chart().drag(3, 4);
    expect(screen.queryByText(/Zoomed to/)).toBeNull();
  });

  it("does not zoom a line of 10 points or fewer", () => {
    const ten = Array.from({ length: 10 }, (_, i): Cell[] => [String(i), 80]);
    render(<ChartWidget event={numbered("BIGINT", ten)} label="Wait times" />);

    chart().drag(1, 8);

    expect(screen.queryByText(/Zoomed to/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Zoom in" })).toBeNull();
    expect(chart().option.dataZoom[0].disabled).toBe(true);
  });

  it("reads one point after another with the arrow keys", () => {
    const event = numbered("BIGINT", [
      ["1", 80],
      ["2", 90],
    ]);
    render(<ChartWidget event={event} label="Wait times" />);
    const plot = screen.getByRole("application", { name: /arrow keys read/ });

    fireEvent.keyDown(plot, { key: "ArrowRight" });
    expect(screen.getByText("1: 80")).toBeInTheDocument();
    fireEvent.keyDown(plot, { key: "ArrowRight" });
    expect(screen.getByText("2: 90")).toBeInTheDocument();
    expect(chart().dispatchAction).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: "showTip" }),
    );
    fireEvent.keyDown(plot, { key: "Escape" });
    expect(screen.queryByText("2: 90")).toBeNull();
    expect(chart().dispatchAction).toHaveBeenLastCalledWith({
      type: "hideTip",
    });
  });

  it("lists the lines in its tooltip as they stack at that week, under the week's name", () => {
    const event = stores([
      ["1", "ROM", 80.1, false, null, "ROM"],
      ["2", "ROM", 80.0, false, null, "ROM"],
      ["1", "MAD", 80.9, false, null, "MAD"],
      ["2", "MAD", 80.6, false, null, "MAD"],
    ]);
    event.chart = { ...event.chart!, x: { ...event.chart!.x!, title: "Week" } };
    render(<ChartWidget event={event} label="Wait times" />);

    const tip = chart().tooltip(2);
    expect(tip.querySelector("p")?.textContent).toBe("Week 2");
    // MAD's 80.6 is the higher line at week 2, so it is listed first.
    expect(
      [...tip.querySelectorAll("li")].map((li) => li.lastChild?.textContent),
    ).toEqual(["MAD", "ROM"]);
  });

  it("splits a line into a panel per region, the other regions' lines in grey", () => {
    render(<ChartWidget event={regions()} label="Wait times" />);

    const panels = screen.getAllByTestId("facet-panel");
    expect(panels.map((p) => p.querySelector("p")?.textContent)).toEqual([
      "Central",
      "South",
    ]);
    const [central, redBull] = panels.map(lines);
    // South's store is context in Central's panel, and the other way.
    expect(central.map(([, w]) => w)).toEqual([1, 2, 2]);
    expect(redBull.map(([, w]) => w)).toEqual([1, 1, 2]);
    expect(central[0][0]).toBe(redBull[0][0]);
    expect(central[1][0]).not.toBe(central[0][0]);
    // One value axis for all, and one legend.
    expect(ticks(panels[0], "left")).toEqual(ticks(panels[1], "left"));
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(
      ["LIS", "PAR", "ROM"],
    );
    // Turned off in the legend, a line leaves every panel.
    fireEvent.click(screen.getByRole("button", { name: "PAR" }));
    expect(lines(panels[0])).toHaveLength(2);
    expect(lines(panels[1])).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "PAR" }));
    expect(screen.getByTestId("widget-chart")).toHaveAccessibleName(
      /In 2 panels, one per region: Central, South\.$/,
    );
    // The other regions' lines recede behind a panel's own.
    expect(chartIn(panels[0]).lines()[0].lineStyle.opacity).toBe(0.4);
  });

  it("zooms every panel together, from a drag across any one of them", () => {
    render(<ChartWidget event={regions(false, 12)} label="Wait times" />);

    chartIn(screen.getAllByTestId("facet-panel")[1]).drag(6, 11);

    expect(screen.getByText("Zoomed to week 6–11")).toBeVisible();
    for (const panel of screen.getAllByTestId("facet-panel")) {
      expect(ticks(panel, "bottom")[0]).toBe("6");
      expect(chartsIn(panel)).toHaveLength(1);
    }
  });

  it("names each panel's own lines at their ends, with no legend", () => {
    render(<ChartWidget event={regions(true)} label="Wait times" />);

    const names = screen
      .getAllByTestId("facet-panel")
      .map((p) =>
        [...p.querySelectorAll("g[aria-hidden] text")].map(
          (t) => t.textContent,
        ),
      );
    expect(names).toEqual([["LIS", "PAR"], ["ROM"]]);
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("fits a line's value axis to its data rather than to zero", () => {
    const { container } = render(
      <ChartWidget
        event={numbered("BIGINT", [
          ["1", 81.2],
          ["2", 99.7],
        ])}
        label="Wait times"
      />,
    );

    expect(ticks(container, "left")).toEqual(["80", "85", "90", "95", "100"]);
  });

  it("keeps a line that bottoms out on a step off the axis", () => {
    const { container } = render(
      <ChartWidget
        event={numbered("BIGINT", [
          ["1", 80],
          ["2", 100],
        ])}
        label="Wait times"
      />,
    );

    // 80 is the lowest value and falls on a step; the axis starts a step lower.
    expect(ticks(container, "left")).toEqual([
      "75",
      "80",
      "85",
      "90",
      "95",
      "100",
    ]);
  });

  it("says where a fitted value axis starts, and says nothing of one that starts at zero", () => {
    const fitted = render(
      <ChartWidget
        event={numbered("BIGINT", [
          ["1", 81.2],
          ["2", 99.7],
        ])}
        label="Wait times"
      />,
    );
    expect(fitted.getByText("axis starts at 80")).toBeInTheDocument();
    fitted.unmount();

    const zero = render(
      <ChartWidget
        event={numbered("BIGINT", [
          ["1", 5],
          ["2", 95],
        ])}
        label="Wait times"
      />,
    );
    expect(zero.queryByText(/axis starts at/i)).toBeNull();
  });

  it("puts where the axis starts beside its title", () => {
    const event = numbered("BIGINT", [
      ["1", 81.2],
      ["2", 99.7],
    ]);
    event.chart = { ...event.chart!, y_axis: { title: "Wait time (s)" } };
    render(<ChartWidget event={event} label="Wait times" />);

    expect(screen.getByText("Wait time (s)")).toBeInTheDocument();
    expect(screen.getByText("axis starts at 80")).toBeInTheDocument();
  });

  it("lifts a colour the file chose to 3:1 on the dark surface, and leaves one that already reads", () => {
    const event = numbered("BIGINT", [
      ["1", "ROM", 80.1],
      ["1", "MAD", 80.9],
      ["2", "ROM", 79.8],
      ["2", "MAD", 80.4],
    ]);
    event.rows!.columns.splice(1, 0, {
      name: "store",
      type: "VARCHAR",
      role: "dimension",
    });
    event.chart = {
      ...event.chart!,
      series: { field: "store", keys: ["MAD", "ROM"] },
      colors: {},
      // Navy is 1.7:1 on the dark surface; the orange reads there already.
      styles: { MAD: { color: "#1e3a8a" }, ROM: { color: "#ea580c" } },
    };
    document.documentElement.classList.add("dark");
    try {
      render(<ChartWidget event={event} label="Wait times" />);
      const [mad, rom] = chart()
        .lines()
        .map((line) => line.lineStyle.color as string);

      expect(mad).not.toBe("#1e3a8a");
      expect(contrast(mad, "#111827")).toBeGreaterThanOrEqual(3);
      expect(rom).toBe("#ea580c");
    } finally {
      document.documentElement.classList.remove("dark");
    }
  });

  it("draws a series in the colour its rows gave, in either theme", () => {
    const event = numbered("BIGINT", [
      ["1", "ROM", 80.1],
      ["1", "MAD", 80.9],
    ]);
    event.rows!.columns.splice(1, 0, {
      name: "store",
      type: "VARCHAR",
      role: "dimension",
    });
    event.rows!.data = [
      ["1", "ROM", 80.1],
      ["1", "MAD", 80.9],
      ["2", "ROM", 79.8],
      ["2", "MAD", 80.4],
    ];
    event.chart = {
      ...event.chart!,
      series: { field: "store", keys: ["MAD", "ROM"] },
      colors: { MAD: 0 },
      styles: { ROM: { color: "#3671c6" } },
    };
    render(<ChartWidget event={event} label="Wait times" />);

    const strokes = chart()
      .lines()
      .map((line) => line.lineStyle.color);
    expect(strokes).toEqual(["#2a78d6", "#3671c6"]);
  });

  it("marks a line only where the marker column is true", () => {
    const event = stores([
      ["1", "ROM", 80.1, false, null, "ROM"],
      ["2", "ROM", 99.3, true, 2.4, "ROM"],
      ["3", "ROM", 80.4, false, null, "ROM"],
      ["1", "MAD", 80.9, false, null, "MAD"],
      ["2", "MAD", 80.6, false, null, "MAD"],
      ["3", "MAD", 98.8, true, 3.1, "MAD"],
    ]);
    render(<ChartWidget event={event} label="Wait times" />);

    // One mark each, in its line's colour inside an ink ring, the deeper
    // discount larger.
    const marks = ["s0Marks", "s1Marks"].flatMap((id) =>
      (chart().series(id).data as FakeChart["option"][]).map((mark) => [
        mark.itemStyle.color,
        mark.symbolSize / 2,
      ]),
    );
    expect(marks).toEqual([
      ["#2a78d6", 6],
      ["#3671c6", 3],
    ]);
  });

  it("names each line at its end in place of a legend", () => {
    const event = stores([
      ["1", "ROM", 80.1, false, null, "ROM"],
      ["2", "ROM", 80.0, false, null, "ROM"],
      ["1", "MAD", 80.9, false, null, "MAD"],
      ["2", "MAD", 80.6, false, null, "MAD"],
    ]);
    render(<ChartWidget event={event} label="Wait times" />);

    const plot = screen.getByTestId("widget-chart");
    expect(plot.querySelectorAll("text")).not.toHaveLength(0);
    expect(
      [...plot.querySelectorAll("g[aria-hidden] text")].map(
        (t) => t.textContent,
      ),
    ).toEqual(["MAD", "ROM"]);
    // The names say what the legend would.
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("names each line in its own colour, and picks a line out when its name is pointed at", () => {
    const event = stores([
      ["1", "ROM", 80.1, false, null, "ROM"],
      ["2", "ROM", 80.0, false, null, "ROM"],
      ["1", "MAD", 80.9, false, null, "MAD"],
      ["2", "MAD", 80.6, true, 2.4, "MAD"],
    ]);
    render(<ChartWidget event={event} label="Wait times" />);
    const names = [
      ...screen
        .getByTestId("widget-chart")
        .querySelectorAll("g[aria-hidden] text"),
    ];
    // MAD takes palette blue, ROM its own; each deepened only as text needs.
    expect(names.map((t) => [t.textContent, t.getAttribute("fill")])).toEqual([
      ["MAD", legible("#2a78d6", false)],
      ["ROM", legible("#3671c6", false)],
    ]);
    const faded = () =>
      chart()
        .lines()
        .filter((line) => line.lineStyle.opacity === 0.15)
        .map((line) => line.lineStyle.color);

    fireEvent.mouseEnter(names[1].parentElement!);
    expect(faded()).toEqual(["#2a78d6"]);
    // MAD's promotion fades with its line.
    expect(chart().series("s0Marks").data[0].itemStyle.opacity).toBe(0.15);

    fireEvent.mouseLeave(names[1].parentElement!.parentElement!);
    expect(faded()).toEqual([]);
  });

  it("draws a dotted series in round dots, and its legend key the same", () => {
    const event = stores([
      ["1", "ROM", 80.1, false, null, "ROM"],
      ["2", "ROM", 80.0, false, null, "ROM"],
      ["1", "MAD", 80.9, false, null, "MAD"],
      ["2", "MAD", 80.6, false, null, "MAD"],
    ]);
    event.chart = {
      ...event.chart!,
      styles: {
        ROM: { color: "#3671c6" },
        MAD: { color: "#3671c6", dash: "dotted" },
      },
      markers: [],
    };
    render(<ChartWidget event={event} label="Wait times" />);

    const dashes = chart()
      .lines()
      .map((line) => line.lineStyle.type);
    expect(dashes).toEqual([[0.1, 4], "solid"]);
    // Without end labels, the legend keys the dotted line as dotted.
    const keys = [...screen.getByRole("list").querySelectorAll("li")].map(
      (li) =>
        li.querySelector("line")?.getAttribute("stroke-dasharray") ?? null,
    );
    expect(keys).toEqual(["0 4", null]);
  });

  it("reads wait times on a clock, in clock steps", () => {
    const event = numbered("BIGINT", [
      ["1", 78.2],
      ["2", 101.9],
      ["3", 80.4],
    ]);
    event.chart!.y = [
      {
        field: "seconds",
        label: "Wait time",
        format: "duration",
        style: "clock",
        decimals: 3,
      },
    ];
    const { container } = render(
      <ChartWidget event={event} label="Wait times" />,
    );

    expect(ticks(container, "left")).toEqual([
      "1:10",
      "1:20",
      "1:30",
      "1:40",
      "1:50",
    ]);
  });

  it("ends a line's value axis where the file pins it, and titles both axes", () => {
    const event = numbered("BIGINT", [
      ["1", 78.2],
      ["2", 101.9],
      ["3", 80.4],
      ["4", 79.9],
      ["5", 80.1],
      ["6", 80.0],
    ]);
    event.chart = {
      ...event.chart!,
      x: { field: "week", kind: "number", title: "Week", tick_interval: 2 },
      y_axis: { title: "Wait time (s)", min: 75, max: 85 },
    };
    const { container } = render(
      <ChartWidget event={event} label="Wait times" />,
    );

    expect(ticks(container, "left")).toEqual([
      "75",
      "77.5",
      "80",
      "82.5",
      "85",
    ]);
    expect(xTicks(container)).toEqual(["2", "4", "6"]);
    expect(screen.getByText("Wait time (s)")).toBeInTheDocument();
    expect(screen.getByText("Week")).toBeInTheDocument();
    expect(screen.getByRole("figure")).toHaveAccessibleName(
      /A line chart of Wait time \(s\) by Week/,
    );
  });

  it("draws a few bars' value axis when the file pins it", () => {
    const event = numbered("VARCHAR", [
      ["South", 120],
      ["Central", 50],
    ]);
    event.chart = {
      ...event.chart!,
      type: "bar",
      x: { field: "week", kind: "category" },
      orientation: "horizontal",
      y_axis: { max: 100, tick_interval: 25 },
    };
    const { container } = render(<ChartWidget event={event} label="Points" />);

    // No value at each bar's tip; an axis from zero to the pinned 100.
    expect(xTicks(container)).toEqual(["0", "25", "50", "75", "100"]);
    expect(chart().bars()[0].label.show).toBe(false);
  });

  /** A selection over the week column, filtered to `values`. */
  function selected(values: string[] = []) {
    return {
      targets: {
        week: {
          parameter: "regions",
          label: "Regions",
          multiple: true,
          value: values,
        },
      },
      chosen: { week: new Set(values) },
      onPick: vi.fn(),
    };
  }

  function barred(rows: [string, number][]) {
    const event = numbered("VARCHAR", rows);
    event.chart = {
      ...event.chart!,
      type: "bar",
      x: { field: "week", kind: "category" },
      orientation: "horizontal",
    };
    return event;
  }

  it("hands over the bar clicked, and whether a Ctrl or Cmd key was held", async () => {
    const event = barred([
      ["Central", 120],
      ["East", 90],
    ]);
    const selection = selected(["Central"]);
    render(<ChartWidget event={event} label="Points" selection={selection} />);
    // A bar's band runs across the plot; a horizontal chart's by its height.
    await chart().click(0, 1);
    await chart().click(0, 0, { ctrlKey: true });

    expect(selection.onPick.mock.calls).toEqual([
      [[{ week: "East" }], false],
      [[{ week: "Central" }], true],
    ]);
    expect(
      screen.getByRole("figure", { name: /Central is selected\.$/ }),
    ).toBeInTheDocument();
    const [first, second] = chart().bars()[0].data;
    expect([first.itemStyle.opacity, second.itemStyle.opacity]).toEqual([
      1, 0.35,
    ]);
  });

  it("filters by a segment's series too, and fades the others", async () => {
    const event = barred([]);
    event.rows = {
      ...event.rows!,
      columns: [
        { name: "week", type: "VARCHAR", role: "dimension" },
        { name: "channel", type: "VARCHAR", role: "dimension" },
        { name: "points", type: "BIGINT", role: "measure" },
      ],
      data: [
        ["Central", "web", 10],
        ["Central", "shop", 20],
      ],
    };
    event.chart = {
      ...event.chart!,
      y: [{ field: "points", label: "Points" }],
      series: { field: "channel", keys: ["web", "shop"] },
      stack: true,
    };
    const selection = {
      ...selected(),
      targets: {
        ...selected().targets,
        channel: {
          parameter: null,
          label: "channel",
          multiple: true,
          value: ["shop"],
        },
      },
      chosen: { week: new Set<string>(), channel: new Set(["shop"]) },
      onAsk: vi.fn(),
    };
    render(<ChartWidget event={event} label="Points" selection={selection} />);

    // Each click takes its own segment's series, never the click before's.
    await chart().click(0, 0, {}, { dataIndex: 0, seriesId: "s0" });
    await chart().click(0, 0, {}, { dataIndex: 0, seriesId: "s1" });
    // A click beside the segments names no series.
    await chart().click();
    chart().askItem(0, 0, { seriesId: "s1" });

    expect(selection.onPick.mock.calls).toEqual([
      [[{ week: "Central", channel: "web" }], false],
      [[{ week: "Central", channel: "shop" }], false],
      [[{ week: "Central" }], false],
    ]);
    await waitFor(() =>
      expect(selection.onAsk).toHaveBeenCalledWith({
        week: "Central",
        channel: "shop",
      }),
    );
    expect(chart().bars()[0].data[0].itemStyle.opacity).toBe(0.35);
    expect(chart().bars()[1].data[0].itemStyle.opacity).toBe(1);
  });

  it("filters by a bar from the keyboard", () => {
    const selection = selected();
    render(
      <ChartWidget
        event={barred([
          ["Central", 120],
          ["East", 90],
        ])}
        label="Points"
        selection={selection}
      />,
    );
    const plot = screen.getByRole("application", { name: /arrow keys read/ });

    fireEvent.keyDown(plot, { key: "End" });
    fireEvent.keyDown(plot, { key: "Enter" });

    expect(selection.onPick).toHaveBeenLastCalledWith(
      [{ week: "East" }],
      false,
    );
  });

  it("draws a chart only once it is scrolled near", () => {
    let near: (entries: { isIntersecting: boolean }[]) => void = () => {};
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(callback: typeof near) {
          near = callback;
        }
        observe() {}
        disconnect() {}
      },
    );
    try {
      render(<ChartWidget event={weekly([])} label="Revenue by week" />);
      const figure = screen.getByTestId("widget-chart");
      expect(chartsIn(figure)).toHaveLength(0);

      act(() => near([{ isIntersecting: true }]));

      expect(chartsIn(figure)).toHaveLength(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("reads an integer axis without thousands separators", () => {
    const { container } = render(
      <ChartWidget
        event={numbered("INTEGER", [
          [2023, 5],
          [2024, 7],
          [2025, 6],
        ])}
        label="Orders by year"
      />,
    );

    expect(xTicks(container)).toContain("2024");
    expect(xTicks(container).join(" ")).not.toMatch(/2,0/);
  });

  it("says which periods the window holds only in part", () => {
    render(
      <ChartWidget
        event={weekly(["2026-08-17", "2026-11-09"])}
        label="Revenue by week"
      />,
    );

    expect(
      screen.getByRole("figure", {
        name: "Revenue by week. A line chart of Revenue by week. The window holds only part of Week of 17 Aug 2026 and Week of 9 Nov 2026.",
      }),
    ).toBeInTheDocument();
  });

  it("says nothing of periods when the window holds them all", () => {
    render(<ChartWidget event={weekly([])} label="Revenue by week" />);

    expect(
      screen.getByRole("figure", {
        name: "Revenue by week. A line chart of Revenue by week.",
      }),
    ).toBeInTheDocument();
  });

  it("hides a series from its legend entry, and isolates one", () => {
    const event = stores([
      ["1", "ROM", 80.1, false, null, "ROM"],
      ["2", "ROM", 80.0, false, null, "ROM"],
      ["1", "MAD", 80.9, false, null, "MAD"],
      ["2", "MAD", 80.6, false, null, "MAD"],
    ]);
    event.chart = { ...event.chart!, markers: [] };
    render(<ChartWidget event={event} label="Wait times" />);
    const entry = (name: string) => screen.getByRole("button", { name });
    const drawn = () =>
      chart()
        .lines()
        .map((line) => line.name);

    fireEvent.click(entry("MAD"));
    expect(drawn()).toEqual(["ROM"]);
    expect(entry("MAD")).toHaveAttribute("aria-pressed", "false");
    // What is hidden stays out of the tooltip too.
    expect(chart().tooltip(1).querySelectorAll("li")).toHaveLength(1);
    fireEvent.click(entry("MAD"));
    expect(drawn()).toEqual(["MAD", "ROM"]);

    fireEvent.click(entry("MAD"), { ctrlKey: true });
    expect(drawn()).toEqual(["MAD"]);
    // Asked for alone again, it brings the others back.
    fireEvent.doubleClick(entry("MAD"));
    expect(drawn()).toEqual(["MAD", "ROM"]);
  });

  it("puts a cell's markup in the tooltip as text", () => {
    const hostile = '<img src=x onerror="alert(1)">';
    const event = stores([
      ["1", "ROM", 80.1, true, 2.4, hostile],
      ["1", hostile, 80.9, true, 2.4, hostile],
    ]);
    event.chart = {
      ...event.chart!,
      series: { field: "store", keys: [hostile, "ROM"] },
      markers: [{ type: "point", when: "promo", label: "code" }],
    };
    render(<ChartWidget event={event} label="Wait times" />);

    const tip = chart().tooltip(1);

    expect(tip.querySelector("img")).toBeNull();
    expect(tip.textContent).toContain(hostile);
  });

  it("dashes the part of a line the window cuts, with a hollow point", () => {
    render(
      <ChartWidget event={weekly(["2026-11-09"])} label="Revenue by week" />,
    );

    expect(chart().series("s0Partial").lineStyle.type).toEqual([4, 4]);
    expect(chart().series("s0Cut").data).toEqual([["2026-11-09", 40]]);
    expect(chart().series("s0").data).toEqual([
      ["2026-08-17", 50],
      ["2026-08-24", 100],
      ["2026-11-09", null],
    ]);
    expect(chart().tooltip("2026-11-09").textContent).toContain("(partial)");
  });

  it("draws with the theme's tokens, which a canvas cannot read itself", () => {
    const css = readFileSync(resolve("src/styles/tokens.css"), "utf8");
    const block = (selector: string) =>
      css.slice(css.indexOf(selector), css.indexOf("}", css.indexOf(selector)));
    for (const [selector, theme] of [
      [":root {", THEMES.light],
      [".dark {", THEMES.dark],
    ] as const) {
      for (const [token, value] of [
        ["--bg-surface", theme.surface],
        ["--bg-elevated", theme.elevated],
        ["--text-primary", theme.textPrimary],
        ["--text-secondary", theme.textSecondary],
        ["--text-tertiary", theme.textTertiary],
        ["--border-subtle", theme.borderSubtle],
        ["--border-strong", theme.borderStrong],
        ["--status-success", theme.success],
        ["--status-failed", theme.failed],
      ]) {
        expect(block(selector)).toContain(`${token}: ${value};`);
      }
    }
  });
});

/** Thirty weeks of two stores; `only` leaves one, and `gaps` empties weeks. */
function pair(only?: string, gaps: number[] = []): RunWidget {
  const rows: Cell[][] = [];
  for (let week = 1; week <= 30; week++) {
    for (const store of ["MAD", "ROM"]) {
      if (only && store !== only) continue;
      const empty = store === "MAD" && gaps.includes(week);
      rows.push([String(week), store, empty ? null : 80 + week / 10]);
    }
  }
  const event = numbered("BIGINT", rows);
  event.rows!.columns = [
    { name: "week", type: "BIGINT", role: "dimension" },
    { name: "store", type: "VARCHAR", role: "dimension" },
    { name: "seconds", type: "DOUBLE", role: "measure" },
  ];
  event.chart = {
    ...event.chart!,
    series: { field: "store", keys: only ? [only] : ["MAD", "ROM"] },
    colors: { MAD: 0, ROM: 1 },
  };
  return event;
}

/** Bars over names too long for a narrow card. */
function channels(orientation: "vertical" | "horizontal"): RunWidget {
  const event = numbered("VARCHAR", [
    ["Enterprise direct sales", "900000"],
    ["Web", "40000"],
    ["Government and public sector", "4000"],
  ]);
  event.chart = {
    ...event.chart!,
    type: "bar",
    x: { field: "week", kind: "category" },
    orientation,
  };
  return event;
}

describe("ChartWidget's edges", () => {
  it("draws a dot for a value with nothing either side of it", () => {
    const gaps = [1, 2, 3, 5, 6, 7, 29];
    render(<ChartWidget event={pair(undefined, gaps)} label="Wait times" />);

    const lone = chart()
      .option.series.filter((s: { id: string }) => s.id.endsWith("Lone"))
      .flatMap((s: { data: number[][] }) => s.data);
    // Week 4, between two gaps, and week 30, after one.
    expect(lone.map(([week]: number[]) => week)).toEqual([4, 30]);
  });

  it("thins a line to the pixels it has, and draws every point while the keys read it", () => {
    render(<ChartWidget event={pair()} label="Wait times" />);
    const sampling = () =>
      chart()
        .lines()
        .map((line) => line.sampling);
    expect(sampling()).toEqual(["lttb", "lttb"]);

    const plot = screen.getByRole("application", { name: /arrow keys read/ });
    fireEvent.keyDown(plot, { key: "ArrowRight" });
    expect(sampling()).toEqual([false, false]);
    fireEvent.blur(plot);
    expect(sampling()).toEqual(["lttb", "lttb"]);
  });

  it("stills the tooltip once for a drag, however far it goes", () => {
    render(<ChartWidget event={pair()} label="Wait times" />);
    const set = vi.spyOn(chart(), "setOption");

    chart().pointer("mousedown", 2);
    for (const at of [5, 6, 7, 8]) chart().pointer("mousemove", at);
    chart().pointer("mouseup", 8);

    const stilled = set.mock.calls.flatMap(
      ([option]) => option.tooltip?.showContent ?? [],
    );
    expect(stilled).toEqual([false, true]);
  });

  it("keeps the legend when a refresh leaves only the series turned off", async () => {
    const { rerender } = render(
      <ChartWidget event={pair()} label="Wait times" />,
    );
    await userEvent.click(screen.getByRole("button", { name: "ROM" }));

    rerender(<ChartWidget event={pair("ROM")} label="Wait times" />);

    expect(chart().lines()).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "ROM" }));
    expect(chart().lines()).toHaveLength(1);
  });

  it("keeps the focus on the zoom controls as they come and go", async () => {
    const user = userEvent.setup();
    render(<ChartWidget event={pair()} label="Wait times" />);
    const button = (name: string) => screen.getByRole("button", { name });
    const zoom = screen.getByRole("group", { name: "Zoom Wait times" });

    await user.click(button("Zoom in"));
    expect(zoom).toHaveTextContent("Zoomed to week");
    await user.click(button("Reset zoom"));
    expect(button("Zoom in")).toHaveFocus();

    await user.click(button("Zoom in"));
    await user.click(button("Zoom out"));
    expect(button("Zoom in")).toHaveFocus();

    // At an end, a button is off and still holds the focus.
    await user.click(button("Zoom in"));
    for (let i = 0; i < 6; i++) await user.click(button("Later"));
    expect(button("Later")).toHaveAttribute("aria-disabled", "true");
    expect(button("Later")).toHaveFocus();
  });

  it("cuts the names at the ends of lines short in a narrow card", () => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(private report: ResizeObserverCallback) {}
        observe() {
          const entry = { contentRect: { width: 200 } };
          this.report([entry as ResizeObserverEntry], this);
        }
        unobserve() {}
        disconnect() {}
      },
    );
    const event = regions(true);
    event.chart!.facet = null;
    for (const row of event.rows!.data) row[4] = `${row[4]} city centre store`;

    const { container } = render(
      <ChartWidget event={event} label="Wait times" />,
    );

    // 40% of the card, less the leader: the plot keeps the rest.
    expect(chart().option.grid.right).toBeLessThanOrEqual(12 + 80);
    const name = container.querySelector("text")!;
    expect(name.textContent).toMatch(/…$/);
    expect(name.closest("g")!.querySelector("title")!.textContent).toMatch(
      /city centre store$/,
    );
    vi.unstubAllGlobals();
  });

  it.each(["vertical", "horizontal"] as const)(
    "keeps every label of %s bars on a narrow canvas",
    (orientation) => {
      render(<ChartWidget event={channels(orientation)} label="Revenue" />);

      const svg = svgOf(chart().option, 240, 224);

      for (const text of svg.querySelectorAll("text")) {
        const at = /translate\(([-\d.]+)/.exec(
          text.getAttribute("transform") ?? "",
        );
        const x = Number(at?.[1] ?? text.getAttribute("x") ?? 0);
        const width = (text.textContent ?? "").length * 6;
        const anchor = text.getAttribute("text-anchor");
        const left =
          anchor === "middle"
            ? x - width / 2
            : anchor === "end"
              ? x - width
              : x;
        // A pixel's grace for rounding.
        expect(left, text.textContent!).toBeGreaterThanOrEqual(-1);
        expect(left + width, text.textContent!).toBeLessThanOrEqual(241);
      }
    },
  );
});
