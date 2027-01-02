import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { TableWidget } from "@/features/dashboards/widgets/TableWidget";

describe("TableWidget", () => {
  it("reads a column as its format says, under its label", () => {
    render(
      <TableWidget
        label="Weeks"
        truncated={false}
        columns={[
          { name: "store", type: "VARCHAR", role: null },
          {
            name: "wait_time",
            type: "DOUBLE",
            role: null,
            label: "Wait time",
            format: "duration",
            style: "clock",
            decimals: 3,
          },
          { name: "share", type: "DOUBLE", role: null, decimals: 1 },
        ]}
        data={[["ROM", 81.346, 0.25]]}
      />,
    );

    expect(
      screen.getAllByRole("columnheader").map((th) => th.textContent),
    ).toEqual(["store", "Wait time", "share"]);
    expect(screen.getAllByRole("cell").map((td) => td.textContent)).toEqual([
      "ROM",
      "1:21.346",
      "0.3",
    ]);
  });

  it("fills a cell with the pale colour a rule gives it, as written", () => {
    render(
      <TableWidget
        label="Orders"
        truncated={false}
        columns={[{ name: "amount", type: "DOUBLE", role: null }]}
        data={[[37]]}
        rules={[
          { when: { column: "amount", op: "lt", value: 40 }, color: "#fde68a" },
        ]}
      />,
    );

    // A fill behind text is not a mark: darkening it to be seen would muddy it.
    expect(screen.getByRole("cell").style.backgroundColor).toBe(
      "rgb(253, 230, 138)",
    );
  });
});
