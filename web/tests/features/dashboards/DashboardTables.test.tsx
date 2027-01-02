import { beforeEach, describe, expect, it, vi } from "vitest";
import { http, HttpResponse } from "msw";
import { act, render, renderHook } from "@testing-library/react";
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
import { useTableViews } from "@/features/dashboards/useDashboardRun";
import { PivotWidget } from "@/features/dashboards/widgets/PivotWidget";
import { TableWidget } from "@/features/dashboards/widgets/TableWidget";
import type {
  Cell,
  DashboardRunRequest,
  PivotGrid,
  RunColumn,
} from "@/types/dashboard";

configure({ asyncUtilTimeout: 3000 });

const COLUMNS: RunColumn[] = [
  { name: "store", type: "VARCHAR", role: null },
  { name: "sales", type: "BIGINT", role: null },
];
const ROWS: Cell[][] = [
  ["Rome", "9"],
  ["Berlin", "100"],
  ["Oslo", null],
  ["Paris", "25"],
];

const cells = (column: number) =>
  screen
    .getAllByRole("row")
    .slice(1)
    .map((tr) => within(tr).getAllByRole("cell")[column].textContent);
const header = (name: string) => screen.getByRole("columnheader", { name });

describe("a table of a whole result", () => {
  const table = (more: Partial<Parameters<typeof TableWidget>[0]> = {}) =>
    render(
      <TableWidget
        label="Stores"
        columns={COLUMNS}
        data={ROWS}
        truncated={false}
        {...more}
      />,
    );

  it("sorts by a header, numbers by size, with missing values last", async () => {
    const user = userEvent.setup();
    table();

    await user.click(screen.getByRole("button", { name: "sales" }));
    expect(header("sales")).toHaveAttribute("aria-sort", "ascending");
    expect(cells(0)).toEqual(["Rome", "Paris", "Berlin", "Oslo"]);

    await user.click(screen.getByRole("button", { name: "sales" }));
    expect(header("sales")).toHaveAttribute("aria-sort", "descending");
    expect(cells(0)).toEqual(["Berlin", "Paris", "Rome", "Oslo"]);

    await user.click(screen.getByRole("button", { name: "sales" }));
    expect(header("sales")).not.toHaveAttribute("aria-sort");
    expect(cells(0)).toEqual(["Rome", "Berlin", "Oslo", "Paris"]);
  });

  it("searches its rows and turns pages of the file's size", async () => {
    const user = userEvent.setup();
    const data = Array.from({ length: 25 }, (_, i) => [`store ${i}`, i]);
    table({ data, pageSize: 10 });

    expect(screen.getByText("Rows 1–10 of 25")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next page" }));
    expect(cells(0)[0]).toBe("store 10");

    await user.type(
      screen.getByRole("searchbox", { name: "Search Stores" }),
      "STORE 2",
    );
    // 2 and 20 to 24, from the first page again.
    await waitFor(() =>
      expect(screen.getByText("6 of 25 rows")).toBeInTheDocument(),
    );
    expect(cells(0)).toEqual([
      "store 2",
      "store 20",
      "store 21",
      "store 22",
      "store 23",
      "store 24",
    ]);
  });

  it("shows columns as its file says", () => {
    table({
      columns: [
        ...COLUMNS,
        { name: "trend", type: "BIGINT[]", role: null },
        { name: "slug", type: "VARCHAR", role: null },
      ],
      data: [
        ["Rome", "50", [1, 5, 3], "a b/c"],
        ["Oslo", "100", [], null],
      ],
      options: {
        store: { link: "/w/stores?s={slug}" },
        sales: { bar: true, pin: true, width: 90 },
        trend: { sparkline: true },
        slug: { hidden: true },
      },
    });

    // The pinned column comes first and the hidden one not at all.
    expect(
      screen.getAllByRole("columnheader").map((th) => th.textContent),
    ).toEqual(["sales", "store", "trend"]);
    expect(header("sales")).toHaveStyle({ width: "90px", left: "0px" });
    expect(screen.getAllByTestId("bar").map((b) => b.style.width)).toEqual([
      "50%",
      "100%",
    ]);
    // A value is encoded into its place, and a row without one has no link.
    expect(screen.getByRole("link", { name: "Rome" })).toHaveAttribute(
      "href",
      "/w/stores?s=a%20b%2Fc",
    );
    expect(screen.queryByRole("link", { name: "Oslo" })).toBeNull();
    expect(
      screen.getByRole("img", {
        name: "3 points from 1 to 3, between 1 and 5",
      }),
    ).toBeInTheDocument();
  });

  it("never links anywhere but https or a path here", () => {
    table({
      data: [["javascript:alert(1)", "1"]],
      options: { store: { link: "{store}" } },
    });

    expect(screen.queryByRole("link")).toBeNull();
  });

  it("colours a cell by the first rule its value meets, else its scale", () => {
    table({
      data: [
        ["Rome", "1"],
        ["Oslo", "9"],
      ],
      rules: [
        {
          when: { column: "sales", op: "gt", value: 5 },
          color: "#d03b3b",
        },
      ],
      options: {
        sales: {
          color_scale: {
            type: "sequential",
            colors: ["#ffffff", "#000000"],
            show: true,
          },
        },
      },
    });

    const [low, high] = screen
      .getAllByRole("cell")
      .filter((_, i) => i % 2 === 1);
    expect(low).toHaveStyle({ backgroundColor: "#ffffff" });
    expect(high).toHaveStyle({ backgroundColor: "#d03b3b" });
  });

  it("ends with the totals it was given", () => {
    table({
      table: {
        matched: 4,
        total: 4,
        page: 1,
        page_size: 1000,
        viewed: false,
        totals: { sales: "134" },
        stats: {},
      },
    });

    const last = screen.getAllByRole("row").at(-1)!;
    expect(
      within(last)
        .getAllByRole("cell")
        .map((td) => td.textContent),
    ).toEqual(["Total", "134"]);
  });
});

describe("a table of a result cut short", () => {
  const page = {
    matched: 2500,
    total: 2500,
    page: 1,
    page_size: 1000,
    viewed: false,
    totals: null,
    stats: {},
  };

  it("asks the server to sort, search and page all of its rows", async () => {
    const user = userEvent.setup();
    const onView = vi.fn();
    render(
      <TableWidget
        label="Stores"
        columns={COLUMNS}
        data={ROWS}
        truncated
        table={page}
        onView={onView}
      />,
    );
    expect(screen.getByText("Rows 1–1,000 of 2,500")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "sales" }));
    expect(onView).toHaveBeenLastCalledWith({
      sort: { column: "sales", descending: false },
      page: 1,
    });
    // The rows stay as they are until the server answers.
    expect(cells(0)).toEqual(["Rome", "Berlin", "Oslo", "Paris"]);

    await user.click(screen.getByRole("button", { name: "Next page" }));
    expect(onView).toHaveBeenLastCalledWith({ page: 2 });

    await user.type(screen.getByRole("searchbox"), "ro");
    await waitFor(() =>
      expect(onView).toHaveBeenLastCalledWith({ search: "ro", page: 1 }),
    );
  });
});

