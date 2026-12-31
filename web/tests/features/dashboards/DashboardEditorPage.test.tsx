import { beforeEach, describe, expect, it, vi } from "vitest";
import { http, HttpResponse } from "msw";
import userEvent from "@testing-library/user-event";
import { chartIn } from "@tests/charts";
import { server } from "@tests/mock/server";
import {
  configure,
  fireEvent,
  renderWithProviders,
  screen,
  waitFor,
  within,
} from "@tests/utils";
import { toast } from "sonner";
import { DASHBOARDS, DRAFTS } from "@/mock/fixtures/dashboards";
import { CHAT_CHART } from "@/mock/fixtures/assistant";

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

// Monaco does not run in jsdom: a textarea stands in for the editor, and the
// YAML language is reported loaded.
vi.mock("@monaco-editor/react", () => ({
  Editor: ({
    value,
    onChange,
    options,
  }: {
    value: string;
    onChange: (v: string) => void;
    options?: { readOnly?: boolean };
  }) => (
    <textarea
      aria-label="Dashboard file"
      value={value}
      readOnly={options?.readOnly}
      onChange={(e) => onChange(e.target.value)}
    />
  ),
  default: () => null,
}));
vi.mock("@/features/dashboards/editor/yamlLoader", () => ({
  useDashboardYamlReady: () => true,
}));

// The file is checked once typing pauses, and the preview then runs.
configure({ asyncUtilTimeout: 4000 });

// Each edit waits out that pause (SETTLE_MS) before its preview runs, and a
// test that makes several edits spends seconds in those pauses alone. Under
// coverage on CI that passed vitest's 5s default.
const SLOW = { timeout: 15_000 };

const ROUTE = "/acme-analytics/dashboards";
const PATCH_URL = "/api/workspaces/:ws/dashboards/:name";
const PUBLISH_URL = "/api/workspaces/:ws/dashboards/:name/publish";

function file() {
  return screen.getByRole("textbox", { name: "Dashboard file" });
}

function value() {
  return (file() as HTMLTextAreaElement).value;
}

function type(text: string) {
  fireEvent.change(file(), { target: { value: text } });
}

/** The preview has run the file in the editor. */
async function previewed() {
  const preview = await screen.findByRole("region", { name: "Preview" });
  await within(preview).findByText(/answered in/);
  return preview;
}

function record(url: string, method: "patch" | "post") {
  const bodies: Record<string, unknown>[] = [];
  server.use(
    http[method](url, async ({ request }) => {
      bodies.push((await request.clone().json()) as Record<string, unknown>);
    }),
  );
  return bodies;
}

