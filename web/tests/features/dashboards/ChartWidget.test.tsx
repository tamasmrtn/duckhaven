import { cloneElement, type ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@tests/utils";
import { ChartWidget } from "@/features/dashboards/widgets/ChartWidget";
import type { Cell, RunWidget } from "@/types/dashboard";

// jsdom lays nothing out, so a responsive chart never learns its size and
// draws no axis. Give it one.
vi.mock("recharts", async (importOriginal) => {
  const recharts = await importOriginal<typeof import("recharts")>();
  return {
    ...recharts,
    ResponsiveContainer: ({ children }: { children: ReactElement }) =>
      cloneElement(children as ReactElement<Record<string, unknown>>, {
        width: 400,
        height: 224,
      }),
  };
});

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

function ticks(container: HTMLElement, side: "bottom" | "left"): string[] {
  return [
    // Recharts draws tick labels in a layer of their own, outside the axis.
    ...container.querySelectorAll(
      `text.recharts-cartesian-axis-tick-value[orientation="${side}"]`,
    ),
  ].map((tick) => tick.textContent ?? "");
}

const xTicks = (container: HTMLElement) => ticks(container, "bottom");

/** Three stores over three weeks, a panel per region. */
function regions(codes = false): RunWidget {
  const rows: Cell[][] = [];
  for (const [store, region, base] of [
    ["LIS", "Central", 81],
    ["PAR", "Central", 82],
    ["ROM", "South", 80],
  ] as const) {
    for (const week of [1, 2, 3]) {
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

/** Each line a panel draws: its stroke and width, context lines first. */
function lines(panel: HTMLElement): [string | null, string | null][] {
  return [...panel.querySelectorAll("path.recharts-line-curve")].map((p) => [
    p.getAttribute("stroke"),
    p.getAttribute("stroke-width"),
  ]);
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

  it("zooms a number axis with the brush under it, from the keyboard too", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80 + i,
    ]);
    const { container } = render(
      <ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />,
    );
    const [from] = screen.getAllByRole("slider");
    expect(from).toHaveAccessibleName("Zoom week, 1 to 12");
    expect(xTicks(container)[0]).toBe("2");

    for (let i = 0; i < 4; i++) fireEvent.keyDown(from, { key: "ArrowRight" });

    expect(screen.getAllByRole("slider")[0]).toHaveAccessibleName(
      "Zoom week, 5 to 12",
    );
    expect(xTicks(container)[0]).toBe("5");
    // The value axis fits the weeks in view, 84 to 91 seconds.
    expect(ticks(container, "left")).toEqual(["84", "86", "88", "90", "92"]);
  });

  it("offers no zoom where the axis is not a number, or the line is short", () => {
    render(<ChartWidget event={weekly([])} label="Revenue" />);
    expect(screen.queryByRole("slider")).toBeNull();
    const ten = Array.from({ length: 10 }, (_, i): Cell[] => [String(i), 80]);
    render(<ChartWidget event={numbered("BIGINT", ten)} label="Wait times" />);
    expect(screen.queryByRole("slider")).toBeNull();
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
    expect(central.map(([, w]) => w)).toEqual(["1", "2", "2"]);
    expect(redBull.map(([, w]) => w)).toEqual(["1", "1", "2"]);
    expect(central[0][0]).toBe(redBull[0][0]);
    expect(central[1][0]).not.toBe(central[0][0]);
    // One value axis for all, and one legend.
    expect(ticks(panels[0], "left")).toEqual(ticks(panels[1], "left"));
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(
      ["LIS", "PAR", "ROM"],
    );
    expect(screen.getByTestId("widget-chart")).toHaveAccessibleName(
      /In 2 panels, one per region: Central, South\.$/,
    );
    // Panels draw a shared axis, so none zooms alone.
    expect(screen.queryByRole("slider")).toBeNull();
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
    const { container } = render(
      <ChartWidget event={event} label="Wait times" />,
    );

    const strokes = [
      ...container.querySelectorAll("path.recharts-line-curve"),
    ].map((path) => path.getAttribute("stroke"));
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
    const { container } = render(
      <ChartWidget event={event} label="Wait times" />,
    );

    // One mark each, ink ringed in its line's colour, the deeper discount larger.
    const marks = [...container.querySelectorAll("circle")].map((c) => [
      c.getAttribute("stroke"),
      Number(c.getAttribute("r")),
    ]);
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
    const { container } = render(
      <ChartWidget event={event} label="Wait times" />,
    );

    const dashes = [
      ...container.querySelectorAll("path.recharts-line-curve"),
    ].map((path) => path.getAttribute("stroke-dasharray"));
    expect(dashes).toEqual(["0 4", null]);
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
    expect(screen.getByRole("img")).toHaveAccessibleName(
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
    expect(container.querySelector(".recharts-label-list")).toBeNull();
  });

  it("adds a bar to a list selection on a Ctrl or Cmd click", () => {
    const event = numbered("VARCHAR", [
      ["Central", 120],
      ["East", 90],
      ["West", 40],
    ]);
    event.chart = {
      ...event.chart!,
      type: "bar",
      x: { field: "week", kind: "category" },
      orientation: "horizontal",
    };
    const onSelect = vi.fn();
    const draw = (value: unknown) =>
      render(
        <ChartWidget
          event={event}
          label="Points"
          selection={{ label: "Regions", value, multiple: true, onSelect }}
        />,
      );
    const bands = (container: HTMLElement) =>
      container.querySelectorAll(".recharts-bar-background-rectangle");

    const one = draw(["Central"]);
    expect(
      screen.getByRole("img", { name: /Central is selected\.$/ }),
    ).toBeInTheDocument();
    fireEvent.click(bands(one.container)[1], { ctrlKey: true });
    expect(onSelect).toHaveBeenLastCalledWith(["Central", "East"]);
    fireEvent.click(bands(one.container)[1], { metaKey: true });
    expect(onSelect).toHaveBeenLastCalledWith(["Central", "East"]);
    // A plain click picks that bar alone; on the only one chosen, it clears.
    fireEvent.click(bands(one.container)[1]);
    expect(onSelect).toHaveBeenLastCalledWith(["East"]);
    fireEvent.click(bands(one.container)[0]);
    expect(onSelect).toHaveBeenLastCalledWith(null);
    one.unmount();

    const two = draw(["Central", "East"]);
    expect(
      screen.getByRole("img", { name: /Central and East are selected\.$/ }),
    ).toBeInTheDocument();
    fireEvent.click(bands(two.container)[0], { ctrlKey: true });
    expect(onSelect).toHaveBeenLastCalledWith(["East"]);
    two.unmount();

    // Taking out the last one chooses every value again.
    const last = draw(["West"]);
    fireEvent.click(bands(last.container)[2], { ctrlKey: true });
    expect(onSelect).toHaveBeenLastCalledWith(null);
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
      screen.getByRole("img", {
        name: "Revenue by week. A line chart of Revenue by week. The window holds only part of Week of 17 Aug 2026 and Week of 9 Nov 2026.",
      }),
    ).toBeInTheDocument();
  });

  it("says nothing of periods when the window holds them all", () => {
    render(<ChartWidget event={weekly([])} label="Revenue by week" />);

    expect(
      screen.getByRole("img", {
        name: "Revenue by week. A line chart of Revenue by week.",
      }),
    ).toBeInTheDocument();
  });
});
