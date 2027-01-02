import { describe, expect, it, vi } from "vitest";
import { http } from "msw";
import userEvent from "@testing-library/user-event";
import { chartIn } from "@tests/charts";
import { server } from "@tests/mock/server";
import {
  configure,
  createWrapper,
  render,
  renderWithProviders,
  screen,
  waitFor,
  within,
} from "@tests/utils";
import {
  parseDashboardSearch,
  runDrills,
  withDrill,
} from "@/features/dashboards/params";
import { WidgetCard } from "@/features/dashboards/widgets/WidgetCard";
import type { WidgetContext } from "@/features/dashboards/widgets/WidgetChrome";
import type {
  Cell,
  ChartSpec,
  DashboardRunRequest,
  RunColumn,
  RunDrill,
  RunWidget,
  WidgetSpec,
} from "@/types/dashboard";

configure({ asyncUtilTimeout: 3000 });

const column = (
  name: string,
  role: RunColumn["role"] = "dimension",
): RunColumn => ({ name, type: "VARCHAR", role });

const CITY = { name: "city", label: "City" };
const CHANNEL = { name: "channel", label: "Channel" };

function answer(
  chart: Partial<ChartSpec> & Pick<ChartSpec, "type">,
  x: string,
  data: Cell[][],
  drill: Partial<RunDrill> = {},
): RunWidget {
  return {
    type: "widget",
    id: "w",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: {
      columns: [column(x), column("v", "measure")],
      data,
      truncated: false,
      query_id: "q",
    },
    chart: {
      x: { field: x, kind: "category" },
      y: [{ field: "v", label: "Value" }],
      series: null,
      stack: false,
      orientation: null,
      colors: {},
      limits: { rows: 100, series: 8 },
      ...chart,
    },
    drill: {
      kind: "category",
      column: x,
      dimensions: [x],
      grain: null,
      trail: [],
      next: CITY,
      by: [CHANNEL],
      ...drill,
    },
  };
}

const bars = (drill?: Partial<RunDrill>) =>
  answer(
    { type: "bar" },
    "country",
    [
      ["NL", 2],
      ["DE", 1],
    ],
    drill,
  );

const months = () =>
  answer(
    { type: "line", x: { field: "month", kind: "time", grain: "month" } },
    "month",
    [
      ["2026-01-01", 2],
      ["2026-02-01", 1],
    ],
    {
      kind: "time",
      grain: "month",
      dimensions: [],
      next: { name: "day", label: "Day" },
      by: [],
    },
  );

const BAR: WidgetSpec = {
  id: "w",
  type: "bar",
  title: "Sales",
  query: { model: "sales", dimensions: ["country"] },
  drill_down: ["city"],
};
const LINE: WidgetSpec = {
  id: "w",
  type: "line",
  title: "Sales",
  query: { model: "sales", grain: "month" },
};

function card(
  spec: WidgetSpec,
  event: RunWidget,
  steps: Record<string, { value: Cell }[]> = {},
) {
  const context: WidgetContext = {
    ws: "acme",
    dashboard: "d",
    parameters: {},
    pick: vi.fn(),
    drill: { steps: steps as never, set: vi.fn() },
  };
  render(
    <WidgetCard
      spec={spec}
      slot={{ event, pending: false }}
      context={context}
    />,
    { wrapper: createWrapper().wrapper },
  );
  return {
    pick: context.pick as ReturnType<typeof vi.fn>,
    set: context.drill!.set as ReturnType<typeof vi.fn>,
  };
}

const chart = async () => chartIn(await screen.findByRole("figure"));
const items = () => screen.getAllByRole("menuitem").map((i) => i.textContent);

