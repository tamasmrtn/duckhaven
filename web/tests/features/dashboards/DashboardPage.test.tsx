import { describe, expect, it, vi } from "vitest";
import { delay, http, HttpResponse } from "msw";
import { renderHook } from "@testing-library/react";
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
import { validationError } from "@/mock/lib/errors";
import { usePruning } from "@/features/dashboards/DashboardPage";
import type { RunView } from "@/features/dashboards/useDashboardRun";
import type { ParameterSpec } from "@/types/dashboard";

const ROUTE = "/acme-analytics/dashboards";
const RUN_URL = "/api/workspaces/:ws/dashboards/:name/run";

// These tests render the whole app and wait for a run to stream in. The first
// render in the file, charts included, takes about 0.7s on a fast machine and
// over 1s under coverage, past find*'s default 1000ms window. Same headroom as
// CatalogPage.test.tsx.
configure({ asyncUtilTimeout: 3000 });

async function widget(title: string) {
  return (await screen.findByRole("region", { name: title })) as HTMLElement;
}

async function answered() {
  await screen.findByText(/answered in/);
}

/** What each assistant turn sent as its page. */
function recordTurns() {
  const pages: unknown[] = [];
  server.use(
    http.post(
      "/api/workspaces/:ws/assistant/conversations/:id/messages",
      async ({ request }) => {
        pages.push(
          ((await request.json()) as { page_context: unknown }).page_context,
        );
        return new HttpResponse(
          `data: ${JSON.stringify({ type: "done", message_id: "m", usage: { input: 1, output: 1 } })}\n\n`,
          { headers: { "Content-Type": "text/event-stream" } },
        );
      },
    ),
  );
  return pages;
}

async function send(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.type(screen.getByLabelText("Message"), text);
  await user.click(screen.getByRole("button", { name: "Send" }));
}