const GRID: PivotGrid = {
  rows: ["region", "store"],
  across: ["month"],
  values: ["sales"],
  columns: [["2026-01-01"], ["2026-02-01"]],
  lines: [
    { keys: ["north", "a"], cells: [["1"], ["2"]], total: ["3"] },
    { keys: ["north", "b"], cells: [["4"], null], total: ["4"] },
    { keys: ["north"], cells: [["5"], ["2"]], total: ["7"] },
  ],
  totals: { cells: [["5"], ["2"]], total: ["7"] },
};

describe("a pivot", () => {
  it("lays out its columns across, its subtotals and its totals", () => {
    render(
      <PivotWidget
        label="Sales"
        grid={GRID}
        columns={[
          { name: "region", type: "VARCHAR", role: "dimension" },
          { name: "store", type: "VARCHAR", role: "dimension" },
          { name: "month", type: "DATE", role: "time" },
          { name: "sales", type: "BIGINT", role: "measure" },
        ]}
      />,
    );

    expect(
      screen.getAllByRole("columnheader").map((th) => th.textContent),
    ).toEqual(["region", "store", "Jan 2026", "Feb 2026", "Total"]);
    const rows = screen
      .getAllByRole("row")
      .slice(1)
      .map((tr) =>
        [...tr.querySelectorAll("th, td")].map((cell) => cell.textContent),
      );
    expect(rows).toEqual([
      ["north", "a", "1", "2", "3"],
      // The region above is said again for a screen reader alone.
      ["north", "b", "4", "—", "4"],
      ["north total", "5", "2", "7"],
      ["Total", "5", "2", "7"],
    ]);
  });
});

