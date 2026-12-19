import {
  cloneElement,
  createElement,
  type ReactElement,
  type ReactNode,
} from "react";
import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@tests/utils";
import { contrast, legible } from "@/components/charts/chartColors";
import { ChartWidget } from "@/features/dashboards/widgets/ChartWidget";
import type { Cell, RunWidget } from "@/types/dashboard";

type Props = Record<string, unknown>;
type Handler = (state: { activeTooltipIndex?: string }) => void;

/** Each line chart's latest props, by its title, and the latest tooltip's. */
const drawn = vi.hoisted(() => ({
  charts: new Map<string, Record<string, unknown>>(),
  tooltip: null as Record<string, unknown> | null,
}));

// jsdom lays nothing out, so a responsive chart never learns its size and
// draws no axis. Give it one. Nor does a pointer ever land on a point, so a
// test drags by calling a chart's own handlers with the points a drag would
// reach, and reads a tooltip by drawing its content.
vi.mock("recharts", async (importOriginal) => {
  const recharts = await importOriginal<typeof import("recharts")>();
  return {
    ...recharts,
    ResponsiveContainer: ({ children }: { children: ReactElement }) =>
      cloneElement(children as ReactElement<Record<string, unknown>>, {
        width: 400,
        height: 224,
      }),
    LineChart: (props: Record<string, unknown>) => {
      drawn.charts.set(String(props.title), props);
      return createElement(recharts.LineChart, props);
    },
    Tooltip: (props: Record<string, unknown>) => {
      drawn.tooltip = props;
      return createElement(recharts.Tooltip, props);
    },
  };
});

/** Drags across a chart from one point to another, by their index in view. */
function drag(title: string, from: number, to: number) {
  const on = (name: string, at?: number) =>
    act(() =>
      (drawn.charts.get(title)![name] as Handler)({
        activeTooltipIndex: at === undefined ? undefined : String(at),
      }),
    );
  on("onMouseDown", from);
  on("onMouseMove", to);
  on("onMouseUp");
}

/** The tooltip as it shows over a chart's point, by its index in view. */
function tooltipAt(title: string, index: number) {
  const datum = (drawn.charts.get(title)!.data as Props[])[index];
  const content = drawn.tooltip!.content as (p: Props) => ReactNode;
  return render(<>{content({ active: true, payload: [{ payload: datum }] })}</>)
    .container;
}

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

  it("zooms to the weeks dragged across, and back", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80 + i,
    ]);
    const { container } = render(
      <ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />,
    );
    expect(xTicks(container)[0]).toBe("2");
    const chart = () => drawn.charts.get("Wait times")!;

    // A drag in flight shades the weeks it would zoom to.
    act(() => (chart().onMouseDown as Handler)({ activeTooltipIndex: "4" }));
    act(() => (chart().onMouseMove as Handler)({ activeTooltipIndex: "11" }));
    expect(container.querySelectorAll(".recharts-reference-area")).toHaveLength(
      1,
    );
    // The tooltip stands aside, so it does not cover the stretch.
    expect(tooltipAt("Wait times", 6).textContent).toBe("");
    act(() => (chart().onMouseUp as Handler)({}));

    expect(screen.getByText("Zoomed to week 5–12")).toBeVisible();
    expect(container.querySelector(".recharts-reference-area")).toBeNull();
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

    // A second drag zooms further, counting from the weeks in view.
    drag("Wait times", 0, 3);
    expect(screen.getByText("Zoomed to week 5–8")).toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "Reset zoom" }));
    expect(screen.queryByText(/Zoomed to/)).toBeNull();
    expect(xTicks(container)[0]).toBe("2");

    // A double-click shows it all too.
    drag("Wait times", 2, 9);
    fireEvent.doubleClick(screen.getByTestId("widget-chart"));
    expect(screen.queryByText(/Zoomed to/)).toBeNull();
  });

  it("takes a click, or a drag across fewer than three weeks, as no zoom", () => {
    const weeks = Array.from({ length: 12 }, (_, i): Cell[] => [
      String(i + 1),
      80,
    ]);
    render(<ChartWidget event={numbered("BIGINT", weeks)} label="Wait times" />);

    drag("Wait times", 3, 3);
    drag("Wait times", 3, 4);
    expect(screen.queryByText(/Zoomed to/)).toBeNull();
  });

  it("does not zoom a line of 10 points or fewer", () => {
    const ten = Array.from({ length: 10 }, (_, i): Cell[] => [String(i), 80]);
    render(<ChartWidget event={numbered("BIGINT", ten)} label="Wait times" />);
    expect(drawn.charts.get("Wait times")!.onMouseDown).toBeUndefined();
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

    const tip = tooltipAt("Wait times", 1);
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
    // The other regions' lines recede behind a panel's own.
    expect(
      panels[0]
        .querySelector("path.recharts-line-curve")
        ?.getAttribute("stroke-opacity"),
    ).toBe("0.4");
  });

  it("zooms every panel together, from a drag across any one of them", () => {
    render(<ChartWidget event={regions(false, 12)} label="Wait times" />);

    drag("Wait times, South", 5, 10);

    expect(screen.getByText("Zoomed to week 6–11")).toBeVisible();
    for (const panel of screen.getAllByTestId("facet-panel")) {
      expect(ticks(panel, "bottom")[0]).toBe("6");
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
      const { container } = render(
        <ChartWidget event={event} label="Wait times" />,
      );
      const [mad, rom] = [
        ...container.querySelectorAll("path.recharts-line-curve"),
      ].map((path) => path.getAttribute("stroke")!);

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

    // One mark each, in its line's colour inside an ink ring, the deeper
    // discount larger.
    const marks = [...container.querySelectorAll("circle")].map((c) => [
      c.getAttribute("fill"),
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

  it("names each line in its own colour, and picks a line out when its name is pointed at", () => {
    const event = stores([
      ["1", "ROM", 80.1, false, null, "ROM"],
      ["2", "ROM", 80.0, false, null, "ROM"],
      ["1", "MAD", 80.9, false, null, "MAD"],
      ["2", "MAD", 80.6, true, 2.4, "MAD"],
    ]);
    const { container } = render(
      <ChartWidget event={event} label="Wait times" />,
    );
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
      [...container.querySelectorAll("g.recharts-line")]
        .filter((g) => g.classList.contains("opacity-15"))
        .map((g) => g.querySelector("path")?.getAttribute("stroke"));

    fireEvent.mouseEnter(names[1].parentElement!);
    expect(faded()).toEqual(["#2a78d6"]);
    // MAD's promotion fades with its line.
    expect(container.querySelector("circle")?.parentElement).toHaveClass(
      "opacity-15",
    );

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
      screen.getByRole("figure", { name: /Central is selected\.$/ }),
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
      screen.getByRole("figure", {
        name: /Central and East are selected\.$/,
      }),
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
});
