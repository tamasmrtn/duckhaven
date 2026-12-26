import { describe, it, expect, beforeEach } from "vitest";
import { screen, waitFor, fireEvent, configure } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "@tests/mock/server";
import { renderWithProviders } from "@tests/utils";

// These render the whole app and wait for the tree's request waterfall; same
// headroom as CatalogPage.test.tsx.
configure({ asyncUtilTimeout: 3000 });

const TABLES = "/api/workspaces/:ws/catalogs/:catalog/schemas/:schema/tables";
const SCHEMA_ROUTE = "/acme-analytics/catalog/acme_analytics/raw";
const VIEW_ROUTE = `${SCHEMA_ROUTE}/daily`;

const TABLE = {
  name: "events",
  table_type: "MANAGED",
  row_count: 40,
  size_bytes: 2048,
  columns: [],
};
const VIEW = {
  name: "daily",
  table_type: "VIEW",
  format: "ICEBERG",
  row_count: null,
  size_bytes: null,
  columns: [],
};

let detailRequests = 0;

function serveView(detail: Record<string, unknown> = {}) {
  server.use(
    http.get(TABLES, () => HttpResponse.json([VIEW, TABLE])),
    http.get(`${TABLES}/:table`, () => {
      detailRequests += 1;
      return HttpResponse.json({
        ...VIEW,
        columns: [{ position: 0, name: "day", type: "DATE", nullable: true }],
        view_definition: "SELECT day FROM raw.events",
        ...detail,
      });
    }),
    http.get(`${TABLES}/:table/sample`, () =>
      HttpResponse.json({ columns: [], rows: [], cursor: null, total: 0 }),
    ),
  );
}

describe("views in the catalog", () => {
  beforeEach(() => {
    detailRequests = 0;
    localStorage.setItem(
      "dh-tree-expanded-acme-analytics",
      JSON.stringify(["c:acme_analytics", "s:acme_analytics.raw"]),
    );
  });

  it("marks a view in the tree and offers no way to alter it", async () => {
    serveView();
    renderWithProviders({ initialRoute: "/acme-analytics/catalog" });

    const mark = await screen.findByLabelText("View");
    fireEvent.contextMenu(mark.closest("button")!);

    expect(
      await screen.findByRole("menuitem", { name: /query in worksheet/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: /permissions/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: "Drop view" }),
    ).toBeInTheDocument();
    for (const name of [/alter/i, /recount/i, /drop table/i]) {
      expect(screen.queryByRole("menuitem", { name })).not.toBeInTheDocument();
    }
  });

  it("describes a view when it is expanded, not when it is hovered", async () => {
    serveView({
      columns: [],
      columns_unavailable_reason: "No compute is running.",
    });
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: "/acme-analytics/catalog" });
    const row = (await screen.findByLabelText("View")).closest("button")!;

    await user.hover(row);
    // Longer than the hover card's open delay.
    await new Promise((r) => setTimeout(r, 600));
    expect(detailRequests).toBe(0);

    await user.click(
      row.parentElement!.querySelector('[aria-label="Show columns"]')!,
    );
    expect(
      await screen.findByText("No compute is running."),
    ).toBeInTheDocument();
    expect(detailRequests).toBe(1);
  });

  it("shows a view's columns and SQL, without what only a table has", async () => {
    serveView();
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: VIEW_ROUTE });

    expect(await screen.findByText("Query this view")).toBeInTheDocument();
    expect(screen.getByText("day")).toBeInTheDocument();
    for (const name of ["History", "Health", "Semantics"]) {
      expect(screen.queryByRole("tab", { name })).not.toBeInTheDocument();
    }
    expect(
      screen.queryByRole("button", { name: "Alter table" }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Definition" }));
    expect(
      await screen.findByText("SELECT day FROM raw.events"),
    ).toBeInTheDocument();
  });

  it("shows who made a view, when, and its comments", async () => {
    serveView({
      owner: "Ana",
      created_at: "2026-11-02T10:00:00Z",
      comment: "Events by day",
      columns: [
        {
          position: 0,
          name: "day",
          type: "DATE",
          nullable: true,
          description: "Day of the event",
        },
      ],
    });
    renderWithProviders({ initialRoute: VIEW_ROUTE });

    expect(await screen.findByText("Events by day")).toBeInTheDocument();
    expect(screen.getByText(/owner: ana · created:/i)).toBeInTheDocument();
    expect(screen.getByText("Day of the event")).toBeInTheDocument();
  });

  it("drops a view from its page, through the view route", async () => {
    const dropped: string[] = [];
    serveView();
    server.use(
      http.delete(
        "/api/workspaces/:ws/catalogs/:catalog/schemas/:schema/views/:view",
        ({ params }) => {
          dropped.push(params.view as string);
          return new HttpResponse(null, { status: 204 });
        },
      ),
    );
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: VIEW_ROUTE });

    await user.click(await screen.findByRole("button", { name: "Drop" }));
    await user.type(screen.getByLabelText(/to confirm/i), "daily");
    await user.click(screen.getByRole("button", { name: "Drop view" }));

    await waitFor(() => expect(dropped).toEqual(["daily"]));
  });

  it("lists a schema's views by name with their owner", async () => {
    server.use(
      http.get(TABLES, () =>
        HttpResponse.json([{ ...VIEW, owner: "Ana" }, TABLE]),
      ),
    );
    const user = userEvent.setup();
    renderWithProviders({ initialRoute: SCHEMA_ROUTE });

    await user.click(await screen.findByRole("tab", { name: "Details" }));

    const owner = await screen.findByRole("cell", { name: "Ana" });
    expect(owner.parentElement).toHaveTextContent("daily");
  });

  it("says who may read a view's SQL when it is withheld", async () => {
    serveView({ view_definition: null });
    renderWithProviders({ initialRoute: `${VIEW_ROUTE}?tab=definition` });

    expect(
      await screen.findByText(/sql of this view is not shown/i),
    ).toBeInTheDocument();
  });

  it("counts views apart from tables in a schema", async () => {
    serveView();
    renderWithProviders({ initialRoute: SCHEMA_ROUTE });

    const views = await screen.findByText("Views");
    expect(views.parentElement).toHaveTextContent("1Views");
    expect(screen.getByText("Tables").parentElement).toHaveTextContent(
      "1Tables",
    );
    await waitFor(() =>
      expect(screen.getByText("Rows").parentElement).toHaveTextContent(
        "40Rows",
      ),
    );
  });
});