/** A dashboard of one table whose result is cut short, and every run it asks for. */
function paged() {
  const runs: DashboardRunRequest[] = [];
  const sales = DASHBOARDS.find((d) => d.name === "sales-overview")!;
  const events = (request: DashboardRunRequest) => {
    const view = request.view?.stores;
    const widget = {
      type: "widget",
      id: "stores",
      state: "ok",
      scope: { window: null, compare_window: null, applied: [], skipped: [] },
      chart: { type: "table", y: [], limits: { rows: 1000, series: 8 } },
      rows: {
        columns: COLUMNS,
        data: view?.sort ? [["Zurich", "2500"]] : ROWS,
        truncated: true,
        query_id: "q",
      },
      table: {
        matched: 2500,
        total: 2500,
        page: view?.page ?? 1,
        page_size: 1000,
        viewed: !!view,
        totals: null,
        stats: {},
      },
    };
    return [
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
        widgets: ["stores"],
      },
      widget,
      {
        type: "done",
        elapsed_ms: 1,
        widgets: { ok: 1 },
        statements: 1,
        cache_hits: 0,
        batch: { used: false, batches: 0 },
      },
    ];
  };
  server.use(
    http.get("/api/workspaces/:ws/dashboards/sales-overview", () =>
      HttpResponse.json({
        ...sales,
        spec: {
          ...sales.spec,
          parameters: {},
          rows: [
            { widgets: [{ id: "stores", type: "table", title: "Stores" }] },
          ],
        },
      }),
    ),
    http.post(
      "/api/workspaces/:ws/dashboards/:name/run",
      async ({ request }) => {
        const body = (await request.json()) as DashboardRunRequest;
        runs.push(body);
        return new HttpResponse(
          events(body)
            .map((e) => `data: ${JSON.stringify(e)}\n\n`)
            .join(""),
          { headers: { "content-type": "text/event-stream" } },
        );
      },
    ),
  );
  return runs;
}

describe("a dashboard's long table", () => {
  beforeEach(() => {
    window.location.hash = "";
  });

  it("runs that table again with the order chosen", async () => {
    const runs = paged();
    const user = userEvent.setup();
    renderWithProviders({
      initialRoute: "/acme-analytics/dashboards/sales-overview",
    });
    await screen.findByText("Rome");

    await user.click(screen.getByRole("button", { name: "sales" }));

    expect(await screen.findByText("Zurich")).toBeInTheDocument();
    expect(runs).toHaveLength(2);
    expect(runs[1].widgets).toEqual(["stores"]);
    expect(runs[1].view).toEqual({
      stores: { sort: { column: "sales", descending: false }, page: 1 },
    });
  });
});

describe("the tables' views", () => {
  it("keeps each order and search when the filters change, from page 1", () => {
    const { result, rerender } = renderHook(
      ({ filters }) => useTableViews(filters),
      { initialProps: { filters: "a" } },
    );
    act(() => result.current[1]("t", { search: "x", page: 3 }));
    expect(result.current[0]).toEqual({ t: { search: "x", page: 3 } });

    rerender({ filters: "b" });

    expect(result.current[0]).toEqual({ t: { search: "x", page: 1 } });
  });
});
