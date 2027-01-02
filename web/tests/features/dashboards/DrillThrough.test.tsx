import { beforeEach, describe, expect, it, vi } from "vitest";
import { http, HttpResponse } from "msw";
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
import { DASHBOARDS } from "@/mock/fixtures/dashboards";
import { filledUrl, recordsMark, waysFor } from "@/features/dashboards/through";
import { WidgetCard } from "@/features/dashboards/widgets/WidgetCard";
import type { WidgetContext } from "@/features/dashboards/widgets/WidgetChrome";
import type {
  Cell,
  ChartSpec,
  DashboardRunRequest,
  RunColumn,
  RunWidget,
  WidgetSpec,
} from "@/types/dashboard";

configure({ asyncUtilTimeout: 3000 });

const column = (
  name: string,
  role: RunColumn["role"] = "dimension",
): RunColumn => ({ name, type: "VARCHAR", role });

function answer(
  chart: Partial<ChartSpec> & Pick<ChartSpec, "type">,
  columns: RunColumn[],
  data: Cell[][],
  more: Partial<RunWidget> = {},
): RunWidget {
  return {
    type: "widget",
    id: "w",
    state: "ok",
    scope: { window: null, compare_window: null, applied: [], skipped: [] },
    rows: { columns, data, truncated: false, query_id: "q" },
    chart: {
      x: null,
      y: [],
      series: null,
      stack: false,
      orientation: null,
      colors: {},
      limits: { rows: 100, series: 8 },
      ...chart,
    },
    records: true,
    ...more,
  };
}

const bars = (more: Partial<RunWidget> = {}) =>
  answer(
    {
      type: "bar",
      x: { field: "country", kind: "category" },
      y: [{ field: "v", label: "Value" }],
    },
    [column("country"), column("v", "measure")],
    [
      ["NL", 2],
      ["DE", 1],
    ],
    more,
  );

const BAR: WidgetSpec = {
  id: "w",
  type: "bar",
  title: "Sales",
  query: { model: "sales", metrics: ["v"], dimensions: ["country"] },
  drill_through: {
    links: [
      {
        label: "Country page",
        dashboard: "finance-weekly",
        params: { place: "country" },
      },
      { label: "Help", url: "https://example.com/help" },
    ],
  },
};

const PARAMETERS = {
  period: {
    value: "last_30_days",
    window: { start: "2026-10-15", end: "2026-11-14", text: "" },
  },
};

describe("links and records of a mark", () => {
  it("fills an address only over https or inside DuckHaven", () => {
    expect(filledUrl("/acme/catalog?q={c}", { c: "a b/c" })).toBe(
      "/acme/catalog?q=a%20b%2Fc",
    );
    expect(filledUrl("https://example.com/{c}", { c: 3 })).toBe(
      "https://example.com/3",
    );
    expect(filledUrl("/a/{c}", {})).toBeNull();
    expect(filledUrl("/{c}", { c: null })).toBeNull();
    expect(filledUrl("javascript:{c}", { c: "x" })).toBeNull();
    expect(filledUrl("//evil.example/{c}", { c: "x" })).toBeNull();
    expect(filledUrl("/{c}", { c: "" })).toBe("/");
  });

  it("builds another dashboard's address from the mark and parameters", () => {
    const links = [
      {
        label: "Go",
        dashboard: "other",
        params: { day: "month", window: "$period", place: "country" },
      },
    ];
    expect(
      waysFor(
        links,
        { month: "2026-02-01", country: "NL" },
        PARAMETERS,
        "month",
      ),
    ).toEqual([
      {
        label: "Go",
        dashboard: "other",
        search: {
          "p.day": "2026-02-01..2026-02-28",
          "p.window": "2026-10-15..2026-11-13",
          "p.place": "NL",
        },
      },
    ]);
    // Without its column, the link cannot be followed from this mark.
    expect(waysFor(links, { month: "2026-02-01" }, {}, "month")).toEqual([]);
  });

  it("names records by the breakdown columns, and not for a summed rest", () => {
    const spec: WidgetSpec = {
      ...BAR,
      query: { model: "sales", metrics: ["v", "n"], dimensions: ["o.country"] },
    };
    const event = bars();
    expect(
      recordsMark(spec, event, { country: "NL" }, { country: "NL", v: 2 }),
    ).toEqual({ values: { country: "NL" } });
    expect(recordsMark(spec, event, {}, {})).toBeNull();
    expect(
      recordsMark(spec, { ...event, records: false }, { country: "NL" }, {}),
    ).toBeNull();
  });
});

