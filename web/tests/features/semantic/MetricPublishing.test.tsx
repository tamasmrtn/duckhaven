import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "@tests/mock/server";
import { renderWithProviders, screen, waitFor, within } from "@tests/utils";
import { semanticApi } from "@/api/semantic";

const toast = vi.hoisted(() => ({
  success: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
}));
vi.mock("sonner", () => ({ toast }));

const WS = "acme-analytics";
const SALES = `/${WS}/semantic/sales`;
const PILOT = `/${WS}/semantic/pilot`;
const METRIC_PATCH =
  "/api/workspaces/:ws/semantic/models/:slug/metrics/:metric";

/** A metric added to a published model starts as a draft, so the assistant cannot see it. */
async function addDraftMetric(name = "order_count") {
  await semanticApi.addMetric(WS, "sales", {
    name,
    dataset: "events",
    agg: "count",
    expr: "event_id",
  });
}

/** A native draft model with one draft metric: what a hand-written model looks like. */
async function draftModel() {
  await semanticApi.createModel(WS, { slug: "pilot", name: "Pilot" });
  await semanticApi.addMetric(WS, "pilot", {
    name: "visits",
    dataset: "events",
    agg: "count",
    expr: "event_id",
  });
}

function writerOnly() {
  // The member list answers only owners, so a writer gets a 403 for it.
  server.use(
    http.get("/api/workspaces/:ws/members", () =>
      HttpResponse.json(
        { error: "forbidden", message: "Forbidden", details: null },
        { status: 403 },
      ),
    ),
  );
}

beforeEach(() => {
  toast.success.mockClear();
  toast.warning.mockClear();
  toast.error.mockClear();
});

describe("publishing a metric", () => {
  it("lets an owner publish a draft metric of a published model", async () => {
    await addDraftMetric();
    renderWithProviders({ initialRoute: SALES });

    await userEvent.click(
      await screen.findByRole("button", { name: "Publish metric order_count" }),
    );

    expect(
      await screen.findByRole("button", {
        name: "Take metric order_count back to draft",
      }),
    ).toBeVisible();
    expect(toast.success).toHaveBeenCalledWith(
      "Published order_count. The assistant and dashboards can use it.",
    );
  });

  it("says a metric waits for its model when the model is still a draft", async () => {
    await draftModel();
    renderWithProviders({ initialRoute: PILOT });

    await userEvent.click(
      await screen.findByRole("button", { name: "Publish metric visits" }),
    );

    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(
        "Published visits. The assistant will use it once the model is published.",
      ),
    );
  });

  it("offers no publish button for a metric that is already published", async () => {
    renderWithProviders({ initialRoute: SALES });
    await screen.findByRole("heading", { name: "Sales" });

    expect(
      screen.queryByRole("button", { name: /^Publish metric / }),
    ).toBeNull();
    expect(
      screen.getAllByRole("button", { name: /^Take metric .* back to draft$/ }),
    ).toHaveLength(3);
  });

  it("offers a writer nothing on a published model", async () => {
    await addDraftMetric();
    writerOnly();
    renderWithProviders({ initialRoute: SALES });
    await screen.findByText(/only a workspace owner can change/i);

    expect(
      screen.queryByRole("button", { name: /^Publish metric / }),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: /back to draft$/ })).toBeNull();
  });

  it("offers no control on an imported model, which is edited at its source", async () => {
    renderWithProviders({ initialRoute: `/${WS}/semantic/marketing` });
    await screen.findAllByText(/Imported from/i);

    expect(
      screen.queryByRole("button", { name: /^Publish metric / }),
    ).toBeNull();
  });

  it("shows the server's reason when a publish is refused", async () => {
    await addDraftMetric();
    server.use(
      http.patch(METRIC_PATCH, () =>
        HttpResponse.json(
          {
            error: "published_model",
            message: "Only an owner can.",
            details: null,
          },
          { status: 403 },
        ),
      ),
    );
    renderWithProviders({ initialRoute: SALES });

    await userEvent.click(
      await screen.findByRole("button", { name: "Publish metric order_count" }),
    );

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith("Only an owner can."),
    );
  });
});

