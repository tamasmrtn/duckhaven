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

/** An SQL line over a number axis: a lap, or a year. */
function numbered(type: string, data: Cell[][]): RunWidget {
  return {
    type: "widget",
    id: "laps",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: {
      columns: [
        { name: "lap", type, role: "dimension" },
        { name: "seconds", type: "DOUBLE", role: "measure" },
      ],
      data,
      truncated: false,
      query_id: "",
    },
    chart: {
      type: "line",
      x: { field: "lap", kind: "number" },
      y: [{ field: "seconds", label: "seconds" }],
      series: null,
      stack: false,
      orientation: null,
      colors: {},
      limits: { rows: 5000, series: 8 },
    },
  };
}

/** Two drivers over laps, one pit stop each, each named at the end of its line. */
function racing(data: Cell[][]): RunWidget {
  const event = numbered("BIGINT", data);
  event.rows!.columns = [
    { name: "lap", type: "BIGINT", role: "dimension" },
    { name: "driver", type: "VARCHAR", role: "dimension" },
    { name: "seconds", type: "DOUBLE", role: "measure" },
    { name: "pit", type: "BOOLEAN", role: null },
    { name: "stop", type: "DOUBLE", role: null },
    { name: "acronym", type: "VARCHAR", role: null },
  ];
  event.chart = {
    ...event.chart!,
    series: { field: "driver", keys: ["PER", "VER"] },
    colors: { PER: 0 },
    styles: { VER: { color: "#3671c6" } },
    markers: [
      { type: "point", when: "pit", label: "Pit stop", size: "stop" },
      { type: "end", label: "acronym" },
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

/** Three drivers over three laps, a panel per team. */
function teams(acronyms = false): RunWidget {
  const rows: Cell[][] = [];
  for (const [driver, team, base] of [
    ["LEC", "Ferrari", 81],
    ["SAI", "Ferrari", 82],
    ["VER", "Red Bull", 80],
  ] as const) {
    for (const lap of [1, 2, 3]) {
      rows.push([String(lap), driver, base + lap / 10, team, driver]);
    }
  }
  const event = numbered("BIGINT", rows);
  event.rows!.columns = [
    { name: "lap", type: "BIGINT", role: "dimension" },
    { name: "driver", type: "VARCHAR", role: "dimension" },
    { name: "seconds", type: "DOUBLE", role: "measure" },
    { name: "team", type: "VARCHAR", role: null },
    { name: "acronym", type: "VARCHAR", role: null },
  ];
  event.chart = {
    ...event.chart!,
    series: { field: "driver", keys: ["LEC", "SAI", "VER"] },
    colors: { LEC: 0, SAI: 1, VER: 2 },
    markers: acronyms ? [{ type: "end", label: "acronym" }] : [],
    facet: { field: "team", per_row: 2, keys: ["Ferrari", "Red Bull"] },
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
    // Wide integers arrive as text, which would put lap 10 before lap 9.
    const { container } = render(
      <ChartWidget
        event={numbered("BIGINT", [
          ["9", 81.2],
          ["10", 80.9],
          ["2", 82.4],
        ])}
        label="Lap times"
      />,
    );

    // A tick a lap, smallest first, with lap 10 after lap 9.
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
    const laps = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80 + i,
    ]);
    const { container } = render(
      <ChartWidget event={numbered("BIGINT", laps)} label="Lap times" />,
    );
    const [from] = screen.getAllByRole("slider");
    expect(from).toHaveAccessibleName("Zoom lap, 1 to 12");
    expect(xTicks(container)[0]).toBe("2");

    for (let i = 0; i < 4; i++) fireEvent.keyDown(from, { key: "ArrowRight" });

    expect(screen.getAllByRole("slider")[0]).toHaveAccessibleName(
      "Zoom lap, 5 to 12",
    );
    expect(xTicks(container)[0]).toBe("5");
    // The value axis fits the laps in view, 84 to 91 seconds.
    expect(ticks(container, "left")).toEqual(["84", "86", "88", "90", "92"]);
  });

  it("offers no zoom where the axis is not a number, or the line is short", () => {
    render(<ChartWidget event={weekly([])} label="Revenue" />);
    expect(screen.queryByRole("slider")).toBeNull();
    const ten = Array.from({ length: 10 }, (_, i): Cell[] => [String(i), 80]);
    render(<ChartWidget event={numbered("BIGINT", ten)} label="Lap times" />);
    expect(screen.queryByRole("slider")).toBeNull();
  });

  it("splits a line into a panel per team, the other teams' lines in grey", () => {
    render(<ChartWidget event={teams()} label="Lap times" />);

    const panels = screen.getAllByTestId("facet-panel");
    expect(panels.map((p) => p.querySelector("p")?.textContent)).toEqual([
      "Ferrari",
      "Red Bull",
    ]);
    const [ferrari, redBull] = panels.map(lines);
    // Red Bull's driver is context in Ferrari's panel, and the other way.
    expect(ferrari.map(([, w]) => w)).toEqual(["1", "2", "2"]);
    expect(redBull.map(([, w]) => w)).toEqual(["1", "1", "2"]);
    expect(ferrari[0][0]).toBe(redBull[0][0]);
    expect(ferrari[1][0]).not.toBe(ferrari[0][0]);
    // One value axis for all, and one legend.
    expect(ticks(panels[0], "left")).toEqual(ticks(panels[1], "left"));
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(
      ["LEC", "SAI", "VER"],
    );
    expect(screen.getByTestId("widget-chart")).toHaveAccessibleName(
      /In 2 panels, one per team: Ferrari, Red Bull\.$/,
    );
    // Panels draw a shared axis, so none zooms alone.
    expect(screen.queryByRole("slider")).toBeNull();
  });

  it("names each panel's own lines at their ends, with no legend", () => {
    render(<ChartWidget event={teams(true)} label="Lap times" />);

    const names = screen
      .getAllByTestId("facet-panel")
      .map((p) =>
        [...p.querySelectorAll("g[aria-hidden] text")].map(
          (t) => t.textContent,
        ),
      );
    expect(names).toEqual([["LEC", "SAI"], ["VER"]]);
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("fits a line's value axis to its data rather than to zero", () => {
    const { container } = render(
      <ChartWidget
        event={numbered("BIGINT", [
          ["1", 81.2],
          ["2", 99.7],
        ])}
        label="Lap times"
      />,
    );

    expect(ticks(container, "left")).toEqual(["80", "85", "90", "95", "100"]);
  });

  it("draws a series in the colour its rows gave, in either theme", () => {
    const event = numbered("BIGINT", [
      ["1", "VER", 80.1],
      ["1", "PER", 80.9],
    ]);
    event.rows!.columns.splice(1, 0, {
      name: "driver",
      type: "VARCHAR",
      role: "dimension",
    });
    event.rows!.data = [
      ["1", "VER", 80.1],
      ["1", "PER", 80.9],
      ["2", "VER", 79.8],
      ["2", "PER", 80.4],
    ];
    event.chart = {
      ...event.chart!,
      series: { field: "driver", keys: ["PER", "VER"] },
      colors: { PER: 0 },
      styles: { VER: { color: "#3671c6" } },
    };
    const { container } = render(
      <ChartWidget event={event} label="Lap times" />,
    );

    const strokes = [
      ...container.querySelectorAll("path.recharts-line-curve"),
    ].map((path) => path.getAttribute("stroke"));
    expect(strokes).toEqual(["#2a78d6", "#3671c6"]);
  });

  it("marks a line only where the marker column is true", () => {
    const event = racing([
      ["1", "VER", 80.1, false, null, "VER"],
      ["2", "VER", 99.3, true, 2.4, "VER"],
      ["3", "VER", 80.4, false, null, "VER"],
      ["1", "PER", 80.9, false, null, "PER"],
      ["2", "PER", 80.6, false, null, "PER"],
      ["3", "PER", 98.8, true, 3.1, "PER"],
    ]);
    const { container } = render(
      <ChartWidget event={event} label="Lap times" />,
    );

    // One mark each, ink ringed in its line's colour, the slower stop larger.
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
    const event = racing([
      ["1", "VER", 80.1, false, null, "VER"],
      ["2", "VER", 80.0, false, null, "VER"],
      ["1", "PER", 80.9, false, null, "PER"],
      ["2", "PER", 80.6, false, null, "PER"],
    ]);
    render(<ChartWidget event={event} label="Lap times" />);

    const plot = screen.getByTestId("widget-chart");
    expect(plot.querySelectorAll("text")).not.toHaveLength(0);
    expect(
      [...plot.querySelectorAll("g[aria-hidden] text")].map(
        (t) => t.textContent,
      ),
    ).toEqual(["PER", "VER"]);
    // The names say what the legend would.
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("draws a dotted series in round dots, and its legend key the same", () => {
    const event = racing([
      ["1", "VER", 80.1, false, null, "VER"],
      ["2", "VER", 80.0, false, null, "VER"],
      ["1", "PER", 80.9, false, null, "PER"],
      ["2", "PER", 80.6, false, null, "PER"],
    ]);
    event.chart = {
      ...event.chart!,
      styles: {
        VER: { color: "#3671c6" },
        PER: { color: "#3671c6", dash: "dotted" },
      },
      markers: [],
    };
    const { container } = render(
      <ChartWidget event={event} label="Lap times" />,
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

  it("reads lap times on a clock, in clock steps", () => {
    const event = numbered("BIGINT", [
      ["1", 78.2],
      ["2", 101.9],
      ["3", 80.4],
    ]);
    event.chart!.y = [
      {
        field: "seconds",
        label: "Lap time",
        format: "duration",
        style: "clock",
        decimals: 3,
      },
    ];
    const { container } = render(
      <ChartWidget event={event} label="Lap times" />,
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
      x: { field: "lap", kind: "number", title: "Lap", tick_interval: 2 },
      y_axis: { title: "Lap time (s)", min: 75, max: 85 },
    };
    const { container } = render(
      <ChartWidget event={event} label="Lap times" />,
    );

    expect(ticks(container, "left")).toEqual([
      "75",
      "77.5",
      "80",
      "82.5",
      "85",
    ]);
    expect(xTicks(container)).toEqual(["2", "4", "6"]);
    expect(screen.getByText("Lap time (s)")).toBeInTheDocument();
    expect(screen.getByText("Lap")).toBeInTheDocument();
    expect(screen.getByRole("img")).toHaveAccessibleName(
      /A line chart of Lap time \(s\) by Lap/,
    );
  });

  it("draws a few bars' value axis when the file pins it", () => {
    const event = numbered("VARCHAR", [
      ["Red Bull", 120],
      ["Ferrari", 50],
    ]);
    event.chart = {
      ...event.chart!,
      type: "bar",
      x: { field: "lap", kind: "category" },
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
      ["Ferrari", 120],
      ["McLaren", 90],
      ["Williams", 40],
    ]);
    event.chart = {
      ...event.chart!,
      type: "bar",
      x: { field: "lap", kind: "category" },
      orientation: "horizontal",
    };
    const onSelect = vi.fn();
    const draw = (value: unknown) =>
      render(
        <ChartWidget
          event={event}
          label="Points"
          selection={{ label: "Teams", value, multiple: true, onSelect }}
        />,
      );
    const bands = (container: HTMLElement) =>
      container.querySelectorAll(".recharts-bar-background-rectangle");

    const one = draw(["Ferrari"]);
    expect(
      screen.getByRole("img", { name: /Ferrari is selected\.$/ }),
    ).toBeInTheDocument();
    fireEvent.click(bands(one.container)[1], { ctrlKey: true });
    expect(onSelect).toHaveBeenLastCalledWith(["Ferrari", "McLaren"]);
    fireEvent.click(bands(one.container)[1], { metaKey: true });
    expect(onSelect).toHaveBeenLastCalledWith(["Ferrari", "McLaren"]);
    // A plain click picks that bar alone; on the only one chosen, it clears.
    fireEvent.click(bands(one.container)[1]);
    expect(onSelect).toHaveBeenLastCalledWith(["McLaren"]);
    fireEvent.click(bands(one.container)[0]);
    expect(onSelect).toHaveBeenLastCalledWith(null);
    one.unmount();

    const two = draw(["Ferrari", "McLaren"]);
    expect(
      screen.getByRole("img", { name: /Ferrari and McLaren are selected\.$/ }),
    ).toBeInTheDocument();
    fireEvent.click(bands(two.container)[0], { ctrlKey: true });
    expect(onSelect).toHaveBeenLastCalledWith(["McLaren"]);
    two.unmount();

    // Taking out the last one chooses every value again.
    const last = draw(["Williams"]);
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