function card(spec: WidgetSpec, event: RunWidget) {
  const context: WidgetContext = {
    ws: "acme",
    dashboard: "d",
    parameters: {},
    pick: vi.fn(),
    records: vi.fn(),
    follow: vi.fn(),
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
    records: context.records as ReturnType<typeof vi.fn>,
    follow: context.follow as ReturnType<typeof vi.fn>,
    pick: context.pick as ReturnType<typeof vi.fn>,
  };
}

const chart = async () => chartIn(await screen.findByRole("figure"));
const items = () => screen.getAllByRole("menuitem").map((i) => i.textContent);
const item = (name: string) => screen.getByRole("menuitem", { name });

describe("what is behind a widget", { timeout: 15_000 }, () => {
  it("offers records and links from a mark's menu", async () => {
    const user = userEvent.setup();
    const { records, follow, pick } = card(BAR, bars());
    const plot = await chart();

    plot.pointer("click", 0, 0);
    expect(pick).toHaveBeenCalledTimes(1);

    plot.askItem(0);
    await screen.findByRole("menu");
    expect(items()).toEqual([
      "Filter by country",
      "View records",
      "Country page",
      "Help",
      "Copy value",
    ]);
    await user.click(item("View records"));
    expect(records).toHaveBeenCalledWith("w", {
      mark: { values: { country: "NL" } },
      summary: "NL",
    });

    plot.askItem(1);
    await screen.findByRole("menu");
    await user.click(item("Country page"));
    expect(follow).toHaveBeenCalledWith({
      label: "Country page",
      dashboard: "finance-weekly",
      search: { "p.place": "DE" },
    });
  });

  it("offers the whole widget's records from its own menu", async () => {
    const user = userEvent.setup();
    const { records, follow } = card(BAR, bars());
    await chart();

    await user.click(screen.getByRole("button", { name: "Actions for Sales" }));
    await screen.findByRole("menu");
    expect(items()).not.toContain("Country page");
    await user.click(item("Help"));
    expect(follow).toHaveBeenCalledWith({
      label: "Help",
      href: "https://example.com/help",
    });

    await user.click(screen.getByRole("button", { name: "Actions for Sales" }));
    await user.click(
      await screen.findByRole("menuitem", { name: "View records" }),
    );
    expect(records).toHaveBeenCalledWith("w", {
      mark: { values: {} },
      summary: "",
    });
  });

  it("offers nothing where the server has no records and the file no links", async () => {
    card({ ...BAR, drill_through: null }, bars({ records: false }));
    (await chart()).askItem(0);
    await screen.findByRole("menu");
    expect(items()).toEqual(["Filter by country", "Copy value"]);
  });

  it("makes buttons of a table column that only a link reads", async () => {
    const user = userEvent.setup();
    const { follow } = card(
      {
        id: "w",
        type: "table",
        title: "Orders",
        drill_through: {
          links: [{ label: "Open order", url: "/acme/orders/{order_id}" }],
        },
      },
      answer(
        { type: "table" },
        [column("order_id"), column("note")],
        [["A/1", "x"]],
        { records: false },
      ),
    );

    const cell = await screen.findByRole("button", { name: "A/1" });
    expect(screen.queryByRole("button", { name: "x" })).not.toBeInTheDocument();
    await user.click(cell);
    await screen.findByRole("menu");
    await user.click(item("Open order"));
    expect(follow).toHaveBeenCalledWith({
      label: "Open order",
      href: "/acme/orders/A%2F1",
    });
  });
});

const ROUTE = "/acme-analytics/dashboards/sales-overview";
const sales = DASHBOARDS.find((d) => d.name === "sales-overview")!;

/** A one-bar dashboard, its runs, and what a records run answers. */
function page(records: (asked: DashboardRunRequest) => Partial<RunWidget>) {
  const runs: DashboardRunRequest[] = [];
  server.use(
    http.get("/api/workspaces/:ws/dashboards/sales-overview", () =>
      HttpResponse.json({
        ...sales,
        spec: {
          ...sales.spec,
          title: "Shop",
          parameters: {},
          rows: [{ widgets: [BAR] }],
        },
      }),
    ),
    http.post(
      "/api/workspaces/:ws/dashboards/sales-overview/run",
      async ({ request }) => {
        const body = (await request.json()) as DashboardRunRequest;
        runs.push(body);
        const event = body.view?.w?.records
          ? { ...bars(), chart: undefined, ...records(body) }
          : bars();
        const events = [
          {
            type: "start",
            run_id: "r",
            dashboard: {
              name: "sales-overview",
              version: 1,
              spec_hash: "h",
              draft: false,
              preview: null,
            },
            today: "2026-12-31",
            timezone: "UTC",
            parameters: [],
            widgets: ["w"],
          },
          event,
          {
            type: "done",
            elapsed_ms: 1,
            widgets: { ok: 1 },
            statements: 1,
            cache_hits: 0,
            batch: { used: false, batches: 0 },
          },
        ];
        return new HttpResponse(
          events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""),
          { headers: { "content-type": "text/event-stream" } },
        );
      },
    ),
  );
  return runs;
}