describe("DashboardEditorPage", SLOW, () => {
  beforeEach(() => vi.mocked(toast.success).mockClear());

  it("opens the draft beside a preview that runs it as you", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });

    await screen.findByRole("textbox", { name: "Dashboard file" });
    expect(value()).toContain("by country");
    expect(screen.getByText(/Editing the draft\./)).toBeVisible();
    const preview = await previewed();
    expect(within(preview).getByText("Preview, viewing as you")).toBeVisible();
    expect(
      await within(preview).findByRole("region", {
        name: "Revenue by country",
      }),
    ).toBeVisible();
    expect(await screen.findByText(/No problems/)).toBeVisible();
  });

  it("marks what is wrong with the file, and keeps the last preview", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    const preview = await previewed();

    type("version: 1\ntitle: [unclosed\n");

    const problems = await screen.findByRole("region", { name: "Problems" });
    expect(
      await within(problems).findByText("1 error, 0 warnings"),
    ).toBeVisible();
    expect(within(problems).getByText("Line 3")).toBeVisible();
    expect(
      await within(preview).findByText(/Showing the last file that loaded/),
    ).toBeVisible();
    expect(
      within(preview).getByRole("region", { name: "Revenue by country" }),
    ).toBeVisible();
  });

  it("holds Publish back while the file has errors, and says why", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await previewed();
    expect(screen.getByRole("button", { name: "Publish" })).toBeEnabled();

    type("version: 1\ntitle: [unclosed\n");

    expect(
      await screen.findByText("Unsaved changes. Fix the error to publish"),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Publish" })).toBeDisabled();
  });

  it("saves a draft against the version it was made from", async () => {
    const saves = record(PATCH_URL, "patch");
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    const save = screen.getByRole("button", { name: "Save draft" });
    expect(save).toBeDisabled();

    const edited = value().replace(
      "title: Sales overview",
      "title: Sales at a glance",
    );
    type(edited);
    expect(screen.getByText("Unsaved changes")).toBeVisible();
    await userEvent.click(save);

    await waitFor(() => expect(saves).toHaveLength(1));
    expect(saves[0]).toEqual({ source_text: edited, base_version: 3 });
    expect(
      await screen.findByText(/Draft saved just now from the app/),
    ).toBeVisible();
    expect(save).toBeDisabled();
  });

  it("offers to load a change saved meanwhile, or to save over it", async () => {
    const saves = record(PATCH_URL, "patch");
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    // Someone else saves the draft while this editor holds version 3.
    const sales = DASHBOARDS.find((d) => d.name === "sales-overview")!;
    sales.version = 4;
    sales.updated_via = "cli";
    DRAFTS["sales-overview"].spec = {
      ...DRAFTS["sales-overview"].spec,
      title: "Their title",
    };

    type(`${value()}# mine\n`);
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));

    const dialog = await screen.findByRole("dialog", {
      name: "The dashboard changed while you edited it",
    });
    expect(dialog).toHaveTextContent("from the CLI, and is at version 4");
    expect(dialog).toHaveTextContent("made against version 3");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Save mine over it" }),
    );

    await waitFor(() => expect(saves).toHaveLength(2));
    expect(saves[1]).toMatchObject({ base_version: 4 });
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith("Draft saved"),
    );
    expect(value()).toContain("# mine");
  });

  it("loads the other version, when that is the one to keep", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    DASHBOARDS.find((d) => d.name === "sales-overview")!.version = 4;
    DRAFTS["sales-overview"].spec = {
      ...DRAFTS["sales-overview"].spec,
      title: "Their title",
    };

    type(`${value()}# mine\n`);
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    await userEvent.click(
      await screen.findByRole("button", { name: "Load their version" }),
    );

    expect(value()).toContain("title: Their title");
    expect(value()).not.toContain("# mine");
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  });

  it("publishes with a note of what changed, and lists it among the revisions", async () => {
    const publishes = record(PUBLISH_URL, "post");
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });

    await userEvent.click(
      await screen.findByRole("button", { name: "Publish" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Publish dashboard",
    });
    await userEvent.type(
      within(dialog).getByLabelText("What changed (optional)"),
      "Describe the country filter",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Publish" }),
    );

    await waitFor(() => expect(publishes).toHaveLength(1));
    expect(publishes[0]).toEqual({
      base_version: 3,
      message: "Describe the country filter",
    });
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(
        "Published",
        expect.anything(),
      ),
    );
    expect(screen.queryByText(/Editing the draft\./)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Revisions" }));
    const sheet = await screen.findByRole("dialog", { name: "Revisions" });
    expect(
      await within(sheet).findByText("Describe the country filter"),
    ).toBeVisible();
    expect(within(sheet).getByText(/Revision 3/)).toHaveTextContent(
      "what readers see",
    );
  });

  it("saves unsaved changes before it publishes them", async () => {
    const saves = record(PATCH_URL, "patch");
    const publishes = record(PUBLISH_URL, "post");
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    type(`${value()}# one more\n`);

    await userEvent.click(
      await screen.findByRole("button", { name: "Publish" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Publish dashboard",
    });
    expect(dialog).toHaveTextContent(
      "Your unsaved changes are saved to the draft first.",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Publish" }),
    );

    await waitFor(() => expect(publishes).toHaveLength(1));
    expect(saves).toHaveLength(1);
    // Published against the version the save made.
    expect(publishes[0]).toMatchObject({ base_version: 4 });
  });

  it("gets out of the way of the problems when publishing is refused", async () => {
    server.use(
      http.post(PUBLISH_URL, () =>
        HttpResponse.json(
          {
            error: "invalid_dashboard",
            message: "Model 'sales' has no metric 'revenu'.",
            details: { diagnostics: [] },
          },
          { status: 422 },
        ),
      ),
    );
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });

    await userEvent.click(
      await screen.findByRole("button", { name: "Publish" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Publish dashboard",
    });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Publish" }),
    );

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "Model 'sales' has no metric 'revenu'.",
        { description: "The problems are listed under the editor." },
      ),
    );
    expect(
      screen.queryByRole("dialog", { name: "Publish dashboard" }),
    ).not.toBeInTheDocument();
  });

  it("puts an earlier revision in the editor, to save and publish again", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    expect(value()).toContain("country:");

    await userEvent.click(screen.getByRole("button", { name: "Revisions" }));
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Open revision 1 in the editor",
      }),
    );

    // Revision 1 had no country filter.
    await waitFor(() => expect(value()).not.toContain("country:"));
    expect(screen.getByText("Unsaved changes")).toBeVisible();
    expect(toast.success).toHaveBeenCalledWith(
      "Revision 1 is in the editor",
      expect.anything(),
    );
  });

  it("discards the draft, going back to the published file", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await screen.findByRole("textbox", { name: "Dashboard file" });

    await userEvent.click(
      screen.getByRole("button", { name: "Discard draft" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Discard the draft?",
    });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Discard" }),
    );

    await waitFor(() =>
      expect(value()).toContain("refreshed from the orders table"),
    );
    expect(
      screen.queryByRole("button", { name: "Discard draft" }),
    ).not.toBeInTheDocument();
    expect(screen.getByText("No changes since it was published")).toBeVisible();
  });

  it("moves widgets and rows, and sets widths, by changing the file", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    await previewed();
    const before = value();
    expect(before.indexOf("id: revenue")).toBeLessThan(
      before.indexOf("id: orders"),
    );

    await userEvent.click(
      await screen.findByRole("button", { name: "Arrange Revenue" }),
    );
    await userEvent.click(screen.getByRole("menuitem", { name: "Move right" }));
    const moved = value();
    expect(moved.indexOf("id: orders")).toBeLessThan(
      moved.indexOf("id: revenue"),
    );

    // The controls wait for the preview to hold the file as it stands.
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Arrange Revenue" }),
      ).toBeEnabled(),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Arrange Revenue" }),
    );
    const half = screen.getByRole("menuitemradio", { name: "Half (6)" });
    expect(half).not.toHaveAttribute("data-disabled");
    await userEvent.click(half);
    expect(value()).toMatch(/id: revenue[\s\S]*width: 6/);

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Move row 1 down" }),
      ).toBeEnabled(),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Move row 1 down" }),
    );
    const rows = value();
    expect(rows.indexOf("id: revenue_trend")).toBeLessThan(
      rows.indexOf("id: revenue\n"),
    );
  });

  it("moves a row and takes a handed chart on the tab the preview has open", async () => {
    const { router } = renderWithProviders({
      initialRoute: `${ROUTE}/sales-overview/edit`,
    });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    const sales = DASHBOARDS.find((d) => d.name === "sales-overview")!;
    const note = (id: string) => ({ id, type: "text", markdown: id });
    const spec = {
      ...sales.spec,
      rows: undefined,
      tabs: [
        { id: "figures", title: "Figures", rows: [{ widgets: [note("a")] }] },
        {
          id: "detail",
          title: "Detail",
          rows: [{ widgets: [note("b")] }, { widgets: [note("c")] }],
        },
      ],
    };
    type(JSON.stringify(spec, null, 2));
    // Text widgets alone, so there is nothing to wait for but the preview.
    const preview = await screen.findByRole("region", { name: "Preview" });
    await userEvent.click(
      await within(preview).findByRole("tab", { name: "Detail" }),
    );

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Move row 2 up" }),
      ).toBeEnabled(),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Move row 2 up" }),
    );
    expect(value().indexOf('"id": "c"')).toBeLessThan(
      value().indexOf('"id": "b"'),
    );

    await router.navigate({
      to: "/$ws/dashboards/$dashboard/edit",
      params: { ws: "acme-analytics", dashboard: "sales-overview" },
      state: { addWidget: { key: "k3", widget: CHAT_CHART.widget } },
    });
    await waitFor(() => expect(value()).toContain("by_country"));
    expect(value().indexOf("by_country")).toBeGreaterThan(
      value().indexOf("detail"),
    );
  });

  it("only reads a dashboard managed in git", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}/finance-weekly/edit` });

    expect(
      await screen.findByRole("textbox", { name: "Dashboard file" }),
    ).toHaveAttribute("readonly");
    expect(screen.getByText(/so the editor only reads it/)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Save draft" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Publish" }),
    ).not.toBeInTheDocument();
    await previewed();
    expect(
      screen.queryByRole("button", { name: /^Arrange/ }),
    ).not.toBeInTheDocument();
  });

  it("says that editing needs the writer role", async () => {
    server.use(
      http.get("/api/workspaces/:ws/dashboards/:name", () =>
        HttpResponse.json(
          {
            error: "forbidden",
            message: "Reading a draft needs the writer role.",
            details: null,
          },
          { status: 403 },
        ),
      ),
    );
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });

    expect(
      await screen.findByText("Editing a dashboard needs the writer role"),
    ).toBeVisible();
  });

  it("asks before leaving with changes nobody saved", async () => {
    const { router } = renderWithProviders({
      initialRoute: `${ROUTE}/sales-overview/edit`,
    });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    type(`${value()}# unsaved\n`);

    await userEvent.click(screen.getByRole("link", { name: "Done" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Leave without saving?",
    });
    await userEvent.click(within(dialog).getByRole("button", { name: "Stay" }));
    expect(router.state.location.pathname).toBe(`${ROUTE}/sales-overview/edit`);

    await userEvent.click(screen.getByRole("link", { name: "Done" }));
    await userEvent.click(
      within(
        await screen.findByRole("dialog", { name: "Leave without saving?" }),
      ).getByRole("button", { name: "Leave" }),
    );
    await waitFor(() =>
      expect(router.state.location.pathname).toBe(`${ROUTE}/sales-overview`),
    );
  });

  it("adds a chart handed to the file it has open, keeping what was typed", async () => {
    const { router } = renderWithProviders({
      initialRoute: `${ROUTE}/sales-overview/edit`,
    });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    type(`${value()}# unsaved\n`);

    await router.navigate({
      to: "/$ws/dashboards/$dashboard/edit",
      params: { ws: "acme-analytics", dashboard: "sales-overview" },
      state: { addWidget: { key: "k1", widget: CHAT_CHART.widget } },
    });

    await waitFor(() => expect(value()).toContain("id: by_country_2"));
    expect(value()).toContain("# unsaved");
    // Staying in this editor keeps the changes, so it asks nothing.
    expect(
      screen.queryByRole("dialog", { name: "Leave without saving?" }),
    ).not.toBeInTheDocument();
    // Once only: the history entry no longer carries it.
    await waitFor(() =>
      expect(router.state.location.state.addWidget).toBeUndefined(),
    );
    expect(value().match(/id: by_country_/g)).toHaveLength(1);
  });

  it("adds no chart to a dashboard managed in git, and says why", async () => {
    const { router } = renderWithProviders({
      initialRoute: `${ROUTE}/finance-weekly/edit`,
    });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    const before = value();

    await router.navigate({
      to: "/$ws/dashboards/$dashboard/edit",
      params: { ws: "acme-analytics", dashboard: "finance-weekly" },
      state: { addWidget: { key: "k2", widget: CHAT_CHART.widget } },
    });

    expect(
      await screen.findByText(/changes only through its file in git/),
    ).toBeVisible();
    expect(value()).toBe(before);
  });

  it("follows a dashboard nobody published to its new name", async () => {
    const { router } = renderWithProviders({
      initialRoute: `${ROUTE}/churn-review/edit`,
    });
    await screen.findByRole("textbox", { name: "Dashboard file" });
    expect(
      screen.getByText(/Nobody has published this dashboard/),
    ).toBeVisible();

    type(value().replace("name: churn-review", "name: churn-weekly"));
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));

    await waitFor(() =>
      expect(router.state.location.pathname).toBe(`${ROUTE}/churn-weekly/edit`),
    );
    expect(value()).toContain("name: churn-weekly");
  });
});