describe("DashboardPage", () => {
  it("shows each number with how it moved, coloured by whether that is good", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });
    await answered();

    const revenue = await widget("Revenue");
    expect(within(revenue).getByTestId("kpi-value")).toHaveTextContent(
      "$48.2K",
    );
    const up = within(revenue).getByTestId("kpi-delta");
    expect(up).toHaveTextContent("+12.5%");
    expect(up).toHaveTextContent("Up, good");
    expect(up).toHaveTextContent("vs 15 Sep – 14 Oct 2026");
    // The filter bar already says which period the number is for.
    expect(within(revenue).queryByText(/Last 30 days/)).toBeNull();

    // A refund rate that rose is bad news, and moved by points, not percent.
    const refunds = await widget("Refund rate");
    const worse = within(refunds).getByTestId("kpi-delta");
    expect(worse).toHaveTextContent("Up, bad");
    expect(worse).toHaveTextContent("+0.4 pts");
  });

  it("draws only the rows of a long table that are in view", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });
    await answered();

    const orders = await widget("Latest orders");
    const table = within(orders).getByRole("table");
    expect(table).toHaveAttribute("aria-rowcount", "241");
    expect(within(table).getAllByRole("row").length).toBeLessThan(40);
    expect(within(orders).getByText("240 rows")).toBeVisible();
  });

  it("gives the run's status a line of its own on a phone", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });
    const status = await screen.findByText(/answered in/);
    // Beside the header's three buttons at 360px it was squeezed to a word
    // per line; jsdom lays nothing out, so the classes that prevent it are
    // what is checked.
    expect(status.parentElement).toHaveClass("basis-full", "sm:basis-auto");
    expect(status.parentElement!.parentElement).toHaveClass("flex-wrap");
  });

  it("renders a text widget's markdown", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });

    expect(
      await screen.findByRole("link", { name: "the metric" }),
    ).toBeVisible();
  });

  it("names the filters' values in its title, a widget's title and a note", async () => {
    const [sales] = DASHBOARDS.filter((d) => d.name === "sales-overview");
    const rows = sales.spec.rows.map((row) => ({
      widgets: row.widgets.map((w) =>
        w.id === "notes"
          ? { ...w, markdown: "Orders from **$country**, not `$country`." }
          : w.id === "latest_orders"
            ? { ...w, title: "Latest orders, $period" }
            : w,
      ),
    }));
    server.use(
      http.get("/api/workspaces/:ws/dashboards/sales-overview", () =>
        HttpResponse.json({
          ...sales,
          spec: { ...sales.spec, title: "Sales in $country", rows },
        }),
      ),
    );
    renderWithProviders({
      initialRoute: `${ROUTE}/sales-overview?p.country=NL`,
    });
    await answered();

    expect(
      screen.getByRole("heading", { level: 1, name: "Sales in NL" }),
    ).toBeVisible();
    expect(document.title).toBe("Sales in NL · DuckHaven");
    await widget("Latest orders, Last 30 days: 15 Oct – 13 Nov 2026");
    expect(screen.getByText("NL", { selector: "strong" })).toBeVisible();
    expect(screen.getByText("$country", { selector: "code" })).toBeVisible();
  });

  it("says what each widget could not show, and why", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/finance-weekly` });
    await answered();

    expect(
      within(await widget("Gross margin")).getByText(
        "You don't have access to the data this widget reads.",
      ),
    ).toBeVisible();
    expect(
      within(await widget("Payouts")).getByText(/does not exist/),
    ).toBeVisible();
    expect(
      within(await widget("Refunds by reason")).getByText(
        /No rows for this window/,
      ),
    ).toBeVisible();
  });

  it("says that a dashboard is managed in git", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/finance-weekly` });

    expect(await screen.findByText(/Managed in git/)).toHaveTextContent(
      "acme/dashboards",
    );
  });

  it("says when widgets wait for compute to start, until they are answered", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/finance-weekly` });

    expect(await screen.findByText(/Compute is starting/)).toHaveTextContent(
      "1 widget waits for it.",
    );
    await answered();
    expect(screen.queryByText(/Compute is starting/)).not.toBeInTheDocument();
  });

  it("offers to edit a dashboard made in the app, and not one managed in git", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });

    expect(await screen.findByRole("link", { name: "Edit" })).toHaveAttribute(
      "href",
      `${ROUTE}/sales-overview/edit`,
    );
    // An owner hears about the draft waiting to be published.
    expect(
      await screen.findByText(/Unpublished changes wait in a draft/),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Review and publish them" }),
    ).toHaveAttribute("href", `${ROUTE}/sales-overview/edit`);
  });

  it("offers no editing of a dashboard managed in git", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/finance-weekly` });

    await screen.findByText(/Managed in git/);
    expect(
      screen.queryByRole("link", { name: "Edit" }),
    ).not.toBeInTheDocument();
  });

  it("marks a dashboard nobody has published as a draft", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/churn-review` });

    expect(await screen.findByText(/only writers can see it/)).toBeVisible();
  });

  it("says when a range in the address was moved inside the file's ends", async () => {
    const weeks = encodeURIComponent(JSON.stringify([0, 90]));
    renderWithProviders({
      initialRoute: `${ROUTE}/plan-review?p.weeks=${weeks}`,
    });

    expect(
      await screen.findByText(
        "Weeks runs from 1 to 52, so its ends became 1 and 52.",
      ),
    ).toBeVisible();
    // The slider shows the ends the run used, and the switch its default.
    expect(screen.getByText("1–52")).toBeInTheDocument();
    expect(
      screen.getByRole("checkbox", { name: "Include trials" }),
    ).not.toBeChecked();
  });

  it("keeps the last answers on screen while a refresh runs", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });
    await answered();

    await userEvent.click(screen.getByRole("button", { name: /refresh/i }));

    const revenue = await widget("Revenue");
    expect(within(revenue).getByText("Updating…")).toBeVisible();
    expect(within(revenue).getByTestId("kpi-value")).toHaveTextContent(
      "$48.2K",
    );
    await waitFor(() =>
      expect(within(revenue).queryByText("Updating…")).not.toBeInTheDocument(),
    );
  });

  it("shows why a run was refused", async () => {
    server.use(
      http.post(RUN_URL, () =>
        validationError(
          "invalid_parameters",
          "'someday' is not a time range.",
          422,
          {
            parameter: "period",
          },
        ),
      ),
    );
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "'someday' is not a time range.",
    );
  });

  it("leaves no widget waiting when a run fails, and tries again", async () => {
    server.use(
      http.post(
        RUN_URL,
        () => HttpResponse.json({ error: "internal" }, { status: 500 }),
        { once: true },
      ),
    );
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });

    const alert = await screen.findByRole("alert");
    const revenue = await widget("Revenue");
    expect(
      within(revenue).getByText("This widget was not answered."),
    ).toBeVisible();
    expect(screen.queryByTestId("widget-loading")).not.toBeInTheDocument();

    await user.click(within(alert).getByRole("button", { name: "Try again" }));

    await answered();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(within(revenue).getByTestId("kpi-value")).toHaveTextContent(
      "$48.2K",
    );
  });

  it("holds each widget's place at about the height of its answer", async () => {
    const [sales] = DASHBOARDS.filter((d) => d.name === "sales-overview");
    const rows = sales.spec.rows.map((row) => ({
      widgets: row.widgets.map((w) =>
        w.id === "revenue"
          ? {
              ...w,
              query: { model: "sales", compare: "previous_period" },
              target: 50000,
              sparkline: { grain: "day" },
            }
          : w,
      ),
    }));
    server.use(
      http.get("/api/workspaces/:ws/dashboards/sales-overview", () =>
        HttpResponse.json({ ...sales, spec: { ...sales.spec, rows } }),
      ),
      http.post(RUN_URL, async () => {
        await delay("infinite");
        return new HttpResponse();
      }),
    );
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });

    const height = async (title: string) =>
      within(await widget(title)).getByTestId("widget-loading").style.height;
    // A number alone; one with a comparison, target and history; and a table
    // at the height of its view.
    expect(await height("Orders")).toBe("40px");
    expect(await height("Revenue")).toBe("130px");
    expect(await height("Latest orders")).toBe("320px");
  });

  it("lists a filter's choices as the run sends them", async () => {
    const event = (body: object) => `data: ${JSON.stringify(body)}\n\n`;
    server.use(
      http.post(
        RUN_URL,
        () =>
          new HttpResponse(
            event({
              type: "start",
              run_id: "r",
              dashboard: {
                name: "sales-overview",
                version: 3,
                spec_hash: "h",
                draft: false,
                preview: null,
              },
              today: "2026-11-13",
              timezone: "UTC",
              parameters: [
                {
                  name: "country",
                  type: "dimension",
                  value: null,
                  window: null,
                },
              ],
              widgets: [],
            }) +
              event({
                type: "parameter",
                name: "country",
                state: "ok",
                options: [{ value: "NL" }, { value: "DE" }],
                bounds: null,
                truncated: false,
              }) +
              event({
                type: "done",
                elapsed_ms: 5,
                widgets: {},
                statements: 1,
                cache_hits: 0,
                batch: { used: true, batches: 1 },
              }),
            { headers: { "Content-Type": "text/event-stream" } },
          ),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });

    await user.click(await screen.findByRole("combobox", { name: "Country" }));
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
      "All",
      "NL",
      "DE",
    ]);
  });

  it("says when the stream ends before every widget is answered", async () => {
    server.use(
      http.post(
        RUN_URL,
        () =>
          new HttpResponse(
            'data: {"type":"start","run_id":"r","dashboard":{"name":"sales-overview","version":3,"spec_hash":"h","draft":false,"preview":null},"today":"2026-11-13","timezone":"UTC","parameters":[],"widgets":["revenue"]}\n\n',
            {
              headers: { "Content-Type": "text/event-stream" },
            },
          ),
      ),
    );
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /connection closed/,
    );
    expect(
      within(await widget("Revenue")).getByText(
        "This widget was not answered.",
      ),
    ).toBeVisible();
  });

  it("tells the assistant which dashboard is on screen, and its filters", async () => {
    const pages = recordTurns();
    const user = userEvent.setup();
    renderWithProviders({
      initialRoute: `${ROUTE}/sales-overview?p.country=NL&p.unknown=1&x.sales.channel=Web`,
    });
    await answered();
    await user.click(
      screen.getByRole("button", { name: "Toggle AI assistant" }),
    );
    await screen.findByText("There are 42 events in the events table.");
    await send(user, "why is revenue up?");

    // Only the file's own parameters: one it does not declare is left out.
    await waitFor(() =>
      expect(pages).toEqual([
        {
          page: "dashboard",
          name: "sales-overview",
          version: 3,
          params: { country: "NL" },
          filters: [{ model: "sales", dimension: "channel", values: ["Web"] }],
          widget: null,
        },
      ]),
    );
  });

  it("asks the assistant about one widget until the panel closes", async () => {
    const pages = recordTurns();
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview` });
    await answered();

    await user.click(
      within(await widget("Revenue")).getByRole("button", {
        name: "Actions for Revenue",
      }),
    );
    await user.click(
      screen.getByRole("menuitem", { name: "Ask about this widget" }),
    );
    const composer = await screen.findByLabelText("Message");
    expect(composer).toHaveValue("About “Revenue”: ");
    await screen.findByText("There are 42 events in the events table.");
    await send(user, "why?");
    await waitFor(() => expect(pages).toHaveLength(1));
    expect(pages[0]).toMatchObject({ widget: "revenue" });

    await user.click(screen.getByRole("button", { name: "Close assistant" }));
    await user.click(
      screen.getByRole("button", { name: "Toggle AI assistant" }),
    );
    await screen.findByText("There are 42 events in the events table.");
    await send(user, "and orders?");
    await waitFor(() => expect(pages).toHaveLength(2));
    expect(pages[1]).toMatchObject({ widget: null });
  });

  it("says when there is no such dashboard", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/nope` });

    expect(await screen.findByText("No dashboard called nope")).toBeVisible();
  });
});

describe("a list narrowed by another filter", () => {
  const PARAMS: Record<string, ParameterSpec> = {
    regions: { type: "dimension", model: "stores", dimension: "region" },
    store: { type: "dimension", model: "stores", dimension: "store" },
  };
  const view = (stores: string[], listed: string[]): RunView => ({
    running: true,
    start: {
      type: "start",
      run_id: "r",
      dashboard: {
        name: "stores",
        version: 1,
        spec_hash: "h",
        draft: false,
        preview: null,
      },
      today: "2026-11-28",
      timezone: "UTC",
      parameters: [
        { name: "regions", type: "dimension", value: "T2", window: null },
        { name: "store", type: "dimension", value: "ROM", window: null },
      ],
      widgets: [],
    },
    widgets: {},
    waiting: [],
    parameters: {
      store: {
        type: "parameter",
        name: "store",
        state: "ok",
        options: stores.map((value) => ({ value })),
        bounds: null,
        truncated: false,
      },
    },
    listed,
    done: null,
    error: null,
  });

  it("lets go of a value the run no longer offers, once it lists them", () => {
    const setSearch = vi.fn();
    const search = { "p.regions": "T2", "p.store": "ROM" };
    const { rerender } = renderHook(
      ({ run }) => usePruning(search, PARAMS, run, setSearch),
      // A new run has listed nothing yet; the last run's list says nothing of it.
      { initialProps: { run: view(["DUB"], []) } },
    );
    expect(setSearch).not.toHaveBeenCalled();

    rerender({ run: view(["DUB"], ["store"]) });
    expect(setSearch).toHaveBeenCalledExactlyOnceWith({ "p.regions": "T2" });
  });
});
