import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { http } from "msw";
import userEvent from "@testing-library/user-event";
import { chartIn, svgOf } from "@tests/charts";
import { server } from "@tests/mock/server";
import {
  configure,
  fireEvent,
  render,
  renderWithProviders,
  screen,
  waitFor,
  within,
} from "@tests/utils";
import { periodDates, type Selection } from "@/features/dashboards/crossFilter";
import { parseDashboardSearch } from "@/features/dashboards/params";
import { ChartWidget } from "@/features/dashboards/widgets/ChartWidget";
import { PivotWidget } from "@/features/dashboards/widgets/PivotWidget";
import { ShapeWidget } from "@/features/dashboards/widgets/ShapeWidget";
import { TableWidget } from "@/features/dashboards/widgets/TableWidget";
import type {
  Cell,
  ChartSpec,
  DashboardRunRequest,
  RunColumn,
  RunWidget,
} from "@/types/dashboard";

configure({ asyncUtilTimeout: 3000 });

// jsdom has no PointerEvent, without which a drag loses where it is.
beforeEach(() => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(Element.prototype, "setPointerCapture").mockImplementation(() => {});
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const RUN_URL = "/api/workspaces/:ws/dashboards/:name/run";

function selected(...columns: string[]): Selection & {
  onPick: ReturnType<typeof vi.fn>;
} {
  return {
    targets: Object.fromEntries(
      columns.map((c) => [
        c,
        {
          parameter: null,
          model: "sales",
          dimension: c,
          label: c,
          multiple: true,
          value: null,
        },
      ]),
    ),
    chosen: {},
    onPick: vi.fn(),
  };
}

const column = (
  name: string,
  role: RunColumn["role"] = "dimension",
): RunColumn => ({ name, type: "VARCHAR", role });

function event(
  chart: Partial<ChartSpec> & Pick<ChartSpec, "type">,
  columns: RunColumn[],
  data: Cell[][],
): RunWidget {
  return {
    type: "widget",
    id: "w",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: { columns, data, truncated: false, query_id: "q" },
    chart: {
      x: null,
      y: [{ field: "v", label: "Value" }],
      series: null,
      stack: false,
      orientation: null,
      colors: {},
      limits: { rows: 100, series: 8 },
      ...chart,
    },
  };
}

/** Drags over the plot of a chart whose Select button is on. */
function drag(from: [number, number], to: [number, number]) {
  const layer = screen.getByTestId("brush-layer");
  const at = ([clientX, clientY]: [number, number]) => ({ clientX, clientY });
  fireEvent.pointerDown(layer, at(from));
  fireEvent.pointerMove(layer, at(to));
  fireEvent.pointerUp(layer, at(to));
}

const select = () => screen.getByRole("button", { name: "Select by dragging" });

describe("filtering by any mark", { timeout: 15_000 }, () => {
  it("filters the other widgets of a model by a series, and runs only those", async () => {
    const runs: DashboardRunRequest[] = [];
    server.use(
      http.post(RUN_URL, async ({ request }) => {
        runs.push((await request.clone().json()) as DashboardRunRequest);
      }),
    );
    const user = userEvent.setup();
    renderWithProviders({
      initialRoute: "/acme-analytics/dashboards/sales-overview",
    });
    await screen.findByText(/answered in/);
    const region = (name: string) =>
      screen.getByRole("region", { name }) as HTMLElement;
    await within(region("Revenue by month")).findByRole("figure");

    // Retail is the first series; no parameter filters on channel.
    const trend = chartIn(region("Revenue by month"));
    await trend.click(0, 0, {}, { dataIndex: 0, seriesId: "s0" });

    await waitFor(() => expect(runs).toHaveLength(2));
    expect(runs[1].filters).toEqual([
      { model: "sales", dimension: "channel", values: ["Retail"] },
    ]);
    // Neither the chart that draws channels nor the SQL table runs again.
    expect(runs[1].widgets).toEqual([
      "revenue",
      "orders",
      "refund_rate",
      "by_country",
    ]);
    expect(
      within(region("Latest orders")).getByTestId("widget-scope"),
    ).toHaveTextContent(
      "Not filtered by channel: this widget's SQL does not use it.",
    );
    // The note comes under the rows, so that a click which filters moves no mark.
    const orders = within(region("Latest orders"));
    expect(
      orders
        .getByRole("table")
        .compareDocumentPosition(orders.getByTestId("widget-scope")) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // The chart that draws channels shows the choice itself, and says nothing.
    expect(
      within(region("Revenue by month")).queryByTestId("widget-scope"),
    ).not.toBeInTheDocument();

    const chip = screen.getByRole("button", {
      name: "Remove the filter channel: Retail",
    });
    await user.click(chip);
    expect(
      screen.queryByRole("button", { name: /^Remove the filter/ }),
    ).not.toBeInTheDocument();
  });

  it("reads filters from the address", () => {
    expect(
      parseDashboardSearch({
        "x.sales.country": ["NL", "DE"],
        "x.sales.channel": "web",
        "x.sales": "no dimension",
        "x.sales.empty": [],
      }),
    ).toEqual({
      "x.sales.country": ["NL", "DE"],
      "x.sales.channel": "web",
    });
  });

  it("filters by a slice, and by a node or a flow of a sankey", () => {
    const pie = selected("country");
    const { unmount } = render(
      <ShapeWidget
        label="W"
        selection={pie}
        event={event(
          { type: "pie", x: { field: "country", kind: "category" } },
          [column("country"), column("v", "measure")],
          [
            ["NL", 2],
            ["DE", 1],
          ],
        )}
      />,
    );
    chartIn(screen.getByTestId("widget-chart")).clickItem(1, {
      seriesIndex: 0,
    });
    expect(pie.onPick).toHaveBeenLastCalledWith([{ country: "DE" }], false);
    unmount();

    const flows = selected("channel", "country");
    render(
      <ShapeWidget
        label="W"
        selection={flows}
        levels={["channel", "country"]}
        event={event(
          { type: "sankey", levels: ["source", "target"], layered: true },
          [
            column("depth", "measure"),
            column("source"),
            column("target"),
            column("v", "measure"),
          ],
          [[0, "web", "NL", 2]],
        )}
      />,
    );
    const sankey = chartIn(screen.getByTestId("widget-chart"));
    sankey.clickItem(0, { dataType: "edge" });
    expect(flows.onPick).toHaveBeenLastCalledWith(
      [{ channel: "web", country: "NL" }],
      false,
    );
    sankey.clickItem(1, {
      dataType: "node",
      event: { event: { ctrlKey: true } },
    });
    expect(flows.onPick).toHaveBeenLastCalledWith([{ country: "NL" }], true);
  });

  it("opens a part that holds others, and filters by one that holds none", () => {
    const selection = selected("country", "city");
    render(
      <ShapeWidget
        label="W"
        selection={selection}
        event={event(
          { type: "treemap", levels: ["country", "city"] },
          [column("country"), column("city"), column("v", "measure")],
          [
            ["NL", "Delft", 2],
            ["NL", "Breda", 1],
          ],
        )}
      />,
    );
    const figure = screen.getByTestId("widget-chart");

    // The first mark past the unseen root is NL, which opens.
    chartIn(figure).clickItem(1);
    expect(selection.onPick).not.toHaveBeenCalled();
    expect(screen.getByRole("navigation")).toHaveTextContent("NL");

    chartIn(figure).clickItem(1);
    expect(selection.onPick).toHaveBeenLastCalledWith(
      [{ country: "NL", city: "Delft" }],
      false,
    );
  });

  it("washes out the slices not filtered to", () => {
    const selection = {
      ...selected("country"),
      chosen: { country: new Set(["DE"]) },
    };
    render(
      <ShapeWidget
        label="W"
        selection={selection}
        event={event(
          { type: "pie", x: { field: "country", kind: "category" } },
          [column("country"), column("v", "measure")],
          [
            ["NL", 2],
            ["DE", 1],
          ],
        )}
      />,
    );
    const chart = chartIn(screen.getByTestId("widget-chart"));
    const [nl, de] = chart.option.series[0].data;
    expect(nl.itemStyle.color).toMatch(/^#[0-9a-f]{6}59$/i);
    expect(de.itemStyle.color).toMatch(/^#[0-9a-f]{6}$/i);
    expect(svgOf(chart.option).querySelectorAll("path").length).toBeGreaterThan(
      1,
    );
  });

  it("filters by a value in a table and a heading in a pivot", async () => {
    const user = userEvent.setup();
    const table = selected("store");
    const { unmount } = render(
      <TableWidget
        label="Stores"
        columns={[column("store"), column("sales", "measure")]}
        data={[["Rome", "9"]]}
        truncated={false}
        selection={table}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Rome" }));
    expect(table.onPick).toHaveBeenLastCalledWith([{ store: "Rome" }], false);
    expect(screen.queryByRole("button", { name: "9" })).not.toBeInTheDocument();
    unmount();

    const pivot = selected("store", "channel");
    render(
      <PivotWidget
        label="Stores"
        columns={[column("store"), column("channel"), column("v", "measure")]}
        grid={{
          rows: ["store"],
          across: ["channel"],
          values: ["v"],
          columns: [["web"]],
          lines: [{ keys: ["Rome"], cells: [["9"]], total: null }],
          totals: null,
        }}
        selection={pivot}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Rome" }));
    await user.click(screen.getByRole("button", { name: "web" }));
    expect(pivot.onPick.mock.calls).toEqual([
      [[{ store: "Rome" }], false],
      [[{ channel: "web" }], false],
    ]);
  });
});

describe("selecting by dragging", () => {
  it("filters by every category a drag covers", () => {
    const selection = selected("country");
    render(
      <ChartWidget
        label="W"
        selection={selection}
        event={event(
          {
            type: "bar",
            x: { field: "country", kind: "category" },
            orientation: "vertical",
          },
          [column("country"), column("v", "measure")],
          [
            ["NL", 3],
            ["DE", 2],
            ["FR", 1],
          ],
        )}
      />,
    );
    expect(screen.queryByTestId("brush-layer")).not.toBeInTheDocument();
    fireEvent.click(select());
    expect(select()).toHaveAttribute("aria-pressed", "true");

    // A pixel along the plot stands for the point at that index.
    drag([2, 0], [1, 10]);

    expect(selection.onPick).toHaveBeenLastCalledWith(
      [{ country: "DE" }, { country: "FR" }],
      false,
    );
  });

  it("filters the dashboard to the periods a drag covers", async () => {
    const user = userEvent.setup();
    const onPeriod = vi.fn();
    render(
      <ChartWidget
        label="W"
        onPeriod={onPeriod}
        event={event(
          {
            type: "line",
            x: { field: "week", kind: "time", grain: "week" },
            y: [{ field: "v", label: "Value" }],
          },
          [column("week", "time"), column("v", "measure")],
          [
            ["2026-10-05", 3],
            ["2026-10-12", 2],
            ["2026-10-19", 1],
          ],
        )}
      />,
    );
    fireEvent.click(select());
    drag([0, 0], [2, 0]);
    const offer = screen.getByRole("group", { name: "Selected period" });

    await user.click(
      within(offer).getByRole("button", { name: "Filter to this period" }),
    );

    expect(onPeriod).toHaveBeenLastCalledWith("2026-10-05..2026-10-25");
    expect(
      screen.queryByRole("group", { name: "Selected period" }),
    ).not.toBeInTheDocument();
  });

  it("selects the points of a scatter inside a rectangle", () => {
    const selection = selected("store");
    render(
      <ShapeWidget
        label="W"
        selection={selection}
        event={event(
          {
            type: "scatter",
            x: { field: "spend", kind: "number" },
            x_measure: { field: "spend", label: "Spend" },
            label: "store",
          },
          [column("store"), column("spend", "measure"), column("v", "measure")],
          [
            ["Rome", 1, 1],
            ["Oslo", 5, 5],
            ["Paris", 40, 40],
          ],
        )}
      />,
    );
    fireEvent.click(select());

    // The stand-in draws a value ten pixels from the corner per unit.
    drag([0, 0], [60, 60]);

    expect(selection.onPick).toHaveBeenLastCalledWith(
      [
        expect.objectContaining({ store: "Rome" }),
        expect.objectContaining({ store: "Oslo" }),
      ],
      false,
    );
  });

  it("ends a period on the last day of its last grain", () => {
    expect(periodDates("2026-02-01", "2026-02-01", "month")).toBe(
      "2026-02-01..2026-02-28",
    );
    expect(periodDates("2026-01-01", "2026-10-01", "quarter")).toBe(
      "2026-01-01..2026-12-31",
    );
    expect(periodDates("2025-01-01", "2026-01-01", "year")).toBe(
      "2025-01-01..2026-12-31",
    );
    expect(periodDates("2026-03-01T00:00:00", "2026-03-04", null)).toBe(
      "2026-03-01..2026-03-04",
    );
    expect(periodDates("web", "shop")).toBeNull();
  });
});