const orders = (asked: DashboardRunRequest): Partial<RunWidget> => ({
  rows: {
    columns: [column("order_id", null), column("country", null)],
    data: asked.view!.w.sort
      ? [["o-9", "NL"]]
      : [
          ["o-1", "NL"],
          ["o-2", "NL"],
        ],
    truncated: false,
    query_id: "q",
  },
  table: {
    matched: 250,
    total: 250,
    page: asked.view!.w.page ?? 1,
    page_size: 100,
    viewed: true,
    totals: null,
    stats: {},
  },
  sql: "SELECT * FROM sales.analytics.orders WHERE country = 'NL'",
});

describe("drill through on a page", { timeout: 20_000 }, () => {
  beforeEach(() => {
    window.location.hash = "";
  });

  it("pages and sorts a mark's records in a panel, by asking again", async () => {
    const runs = page(orders);
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });

    (await chart()).askItem(0);
    await user.click(
      await screen.findByRole("menuitem", { name: "View records" }),
    );

    const panel = await screen.findByRole("dialog", {
      name: "Records behind Sales",
    });
    expect(await within(panel).findByText("o-1")).toBeInTheDocument();
    expect(runs.at(-1)).toMatchObject({
      widgets: ["w"],
      list_parameters: false,
      view: { w: { records: { values: { country: "NL" } } } },
    });
    expect(
      within(panel).getByRole("button", { name: "Open in worksheet" }),
    ).toBeInTheDocument();

    await user.click(within(panel).getByRole("button", { name: /Next page/ }));
    await waitFor(() => expect(runs.at(-1)?.view?.w.page).toBe(2));

    await user.click(within(panel).getByRole("button", { name: /order_id/ }));
    expect(await within(panel).findByText("o-9")).toBeInTheDocument();
    expect(runs.at(-1)?.view?.w.sort).toEqual({
      column: "order_id",
      descending: false,
    });

    await user.click(within(panel).getByRole("button", { name: "Close" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    // Focus goes back to the widget the records came from.
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Actions for Sales" }),
      ).toHaveFocus(),
    );
  });

  it("opens them over a presented dashboard, which stays presented", async () => {
    page(orders);
    const user = userEvent.setup();
    const { router } = renderWithProviders({
      initialRoute: `${ROUTE}?present=true`,
    });

    (await chart()).askItem(0);
    await user.click(
      await screen.findByRole("menuitem", { name: "View records" }),
    );
    const panel = await screen.findByRole("dialog", {
      name: "Records behind Sales",
    });
    expect(await within(panel).findByText("o-1")).toBeInTheDocument();

    // Escape closes the panel only.
    await user.keyboard("{Escape}");
    await waitFor(() => expect(panel).not.toBeInTheDocument());
    expect(router.state.location.search).toMatchObject({ present: true });
  });

  it("says why records cannot be read", async () => {
    page(() => ({
      state: "no_access",
      rows: null,
      error: "You need SELECT on sales.analytics.orders.",
    }));
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });

    (await chart()).askItem(0);
    await user.click(
      await screen.findByRole("menuitem", { name: "View records" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "You need SELECT on sales.analytics.orders.",
    );
  });

  it("goes to another dashboard with the value, and back", async () => {
    page(orders);
    const user = userEvent.setup();
    const { router } = renderWithProviders({ initialRoute: ROUTE });

    (await chart()).askItem(0);
    await user.click(
      await screen.findByRole("menuitem", { name: "Country page" }),
    );

    await waitFor(() =>
      expect(router.state.location.pathname).toBe(
        "/acme-analytics/dashboards/finance-weekly",
      ),
    );
    expect(router.state.location.search).toMatchObject({ "p.place": "NL" });

    await user.click(
      await screen.findByRole("button", { name: "Back to Shop" }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe(ROUTE));
  });
});
