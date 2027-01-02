import { describe, expect, it } from "vitest";
import { http } from "msw";
import userEvent from "@testing-library/user-event";
import { chartIn } from "@tests/charts";
import { server } from "@tests/mock/server";
import {
  configure,
  renderWithProviders,
  screen,
  waitFor,
  within,
} from "@tests/utils";
import type { DashboardRunRequest } from "@/types/dashboard";

const ROUTE = "/acme-analytics/dashboards/sales-overview";
const RUN_URL = "/api/workspaces/:ws/dashboards/:name/run";

// These tests render the whole app and wait for a run to stream in, which
// can take over 1s under coverage. Same headroom as DashboardPage.test.tsx.
configure({ asyncUtilTimeout: 3000 });

// A test that runs the dashboard again after each click draws every chart each
// time, and under coverage on CI that passed vitest's 5s default.
const SLOW = { timeout: 15_000 };

function recordRuns(): DashboardRunRequest[] {
  const bodies: DashboardRunRequest[] = [];
  server.use(
    http.post(RUN_URL, async ({ request }) => {
      bodies.push((await request.clone().json()) as DashboardRunRequest);
    }),
  );
  return bodies;
}

async function byCountry() {
  await screen.findByText(/answered in/);
  const widget = await screen.findByRole("region", {
    name: "Revenue by country",
  });
  // The chart's code arrives after its rows do.
  await within(widget).findByRole("figure");
  return widget as HTMLElement;
}

/** How many bars a widget draws, one per row. */
const bars = (widget: HTMLElement) => chartIn(widget).bars()[0].data.length;

/** Clicks the band of a bar, in the order the rows came. */
function clickBar(widget: HTMLElement, index: number, event = {}) {
  chartIn(widget).pointer("click", index, index, event);
}

describe("cross-filtering", SLOW, () => {
  it("filters the dashboard by a clicked bar, and a second click clears it", async () => {
    const runs = recordRuns();
    renderWithProviders({ initialRoute: ROUTE });
    const widget = await byCountry();

    // NL is the first bar.
    clickBar(widget, 0);
    await waitFor(() => expect(runs).toHaveLength(2));
    expect(runs[1].params).toEqual({ country: "NL" });

    // The chart keeps every country and marks the chosen one.
    await waitFor(() =>
      expect(
        within(widget).getByRole("figure", { name: /NL is selected\.$/ }),
      ).toBeInTheDocument(),
    );
    expect(bars(widget)).toBe(5);
    // The filter bar shows the same choice.
    expect(screen.getByRole("textbox", { name: "Country" })).toHaveValue("NL");

    clickBar(await byCountry(), 0);
    await waitFor(() => expect(runs).toHaveLength(3));
    expect(runs[2].params).toEqual({});
  });

  it("adds a bar to a list parameter on a Ctrl or Cmd click", async () => {
    const runs = recordRuns();
    renderWithProviders({
      initialRoute: "/acme-analytics/dashboards/plan-review",
    });
    await screen.findByText(/answered in/);
    const plans = () =>
      screen.getByRole("region", { name: "Signups by plan" }) as HTMLElement;

    // The chart's code arrives after its rows do.
    await within(plans()).findByRole("figure");

    // pro is the first bar, free the second.
    clickBar(plans(), 0);
    await waitFor(() => expect(runs).toHaveLength(2));
    expect(runs[1].params).toEqual({ plans: ["pro"] });
    // A Ctrl+click adds to the choice the run holds, so wait for it.
    await waitFor(() =>
      expect(
        within(plans()).getByRole("figure", { name: /pro is selected\.$/ }),
      ).toBeInTheDocument(),
    );

    clickBar(plans(), 1, { ctrlKey: true });
    await waitFor(() => expect(runs).toHaveLength(3));
    expect(runs[2].params).toEqual({ plans: ["pro", "free"] });
    await waitFor(() =>
      expect(
        within(plans()).getByRole("figure", {
          name: /pro and free are selected\.$/,
        }),
      ).toBeInTheDocument(),
    );
    // The filter bar shows the same choice.
    expect(screen.getByRole("combobox", { name: "Plans" })).toHaveTextContent(
      "pro, free",
    );
    // The filter bar names the range; the SQL widget that reads it repeats
    // nothing.
    expect(
      within(
        screen.getByRole("region", { name: "Weekly signups" }) as HTMLElement,
      ).queryByTestId("widget-scope"),
    ).not.toBeInTheDocument();
  });

  it("sets nothing from a line chart", async () => {
    const runs = recordRuns();
    renderWithProviders({ initialRoute: ROUTE });
    await byCountry();
    const trend = screen.getByRole("region", { name: "Revenue by month" });

    chartIn(trend).pointer("click", 0, 0);
    expect(chartIn(trend).bars()).toHaveLength(0);
    expect(runs).toHaveLength(1);
  });
});

describe("present mode", SLOW, () => {
  it("shows the dashboard alone, refreshes on request, and runs nothing to enter", async () => {
    const runs = recordRuns();
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: ROUTE });
    await byCountry();

    await user.click(screen.getByRole("button", { name: "Present" }));
    const presented = await screen.findByRole("dialog", {
      name: "Sales overview, presented",
    });
    expect(
      within(presented).getByRole("region", { name: "Revenue by country" }),
    ).toBeInTheDocument();
    expect(runs).toHaveLength(1);

    await user.click(
      within(presented).getByRole("combobox", { name: "Refresh every" }),
    );
    expect(
      await screen.findByText(/refreshing keeps compute awake/),
    ).toBeVisible();
    await user.click(screen.getByRole("option", { name: "Every 15 minutes" }));
    expect(
      within(presented).getByRole("combobox", { name: "Refresh every" }),
    ).toHaveTextContent("Every 15 minutes");

    await user.click(
      within(presented).getByRole("button", { name: "Exit present mode" }),
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: "Present" })).toBeVisible();
    expect(runs).toHaveLength(1);
  });

  it("leaves out the notes and labels meant for editors", async () => {
    renderWithProviders({ initialRoute: ROUTE });
    // The owner sees that a draft waits, and the dashboard's status.
    expect(
      await screen.findByText(/Unpublished changes wait in a draft/),
    ).toBeVisible();
    expect(screen.getByText("published")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Present" }));
    const presented = await screen.findByRole("dialog", {
      name: "Sales overview, presented",
    });
    await within(presented).findByRole("region", {
      name: "Revenue by country",
    });
    expect(
      within(presented).queryByText(/Unpublished changes wait in a draft/),
    ).not.toBeInTheDocument();
    expect(within(presented).queryByText("published")).not.toBeInTheDocument();
  });

  it("puts away what a chart is reading before Escape leaves", async () => {
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: `${ROUTE}?present=true` });
    const presented = await screen.findByRole("dialog", {
      name: "Sales overview, presented",
    });
    const [plot] = await within(presented).findAllByRole("application", {
      name: /arrow keys read/,
    });

    plot.focus();
    await user.keyboard("{ArrowRight}");
    await user.keyboard("{Escape}");
    expect(presented).toBeInTheDocument();
    expect(plot).not.toHaveAttribute("data-reading");

    await user.keyboard("{Escape}");
    await waitFor(() => expect(presented).not.toBeInTheDocument());
  });

  it("opens straight into present mode from its link", async () => {
    renderWithProviders({ initialRoute: `${ROUTE}?present=true&refresh=30` });

    const presented = await screen.findByRole("dialog", {
      name: "Sales overview, presented",
    });
    expect(
      within(presented).getByRole("combobox", { name: "Refresh every" }),
    ).toHaveTextContent("Every 30 minutes");
  });
});