describe("taking a metric back to draft", () => {
  it("asks first, and says what it costs", async () => {
    renderWithProviders({ initialRoute: SALES });

    await userEvent.click(
      await screen.findByRole("button", {
        name: "Take metric revenue back to draft",
      }),
    );

    expect(await screen.findByRole("dialog")).toHaveTextContent(
      /stops being available to the assistant and to dashboards/i,
    );
  });

  it("makes the metric a draft once confirmed", async () => {
    renderWithProviders({ initialRoute: SALES });
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Take metric revenue back to draft",
      }),
    );

    await userEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Back to draft",
      }),
    );

    expect(
      await screen.findByRole("button", { name: "Publish metric revenue" }),
    ).toBeVisible();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("shows which dashboards stop it, and leaves the metric published", async () => {
    server.use(
      http.patch(METRIC_PATCH, () =>
        HttpResponse.json(
          {
            error: "breaking_dashboards",
            message:
              "Taking sales.revenue back to draft would break sales-overview.",
            details: null,
          },
          { status: 409 },
        ),
      ),
    );
    renderWithProviders({ initialRoute: SALES });
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Take metric revenue back to draft",
      }),
    );

    await userEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Back to draft",
      }),
    );

    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText(/would break sales-overview/),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Publish metric revenue" }),
    ).toBeNull();
  });
});

describe("a published model with draft metrics", () => {
  it("names the drafts the assistant cannot see", async () => {
    await addDraftMetric();
    renderWithProviders({ initialRoute: SALES });

    expect(
      await screen.findByText(
        /cannot use this metric yet, because it is a draft: order_count/i,
      ),
    ).toBeVisible();
  });

  it("says nothing when every metric is published", async () => {
    renderWithProviders({ initialRoute: SALES });
    await screen.findByRole("heading", { name: "Sales" });

    expect(
      screen.queryByText(/cannot use (this metric|these metrics) yet/i),
    ).toBeNull();
  });

  it("clears the notice once the last draft is published", async () => {
    await addDraftMetric();
    renderWithProviders({ initialRoute: SALES });
    await userEvent.click(
      await screen.findByRole("button", { name: "Publish metric order_count" }),
    );

    await waitFor(() =>
      expect(screen.queryByText(/cannot use this metric yet/i)).toBeNull(),
    );
  });

  it("tells a writer which are drafts without offering to publish them", async () => {
    await addDraftMetric();
    writerOnly();
    renderWithProviders({ initialRoute: SALES });

    const notice = await screen.findByText(
      /because it is a draft: order_count/i,
    );
    expect(notice).not.toHaveTextContent(/from the metrics tab/i);
  });
});

describe("publishing a model", () => {
  it("does not claim the assistant will use metrics that are still drafts", async () => {
    await draftModel();
    renderWithProviders({ initialRoute: PILOT });

    await userEvent.click(
      await screen.findByRole("button", { name: /^publish$/i }),
    );

    await waitFor(() => expect(toast.warning).toHaveBeenCalledTimes(1));
    expect(toast.warning.mock.calls[0][0]).toBe(
      "Published. 1 of 1 metric is a draft, so the assistant cannot use it yet. Publish it from the Metrics tab.",
    );
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("keeps the plain confirmation when every metric is published", async () => {
    await draftModel();
    renderWithProviders({ initialRoute: PILOT });
    await userEvent.click(
      await screen.findByRole("button", { name: "Publish metric visits" }),
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
    toast.success.mockClear();

    await userEvent.click(
      await screen.findByRole("button", { name: /^publish$/i }),
    );

    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith(
        "Published. The assistant will use these definitions.",
      ),
    );
    expect(toast.warning).not.toHaveBeenCalled();
  });
});
