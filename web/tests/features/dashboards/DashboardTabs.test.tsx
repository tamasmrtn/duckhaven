import { beforeEach, describe, expect, it } from "vitest";
import { http, HttpResponse } from "msw";
import userEvent from "@testing-library/user-event";
import { server } from "@tests/mock/server";
import {
  configure,
  renderWithProviders,
  screen,
  waitFor,
  within,
} from "@tests/utils";
import { DASHBOARDS } from "@/mock/fixtures/dashboards";
import type {
  DashboardRunRequest,
  RowSpec,
  WidgetSpec,
} from "@/types/dashboard";

const ROUTE = "/acme-analytics/dashboards/sales-overview";

configure({ asyncUtilTimeout: 3000 });

const sales = DASHBOARDS.find((d) => d.name === "sales-overview")!;
const byId = new Map(
  sales.spec.rows!.flatMap((r) => r.widgets).map((w) => [w.id, w]),
);
const row = (...ids: string[]): RowSpec => ({
  widgets: ids.map((id) => byId.get(id) as WidgetSpec),
});

/** Sales overview laid out in two tabs, and every run it asks for. */
function tabbed() {
  const runs: DashboardRunRequest[] = [];
  server.use(
    http.get("/api/workspaces/:ws/dashboards/sales-overview", () =>
      HttpResponse.json({
        ...sales,
        spec: {
          ...sales.spec,
          rows: undefined,
          tabs: [
            {
              id: "figures",
              title: "Figures",
              rows: [row("revenue", "orders")],
            },
            {
              id: "detail",
              title: "Detail",
              rows: [row("by_country", "notes")],
            },
          ],
        },
      }),
    ),
    // Returning nothing hands the request to the mock that answers it.
    http.post(
      "/api/workspaces/:ws/dashboards/:name/run",
      async ({ request }) => {
        runs.push((await request.clone().json()) as DashboardRunRequest);
      },
    ),
  );
  return runs;
}

const answered = () => screen.findByText(/answered in/);
const widget = (name: string) => screen.queryByRole("region", { name });
const openTab = (name: string) => screen.getByRole("tab", { name });
const asked = (runs: DashboardRunRequest[]) =>
  runs.map((r) => [r.widgets, r.list_parameters]);

describe("a dashboard with tabs", () => {
  beforeEach(() => {
    window.location.hash = "";
  });

  it("runs the open tab's widgets, and another's when it is opened", async () => {
    const runs = tabbed();
    const user = userEvent.setup();
    const { router } = renderWithProviders({ initialRoute: ROUTE });
    await answered();

    expect(openTab("Figures")).toHaveAttribute("aria-selected", "true");
    expect(widget("Revenue")).toBeInTheDocument();
    expect(widget("Revenue by country")).not.toBeInTheDocument();
    expect(asked(runs)).toEqual([[["revenue", "orders"], true]]);

    await user.click(openTab("Detail"));
    await waitFor(() => expect(runs).toHaveLength(2));
    await answered();

    expect(router.state.location.search).toMatchObject({ tab: "detail" });
    expect(widget("Revenue by country")).toBeInTheDocument();
    // Text widgets have nothing to run, and the filters are listed already.
    expect(asked(runs)[1]).toEqual([["by_country"], false]);

    await user.click(openTab("Figures"));

    expect(
      within(widget("Revenue")!).getByTestId("kpi-value"),
    ).toHaveTextContent("$48.2K");
    expect(runs).toHaveLength(2);
  });

  it("opens the tab the address names, else the first", async () => {
    const runs = tabbed();
    renderWithProviders({ initialRoute: `${ROUTE}?tab=detail` });
    await answered();

    expect(openTab("Detail")).toHaveAttribute("aria-selected", "true");
    expect(asked(runs)).toEqual([[["by_country"], true]]);
  });

  it("opens the tab holding the widget a link points at", async () => {
    tabbed();
    window.location.hash = "#widget-by_country";
    renderWithProviders({ initialRoute: ROUTE });
    await answered();

    expect(openTab("Detail")).toHaveAttribute("aria-selected", "true");
  });

  it("runs again only what is on screen, and the rest when it is seen", async () => {
    const runs = tabbed();
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await answered();
    await user.click(openTab("Detail"));
    await waitFor(() => expect(runs).toHaveLength(2));
    await answered();

    await user.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(runs).toHaveLength(3));
    await answered();
    expect(asked(runs)[2]).toEqual([["by_country"], true]);

    await user.click(openTab("Figures"));
    await waitFor(() => expect(runs).toHaveLength(4));
    expect(asked(runs)[3]).toEqual([["revenue", "orders"], false]);
  });

  it("moves between tabs with arrows without running one until Enter", async () => {
    const runs = tabbed();
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await answered();

    openTab("Figures").focus();
    await user.keyboard("{ArrowRight}");

    expect(openTab("Detail")).toHaveFocus();
    expect(openTab("Figures")).toHaveAttribute("aria-selected", "true");
    expect(runs).toHaveLength(1);

    await user.keyboard("{Enter}");
    await waitFor(() => expect(runs).toHaveLength(2));
  });
});