describe("records in the editor's preview", SLOW, () => {
  it("opens them over the preview, asking the preview's own run", async () => {
    const asked: unknown[] = [];
    const bars = {
      type: "widget",
      id: "by_country",
      state: "ok",
      scope: { window: null, compare_window: null, applied: [], skipped: [] },
      records: true,
      rows: {
        columns: [
          { name: "country", type: "VARCHAR", role: "dimension" },
          { name: "revenue", type: "DOUBLE", role: "measure" },
        ],
        data: [["NL", 2]],
        truncated: false,
        query_id: "q",
      },
      chart: {
        type: "bar",
        x: { field: "country", kind: "category" },
        y: [{ field: "revenue", label: "Revenue" }],
        series: null,
        limits: { rows: 10, series: 8 },
      },
    };
    server.use(
      http.post(
        "/api/workspaces/:ws/dashboard-previews/:id/run",
        async ({ request }) => {
          const body = (await request.json()) as {
            view?: { by_country?: { records?: unknown } };
          };
          const records = body.view?.by_country?.records;
          if (records) asked.push(records);
          const event = records
            ? {
                ...bars,
                chart: undefined,
                rows: {
                  columns: [{ name: "order_id", type: "VARCHAR", role: null }],
                  data: [["o-1"]],
                  truncated: false,
                  query_id: "q",
                },
              }
            : bars;
          const events = [
            {
              type: "start",
              run_id: "r",
              dashboard: {
                name: "sales-overview",
                version: null,
                spec_hash: "h",
                draft: false,
                preview: "p",
              },
              today: "2026-12-31",
              timezone: "UTC",
              parameters: [],
              widgets: ["by_country"],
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
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: `${ROUTE}/sales-overview/edit` });
    const preview = await previewed();

    const widget = within(preview).getByRole("region", {
      name: "Revenue by country",
    });
    await waitFor(() => chartIn(widget));
    chartIn(widget).askItem(0);
    await user.click(
      await screen.findByRole("menuitem", { name: "View records" }),
    );

    const panel = await screen.findByRole("dialog", {
      name: "Records behind Revenue by country",
    });
    expect(await within(panel).findByText("o-1")).toBeInTheDocument();
    expect(asked).toEqual([{ values: { country: "NL" } }]);
  });
});