describe("drilling a widget", { timeout: 15_000 }, () => {
  it("still filters on a click, and drills from the right-click menu", async () => {
    const user = userEvent.setup();
    const { pick, set } = card(BAR, bars());
    const plot = await chart();

    plot.pointer("click", 0, 0);
    expect(pick).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();

    plot.askItem(0);
    expect(await screen.findByRole("menu")).toHaveTextContent("NL");
    expect(items()).toEqual([
      "Filter by country",
      "Drill down to City",
      "Drill by",
      "Copy value",
    ]);
    await user.click(
      screen.getByRole("menuitem", { name: "Drill down to City" }),
    );
    expect(set).toHaveBeenCalledWith("w", [{ value: "NL" }]);
  });

  it("drills by a dimension the viewer picks", async () => {
    const user = userEvent.setup();
    const { set } = card(BAR, bars());

    (await chart()).askItem(1);
    // A submenu opens on hover, which jsdom cannot place, so by keyboard.
    (await screen.findByRole("menuitem", { name: "Drill by" })).focus();
    await user.keyboard("{ArrowRight}");
    await screen.findByRole("menuitem", { name: "Channel" });
    await user.keyboard("{Enter}");

    expect(set).toHaveBeenCalledWith("w", [{ value: "DE", by: "channel" }]);
  });

  it("drills on a click where the file says so, after the steps taken", async () => {
    const { pick, set } = card(
      { ...BAR, interactions: { click: "drill" } },
      bars(),
      { w: [{ value: "EU" }] },
    );

    (await chart()).pointer("click", 0, 0);

    expect(set).toHaveBeenCalledWith("w", [{ value: "EU" }, { value: "NL" }]);
    expect(pick).not.toHaveBeenCalled();
  });

  it("asks on a click over time, where there is nothing to filter by", async () => {
    const user = userEvent.setup();
    const { set } = card(LINE, months());

    (await chart()).pointer("click", 1, 0);
    expect(await screen.findByRole("menu")).toHaveTextContent("Feb 2026");
    expect(items()).toEqual(["Drill down to Day", "Copy value"]);
    await user.click(
      screen.getByRole("menuitem", { name: "Drill down to Day" }),
    );

    expect(set).toHaveBeenCalledWith("w", [{ value: "2026-02-01" }]);
  });

  it("opens the menu from the keyboard", async () => {
    const user = userEvent.setup();
    card(BAR, bars());
    await chart();

    screen.getByRole("application", { name: /arrow keys/ }).focus();
    await user.keyboard("{ArrowRight}{Shift>}{F10}{/Shift}");

    expect(await screen.findByRole("menu")).toHaveTextContent("NL");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("makes every click ask, for a screen with no right button", async () => {
    const user = userEvent.setup();
    const { pick } = card(BAR, bars());
    const plot = await chart();
    const ask = screen.getByRole("button", {
      name: "Choose what a click does on Sales",
    });

    await user.click(ask);
    expect(ask).toHaveAttribute("aria-pressed", "true");
    plot.pointer("click", 0, 0);

    expect(await screen.findByRole("menu")).toBeInTheDocument();
    expect(pick).not.toHaveBeenCalled();
  });

  it("shows the steps taken and goes back to any of them", async () => {
    const user = userEvent.setup();
    const { set } = card(
      BAR,
      bars({
        trail: [
          { name: "region", label: "Region", value: "EU" },
          { name: "land", label: "Land", value: null },
        ],
      }),
      { w: [{ value: "EU" }, { value: null }] },
    );
    const trail = await screen.findByRole("navigation", {
      name: "Drilled into Sales",
    });

    expect(trail).toHaveTextContent("All›EU›(none)");
    await user.click(within(trail).getByRole("button", { name: "EU" }));
    expect(set).toHaveBeenCalledWith("w", [{ value: "EU" }]);
    await user.click(within(trail).getByRole("button", { name: "All" }));
    expect(set).toHaveBeenLastCalledWith("w", []);
  });

  it("keeps the way back on a widget that could not be answered", async () => {
    const user = userEvent.setup();
    const { set } = card(
      BAR,
      {
        type: "widget",
        id: "w",
        state: "error",
        error: "There is nothing below 'city' to drill into.",
        scope: { window: null, compare_window: null, applied: [], skipped: [] },
      },
      { w: [{ value: "NL" }] },
    );

    await user.click(screen.getByRole("button", { name: "All" }));

    expect(set).toHaveBeenCalledWith("w", []);
  });

  it("opens the menu from a table value that filters nothing", async () => {
    const user = userEvent.setup();
    card(
      {
        ...BAR,
        type: "table",
        interactions: { click: "none" },
      },
      { ...bars(), chart: { ...bars().chart!, type: "table" } },
    );

    const value = await screen.findByRole("button", { name: "NL" });
    await user.click(value);
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    await user.pointer({ keys: "[MouseRight]", target: value });

    expect(await screen.findByRole("menu")).toBeInTheDocument();
    expect(items()).toEqual(["Drill down to City", "Drill by", "Copy value"]);
  });
});

describe("a drill in the address", { timeout: 15_000 }, () => {
  it("is read back as the steps that wrote it", () => {
    const steps = [{ value: "NL" }, { value: null, by: "channel" }];
    const search = withDrill({}, "by_country", steps);

    expect(search).toEqual({
      "d.by_country": ["NL", "", null, "channel"],
    });
    expect(runDrills(parseDashboardSearch(search))).toEqual({
      by_country: steps,
    });
    expect(withDrill(search, "by_country", [])).toEqual({});
    expect(
      parseDashboardSearch({
        "d.a": ["NL"],
        "d.b": ["NL", 2],
        "d.c": [{}, ""],
        "d.Not an id": ["NL", ""],
      }),
    ).toEqual({});
  });

  it("is sent with the run, for that widget", async () => {
    const runs: DashboardRunRequest[] = [];
    server.use(
      http.post(
        "/api/workspaces/:ws/dashboards/:name/run",
        async ({ request }) => {
          runs.push((await request.clone().json()) as DashboardRunRequest);
        },
      ),
    );
    renderWithProviders({
      initialRoute:
        '/acme-analytics/dashboards/sales-overview?d.by_country=["NL",""]',
    });

    await waitFor(() => expect(runs).toHaveLength(1));

    expect(runs[0].view).toEqual({
      by_country: { drill: [{ value: "NL" }] },
    });
  });
});
